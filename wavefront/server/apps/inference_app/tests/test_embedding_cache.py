"""
Tests for the image embedding cache and the wrapper the image endpoints call:
one entry per (image, model); hits skip the model, the model limit and the
lock; misses are computed once, for the missing models only; Redis problems
never fail a request. Redis is a dict-backed fake and the model a counting
fake, so nothing loads or connects.
"""

import base64
import threading
import time
from unittest.mock import patch

import numpy as np
import pytest

from dependency_injector import providers
from fastapi.testclient import TestClient

from inference_app.middleware.rate_limiter import SlidingWindowRateLimiter
from inference_app.service import embedding_cache
from inference_app.service.embedding_cache import (
    CachedImageEmbedding,
    EmbeddingCache,
    ModelRateLimitedError,
    decode_vectors,
    encode_vectors,
    image_digest,
)
from inference_app.service.mock_embeddings import MockImageEmbedding
from inference_app.service.model_ids import (
    ModelNotLoadedError,
    model_id,
    resolve_models,
)


class FakeCacheManager:
    """CacheManager's get_str / add over a dict; can be made to fail."""

    def __init__(self):
        self.store = {}
        self.gets = 0
        self.adds = []
        self.add_attempts = 0
        self.fail_reads = False
        self.fail_writes = False

    def get_str(self, key, default=None):
        self.gets += 1
        if self.fail_reads:
            raise ConnectionError('redis down')
        return self.store.get(key, default)

    def add(self, key, value, expiry=3600, nx=False):
        self.add_attempts += 1
        if self.fail_writes:
            raise ConnectionError('redis down')
        self.adds.append((key, expiry))
        self.store[key] = value
        return True


def vector_for(name, image):
    """A float32-exact vector that depends on the model and the image."""
    seed = int.from_bytes(image_digest(name.encode() + image)[:8].encode(), 'big')
    return np.random.default_rng(seed).standard_normal(4).astype(np.float32).tolist()


class CountingModel:
    """Same interface as ImageEmbedding; records what it was asked to embed,
    and for which models."""

    def __init__(self, model_names=('clip', 'dino'), delay=0.0):
        self.model_names = list(model_names)
        self.singles = []
        self.batches = []
        # models= of each call, in call order (singles and batches together)
        self.models_asked = []
        self.delay = delay

    def query_embed(self, image, models=None):
        names = resolve_models(models, self.model_names)
        self.singles.append(image)
        self.models_asked.append(names)
        time.sleep(self.delay)
        if image == b'bad':
            raise ValueError('Failed to decode image: cannot identify image file')
        return [{name: vector_for(name, image)} for name in names]

    def query_embed_batch(self, images, models=None):
        names = resolve_models(models, self.model_names)
        self.batches.append(list(images))
        self.models_asked.append(names)
        time.sleep(self.delay)
        if b'bad' in images:
            raise ValueError(
                f'Failed to decode image at index {images.index(b"bad")}: bad'
            )
        return [{name: [vector_for(name, i) for i in images]} for name in names]

    def calls(self):
        return len(self.singles) + len(self.batches)


def unlimited():
    return SlidingWindowRateLimiter([])


# What indexing asks for; requests that name no models get DINO only.
BOTH = ['dino', 'clip']


@pytest.fixture
def redis():
    return FakeCacheManager()


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def make(redis, model=None, limiter=None, ttl=3600, clock=None, backoff=30):
    model = model or CountingModel()
    cache = EmbeddingCache(
        redis,
        ttl_seconds=ttl,
        key_version='v1',
        outage_backoff_seconds=backoff,
        clock=clock or FakeClock(),
    )
    return CachedImageEmbedding(model, cache, limiter or unlimited()), model


# --- what goes into Redis ------------------------------------------------------


def test_float32_vectors_round_trip_exactly():
    rng = np.random.default_rng(1)
    vectors = {
        'dino': rng.standard_normal(1024).astype(np.float32).tolist(),
        'clip': rng.standard_normal(512).astype(np.float32).tolist(),
    }

    assert decode_vectors(encode_vectors(vectors)) == vectors


def test_vectors_are_always_stored_as_float32():
    stored = decode_vectors(encode_vectors({'dino': [0.1, 1 / 3]}))

    assert stored['dino'] == np.asarray([0.1, 1 / 3], dtype=np.float32).tolist()


