# #!/usr/bin/env python3
# """
# Test script for the new grammar-based OData parser
# """

from datasource.odata_parser import ODataFilterError, ODataQueryParser
from datasource.dialect import BigQuerySqlDialect
from datasource.dialect import MSSQLSqlDialect
from datasource.dialect import PostgresSqlDialect
from datasource.dialect import RedshiftSqlDialect

from datetime import datetime
import os
import pytest


def fill_odata_query(sql_expr: str, parameters: dict = {}) -> str:
    output_sql = sql_expr
    dynamic_var_char = '@'
    param_names = sorted(parameters.keys(), key=len, reverse=True)
    for parameter in param_names:
        if isinstance(parameters[parameter], str):
            output_sql = output_sql.replace(
                f'{dynamic_var_char}{parameter}', f"'{parameters[parameter]}'"
            )
        if isinstance(parameters[parameter], int):
            output_sql = output_sql.replace(
                f'{dynamic_var_char}{parameter}', str(parameters[parameter])
            )

    return output_sql


parser = ODataQueryParser(type='sql')
redshift_parser = ODataQueryParser(
    type='sql', dynamic_var_char=':', dialect=RedshiftSqlDialect()
)
postgres_parser = ODataQueryParser(
    type='sql', dynamic_var_char=':', dialect=PostgresSqlDialect()
)
bigquery_parser = ODataQueryParser(
    type='sql', dynamic_var_char='@', dialect=BigQuerySqlDialect()
)
mssql_parser = ODataQueryParser(
    type='sql', dynamic_var_char=':', dialect=MSSQLSqlDialect()
)


# Set cloud provider for testing
os.environ['CLOUD_PROVIDER'] = 'gcp'


def test_basic_equality_filter():
    filter_expr = "name eq 'John'"
    expected_sql = 'name = @name'
    expected_params = {'name': 'John'}
    sql_expr, params = parser.prepare_odata_filter(filter_expr)
    assert sql_expr == expected_sql
    assert params == expected_params


def test_equality_filter_with_quotes():
    filter_expr = "branch eq 'Agar - (MP) 5323'"
    expected_sql = 'branch = @branch'
    expected_params = {'branch': 'Agar - (MP) 5323'}
    sql_expr, params = parser.prepare_odata_filter(filter_expr)
    assert sql_expr == expected_sql
    assert params == expected_params


def test_numeric_comparison():
    filter_expr = 'age gt 25'
    expected_sql = 'age > @age'
    expected_params = {'age': 25}
    sql_expr, params = parser.prepare_odata_filter(filter_expr)
    assert sql_expr == expected_sql
    assert params == expected_params


def test_date_comparison():
    filter_expr = 'created_at gt 2024-01-01T00:00:00'
    expected_sql = 'created_at > @created_at'
    expected_params = {'created_at': datetime(2024, 1, 1, 0, 0)}
    sql_expr, params = parser.prepare_odata_filter(filter_expr)
    assert sql_expr == expected_sql
    assert params == expected_params


def test_contains_operator():
    filter_expr = "description contains 'test'"
    expected_sql = 'LOWER(description) LIKE LOWER(@description)'
    expected_params = {'description': '%test%'}
    sql_expr, params = parser.prepare_odata_filter(filter_expr)
    assert sql_expr == expected_sql
    assert params == expected_params


def test_redshift_contains_casts_super_paths():
    filter_expr = "metadata1.value_1 contains 'foo'"
    expected_sql = 'CAST(metadata1.value_1 AS VARCHAR) ILIKE :metadata1_value_1'
    expected_params = {'metadata1_value_1': '%foo%'}
    sql_expr, params = redshift_parser.prepare_odata_filter(filter_expr)
    assert sql_expr == expected_sql
    assert params == expected_params


def test_postgres_contains_uses_ilike():
    filter_expr = "description contains 'test'"
    expected_sql = 'description ILIKE :description'
    expected_params = {'description': '%test%'}
    sql_expr, params = postgres_parser.prepare_odata_filter(filter_expr)
    assert sql_expr == expected_sql
    assert params == expected_params


