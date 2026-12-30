"""Report what crosses namespaces today, and who should own what has none.

    python -m floware.namespace_audit --output /tmp/namespace-audit.json

Read-only: the database transaction refuses writes, files are only read, and the
cache is not touched. Exits with 2 if anything could not be read, because a
partial report must not look clean.

Settings come from floware's .env when it exists (it wins over exported
variables; --env-file picks another), otherwise from the environment.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any, List

from authz_module.scope import system_scope
from floware.app_migrations.context import (
    DEFAULT_ENV_FILE,
    AppMigrationContext,
    build_container,
    load_env_file,
)

COMPLETE, INCOMPLETE = 0, 2


def _parse_args(argv: List[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog='python -m floware.namespace_audit',
        description='Report references between namespaces. Changes nothing.',
    )
    parser.add_argument(
        '--output', required=True, type=Path, help='where to write the JSON report'
    )
    parser.add_argument(
        '--env-file',
        default=str(DEFAULT_ENV_FILE),
        help="env file to load (default: floware's .env); it wins over exported variables",
    )
    args = parser.parse_args(argv)
    if not args.output.parent.is_dir():
        parser.error(f'{args.output.parent} is not a directory')
    return args


async def run_audit(db_client: Any, storage: Any, bucket: str, output: Path) -> int:
    # Imported late: modules these pull in may read env, which main() loads first.
    from floware.namespace_audit.loader import load_snapshot
    from floware.namespace_audit.report import build_report, summary

    report = build_report(await load_snapshot(db_client, storage, bucket))
    output.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print('\n'.join(summary(report)))
    print(f'\nFull report: {output}')
    return COMPLETE if report['complete'] else INCOMPLETE


async def _run(args: argparse.Namespace) -> int:
    load_env_file(Path(args.env_file))
    ctx = AppMigrationContext(build_container(), dry_run=True)
    db_client = ctx.db_client
    try:
        return await run_audit(db_client, ctx.cloud_storage, ctx.bucket, args.output)
    finally:
        await db_client.close()


def main(argv: List[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    with system_scope('namespace audit'):
        return asyncio.run(_run(args))
