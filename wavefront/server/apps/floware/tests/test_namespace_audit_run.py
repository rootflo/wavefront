"""The namespace audit against a real database and a fake bucket."""

import json
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from common_module.blocking_io import BlockingPoolBusyError
from db_repo_module.models.agent import Agent
from db_repo_module.models.agent_version import AgentVersion
from db_repo_module.models.agentic_configuration import AgenticConfiguration
from db_repo_module.models.agentic_trigger import AgenticTrigger
from db_repo_module.models.api_services import ApiServices
from db_repo_module.models.chatbot import Chatbot
from db_repo_module.models.datasource import Datasource
from db_repo_module.models.dynamic_query_yaml import DynamicQueryYaml
from db_repo_module.models.email_connection import EmailConnection
from db_repo_module.models.llm_inference_config import LlmInferenceConfig
from db_repo_module.models.message_processors import MessageProcessors
from db_repo_module.models.namespace import Namespace, NamespaceOldName
from db_repo_module.models.oauth_app import OAuthApp
from db_repo_module.models.scheduled_job import ScheduledJob
from db_repo_module.models.secret import Secret
from db_repo_module.models.stt_config import SttConfig
from db_repo_module.models.telephony_config import TelephonyConfig
from db_repo_module.models.tts_config import TtsConfig
from db_repo_module.models.voice_agent import VoiceAgent
from db_repo_module.models.voice_agent_tool import ToolType, VoiceAgentTool
from db_repo_module.models.voice_agent_tool_association import (
    VoiceAgentToolAssociation,
)
from db_repo_module.models.workflow import Workflow
from floware.namespace_audit.cli import COMPLETE, INCOMPLETE, main, run_audit
from flo_testing.db import insert_minimal_row
from floware.namespace_audit.loader import load_snapshot, read_only_session

# Put in every field whose content must stay out of the report.
SENTINEL = 'TOP-SECRET'


class Bucket:
    def __init__(self):
        self.files = {}

    def read_file(self, bucket_name, file_path):
        assert bucket_name == 'bucket'
        if file_path not in self.files:
            raise FileNotFoundError(f'{SENTINEL} {file_path}')
        return self.files[file_path].encode('utf-8')


@pytest.fixture
def bucket():
    return Bucket()


@pytest.fixture
def save(test_session):
    async def save(*rows):
        # One flush per row: the models have no relationships to order them by.
        async with test_session() as session:
            for row in rows:
                session.add(row)
                await session.flush()
            await session.commit()

    return save


@pytest.fixture
def audit(db_client, bucket, tmp_path, capsys):
    async def audit():
        output = tmp_path / 'audit.json'
        code = await run_audit(db_client, bucket, 'bucket', output)
        written = output.read_text()
        printed = capsys.readouterr().out
        assert SENTINEL not in written
        assert SENTINEL not in printed
        return code, json.loads(written), printed

    return audit


def suggestions(report):
    return {
        (s['entity']['kind'], s['entity']['name']): (s['suggestion'], *s['namespaces'])
        for s in report['suggestions']
    }


