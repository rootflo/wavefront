"""Opens encrypted request bodies before authentication runs.

Routes listed in the ``payload_encryption`` rules take their JSON body as a v1
envelope (see auth_module.services.payload_encryption_service). This replaces
the body with the decrypted JSON, so authentication, including the HMAC path
that reads ``nonce`` from the body, and every handler see plain JSON.

A pure ASGI middleware rather than BaseHTTPMiddleware: the body has to be
swapped in the ``receive`` channel the inner app reads from.
"""

from auth_module.auth_container import AuthContainer
from auth_module.services.payload_encryption_service import (
    InvalidStoredSettingsError,
    PayloadEncryptionError,
    PayloadEncryptionService,
)
from common_module.blocking_io import BlockingPoolBusyError, retry_after_seconds
from common_module.common_container import CommonContainer
from common_module.log.logger import logger
from common_module.middleware.request_id_middleware import get_current_request_id
from common_module.response_formatter import ResponseFormatter
from db_repo_module.cache.cache_manager import CacheUnavailableError
from dependency_injector.wiring import inject
from dependency_injector.wiring import Provide
from fastapi import status
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from user_management_module.constants.auth import RootfloHeaders

MAX_ENCRYPTED_BODY_BYTES = 10 * 1024 * 1024

# Requests without a body have nothing to encrypt, so a rule on a path never
# blocks reads of it.
BODYLESS_METHODS = frozenset({'GET', 'HEAD', 'OPTIONS'})

# Stays reachable when the stored rules are unreadable, so an admin can
# replace them instead of being locked out with everything else.
SETTINGS_ROUTE = '/floware/v1/developer/payload-encryption'


class _BodyTooLarge(Exception):
    pass


class _ClientDisconnected(Exception):
    pass


async def _read_body(receive: Receive, limit: int) -> bytes:
    chunks: list[bytes] = []
    size = 0
    while True:
        message = await receive()
        if message['type'] == 'http.disconnect':
            raise _ClientDisconnected()
        chunk = message.get('body', b'')
        size += len(chunk)
        if size > limit:
            raise _BodyTooLarge()
        chunks.append(chunk)
        if not message.get('more_body', False):
            return b''.join(chunks)


def _is_json(headers: Headers) -> bool:
    media_type = headers.get('content-type', '').split(';', 1)[0]
    return media_type.strip().lower() == 'application/json'


class PayloadEncryptionMiddleware:
    def __init__(self, app: ASGIApp, *, max_body_bytes: int = MAX_ENCRYPTED_BODY_BYTES):
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope['type'] != 'http' or scope['method'] in BODYLESS_METHODS:
            await self.app(scope, receive, send)
            return
        await self._handle(scope, receive, send)

    @inject
    async def _handle(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        service: PayloadEncryptionService = Provide[
            AuthContainer.payload_encryption_service
        ],
        response_formatter: ResponseFormatter = Provide[
            CommonContainer.response_formatter
        ],
    ) -> None:
        method = scope['method']
        path = scope['path']
        headers = Headers(scope=scope)
        client_key = headers.get(RootfloHeaders.CLIENT_KEY)

        def reject(status_code: int, message: str, reason: str, **extra_headers):
            # client_key is an identifier, not a secret; the body is never logged.
            logger.warning(
                f'Encrypted payload rejected on {method} {path!r}: {reason}, '
                f'client_key={client_key} [Request ID: {get_current_request_id()}]'
            )
            return JSONResponse(
                status_code=status_code,
                headers=extra_headers or None,
                content=response_formatter.buildErrorResponse(message),
            )

        try:
            settings = await service.get_settings()
        except InvalidStoredSettingsError as exc:
            if path == SETTINGS_ROUTE:
                await self.app(scope, receive, send)
                return
            logger.error(f'Stored payload_encryption rules are invalid: {exc}')
            response = reject(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                'The service is temporarily unavailable. Please try again shortly.',
                'invalid stored rules',
            )
            await response(scope, receive, send)
            return

        allowed_keys = settings.allowed_keys(path)
        if allowed_keys is None:
            await self.app(scope, receive, send)
            return

        response = None
        plaintext = b''
        if not _is_json(headers):
            response = reject(
                status.HTTP_400_BAD_REQUEST,
                'Invalid encrypted payload',
                'content-type is not application/json',
            )
        else:
            try:
                declared = int(headers.get('content-length', '0'))
            except ValueError:
                declared = 0
            try:
                if declared > self.max_body_bytes:
                    raise _BodyTooLarge()
                body = await _read_body(receive, self.max_body_bytes)
                plaintext = await service.decrypt_request(
                    method=method,
                    path=path,
                    client_key=client_key,
                    timestamp=headers.get(RootfloHeaders.TIMESTAMP),
                    allowed_keys=allowed_keys,
                    body=body,
                )
            except _ClientDisconnected:
                return
            except _BodyTooLarge:
                response = reject(
                    status.HTTP_413_CONTENT_TOO_LARGE,
                    'Request body is too large',
                    'body over the size limit',
                )
            except PayloadEncryptionError as exc:
                response = reject(exc.status_code, exc.message, exc.reason)
            except CacheUnavailableError:
                # Without Redis a replay cannot be detected: fail closed.
                response = reject(
                    status.HTTP_503_SERVICE_UNAVAILABLE,
                    'The service is temporarily unavailable. Please try again shortly.',
                    'replay cache unavailable',
                    **{'Retry-After': '5'},
                )
            except BlockingPoolBusyError:
                response = reject(
                    status.HTTP_503_SERVICE_UNAVAILABLE,
                    'The server is busy. Please try again shortly.',
                    'blocking pool busy',
                    **{'Retry-After': str(retry_after_seconds())},
                )

        if response is not None:
            await response(scope, receive, send)
            return

        await self.app(*_with_body(scope, receive, plaintext), send)


def _with_body(scope: Scope, receive: Receive, body: bytes) -> tuple[Scope, Receive]:
    """A scope and receive channel that carry ``body`` instead of the original."""
    headers = [
        (name, value)
        for name, value in scope['headers']
        if name not in (b'content-length', b'transfer-encoding')
    ]
    headers.append((b'content-length', str(len(body)).encode('latin-1')))
    # Shallow copy: scope['state'] stays the same dict, so request.state set
    # further in (session, request id) is still shared.
    scope = {**scope, 'headers': headers}

    delivered = False

    async def receive_body() -> Message:
        nonlocal delivered
        if not delivered:
            delivered = True
            return {'type': 'http.request', 'body': body, 'more_body': False}
        # After the body, defer to the client's channel so disconnects still
        # reach streaming responses.
        return await receive()

    return scope, receive_body