def test_mock_vectors_survive_the_cache_unchanged():
    vectors = {
        entry_name: vector
        for entry in MockImageEmbedding().query_embed(_png(), models=['dino', 'clip'])
        for entry_name, vector in entry.items()
    }

    assert decode_vectors(encode_vectors(vectors)) == vectors


def test_float32_vectors_are_stored_compactly():
    vector = np.ones(1024, dtype=np.float32).tolist()

    # 4 bytes a number, base64: about 5.5 KB for a DINO vector
    assert len(encode_vectors({'dino': vector})) < 5600


def test_key_names_the_version_model_and_image_hash(redis):
    wrapper, _ = make(redis, CountingModel(['dino']))

    wrapper.query_embed(b'image')

    [(key, expiry)] = redis.adds
    assert key == f'emb:v1:dinov3-vitl16:{image_digest(b"image")}'
    assert expiry == 3600


def test_one_entry_per_model(redis):
    wrapper, _ = make(redis)

    wrapper.query_embed(b'image', models=BOTH)

    digest = image_digest(b'image')
    assert [key for key, _ in redis.adds] == [
        f'emb:v1:clip-vit-base-patch32:{digest}',
        f'emb:v1:dinov3-vitl16:{digest}',
    ]
    assert list(decode_vectors(redis.store[f'emb:v1:dinov3-vitl16:{digest}'])) == [
        'dino'
    ]


# --- hits and misses -----------------------------------------------------------


def test_second_request_for_the_same_image_skips_the_model(redis):
    wrapper, model = make(redis)

    first = wrapper.query_embed(b'image')
    second = wrapper.query_embed(b'image')

    assert second == first
    assert model.calls() == 1


def test_cached_response_is_identical_to_the_model_response(redis):
    wrapper, model = make(redis)

    cached = (wrapper.query_embed(b'image'), wrapper.query_embed(b'image'))[1]

    assert cached == CountingModel().query_embed(b'image')


def test_single_request_uses_the_single_image_path(redis):
    wrapper, model = make(redis)

    wrapper.query_embed(b'image')

    assert model.singles == [b'image'] and model.batches == []


def test_batch_runs_the_model_on_misses_only_and_keeps_order(redis):
    wrapper, model = make(redis)
    wrapper.query_embed(b'b')
    wrapper.query_embed(b'd')

    response = wrapper.query_embed_batch([b'a', b'b', b'c', b'd'])

    assert model.batches == [[b'a', b'c']]
    assert response == CountingModel().query_embed_batch([b'a', b'b', b'c', b'd'])


def test_fully_cached_batch_never_calls_the_model(redis):
    wrapper, model = make(redis)
    wrapper.query_embed_batch([b'a', b'b'])

    response = wrapper.query_embed_batch([b'b', b'a'])

    assert model.calls() == 1
    assert response == CountingModel().query_embed_batch([b'b', b'a'])


def test_single_and_batch_requests_share_entries(redis):
    # An indexing batch reuses what an earlier single-image search stored.
    wrapper, model = make(redis)
    wrapper.query_embed(b'searched-image')

    wrapper.query_embed_batch([b'searched-image', b'new-image'])

    assert model.batches == [[b'new-image']]


def test_dino_entry_is_shared_whatever_models_are_loaded(redis):
    # Entries are per model: an instance serving DINO only reads the DINO
    # vector an instance with CLIP stored.
    with_clip, _ = make(redis, CountingModel(['clip', 'dino']))
    dino_only, model = make(redis, CountingModel(['dino']))
    with_clip.query_embed(b'image')

    response = dino_only.query_embed(b'image')

    assert model.calls() == 0
    assert response == CountingModel(['dino']).query_embed(b'image')


def test_entry_without_the_models_vector_is_a_miss(redis):
    wrapper, model = make(redis, CountingModel(['dino']))
    key = wrapper.cache.key(model_id('dino'), image_digest(b'image'))
    redis.store[key] = encode_vectors({'clip': [1.0]})

    wrapper.query_embed(b'image')

    assert model.calls() == 1


def test_unreadable_entry_is_a_miss(redis):
    wrapper, model = make(redis, CountingModel(['dino']))
    key = wrapper.cache.key(model_id('dino'), image_digest(b'image'))
    redis.store[key] = 'not json'

    wrapper.query_embed(b'image')

    assert model.calls() == 1


# --- choosing models per request -----------------------------------------------


