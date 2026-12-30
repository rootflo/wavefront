"""
Utility functions for processing inference inputs
"""

import base64
from typing import Any, List, Union
from authz_module.enforcement import NamespaceDenied, refuse, sees_everything
from fastapi import HTTPException, status
from flo_ai import (
    AssistantMessage,
    TextMessageContent,
    ImageMessageContent,
    DocumentMessageContent,
    UserMessage,
)
from common_module.log.logger import logger
from agents_module.utils.mime_type_utils import (
    ensure_safe_file_name,
    ensure_supported_document_mime_type,
    ensure_supported_image_mime_type,
    split_data_url,
)


def _refuse_storage_address(url: Any) -> None:
    """The model provider reads such an address with our credentials, and nothing
    says whose file it is. Web addresses are fetched like anyone would."""
    if sees_everything() or not isinstance(url, str):
        return
    if url.strip().lower().startswith(('gs://', 's3://')):
        refuse(
            NamespaceDenied(
                'document_url cannot be a storage address. Send the file as '
                'document_base64, or use a web address.',
                400,
            ),
            'document_url',
        )


def process_inference_inputs(
    inputs: Union[List[dict | str], str],
) -> Union[UserMessage, List[Union[UserMessage, AssistantMessage]]]:
    """
    Process inputs for inference, handling both string and list inputs with ImageMessage processing

    Args:
        inputs: Input data - can be a string or list containing strings and ImageMessage objects

    Returns:
        Union[str, List]: Processed inputs ready for inference

    Raises:
        HTTPException: 400 Bad Request if base64 image data is invalid
    """
    # Process inputs based on type
    if isinstance(inputs, str):
        return UserMessage(content=inputs)
    else:
        resolved_inputs = []
        for index, input_item in enumerate(inputs):
            if input_item.get('role') == 'assistant':
                resolved_inputs.append(
                    AssistantMessage(content=input_item.get('content'))
                )
            elif input_item.get('role') == 'user':
                input_content = input_item.get('content', {})
                if is_image_message(input_content):
                    raw_image = input_content.get('image_base64')

                    # Anything that is not a string cannot be parsed or
                    # forwarded. Caught here so it keeps its own error rather
                    # than reaching the mime gate as an unresolvable type.
                    if not isinstance(raw_image, str):
                        logger.error(
                            f'Error processing ImageMessage base64 at input index '
                            f'{index}: expected a string, '
                            f'got {type(raw_image).__name__}'
                        )
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=(
                                'Invalid base64 image data: expected a string, '
                                f'got {type(raw_image).__name__}'
                            ),
                        )

                    # The shared helper, so this resolves a data URL exactly as
                    # validate_inference_inputs_media does for the async
                    # endpoints — same handling of parameters before `;base64`,
                    # of casing, and of a non-image mime declared on an image
                    # field. A local regex here had diverged on all three.
                    data_url_mime, stripped_image = split_data_url(raw_image)
                    if stripped_image is not None:
                        image_base64 = stripped_image
                        image_mime_type = data_url_mime
                    else:
                        image_base64 = raw_image
                        image_mime_type = input_content.get('mime_type')

                    image_mime_type = ensure_supported_image_mime_type(
                        mime_type=image_mime_type,
                        # Passed so the gate can check the magic bytes, not
                        # just the caller's description of them. Without it
                        # this path would accept a script as an image while
                        # the async path rejected it.
                        base64_value=image_base64,
                        file_name=input_content.get('file_name'),
                        index=index,
                    )
                    ensure_safe_file_name(input_content.get('file_name'), index)

                    resolved_inputs.append(
                        UserMessage(
                            content=ImageMessageContent(
                                base64=image_base64,
                                mime_type=image_mime_type,
                                file_name=input_content.get('file_name'),
                            ),
                        )
                    )
                elif is_doc_message(input_content):
                    _refuse_storage_address(input_content.get('document_url'))
                    raw_document = input_content.get('document_base64')

                    document_mime_type = ensure_supported_document_mime_type(
                        mime_type=input_content.get('mime_type'),
                        base64_value=raw_document,
                        file_name=input_content.get('file_name'),
                        url=input_content.get('document_url'),
                        index=index,
                    )
                    ensure_safe_file_name(input_content.get('file_name'), index)

                    # Documents arrive as a `data:` URL just as often as images
                    # do. The prefix has to come off here: every provider feeds
                    # `.base64` straight to a decoder, and `data:...` decodes to
                    # garbage rather than failing loudly.
                    _, stripped_document = split_data_url(raw_document)
                    document_base64 = (
                        stripped_document
                        if stripped_document is not None
                        else raw_document
                    )

                    # Strict, as the async endpoints already are at enqueue. A
                    # lenient decode drops anything outside the alphabet, so
                    # `!!!!` would reach the model as an empty file.
                    if document_base64 is not None:
                        try:
                            base64.b64decode(document_base64, validate=True)
                        except (ValueError, TypeError) as exc:
                            raise HTTPException(
                                status_code=status.HTTP_400_BAD_REQUEST,
                                detail=(
                                    f'Invalid base64 document data at index '
                                    f'{index}: {exc}'
                                ),
                            )

                    resolved_inputs.append(
                        UserMessage(
                            content=DocumentMessageContent(
                                base64=document_base64,
                                mime_type=document_mime_type,
                                url=input_content.get('document_url'),
                                file_name=input_content.get('file_name'),
                            )
                        )
                    )
                elif is_text_message(input_content):
                    resolved_inputs.append(
                        UserMessage(
                            content=TextMessageContent(text=input_item.get('content'))
                        )
                    )
                else:
                    # The item itself is deliberately not echoed: on the media
                    # branches it carries the base64 payload, so reflecting it
                    # sends a multi-megabyte body back for a 400. The index
                    # locates it for the caller.
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=(
                            f'Invalid input at index {index}: content must be a '
                            'string, an image or a document'
                        ),
                    )
            else:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f'Invalid input at index {index}: role must be '
                        "'user' or 'assistant'"
                    ),
                )

    return resolved_inputs


