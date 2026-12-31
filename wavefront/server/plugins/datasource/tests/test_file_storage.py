"""FileStoragePlugin: config validation, key/URI handling and provider wiring."""

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
from datasource import (
    AzureBlobStorageConfig,
    DatasourcePlugin,
    DataSourceType,
    FileStoragePlugin,
    GCSFileStorageConfig,
    PostgresConfig,
    S3FileStorageConfig,
    build_datasource_uri,
    build_file_storage_config,
    is_file_storage_type,
    split_datasource_uri,
)
from flo_cloud._types import FolderListing, StorageObject
from flo_cloud.exceptions import CloudStorageFileNotFoundError

CLOUD_STORAGE = 'flo_cloud.cloud_storage'
AZURE_URL = 'https://acct.blob.core.windows.net'


@pytest.fixture
def s3_handler():
    with patch(f'{CLOUD_STORAGE}.S3Storage') as storage_class:
        handler = storage_class.return_value
        handler.get_bucket_key.side_effect = _parse_uri
        yield storage_class, handler


@pytest.fixture
def gcs_handler():
    with patch(f'{CLOUD_STORAGE}.GCSStorage') as storage_class:
        handler = storage_class.return_value
        handler.get_bucket_key.side_effect = _parse_uri
        yield storage_class, handler


@pytest.fixture
def azure_handler():
    with patch(f'{CLOUD_STORAGE}.AzureBlobStorage') as storage_class:
        handler = storage_class.return_value
        handler.get_bucket_key.side_effect = _parse_uri
        yield storage_class, handler


def _parse_uri(value: str):
    bucket, _, key = value.split('://', 1)[1].partition('/')
    return bucket, key


class TestTypes:
    def test_file_storage_types(self):
        assert is_file_storage_type('aws_s3')
        assert is_file_storage_type(DataSourceType.GCS)
        assert is_file_storage_type('azure_blob_storage')
        assert not is_file_storage_type('postgres')
        assert not is_file_storage_type('unknown')
        assert not is_file_storage_type(None)


class TestConfigValidation:
    def test_build_each_type(self):
        assert isinstance(
            build_file_storage_config('aws_s3', {'bucket_name': 'b'}),
            S3FileStorageConfig,
        )
        assert isinstance(
            build_file_storage_config('gcs', {'bucket_name': 'b'}),
            GCSFileStorageConfig,
        )
        assert isinstance(
            build_file_storage_config(
                'azure_blob_storage',
                {'container_name': 'c', 'account_url': AZURE_URL},
            ),
            AzureBlobStorageConfig,
        )

    def test_sql_type_rejected(self):
        with pytest.raises(ValueError, match='not a file storage'):
            build_file_storage_config('postgres', {'bucket_name': 'b'})

    def test_unknown_field_rejected(self):
        with pytest.raises(ValueError, match='Invalid aws_s3 config'):
            build_file_storage_config('aws_s3', {'bucket_name': 'b', 'host': 'x'})

    def test_bucket_required(self):
        with pytest.raises(ValueError, match='bucket_name is required'):
            S3FileStorageConfig(bucket_name='  ')

    def test_s3_keys_must_be_paired(self):
        with pytest.raises(ValueError, match='together'):
            S3FileStorageConfig(bucket_name='b', aws_access_key_id='AKIA')

    def test_azure_partial_credentials_rejected(self):
        with pytest.raises(ValueError, match='together'):
            AzureBlobStorageConfig(
                container_name='c', account_url=AZURE_URL, client_id='id'
            )

    @pytest.mark.parametrize(
        'name', ['b/o#x', 'b/o?prefix=a', 'b%2Fo', 'b\\x', '..', 'b\n', ' b', 'b/']
    )
    def test_a_name_that_would_change_the_url_is_refused(self, name):
        with pytest.raises(ValueError, match='bucket_name is not a valid name'):
            GCSFileStorageConfig(bucket_name=name)
        with pytest.raises(ValueError, match='container_name is not a valid name'):
            AzureBlobStorageConfig(container_name=name, account_url=AZURE_URL)

    def test_s3_refuses_a_name_that_opens_another_bucket(self):
        # Its client accepts a last newline and then leaves it out of the URL.
        with pytest.raises(ValueError, match='bucket_name is not a valid name'):
            S3FileStorageConfig(bucket_name='b\n')

    def test_s3_access_points(self):
        name = 'arn:aws:s3:us-east-1:123456789012:accesspoint/b'
        assert S3FileStorageConfig(bucket_name=name).bucket_name == name

    @pytest.mark.parametrize('name', ['my-bucket_1', 'files.example.com', 'a.com:b'])
    def test_gcs_names(self, name):
        assert GCSFileStorageConfig(bucket_name=name).bucket_name == name

    @pytest.mark.parametrize('name', ['my-container', '$web', '$root'])
    def test_azure_names(self, name):
        config = AzureBlobStorageConfig(name, f'{AZURE_URL}/')
        assert config.container_name == name

    @pytest.mark.parametrize(
        'url',
        [
            'https://acct.blob.core.windows.net.evil.example',
            'https://evil.example/acct.blob.core.windows.net',
            'https://evil.example#.blob.core.windows.net',
            'https://user@acct.blob.core.windows.net',
            'https://acct.blob.core.windows.net:8443',
            'https://acct.blob.core.windows.net/container',
            'https://acct-secondary.blob.core.windows.net',
            'https://acct.blob.core.windows.net\n',
            'http://acct.blob.core.windows.net',
        ],
    )
    def test_azure_account_url_is_an_account_and_nothing_else(self, url):
        # It is sent a token, the server's own when the config has none.
        with pytest.raises(ValueError, match='account_url must be'):
            AzureBlobStorageConfig(container_name='c', account_url=url)

    def test_azure_requires_account_url(self):
        with pytest.raises(ValueError, match='account_url is required'):
            AzureBlobStorageConfig(container_name='c', account_url='')

    def test_gcs_credentials_json_string_parsed(self):
        config = GCSFileStorageConfig(
            bucket_name='b', credentials_json='{"type": "service_account"}'
        )
        assert config.credentials_json == {'type': 'service_account'}

    def test_gcs_credentials_json_invalid(self):
        with pytest.raises(ValueError, match='not valid JSON'):
            GCSFileStorageConfig(bucket_name='b', credentials_json='{nope')

    def test_base_path_normalized(self):
        config = S3FileStorageConfig(bucket_name='b', base_path='/uploads//in/')
        assert config.base_path == 'uploads/in'

    def test_base_path_traversal_rejected(self):
        with pytest.raises(ValueError):
            S3FileStorageConfig(bucket_name='b', base_path='a/../b')


