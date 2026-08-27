"""Data contracts shared by magnetic acquisition, correction and inversion."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any


class MagneticCampaignError(RuntimeError):
    """A resolved magnetic campaign cannot be processed defensibly."""


class CampaignStage(StrEnum):
    RAW = "RAW"
    GEOMETRY_VALID = "GEOMETRY_VALID"
    QA_VALID = "QA_VALID"
    COMPENSATED = "COMPENSATED"
    BASE_CORRECTED = "BASE_CORRECTED"
    LEVELLED = "LEVELLED"
    INTERPRETATION_READY = "INTERPRETATION_READY"
    INVERSION_READY = "INVERSION_READY"
    INTEGRATED = "INTEGRATED"


class CampaignStatus(StrEnum):
    PRODUCTION = "PRODUCTION"
    PROVISIONAL_NON_SCORING = "PROVISIONAL_NON_SCORING"
    DATA_GAP = "DATA_GAP"


@dataclass(frozen=True)
class CampaignSettings:
    target_epsg: int
    grid_spacing_m: float = 10.0
    output_rates_hz: tuple[int, ...] = (10, 100, 1000)
    production_speed_min_knots: float = 3.0
    production_speed_max_knots: float = 9.0
    line_heading_tolerance_deg: float = 25.0
    line_min_duration_s: float = 240.0
    line_min_length_m: float = 900.0
    line_buffer_m: float = 35.0
    base_gap_floor_s: float = 10.0
    base_gap_ceiling_s: float = 60.0
    navigation_tolerance_s: float = 1.0
    crossover_uncertainty_factor: float = 3.0
    upward_continuations_m: tuple[float, ...] = (25.0, 50.0, 100.0)
    inversion_mode: str = "auto"
    target_depth_m: float = 250.0
    max_inversion_observations: int = 12_000
    inversion_slice_depths_m: tuple[float, ...] = (25.0, 50.0, 100.0, 150.0, 200.0, 250.0)


@dataclass(frozen=True)
class CampaignInputs:
    root: Path
    survey: tuple[Path, ...]
    base: tuple[Path, ...] = ()
    vendor_compensation: tuple[Path, ...] = ()
    navigation: tuple[Path, ...] = ()
    ignored: tuple[Path, ...] = ()

    @property
    def consumed(self) -> tuple[Path, ...]:
        return self.survey + self.base + self.vendor_compensation + self.navigation


@dataclass(frozen=True)
class ExportSet:
    source: Path
    source_sha256: str
    converter_sha256: str
    cache_dir: Path
    csv_10hz: Path
    parquet_100hz: Path
    parquet_1000hz: Path
    metadata: Path


@dataclass
class ProcessingState:
    stage: CampaignStage = CampaignStage.RAW
    status: CampaignStatus = CampaignStatus.PROVISIONAL_NON_SCORING
    checks: dict[str, bool] = field(default_factory=dict)
    metrics: dict[str, float | int | str | bool | None] = field(default_factory=dict)
    gaps: list[str] = field(default_factory=list)

    def advance(self, stage: CampaignStage, *, check: str | None = None) -> None:
        if list(CampaignStage).index(stage) < list(CampaignStage).index(self.stage):
            raise MagneticCampaignError(
                f"cannot move campaign backward from {self.stage} to {stage}"
            )
        self.stage = stage
        if check:
            self.checks[check] = True


@dataclass(frozen=True)
class CampaignResult:
    output_dir: Path
    status: CampaignStatus
    stage: CampaignStage
    source_files: tuple[Path, ...]
    outputs: tuple[Path, ...]
    geopackage: Path
    rasters: tuple[Path, ...]
    qgis_project: Path
    manifest: Path
    cache_artifacts: tuple[ExportSet, ...]
    production_line_count: int
    observation_count_10hz: int
    target_coverage: dict[str, bool]
    inversion_outputs: tuple[Path, ...] = ()
    metrics: dict[str, Any] = field(default_factory=dict)
    gaps: tuple[str, ...] = ()

    @property
    def scoring_allowed(self) -> bool:
        return self.status is CampaignStatus.PRODUCTION and self.stage in {
            CampaignStage.INTERPRETATION_READY,
            CampaignStage.INVERSION_READY,
            CampaignStage.INTEGRATED,
        }
