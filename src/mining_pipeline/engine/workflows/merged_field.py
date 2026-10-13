"""The full derivative suite from the merged UAV + ground field, so the two read as one survey.

The campaign grids MagArrow and the GEM GSM-19W walking magnetometer separately and produces
nine sheets from each, then merges the two into a single residual total field - and stops
there. So a reader who wants the tilt derivative over the licence has two of them, one per
instrument, that do not join; the ground survey's sheet ends at its own boundary and the
airborne sheet resumes on the other side with its own stretch.

This computes the standard suite from the merged field instead: one reduced-to-pole, one
analytic signal, one tilt derivative, one horizontal gradient, one first vertical derivative
and the upward continuations, each continuous across the join.

That is defensible only where the two instruments agree where they overlap. The campaign
measures that as a median difference over the binned overlap, and it is written into every
output's tags so the sheet carries the number that justifies it. Where that number is large
the merged sheet would carry an artefact along the seam.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from mining_pipeline.core.magnetics.interpretation import derivative_products

__all__ = ["MergedFieldResult", "write_merged_field_derivatives"]

log = logging.getLogger(__name__)

UPWARD_M: tuple[float, ...] = (25.0, 50.0, 100.0)


@dataclass(frozen=True)
class MergedFieldResult:
    output_dir: Path
    document: Path
    grids: tuple[Path, ...]
    reduced_to_pole: bool
    overlap_median_difference_nt: float | None
    #: The same statements the derivatives document records, carried on the result so the
    #: operation's facts, and through them the run report, state them too.
    qualifications: tuple[str, ...] = ()


def _metric(metrics: dict, *names: str):
    # The ground campaign's metrics prefix these with `grid_` and the top-level ones do not,
    # so both spellings are tried rather than one silently returning None and RTP vanishing.
    for key in names:
        if metrics.get(key) is not None:
            return metrics[key]
    return None


def _declination_candidates(deliverables: Path, metrics: dict):
    for prefix in ("rtp_", "grid_rtp_"):
        if metrics.get(prefix + "declination_deg") is not None:
            yield (
                "campaign metrics " + prefix,
                {
                    "declination_deg": metrics[prefix + "declination_deg"],
                    "declination_reference": metrics.get(prefix + "declination_reference"),
                    "crs": metrics.get(prefix + "crs"),
                },
            )
    for meta_path in sorted(
        (deliverables / "inversion").glob("block_*/*_Inversion_Metadata_*.json")
    ):
        inducing = json.loads(meta_path.read_text(encoding="utf-8")).get("inducing_field", {})
        yield meta_path.relative_to(deliverables).as_posix(), inducing


def _matching_grid_field(deliverables: Path, metrics: dict, raster_crs):
    from pyproj import CRS

    rejected = []
    model_fields = []
    invalid_model = False
    for source, field in _declination_candidates(deliverables, metrics):
        reason = None
        if field.get("declination_reference") != "projected grid north":
            reason = "declination has no explicit projected grid north reference"
        elif raster_crs is None or not raster_crs.is_projected or not field.get("crs"):
            reason = "declination or merged raster has no declared projected CRS"
        else:
            try:
                matches = CRS(field["crs"]) == CRS(raster_crs)
            except ValueError:
                matches = False
            if not matches:
                reason = "declination CRS differs from the merged raster CRS"
        try:
            declination = float(field.get("declination_deg"))
        except (ValueError, TypeError):
            declination = float("nan")
        if not np.isfinite(declination):
            reason = "declination is not finite"
        if field.get("grid_declination_deg") is not None:
            try:
                grid_alias = float(field["grid_declination_deg"])
            except (ValueError, TypeError):
                grid_alias = float("nan")
            difference = (grid_alias - declination + 180.0) % 360.0 - 180.0
            if not np.isfinite(grid_alias) or abs(difference) > 1e-7:
                reason = "declination aliases disagree"
        if reason is None:
            candidate = {
                **field,
                "source": source,
                "declination_deg": declination,
                "crs": raster_crs.to_string(),
                "rejected_sources": rejected,
                "spatial_approximation": "Uniform direction from the selected recorded source; fields from other scopes are not combined",
            }
            if source.startswith("campaign metrics "):
                return candidate, rejected
            model_fields.append(candidate)
        else:
            rejected.append({"source": source, "reason": reason})
            if not source.startswith("campaign metrics "):
                invalid_model = True
    if model_fields and not invalid_model:
        baseline = model_fields[0]["declination_deg"]
        differences = [
            (candidate["declination_deg"] - baseline + 180.0) % 360.0 - 180.0
            for candidate in model_fields
        ]
        if all(abs(difference) <= 1e-7 for difference in differences):
            return {
                **model_fields[0],
                "consistent_sources": [candidate["source"] for candidate in model_fields],
            }, rejected
        rejected.extend(
            {
                "source": candidate["source"],
                "reason": "scoped inducing directions disagree; no global field was declared",
            }
            for candidate in model_fields
        )
    return None, rejected


def write_merged_field_derivatives(
    deliverables: Path,
    output_dir: Path,
    *,
    data_prefix: str,
    upward_heights_m: tuple[float, ...] = UPWARD_M,
) -> MergedFieldResult:
    """Derive the suite from ``<prefix>_Phase11_Magnetic_Merged_residual_tmi_v01.tif``."""

    import rasterio
    import xarray as xr

    deliverables = Path(deliverables)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    prefix = f"{data_prefix}_Phase11_Magnetic_Merged"
    merged = deliverables / f"{prefix}_residual_tmi_v01.tif"
    manifest_path = deliverables / f"{data_prefix}_Phase11_Magnetic_Campaign_Manifest_v01.json"
    if not merged.is_file():
        raise FileNotFoundError(f"no merged residual field: {merged}")
    metrics = json.loads(manifest_path.read_text(encoding="utf-8")).get("metrics", {})

    inclination = _metric(metrics, "rtp_inclination_deg", "grid_rtp_inclination_deg")
    rtp_supported = bool(
        _metric(metrics, "rtp_assumption_supported", "grid_rtp_assumption_supported")
    )
    overlap = metrics.get("merged_overlap_median_difference_nt")
    log.info(
        "merged field: %s airborne + %s ground bins, %s ha, %s gap cells, overlap %s nT",
        metrics.get("merged_bins_airborne"),
        metrics.get("merged_bins_ground"),
        metrics.get("merged_area_ha"),
        metrics.get("merged_gap_cells"),
        overlap,
    )

    with rasterio.open(merged) as reader:
        values = reader.read(1, masked=True).astype("float64").filled(np.nan)
        transform, crs, nodata = reader.transform, reader.crs, reader.nodata
        spacing = float(abs(reader.res[0]))
        height, width = values.shape
    field, rejected_fields = _matching_grid_field(deliverables, metrics, crs)
    declination = field["declination_deg"] if field is not None else None
    unavailable_reason = (
        "; ".join(dict.fromkeys(item["reason"] for item in rejected_fields))
        or "No recorded declination has an explicit grid north reference matching the merged raster CRS"
        if field is None
        else None
    )
    try:
        inclination = float(inclination)
    except (ValueError, TypeError):
        inclination = None
    if inclination is None or not np.isfinite(inclination) or abs(inclination) > 90:
        unavailable_reason = (
            "Recorded inducing-field inclination is missing or outside its finite domain"
        )
        declination = None
        inclination = None
    easting = transform.c + (np.arange(width) + 0.5) * spacing
    northing = transform.f - (np.arange(height) + 0.5) * spacing
    # The derivative operators want the field increasing northwards; a GeoTIFF stores it the
    # other way up, so it is flipped in and flipped back out.
    data = xr.DataArray(
        np.flipud(values),
        coords={"northing": northing[::-1], "easting": easting},
        dims=("northing", "easting"),
    )
    # A Fourier derivative cannot cross a NaN, so blank cells are filled with the field mean for
    # the transform and masked out again afterwards. The fill still leaks into the derivatives
    # within a few cells of every blank edge, so it is recorded rather than left implicit; blank
    # cells inside the merged outline (the merge's own gap cells) are named separately because
    # there the derivative edge effect lies inside surveyed ground.
    finite = np.isfinite(data.values)
    filled = data.copy()
    fill_value = float(np.nanmean(data.values))
    filled.values = np.where(finite, data.values, fill_value)
    transform_fill = {
        "method": "blank cells set to the field mean for the Fourier transform, then re-masked",
        "fill_value_nt": fill_value,
        "cells_filled": int((~finite).sum()),
        "effect": "derivatives within a few cells of a blank edge are influenced by the fill",
    }
    interior_gaps = metrics.get("merged_gap_cells")
    qualifications = [
        str(item)
        for item in (
            metrics.get("merged_inferred_note"),
            metrics.get("merged_prediction_surface_caveat"),
        )
        if item
    ]
    if isinstance(interior_gaps, int | float) and interior_gaps > 0:
        qualifications.append(
            f"{int(interior_gaps)} cell(s) inside the merged outline had no predicted value and "
            "were mean-filled for the transform; derivatives around them are edge artefacts."
        )

    products = derivative_products(
        filled,
        upward_heights_m=upward_heights_m,
        inclination_deg=float(inclination) if inclination is not None else None,
        declination_deg=float(declination) if declination is not None else None,
    )
    if "reduced_to_pole" not in products:
        log.info("reduced_to_pole: not computed - %s", unavailable_reason)

    written: list[tuple[str, Path, int]] = []
    for name, product in products.items():
        grid = np.asarray(getattr(product, "values", product), dtype="float32")
        grid = np.flipud(grid)
        grid[~np.flipud(finite)] = np.nan
        path = output_dir / f"{prefix}_{name}_v01.tif"
        tags = {
            "MERGED_FROM": "MagArrow UAV + GEM GSM-19W ground",
            "MERGE_OVERLAP_MEDIAN_DIFFERENCE_NT": f"{overlap:.3f}" if overlap is not None else "",
            "MERGE_BINS_AIRBORNE": str(metrics.get("merged_bins_airborne")),
            "MERGE_BINS_GROUND": str(metrics.get("merged_bins_ground")),
            "MERGE_INFERRED_FRACTION": str(metrics.get("merged_inferred_fraction", "unrecorded")),
            "TRANSFORM_FILL": transform_fill["method"]
            + f"; {transform_fill['cells_filled']} cell(s); {transform_fill['effect']}",
            "DERIVED_BY": "core.magnetics.interpretation.derivative_products",
        }
        if name == "reduced_to_pole" and not rtp_supported:
            tags["RTP_CAVEAT"] = (
                "reduction to the pole assumes the sources are magnetised along the inducing "
                "field; the campaign records that assumption as NOT supported here. Read this "
                "sheet beside MVI direction and transverse-component diagnostics; these are "
                "non-unique and do not separate induced and remanent magnetisation"
            )
        if name == "reduced_to_pole":
            tags["declination_reference"] = "projected grid north"
            tags["rtp_field_basis"] = json.dumps(field, sort_keys=True)
        with rasterio.open(
            path,
            "w",
            driver="GTiff",
            height=height,
            width=width,
            count=1,
            dtype="float32",
            crs=crs,
            transform=transform,
            nodata=nodata if nodata is not None else -9999.0,
            compress="deflate",
            predictor=3,
            tiled=True,
        ) as writer:
            writer.write(np.where(np.isfinite(grid), grid, writer.nodata), 1)
            writer.update_tags(**tags)
        written.append((name, path, int(np.isfinite(grid).sum())))
        log.info("%s: %s finite cells -> %s", name, f"{written[-1][2]:,}", path.name)

    document = output_dir / f"{prefix}_Derivatives.json"
    if "reduced_to_pole" not in products:
        stale_rtp = output_dir / f"{prefix}_reduced_to_pole_v01.tif"
        if stale_rtp.resolve() == merged.resolve():
            raise ValueError("the managed RTP output aliases the source residual field")
        stale_rtp.unlink(missing_ok=True)
    document.write_text(
        json.dumps(
            {
                "source": merged.name,
                "instruments": "MagArrow UAV + GEM GSM-19W ground, merged",
                "why_merged": (
                    "one equivalent-source model fits both instruments' readings, so the join is "
                    "a merge rather than a step; how well they agree where they overlap is the "
                    "recorded median difference, and per-instrument sheets do not join"
                ),
                "grid_spacing_m": spacing,
                "upward_continuations_m": list(upward_heights_m),
                "rtp_inclination_deg": inclination,
                "rtp_declination_deg": declination,
                "rtp_field_basis": field,
                "rtp_rejected_field_sources": rejected_fields,
                "rtp_unavailable_reason": unavailable_reason,
                "rtp_assumption_supported": rtp_supported,
                "reduced_to_pole": "reduced_to_pole" in products,
                "transform_fill": transform_fill,
                "qualifications": qualifications,
                "merge_metrics": {k: v for k, v in metrics.items() if k.startswith("merged_")},
                "grids": [{"name": n, "file": p.name, "finite_cells": c} for n, p, c in written],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return MergedFieldResult(
        output_dir=output_dir,
        document=document,
        grids=tuple(p for _n, p, _c in written),
        reduced_to_pole="reduced_to_pole" in products,
        overlap_median_difference_nt=float(overlap) if overlap is not None else None,
        qualifications=tuple(qualifications),
    )
