"""Drilled evidence for target modelling: aligned collars, classified logs and composites.

The adapter reads the declared historical register, its map positions and the field-located
collars of its ordered collar sources, and any recent holes, and returns them in one canonical
form: each hole as a :class:`HolePosition` with its uncertainty and the source that placed it,
every logged interval with its class, and the composited analyses with their reliability. An
analysed interval that lies below the bottom of its hole is set aside before compositing and
listed with the reason. What is read and how it is weighted is declared in the specification;
nothing here names a project.

The holes of a ``drilling.database`` run take the same form (:func:`database_evidence`), so a
consumer reads a specification's historical holes and a database run's holes alike and can join
them (:func:`joined_evidence`).
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.values import as_float
from mining_pipeline.core.drilling.core_pxrf import (
    CorePXRF,
    CorePXRFSource,
    ScaleSpec,
    core_pxrf_sources,
    read_core_pxrf,
)
from mining_pipeline.core.drilling.logged_holes import (
    ClassRule,
    classify_text,
    sample_reliability,
)
from mining_pipeline.core.drilling.positions import (
    HolePosition,
    axis_lengths,
    control_matched_positions,
    named_axes,
    offset_name,
)
from mining_pipeline.core.drilling.trajectories import DeviationModel
from mining_pipeline.core.spatial.control_correction import (
    PlanarCorrection,
    controls_to_judge,
    fit_planar_correction,
)
from mining_pipeline.strict_json import finite_or_none

__all__ = [
    "DEPTHLESS_COLUMNS",
    "CollarSource",
    "CorePXRFSource",
    "HoleEvidence",
    "MapError",
    "censored_composites",
    "class_rules",
    "collar_sources",
    "composite_columns",
    "core_pxrf_analyses",
    "core_pxrf_sources",
    "database_evidence",
    "depthless_note",
    "joined_evidence",
    "map_error",
    "method_precedence",
    "no_hole_evidence",
    "preferred_analyses",
    "read_hole_evidence",
    "recent_log",
    "recent_position",
    "series_analyses",
]

#: What the holes stage records for a specification without a ``holes`` block.
NO_DRILLING = (
    "The specification declares no holes block, because no hole has been drilled in the area. "
    "No drilled interval calibrates or tests a source, so every source's reliability stands "
    "as declared, and nothing is held out."
)

#: Columns of :attr:`HoleEvidence.depthless`, one row per located hole with no recorded depth.
DEPTHLESS_COLUMNS = [
    "hole_id",
    "easting",
    "northing",
    "sd_easting_m",
    "sd_northing_m",
    "position_source",
    "position_basis",
]


def depthless_note(hole: str) -> str:
    """The note a reading makes of a historical hole it locates but has no depth of."""

    return f"{hole}: located but no recorded depth; not used"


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
    lengths = {key: as_float(declared[key]) for key in _MAP_ERROR_LENGTHS if key in declared}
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
            accuracy = as_float(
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


@dataclass
class HoleEvidence:
    """Every hole the calculation may use, in the form the evidence sources consume.

    ``records`` hold each hole's :class:`HolePosition` under ``position``, its ``role`` and, for
    a recent hole, its declaration under ``spec``. ``classes`` are logged intervals with their
    class index and full description; ``analyses`` are individual values and ``composites``
    their fixed-length composites, each with a reliability. Where a sample interval was analysed
    by several methods only the declared preferred one is composited (:func:`preferred_analyses`),
    and an interval that is not one, or overlaps another of its hole and element, is withheld
    (:func:`withheld_analyses`); ``composited`` marks the analyses that entered a composite's
    calculation, and no other.

    A reading below detection is kept as a zero ``value`` with ``censored`` set and its
    ``detection_limit`` (in the value's unit) beside it. In a composite, ``censored`` is the
    share of the analysed length below detection and ``censored_bound`` that share times the
    limits, so the composite's true value lies between ``value`` and ``value + censored_bound``
    (unbounded above where a limit was not recorded).

    ``set_aside`` lists, one row per sample, the analysed intervals left out, with the
    ``reason`` and the ``treatment``. :data:`SET_ASIDE` rows were taken out of ``analyses``
    before compositing: an interval that starts or ends below its hole's recorded depth cannot
    lie where its record says. :data:`WITHHELD` rows are still in ``analyses``, not composited.

    ``core_pxrf`` is the recent holes' core pXRF per instrument, the relation between the
    instruments and the one series per hole the analyses take their core pXRF from.

    ``depthless`` lists the historical holes located inside the bounds whose depth no register,
    map or sample records (:data:`DEPTHLESS_COLUMNS`). No calculation can use a hole of unknown
    length, so none is among ``records``; a view still marks where each was collared.
    """

    records: list[dict[str, Any]]
    holes: pd.DataFrame
    classes: pd.DataFrame
    analyses: pd.DataFrame
    composites: pd.DataFrame
    rules: tuple[ClassRule, ...]
    summary: dict[str, Any] = field(default_factory=dict)
    set_aside: pd.DataFrame = field(default_factory=pd.DataFrame)
    core_pxrf: CorePXRF | None = None
    depthless: pd.DataFrame = field(
        default_factory=lambda: pd.DataFrame(columns=list(DEPTHLESS_COLUMNS))
    )

    def positions(self) -> dict[str, HolePosition]:
        return {record["position"].hole_id: record["position"] for record in self.records}

    def only(self, holes: Collection[str]) -> HoleEvidence:
        """This evidence of ``holes`` alone: their records and their rows of every table.

        The summary keeps how the reading placed its holes (the map correction, the placement
        and the collar sources, which every hole it read shares) and counts what is kept.
        """

        keep = {str(hole) for hole in holes}

        def rows(frame: pd.DataFrame) -> pd.DataFrame:
            if "hole_id" not in frame:
                return frame
            return frame[frame["hole_id"].astype(str).isin(keep)].reset_index(drop=True)

        records = [record for record in self.records if record["position"].hole_id in keep]
        table = rows(self.holes)
        classes, analyses, composites = (
            rows(self.classes),
            rows(self.analyses),
            rows(self.composites),
        )
        placement = ("correction", "historical_placement", "collar_sources")
        return HoleEvidence(
            records=records,
            holes=table,
            classes=classes,
            analyses=analyses,
            composites=composites,
            rules=self.rules,
            summary={key: self.summary[key] for key in placement if key in self.summary}
            | _evidence_counts(table, classes, analyses, composites),
            set_aside=rows(self.set_aside),
            core_pxrf=self.core_pxrf,
            depthless=rows(self.depthless),
        )


def _evidence_counts(
    holes: pd.DataFrame, classes: pd.DataFrame, analyses: pd.DataFrame, composites: pd.DataFrame
) -> dict[str, int]:
    return {
        "holes": len(holes),
        "historical_holes": int((holes.role == "historical").sum()) if len(holes) else 0,
        "logged_intervals": len(classes),
        "unclassified_intervals": int((classes.class_index < 0).sum()) if len(classes) else 0,
        "analyses": len(analyses),
        "composites": len(composites),
    }


def joined_evidence(parts: Sequence[HoleEvidence]) -> HoleEvidence:
    """The holes of several readings as one evidence: each reading's records and tables in turn.

    A hole two readings hold is refused, since nothing says which reading it should keep, and so
    are readings whose logs were classed by different rules. ``summary`` counts the joined
    holes and keeps each reading's own under ``parts``; ``core_pxrf`` is the one reading's that
    carries one, and none where several do.
    """

    if not parts:
        raise ValueError("there is no hole evidence to join")
    named = [
        str(hole)
        for part in parts
        for hole in [*(r["position"].hole_id for r in part.records), *part.depthless.hole_id]
    ]
    twice = sorted({hole for hole in named if named.count(hole) > 1})
    if twice:
        raise ValueError(f"holes read twice, by two readings joined: {twice}")
    if any(part.rules != parts[0].rules for part in parts):
        raise ValueError("joined hole evidence must class every log by the same rules")

    def joined(name: str) -> pd.DataFrame:
        frames = [getattr(part, name) for part in parts]
        filled = [frame for frame in frames if len(frame)]
        return pd.concat(filled, ignore_index=True) if filled else frames[0]

    holes, classes = joined("holes"), joined("classes")
    analyses, composites = joined("analyses"), joined("composites")
    cores = [part.core_pxrf for part in parts if part.core_pxrf is not None]
    return HoleEvidence(
        records=[record for part in parts for record in part.records],
        holes=holes,
        classes=classes,
        analyses=analyses,
        composites=composites,
        rules=parts[0].rules,
        summary=_evidence_counts(holes, classes, analyses, composites)
        | {"parts": [part.summary for part in parts]},
        set_aside=joined("set_aside"),
        core_pxrf=cores[0] if len(cores) == 1 else None,
        depthless=joined("depthless"),
    )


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
    if correction.case == "too_few_controls":
        record["scatter_sd_m"] = correction.scatter_sd_m
        record["basis"] += (
            f"; {correction.controls} correction controls are too few for leave-one-out, "
            f"which needs {controls_to_judge(correction.model)}, so prediction_sd_m is the "
            "declared map scatter, or the controls' own where larger (scatter_sd_m), widened "
            "for the error of the fitted offset"
        )
    elif correction.case == "floored":
        record["scatter_sd_m"] = correction.scatter_sd_m
        record["leave_one_out_sd_m"] = correction.loo_sd_m
        record["basis"] += (
            f"; the declared map scatter (scatter_sd_m), widened for the error of the "
            f"{offset_name(correction)} averaged from {correction.controls} controls, exceeds "
            "the leave-one-out scatter (leave_one_out_sd_m) on "
            f"{named_axes(correction.declared_axes)} and sets prediction_sd_m there"
        )
    return cast(dict[str, Any], finite_or_none(record))


def _corrected_uncertainty(correction: PlanarCorrection, declared: MapError) -> str:
    """The end of the placement statement for holes at corrected map positions: what set
    their uncertainty, in the case :attr:`PlanarCorrection.case` names."""

    sd_e, sd_n = correction.prediction_sd_m
    if correction.case == "leave_one_out":
        return f", with its leave-one-out scatter of {sd_e:.1f} m E and {sd_n:.1f} m N."
    assert correction.declared_sd_m is not None
    scatter = f"declared map scatter of {correction.declared_sd_m:g} m ({declared.basis})"
    widened = (
        f"widened because the {offset_name(correction)} is the mean of {correction.controls} "
        "controls"
    )
    if correction.case == "floored":
        assert correction.loo_sd_m is not None
        loo_e, loo_n = correction.loo_sd_m
        text = (
            f". Leave-one-out gives a scatter of {loo_e:.1f} m E and {loo_n:.1f} m N, but the "
            f"{scatter}, {widened}, is larger on {named_axes(correction.declared_axes)}, so "
            f"their uncertainty is {sd_e:.1f} m E and {sd_n:.1f} m N."
        )
        if correction.model != "translation":
            text += (
                " The similarity's rotation and scale add error away from that centre, which "
                "only leave-one-out measures."
            )
        return text
    assert correction.scatter_sd_m is not None
    raised = [
        f"{value:.1f} m {axis}"
        for axis, value, up in zip(
            "EN", correction.scatter_sd_m, correction.raised_by_controls, strict=True
        )
        if up
    ]
    if correction.controls == 1:
        own = "one control shows no scatter of its own"
    elif raised:
        own = f"the controls' own scatter raises it to {' and '.join(raised)}"
    else:
        own = "the controls' own scatter is no larger"
    return (
        f", too few for leave-one-out, which needs {controls_to_judge(correction.model)}. "
        f"Their uncertainty is the {scatter}; {own}; {widened}, it is {sd_e:.1f} m E and "
        f"{sd_n:.1f} m N."
    )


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
            shared = (declared.offset_sd_m, declared.offset_sd_m)
        else:
            assert correction is not None
            statement += (
                f" at map positions corrected by the {correction.model} fitted to "
                f"{correction.controls} correction controls"
                + _corrected_uncertainty(correction, declared)
            )
            shared = correction.shared_sd_m
        if any(shared):
            statement += (
                f" Of that, {axis_lengths(shared)} is the error of the map's offset, which they "
                "share: it is drawn once in every position draw and moves them together, so "
                "they keep the layout the map gives them."
            )
    return {
        "field_fixes": fixed,
        "corrected_map_positions": corrected,
        "uncorrected_map_positions": uncorrected,
        "declared_map_error": declared.record(),
        "declared_map_error_used": on_declaration,
        "statement": statement,
    }


#: Columns of :attr:`HoleEvidence.holes`, one row per hole. A recent hole leaves the map
#: position and its correction empty.
HOLE_COLUMNS = [
    "hole_id",
    "role",
    "easting",
    "northing",
    "sd_easting_m",
    "sd_northing_m",
    "map_easting",
    "map_northing",
    "field_controlled",
    "position_source",
    "correction_control",
    "length_m",
    "position_basis",
]
#: Columns of :attr:`HoleEvidence.classes`, one row per logged interval.
CLASS_COLUMNS = ["hole_id", "from_m", "to_m", "class_index", "class_name", "source", "text"]
#: Columns every analysis carries: a historical one (:func:`_historical_analyses`) from the
#: start, a core pXRF reading (:func:`core_pxrf_analyses`, which adds its depth and conversion)
#: once :func:`point_supported` has given it its core.
READING_COLUMNS = [
    "hole_id",
    "sample_id",
    "from_m",
    "to_m",
    "element",
    "value",
    "unit",
    "method",
    "checked",
    "flagged",
    "reliability",
    "source",
    "censored",
    "detection_limit",
]


def _table(rows: list[dict[str, Any]], columns: Sequence[str]) -> pd.DataFrame:
    """``rows`` as a table of exactly ``columns``, which it keeps when there is no row, so a
    reader of an empty table finds the columns of a full one."""

    undeclared = sorted({key for row in rows for key in row} - set(columns))
    if undeclared:
        raise ValueError(f"table rows carry undeclared columns {undeclared}")
    return pd.DataFrame(rows, columns=list(columns))


def no_hole_evidence(rules: Sequence[ClassRule]) -> HoleEvidence:
    """The evidence of an area never drilled: no hole, log or analysis.

    Its tables carry the columns of a drilled area's, so every stage that reads them finds
    nothing rather than failing on a missing column.
    """

    return HoleEvidence(
        records=[],
        holes=_table([], HOLE_COLUMNS),
        classes=_table([], CLASS_COLUMNS),
        analyses=_table([], [*READING_COLUMNS, "composited"]),
        composites=pd.DataFrame(columns=composite_columns()),
        rules=tuple(rules),
        summary={
            "holes": 0,
            "historical_holes": 0,
            "logged_intervals": 0,
            "unclassified_intervals": 0,
            "analyses": 0,
            "composites": 0,
            "basis": NO_DRILLING,
        },
        set_aside=pd.DataFrame(columns=SET_ASIDE_COLUMNS),
    )


def _map_positions(
    historical: dict[str, Any], *, epsg: int, resolve: Callable[[Any], Path]
) -> tuple[dict[str, tuple[float, float]], dict[str, float]]:
    """Each historical hole's position on the declared maps (``map_positions``), and the depth a
    map records for it where it records a positive one."""

    import geopandas as gpd

    from mining_pipeline.core.drilling.register_readers import hole_number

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
                depth = as_float(row.get(source.get("depth_column", "")))
                if math.isfinite(depth) and depth > 0:
                    map_depths[hole] = depth
    return map_positions, map_depths


def _classified_logs(
    lithology: pd.DataFrame,
    records: list[dict[str, Any]],
    *,
    rules: Sequence[ClassRule],
    resolve: Callable[[Any], Path],
) -> pd.DataFrame:
    """Every logged interval with its description classed by ``rules``: the register's
    ``lithology`` of the historical holes used, then each recent hole's declared geology log."""

    class_rows = [
        _classed(row.hole_id, row.from_m, row.to_m, row.description, rules, "historical log")
        for row in lithology.itertuples()
    ]
    for record in records:
        recent = record.get("spec")
        if not recent or not recent.get("geology_log"):
            continue
        table = recent_log(recent, resolve)
        class_rows += [
            _classed(recent["hole_id"], start, end, words, rules, recent.get("log_source", RECENT))
            for start, end, words in table[["from_m", "to_m", "text"]].itertuples(index=False)
        ]
    return _table(class_rows, CLASS_COLUMNS)


#: The source of a recent hole's logged intervals that declares none.
RECENT = "recent log"


def _classed(hole, start, end, words, rules: Sequence[ClassRule], source: str) -> dict[str, Any]:
    """One logged interval of ``hole`` with its description classed by ``rules``."""

    text = str(words) if pd.notna(words) else ""
    index = classify_text(text, rules)
    return {
        "hole_id": hole,
        "from_m": float(start),
        "to_m": float(end),
        "class_index": index,
        "class_name": rules[index].name if index >= 0 else "unknown",
        "source": source,
        "text": text,
    }


def read_hole_evidence(
    spec: dict[str, Any] | None,
    *,
    rules: Sequence[ClassRule],
    epsg: int,
    bounds: tuple[float, float, float, float],
    resolve: Callable[[Any], Path],
    notes: list[str],
) -> HoleEvidence:
    """Collar alignment, classified logs and composited analyses for every hole within ``bounds``.

    ``spec`` is the specification's ``holes`` block, ``None`` for an area never drilled, which
    declares none (:func:`no_hole_evidence`); ``resolve`` turns a declared path into a
    file. A field-located historical hole stands at its fix. Every other one takes its map
    position corrected by the field-located control holes, with the scatter of that correction
    as its position uncertainty: measured by leave-one-out where the controls allow it, the
    declared ``map_error`` scatter where they are too few, and, where no control measures the
    map's offset at all, the map position as drawn with the declared ``map_error`` offset and
    scatter. The summary's ``historical_placement`` says which, for the holes inside ``bounds``.
    """

    import geopandas as gpd

    from mining_pipeline.core.drilling.normalization import read_register
    from mining_pipeline.core.drilling.register_readers import sample_depth

    if spec is None:
        notes.append(NO_DRILLING)
        return no_hole_evidence(rules)
    historical = spec["historical"]
    holes_table, lithology, samples = read_register(
        resolve(historical["register_workbook"]), columns=historical.get("register_columns")
    )
    prefix = historical["hole_prefix"]
    map_positions, map_depths = _map_positions(historical, epsg=epsg, resolve=resolve)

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
        offset_sd_m=as_float(declared_error.offset_sd_m),
        scatter_sd_m=as_float(declared_error.scatter_sd_m),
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
    hole_rows, records, undeclared, depthless = [], [], [], []
    for hole, (x, y, sd_e, sd_n, basis, shared) in sorted(positions.items()):
        if not (x0 <= x <= x1 and y0 <= y <= y1):
            continue
        length = depth_by_hole.get(hole, map_depths.get(hole))
        if length is None:
            sample_ends = samples.loc[samples.hole_id == hole, "to_m"]
            length = float(sample_ends.max()) if len(sample_ends) else float("nan")
        if not (math.isfinite(length) and length > 0):
            notes.append(depthless_note(hole))
            depthless.append(
                {
                    "hole_id": hole,
                    "easting": x,
                    "northing": y,
                    "sd_easting_m": sd_e,
                    "sd_northing_m": sd_n,
                    "position_source": placed_by.get(hole, unmapped_source),
                    "position_basis": basis,
                }
            )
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
        position, _ = recent_position(recent, resolve)
        length = position.length_m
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
    holes = _table(hole_rows, HOLE_COLUMNS)
    included = {r["position"].hole_id for r in records}
    classes = _classified_logs(
        lithology[lithology.hole_id.isin(included)], records, rules=rules, resolve=resolve
    )

    analysis = historical["analyses"]
    precedence = method_precedence(analysis)
    recents = [record["spec"] for record in records if record.get("spec")]
    scale = spec.get("core_pxrf_scale")
    core = read_core_pxrf(
        recents,
        resolve=resolve,
        notes=notes,
        sample_depth=sample_depth,
        scale=None if scale is None else ScaleSpec.model_validate(scale),
    )
    reading_rows = _historical_analyses(
        samples[samples.hole_id.isin(included)], analysis
    ) + core_pxrf_analyses(core, recents)
    readings = pd.DataFrame(reading_rows) if reading_rows else _table([], READING_COLUMNS)
    analyses, composited, set_aside, counts = _analysed(
        readings,
        {record["position"].hole_id: record["position"].length_m for record in records},
        {
            record["spec"]["hole_id"]: float(record["spec"]["pxrf_maximum_spacing_m"])
            for record in records
            if record.get("spec", {}).get("core_pxrf")
        },
        precedence=precedence,
        composite_length_m=float(analysis["composite_length_m"]),
        minimum_coverage=float(analysis["minimum_coverage"]),
    )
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
        **counts,
        "core_pxrf": core.summary(),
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
        core_pxrf=core,
        depthless=_table(depthless, DEPTHLESS_COLUMNS),
    )


