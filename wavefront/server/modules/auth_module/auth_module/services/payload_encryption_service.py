"""On-demand encryption of request payloads, keyed by the HMAC client keys.

Selected routes require the JSON body to arrive as a v1 envelope,
``{"payload": "v1.<iv>.<ciphertext>"}``, sealed with AES-256-GCM under a key
derived from an HMAC client secret. Which routes, and which client keys may be
used on each, is a rule list stored in the ``config`` table under
``payload_encryption``. Floware's PayloadEncryptionMiddleware opens the envelope
before authentication runs, so every handler sees plain JSON.

The derivation, AAD and envelope format are the client contract documented in
documentation/wavefront/payload-encryption.mdx. Changing any of them breaks
every integrated client: add a v2 instead.
"""

import base64
import binascii
import json
import re
import time
from dataclasses import dataclass
from typing import Any, Literal, Optional

from common_module.blocking_io import Pool, run_in_pool
from common_module.log.logger import logger
from common_module.security.secret_cipher import SecretCipher
from common_module.utils.route_matching import matches_any_route
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from db_repo_module.cache.cache_manager import CacheManager
from db_repo_module.models.auth_secrets import AuthSecrets
from db_repo_module.models.config import Config
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

CONFIG_KEY = 'payload_encryption'

ENVELOPE_VERSION = 'v1'
HKDF_INFO = b'wavefront/payload-encryption/v1'
KEY_BYTES = 32
IV_BYTES = 12
TAG_BYTES = 16

# Same window as HMAC signatures. A sealed request is single-use: its IV is
# remembered for as long as its timestamp would still be accepted.
TIMESTAMP_WINDOW_SECONDS = 300
REPLAY_TTL_SECONDS = 300

# Rules change rarely and are read on every request. Each worker keeps its own
# copy: a write clears the writer's copy at once, the others within the TTL.
SETTINGS_CACHE_SECONDS = 30
# Saves a database read and a KMS reveal per request. Deleting a key clears it
# on the worker that served the delete; the others drop it within the TTL.
DERIVED_KEY_CACHE_SECONDS = 60

# AES-GCM and a JSON parse of a small body take microseconds, so they run on
# the event loop. Larger bodies go to the CPU pool.
INLINE_CRYPTO_BYTES = 256 * 1024

MAX_RULES = 200
MAX_KEYS_PER_RULE = 50

_TIMESTAMP = re.compile(r'^[0-9]{1,12}$')
_BASE64URL = re.compile(r'^[A-Za-z0-9_-]+={0,2}$')


class PayloadEncryptionError(Exception):
    """A request that must be encrypted was not acceptable.

    ``message`` goes to the caller and is deliberately generic; ``reason`` is
    for the log only. Neither ever carries plaintext or key material.
    """

    def __init__(self, status_code: int, message: str, reason: str):
        super().__init__(reason)
        self.status_code = status_code
        self.message = message
        self.reason = reason


class PayloadEncryptionRule(BaseModel):
    model_config = ConfigDict(extra='forbid')

    path: str = Field(min_length=1, max_length=512)
    action: Literal['allow', 'deny']
    client_keys: list[str] = Field(default_factory=list, max_length=MAX_KEYS_PER_RULE)

    @field_validator('path')
    @classmethod
    def _path_is_absolute(cls, path: str) -> str:
        if not path.startswith('/') or any(c.isspace() for c in path):
            raise ValueError("path must start with '/' and contain no whitespace")
        return path

    @field_validator('client_keys')
    @classmethod
    def _dedupe(cls, client_keys: list[str]) -> list[str]:
        return list(dict.fromkeys(client_keys))

    @model_validator(mode='after')
    def _keys_match_action(self) -> 'PayloadEncryptionRule':
        # A deny rule switches encryption off for the path for every key, so a
        # key list on it would only suggest a per-key meaning it does not have.
        if self.action == 'allow' and not self.client_keys:
            raise ValueError('an allow rule needs at least one client key')
        if self.action == 'deny' and self.client_keys:
            raise ValueError('a deny rule applies to every key; omit client_keys')
        return self


class PayloadEncryptionSettings(BaseModel):
    model_config = ConfigDict(extra='forbid')

    rules: list[PayloadEncryptionRule] = Field(
        default_factory=list, max_length=MAX_RULES
    )

    def allowed_keys(self, path: str) -> Optional[frozenset[str]]:
        """The client keys that may seal a request to ``path``.

        None when the path does not require encryption: no allow rule matches
        it, or a deny rule does (deny wins).
        """
        allowed: set[str] = set()
        matched = False
        for rule in self.rules:
            if not matches_any_route(path, [rule.path]):
                continue
            if rule.action == 'deny':
                return None
            matched = True
            allowed.update(rule.client_keys)
        return frozenset(allowed) if matched else None

    def paths_using(self, client_key: str) -> list[str]:
        return [rule.path for rule in self.rules if client_key in rule.client_keys]


