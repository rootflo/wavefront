import pytest
from db_repo_module.models.agent import Agent
from db_repo_module.models.namespace import Namespace

URL = '/floware/v1/namespaces'


async def test_every_namespace_is_listed_by_name(
    test_client, seed_session, auth_headers, test_session
):
    """More than the 100 rows the repository's find() stops at."""
    await seed_session()
    added = [f'ns-{number:03}' for number in range(101)]
    expected = ['default', *added]
    async with test_session() as session:
        session.add_all(Namespace(name=name) for name in reversed(added))
        await session.commit()

    response = test_client.get(URL, headers=auth_headers)

    assert response.status_code == 200
    data = response.json()['data']['data']
    assert [namespace['name'] for namespace in data['namespaces']] == expected
    assert data['count'] == 102


async def test_listing_needs_a_signed_in_user(test_client):
    assert test_client.get(URL).status_code == 401


@pytest.fixture
async def admin(seed_session, auth_headers, patch_is_admin):
    await seed_session()
    patch_is_admin()
    return auth_headers


async def test_create_update_and_delete(test_client, admin):
    created = test_client.post(
        URL, headers=admin, json={'name': 'support', 'description': 'Help desk'}
    )
    assert created.status_code == 201
    assert created.json()['data']['data']['description'] == 'Help desk'

    updated = test_client.patch(
        f'{URL}/support', headers=admin, json={'description': None}
    )
    assert updated.status_code == 200
    assert updated.json()['data']['data']['description'] is None

    assert test_client.delete(f'{URL}/support', headers=admin).status_code == 200
    listed = test_client.get(URL, headers=admin).json()['data']['data']
    assert [namespace['name'] for namespace in listed.pop('namespaces')] == ['default']
    assert listed == {'count': 1, 'enforcement': 'off'}


async def test_creating_an_existing_namespace_is_a_409(test_client, admin):
    body = {'name': 'support'}
    test_client.post(URL, headers=admin, json=body)

    response = test_client.post(URL, headers=admin, json=body)

    assert response.status_code == 409
    assert "'support' already exists" in response.json()['meta']['error']


async def test_a_missing_namespace_is_a_404(test_client, admin):
    url = f'{URL}/missing'

    assert (
        test_client.patch(url, headers=admin, json={'description': 'x'}).status_code
        == 404
    )
    assert test_client.delete(url, headers=admin).status_code == 404


@pytest.mark.parametrize(
    'body',
    [
        {},
        {'name': None},
        {'id': 'new', 'description': 'x'},
    ],
)
async def test_update_takes_a_name_a_description_and_nothing_else(
    test_client, admin, body
):
    test_client.post(URL, headers=admin, json={'name': 'support'})

    response = test_client.patch(f'{URL}/support', headers=admin, json=body)

    assert response.status_code == 422


async def test_a_renamed_namespace_answers_to_both_names(test_client, admin):
    made = test_client.post(URL, headers=admin, json={'name': 'support'})
    id = made.json()['data']['data']['id']

    renamed = test_client.patch(
        f'{URL}/support', headers=admin, json={'name': 'helpdesk'}
    )

    assert renamed.status_code == 200
    found = renamed.json()['data']['data']
    assert (found['id'], found['name'], found['old_names']) == (
        id,
        'helpdesk',
        ['support'],
    )
    for name in ('support', 'helpdesk'):
        changed = test_client.patch(
            f'{URL}/{name}', headers=admin, json={'description': name}
        )
        assert changed.json()['data']['data']['id'] == id


async def test_names_that_cannot_be_given_or_taken_away_are_a_409(test_client, admin):
    for name in ('support', 'sales'):
        test_client.post(URL, headers=admin, json={'name': name})

    for name, new_name in [('support', 'sales'), ('default', 'x')]:
        response = test_client.patch(
            f'{URL}/{name}', headers=admin, json={'name': new_name}
        )
        assert response.status_code == 409


async def test_deleting_a_namespace_in_use_is_a_409_with_its_contents(
    test_client, admin, test_session
):
    made = test_client.post(URL, headers=admin, json={'name': 'support'})
    id = made.json()['data']['data']['id']
    async with test_session() as session:
        session.add(Agent(name='a', namespace_id=id))
        await session.commit()

    response = test_client.delete(f'{URL}/support', headers=admin)

    assert response.status_code == 409
    assert response.json()['data']['contents'] == {'agents': 1}


async def test_deleting_the_default_namespace_is_a_409(test_client, admin):
    assert test_client.delete(f'{URL}/default', headers=admin).status_code == 409


MANAGING = [
    ('POST', URL, {'name': 'new'}),
    ('PATCH', f'{URL}/support', {'description': 'x'}),
    ('DELETE', f'{URL}/support', None),
]


@pytest.mark.parametrize('method, url, body', MANAGING)
async def test_managing_needs_an_admin(
    test_client, seed_session, auth_headers, patch_is_admin, method, url, body
):
    await seed_session()
    patch_is_admin(is_admin=False)

    response = test_client.request(method, url, headers=auth_headers, json=body)

    assert response.status_code == 403


@pytest.mark.parametrize('method, url, body', MANAGING)
async def test_managing_needs_a_signed_in_user(test_client, method, url, body):
    assert test_client.request(method, url, json=body).status_code == 401
