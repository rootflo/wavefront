"""Image embedding cache, and the wrapper the image endpoints call.

The same loan crop is sent here up to three times within minutes (blacklist
search, repeat-pledge search, indexing). The cache keys each vector on the
model and a hash of the image bytes, one entry per model, so each model runs
once per image: the searches ask for DINO only, and indexing (CLIP and DINO)
then runs CLIP only.

``CachedImageEmbedding`` wraps the image model (real or mock):

1. hash each image and read the cache for every (image, model) pair the
   request needs; a request fully answered by the cache returns at once,
   without a model rate-limit slot or the model lock;
2. otherwise refuse with a 429 at once if the model limit is full (a peek,
   which uses no slot), then take the compute lock and check the cache again
   (another request may have just stored the same vectors); only if pairs
   are still missing, take a model rate-limit slot, run the model on them,
   store the new vectors, and return everything in request order. A request
   answered by that second check uses no slot.

The cache is optional (``[embedding_cache] enabled``; never used in mock
mode, see models.setup) and fails open: a Redis error is treated as a miss
and never fails a request, and after one, every request skips Redis for a
while (``EmbeddingCache``'s circuit breaker), so an outage costs at most one
timeout per pause, not one per request. With no cache the wrapper only
applies the model rate limit.

No torch import: mock mode uses this too.
"""

import base64
import hashlib
import json
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from common_module.log.logger import logger
from inference_app.middleware.rate_limiter import SlidingWindowRateLimiter
from inference_app.service.model_ids import model_id, resolve_models

# One image's vectors, by model: {'dino': [...]} or {'clip': [...], 'dino': [...]}
Vectors = Dict[str, List[float]]
# (image index in the request, model name)
Pair = Tuple[int, str]

LOG_PREFIX = '[embedding_cache]'
_HASH_LOG_CHARS = 12


class ModelRateLimitedError(Exception):
    """The model rate limit is full; the request should be retried later."""

    def __init__(self, retry_after: float):
        super().__init__('Rate limit exceeded for embedding requests')
        self.retry_after = retry_after


def image_digest(image_bytes: bytes) -> str:
    """SHA-256 of the decoded image bytes, hex."""
    return hashlib.sha256(image_bytes).hexdigest()


def encode_vectors(vectors: Vectors) -> str:
    """Vectors as compact text (the shared CacheManager stores strings).

    Each vector is packed as little-endian float32 when that is exact (real
    model outputs are float32), else float64, then base64: about 5.5 KB for a
    1024-number DINO vector. Decoding gives back the same Python floats.
    """
    packed = {}
    for name, vector in vectors.items():
        as_f64 = np.asarray(vector, dtype=np.float64)
        as_f32 = as_f64.astype('<f4')
        if np.array_equal(as_f32.astype(np.float64), as_f64):
            dtype, raw = 'f4', as_f32.tobytes()
        else:
            dtype, raw = 'f8', as_f64.astype('<f8').tobytes()
        packed[name] = [dtype, base64.b64encode(raw).decode('ascii')]
    return json.dumps(packed, separators=(',', ':'))


def decode_vectors(text: str) -> Vectors:
    vectors = {}
    for name, (dtype, data) in json.loads(text).items():
        if dtype not in ('f4', 'f8'):
            raise ValueError(f'unknown vector dtype {dtype!r}')
        array = np.frombuffer(base64.b64decode(data), dtype=f'<{dtype}')
        vectors[name] = array.astype(np.float64).tolist()
    return vectors


