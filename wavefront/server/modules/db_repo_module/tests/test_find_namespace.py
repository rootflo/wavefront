"""From what a caller sends in the header to an id."""

import pytest
from db_repo_module.models.namespace import Namespace, NamespaceOldName
from db_repo_module.namespace_names import find_namespace, find_namespace_ids


@pytest.fixture
async def namespaces(test_session):
    async with test_session() as session:
        session.add_all(
            [
                Namespace(id='ns-a', name='a'),
                Namespace(id='ns-b', name='new'),
                # Called what another one has as its id.
                Namespace(id='ns-c', name='ns-a'),
            ]
        )
        await session.flush()
        session.add(NamespaceOldName(name='old', namespace_id='ns-b'))
        await session.commit()


@pytest.mark.parametrize(
    'sent, expected',
    [
        ('a', ('ns-a', True)),
        ('old', ('ns-b', True)),
        ('ns-b', ('ns-b', True)),
        ('ns-a', ('ns-c', True)),
        ('nothing', ('nothing', False)),
    ],
)
async def test_what_a_caller_sends(namespaces, db_client, sent, expected):
    assert await find_namespace(sent, db_client) == expected


async def test_many_at_once(namespaces, test_session):
    async with test_session() as session:
        assert await find_namespace_ids(session, ['a', 'old', 'nothing']) == {
            'a': 'ns-a',
            'old': 'ns-b',
            'nothing': 'nothing',
        }
        assert await find_namespace_ids(session, []) == {}