def test_request_for_dino_runs_and_stores_dino_only(redis):
    wrapper, model = make(redis)

    response = wrapper.query_embed(b'image', models=['dino'])

    assert response == CountingModel().query_embed(b'image', models=['dino'])
    assert model.models_asked == [['dino']]
    assert [key for key, _ in redis.adds] == [
        f'emb:v1:dinov3-vitl16:{image_digest(b"image")}'
    ]


def test_searches_then_indexing_run_each_model_once(redis):
    # Two searches ask for DINO; indexing then asks for DINO and CLIP. DINO
    # runs once (first search) and CLIP once (indexing).
    wrapper, model = make(redis)

    wrapper.query_embed(b'image', models=['dino'])  # first search
    wrapper.query_embed(b'image', models=['dino'])  # second search: hit
    indexed = wrapper.query_embed_batch([b'image'], models=BOTH)  # indexing

    assert model.models_asked == [['dino'], ['clip']]
    assert indexed == CountingModel().query_embed_batch([b'image'], models=BOTH)


def test_batch_with_different_misses_per_image_keeps_order(redis):
    wrapper, model = make(redis)
    wrapper.query_embed(b'a', models=['dino'])  # a: DINO cached
    wrapper.query_embed(b'b', models=BOTH)  # b: both cached
    model.batches.clear()
    model.models_asked.clear()

    response = wrapper.query_embed_batch([b'a', b'b', b'c'], models=BOTH)

    # a needs CLIP; c needs both; b needs nothing
    assert sorted(zip(map(tuple, model.batches), map(tuple, model.models_asked))) == [
        ((b'a',), ('clip',)),
        ((b'c',), ('clip', 'dino')),
    ]
    assert response == CountingModel().query_embed_batch(
        [b'a', b'b', b'c'], models=BOTH
    )


def test_requests_without_models_get_dino_only(redis):
    wrapper, model = make(redis)

    single = wrapper.query_embed(b'image')
    batch = wrapper.query_embed_batch([b'image', b'other'])

    assert [list(entry) for entry in single] == [['dino']]
    assert [list(entry) for entry in batch] == [['dino']]
    assert model.models_asked == [['dino'], ['dino']]


def test_response_keeps_the_loaded_order_and_drops_duplicates(redis):
    wrapper, _ = make(redis)

    single = wrapper.query_embed(b'image', models=['dino', 'clip', 'dino'])
    batch = wrapper.query_embed_batch([b'image'], models=['dino', 'clip'])

    assert [list(entry) for entry in single] == [['clip'], ['dino']]
    assert [list(entry) for entry in batch] == [['clip'], ['dino']]


def test_model_not_loaded_is_refused_before_anything_runs(redis):
    limiter = SlidingWindowRateLimiter([(1, 60.0)], clock=FakeClock())
    wrapper, model = make(redis, CountingModel(['dino']), limiter=limiter)

    for call in (
        lambda: wrapper.query_embed(b'image', models=['clip']),
        lambda: wrapper.query_embed_batch([b'image'], models=['clip', 'dino']),
    ):
        with pytest.raises(ModelNotLoadedError, match='Model not loaded: clip'):
            call()

    assert model.calls() == 0 and redis.gets == 0
    assert limiter.acquire() is None  # the slot is still free


def test_resolve_models():
    loaded = ['clip', 'dino']

    assert resolve_models(None, loaded) == ['dino']
    assert resolve_models(['dino'], loaded) == ['dino']
    assert resolve_models(['dino', 'clip', 'clip'], loaded) == ['clip', 'dino']
    with pytest.raises(ModelNotLoadedError) as raised:
        resolve_models(['clip', 'dino'], ['dino'])
    assert raised.value.names == ['clip']


def test_empty_batch_returns_nothing(redis):
    wrapper, model = make(redis)

    assert wrapper.query_embed_batch([]) == []
    assert model.calls() == 0


# --- Redis problems ------------------------------------------------------------


def test_redis_read_failure_falls_back_to_the_model(redis):
    wrapper, model = make(redis)
    redis.fail_reads = True

    response = wrapper.query_embed(b'image')

    assert response == CountingModel().query_embed(b'image')
    assert model.calls() == 1


def test_one_read_failure_skips_redis_for_the_rest_of_the_request(redis):
    wrapper, model = make(redis)
    redis.fail_reads = True

    wrapper.query_embed_batch([b'a', b'b', b'c'])

    # One failed read; the re-check after the lock and the write skip Redis.
    assert redis.gets == 1
    assert redis.add_attempts == 0
    assert model.calls() == 1


