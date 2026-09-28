"""Production UAV magnetic processing."""

from importlib import import_module

from mining_pipeline.core.magnetics.contracts import (
    CampaignResult,
    CampaignSettings,
    CampaignStage,
    CampaignStatus,
    MagneticCampaignError,
)

_LAZY_EXPORTS = {
    "apply_readiness_coverage": "mining_pipeline.engine.workflows.magnetics",
    "attach_configured_phase11_campaign": "mining_pipeline.engine.workflows.magnetics",
    "process_campaign": "mining_pipeline.engine.workflows.magnetics",
}


def __getattr__(name):
    if name not in _LAZY_EXPORTS:
        raise AttributeError(name)
    value = getattr(import_module(_LAZY_EXPORTS[name]), name)
    globals()[name] = value
    return value


__all__ = [
    "CampaignResult",
    "CampaignSettings",
    "CampaignStage",
    "CampaignStatus",
    "MagneticCampaignError",
    "apply_readiness_coverage",
    "attach_configured_phase11_campaign",
    "process_campaign",
]
