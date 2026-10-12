"""The drill-target reports: one for the licence, one for each area.

Reads the target-geometry document `write_target_table` wrote and renders it, so nothing is
re-derived here and the licence report and the area reports cannot disagree about a number.

A body belongs to the area whose ground its inversion block sits on. That mapping is a fact
about the licence, not about the code, so it arrives as ``AreaFacts`` from the project config.
Bounding boxes were tried first and were wrong: they overlapped, so a body in shared ground
was claimed by two areas and 26 bodies reported as 35.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

from mining_pipeline.core.magnetics.anomalies import INTERPRETATION_CAVEAT
from mining_pipeline.products.scientific_report import ip_coverage_lines

__all__ = ["AreaFacts", "write_target_facts"]

log = logging.getLogger(__name__)

CAMPAIGN_DATA_SUFFIX = "_Phase11_Magnetic_Campaign_Data_v01.gpkg"
PICKS_SUFFIX = "_Phase11_Magnetic_Anomaly_Picks_v01.csv"


@dataclass(frozen=True)
class AreaFacts:
    """Which ground belongs to which area - the licence's own knowledge, supplied not inferred.

    ``areas`` is ``(slug, display name)`` in report order. ``block_area`` names the area that
    owns each inversion block's bodies, keyed by the block's short id (``B01``). ``line_area``
    does the same for each IP line. ``coverage_area`` keys every coverage block in the campaign
    data (``MAG-B01``, ``GROUND-B02`` ...) so an anomaly pick can be placed by where it sits
    rather than by the label it carries - the licence campaign labels every walked pick
    ``GROUND`` and that one label spans two areas.

    ``own_campaigns`` names areas that flew or walked their own campaign: every pick in such a
    campaign's file is that area's whatever its block is called.
    """

    areas: tuple[tuple[str, str], ...]
    block_area: dict[str, str]
    line_area: dict[str, str] = field(default_factory=dict)
    coverage_area: dict[str, str] = field(default_factory=dict)
    own_campaigns: dict[str, Path] = field(default_factory=dict)
    #: A pick sits on a line, and a line's buffered coverage polygon is a corridor; this is the
    #: slack that lets a pick just outside one still be claimed by it.
    pick_tolerance_m: float = 300.0


def body_area(row: dict, facts: AreaFacts) -> str | None:
    """The area a body belongs to, from the block its target id names."""

    target = str(row.get("target_id") or "")
    return facts.block_area.get(target.split("-", 1)[0])


def zone_area(row: dict, facts: AreaFacts) -> str | None:
    return facts.line_area.get(str(row.get("line_id") or ""))


def coverage_polygons(campaign: Path, *, data_prefix: str, tolerance_m: float) -> dict:
    """Every block's coverage polygon from one campaign, buffered by the pick tolerance."""

    import geopandas as gpd

    found: dict[str, object] = {}
    package = campaign / f"{data_prefix}{CAMPAIGN_DATA_SUFFIX}"
    if not package.is_file():
        return found
    for layer in ("survey_coverage", "ground_magnetic_coverage"):
        try:
            frame = gpd.read_file(package, layer=layer)
        except Exception:  # noqa: BLE001 - an absent layer is a fact, not a failure
            continue
        for _, row in frame.iterrows():
            if row.geometry is not None and not row.geometry.is_empty:
                found[str(row["block_id"])] = row.geometry.buffer(tolerance_m)
    return found


def place_picks(records: list[dict], polygons: dict, facts: AreaFacts) -> dict[str, list[dict]]:
    """File each pick under the area whose coverage block covers where it sits.

    Overlapping blocks of one area agree; blocks of two areas do not, and a pick counted twice
    is the fault the body assignment already had to fix - so the first area by name wins and
    the pick is filed once.
    """

    from shapely.geometry import Point

    by_area: dict[str, list[dict]] = {slug: [] for slug, _name in facts.areas}
    for record in records:
        point = Point(float(record["easting_m"]), float(record["northing_m"]))
        covering = {
            facts.coverage_area[name]
            for name, polygon in polygons.items()
            if name in facts.coverage_area and polygon.covers(point)
        }
        if covering:
            by_area.setdefault(sorted(covering)[0], []).append(record)
    return by_area


