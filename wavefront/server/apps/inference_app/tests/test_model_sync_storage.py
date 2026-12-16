"""
Model sync must hand storage.account_url to CloudStorageManager. flo_cloud's
Azure client no longer reads AZURE_STORAGE_ACCOUNT_URL from the environment,
so without it every azure:// model URI fails with
"account_url must be provided" at startup.
"""

import pytest

from inference_app.models import model_sync, setup


class _FakeStorage:
    created_with: list[tuple[str, dict]] = []

    def __init__(self, provider, **kwargs):
        _FakeStorage.created_with.append((provider, kwargs))

    @staticmethod
    def protocol_for(provider):
        return {'azure': 'azure', 'aws': 's3', 'gcp': 'gs'}.get(provider)

    def get_bucket_key(self, uri):
        bucket, _, key = uri.split('://', 1)[1].partition('/')
        return bucket, key

    def list_files(self, bucket, prefix, page_size, page_number):
        return [f'{prefix}config.json'], False

    def read_file(self, bucket, key):
        return b'{}'


@pytest.fixture
def fake_storage(monkeypatch):
    _FakeStorage.created_with = []
    monkeypatch.setattr(model_sync, 'CloudStorageManager', _FakeStorage)
    return _FakeStorage


def test_sync_embedding_models_passes_account_url(tmp_path, fake_storage):
    url = 'https://modelstore.blob.core.windows.net'

    clip_dir, dino_dir = model_sync.sync_embedding_models(
        clip_uri='azure://models/clip/',
        dino_uri='azure://models/dino/',
        cache_dir=str(tmp_path),
        cloud_provider='azure',
        account_url=url,
    )

    assert (clip_dir / 'config.json').is_file()
    assert (dino_dir / 'config.json').is_file()
    assert fake_storage.created_with == [
        ('azure', {'account_url': url}),
        ('azure', {'account_url': url}),
    ]


def test_sync_text_embedding_model_passes_account_url(tmp_path, fake_storage):
    url = 'https://modelstore.blob.core.windows.net'

    model_sync.sync_text_embedding_model(
        bge_m3_uri='azure://models/bge-m3/',
        cache_dir=str(tmp_path),
        cloud_provider='azure',
        account_url=url,
    )

    assert fake_storage.created_with == [('azure', {'account_url': url})]


@pytest.mark.parametrize(
    'config, expected',
    [
        (
            {'storage': {'account_url': 'https://a.blob.core.windows.net'}},
            'https://a.blob.core.windows.net',
        ),
        ({'storage': {'account_url': ''}}, None),
        ({}, None),
    ],
)
def test_storage_account_url_from_config(config, expected):
    assert setup._storage_account_url(config) == expected
