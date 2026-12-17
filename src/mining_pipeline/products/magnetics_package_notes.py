"""What the magnetics package says of its run in words: the notes its sheets carry, built from
the run's records (its reduction to the pole, the walking lines' resolution and levelling, the
picks named; how each grid was predicted is ``interpretation.prediction_note``'s, as on the run's
own sheets), the facts record of its sheets and the number formats they share.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from mining_pipeline.core.datasets.values import as_float
from mining_pipeline.core.magnetics.interpretation import grid_product, prediction_note
from mining_pipeline.products import color_ramps, magnetic_grids, map_sheets
from mining_pipeline.products.magnetics_run import MagneticRun

if TYPE_CHECKING:
    from mining_pipeline.products.magnetics_package import _Context, _Detail

#: How many of the strongest picks a licence sheet names. It marks every pick, and the
#: anomaly_picks table lists them all; Nudengiin Khar's analytic signal gives about 400,
#: whose names would cover the map.
LICENCE_NAMED_PICKS = 40


def _merged_label(run: MagneticRun) -> str:
    return (
        "Merged UAV and walking field"
        if run.metrics.get("merged_bins_ground")
        else "Merged field of all flown blocks"
    )


def _surface_note(tags: dict[str, str], name: str, **where: Any) -> str:
    """Where grid ``name`` was predicted and how it meets that surface, from its raster's tags
    (``interpretation.prediction_note``; ``where`` its ``prefix`` and ``block``). How a grid
    meets a draped surface follows the method the registry gives it now, so a raster recording
    another method for its grid (a run made before that method changed) names its surface alone
    and gives the method it recorded."""

    recorded = tags.get("method")
    if not recorded or recorded == grid_product(name).method:
        return prediction_note(tags, grid=name, **where)
    return (
        prediction_note(tags, **where) + f" This grid's method, as its run recorded it: {recorded}."
    )


def _inclination(run: MagneticRun, scope: str):
    """The IGRF-14 inclination the grids of ``scope`` were reduced to the pole at, as the run
    recorded it, or ``None``."""

    return {
        "merged": run.metrics.get("merged_rtp_inclination_deg"),
        "airborne": run.metrics.get("rtp_inclination_deg"),
        "ground": run.ground_metrics.get("grid_rtp_inclination_deg"),
    }[scope]


def _rtp_note(run: MagneticRun, scope: str, name: str) -> tuple[str, ...]:
    if name not in {"reduced_to_pole", "pseudo_gravity"}:
        return ()
    inclination = _inclination(run, scope)
    if inclination is None:
        return ()
    notes = [
        f"Reduced to the pole at the IGRF-14 inclination of {float(inclination):.1f} degrees, "
        "assuming magnetisation induced along the present field."
    ]
    if not _rtp_supported(run, scope):
        notes.append(
            "That assumption is not accepted for this survey (rtp_assumption_supported is false: "
            "no measured magnetic properties of the survey's rocks, such as their remanence, "
            "support it), so remanent magnetisation may move or invert the anomalies on this "
            "sheet."
        )
    flagged = run.metrics.get("anomaly_picks_remanence_indicated")
    if flagged:
        notes.append(
            f"{int(flagged)} of {int(run.metrics.get('anomaly_picks') or 0)} anomaly picks have a "
            "dominant low where induced magnetisation of a body more magnetic than its "
            "surroundings gives a dominant high: remanence opposed to the present field, a body "
            "less magnetic than its surroundings, or a lobe cut off or overlapped by a "
            "neighbour's."
        )
    return tuple(notes)


def _rtp_supported(run: MagneticRun, scope: str) -> bool:
    """Whether the run accepted the induced-magnetisation assumption of ``scope``'s reduction."""

    if scope == "ground":
        return bool(run.ground_metrics.get("grid_rtp_assumption_supported"))
    checks = run.manifest.get("checks") or {}
    return bool(checks.get("rtp_assumption_supported"))


def _walking_only(c: _Context) -> bool:
    return "ground" in c.run.lines and "airborne" not in c.run.lines


def _walking_levelling_note(c: _Context) -> str:
    """Why a walking block's levelling columns are empty."""

    g = c.run.ground_metrics
    record = json.loads(str(g.get("position_error") or "{}"))
    pairs = record.get("pairs") if isinstance(record, dict) else None
    datum = g.get("base_reference_nt")
    return (
        "Levelling: the walking blocks are not levelled, so their crossover columns are empty: "
        "a walking survey has no tie lines"
        + (
            f", and every day is corrected to the one fixed base datum of {_number(datum, 0)} nT"
            if g.get("base_station_fixed") and datum is not None
            else ""
        )
        + "."
        + (
            f" Its {_int(pairs)} pairs of repeated readings measure the position error only."
            if pairs
            else ""
        )
    )


