import pytest

from skynet.modules.ttt.rag.stores import s3


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setattr(s3, 'vector_store_path', '_vector_store_')
    monkeypatch.setattr(s3, 'vector_store_type', 'faiss')


class TestIsStoreFile:
    @pytest.mark.parametrize(
        'filename',
        [
            '_vector_store_/faiss/acme/index.faiss',
            '_vector_store_/faiss/acme/index.pkl',
            '_vector_store_/faiss/8x8.vc/index.pkl',
        ],
    )
    def test_valid(self, filename):
        assert s3.is_store_file(filename)

    @pytest.mark.parametrize(
        'filename',
        [
            None,
            '',
            '/etc/passwd',
            'index.pkl',
            '_vector_store_/faiss/acme/other.pkl',
            '_vector_store_/faiss/acme/temp/index.pkl',
            '_vector_store_/faiss/acme/../../../etc/passwd',
            '_vector_store_/faiss/../index.pkl',
            '_vector_store_/faiss/../uploads/index.pkl',
            '_vector_store_/faiss//index.pkl',
            '_vector_store_/uploads/tmpabc/index.pkl',
            '_vector_store_/other/acme/index.pkl',
            'other/_vector_store_/faiss/acme/index.pkl',
        ],
    )
    def test_invalid(self, filename):
        assert not s3.is_store_file(filename)


class TestHandleS3Upload:
    @pytest.fixture
    def rag_s3(self, mocker):
        rag_s3 = s3.RagS3.__new__(s3.RagS3)
        rag_s3.s3 = mocker.AsyncMock()

        return rag_s3

    @pytest.mark.asyncio
    async def test_downloads_store_files(self, rag_s3):
        await rag_s3.handleS3Upload(
            {'data': '{"filename": "_vector_store_/faiss/acme/index.pkl", "app_uuid": "another-instance"}'}
        )

        rag_s3.s3.download_file.assert_awaited_once_with('_vector_store_/faiss/acme/index.pkl')

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'filename',
        ['/etc/cron.d/job', '_vector_store_/faiss/acme/temp/index.pkl', '_vector_store_/uploads/tmpabc/index.pkl'],
    )
    async def test_ignores_unexpected_files(self, rag_s3, filename):
        await rag_s3.handleS3Upload({'data': f'{{"filename": "{filename}", "app_uuid": "another-instance"}}'})

        rag_s3.s3.download_file.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_ignores_own_uploads(self, rag_s3):
        await rag_s3.handleS3Upload(
            {'data': f'{{"filename": "_vector_store_/faiss/acme/index.pkl", "app_uuid": "{s3.app_uuid}"}}'}
        )

        rag_s3.s3.download_file.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_replicate_skips_invalid_ids(self, rag_s3, mocker, tmp_path, monkeypatch):
        monkeypatch.setattr(s3, 'db', mocker.AsyncMock(lrange=mocker.AsyncMock(return_value=['acme/temp', 'acme'])))

        def prefix(store_id):
            if '/' in store_id:
                raise ValueError('Invalid vector store id')

            return str(tmp_path / store_id)

        await rag_s3.replicate(prefix)

        downloaded = [call.args[0] for call in rag_s3.s3.download_file.await_args_list]
        assert downloaded == [str(tmp_path / 'acme' / 'index.faiss'), str(tmp_path / 'acme' / 'index.pkl')]
