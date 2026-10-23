"""Settings a radiometric campaign declares in its operation invocation."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Window = tuple[float, float]


class RadiometricSettings(BaseModel):
    """Acceptance limits and processing choices for one gamma-ray spectrometry campaign."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: Fewest valid onboard records a calibration segment needs before its operator is judged.
    operator_min_records: int = Field(default=500, ge=10)
    #: The recovered operator reproduces the onboard K, U and Th when its held-out R² reaches
    #: this and its median residual stays within this fraction of the reported one sigma.
    operator_min_r2: float = Field(default=0.98, gt=0, le=1)
    operator_max_residual_sigma: float = Field(default=0.1, gt=0)

    #: Values are normalised to this laser clearance, the planned flying height.
    reference_clearance_m: float = Field(default=30.0, gt=0)
    #: Clearances (laser, metres) inside which values are normalised and accepted. The measured
    #: response bends outside 15-45 m on the 2026 Artsat survey (Phase 1 review).
    normalisation_window_m: Window = (15.0, 45.0)
    #: Records within this fraction of the reference clearance are flagged nominal (IAEA 1991).
    nominal_fraction: float = Field(default=0.2, gt=0)
    #: Horizontal speed from positions; the GNSS speed field does not read in metres per second.
    speed_window_m_s: Window = (2.0, 6.0)
    max_horizontal_accuracy_m: float = Field(default=5.0, gt=0)
    min_live_fraction: float = Field(default=0.99, gt=0, le=1)
    min_total_counts: float = Field(default=500.0, ge=0)
    #: The stabilisation quality indicator is flagged outside this percentile band of the
    #: survey's airborne records; it has no published definition, so it does not reject.
    quality_percentiles: Window = (0.5, 99.5)
    #: Largest offset of the K-40 and Tl-208 centroids of a recording's stabilised spectra.
    peak_tolerance_kev: float = Field(default=10.0, gt=0)
    #: Longest gap between GNSS fixes or air readings that interpolation may bridge.
    position_gap_s: float = Field(default=2.0, gt=0)
    #: Added to each record's time before positioning, once a lag test on lines flown in opposite
    #: directions has measured it. Until then records are placed with no lag and the ledger
    #: records the timing as not yet determined.
    lag_ms: float | None = None
    #: Ground cells for the repeated-pass height fit, and what a cell needs to count. A pass is
    #: one continuous traverse of the cell; one pass over relief is not a repeat of its ground.
    height_cell_m: float = Field(default=40.0, gt=0)
    height_cell_min_records: int = Field(default=4, ge=2)
    height_cell_min_passes: int = Field(default=2, ge=2)
    height_cell_min_spread_m: float = Field(default=10.0, gt=0)
    #: The smallest height-coefficient uncertainty carried into values, per metre.
    height_mu_floor_per_m: float = Field(default=0.0025, ge=0)
    #: Along-track length over which the laser clearance is averaged: the detector sees ground
    #: over about this distance at survey height, the laser only the point below. On the 2026
    #: Artsat survey 100 m explained the most within-cell variance of the lengths tried (40-180 m).
    clearance_footprint_m: float = Field(default=100.0, gt=0)
    #: Height coefficients per metre at STP (0 degC, 1013.25 hPa), as vendor height libraries quote
    #: them ("k40", "th232", "tc"). They are scaled to the survey's reference air density and used
    #: instead of the fitted ones; the fits are still made and reported beside them.
    declared_height_mu_stp_per_m: dict[Literal["k40", "th232", "tc"], float] | None = None
    #: Laser clearance uncertainty, including unmeasured tilt and lever arm.
    laser_sigma_m: float = Field(default=0.5, ge=0)
    #: Climbs: readings within this radius of a take-off or landing spot, fitted in this window.
    climb_radius_m: float = Field(default=6.0, gt=0)
    climb_window_m: Window = (8.0, 45.0)
    bootstrap_samples: int = Field(default=200, ge=0)
    seed: int = 0
    #: Activity per unit concentration: IAEA-TECDOC-1363 (313/12.35/4.06) or mDOS (316/12.4/4.07).
    unit_factors: Literal["iaea_tecdoc_1363", "mdos"] = "iaea_tecdoc_1363"

    @model_validator(mode="after")
    def _ordered_windows(self):
        for name in (
            "normalisation_window_m",
            "speed_window_m_s",
            "quality_percentiles",
            "climb_window_m",
        ):
            low, high = getattr(self, name)
            if not low < high:
                raise ValueError(f"{name} must run from a lower to a higher value")
        return self
