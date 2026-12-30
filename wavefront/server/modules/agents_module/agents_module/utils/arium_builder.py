"""Builds a workflow whose routers use stored LLM configs."""

from typing import Any, Callable, Optional, Type

from flo_ai import AriumBuilder
from flo_ai.llm import BaseLLM
from flo_ai.models.agent import LLMConfigModel


def arium_builder(
    create_rootflo_llm: Callable[[LLMConfigModel], BaseLLM],
) -> Type[AriumBuilder]:
    """An AriumBuilder that gets ``provider: rootflo`` models from the given function.

    flo_ai's own would fetch them over HTTP, from the ``base_url`` in the workflow's
    YAML, and send the user's token there.

    This overrides a private method of the pinned flo_ai version. It is also called
    for sub-workflows, because flo_ai builds those with the same class.
    """

    class StoredConfigAriumBuilder(AriumBuilder):
        @staticmethod
        def _create_llm_from_config(
            model_config: LLMConfigModel,
            base_llm: Optional[BaseLLM] = None,
            **kwargs: Any,
        ) -> BaseLLM:
            if model_config.provider == 'rootflo':
                return create_rootflo_llm(model_config)
            return AriumBuilder._create_llm_from_config(
                model_config, base_llm, **kwargs
            )

    return StoredConfigAriumBuilder
