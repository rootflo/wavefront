"""/api/calls/prepare: auth, validation, and what it keeps for the call."""

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from authz_module.authn import peer_spiffe_id, spiffe_namespace_prefixes
from call_processing.controllers.context_controller import (
    PrepareCallRequest,
    verify_internal_caller,
)
from call_processing.services.common.context import compiler
from call_processing.services.common.context.bindings import (
    resolve_bindings,
    tool_bindings,
)
from call_processing.services.common.context.compiler import prepare_outbound_call
from call_processing.services.common.context.store import CallContextStore
from call_processing.services.common.context.subject import CallSubject

from tests.test_call_context_store import FakeRedis

FLOWARE_XFCC = (
    'By=spiffe://cluster.local/ns/call-processing/sa/default;'
    'Hash=abc;URI=spiffe://cluster.local/ns/wavefront-api/sa/floware'
)


def _verify(**overrides):
    kwargs = {
        'x_passthrough': None,
        'x_forwarded_client_cert': None,
        'app_env': 'production',
        'passthrough_secret': 'dev-secret',
        'mtls_allowed_namespaces': 'wavefront-api',
    }
    kwargs.update(overrides)
    return verify_internal_caller(**kwargs)


# --------------------------------------------------------------------- auth


def test_production_accepts_floware_mtls_identity():
    assert _verify(x_forwarded_client_cert=FLOWARE_XFCC) is None


@pytest.mark.parametrize(
    'overrides',
    [
        {},  # no identity at all
        {'x_passthrough': 'dev-secret'},  # passthrough is dev-only
        {
            'x_forwarded_client_cert': 'URI=spiffe://cluster.local/ns/other/sa/x',
        },
        {
            'x_forwarded_client_cert': FLOWARE_XFCC,
            'mtls_allowed_namespaces': '',  # not configured: nobody gets in
        },
    ],
)
def test_production_rejects_everyone_else(overrides):
    with pytest.raises(HTTPException) as error:
        _verify(**overrides)
    assert error.value.status_code == 401


def test_dev_uses_the_passthrough_secret():
    assert _verify(app_env='dev', x_passthrough='dev-secret') is None
    for wrong in (None, 'nope'):
        with pytest.raises(HTTPException):
            _verify(app_env='dev', x_passthrough=wrong)


def test_dev_without_a_configured_secret_rejects():
    with pytest.raises(HTTPException):
        _verify(app_env='dev', x_passthrough='', passthrough_secret='')


def test_principal_and_prefix_parsing():
    assert peer_spiffe_id(FLOWARE_XFCC) == (
        'spiffe://cluster.local/ns/wavefront-api/sa/floware'
    )
    assert peer_spiffe_id('Hash=abc') is None
    assert spiffe_namespace_prefixes(' a, ,b ') == (
        'spiffe://cluster.local/ns/a/',
        'spiffe://cluster.local/ns/b/',
    )


def test_a_forged_first_entry_does_not_count():
    # The client sends a floware identity; the sidecar appends the real peer last
    forged = 'By=x;URI=spiffe://cluster.local/ns/wavefront-api/sa/floware'
    real = 'By=y;URI=spiffe://cluster.local/ns/attacker/sa/x'
    assert peer_spiffe_id(f'{forged},{real}') == (
        'spiffe://cluster.local/ns/attacker/sa/x'
    )
    with pytest.raises(HTTPException):
        _verify(x_forwarded_client_cert=f'{forged},{real}')
    assert _verify(x_forwarded_client_cert=f'{real},{FLOWARE_XFCC}') is None


FLOWARE_ID = 'spiffe://cluster.local/ns/wavefront-api/sa/floware'
SUBJECT_WITH_COMMAS = 'Subject="CN=floware,OU=voice \\"ops\\",O=Acme"'


@pytest.mark.parametrize(
    'xfcc',
    [
        # A forged identity first; the last element (the sidecar's) has no URI
        f'URI={FLOWARE_ID},By=proxy;Hash=abc',
        # A bare SPIFFE ID is not an XFCC element
        FLOWARE_ID,
        # An open quote in a forged element swallows the sidecar's comma
        f'URI={FLOWARE_ID};Subject="CN=x,By=proxy;Hash=abc',
        # The last element must name exactly one peer
        f'By=proxy;URI={FLOWARE_ID};URI=spiffe://cluster.local/ns/x/sa/y',
        'By=proxy;URI=https://wavefront-api/floware',
        '',
        None,
    ],
)
def test_only_one_spiffe_uri_in_the_last_element_counts(xfcc):
    assert peer_spiffe_id(xfcc) is None
    with pytest.raises(HTTPException):
        _verify(x_forwarded_client_cert=xfcc)


