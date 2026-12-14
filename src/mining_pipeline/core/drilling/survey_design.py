"""Candidate surveys over the ground that came close to a target, and the cells each would read.

A drill calculation decides where to drill from the cells whose persistence is decided at or
above its bar. Ground that came close is where a further survey could settle the decision. Each
*ground in question* (``F01``, ``F02``, ...) is a decided target volume, an undecided volume, or a
near miss: a connected group of cells whose persistence reaches a floor and that holds no cell of
either. Over each this module lays the candidates of three surveys and says which cells each
would read:

- **An IP line** with the area's declared array, electrode spacing, deepest separation and
  length, parallel to the area's existing lines at offsets across the ground and across the
  ground's long axis. It reads the cells within its lateral reach of the line, from the ground
  down to the median depth of investigation of its deepest separation (Edwards 1977), which
  shallows towards the line's ends, where the widest arrays no longer fit.
- **Magnetic infill**: walked lines halving the local line spacing over the ground and a margin.
  Lines spaced ``s`` sample without aliasing only sources at least ``s / 2`` below the sensor
  (Reid 1980), so halving the spacing reads the ground the old lines alias: from the surface
  down to ``s / 2`` below the sensor.
- **Soil infill**: a grid at half the existing station spacing over the ground and a margin, its
  new stations at the nodes no existing station holds. Each reads the uppermost ground cell of
  the columns in its window, where the surface evidence enters the calculation.

A survey's *readings* are groups of cells read as one (a stretch of an IP line down to its depth,
a square of infill ground one old line spacing on a side, one soil station's window), each read
by ``survey_value`` through its source's channel. Nothing here is drawn at random.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np

__all__ = [
    "ARRAY_SPAN",
    "EDWARDS_MEDIAN_DEPTH",
    "SOURCE_OF_KIND",
    "SURVEY_BASES",
    "SURVEY_KINDS",
    "FocusRegion",
    "IPLines",
    "MagneticInfill",
    "SoilInfill",
    "SurveyCandidate",
    "SurveySearch",
    "check_surveys",
    "focus_regions",
    "ip_candidates",
    "magnetic_candidates",
    "soil_candidates",
    "undecided_cells",
]

#: The surveys valued, in the order the outputs list them.
SURVEY_KINDS = ("ip", "magnetics", "soil")
#: The run's own source each survey would add readings to.
SOURCE_OF_KIND = {"ip": "ip", "magnetics": "magnetics", "soil": "surface"}

#: The median depth of investigation over the dipole length ``a`` for separations n = 1 to 8
#: (Edwards 1977, Geophysics 42(5), 1020-1036; tabulated in Loke's Tutorial: 2-D and 3-D
#: electrical imaging surveys, Table 2.1).
EDWARDS_MEDIAN_DEPTH = {
    "dipole-dipole": (0.416, 0.697, 0.962, 1.220, 1.476, 1.730, 1.983, 2.236),
    "pole-dipole": (0.519, 0.925, 1.318, 1.706, 2.093, 2.478, 2.863, 3.247),
}
#: The active electrodes of separation n span ``(n + ARRAY_SPAN) a`` (Loke, Table 2.1: L is
#: (n + 2) a for the dipole-dipole and (n + 1) a for the pole-dipole, whose remote electrode is
#: not counted), and a reading is plotted at the middle of that span.
ARRAY_SPAN = {"dipole-dipole": 2, "pole-dipole": 1}


def _positive(value, name: str) -> None:
    if value is not None and not (math.isfinite(float(value)) and float(value) > 0):
        raise ValueError(f"designs.surveys: {name} must be positive")


def _channel_settings(kind: str, reliability, base_rate) -> None:
    if reliability is not None and not 0.0 <= float(reliability) <= 1.0:
        raise ValueError(f"designs.surveys.{kind}.reliability must lie in [0, 1]")
    if base_rate is not None and not 0.0 <= float(base_rate) < 1.0:
        raise ValueError(f"designs.surveys.{kind}.base_rate must lie in [0, 1)")


@dataclass(frozen=True)
class IPLines:
    """An extra DC/IP line of the area's own kind (``designs.surveys.ip``).

    ``lateral_support_m`` left out is the run's ``geophysics.ip.lateral_support_m``;
    ``reading_length_m`` the electrode spacing; ``offset_step_m`` and ``minimum_line_gap_m``
    half the lateral support; ``depth_of_investigation_m`` Edwards' median depth of the deepest
    separation. ``reliability`` and ``base_rate`` left out are the run's IP source's."""

    array: str
    electrode_spacing_m: float
    maximum_n: int
    length_m: float
    depth_of_investigation_m: float | None = None
    lateral_support_m: float | None = None
    reading_length_m: float | None = None
    offset_step_m: float | None = None
    minimum_line_gap_m: float | None = None
    reliability: float | None = None
    base_rate: float | None = None
    cost_per_line_km_usd: float | None = None
    mobilisation_usd: float = 0.0
    basis: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        if self.array not in EDWARDS_MEDIAN_DEPTH:
            raise ValueError(
                f"designs.surveys.ip.array must be one of {sorted(EDWARDS_MEDIAN_DEPTH)}"
            )
        if not 1 <= int(self.maximum_n) <= len(EDWARDS_MEDIAN_DEPTH[self.array]):
            raise ValueError("designs.surveys.ip.maximum_n must lie from 1 to 8 (Edwards' table)")
        for name in (
            "electrode_spacing_m", "length_m", "depth_of_investigation_m", "lateral_support_m",
            "reading_length_m", "offset_step_m", "minimum_line_gap_m", "cost_per_line_km_usd",
        ):  # fmt: skip
            _positive(getattr(self, name), f"ip.{name}")
        if self.lateral_support_m is None:
            raise ValueError(
                "designs.surveys.ip.lateral_support_m is needed: the run reads no IP line "
                "(geophysics.ip) to take it from"
            )
        if self.length_m < (1 + ARRAY_SPAN[self.array]) * self.electrode_spacing_m:
            raise ValueError("designs.surveys.ip.length_m is shorter than one reading's array")
        _channel_settings("ip", self.reliability, self.base_rate)

    @property
    def lateral(self) -> float:
        return float(self.lateral_support_m or 0.0)

    @property
    def reading(self) -> float:
        return float(self.reading_length_m or self.electrode_spacing_m)

    @property
    def offset_step(self) -> float:
        return float(self.offset_step_m or self.lateral / 2.0)

    @property
    def gap(self) -> float:
        return float(self.minimum_line_gap_m or self.lateral / 2.0)

    def median_depth(self, n) -> np.ndarray:
        """Edwards' median depth of investigation (m) of separation ``n``; zero below n = 1."""

        table = np.asarray(EDWARDS_MEDIAN_DEPTH[self.array])
        n = np.asarray(n, dtype=int)
        found = np.where(n >= 1, table[np.clip(n, 1, len(table)) - 1], 0.0)
        return found * self.electrode_spacing_m

    @property
    def depth(self) -> float:
        """The depth the line reads to under its middle: the declared depth, else Edwards'."""

        if self.depth_of_investigation_m is not None:
            return float(self.depth_of_investigation_m)
        return float(self.median_depth(int(self.maximum_n)))

    def depth_along(self, chainage, length: float) -> np.ndarray:
        """The depth read at each ``chainage`` of a line ``length`` long: the depth of the
        deepest separation whose array still fits between that point and the nearer end, a
        reading lying at the middle of its active electrodes; a declared depth scales it."""

        a = self.electrode_spacing_m
        near = np.minimum(np.asarray(chainage, float), length - np.asarray(chainage, float))
        n = np.minimum(np.floor(2.0 * near / a + 1e-9) - ARRAY_SPAN[self.array], self.maximum_n)
        scale = self.depth / float(self.median_depth(int(self.maximum_n)))
        return self.median_depth(n) * scale

    def record(self) -> dict[str, Any]:
        values = asdict(self)
        values.pop("basis")
        values.update(
            reading_length_m=self.reading,
            offset_step_m=self.offset_step,
            minimum_line_gap_m=self.gap,
            depth_of_investigation_m=self.depth,
            edwards_median_depth_m=float(self.median_depth(int(self.maximum_n))),
        )
        return values


