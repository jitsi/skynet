import asyncio
import io
import os
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import UploadFile
from langchain_core.documents import Document
from langchain_core.embeddings import DeterministicFakeEmbedding

from skynet.modules.ttt.assistant.v1.models import RagPayload, RagStatus
from skynet.modules.ttt.rag.constants import ERROR_RAG_KEY, RUNNING_RAG_KEY, STORED_RAG_KEY

# Importing the vector store instantiates the embeddings model, avoid downloading it.
with patch('langchain_huggingface.HuggingFaceEmbeddings'):
    from skynet.modules.ttt.rag import vector_store as vector_store_module
    from skynet.modules.ttt.rag.stores import faiss as faiss_store
    from skynet.modules.ttt.rag.stores.faiss import FAISSVectorStore


class FakeDb:
    """
    In-memory replacement for the persistence layer. Every operation gives other tasks the chance to run,
    as it happens when talking to the real one.
    """

    def __init__(self):
        self.values = {}
        self.lists = {}
        self.locks = {}

    def lock(self, key, timeout=None, blocking_timeout=None):
        return self.locks.setdefault(key, asyncio.Lock())

    async def get(self, key):
        await asyncio.sleep(0)
        return self.values.get(key)

    async def set(self, key, value):
        await asyncio.sleep(0)
        self.values[key] = value

    async def delete(self, key):
        await asyncio.sleep(0)
        self.values.pop(key, None)

    async def lrange(self, key, start, end):
        await asyncio.sleep(0)
        return list(self.lists.get(key, []))

    async def rpush(self, key, value):
        await asyncio.sleep(0)
        self.lists.setdefault(key, []).append(value)

    async def lrem(self, key, count, value):
        await asyncio.sleep(0)
        self.lists[key] = [v for v in self.lists.get(key, []) if v != value]


def upload(filename, content=b'content'):
    return UploadFile(file=io.BytesIO(content), filename=filename)


def payload(*filenames):
    return RagPayload(files=[upload(filename) for filename in filenames], urls=[])


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(faiss_store, 'vector_store_path', str(tmp_path))
    monkeypatch.setattr(vector_store_module, 'vector_store_path', str(tmp_path))

    return tmp_path


@pytest.fixture
def db(monkeypatch):
    db = FakeDb()
    monkeypatch.setattr(vector_store_module, 'db', db)

    return db


@pytest.fixture
def store(root, db, monkeypatch):
    store = FAISSVectorStore()
    store.embedding = DeterministicFakeEmbedding(size=16)
    store.tasks = set()  # the tasks are shared by all instances otherwise

    monkeypatch.setattr(vector_store_module, 'extract_text', AsyncMock(return_value=[Document(page_content='hello')]))
    monkeypatch.setattr(vector_store_module, 'crawl', AsyncMock(return_value=[]))

    return store


async def wait_for_workflows(store):
    await asyncio.gather(*store.tasks, return_exceptions=True)


def uploads(root):
    folder = root / 'uploads'

    return os.listdir(folder) if folder.exists() else []


