"""Credential checks shared by every service's authenticator.

Pure functions over headers and configuration: no logging, no database, no
service settings. Each service decides which credentials it accepts, in what
order, and what it logs; these only answer whether a credential checks out.
"""

from authz_module.authn.bearer import bearer_token
from authz_module.authn.hmac_signature import (
    HMAC_TIMESTAMP_WINDOW_SECONDS,
    hmac_signature,
    hmac_signature_matches,
    hmac_timestamp_is_fresh,
)
from authz_module.authn.mtls import (
    XFCC_HEADER,
    allowed_spiffe_id,
    peer_spiffe_id,
    spiffe_namespace_prefixes,
)
from authz_module.authn.passthrough import PASSTHROUGH_HEADER, passthrough_matches
from authz_module.authn.secret_access import (
    grant_secret_access,
    has_secret_access,
    require_secret_access,
    revoke_secret_access,
)

__all__ = [
    'HMAC_TIMESTAMP_WINDOW_SECONDS',
    'PASSTHROUGH_HEADER',
    'XFCC_HEADER',
    'allowed_spiffe_id',
    'bearer_token',
    'grant_secret_access',
    'has_secret_access',
    'hmac_signature',
    'hmac_signature_matches',
    'hmac_timestamp_is_fresh',
    'passthrough_matches',
    'peer_spiffe_id',
    'require_secret_access',
    'revoke_secret_access',
    'spiffe_namespace_prefixes',
]
