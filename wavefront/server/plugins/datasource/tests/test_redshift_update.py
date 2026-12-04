"""Redshift row update: statement shape, merged params, SUPER handling, and
transaction behaviour."""

import json
from unittest.mock import MagicMock

import pytest
from flo_cloud.aws.redshift import RedshiftClient
from redshift_connector import Error as RedshiftError

TABLE = 'db.orders'


@pytest.fixture
def client():
    client = RedshiftClient.__new__(RedshiftClient)
    client.get_connection = MagicMock()
    client._get_super_columns = MagicMock(return_value=set())
    return client


def _connection(client):
    return client.get_connection.return_value.__enter__.return_value


def _cursor(client):
    return _connection(client).cursor.return_value


def test_sql_quotes_table_and_columns_and_passes_where(client):
    _cursor(client).rowcount = 1
    client.update_rows_json(TABLE, {'status': 'x', 'qty': 2}, 'id = :id', {'id': 7})

    query, _ = _cursor(client).execute.call_args.args
    assert query == (
        'UPDATE db.orders SET "status" = :set_0, "qty" = :set_1 ' 'WHERE id = :id'
    )


def test_params_are_merged(client):
    _cursor(client).rowcount = 1
    client.update_rows_json(TABLE, {'status': None}, 'id = :id', {'id': 7})

    _, params = _cursor(client).execute.call_args.args
    assert params == {'id': 7, 'set_0': None}


def test_super_column_is_json_parsed(client):
    client._get_super_columns.return_value = {'meta'}
    _cursor(client).rowcount = 1
    client.update_rows_json(TABLE, {'meta': {'a': [1]}}, 'id = :id', {'id': 1})

    query, params = _cursor(client).execute.call_args.args
    assert '"meta" = JSON_PARSE(:set_0)' in query
    assert params['set_0'] == json.dumps({'a': [1]})


def test_set_placeholders_do_not_collide_with_where_params(client):
    _cursor(client).rowcount = 1
    client.update_rows_json(
        TABLE, {'status': 'x'}, 'set_status = :set_status', {'set_status': 'a'}
    )

    query, params = _cursor(client).execute.call_args.args
    assert '"status" = :set_0' in query
    assert params == {'set_status': 'a', 'set_0': 'x'}


def test_set_placeholder_is_renamed_when_the_filter_uses_its_name(client):
    _cursor(client).rowcount = 1
    client.update_rows_json(TABLE, {'status': 'x'}, 'set_0 = :set_0', {'set_0': 'a'})

    query, params = _cursor(client).execute.call_args.args
    assert query == 'UPDATE db.orders SET "status" = :_set_0 WHERE set_0 = :set_0'
    assert params == {'set_0': 'a', '_set_0': 'x'}


def test_invalid_column_rejected(client):
    with pytest.raises(ValueError):
        client.update_rows_json(TABLE, {'bad"col': 1}, 'id = :id', {'id': 1})
    client.get_connection.assert_not_called()


@pytest.mark.parametrize('data, where', [({}, 'id = :id'), ({'a': 1}, '  ')])
def test_empty_data_or_where_rejected_before_connecting(client, data, where):
    with pytest.raises(ValueError):
        client.update_rows_json(TABLE, data, where, {})
    client.get_connection.assert_not_called()


def test_returns_rowcount_and_commits(client):
    _cursor(client).rowcount = 3
    result = client.update_rows_json(TABLE, {'a': 1}, 'id = :id', {'id': 1})

    assert result.rows_affected == 3
    _connection(client).commit.assert_called_once()


def test_rolls_back_on_error(client):
    _cursor(client).execute.side_effect = RedshiftError('boom')
    with pytest.raises(RedshiftError):
        client.update_rows_json(TABLE, {'a': 1}, 'id = :id', {'id': 1})

    _connection(client).rollback.assert_called_once()
    _connection(client).commit.assert_not_called()


def test_column_type_lookup_failure_stops_the_update_before_writing():
    client = RedshiftClient.__new__(RedshiftClient)
    client.get_connection = MagicMock()
    client.execute_query_as_dict = MagicMock(side_effect=RedshiftError('denied'))

    with pytest.raises(RedshiftError, match='denied'):
        client.update_rows_json(TABLE, {'meta': {'a': [1]}}, 'id = :id', {'id': 1})

    client.get_connection.assert_not_called()


def test_column_type_lookup_failure_still_falls_back_when_not_strict():
    client = RedshiftClient.__new__(RedshiftClient)
    client.execute_query_as_dict = MagicMock(side_effect=RedshiftError('denied'))

    assert client._get_super_columns(TABLE, ['meta']) == set()