def _analysed(
    readings: pd.DataFrame,
    lengths: Mapping[str, float],
    spacing: Mapping[str, float],
    *,
    precedence: Sequence[str],
    composite_length_m: float,
    minimum_coverage: float,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict[str, Any]]:
    """``readings`` (:data:`READING_COLUMNS`) as the holes' analyses: those below the bottom of
    their hole (``lengths``) set aside, point readings given the core they stand for (each hole's
    widest reading ``spacing``), one method kept per interval (``precedence``), those that cannot
    be composited withheld, and the rest composited.

    Returns the analyses, each marked ``composited`` where it entered a composite, the
    composites, the samples set aside and withheld (:data:`SET_ASIDE_COLUMNS`) and their counts.
    """

    from mining_pipeline.core.drilling.drillholes import beyond_recorded_depth

    reasons = beyond_recorded_depth(
        readings, dict(lengths), point_column="depth_m" if "depth_m" in readings else None
    )
    set_aside = _set_aside_samples(readings[reasons.ne("")], reasons, lengths, SET_ASIDE)
    # Point readings are given the core they stand for only once those below the bottom of the
    # hole are gone, so no kept reading reaches halfway towards one that cannot be there.
    analyses = point_supported(readings[reasons.eq("")].reset_index(drop=True), dict(spacing))
    preferred = preferred_analyses(analyses[analyses.reliability > 0], precedence)
    unfit = withheld_analyses(preferred)
    entering = preferred[unfit.eq("")]
    analyses = analyses.assign(composited=analyses.index.isin(entering.index))
    composited = censored_composites(
        entering, length_m=composite_length_m, minimum_coverage=minimum_coverage
    )
    withheld = _set_aside_samples(preferred[unfit.ne("")], unfit, lengths, WITHHELD)
    counts = {
        "analyses": len(analyses),
        "withheld_analyses": int(analyses.flagged.sum()) if len(analyses) else 0,
        "superseded_analyses": int(len(analyses[analyses.reliability > 0]) - len(preferred)),
        "set_aside_analyses": int(reasons.ne("").sum()),
        "set_aside_samples": len(set_aside),
        "withheld_interval_analyses": int(unfit.ne("").sum()),
        "withheld_intervals": withheld_counts(unfit),
        "composites": len(composited),
    }
    return analyses, composited, pd.concat([set_aside, withheld], ignore_index=True), counts


