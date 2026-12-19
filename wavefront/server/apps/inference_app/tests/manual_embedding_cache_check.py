"""
Manual check: does the inference embedding cache hit and miss as expected?

Not a pytest test (pytest only collects ``test_*.py``); run it by hand. It
replays a common sequence for a set of images (searched with twice, then
indexed) and prints, step by step, which vectors were cached (hit) and which
ran the model (miss), along with hash and embedding timings. The cache holds
one entry per (image, model), so hits and misses are counted per (image,
model) pair:

    step 1  each image alone, DINO    (first search)    -> expect miss
    step 2  each image alone again    (second search)   -> expect hit
    step 3  all images in a batch, every loaded model (worker indexing)
            -> DINO hits; CLIP (if loaded) misses
            + one image never seen before -> every model misses
    step 4  the first image re-saved as JPEG (different bytes), DINO -> expect miss

and checks that every cached vector equals the vector the model returned.

In http mode the service must run real models: in mock mode the service never
uses the cache, so every step misses. Use in-process mode for mock models.
"""

import argparse
import base64
import hashlib
import io
import json
import sys
import time
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional

IMAGE_SUFFIXES = {'.jpg', '.jpeg', '.png', '.webp'}
SINGLE_PATH = '/inference/v1/query/embeddings'
BATCH_PATH = '/inference/v1/query/embeddings/batch'
NAMESPACE = 'inference'
# What the searches ask for (steps 1, 2, 4). The worker (step 3) asks for DINO
# and CLIP; here, for every loaded model (DINO only with --no-clip). A request
# that names no models gets DINO only.
SEARCH_MODELS = ['dino']
# Same as inference_app.service.model_ids.MODEL_IDS, for running without it.
STANDALONE_MODEL_IDS = {'clip': 'clip-vit-base-patch32', 'dino': 'dinov3-vitl16'}


# --- timing tracker --------------------------------------------------------------


