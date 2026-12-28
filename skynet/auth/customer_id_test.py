from types import SimpleNamespace

import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient

from skynet.auth.customer_id import CustomerId
from skynet.utils import get_customer_id, is_valid_customer_id


def make_request(query_cid=None, jwt=None):
    state = SimpleNamespace(decoded_jwt=jwt) if jwt is not None else SimpleNamespace()
    query_params = {'customerId': query_cid} if query_cid is not None else {}

    return SimpleNamespace(query_params=query_params, state=state)


class TestIsValidCustomerId:
    @pytest.mark.parametrize(
        'customer_id',
        [
            '8x8',
            '8x8.vc',
            '001a600000XL9DgAAL',
            'f2f48593010e45fcbf1eb4f05abff4b5',
            '252509770621135977884589294032',
            'vpaas-magic-cookie-f2f48593010e45fcbf1eb4f05abff4b5',
            'a_b-c.d',
            'a' * 128,
        ],
    )
    def test_valid(self, customer_id):
        assert is_valid_customer_id(customer_id)

    @pytest.mark.parametrize(
        'customer_id',
        [
            None,
            123,
            '',
            '.',
            '..',
            '.hidden',
            '-leading-dash',
            'acme/temp',
            'acme%2Ftemp',
            '../acme',
            'acme\\temp',
            'acme:OPENAI',
            'acme temp',
            'acme\n',
            'acme\x00',
            'a' * 129,
        ],
    )
    def test_invalid(self, customer_id):
        assert not is_valid_customer_id(customer_id)


class TestGetCustomerId:
    def test_no_customer_id(self):
        assert get_customer_id(make_request()) is None

    def test_from_jwt_cid(self):
        assert get_customer_id(make_request(jwt={'cid': 'acme'})) == 'acme'

    def test_from_jwt_group(self):
        assert get_customer_id(make_request(jwt={'context': {'group': 'acme'}})) == 'acme'

    @pytest.mark.parametrize('jwt', [{'cid': ''}, {'context': {'group': ''}}, {'cid': '', 'context': {'group': ''}}])
    def test_empty_customer_id_is_no_customer_id(self, jwt):
        assert get_customer_id(make_request(jwt=jwt)) is None
        assert get_customer_id(make_request(query_cid='', jwt=jwt)) is None

    def test_query_param_takes_precedence(self):
        assert get_customer_id(make_request(query_cid='other', jwt={'cid': 'acme'})) == 'other'

    @pytest.mark.parametrize('customer_id', ['acme/temp', '../acme', 'acme/../../etc'])
    def test_invalid_query_param_is_rejected(self, customer_id):
        with pytest.raises(HTTPException) as exc_info:
            get_customer_id(make_request(query_cid=customer_id, jwt={'cid': 'acme'}))

        assert exc_info.value.status_code == 400

    def test_invalid_jwt_customer_id_is_rejected(self):
        with pytest.raises(HTTPException) as exc_info:
            get_customer_id(make_request(jwt={'context': {'group': 'acme/temp'}}))

        assert exc_info.value.status_code == 400


class TestCustomerIdDependency:
    @pytest.fixture
    def client(self):
        app = FastAPI()

        @app.get('/rag')
        async def rag(customer_id=Depends(CustomerId())):
            return customer_id

        return TestClient(app)

    @pytest.mark.parametrize('customer_id', ['acme', '8x8.vc'])
    def test_valid_customer_id(self, client, customer_id):
        response = client.get('/rag', params={'customerId': customer_id})

        assert response.status_code == 200
        assert response.json() == customer_id

    @pytest.mark.parametrize('query', ['customerId=acme%2Ftemp', 'customerId=acme/temp', 'customerId=..%2F..%2Fetc'])
    def test_invalid_customer_id(self, client, query):
        assert client.get(f'/rag?{query}').status_code == 400

    def test_missing_customer_id(self, client):
        assert client.get('/rag').status_code == 422
