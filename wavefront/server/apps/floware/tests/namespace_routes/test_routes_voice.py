"""Voice agents, their tools, and the configs of the services they use."""

import pytest
from route_check import Case, HeaderlessCaller, check, ids_and_cases

V1 = '/floware/v1'
VOICES = f'{V1}/voice-agents'
TOOLS = f'{V1}/tools'

A_VOICE = {'agent_id': '<voice_agent>'}
A_TOOL = {'tool_id': '<tool>'}
CONFIGS = {
    'llm_config_id': '<llm>',
    'tts_config_id': '<tts>',
    'stt_config_id': '<stt>',
    'telephony_config_id': '<telephony>',
}
NEW_KEY = {'display_name': 'new', 'provider': 'deepgram', 'api_key': 'new'}


def configs(kind, new):
    path = f'{V1}/{kind}-configs'
    one = {'config_id': f'<{kind}>'}
    return {
        f'GET {path}': Case(),
        f'POST {path}': Case(json=new),
        f'GET {path}/{{config_id}}': [
            Case(one),
            Case(one, {'include_secrets': 'true'}, by_service=True),
        ],
        f'PUT {path}/{{config_id}}': Case(one, json={'description': 'Changed'}),
        f'DELETE {path}/{{config_id}}': Case(one),
    }


CASES = {
    **configs('tts', NEW_KEY),
    **configs('stt', NEW_KEY),
    **configs(
        'telephony',
        {
            'display_name': 'new',
            'provider': 'twilio',
            'connection_type': 'websocket',
            'credentials': {'account_sid': 'new', 'auth_token': 'new'},
        },
    ),
    f'GET {VOICES}': Case(),
    f'POST {VOICES}': Case(
        json={
            **CONFIGS,
            'name': 'new voice',
            'system_prompt': 'Speak',
            'supported_languages': ['en'],
            'default_language': 'en',
            'tts_voice_ids': {'en': 'voice'},
        }
    ),
    f'GET {VOICES}/{{agent_id}}': Case(A_VOICE),
    f'GET {VOICES}/{{agent_id}}/details': Case(A_VOICE),
    f'PATCH {VOICES}/{{agent_id}}': Case(A_VOICE, json=CONFIGS),
    f'DELETE {VOICES}/{{agent_id}}': Case(A_VOICE),
    f'POST {VOICES}/{{agent_id}}/initiate': Case(
        A_VOICE, json={'to_number': '+15551234567'}
    ),
    f'GET {VOICES}/by-inbound-number/{{phone_number}}': Case(
        {'phone_number': '<number>'}
    ),
    f'GET {VOICES}/{{agent_id}}/welcome-audio-url': Case(A_VOICE),
    f'POST {VOICES}/{{agent_id}}/rooms': Case(
        A_VOICE,
        json={'allowed_agent_ids': ['<other_voice_agent>']},
        ignored=('other_voice_agent',),
    ),
    f'GET {VOICES}/{{agent_id}}/tools': [
        Case(A_VOICE, ignored=('voice_agent',)),
        Case(
            A_VOICE,
            {'include_credentials': 'true'},
            ignored=('voice_agent',),
            by_service=True,
        ),
    ],
    f'POST {VOICES}/{{agent_id}}/tools': Case(
        A_VOICE, json={'tool_id': '<spare_tool>'}
    ),
    f'PATCH {VOICES}/{{agent_id}}/tools/{{tool_id}}': Case(
        A_VOICE | A_TOOL, json={'priority': 2}
    ),
    f'DELETE {VOICES}/{{agent_id}}/tools/{{tool_id}}': Case(A_VOICE | A_TOOL),
    f'GET {TOOLS}': [Case(), Case(params={'include_deleted': 'true'})],
    f'POST {TOOLS}': Case(
        json={
            'name': '<new>',
            'display_name': 'New',
            'description': 'New',
            'tool_type': 'api',
            'config': {'url': 'https://new.example', 'method': 'GET'},
        }
    ),
    f'GET {TOOLS}/{{tool_id}}': Case(A_TOOL),
    f'PATCH {TOOLS}/{{tool_id}}': Case(A_TOOL, json={'description': 'Changed'}),
    f'DELETE {TOOLS}/{{tool_id}}': Case(A_TOOL),
    f'POST {V1}/webrtc/offer': Case(
        exempt='Passes on an offer for a room, whose token is the permission'
    ),
    f'PATCH {V1}/webrtc/offer': Case(
        exempt='Passes on candidates for a connection, whose id is the permission'
    ),
}


@pytest.mark.parametrize('route, case', ids_and_cases(CASES))
async def test_as_apple_about_zebra(route, case, world, database):
    await check(world, route, case, database)


@pytest.mark.parametrize('route, case', ids_and_cases(CASES))
async def test_without_a_header(route, case, world, database, apple_is_the_default):
    await check(world, route, case, database, HeaderlessCaller)