def _pick_areas(deliverables: Path, facts: AreaFacts, *, data_prefix: str) -> dict:
    import pandas as pd

    by_area: dict[str, list[dict]] = {slug: [] for slug, _name in facts.areas}
    licence_picks = deliverables / f"{data_prefix}{PICKS_SUFFIX}"
    if licence_picks.is_file():
        polygons = coverage_polygons(
            deliverables, data_prefix=data_prefix, tolerance_m=facts.pick_tolerance_m
        )
        placed = place_picks(pd.read_csv(licence_picks).to_dict("records"), polygons, facts)
        for slug, rows in placed.items():
            by_area.setdefault(slug, []).extend(rows)
    # An area's own campaign is its own survey of its own ground, so every pick in that file
    # is the area's whatever its block is called; only the shared campaign has to be placed.
    for slug, campaign in facts.own_campaigns.items():
        path = Path(campaign) / f"{data_prefix}{PICKS_SUFFIX}"
        if path.is_file():
            by_area.setdefault(slug, []).extend(pd.read_csv(path).to_dict("records"))
    return by_area


def summary_lines(
    bodies, zones, overlaps, *, scope: str, ip_processing: dict | None = None
) -> list[str]:
    lines = [
        f"{scope}: {len(bodies)} interpreted 3-D body(ies), {len(zones)} IP chargeable zone(s), "
        f"{len(overlaps)} place(s) where a body and a zone describe the same ground."
    ]
    if overlaps:
        independent = sum(
            row.get("decision_use") == "eligible" and row.get("independent_corroboration") is True
            for row in overlaps
        )
        consistency = sum(
            row.get("decision_use") == "eligible"
            and row.get("acquisition_relationship") == "same_acquisition_consistency"
            for row in overlaps
        )
        excluded = sum(row.get("decision_use") != "eligible" for row in overlaps)
        lines.append(
            f"Overlaps: {independent} qualified independent acquisition agreement(s), "
            f"{consistency} same-acquisition consistency intersection(s), "
            f"{excluded} diagnostic or unassessed intersection(s). Geometric overlap alone "
            "is not decision corroboration."
        )
    # The headline numbers come from bodies a decision may use; a failed model's blob is
    # counted below as diagnostic rather than quoted as the licence's largest target.
    usable = [b for b in bodies if b.get("decision_use") == "eligible"]
    if usable:
        deepest = max(
            (b for b in usable if isinstance(b.get("depth_to_bottom_m"), int | float)),
            key=lambda b: float(b["depth_to_bottom_m"]),
            default=None,
        )
        largest = max(usable, key=lambda b: float(b.get("volume_m3") or 0.0))
        lines.append(
            f"Largest body {largest.get('target_id')} at "
            f"{float(largest.get('volume_m3') or 0.0) / 1e6:,.2f} Mm3; "
            + (
                f"deepest interpreted base {float(deepest['depth_to_bottom_m']):,.0f} m below "
                "ground."
                if deepest is not None
                else "no depth below ground could be established."
            )
        )
    lines.extend(ip_coverage_lines(ip_processing))
    diagnostic = [row for row in (*bodies, *zones) if row.get("decision_use") == "diagnostic_only"]
    if diagnostic:
        lines.append(
            f"{len(diagnostic)} target(s) marked * come from an inversion that missed its fit "
            "target, lost its requested depth of investigation, or records no fit result. They "
            "are drawn for diagnosis and are not drill targets."
        )
    return lines


def _ip_processing_scope(
    document: dict, facts: AreaFacts, *, slug: str | None = None, body_ids=None
):
    processing = document.get("ip_processing")
    if not isinstance(processing, dict):
        return None
    configured = {
        identifier for identifier, area in facts.line_area.items() if slug is None or area == slug
    }
    coverage = [
        record
        for record in processing.get("body_coverage", [])
        if body_ids is None or record.get("volume_target_id") in body_ids
    ]
    intersecting = {
        record.get("line_id")
        for record in coverage
        if int(record.get("model_cells_inside_body") or 0) > 0
    }
    lines = [
        dict(record)
        for record in processing.get("lines", [])
        if slug is None or record.get("line_id") in configured | intersecting
    ]
    present = {record.get("line_id") for record in lines}
    for identifier in sorted(configured - present):
        lines.append({"line_id": identifier, "processing_status": "unavailable"})
    return {**processing, "lines": lines, "body_coverage": coverage}


