"""Load embedding models into the application container at process startup."""

from typing import Any, Optional

from dependency_injector import providers

from common_module.log.logger import logger
from inference_app.di.application_container import ApplicationContainer
from inference_app.models.mock import use_mock_models
from inference_app.models.model_sync import (
    sync_embedding_models,
    sync_text_embedding_model,
)
from inference_app.service.embedding_cache import CachedImageEmbedding, EmbeddingCache

# Namespace of the inference service's keys in the shared Redis.
EMBEDDING_CACHE_NAMESPACE = 'inference'


def _is_true(value: Any) -> bool:
    return str(value).strip().lower() in ('1', 'true', 'yes')


def _storage_account_url(config: dict) -> str | None:
    """``storage.account_url`` (Azure only), or None when unset."""
    return (config.get('storage') or {}).get('account_url') or None


def clip_enabled(config: dict) -> bool:
    """``models.enable_clip``; CLIP stays on unless it is set to false."""
    return _is_true((config.get('models') or {}).get('enable_clip', 'true'))


def build_embedding_cache(config: dict) -> Optional[EmbeddingCache]:
    """The Redis embedding cache, or None when it is off or Redis can't be
    reached at startup. The service then embeds every image, as it did before
    the cache: a cache problem never stops it from serving."""
    cache_config = config.get('embedding_cache') or {}
    if not _is_true(cache_config.get('enabled', 'false')):
        logger.info('Embedding cache disabled (embedding_cache.enabled)')
        return None
    try:
        # Imported here: only needed when the cache is on.
        from db_repo_module.cache.cache_manager import CacheManager
        from db_repo_module.cache.redis_settings import RedisSettings

        redis_config = config.get('redis') or {}
        settings = RedisSettings(
            host=redis_config.get('host'),
            port=redis_config.get('port'),
            protocol=redis_config.get('protocol'),
            password=redis_config.get('password'),
            db=redis_config.get('db'),
            pool_size=redis_config.get('pool_size'),
            # Tight limits, so a slow Redis falls back to the model quickly.
            pool_timeout=cache_config.get('pool_timeout'),
            connection_timeout=cache_config.get('connection_timeout'),
            socket_timeout=cache_config.get('socket_timeout'),
            max_retries=1,
        )
        cache_manager = CacheManager(
            namespace=EMBEDDING_CACHE_NAMESPACE, settings=settings
        )
    except Exception as e:
        logger.error(
            f'Embedding cache disabled: Redis is unavailable ({e}). Every image '
            'will be embedded; restart the service once Redis is reachable.'
        )
        return None
    ttl_seconds = int(cache_config.get('ttl_seconds') or 3600)
    key_version = cache_config.get('key_version') or 'v1'
    outage_backoff_seconds = float(cache_config.get('outage_backoff_seconds') or 30)
    logger.info(
        f'Embedding cache enabled: ttl={ttl_seconds}s key_version={key_version} '
        f'outage_backoff={outage_backoff_seconds:g}s'
    )
    return EmbeddingCache(
        cache_manager,
        ttl_seconds,
        key_version,
        outage_backoff_seconds=outage_backoff_seconds,
    )


def install_image_embedding(container: ApplicationContainer, model: Any) -> None:
    """Serve ``model`` through the cache wrapper, which also applies the
    model rate limit (only to requests that run the model)."""
    config = container.config()
    container.image_embedding.override(
        providers.Object(
            CachedImageEmbedding(
                model,
                cache=build_embedding_cache(config),
                model_rate_limiter=container.model_rate_limiter(),
            )
        )
    )


def start_models(container: ApplicationContainer) -> None:
    """Sync/preload embeddings (or mocks) using ``container.config``."""
    config = container.config()
    if use_mock_models(config['models']['mock_models']):
        start_mock_models(container)
    else:
        start_real_models(container)


def start_mock_models(container: ApplicationContainer) -> None:
    from inference_app.service.mock_embeddings import (
        MockImageEmbedding,
        MockTextEmbedding,
    )

    logger.warning(
        'INFERENCE MOCK MODE: serving synthetic embeddings (no torch, or '
        'models.mock_models=true). For integration testing only; search '
        'results are not meaningful.'
    )
    install_image_embedding(
        container, MockImageEmbedding(enable_clip=clip_enabled(container.config()))
    )
    container.text_embedding_provider().load(MockTextEmbedding)


def start_real_models(container: ApplicationContainer) -> None:
    # Imported here: these need torch, which mock mode runs without
    from inference_app.service.image_embedding import ImageEmbedding

    config = container.config()
    models = config['models']
    cloud_provider = config['cloud']['platform']

    logger.info('Syncing embedding models from cloud storage...')
    include_clip = clip_enabled(config)
    clip_dir, dino_dir = sync_embedding_models(
        clip_uri=models.get('clip_vit_base_patch32_uri'),
        dino_uri=models['dinov3_vitl16_uri'],
        cache_dir=models['cache_dir'],
        cloud_provider=cloud_provider,
        account_url=_storage_account_url(config),
        include_clip=include_clip,
    )
    logger.info('Cloud sync complete. Preloading ML models...')
    install_image_embedding(
        container, ImageEmbedding(clip_model_dir=clip_dir, dino_model_dir=dino_dir)
    )
    logger.info('ML models loaded and ready.')
    start_text_embedding_model(container)


def load_text_embedding_model(container: ApplicationContainer):
    from inference_app.service.text_embedding import TextEmbedding

    config = container.config()
    models = config['models']
    return TextEmbedding(
        sync_text_embedding_model(
            bge_m3_uri=models['bge_m3_uri'],
            cache_dir=models['cache_dir'],
            cloud_provider=config['cloud']['platform'],
            account_url=_storage_account_url(config),
        ),
        max_length=int(config['inference']['max_text_embedding_tokens']),
    )


def start_text_embedding_model(container: ApplicationContainer) -> None:
    """BGE-M3 is optional: start it loading in the background if configured,
    without holding up startup or failing it."""
    bge_m3_uri = container.config()['models']['bge_m3_uri']
    if not bge_m3_uri:
        logger.info('models.bge_m3_uri not set; text embeddings disabled.')
        return
    logger.info('Loading BGE-M3 text embedding model in the background...')
    container.text_embedding_provider().start_loading(
        lambda: load_text_embedding_model(container)
    )