class TestUnsupportedTypes:
    def test_datasource_plugin_rejects_file_storage(self):
        with pytest.raises(ValueError, match='use FileStoragePlugin'):
            DatasourcePlugin(DataSourceType.AWS_S3, S3FileStorageConfig('b'))

    def test_file_storage_plugin_rejects_sql_config(self):
        with pytest.raises(ValueError, match='use DatasourcePlugin'):
            FileStoragePlugin(PostgresConfig('h', 5432, 'db', 'u', 'p'))


class TestProviderWiring:
    def test_s3_credentials_passed(self, s3_handler):
        storage_class, _ = s3_handler
        FileStoragePlugin(
            S3FileStorageConfig(
                bucket_name='b',
                aws_access_key_id='id',
                aws_secret_access_key='secret',
                region_name='us-east-1',
            )
        )
        storage_class.assert_called_once_with(
            aws_access_key_id='id',
            aws_secret_access_key='secret',
            region_name='us-east-1',
        )

    def test_gcs_credentials_passed(self, gcs_handler):
        storage_class, _ = gcs_handler
        FileStoragePlugin(
            GCSFileStorageConfig(
                bucket_name='b', project_id='p', credentials_json={'type': 'sa'}
            )
        )
        storage_class.assert_called_once_with(
            credentials_info={'type': 'sa'}, project_id='p'
        )

    def test_gcs_default_credentials(self, gcs_handler):
        storage_class, _ = gcs_handler
        FileStoragePlugin(GCSFileStorageConfig(bucket_name='b'))
        storage_class.assert_called_once_with()

    def test_azure_credentials_passed(self, azure_handler):
        storage_class, _ = azure_handler
        FileStoragePlugin(
            AzureBlobStorageConfig(container_name='c', account_url=AZURE_URL)
        )
        storage_class.assert_called_once_with(account_url=AZURE_URL)


class TestConnection:
    async def test_success(self, s3_handler):
        _, handler = s3_handler
        handler.list_files.return_value = ([], False)
        plugin = FileStoragePlugin(S3FileStorageConfig('b', base_path='in'))
        assert await plugin.test_connection() is True
        handler.list_files.assert_called_once_with('b', 'in', 1, 1)

    async def test_failure(self, gcs_handler):
        _, handler = gcs_handler
        handler.list_files.side_effect = Exception('bucket missing')
        plugin = FileStoragePlugin(GCSFileStorageConfig('b'))
        assert await plugin.test_connection() is False


