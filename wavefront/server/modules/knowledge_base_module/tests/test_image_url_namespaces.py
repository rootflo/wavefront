"""An ``image_url`` names a file in storage, so it is checked like any other."""

import base64
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from authz_module import AccessDenied, enforcement
from authz_module.scope import narrowed_to, use_scope
from common_module.response_formatter import ResponseFormatter
from kb_image_fixtures import VALID_IMAGE_BASE64
from knowledge_base_module.controllers.rag_retreival_controller import (
    _resolve_image_data,
)


@pytest.fixture(autouse=True)
def off_afterwards():
    yield
    enforcement.configure('off')


@pytest.mark.parametrize(
    'mode, owner, opened',
    [
        ('off', 'b', True),
        ('report', 'b', True),
        ('enforce', 'a', True),
        ('enforce', 'default', False),
        ('enforce', 'b', False),
    ],
)
async def test_an_image_in_storage(mode, owner, opened):
    enforcement.configure(mode)
    storage = Mock(
        file_protocol=Mock(return_value='s3'),
        get_bucket_key=Mock(return_value=('own', 'kb_1/doc/x.png')),
        read_file=Mock(return_value=base64.b64decode(VALID_IMAGE_BASE64)),
    )
    find_owner = AsyncMock(return_value=owner)
    resolve = _resolve_image_data(
        SimpleNamespace(image_url='s3://own/kb_1/doc/x.png', image_data=None),
        storage,
        ResponseFormatter(),
        partial(enforcement.check_file, own_bucket='own', find_owner=find_owner),
    )

    with use_scope(narrowed_to('a')):
        if opened:
            image, error = await resolve
            assert image and error is None
            return
        with pytest.raises(AccessDenied) as refused:
            await resolve
    assert refused.value.decision.status_code == 404
    storage.read_file.assert_not_called()
