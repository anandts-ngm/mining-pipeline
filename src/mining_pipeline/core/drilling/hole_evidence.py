"""Drilled evidence for target modelling: aligned collars, classified logs and composites.

The adapter reads the declared historical register, its map positions and the field-located
collars of its ordered collar sources, and any recent holes, and returns them in one canonical
form: each hole as a :class:`HolePosition` with its uncertainty and the source that placed it,
every logged interval with its class, and the composited analyses with their reliability. An
analysed interval that lies below the bottom of its hole is set aside before compositing and
listed with the reason. What is read and how it is weighted is declared in the specification;
nothing here names a project.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.logged_holes import (
    ClassRule,
    classify_text,
    sample_reliability,
)
from mining_pipeline.core.drilling.positions import HolePosition, control_matched_positions
from mining_pipeline.core.drilling.trajectories import DeviationModel
from mining_pipeline.core.spatial.control_correction import (
    PlanarCorrection,
    controls_to_judge,
    fit_planar_correction,
)
from mining_pipeline.strict_json import finite_or_none

__all__ = [
    "CollarSource",
    "CorePXRFSource",
    "HoleEvidence",
    "MapError",
    "class_rules",
    "collar_sources",
    "core_pxrf_sources",
    "map_error",
    "method_precedence",
    "preferred_analyses",
    "read_hole_evidence",
]

#: ``position_source`` of a historical hole no collar source located.
CORRECTED_MAP_POSITION = "corrected map position"
#: ``position_source`` of such a hole where no correction control measures the map's offset.
UNCORRECTED_MAP_POSITION = "uncorrected map position"


@dataclass(frozen=True)
class MapError:
    """The declared error of the digitised map, for where field-located holes cannot measure it.

    ``scatter_sd_m`` is how far, per axis, one hole's map position strays from the offset the
    whole map shares: the scatter leave-one-out measures where there are enough correction
    controls, declared for a correction fitted to too few. ``offset_sd_m`` is the uncertainty,
    per axis, of that shared offset where no control measures it at all. A map position used
    uncorrected carries both.
    """

    scatter_sd_m: float | None = None
    offset_sd_m: float | None = None
    basis: str = ""

    @property
    def uncorrected_sd_m(self) -> float:
        if self.scatter_sd_m is None or self.offset_sd_m is None:
            return math.nan
        return math.hypot(self.offset_sd_m, self.scatter_sd_m)

    def record(self) -> dict[str, Any] | None:
        if not self.basis:
            return None
        return {
            "scatter_sd_m": self.scatter_sd_m,
            "offset_sd_m": self.offset_sd_m,
            "basis": self.basis,
        }


_MAP_ERROR_LENGTHS = ("scatter_sd_m", "offset_sd_m")


def map_error(historical: dict[str, Any]) -> MapError:
    """The ``map_error`` a historical block declares: one or both lengths, and their basis."""

    declared = historical.get("map_error")
    if declared is None:
        return MapError()
    unknown = set(declared) - {*_MAP_ERROR_LENGTHS, "basis"}
    basis = str(declared.get("basis", "")).strip()
    if unknown or not basis or not set(_MAP_ERROR_LENGTHS) & set(declared):
        raise ValueError(
            "holes.historical.map_error declares scatter_sd_m, offset_sd_m or both, with its "
            f"basis; got {sorted(declared)}"
        )
    lengths = {key: _number(declared[key]) for key in _MAP_ERROR_LENGTHS if key in declared}
    for key, value in lengths.items():
        if not (math.isfinite(value) and value >= 0):
            raise ValueError(f"holes.historical.map_error.{key} must be a length")
    return MapError(**lengths, basis=basis)


@dataclass(frozen=True)
class CollarSource:
    """One declared layer of field-located historical collars.

    A row whose ``name_column`` matches ``name_pattern`` locates the hole the pattern's first
    group numbers. Its accuracy is the row's ``accuracy_column`` or, for a layer that records
    none, the declared ``accuracy_m``. ``excluded`` names holes (by hole id) this source must
    not place, each with the reason; such a hole falls through to the next source or, failing
    that, to its corrected map position.
    """

    label: str
    path: Any
    layer: str | None
    name_column: str
    name_pattern: str
    accuracy_column: str | None
    accuracy_m: float | None
    excluded: dict[str, str]


_COLLAR_SOURCE_KEYS = {
    "label",
    "path",
    "layer",
    "name_column",
    "name_pattern",
    "accuracy_column",
    "accuracy_m",
    "exclude",
    "basis",
}


def collar_sources(historical: dict[str, Any]) -> list[CollarSource]:
    """The ``field_controls`` of a historical block as ordered collar sources.

    ``field_controls`` is one source or a list of them, in order of authority: the first source
    that locates a hole places it. An empty list declares that no hole was located in the
    field. Each source takes ``path``, ``name_pattern``, either ``accuracy_column`` or
    ``accuracy_m``, and optionally ``layer``, ``name_column`` (default ``name``), ``label``
    (default the file and layer), ``exclude`` (hole id to reason) and ``basis``.
    """

    declared = historical["field_controls"]
    entries = [declared] if isinstance(declared, dict) else list(declared)
    sources = []
    for entry in entries:
        unknown = set(entry) - _COLLAR_SOURCE_KEYS
        if unknown or not {"path", "name_pattern"} <= set(entry):
            raise ValueError(
                f"a collar source takes path, name_pattern and {sorted(_COLLAR_SOURCE_KEYS)}; "
                f"got {sorted(entry)}"
            )
        if ("accuracy_column" in entry) == ("accuracy_m" in entry):
            raise ValueError(
                f"collar source {entry['path']}: declare either accuracy_column or accuracy_m"
            )
        accuracy = entry.get("accuracy_m")
        if accuracy is not None and not (math.isfinite(float(accuracy)) and float(accuracy) >= 0):
            raise ValueError(f"collar source {entry['path']}: accuracy_m must be a length")
        excluded = {
            str(hole): str(reason).strip() for hole, reason in entry.get("exclude", {}).items()
        }
        if any(not reason for reason in excluded.values()):
            raise ValueError(f"collar source {entry['path']}: every exclusion needs its reason")
        layer = entry.get("layer")
        label = entry.get("label") or Path(entry["path"]).name + (f":{layer}" if layer else "")
        sources.append(
            CollarSource(
                label=str(label),
                path=entry["path"],
                layer=layer,
                name_column=str(entry.get("name_column", "name")),
                name_pattern=str(entry["name_pattern"]),
                accuracy_column=entry.get("accuracy_column"),
                accuracy_m=None if accuracy is None else float(accuracy),
                excluded=excluded,
            )
        )
    labels = [source.label for source in sources]
    if len(set(labels)) != len(labels):
        raise ValueError(f"collar sources need distinct labels; got {labels}")
    return sources


def _field_fixes(
    sources: Sequence[CollarSource],
    *,
    read: Callable[[CollarSource], Any],
    prefix: str,
    map_positions: dict[str, tuple[float, float]],
) -> tuple[dict[str, tuple[float, float, float]], dict[str, str], list[dict[str, Any]]]:
    """Each located hole's fix from the first source that locates it.

    Returns the fixes (``hole -> (easting, northing, accuracy)``), the label of the source that
    placed each hole, and a record per source of the holes it placed, the holes an earlier
    source had already placed and the holes it was told not to place.
    """

    fixes: dict[str, tuple[float, float, float]] = {}
    placed_by: dict[str, str] = {}
    records = []
    for source in sources:
        frame = read(source)
        located, placed, superseded, excluded = set(), [], [], set()
        for row in frame.to_dict("records"):
            matched = re.fullmatch(
                source.name_pattern, str(row.get(source.name_column, "")).strip()
            )
            if not matched:
                continue
            hole = f"{prefix}{int(matched.group(1))}"
            if hole in source.excluded:
                excluded.add(hole)
                continue
            accuracy = _number(
                source.accuracy_m
                if source.accuracy_column is None
                else row.get(source.accuracy_column)
            )
            if hole not in map_positions or not math.isfinite(accuracy):
                continue
            if hole in located:
                raise ValueError(f"collar source {source.label} locates {hole} more than once")
            located.add(hole)
            if hole in fixes:
                superseded.append(hole)
                continue
            fixes[hole] = (float(row["geometry"].x), float(row["geometry"].y), accuracy)
            placed_by[hole] = source.label
            placed.append(hole)
        # An exclusion that matches nothing would silently do nothing, most likely because the
        # hole id is mistyped, so it stops the read instead.
        unmatched = sorted(set(source.excluded) - excluded)
        if unmatched:
            raise ValueError(
                f"collar source {source.label} excludes {unmatched}, which it does not locate"
            )
        records.append(
            {
                "source": source.label,
                "path": str(source.path),
                "layer": source.layer,
                "placed": sorted(placed),
                "superseded": sorted(superseded),
                "excluded": {hole: source.excluded[hole] for hole in sorted(excluded)},
            }
        )
    return fixes, placed_by, records


@dataclass(frozen=True)
class CorePXRFSource:
    """One declared core pXRF workbook of a recent hole.

    ``sheet`` names the sheet that holds the readings where it is not the first: a field team's
    consolidated workbook opens on a summary. ``depth_range_m`` keeps only readings from its
    first depth up to (not including) its second, so a workbook that repeats readings other
    listed files already hold can add just the core those files never read.
    """

    path: Any
    sheet: str | None = None
    depth_range_m: tuple[float, float] | None = None

    def keeps(self, depth: float) -> bool:
        if self.depth_range_m is None:
            return True
        start, end = self.depth_range_m
        return start <= depth < end


def core_pxrf_sources(recent: dict[str, Any]) -> list[CorePXRFSource]:
    """A recent hole's ``core_pxrf`` entries, each a path or an object.

    An object takes ``path`` and optionally ``sheet`` and ``depth_range_m`` (``[from, to]``).
    """

    sources = []
    for entry in recent.get("core_pxrf", []):
        if not isinstance(entry, dict):
            sources.append(CorePXRFSource(entry))
            continue
        unknown = set(entry) - {"path", "sheet", "depth_range_m"}
        if unknown or "path" not in entry:
            raise ValueError(
                f"{recent.get('hole_id')}: a core_pxrf object takes path, sheet and "
                f"depth_range_m; got {sorted(entry)}"
            )
        window = entry.get("depth_range_m")
        if window is not None:
            start, end = (float(value) for value in window)
            if not (math.isfinite(start) and math.isfinite(end) and start < end):
                raise ValueError(
                    f"{recent.get('hole_id')}: depth_range_m must run from a shallower to a "
                    f"deeper depth; got {window}"
                )
            window = (start, end)
        sources.append(CorePXRFSource(entry["path"], entry.get("sheet"), window))
    return sources


@dataclass
class HoleEvidence:
    """Every hole the calculation may use, in the form the evidence sources consume.

    ``records`` hold each hole's :class:`HolePosition` under ``position``, its ``role`` and, for
    a recent hole, its declaration under ``spec``. ``classes`` are logged intervals with their
    class index and full description; ``analyses`` are individual values and ``composites``
    their fixed-length composites, each with a reliability. Where a sample interval was analysed
    by several methods only the declared preferred one is composited (:func:`preferred_analyses`);
    ``composited`` marks the analyses that entered.

    A reading below detection is kept as a zero ``value`` with ``censored`` set and its
    ``detection_limit`` (in the value's unit) beside it. In a composite, ``censored`` is the
    share of the analysed length below detection and ``censored_bound`` that share times the
    limits, so the composite's true value lies between ``value`` and ``value + censored_bound``
    (unbounded above where a limit was not recorded).

    ``set_aside`` lists, one row per sample, the analysed intervals left out of ``analyses``
    before compositing, with the ``reason``: an interval that starts or ends below its hole's
    recorded depth cannot lie where its record says.
    """

    records: list[dict[str, Any]]
    holes: pd.DataFrame
    classes: pd.DataFrame
    analyses: pd.DataFrame
    composites: pd.DataFrame
    rules: tuple[ClassRule, ...]
    summary: dict[str, Any] = field(default_factory=dict)
    set_aside: pd.DataFrame = field(default_factory=pd.DataFrame)

    def positions(self) -> dict[str, HolePosition]:
        return {record["position"].hole_id: record["position"] for record in self.records}


def class_rules(items) -> tuple[ClassRule, ...]:
    """Declared loggable classes, in the order their tokens are checked."""

    return tuple(
        ClassRule(
            name=item["name"],
            tokens=tuple(item.get("tokens", ())),
            exclude=tuple(item.get("exclude", ())),
            map_codes=tuple(item.get("map_codes", ())),
        )
        for item in items
    )


def method_precedence(analysis: dict[str, Any]) -> tuple[str, ...]:
    """The declared order in which analytical methods are preferred, checked against the columns.

    ``analysis`` is the ``holes.historical.analyses`` block. An element read from columns of more
    than one method needs every one of them in ``method_precedence``: which analysis of a sample
    counts must be a declared choice, never the order the columns happen to be listed in.
    """

    precedence = tuple(analysis.get("method_precedence", ()))
    for element, rule in analysis["elements"].items():
        methods = {item["method"] for item in rule["columns"]}
        missing = sorted(methods - set(precedence))
        if len(methods) > 1 and missing:
            raise ValueError(
                f"{element} is analysed by {sorted(methods)}; declare their order in "
                f"holes.historical.analyses.method_precedence (missing {missing})"
            )
    return precedence


def preferred_analyses(analyses: pd.DataFrame, precedence) -> pd.DataFrame:
    """One analysis per hole, element, source and interval: that of the most preferred method.

    A sample interval analysed by several methods (a chemical and a spectral reading of one
    pulp) keeps the method earliest in ``precedence``; another method's value enters only where
    the preferred one gave none. Methods not in ``precedence`` come after those that are. Within
    one method the first analysis in input order is kept, and the result is sorted by depth with
    a stable sort, so the choice never depends on how a sort happens to order equal depths.
    """

    if analyses.empty:
        return analyses
    rank = {method: index for index, method in enumerate(precedence)}
    ranked = analyses.assign(_rank=analyses.method.map(rank).fillna(len(rank)).to_numpy(float))
    ranked = ranked.sort_values(
        ["hole_id", "element", "source", "from_m", "to_m", "_rank"], kind="stable"
    )
    return ranked.drop_duplicates(["hole_id", "element", "source", "from_m", "to_m"]).drop(
        columns="_rank"
    )


def _number(value) -> float:
    try:
        return float(value)
    except TypeError, ValueError:
        return float("nan")


def _map_correction(
    map_positions: dict[str, tuple[float, float]],
    field_positions: dict[str, tuple[float, float, float]],
    controls: list[str],
    *,
    model,
    scatter_sd_m: float | None,
) -> tuple[PlanarCorrection | None, dict[str, Any] | None, str]:
    """The map correction ``controls`` support, the record of its alternative, and why not.

    Nothing is fitted where every hole with a map position was located in the field, so no map
    position is used, or where no control measures the map's offset; the third value says
    which. Leave-one-out judges the correction where the controls allow, and a translation is
    also fitted from fewer, with the declared ``scatter_sd_m`` as its uncertainty. The other
    model is only compared, so it is fitted only where leave-one-out can judge it.
    """

    if set(map_positions) <= set(field_positions):
        return (
            None,
            None,
            "every historical hole with a map position was located in the field, so no map "
            "position needs correcting",
        )
    if not controls:
        return (
            None,
            None,
            "no correction control measures the map's offset, so map positions stand as drawn",
        )
    if model != "translation" and len(controls) < controls_to_judge(model):
        raise ValueError(
            f"holes.historical.correction_model {model} is judged by leave-one-out from at "
            f"least {controls_to_judge(model)} correction controls and {len(controls)} are "
            "located; declare a translation, which fewer controls can fix"
        )
    source = np.array([map_positions[hole] for hole in controls])
    target = np.array([field_positions[hole][:2] for hole in controls])
    correction = fit_planar_correction(source, target, model=model, scatter_sd_m=scatter_sd_m)
    other = "similarity" if correction.model == "translation" else "translation"
    if len(controls) < controls_to_judge(other):
        return (
            correction,
            {
                "model": other,
                "loo_rms_m": None,
                "reason": f"not fitted: leave-one-out judges a {other} from at least "
                f"{controls_to_judge(other)} correction controls and {len(controls)} are located",
            },
            "",
        )
    alternative = fit_planar_correction(source, target, model=other)
    return correction, {"model": other, "loo_rms_m": alternative.loo_rms_m}, ""


def _correction_record(
    correction: PlanarCorrection | None,
    alternative: dict[str, Any] | None,
    controls: list[str],
    excluded: dict[str, str],
    *,
    unfitted: str,
) -> dict[str, Any]:
    if correction is None:
        return {
            "model": None,
            "controls": len(controls),
            "control_holes": controls,
            "excluded_controls": excluded,
            "reason": unfitted,
        }
    record = {
        "model": correction.model,
        "parameters": correction.parameters,
        "controls": correction.controls,
        "control_holes": controls,
        "excluded_controls": excluded,
        "residual_rms_m": correction.residual_rms_m,
        "prediction_sd_m": correction.prediction_sd_m,
        "loo_rms_m": correction.loo_rms_m,
        "alternative": alternative,
        "basis": "field fixes of historical holes against their digitised map positions",
    }
    if not correction.judged:
        record["scatter_sd_m"] = correction.scatter_sd_m
        record["basis"] += (
            f"; {correction.controls} correction controls are too few for leave-one-out, "
            f"which needs {controls_to_judge(correction.model)}, so prediction_sd_m is the "
            "declared map scatter, or the controls' own where larger (scatter_sd_m), widened "
            "for the error of the fitted offset"
        )
    elif correction.rests_on_declaration:
        record["scatter_sd_m"] = correction.scatter_sd_m
        record["leave_one_out_sd_m"] = correction.loo_sd_m
        record["basis"] += (
            "; the declared map scatter (scatter_sd_m), widened for the error of an offset "
            f"averaged from {correction.controls} controls, exceeds the leave-one-out scatter "
            "(leave_one_out_sd_m) and sets prediction_sd_m where it does"
        )
    return cast(dict[str, Any], finite_or_none(record))


def _undeclared_map_error(holes: list[str], correction: PlanarCorrection | None) -> str:
    named = ", ".join(holes)
    if correction is None:
        return (
            f"{named} take their map positions uncorrected, because no correction control "
            "measures the map's offset; declare holes.historical.map_error with offset_sd_m, "
            "scatter_sd_m and their basis"
        )
    return (
        f"{named} take map positions corrected by the {correction.model} fitted to "
        f"{correction.controls} correction controls, too few for leave-one-out; declare "
        "holes.historical.map_error.scatter_sd_m with its basis"
    )


def _historical_placement(
    rows: list[dict[str, Any]],
    correction: PlanarCorrection | None,
    declared: MapError,
    *,
    unfitted: str,
) -> dict[str, Any]:
    """How the historical holes the run uses were placed: counts and one plain statement."""

    sources = [row["position_source"] for row in rows]
    corrected = sources.count(CORRECTED_MAP_POSITION)
    uncorrected = sources.count(UNCORRECTED_MAP_POSITION)
    fixed = len(sources) - corrected - uncorrected
    on_declaration = uncorrected > 0 or (
        corrected > 0 and correction is not None and correction.rests_on_declaration
    )
    if not sources:
        statement = "No historical hole lies in the extent."
    elif fixed == len(sources):
        statement = (
            f"All {fixed} historical holes in the extent stand at their field fixes, each with "
            "its stated accuracy combined with the site identification; no map position is "
            "used, so no map correction applies to them."
        )
    else:
        mapped = len(sources) - fixed
        statement = (
            f"Of the {len(sources)} historical holes in the extent, {fixed} stand at their "
            f"field fixes and {mapped}"
            if fixed
            else f"None of the {mapped} historical holes in the extent was found in the field; "
            f"all {mapped} stand"
        )
        if uncorrected:
            assert declared.scatter_sd_m is not None and declared.offset_sd_m is not None
            statement += (
                f" at their map positions uncorrected: {unfitted}. Their uncertainty is the "
                "declared map error, an offset of "
                f"{declared.offset_sd_m:g} m and a scatter of {declared.scatter_sd_m:g} m on "
                f"each axis, {declared.uncorrected_sd_m:.1f} m combined ({declared.basis})."
            )
        elif correction is not None and not correction.rests_on_declaration:
            sd_e, sd_n = correction.prediction_sd_m
            statement += (
                f" at map positions corrected by the {correction.model} fitted to "
                f"{correction.controls} correction controls, with its leave-one-out scatter of "
                f"{sd_e:.1f} m E and {sd_n:.1f} m N."
            )
        elif correction is not None and correction.loo_sd_m is not None:
            assert declared.scatter_sd_m is not None
            sd_e, sd_n = correction.prediction_sd_m
            loo_e, loo_n = correction.loo_sd_m
            raised = " and ".join(
                axis
                for axis, value, loo in zip(
                    "EN", correction.prediction_sd_m, correction.loo_sd_m, strict=True
                )
                if value > loo
            )
            statement += (
                f" at map positions corrected by the {correction.model} fitted to "
                f"{correction.controls} correction controls. Leave-one-out gives a scatter of "
                f"{loo_e:.1f} m E and {loo_n:.1f} m N, but the declared map scatter of "
                f"{declared.scatter_sd_m:g} m ({declared.basis}), widened because the offset "
                f"is the mean of {correction.controls} controls, is larger on {raised}, so "
                f"their uncertainty is {sd_e:.1f} m E and {sd_n:.1f} m N."
            )
        else:
            assert correction is not None and correction.scatter_sd_m is not None
            assert declared.scatter_sd_m is not None
            sd_e, sd_n = correction.prediction_sd_m
            raised = [
                f"{value:.1f} m {axis}"
                for axis, value in zip("EN", correction.scatter_sd_m, strict=True)
                if value > declared.scatter_sd_m
            ]
            if correction.controls == 1:
                own = "one control shows no scatter of its own"
            elif raised:
                own = f"the controls' own scatter raises it to {' and '.join(raised)}"
            else:
                own = "the controls' own scatter is no larger"
            statement += (
                f" at map positions corrected by the {correction.model} fitted to "
                f"{correction.controls} correction controls, too few for leave-one-out, "
                f"which needs {controls_to_judge(correction.model)}. Their uncertainty is the "
                f"declared map scatter of {declared.scatter_sd_m:g} m ({declared.basis}); "
                f"{own}; widened because the offset is the mean of {correction.controls} "
                f"controls, it is {sd_e:.1f} m E and {sd_n:.1f} m N."
            )
        shared_e, shared_n = (
            (declared.offset_sd_m, declared.offset_sd_m)
            if uncorrected
            else correction.shared_sd_m
            if correction is not None
            else (0.0, 0.0)
        )
        if shared_e or shared_n:
            statement += (
                f" Of that, {shared_e:.1f} m E and {shared_n:.1f} m N is the error of the map's "
                "offset, which they share: it is drawn once in every position draw and moves "
                "them together, so they keep the layout the map gives them."
            )
    return {
        "field_fixes": fixed,
        "corrected_map_positions": corrected,
        "uncorrected_map_positions": uncorrected,
        "declared_map_error": declared.record(),
        "declared_map_error_used": on_declaration,
        "statement": statement,
    }


def read_hole_evidence(
    spec: dict[str, Any],
    *,
    rules: Sequence[ClassRule],
    epsg: int,
    bounds: tuple[float, float, float, float],
    resolve: Callable[[Any], Path],
    notes: list[str],
) -> HoleEvidence:
    """Collar alignment, classified logs and composited analyses for every hole within ``bounds``.

    ``spec`` is the specification's ``holes`` block; ``resolve`` turns a declared path into a
    file. A field-located historical hole stands at its fix. Every other one takes its map
    position corrected by the field-located control holes, with the scatter of that correction
    as its position uncertainty: measured by leave-one-out where the controls allow it, the
    declared ``map_error`` scatter where they are too few, and, where no control measures the
    map's offset at all, the map position as drawn with the declared ``map_error`` offset and
    scatter. The summary's ``historical_placement`` says which, for the holes inside ``bounds``.
    """

    import geopandas as gpd

    from mining_pipeline.core.drilling.drillholes import beyond_recorded_depth, composites
    from mining_pipeline.core.drilling.normalization import read_register
    from mining_pipeline.core.drilling.register_readers import (
        hole_number,
        read_collar_sheet,
        read_depth_log,
        sample_depth,
    )

    historical = spec["historical"]
    holes_table, lithology, samples = read_register(
        resolve(historical["register_workbook"]), columns=historical.get("register_columns")
    )
    prefix = historical["hole_prefix"]

    map_positions: dict[str, tuple[float, float]] = {}
    map_depths: dict[str, float] = {}
    for source in historical["map_positions"]:
        frame = (
            pd.read_csv(resolve(source["path"]))
            if str(source["path"]).casefold().endswith(".csv")
            else gpd.read_file(resolve(source["path"]), layer=source.get("layer")).to_crs(epsg)
        )
        for row in frame.to_dict("records"):
            number = hole_number(row.get(source["id_column"]))
            if number is None:
                continue
            if "geometry" in row and row["geometry"] is not None:
                x, y = float(row["geometry"].x), float(row["geometry"].y)
            else:
                x, y = float(row.get("easting", np.nan)), float(row.get("northing", np.nan))
            hole = f"{prefix}{number}"
            # Sources are listed in order of authority: the first position found for a hole
            # stands, and a later source only fills holes the earlier ones never located.
            if math.isfinite(x) and math.isfinite(y) and hole not in map_positions:
                map_positions[hole] = (x, y)
                depth = _number(row.get(source.get("depth_column", "")))
                if math.isfinite(depth) and depth > 0:
                    map_depths[hole] = depth

    field_positions, placed_by, source_records = _field_fixes(
        collar_sources(historical),
        read=lambda source: gpd.read_file(resolve(source.path), layer=source.layer).to_crs(epsg),
        prefix=prefix,
        map_positions=map_positions,
    )
    # A hole whose own map position is known to be wrong still stands at its field fix, but
    # its map-to-field offset measures that one error rather than the map's georeference, so it
    # is left out of the correction every other hole's map position receives.
    not_controls = {
        str(hole): str(reason).strip()
        for hole, reason in historical.get("correction_exclusions", {}).items()
    }
    unlocated = sorted(set(not_controls) - set(field_positions))
    if unlocated or any(not reason for reason in not_controls.values()):
        raise ValueError(
            "holes.historical.correction_exclusions names field-located holes, each with its "
            f"reason; {unlocated or 'a reason is empty'}"
        )
    paired = sorted(set(field_positions) - set(not_controls))
    declared_error = map_error(historical)
    correction, alternative, unfitted = _map_correction(
        map_positions,
        field_positions,
        paired,
        model=historical.get("correction_model", "translation"),
        scatter_sd_m=declared_error.scatter_sd_m,
    )
    positions = control_matched_positions(
        map_positions,
        field_positions,
        correction,
        identification_sd_m=float(historical["identification_sd_m"]),
        sources=placed_by,
        offset_sd_m=_number(declared_error.offset_sd_m),
        scatter_sd_m=_number(declared_error.scatter_sd_m),
    )
    # Evidence is taken from the whole analysis grid, including ground just outside the
    # licence; only proposed collars are confined to the licence.
    x0, y0, x1, y1 = bounds
    depth_by_hole = {
        f"{prefix}{int(r.hole_number)}": float(r.depth_m)
        for r in holes_table.itertuples()
        if r.hole_number is not None and pd.notna(r.depth_m)
    }
    deviation_spec = historical["deviation"]
    deviation = DeviationModel(
        float(deviation_spec["sd_azimuth_deg_per_100m"]),
        float(deviation_spec["sd_dip_deg_per_100m"]),
    )
    unmapped_source = UNCORRECTED_MAP_POSITION if correction is None else CORRECTED_MAP_POSITION
    hole_rows, records, undeclared = [], [], []
    for hole, (x, y, sd_e, sd_n, basis, shared) in sorted(positions.items()):
        if not (x0 <= x <= x1 and y0 <= y <= y1):
            continue
        length = depth_by_hole.get(hole, map_depths.get(hole))
        if length is None:
            sample_ends = samples.loc[samples.hole_id == hole, "to_m"]
            length = float(sample_ends.max()) if len(sample_ends) else float("nan")
        if not (math.isfinite(length) and length > 0):
            notes.append(f"{hole}: located but no recorded depth; not used")
            continue
        # A map position's uncertainty that only a declaration could give is needed only for
        # the holes the run uses, so a hole outside the extent never asks for one.
        if not (math.isfinite(sd_e) and math.isfinite(sd_n)):
            undeclared.append(hole)
            continue
        position = HolePosition(
            hole,
            x,
            y,
            sd_e,
            sd_n,
            float(historical["elevation_sd_m"]),
            0.0,
            90.0,
            length,
            deviation,
            basis + "; trajectory unsurveyed, vertical with random-walk deviation",
            map_offset_sd_m=shared,
        )
        records.append({"position": position, "role": "historical"})
        hole_rows.append(
            {
                "hole_id": hole,
                "role": "historical",
                "easting": x,
                "northing": y,
                "sd_easting_m": sd_e,
                "sd_northing_m": sd_n,
                "map_easting": map_positions[hole][0],
                "map_northing": map_positions[hole][1],
                "field_controlled": hole in field_positions,
                "position_source": placed_by.get(hole, unmapped_source),
                "correction_control": hole in paired,
                "length_m": length,
                "position_basis": position.basis,
            }
        )
    if undeclared:
        raise ValueError(_undeclared_map_error(undeclared, correction))
    placement = _historical_placement(hole_rows, correction, declared_error, unfitted=unfitted)
    if placement["declared_map_error_used"]:
        notes.append(placement["statement"])

    for recent in spec.get("recent", []):
        collars = read_collar_sheet(resolve(recent["collar_workbook"]), recent["collar_sheet"])
        match = collars[collars.hole_id == recent["hole_id"]]
        if match.empty:
            raise ValueError(f"{recent['hole_id']} is absent from its collar sheet")
        row = match.iloc[0]
        # The collar sheets leave drilled depth blank while a hole is in progress, so the
        # specification states the length the logs and samples actually reach.
        length = float(recent["length_m"])
        dev = recent.get("deviation")
        position = HolePosition(
            recent["hole_id"],
            float(row.easting),
            float(row.northing),
            float(recent["position_sd_m"]),
            float(recent["position_sd_m"]),
            float(recent["elevation_sd_m"]),
            float(row.azimuth_deg),
            float(row.dip_deg),
            length,
            DeviationModel(float(dev["sd_azimuth_deg_per_100m"]), float(dev["sd_dip_deg_per_100m"]))
            if dev
            else None,
            recent["position_basis"],
        )
        records.append({"position": position, "role": recent.get("role", "recent"), "spec": recent})
        hole_rows.append(
            {
                "hole_id": recent["hole_id"],
                "role": recent.get("role", "recent"),
                "easting": position.easting,
                "northing": position.northing,
                "sd_easting_m": position.sd_easting_m,
                "sd_northing_m": position.sd_northing_m,
                "position_source": f"{Path(recent['collar_workbook']).name}:{recent['collar_sheet']}",
                "length_m": length,
                "position_basis": position.basis,
            }
        )
    holes = pd.DataFrame(hole_rows)
    included = {r["position"].hole_id for r in records}

    class_rows = []
    hist_lith = lithology[lithology.hole_id.isin(included)]
    for row in hist_lith.itertuples():
        index = classify_text(row.description, rules)
        class_rows.append(
            {
                "hole_id": row.hole_id,
                "from_m": row.from_m,
                "to_m": row.to_m,
                "class_index": index,
                "class_name": rules[index].name if index >= 0 else "unknown",
                "source": "historical log",
                "text": str(row.description) if pd.notna(row.description) else "",
            }
        )
    for record in records:
        recent = record.get("spec")
        if not recent or not recent.get("geology_log"):
            continue
        log = recent["geology_log"]
        table = read_depth_log(resolve(log["path"]), log["sheet"])
        text = [
            " ".join(str(row[name]) for name in log["text_columns"] if pd.notna(row[name]))
            for row in table.to_dict("records")
        ]
        for (start, end), words in zip(table[["from_m", "to_m"]].to_numpy(), text, strict=True):
            index = classify_text(words, rules)
            class_rows.append(
                {
                    "hole_id": recent["hole_id"],
                    "from_m": float(start),
                    "to_m": float(end),
                    "class_index": index,
                    "class_name": rules[index].name if index >= 0 else "unknown",
                    "source": recent.get("log_source", "recent log"),
                    "text": words,
                }
            )
    classes = pd.DataFrame(class_rows)

    analysis = historical["analyses"]
    precedence = method_precedence(analysis)
    readings = pd.DataFrame(
        _historical_analyses(samples[samples.hole_id.isin(included)], analysis)
        + _core_pxrf_analyses(records, resolve=resolve, notes=notes, sample_depth=sample_depth)
    )
    lengths = {record["position"].hole_id: record["position"].length_m for record in records}
    reasons = beyond_recorded_depth(
        readings, lengths, point_column="depth_m" if "depth_m" in readings else None
    )
    set_aside = _set_aside_samples(readings[reasons.ne("")], reasons, lengths)
    # Point readings are given the core they stand for only once those below the bottom of the
    # hole are gone, so no kept reading reaches halfway towards one that cannot be there.
    analyses = point_supported(
        readings[reasons.eq("")].reset_index(drop=True),
        {
            record["spec"]["hole_id"]: float(record["spec"]["pxrf_maximum_spacing_m"])
            for record in records
            if record.get("spec", {}).get("core_pxrf")
        },
    )
    preferred = preferred_analyses(analyses[analyses.reliability > 0], precedence)
    analyses = analyses.assign(composited=analyses.index.isin(preferred.index))
    length = float(analysis["composite_length_m"])
    composite_rows = []
    for (_hole, element, source), block in preferred.groupby(["hole_id", "element", "source"]):
        censored = block.censored.astype(bool)
        block = block.assign(
            censored=censored.astype(float),
            censored_bound=block.detection_limit.where(censored, 0.0),
        )
        table = composites(
            block,
            columns=["value", "reliability", "censored", "censored_bound"],
            length_m=length,
            minimum_coverage=float(analysis["minimum_coverage"]),
        )
        table = table[table.value.notna()]
        # A limit missing from part of a composite leaves its upper bound open, not lower.
        open_bound = table.censored_bound_coverage < table.value_coverage
        table = table.assign(censored_bound=table.censored_bound.where(~open_bound, np.nan)).drop(
            columns=["censored_coverage", "censored_bound_coverage"]
        )
        composite_rows.append(table.assign(element=element, source=source))
    composited = pd.concat(composite_rows, ignore_index=True) if composite_rows else pd.DataFrame()
    summary = {
        "correction": _correction_record(
            correction, alternative, paired, not_controls, unfitted=unfitted
        ),
        "historical_placement": placement,
        "collar_sources": source_records,
        "holes": len(holes),
        "historical_holes": int((holes.role == "historical").sum()),
        "logged_intervals": len(classes),
        "unclassified_intervals": int((classes.class_index < 0).sum()) if len(classes) else 0,
        "analyses": len(analyses),
        "withheld_analyses": int(analyses.flagged.sum()) if len(analyses) else 0,
        "superseded_analyses": int(len(analyses[analyses.reliability > 0]) - len(preferred)),
        "set_aside_analyses": int(reasons.ne("").sum()),
        "set_aside_samples": len(set_aside),
        "composites": len(composited),
    }
    return HoleEvidence(
        records=records,
        holes=holes,
        classes=classes,
        analyses=analyses,
        composites=composited,
        rules=tuple(rules),
        summary=summary,
        set_aside=set_aside,
    )


#: Columns of :attr:`HoleEvidence.set_aside`, one row per sample interval left out.
SET_ASIDE_COLUMNS = [
    "hole_id",
    "source",
    "sample_id",
    "from_m",
    "to_m",
    "depth_m",
    "hole_length_m",
    "elements",
    "analyses",
    "reason",
]


def _set_aside_samples(rows: pd.DataFrame, reasons: pd.Series, lengths) -> pd.DataFrame:
    """One row per sample interval set aside: its id, interval, hole depth, elements and reason."""

    if rows.empty:
        return pd.DataFrame(columns=SET_ASIDE_COLUMNS)
    rows = rows.assign(
        reason=reasons.loc[rows.index],
        depth_m=rows.get("depth_m", np.nan),
        sample_id=rows["sample_id"].astype(str),
    )
    keys = ["hole_id", "source", "sample_id", "from_m", "to_m", "depth_m", "reason"]
    table = (
        rows.groupby(keys, dropna=False, sort=False)
        .agg(
            elements=("element", lambda values: ", ".join(dict.fromkeys(values))),
            analyses=("element", "size"),
        )
        .reset_index()
    )
    table["hole_length_m"] = table.hole_id.map(lengths)
    return table[SET_ASIDE_COLUMNS]


def point_supported(analyses: pd.DataFrame, spacing_by_hole: dict[str, float]) -> pd.DataFrame:
    """Point readings given the stretch of core each stands for; interval rows unchanged.

    A row with a ``depth_m`` is a point reading. Within each hole and element it reaches
    halfway to its neighbouring readings, whichever file they come from, and no farther than
    the hole's declared widest reading spacing (:func:`~.drillholes.point_supports`).
    """

    from mining_pipeline.core.drilling.drillholes import point_supports

    if analyses.empty or "depth_m" not in analyses:
        return analyses
    analyses = analyses.copy()
    points = analyses[analyses.depth_m.notna()]
    for (hole, _element), block in points.groupby(["hole_id", "element"], sort=False):
        starts, ends = point_supports(
            block.depth_m.to_numpy(float), maximum_spacing_m=spacing_by_hole[str(hole)]
        )
        analyses.loc[block.index, "from_m"] = starts
        analyses.loc[block.index, "to_m"] = ends
    return analyses


def _historical_analyses(samples: pd.DataFrame, analysis: dict[str, Any]) -> list[dict]:
    """Historical values with their method weight and transcription verification."""

    tiers = analysis["verification_tiers"]
    rows = []
    for hole, block in samples.groupby("hole_id"):
        order = " ".join(str(v) for v in block.column_order.dropna().unique())
        for element, rule in analysis["elements"].items():
            columns = [c for c in rule["columns"] if c["column"] in block]
            if rule.get("requires_order_token") and not any(
                token in order for token in rule["requires_order_token"]
            ):
                continue
            # The register keeps one column per element. Where a hole's analysis order also names
            # a method the rule must not read (a spectral Ag, in per cent, beside a fire assay),
            # that one column may hold the other method's value, so the element is not read.
            if any(token in order for token in rule.get("excludes_order_token", ())):
                continue
            for item in columns:
                values = pd.to_numeric(block[item["column"]], errors="coerce") * float(
                    item.get("factor", 1.0)
                )
                for sample, value in zip(block.to_dict("records"), values, strict=True):
                    if not np.isfinite(value):
                        continue
                    note = str(sample.get("qa_note") or "")
                    checked_text = str(sample.get("checked") or "")
                    factor = float(tiers["default"])
                    flagged = any(token in note for token in tiers["withheld_tokens"])
                    for tier in tiers["notes"]:
                        if any(token in note for token in tier["tokens"]):
                            factor = min(factor, float(tier["factor"]))
                    checked = any(
                        token in checked_text or token in note for token in tiers["checked_tokens"]
                    )
                    reliability = sample_reliability(
                        float(item["method_weight"]) * (1.0 if checked else factor),
                        checked=True,
                        unchecked_factor=1.0,
                        flagged=flagged,
                    )
                    rows.append(
                        {
                            "hole_id": hole,
                            "sample_id": sample.get("sample_id"),
                            "from_m": sample.get("from_m"),
                            "to_m": sample.get("to_m"),
                            "element": element,
                            "value": float(value),
                            "unit": rule["unit"],
                            "method": item["method"],
                            "checked": checked,
                            "flagged": flagged,
                            "reliability": reliability,
                            "source": "historical analysis",
                            "censored": False,
                            "detection_limit": float("nan"),
                        }
                    )
    return rows


def _core_pxrf_analyses(records, *, resolve, notes, sample_depth) -> list[dict]:
    """Recent core screening readings at the depth written in each sample ID.

    The readings are points (``depth_m``); :func:`point_supported` later gives each the core it
    stands for, so files read at different spacings and re-reads of the same core tile the
    hole instead of overlapping.
    """

    from mining_pipeline.core.geochemistry.pxrf_readers import PXRFError, read_vanta_export

    rows = []
    for record in records:
        recent = record.get("spec")
        if not recent or not recent.get("core_pxrf"):
            continue
        if "pxrf_support_m" in recent:
            raise ValueError(
                f"{recent['hole_id']}: pxrf_support_m is replaced by pxrf_maximum_spacing_m, the "
                "widest spacing at which the core was read; each reading now stands for the core "
                "halfway to its neighbours"
            )
        hole_rows: list[dict] = []
        for source in core_pxrf_sources(recent):
            path = source.path
            try:
                export = read_vanta_export(resolve(path), sheet=source.sheet)
            except PXRFError as exc:
                notes.append(f"{recent['hole_id']} core pXRF {Path(path).name}: {exc}")
                continue
            readings = export.readings
            field_rows = readings[readings.control_kind.isin(["field", "unknown"])]
            depth = field_rows["sample_code"].map(sample_depth)
            belongs = (
                field_rows["sample_code"]
                .astype(str)
                .str.contains(recent["pxrf_id_token"], regex=False)
            )
            within = [pd.notna(value) and source.keeps(float(value)) for value in depth]
            keep = field_rows[belongs & np.array(within, dtype=bool)].assign(depth_m=depth)
            rock = recent.get("pxrf_rock_element")
            if rock:
                # Every rock carries this element above the instrument's limit, so a shot that
                # reads it below detection did not read core (a misfire or a shot into air)
                # and its other values are not grades either.
                read_rock = export.results[
                    (export.results.element == rock)
                    & ~export.results.missing.astype(bool)
                    & ~export.results.censored.astype(bool)
                ].reading_key
                misfired = keep[~keep.reading_key.isin(read_rock)]
                if len(misfired):
                    notes.append(
                        f"{recent['hole_id']} core pXRF {Path(path).name}: "
                        f"{len(misfired)} shot(s) without {rock} above detection left out at "
                        f"{', '.join(f'{d:g}' for d in misfired.depth_m)} m"
                    )
                keep = keep[keep.reading_key.isin(read_rock)]
            results = export.results.merge(
                keep[["reading_key", "depth_m", "sample_code"]], on="reading_key"
            )
            for element, rule in recent["pxrf_elements"].items():
                chosen = results[(results.element == element) & ~results.missing.astype(bool)]
                # A reading below detection is a measured low, kept as zero with its limit; a
                # missing channel was never measured and is dropped above.
                below = chosen.censored.astype(bool).to_numpy()
                values = np.where(
                    below,
                    0.0,
                    pd.to_numeric(chosen.concentration_ppm, errors="coerce").to_numpy(float),
                )
                limits = pd.to_numeric(chosen.detection_limit_ppm, errors="coerce").to_numpy(float)
                factor = float(rule.get("factor", 1.0))
                for sample_id, value, sample_at, censored, limit in zip(
                    chosen.sample_code.astype(str),
                    values,
                    chosen.depth_m.to_numpy(float),
                    below,
                    limits,
                    strict=True,
                ):
                    if not math.isfinite(value):
                        continue
                    hole_rows.append(
                        {
                            "hole_id": recent["hole_id"],
                            "sample_id": sample_id,
                            "source_file": Path(path).name,
                            "depth_m": sample_at,
                            "element": element,
                            "value": value * factor,
                            "unit": rule["unit"],
                            "method": "core pXRF screening",
                            "checked": False,
                            "flagged": False,
                            "reliability": float(rule["reliability"]),
                            "source": recent.get("pxrf_source", "recent core pXRF"),
                            "censored": bool(censored),
                            "detection_limit": limit * factor if censored else float("nan"),
                        }
                    )
        rows.extend(hole_rows)
    return rows