@dataclass(frozen=True)
class MagneticInfill:
    """Walked magnetic lines halving the local line spacing (``designs.surveys.magnetics``).

    ``line_origin`` is a point on an existing line, which places the new lines midway between the
    old ones; left out, they are placed nominally from the ground's centre and must be set
    midway in the field. ``margin_m`` left out is one line spacing."""

    line_spacing_m: float
    line_azimuth_deg: float
    line_origin: tuple[float, float] | None = None
    sensor_height_m: float = 2.0
    margin_m: float | None = None
    reliability: float | None = None
    base_rate: float | None = None
    cost_per_line_km_usd: float | None = None
    mobilisation_usd: float = 0.0
    basis: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        for name in ("line_spacing_m", "margin_m", "cost_per_line_km_usd"):
            _positive(getattr(self, name), f"magnetics.{name}")
        if not math.isfinite(self.sensor_height_m) or self.sensor_height_m < 0:
            raise ValueError("designs.surveys.magnetics.sensor_height_m must be nonnegative")
        _channel_settings("magnetics", self.reliability, self.base_rate)

    @property
    def reach(self) -> float:
        """How far below the ground the infill reads: the old lines alias sources closer to the
        sensor than half their spacing (Reid 1980), which the infill resolves."""

        return self.line_spacing_m / 2.0 - self.sensor_height_m

    @property
    def margin(self) -> float:
        return float(self.margin_m or self.line_spacing_m)

    def record(self) -> dict[str, Any]:
        values = asdict(self)
        values.pop("basis")
        values.update(margin_m=self.margin, reach_m=self.reach)
        return values


@dataclass(frozen=True)
class SoilInfill:
    """A soil grid at half the existing station spacing (``designs.surveys.soil``).

    ``grid_origin`` is an existing station, which places the new ones between the old; left
    out, the grid is placed nominally from the ground's centre. ``margin_m`` left out is one
    station spacing; ``reach_m`` is how far below the ground a station reads besides each
    column's uppermost ground cell (``trench_design.reach_cells``)."""

    station_spacing_m: float
    grid_azimuth_deg: float = 0.0
    grid_origin: tuple[float, float] | None = None
    margin_m: float | None = None
    reach_m: float = 0.0
    reliability: float | None = None
    base_rate: float | None = None
    cost_per_sample_usd: float | None = None
    mobilisation_usd: float = 0.0
    basis: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        for name in ("station_spacing_m", "margin_m", "cost_per_sample_usd"):
            _positive(getattr(self, name), f"soil.{name}")
        if not math.isfinite(self.reach_m) or self.reach_m < 0:
            raise ValueError("designs.surveys.soil.reach_m must be nonnegative")
        _channel_settings("soil", self.reliability, self.base_rate)

    @property
    def margin(self) -> float:
        return float(self.margin_m or self.station_spacing_m)

    def record(self) -> dict[str, Any]:
        values = asdict(self)
        values.pop("basis")
        values.update(margin_m=self.margin)
        return values