# --- circuit breaker -----------------------------------------------------------


def test_after_a_failure_other_requests_skip_redis_without_waiting(redis):
    clock = FakeClock()
    wrapper, model = make(redis, clock=clock)
    redis.fail_reads = True
    wrapper.query_embed(b'a')

    clock.advance(29)
    for image in (b'b', b'c', b'd'):
        assert wrapper.query_embed(image) == CountingModel().query_embed(image)

    assert redis.gets == 1  # only the first request touched Redis
    assert redis.add_attempts == 0
    assert model.calls() == 4


def test_redis_is_tried_again_after_the_pause_and_the_cache_comes_back(redis):
    clock = FakeClock()
    wrapper, model = make(redis, clock=clock)
    redis.fail_reads = True
    wrapper.query_embed(b'a')

    redis.fail_reads = False  # Redis recovers
    clock.advance(30)
    wrapper.query_embed(b'a')  # tries Redis: a miss (nothing stored), stored now
    wrapper.query_embed(b'a')  # hit

    assert model.calls() == 2
    assert redis.adds  # writes resumed


def test_redis_still_down_after_the_pause_starts_another_pause(redis):
    clock = FakeClock()
    wrapper, _ = make(redis, clock=clock)
    redis.fail_reads = True
    wrapper.query_embed(b'a')

    clock.advance(30)
    wrapper.query_embed(b'b')  # retry fails
    clock.advance(29)
    wrapper.query_embed(b'c')  # inside the new pause: skipped

    assert redis.gets == 2


def test_a_write_failure_also_starts_a_pause(redis):
    clock = FakeClock()
    wrapper, _ = make(redis, clock=clock)
    redis.fail_writes = True
    wrapper.query_embed(b'a')  # read works, write fails

    gets_before = redis.gets
    wrapper.query_embed(b'b')

    assert redis.gets == gets_before
    assert redis.add_attempts == 1


def test_backoff_length_is_configurable(redis):
    clock = FakeClock()
    wrapper, _ = make(redis, clock=clock, backoff=5)
    redis.fail_reads = True
    wrapper.query_embed(b'a')

    clock.advance(5)
    wrapper.query_embed(b'b')

    assert redis.gets == 2


def test_one_warning_per_outage_and_one_recovery_message(redis):
    clock = FakeClock()
    wrapper, _ = make(redis, clock=clock)
    redis.fail_reads = True
    with patch.object(embedding_cache, 'logger') as logger:
        wrapper.query_embed(b'a')
        clock.advance(30)
        wrapper.query_embed(b'b')  # still down: same outage, no new warning
        redis.fail_reads = False
        clock.advance(30)
        wrapper.query_embed(b'c')

    warnings = [c.args[0] for c in logger.warning.call_args_list]
    infos = [c.args[0] for c in logger.info.call_args_list]
    assert len(warnings) == 1
    assert 'skipping the cache for 30s' in warnings[0]
    assert sum('Redis reachable again' in line for line in infos) == 1


def test_skipped_requests_are_logged_as_skipped(redis):
    clock = FakeClock()
    wrapper, _ = make(redis, clock=clock)
    redis.fail_reads = True
    wrapper.query_embed(b'a')
    with patch.object(embedding_cache, 'logger') as logger:
        wrapper.query_embed(b'b')

    [line] = [c.args[0] for c in logger.info.call_args_list]
    assert 'cache=skipped images=1 models=dino hits=0/1' in line


def test_redis_write_failure_does_not_fail_the_request(redis):
    wrapper, model = make(redis)
    redis.fail_writes = True

    response = wrapper.query_embed_batch([b'a', b'b'])

    assert response == CountingModel().query_embed_batch([b'a', b'b'])


# --- rate limit, lock, errors ------------------------------------------------------


def test_misses_take_a_model_slot_and_hits_do_not(redis):
    wrapper, _ = make(redis, limiter=SlidingWindowRateLimiter([(1, 60.0)]))

    wrapper.query_embed(b'image')  # miss: uses the only slot
    wrapper.query_embed(b'image')  # hit: needs none
    wrapper.query_embed_batch([b'image'])  # hit

    with pytest.raises(ModelRateLimitedError) as raised:
        wrapper.query_embed(b'other')  # miss, no slot left
    assert raised.value.retry_after == pytest.approx(60.0, abs=1)


