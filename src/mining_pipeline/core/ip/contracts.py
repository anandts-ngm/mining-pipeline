"""Shared settings and results for DC/IP inversion."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DOI_DISPLAY_THRESHOLD = 0.4


def _validate(settings, dimension):
    for name in (
        "cell_fraction",
        "depth_fraction",
        "min_depth_m",
        "padding_m",
        "dc_relative_error",
        "dc_noise_floor_fraction",
        "ip_relative_error",
        "ip_noise_floor_mv_v",
        "huber_threshold",
        "maximum_nrms",
        "regularization_alpha_s",
        "conductivity_min",
        "conductivity_max",
        "uncertainty_scale",
    ):
        value = getattr(settings, name)
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"{name} must be finite and positive")
    if settings.data_loss not in ("l2", "huber"):
        raise ValueError("data_loss must be l2 or huber")
    if settings.linear_solver not in ("auto", "scipy", "pardiso"):
        raise ValueError("linear_solver must be auto, scipy or pardiso")
    if not 0 < settings.eta_upper <= 1:
        raise ValueError("eta_upper must be between zero and one")
    if settings.conductivity_min >= settings.conductivity_max:
        raise ValueError("conductivity_min must be below conductivity_max")
    if not math.isfinite(settings.doi_reference_factor) or settings.doi_reference_factor <= 1:
        raise ValueError("doi_reference_factor must exceed one")
    if not 0 < settings.doi_threshold < 1:
        raise ValueError("doi_threshold must be between zero and one")
    if settings.max_iterations < 1 or settings.max_cg_iterations < 1:
        raise ValueError("iteration limits must be positive")
    if (
        not math.isfinite(settings.decay_warning_error_factor)
        or settings.decay_warning_error_factor < 1
    ):
        raise ValueError("decay_warning_error_factor must be at least one")
    if (
        not math.isfinite(settings.minimum_primary_voltage_mv)
        or settings.minimum_primary_voltage_mv < 0
    ):
        raise ValueError("minimum_primary_voltage_mv must be nonnegative")
    if len(settings.sparse_norms) != dimension + 1 or any(
        not 0 <= p <= 2 for p in settings.sparse_norms
    ):
        raise ValueError("sparse_norms must contain one 0..2 norm per model and spatial derivative")
    if len(settings.regularization_lengths) != dimension or any(
        not math.isfinite(x) or x <= 0 for x in settings.regularization_lengths
    ):
        raise ValueError("regularization_lengths must contain one positive scale per dimension")


@dataclass(frozen=True)
class InversionSettings:
    uncertainty_scale: float = 1.0
    sensitivity_ensemble: bool = False
    #: Core cell size as a fraction of the electrode spacing.
    cell_fraction: float = 0.25
    #: Modelled depth below the lowest electrode as a fraction of the largest separation.
    depth_fraction: float = 0.7
    min_depth_m: float = 150.0
    padding_m: float = 1500.0
    dc_relative_error: float = 0.05
    dc_noise_floor_fraction: float = 0.02
    #: The receiver reports a repeatability figure per reading (``q``), so the error model
    #: is per datum rather than one number for the line. A flat 10% + 1 mV/V on a 4-12 mV/V
    #: line is twenty times the instrument's own q and reaches target misfit on the first
    #: Gauss-Newton step, which returns the most heavily damped model that fits.
    ip_relative_error: float = 0.03
    ip_noise_floor_mv_v: float = 0.2
    max_iterations: int = 40
    max_cg_iterations: int = 30
    doi: bool = True
    sparse_ip: bool = False
    sparse_norms: tuple[float, ...] = (0.0, 1.0, 1.0)
    data_loss: str = "l2"
    linear_solver: str = "auto"
    huber_threshold: float = 1.5
    decay_warning_error_factor: float = 3.0
    maximum_nrms: float = 1.2
    minimum_primary_voltage_mv: float = 0.0
    eta_upper: float = 0.5
    conductivity_min: float = 1e-5
    conductivity_max: float = 10.0
    regularization_alpha_s: float = 1e-2
    regularization_lengths: tuple[float, ...] = (1.0, 1.0)
    doi_reference_factor: float = 3.0
    doi_threshold: float = DOI_DISPLAY_THRESHOLD
    #: A cell is "chargeable" above this many mV/V, or above the model's P90 if that is higher.
    chargeable_min_mv_v: float = 8.0

    def __post_init__(self):
        _validate(self, 2)


@dataclass(frozen=True)
class LineInversion:
    """One inverted line: readings with fit, model cells, zones and what the run recorded."""

    line_id: str
    array: str
    readings: Any
    cells: Any
    zones: Any
    metadata: dict[str, Any]
    notes: tuple[str, ...] = field(default_factory=tuple)
    qc_readings: Any = None


@dataclass(frozen=True)
class IpInversionSupport:
    lines: tuple[LineInversion, ...]
    geopackage: Path | None = None
    outputs: tuple[Path, ...] = ()

    @property
    def is_empty(self) -> bool:
        return not self.lines


@dataclass(frozen=True)
class Settings3D:
    uncertainty_scale: float = 1.0
    sensitivity_ensemble: bool = False
    #: Core cell as a fraction of the electrode spacing; 0.5 puts two cells between electrodes.
    cell_fraction: float = 0.5
    #: Modelled depth below the lowest electrode as a fraction of the largest separation.
    depth_fraction: float = 0.7
    min_depth_m: float = 300.0
    padding_m: float = 1500.0
    dc_relative_error: float = 0.05
    dc_noise_floor_fraction: float = 0.02
    ip_relative_error: float = 0.03
    ip_noise_floor_mv_v: float = 0.2
    max_iterations: int = 40
    max_cg_iterations: int = 20
    data_loss: str = "l2"
    linear_solver: str = "auto"
    sensitivity_mode: str = "dense"
    sensitivity_batch_rows: int = 64
    sensitivity_directory: str | Path | None = None
    huber_threshold: float = 1.5
    decay_warning_error_factor: float = 3.0
    maximum_nrms: float = 1.2
    minimum_primary_voltage_mv: float = 0.0
    eta_upper: float = 0.5
    conductivity_min: float = 1e-5
    conductivity_max: float = 10.0
    regularization_alpha_s: float = 1e-2
    regularization_lengths: tuple[float, ...] = (1.0, 1.0, 1.0)
    #: Depth of investigation from two reference models a factor apart; costs two more DC runs.
    doi: bool = True
    doi_reference_factor: float = 3.0
    doi_threshold: float = 0.4
    #: Sparse-norm (IRLS) chargeability after the smooth model; compact bodies, same data.
    sparse_ip: bool = False
    sparse_norms: tuple[float, float, float, float] = (0.0, 1.0, 1.0, 1.0)
    chargeable_min_mv_v: float = 8.0
    body_levels: tuple[float, ...] = (90.0, 97.0)
    #: Cells whose IP sensitivity falls below this percentile are blanked before a body is
    #: contoured - the same cutoff the magnetic bodies use.
    body_min_sensitivity_percentile: float = 25.0
    slice_depths_m: tuple[float, ...] = (25.0, 50.0, 100.0, 150.0, 200.0, 250.0)

    def __post_init__(self):
        _validate(self, 3)
        if self.sensitivity_mode not in ("dense", "bounded"):
            raise ValueError("sensitivity_mode must be dense or bounded")
        if type(self.sensitivity_batch_rows) is not int or self.sensitivity_batch_rows < 1:
            raise ValueError("sensitivity_batch_rows must be a positive integer")
        if self.sensitivity_directory is not None:
            directory = Path(self.sensitivity_directory).resolve()
            if not directory.is_dir():
                raise ValueError("sensitivity_directory must be an existing directory")
            object.__setattr__(self, "sensitivity_directory", str(directory))


@dataclass(frozen=True)
class Ip3DResult:
    scope_dir: Path
    model: Path
    metadata: Path
    geopackage: Path
    data: Path
    bodies: tuple[Path, ...]
    slices: tuple[Path, ...]
    lines: tuple[str, ...]
    readings: int
    cells: int
    active_cells: int
    dc_normalised_rms: float
    ip_normalised_rms: float
    chargeable_threshold_mv_v: float
    notes: tuple[str, ...] = field(default_factory=tuple)
    qc: Path | None = None
    manifest: Path | None = None

    @property
    def outputs(self) -> tuple[Path, ...]:
        return (
            self.model,
            self.metadata,
            self.geopackage,
            self.data,
            *self.bodies,
            *self.slices,
            *((self.qc,) if self.qc is not None else ()),
            *((self.manifest,) if self.manifest is not None else ()),
        )