@dataclass(frozen=True)
class SurveySearch:
    """How surveys are designed and valued (``designs.surveys``); every default's basis is in
    :data:`SURVEY_BASES`. A kind left out (or null) is not designed."""

    persistence_floor: float = 0.1
    evaluation_floor: float = 0.01
    maximum_regions: int = 6
    options_per_region: int = 3
    scenarios: int = 1024
    maximum_evaluation_cells: int = 20000
    ip: IPLines | None = None
    magnetics: MagneticInfill | None = None
    soil: SoilInfill | None = None
    basis: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        if not 0.0 < self.evaluation_floor <= self.persistence_floor < 1.0:
            raise ValueError(
                "designs.surveys: 0 < evaluation_floor <= persistence_floor < 1 is needed"
            )
        if self.maximum_regions < 1 or self.options_per_region < 1:
            raise ValueError("designs.surveys: at least one region and one option per region")
        if self.scenarios < 2:
            raise ValueError("designs.surveys.scenarios: at least two, for a standard error")
        if self.maximum_evaluation_cells < 1:
            raise ValueError("designs.surveys.maximum_evaluation_cells must be positive")

    @classmethod
    def declared(
        cls, block: dict[str, Any] | None, *, ip_lateral_support_m: float | None = None
    ) -> SurveySearch | None:
        """The settings ``designs.surveys`` declares, or ``None`` where it declares none, which
        designs no survey. ``ip_lateral_support_m`` is the run's own, the IP line's default."""

        if not block:
            return None
        values = dict(block)
        kinds = {}
        if values.get("ip"):
            ip = dict(values["ip"])
            if ip.get("lateral_support_m") is None:
                ip["lateral_support_m"] = ip_lateral_support_m
            kinds["ip"] = IPLines(**_tuples(ip))
        if values.get("magnetics"):
            kinds["magnetics"] = MagneticInfill(**_tuples(values["magnetics"]))
        if values.get("soil"):
            kinds["soil"] = SoilInfill(**_tuples(values["soil"]))
        values.update({kind: kinds.get(kind) for kind in SURVEY_KINDS})
        return cls(**values)

    def kinds(self) -> dict[str, Any]:
        return {kind: getattr(self, kind) for kind in SURVEY_KINDS if getattr(self, kind)}

    def record(self) -> dict[str, Any]:
        top = {
            key: getattr(self, key)
            for key in (
                "persistence_floor", "evaluation_floor", "maximum_regions", "options_per_region",
                "scenarios", "maximum_evaluation_cells",
            )
        }  # fmt: skip
        return {**top, **{kind: settings.record() for kind, settings in self.kinds().items()}}

    def declared_bases(self) -> dict[str, str]:
        found = {"surveys": self.basis} if self.basis else {}
        found.update({kind: s.basis for kind, s in self.kinds().items() if s.basis})
        return found


def check_surveys(spec: dict[str, Any]) -> SurveySearch | None:
    """The specification's ``designs.surveys`` settings, refused before anything is calculated
    where they are wrong or where a kind's run source, which its reliability and base rate are
    taken from, is not declared and the kind declares neither itself."""

    designs = spec.get("designs") or {}
    ip_block = (spec.get("geophysics") or {}).get("ip") or {}
    search = SurveySearch.declared(
        designs.get("surveys"), ip_lateral_support_m=ip_block.get("lateral_support_m")
    )
    if search is None:
        return None
    sources = (spec.get("targets") or {}).get("sources") or {}
    for kind, settings in search.kinds().items():
        name = SOURCE_OF_KIND[kind]
        missing = [key for key in ("reliability", "base_rate") if getattr(settings, key) is None]
        if sources.get(name) is None and missing:
            raise ValueError(
                f"designs.surveys.{kind} declares no {' or '.join(missing)}, and targets.sources "
                f"declares no {name} source to take it from"
            )
    return search


def _tuples(block: dict[str, Any]) -> dict[str, Any]:
    return {key: tuple(value) if isinstance(value, list) else value for key, value in block.items()}


