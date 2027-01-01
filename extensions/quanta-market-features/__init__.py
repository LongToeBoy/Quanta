"""quanta-market-features: causal market features and training-sequence construction."""
from __future__ import annotations

from .nodes import features, manage, sequence
from .nodes.model import FEATURES_TYPE, SAMPLES_TYPE


def register(api) -> None:
    api.register_type(FEATURES_TYPE)
    api.register_type(SAMPLES_TYPE)
    api.register_nodes(*features.NODES, manage.FeatureStack, manage.FeatureSelect, manage.FeatureMetadata,
                       manage.FeatureValidation, manage.FeaturePreview, *sequence.NODES)
