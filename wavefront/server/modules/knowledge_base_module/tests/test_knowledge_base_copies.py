"""A knowledge base and its copy have the same id. ``ns-b`` has the original and
``ns-a`` the copy, with other content."""

import json
import uuid
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from authz_module.scope import narrowed_to, use_scope
from common_module.response_formatter import ResponseFormatter
from db_repo_module.models.knowledge_base_documents import KnowledgeBaseDocuments
from db_repo_module.models.knowledge_bases import KnowledgeBase
from db_repo_module.models.namespace import Namespace
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from fastapi import UploadFile
from knowledge_base_module.controllers.knowledge_base_controller import (
    create_knowledge_base,
    delete_knowledge_base,
    update_knowledge_bases,
)
from knowledge_base_module.controllers.knowledge_base_document_controller import (
    delete_documents,
    get_document_with_id,
    get_documents,
    get_index_status,
    upload_document,
)
from knowledge_base_module.controllers.rag_retreival_controller import (
    DocWiseEmbeddingSchema,
    EmbeddingSchema,
    store_embeddings,
)
from knowledge_base_module.models.knowledge_base_schema import (
    NewKnowledge,
    UpdateKnowledge,
)
from knowledge_base_module.queries.generate_query import QueryGenerator
from sqlalchemy import select
from starlette.datastructures import Headers

A, B = narrowed_to('ns-a'), narrowed_to('ns-b')
KB = uuid.uuid4()
FORMATTER = ResponseFormatter()


@pytest.fixture
def kbs(db_client):
    return SQLAlchemyRepository(model=KnowledgeBase, db_client=db_client)


@pytest.fixture
def documents(db_client):
    return SQLAlchemyRepository(model=KnowledgeBaseDocuments, db_client=db_client)


@pytest.fixture
async def docs(test_session):
    """The original and the copy, each with one document: their ids."""
    ids = {'ns-b': uuid.uuid4(), 'ns-a': uuid.uuid4()}
    async with test_session() as session:
        session.add_all(
            [Namespace(id='ns-a', name='a'), Namespace(id='ns-b', name='b')]
        )
        await session.flush()
        for namespace, original in (('ns-b', True), ('ns-a', False)):
            session.add(
                KnowledgeBase(
                    id=KB,
                    namespace_id=namespace,
                    is_original=original,
                    name='manuals',
                    description=f'of {namespace}',
                    type='text',
                )
            )
        await session.flush()
        for namespace, doc_id in ids.items():
            session.add(
                KnowledgeBaseDocuments(
                    id=doc_id,
                    knowledge_base_id=KB,
                    namespace_id=namespace,
                    file_path=f'{namespace}.txt',
                    file_name=f'{namespace}.txt',
                    file_type='plain',
                    file_size=1,
                )
            )
        await session.commit()
    return ids


async def rows(test_session, model):
    async with test_session() as session:
        return {row.namespace_id: row for row in await session.scalars(select(model))}


def data(response):
    return json.loads(response.body)['data']


async def listed(kbs, documents):
    response = await get_documents(
        kb_id=KB,
        file_type=None,
        query_filter=None,
        offset=0,
        limit=10,
        response_formatter=FORMATTER,
        knowledge_base_repository=kbs,
        knowledge_base_documents_repository=documents,
    )
    return [document['file_name'] for document in data(response)['resources']]


async def test_documents_are_those_of_the_copy_that_is_meant(docs, kbs, documents):
    assert await listed(kbs, documents) == ['ns-b.txt']
    with use_scope(A):
        assert await listed(kbs, documents) == ['ns-a.txt']
        response = await get_index_status(
            kb_id=KB,
            failed_limit=20,
            response_formatter=FORMATTER,
            knowledge_base_repository=kbs,
            knowledge_base_documents_repository=documents,
        )
    assert data(response)['total'] == 1


async def test_one_document_is_found_only_in_its_own_copy(docs, kbs, documents):
    async def get(namespace):
        return await get_document_with_id(
            kb_id=KB,
            document_id=docs[namespace],
            signed_url=False,
            response_formatter=FORMATTER,
            knowledge_base_documents_repository=documents,
            config={},
            cloude_storage_manager=Mock(),
            knowledge_base_repository=kbs,
        )

    with use_scope(A):
        found = await get('ns-a')
        assert (await get('ns-b')).status_code == 400
    resource = data(found)['resources']
    assert resource['file_name'] == 'ns-a.txt'
    assert 'namespace' not in resource and 'namespace_id' not in resource


async def test_deleting_a_document_and_the_copy_twice_keeps_the_original(
    docs, kbs, documents, test_session
):
    embeddings = SimpleNamespace(delete_all=AsyncMock())

    async def delete_document(namespace):
        response = await delete_documents(
            kb_id=KB,
            document_id=docs[namespace],
            response_formatter=FORMATTER,
            knowledge_base_documents_repository=documents,
            knowledge_base_embeddings_repository=embeddings,
            knowledge_base_repository=kbs,
        )
        return response.status_code

    async def delete_base():
        response = await delete_knowledge_base(
            kb_id=KB,
            response_formatter=FORMATTER,
            knowledge_base_repository=kbs,
            cache_manager=Mock(),
        )
        return response.status_code

    with use_scope(A):
        assert await delete_document('ns-b') == 400
        assert await delete_document('ns-a') == 204
        assert await delete_document('ns-a') == 400
        assert await delete_base() == 204
        assert await delete_base() == 400

    assert list(await rows(test_session, KnowledgeBase)) == ['ns-b']
    assert list(await rows(test_session, KnowledgeBaseDocuments)) == ['ns-b']


