import asyncio

from db_repo_module.database.connection import DatabaseClient, DatabaseConfig


def make_client() -> DatabaseClient:
    # Building the engine doesn't connect, so no database is needed.
    return DatabaseClient(
        DatabaseConfig(
            username='user',
            password='pass',
            host='localhost',
            port='5432',
            db_name='db',
        )
    )


def test_engine_hides_sql_parameters():
    client = make_client()
    try:
        assert client.engine.sync_engine.hide_parameters is True
    finally:
        asyncio.run(client.close())
