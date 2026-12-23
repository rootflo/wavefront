"""TLS context of the Microsoft ADFS authenticator."""

import ssl

import certifi
import pytest

import flo_lib.http as http
from authenticator.microsoft_adfs.authenticator import MicrosoftADFSAuthenticator
from authenticator.microsoft_adfs.config import MicrosoftADFSConfig


@pytest.fixture(autouse=True)
def _no_ca_env(monkeypatch):
    # With either set, httpx2 builds its context with ssl.create_default_context().
    monkeypatch.delenv('SSL_CERT_FILE', raising=False)
    monkeypatch.delenv('SSL_CERT_DIR', raising=False)


def _authenticator(**overrides) -> MicrosoftADFSAuthenticator:
    config = MicrosoftADFSConfig(
        client_id='client',
        client_secret='secret',
        authority='https://adfs.example.test',
        redirect_uri='https://app.example.test/callback',
        client_redirect_success_url='https://app.example.test/ok',
        client_redirect_failure_url='https://app.example.test/failed',
        **overrides,
    )
    return MicrosoftADFSAuthenticator(config)


@pytest.mark.parametrize('ca_env', ['system', 'SSL_CERT_FILE', 'SSL_CERT_DIR'])
def test_context_verifies_without_strict_x509(ca_env, monkeypatch, tmp_path):
    """Chain and hostname are verified, without 3.13+'s strict flag, for any CA source."""
    if ca_env == 'SSL_CERT_FILE':
        monkeypatch.setenv('SSL_CERT_FILE', certifi.where())
    elif ca_env == 'SSL_CERT_DIR':
        monkeypatch.setenv('SSL_CERT_DIR', str(tmp_path))
    ctx = _authenticator()._jwks_client.ssl_context
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname
    assert not ctx.verify_flags & ssl.VERIFY_X509_STRICT


def test_context_skips_verification_when_disabled():
    ctx = _authenticator(verify_ssl=False)._jwks_client.ssl_context
    assert ctx.verify_mode == ssl.CERT_NONE
    assert not ctx.check_hostname


def test_token_calls_share_the_jwks_context(monkeypatch):
    authenticator = _authenticator()
    seen = {}

    def fake_post(url, **kwargs):
        seen['verify'] = kwargs['verify']
        request = http.Request('POST', url)
        return http.Response(200, json={'access_token': 'token'}, request=request)

    monkeypatch.setattr(http, 'post', fake_post)
    assert authenticator.refresh_token('refresh').success
    assert seen['verify'] is authenticator._jwks_client.ssl_context
