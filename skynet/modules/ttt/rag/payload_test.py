import io
from typing import Annotated

import pytest
from fastapi import FastAPI, Form, UploadFile
from fastapi.testclient import TestClient
from pydantic import ValidationError

from skynet.modules.ttt.assistant.v1.models import RagPayload


def upload(filename):
    return UploadFile(file=io.BytesIO(b'content'), filename=filename)


class TestRagPayloadFiles:
    @pytest.mark.parametrize('filename', ['doc.pdf', 'doc.txt', 'docs.zip', 'index.txt'])
    def test_supported_files(self, filename):
        assert [f.filename for f in RagPayload(files=[upload(filename)]).files] == [filename]

    @pytest.mark.parametrize('filename', ['index.pkl', 'index.faiss', 'index.json', 'script.py', 'noextension'])
    def test_unsupported_files(self, filename):
        with pytest.raises(ValidationError, match='Unsupported file type'):
            RagPayload(files=[upload('doc.txt'), upload(filename)])

    @pytest.mark.parametrize('filename', ['../doc.txt', 'folder/doc.txt', '/tmp/doc.txt', 'folder\\doc.txt'])
    def test_file_names_must_not_be_paths(self, filename):
        with pytest.raises(ValidationError, match='Invalid file name'):
            RagPayload(files=[upload(filename)])

    def test_files_without_name_are_ignored(self):
        assert RagPayload(files=[upload('')]).files == []

    def test_unsupported_upload_is_a_client_error(self):
        app = FastAPI()

        @app.post('/rag')
        async def create(payload: Annotated[RagPayload, Form()]):
            return [f.filename for f in payload.files]

        client = TestClient(app)

        response = client.post('/rag', files=[('files', ('doc.txt', b'content'))])
        assert response.status_code == 200
        assert response.json() == ['doc.txt']

        response = client.post('/rag', files=[('files', ('doc.txt', b'content')), ('files', ('index.pkl', b'content'))])
        assert response.status_code == 422

        response = client.post('/rag', files=[('files', ('../doc.txt', b'content'))])
        assert response.status_code == 422