def database_evidence(
    collars: pd.DataFrame,
    logs: pd.DataFrame,
    series: pd.DataFrame,
    *,
    reference: str,
    spacing: Mapping[str, float],
    elements: Mapping[str, Mapping[str, Any]],
    source: str,
    rules: Sequence[ClassRule],
    composite_length_m: float,
    minimum_coverage: float,
) -> HoleEvidence:
    """The holes of a ``drilling.database`` run in the form :func:`read_hole_evidence` gives a
    specification's recent holes.

    ``collars`` is the run's collar table: each hole stands at its collar with the run's
    position and elevation uncertainty, along the straight trace the run draws (its azimuth, dip
    and length; no survey, so no deviation). ``logs`` are the geology intervals to class by
    ``rules`` (``hole_id``, ``from_m``, ``to_m`` and ``text``, as the run writes them): the caller
    passes only the logs it reads. ``series`` is the run's core pXRF on its ``reference`` scale,
    taken as :func:`core_pxrf_analyses` takes a specification's (``elements``: each element's
    unit, factor and reliability; ``source``: the analyses' source), each reading given its core
    by its hole's widest declared reading ``spacing`` and composited by ``composite_length_m``
    and ``minimum_coverage``, as the run composites them.
    """

    collars = collars.assign(hole_id=collars["hole_id"].astype(str))
    known = set(collars["hole_id"])
    for name, frame in (("readings", series), ("logs", logs)):
        stray = sorted(set(frame["hole_id"].astype(str)) - known) if len(frame) else []
        if stray:
            raise ValueError(f"the database run's {name} name holes it has no collar of: {stray}")
    records, hole_rows = [], []
    for row in collars.to_dict("records"):
        position = HolePosition(
            row["hole_id"],
            float(row["easting"]),
            float(row["northing"]),
            float(row["position_sd_m"]),
            float(row["position_sd_m"]),
            float(row["elevation_sd_m"]),
            float(row["azimuth_deg"]),
            float(row["dip_deg"]),
            float(row["length_m"]),
            None,
            str(row["position_basis"]),
        )
        records.append({"position": position, "role": "recent"})
        hole_rows.append(
            {
                "hole_id": position.hole_id,
                "role": "recent",
                "easting": position.easting,
                "northing": position.northing,
                "sd_easting_m": position.sd_easting_m,
                "sd_northing_m": position.sd_northing_m,
                "position_source": str(row.get("collar_source", "")),
                "length_m": position.length_m,
                "position_basis": position.basis,
            }
        )
    classes = _table(
        [
            _classed(str(hole), start, end, words, rules, RECENT)
            for hole, start, end, words in logs[["hole_id", "from_m", "to_m", "text"]].itertuples(
                index=False
            )
        ],
        CLASS_COLUMNS,
    )
    read = set(series["hole_id"].astype(str)) if len(series) else set()
    unspaced = sorted(read - set(spacing))
    if unspaced:
        raise ValueError(f"holes with core pXRF but no declared reading spacing: {unspaced}")
    rows = series_analyses(
        series,
        reference=reference,
        elements=dict.fromkeys(sorted(read), elements),
        sources=dict.fromkeys(sorted(read), source),
    )
    readings = pd.DataFrame(rows) if rows else _table([], READING_COLUMNS)
    analyses, composited, set_aside, counts = _analysed(
        readings,
        {record["position"].hole_id: record["position"].length_m for record in records},
        spacing,
        precedence=(),
        composite_length_m=composite_length_m,
        minimum_coverage=minimum_coverage,
    )
    holes = _table(hole_rows, HOLE_COLUMNS)
    return HoleEvidence(
        records=records,
        holes=holes,
        classes=classes,
        analyses=analyses,
        composites=composited,
        rules=tuple(rules),
        summary={
            "holes": len(holes),
            "historical_holes": 0,
            "logged_intervals": len(classes),
            "unclassified_intervals": int((classes.class_index < 0).sum()) if len(classes) else 0,
            **counts,
            "reference": reference,
        },
        set_aside=set_aside,
    )


