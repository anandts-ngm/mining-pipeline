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


def _metric(metrics: dict, *names: str):
    # The ground campaign's metrics prefix these with `grid_` and the top-level ones do not,
    # so both spellings are tried rather than one silently returning None and RTP vanishing.
    for key in names:
        if metrics.get(key) is not None:
            return metrics[key]
    return None


def _declination_from_inversions(deliverables: Path) -> float | None:
    """The inducing-field declination the inversions on this ground were built with.

    The campaign manifest records the RTP inclination but not the declination, so the angle
    comes from the same IGRF the inversion used - the campaign's own, not a second opinion.
    """

    for meta_path in sorted(
        (deliverables / "inversion").glob("block_*/*_Inversion_Metadata_*.json")
    ):
        inducing = json.loads(meta_path.read_text(encoding="utf-8")).get("inducing_field", {})
        if inducing.get("declination_deg") is not None:
            return float(inducing["declination_deg"])
    return None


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
    declination = _metric(metrics, "rtp_declination_deg", "grid_rtp_declination_deg")
    if declination is None:
        declination = _declination_from_inversions(deliverables)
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
    easting = transform.c + (np.arange(width) + 0.5) * spacing
    northing = transform.f - (np.arange(height) + 0.5) * spacing
    # The derivative operators want the field increasing northwards; a GeoTIFF stores it the
    # other way up, so it is flipped in and flipped back out.
    data = xr.DataArray(
        np.flipud(values),
        coords={"northing": northing[::-1], "easting": easting},
        dims=("northing", "easting"),
    )
    # A Fourier derivative cannot cross a NaN. The merge reports no gap cells, so the only
    # NaNs are outside the surveyed outline; they are filled with the field mean for the
    # transform and masked out again afterwards.
    finite = np.isfinite(data.values)
    filled = data.copy()
    filled.values = np.where(finite, data.values, float(np.nanmean(data.values)))

    products = derivative_products(
        filled,
        upward_heights_m=upward_heights_m,
        inclination_deg=float(inclination) if inclination is not None else None,
        declination_deg=float(declination) if declination is not None else None,
    )
    if "reduced_to_pole" not in products:
        log.info("reduced_to_pole: not computed - the campaign recorded no stable RTP angles")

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
            "DERIVED_BY": "core.magnetics.interpretation.derivative_products",
        }
        if name == "reduced_to_pole" and not rtp_supported:
            tags["RTP_CAVEAT"] = (
                "reduction to the pole assumes the sources are magnetised along the inducing "
                "field; the campaign records that assumption as NOT supported here, so read "
                "this sheet beside the MVI remanent fraction"
            )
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
    document.write_text(
        json.dumps(
            {
                "source": merged.name,
                "instruments": "MagArrow UAV + GEM GSM-19W ground, merged",
                "why_merged": (
                    "the two instruments agree to the recorded median difference where they "
                    "overlap with no gap cells, so the join is a merge rather than a step; "
                    "per-instrument sheets do not join and each carries its own stretch"
                ),
                "grid_spacing_m": spacing,
                "upward_continuations_m": list(upward_heights_m),
                "rtp_inclination_deg": inclination,
                "rtp_declination_deg": declination,
                "rtp_assumption_supported": rtp_supported,
                "reduced_to_pole": "reduced_to_pole" in products,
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
    )