def derive_key(client_secret: str, client_key: str) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=KEY_BYTES,
        salt=client_key.encode('utf-8'),
        info=HKDF_INFO,
    ).derive(client_secret.encode('utf-8'))


def build_aad(method: str, path: str, timestamp: str, client_key: str) -> bytes:
    return (
        f'{ENVELOPE_VERSION}:{method.upper()}:{path}:{timestamp}:{client_key}'.encode(
            'utf-8'
        )
    )


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def _b64url_decode(value: str) -> bytes:
    """Decode base64url with or without padding; anything else is malformed."""
    if not _BASE64URL.match(value):
        raise ValueError('not base64url')
    stripped = value.rstrip('=')
    try:
        return base64.urlsafe_b64decode(stripped + '=' * (-len(stripped) % 4))
    except (binascii.Error, ValueError) as exc:
        raise ValueError('not base64url') from exc


def seal_payload(
    key: bytes,
    plaintext: bytes,
    *,
    method: str,
    path: str,
    timestamp: str,
    client_key: str,
    iv: bytes,
) -> str:
    """The client side of the envelope, for tests and the documented test vector."""
    ciphertext = AESGCM(key).encrypt(
        iv, plaintext, build_aad(method, path, timestamp, client_key)
    )
    return f'{ENVELOPE_VERSION}.{_b64url_encode(iv)}.{_b64url_encode(ciphertext)}'


@dataclass(frozen=True)
class Envelope:
    iv: bytes
    ciphertext: bytes


def parse_envelope(body: bytes) -> Envelope:
    """Parse ``{"payload": "v1.<iv>.<ciphertext>"}``, and nothing else."""
    try:
        document = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise _bad_request('body is not JSON')
    if not isinstance(document, dict) or set(document) != {'payload'}:
        raise _bad_request('body is not exactly {"payload": ...}')
    payload = document['payload']
    if not isinstance(payload, str):
        raise _bad_request('payload is not a string')

    parts = payload.split('.')
    if len(parts) != 3 or parts[0] != ENVELOPE_VERSION:
        raise _bad_request('unsupported envelope version or shape')
    try:
        iv = _b64url_decode(parts[1])
        ciphertext = _b64url_decode(parts[2])
    except ValueError:
        raise _bad_request('envelope is not base64url')
    if len(iv) != IV_BYTES or len(ciphertext) < TAG_BYTES:
        raise _bad_request('iv or ciphertext has the wrong length')
    return Envelope(iv=iv, ciphertext=ciphertext)


def open_envelope(key: bytes, envelope: Envelope, aad: bytes) -> bytes:
    """Decrypt and check that the plaintext is JSON. Returns the plaintext."""
    try:
        plaintext = AESGCM(key).decrypt(envelope.iv, envelope.ciphertext, aad)
    except InvalidTag:
        raise _bad_request('decryption failed')
    try:
        json.loads(plaintext)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise _bad_request('plaintext is not JSON')
    return plaintext


def check_timestamp(timestamp: Optional[str], now: Optional[float] = None) -> None:
    if not timestamp or not _TIMESTAMP.match(timestamp):
        raise _bad_request('missing or malformed timestamp')
    now = time.time() if now is None else now
    if abs(now - int(timestamp)) > TIMESTAMP_WINDOW_SECONDS:
        raise _bad_request('timestamp outside the accepted window')


async def _run_sized(size: int, fn, *args):
    if size > INLINE_CRYPTO_BYTES:
        return await run_in_pool(Pool.CPU, fn, *args)
    return fn(*args)


def _bad_request(reason: str) -> PayloadEncryptionError:
    return PayloadEncryptionError(400, 'Invalid encrypted payload', reason)


class _TtlCache:
    """A tiny per-process TTL map. Single-threaded use from the event loop."""

    def __init__(self, ttl_seconds: float):
        self.ttl_seconds = ttl_seconds
        self._entries: dict[str, tuple[float, Any]] = {}

    def get(self, key: str) -> Any:
        entry = self._entries.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if time.monotonic() >= expires_at:
            self._entries.pop(key, None)
            return None
        return value

    def put(self, key: str, value: Any) -> None:
        self._entries[key] = (time.monotonic() + self.ttl_seconds, value)

    def drop(self, key: str) -> None:
        self._entries.pop(key, None)


class InvalidStoredSettingsError(Exception):
    """The stored rules do not validate (edited outside the API)."""