#: Why each setting has its default; a specification states its own values' basis in ``basis``.
SURVEY_BASES = {
    "persistence_floor": (
        "Judgement: ground whose persistence reaches 0.1, a third of the scout bar of 0.3, is "
        "ground a survey could move across the bar; the drill packages shade the same columns as "
        "near misses (near_miss_persistence 0.1)."
    ),
    "evaluation_floor": (
        "Judgement: after a survey the regions are outlined again over the cells whose "
        "persistence reaches 0.01 and that connect to the ground in question at that level. A "
        "cell held by fewer than one realisation in a hundred would need its few realisations "
        "lifted thirtyfold to reach 0.3, and then too few would carry the weight for it to be "
        "decided."
    ),
    "maximum_regions": (
        "Judgement: the six grounds in question with the most expected target cells (the sum of "
        "their cells' persistence) are surveyed; the rest are listed with that reason."
    ),
    "options_per_region": (
        "Judgement: the three best candidates of each kind over each ground are kept, as three "
        "trench options are."
    ),
    "scenarios": (
        "Judgement: each survey is valued over 1,024 scenarios, the contingent plan's count "
        "(designs.adaptive.scenarios): the standard error of a probability is then at most "
        "0.016."
    ),
    "maximum_evaluation_cells": (
        "A memory guard: the realisations' targets are held for at most 20,000 cells of the "
        "ground in question (2,100 realisations take 168 MB in single precision); beyond it "
        "the most persistent are kept and a note says so."
    ),
    "ip.array": (
        "Declared: the area's own array, so a new line reads the ground as its lines do; the "
        "dipole-dipole and pole-dipole arrays have Edwards' depths."
    ),
    "ip.depth_of_investigation_m": (
        "Edwards (1977), A modified pseudosection for resistivity and IP, Geophysics 42(5), "
        "1020-1036: the median depth of investigation of the deepest separation, 2.236 a at "
        "n = 8 for the dipole-dipole and 3.247 a for the pole-dipole (Loke, Tutorial: 2-D and "
        "3-D electrical imaging surveys, Table 2.1). Towards each end the widest arrays no "
        "longer fit, so the depth shallows to that of the deepest separation centred there. A "
        "line's inverted model is judged by its depth of investigation index (Oldenburg and Li "
        "1999, Geophysics 64(2), 403-416), which a planned line does not yet have; the "
        "specification may declare it from the area's existing lines."
    ),
    "ip.lateral_support_m": (
        "The run's own geophysics.ip.lateral_support_m: the distance from a line within which "
        "the calculation reads a section onto its grid."
    ),
    "ip.reading_length_m": (
        "Judgement: one reading per electrode spacing along the line, the shortest stretch a "
        "section resolves near the surface; the readings are taken as independent given the "
        "ground, as a hole's 10 m bins are."
    ),
    "ip.offset_step_m": (
        "Judgement: lines laid every half lateral support across the ground, so each of its "
        "columns lies within reach of at least two candidate lines of every direction."
    ),
    "ip.minimum_line_gap_m": (
        "Judgement: a line closer than half the lateral support to an existing line would read "
        "mostly the corridor that line already reads, and is refused."
    ),
    "ip.reliability": (
        "The run's IP source's reliability (fitted where the run fits it, else declared): a "
        "new line is read through the same channel as the lines the run has."
    ),
    "ip.base_rate": (
        "Measured: the share of the cells the run's IP source sees (commits mass for or "
        "against) that its options support, weighted by their prior. Off the realisations' "
        "targets, which are a small part of the ground, it is the chance that a reading "
        "supports where no target is. A reading's chance is taken to be a cell's."
    ),
    "ip.cost_per_line_km_usd": (
        "Declared, a provisional proposal awaiting the owner's confirmation, as the drilling "
        "costs are; without it the line is valued and not costed."
    ),
    "magnetics.line_spacing_m": "Declared: the walked lines' spacing over the ground.",
    "magnetics.reach_m": (
        "Reid (1980), Aeromagnetic survey design, Geophysics 45(5), 973-976: neither the sample "
        "nor the line spacing should exceed twice the sensor's height above the magnetic "
        "sources if the field is to be contoured without intolerable aliasing, and the "
        "relation holds for ground surveys. Lines spaced s alias sources closer than s / 2 "
        "below the sensor; halving the spacing reads them, so the infill reads the ground to "
        "s / 2 below the sensor (less the sensor's height above the ground)."
    ),
    "magnetics.sensor_height_m": (
        "Judgement: a walked magnetometer is carried about 2 m above the ground, where the "
        "ground inversions place it (DEM + 2 m)."
    ),
    "magnetics.margin_m": (
        "Judgement: the infill runs one old line spacing past the ground in question on every "
        "side, so the anomaly's flanks are read."
    ),
    "magnetics.readings": (
        "Judgement: one reading per square of infill ground one old line spacing on a side, the "
        "scale the infill newly resolves; the readings are taken as independent given the "
        "ground."
    ),
    "soil.station_spacing_m": "Declared: the existing soil stations' spacing over the ground.",
    "soil.reach_m": (
        "Judgement: a soil sample reads the weathered surface, where the surface evidence "
        "enters the calculation (each column's uppermost ground cell, "
        "target_sources.surface_source); a deeper target speaks to the soil only through the "
        "dispersion the realisations' decay lengths already carry."
    ),
    "soil.margin_m": "Judgement: the infill runs one station spacing past the ground.",
    "soil.readings": (
        "Judgement: one reading per new station, over the columns in its window (a square of "
        "the new spacing centred on it); the readings are taken as independent given the "
        "ground."
    ),
    "reliability": (
        "Each survey reads a reading as supporting with a chance b off a realisation's target "
        "and b + r(1 - b) on it, r being its source's reliability: the lift of "
        "source_calibration.fit_reliability read in the direction a hole's logging channel "
        "reads its target reliability (information.LoggingChannel). A realisation whose own "
        "option of the source commits nothing anywhere (the magnetic reading of sulphides "
        "with no magnetic expression) is one in which the survey cannot see the target, and "
        "reads at b. Judgement."
    ),
    "costs": (
        "Declared per kind (cost_per_line_km_usd, cost_per_sample_usd, mobilisation_usd), "
        "provisional proposals awaiting the owner's confirmation; none is defaulted."
    ),
}

#: The surveys' columns in ``Survey_Options.csv``, so a run with none still writes them.
SURVEY_COLUMNS = (
    "survey_id",
    "kind",
    "focus_id",
    "focus_status",
    "option_rank",
    "recommended",
    "orientation",
    "azimuth_deg",
    "amount",
    "unit",
    "length_m",
    "readings",
    "cells_read",
    "focus_cells_read",
    "depth_m",
    "reliability",
    "base_rate",
    "on_target",
    "off_target",
    "information_gain_nats",
    "information_gain_se_nats",
    "p_focus_changes",
    "p_focus_changes_se",
    "focus_target_now",
    "p_focus_target_after",
    "focus_peak_now",
    "focus_peak_after_p10",
    "focus_peak_after_p50",
    "focus_peak_after_p90",
    "focus_peak_change_mean_abs",
    "p_new_region",
    "p_region_lost",
    "p_regions_change",
    "p_regions_change_se",
    "by_region",
    "survey_cost_usd",
    "value_of_information_usd",
    "value_of_information_se_usd",
    "net_value_usd",
    "p_decision_changes",
    "decision_now",
    "scenarios",
    "start_easting",
    "start_northing",
    "end_easting",
    "end_northing",
    "geometry_wkt",
    "block_wkt",
)


