"""Call processing's request authentication and authorization.

Callers are other services. In production the service mesh (mTLS) is the
authentication, so every caller that reaches a non-public route is accepted as
a service; elsewhere it must present the passthrough secret.

Those routes are only for our own services: they take any voice agent's id, and
nothing here knows who may use which. So while namespaces are enforced, a mesh
caller has to be listed in ``NAMESPACE_PLATFORM_SERVICES``.
"""

from __future__ import annotations

from collections.abc import Collection

from authz_module import (
    ANONYMOUS,
    AccessDenied,
    AuthenticationError,
    AuthzProvider,
    Decision,
    Principal,
    install,
    load_provider,
    service_principal,
)
from authz_module.authn import (
    PASSTHROUGH_HEADER,
    XFCC_HEADER,
    passthrough_matches,
    peer_spiffe_id,
)
from authz_module.default import DefaultAuthorizer, DenyingResolver
from authz_module.enforcement import is_platform_service, refuse, serving_route
from authz_module.middleware import AuthzMiddleware
from common_module.log.logger import logger
from fastapi import status
from starlette.requests import HTTPConnection, Request

PUBLIC_PATHS = ('/docs', '/openapi.json', '/redoc')


class CallProcessingAuthenticator:
    def __init__(self, *, app_env: str | None, passthrough_secret: str | None):
        self.app_env = app_env or 'production'
        self.passthrough_secret = passthrough_secret or None

    async def authenticate(self, conn: HTTPConnection) -> Principal:
        if self.app_env == 'production':
            spiffe_id = peer_spiffe_id(conn.headers.get(XFCC_HEADER))
            return service_principal(
                'service-mesh',
                attributes={'spiffe_id': spiffe_id} if spiffe_id else None,
            )

        if not self.passthrough_secret:
            logger.warning('Passthrough not configured')
            raise AuthenticationError(
                'Passthrough not configured', status.HTTP_500_INTERNAL_SERVER_ERROR
            )

        passthrough = conn.headers.get(PASSTHROUGH_HEADER)
        if not passthrough:
            logger.warning('Missing X-Passthrough header')
            raise AuthenticationError('Missing X-Passthrough header')

        if not passthrough_matches(passthrough, self.passthrough_secret):
            logger.warning('Invalid X-Passthrough header')
            raise AuthenticationError('Invalid authentication credentials')

        return service_principal('passthrough')


def build_provider(*, app_env: str | None, passthrough_secret: str | None):
    default = AuthzProvider(
        authenticator=CallProcessingAuthenticator(
            app_env=app_env, passthrough_secret=passthrough_secret
        ),
        # No roles here: only PUBLIC and AUTHENTICATED rules are in use.
        authorizer=DefaultAuthorizer(DenyingResolver()),
    )
    provider = load_provider(service='call_processing', default=default)
    # Websocket routes are authorized by their dependency, outside the middleware.
    install(provider)
    return provider


class CallProcessingAuthMiddleware(AuthzMiddleware):
    def __init__(
        self,
        app,
        *,
        provider: AuthzProvider,
        platform_services: Collection[str] = (),
    ):
        super().__init__(
            app,
            provider=provider,
            public_paths=PUBLIC_PATHS,
            authenticate_undeclared=False,
        )
        self.platform_services = frozenset(platform_services)

    async def dispatch(self, request: Request, call_next):
        async def only_for_platform_services(request: Request):
            # Anonymous on public routes, which stay open to everyone.
            principal = getattr(request.state, 'principal', ANONYMOUS)
            if not principal.is_anonymous and not is_platform_service(
                principal, self.platform_services
            ):
                refusal = Decision.deny(
                    'Only Wavefront services may call this', status.HTTP_403_FORBIDDEN
                )
                try:
                    with serving_route(f'{request.method} {request.url.path}'):
                        refuse(AccessDenied(refusal), 'internal route')
                except AccessDenied as exc:
                    return self.render_error(exc.decision.status_code, str(exc))
            return await call_next(request)

        return await super().dispatch(request, only_for_platform_services)
