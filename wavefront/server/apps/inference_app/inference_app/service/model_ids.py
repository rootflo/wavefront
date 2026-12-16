"""Names for the image models, shared by the real and mock models and the
embedding cache. No torch import: mock mode runs without it."""

from typing import List

# Stable identifiers for the model behind each response entry ('clip',
# 'dino'). They go into the embedding cache key, so a model change never
# returns a vector computed by another model.
MODEL_IDS = {'clip': 'clip-vit-base-patch32', 'dino': 'dinov3-vitl16'}


def model_key(model_names: List[str]) -> str:
    """Cache-key part naming the models in a response, e.g. 'dinov3-vitl16'."""
    return '+'.join(MODEL_IDS[name] for name in model_names)
