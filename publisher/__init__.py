"""Inference publisher for mixed label-schema versions.

Public entry points::

    from publisher import Publisher, PredictRequest, default_registry
    from publisher.labels import MIGRATION_V1_V2, V1_LABELS, V2_LABELS
"""

from .labels import (
    GROUP_CALIBER,
    LEGACY_CONTRACT,
    MIGRATION_V1_V2,
    NATIVE_CONTRACT,
    SCHEMA_V1,
    SCHEMA_V2,
    V1_LABELS,
    V1_SCHEMA,
    V2_LABELS,
    V2_SCHEMA,
    MigrationMap,
    LabelSchema,
)
from .models import LocalKeywordModel, ModelOutput, softmax
from .registry import Registry, VersionBundle, default_registry
from .routing import (
    CAP_GROUP_SIDECAR,
    CAP_LEGACY_ORDER,
    CAP_V2_NATIVE,
    RoutingConfig,
    ConfigStore,
    PredictRequest,
    RouteDecision,
    TenantPinRouter,
    CapabilityRouter,
    STRATEGY_CAPABILITY,
    STRATEGY_PIN,
)
from .metrics import MetricsStore, reconcile
from .publisher import Publisher, PredictResponse

__version__ = "1.0.0"

__all__ = [
    "Publisher",
    "PredictRequest",
    "PredictResponse",
    "RoutingConfig",
    "ConfigStore",
    "RouteDecision",
    "TenantPinRouter",
    "CapabilityRouter",
    "STRATEGY_PIN",
    "STRATEGY_CAPABILITY",
    "CAP_LEGACY_ORDER",
    "CAP_V2_NATIVE",
    "CAP_GROUP_SIDECAR",
    "Registry",
    "VersionBundle",
    "default_registry",
    "LocalKeywordModel",
    "ModelOutput",
    "softmax",
    "LabelSchema",
    "MigrationMap",
    "V1_SCHEMA",
    "V2_SCHEMA",
    "V1_LABELS",
    "V2_LABELS",
    "SCHEMA_V1",
    "SCHEMA_V2",
    "LEGACY_CONTRACT",
    "NATIVE_CONTRACT",
    "MIGRATION_V1_V2",
    "GROUP_CALIBER",
    "MetricsStore",
    "reconcile",
    "__version__",
]