def test_quoted_subject_with_commas_stays_in_one_element():
    xfcc = (
        'By=spiffe://cluster.local/ns/call-processing/sa/default;Hash=abc;'
        f'{SUBJECT_WITH_COMMAS};URI={FLOWARE_ID};DNS=floware.local'
    )
    assert peer_spiffe_id(xfcc) == FLOWARE_ID
    assert peer_spiffe_id(f'URI=spiffe://cluster.local/ns/x/sa/y,{xfcc}') == (
        FLOWARE_ID
    )
    assert _verify(x_forwarded_client_cert=xfcc) is None


def test_a_lookalike_namespace_is_rejected():
    with pytest.raises(HTTPException):
        lookalike = 'URI=spiffe://cluster.local/ns/wavefront-api-evil/sa/x'
        _verify(x_forwarded_client_cert=lookalike)


# ---------------------------------------------------------------- validation


AGENT_ID = '0b7f4c2e-1d3a-4c5b-9e8f-7a6b5c4d3e2f'


def _request(context):
    return PrepareCallRequest(
        agent_id=AGENT_ID,
        call_ref='CA123',
        customer_number='+911234567890',
        context=context,
    )


def test_context_keys_and_size_are_checked():
    assert _request({'reason_for_call': 'overdue bill'}).context == {
        'reason_for_call': 'overdue bill'
    }
    with pytest.raises(ValidationError):
        _request({'Reason For Call': 'x'})
    with pytest.raises(ValidationError):
        _request({'notes': 'x' * 3000})
    with pytest.raises(ValidationError):
        _request({'nested': {'a': 'b'}})


def test_context_size_counts_utf8_bytes():
    # 600 Devanagari characters: 1,800 UTF-8 bytes, but 3,600 as \u escapes
    assert _request({'notes': 'क' * 600}).context == {'notes': 'क' * 600}
    with pytest.raises(ValidationError):
        _request({'notes': 'क' * 700})  # 2,100 bytes


# ------------------------------------------------------------ what it keeps


class _NoConfigs:
    """The agent has no tools: prepare still keeps the context."""

    async def get_all_agent_configs(self, agent_id):
        return {'tools': []}


async def test_prepare_keeps_the_context_for_the_ringing_call():
    store = CallContextStore(FakeRedis())
    subject = CallSubject.for_call(
        call_ref='CA123', direction='outbound', raw_phone='+911234567890'
    )

    saved = await prepare_outbound_call(
        _NoConfigs(), AGENT_ID, subject, store, {'reason_for_call': 'overdue bill'}
    )
    await compiler.asyncio.gather(*list(compiler._background))

    assert saved is True
    assert await store.read_outbound(AGENT_ID, 'CA123') == {
        'reason_for_call': 'overdue bill'
    }
    assert await store.read_outbound(AGENT_ID, 'CA999') == {}


# ------------------------------------------------------- outbound.<key> binds


def test_outbound_variables_bind_and_resolve():
    tool = {
        'name': 'get_bill',
        'parameter_schema': {
            'properties': {'account_id': {'type': 'string'}},
            'required': ['account_id'],
        },
        'association': {
            'config_overrides': {
                'context': {'bind': {'account_id': 'outbound.account_id'}}
            }
        },
    }
    bind = tool_bindings(tool)
    assert bind == {'account_id': 'outbound.account_id'}

    subject = CallSubject('CA123', 'outbound', '+911234567890')
    assert resolve_bindings(bind, subject, 'agent-1', {'account_id': 'W-42'}) == {
        'account_id': 'W-42'
    }
    # Inbound calls have no CRM context: the field stays with the AI
    assert resolve_bindings(bind, subject, 'agent-1') == {}


def test_bare_outbound_prefix_is_not_a_variable():
    tool = {
        'name': 'get_bill',
        'parameter_schema': {'properties': {'account_id': {'type': 'string'}}},
        'association': {
            'config_overrides': {'context': {'bind': {'account_id': 'outbound.'}}}
        },
    }
    assert tool_bindings(tool) == {}