class TestIngest:
    @pytest.mark.asyncio
    async def test_ingestion(self, store, db, root):
        config = await store.ingest('acme', payload('doc.txt'))

        assert config.status == RagStatus.RUNNING
        assert db.lists[RUNNING_RAG_KEY] == ['acme']

        await wait_for_workflows(store)

        assert (await store.get_config('acme')).status == RagStatus.SUCCESS
        assert list(db.values) == ['acme']
        assert db.lists[RUNNING_RAG_KEY] == []
        assert db.lists[STORED_RAG_KEY] == ['acme']
        assert sorted(os.listdir(root / 'faiss' / 'acme')) == ['index.faiss', 'index.pkl']
        assert uploads(root) == []

    @pytest.mark.asyncio
    async def test_uploads_are_staged_in_the_uploads_folder(self, store, root):
        store.workflow = AsyncMock()

        await store.ingest('acme', payload('index.txt'))
        await store.ingest('other', payload('index.txt'))
        await wait_for_workflows(store)

        first, second = [call.kwargs for call in store.workflow.await_args_list]

        assert first['temp_folder'] != second['temp_folder']

        for kwargs in (first, second):
            assert os.path.dirname(kwargs['temp_folder']) == str(root / 'uploads')
            assert kwargs['files'] == [os.path.join(kwargs['temp_folder'], 'index.txt')]
            assert os.path.isfile(kwargs['files'][0])

        assert not (root / 'faiss').exists()

    @pytest.mark.asyncio
    async def test_config_is_available_while_uploads_are_saved(self, store, monkeypatch):
        async def save_files(folder, files):
            # what other requests for the same store get while the uploads are being saved
            assert (await store.get_config('acme')).status == RagStatus.RUNNING
            assert (await store.ingest('acme', payload('doc.txt'))).status == RagStatus.RUNNING

            return []

        monkeypatch.setattr(vector_store_module, 'save_files', save_files)

        await store.ingest('acme', payload('doc.txt'))
        await wait_for_workflows(store)

    @pytest.mark.asyncio
    @pytest.mark.parametrize('failing', ['save_files', 'tempfile.mkdtemp', 'os.makedirs'])
    async def test_failure_staging_uploads_of_new_store(self, store, db, root, failing):
        with patch.object(vector_store_module, failing.split('.')[0]) as target:
            failure = target if '.' not in failing else getattr(target, failing.split('.')[1])
            failure.side_effect = OSError('No space left on device')

            with pytest.raises(OSError):
                await store.ingest('acme', payload('doc.txt'))

        assert db.values == {}
        assert db.lists[RUNNING_RAG_KEY] == []
        assert uploads(root) == []
        assert not store.tasks

        # the store can be ingested once the problem is gone
        await store.ingest('acme', payload('doc.txt'))
        await wait_for_workflows(store)

        assert (await store.get_config('acme')).status == RagStatus.SUCCESS

    @pytest.mark.asyncio
    async def test_failure_staging_uploads_keeps_previous_config(self, store, db, root, monkeypatch):
        await store.ingest('acme', payload('doc.txt'))
        await wait_for_workflows(store)
        previous = await store.get_config('acme')

        monkeypatch.setattr(vector_store_module, 'save_files', AsyncMock(side_effect=OSError('No space left')))

        with pytest.raises(OSError):
            await store.ingest('acme', payload('other.txt'))

        assert await store.get_config('acme') == previous
        assert previous.status == RagStatus.SUCCESS
        assert db.lists[RUNNING_RAG_KEY] == []
        assert uploads(root) == []


class TestDeleteDuringIngestion:
    @pytest.mark.asyncio
    async def test_delete_while_documents_are_processed(self, store, db, root, monkeypatch):
        async def extract_text(files):
            await store.delete('acme')

            return [Document(page_content='hello')]

        monkeypatch.setattr(vector_store_module, 'extract_text', extract_text)

        await store.ingest('acme', payload('secret.txt'))
        await wait_for_workflows(store)

        assert await store.get_config('acme') is None
        assert not (root / 'faiss' / 'acme').exists()
        assert db.lists.get(STORED_RAG_KEY, []) == []
        assert db.lists[RUNNING_RAG_KEY] == []
        assert db.lists.get(ERROR_RAG_KEY, []) == []
        assert uploads(root) == []

    @pytest.mark.asyncio
    async def test_delete_while_vector_store_is_created(self, store, db, root, monkeypatch):
        create = store.create

        async def create_and_delete(store_id, documents):
            vector_store = await create(store_id, documents)
            await store.delete(store_id)

            return vector_store

        monkeypatch.setattr(store, 'create', create_and_delete)

        await store.ingest('acme', payload('secret.txt'))
        await wait_for_workflows(store)

        assert await store.get_config('acme') is None
        assert not (root / 'faiss' / 'acme').exists()
        assert db.lists.get(STORED_RAG_KEY, []) == []
        assert db.lists[RUNNING_RAG_KEY] == []
        assert uploads(root) == []

    @pytest.mark.asyncio
    async def test_delete_before_failure(self, store, db, root, monkeypatch):
        async def extract_text(files):
            await store.delete('acme')

            raise RuntimeError('Extraction failed')

        monkeypatch.setattr(vector_store_module, 'extract_text', extract_text)

        await store.ingest('acme', payload('secret.txt'))
        await wait_for_workflows(store)

        assert await store.get_config('acme') is None
        assert db.lists[RUNNING_RAG_KEY] == []
        assert db.lists.get(ERROR_RAG_KEY, []) == []
        assert uploads(root) == []


