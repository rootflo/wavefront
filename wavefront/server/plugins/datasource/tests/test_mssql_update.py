"""MSSQLClient.update_rows_json builds one aliased UPDATE, binds the SET values
and the OData predicate's parameters together, and returns the row count."""

import json
from unittest.mock import MagicMock

import pytest
from flo_cloud.mssql import MSSQLClient
from flo_cloud.postgres import RowMutationResult


@pytest.fixture
def client():
    client = MSSQLClient(host='h', schema='tenant')
    client.get_connection = MagicMock()
    return client


def _conn(client):
    return client.get_connection.return_value.__enter__.return_value


def _cursor(client):
    return _conn(client).cursor.return_value


def test_sql_qualifies_and_quotes_table_and_columns(client):
    client.update_rows_json(
        'orders', {'status': 'x', 'we]ird': 1}, 'a.id = :id', {'id': 7}
    )

    sql, _ = _cursor(client).execute.call_args.args
    assert sql == (
        'UPDATE a SET [status] = %(set_0)s, [we]]ird] = %(set_1)s '
        'FROM [tenant].[orders] AS a WHERE a.id = %(id)s'
    )


def test_qualified_table_name_is_kept(client):
    client.update_rows_json('other.orders', {'s': 1}, '1=1 AND id = :id', {'id': 1})

    sql, _ = _cursor(client).execute.call_args.args
    assert 'FROM [other].[orders] AS a' in sql


def test_set_and_where_params_are_merged(client):
    client.update_rows_json(
        'orders', {'status': 'x', 'n': 2}, 'id = :id AND n > :min', {'id': 7, 'min': 1}
    )

    _, bound = _cursor(client).execute.call_args.args
    assert bound == {'set_0': 'x', 'set_1': 2, 'id': 7, 'min': 1}


def test_dict_serialized_and_none_bound(client):
    client.update_rows_json(
        'orders',
        {'meta': {'a': [1]}, 'tags': ['t'], 'note': None},
        'id = :id',
        {'id': 1},
    )

    _, bound = _cursor(client).execute.call_args.args
    assert bound['set_0'] == json.dumps({'a': [1]})
    assert bound['set_1'] == json.dumps(['t'])
    assert bound['set_2'] is None


def test_colon_in_column_name_is_not_converted(client):
    client.update_rows_json('orders', {'a:b': 1}, 'id = :id', {'id': 1})

    sql, _ = _cursor(client).execute.call_args.args
    assert '[a:b] = %(set_0)s' in sql


@pytest.mark.parametrize('where', ['', '   ', None])
def test_empty_where_clause_is_refused_before_connecting(client, where):
    with pytest.raises(ValueError, match='where clause'):
        client.update_rows_json('orders', {'s': 1}, where, {})

    client.get_connection.assert_not_called()


def test_empty_data_is_refused_before_connecting(client):
    with pytest.raises(ValueError, match='column'):
        client.update_rows_json('orders', {}, 'id = :id', {'id': 1})

    client.get_connection.assert_not_called()


def test_returns_rowcount_and_commits(client):
    _cursor(client).rowcount = 3

    result = client.update_rows_json('orders', {'s': 1}, 'id = :id', {'id': 1})

    assert isinstance(result, RowMutationResult)
    assert result.rows_affected == 3
    _conn(client).commit.assert_called_once()
    _conn(client).rollback.assert_not_called()
    _cursor(client).close.assert_called_once()


def test_execute_error_rolls_back_and_raises(client):
    _cursor(client).execute.side_effect = RuntimeError('boom')

    with pytest.raises(RuntimeError, match='boom'):
        client.update_rows_json('orders', {'s': 1}, 'id = :id', {'id': 1})

    _conn(client).rollback.assert_called_once()
    _conn(client).commit.assert_not_called()


def test_set_placeholder_is_renamed_when_the_filter_uses_its_name(client):
    client.update_rows_json('orders', {'status': 'x'}, 'set_0 = :set_0', {'set_0': 'a'})

    sql, params = _cursor(client).execute.call_args.args
    assert sql == (
        'UPDATE a SET [status] = %(_set_0)s FROM [tenant].[orders] AS a '
        'WHERE set_0 = %(set_0)s'
    )
    assert params == {'set_0': 'a', '_set_0': 'x'}
