"""The terrain-aware gamma-ray inversion's layers as tagged GeoTIFFs and A4 map sheets.

Each quantity's layers (``core/radiometrics/inversion.LAYERS``) are written as Cloud-Optimised
GeoTIFFs beside the Stage 2 grids, named ``<prefix>_Phase11_Radiometric_Inversion_<quantity>``
(the estimate) and ``..._<quantity>_<layer>``. The sheets reuse the gamma-ray sheet layout
(``radiometric_sheets._render``) with notes saying what the values are: ground concentrations in
the calibration's units, what the inversion models and what it does not correct. Nothing here
computes a scientific quantity.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from mining_pipeline.products.radiometric_sheets import Sheet, _render, _terrain_shade
from mining_pipeline.products.radiometrics import _write_grid

#: Layer -> (title, unit: None for the quantity's own, and whether it is a ratio about one).
#: Titles stay short: the sheet's colour bar carries the quantity and the title above it.
LAYER_TITLES = {
    "estimate": ("ground concentration", None, False),
    "anomaly_sigma": ("anomaly sigma", None, False),
    "total_sigma": ("total sigma", None, False),
    "posterior_sigma": ("posterior sigma", None, False),
    "noise_sigma": ("noise sigma", None, False),
    "level_sigma": ("flight-level sigma", None, False),
    "floor_sigma": ("shared-floor sigma", None, False),
    "attenuation_sigma": ("attenuation sigma", None, False),
    "resolution": ("resolution", "1", False),
    "flat_estimate": ("flat-earth estimate", None, False),
    "terrain_effect": ("terrain over flat earth", "ratio", True),
    "before_after": ("inversion over Stage 2", "ratio", True),
}
SHEET_LAYERS = ("estimate", "anomaly_sigma", "resolution", "terrain_effect", "before_after")
#: The inversion's total count is a ground value, not a value at the reference clearance.
QUANTITY_TITLES = {"k_pct": "K", "eu_ppm": "eU", "eth_ppm": "eTh", "tc_cps": "Total count"}
GROUND_UNITS = (
    "Ground concentration in the calibration's units: what the detector would report 80 cm "
    "above flat ground of this composition"
)
DOES = (
    "Models each reading's slant range to the ground, the slope facing the detector, hidden "
    "ground and air attenuation, so valleys no longer read high nor ridges low."
)
DOES_NOT = (
    "It does not see depth (gamma rays come from the top 30-50 cm), correct background, cosmic "
    "or radon, resolve relief finer than the 30 m terrain model or features narrower than "
    "about half the line spacing, or verify the calibration: values stay relative."
)


def inversion_grid_name(prefix: str, quantity: str, layer: str) -> str:
    stem = quantity if layer == "estimate" else f"{quantity}_{layer}"
    return f"{prefix}_Phase11_Radiometric_Inversion_{stem}_v01.tif"


def write_inversion_grids(
    output_dir: Path, prefix: str, result, epsg: int, tags: dict[str, dict]
) -> list[Path]:
    """Every quantity's layers as Cloud-Optimised GeoTIFFs on the inversion frame."""

    output_dir = Path(output_dir)
    transform = result.frame.transform()
    outputs = []
    for quantity, layers in result.layers.items():
        for layer, values in layers.items():
            title, unit, _ratio = LAYER_TITLES[layer]
            outputs.append(
                _write_grid(
                    output_dir / inversion_grid_name(prefix, quantity, layer),
                    epsg,
                    values,
                    transform,
                    {
                        **tags.get(quantity, {}),
                        "layer": layer,
                        "layer_definition": title,
                        "layer_unit": unit or tags.get(quantity, {}).get("unit", ""),
                    },
                )
            )
    return outputs


def sheet_directory(output_dir: Path, prefix: str) -> Path:
    return Path(output_dir) / f"{prefix}_Phase11_Radiometric_Inversion_Sheets"


def _percent(value) -> str:
    return f"{100 * value:.1f}%" if value is not None and np.isfinite(value) else "not available"


def _number(value, digits: int = 3) -> str:
    return f"{value:.{digits}g}" if value is not None and np.isfinite(value) else "not available"


def _share(medians: dict, layer: str):
    """A layer's median over the estimate's, or None where either is missing."""

    value, estimate = medians.get(layer), medians.get("estimate")
    return value / estimate if value is not None and estimate else None


