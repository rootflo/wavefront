import pytest

from flo_cloud.mssql.mssql import MSSQLClient


def convert(query, params):
    # _convert_named_params reads nothing from the instance.
    return MSSQLClient._convert_named_params(None, query, params)[0]


@pytest.mark.parametrize(
    'query, expected',
    [
        (
            'SELECT * FROM t WHERE id = :id AND n > :n',
            'SELECT * FROM t WHERE id = %(id)s AND n > %(n)s',
        ),
        (
            "SELECT FORMAT(t, 'HH:mm') FROM x WHERE id = :id",
            "SELECT FORMAT(t, 'HH:mm') FROM x WHERE id = %(id)s",
        ),
        ("SELECT 'it''s :id' WHERE id = :id", "SELECT 'it''s :id' WHERE id = %(id)s"),
        (
            'SELECT [col:id], "q:id" FROM x WHERE id = :id',
            'SELECT [col:id], "q:id" FROM x WHERE id = %(id)s',
        ),
        ('SELECT [a]]:id] WHERE id = :id', 'SELECT [a]]:id] WHERE id = %(id)s'),
        ('SELECT 1 -- :id\nWHERE id = :id', 'SELECT 1 -- :id\nWHERE id = %(id)s'),
        ('SELECT 1 -- :id\rWHERE id = :id', 'SELECT 1 -- :id\rWHERE id = %(id)s'),
        (
            'SELECT /* a /* b */ :id */ 1 WHERE id = :id',
            'SELECT /* a /* b */ :id */ 1 WHERE id = %(id)s',
        ),
        ('SELECT ::fn_x() WHERE id = :id', 'SELECT ::fn_x() WHERE id = %(id)s'),
    ],
)
def test_named_params_are_converted_only_outside_literals_and_comments(query, expected):
    assert convert(query, {'id': 1, 'n': 2}) == expected


def test_a_query_without_params_is_unchanged():
    query = "SELECT FORMAT(t, 'HH:mm')"
    assert convert(query, None) == query
