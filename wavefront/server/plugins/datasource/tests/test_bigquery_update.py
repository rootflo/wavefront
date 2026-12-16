"""BigQuery row updates: the UPDATE statement built, how SET values are typed,
and the refusals that happen before any job is submitted."""

import datetime
import json
from unittest.mock import MagicMock

import pytest
from datasource.bigquery import BigQueryPlugin
from flo_cloud.gcp.bigquery import BigQueryClient
from flo_cloud.postgres import RowMutationResult
from google.api_core.exceptions import BadRequest

TABLE = 'proj.ds.orders'

SCHEMA = [
    {'name': 'id', 'type': 'INTEGER'},
    {'name': 'name', 'type': 'STRING'},
    {'name': 'ship_date', 'type': 'DATE'},
    {'name': 'paid', 'type': 'BOOLEAN'},
    {'name': 'meta', 'type': 'JSON'},
    {'name': 'address', 'type': 'RECORD'},
]


@pytest.fixture
def client():
    client = object.__new__(BigQueryClient)
    client.timeout = 30
    client.client = MagicMock()
    client.get_table_schema = MagicMock(return_value=SCHEMA)
    client.client.query.return_value.num_dml_affected_rows = 3
    return client


def _submitted(client):
    call = client.client.query.call_args
    return call.args[0], call.kwargs['job_config'].query_parameters


def _triples(params):
    return [(p.name, p.type_, p.value) for p in params]


def test_sql_quotes_table_and_columns_and_passes_where_through(client):
    client.update_rows_json(TABLE, {'name': 'x', 'paid': True}, 'a.id = @id', {'id': 7})

    query, _ = _submitted(client)
    assert query == (
        'UPDATE `proj.ds.orders` AS a SET `name` = @set_0, `paid` = @set_1 '
        'WHERE a.id = @id'
    )
    client.get_table_schema.assert_called_once_with('ds', 'orders')


def test_set_values_are_typed_from_the_schema_and_where_params_follow(client):
    client.update_rows_json(
        TABLE,
        {
            'ship_date': '2024-05-01',
            'paid': False,
            'name': None,
            'meta': {'tags': ['a']},
        },
        'id = @id',
        {'id': 7},
    )

    query, params = _submitted(client)
    assert 'SET `ship_date` = @set_0, `paid` = @set_1, `name` = NULL' in query
    assert '`meta` = PARSE_JSON(@set_3)' in query
    assert _triples(params) == [
        # The string is sent as is; QueryJobConfig parses it back to a date on read.
        ('set_0', 'DATE', datetime.date(2024, 5, 1)),
        ('set_1', 'BOOL', False),
        ('set_3', 'STRING', json.dumps({'tags': ['a']})),
        ('id', 'INT64', 7),
    ]


def test_set_placeholder_is_renamed_when_the_filter_uses_its_name(client):
    client.update_rows_json(TABLE, {'name': 'x'}, 'set_0 = @set_0', {'set_0': 'a'})

    query, params = _submitted(client)
    assert query == (
        'UPDATE `proj.ds.orders` AS a SET `name` = @_set_0 WHERE set_0 = @set_0'
    )
    assert _triples(params) == [('_set_0', 'STRING', 'x'), ('set_0', 'STRING', 'a')]


def test_column_match_is_case_insensitive_and_uses_the_schema_name(client):
    client.update_rows_json(TABLE, {'NAME': 'x'}, 'id = @id', {'id': 1})

    assert _submitted(client)[0].startswith('UPDATE `proj.ds.orders` AS a SET `name` =')


def test_returns_the_affected_row_count(client):
    assert client.update_rows_json(TABLE, {'name': 'x'}, 'id = @id', {'id': 1}) == 3


@pytest.mark.parametrize(
    'data, where, message',
    [
        ({}, 'id = @id', 'No columns to update'),
        ({'name': 'x'}, '', 'where clause is required'),
        ({'name': 'x'}, '   ', 'where clause is required'),
    ],
)
def test_empty_data_or_where_is_refused_before_any_call(client, data, where, message):
    with pytest.raises(ValueError, match=message):
        client.update_rows_json(TABLE, data, where, {'id': 1})

    client.get_table_schema.assert_not_called()
    client.client.query.assert_not_called()


def test_unknown_columns_are_named_and_nothing_is_submitted(client):
    with pytest.raises(ValueError, match='nope, other'):
        client.update_rows_json(
            TABLE, {'name': 'x', 'nope': 1, 'other': 2}, 'id = @id', {'id': 1}
        )

    client.client.query.assert_not_called()


def test_nested_value_for_a_non_json_column_is_refused(client):
    with pytest.raises(ValueError, match="'name' is STRING"):
        client.update_rows_json(TABLE, {'name': {'a': 1}}, 'id = @id', {'id': 1})

    client.client.query.assert_not_called()


def test_column_type_that_cannot_be_bound_is_refused(client):
    with pytest.raises(ValueError, match='RECORD'):
        client.update_rows_json(TABLE, {'address': 'x'}, 'id = @id', {'id': 1})


def test_streaming_buffer_rejection_becomes_a_readable_error(client):
    client.client.query.return_value.result.side_effect = BadRequest(
        'UPDATE or DELETE statement over table proj.ds.orders would affect rows '
        'in the streaming buffer, which is not supported'
    )

    with pytest.raises(ValueError) as raised:
        client.update_rows_json(TABLE, {'name': 'x'}, 'id = @id', {'id': 1})

    assert str(raised.value) == (
        "Rows inserted into 'orders' in roughly the last 90 minutes are still in "
        "BigQuery's streaming buffer and cannot be updated yet; retry later."
    )


def test_other_bigquery_errors_propagate(client):
    client.client.query.return_value.result.side_effect = BadRequest('syntax error')

    with pytest.raises(BadRequest):
        client.update_rows_json(TABLE, {'name': 'x'}, 'id = @id', {'id': 1})


def test_plugin_prefixes_the_table_and_returns_a_mutation_result():
    plugin = object.__new__(BigQueryPlugin)
    plugin.table_prefix = 'proj.ds.'
    plugin.client = MagicMock()
    plugin.client.update_rows_json.return_value = 5

    result = plugin.update_rows_json(
        'orders', {'name': 'x'}, 'id = @id', {'id': 1}, capture=True, capture_limit=10
    )

    plugin.client.update_rows_json.assert_called_once_with(
        'proj.ds.orders', {'name': 'x'}, 'id = @id', {'id': 1}
    )
    assert result == RowMutationResult(rows_affected=5)
