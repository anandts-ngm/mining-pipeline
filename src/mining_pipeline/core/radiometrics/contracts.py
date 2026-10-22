"""Settings a radiometric campaign declares in its operation invocation."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class RadiometricSettings(BaseModel):
    """Acceptance limits for ingesting a campaign and recovering its onboard analysis."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: Fewest valid onboard records a calibration segment needs before its operator is judged.
    operator_min_records: int = Field(default=500, ge=10)
    #: The recovered operator reproduces the onboard K, U and Th when its held-out R² reaches
    #: this and its median residual stays within this fraction of the reported one sigma.
    operator_min_r2: float = Field(default=0.98, gt=0, le=1)
    operator_max_residual_sigma: float = Field(default=0.1, gt=0)
