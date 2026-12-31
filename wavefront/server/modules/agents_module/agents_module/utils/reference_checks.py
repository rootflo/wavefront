"""Check what an agent or workflow points at, before it is saved or run."""

from functools import partial
from typing import Any, Dict, Iterable, List

from authz_module.enforcement import check_references, checking
from authz_module.scope import current_scope
from db_repo_module.namespace_owners import find_owners

from agents_module.utils.entity_model import LLM_CONFIG, Entity, Reference
from agents_module.utils.entity_references import (
    Document,
    extract,
    model_references,
    tool_id_parameters,
)


async def check_yaml_references(
    session_factory: Any, owner: str, what: str, yaml_content: str, yaml_format: str
) -> None:
    """Everything that the YAML of an agent or workflow names. ``owner`` is the id
    of its namespace.

    Run it before building anything: a build fetches the models it finds. YAML
    that can't be read has no references here, and validation refuses it.
    """
    if not checking():
        return
    document = Document(Entity(yaml_format, '', ''), '', yaml_content, yaml_format)
    found = extract(document, tool_id_parameters()).references
    await check_references(
        owner, what, _known(found), partial(find_owners, session_factory)
    )


async def check_model_references(
    session_factory: Any, namespace: str, definition: Dict[str, Any]
) -> None:
    """The models of a workflow that is about to run, before any is loaded."""
    if not checking():
        return
    scope = current_scope()
    await check_references(
        (scope and scope.active) or namespace,
        'llm_inference_config',
        _known(model_references(definition)),
        partial(find_owners, session_factory),
    )


def _known(references: Iterable[Reference]) -> List[tuple[str, str, str]]:
    """Without ids that only appear in the text, and values the run fills in.

    No run fills in a model. flo_ai puts what is written into a URL, where
    ``<id>?x`` works too, so a model that is no id stays in, to be refused.
    """
    return [
        (reference.path, reference.kind, reference.key or 'not an id')
        for reference in references
        if reference.key is not None or reference.kind == LLM_CONFIG
        if reference.kind is not None
    ]