def validate_inference_inputs_media(
    inputs: Union[List[dict | str], str],
) -> None:
    """Gate the mime types of an inference request's media inputs.

    For the synchronous endpoints `process_inference_inputs` already gates as
    it builds the messages. The async endpoints enqueue the raw payload and
    only resolve it inside the worker, so without this the caller would get a
    202 and discover the unsupported file as a failed execution later — after
    the bytes had already been uploaded to cloud storage. Call this before
    enqueueing.

    Args:
        inputs: The raw `inputs` field from the request body

    Raises:
        HTTPException: 400 Bad Request if a media input's mime type is not
            supported
    """
    if isinstance(inputs, str):
        return

    for index, input_item in enumerate(inputs):
        if not isinstance(input_item, dict):
            continue
        if input_item.get('role') == 'assistant':
            continue

        input_content = input_item.get('content')
        if not isinstance(input_content, dict):
            continue

        if is_image_message(input_content):
            ensure_supported_image_mime_type(
                mime_type=input_content.get('mime_type'),
                base64_value=input_content.get('image_base64'),
                file_name=input_content.get('file_name'),
                url=input_content.get('image_url'),
                index=index,
            )
            ensure_safe_file_name(input_content.get('file_name'), index)
        elif is_doc_message(input_content):
            _refuse_storage_address(input_content.get('document_url'))
            ensure_supported_document_mime_type(
                mime_type=input_content.get('mime_type'),
                base64_value=input_content.get('document_base64'),
                file_name=input_content.get('file_name'),
                url=input_content.get('document_url'),
                index=index,
            )
            ensure_safe_file_name(input_content.get('file_name'), index)


def is_image_message(input_item: dict) -> bool:
    """
    Check if the input item is an instance of ImageMessage

    Args:
        input_item: Input item to check
    Returns:
        bool: True if input_item is an ImageMessage, False otherwise

    """
    return (
        'image_url' in input_item
        or 'image_base64' in input_item
        or 'image_bytes' in input_item
        or 'image_file_path' in input_item
    )


def is_doc_message(input_item: dict) -> bool:
    """
    Check if the input item is an instance of DocumentMessage

    Args:
        input_item: Input item to check
    Returns:
        bool: True if input_item is a DocumentMessage, False otherwise
    """
    return (
        'document_url' in input_item
        or 'document_base64' in input_item
        or 'document_bytes' in input_item
        or 'document_file_path' in input_item
    )


def is_text_message(input_item: Any) -> bool:
    """
    Check if the input item is an instance of TextMessage

    Args:
        input_item: Input item to check
    Returns:
        bool: True if input_item is a TextMessage, False otherwise
    """
    return isinstance(input_item, str)