async def test_a_whole_deployment(save, bucket, audit):
    ids = {
        name: uuid4()
        for name in (
            'agent workflow function claims_ds jobs_ds llm stt tts phone voice tool '
            'oauth connection'
        ).split()
    }
    await save(
        Namespace(id='ns-a', name='a'),
        Namespace(id='ns-b', name='b'),
        LlmInferenceConfig(
            id=ids['llm'],
            llm_model='m',
            display_name='llm',
            api_key=SENTINEL,
            type='openai',
        ),
        Datasource(
            id=ids['claims_ds'],
            name='claims',
            type='postgres',
            config={'password': SENTINEL},
        ),
        Datasource(id=ids['jobs_ds'], name='jobs', type='postgres', config={}),
        MessageProcessors(id=ids['function'], name='score', source='score.yaml'),
        ApiServices(id='crm'),
        Secret(name='CRM_TOKEN', value=SENTINEL),
        Secret(name='UNUSED', value=SENTINEL),
        AgenticConfiguration(
            namespace_id='ns-b', key='limits', value={'note': SENTINEL}
        ),
        Agent(id=ids['agent'], name='helper', namespace_id='ns-b', current_version=2),
        AgentVersion(agent_id=ids['agent'], namespace_id='ns-b', version=1),
        AgentVersion(agent_id=ids['agent'], namespace_id='ns-b', version=2),
        Workflow(id=ids['workflow'], name='flow', namespace_id='ns-a'),
        Chatbot(
            namespace_id='ns-a',
            name='bot',
            system_prompt=f'{SENTINEL} mentions the crm',
            llm_config_id=ids['llm'],
        ),
        SttConfig(
            id=ids['stt'], display_name='stt', provider='deepgram', api_key=SENTINEL
        ),
        TtsConfig(
            id=ids['tts'], display_name='tts', provider='cartesia', api_key=SENTINEL
        ),
        TelephonyConfig(
            id=ids['phone'],
            display_name='phone',
            provider='twilio',
            connection_type='websocket',
            credentials=SENTINEL,
        ),
        VoiceAgent(
            id=ids['voice'],
            name='voice',
            llm_config_id=ids['llm'],
            tts_config_id=ids['tts'],
            stt_config_id=ids['stt'],
            telephony_config_id=ids['phone'],
            system_prompt=SENTINEL,
            welcome_message=SENTINEL,
            status='active',
            tts_voice_ids={},
        ),
        VoiceAgentTool(
            id=ids['tool'],
            name='lookup',
            display_name='Lookup',
            description=SENTINEL,
            tool_type=ToolType.API,
            config={'token': SENTINEL},
        ),
        VoiceAgentToolAssociation(
            voice_agent_id=ids['voice'], tool_id=ids['tool'], namespace_id='default'
        ),
        OAuthApp(
            id=ids['oauth'],
            name='google',
            provider='google',
            config={},
            encrypted_client_secret=SENTINEL,
        ),
        EmailConnection(
            id=ids['connection'],
            name='mail',
            provider='gmail',
            oauth_app_id=ids['oauth'],
            mailbox_email=f'{SENTINEL}@example.com',
        ),
        AgenticTrigger(
            name='on mail',
            provider='gmail',
            entity_type='workflow',
            entity_id=ids['workflow'],
            namespace_id='ns-b',
            connection_id=ids['connection'],
        ),
        ScheduledJob(
            job_type='scheduled_query',
            payload={
                'datasource_id': str(ids['jobs_ds']),
                'queries': [{'query_id': 'q'}],
                'note': SENTINEL,
            },
            cron_expr='* * * * *',
            next_run_at=datetime.now(timezone.utc),
        ),
        DynamicQueryYaml(
            name='q',
            datasource_id=ids['claims_ds'],
            namespace_id='default',
            file_path='dynamic_query/v2/q.yaml',
        ),
    )
    bucket.files = {
        'agents/ns-b/helper/1.yaml': 'agent: {name: helper, tools: [{name: score}]}',
        'agents/ns-b/helper/2.yaml': f'agent: {{name: helper, job: {SENTINEL}}}',
        'workflows/ns-a/flow/1.yaml': f"""
arium:
  agents: [{{name: b/helper@1}}]
  function_nodes:
    - name: score
      function_name: trigger_message_processor
      prefilled_params: {{message_processor_id: {ids['function']}}}
    - name: call
      function_name: trigger_api_service
      prefilled_params: {{api_service_id: crm, api_id: get}}
""",
        'message_processors/v1/score.yaml': json.dumps(
            {
                'function': {
                    'code': f"const DS = '{ids['claims_ds']}'; // {SENTINEL}\n"
                    "surfboard.datasource.insert(DS, 't', rows);\n"
                    "surfboard.configuration.get('b', 'limits');"
                }
            }
        ),
        'api_services/crm.yaml': 'service: {auth: {token: "${secrets.CRM_TOKEN}"}}',
        'dynamic_query/v2/q.yaml': f'queries: [{{id: q, query: "{SENTINEL}"}}]',
    }

    code, report, printed = await audit()

    assert report['not_read'] == []
    assert (code, report['complete']) == (COMPLETE, True)
    findings = report['findings']
    crossings = {
        (f['source']['name'], f['target']['name']) for f in findings['cross_namespace']
    }
    assert crossings == {
        ('flow', 'helper'),
        ('flow', 'score'),
        ('flow', 'crm'),
        ('helper', 'score'),
        ('score', 'limits'),
        ('bot', 'llm'),
        ('on mail', 'mail'),
    }
    assert findings['dangling'] == []
    assert findings['unresolved'] == []
    assert [f['trigger']['name'] for f in findings['trigger_mismatch']] == ['on mail']
    # Nothing for what only the voice agent and the job use: those stay in `default`.
    assert suggestions(report) == {
        # Used by a's workflow, and by an old version of b's agent.
        ('function', 'score'): ('copy', 'a', 'b'),
        ('datasource', 'claims'): ('copy', 'a', 'b'),
        # Used by a's chatbot and by the voice agent.
        ('llm_config', 'llm'): ('copy', 'a'),
        ('api_service', 'crm'): ('move', 'a'),
        ('secret', 'CRM_TOKEN'): ('move', 'a'),
        ('email_connection', 'mail'): ('move', 'a'),
        ('oauth_app', 'google'): ('move', 'a'),
    }
    assert 'INCOMPLETE' not in printed
    lines = [line.split() for line in printed.splitlines()]
    assert ['copy', '3'] in lines and ['move', '4'] in lines


