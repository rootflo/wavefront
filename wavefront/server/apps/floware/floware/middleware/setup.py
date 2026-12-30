from collections.abc import Sequence
from typing import Any, cast

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware import _MiddlewareFactory
from starlette.middleware.gzip import GZipMiddleware

from common_module.error_reporting import ErrorReportingContextMiddleware
from common_module.middleware.request_id_middleware import RequestIdMiddleware
from common_module.middleware.security_headers import SecurityHeadersMiddleware
from common_module.runtime_settings import RuntimeSettings
from common_module.telemetry import BaggageMiddleware, instrument_fastapi
from floware.middleware.payload_encryption import PayloadEncryptionMiddleware
from floware.authorization import RequireAuthMiddleware
from floware.authorization.namespace_scope import (
    NamespaceScopeMiddleware,
    find_scope,
    warn_without_platform_services,
)


def _middleware(cls: type[Any]) -> _MiddlewareFactory[Any]:
    return cast(_MiddlewareFactory[Any], cls)


def add_middlewares(
    app: FastAPI,
    *,
    runtime: RuntimeSettings,
    hmac_routes: Sequence[str],
    mtls_allowed_namespaces: Sequence[str],
    platform_services: Sequence[str] = (),
) -> None:
    warn_without_platform_services(mtls_allowed_namespaces, platform_services)
    # Order matters: last added runs first on incoming requests, so execution
    # order (outer -> inner) here is:
    #   OTel -> GZip -> CORS -> SecurityHeaders -> RequestId -> PayloadEncryption
    #     -> RequireAuth -> NamespaceScope -> ErrorReportingContext -> Baggage
    # PayloadEncryption runs before RequireAuth because HMAC auth may read the
    # nonce from the JSON body, which must already be decrypted. RequestId is
    # outside both so their logs and error responses carry the request id.
    # BaggageMiddleware and ErrorReportingContextMiddleware are added first
    # (innermost) so they run after RequireAuthMiddleware has set
    # request.state.principal and RequestIdMiddleware has set the request-id
    # context var.
    app.add_middleware(_middleware(BaggageMiddleware))
    app.add_middleware(_middleware(ErrorReportingContextMiddleware))
    # Directly inside RequireAuth: it needs the principal.
    app.add_middleware(
        _middleware(NamespaceScopeMiddleware), platform_services=platform_services
    )
    app.add_middleware(
        _middleware(RequireAuthMiddleware),
        app_env=runtime.app_env,
        passthrough_secret=runtime.passthrough_secret,
        hmac_routes=hmac_routes,
        mtls_allowed_namespaces=mtls_allowed_namespaces,
        find_scope=find_scope,
    )
    app.add_middleware(_middleware(PayloadEncryptionMiddleware))
    app.add_middleware(_middleware(RequestIdMiddleware))
    # Serves a strict default-src 'none' CSP on API responses and a docs-only
    # relaxed policy on /docs and /redoc when APP_ENV=dev, so Swagger UI works
    # without loosening anything in production.
    app.add_middleware(
        _middleware(SecurityHeadersMiddleware), environment=runtime.app_env
    )

    app.add_middleware(
        _middleware(CORSMiddleware),
        allow_origins=list(runtime.allowed_origins),
        allow_credentials=True,
        allow_methods=['GET', 'POST', 'PUT', 'DELETE', 'PATCH', 'OPTIONS'],
        allow_headers=['*'],
        expose_headers=[
            'X-Content-Type-Options',
            'X-XSS-Protection',
            'X-Frame-Options',
            'Referrer-Policy',
            'Content-Security-Policy',
            'Pragma',
            'Expires',
            'Strict-Transport-Security',
            'Cache-Control',
        ],
    )

    # Skips text/event-stream by default, so SSE is never buffered.
    app.add_middleware(_middleware(GZipMiddleware), compresslevel=6)

    # Instrumenting last makes the OTel ASGI middleware the outermost layer, so
    # the SERVER span wraps CORS, security headers and auth rather than starting
    # after them. This is the sole source of HTTP spans and metrics for this app.
    instrument_fastapi(app)
