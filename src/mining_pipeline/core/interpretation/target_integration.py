"""Final target integration: the Phase 10 v2 merit matrix over validated evidence.

Phase 04 asked where prospects might be, from historical maps. This module asks the final
question - which targets justify the next significant spend - by rescoring the same polygons
against what the campaign actually verified: laboratory assays, systematic soil geochemistry,
field mineralization and alteration observations, drone structure, and the QA/QC state of all
of it. The matrix weights come from the methodology and are fixed; what varies is only the
evidence, and every criterion that scores on absence says so in the data-gap column rather
than hiding behind a zero.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - typing only
    import geopandas as gpd
    import pandas as pd


def polygon_coverage(frame, geometry) -> float:
    """Fraction of one target covered by mapped polygonal geology."""

    if (
        frame is None
        or not len(frame)
        or geometry is None
        or geometry.is_empty
        or geometry.area <= 0
    ):
        return 0.0
    selected = frame[frame.geometry.intersects(geometry)]
    if selected.empty:
        return 0.0
    covered = selected.geometry.union_all().intersection(geometry).area
    return float(min(max(covered / geometry.area, 0.0), 1.0))


#: The governing Phase 10 schema. Phase 04 remains a geometry/hypothesis input; its desktop
#: points are never carried arithmetically into this matrix.
SCORE_SCHEMA_ID = "target-merit-v2.0"

#: The methodology's Phase 10 weighting. Fixed: a target is comparable to another target only
#: while it was scored under the same schema version.
WEIGHTS: dict[str, int] = {
    "geology": 15,
    "structure": 15,
    "alteration": 10,
    "geochemistry": 15,
    "assay": 15,
    "field_mineralization": 10,
    "geophysics": 10,
    "remote_sensing": 5,
    "regional_context": 5,
}

#: Phase 04's per-criterion maxima, used to rescale its desktop scores onto Phase 10 weights.
PHASE04_MAXIMA: dict[str, int] = {
    "score_geology": 20,
    "score_occurrence": 15,
    "score_geochem": 20,
    "score_rs": 15,
    "score_structure": 10,
    "score_access": 5,
    "score_confidence": 5,
}

#: Fraction of the geochemistry weight earned by the best soil anomaly class inside a target.
SOIL_CLASS_FRACTIONS: dict[str, float] = {
    "very_strong": 1.0,
    "strong": 0.8,
    "moderate": 0.55,
    "weak": 0.25,
    "background": 0.0,
}

REMOTE_SUPPORT_FRACTIONS: dict[str, float] = {
    "low": 0.4,
    "moderate": 0.7,
    "high": 1.0,
}

_LICENCE_CONTAINMENT_INSET_M = 0.001


def clip_targets_to_boundary(prospects: gpd.GeoDataFrame, boundary: gpd.GeoDataFrame | None):
    """Intersect contextual prospect polygons with the authorised licence area."""

    import geopandas as gpd
    from shapely import get_parts, make_valid
    from shapely.geometry import MultiPolygon, Polygon
    from shapely.ops import unary_union

    if boundary is None or boundary.empty:
        raise ValueError("the authoritative licence boundary is unavailable")
    aligned = boundary.to_crs(prospects.crs)
    boundary_union = unary_union([make_valid(value) for value in aligned.geometry])
    if boundary_union.is_empty:
        raise ValueError("the authoritative licence boundary is empty")
    containment_boundary = boundary_union.buffer(-_LICENCE_CONTAINMENT_INSET_M)
    if containment_boundary.is_empty:
        raise ValueError("the authoritative licence boundary collapses at millimetre precision")

    def polygonal(value):
        intersected = make_valid(value).intersection(containment_boundary)
        polygons = [
            part
            for part in get_parts(intersected)
            if isinstance(part, (Polygon, MultiPolygon)) and not part.is_empty
        ]
        return unary_union(polygons) if polygons else None

    clipped = prospects.copy()
    clipped.geometry = clipped.geometry.map(polygonal)
    clipped = clipped[
        clipped.geometry.notna() & ~clipped.geometry.is_empty & (clipped.geometry.area > 0)
    ].copy()
    if clipped.empty:
        raise ValueError("no Phase 04 prospect intersects the licence boundary")
    clipped["area_ha"] = clipped.geometry.area / 10_000.0
    return (
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            clipped, geometry="geometry", crs=prospects.crs
        ),
        boundary_union,
    )


def source_supports_target(item: dict[str, str], target) -> bool:
    """Return whether a consumed product contributes evidence to one target."""

    import pandas as pd

    def count(column: str) -> int:
        value = pd.to_numeric(pd.Series([target.get(column, 0)]), errors="coerce").iloc[0]
        return 0 if pd.isna(value) else int(value)

    support_kind = item.get("support_kind", "global")
    if support_kind == "global":
        return True
    if support_kind == "drone_structure":
        return count("drone_structure_lines") > 0
    if support_kind == "field_observation":
        return count("mineralized_observations") + count("alteration_observations") > 0
    if support_kind == "rock_sample":
        return count("samples_inside") > 0
    if support_kind == "rock_assay":
        return count("assayed_samples_inside") > 0
    if support_kind == "soil":
        return pd.notna(target.get("best_soil_class"))
    if support_kind == "geology":
        return count("geology_units_inside") > 0
    if support_kind == "structure":
        return count("structure_features_inside") > 0
    if support_kind == "regional_context":
        return count("regional_occurrences_inside") > 0
    if support_kind == "geophysics_non_scoring":
        return count("tmi_support_points") + count("ddip_support_cells") > 0
    if support_kind == "remote_sensing_support":
        return count("remote_support_anomalies") > 0
    return False


def rescaled(value: object, source_max: int, weight: int) -> float:
    """One Phase 04 criterion moved onto a Phase 10 weight, clamped to the weight."""

    import pandas as pd

    numeric = pd.to_numeric(pd.Series([value]), errors="coerce").iloc[0]
    if pd.isna(numeric) or source_max <= 0:
        return 0.0
    return float(min(max(numeric, 0.0) / source_max, 1.0) * weight)


def points_within(targets: gpd.GeoDataFrame, points: gpd.GeoDataFrame) -> list:
    """Per-target subset of a point layer; one entry per target row, in order."""

    subsets = []
    for target in targets.itertuples():
        if points is None or not len(points):
            subsets.append(points.iloc[:0] if points is not None else None)
            continue
        subsets.append(points[points.geometry.within(target.geometry)])
    return subsets


def soil_geochem_score(
    inside: gpd.GeoDataFrame | None, class_columns: tuple[str, ...]
) -> tuple[float, str | None]:
    """The geochemistry weight earned by the best validated soil class, and that class.

    A target the grid never reached earns nothing here - the caller decides what a coverage
    gap falls back to, because absence of data is not absence of anomaly.
    """

    from mining_pipeline.core.geochemistry import soil_grid

    if inside is None or not len(inside) or not class_columns:
        return 0.0, None
    ranks = inside[list(class_columns)].map(soil_grid.class_rank)
    best = int(ranks.max(axis=1).max()) if len(ranks) else -1
    if best < 0:
        return 0.0, None
    best_class = soil_grid.ANOMALY_CLASSES[best]
    return WEIGHTS["geochemistry"] * SOIL_CLASS_FRACTIONS.get(best_class, 0.0), best_class


def assay_thresholds(assays: pd.DataFrame, *, minimum_values: int = 20) -> pd.DataFrame:
    """Per-element p90/p95 over usable rock assay values.

    Censored rows are bounds and over-limit rows are floors; neither is a measurement, so
    neither enters the percentiles. Over-limit rows re-enter later as anomalies in their own
    right - a value the method could not contain is not evidence of background.
    """

    import numpy as np
    import pandas as pd

    usable = assays[~assays["censored"] & ~assays["over_limit"]].copy()
    usable["value_ppm"] = pd.to_numeric(usable["value_ppm"], errors="coerce")
    usable = usable.dropna(subset=["value_ppm"])
    rows = []
    for element, group in usable.groupby("element"):
        values = group["value_ppm"].to_numpy()
        ok = len(values) >= minimum_values
        rows.append(
            {
                "element": element,
                "n_values": len(values),
                "p90_ppm": float(np.percentile(values, 90)) if ok else None,
                "p95_ppm": float(np.percentile(values, 95)) if ok else None,
                "usable": ok,
            }
        )
    return pd.DataFrame(rows, columns=["element", "n_values", "p90_ppm", "p95_ppm", "usable"])


def flag_assay_anomalies(assays: pd.DataFrame, thresholds: pd.DataFrame) -> pd.DataFrame:
    """Per-sample assay standing: the strongest evidence any element gives that sample.

    Returns one row per sample with ``assay_standing`` in {"p95", "p90", "sampled"} and the
    elements that earned it. An over-limit result counts as p95 evidence when its floor already
    clears the p95 fence.
    """

    import pandas as pd

    fences = {
        row.element: (row.p90_ppm, row.p95_ppm) for row in thresholds.itertuples() if row.usable
    }
    rows = []
    for sample_id, group in assays.groupby("sample_id"):
        standing = "sampled"
        supporting: list[str] = []
        for record in group.itertuples():
            if record.element not in fences or record.censored:
                continue
            value = pd.to_numeric(pd.Series([record.value_ppm]), errors="coerce").iloc[0]
            if pd.isna(value):
                continue
            p90, p95 = fences[record.element]
            if value >= p95:
                if standing != "p95":
                    supporting = []
                standing = "p95"
                supporting.append(str(record.element))
            elif value >= p90 and standing != "p95":
                standing = "p90"
                supporting.append(str(record.element))
        rows.append(
            {
                "sample_id": sample_id,
                "assay_standing": standing,
                "anomalous_elements": ", ".join(dict.fromkeys(supporting)),
            }
        )
    return pd.DataFrame(rows, columns=["sample_id", "assay_standing", "anomalous_elements"])


def assay_score(inside: gpd.GeoDataFrame | None) -> tuple[float, str]:
    """The assay weight earned by the strongest-standing laboratory sample inside a target.

    Points require an actual assay standing: a rock point whose laboratory row never arrived -
    workbook missing, unreadable, or the id unmatched - earns nothing and says so, because
    "sampled and assayed" must never describe a sample nobody assayed.
    """

    import pandas as pd

    if inside is None or not len(inside):
        return 0.0, "no laboratory sample inside the target"
    if "assay_standing" not in inside.columns:
        return 0.0, "rock samples inside, but no laboratory assay data is bound"
    standings = set(inside["assay_standing"].dropna()) if len(inside) else set()
    standings.discard(pd.NA)
    if "p95" in standings:
        return float(WEIGHTS["assay"]), "sample(s) above the campaign p95"
    if "p90" in standings:
        return WEIGHTS["assay"] * (2.0 / 3.0), "sample(s) above the campaign p90"
    if "sampled" in standings:
        return WEIGHTS["assay"] * 0.2, "sampled and assayed; values sit in background"
    return 0.0, "rock samples inside, but none carries a laboratory assay row"


def presence_score(count: int, weight: int) -> float:
    """A presence-graded criterion: several observations beat one, one beats none."""

    if count >= 3:
        return float(weight)
    if count >= 1:
        return weight * 0.6
    return 0.0


def remote_support_score(inside: gpd.GeoDataFrame | None) -> tuple[float, str | None]:
    """Limited SUPPORT merit from the strongest target-specific spectral support class."""

    if inside is None or not len(inside) or "aster_support_class" not in inside.columns:
        return 0.0, None
    classes = inside["aster_support_class"].dropna().astype(str).str.strip().str.casefold()
    if classes.empty:
        return 0.0, None
    best = max(classes, key=lambda value: REMOTE_SUPPORT_FRACTIONS.get(value, 0.0))
    fraction = REMOTE_SUPPORT_FRACTIONS.get(best, 0.0)
    return WEIGHTS["remote_sensing"] * fraction, best.title() if fraction else None


def classify(total: float) -> str:
    if total >= 75:
        return "A"
    if total >= 50:
        return "B"
    if total >= 25:
        return "C"
    return "D"


def decide(
    total: float,
    evidence_count: int,
    confirmed: bool,
    *,
    minimum_coverage: bool = True,
    analytical_or_geophysical: bool = True,
    critical_contradiction: bool = False,
) -> str:
    """Apply the exhaustive ``target-merit-v2.0`` decision table.

    ``evidence_count`` is the independent DECISION-family count, not the number of positive
    criteria. Support-only data (including provisional geophysics) cannot satisfy a conjunct.
    """

    if not minimum_coverage:
        return "DATA_GAP"
    target_class = classify(total)
    if (
        target_class == "A"
        and evidence_count >= 3
        and confirmed
        and analytical_or_geophysical
        and not critical_contradiction
    ):
        return "GO"
    if target_class in {"A", "B"}:
        return "CONDITIONAL_GO"
    if target_class == "C":
        return "HOLD"
    return "NO_GO"


def confidence(independent_family_count: int, *, critical_qaqc_passed: bool) -> str:
    """Report confidence separately from merit, as required by the v2 methodology."""

    if independent_family_count >= 3 and critical_qaqc_passed:
        return "HIGH"
    if independent_family_count >= 2:
        return "MEDIUM"
    if independent_family_count == 1:
        return "LOW"
    return "NOT_EVALUABLE"


def decision_condition(
    decision: str,
    *,
    evidence_count: int,
    confirmed: bool,
    analytical_or_geophysical: bool,
) -> str:
    """Give every non-final advance decision an explicit condition to close."""

    if decision == "GO":
        return "all GO confirmation conditions are met"
    if decision == "DATA_GAP":
        return "close minimum geology, structure, and target-scale discriminating coverage"
    if decision == "HOLD":
        return "obtain the named discriminating dataset before expensive follow-up"
    if decision == "NO_GO":
        return "retain only if new evidence materially changes the tested hypothesis"
    missing = []
    if evidence_count < 3:
        missing.append("three independent decision families")
    if not confirmed:
        missing.append("direct ground confirmation")
    if not analytical_or_geophysical:
        missing.append("accepted analytical or production-geophysical support")
    return (
        "class B requires gap-closing follow-up" if not missing else "close " + ", ".join(missing)
    )


def recommended_work(row: pd.Series) -> tuple[str, ...]:
    """Work types a target's decision and evidence call for, per the methodology's ladder."""

    decision = str(row.get("decision"))
    kinds: list[str] = []
    if decision == "NO_GO":
        return ("NO_GO",)
    if decision == "DATA_GAP":
        return ("DATA_GAP_CLOSURE",)
    if decision == "HOLD":
        return ("DETAILED_MAPPING",)
    if bool(row.get("trench_candidate_inside")):
        kinds.append("TRENCH")
    if bool(row.get("corridor_open_inside")):
        kinds.append("INFILL_SOIL")
    if decision == "GO":
        kinds.extend(("IP_RESISTIVITY", "MAGNETICS"))
        if kinds.count("TRENCH"):
            kinds.append("SCOUT_DRILL_REVIEW")
    if decision == "CONDITIONAL_GO" and not float(row.get("alteration_score", 0.0)):
        kinds.append("DETAILED_MAPPING")
    return tuple(dict.fromkeys(kinds)) or ("DETAILED_MAPPING",)


def risk_rows(row: pd.Series) -> tuple[dict[str, str], ...]:
    """The target's residual risks, from what the evidence actually lacks."""

    risks: list[dict[str, str]] = []

    def add(kind: str, level: str, description: str, action: str) -> None:
        risks.append(
            {
                "target_id": str(row.get("target_id")),
                "risk_type": kind,
                "risk_level": level,
                "description": description,
                "required_action": action,
            }
        )

    if not int(row.get("assayed_samples_inside", row.get("samples_inside", 0)) or 0):
        add(
            "sparse_assay_data",
            "HIGH",
            "no laboratory-assayed sample falls inside the target",
            "rock-chip or channel sampling inside the polygon",
        )
    if row.get("best_soil_class") is None:
        add(
            "no_soil_coverage",
            "MEDIUM",
            "the systematic soil grid never reached this target",
            "extend or infill the soil grid over the polygon",
        )
    if not float(row.get("remote_sensing_score", 0.0)):
        add(
            "remote_sensing_unverified",
            "LOW",
            "no validated remote-sensing alteration anomaly covers the target (preprocessed "
            "scenes alone are support, not evidence)",
            "derive ASTER/Sentinel alteration anomalies from the preprocessed products and "
            "field-check them",
        )
    elif not bool(row.get("remote_sensing_qualified", False)):
        add(
            "remote_sensing_support_only",
            "LOW",
            "target-specific ASTER support is technically usable but remains a machine-derived "
            "surface indication, not qualified alteration decision evidence",
            "field-check the mapped ASTER support polygons and record the validation result",
        )
    if not float(row.get("alteration_score", 0.0)):
        add(
            "alteration_unmapped",
            "MEDIUM",
            "no alteration observation is recorded inside the target",
            "detailed alteration mapping traverse",
        )
    add(
        "no_trench_data",
        "MEDIUM",
        "no trench exposes the target's third dimension",
        "trench across the interpreted trend before any drill decision",
    )
    provisional_geophysics = int(row.get("tmi_support_points", 0) or 0) + int(
        row.get("ddip_support_cells", 0) or 0
    )
    if not float(row.get("geophysics_score", 0.0)) and provisional_geophysics:
        add(
            "provisional_geophysics",
            "MEDIUM",
            "delivered TMI/DDIP values cover the target but lack the acquisition, correction, "
            "inversion-fit, and uncertainty lineage required for production acceptance",
            "recover and validate the native survey and inversion records before target scoring",
        )
    elif not float(row.get("geophysics_score", 0.0)):
        add(
            "no_ground_geophysics",
            "LOW",
            "no usable IP/resistivity or magnetic coverage exists",
            "ground geophysics over advancing targets ahead of scout drilling",
        )
    return tuple(risks)
