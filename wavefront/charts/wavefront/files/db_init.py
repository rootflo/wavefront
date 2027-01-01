"""Prepare a Wavefront database before its server starts.

Waits for PostgreSQL, creates the database when asked to, and runs the schema
migrations. An advisory lock makes pods that start together take turns; the
server would otherwise run the migrations in every process at once.

Usage: db_init.py floware|floconsole
"""

import importlib.util
import os
import re
import sys
import time
from pathlib import Path

import psycopg2
from alembic import command
from alembic.config import Config
from psycopg2 import errors, sql

APPS = {
    # app: (env prefix, package holding alembic.ini, path inside the package)
    'floware': ('DB_', 'db_repo_module', 'alembic.ini'),
    'floconsole': ('CONSOLE_DB_', 'floconsole', 'db/alembic.ini'),
}
WAIT_SECONDS = 300
LOCK_KEY = 0x77617665  # arbitrary, fixed
# Failures that waiting cannot fix. Matched on the message because psycopg2
# leaves pgcode as None when connecting fails. Anything else is retried.
PERMANENT_ERROR = re.compile(
    r'password authentication failed'
    r'|(?:database|role) ".*" does not exist'
    r'|no pg_hba\.conf entry for'
    r'|pg_hba\.conf rejects connection for'
)

app = sys.argv[1]
prefix, package, ini = APPS[app]


def connect(dbname):
    conn = psycopg2.connect(
        host=os.environ[f'{prefix}HOST'],
        port=os.environ[f'{prefix}PORT'],
        user=os.environ[f'{prefix}USERNAME'],
        password=os.environ[f'{prefix}PASSWORD'],
        dbname=dbname,
        connect_timeout=5,
    )
    conn.autocommit = True
    return conn


def connect_with_retry(dbname):
    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        try:
            return connect(dbname)
        except psycopg2.OperationalError as e:
            if PERMANENT_ERROR.search(str(e)):
                sys.exit(
                    f'Cannot connect to PostgreSQL, not retrying: {str(e).strip()}'
                )
            if time.monotonic() > deadline:
                raise
            print(f'Waiting for PostgreSQL: {str(e).strip()}', flush=True)
            time.sleep(3)


db_name = os.environ[f'{prefix}NAME']

if os.environ.get('WAVEFRONT_CREATE_DATABASE') == 'true':
    with connect_with_retry('postgres').cursor() as cur:
        cur.execute('SELECT 1 FROM pg_database WHERE datname = %s', (db_name,))
        if cur.fetchone() is None:
            try:
                cur.execute(
                    sql.SQL('CREATE DATABASE {}').format(sql.Identifier(db_name))
                )
                print(f'Created database {db_name}', flush=True)
            except (errors.DuplicateDatabase, errors.UniqueViolation):
                pass  # another pod created it first

conn = connect_with_retry(db_name)
with conn.cursor() as cur:
    cur.execute('SELECT pg_advisory_lock(%s)', (LOCK_KEY,))
    if app == 'floware':
        cur.execute('CREATE EXTENSION IF NOT EXISTS vector')
    spec = importlib.util.find_spec(package)
    config = Path(spec.submodule_search_locations[0]) / ini
    command.upgrade(Config(str(config)), 'head')
conn.close()  # releases the lock
print(f'{app} database is ready', flush=True)
