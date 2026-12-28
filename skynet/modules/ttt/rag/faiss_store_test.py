import os
from unittest.mock import patch

import pytest
from langchain_core.documents import Document
from langchain_core.embeddings import DeterministicFakeEmbedding

# Importing the vector store instantiates the embeddings model, avoid downloading it.
with patch('langchain_huggingface.HuggingFaceEmbeddings'):
    from skynet.modules.ttt.rag.stores import faiss as faiss_store
    from skynet.modules.ttt.rag.stores.faiss import FAISSVectorStore

EMBEDDING_SIZE = 16


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(faiss_store, 'vector_store_path', str(tmp_path))

    return tmp_path


@pytest.fixture
def store(root):
    store = FAISSVectorStore()
    store.embedding = DeterministicFakeEmbedding(size=EMBEDDING_SIZE)

    return store


class TestFAISSVectorStore:
    @pytest.mark.asyncio
    async def test_create_and_get(self, store, root):
        documents = [
            Document(page_content='Jitsi is a video conferencing platform', metadata={'source': 'jitsi.txt'}),
            Document(page_content='Skynet is the AI core of Jitsi', metadata={'source': 'skynet.txt'}),
        ]

        await store.save('acme', await store.create('acme', documents))

        assert sorted(os.listdir(root / 'faiss' / 'acme')) == ['index.faiss', 'index.pkl']

        loaded = await store.get('acme')
        results = await loaded.asimilarity_search('Skynet is the AI core of Jitsi', k=2)

        assert results[0].page_content == 'Skynet is the AI core of Jitsi'
        assert results[0].metadata == {'source': 'skynet.txt'}
        assert {doc.page_content for doc in results} == {doc.page_content for doc in documents}

    @pytest.mark.asyncio
    async def test_get_missing_store(self, store):
        assert await store.get('acme') is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize('store_id', ['acme/temp', '../faiss/acme', 'acme/../acme', None, ''])
    async def test_get_rejects_invalid_ids(self, store, store_id):
        await store.save('acme', await store.create('acme', [Document(page_content='hello')]))

        assert await store.get(store_id) is None

    @pytest.mark.parametrize('store_id', ['acme/temp', '../acme', '..', '', None])
    def test_get_vector_store_path_rejects_invalid_ids(self, store, store_id):
        with pytest.raises(ValueError, match='Invalid vector store id'):
            store.get_vector_store_path(store_id)

    @pytest.mark.asyncio
    async def test_save_rejects_invalid_ids(self, store, root):
        vector_store = await store.create('acme', [Document(page_content='hello')])

        with pytest.raises(ValueError, match='Invalid vector store id'):
            await store.save('acme/temp', vector_store)

        assert not (root / 'faiss').exists()
