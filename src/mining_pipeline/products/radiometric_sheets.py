"""Map sheets of the gamma-ray grids: one A4 PNG per quantity, ratio and interpretation product.

Each sheet draws one grid on the shared colour scheme (``color_ramps``) over the hillshade of the
registered terrain (``map_sheets.hillshade``), with the licence boundary, the blocks' reach, grid
lines, a scale bar, a north arrow and a colour bar drawn exactly as the map was coloured. Its
notes say what the values are and what they are not: the levelling state with each block's
verdict (a ratio says it comes from the unlevelled pair), eU as radon-uncorrected and context
only, each block's leave-one-line-out validation, how blocks agree on the ground they share, and
which uncertainty to use: ``anomaly_sigma`` (a ratio's ``relative_sigma``) to judge whether a
place stands out, ``total_sigma`` for an absolute value (``core/radiometrics/gridding``).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from mining_pipeline.core.radiometrics.gridding import GRIDDED, RATIOS, median_relative_sigmas
from mining_pipeline.products import color_ramps, map_sheets

TITLES = {
    "k_pct": "Potassium (K)",
    "eu_ppm": "Equivalent uranium (eU)",
    "eth_ppm": "Equivalent thorium (eTh)",
    "tc_cps": "Total count at the reference clearance",
    "k_eth_ratio": "K / eTh",
    "eu_eth_ratio": "eU / eTh",
    "eu_k_ratio": "eU / K",
    "k_deviation": "Potassium deviation (K_d)",
    "f_parameter": "F-parameter (K x eU / eTh)",
    "ternary": "Ternary image: K, eTh, eU",
    "cs137": "Cs-137, onboard, averaged per cell",
}
#: The note every gridded sheet ends with: what its values are not.
RELATIVE_VALUES = (
    "Values are relative: calibration unverified; no background, cosmic, radon or terrain "
    "correction; normalised to the reference clearance."
)


@dataclass(frozen=True)
class Sheet:
    """One map sheet: a grid of ``values`` on the shared colour scale, or an RGBA ``image``.

    ``extent`` (west, east, south, north) defaults to the gamma-ray grids' frame; ``signed``
    draws the values on the diverging scale symmetric about zero; ``caveat`` replaces
    ``RELATIVE_VALUES``; ``legend`` lists an image's colour channels in place of a colour bar.
    """

    name: str
    unit: str
    notes: list[str]
    values: np.ndarray | None = None
    image: np.ndarray | None = None
    extent: tuple[float, float, float, float] | None = None
    signed: bool = False
    caveat: str = RELATIVE_VALUES
    legend: list[tuple[str, str]] = field(default_factory=list)


COVERAGE_COLOUR = "#3b3b3b"
#: Terrain is resampled to this many pixels across the sheet's frame for its hillshade.
_TERRAIN_PIXELS = 900


class _Bounds:
    def __init__(self, xmin: float, ymin: float, xmax: float, ymax: float):
        self.xmin, self.ymin, self.xmax, self.ymax = xmin, ymin, xmax, ymax


def sheet_directory(output_dir: Path, prefix: str) -> Path:
    return Path(output_dir) / f"{prefix}_Phase11_Radiometric_Sheets"


def _terrain_shade(dem_path: Path | None, frame, epsg: int) -> np.ndarray | None:
    """The hillshade of the terrain over ``frame`` (west, east, south, north), 0 to 1, or None."""

    if dem_path is None:
        return None
    bounds = _Bounds(frame[0], frame[2], frame[1], frame[3])
    try:
        stack, cell = map_sheets.raster_to_frame(
            dem_path, bounds, epsg, bands=[1], pixels=_TERRAIN_PIXELS
        )
    except OSError, ValueError:
        return None
    elevation = stack[0]
    if not np.isfinite(elevation).any():
        return None
    return map_sheets.hillshade(elevation, cell)


def _validation_notes(blocks: dict, quantity: str) -> list[str]:
    """One note for every block's leave-one-line-out errors and one for the blocks not gridded."""

    checked, skipped = [], {}
    for block_id, record in sorted(blocks.items()):
        if not record.get("gridded"):
            skipped.setdefault(record.get("reason", "no reason recorded"), []).append(block_id)
            continue
        validation = record.get("quantities", {}).get(quantity, {}).get("validation")
        if validation:
            against_total = validation.get("rms_error_over_total_sigma")
            checked.append(
                f"{block_id} ({validation['lines']} lines) error "
                f"{100 * validation['rms_error_relative_to_mean']:.1f}% of the mean, standardised "
                f"{validation['rms_standardised_error']:.2f}"
                + (f" ({against_total:.2f} against the total)" if against_total else "")
            )
    notes = [f"Leaving one line out at a time: {'; '.join(checked)}."] if checked else []
    notes += [f"Not gridded: {', '.join(ids)} ({reason})." for reason, ids in skipped.items()]
    return notes


