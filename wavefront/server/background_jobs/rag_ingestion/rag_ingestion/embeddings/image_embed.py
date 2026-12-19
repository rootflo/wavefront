import base64
from dataclasses import dataclass
from typing import Any, List, Optional

import flo_lib.http as httpx
from flo_utils.utils.log import logger

from rag_ingestion.embeddings.inference_http import post_with_retry
from rag_ingestion.models.knowledge_base_embeddings import KnowledgeBaseEmbeddingObject

# Statuses that mean "this batch is bad", so retrying image by image isolates
# the failure: 400 (an image can't be decoded), 413 (batch over the service's
# limit). Anything else (429, auth, 5xx) is about the service, not the images;
# one call per image would only add load, so the chunk fails and is retried later.
PER_IMAGE_FALLBACK_STATUSES = {400, 413}

# Every saved image gets a DINO and a CLIP vector: the inference service is
# asked for both by name. If CLIP is not loaded there (INFERENCE_LOAD_CLIP
# false) it answers 400 and indexing fails, rather than saving DINO only.
SAVE_MODELS = ['dino', 'clip']


@dataclass
class ImageEmbeddingResult:
    """Outcome for one image: exactly one of embedding / error is set."""

    embedding: Optional[KnowledgeBaseEmbeddingObject] = None
    error: Optional[Exception] = None


class ImageEmbedding:
    """Image embeddings via the inference service: DINO and CLIP for every
    image."""

    def __init__(
        self,
        inference_service_url: str,
        batch_size: int | str = 8,
        max_retries: int = 3,
        initial_delay: float = 1.0,
    ):
        if not inference_service_url:
            raise ValueError(
                'model.inference_service_url must be set for image embedding API calls'
            )
        base = inference_service_url.rstrip('/')
        self._embed_url = f'{base}/inference/v1/query/embeddings'
        self._embed_batch_url = f'{base}/inference/v1/query/embeddings/batch'
        self.batch_size = max(1, int(batch_size))
        self.max_retries = max_retries
        self.initial_delay = initial_delay
        # Inference runs on CPU and serialises requests, so a batch can wait
        # behind others before it even starts; allow for that in the read timeout.
        self._client = httpx.Client(timeout=httpx.Timeout(300.0, connect=30.0))
        logger.info(
            f'Image embedding endpoint: {self._embed_batch_url} '
            f'(batch size {self.batch_size})'
        )

    def embed_image(self, file_content: bytes) -> KnowledgeBaseEmbeddingObject:
        body = self._post_with_retry(
            self._embed_url,
            {'image_data': self._encode(file_content), 'models': SAVE_MODELS},
        )
        clip, dino = self._parse_response(body, expected_count=None)
        return self._to_embedding(clip, dino)

    def embed_images(self, contents: List[bytes]) -> List[ImageEmbeddingResult]:
        """Embed images in batches of at most `batch_size`.

        Returns one result per input, in order. A failure affects only the
        images it applies to: if the service rejects a batch as invalid (e.g.
        one image cannot be decoded), that batch is retried one image at a
        time so only the bad image fails.
        """
        results: List[ImageEmbeddingResult] = []
        for start in range(0, len(contents), self.batch_size):
            results.extend(self._embed_chunk(contents[start : start + self.batch_size]))
        return results

    def _embed_chunk(self, chunk: List[bytes]) -> List[ImageEmbeddingResult]:
        try:
            body = self._post_with_retry(
                self._embed_batch_url,
                {
                    'image_batch': [self._encode(content) for content in chunk],
                    'models': SAVE_MODELS,
                },
            )
            clips, dinos = self._parse_response(body, expected_count=len(chunk))
        except httpx.HTTPStatusError as err:
            if err.response.status_code not in PER_IMAGE_FALLBACK_STATUSES:
                return [ImageEmbeddingResult(error=err) for _ in chunk]
            logger.warning(
                f'Batch of {len(chunk)} images rejected with '
                f'{err.response.status_code}: {err.response.text}; '
                'retrying one image at a time'
            )
            return [self._embed_one(content) for content in chunk]
        except Exception as err:
            return [ImageEmbeddingResult(error=err) for _ in chunk]
        return [
            ImageEmbeddingResult(embedding=self._to_embedding(clip, dino))
            for clip, dino in zip(clips or [None] * len(dinos), dinos)
        ]

    def _embed_one(self, content: bytes) -> ImageEmbeddingResult:
        try:
            return ImageEmbeddingResult(embedding=self.embed_image(content))
        except Exception as err:
            return ImageEmbeddingResult(error=err)

    def _post_with_retry(self, url: str, payload: dict) -> Any:
        return post_with_retry(
            self._client, url, payload, self.max_retries, self.initial_delay
        )

    @staticmethod
    def _encode(content: bytes) -> str:
        return base64.b64encode(content).decode('ascii')

    @staticmethod
    def _parse_response(body: Any, expected_count: Optional[int]):
        """Pull the CLIP and DINO vectors out of a (batch) embedding response.

        The response is a list of one-key entries, one per model, e.g.
        ``[{"clip": ...}, {"dino": ...}]``. Entries are found by name, not by
        position. Both are required (SAVE_MODELS): a reply missing either is
        an error, never saved with one vector.

        Returns (clip, dino): single vectors when expected_count is None, else
        lists of expected_count vectors.
        """
        embeddings = (
            body.get('data', {}).get('response') if isinstance(body, dict) else None
        )
        if not isinstance(embeddings, list) or not embeddings:
            raise ValueError(
                f'Unexpected embedding response shape — expected a non-empty list: {body!r}'
            )

        vectors = {}
        for entry in embeddings:
            if isinstance(entry, dict):
                vectors.update(entry)
        missing = [name for name in ('dino', 'clip') if not vectors.get(name)]
        if missing:
            raise ValueError(
                f'Missing {" and ".join(m.upper() for m in missing)} embedding '
                f'in response: {body!r}'
            )

        clip, dino = vectors['clip'], vectors['dino']
        if expected_count is not None and (
            len(dino) != expected_count or len(clip) != expected_count
        ):
            raise ValueError(
                f'Expected {expected_count} embeddings per model, got '
                f'{len(clip)} CLIP and {len(dino)} DINO'
            )
        return clip, dino

    @staticmethod
    def _to_embedding(
        clip: Optional[List[float]], dino: List[float]
    ) -> KnowledgeBaseEmbeddingObject:
        return KnowledgeBaseEmbeddingObject(
            embedding_vector=clip or [],
            embedding_vector_1=dino,
            chunk_text='image data',
            chunk_index='chunk_0',
        )
