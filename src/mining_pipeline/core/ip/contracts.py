"""Shared settings and results for DC/IP inversion."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, ClassVar

from mining_pipeline.core.sensitivity_doi import (
    DEFAULT_MODE,
    DOI_METHODS,
    ELECTRICAL_CUTOFF,
    ELECTRICAL_DOI_THRESHOLD,
    validate_sensitivity_doi,
)

#: The joint 3-D DC/IP model's body sets, each a folder under ``inversion/`` of its run. They
#: live here, not beside the inversion, so a reader of the bodies (the IP package, the target
#: table) does not import the inversion and take its code into its own run's code identity.
#: The chargeability bodies and the model itself are under ``IP3D_SCOPE``.
IP3D_SCOPE = "IP_3D"
#: The body set of the joint model's conductors, written beside its chargeability bodies in the
#: same folder: shells of conductivity (``conductivity_ms_m``, mS/m) at its upper percentiles,
#: which are resistivity at its lower ones. They have their own scope because they keep to the
#: resistivity's footprint and are judged against the DC depth of investigation and the DC fit,
#: where the chargeability bodies keep to the chargeability's.
IP3D_CONDUCTOR_SCOPE = "IP_3D_Conductors"
#: The body set of its resistors, beside the conductors and kept to the same ground, sensitivity,
#: depth of investigation and fit: shells of resistivity (``resistivity_ohm_m``, ohm m) at its
#: upper percentiles. Silicification and quartz veining often read resistive in epithermal and
#: intrusion-related gold systems, so the resistivity's highs are drawn as well as its lows.
IP3D_RESISTOR_SCOPE = "IP_3D_Resistors"
#: The body set of its chargeable ground split by the resistivity around it: shells of the
#: chargeability over its fit's chargeable threshold, one in the cells whose resistivity is
#: below the model's split (``CHARGEABLE_CONDUCTIVE``) and one in those at or above it
#: (``CHARGEABLE_RESISTIVE``), each contoured at 1, the threshold itself, from the model field of
#: its name. They name recovered properties: what rock gives them is the interpretation's to weigh.
IP3D_CLASS_SCOPE = "IP_3D_Classes"
CHARGEABLE_CONDUCTIVE = "chargeable_conductive"
CHARGEABLE_RESISTIVE = "chargeable_resistive"
CLASS_FIELDS = {
    CHARGEABLE_CONDUCTIVE: "chargeable_conductive_ratio",
    CHARGEABLE_RESISTIVE: "chargeable_resistive_ratio",
}
#: The unit the class shells' level is stated in: times the chargeable threshold of the fit
#: whose ground the cell lies in.
CLASS_UNIT = "x threshold"
#: The model field naming, cell by cell, the chargeability fit whose ground the cell lies in
#: (1 for the first), written where a model holds more than one (``chargeability_views``).
CHARGEABILITY_GROUP_FIELD = "chargeability_group"
#: The column of a line's readings that marks a chargeability its receiver stored at a limit of
#: its range, an overload the receiver's own flag can miss, which QC sets aside
#: (``quality.full_scale_chargeability``). Only the reader of a receiver whose range is known
#: writes it (``iris_binary.at_full_scale``); a GDP-32 dump states none, so its readings carry no
#: such column and none of them is set aside for it.
FULL_SCALE_FIELD = "chargeability_full_scale"


def chargeability_scope(group: int) -> str:
    """The body set of a joint 3-D model's ``group``-th chargeability fit: the first is
    ``IP3D_SCOPE``, as in a model of one fit, and each further one ``IP_3D_<group>``."""

    return IP3D_SCOPE if group == 1 else f"{IP3D_SCOPE}_{group}"


def chargeability_views(metadata: Mapping[str, Any]) -> list[dict[str, Any]]:
    """A joint 3-D model's record as one record per chargeability fit, each read as the record
    of a model of that fit alone.

    A model whose lines measured chargeability over more than one decay window fits each
    window's readings on their own, on its one conductivity, and records each fit under
    ``chargeability_groups`` (its scope, lines, decay window, readings, fit, depth of
    investigation, chargeable threshold, cells held at a bound, ground and decision state). Each
    view is the model's record with those in place of the first fit's and with only that fit's
    lines marked ``chargeability_inverted``, and names its fit (``chargeability_group``, the
    value of ``CHARGEABILITY_GROUP_FIELD`` in its ground) and scope (``chargeability_scope``). A
    model of one fit gives its own record, as the first fit."""

    groups = metadata.get("chargeability_groups") or ()
    if not groups:
        return [{**metadata, "chargeability_group": 1, "chargeability_scope": IP3D_SCOPE}]
    views = []
    for group in groups:
        own = {str(line) for line in group.get("lines") or ()}
        lines = [
            {**line, "chargeability_inverted": str(line.get("line_id")) in own}
            for line in metadata.get("lines") or ()
        ]
        record = {
            key: value
            for key, value in group.items()
            if key not in ("group", "scope", "lines", "chargeability", "readings")
        }
        views.append(
            {
                **metadata,
                **record,
                "lines": lines,
                "chargeability_group": int(group["group"]),
                "chargeability_scope": str(group["scope"]),
            }
        )
    return views


def recorded_chargeable_floor(metadata: Mapping[str, Any]) -> float | None:
    """The floor a section's or a chargeability fit's chargeable threshold was held to, as its
    run recorded it: a section's under ``chargeable_zones``, a fit's (a view of
    ``chargeability_views``) as ``chargeable_floor_mv_v``. A run from before the floors were
    given per definition recorded only its one ``chargeable_min_mv_v`` among its settings;
    ``None`` where neither is recorded."""

    for value in (
        (metadata.get("chargeable_zones") or {}).get("floor_mv_v"),
        metadata.get("chargeable_floor_mv_v"),
        (metadata.get("settings") or {}).get("chargeable_min_mv_v"),
    ):
        if value is not None and math.isfinite(float(value)):
            return float(value)
    return None


def _real(value) -> bool:
    """A finite number that is a measured or declared quantity. JSON's true and false are
    Python ints, and a floor of false would read as a floor of zero, so neither is one."""

    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _validate(settings, dimension):
    for name in ("sensitivity_ensemble", "repeat_uncertainty", "doi", "sparse_ip"):
        if not isinstance(getattr(settings, name), bool):
            raise ValueError(f"{name} must be true or false")
    for name in ("eta_upper", "doi_threshold", "doi_reference_factor", "doi_ip_reference_factor"):
        if not _real(getattr(settings, name)):
            raise ValueError(f"{name} must be a finite number")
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
        "regularization_length_cells",
        "conductivity_min",
        "conductivity_max",
        "uncertainty_scale",
    ):
        value = getattr(settings, name)
        if not _real(value) or value <= 0:
            raise ValueError(f"{name} must be finite and positive")
    if settings.data_loss not in ("l2", "huber"):
        raise ValueError("data_loss must be l2 or huber")
    if settings.linear_solver not in ("auto", "scipy", "pardiso"):
        raise ValueError("linear_solver must be auto, scipy or pardiso")
    if not 0 < settings.eta_upper <= 1:
        raise ValueError("eta_upper must be between zero and one")
    if settings.conductivity_min >= settings.conductivity_max:
        raise ValueError("conductivity_min must be below conductivity_max")
    for name in ("doi_reference_factor", "doi_ip_reference_factor"):
        factor = getattr(settings, name)
        if not math.isfinite(factor) or factor <= 1:
            raise ValueError(f"{name} must exceed one")
    if not 0 < settings.doi_threshold < 1:
        raise ValueError("doi_threshold must be between zero and one")
    if settings.doi_method not in DOI_METHODS:
        raise ValueError(f"doi_method must be one of {', '.join(DOI_METHODS)}")
    validate_sensitivity_doi(settings.doi_sensitivity_mode, settings.doi_sensitivity_cutoff)
    for name in ("max_iterations", "max_cg_iterations"):
        if type(getattr(settings, name)) is not int or getattr(settings, name) < 1:
            raise ValueError(f"{name} must be a whole number of at least 1")
    for name in ("ensemble_workers", "line_workers"):
        workers = getattr(settings, name)
        if isinstance(workers, bool) or not isinstance(workers, int) or workers < 1:
            raise ValueError(f"{name} must be a positive integer")
    if not _real(settings.decay_warning_error_factor) or settings.decay_warning_error_factor < 1:
        raise ValueError("decay_warning_error_factor must be at least one")
    if not _real(settings.minimum_primary_voltage_mv) or settings.minimum_primary_voltage_mv < 0:
        raise ValueError("minimum_primary_voltage_mv must be nonnegative")
    floors = settings.chargeable_min_by_definition_mv_v
    if not isinstance(floors, Mapping) or not all(isinstance(key, str) for key in floors):
        raise ValueError("chargeable_min_by_definition_mv_v maps definition labels to floors")
    if not all(
        _real(value) and value >= 0 for value in (settings.chargeable_min_mv_v, *floors.values())
    ):
        raise ValueError("chargeable floors must be finite and nonnegative")
    if len(settings.sparse_norms) != dimension + 1 or any(
        not _real(p) or not 0 <= p <= 2 for p in settings.sparse_norms
    ):
        raise ValueError("sparse_norms must contain one 0..2 norm per model and spatial derivative")
    if len(settings.regularization_lengths) != dimension or any(
        not _real(x) or x <= 0 for x in settings.regularization_lengths
    ):
        raise ValueError("regularization_lengths must contain one positive scale per dimension")
    if not isinstance(settings.posterior_sd, bool):
        raise ValueError("posterior_sd must be true or false")
    for name, least in (
        ("posterior_max_rank", 1),
        ("posterior_period_cells", 2),
        ("posterior_check_cells", 0),
    ):
        value = getattr(settings, name)
        if type(value) is not int or value < least:
            raise ValueError(f"{name} must be a whole number of at least {least}")
    if (
        not _real(settings.weakly_chargeable_fraction)
        or not 0 < settings.weakly_chargeable_fraction < 1
    ):
        raise ValueError("weakly_chargeable_fraction must be between zero and one")
    split = settings.resistivity_split_ohm_m
    if split is not None and (not _real(split) or split <= 0):
        raise ValueError("resistivity_split_ohm_m must be finite and positive when declared")
    depths = settings.strip_depths_m
    if (
        not depths
        or any(not _real(depth) or depth <= 0 for depth in depths)
        or len(set(depths)) != len(depths)
    ):
        raise ValueError("strip_depths_m must hold distinct finite positive depths")


@dataclass(frozen=True)
class ChargeabilityDefinition:
    """What a receiver's chargeability measures: the decay interval it covers and its unit.

    The same ground gives different chargeabilities over different intervals after the current
    is switched off, so two chargeabilities compare only under one definition. Every line's
    readings carry theirs (``label``), and lines are inverted together only when the labels
    match. ``unit`` is the unit the receiver stored: ``mV/V`` is a mean over the interval, and
    ``ms`` an integral over it, which ``in_mv_v`` turns into the mean by dividing by its length.

    A receiver whose files store each reading's decay windows (``window_values``) without their
    times, as a GDP-32 dump does, may have them declared: ``decay_windows_ms``, each window's
    start and end after turn-off in the order stored, and ``decay_window_mv_v``, the mV/V one
    stored unit is. They let the decay be re-expressed over another definition's interval
    (``receiver_comparison``); they change nothing the line's own chargeability is.
    """

    receiver: str
    window_ms: tuple[float, float]
    unit: str
    basis: str = ""
    decay_windows_ms: tuple[tuple[float, float], ...] = ()
    decay_window_mv_v: float | None = None

    def __post_init__(self):
        start, end = (float(value) for value in self.window_ms)
        if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end):
            raise ValueError("a chargeability window runs from a start to a later end, in ms")
        if self.unit not in ("mV/V", "ms"):
            raise ValueError("a receiver's chargeability unit is mV/V or ms")
        if not str(self.receiver).strip():
            raise ValueError("a chargeability definition names its receiver")
        object.__setattr__(self, "window_ms", (start, end))
        windows = tuple((float(a), float(b)) for a, b in self.decay_windows_ms)
        if any(not (math.isfinite(a) and math.isfinite(b) and 0 <= a < b) for a, b in windows):
            raise ValueError("each decay window runs from a start to a later end, in ms")
        timed = sorted(windows)
        if any(later[0] < earlier[1] for earlier, later in zip(timed, timed[1:], strict=False)):
            raise ValueError("decay windows overlap; a receiver records each moment in one window")
        if bool(windows) != (self.decay_window_mv_v is not None):
            raise ValueError("decay windows are declared with the mV/V of their stored unit")
        if self.decay_window_mv_v is not None and not (
            math.isfinite(self.decay_window_mv_v) and self.decay_window_mv_v > 0
        ):
            raise ValueError("decay_window_mv_v is a positive number of mV/V")
        object.__setattr__(self, "decay_windows_ms", windows)

    @property
    def label(self) -> str:
        start, end = self.window_ms
        return f"{self.receiver} chargeability over {start:g}-{end:g} ms after turn-off"

    def in_mv_v(self, values):
        start, end = self.window_ms
        return values if self.unit == "mV/V" else values / ((end - start) / 1000.0)

    def record(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "receiver": self.receiver,
            "window_ms": list(self.window_ms),
            "stored_unit": self.unit,
            "basis": self.basis,
            **self._decay_windows(),
        }

    def _decay_windows(self) -> dict[str, Any]:
        if not self.decay_windows_ms:
            return {}
        return {
            "decay_windows_ms": [list(window) for window in self.decay_windows_ms],
            "decay_window_mv_v": self.decay_window_mv_v,
        }

    def declaration(self) -> dict[str, Any]:
        """The definition as a specification declares it (``declared_lines``), which
        ``ChargeabilityDefinition(**declaration)`` reads back."""

        return {
            "receiver": self.receiver,
            "window_ms": list(self.window_ms),
            "unit": self.unit,
            "basis": self.basis,
            **self._decay_windows(),
        }


@dataclass(frozen=True)
class RemoteElectrode:
    """Where a line's remote electrode stood, and how that is known.

    A pole-dipole or pole-pole line keeps one current electrode (B) or one potential electrode
    (N) off the line, far enough to be taken as lying at infinity. It still stands at a finite
    place, and at the line's longest separations its distance to the receivers is no longer
    large beside theirs to the current electrode. A line declares ``easting`` and ``northing``
    in the CRS of its station table (the area's ``ip_survey.source_crs``); the line support
    transforms them with the stations, and its line records hold them in the project's CRS.
    ``elevation_m`` is in metres, and ``basis`` says where the position comes from, since no
    receiver file states it.
    """

    easting: float
    northing: float
    elevation_m: float
    basis: str

    def __post_init__(self):
        values = tuple(float(v) for v in (self.easting, self.northing, self.elevation_m))
        if not all(math.isfinite(value) for value in values):
            raise ValueError("a remote electrode has a finite easting, northing and elevation")
        if not isinstance(self.basis, str) or not self.basis.strip():
            raise ValueError("a remote electrode states the basis of its position")
        for name, value in zip(("easting", "northing", "elevation_m"), values, strict=True):
            object.__setattr__(self, name, value)

    def record(self) -> dict[str, Any]:
        return {
            "easting": self.easting,
            "northing": self.northing,
            "elevation_m": self.elevation_m,
            "basis": self.basis,
        }


@dataclass(frozen=True)
class RemoteElectrodes:
    """The remote electrodes whose positions a line declares: its current electrode ``b``, its
    potential electrode ``n``, or both. One that is not declared is taken to lie at infinity."""

    b: RemoteElectrode | None = None
    n: RemoteElectrode | None = None

    def __post_init__(self):
        for end in ("b", "n"):
            value = getattr(self, end)
            # A declaration arrives as a JSON object from a line record.
            if isinstance(value, Mapping):
                object.__setattr__(self, end, RemoteElectrode(**value))
        if self.b is None and self.n is None:
            raise ValueError("a remote electrode declaration places electrode b, n or both")

    def record(self) -> dict[str, Any]:
        return {
            end: electrode.record()
            for end, electrode in (("b", self.b), ("n", self.n))
            if electrode is not None
        }


@dataclass(frozen=True)
class ExcludedInjection:
    """Current injections of one line whose readings are set aside by declaration.

    An injection is named by the chainage of its current electrode A on the line. Every reading
    taken with it loses both its resistance and its chargeability; the readings stay in the QC
    table with `qc_reason` ``declared_exclusion`` and this reason, which states the evidence.
    With ``potential_electrodes_m`` only the readings of those injections whose potential
    electrode M stands at one of those chainages are set aside, and the others are kept.
    """

    line: str
    current_electrodes_m: tuple[float, ...]
    reason: str
    potential_electrodes_m: tuple[float, ...] | None = None

    def __post_init__(self):
        if not isinstance(self.line, str) or not self.line.strip():
            raise ValueError("an excluded injection names its line")
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ValueError(f"{self.line}: an excluded injection states its reason")
        positions = tuple(float(value) for value in self.current_electrodes_m)
        if not positions or not all(math.isfinite(value) for value in positions):
            raise ValueError(f"{self.line}: excluded injections need finite A chainages")
        object.__setattr__(self, "current_electrodes_m", positions)
        if self.potential_electrodes_m is not None:
            receivers = tuple(float(value) for value in self.potential_electrodes_m)
            if not receivers or not all(math.isfinite(value) for value in receivers):
                raise ValueError(
                    f"{self.line}: excluded readings name finite M chainages, or none at all "
                    "to set aside the whole injection"
                )
            object.__setattr__(self, "potential_electrodes_m", receivers)

    def record(self) -> dict[str, Any]:
        # A declaration of whole injections is recorded without the potential electrodes, as
        # it was before they could be named, so the settings that runs recorded and the fits
        # checkpointed under them (``checkpoints.fingerprint``) stay as they were.
        record: dict[str, Any] = {
            "line": self.line,
            "current_electrodes_m": self.current_electrodes_m,
            "reason": self.reason,
        }
        if self.potential_electrodes_m is not None:
            record["potential_electrodes_m"] = self.potential_electrodes_m
        return record


@dataclass(frozen=True)
class InversionSettings:
    #: Spatial dimensions the regularization lengths and sparse norms describe.
    dimension: ClassVar[int] = 2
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
    #: Judgement: 0.2 mV/V has no published source. It is about the 90th percentile of the
    #: chargeability differences between Khargant's repeat acquisitions at Nergui Undur (0.19
    #: mV/V on HRG-1 and 0.26 on HRG-2, where the median difference is 0.05 mV/V), so it
    #: stands for a poor reading. It is the floor of a line whose own repeats cannot give one,
    #: and the most a line's own floor may be (``quality.chargeability_floors``).
    ip_noise_floor_mv_v: float = 0.2
    #: Let a line's own repeats speak for its readings (``quality.judge_repeats``). At
    #: Nudengiin Khar most positions of a GDP-32 line hold two to ten readings and most of an
    #: IRIS line three. They usually agree to a fraction of a per cent, but at some
    #: positions differ by more than the error model allows, and fitting those readings to the
    #: error model alone forces the model to explain their disagreement. Among three or more
    #: readings of a quadripole, one taken with a reversed connection or far from the median
    #: of the others is set aside, and each reading left is at least as uncertain as their
    #: robust spread. A line with enough repeat pairs of chargeability takes its noise floor
    #: from them where that is below the standard's. The relative error and the floor stay
    #: the least uncertainty, since repeats agreeing closely say nothing of the errors they
    #: share (electrode positions, the ground between the lines).
    repeat_uncertainty: bool = False
    max_iterations: int = 40
    max_cg_iterations: int = 30
    #: Depth of investigation from two reference models a factor apart; costs two more DC runs.
    doi: bool = True
    #: Sparse-norm (IRLS) chargeability after the smooth model; compact bodies, same data.
    sparse_ip: bool = False
    sparse_norms: tuple[float, ...] = (0.0, 1.0, 1.0)
    data_loss: str = "l2"
    linear_solver: str = "auto"
    huber_threshold: float = 1.5
    decay_warning_error_factor: float = 3.0
    maximum_nrms: float = 1.2
    minimum_primary_voltage_mv: float = 0.0
    #: Injections whose readings QC sets aside by declaration (`ExcludedInjection`), such as a
    #: session whose typed-in current was wrong. A declaration that matches no reading of its
    #: line when that line is assessed is an error, never a silent no-op.
    excluded_injections: tuple[ExcludedInjection, ...] = ()
    eta_upper: float = 0.5
    conductivity_min: float = 1e-5
    conductivity_max: float = 10.0
    #: The weight of the smallness term, the model's closeness to its reference. The smoothness
    #: weights are set from it and the smoothing length (``solvers.smoothness_weights``), so it
    #: scales the whole model objective and the trade-off absorbs it.
    regularization_alpha_s: float = 1e-2
    #: The smoothing length in core cells: the square root of the ratio of the smoothness
    #: weight to the smallness weight, counted in the mesh's smallest cell width. One cell is
    #: SimPEG's own default. Counted in cells, the two terms keep one balance whatever the
    #: mesh; a length fixed in metres (10 m, before) was 0.8 of a 12.5 m section cell and 0.4
    #: of a 25 m model cell.
    regularization_length_cells: float = 1.0
    #: The smoothing length along each axis as a multiple of ``regularization_length_cells``;
    #: the sensitivity ensemble halves and doubles it.
    regularization_lengths: tuple[float, ...] = (1.0, 1.0)
    #: Conductivity references of the reference-model DOI pair: the background times and over this.
    doi_reference_factor: float = 2.0
    #: Chargeability references of the pair. The IP fit is linear in chargeability, so its index
    #: does not depend on how far apart the pair is; a closer pair keeps the fit with the far
    #: reference inside the misfit tolerance at the shared trade-off (on ZN-L7 a factor of 2
    #: left it at NRMS 1.54, 1.5 at 0.96).
    doi_ip_reference_factor: float = 1.5
    doi_threshold: float = ELECTRICAL_DOI_THRESHOLD
    #: Which depth of investigation is run. The sensitivity DOI (``core/sensitivity_doi.py``)
    #: costs no inversion and is always written for DC and IP. ``reference_pair`` also runs the
    #: reference pairs where ``doi`` asks for them, ``both`` runs them whatever ``doi`` says, and
    #: ``sensitivity`` never runs them. Each quantity is judged against its pair where the pair
    #: is usable, else against its sensitivity DOI.
    doi_method: str = "reference_pair"
    doi_sensitivity_mode: str = DEFAULT_MODE
    doi_sensitivity_cutoff: float = ELECTRICAL_CUTOFF
    #: The chargeable threshold's floor in mV/V: a section's or a fit's threshold is the 90th
    #: percentile by area (by volume in 3-D) of its cells inside its IP depth of investigation,
    #: never below its floor. A chargeability is a number only under its definition
    #: (``ChargeabilityDefinition``), so the floor is given per definition label in
    #: ``chargeable_min_by_definition_mv_v``; this value is the floor of every other definition.
    chargeable_min_mv_v: float = 8.0
    chargeable_min_by_definition_mv_v: dict[str, float] = field(default_factory=dict)
    #: Sensitivity-ensemble members solved at once, each in its own single-threaded process.
    #: Members are independent, so the result is the same whatever the count.
    ensemble_workers: int = 1
    #: Lines of one run inverted as sections at once, each in its own single-threaded process
    #: (``workflow.invert_delivered_lines``). Lines are independent, so the result is the same
    #: whatever the count; each worker holds its own line's sensitivities, so the memory in use
    #: grows with it. A line inverted beside others solves its ensemble's members one by one.
    line_workers: int = 1
    #: In the class section a cell is weakly chargeable from this fraction of the chargeable
    #: threshold up to the threshold, and of low chargeability below it.
    weakly_chargeable_fraction: float = 0.5
    #: Resistivity separating conductive from resistive chargeable cells in the class section.
    #: Unset, it is derived from the lines inverted together: the area-weighted median
    #: resistivity of their DC-constrained cells. An area declares it so runs of single lines
    #: classify alike.
    resistivity_split_ohm_m: float | None = None
    #: Depths below surface at which each section is cut into plan-map strips.
    strip_depths_m: tuple[float, ...] = (50.0, 100.0, 150.0, 200.0)
    #: Write each base fit's per-cell standard deviation from its linearised posterior
    #: (``core/linearised_posterior.py``), and its ratio to the regularisation's own:
    #: ``posterior_sd_log10_conductivity``, ``posterior_sd_chargeability_mv_v`` and their
    #: ``posterior_sd_ratio_*``. It changes no model. At most ``posterior_max_rank`` directions
    #: of the readings are kept, two sensitivity products each; two cells probed together lie
    #: at least ``posterior_period_cells - 1`` core cells apart along some axis, at that number
    #: squared (a section) or cubed (a joint model) of sparse solves; ``posterior_check_cells``
    #: cells are solved exactly to measure the estimate's error.
    posterior_sd: bool = False
    posterior_max_rank: int = 2000
    posterior_period_cells: int = 8
    posterior_check_cells: int = 16

    def __post_init__(self):
        # Declarations arrive as JSON objects from a configuration or a recorded run.
        object.__setattr__(
            self,
            "excluded_injections",
            tuple(
                item if isinstance(item, ExcludedInjection) else ExcludedInjection(**item)
                for item in self.excluded_injections
            ),
        )
        _validate(self, self.dimension)

    def record(self) -> dict[str, Any]:
        """Every setting as a run records it and a checkpointed fit is bound to it."""

        return {
            **asdict(self),
            "excluded_injections": tuple(item.record() for item in self.excluded_injections),
        }

    @property
    def reference_pair_requested(self) -> bool:
        return self.doi_method == "both" or (self.doi_method == "reference_pair" and self.doi)

    def chargeable_floor(self, definition: str) -> float:
        """The chargeable threshold's floor for chargeability under ``definition`` (its label)."""

        return float(
            self.chargeable_min_by_definition_mv_v.get(definition, self.chargeable_min_mv_v)
        )

    def data_objective(self, residual):
        """Each normalised residual's term of the data misfit the fits minimise under
        ``data_loss``: its square, or under Huber loss its square up to ``huber_threshold`` and
        linear beyond, as ``misfit.HuberDataMisfit`` sums it."""

        import numpy as np

        residual = np.asarray(residual, dtype=float)
        c = self.huber_threshold
        if self.data_loss == "huber":
            return np.where(np.abs(residual) <= c, residual**2, 2 * c * np.abs(residual) - c**2)
        return residual**2


#: Settings that only shape products made from a fitted section or volume (its classes, strips,
#: bodies and depth slices), never the fit itself. A checkpointed fit does not depend on them, so
#: changing one reuses the fit.
PRODUCT_ONLY_SETTINGS = frozenset(
    {
        "chargeable_min_mv_v",
        "chargeable_min_by_definition_mv_v",
        "weakly_chargeable_fraction",
        "resistivity_split_ohm_m",
        "strip_depths_m",
        "body_levels",
        "body_min_sensitivity_percentile",
        "slice_depths_m",
    }
)


#: Settings that say how a run's fits are scheduled, and where a 3-D fit keeps the rows of its
#: bounded sensitivities while it runs, never what a fit is. A checkpointed fit does not depend
#: on them, so a run resumed with another count or folder reuses its fits. The count of ensemble
#: workers sets the thread pool a member runs on, which has been shown to change no fit only for
#: 2.5-D lines solved by SuperLU: every other fit keeps it in its key
#: (``inversion._schedule_identity``).
SCHEDULING_SETTINGS = frozenset({"line_workers", "ensemble_workers", "sensitivity_directory"})


#: Settings that say which stages run beside the base fits (the reference-pair depth of
#: investigation, the sparse chargeability fit, the sensitivity ensemble) or how the fitted
#: models are judged afterwards (the depth of investigation's threshold and its sensitivity
#: index), never what a stage that runs computes. Each stage is checkpointed under its own name
#: within its fits' key, and the settings a stage itself reads (the reference factors of the
#: pair, the norms of the sparse fit) stay in the key, so asking for a stage, or no longer
#: asking for it, reuses every fit already made.
STAGE_SETTINGS = frozenset(
    {
        "sensitivity_ensemble",
        "doi",
        "doi_method",
        "doi_threshold",
        "doi_sensitivity_mode",
        "doi_sensitivity_cutoff",
        "sparse_ip",
    }
)


#: Settings of the linearised posterior estimated after a fit. The fit does not depend on them,
#: so a checkpointed fit is reused whatever they say; the posterior's own checkpoint is keyed on
#: them (``checkpoints.cached_spread``).
POSTERIOR_SETTINGS = frozenset(
    {"posterior_sd", "posterior_max_rank", "posterior_period_cells", "posterior_check_cells"}
)


#: Every setting no checkpointed fit reads, and which therefore keys none
#: (``checkpoints.fingerprint``). The rest of a run's settings key its fits, including those
#: that act only through what else is keyed (the mesh's, or which readings QC keeps).
UNFITTED_SETTINGS = (
    PRODUCT_ONLY_SETTINGS | SCHEDULING_SETTINGS | STAGE_SETTINGS | POSTERIOR_SETTINGS
)


def section_settings(declared: Mapping[str, Any]) -> InversionSettings:
    """The 2.5-D section settings for the project's declared ``ip_survey.inversion_settings``.

    Every path that inverts IP lines into sections resolves its settings here from that one
    declaration, so ``ip.process`` and a magnetic campaign inverting the same readings produce
    the same section models.
    """

    unknown = sorted(set(declared) - {item.name for item in fields(InversionSettings)})
    if unknown:
        raise ValueError(
            f"unknown IP inversion settings {unknown}; values that apply only to the 3-D volume "
            "belong in the ip.process volume_settings"
        )
    # JSON has no tuple, and a frozen dataclass compares a list and a tuple as different.
    values: dict[str, Any] = {
        key: tuple(value) if isinstance(value, list) else value for key, value in declared.items()
    }
    return InversionSettings(**values)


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
class Settings3D(InversionSettings):
    dimension: ClassVar[int] = 3
    #: Core cell as a fraction of the shortest electrode spacing among the model's lines
    #: (``inversion_3d._cell_spacing``); 0.5 puts two cells between electrodes of that line.
    cell_fraction: float = 0.5
    #: A core cell in metres, in place of ``cell_fraction``: one cell for every model of a
    #: licence, so models of lines with different electrode spacings are drawn on one grid. It
    #: may be no wider than half the shortest electrode spacing of the model's lines, the widest
    #: cell on which that line's shortest separations can be fitted.
    core_cell_m: float | None = None
    #: How many octree levels finer than the core cell the potential is solved on at each
    #: electrode (``forward_mesh``): 1 halves the cell there, 12.5 m at the electrodes of a
    #: 25 m core. The potential is singular at a current electrode, and on 25 m cells alone a
    #: reading at the nearest separation of 50 m electrodes is modelled 13 % (pole-dipole) to
    #: 18 % (dipole-dipole) above uniform ground's. The model keeps its core cells; 0 solves on
    #: them.
    electrode_refinement_levels: int = 1
    min_depth_m: float = 300.0
    max_cg_iterations: int = 20
    sparse_norms: tuple[float, ...] = (0.0, 1.0, 1.0, 1.0)
    regularization_lengths: tuple[float, ...] = (1.0, 1.0, 1.0)
    sensitivity_mode: str = "auto"
    #: Maximum row block; live memory admission may reduce it without changing precision.
    sensitivity_batch_rows: int = 64
    sensitivity_directory: str | Path | None = None
    body_levels: tuple[float, ...] = (90.0, 97.0)
    #: Cells whose IP sensitivity falls below this percentile are blanked before a body is
    #: contoured - the same cutoff the magnetic bodies use.
    body_min_sensitivity_percentile: float = 25.0
    slice_depths_m: tuple[float, ...] = (25.0, 50.0, 100.0, 150.0, 200.0, 250.0)
    #: Lines whose readings join the resistivity (DC) fit but not the chargeability (IP) fit,
    #: such as a line whose receiver measures chargeability over another decay window than the
    #: others': resistivity is one physical quantity whatever the receiver, chargeability over
    #: two windows is two.
    resistivity_only_lines: tuple[str, ...] = ()

    def __post_init__(self):
        # A bare line id would otherwise be read as a sequence of one-letter lines.
        if isinstance(self.resistivity_only_lines, str):
            raise ValueError("resistivity_only_lines lists line ids")
        object.__setattr__(
            self, "resistivity_only_lines", tuple(str(line) for line in self.resistivity_only_lines)
        )
        super().__post_init__()
        if self.sensitivity_mode not in ("auto", "dense", "bounded"):
            raise ValueError("sensitivity_mode must be auto, dense or bounded")
        if self.core_cell_m is not None and not (_real(self.core_cell_m) and self.core_cell_m > 0):
            raise ValueError("core_cell_m must be finite and positive")
        if (
            type(self.electrode_refinement_levels) is not int
            or self.electrode_refinement_levels < 0
        ):
            raise ValueError(
                "electrode_refinement_levels must be a whole number of levels, 0 or more"
            )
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
