"""The report as JSON, and the short version that is printed.

Holds ids, names, namespaces and locations. Never prompts, code, configuration
values, credentials or payloads.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Any, Dict, List

from agents_module.utils.entity_model import IMAGE_KNOWLEDGE_BASE, Snapshot
from agents_module.utils.entity_references import UUID_PATTERN
from floware.namespace_audit.analysis import analyse

_CANNOT_SEE = (
    'Ids and names built at run time or passed in as variables, except where '
    'listed as unresolved.',
    'Configurations read by a function that renames or destructures surfboard.',
    'Frontends and services that call floware directly, mostly for datasources '
    'and knowledge bases.',
)


def build_report(snapshot: Snapshot) -> Dict[str, Any]:
    cannot_see = list(_CANNOT_SEE)
    unsearchable = sum(
        1
        for entity in snapshot.entities
        if entity.kind == IMAGE_KNOWLEDGE_BASE and not UUID_PATTERN.fullmatch(entity.id)
    )
    if unsearchable:
        cannot_see.append(
            f'Uses of {unsearchable} image knowledge base(s) whose id is not a UUID.'
        )
    return {
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'complete': not snapshot.unread,
        'not_read': [
            {'source': unread.source, 'reason': unread.reason}
            for unread in sorted(snapshot.unread, key=lambda u: (u.source, u.reason))
        ],
        'cannot_see': cannot_see,
        'entities': dict(sorted(Counter(e.kind for e in snapshot.entities).items())),
        'namespaces': sorted(snapshot.namespaces),
        **analyse(snapshot),
    }


def summary(report: Dict[str, Any]) -> List[str]:
    lines = [
        f'{len(report["namespaces"])} namespace(s), '
        f'{sum(report["entities"].values())} entities',
        '',
        'Findings',
    ]
    lines += [f'  {name:<18}{len(found)}' for name, found in report['findings'].items()]
    suggestions = Counter(s['suggestion'] for s in report['suggestions'])
    if suggestions:
        lines += ['', "Things in 'default' that other namespaces use, and what to do"]
    lines += [f'  {name:<18}{count}' for name, count in sorted(suggestions.items())]
    if not report['complete']:
        lines += [
            '',
            f'INCOMPLETE: {len(report["not_read"])} source(s) could not be read. '
            'See not_read in the report.',
        ]
    return lines
