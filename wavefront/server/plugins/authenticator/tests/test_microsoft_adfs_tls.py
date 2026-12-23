"""TLS context of the Microsoft ADFS JWKS client."""

import ssl

import pytest

from authenticator.microsoft_adfs.authenticator import MicrosoftADFSAuthenticator
from authenticator.microsoft_adfs.config import MicrosoftADFSConfig


@pytest.fixture(autouse=True)
def _no_ca_env(monkeypatch):
    # With these set, httpx2 builds its context with ssl.create_default_context().
    monkeypatch.delenv('SSL_CERT_FILE', raising=False)
    monkeypatch.delenv('SSL_CERT_DIR', raising=False)


def _jwks_context(**overrides) -> ssl.SSLContext:
    config = MicrosoftADFSConfig(
        client_id='client',
        client_secret='secret',
        authority='https://adfs.example.test',
        redirect_uri='https://app.example.test/callback',
        client_redirect_success_url='https://app.example.test/ok',
        client_redirect_failure_url='https://app.example.test/failed',
        **overrides,
    )
    return MicrosoftADFSAuthenticator(config)._jwks_client.ssl_context


def test_jwks_context_verifies_without_strict_x509():
    """Verified like the authenticator's other calls, without 3.13+'s strict flag."""
    ctx = _jwks_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname
    assert not ctx.verify_flags & ssl.VERIFY_X509_STRICT


def test_jwks_context_skips_verification_when_disabled():
    ctx = _jwks_context(verify_ssl=False)
    assert ctx.verify_mode == ssl.CERT_NONE
    assert not ctx.check_hostname
