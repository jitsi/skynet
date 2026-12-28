import asyncio
import json
import os

from skynet.env import app_uuid, vector_store_path, vector_store_type
from skynet.logs import get_logger
from skynet.modules.ttt.persistence import db
from skynet.modules.ttt.rag.constants import STORED_RAG_KEY
from skynet.modules.ttt.s3 import S3
from skynet.utils import is_valid_customer_id

log = get_logger(__name__)

filenames = dict(
    faiss=['index.faiss', 'index.pkl'],
)


def is_store_file(filename) -> bool:
    """
    Check that the given path is a persisted vector store file: <vector_store_path>/<type>/<store_id>/<file>.
    """

    if not isinstance(filename, str):
        return False

    root = f'{vector_store_path}/{vector_store_type}/'

    if not filename.startswith(root):
        return False

    parts = filename[len(root) :].split('/')

    return len(parts) == 2 and is_valid_customer_id(parts[0]) and parts[1] in filenames[vector_store_type]


async def files_aiter():
    for filename in filenames[vector_store_type]:
        yield filename


class RagS3:
    def __init__(self):
        self.s3 = S3()
        self.listen_task = None

    async def cleanup(self):
        if self.listen_task:
            self.listen_task.cancel()

    async def listen(self):
        pubsub = db.db.pubsub()
        await pubsub.subscribe(**{'s3-upload': self.handleS3Upload})
        self.listen_task = asyncio.create_task(pubsub.run())

    async def replicate(self, prefix_function: callable):
        stored_keys = await db.lrange(STORED_RAG_KEY, 0, -1)

        for key in stored_keys:
            try:
                folder = prefix_function(key)
            except ValueError:
                log.warning(f'Skipping replication of vector store with invalid id {key!r}')
                continue

            os.makedirs(folder, exist_ok=True)

            async for filename in files_aiter():
                await self.s3.download_file(f'{folder}/{filename}')

    async def upload(self, folder):
        async for name in files_aiter():
            filename = f'{folder}/{name}'
            await self.s3.upload_file(filename)
            await db.db.publish('s3-upload', json.dumps({'filename': filename, 'app_uuid': app_uuid}))

    async def delete(self, folder):
        async for filename in files_aiter():
            await self.s3.delete_file(f'{folder}/{filename}')

    async def handleS3Upload(self, message):
        message = json.loads(message['data'])
        filename = message.get('filename')
        uuid = message.get('app_uuid')

        if uuid == app_uuid:
            return

        if not is_store_file(filename):
            log.warning(f'Ignoring S3 upload notification for unexpected file {str(filename)[:200]!r}')
            return

        await self.s3.download_file(filename)


__all__ = ['RagS3']