def recent_position(recent: dict[str, Any], resolve: Callable[[Any], Path]):
    """A recent hole's declared position and its row of the collar sheet.

    The collar comes from the sheet; its uncertainty, length and basis from the declaration,
    because the collar sheets leave drilled depth blank while a hole is in progress, so the
    specification states the length the logs and samples actually reach. A declared
    ``trace_azimuth_deg`` replaces the sheet's azimuth where the sheet gives it in another
    reference than the grid (a plan's true azimuth), with its ``trace_azimuth_basis``; the
    sheet's own value stays on the returned row.
    """

    from mining_pipeline.core.drilling.register_readers import read_collar_sheet

    collars = read_collar_sheet(resolve(recent["collar_workbook"]), recent["collar_sheet"])
    match = collars[collars.hole_id == recent["hole_id"]]
    if match.empty:
        raise ValueError(f"{recent['hole_id']} is absent from its collar sheet")
    row = match.iloc[0]
    azimuth = float(row.azimuth_deg)
    if recent.get("trace_azimuth_deg") is not None:
        azimuth = float(recent["trace_azimuth_deg"])
        if not 0.0 <= azimuth < 360.0:
            raise ValueError(f"{recent['hole_id']}: trace_azimuth_deg must lie in [0, 360)")
        if not str(recent.get("trace_azimuth_basis", "")).strip():
            raise ValueError(
                f"{recent['hole_id']}: a trace azimuth replacing the collar sheet's needs its "
                "trace_azimuth_basis"
            )
    dev = recent.get("deviation")
    position = HolePosition(
        recent["hole_id"],
        float(row.easting),
        float(row.northing),
        float(recent["position_sd_m"]),
        float(recent["position_sd_m"]),
        float(recent["elevation_sd_m"]),
        azimuth,
        float(row.dip_deg),
        float(recent["length_m"]),
        DeviationModel(float(dev["sd_azimuth_deg_per_100m"]), float(dev["sd_dip_deg_per_100m"]))
        if dev
        else None,
        recent["position_basis"],
    )
    return position, row