class TestUploadDownload:
    @pytest.mark.parametrize(
        'fixture, config, uri',
        [
            ('s3_handler', S3FileStorageConfig('bkt'), 's3://bkt/dir/a.txt'),
            ('gcs_handler', GCSFileStorageConfig('bkt'), 'gs://bkt/dir/a.txt'),
            (
                'azure_handler',
                AzureBlobStorageConfig('bkt', AZURE_URL),
                'azure://bkt/dir/a.txt',
            ),
        ],
    )
    def test_upload_returns_full_uri(self, request, fixture, config, uri):
        _, handler = request.getfixturevalue(fixture)
        plugin = FileStoragePlugin(config)
        assert plugin.upload_file(b'hi', '/dir/a.txt', 'text/plain') == uri
        handler.save_small_file.assert_called_once_with(
            b'hi', 'bkt', 'dir/a.txt', 'text/plain', False
        )

    def test_upload_joins_base_path(self, s3_handler):
        _, handler = s3_handler
        plugin = FileStoragePlugin(S3FileStorageConfig('bkt', base_path='uploads/'))
        assert plugin.upload_file(b'x', 'a.txt') == 's3://bkt/uploads/a.txt'

    def test_upload_rejects_traversal(self, s3_handler):
        plugin = FileStoragePlugin(S3FileStorageConfig('bkt', base_path='uploads'))
        with pytest.raises(ValueError):
            plugin.upload_file(b'x', '../secrets.txt')

    def test_upload_rejects_empty_path(self, s3_handler):
        plugin = FileStoragePlugin(S3FileStorageConfig('bkt'))
        with pytest.raises(ValueError, match='path is required'):
            plugin.upload_file(b'x', '/')

    def test_roundtrip(self, s3_handler):
        _, handler = s3_handler
        stored = {}
        handler.save_small_file.side_effect = (
            lambda content, bucket, key, *_: stored.__setitem__((bucket, key), content)
        )
        handler.get_file.side_effect = lambda bucket, key: stored[(bucket, key)]
        plugin = FileStoragePlugin(S3FileStorageConfig('bkt', base_path='in'))

        uri = plugin.upload_file(b'payload', 'docs/a.pdf', 'application/pdf')
        assert uri == 's3://bkt/in/docs/a.pdf'
        assert plugin.download_file('docs/a.pdf') == b'payload'
        assert handler.get_file.call_args.args == ('bkt', 'in/docs/a.pdf')

    @pytest.mark.parametrize(
        'path',
        ['s3://bkt/a.txt', 'gs://bkt/a.txt', 'datasource://ds-1/a.txt'],
    )
    def test_download_rejects_uris(self, s3_handler, path):
        plugin = FileStoragePlugin(S3FileStorageConfig('bkt'))
        with pytest.raises(ValueError, match='relative to the base path'):
            plugin.download_file(path)

    def test_download_stays_inside_base_path(self, s3_handler):
        plugin = FileStoragePlugin(S3FileStorageConfig('bkt', base_path='in'))
        assert plugin.resolve_key('other/a.txt') == 'in/other/a.txt'
        with pytest.raises(ValueError):
            plugin.download_file('../other/a.txt')

    def test_download_not_found_propagates(self, s3_handler):
        _, handler = s3_handler
        handler.get_file.side_effect = CloudStorageFileNotFoundError('bkt', 'a')
        plugin = FileStoragePlugin(S3FileStorageConfig('bkt'))
        with pytest.raises(CloudStorageFileNotFoundError):
            plugin.download_file('a')

    def test_delete_file(self, s3_handler):
        _, handler = s3_handler
        plugin = FileStoragePlugin(S3FileStorageConfig('bkt', base_path='in'))

        uri = plugin.delete_file('docs/a.pdf')

        assert uri == 's3://bkt/in/docs/a.pdf'
        handler.delete_file.assert_called_once_with('bkt', 'in/docs/a.pdf')

    def test_list_files_strips_base_path(self, s3_handler):
        _, handler = s3_handler
        handler.list_files.return_value = (
            ['in/docs/a.pdf', 'in/docs/', 'in/test/vishnu'],
            False,
        )
        plugin = FileStoragePlugin(S3FileStorageConfig('bkt', base_path='in'))

        paths, has_next = plugin.list_files(page_size=50, page_number=1)

        assert paths == ['docs/a.pdf', 'test/vishnu']
        assert has_next is False
        handler.list_files.assert_called_once_with('bkt', 'in', 50, 1)

    def test_list_files_with_relative_prefix(self, s3_handler):
        _, handler = s3_handler
        handler.list_files.return_value = (['in/docs/a.pdf'], True)
        plugin = FileStoragePlugin(S3FileStorageConfig('bkt', base_path='in'))

        paths, has_next = plugin.list_files('docs', page_size=10, page_number=2)

        assert paths == ['docs/a.pdf']
        assert has_next is True
        handler.list_files.assert_called_once_with('bkt', 'in/docs', 10, 2)

    def test_list_folder_root_strips_base_path(self, s3_handler):
        _, handler = s3_handler
        updated = datetime(2025, 10, 1, tzinfo=timezone.utc)
        handler.list_folder.return_value = FolderListing(
            folders=['in/docs/', 'in/test/'],
            files=[
                StorageObject('in/readme.md', 120, 'text/markdown', updated),
                # The folder's own placeholder object is not a file.
                StorageObject('in/', 0),
            ],
            next_page_token='tok-2',
        )
        plugin = FileStoragePlugin(S3FileStorageConfig('bkt', base_path='in'))

        listing = plugin.list_folder(page_size=25)

        assert listing.folders == ['docs/', 'test/']
        assert listing.files == [
            StorageObject('readme.md', 120, 'text/markdown', updated)
        ]
        assert listing.next_page_token == 'tok-2'
        handler.list_folder.assert_called_once_with('bkt', 'in/', 25, None, '/')

    def test_list_folder_nested_prefix_and_page_token(self, s3_handler):
        _, handler = s3_handler
        handler.list_folder.return_value = FolderListing(
            folders=['in/docs/2025/'],
            files=[StorageObject('in/docs/a.pdf', 10), StorageObject('in/docs/', 0)],
        )
        plugin = FileStoragePlugin(S3FileStorageConfig('bkt', base_path='in'))

        listing = plugin.list_folder('/docs/', page_size=10, page_token='tok-1')

        assert listing.folders == ['docs/2025/']
        assert [item.key for item in listing.files] == ['docs/a.pdf']
        assert listing.next_page_token is None
        handler.list_folder.assert_called_once_with('bkt', 'in/docs/', 10, 'tok-1', '/')

    def test_list_folder_without_base_path_lists_bucket_root(self, gcs_handler):
        _, handler = gcs_handler
        handler.list_folder.return_value = FolderListing(
            folders=['docs/'], files=[StorageObject('a.txt', 1)]
        )
        plugin = FileStoragePlugin(GCSFileStorageConfig('bkt'))

        listing = plugin.list_folder()

        assert listing.folders == ['docs/']
        assert [item.key for item in listing.files] == ['a.txt']
        handler.list_folder.assert_called_once_with('bkt', '', 100, None, '/')

    def test_create_folder_writes_placeholder_under_base_path(self, s3_handler):
        _, handler = s3_handler
        plugin = FileStoragePlugin(S3FileStorageConfig('bkt', base_path='in'))

        uri = plugin.create_folder('/reports/2025/')

        assert uri == 's3://bkt/in/reports/2025/'
        handler.save_small_file.assert_called_once_with(
            b'', 'bkt', 'in/reports/2025/', None, False
        )

    def test_create_folder_requires_a_path(self, s3_handler):
        plugin = FileStoragePlugin(S3FileStorageConfig('bkt', base_path='in'))

        with pytest.raises(ValueError):
            plugin.create_folder('/')

    def test_list_folder_rejects_parent_segments(self, s3_handler):
        plugin = FileStoragePlugin(S3FileStorageConfig('bkt', base_path='in'))

        with pytest.raises(ValueError):
            plugin.list_folder('../secrets')