def _ip_source_basis(processing: dict | None) -> list[str]:
    return [
        f"IP line {line.get('line_id')} source {source.get('path')}; SHA256 {source.get('sha256')}."
        for line in (processing or {}).get("lines", [])
        for source in line.get("source_files", [])
    ]


def _basis(document: dict) -> list[str]:
    mask = document.get("interpretable_model_mask", {})
    basis = [
        f"{key}: level {facts.get('level'):.5g}, bracketed at {facts.get('bracket')}; "
        f"{facts.get('octree_cells_interpretable'):,} of {facts.get('octree_cells_finite'):,} "
        f"mesh cells interpretable (sensitivity >= p{mask.get('sensitivity_percentile')}, "
        + (
            f"DOI <= {facts.get('doi_threshold')}"
            if facts.get("doi_applied", True)
            else "no DOI mask"
        )
        + f", 0-{facts.get('depth_core_m'):g} m depth core)."
        for key, facts in sorted(document.get("per_model", {}).items())
    ]
    basis.append(mask.get("why", ""))
    basis.append(document.get("doi_constrained_fraction_note", ""))
    return [line for line in basis if line]


def write_target_facts(
    geometry_document: Path,
    deliverables: Path,
    output_dir: Path,
    *,
    facts: AreaFacts,
    data_prefix: str,
    project_title: str,
    licence_name: str,
) -> Path:
    """Write qualified area summaries from one existing target-geometry result."""
    from mining_pipeline.core.datasets.fingerprints import sha256_file

    document = json.loads(Path(geometry_document).read_text(encoding="utf-8"))
    bodies = list(document.get("bodies", []))
    zones = list(document.get("ip_zones", []))
    overlaps = list(document.get("overlaps", []))
    unassigned = [row.get("target_id") for row in bodies if body_area(row, facts) is None]
    if unassigned:
        raise ValueError(f"Bodies belong to no configured inversion-block area: {unassigned}")
    picks = _pick_areas(Path(deliverables), facts, data_prefix=data_prefix)
    records = []
    for slug, name in ((None, licence_name), *facts.areas):
        selected = (
            bodies if slug is None else [row for row in bodies if body_area(row, facts) == slug]
        )
        ids = {row.get("target_id") for row in selected}
        selected_zones = (
            zones if slug is None else [row for row in zones if zone_area(row, facts) == slug]
        )
        selected_overlaps = [row for row in overlaps if row.get("volume_target_id") in ids]
        processing = _ip_processing_scope(document, facts, slug=slug, body_ids=ids)
        area_picks = (
            [row for values in picks.values() for row in values]
            if slug is None
            else picks.get(slug, [])
        )
        records.append(
            {
                "area": name,
                "body_ids": sorted(ids),
                "ip_zone_ids": [row.get("target_id") for row in selected_zones],
                "overlaps": selected_overlaps,
                "anomaly_picks": area_picks,
                "qualifications": [INTERPRETATION_CAVEAT] if area_picks else [],
                "summary": summary_lines(
                    selected,
                    selected_zones,
                    selected_overlaps,
                    scope=name,
                    ip_processing=processing,
                ),
                "ip_processing": processing,
                "basis": _basis(document) + _ip_source_basis(processing),
            }
        )
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    destination = output_dir / "Qualified_Target_Facts.json"
    destination.write_text(
        json.dumps(
            {
                "title": f"{project_title} | Qualified target summaries",
                "evidence_kind": "derived_result",
                "source_path": Path(geometry_document).name,
                "source_sha256": sha256_file(Path(geometry_document)),
                "qualification": "Source acquisition identities and qualifications are retained; area summaries do not create new observations or independent corroboration.",
                "areas": records,
            },
            indent=2,
            allow_nan=False,
        )
        + "\n",
        encoding="utf-8",
    )
    return destination