@dataclass
class FocusRegion:
    """One ground in question: its cells, the cells grown around them where a realisation's
    target counts towards its worth, what it is (a target volume, an undecided volume or a near
    miss) and its plan."""

    focus_id: str
    cells: np.ndarray
    grown: np.ndarray
    status: str
    holds: tuple[str, ...]
    persistence_max: float
    expected_cells: float
    depth_top_m: float
    depth_bottom_m: float
    columns: np.ndarray
    centroid: np.ndarray

    def record(self) -> dict[str, Any]:
        return {
            "focus_id": self.focus_id,
            "status": self.status,
            "holds": list(self.holds),
            "cells": int(len(self.cells)),
            "grown_cells": int(len(self.grown)),
            "persistence_max": self.persistence_max,
            "expected_target_cells": self.expected_cells,
            "depth_top_m": self.depth_top_m,
            "depth_bottom_m": self.depth_bottom_m,
            "centroid_easting": float(self.centroid[0]),
            "centroid_northing": float(self.centroid[1]),
        }


def undecided_cells(model, *, bar: float, minimum_cells: int, rule) -> list[dict[str, Any]]:
    """The undecided volumes' ids and cells, by the rule that outlines and names them
    (``target_model.model_volume_labels``)."""

    from mining_pipeline.core.interpretation.target_model import model_volume_labels

    _, number = model_volume_labels(
        model, persistence_threshold=bar, minimum_cells=minimum_cells, rule=rule
    )
    return [
        {"region_id": f"UV{rank:02d}", "cells": np.flatnonzero(number == rank)}
        for rank in range(1, int(number.max(initial=0)) + 1)
    ]


def focus_regions(
    model,
    depth: np.ndarray,
    *,
    floor: float,
    dilation: int,
    regions,
    undecided,
    maximum: int,
) -> tuple[list[FocusRegion], list[dict[str, Any]]]:
    """The grounds in question, most expected target cells first, and a record of those left
    beyond ``maximum``: each of the run's target volumes (``regions``) and undecided volumes
    (``undecided``, :func:`undecided_cells`), each with ``region_id`` and ``cells``, and each
    connected group of cells at or above ``floor`` that holds a cell of neither, so a target
    volume and the undecided volume beside it are decided apart. ``depth`` is each cell centre's
    depth below its column's ground."""

    from scipy import ndimage

    from mining_pipeline.core.interpretation.volume_stack import target_components

    grid = model.grid
    shape = grid.shape
    cells_total = grid.count
    below = np.asarray(model.below_ground, bool).reshape(cells_total)
    persistence = np.asarray(model.persistence, float)
    grounds: list[tuple[str, tuple[str, ...], np.ndarray]] = [
        (status, (str(r["region_id"]),), np.asarray(r["cells"], int))
        for status, volumes in (("target", regions), ("undecided", undecided))
        for r in volumes
    ]
    held = np.zeros(cells_total, bool)
    for _, _, cells in grounds:
        held[cells] = True
    labels, kept = target_components(
        (below & (persistence >= floor)).reshape(shape), minimum_cells=1
    )
    flat = labels.ravel()
    for label in kept:
        cells = np.flatnonzero(flat == label)
        if not held[cells].any():
            grounds.append(("near miss", (), cells))
    e, n, _ = grid.centres()
    found: list[FocusRegion] = []
    for status, holds, cells in grounds:
        weight = np.maximum(persistence[cells], 1e-12)
        i, j, _ = np.unravel_index(cells, shape)
        found.append(
            FocusRegion(
                focus_id="",
                cells=np.sort(cells),
                grown=np.empty(0, int),
                status=status,
                holds=holds,
                persistence_max=float(persistence[cells].max()),
                expected_cells=float(persistence[cells].sum()),
                depth_top_m=float(depth[cells].min() - grid.cell / 2.0),
                depth_bottom_m=float(depth[cells].max() + grid.cell / 2.0),
                columns=np.unique(i * shape[1] + j),
                centroid=np.array([e[i] @ weight, n[j] @ weight]) / weight.sum(),
            )
        )
    found.sort(key=lambda f: (-f.expected_cells, int(f.cells[0])))
    out, left = [], []
    for rank, focus in enumerate(found, start=1):
        focus.focus_id = f"F{rank:02d}"
        if rank > maximum:
            left.append(
                {
                    "focus_id": focus.focus_id,
                    "status": focus.status,
                    "holds": list(focus.holds),
                    "cells": int(len(focus.cells)),
                    "persistence_max": focus.persistence_max,
                    "reason": f"beyond the {maximum} grounds with the most expected target cells",
                }
            )
            continue
        mask = np.zeros(cells_total, bool)
        mask[focus.cells] = True
        if dilation > 0:
            mask = ndimage.binary_dilation(
                mask.reshape(shape), np.ones((3, 3, 3), bool), iterations=int(dilation)
            ).ravel()
        focus.grown = np.flatnonzero(mask & below)
        out.append(focus)
    return out, left