def layer_notes(quantity: str, layer: str, entry: dict, attenuation: dict, tag: dict) -> list[str]:
    """What a sheet says about its layer, from the inversion report's entry for the quantity."""

    medians = entry.get("medians_in_reach", {})
    notes = []
    if layer == "estimate":
        notes += [f"{GROUND_UNITS}.", DOES]
        notes.append(
            f"Compare places by anomaly_sigma, median {_percent(_share(medians, 'anomaly_sigma'))}"
            f"; absolute values by total_sigma, {_percent(_share(medians, 'total_sigma'))}."
        )
        interval = attenuation.get("interval") or [None, None]
        notes.append(
            f"Attenuation {_number(attenuation.get('mu_per_m'))} per m "
            f"({_number(interval[0])}-{_number(interval[1])}), "
            f"{'repeated passes' if attenuation.get('basis', '').startswith('repeated') else 'climbs'}."
        )
    if layer == "anomaly_sigma":
        notes.append(
            "Posterior (readings' noise and the smoothing read as a prior), flight-level and "
            "local attenuation sigmas: judges one place against another."
        )
        notes.append(
            f"Medians: posterior {_percent(_share(medians, 'posterior_sigma'))}, noise alone "
            f"{_percent(_share(medians, 'noise_sigma'))}, level "
            f"{_percent(_share(medians, 'level_sigma'))}, attenuation "
            f"{_percent(_share(medians, 'attenuation_sigma'))}; the total adds the shared floor "
            f"({_percent(_share(medians, 'floor_sigma'))})."
        )
        coverage = entry.get("leave_lines_out", {}).get("coverage", {}).get("all", {})
        posterior = coverage.get("fit_posterior_and_level") or {}
        if posterior:
            notes.append(
                "Held-out readings within one sigma (reading and prediction): "
                f"{_percent(posterior.get('within_1_sigma'))} of {coverage['readings']}."
            )
    if layer == "resolution":
        notes.append(
            "The model resolution matrix's diagonal: 1 where a cell is fully resolved, near 0 "
            "where the regularisation sets it."
        )
    if layer == "terrain_effect":
        summary = entry.get("terrain_effect", {})
        notes.append(
            "Terrain-aware over flat-earth estimate: above 0 where ground falls away (ridges), "
            f"below where it surrounds the detector (valleys). Median ratio "
            f"{_number(summary.get('valley_median'))} in valleys, "
            f"{_number(summary.get('ridge_median'))} on ridges."
        )
    if layer == "before_after":
        notes.append(f"Before: {entry.get('before_after', {}).get('conversion', '')}.")
    validation = entry.get("leave_lines_out", {}).get("blocks", {})
    if validation and layer in ("estimate", "before_after"):
        parts = []
        for block, record in sorted(validation.items()):
            terrain = record["terrain_inversion"]["rms_error_relative_to_mean"]
            kriging = record.get("stage2_kriging", {}).get("rms_error_relative_to_mean")
            parts.append(
                f"{block} {100 * terrain:.1f}%"
                + (f" (kriging {100 * kriging:.1f}%)" if kriging is not None else "")
            )
        notes.append("Lines left out, RMS error: " + "; ".join(parts) + ".")
    if "qualifier" in tag:
        notes.append(f"{tag['qualifier'].capitalize()}.")
    return notes


def write_inversion_sheets(
    output_dir: Path,
    prefix: str,
    result,
    *,
    boundary,
    reach,
    dem_path: Path | None,
    epsg: int,
    tags: dict[str, dict],
    title: str,
) -> list[Path]:
    """One sheet per quantity and layer in ``SHEET_LAYERS``, in ``sheet_directory``."""

    directory = sheet_directory(output_dir, prefix)
    directory.mkdir(parents=True, exist_ok=True)
    frame = result.frame
    extent = (
        frame.west,
        frame.west + frame.columns * frame.cell_m,
        frame.north - frame.rows * frame.cell_m,
        frame.north,
    )
    shown = [np.isfinite(layers["estimate"]) for layers in result.layers.values()]
    if shown and np.any(shown[0]):
        rows = np.flatnonzero(np.any(shown[0], axis=1))
        columns = np.flatnonzero(np.any(shown[0], axis=0))
        cell = frame.cell_m
        extent = (
            frame.west + columns[0] * cell,
            frame.west + (columns[-1] + 1) * cell,
            frame.north - (rows[-1] + 1) * cell,
            frame.north - rows[0] * cell,
        )
        array_extent = (
            frame.west,
            frame.west + frame.columns * cell,
            frame.north - frame.rows * cell,
            frame.north,
        )
    else:
        array_extent = extent
    pad = max(extent[1] - extent[0], extent[3] - extent[2]) * 0.04
    view = (extent[0] - pad, extent[1] + pad, extent[2] - pad, extent[3] + pad)
    shade = _terrain_shade(dem_path, view, epsg)
    outlines = list(boundary.geometry) if boundary is not None else []
    report = result.report
    sheets = []
    for quantity, layers in result.layers.items():
        entry = report["quantities"].get(quantity, {})
        attenuation = report.get("attenuation", {}).get(quantity, {})
        tag = tags.get(quantity, {})
        quantity_unit = entry.get("unit", tag.get("unit", ""))
        for layer in SHEET_LAYERS:
            values = layers[layer]
            if not np.isfinite(values).any():
                continue
            layer_title, unit, ratio = LAYER_TITLES[layer]
            # A diverging palette is drawn only about zero (``color_ramps.QuantityStyle``), so a
            # ratio about one is drawn as its percentage difference from one.
            sheet = Sheet(
                quantity,
                "% difference" if ratio else unit or quantity_unit,
                layer_notes(quantity, layer, entry, attenuation, tag),
                values=100.0 * (values - 1.0) if ratio else values,
                extent=array_extent,
                signed=ratio,
                caveat=f"{DOES_NOT} Calibration unverified.",
                label=f"{QUANTITY_TITLES[quantity]}: {layer_title}",
                reach_label="Published reach",
            )
            sheets.append(
                _render(
                    directory / f"{prefix}_Radiometric_Inversion_{quantity}_{layer}.png",
                    sheet,
                    array_extent,
                    view,
                    shade,
                    outlines,
                    reach,
                    title,
                    epsg,
                )
            )
    return sheets
