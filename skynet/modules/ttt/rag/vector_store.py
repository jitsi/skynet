import asyncio
import os
import shutil
import tempfile
from abc import ABC, abstractmethod
from typing import List, Optional
from uuid import uuid4

from langchain_core.documents import Document
from langchain_core.vectorstores.base import VectorStore
from langchain_huggingface import HuggingFaceEmbeddings

from skynet.env import embeddings_model_path, vector_store_path
from skynet.logs import get_logger
from skynet.modules.ttt.assistant.v1.models import RagConfig, RagPayload, RagStatus
from skynet.modules.ttt.rag.constants import (
    ERROR_RAG_KEY,
    INGESTION_RAG_KEY,
    LOCK_RAG_KEY,
    RUNNING_RAG_KEY,
    STORED_RAG_KEY,
    supported_files,
)

from skynet.modules.ttt.rag.text_extractor.main import extract as extract_text
from skynet.modules.ttt.rag.utils import save_files
from skynet.modules.ttt.rag.web_crawler.main import crawl
from skynet.modules.ttt.rag.zip_extractor.main import extract_files

from ..persistence import db

log = get_logger(__name__)

# How long the lock of a vector store is kept if its owner goes away, in seconds. It is only held while the state
# of the vector store is changed, the longest operation being saving it, which includes uploading it to S3.
STORE_LOCK_TIMEOUT = 300


def bypass_files_ingestion(config: RagConfig, new_config: RagConfig):
    return set(config.files) == set(new_config.files)


def bypass_urls_ingestion(config: RagConfig, new_config: RagConfig):
    return set(config.urls) == set(new_config.urls) and config.max_depth == new_config.max_depth


def bypass_ingestion(config: RagConfig, new_config: RagConfig):
    return (
        config
        and config.status == RagStatus.SUCCESS
        and bypass_files_ingestion(config, new_config)
        and bypass_urls_ingestion(config, new_config)
    )


