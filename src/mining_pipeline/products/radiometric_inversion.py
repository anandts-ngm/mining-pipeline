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

from mining_pipeline.products.radiometric_sheets import TITLES, Sheet, _render, _terrain_shade
from mining_pipeline.products.radiometrics import _write_grid

#: Layer -> (title, unit: None for the quantity's own, and whether it is a ratio about one).
LAYER_TITLES = {
    "estimate": ("ground concentration", None, False),
    "sigma": ("posterior sigma", None, False),
    "resolution": ("model resolution (diagonal)", "1", False),
    "floor_sigma": ("shared counting-floor response", None, False),
    "attenuation_sigma": ("attenuation uncertainty", None, False),
    "flat_estimate": ("flat-earth estimate", None, False),
    "terrain_effect": ("terrain effect, terrain over flat-earth estimate", "ratio", True),
    "before_after": ("inversion over the Stage 2 grid in ground units", "ratio", True),
}
SHEET_LAYERS = ("estimate", "sigma", "resolution", "terrain_effect", "before_after")
#: The inversion's total count is a ground value, not a value at the reference clearance.
QUANTITY_TITLES = {**TITLES, "tc_cps": "Total count"}
GROUND_UNITS = (
    "Ground concentration in the calibration's units: what the detector would report 80 cm "
    "above flat ground of this composition"
)
DOES = (
    "The inversion models each reading's slant range to every ground cell within the kernel "
    "radius, the slope of the ground facing the detector, ground the terrain hides, and air "
    "attenuation (calibrated on the take-off and landing climbs), so valleys no longer read "
    "high and ridges low, and it sharpens the footprint blur."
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


def layer_notes(quantity: str, layer: str, entry: dict, attenuation: dict, tag: dict) -> list[str]:
    """What a sheet says about its layer, from the inversion report's entry for the quantity."""

    fit = entry.get("terrain_fit", {})
    medians = entry.get("medians_in_reach", {})
    estimate = medians.get("estimate")
    notes = []
    if layer in ("estimate", "sigma", "resolution"):
        notes.append(f"{GROUND_UNITS}.")
        notes.append(DOES)
    notes.append(
        f"Attenuation {_number(attenuation.get('mu_per_m'))} per m at the survey's air density "
        f"(5-95% {_number((attenuation.get('interval') or [None])[0])}-"
        f"{_number((attenuation.get('interval') or [None, None])[1])}); beta "
        f"{_number(fit.get('beta'))}, misfit {_number(fit.get('misfit_over_target'))} of the "
        "number of readings."
    )
    if layer == "estimate":
        sigma, floor = medians.get("sigma"), medians.get("floor_sigma")
        notes.append(
            "Judge places against each other by the posterior sigma, median "
            f"{_percent(sigma / estimate if sigma and estimate else None)}; a counting floor "
            "shared by every reading moves the whole surface by a median "
            f"{_percent(floor / estimate if floor and estimate else None)} and cancels between "
            "places."
        )
    if layer == "sigma":
        notes.append(
            "Posterior standard deviation from the readings' random counting error and the "
            "regularisation, linearised about the fit with the zero bound ignored; it does not "
            "hold the smoothing, which the resolution shows."
        )
    if layer == "resolution":
        notes.append(
            "The diagonal of the model resolution matrix: 1 where a cell is fully resolved, "
            "near 0 where the regularisation sets it. The cell area over it is the area one "
            "independent value represents."
        )
    if layer == "terrain_effect":
        summary = entry.get("terrain_effect", {})
        notes.append(
            "Above 1 where the terrain-aware estimate exceeds a flat-earth inversion of the same "
            "readings (ground falling away, as on ridges), below 1 where the flat-earth "
            "treatment reads high (ground surrounding the detector, as in valleys). Median "
            f"{_number(summary.get('valley_median'))} in valleys and "
            f"{_number(summary.get('ridge_median'))} on ridges."
        )
    if layer == "before_after":
        conversion = entry.get("before_after", {}).get("conversion", "")
        notes.append(f"Before: {conversion}.")
    validation = entry.get("leave_lines_out", {}).get("blocks", {})
    if validation:
        parts = []
        for block, record in sorted(validation.items()):
            terrain = record["terrain_inversion"]["rms_error_relative_to_mean"]
            kriging = record.get("stage2_kriging", {}).get("rms_error_relative_to_mean")
            parts.append(
                f"{block} {100 * terrain:.1f}%"
                + (f" against kriging {100 * kriging:.1f}%" if kriging is not None else "")
            )
        notes.append("Lines left out, RMS error of the flown readings: " + "; ".join(parts) + ".")
    spots = entry.get("take_off_spots", {})
    if spots.get("judged"):
        notes.append(
            f"Take-off spots: {spots['agreeing']} of {spots['judged']} agree with the fitted "
            "ground within their pad-to-surroundings spread; median pad over model "
            f"{_number(spots.get('median_ratio_pad_over_model'))}."
        )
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
                reach_label="Published reach (the Stage 2 grids' reach)",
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