def _agreement_notes(agreement: list[dict], quantity: str) -> list[str]:
    """One note: each pair of blocks' median ratio on the ground they share."""

    pairs = []
    for record in agreement:
        entry = record.get("quantities", {}).get(quantity)
        if not entry:
            continue
        interval = entry.get("interval_95")
        spread = f"95% {interval[0]:.2f}-{interval[1]:.2f}, " if interval else "no interval, "
        first, second = record["blocks"]
        pairs.append(
            f"{first}/{second} {entry['median_ratio']:.2f} ({spread}{record['pairs']} pairs)"
        )
    return [f"Shared ground, median ratio: {'; '.join(pairs)}."] if pairs else []


def _percent(value: float | None) -> str:
    return f"{100 * value:.1f}%" if value is not None else "not available"


def quantity_notes(
    name: str, layers: dict, tag: dict, blocks: dict, agreement: list[dict]
) -> list[str]:
    """What a quantity sheet says about its values and which uncertainty to use."""

    medians = median_relative_sigmas(layers)
    return [
        f"Levelling: {tag.get('levelling', 'not recorded')}.",
        *([f"{tag['qualifier'].capitalize()}."] if "qualifier" in tag else []),
        f"Judge anomalies by anomaly_sigma, median {_percent(medians.get('anomaly_sigma'))} "
        "(kriging and flight level). Absolute values: total_sigma, median "
        f"{_percent(medians.get('total_sigma'))}, adding a counting floor "
        f"({_percent(medians.get('floor_sigma'))}) shared by a block that cancels between places.",
        *_validation_notes(blocks, name),
        *_agreement_notes(agreement, name),
    ]


def ratio_notes(name: str, layers: dict, tag: dict) -> list[str]:
    """What a ratio sheet says: the unlevelled pair it comes from and its uncertainty."""

    numerator, denominator, _unit = RATIOS[name]
    finite = layers["relative_sigma"][np.isfinite(layers["relative_sigma"])]
    relative = float(np.median(finite)) if finite.size else None
    return [
        f"From the unlevelled pair: {TITLES[numerator]} over {TITLES[denominator]}, both kriged "
        "from their unlevelled values, so a level factor a flight shares cancels.",
        *([f"{tag['qualifier'].capitalize()}."] if "qualifier" in tag else []),
        f"Judge anomalies by the median relative uncertainty, {_percent(relative)} (the two "
        "grids' kriging sigmas; their counting floors and shared flight levels cancel between "
        "places).",
    ]


def write_map_sheets(
    output_dir: Path,
    prefix: str,
    grids,
    ratios: dict,
    *,
    boundary,
    dem_path: Path | None,
    epsg: int,
    tags: dict[str, dict],
    title: str,
    agreement: list[dict] | None = None,
    extra: Sequence[Sheet] = (),
) -> list[Path]:
    """One sheet per gridded quantity, ratio and ``extra`` sheet in ``sheet_directory``."""

    directory = sheet_directory(output_dir, prefix)
    directory.mkdir(parents=True, exist_ok=True)
    frame = grids.frame
    extent = (
        frame.west,
        frame.west + frame.columns * frame.cell_m,
        frame.north - frame.rows * frame.cell_m,
        frame.north,
    )
    pad = max(extent[1] - extent[0], extent[3] - extent[2]) * 0.04
    view = (extent[0] - pad, extent[1] + pad, extent[2] - pad, extent[3] + pad)
    shade = _terrain_shade(dem_path, view, epsg)
    outlines = list(boundary.geometry) if boundary is not None else []
    reach = grids.coverage.union_all() if not grids.coverage.empty else None
    sheets = [
        Sheet(
            name,
            unit,
            quantity_notes(
                name, grids.layers[name], tags.get(name, {}), grids.blocks, agreement or []
            ),
            values=grids.layers[name]["estimate"],
        )
        for name, (_column, unit) in GRIDDED.items()
        if name in grids.layers
    ] + [
        Sheet(
            name,
            unit,
            ratio_notes(name, ratios[name], tags.get(name, {})),
            values=ratios[name]["estimate"],
        )
        for name, (_numerator, _denominator, unit) in RATIOS.items()
        if name in ratios
    ]
    return [
        _render(
            directory / f"{prefix}_Radiometric_{sheet.name}.png",
            sheet,
            sheet.extent or extent,
            view,
            shade,
            outlines,
            reach,
            title,
            epsg,
        )
        for sheet in [*sheets, *extra]
    ]