def test_bigquery_contains_casts_to_string():
    filter_expr = "description contains 'test'"
    expected_sql = 'LOWER(CAST(description AS STRING)) LIKE LOWER(@description)'
    expected_params = {'description': '%test%'}
    sql_expr, params = bigquery_parser.prepare_odata_filter(filter_expr)
    assert sql_expr == expected_sql
    assert params == expected_params


def test_mssql_contains_casts_to_nvarchar():
    filter_expr = "description contains 'test'"
    expected_sql = 'LOWER(CAST(description AS NVARCHAR(MAX))) LIKE LOWER(:description)'
    expected_params = {'description': '%test%'}
    sql_expr, params = mssql_parser.prepare_odata_filter(filter_expr)
    assert sql_expr == expected_sql
    assert params == expected_params


def test_in_operator():
    filter_expr = "status in ['active', 'pending']"
    expected_sql = 'status IN (@status_0, @status_1)'
    expected_params = {'status_0': 'active', 'status_1': 'pending'}
    sql_expr, params = parser.prepare_odata_filter(filter_expr)
    assert sql_expr == expected_sql
    assert params == expected_params


def test_complex_and_condition():
    filter_expr = "age gt 25 $and status eq 'active'"
    expected_sql = 'age > @age AND status = @status'
    expected_params = {'age': 25, 'status': 'active'}
    sql_expr, params = parser.prepare_odata_filter(filter_expr)
    assert sql_expr == expected_sql
    assert params == expected_params


def test_complex_or_condition():
    filter_expr = "status eq 'active' $or status eq 'pending'"
    expected_sql = 'status = @status OR status = @status_1'
    expected_params = {'status': 'active', 'status_1': 'pending'}
    sql_expr, params = parser.prepare_odata_filter(filter_expr)
    assert sql_expr == expected_sql
    assert params == expected_params


def test_complex_or_condition_with_quotes():
    filter_expr = "(branch eq 'Agar - (MP) 5323' $or created_at gt 2025-05-04T05:59:56)"
    expected_sql = '(branch = @branch OR created_at > @created_at)'
    expected_params = {
        'branch': 'Agar - (MP) 5323',
        'created_at': datetime(2025, 5, 4, 5, 59, 56),
    }
    sql_expr, params = parser.prepare_odata_filter(filter_expr)
    assert sql_expr == expected_sql
    assert params == expected_params


def test_empty_filter():
    sql_expr, params = parser.prepare_odata_filter('')
    assert sql_expr is None
    assert params is None


def test_invalid_operator():
    with pytest.raises(ValueError, match='Expected operator, got TokenType.FIELD'):
        parser.prepare_odata_filter("name invalid_op 'John'")


def test_invalid_filter_format():
    with pytest.raises(ValueError, match='Expected operator, got TokenType.FIELD'):
        parser.prepare_odata_filter('invalid filter format')


def test_multiple_conditions_with_same_field():
    filter_expr = "status eq 'active' $and status eq 'pending'"
    expected_sql = 'status = @status AND status = @status_1'
    expected_params = {'status': 'active', 'status_1': 'pending'}
    sql_expr, params = parser.prepare_odata_filter(filter_expr)
    assert sql_expr == expected_sql
    assert params == expected_params


def test_less_than_or_equal():
    filter_expr = 'age lte 30'
    expected_sql = 'age <= @age'
    expected_params = {'age': 30}
    sql_expr, params = parser.prepare_odata_filter(filter_expr)
    assert sql_expr == expected_sql
    assert params == expected_params


def test_greater_than_or_equal():
    filter_expr = 'age gte 18'
    expected_sql = 'age >= @age'
    expected_params = {'age': 18}
    sql_expr, params = parser.prepare_odata_filter(filter_expr)
    assert sql_expr == expected_sql
    assert params == expected_params


