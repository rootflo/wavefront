"""Worker startup check of the Redis that result events go to."""

from unittest.mock import patch

import pytest

import celery_worker.services as services
from celery_worker.signals import check_result_cache


def test_check_result_cache_exits_when_redis_is_unreachable():
    with (
        patch.object(
            services, 'build_result_cache', side_effect=RuntimeError('ping failed')
        ),
        pytest.raises(SystemExit) as exit_info,
    ):
        check_result_cache()

    assert exit_info.value.code == 1


def test_check_result_cache_closes_its_client():
    with patch.object(services, 'build_result_cache') as build:
        check_result_cache()

    build.return_value.close.assert_called_once_with()
