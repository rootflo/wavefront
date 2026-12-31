"""HTTP exception handlers for the floware FastAPI app."""

import math

from common_module.blocking_io import BlockingPoolBusyError, retry_after_seconds
from common_module.errors import MovedMeanwhile, ResourceNotFound
from common_module.log.logger import logger
from common_module.middleware.request_id_middleware import get_current_request_id
from common_module.response_formatter import ResponseFormatter
from common_module.security.public_key_cache import PublicKeyUnavailableError
from common_module.telemetry import record_exception_on_span
from authz_module import AccessDenied
from datasource.executor import DatasourceBusyError, limits
from db_repo_module.cache.cache_manager import CacheUnavailableError
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from flo_ai.llm.guarded_llm import GuardrailBlocked
from namespaces_module.errors import InvalidNamespaceNameError, NamespaceNotFoundError


def register_exception_handlers(app: FastAPI, *, is_dev: bool) -> None:
    @app.exception_handler(DatasourceBusyError)
    async def datasource_busy_handler(request: Request, exc: DatasourceBusyError):
        """Every datasource thread on this worker is busy: overload, not a bug.

        503 with Retry-After so clients back off and retry, and a warning rather
        than a traceback, since the cause is a slow datasource, not this code.
        """
        request_id = getattr(request.state, 'request_id', get_current_request_id())
        logger.warning(
            f'Datasource busy on {request.method} {request.url.path!r} '
            f'[Request ID: {request_id}]: {exc}'
        )
        return JSONResponse(
            status_code=503,
            # Whole seconds, as HTTP requires; rounded up so 2.5 s waits 3.
            headers={
                'Retry-After': str(max(1, math.ceil(limits().queue_wait_seconds)))
            },
            content=ResponseFormatter().buildErrorResponse(
                error='The datasource is busy. Please try again shortly.'
            ),
        )

    @app.exception_handler(BlockingPoolBusyError)
    async def blocking_pool_busy_handler(request: Request, exc: BlockingPoolBusyError):
        """A blocking-I/O pool (KMS, storage, CPU) is full: overload, not a bug.

        Same shape as the datasource handler above: 503 with Retry-After and a
        warning, no traceback.
        """
        request_id = getattr(request.state, 'request_id', get_current_request_id())
        logger.warning(
            f'{exc.pool} pool busy on {request.method} {request.url.path!r} '
            f'[Request ID: {request_id}]: {exc}'
        )
        return JSONResponse(
            status_code=503,
            headers={'Retry-After': str(retry_after_seconds())},
            content=ResponseFormatter().buildErrorResponse(
                error='The server is busy. Please try again shortly.'
            ),
        )

    @app.exception_handler(CacheUnavailableError)
    async def cache_unavailable_handler(request: Request, exc: CacheUnavailableError):
        """Redis is down on a path that must not skip it (logout, revoking old
        sessions at login). The failure is fast and temporary, so a 503."""
        request_id = getattr(request.state, 'request_id', get_current_request_id())
        logger.warning(
            f'Cache unavailable on {request.method} {request.url.path!r} '
            f'[Request ID: {request_id}]: {exc}'
        )
        return JSONResponse(
            status_code=503,
            headers={'Retry-After': '5'},
            content=ResponseFormatter().buildErrorResponse(
                error='The service is temporarily unavailable. Please try again shortly.'
            ),
        )

    @app.exception_handler(PublicKeyUnavailableError)
    async def public_key_unavailable_handler(
        request: Request, exc: PublicKeyUnavailableError
    ):
        """KMS is down while verifying a token outside the auth middleware (for
        example a password-reset link). The token may be valid: 503, not 401."""
        request_id = getattr(request.state, 'request_id', get_current_request_id())
        logger.error(
            f'Token key unavailable on {request.method} {request.url.path} '
            f'[Request ID: {request_id}]: {exc}'
        )
        return JSONResponse(
            status_code=503,
            headers={'Retry-After': str(retry_after_seconds())},
            content=ResponseFormatter().buildErrorResponse(
                error='Authentication is temporarily unavailable. Please try again shortly.'
            ),
        )

    @app.exception_handler(GuardrailBlocked)
    async def guardrail_blocked_handler(request: Request, exc: GuardrailBlocked):
        """Turn a policy block into a plain error response.

        A block is the guardrail working, not the server failing. Left to the
        catch-all below, it arrives as an unhandled exception: a ~100-frame
        traceback logged twice — once by that handler's ``exc_info``, then again
        by uvicorn, because Starlette re-raises whatever reaches its 500 handler
        — for an outcome whose whole explanation fits on one line.

        Which adapter fired, on which finding, under which policy version goes to
        the log only. The response carries the decision's own caller message,
        which deliberately names none of that: telling whoever tripped a check
        exactly which check they tripped is a map of how to phrase the next
        attempt.
        """
        request_id = getattr(request.state, 'request_id', get_current_request_id())
        detail = exc.decision.operator_summary() if exc.decision else str(exc)

        # A content block is the control doing its job. A block because a check
        # could not run - provider down with FAIL_CLOSED, or a policy naming an
        # adapter that is not registered - is rejecting legitimate traffic until
        # someone intervenes, and stays at error level so alerting still sees it.
        emit = (
            logger.error
            if exc.decision is not None and exc.decision.blocked_by_failure
            else logger.warning
        )
        emit(
            f'Guardrail blocked {request.method} {request.url.path!r} '
            f'[Request ID: {request_id}]: {detail}'
        )

        return JSONResponse(
            status_code=500,
            content=ResponseFormatter().buildErrorResponse(error=str(exc)),
        )

    @app.exception_handler(InvalidNamespaceNameError)
    async def invalid_namespace_name_handler(
        request: Request, exc: InvalidNamespaceNameError
    ):
        """The caller asked for a new namespace that may not be created. Here
        because several create routes (agents, workflows, chatbots) can raise it."""
        return JSONResponse(
            status_code=400,
            content=ResponseFormatter().buildErrorResponse(error=str(exc)),
        )

    @app.exception_handler(NamespaceNotFoundError)
    @app.exception_handler(ResourceNotFound)
    async def resource_not_found_handler(request: Request, exc: Exception):
        """Named by the caller, and missing or not visible to them."""
        return JSONResponse(
            status_code=404,
            content=ResponseFormatter().buildErrorResponse(error=str(exc)),
        )

    @app.exception_handler(MovedMeanwhile)
    async def moved_meanwhile_handler(request: Request, exc: MovedMeanwhile):
        """A save that a move between namespaces overtook."""
        return JSONResponse(
            status_code=409,
            content=ResponseFormatter().buildErrorResponse(error=str(exc)),
        )

    @app.exception_handler(AccessDenied)
    async def access_denied_handler(request: Request, exc: AccessDenied):
        """A refusal from an authorization check made inside a handler or hook."""
        request_id = getattr(request.state, 'request_id', get_current_request_id())
        logger.warning(
            f'Access denied for {request.method} {request.url.path}'
            f' ({exc.action or "unspecified action"}): {exc} [Request ID: {request_id}]'
        )
        return JSONResponse(
            status_code=exc.decision.status_code or 403,
            content=ResponseFormatter().buildErrorResponse(
                error=exc.decision.reason or 'Access denied'
            ),
        )

    @app.exception_handler(Exception)
    async def global_exception_handler(request: Request, exc: Exception):
        # Skip HTTPExceptions (they're handled by FastAPI)
        if isinstance(exc, HTTPException):
            raise exc

        # This handler swallows the exception and returns a 500 without re-raising,
        # so it never reaches the OTel ASGI middleware's own exception recording -
        # the SERVER span would otherwise be marked as a success. Record it here.
        record_exception_on_span(exc)

        error_message = (
            'An unexpected error has occurred while performing this action, '
            'please try again'
        )
        if is_dev:
            error_message += f' - {str(exc)}'

        request_id = getattr(request.state, 'request_id', get_current_request_id())
        logger.error(
            f'Error in API call [Request ID: {request_id}]: {exc}', exc_info=True
        )

        exception_response_formatter = ResponseFormatter()
        return JSONResponse(
            status_code=500,
            content=exception_response_formatter.buildErrorResponse(
                error=error_message
            ),
        )