class TestConcurrency:
    @pytest.mark.asyncio
    async def test_simultaneous_ingestions_of_the_same_store(self, store, db, root):
        store.workflow = AsyncMock()

        configs = await asyncio.gather(*[store.ingest('acme', payload(f'doc{i}.txt')) for i in range(5)])
        await wait_for_workflows(store)

        # only one of them starts, the others are told that it is running
        store.workflow.assert_awaited_once()
        assert db.lists[RUNNING_RAG_KEY] == ['acme']
        assert len(uploads(root)) == 1
        assert await store.is_current_ingestion('acme', store.workflow.await_args.kwargs['ingestion_id'])

        started = await store.get_config('acme')
        assert all(config == started for config in configs)

    @pytest.mark.asyncio
    async def test_simultaneous_ingestions_of_different_stores(self, store, db, root):
        await asyncio.gather(*[store.ingest(f'acme{i}', payload('doc.txt')) for i in range(5)])
        await wait_for_workflows(store)

        assert sorted(db.lists[STORED_RAG_KEY]) == [f'acme{i}' for i in range(5)]
        assert sorted(os.listdir(root / 'faiss')) == [f'acme{i}' for i in range(5)]
        assert db.lists[RUNNING_RAG_KEY] == []
        assert uploads(root) == []

    @pytest.mark.asyncio
    async def test_delete_waits_for_the_vector_store_to_be_saved(self, store, db, root, monkeypatch):
        saving, release = asyncio.Event(), asyncio.Event()
        save = store.save

        async def gated_save(store_id, vector_store):
            await save(store_id, vector_store)
            saving.set()
            await release.wait()

        monkeypatch.setattr(store, 'save', gated_save)

        await store.ingest('acme', payload('doc.txt'))
        await saving.wait()

        delete = asyncio.create_task(store.delete('acme'))
        await asyncio.sleep(0.05)

        # saving is not interrupted half way
        assert not delete.done()
        assert (root / 'faiss' / 'acme').exists()
        assert await store.get_config('acme') is not None

        release.set()
        await delete
        await wait_for_workflows(store)

        assert db.values == {}
        assert not (root / 'faiss' / 'acme').exists()
        assert db.lists[STORED_RAG_KEY] == []
        assert db.lists[RUNNING_RAG_KEY] == []
        assert uploads(root) == []

    @pytest.mark.asyncio
    async def test_ingestion_waits_for_the_vector_store_to_be_deleted(self, store, db, root, monkeypatch):
        await store.ingest('acme', payload('old.txt'))
        await wait_for_workflows(store)

        deleting, release = asyncio.Event(), asyncio.Event()
        delete_files = store.delete_files

        async def gated_delete_files(store_id):
            deleting.set()
            await release.wait()
            await delete_files(store_id)

        monkeypatch.setattr(store, 'delete_files', gated_delete_files)
        monkeypatch.setattr(vector_store_module, 'extract_text', AsyncMock(return_value=[Document(page_content='new')]))

        delete = asyncio.create_task(store.delete('acme'))
        await deleting.wait()

        ingest = asyncio.create_task(store.ingest('acme', payload('new.txt')))
        await asyncio.sleep(0.05)

        # the new ingestion can't start, nor save anything, until the files are gone
        assert not ingest.done()

        release.set()
        await delete
        await ingest
        await wait_for_workflows(store)

        assert (await store.get_config('acme')).files == ['new.txt']
        assert await contents(store, 'acme') == ['new']
        assert db.lists[STORED_RAG_KEY] == ['acme']


class GatedExtraction:
    """Text extraction where each call waits until released, and returns a document with the given content."""

    def __init__(self, *contents):
        self.contents = contents
        self.started = [asyncio.Event() for _ in contents]
        self.release = [asyncio.Event() for _ in contents]
        self.calls = 0

    async def __call__(self, files):
        call = self.calls
        self.calls += 1

        self.started[call].set()
        await self.release[call].wait()

        if isinstance(self.contents[call], Exception):
            raise self.contents[call]

        return [Document(page_content=self.contents[call])]


async def contents(store, store_id):
    vector_store = await store.get(store_id)

    return [doc.page_content for doc in await vector_store.asimilarity_search('query', k=10)]