class SkynetVectorStore(ABC):
    embedding = HuggingFaceEmbeddings(model_name=embeddings_model_path, model_kwargs={'device': 'cpu'})
    tasks = set()

    @abstractmethod
    async def initialize(self):
        """
        Initialize the vector store.
        """

    @abstractmethod
    async def cleanup(self):
        """
        Clean up the vector store.
        """

    @abstractmethod
    def get_vector_store_path(self, store_id: str):
        """
        Get the path where the vector store with the given id is saved.
        """

    @abstractmethod
    async def get(self, store_id: str) -> VectorStore:
        """
        Get a vector store with the given id.
        """

    @abstractmethod
    async def create(self, store_id: str, documents: List[Document]) -> Optional[VectorStore]:
        """
        Create a vector store with the embeddings of the given documents. It is not saved.
        """

    @abstractmethod
    async def save(self, store_id: str, vector_store: VectorStore):
        """
        Save a vector store with the given id.
        """

    @abstractmethod
    async def delete_files(self, store_id: str):
        """
        Delete the files of the vector store with the given id.
        """

    def lock(self, store_id: str):
        """
        Get the lock of the vector store with the given id, which is shared by all instances.
        It must be held while changing the state of the vector store: starting or ending an ingestion,
        saving it or deleting it. It is not reentrant.
        """

        return db.lock(f'{LOCK_RAG_KEY}:{store_id}', timeout=STORE_LOCK_TIMEOUT)

    async def delete(self, store_id: str):
        """
        Delete a vector store with the given id.
        """

        async with self.lock(store_id):
            await db.delete(store_id)
            await db.delete(self.get_ingestion_key(store_id))
            await db.lrem(STORED_RAG_KEY, 0, store_id)
            await db.lrem(ERROR_RAG_KEY, 0, store_id)
            await db.lrem(RUNNING_RAG_KEY, 0, store_id)
            await self.delete_files(store_id)

    def get_uploads_path(self) -> str:
        """
        Get the path where uploaded files are staged while they are being ingested.
        It is separate from the folders holding the vector stores, so uploads can never overwrite their files.
        """

        return f'{vector_store_path}/uploads'

    def get_ingestion_key(self, store_id: str) -> str:
        """
        Get the key holding the id of the ingestion which is currently running for the given vector store.
        """

        return f'{INGESTION_RAG_KEY}:{store_id}'

    async def is_current_ingestion(self, store_id: str, ingestion_id: str) -> bool:
        """
        Check if the given ingestion is still the one in charge of the vector store. It stops being so when
        the vector store is deleted, even if a new ingestion is started for it right after, possibly on
        another instance. The answer can only be relied upon while holding the lock of the vector store.
        """

        return await db.get(self.get_ingestion_key(store_id)) == ingestion_id

    async def end_ingestion(self, store_id: str, ingestion_id: str):
        """
        Mark the given ingestion as no longer running. The lock of the vector store must be held.
        """

        if await self.is_current_ingestion(store_id, ingestion_id):
            await db.delete(self.get_ingestion_key(store_id))
            await db.lrem(RUNNING_RAG_KEY, 0, store_id)

    async def update_config(self, store_id: str, **kwargs) -> RagConfig:
        """Update a config in the db."""
        config_json = await db.get(store_id)

        # deserialize and merge
        config = RagConfig(**(RagConfig.model_validate_json(config_json).model_dump() | kwargs))

        # serialize changes and save to db
        await db.set(store_id, RagConfig.model_dump_json(config))

        return config

    async def get_config(self, store_id: str) -> Optional[RagConfig]:
        """
        Get the configuration of the vector store with the given id.
        """
        store_config = await db.get(store_id)

        if store_config:
            return RagConfig.model_validate_json(store_config)

        return None

    async def workflow(
        self, store_id: str, files: list[str], urls: list[str], max_depth: int, temp_folder: str, ingestion_id: str
    ):
        """
        Extract text from the payload and create a vector store with the generated embeddings.
        The folder holding the uploaded files is removed when done.
        """

        documents = []
        error = None

        try:
            try:
                zip_files = [f for f in files if f.endswith('.zip')]
                if zip_files:
                    files = [f for f in files if f not in zip_files]
                    files.extend(await extract_files(zip_files, temp_folder, min_size_kb=1))

                files = [f for f in files if any(f.endswith(ext) for ext in supported_files)]

                documents.extend(await extract_text(files))
                documents.extend(await crawl(urls, max_depth))

                # The vector store can be deleted at any point while the ingestion is running,
                # no need to compute the embeddings in that case.
                if not await self.is_current_ingestion(store_id, ingestion_id):
                    log.info(f'Vector store {store_id} was deleted during ingestion, not creating it')
                    return

                vector_store = await self.create(store_id, documents)

                async with self.lock(store_id):
                    if not await self.is_current_ingestion(store_id, ingestion_id):
                        log.info(f'Vector store {store_id} was deleted during ingestion, not saving it')
                        return

                    if vector_store:
                        await self.save(store_id, vector_store)

                    await db.lrem(STORED_RAG_KEY, 0, store_id)  # ensure no duplicates
                    await db.rpush(STORED_RAG_KEY, store_id)
                    await self.update_config(store_id, status=RagStatus.SUCCESS)
            except ExceptionGroup as eg:
                error = str([str(e) for e in eg.exceptions])
            except Exception as e:
                error = str(e)

            if error:
                log.error(error)

                async with self.lock(store_id):
                    if await self.is_current_ingestion(store_id, ingestion_id):
                        await self.update_config(store_id, status=RagStatus.ERROR, error=error)
                        await db.rpush(ERROR_RAG_KEY, store_id)
        finally:
            shutil.rmtree(temp_folder, ignore_errors=True)

            async with self.lock(store_id):
                await self.end_ingestion(store_id, ingestion_id)

    async def ingest(self, store_id: str, payload: RagPayload) -> Optional[RagConfig]:
        """
        Create a vector store with the given id, using the documents crawled from the given URL.
        """

        updated_config = RagConfig(**payload.model_dump())
        ingestion_id = uuid4().hex

        async with self.lock(store_id):
            config = await self.get_config(store_id)

            if await db.get(self.get_ingestion_key(store_id)):
                return config

            if bypass_ingestion(config, updated_config):
                return await self.update_config(store_id, system_message=payload.system_message)

            await db.set(self.get_ingestion_key(store_id), ingestion_id)
            await db.rpush(RUNNING_RAG_KEY, store_id)
            await db.set(store_id, RagConfig.model_dump_json(updated_config))

        temp_folder = None

        try:
            # Each ingestion gets its own folder inside of the uploads folder.
            uploads_path = self.get_uploads_path()
            os.makedirs(uploads_path, exist_ok=True)
            temp_folder = tempfile.mkdtemp(dir=uploads_path)

            temp_file_paths = await save_files(temp_folder, payload.files)
        except Exception:
            if temp_folder:
                shutil.rmtree(temp_folder, ignore_errors=True)

            async with self.lock(store_id):
                if await self.is_current_ingestion(store_id, ingestion_id):
                    # Nothing was ingested, so go back to the config which was in place before.
                    if config:
                        await db.set(store_id, RagConfig.model_dump_json(config))
                    else:
                        await db.delete(store_id)

                    await self.end_ingestion(store_id, ingestion_id)

            raise

        task = asyncio.create_task(
            self.workflow(
                store_id,
                urls=payload.urls,
                max_depth=payload.max_depth,
                files=temp_file_paths,
                temp_folder=temp_folder,
                ingestion_id=ingestion_id,
            )
        )
        self.tasks.add(task)
        task.add_done_callback(self.tasks.remove)

        return updated_config