def test_without_a_cache_every_request_takes_a_model_slot():
    model = CountingModel()
    wrapper = CachedImageEmbedding(model, None, SlidingWindowRateLimiter([(1, 60.0)]))

    assert wrapper.query_embed(b'image') == CountingModel().query_embed(b'image')
    with pytest.raises(ModelRateLimitedError):
        wrapper.query_embed(b'image')
    assert model.calls() == 1


def test_concurrent_misses_on_the_same_image_run_the_model_once(redis):
    wrapper, model = make(redis, CountingModel(delay=0.2))
    results = []

    def request():
        results.append(wrapper.query_embed(b'image'))

    threads = [threading.Thread(target=request) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert model.calls() == 1
    assert results[0] == results[1] == results[2]


def test_request_answered_by_the_second_check_uses_no_model_slot(redis):
    # Three requests for the same image arrive together: the first runs the
    # model; the others wait for the lock, then find the vector in the cache.
    # Only the one that ran the model may use a model slot.
    limiter = SlidingWindowRateLimiter([(3, 60.0)], clock=FakeClock())
    wrapper, model = make(redis, CountingModel(delay=0.2), limiter=limiter)

    threads = [
        threading.Thread(target=wrapper.query_embed, args=(b'image',)) for _ in range(3)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert model.calls() == 1
    assert limiter.acquire() is None  # slot 2 of 3
    assert limiter.acquire() is None  # slot 3 of 3: only one was used
    assert limiter.acquire() is not None


def test_full_model_limit_refuses_without_waiting_for_the_lock(redis):
    # A slow model run holds the lock and has used the only slot. Another
    # image's request must get its 429 straight away, not after that run.
    limiter = SlidingWindowRateLimiter([(1, 60.0)], clock=FakeClock())
    wrapper, _ = make(redis, CountingModel(delay=1.0), limiter=limiter)
    first = threading.Thread(target=wrapper.query_embed, args=(b'slow',))
    first.start()
    time.sleep(0.2)  # the first request now holds the lock and the slot

    started = time.monotonic()
    with pytest.raises(ModelRateLimitedError):
        wrapper.query_embed(b'other')
    waited = time.monotonic() - started
    first.join()

    assert waited < 0.5


class _SlotTakenWhileWaiting:
    """A limiter whose peek says a slot is free, but whose slot is gone by
    the time it is taken: the rare race the peek can't rule out."""

    def peek(self):
        return None

    def acquire(self):
        return 2.0


def test_slot_gone_after_the_lock_still_refuses_without_running_the_model(redis):
    model = CountingModel()
    wrapper = CachedImageEmbedding(
        model,
        EmbeddingCache(redis, ttl_seconds=3600, key_version='v1', clock=FakeClock()),
        _SlotTakenWhileWaiting(),
    )

    with pytest.raises(ModelRateLimitedError) as raised:
        wrapper.query_embed(b'image')

    assert raised.value.retry_after == 2.0
    assert model.calls() == 0


def test_undecodable_image_is_reported_at_its_request_position(redis):
    wrapper, _ = make(redis)
    wrapper.query_embed(b'a')

    with pytest.raises(ValueError, match='index 2'):
        # the model sees [b'b', b'bad'] and reports index 1
        wrapper.query_embed_batch([b'a', b'b', b'bad'])


def test_undecodable_single_image_raises_value_error(redis):
    wrapper, _ = make(redis)

    with pytest.raises(ValueError, match='Failed to decode image'):
        wrapper.query_embed(b'bad')


def test_each_request_logs_its_cache_outcome(redis):
    wrapper, _ = make(redis)
    with patch.object(embedding_cache, 'logger') as logger:
        wrapper.query_embed(b'a')
        wrapper.query_embed_batch([b'a', b'b'])
        wrapper.query_embed_batch([b'a', b'b'])

    lines = [c.args[0] for c in logger.info.call_args_list]
    assert 'cache=miss images=1 models=dino hits=0/1' in lines[0]
    assert 'cache=partial images=2 models=dino hits=1/2' in lines[1]
    assert 'cache=hit images=2 models=dino hits=2/2 model_ms=0' in lines[2]
    assert f'hashes={image_digest(b"a")[:12]},{image_digest(b"b")[:12]}' in lines[2]


# --- CLIP switch ---------------------------------------------------------------


def test_mock_model_without_clip_returns_dino_only():
    image = _png()

    single = MockImageEmbedding(load_clip=False).query_embed(image)
    batch = MockImageEmbedding(load_clip=False).query_embed_batch([image, image])

    assert [list(entry) for entry in single] == [['dino']]
    assert [list(entry) for entry in batch] == [['dino']]
    # the DINO vector is the same with or without CLIP
    with_clip = MockImageEmbedding().query_embed(image, models=BOTH)
    assert single[0]['dino'] == with_clip[1]['dino']


def test_mock_model_runs_the_requested_models():
    image = _png()
    mock = MockImageEmbedding()

    single = mock.query_embed(image, models=['dino'])
    batch = mock.query_embed_batch([image], models=['clip'])

    assert single == [{'dino': mock.query_embed(image, models=BOTH)[1]['dino']}]
    assert [list(entry) for entry in batch] == [['clip']]
    with pytest.raises(ModelNotLoadedError):
        MockImageEmbedding(load_clip=False).query_embed(image, models=['clip'])


def _png():
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new('RGB', (4, 4), (200, 10, 10)).save(buffer, format='PNG')
    return buffer.getvalue()


# --- startup wiring ------------------------------------------------------------


def test_cache_is_off_by_default():
    from inference_app.models.setup import build_embedding_cache

    assert build_embedding_cache({'embedding_cache': {'enabled': 'false'}}) is None
    assert build_embedding_cache({}) is None


def test_unreachable_redis_at_startup_runs_without_the_cache(monkeypatch):
    from db_repo_module.cache import cache_manager
    from inference_app.models.setup import build_embedding_cache

    def refuse(*args, **kwargs):
        raise RuntimeError('Redis connection test failed')

    monkeypatch.setattr(cache_manager, 'CacheManager', refuse)

    assert build_embedding_cache({'embedding_cache': {'enabled': 'true'}}) is None


def test_cache_uses_tight_redis_limits(monkeypatch):
    from db_repo_module.cache import cache_manager
    from inference_app.models.setup import build_embedding_cache

    created = {}

    def fake_cache_manager(namespace, settings):
        created.update(namespace=namespace, settings=settings)
        return FakeCacheManager()

    monkeypatch.setattr(cache_manager, 'CacheManager', fake_cache_manager)

    cache = build_embedding_cache(
        {
            'redis': {'host': 'redis.internal', 'port': '6380'},
            'embedding_cache': {
                'enabled': 'true',
                'ttl_seconds': '120',
                'key_version': 'v7',
                'socket_timeout': '0.5',
                'connection_timeout': '1',
                'pool_timeout': '0.5',
                'outage_backoff_seconds': '12',
            },
        }
    )

    assert (cache.ttl_seconds, cache.key_version) == (120, 'v7')
    assert cache.outage_backoff_seconds == 12
    settings = created['settings']
    assert created['namespace'] == 'inference'
    assert (settings.host, str(settings.port)) == ('redis.internal', '6380')
    assert float(settings.socket_timeout) == 0.5
    assert float(settings.pool_timeout) == 0.5
    assert int(settings.max_retries) == 1


def test_outage_backoff_defaults_to_30_seconds(monkeypatch):
    from db_repo_module.cache import cache_manager
    from inference_app.models.setup import build_embedding_cache

    monkeypatch.setattr(
        cache_manager, 'CacheManager', lambda namespace, settings: FakeCacheManager()
    )

    cache = build_embedding_cache({'embedding_cache': {'enabled': 'true'}})

    assert cache.outage_backoff_seconds == 30


def test_clip_switch_defaults_to_on():
    from inference_app.models.setup import clip_loaded

    assert clip_loaded({}) is True
    assert clip_loaded({'models': {'load_clip': 'true'}}) is True
    assert clip_loaded({'models': {'load_clip': 'false'}}) is False


def test_clip_model_is_not_downloaded_when_off(tmp_path):
    from inference_app.models.model_sync import sync_embedding_models

    dino_dir = tmp_path / 'dino'
    dino_dir.mkdir()

    clip, dino = sync_embedding_models(
        clip_uri=None,
        dino_uri=str(dino_dir),
        cache_dir=str(tmp_path / 'cache'),
        cloud_provider='gcp',
        include_clip=False,
    )

    assert (clip, dino) == (None, dino_dir)


# --- endpoints -----------------------------------------------------------------


@pytest.fixture
def app_with(request):
    from inference_app import server

    container = server.application_container
    with (
        container.image_embedding.override(providers.Object(request.param)),
        container.rate_limiter.override(providers.Object(unlimited())),
    ):
        yield TestClient(server.app)


def _encoded(*images):
    return [base64.b64encode(i).decode('ascii') for i in images]


# Built when pytest loads this file, possibly long before the test runs (CI
# runs other files first). On the real clock its one slot would come back
# after 60 s and the test would get 200; a clock that never advances keeps the
# limiter full however late the test runs.
FULL_LIMITER = SlidingWindowRateLimiter([(1, 60.0)], clock=FakeClock())
FULL_LIMITER.acquire()


@pytest.mark.parametrize(
    'app_with',
    [CachedImageEmbedding(CountingModel(), None, FULL_LIMITER)],
    indirect=True,
)
def test_model_limit_returns_429_with_retry_after(app_with):
    single = app_with.post(
        '/inference/v1/query/embeddings', json={'image_data': _encoded(b'a')[0]}
    )
    batch = app_with.post(
        '/inference/v1/query/embeddings/batch', json={'image_batch': _encoded(b'a')}
    )

    for response in (single, batch):
        assert response.status_code == 429
        assert int(response.headers['Retry-After']) > 0


@pytest.mark.parametrize(
    'app_with',
    [CachedImageEmbedding(CountingModel(['dino']), None, unlimited())],
    indirect=True,
)
def test_dino_only_responses_from_the_endpoints(app_with):
    single = app_with.post(
        '/inference/v1/query/embeddings', json={'image_data': _encoded(b'a')[0]}
    )
    batch = app_with.post(
        '/inference/v1/query/embeddings/batch',
        json={'image_batch': _encoded(b'a', b'b')},
    )

    assert [list(e) for e in single.json()['data']['response']] == [['dino']]
    [entry] = batch.json()['data']['response']
    assert list(entry) == ['dino'] and len(entry['dino']) == 2


@pytest.mark.parametrize(
    'app_with',
    [CachedImageEmbedding(CountingModel(), None, unlimited())],
    indirect=True,
)
def test_endpoints_return_the_requested_models(app_with):
    single = app_with.post(
        '/inference/v1/query/embeddings',
        json={'image_data': _encoded(b'a')[0], 'models': ['dino']},
    )
    batch = app_with.post(
        '/inference/v1/query/embeddings/batch',
        json={'image_batch': _encoded(b'a', b'b'), 'models': ['clip']},
    )
    both = app_with.post(
        '/inference/v1/query/embeddings',
        json={'image_data': _encoded(b'a')[0], 'models': ['dino', 'clip']},
    )
    no_models = app_with.post(
        '/inference/v1/query/embeddings', json={'image_data': _encoded(b'a')[0]}
    )

    assert [list(e) for e in single.json()['data']['response']] == [['dino']]
    [entry] = batch.json()['data']['response']
    assert list(entry) == ['clip'] and len(entry['clip']) == 2
    assert [list(e) for e in both.json()['data']['response']] == [['clip'], ['dino']]
    assert [list(e) for e in no_models.json()['data']['response']] == [['dino']]


@pytest.mark.parametrize(
    'app_with',
    [CachedImageEmbedding(CountingModel(['dino']), None, unlimited())],
    indirect=True,
)
def test_endpoints_refuse_a_model_that_is_not_loaded(app_with):
    single = app_with.post(
        '/inference/v1/query/embeddings',
        json={'image_data': _encoded(b'a')[0], 'models': ['clip']},
    )
    batch = app_with.post(
        '/inference/v1/query/embeddings/batch',
        json={'image_batch': _encoded(b'a'), 'models': ['clip', 'dino']},
    )

    for response in (single, batch):
        assert response.status_code == 400
        assert 'Model not loaded: clip' in response.text


@pytest.mark.parametrize(
    'app_with',
    [CachedImageEmbedding(CountingModel(), None, unlimited())],
    indirect=True,
)
@pytest.mark.parametrize('models', [['sam'], [], 'dino'])
def test_endpoints_reject_bad_model_lists(app_with, models):
    response = app_with.post(
        '/inference/v1/query/embeddings',
        json={'image_data': _encoded(b'a')[0], 'models': models},
    )

    assert response.status_code == 422
