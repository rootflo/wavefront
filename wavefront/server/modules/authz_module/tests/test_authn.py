"""The shared credential checks in ``authz_module.authn``."""

import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from authz_module.authn import (
    allowed_spiffe_id,
    bearer_token,
    grant_secret_access,
    has_secret_access,
    hmac_signature,
    hmac_signature_matches,
    hmac_timestamp_is_fresh,
    passthrough_matches,
    peer_spiffe_id,
    require_secret_access,
    revoke_secret_access,
    spiffe_namespace_prefixes,
)

FLOWARE_ID = 'spiffe://cluster.local/ns/wavefront-api/sa/floware'
SIDECAR = 'By=spiffe://cluster.local/ns/call-processing/sa/default;Hash=abc'
SUBJECT_WITH_COMMAS = 'Subject="CN=floware,OU=voice \\"ops\\",O=Acme"'


# ---- mTLS ---------------------------------------------------------------------


def test_peer_is_the_uri_of_the_last_element():
    assert peer_spiffe_id(f'{SIDECAR};URI={FLOWARE_ID}') == FLOWARE_ID


def test_a_forged_first_element_is_ignored():
    forged = 'By=x;URI=spiffe://cluster.local/ns/wavefront-api/sa/floware'
    real = 'By=y;URI=spiffe://cluster.local/ns/attacker/sa/x'
    assert peer_spiffe_id(f'{forged},{real}') == (
        'spiffe://cluster.local/ns/attacker/sa/x'
    )


@pytest.mark.parametrize(
    'xfcc',
    [
        # A forged identity first; the last element (the sidecar's) has no URI.
        # A regex over the whole header would accept the forged one.
        f'URI={FLOWARE_ID},By=proxy;Hash=abc',
        # A bare SPIFFE ID is not an XFCC element
        FLOWARE_ID,
        # An open quote in a forged element swallows the sidecar's comma
        f'URI={FLOWARE_ID};Subject="CN=x,By=proxy;Hash=abc',
        # The last element must name exactly one peer
        f'By=proxy;URI={FLOWARE_ID};URI=spiffe://cluster.local/ns/x/sa/y',
        'By=proxy;URI=https://wavefront-api/floware',
        'Hash=abc',
        '',
        None,
    ],
)
def test_only_one_spiffe_uri_in_the_last_element_counts(xfcc):
    assert peer_spiffe_id(xfcc) is None


def test_a_uri_inside_a_quoted_subject_is_not_the_peer():
    xfcc = f'{SIDECAR};Subject="CN=x,URI={FLOWARE_ID}"'
    assert peer_spiffe_id(xfcc) is None


def test_quoted_subject_with_commas_stays_in_one_element():
    xfcc = f'{SIDECAR};{SUBJECT_WITH_COMMAS};URI={FLOWARE_ID};DNS=floware.local'
    assert peer_spiffe_id(xfcc) == FLOWARE_ID
    assert peer_spiffe_id(f'URI=spiffe://cluster.local/ns/x/sa/y,{xfcc}') == (
        FLOWARE_ID
    )


@pytest.mark.parametrize(
    'namespaces',
    [' a, ,b ', ['a', ' ', 'b'], ('a', 'b')],
)
def test_namespace_prefixes_end_at_the_namespace(namespaces):
    assert spiffe_namespace_prefixes(namespaces) == (
        'spiffe://cluster.local/ns/a/',
        'spiffe://cluster.local/ns/b/',
    )


@pytest.mark.parametrize('namespaces', [None, '', []])
def test_no_namespaces_no_prefixes(namespaces):
    assert spiffe_namespace_prefixes(namespaces) == ()


def test_allowed_spiffe_id_checks_the_namespace():
    prefixes = spiffe_namespace_prefixes(['wavefront-api'])
    assert allowed_spiffe_id(f'{SIDECAR};URI={FLOWARE_ID}', prefixes) == FLOWARE_ID


@pytest.mark.parametrize(
    'peer',
    [
        'spiffe://cluster.local/ns/wavefront-api-evil/sa/x',
        'spiffe://cluster.local/ns/wavefront-api',
        'spiffe://cluster.local/ns/other/sa/x',
    ],
)
def test_allowed_spiffe_id_rejects_other_namespaces(peer):
    prefixes = spiffe_namespace_prefixes(['wavefront-api'])
    assert allowed_spiffe_id(f'{SIDECAR};URI={peer}', prefixes) is None


def test_no_configured_namespace_allows_no_one():
    assert allowed_spiffe_id(f'{SIDECAR};URI={FLOWARE_ID}', ()) is None


# ---- passthrough --------------------------------------------------------------


@pytest.mark.parametrize(
    'presented, configured, expected',
    [
        ('secret', 'secret', True),
        ('secret!', 'secret', False),
        ('', 'secret', False),
        (None, 'secret', False),
        ('secret', None, False),
        ('', '', False),
    ],
)
def test_passthrough_matches(presented, configured, expected):
    assert passthrough_matches(presented, configured) is expected


# ---- HMAC ---------------------------------------------------------------------


def test_signature_round_trip():
    signature = hmac_signature('s3cret', 'n' * 32, '1700000000')
    assert hmac_signature_matches(signature, 's3cret', 'n' * 32, '1700000000')
    assert not hmac_signature_matches(signature, 'other', 'n' * 32, '1700000000')
    assert not hmac_signature_matches(signature, 's3cret', 'n' * 32, '1700000001')


def test_timestamp_window():
    now = time.time()
    assert hmac_timestamp_is_fresh(str(int(now) - 300), now=now)
    assert not hmac_timestamp_is_fresh(str(int(now) - 301), now=now)
    assert not hmac_timestamp_is_fresh(str(int(now) + 301), now=now)


def test_malformed_timestamp_raises():
    with pytest.raises(ValueError):
        hmac_timestamp_is_fresh('yesterday')


# ---- bearer -------------------------------------------------------------------


@pytest.mark.parametrize(
    'header, token',
    [
        ('Bearer abc', 'abc'),
        ('Bearer ', None),
        ('Basic abc', None),
        ('bearer abc', None),
        (None, None),
    ],
)
def test_bearer_token(header, token):
    headers = {} if header is None else {'Authorization': header}
    assert bearer_token(headers) == token


# ---- secret access ------------------------------------------------------------


def _conn():
    return SimpleNamespace(state=SimpleNamespace())


def test_secret_access_is_denied_until_granted():
    conn = _conn()
    assert not has_secret_access(conn)
    with pytest.raises(HTTPException) as exc:
        require_secret_access(conn)
    assert exc.value.status_code == 403

    grant_secret_access(conn)
    require_secret_access(conn)

    revoke_secret_access(conn)
    assert not has_secret_access(conn)