def recent_log(recent: dict[str, Any], resolve: Callable[[Any], Path]) -> pd.DataFrame:
    """A recent hole's declared geology log, every column kept, with its ``text``: the
    declared ``text_columns`` joined.

    A hole whose log was not kept can be read from the sheet that copies it, the sampling sheet,
    whose core samples carry the log's code and description. ``select`` keeps the rows whose
    named columns hold one of the listed values (the core samples, not the field duplicates that
    repeat their depths), and ``merge_repeats`` joins touching rows of the same text into one
    interval, so the samples of one logged unit read as that unit.
    """

    from mining_pipeline.core.drilling.register_readers import read_depth_log

    log = recent["geology_log"]
    table = read_depth_log(resolve(log["path"]), log["sheet"])
    for column, values in log.get("select", {}).items():
        kept = table[column].astype("string").str.strip().isin([str(value) for value in values])
        table = table[kept.fillna(False).to_numpy(bool)]
    table = table.assign(
        text=[
            " ".join(str(row[name]).strip() for name in log["text_columns"] if pd.notna(row[name]))
            for row in table.to_dict("records")
        ]
    )
    if log.get("merge_repeats"):
        table = table.sort_values("from_m", kind="stable", ignore_index=True)
        touching = np.isclose(table.from_m, table.to_m.shift(), rtol=0.0, atol=1e-6)
        starts = (table.text != table.text.shift()).to_numpy() | ~touching
        groups = table.groupby(np.cumsum(starts), sort=False)
        table = groups.head(1).assign(
            to_m=groups.to_m.max().to_numpy(), merged_rows=groups.size().to_numpy()
        )
    return table.reset_index(drop=True)