class TimingStats:
    """Tracks hash computation time and model embedding time across a step."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.hash_ms = 0.0
        self.hash_calls = 0
        self.embed_ms = 0.0
        self.embed_calls = 0


TIMINGS = TimingStats()


def compute_sha256(image_bytes: bytes) -> str:
    t0 = time.perf_counter()
    digest = hashlib.sha256(image_bytes).hexdigest()
    TIMINGS.hash_ms += (time.perf_counter() - t0) * 1000
    TIMINGS.hash_calls += 1
    return digest


# --- images ----------------------------------------------------------------------


def load_images(folder: Optional[str], limit: int) -> Dict[str, bytes]:
    if folder:
        paths = sorted(
            p for p in Path(folder).iterdir() if p.suffix.lower() in IMAGE_SUFFIXES
        )[:limit]
        if not paths:
            sys.exit(f'No images ({", ".join(sorted(IMAGE_SUFFIXES))}) in {folder}')
        return {p.name: p.read_bytes() for p in paths}
    return {f'synthetic_{i}.jpg': synthetic_jpeg(i) for i in range(limit)}


def synthetic_jpeg(seed: int, size=(96, 64)) -> bytes:
    from PIL import Image

    image = Image.new('RGB', size, ((seed * 70) % 256, (seed * 30) % 256, 120))
    for x in range(0, size[0], 8):
        for y in range(0, size[1], 8):
            if (x + y + seed * 8) % 16 == 0:
                image.putpixel((x, y), (255, 255, 255))
    return to_jpeg(image)


def to_jpeg(image, quality=85) -> bytes:
    buffer = io.BytesIO()
    image.convert('RGB').save(buffer, format='JPEG', quality=quality)
    return buffer.getvalue()


def resaved(image_bytes: bytes) -> bytes:
    """The same picture saved again as JPEG: looks identical, different bytes."""
    from PIL import Image

    return to_jpeg(Image.open(io.BytesIO(image_bytes)), quality=90)


# --- in-process mode -------------------------------------------------------------


class CountingModel:
    """Passes calls to the real or mock model, counting embedded
    (image, model) pairs and time."""

    def __init__(self, model):
        self.model = model
        self.model_names = list(model.model_names)
        self.embedded = 0

    def query_embed(self, image, models=None):
        self.embedded += len(models) if models else 1
        t0 = time.perf_counter()
        try:
            return self.model.query_embed(image, models=models)
        finally:
            TIMINGS.embed_ms += (time.perf_counter() - t0) * 1000
            TIMINGS.embed_calls += 1

    def query_embed_batch(self, images, models=None):
        self.embedded += len(images) * (len(models) if models else 1)
        t0 = time.perf_counter()
        try:
            return self.model.query_embed_batch(images, models=models)
        finally:
            TIMINGS.embed_ms += (time.perf_counter() - t0) * 1000
            TIMINGS.embed_calls += 1


class InMemoryCacheManager:
    """Stand-in for the shared CacheManager (get_str / add), for --fake-redis."""

    def __init__(self):
        self.store: Dict[str, str] = {}

    def get_str(self, key, default=None):
        return self.store.get(f'{NAMESPACE}/{key}', default)

    def add(self, key, value, expiry=3600, nx=False):
        self.store[f'{NAMESPACE}/{key}'] = value
        return True

    def keys(self, pattern_prefix):
        return [k for k in self.store if k.startswith(pattern_prefix)]


class _StandaloneRedisCacheManager:
    """Minimal Redis wrapper matching CacheManager (get_str / add) for Colab."""

    def __init__(self, host='localhost', port=6379, password=None, db=0):
        import redis as redis_lib

        self.redis = redis_lib.Redis(
            host=host,
            port=int(port),
            password=password or None,
            db=int(db),
            decode_responses=True,
            socket_timeout=0.5,
            socket_connect_timeout=1.0,
        )
        self.redis.ping()

    def get_str(self, key, default=None):
        val = self.redis.get(f'{NAMESPACE}/{key}')
        return default if val is None else val

    def add(self, key, value, expiry=3600, nx=False):
        return bool(self.redis.set(f'{NAMESPACE}/{key}', value, ex=int(expiry), nx=nx))


class _StandaloneEmbeddingCache:
    """Standalone EmbeddingCache: one entry per (image, model), same keys."""

    def __init__(self, cache_manager, ttl_seconds=3600, key_version='v2'):
        self.cache_manager = cache_manager
        self.ttl_seconds = ttl_seconds
        self.key_version = key_version

    def _key(self, name: str, image_bytes: bytes) -> str:
        digest = compute_sha256(image_bytes)
        return f'emb:{self.key_version}:{STANDALONE_MODEL_IDS[name]}:{digest}'

    def get(self, name: str, image_bytes: bytes):
        raw = self.cache_manager.get_str(self._key(name, image_bytes))
        return json.loads(raw) if raw is not None else None

    def set(self, name: str, image_bytes: bytes, vector) -> None:
        self.cache_manager.add(
            self._key(name, image_bytes), json.dumps(vector), expiry=self.ttl_seconds
        )


class _StandaloneCachedImageEmbedding:
    """Standalone CachedImageEmbedding for running without the wavefront repo:
    per-model entries, missing (image, model) pairs computed one model at a
    time."""

    def __init__(self, model, cache, _rate_limiter=None):
        self.model = model
        self.cache = cache
        self.model_names = list(model.model_names)

    def _names(self, models):
        wanted = models or SEARCH_MODELS
        return [n for n in self.model_names if n in wanted]

    def query_embed(self, image: bytes, models=None):
        response = self.query_embed_batch([image], models=models)
        return [{name: entry[name][0]} for entry in response for name in entry]

    def query_embed_batch(self, images: List[bytes], models=None):
        names = self._names(models)
        found = [{} for _ in images]
        for i, image in enumerate(images):
            for name in names:
                vector = self.cache.get(name, image)
                if vector is not None:
                    found[i][name] = vector
        for name in names:
            missing = [i for i in range(len(images)) if name not in found[i]]
            if not missing:
                continue
            [entry] = self.model.query_embed_batch(
                [images[i] for i in missing], models=[name]
            )
            for i, vector in zip(missing, entry[name]):
                found[i][name] = vector
                self.cache.set(name, images[i], vector)
        return [{name: [v[name] for v in found]} for name in names]


class _StandaloneMockImageEmbedding:
    """Deterministic mock image embedding model (no torch required)."""

    def __init__(self, load_clip=False):
        self.model_names = (['clip'] if load_clip else []) + ['dino']

    def _vec(self, image_bytes: bytes, salt: str) -> List[float]:
        digest = hashlib.sha256(salt.encode() + image_bytes).digest()
        return [round((b / 255.0) * 2 - 1, 6) for b in digest[:8]]

    def _names(self, models):
        return [n for n in self.model_names if n in (models or SEARCH_MODELS)]

    def query_embed(self, image: bytes, models=None):
        return [{name: self._vec(image, name)} for name in self._names(models)]

    def query_embed_batch(self, images: List[bytes], models=None):
        return [
            {name: [self._vec(img, name) for img in images]}
            for name in self._names(models)
        ]


class _StandaloneDinoEmbedding:
    """Standalone DINOv2 / DINOv3 embedding model using transformers + torch."""

    def __init__(self, dino_model_dir: str):
        import torch
        from PIL import Image
        from transformers import AutoImageProcessor, AutoModel

        self._torch = torch
        self._Image = Image
        self.device = 'cuda' if torch.cuda.is_available() else 'cpu'
        dtype = torch.float16 if self.device == 'cuda' else torch.float32
        self.processor = AutoImageProcessor.from_pretrained(dino_model_dir)
        self.model = (
            AutoModel.from_pretrained(dino_model_dir, torch_dtype=dtype)
            .to(self.device)
            .eval()
        )
        self.model_names = ['dino']

    def _embed_pil(self, pil_images) -> List[List[float]]:
        inputs = self.processor(images=pil_images, return_tensors='pt').to(self.device)
        with self._torch.no_grad():
            outputs = self.model(**inputs)
            if getattr(outputs, 'pooler_output', None) is not None:
                vecs = outputs.pooler_output
            else:
                vecs = outputs.last_hidden_state[:, 0]
            vecs = self._torch.nn.functional.normalize(vecs.float(), dim=-1)
        return vecs.cpu().tolist()

    def query_embed(self, image: bytes, models=None):
        pil_img = self._Image.open(io.BytesIO(image)).convert('RGB')
        return [{'dino': self._embed_pil([pil_img])[0]}]

    def query_embed_batch(self, images: List[bytes], models=None):
        pil_imgs = [self._Image.open(io.BytesIO(img)).convert('RGB') for img in images]
        return [{'dino': self._embed_pil(pil_imgs)}]


def build_model(args):
    if args.dino_dir:
        try:
            from inference_app.service.image_embedding import ImageEmbedding

            return ImageEmbedding(
                clip_model_dir=args.clip_dir, dino_model_dir=args.dino_dir
            )
        except ModuleNotFoundError:
            return _StandaloneDinoEmbedding(args.dino_dir)
    try:
        from inference_app.service.mock_embeddings import MockImageEmbedding

        return MockImageEmbedding(load_clip=args.clip)
    except ModuleNotFoundError:
        return _StandaloneMockImageEmbedding(load_clip=args.clip)


def build_cache(args, key_version):
    try:
        from inference_app.service.embedding_cache import EmbeddingCache
    except ModuleNotFoundError:
        EmbeddingCache = _StandaloneEmbeddingCache

    if args.fake_redis:
        return EmbeddingCache(InMemoryCacheManager(), args.ttl, key_version)

    try:
        from inference_app.models.setup import build_embedding_cache

        cache = build_embedding_cache(
            {
                'redis': {
                    'host': args.redis_host,
                    'port': args.redis_port,
                    'password': args.redis_password,
                    'db': args.redis_db,
                },
                'embedding_cache': {
                    'enabled': 'true',
                    'ttl_seconds': args.ttl,
                    'key_version': key_version,
                    'socket_timeout': 0.5,
                    'connection_timeout': 1,
                    'pool_timeout': 0.5,
                },
            }
        )
    except ModuleNotFoundError:
        try:
            manager = _StandaloneRedisCacheManager(
                host=args.redis_host,
                port=args.redis_port,
                password=args.redis_password,
                db=args.redis_db,
            )
            cache = EmbeddingCache(manager, args.ttl, key_version)
        except Exception:
            cache = None

    if cache is None:
        sys.exit(
            f'Could not connect to Redis at {args.redis_host}:{args.redis_port}. '
            'Start it, or pass --fake-redis.'
        )
    return cache


def run_in_process(args, images: Dict[str, bytes], new_image: bytes):
    try:
        from inference_app.middleware.rate_limiter import SlidingWindowRateLimiter
        from inference_app.service.embedding_cache import CachedImageEmbedding

        rate_limiter = SlidingWindowRateLimiter([])
    except ModuleNotFoundError:
        CachedImageEmbedding = _StandaloneCachedImageEmbedding
        rate_limiter = None

    key_version = args.key_version or f'check-{int(time.time())}'
    model = CountingModel(build_model(args))
    cache = build_cache(args, key_version)
    wrapper = CachedImageEmbedding(model, cache, rate_limiter)
    device = getattr(model.model, 'device', 'cpu')
    print(f'models={model.model_names} device={device} key_version={key_version}\n')

    def step(label, expected, call, count):
        before = model.embedded
        TIMINGS.reset()
        started = time.perf_counter()
        result = call()
        total_ms = (time.perf_counter() - started) * 1000
        embedded = model.embedded - before
        hits = count - embedded
        report(
            label,
            count,
            hits,
            expected,
            total_ms=total_ms,
            hash_ms=TIMINGS.hash_ms,
            hash_calls=TIMINGS.hash_calls,
            embed_ms=TIMINGS.embed_ms,
            embed_calls=TIMINGS.embed_calls,
        )
        return result

    loaded = list(model.model_names)
    first_vectors = {}
    names = list(images)
    for name in names:
        first_vectors[name] = step(
            f'1 first search      {name}',
            'miss',
            lambda: wrapper.query_embed(images[name], models=SEARCH_MODELS),
            len(SEARCH_MODELS),
        )
    for name in names:
        again = step(
            f'2 second search     {name}',
            'hit',
            lambda: wrapper.query_embed(images[name], models=SEARCH_MODELS),
            len(SEARCH_MODELS),
        )
        check_same(name, first_vectors[name], again)

    batch = [images[n] for n in names] + [new_image]
    batch_response = step(
        f'3 worker batch      {len(names)} images + 1 new',
        expected_batch(len(names), loaded),
        lambda: wrapper.query_embed_batch(batch, models=loaded),
        len(batch) * len(loaded),
    )
    for position, name in enumerate(names):
        from_batch = [
            {model_name: entry[model_name][position]}
            for entry in batch_response
            for model_name in entry
            if model_name in SEARCH_MODELS
        ]
        check_same(f'{name} (batch)', first_vectors[name], from_batch)

    step(
        f'4 re-saved JPEG     {names[0]}',
        'miss',
        lambda: wrapper.query_embed(resaved(images[names[0]]), models=SEARCH_MODELS),
        len(SEARCH_MODELS),
    )
    show_keys(cache, key_version, args)


def expected_batch(images: int, loaded: List[str]) -> str:
    """Step 3: the images' search-model vectors are cached; their other models
    and every model of the new image miss."""
    hits = images * len([n for n in loaded if n in SEARCH_MODELS])
    total = (images + 1) * len(loaded)
    return outcome_of(hits, total)


def check_same(name, expected, actual):
    if expected != actual:
        RESULTS['mismatch'].append(name)
        print(f'    !! vectors for {name} differ from the first computation')


def show_keys(cache, key_version, args):
    manager = cache.cache_manager
    prefix = f'{NAMESPACE}/emb:{key_version}:'
    if isinstance(manager, InMemoryCacheManager):
        keys = manager.keys(prefix)
        print(f'\nCache entries for this run: {len(keys)} (in memory)')
        return
    redis = manager.redis
    keys = sorted(redis.scan_iter(match=f'{prefix}*', count=1000))
    print(f'\nRedis keys for this run: {len(keys)} (prefix {prefix})')
    for key in keys[:5]:
        print(f'    {key}  ttl={redis.ttl(key)}s')
    if args.cleanup and keys:
        redis.delete(*keys)
        print(f'    deleted {len(keys)} keys (--cleanup)')


# --- http mode -------------------------------------------------------------------


def post(url, payload, timeout):
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={'Content-Type': 'application/json'},
        method='POST',
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())['data']['response']


def encode(image_bytes):
    return base64.b64encode(image_bytes).decode('ascii')


def run_http(args, images: Dict[str, bytes], new_image: bytes):
    import redis as redis_lib

    try:
        from inference_app.service.model_ids import MODEL_IDS
    except ModuleNotFoundError:
        MODEL_IDS = STANDALONE_MODEL_IDS

    redis = redis_lib.Redis(
        host=args.redis_host,
        port=int(args.redis_port),
        password=args.redis_password or None,
        db=int(args.redis_db),
        decode_responses=True,
    )
    redis.ping()
    key_version = args.key_version or 'v2'
    single_url = args.url.rstrip('/') + SINGLE_PATH
    batch_url = args.url.rstrip('/') + BATCH_PATH

    # The models the worker saves: DINO and CLIP (DINO alone with --no-clip).
    loaded = ['dino'] if not args.clip else ['clip', 'dino']
    print(f'models={loaded} key_version={key_version} (service: {args.url})\n')

    def key_of(image_bytes, name):
        digest = compute_sha256(image_bytes)
        return f'{NAMESPACE}/emb:{key_version}:{MODEL_IDS[name]}:{digest}'

    def keys_of(image_list, models):
        return [key_of(i, name) for i in image_list for name in models]

    names = list(images)
    for name in names:
        for key in keys_of([images[name]], loaded):
            redis.delete(key)

    def step(label, expected, image_list, batch):
        TIMINGS.reset()
        # Single calls are the searches (DINO); the batch is the worker.
        models = loaded if batch else SEARCH_MODELS
        keys = keys_of(image_list, models)
        cached_before = sum(bool(redis.exists(key)) for key in keys)
        started = time.perf_counter()
        if batch:
            response = post(
                batch_url,
                {'image_batch': [encode(i) for i in image_list], 'models': loaded},
                args.timeout,
            )
        else:
            response = post(
                single_url,
                {'image_data': encode(image_list[0]), 'models': SEARCH_MODELS},
                args.timeout,
            )
        total_ms = (time.perf_counter() - started) * 1000
        stored = sum(bool(redis.exists(key)) for key in keys)
        report(
            label,
            len(keys),
            cached_before,
            expected,
            total_ms=total_ms,
            hash_ms=TIMINGS.hash_ms,
            hash_calls=TIMINGS.hash_calls,
            embed_ms=None,
            embed_calls=0,
        )
        if stored != len(keys):
            print(f'    !! only {stored}/{len(keys)} vectors are in Redis afterwards')
        return response

    first = {}
    for name in names:
        first[name] = step(f'1 first search      {name}', 'miss', [images[name]], False)
    for name in names:
        again = step(f'2 second search     {name}', 'hit', [images[name]], False)
        check_same(name, first[name], again)
    new = synthetic_jpeg(9999)
    for key in keys_of([new], loaded):
        redis.delete(key)
    step(
        f'3 worker batch      {len(names)} images + 1 new',
        expected_batch(len(names), loaded),
        [images[n] for n in names] + [new],
        True,
    )
    step(
        f'4 re-saved JPEG     {names[0]}',
        'miss',
        [resaved(images[names[0]])],
        False,
    )
    print("\nConfirm in the service's logs: lines starting '[embedding_cache] cache='")


# --- report ----------------------------------------------------------------------

RESULTS: Dict[str, List[str]] = {'unexpected': [], 'mismatch': []}


def outcome_of(hits: int, count: int) -> str:
    """Hits and misses counted per (image, model) pair."""
    if hits == count:
        return 'hit'
    if hits == 0:
        return 'miss'
    return f'{hits} hit, {count - hits} miss'


def report(
    label,
    count,
    hits,
    expected,
    total_ms,
    hash_ms,
    hash_calls,
    embed_ms,
    embed_calls,
):
    outcome = outcome_of(hits, count)
    ok = outcome == expected
    if not ok:
        RESULTS['unexpected'].append(label)
    flag = 'ok ' if ok else 'XX '
    embed_str = (
        f'embed={embed_ms:7.2f}ms ({embed_calls} call{"s" if embed_calls != 1 else ""})'
        if embed_ms is not None
        else 'embed=     n/a (remote)'
    )
    hash_str = f'hash={hash_ms:6.3f}ms ({hash_calls}x)'
    print(
        f'{flag} {label:<46} {outcome:<14} (exp {expected:<12}) '
        f'total={total_ms:7.2f}ms | {hash_str:<19} | {embed_str}'
    )


def main():
    parser = argparse.ArgumentParser(
        description='Check the inference embedding cache hits and misses.'
    )
    parser.add_argument('--mode', choices=['inprocess', 'http'], default='inprocess')
    parser.add_argument('--images', help='folder of images (jpg/png/webp)')
    parser.add_argument('--limit', type=int, default=5, help='max images to use')
    parser.add_argument('--fake-redis', action='store_true')
    parser.add_argument('--redis-host', default='localhost')
    parser.add_argument('--redis-port', default='6379')
    parser.add_argument('--redis-password', default='')
    parser.add_argument('--redis-db', default='0')
    parser.add_argument('--ttl', type=int, default=3600)
    parser.add_argument(
        '--key-version',
        help='cache key version (in-process default: a fresh one per run; '
        'http default: v2, the service setting)',
    )
    parser.add_argument('--cleanup', action='store_true', help="delete this run's keys")
    parser.add_argument('--url', default='http://localhost:8003')
    parser.add_argument('--timeout', type=float, default=120)
    parser.add_argument(
        '--no-clip',
        dest='clip',
        action='store_false',
        help='DINO only (mock model without CLIP; http: the service has CLIP off)',
    )
    parser.add_argument('--dino-dir', help='real DINOv2/DINOv3 model dir or HF repo id')
    parser.add_argument('--clip-dir', help='real CLIP model dir (with --dino-dir)')
    args = parser.parse_args()

    images = load_images(args.images, args.limit)
    new_image = synthetic_jpeg(1000)
    print(f'{len(images)} images: {", ".join(images)}\n')

    if args.mode == 'http':
        if args.fake_redis:
            sys.exit('--fake-redis works in in-process mode only')
        run_http(args, images, new_image)
    else:
        run_in_process(args, images, new_image)

    print()
    if RESULTS['unexpected'] or RESULTS['mismatch']:
        print(
            f'FAILED: {len(RESULTS["unexpected"])} unexpected hit/miss, '
            f'{len(RESULTS["mismatch"])} vector mismatches'
        )
        sys.exit(1)
    print('PASSED: every step hit or missed as expected, cached vectors identical')


if __name__ == '__main__':
    main()
