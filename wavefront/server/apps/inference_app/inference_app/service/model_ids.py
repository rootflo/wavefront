"""Names for the image models, shared by the real and mock models and the
embedding cache. No torch import: mock mode runs without it."""

from typing import Iterable, List, Optional, Sequence

# Stable identifiers for the model behind each response entry ('clip',
# 'dino'). They go into the embedding cache key, so a vector cached for one
# model is never returned for another.
MODEL_IDS = {'clip': 'clip-vit-base-patch32', 'dino': 'dinov3-vitl16'}

# What a request gets when it doesn't name its models: DINO, the model
# searches use. Callers that need CLIP (indexing) ask for it by name.
DEFAULT_MODELS = ('dino',)


class ModelNotLoadedError(Exception):
    """A request asked for an image model this process has not loaded (e.g.
    'clip' while models.load_clip is false)."""

    def __init__(self, names: Sequence[str]):
        self.names = list(names)
        super().__init__(f'Model not loaded: {", ".join(self.names)}')


def model_id(name: str) -> str:
    """Cache-key part naming one model, e.g. 'dinov3-vitl16'."""
    return MODEL_IDS[name]


def resolve_models(
    requested: Optional[Iterable[str]], loaded: Sequence[str]
) -> List[str]:
    """The models a request asked for, in the loaded order (so responses keep
    'clip' before 'dino' whatever order the request used), duplicates
    dropped. None means DEFAULT_MODELS (DINO). Raises ModelNotLoadedError for
    a requested model that is not loaded."""
    wanted = list(dict.fromkeys(DEFAULT_MODELS if requested is None else requested))
    missing = [name for name in wanted if name not in loaded]
    if missing:
        raise ModelNotLoadedError(missing)
    return [name for name in loaded if name in wanted]
