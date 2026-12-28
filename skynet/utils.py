import re
from typing import Optional

import uvicorn
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware

from skynet.auth.bearer import JWTBearer
from skynet.env import (
    bypass_auth,
    listen_ip,
    ws_max_ping_interval,
    ws_max_ping_timeout,
    ws_max_queue_size,
    ws_max_size_bytes,
)
from skynet.logs import get_logger, uvicorn_log_config

log = get_logger(__name__)

# Customer ids are used to build file system paths and storage keys, so only a conservative set of characters
# is accepted. In particular, path separators are never allowed.
CUSTOMER_ID_PATTERN = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}')


def is_valid_customer_id(customer_id) -> bool:
    return isinstance(customer_id, str) and CUSTOMER_ID_PATTERN.fullmatch(customer_id) is not None


def create_app(**kwargs):
    app = FastAPI(**kwargs)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=['*'],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    return app


dependencies = [] if bypass_auth else [Depends(JWTBearer())]
responses = (
    {}
    if bypass_auth
    else {401: {"description": "Invalid or expired token"}, 403: {"description": "Not enough permissions"}}
)


def get_router() -> APIRouter:
    return APIRouter(dependencies=dependencies, responses=responses)


async def create_webserver(app, port):
    server_config = uvicorn.Config(
        app,
        host=listen_ip,
        port=port,
        log_config=uvicorn_log_config,
        ws_max_size=ws_max_size_bytes,
        ws_ping_interval=ws_max_ping_interval,
        ws_ping_timeout=ws_max_ping_timeout,
        ws_max_queue=ws_max_queue_size,
    )
    server = uvicorn.Server(server_config)
    await server.serve()


def get_app_id(request: Request) -> str:
    return request.state.decoded_jwt.get('appId') if hasattr(request.state, 'decoded_jwt') else None


def get_customer_id(request: Request) -> Optional[str]:
    query_cid = request.query_params.get('customerId')
    jwt_cid = None

    if hasattr(request.state, 'decoded_jwt'):
        jwt = request.state.decoded_jwt
        jwt_cid = jwt.get('cid') or jwt.get('context', {}).get('group')

        if query_cid and jwt_cid and query_cid != jwt_cid:
            log.warning(
                f'Customer ID mismatch: query param "{query_cid}" differs from JWT "{jwt_cid}" (kid: {get_app_id(request)})'
            )

    customer_id = query_cid or jwt_cid or None

    if customer_id is not None and not is_valid_customer_id(customer_id):
        log.warning(f'Rejecting invalid customer ID {str(customer_id)[:200]!r} (kid: {get_app_id(request)})')

        raise HTTPException(status_code=400, detail='Invalid customer ID.')

    return customer_id