async def test_unreadable_files_are_reported_and_the_rest_carries_on(
    save, bucket, audit
):
    await save(
        Namespace(id='ns-a', name='a'),
        Agent(name='missing', namespace_id='ns-a'),
        Agent(name='broken', namespace_id='ns-a'),
        Agent(name='fine', namespace_id='ns-a'),
        MessageProcessors(name='score', source='score.yaml'),
    )
    bucket.files = {
        'agents/ns-a/broken/1.yaml': f'agent: [{SENTINEL}',
        'agents/ns-a/fine/1.yaml': 'agent: {name: fine, tools: [{name: score}]}',
        'message_processors/v1/score.yaml': 'function: {code: ""}',
    }

    code, report, printed = await audit()

    assert (code, report['complete']) == (INCOMPLETE, False)
    assert len(report['not_read']) == 2
    assert {
        'source': 'agents/ns-a/missing/1.yaml',
        'reason': 'FileNotFoundError',
    } in report['not_read']
    assert suggestions(report)[('function', 'score')] == ('move', 'a')
    assert 'INCOMPLETE' in printed


async def test_yaml_that_contains_itself_does_not_stop_the_audit(save, bucket, audit):
    llm = uuid4()
    await save(
        Namespace(id='ns-a', name='a'),
        LlmInferenceConfig(
            id=llm, llm_model='m', display_name='llm', api_key=SENTINEL, type='openai'
        ),
        Agent(name='looped', namespace_id='ns-a'),
        Agent(name='fine', namespace_id='ns-a'),
        MessageProcessors(name='score', source='score.yaml'),
        MessageProcessors(name='rank', source='rank.yaml'),
    )
    bucket.files = {
        'agents/ns-a/looped/1.yaml': f"""
metadata: &loop {{self: *loop}}
agent:
  name: looped
  model: {{provider: rootflo, model_id: {llm}}}
  tools: [{{name: score}}]
""",
        'agents/ns-a/fine/1.yaml': 'agent: {name: fine, tools: [{name: rank}]}',
        'message_processors/v1/score.yaml': 'function: {code: ""}',
        'message_processors/v1/rank.yaml': 'function: {code: ""}',
    }

    code, report, _ = await audit()

    assert (code, report['not_read']) == (COMPLETE, [])
    found = suggestions(report)
    assert found[('function', 'score')] == ('move', 'a')
    assert found[('llm_config', 'llm')] == ('move', 'a')
    assert found[('function', 'rank')] == ('move', 'a')


async def test_a_namespace_is_known_by_its_old_name_and_its_id(save, bucket, audit):
    await save(
        Namespace(id='ns-a', name='a'),
        Namespace(id='ns-b', name='b'),
        NamespaceOldName(name='before', namespace_id='ns-b'),
        Agent(name='one', namespace_id='ns-b'),
        Agent(name='two', namespace_id='ns-b'),
        AgenticConfiguration(namespace_id='ns-b', key='limits', value={}),
        Workflow(name='flow', namespace_id='ns-a'),
    )
    bucket.files = {
        'agents/ns-b/one/1.yaml': 'agent: {name: one}',
        'agents/ns-b/two/1.yaml': """
agent:
  name: two
  tools:
    - name: fetch_configuration
      prefilled_params: {namespace: before, key: limits}
""",
        'workflows/ns-a/flow/1.yaml': (
            'arium: {agents: [{name: before/one}, {name: ns-b/two}, {name: gone/x}]}'
        ),
    }

    _, report, _ = await audit()

    findings = report['findings']
    crossings = {
        (f['source']['name'], f['target']['name'], f['target']['namespace'])
        for f in findings['cross_namespace']
    }
    assert crossings == {('flow', 'one', 'b'), ('flow', 'two', 'b')}
    assert len(findings['dangling']) == 1