class EmbeddingCache:
    """Reads and writes image vectors in Redis through the shared
    CacheManager (namespace ``inference``).

    Circuit breaker: the first Redis error makes every request skip Redis for
    ``outage_backoff_seconds`` (reads return misses, writes are dropped, with
    no waiting). The service then runs as if the cache were off. Once the
    pause is over, the next call tries Redis again: if it works the cache is
    back for everyone, if not Redis is skipped for another pause. One
    instance is shared by all requests, so this also stops one request from
    waiting on Redis more than once (its second read and its write skip).
    """

    def __init__(
        self,
        cache_manager: Any,
        ttl_seconds: int,
        key_version: str,
        outage_backoff_seconds: float = 30,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.cache_manager = cache_manager
        self.ttl_seconds = int(ttl_seconds)
        self.key_version = key_version
        self.outage_backoff_seconds = float(outage_backoff_seconds)
        self._clock = clock
        # Redis is used again once clock() reaches this.
        self._skip_until = 0.0
        # True from a failure until the next successful Redis call.
        self._in_outage = False
        self._lock = threading.Lock()

    def key(self, model: str, digest: str) -> str:
        """One entry per image and model: ``emb:<version>:<model id>:<sha256>``."""
        return f'emb:{self.key_version}:{model}:{digest}'

    def available(self) -> bool:
        """False while Redis is being skipped after a failure."""
        return self._clock() >= self._skip_until

    def _mark_failed(self, operation: str, error: Exception) -> None:
        with self._lock:
            new_outage = not self._in_outage
            self._in_outage = True
            self._skip_until = self._clock() + self.outage_backoff_seconds
        # One warning when an outage starts (and the error stays visible in
        # CacheManager's own log); not one per request while Redis is down.
        if new_outage:
            logger.warning(
                f'{LOG_PREFIX} Redis {operation} failed ({type(error).__name__}); '
                f'skipping the cache for {self.outage_backoff_seconds:g}s, then '
                'retrying. Images are embedded by the model meanwhile.'
            )

    def _mark_succeeded(self) -> None:
        if not self._in_outage:
            return
        with self._lock:
            recovered = self._in_outage
            self._in_outage = False
        if recovered:
            logger.info(f'{LOG_PREFIX} Redis reachable again; cache back on')

    def get_many(self, keys: Sequence[str]) -> List[Optional[Vectors]]:
        found: List[Optional[Vectors]] = [None] * len(keys)
        if not self.available():
            return found
        for index, key in enumerate(keys):
            try:
                text = self.cache_manager.get_str(key)
            except Exception as e:
                self._mark_failed('read', e)
                break
            self._mark_succeeded()
            if text is None:
                continue
            try:
                found[index] = decode_vectors(text)
            except Exception as e:
                logger.warning(
                    f'{LOG_PREFIX} Ignoring unreadable cache entry {key}: '
                    f'{type(e).__name__}'
                )
        return found

    def set_many(self, entries: Sequence[Tuple[str, Vectors]]) -> None:
        if not self.available():
            return
        for key, vectors in entries:
            try:
                self.cache_manager.add(
                    key, encode_vectors(vectors), expiry=self.ttl_seconds
                )
            except Exception as e:
                self._mark_failed('write', e)
                break
            self._mark_succeeded()


def _remap_image_index(message: str, original_indexes: Sequence[int]) -> str:
    """The model reports a bad image by its position in the batch it was
    given (the cache misses); report its position in the request instead."""

    def replace(match: 're.Match[str]') -> str:
        position = int(match.group(1))
        if position < len(original_indexes):
            return f'index {original_indexes[position]}'
        return match.group(0)

    return re.sub(r'index (\d+)', replace, message, count=1)


class CachedImageEmbedding:
    """The image model behind the embedding endpoints: same
    ``query_embed`` / ``query_embed_batch`` interface and response shapes,
    including the optional ``models`` argument (None = DINO only).

    Vectors are cached per (image, model), so a request for DINO followed by
    one for CLIP and DINO runs only CLIP the second time.
    """

    def __init__(
        self,
        model: Any,
        cache: Optional[EmbeddingCache],
        model_rate_limiter: Optional[SlidingWindowRateLimiter],
    ):
        self.model = model
        self.cache = cache
        self.model_rate_limiter = model_rate_limiter
        self.model_names: List[str] = list(model.model_names)
        # Serialises "check the cache again, then compute" so two requests
        # that missed on the same image don't both run the model.
        self._compute_lock = threading.Lock()

    def query_embed(
        self, image_content: bytes, models: Optional[List[str]] = None
    ) -> List[Dict[str, List[float]]]:
        names = resolve_models(models, self.model_names)
        vectors = self._embed([image_content], names, batch=False)[0]
        return [{name: vectors[name]} for name in names]

    def query_embed_batch(
        self, image_batch: List[bytes], models: Optional[List[str]] = None
    ) -> List[Dict[str, List[List[float]]]]:
        names = resolve_models(models, self.model_names)
        if not image_batch:
            return []
        vectors = self._embed(image_batch, names, batch=True)
        return [{name: [v[name] for v in vectors]} for name in names]

    def _embed(
        self, images: List[bytes], names: List[str], batch: bool
    ) -> List[Vectors]:
        digests = [image_digest(image) for image in images]
        # (image index, model name) for every vector the request needs.
        pairs = [(i, name) for i in range(len(images)) for name in names]
        keys: Dict[Pair, str] = (
            {(i, name): self.cache.key(model_id(name), digests[i]) for i, name in pairs}
            if self.cache
            else {}
        )
        # False while Redis is being skipped after a failure: logged as
        # cache=skipped, so a skipped cache isn't mistaken for a miss.
        cache_consulted = bool(self.cache) and self.cache.available()
        found: List[Vectors] = [{} for _ in images]
        hits = self._fill_from_cache(found, pairs, keys)
        model_ms = 0

        missing = [(i, name) for i, name in pairs if name not in found[i]]
        if missing:
            # Refuse now if the model limit is already full, rather than
            # after waiting for the lock; but take the slot only below, once
            # the model is sure to run.
            self._check_model_slot()
            with self._compute_lock:
                # Stored by another request while this one waited: no model
                # run, so no model slot either.
                hits += self._fill_from_cache(found, missing, keys)
                missing = [(i, name) for i, name in missing if name not in found[i]]
                if missing:
                    self._acquire_model_slot()
                    started = time.monotonic()
                    self._compute(images, missing, found, batch)
                    model_ms = round((time.monotonic() - started) * 1000)
                    if self.cache:
                        self.cache.set_many(
                            [
                                (keys[(i, name)], {name: found[i][name]})
                                for i, name in missing
                            ]
                        )

        if self.cache:
            self._log(
                len(images), names, hits, len(pairs), model_ms, digests, cache_consulted
            )
        return found

    def _fill_from_cache(
        self, found: List[Vectors], pairs: Sequence[Pair], keys: Dict[Pair, str]
    ) -> int:
        """Read ``pairs`` from the cache into ``found``; returns the hits."""
        if not self.cache or not pairs:
            return 0
        hits = 0
        for (i, name), vectors in zip(
            pairs, self.cache.get_many([keys[pair] for pair in pairs])
        ):
            # An entry without this model's vector can't answer for it.
            if vectors is not None and name in vectors:
                found[i][name] = vectors[name]
                hits += 1
        return hits

    def _check_model_slot(self) -> None:
        """Raise if the model limit is full now; uses no slot."""
        if self.model_rate_limiter is None:
            return
        retry_after = self.model_rate_limiter.peek()
        if retry_after is not None:
            raise ModelRateLimitedError(retry_after)

    def _acquire_model_slot(self) -> None:
        """Take a model slot, just before the model runs."""
        if self.model_rate_limiter is None:
            return
        retry_after = self.model_rate_limiter.acquire()
        if retry_after is not None:
            raise ModelRateLimitedError(retry_after)

    def _compute(
        self,
        images: List[bytes],
        missing: List[Pair],
        found: List[Vectors],
        batch: bool,
    ) -> None:
        """Run the model on the missing (image, model) pairs and put the
        vectors in ``found``. Images missing the same models go to the model
        in one call (usually all of them: a full miss is one call, as
        before), in request order."""
        needed: Dict[int, List[str]] = {}
        for i, name in missing:
            needed.setdefault(i, []).append(name)
        groups: Dict[Tuple[str, ...], List[int]] = {}
        for i, names in needed.items():
            groups.setdefault(tuple(names), []).append(i)

        for names, indexes in groups.items():
            if not batch:
                # A single-image request keeps the model's single-image path,
                # so its vectors are exactly what that path returns.
                entries = self.model.query_embed(images[indexes[0]], models=list(names))
                for entry in entries:
                    found[indexes[0]].update(entry)
                continue
            try:
                entries = self.model.query_embed_batch(
                    [images[i] for i in indexes], models=list(names)
                )
            except ValueError as e:
                raise ValueError(_remap_image_index(str(e), indexes)) from e
            for entry in entries:
                for name, vectors in entry.items():
                    for i, vector in zip(indexes, vectors):
                        found[i][name] = vector

    @staticmethod
    def _log(
        images: int,
        names: List[str],
        hits: int,
        lookups: int,
        model_ms: int,
        digests: List[str],
        cache_consulted: bool = True,
    ) -> None:
        """One line per request. hits counts (image, model) pairs found in
        the cache, out of images x models."""
        if not cache_consulted:
            state = 'skipped'
        else:
            state = 'hit' if hits == lookups else 'miss' if hits == 0 else 'partial'
        hashes = ','.join(d[:_HASH_LOG_CHARS] for d in digests)
        logger.info(
            f'{LOG_PREFIX} cache={state} images={images} models={",".join(names)} '
            f'hits={hits}/{lookups} model_ms={model_ms} hashes={hashes}'
        )