@dataclass
class SurveyCandidate:
    """A candidate survey: its kind, the ground it was laid over, its geometry (a line, the new
    infill lines, the new stations) and the infill's block, and its readings, each the flat
    indices of the cells read as one. ``amount`` is in ``unit`` (line km or samples)."""

    kind: str
    focus_id: str
    orientation: str
    azimuth_deg: float
    geometry: Any
    block: Any
    readings: list[np.ndarray]
    amount: float
    unit: str
    depth_m: float
    survey_id: str = ""

    @property
    def cells(self) -> np.ndarray:
        if not self.readings:
            return np.empty(0, int)
        return np.unique(np.concatenate(self.readings))


@dataclass(frozen=True)
class GridGround:
    """The calculation's grid as a survey reads it: each cell's depth below its column's ground
    and whether it is below ground, and the columns' centres."""

    grid: Any
    depth: np.ndarray
    below: np.ndarray

    @property
    def columns_xy(self) -> np.ndarray:
        e, n, _ = self.grid.centres()
        mesh = np.meshgrid(e, n, indexing="ij")
        return np.column_stack([mesh[0].ravel(), mesh[1].ravel()])

    def cells_to(self, columns: np.ndarray, deepest: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """The cells below ground in ``columns`` whose centre lies no deeper than each column's
        ``deepest``, with the position of each cell's column in ``columns``."""

        nz = self.grid.shape[2]
        cells = (np.asarray(columns, int)[:, None] * nz + np.arange(nz)[None, :]).ravel()
        owner = np.repeat(np.arange(len(columns)), nz)
        limit = np.repeat(np.asarray(deepest, float), nz)
        keep = self.below[cells] & (self.depth[cells] <= limit + 1e-9)
        return cells[keep], owner[keep]


def _axes(azimuth_deg: float) -> tuple[np.ndarray, np.ndarray]:
    a = math.radians(azimuth_deg)
    along = np.array([math.sin(a), math.cos(a)])
    return along, np.array([along[1], -along[0]])


def _group(cells: np.ndarray, keys: np.ndarray) -> list[np.ndarray]:
    if not len(cells):
        return []
    order = np.argsort(keys, kind="stable")
    keys, cells = keys[order], cells[order]
    starts = np.flatnonzero(np.r_[True, keys[1:] != keys[:-1]])
    return [np.sort(part) for part in np.split(cells, starts[1:])]


def _axis_azimuth(vector) -> float:
    return float(math.degrees(math.atan2(vector[0], vector[1])) % 180.0)


def _long_axis(focus: FocusRegion, columns_xy: np.ndarray, weight) -> float | None:
    if len(focus.columns) < 2:
        return None
    points = columns_xy[focus.columns] - focus.centroid
    mass = np.ones(len(points)) if weight is None else weight
    values, vectors = np.linalg.eigh((points * mass[:, None]).T @ points)
    if values[-1] <= values[0] * (1 + 1e-9):
        return None
    return _axis_azimuth(vectors[:, -1])


#: A mean resultant length of the existing lines' axes under this is cancellation, not a
#: direction: equal perpendicular lines leave about 1e-16, whose angle rounding sets, and which
#: end a line was drawn from then turned 45 degrees into 135. A numerical tolerance, as
#: ``_long_axis`` takes for ground with no long axis, not a judgement of how weak a direction
#: may be.
CANCELLED = 1e-9


def _lines_azimuth(lines) -> float | None:
    """The mean direction of the area's existing lines as axes, a line having no sense, each
    line counted once whatever its length (``orientation_statistics.axial_mean``), or ``None``
    without any or where their directions cancel (``CANCELLED``)."""

    from mining_pipeline.core.geology.orientation_statistics import axial_mean

    azimuths = []
    for line in lines:
        x, y = np.asarray(line.coords)[[0, -1]].T
        if math.hypot(x[1] - x[0], y[1] - y[0]) > 0:
            azimuths.append(math.degrees(math.atan2(x[1] - x[0], y[1] - y[0])))
    if not azimuths:
        return None
    mean, resultant = axial_mean(azimuths)
    return None if resultant <= CANCELLED else float(mean)


def _column_weights(focus: FocusRegion, persistence, shape) -> np.ndarray:
    i, j, _ = np.unravel_index(focus.cells, shape)
    flat = i * shape[1] + j
    weight = np.zeros(len(focus.columns))
    np.maximum.at(weight, np.searchsorted(focus.columns, flat), persistence[focus.cells])
    return weight


def ip_readings(line, ground: GridGround, settings: IPLines) -> list[np.ndarray]:
    """The readings of an IP ``line``: the cells within the lateral reach of each stretch of
    ``reading_length_m``, down to the depth read at their chainage."""

    start, end = (np.asarray(p, float) for p in np.asarray(line.coords)[[0, -1]])
    length = float(np.hypot(*(end - start)))
    along = (end - start) / length
    across = np.array([along[1], -along[0]])
    xy = ground.columns_xy - start
    t, d = xy @ along, np.abs(xy @ across)
    near = np.flatnonzero((t >= 0) & (t <= length) & (d <= settings.lateral + 1e-9))
    deepest = settings.depth_along(t[near], length)
    cells, owner = ground.cells_to(near, deepest)
    # The last stretch takes the line's end, so a line is read in ceil(length / reading) parts.
    last = max(1, math.ceil(length / settings.reading - 1e-9)) - 1
    stretch = np.minimum(np.floor(t[near] / settings.reading), last)
    return _group(cells, stretch[owner].astype(int))


def ip_candidates(
    focus: FocusRegion,
    model,
    ground: GridGround,
    settings: IPLines,
    *,
    existing,
    boundary,
) -> tuple[list[SurveyCandidate], dict[str, int]]:
    """The candidate IP lines over ``focus``: parallel to the area's ``existing`` lines and
    across the ground's long axis, at offsets every ``offset_step_m`` across the ground and its
    lateral reach, each centred on the ground along its direction and clipped to the licence
    (``boundary``). A line closer than ``minimum_line_gap_m`` to an existing line, one the
    licence leaves too short for one reading, and one reading none of the ground's cells are
    refused, and counted."""

    from shapely.geometry import LineString, Point

    shape = model.grid.shape
    xy = ground.columns_xy
    weight = _column_weights(focus, np.asarray(model.persistence, float), shape)
    directions: dict[float, str] = {}
    parallel = _lines_azimuth(existing)
    if parallel is not None:
        directions[round(parallel, 6)] = "parallel to the area's IP lines"
    axis = _long_axis(focus, xy, weight)
    if axis is not None:
        directions.setdefault(round((axis + 90.0) % 180.0, 6), "across the ground's long axis")
    if not directions:
        directions = {0.0: "north-south", 90.0: "east-west"}
    refused = {"repeats_existing_line": 0, "outside_licence": 0, "reads_no_ground": 0}
    minimum = (1 + ARRAY_SPAN[settings.array]) * settings.electrode_spacing_m
    found: list[SurveyCandidate] = []
    corners = xy[focus.columns]
    for azimuth, words in directions.items():
        if words != "parallel to the area's IP lines" and parallel is not None:
            gap = abs((azimuth - parallel) % 180.0)
            if min(gap, 180.0 - gap) < 15.0:
                continue
        along, across = _axes(azimuth)
        spread = (corners - focus.centroid) @ across
        reach = settings.lateral + model.grid.cell / 2.0
        middle = float(((corners - focus.centroid) @ along).mean())
        step = settings.offset_step
        for k in range(
            math.floor((spread.min() - reach) / step), math.ceil((spread.max() + reach) / step) + 1
        ):
            centre = focus.centroid + k * step * across + middle * along
            if any(line.distance(Point(*centre)) < settings.gap for line in existing):
                refused["repeats_existing_line"] += 1
                continue
            half = settings.length_m / 2.0 * along
            line = LineString([centre - half, centre + half])
            if boundary is not None:
                line = _piece_at(line.intersection(boundary), centre)
            if line is None or line.length < minimum:
                refused["outside_licence"] += 1
                continue
            readings = ip_readings(line, ground, settings)
            seen = np.concatenate(readings) if readings else np.empty(0, int)
            if not np.isin(focus.cells, seen).any():
                refused["reads_no_ground"] += 1
                continue
            found.append(
                SurveyCandidate(
                    kind="ip",
                    focus_id=focus.focus_id,
                    orientation=words,
                    azimuth_deg=float(azimuth),
                    geometry=line,
                    block=None,
                    readings=readings,
                    amount=line.length / 1000.0,
                    unit="line km",
                    depth_m=settings.depth,
                )
            )
    return found, refused


def _piece_at(clipped, centre):
    """The piece of a clipped line nearest ``centre``, oriented as the line was."""

    from shapely.geometry import LineString, Point

    if clipped.is_empty:
        return None
    pieces = [g for g in getattr(clipped, "geoms", [clipped]) if g.geom_type == "LineString"]
    if not pieces:
        return None
    piece = min(pieces, key=lambda g: g.distance(Point(*centre)))
    return LineString(piece.coords)


def _block(focus: FocusRegion, columns_xy, cell: float, azimuth: float, margin: float, boundary):
    """The rectangle along ``azimuth`` over the ground's columns and ``margin``, clipped to the
    licence, with its along and across ranges."""

    from shapely.geometry import Polygon

    along, across = _axes(azimuth)
    half = cell / 2.0
    offsets = np.array([[-half, -half], [-half, half], [half, -half], [half, half]])
    corners = (columns_xy[focus.columns][:, None, :] + offsets[None]).reshape(-1, 2)
    a, c = (corners - focus.centroid) @ along, (corners - focus.centroid) @ across
    a0, a1, c0, c1 = a.min() - margin, a.max() + margin, c.min() - margin, c.max() + margin
    ring = [
        focus.centroid + p * along + q * across for p, q in ((a0, c0), (a1, c0), (a1, c1), (a0, c1))
    ]
    block = Polygon(ring)
    if boundary is not None:
        block = block.intersection(boundary)
    return block, (a0, a1, c0, c1)


def _inside(block, points: np.ndarray) -> np.ndarray:
    from shapely import contains_xy

    if block.is_empty or not len(points):
        return np.zeros(len(points), bool)
    return np.asarray(contains_xy(block, points[:, 0], points[:, 1]), bool)


def magnetic_candidates(
    focus: FocusRegion, model, ground: GridGround, settings: MagneticInfill, *, boundary
) -> tuple[list[SurveyCandidate], dict[str, int]]:
    """The magnetic infill over ``focus``: new walked lines midway between the old ones over a
    block of the ground and its margin, read in squares one old spacing on a side down to the
    infill's reach. None where the old spacing already resolves every source below the ground,
    the licence holds none of the block, or the block reads none of the ground's cells."""

    from shapely.geometry import LineString, MultiLineString

    refused = {"nothing_aliased": 0, "outside_licence": 0, "reads_no_ground": 0}
    if settings.reach <= 0:
        refused["nothing_aliased"] += 1
        return [], refused
    s = settings.line_spacing_m
    xy = ground.columns_xy
    block, (a0, a1, c0, c1) = _block(
        focus, xy, model.grid.cell, settings.line_azimuth_deg, settings.margin, boundary
    )
    if block.is_empty:
        refused["outside_licence"] += 1
        return [], refused
    along, across = _axes(settings.line_azimuth_deg)
    origin = (
        np.asarray(settings.line_origin, float)
        if settings.line_origin is not None
        else focus.centroid
    )
    phase = float((origin - focus.centroid) @ across)
    lines = []
    for k in range(math.floor((c0 - phase) / s) - 1, math.ceil((c1 - phase) / s) + 1):
        c = phase + (k + 0.5) * s
        if not c0 <= c <= c1:
            continue
        probe = LineString(
            [focus.centroid + a0 * along + c * across, focus.centroid + a1 * along + c * across]
        ).intersection(block)
        lines += [g for g in getattr(probe, "geoms", [probe]) if g.geom_type == "LineString"]
    inside = np.flatnonzero(_inside(block, xy))
    relative = xy[inside] - focus.centroid
    tile_a = np.floor((relative @ along - a0) / s).astype(int)
    tile_c = np.floor((relative @ across - c0) / s).astype(int)
    cells, owner = ground.cells_to(inside, np.full(len(inside), settings.reach))
    keys = tile_a[owner] * (int(math.ceil((c1 - c0) / s)) + 1) + tile_c[owner]
    readings = _group(cells, keys)
    if not lines or not np.isin(focus.cells, cells).any():
        refused["reads_no_ground"] += 1
        return [], refused
    geometry = MultiLineString([list(line.coords) for line in lines])
    return [
        SurveyCandidate(
            kind="magnetics",
            focus_id=focus.focus_id,
            orientation=(
                "midway between the walked lines"
                if settings.line_origin is not None
                else "midway between the walked lines (placed nominally; set in the field)"
            ),
            azimuth_deg=float(settings.line_azimuth_deg % 180.0),
            geometry=geometry,
            block=block,
            readings=readings,
            amount=geometry.length / 1000.0,
            unit="line km",
            depth_m=settings.reach,
        )
    ], refused


def soil_candidates(
    focus: FocusRegion, model, ground: GridGround, settings: SoilInfill, *, depth, boundary
) -> tuple[list[SurveyCandidate], dict[str, int]]:
    """The soil infill over ``focus``: new stations at the nodes of a grid of half the station
    spacing that no existing station holds, over a block of the ground and its margin, each
    reading its window's uppermost ground cells. None where the licence holds none of the block
    or no new station reads the ground's cells."""

    from shapely.geometry import MultiPoint

    from mining_pipeline.core.drilling.trench_design import reach_cells

    refused = {"outside_licence": 0, "reads_no_ground": 0}
    xy = ground.columns_xy
    block, (a0, a1, c0, c1) = _block(
        focus, xy, model.grid.cell, settings.grid_azimuth_deg, settings.margin, boundary
    )
    if block.is_empty:
        refused["outside_licence"] += 1
        return [], refused
    along, across = _axes(settings.grid_azimuth_deg)
    h = settings.station_spacing_m / 2.0
    origin = (
        np.asarray(settings.grid_origin, float)
        if settings.grid_origin is not None
        else focus.centroid
    )
    pa, pc = float((origin - focus.centroid) @ along), float((origin - focus.centroid) @ across)
    ia = np.arange(math.floor((a0 - pa) / h), math.ceil((a1 - pa) / h) + 1)
    ic = np.arange(math.floor((c0 - pc) / h), math.ceil((c1 - pc) / h) + 1)
    ga, gc = np.meshgrid(ia, ic, indexing="ij")
    new = ((ga % 2) != 0) | ((gc % 2) != 0)
    sa, sc = pa + ga[new] * h, pc + gc[new] * h
    stations = focus.centroid + sa[:, None] * along + sc[:, None] * across
    keep = _inside(block, stations)
    stations, sa, sc = stations[keep], sa[keep], sc[keep]
    reach = reach_cells(model, depth, settings.reach_m)
    relative = xy - focus.centroid
    ca, cc = relative @ along, relative @ across
    nz = model.grid.shape[2]
    readings, kept = [], []
    cell = model.grid.cell
    for k in range(len(stations)):
        # Half-open windows tile the ground: a column on the edge between two stations' windows
        # belongs to one of them.
        da, dc = ca - sa[k], cc - sc[k]
        window = np.flatnonzero(
            (da >= -h / 2.0 - 1e-9) & (da < h / 2.0 - 1e-9) & (dc >= -h / 2.0 - 1e-9)
            & (dc < h / 2.0 - 1e-9)
        )  # fmt: skip
        if not len(window):
            i = math.floor((stations[k, 0] - model.grid.origin[0]) / cell)
            j = math.floor((stations[k, 1] - model.grid.origin[1]) / cell)
            if not (0 <= i < model.grid.shape[0] and 0 <= j < model.grid.shape[1]):
                continue
            window = np.array([i * model.grid.shape[1] + j])
        cells = (window[:, None] * nz + np.arange(nz)[None, :]).ravel()
        cells = cells[reach[cells]]
        if len(cells):
            readings.append(np.sort(cells))
            kept.append(k)
    seen = np.concatenate(readings) if readings else np.empty(0, int)
    if not kept or not np.isin(focus.cells, seen).any():
        refused["reads_no_ground"] += 1
        return [], refused
    geometry = MultiPoint([tuple(p) for p in stations[kept]])
    return [
        SurveyCandidate(
            kind="soil",
            focus_id=focus.focus_id,
            orientation=(
                "between the existing stations"
                if settings.grid_origin is not None
                else "between the existing stations (placed nominally; set in the field)"
            ),
            azimuth_deg=float(settings.grid_azimuth_deg % 180.0),
            geometry=geometry,
            block=block,
            readings=readings,
            amount=float(len(kept)),
            unit="samples",
            depth_m=float(settings.reach_m),
        )
    ], refused