class UnknownClientKeysError(Exception):
    def __init__(self, client_keys: list[str]):
        super().__init__(', '.join(client_keys))
        self.client_keys = client_keys


class PayloadEncryptionService:
    def __init__(
        self,
        auth_secrets_repository: SQLAlchemyRepository[AuthSecrets],
        config_repository: SQLAlchemyRepository[Config],
        cache_manager: CacheManager,
        secret_cipher: SecretCipher,
    ):
        self.auth_secrets_repository = auth_secrets_repository
        self.config_repository = config_repository
        self.cache_manager = cache_manager
        self.secret_cipher = secret_cipher
        self._settings = _TtlCache(SETTINGS_CACHE_SECONDS)
        self._keys = _TtlCache(DERIVED_KEY_CACHE_SECONDS)
        self._last_settings: Optional[PayloadEncryptionSettings] = None

    async def get_settings(self) -> PayloadEncryptionSettings:
        cached = self._settings.get(CONFIG_KEY)
        if cached is not None:
            return cached

        try:
            row = await self.config_repository.find_one(key=CONFIG_KEY)
        except Exception:
            # Every request reads the rules, so a database blip must not fail
            # them all: keep enforcing the last rules that loaded.
            if self._last_settings is None:
                raise
            logger.exception(
                'Could not reload payload_encryption rules; using the last ones'
            )
            return self._last_settings
        try:
            settings = PayloadEncryptionSettings.model_validate(
                row.value if row and row.value else {}
            )
        except ValueError as exc:
            raise InvalidStoredSettingsError(str(exc)) from exc
        self._settings.put(CONFIG_KEY, settings)
        self._last_settings = settings
        return settings

    async def replace_settings(
        self, settings: PayloadEncryptionSettings
    ) -> PayloadEncryptionSettings:
        """Store ``settings`` after checking every client key exists."""
        referenced = sorted(
            {key for rule in settings.rules for key in rule.client_keys}
        )
        if referenced:
            existing = await self.auth_secrets_repository.find(
                limit=len(referenced), client_key=referenced
            )
            unknown = sorted(set(referenced) - {row.client_key for row in existing})
            if unknown:
                raise UnknownClientKeysError(unknown)

        await self.config_repository.upsert(
            filters={'key': CONFIG_KEY}, value=settings.model_dump()
        )
        self._settings.drop(CONFIG_KEY)
        return settings

    async def get_key(self, client_key: str) -> Optional[bytes]:
        """The derived payload key for ``client_key``, or None if it is unknown."""
        key = self._keys.get(client_key)
        if key is not None:
            return key

        auth_secret = await self.auth_secrets_repository.find_one(client_key=client_key)
        if not auth_secret:
            return None
        client_secret = await self.secret_cipher.areveal(auth_secret.client_secret)
        key = derive_key(client_secret, client_key)
        self._keys.put(client_key, key)
        return key

    def forget_key(self, client_key: str) -> None:
        self._keys.drop(client_key)

    async def claim_iv(self, client_key: str, iv: bytes) -> None:
        """Accept each IV once per key. Raises CacheUnavailableError if Redis is down."""
        first_use = await self.cache_manager.aadd(
            f'payload_encryption:iv:{client_key}:{iv.hex()}',
            '1',
            expiry=REPLAY_TTL_SECONDS,
            nx=True,
        )
        if not first_use:
            raise PayloadEncryptionError(
                409, 'Encrypted payload already used', 'replayed iv'
            )

    async def decrypt_request(
        self,
        *,
        method: str,
        path: str,
        client_key: Optional[str],
        timestamp: Optional[str],
        allowed_keys: frozenset[str],
        body: bytes,
    ) -> bytes:
        """Validate and open a sealed request body. Returns the plaintext JSON.

        Cheap checks run first, so a malformed or unauthorised request costs no
        database read; the IV is claimed only after the tag verifies, so nobody
        without the key can burn another caller's IVs.
        """
        if not client_key:
            raise _bad_request('missing client key header')
        if client_key not in allowed_keys:
            raise PayloadEncryptionError(
                403, 'Client key is not allowed for this route', 'key not allowed'
            )
        check_timestamp(timestamp)
        envelope = await _run_sized(len(body), parse_envelope, body)

        key = await self.get_key(client_key)
        if key is None:
            raise PayloadEncryptionError(403, 'Unknown client key', 'unknown key')

        plaintext = await _run_sized(
            len(body),
            open_envelope,
            key,
            envelope,
            build_aad(method, path, timestamp, client_key),
        )
        await self.claim_iv(client_key, envelope.iv)
        return plaintext