def core_pxrf_analyses(core: CorePXRF, recents: Sequence[dict[str, Any]]) -> list[dict]:
    """The analyses each hole's ``pxrf_elements`` take from its core pXRF series.

    The series is the one :func:`~mining_pipeline.core.drilling.core_pxrf.read_core_pxrf`
    put on the reference instrument's scale. The readings are points (``depth_m``);
    :func:`point_supported` later gives each the core it stands for, so files read at
    different spacings and re-reads of the same core tile the hole instead of overlapping. A
    reading below detection is a measured low, kept as zero with its limit. A reading of
    another instrument converted to the reference's scale is its own method and carries its
    conversion's scatter (``conversion_log_sd``), which its composite turns into a range
    (:func:`censored_composites`). Every reading of the series is one ``series``, so it is drawn as
    one track whichever instrument read each depth.
    """

    declared = {str(recent["hole_id"]): recent for recent in recents if recent.get("core_pxrf")}
    return series_analyses(
        core.series,
        reference=core.reference,
        elements={hole: recent["pxrf_elements"] for hole, recent in declared.items()},
        sources={
            hole: recent.get("pxrf_source", "recent core pXRF") for hole, recent in declared.items()
        },
    )


def series_analyses(
    series: pd.DataFrame,
    *,
    reference: str | None,
    elements: Mapping[str, Mapping[str, Mapping[str, Any]]],
    sources: Mapping[str, str],
) -> list[dict]:
    """The analyses of a core pXRF series on the ``reference`` instrument's scale
    (``core_pxrf.CorePXRF.series``, or a database run's ``pXRF_Reference_Scale`` table): for each
    hole of ``elements``, the elements it declares (each with its ``unit``, the ``factor`` from
    ppm and the ``reliability``), with the hole's analysis ``sources``. Holes not in ``elements``
    are not read (:func:`core_pxrf_analyses`)."""

    wanted = {element for rules in elements.values() for element in rules}
    rows = []
    for row in series[series.element.isin(wanted)].to_dict("records"):
        hole = str(row["hole_id"])
        rule = elements.get(hole, {}).get(row["element"])
        if rule is None:
            continue
        factor = float(rule.get("factor", 1.0))
        censored = bool(row["censored"])
        value = 0.0 if censored else float(row["value_ppm"]) * factor
        if not math.isfinite(value):
            continue
        method = f"core pXRF {row['instrument']}"
        if bool(row["converted"]):
            method += f" on the {reference} scale"
        rows.append(
            {
                "hole_id": hole,
                "sample_id": row["sample_id"],
                "source_file": row["source_file"],
                # A point reading is given the core it stands for by :func:`point_supported`.
                "from_m": math.nan,
                "to_m": math.nan,
                "depth_m": float(row["depth_m"]),
                "element": row["element"],
                "value": value,
                "unit": rule["unit"],
                "method": method,
                "mode": row["mode"],
                "converted": bool(row["converted"]),
                "conversion_factor": float(row["conversion_factor"]),
                "conversion_log_sd": (
                    float(row["conversion_log_sd"]) if bool(row["converted"]) else 0.0
                ),
                "series": f"core pXRF on the {reference} scale",
                "checked": False,
                "flagged": False,
                "reliability": float(rule["reliability"]),
                "source": sources[hole],
                "censored": censored,
                "detection_limit": (
                    float(row["detection_limit_ppm"]) * factor if censored else float("nan")
                ),
            }
        )
    return rows


