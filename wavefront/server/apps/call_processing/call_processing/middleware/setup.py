from collections.abc import Sequence
from typing import Any, cast

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware import _MiddlewareFactory

from call_processing.authorization import (
    CallProcessingAuthMiddleware,
    build_provider,
)
from common_module.middleware.security_headers import SecurityHeadersMiddleware


def _middleware(cls: type[Any]) -> _MiddlewareFactory[Any]:
    return cast(_MiddlewareFactory[Any], cls)


def add_middlewares(
    app: FastAPI,
    allowed_origins: Sequence[str],
    environment: str,
    *,
    passthrough_secret: str | None = None,
    platform_services: Sequence[str] = (),
) -> None:
    # Innermost: authorization runs after CORS and the security headers.
    app.add_middleware(
        _middleware(CallProcessingAuthMiddleware),
        provider=build_provider(
            app_env=environment, passthrough_secret=passthrough_secret
        ),
        platform_services=platform_services,
    )
    # Strict default-src 'none' CSP plus the rest of the security headers; /docs
    # and /redoc get their own relaxed policy when APP_ENV=dev.
    app.add_middleware(_middleware(SecurityHeadersMiddleware), environment=environment)

    app.add_middleware(
        _middleware(CORSMiddleware),
        allow_origins=list(allowed_origins),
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