class TestReingestionAfterDelete:
    """A store is deleted and ingested again while its previous ingestion is still running."""

    async def start(self, store, extraction, monkeypatch):
        monkeypatch.setattr(vector_store_module, 'extract_text', extraction)

        await store.ingest('acme', payload('old.txt'))
        (old,) = store.tasks

        return old

    async def reingest(self, store, old):
        await store.delete('acme')
        await store.ingest('acme', payload('new.txt'))
        (new,) = store.tasks - {old}

        return new

    async def assert_new_store(self, store, db, root):
        config = await store.get_config('acme')

        assert config.status == RagStatus.SUCCESS
        assert config.files == ['new.txt']
        assert await contents(store, 'acme') == ['new']
        assert list(db.values) == ['acme']
        assert db.lists[STORED_RAG_KEY] == ['acme']
        assert db.lists[RUNNING_RAG_KEY] == []
        assert db.lists.get(ERROR_RAG_KEY, []) == []

    @pytest.mark.asyncio
    async def test_previous_ingestion_ends_after_the_new_one(self, store, db, root, monkeypatch):
        extraction = GatedExtraction('old', 'new')
        old = await self.start(store, extraction, monkeypatch)
        await extraction.started[0].wait()

        new = await self.reingest(store, old)
        extraction.release[1].set()
        await new
        await self.assert_new_store(store, db, root)

        extraction.release[0].set()
        await old
        await self.assert_new_store(store, db, root)
        assert uploads(root) == []

    @pytest.mark.asyncio
    async def test_previous_ingestion_ends_while_the_new_one_is_running(self, store, db, root, monkeypatch):
        extraction = GatedExtraction('old', 'new')
        old = await self.start(store, extraction, monkeypatch)
        await extraction.started[0].wait()

        new = await self.reingest(store, old)
        await extraction.started[1].wait()

        extraction.release[0].set()
        await old

        # the new ingestion is not affected
        assert (await store.get_config('acme')).status == RagStatus.RUNNING
        assert db.lists[RUNNING_RAG_KEY] == ['acme']
        assert store.get_ingestion_key('acme') in db.values
        assert not (root / 'faiss' / 'acme').exists()

        extraction.release[1].set()
        await new
        await self.assert_new_store(store, db, root)
        assert uploads(root) == []

    @pytest.mark.asyncio
    async def test_previous_ingestion_fails_after_the_new_one(self, store, db, root, monkeypatch):
        extraction = GatedExtraction(RuntimeError('Extraction failed'), 'new')
        old = await self.start(store, extraction, monkeypatch)
        await extraction.started[0].wait()

        new = await self.reingest(store, old)
        extraction.release[1].set()
        await new

        extraction.release[0].set()
        await old
        await self.assert_new_store(store, db, root)
        assert uploads(root) == []

    @pytest.mark.asyncio
    async def test_previous_ingestion_is_computing_embeddings(self, store, db, root, monkeypatch):
        extraction = GatedExtraction('old', 'new')
        extraction.release[0].set()
        extraction.release[1].set()

        embedding_started, embedding_release = asyncio.Event(), asyncio.Event()
        aembed_query = DeterministicFakeEmbedding.aembed_query

        async def gated_aembed_query(self, text):
            # the first thing done when creating a vector store, only the previous ingestion waits here
            if not embedding_started.is_set():
                embedding_started.set()
                await embedding_release.wait()

            return await aembed_query(self, text)

        monkeypatch.setattr(DeterministicFakeEmbedding, 'aembed_query', gated_aembed_query)

        old = await self.start(store, extraction, monkeypatch)
        await embedding_started.wait()

        new = await self.reingest(store, old)
        await new
        await self.assert_new_store(store, db, root)

        embedding_release.set()
        await old
        await self.assert_new_store(store, db, root)
        assert uploads(root) == []


class TestWorkflow:
    @pytest.mark.asyncio
    async def test_failure_is_reported(self, store, db, root, monkeypatch):
        monkeypatch.setattr(
            vector_store_module, 'extract_text', AsyncMock(side_effect=RuntimeError('Extraction failed'))
        )

        await store.ingest('acme', payload('doc.txt'))
        await wait_for_workflows(store)

        config = await store.get_config('acme')

        assert config.status == RagStatus.ERROR
        assert config.error == 'Extraction failed'
        assert db.lists[ERROR_RAG_KEY] == ['acme']
        assert db.lists[RUNNING_RAG_KEY] == []
        assert uploads(root) == []

    @pytest.mark.asyncio
    async def test_cleanup_runs_when_reporting_fails(self, store, db, root, monkeypatch):
        monkeypatch.setattr(
            vector_store_module, 'extract_text', AsyncMock(side_effect=RuntimeError('Extraction failed'))
        )
        monkeypatch.setattr(store, 'update_config', AsyncMock(side_effect=RuntimeError('Redis is gone')))

        await store.ingest('acme', payload('doc.txt'))
        await wait_for_workflows(store)

        assert db.lists[RUNNING_RAG_KEY] == []
        assert uploads(root) == []
