"""Production UAV magnetic processing."""

from mining_pipeline.core.magnetics.contracts import (
    CampaignResult,
    CampaignSettings,
    CampaignStage,
    CampaignStatus,
    MagneticCampaignError,
)
from mining_pipeline.core.magnetics.workflow import (
    apply_readiness_coverage,
    attach_configured_phase11_campaign,
    process_campaign,
)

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