def _render(
    destination: Path,
    sheet: Sheet,
    extent,
    view,
    shade,
    outlines,
    reach,
    title: str,
    epsg: int,
) -> Path:
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    figure = Figure(figsize=map_sheets.SHEET_SIZE_IN, dpi=map_sheets.SHEET_DPI, facecolor="white")
    FigureCanvasAgg(figure)
    heading = TITLES[sheet.name] + (f" ({sheet.unit})" if sheet.unit else "")
    figure.text(0.04, 0.955, title, fontsize=14, fontweight="bold", va="top")
    figure.text(0.04, 0.915, heading, fontsize=12, va="top", color="#222222")
    axes = figure.add_axes((0.07, 0.11, 0.6, 0.76))
    axes.set_facecolor(map_sheets.BACKGROUND)
    if shade is not None:
        axes.imshow(
            shade,
            extent=view,
            origin="upper",
            cmap=color_ramps.colormap("hillshade"),
            vmin=0,
            vmax=1,
            zorder=0,
        )
    stretch = None
    colour_scale = None
    if sheet.image is not None:
        colours = sheet.image.copy()
    else:
        colour_scale = color_ramps.resolve_scale(
            color_ramps.quantity_style(
                sheet.name, unit=sheet.unit, signed=True if sheet.signed else None
            ),
            sheet.values,
        )
        colours = color_ramps.colourize(sheet.values, colour_scale)
        stretch = colour_scale.limits_basis
    # The terrain stays readable through the values: colour at about four fifths opacity.
    colours[..., 3] = (colours[..., 3] * 0.82).astype(np.uint8)
    axes.imshow(colours, extent=extent, origin="upper", interpolation="nearest", zorder=1)
    for geometry in outlines:
        map_sheets.draw_outline(
            axes, geometry, colour=map_sheets.BOUNDARY_COLOUR, width=1.3, dashes=(5, 3)
        )
    if reach is not None:
        map_sheets.draw_outline(axes, map_sheets.exterior(reach), colour=COVERAGE_COLOUR, width=0.9)
    axes.set_xlim(view[0], view[1])
    axes.set_ylim(view[2], view[3])
    axes.set_aspect("equal", adjustable="box", anchor="C")
    map_sheets.graticule(axes, view, epsg)
    map_sheets.scale_bar(axes, view)
    map_sheets.north_arrow(figure)
    if colour_scale is not None:
        map_sheets.ramp_bar(figure, colour_scale, (0.715, 0.48, 0.028, 0.38), title=heading)
    else:
        figure.legend(
            handles=[Patch(facecolor=colour, label=label) for colour, label in sheet.legend],
            loc="upper left",
            bbox_to_anchor=(0.705, 0.86),
            fontsize=8,
            frameon=False,
            title=heading,
            title_fontsize=9,
        )
    figure.legend(
        handles=[
            Line2D(
                [],
                [],
                color=map_sheets.BOUNDARY_COLOUR,
                lw=1.3,
                dashes=(5, 3),
                label="Licence boundary",
            ),
            Line2D(
                [], [], color=COVERAGE_COLOUR, lw=0.9, label="Gridded reach of the flown blocks"
            ),
        ],
        loc="upper left",
        bbox_to_anchor=(0.705, 0.43),
        fontsize=8,
        frameon=False,
    )
    notes = [*sheet.notes, sheet.caveat, *([f"Stretch: {stretch}."] if stretch else [])]
    map_sheets.wrapped(figure, notes, x=0.71, y=0.335, width=58, bottom=0.075, size=7)
    figure.text(0.04, 0.035, destination.stem, fontsize=7.5, color="#333333")
    destination.unlink(missing_ok=True)
    figure.savefig(destination, dpi=map_sheets.SHEET_DPI, facecolor="white")
    return destination
