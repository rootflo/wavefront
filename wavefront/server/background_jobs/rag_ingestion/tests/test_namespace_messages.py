"""The knowledge base's namespace goes with the messages, next to its id."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from common_module.runtime_settings import RuntimeSettings
from flo_stream.message_processor import ProcessingResult
from rag_ingestion.models.doc_content import DocContent
from rag_ingestion.processors import kb_storage_processor
from rag_ingestion.processors.file_processor import DocumentType
from rag_ingestion.processors.kb_storage_processor import (
    KbStorageInsights,
    KbStorageProcessor,
)
from rag_ingestion.service.index_status_publisher import IndexStatusPublisher
from rag_ingestion.service.kb_rag_storage import EmbeddingsToStore, KBRagStorage
from rag_ingestion.stream.rag_streamer import RagStreamListener

SETTINGS = RuntimeSettings(
    app_env='production',
    floware_base_url='http://localhost:8001',
    allowed_origins=('http://localhost:5173',),
    worker_count=1,
    uvicorn_log_level='critical',
)


def received(**body):
    listener = object.__new__(RagStreamListener)
    message = SimpleNamespace(
        id='msg-1',
        ack_id='msg-1',
        body={'bucket': 'b', 'name': 'n', 'kb_id': 'kb-1', **body},
    )
    [event] = listener.get_event_messages([message])
    return event


@pytest.mark.parametrize(
    'body, namespace_id', [({'namespace_id': 'ns-a'}, 'ns-a'), ({}, None)]
)
def test_the_namespace_is_read_from_the_message(body, namespace_id):
    assert received(**body).namespace_id == namespace_id


@pytest.mark.parametrize('namespace_id', ['ns-a', None])
async def test_statuses_and_embeddings_carry_it(namespace_id):
    with (
        patch.object(kb_storage_processor, 'KBRagStorage'),
        patch.object(kb_storage_processor, 'ImageEmbedding'),
    ):
        processor = KbStorageProcessor(
            storage_manager=MagicMock(),
            kms_cipher=None,
            index_status_publisher=MagicMock(),
            inference_service_url='http://inference:8003',
            runtime_settings=SETTINGS,
        )
    named = {'namespace_id': namespace_id} if namespace_id else {}
    message = received(doc_id='doc-1', file_type='text/plain', **named)
    processor.storage_manager.read_file.return_value = b'text'

    result = await processor.process(message)

    assert result.insights.namespace_id == namespace_id
    publish = processor.index_status_publisher.publish
    assert publish.call_args.kwargs.get('namespace_id') == namespace_id


@pytest.mark.parametrize('namespace_id', ['ns-a', None])
def test_the_upload_names_it_only_when_it_is_known(namespace_id):
    storage = KBRagStorage(
        inference_service_url='http://inference:8003', runtime_settings=SETTINGS
    )
    with patch.object(storage, '_upload_doc_wise_embeddings') as upload:
        storage.upload_embedding_with_retry(
            [EmbeddingsToStore([], 'doc-1', 'kb-1', DocumentType.PDF, namespace_id)]
        )

    [payload] = upload.call_args.args[0]
    assert payload.get('namespace_id') == namespace_id
    assert ('namespace_id' in payload) == bool(namespace_id)


def test_storing_names_it_for_text_and_images():
    with (
        patch.object(kb_storage_processor, 'KBRagStorage'),
        patch.object(kb_storage_processor, 'ImageEmbedding'),
    ):
        processor = KbStorageProcessor(
            storage_manager=MagicMock(),
            kms_cipher=None,
            index_status_publisher=MagicMock(),
            inference_service_url='http://inference:8003',
            runtime_settings=SETTINGS,
        )
    processor.image_embedding.embed_images.return_value = [
        SimpleNamespace(embedding=MagicMock(), error=None)
    ]
    processor.kb_rag_storage.process_document.return_value = [MagicMock()]
    response = processor.kb_rag_storage.upload_embedding_with_retry.return_value
    response.json.return_value = {'data': {}}
    insights = [
        ProcessingResult[KbStorageInsights](
            success=True,
            insights=KbStorageInsights(
                doc_id=doc_id,
                doc_content=DocContent(content=b'x', document_type=document_type),
                kb_id='kb-1',
                file_type=document_type,
                namespace_id='ns-a',
            ),
        )
        for doc_id, document_type in (
            ('doc-1', DocumentType.TEXT),
            ('doc-2', DocumentType.IMAGE),
        )
    ]
    publish = processor.index_status_publisher.publish

    assert processor.store(insights) is True
    upload = processor.kb_rag_storage.upload_embedding_with_retry
    stored = upload.call_args.kwargs['embeddings']
    assert [embeddings.namespace_id for embeddings in stored] == ['ns-a', 'ns-a']
    assert [c.kwargs['namespace_id'] for c in publish.call_args_list] == ['ns-a'] * 2

    publish.reset_mock()
    processor.store(insights, is_failed=True)
    assert [c.kwargs['namespace_id'] for c in publish.call_args_list] == ['ns-a'] * 2


def test_the_status_event_names_it():
    cache = MagicMock()

    IndexStatusPublisher(cache).publish(
        'doc-1', 'kb-1', MagicMock(value='COMPLETE'), namespace_id='ns-a'
    )

    assert cache.xadd.call_args.args[1]['namespace_id'] == 'ns-a'