def test_greater_than_or_equal_filling():
    filter_expr = 'age gte 18'
    expected_sql = 'age >= 18'
    sql_expr, params = parser.prepare_odata_filter(filter_expr)
    fill_odata = fill_odata_query(sql_expr, params)
    assert fill_odata == expected_sql


def test_multiple_conditions_with_same_field_filling():
    filter_expr = "status eq 'active' $and status eq 'pending'"
    expected_sql = "status = 'active' AND status = 'pending'"
    sql_expr, params = parser.prepare_odata_filter(filter_expr)
    fill_odata = fill_odata_query(sql_expr, params)
    assert fill_odata == expected_sql


def test_multiple_conditions_with_loan_amt():
    filter_expr = "created_at gt 2025-07-23T07:42:44 $and (loan_id contains '96444' $or branch contains '96444' $or region contains '96444' $or zone contains '96444' $or loan_amount eq '96444')"
    expected_sql = (
        'created_at > @created_at AND ('
        "LOWER(loan_id) LIKE LOWER('%96444%') OR "
        "LOWER(branch) LIKE LOWER('%96444%') OR "
        "LOWER(region) LIKE LOWER('%96444%') OR "
        "LOWER(zone) LIKE LOWER('%96444%') OR "
        "loan_amount = '96444')"
    )
    sql_expr, params = parser.prepare_odata_filter(filter_expr)
    fill_odata = fill_odata_query(sql_expr, params)
    assert fill_odata == expected_sql


def test_multiple_conditions_with_contains():
    filter_expr = '(loan_amount gt 50000 $and loan_amount lt 100000 $or loan_amount gt 100000 $and loan_amount lt 250000 $or loan_amount gt 250000 $and loan_amount lt 500000 $or loan_amount gt 500000) $and created_at gt 2025-07-23T08:03:37'
    expected_sql = '(loan_amount > @loan_amount AND loan_amount < @loan_amount_1 OR loan_amount > @loan_amount_2 AND loan_amount < @loan_amount_3 OR loan_amount > @loan_amount_4 AND loan_amount < @loan_amount_5 OR loan_amount > @loan_amount_6) AND created_at > @created_at'
    sql_expr, _ = parser.prepare_odata_filter(filter_expr)
    assert sql_expr == expected_sql


def test_multiple_conditions_with_float():
    filter_expr = '(gold_purity gt 91.67) $and created_at gt 2025-07-23T10:07:03'
    expected_sql = '(gold_purity > @gold_purity) AND created_at > @created_at'
    sql_expr, params = parser.prepare_odata_filter(filter_expr)
    assert params['gold_purity'] == 91.67
    assert sql_expr == expected_sql


def test_join_filter():
    filter_expr = 'a.id eq 1 $and b.customer_id eq 2'
    expected_sql = 'a.id = @a_id AND b.customer_id = @b_customer_id'
    expected_params = {'a_id': 1, 'b_customer_id': 2}
    sql_expr, params = parser.prepare_odata_filter(filter_expr)
    assert sql_expr == expected_sql
    assert params == expected_params


def test_join_filter_with_string_values():
    filter_expr = "a.name eq 'John' $and b.status eq 'active'"
    expected_sql = 'a.name = @a_name AND b.status = @b_status'
    expected_params = {'a_name': 'John', 'b_status': 'active'}
    sql_expr, params = parser.prepare_odata_filter(filter_expr)
    assert sql_expr == expected_sql
    assert params == expected_params


def test_join_filter_with_multiple_conditions():
    filter_expr = 'a.id eq 1 $and b.customer_id eq 2 $and c.order_id eq 3'
    expected_sql = (
        'a.id = @a_id AND b.customer_id = @b_customer_id AND c.order_id = @c_order_id'
    )
    expected_params = {'a_id': 1, 'b_customer_id': 2, 'c_order_id': 3}
    sql_expr, params = parser.prepare_odata_filter(filter_expr)
    assert sql_expr == expected_sql
    assert params == expected_params