def censored_composites(
    analyses: pd.DataFrame,
    *,
    length_m: float,
    minimum_coverage: float,
    group: Sequence[str] = ("hole_id", "element", "source"),
    columns: Sequence[str] = ("value", "reliability"),
) -> pd.DataFrame:
    """Fixed-length composites of each ``group``, keeping the range readings below detection
    leave open.

    ``analyses`` hold interval rows (``from_m``, ``to_m``) with ``value``, ``censored`` and
    ``detection_limit``. A composite's ``censored`` is the share of its analysed length below
    detection and ``censored_bound`` that share times the limits, so its true value lies
    between ``value`` and ``value + censored_bound``; where part of it has no recorded limit
    the bound is left open (NaN).

    Analyses converted from another instrument's scale carry ``conversion_log_sd``, the scatter
    of their conversion, and are taken to lie within its central 90 %
    (:data:`CONVERSION_RANGE_SD` standard deviations of the log ratio either side). A composite of
    them then also carries ``conversion_below`` and ``conversion_above``, the length-weighted
    widening that range adds, so its true value lies between ``value - conversion_below`` and
    ``value + censored_bound + conversion_above`` (:func:`composite_range`).
    """

    from mining_pipeline.core.drilling.drillholes import composites

    converted = "conversion_log_sd" in analyses
    extra = ["conversion_below", "conversion_above"] if converted else []
    rows = []
    for keys, block in analyses.groupby(list(group)):
        censored = block.censored.astype(bool)
        block = block.assign(
            censored=censored.astype(float),
            censored_bound=block.detection_limit.where(censored, 0.0),
        )
        if converted:
            spread = 10 ** (CONVERSION_RANGE_SD * block.conversion_log_sd.fillna(0.0))
            high = block.value.where(~censored, block.detection_limit)
            block = block.assign(
                conversion_below=block.value * (1 - 1 / spread),
                conversion_above=high * (spread - 1),
            )
        table = composites(
            block,
            columns=[*columns, "censored", "censored_bound", *extra],
            length_m=length_m,
            minimum_coverage=minimum_coverage,
        )
        if table.empty:
            continue
        table = table[table.value.notna()]
        # A limit missing from part of a composite leaves its upper bound open, not lower.
        open_bound = table.censored_bound_coverage < table.value_coverage
        table = table.assign(censored_bound=table.censored_bound.where(~open_bound, np.nan)).drop(
            columns=[
                "censored_coverage",
                "censored_bound_coverage",
                *(f"{column}_coverage" for column in extra),
            ]
        )
        rows.append(table.assign(**dict(zip(group[1:], keys[1:], strict=True))))
    if not rows:
        return pd.DataFrame(columns=composite_columns(group, columns, converted=converted))
    return pd.concat(rows, ignore_index=True)