async def test_copies_of_one_id_are_read_apart(save, db_client, bucket):
    id, tool = uuid4(), uuid4()
    await save(
        Namespace(id='ns-a', name='a'),
        Namespace(id='ns-b', name='b'),
        *(
            Agent(
                id=id,
                name='x',
                namespace_id=f'ns-{name}',
                current_version=version,
                is_original=name == 'a',
            )
            for name, version in (('a', 1), ('b', 2))
        ),
        AgentVersion(agent_id=id, namespace_id='ns-a', version=3),
        *(
            ApiServices(id='crm', namespace_id=f'ns-{name}', is_original=name == 'a')
            for name in 'ab'
        ),
        *(
            MessageProcessors(
                id=tool,
                name='score',
                source=f'{name}.yaml',
                namespace_id=f'ns-{name}',
                is_original=name == 'a',
            )
            for name in 'ab'
        ),
    )
    service = 'service: {auth: {token: "${secrets.%s}"}}'
    bucket.files = {
        'api_services/crm.yaml': service % 'OF_A',
        'namespaces/ns-b/api_services/crm.yaml': service % 'OF_B',
        **{
            f'message_processors/v1/{name}.yaml': 'function: {code: "'
            f"surfboard.configuration.get('{name}', 'k')\"}}"
            for name in 'ab'
        },
    }

    snapshot = await load_snapshot(db_client, bucket, 'bucket')

    assert {e.namespace: v for e, v in snapshot.live_versions.items()} == {
        'a': {1, 3},
        'b': {2},
    }
    assert {
        (use.source.kind, use.source.namespace, use.reference.key)
        for use in snapshot.uses
    } == {
        ('api_service', 'a', 'OF_A'),
        ('api_service', 'b', 'OF_B'),
        ('function', 'a', 'a/k'),
        ('function', 'b', 'b/k'),
    }


async def test_an_unreadable_table_is_reported_and_the_rest_carries_on(
    save, test_session, bucket, audit
):
    await save(
        Namespace(id='ns-a', name='a'),
        Agent(name='x', namespace_id='ns-a'),
        Datasource(name='d', type='postgres', config={}),
    )
    bucket.files = {
        'agents/ns-a/x/1.yaml': 'agent: {name: x, tools: [{name: score_claim}]}'
    }
    async with test_session() as session:
        await session.execute(text('DROP TABLE message_processors CASCADE'))
        await session.commit()

    code, report, _ = await audit()

    assert code == INCOMPLETE
    assert 'function rows' in [unread['source'] for unread in report['not_read']]
    # score_claim may well exist; its table just was not read.
    assert report['findings']['dangling'] == []
    assert report['entities'] == {'agent': 1, 'datasource': 1}


async def test_more_rows_than_a_repository_returns(save, audit):
    await save(
        *(Datasource(name=f'd{n}', type='postgres', config={}) for n in range(130))
    )
    _, report, _ = await audit()
    assert report['entities'] == {'datasource': 130}


async def test_the_database_refuses_writes_in_the_audits_session(db_client):
    with pytest.raises(DBAPIError, match='read-only transaction'):
        async with read_only_session(db_client) as session:
            await session.execute(
                text("INSERT INTO namespaces (id, name) VALUES ('x', 'x')")
            )


def test_the_output_folder_is_checked_before_anything_runs(tmp_path):
    with pytest.raises(SystemExit) as exit:
        main(['--output', str(tmp_path / 'nowhere' / 'audit.json')])
    assert exit.value.code == 2


async def test_a_datasource_on_our_own_bucket_is_reported(save, audit):
    for name, config in {
        'ours': {'bucket_name': 'bucket'},
        'ours_on_azure': {'container_name': 'bucket'},
        'theirs': {'bucket_name': 'customer', 'secret': SENTINEL},
        'database': {'password': SENTINEL},
    }.items():
        await save(Datasource(id=uuid4(), name=name, type='x', config=config))

    _, report, _ = await audit()

    found = {f['datasource']['name'] for f in report['findings']['own_bucket']}
    assert found == {'ours', 'ours_on_azure'}


async def test_overload_is_not_an_unread_file(save, db_client, bucket, monkeypatch):
    """Whoever waits for the answer has to try again, not work without the file."""
    await save(ApiServices(id='crm'))

    def busy(*_):
        raise BlockingPoolBusyError('storage', 1)

    monkeypatch.setattr(bucket, 'read_file', busy)
    with pytest.raises(BlockingPoolBusyError):
        await load_snapshot(db_client, bucket, 'bucket')


async def test_an_agents_own_settings_for_a_tool(save, db_client, bucket):
    """They win over the tool's, so what they name is used."""
    ids = {name: uuid4() for name in ('voice', 'tool', 'base')}
    async with db_client.session() as session:
        for model, values in (
            (VoiceAgent, {'id': ids['voice']}),
            (
                VoiceAgentToolAssociation,
                {
                    'voice_agent_id': ids['voice'],
                    'tool_id': ids['tool'],
                    'namespace': 'default',
                    'config_overrides': {'kb': str(ids['base'])},
                },
            ),
        ):
            await insert_minimal_row(session, model.__table__, **values)
        await session.commit()

    snapshot = await load_snapshot(db_client, bucket, 'bucket')

    (use,) = [u for u in snapshot.uses if u.reference.key == str(ids['base'])]
    assert (use.source.id, use.location.document) == (
        str(ids['voice']),
        'config_overrides',
    )