def test_join_filter_with_contains_operator():
    filter_expr = "a.name contains 'John' $and b.description contains 'test'"
    expected_sql = (
        'LOWER(a.name) LIKE LOWER(@a_name) '
        'AND LOWER(b.description) LIKE LOWER(@b_description)'
    )
    expected_params = {'a_name': '%John%', 'b_description': '%test%'}
    sql_expr, params = parser.prepare_odata_filter(filter_expr)
    assert sql_expr == expected_sql
    assert params == expected_params


def test_join_filter_with_comparison_operators():
    filter_expr = 'a.age gt 25 $and b.salary lt 50000'
    expected_sql = 'a.age > @a_age AND b.salary < @b_salary'
    expected_params = {'a_age': 25, 'b_salary': 50000}
    sql_expr, params = parser.prepare_odata_filter(filter_expr)
    assert sql_expr == expected_sql
    assert params == expected_params


def test_join_filter_with_same_field_different_tables():
    filter_expr = 'a.id eq 1 $and b.id eq 2'
    expected_sql = 'a.id = @a_id AND b.id = @b_id'
    expected_params = {'a_id': 1, 'b_id': 2}
    sql_expr, params = parser.prepare_odata_filter(filter_expr)
    assert sql_expr == expected_sql
    assert params == expected_params


def test_param_prefix_namespaces_generated_names():
    sql_expr, params = parser.prepare_odata_filter("region eq 'south'", 'flt_')
    assert sql_expr == 'region = @flt_region'
    assert params == {'flt_region': 'south'}


def test_prefixes_keep_separately_parsed_filters_from_colliding():
    filter_sql, filter_params = parser.prepare_odata_filter("region eq 'south'", 'flt_')
    rls_sql, rls_params = parser.prepare_odata_filter(
        "region eq 'north' $or region eq 'east'", 'rls_'
    )

    assert filter_sql == 'region = @flt_region'
    assert rls_sql == 'region = @rls_region OR region = @rls_region_1'
    assert not filter_params.keys() & rls_params.keys()
    assert {**filter_params, **rls_params} == {
        'flt_region': 'south',
        'rls_region': 'north',
        'rls_region_1': 'east',
    }


@pytest.mark.parametrize(
    'filter_expr',
    [
        "order_id eq 'O-1' status eq 'SHIPPED'",
        "(order_id eq 'O-1') status",
    ],
)
def test_trailing_tokens_are_rejected(filter_expr):
    with pytest.raises(ODataFilterError, match='Unexpected token'):
        parser.prepare_odata_filter(filter_expr)


@pytest.mark.parametrize(
    'filter_expr, expected',
    [
        (
            "order_id eq 'O-1' and status eq 'SHIPPED'",
            'order_id = @order_id AND status = @status',
        ),
        (
            "order_id eq 'O-1' or status eq 'SHIPPED'",
            'order_id = @order_id OR status = @status',
        ),
    ],
)
def test_lowercase_logical_operators(filter_expr, expected):
    sql, params = parser.prepare_odata_filter(filter_expr)
    assert sql == expected
    assert params == {'order_id': 'O-1', 'status': 'SHIPPED'}


def test_expand_filter_keeps_logical_operators():
    join_sql, aliases, where_clause, params = parser.prepare_odata_joins(
        "$expand=orders($filter=id eq 'a' $and status eq 'b')&$join=cid",
        'customers',
    )
    assert aliases == ['orders']
    assert (
        where_clause == '(orders.id = @orders_id_ AND orders.status = @orders_status_)'
    )
    assert params == {'orders_id_': 'a', 'orders_status_': 'b'}


def test_expand_filter_field_containing_an_operator_name():
    # 'sequence' contains 'eq'; the field name must survive intact.
    _, _, where_clause, params = parser.prepare_odata_joins(
        '$expand=orders($filter=sequence eq 3)', 'customers'
    )
    assert where_clause == '(orders.sequence = @orders_sequence_)'
    assert params == {'orders_sequence_': 3}