def composite_columns(
    group: Sequence[str] = ("hole_id", "element", "source"),
    columns: Sequence[str] = ("value", "reliability"),
    *,
    converted: bool = False,
) -> list[str]:
    """The columns of :func:`censored_composites`' table for the same ``group`` and
    ``columns``, which an empty table keeps."""

    extra = ["conversion_below", "conversion_above"] if converted else []
    averaged = [name for column in columns for name in (column, f"{column}_coverage")]
    return [group[0], "from_m", "to_m", *averaged, "censored", "censored_bound", *extra, *group[1:]]


#: A converted reading is taken to lie within this many standard deviations of its
#: conversion's log ratio either side of its value: the central 90 % of a normal scatter.
CONVERSION_RANGE_SD = 1.645


def composite_range(table: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """Each composite's lower and upper bound on its true value (:func:`censored_composites`).

    The upper bound is NaN where part of the composite is below a limit nobody recorded.
    """

    value = table.value.to_numpy(float)
    zero = np.zeros(len(table))

    def column(name: str) -> np.ndarray:
        return table[name].to_numpy(float) if name in table else zero

    below = np.nan_to_num(column("conversion_below"))
    above = np.nan_to_num(column("conversion_above"))
    return value - below, value + column("censored_bound") + above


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
    "treatment",
]
#: The two ways an analysis is left out (``treatment``): set aside before compositing, so it is
#: not among the analyses at all, or kept among them but withheld from the composites.
SET_ASIDE = "set aside"
WITHHELD = "withheld from composites"


def withheld_analyses(analyses: pd.DataFrame) -> pd.Series:
    """Why each analysis cannot enter a composite, or an empty string where it does.

    The compositing judges intervals within one hole, element and source
    (:func:`censored_composites`, ``drillholes.withheld_intervals``), so two elements of one
    sample never overlap each other, while two samples of one element that overlap are both
    withheld.
    """

    from mining_pipeline.core.drilling.drillholes import withheld_intervals

    reasons = pd.Series("", index=analyses.index, dtype=object)
    for _, block in analyses.groupby(["hole_id", "element", "source"], sort=False, dropna=False):
        reasons.loc[block.index] = withheld_intervals(block)
    return reasons


def withheld_counts(reasons: pd.Series) -> dict[str, int]:
    """How many analyses each kind of reason of :func:`withheld_analyses` withholds."""

    kinds = reasons[reasons.ne("")].str.split(":").str[0]
    return {str(kind): int(count) for kind, count in kinds.value_counts().sort_index().items()}


def _set_aside_samples(
    rows: pd.DataFrame, reasons: pd.Series, lengths, treatment: str
) -> pd.DataFrame:
    """One row per sample interval left out: its id, interval, hole depth, elements, reason and
    ``treatment``."""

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
    return table.assign(treatment=treatment)[SET_ASIDE_COLUMNS]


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