async def test_updating_changes_only_the_copy(
    docs, kbs, test_session, made_up_namespaces
):
    with use_scope(A):
        response = await update_knowledge_bases(
            kb_id=KB,
            update_base=UpdateKnowledge(description='new'),
            response_formatter=FORMATTER,
            knowledge_base_repository=kbs,
            cache_manager=Mock(),
        )

    assert response.status_code == 200
    found = await rows(test_session, KnowledgeBase)
    assert found['ns-a'].description == 'new'
    assert found['ns-b'].description == 'of ns-b'


async def test_a_name_is_taken_within_a_namespace(docs, kbs):
    async def create(name):
        response = await create_knowledge_base(
            new_base=NewKnowledge(name=name, description='d', type='text'),
            response_formatter=FORMATTER,
            knowledge_base_repository=kbs,
            cache_manager=Mock(),
        )
        return response.status_code

    # Without enforcement a new one goes to `default`, which has no `manuals`.
    assert await create('manuals') == 200
    assert await create('manuals') == 400


async def test_a_rename_is_checked_within_the_namespace(
    docs, kbs, test_session, made_up_namespaces
):
    async with test_session() as session:
        for namespace, name in (('ns-a', 'here'), ('ns-b', 'there')):
            session.add(KnowledgeBase(namespace_id=namespace, name=name, type='text'))
        await session.commit()

    async def rename(name):
        response = await update_knowledge_bases(
            kb_id=KB,
            update_base=UpdateKnowledge(name=name),
            response_formatter=FORMATTER,
            knowledge_base_repository=kbs,
            cache_manager=Mock(),
        )
        return response.status_code

    with use_scope(A):
        assert await rename('here') == 400
        assert await rename('there') == 200


async def test_an_upload_to_the_copy_is_filed_under_it(
    docs, kbs, documents, test_session
):
    storage, queue = Mock(), Mock()
    content = b'text'
    file = UploadFile(
        filename='new.txt',
        file=BytesIO(content),
        size=len(content),
        headers=Headers({'content-type': 'text/plain'}),
    )

    with use_scope(A):
        response = await upload_document(
            kb_id=KB,
            file=file,
            metadata=None,
            response_formatter=FORMATTER,
            knowledge_base_repository=kbs,
            knowledge_base_documents_repository=documents,
            cloud_storage=storage,
            message_queue=queue,
            config={'storage': {'application_bucket': 'bucket'}},
        )

    assert response.status_code == 200
    message = queue.add_message.call_args.kwargs['message_body']
    assert message['namespace_id'] == 'ns-a'
    assert message['name'].startswith(f'namespaces/ns-a/kb_{KB}/')
    assert storage.save_small_file.call_args.kwargs['key'] == message['name']
    async with test_session() as session:
        stored = await session.get(KnowledgeBaseDocuments, uuid.UUID(message['doc_id']))
    assert (stored.namespace_id, stored.file_path) == ('ns-a', message['name'])


@pytest.mark.parametrize(
    'sent, filters',
    [('ns-a', {'id': KB, 'namespace_id': 'ns-a'}), (None, {'id': KB})],
    ids=['named', 'from an old worker'],
)
async def test_embeddings_are_checked_against_the_named_copy(sent, filters):
    knowledge_bases = SimpleNamespace(find_one=AsyncMock(return_value=None))
    embedding = EmbeddingSchema(
        document_id=uuid.uuid4(),
        kb_id=KB,
        namespace_id=sent,
        chunk_text=['a'],
        chunk_index=['chunk_0'],
    )

    await store_embeddings(
        payload=DocWiseEmbeddingSchema(embeddings=[embedding]),
        response_formatter=FORMATTER,
        knowledge_base_repository=knowledge_bases,
        knowledge_base_embeddings_write_repository=Mock(),
    )

    knowledge_bases.find_one.assert_awaited_once_with(**filters)


def _searches(query_filter):
    generator = QueryGenerator()
    named = {'kb_id': KB, 'namespace_id': 'ns-a'}
    return [
        generator.get_combined_search_query(
            [0.1], {'indices': [], 'values': []}, named, query_filter
        ),
        generator.get_image_embedding_clip([0.1], named, query_filter),
        generator.get_image_embedding_dino([0.1], named, query_filter),
        generator.get_documents_list_query(
            str(KB), filter=query_filter, namespace_id='ns-a'
        ),
    ]


@pytest.mark.parametrize('query_filter', ['', "namespace_id eq 'ns-b'"])
def test_every_search_is_limited_to_the_namespace(query_filter):
    exact = QueryGenerator().get_image_embedding_dino_exact_match(
        [0.1], str(KB), None, None, None, 10, namespace_id='ns-a'
    )

    for sql, params in [*_searches(query_filter), exact]:
        assert 'namespace = :kb_namespace_id' in sql
        # A filter can't choose it, though its field names are bind names too.
        assert params['kb_namespace_id'] == 'ns-a'
    if query_filter:
        # A metadata field of that name keeps the value asked for.
        for _sql, params in _searches(query_filter):
            assert params['namespace_id'] == 'ns-b'