def test_gcs_storage_accepts_credentials_info():
    from flo_cloud.gcp import gcs

    with (
        patch.object(
            gcs.service_account.Credentials, 'from_service_account_info'
        ) as from_info,
        patch.object(gcs.storage, 'Client') as client,
    ):
        credentials = MagicMock()
        from_info.return_value = credentials
        storage = gcs.GCSStorage(credentials_info={'project_id': 'from-sa'})
        client.assert_called_once_with(project='from-sa', credentials=credentials)
        assert storage.project_id == 'from-sa'


class TestDatasourceUri:
    def test_build(self):
        assert build_datasource_uri('ds-1', '/docs//a.pdf') == (
            'datasource://ds-1/docs/a.pdf'
        )

    def test_build_rejects_empty_and_traversal(self):
        with pytest.raises(ValueError, match='path is required'):
            build_datasource_uri('ds-1', '/')
        with pytest.raises(ValueError):
            build_datasource_uri('ds-1', '../a.txt')

    def test_split(self):
        assert split_datasource_uri('datasource://ds-1/docs/a.pdf') == (
            'ds-1',
            'docs/a.pdf',
        )
        assert split_datasource_uri('DataSource://ds-1/a') == ('ds-1', 'a')

    def test_split_plain_key(self):
        assert split_datasource_uri('docs/a.pdf') is None
        assert split_datasource_uri('s3://bkt/a.pdf') is None

    @pytest.mark.parametrize(
        'path', ['datasource://', 'datasource://ds-1', 'datasource:///a']
    )
    def test_split_malformed(self, path):
        with pytest.raises(ValueError, match='Expected datasource://'):
            split_datasource_uri(path)

    def test_roundtrip(self):
        uri = build_datasource_uri('ds-1', 'docs/a.pdf')
        assert split_datasource_uri(uri) == ('ds-1', 'docs/a.pdf')