def _resolution_note(c: _Context, scope: str) -> str:
    """The resolution a grid of ``scope`` has, against its cell size."""

    frame = c.run.coverage.get("ground" if scope == "ground" else "airborne")
    if frame is None or "line_spacing_m" not in frame:
        return ""
    spacing = float(np.nanmedian(frame["line_spacing_m"].to_numpy(float)))
    cell = c.run.metrics.get("grid_spacing_m") or c.run.ground_metrics.get("grid_grid_spacing_m")
    if not np.isfinite(spacing) or cell is None:
        return ""
    support = c.run.ground_metrics.get("grid_support_note") if scope == "ground" else None
    return (
        f"Resolution: {_number(cell, 0)} m cells along the lines; across them the lines are "
        f"{_number(spacing, 0)} m apart, so no feature narrower than about that is resolved and "
        "the field between lines is the equivalent sources' interpolation (Reid 1980, "
        "Geophysics 45:973-976)." + (f" {support}" if support else "")
    )


def _picks_note(c: _Context, picks) -> str:
    if not len(picks):
        return ""
    named = min(len(picks), LICENCE_NAMED_PICKS)
    return (
        f"Every one of the run's {len(picks):,} anomaly picks is marked, picked on this grid"
        + (f", the {named} strongest named" if named < len(picks) else "")
        + "; the anomaly_picks table lists them all."
    )


def _basis_title(basis) -> str:
    try:
        return grid_product(str(basis)).title.lower()
    except KeyError:
        return str(basis or "grid")


def _relief_note(c: _Context) -> str:
    if c.terrain is None:
        return ""
    return (
        f"The grid is drawn at {map_sheets.percent(magnetic_grids.RELIEF_GRID_ALPHA, digits=0)} "
        "opacity over the terrain's hillshade."
    )


def _setting(c: _Context, key: str):
    return (c.run.manifest.get("settings") or {}).get(key)


def _grid_record(
    scope: str, detail: _Detail | None, name: str, path: Path, colour_scale, values, transform
):
    record = {
        "product": name,
        "title": grid_product(name).title,
        "unit": grid_product(name).unit,
        "scope": scope,
        "grid": path.name,
        "color_scale": _scale(colour_scale),
    }
    if detail is not None:
        record.update(detail_area=detail.name, block_id=detail.block_id)
    return record


def _scale(colour_scale) -> dict[str, Any]:
    record = colour_scale.as_dict()
    record.pop("palette_stops")
    return record


def _page_record(c: _Context) -> dict[str, Any]:
    if not c.records:
        return {}
    return c.records[0] if len(c.records) == 1 else {"layers": list(c.records)}


def _facts(c: _Context, pdf: str, pages: list[dict[str, Any]]) -> dict[str, Any]:
    from mining_pipeline.core.datasets.fingerprints import sha256_file

    return {
        "format": "magnetics-package/1",
        "project": c.project,
        "epsg": c.epsg,
        "run_id": c.run.run_id,
        "run_folder": str(c.run.folder),
        "campaign_manifest": c.run.manifest_path.name,
        "campaign_manifest_sha256": sha256_file(c.run.manifest_path),
        "licence_scope": c.licence_scope,
        "quantities": list(c.quantities),
        "colour_scheme_version": color_ramps.STYLE_VERSION,
        "palette_version": color_ramps.PALETTE_VERSION,
        "detail_areas": [
            {
                "name": detail.name,
                "scope": detail.scope,
                "block_id": detail.block_id,
                "area_covered": detail.share,
                "frame": list(detail.frame),
                "quantities": list(detail.quantities),
            }
            for detail in c.details
        ],
        "pdf": pdf,
        "pdf_pages": len(pages),
        "pages": pages,
        "purpose": "presentation of a sealed magnetics run; its GeoTIFFs hold the values",
    }


def _union(frames):
    from shapely.ops import unary_union

    return unary_union([geometry for frame in frames for geometry in frame.geometry])


def _json_list(text) -> list[dict[str, Any]]:
    if not text:
        return []
    value = json.loads(text) if isinstance(text, str) else text
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _count_list(text) -> str:
    return f"{len([item for item in str(text or '').split(',') if item.strip()]):,}"


def _number(value, digits: int, *, signed: bool = False) -> str:
    number = as_float(value)
    if not np.isfinite(number):
        return map_sheets.MISSING
    return f"{number:+,.{digits}f}" if signed else f"{number:,.{digits}f}"


def _counted(count, noun: str) -> str:
    """``count`` of ``noun``, the noun plural but for one: "1 block", "26 base-station records";
    a count the run did not record reads as missing."""

    if count is None:
        return f"{map_sheets.MISSING} {noun}s"
    return f"{_int(count)} {noun}" + ("" if int(count) == 1 else "s")


def _int(value) -> str:
    number = as_float(value)
    return f"{int(round(number)):,}" if np.isfinite(number) else map_sheets.MISSING
