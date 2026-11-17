"""Figures for the body-dimension sheet: each body drawn with its dimensions, and the data it fits.

A table of depth and geometric extents asks the reader to picture the body; these pages
draw it. The body is the same cell set its row was measured on, shown three ways - oblique
3-D, plan, and a vertical projection through its geometric minor axis. Dimension lines span
the actual voxel envelope along principal axes; the short axis is a geometric extent, without
establishing geological true thickness. Below it sit the data graphs of the inversion the body
came from: observed and predicted data, the residuals, and the convergence, so the reader can
weigh the fit before weighing the body.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
from matplotlib.collections import PolyCollection
from matplotlib.colors import to_rgb
from matplotlib.lines import Line2D
from matplotlib.ticker import MaxNLocator

from mining_pipeline.core.interpretation import target_geometry as tg
from mining_pipeline.core.interpretation.target_table import BodyCells
from mining_pipeline.products import color_ramps, map_sheets, pdf_map

__all__ = [
    "DPI",
    "FigureSources",
    "body_figure",
    "figure_to_image",
    "ip_data_graphs",
    "magnetic_data_graphs",
    "scope_of",
]

#: The figures are rasterised at the map sheets' resolution, as every package page is.
DPI = map_sheets.SHEET_DPI
#: Body colour by quantity family: warm for magnetisation, purple for chargeability.
BODY_COLOURS = {"MVI": "#b03a2e", "SCALAR": "#ca6f1e", "IP3D": "#6c3483"}
#: One colour per dimension, kept the same in every panel and in the caption.
DIMENSION_COLOURS = {
    "depth": "#1f618d",
    "minor_axis": "#117a65",
    "length": "#b9770e",
    "width": "#7b241c",
}


def figure_to_image(fig) -> pdf_map.PdfImage:
    """Rasterise a matplotlib figure to the PDF writer's RGB image, without touching pyplot."""

    from matplotlib.backends.backend_agg import FigureCanvasAgg

    canvas = FigureCanvasAgg(fig)
    canvas.draw()
    rgba = np.asarray(canvas.buffer_rgba())
    rgb = np.ascontiguousarray(rgba[..., :3])
    return pdf_map.PdfImage(width=int(rgb.shape[1]), height=int(rgb.shape[0]), rgb=rgb.tobytes())


def _figure(width_in: float, height_in: float):
    from matplotlib.figure import Figure

    return Figure(figsize=(width_in, height_in), dpi=DPI, facecolor="white")


def _volume(cells: BodyCells) -> tuple[np.ndarray, np.ndarray]:
    """The body as a padded boolean (nz, ny, nx) volume and the centre of its index-0 cell."""

    cell = cells.cell
    mins = cells.points.min(axis=0)
    index = np.rint((cells.points - mins) / cell).astype(int)
    shape = index.max(axis=0) + 3
    volume = np.zeros((int(shape[2]), int(shape[1]), int(shape[0])), dtype=bool)
    volume[index[:, 2] + 1, index[:, 1] + 1, index[:, 0] + 1] = True
    return volume, mins - cell


def _surface(cells: BodyCells) -> tuple[np.ndarray, np.ndarray]:
    """Triangulated outer surface of the body's cells, in world coordinates."""

    from skimage import measure

    volume, origin = _volume(cells)
    cell = cells.cell
    vertices, faces, _normals, _values = measure.marching_cubes(
        volume.astype(np.float32), level=0.5, spacing=(cell, cell, cell)
    )
    # marching_cubes returns (z, y, x) in index units; index 0 sits at ``origin``.
    xyz = np.column_stack(
        (origin[0] + vertices[:, 2], origin[1] + vertices[:, 1], origin[2] + vertices[:, 0])
    )
    return xyz, faces


@dataclass(frozen=True)
class _Frame:
    axes: np.ndarray
    centroid: np.ndarray
    lower: np.ndarray
    upper: np.ndarray
    qualification: str

    def segment(self, index: int) -> tuple[np.ndarray, np.ndarray]:
        """Centroid-axis endpoints on the two enclosing voxel support planes."""

        direction = np.asarray(self.axes[index], dtype=float)
        return (
            self.centroid + direction * self.lower[index],
            self.centroid + direction * self.upper[index],
        )

    def span(self, index: int) -> float:
        return float(self.upper[index] - self.lower[index])


def _frame(cells: BodyCells) -> _Frame:
    if not math.isfinite(cells.cell) or cells.cell <= 0:
        raise ValueError("body figures require a finite positive lattice cell size")
    # The archive contains uniformly sized lattice cubes, so equal weights are volume weights.
    axes, _extents, centroid = tg.principal_frame(cells.points)
    projected = (cells.points - centroid) @ axes.T
    support = cells.cell / 2.0 * np.abs(axes).sum(axis=1)
    lower = projected.min(axis=0) - support
    upper = projected.max(axis=0) + support
    variances = np.mean(projected**2, axis=0)
    ambiguous = np.isclose(
        variances[:-1], variances[1:], rtol=1e-6, atol=cells.cell**2 * 1e-12
    ).any()
    qualification = (
        "geometric axes unresolved: repeated principal variances; displayed directions are arbitrary"
        if ambiguous
        else "geometric principal-axis envelopes; equal cell-volume weighting"
    )
    return _Frame(axes, centroid, lower, upper, qualification)


def _number(row: Mapping[str, Any], key: str, fallback: float = float("nan")) -> float:
    value = row.get(key)
    return fallback if value is None else float(value)


def _depth_segment(row: Mapping[str, Any], face: str) -> tuple[np.ndarray, np.ndarray] | None:
    depth = _number(row, f"depth_to_{face}_m")
    point = np.asarray(
        [_number(row, f"depth_to_{face}_{axis}_m") for axis in ("easting", "northing", "elevation")]
    )
    if not math.isfinite(depth) or depth < 0 or not np.isfinite(point).all():
        return None
    ground = point.copy()
    ground[2] = _number(row, f"depth_to_{face}_ground_elevation_m", point[2] + depth)
    if not math.isfinite(ground[2]):
        return None
    # A surface-reaching voxel face can extend into air; zero depth is anchored at local ground.
    if face == "top" and depth == 0:
        point[2] = min(point[2], ground[2])
    return ground, point


def _horizontal(vector: np.ndarray, fallback: np.ndarray) -> np.ndarray:
    """Unit horizontal direction of ``vector``; ``fallback`` when it is (near) vertical."""

    flat = np.array([float(vector[0]), float(vector[1])])
    norm = float(np.hypot(*flat))
    if norm < 1e-6:
        flat = np.array([float(fallback[0]), float(fallback[1])])
        norm = float(np.hypot(*flat))
        if norm < 1e-6:
            return np.array([1.0, 0.0])
    return flat / norm


def _metres(value: float) -> str:
    return f"{value:,.0f} m"


def _dimension_2d(
    ax,
    p0,
    p1,
    label: str,
    colour: str,
    *,
    at: str = "middle",
    ha: str = "center",
    va: str = "bottom",
    offset=(0.0, 0.0),
):
    """A double-headed measured line with its label at the middle or at the ``p1`` end."""

    ax.annotate(
        "",
        xy=(float(p1[0]), float(p1[1])),
        xytext=(float(p0[0]), float(p0[1])),
        arrowprops={"arrowstyle": "<->", "color": colour, "lw": 1.5, "shrinkA": 0, "shrinkB": 0},
    )
    anchor = (
        (float(p1[0]), float(p1[1]))
        if at == "end"
        else ((p0[0] + p1[0]) / 2.0, (p0[1] + p1[1]) / 2.0)
    )
    ax.text(
        anchor[0] + offset[0],
        anchor[1] + offset[1],
        label,
        color=colour,
        fontsize=6.8,
        ha=ha,
        va=va,
        bbox={"boxstyle": "round,pad=0.15", "fc": "white", "ec": "none", "alpha": 0.85},
    )


def _dimension_3d(ax, p0, p1, label: str, colour: str):
    ax.plot(
        [p0[0], p1[0]], [p0[1], p1[1]], [p0[2], p1[2]], color=colour, lw=2.2, solid_capstyle="butt"
    )
    for point in (p0, p1):
        ax.scatter([point[0]], [point[1]], [point[2]], color=colour, s=10, depthshade=False)
    # No text in the scene: four labels over a small body overprint each other whatever the
    # view, so the oblique panel names its lines in a colour-keyed legend instead.
    del label


def _oblique_panel(ax, row: Mapping[str, Any], cells: BodyCells, frame: _Frame, colour: str):
    xyz, faces = _surface(cells)
    ax.plot_trisurf(
        xyz[:, 0], xyz[:, 1], faces, xyz[:, 2], color=colour, alpha=0.75, linewidth=0.0, shade=True
    )
    xmin, ymin, zmin = cells.points.min(axis=0) - cells.cell
    xmax, ymax, zmax = cells.points.max(axis=0) + cells.cell
    ground = _number(row, "ground_elevation_m")
    depth = _number(row, "depth_to_top_m")
    pad = 0.25 * max(xmax - xmin, ymax - ymin, 1.0)
    if math.isfinite(ground):
        gx, gy = np.meshgrid((xmin - pad, xmax + pad), (ymin - pad, ymax + pad))
        ax.plot_surface(gx, gy, np.full_like(gx, ground), color="#7f8c8d", alpha=0.18, linewidth=0)
        ground_label = (
            "mean ground reference"
            if "mean" in str(row.get("ground_elevation_basis", ""))
            else "ground reference"
        )
    local_depth = _depth_segment(row, "top")
    if local_depth is not None:
        # Local depth extrema carry their own XY and surface, separate from the mean reference.
        _dimension_3d(
            ax,
            *local_depth,
            "",
            DIMENSION_COLOURS["depth"],
        )
    entries: list[tuple[str, str]] = []
    if math.isfinite(depth):
        entries.append((f"recorded local top depth {_metres(depth)}", DIMENSION_COLOURS["depth"]))
    for index, name in ((0, "length"), (1, "width"), (2, "minor_axis")):
        p0, p1 = frame.segment(index)
        _dimension_3d(ax, p0, p1, "", DIMENSION_COLOURS[name])
        label = "geometric minor axis" if name == "minor_axis" else name
        entries.append((f"{label} {_metres(frame.span(index))}", DIMENSION_COLOURS[name]))
    if math.isfinite(ground):
        entries.append((ground_label, "#7f8c8d"))
    ax.legend(
        handles=[Line2D([0], [0], color=colour_, lw=2.2, label=text) for text, colour_ in entries],
        loc="upper left",
        fontsize=6.5,
        frameon=False,
        bbox_to_anchor=(-0.05, 1.02),
    )
    zlow = min(zmin, _number(row, "elevation_bottom_m", zmin))
    local_ground = local_depth[0][2] if local_depth is not None else zmax
    zhigh = max(zmax, ground if math.isfinite(ground) else zmax, local_ground)
    zhigh += 0.05 * (zmax - zmin + 1.0)
    ax.set_xlim(xmin - pad, xmax + pad)
    ax.set_ylim(ymin - pad, ymax + pad)
    ax.set_zlim(zlow, zhigh)
    # True scale, as every section is drawn; only a body far deeper than it is wide is squeezed,
    # and then the view says it is schematic.
    horizontal_box = (xmax - xmin + 2 * pad, ymax - ymin + 2 * pad)
    vertical_box = max(zhigh - zlow, 1.0)
    aspect_cap = 2.0 * max(horizontal_box)
    schematic = vertical_box > aspect_cap
    # A ground-to-body depth much larger than the footprint otherwise collapses both XY axes.
    # Bounding the display aspect preserves every coordinate and is declared as schematic.
    ax.set_box_aspect(
        (*horizontal_box, min(vertical_box, aspect_cap)),
        zoom=0.95,
    )
    ax.view_init(elev=24, azim=-62)
    ax.set_xlabel("E (m)", fontsize=6.5, labelpad=1)
    ax.set_ylabel("N (m)", fontsize=6.5, labelpad=1)
    ax.set_zlabel("elev (m)", fontsize=6.5, labelpad=1)
    for axis in (ax.xaxis, ax.yaxis, ax.zaxis):
        axis.set_major_locator(MaxNLocator(4))
        axis.get_major_formatter().set_useOffset(False)
        axis.get_major_formatter().set_scientific(False)
    ax.tick_params(labelsize=5.2, pad=0)
    ax.set_title(
        "Oblique view, schematic aspect" if schematic else "Oblique view, true scale",
        fontsize=8,
    )
    return "oblique display aspect is schematic" if schematic else ""


def _plan_panel(ax, cells: BodyCells, frame: _Frame, colour: str):
    volume, origin = _volume(cells)
    footprint = volume.any(axis=0)
    cell = cells.cell
    ny, nx = footprint.shape
    extent = (
        origin[0] - cell / 2.0,
        origin[0] + (nx - 0.5) * cell,
        origin[1] - cell / 2.0,
        origin[1] + (ny - 0.5) * cell,
    )
    shaded = np.where(footprint, 1.0, np.nan)
    ax.imshow(
        shaded,
        extent=extent,
        origin="lower",
        cmap=_solid_cmap(colour),
        vmin=0,
        vmax=1,
        alpha=0.7,
        interpolation="nearest",
    )
    ax.contour(
        np.linspace(extent[0] + cell / 2.0, extent[1] - cell / 2.0, nx),
        np.linspace(extent[2] + cell / 2.0, extent[3] - cell / 2.0, ny),
        footprint.astype(float),
        levels=[0.5],
        colors=[colour],
        linewidths=0.8,
    )
    for index, name in ((0, "length"), (1, "width")):
        p0, p1 = frame.segment(index)
        direction = np.asarray(p1[:2] - p0[:2], dtype=float)
        rightwards = direction[0] >= 0
        _dimension_2d(
            ax,
            p0[:2],
            p1[:2],
            f"{name} {_metres(frame.span(index))}",
            DIMENSION_COLOURS[name],
            at="end",
            ha="left" if rightwards else "right",
            va="bottom" if direction[1] >= 0 else "top",
        )
    ax.set_aspect("equal")
    span = max(extent[1] - extent[0], extent[3] - extent[2])
    cx, cy = (extent[0] + extent[1]) / 2.0, (extent[2] + extent[3]) / 2.0
    ax.set_xlim(cx - 0.62 * span, cx + 0.62 * span)
    ax.set_ylim(cy - 0.62 * span, cy + 0.62 * span)
    ax.set_xlabel("E (m)", fontsize=6.5)
    ax.set_ylabel("N (m)", fontsize=6.5, labelpad=6)
    ax.tick_params(labelsize=5.5)
    ax.ticklabel_format(style="plain", useOffset=False)
    ax.xaxis.set_major_locator(MaxNLocator(5))
    ax.yaxis.set_major_locator(MaxNLocator(6))
    ax.set_title("Plan (north up): length and width", fontsize=8)
    ax.annotate(
        "N",
        xy=(0.94, 0.95),
        xytext=(0.94, 0.80),
        xycoords="axes fraction",
        textcoords="axes fraction",
        ha="center",
        fontsize=7,
        arrowprops={"arrowstyle": "-|>", "color": "black", "lw": 1.0},
    )


def _section_panel(ax, row: Mapping[str, Any], cells: BodyCells, frame: _Frame, colour: str):
    """Vertical projection along the horizontal bearing of the geometric minor axis.

    A vertical minor axis has no horizontal bearing, so the intermediate axis supplies the
    display direction. Neither direction establishes a geological dip or true thickness.
    """

    across = _horizontal(frame.axes[2], frame.axes[1])
    centred = cells.points - frame.centroid
    s = centred[:, 0] * across[0] + centred[:, 1] * across[1]
    z = cells.points[:, 2]
    cell = cells.cell
    half_s = cell / 2.0 * np.abs(across).sum()
    projected_centres = np.unique(np.column_stack((s, z)), axis=0)
    offsets = np.asarray(
        [(-half_s, -cell / 2), (half_s, -cell / 2), (half_s, cell / 2), (-half_s, cell / 2)]
    )
    # A vertical projection of an axis-aligned cube is this exact rectangle. Centre-bin
    # histograms shifted the body by half a cell and lost its rotated horizontal support.
    vertices = projected_centres[:, None, :] + offsets[None, :, :]
    fill = 0.7 * np.asarray(to_rgb(colour)) + 0.3
    ax.add_collection(PolyCollection(vertices, facecolors=[fill], edgecolors="none"))
    ground = _number(row, "ground_elevation_m")
    top = _number(row, "elevation_top_m", float(z.max() + cell / 2.0))
    bottom = _number(row, "elevation_bottom_m", float(z.min() - cell / 2.0))
    s_min, s_max = float(s.min() - half_s), float(s.max() + half_s)
    s_pad = 0.3 * max(s_max - s_min, cell)
    s_lo, s_hi = s_min - s_pad, s_max + s_pad
    entries: list[tuple[str, str]] = []
    if math.isfinite(ground):
        ax.plot([s_lo, s_hi], [ground, ground], color="#566573", lw=1.0)
        ground_label = (
            "mean ground reference"
            if "mean" in str(row.get("ground_elevation_basis", ""))
            else "ground reference"
        )
        entries.append((ground_label, "#566573"))
    local_surfaces = []
    for face, colour_ in (
        ("top", DIMENSION_COLOURS["depth"]),
        ("bottom", "#2e4053"),
    ):
        segment = _depth_segment(row, face)
        if segment is None:
            continue
        local_ground, face_point = segment
        local_surfaces.append(local_ground[2])
        distance = float((face_point[:2] - frame.centroid[:2]) @ across)
        _dimension_2d(
            ax,
            (distance, local_ground[2]),
            (distance, face_point[2]),
            "",
            colour_,
        )
        entries.append((f"{face} depth {_metres(_number(row, f'depth_to_{face}_m'))}", colour_))
    # This envelope span remains geometric even when another product supplies a geological plane.
    p0, p1 = frame.segment(2)
    normal_plane = np.array(
        [
            (p0 - frame.centroid)[0] * across[0] + (p0 - frame.centroid)[1] * across[1],
            (p1 - frame.centroid)[0] * across[0] + (p1 - frame.centroid)[1] * across[1],
        ]
    )
    _dimension_2d(
        ax,
        (normal_plane[0], p0[2]),
        (normal_plane[1], p1[2]),
        "",
        DIMENSION_COLOURS["minor_axis"],
    )
    entries.append(
        (f"geometric minor axis {_metres(frame.span(2))}", DIMENSION_COLOURS["minor_axis"])
    )
    vertical = _number(row, "vertical_extent_m", top - bottom)
    x_vert = s_lo + 0.28 * (s_hi - s_lo)
    _dimension_2d(
        ax,
        (x_vert, top),
        (x_vert, bottom),
        "",
        "#4d5656",
    )
    entries.append((f"vertical extent {_metres(vertical)}", "#4d5656"))
    ax.legend(
        handles=[Line2D([0], [0], color=colour_, lw=1.5, label=text) for text, colour_ in entries],
        loc="upper right",
        fontsize=6.5,
        framealpha=0.95,
    )
    ax.set_xlim(s_lo, s_hi)
    zmin = min(bottom, z.min() - cell, float(min(p0[2], p1[2]))) - 0.1 * max(top - bottom, cell)
    zmax = max(ground if math.isfinite(ground) else top, float(max(p0[2], p1[2])), *local_surfaces)
    zmax += 0.15 * max(top - bottom, cell)
    ax.set_ylim(zmin, zmax)
    # True scale, as every section is drawn: the limits above are what must show, and the
    # shorter of the two is widened about its middle until a metre is as long up as across.
    ax.set_aspect("equal", adjustable="datalim")
    ax.set_xlabel("projected distance from centroid (m)", fontsize=6.5)
    ax.set_ylabel("elevation (m)", fontsize=6.5)
    ax.tick_params(labelsize=5.5)
    ax.set_title("Vertical projection: geometric minor axis, true scale", fontsize=8)


@lru_cache(maxsize=8)
def _solid_cmap(colour: str):
    from matplotlib.colors import ListedColormap

    return ListedColormap([colour, colour])


def body_figure(row: Mapping[str, Any], cells: BodyCells, *, method: str) -> pdf_map.PdfImage:
    """The same archived voxel body in three views, with qualified geometric envelope spans."""

    colour = BODY_COLOURS.get(method, "#555555")
    frame = _frame(cells)
    fig = _figure(10.0, 3.8)
    grid = fig.add_gridspec(1, 3, width_ratios=(1.35, 1.0, 1.0), wspace=0.42)
    oblique = fig.add_subplot(grid[0, 0], projection="3d")
    aspect_note = _oblique_panel(oblique, row, cells, frame, colour)
    _plan_panel(fig.add_subplot(grid[0, 1]), cells, frame, colour)
    _section_panel(fig.add_subplot(grid[0, 2]), row, cells, frame, colour)
    qualification = "; ".join(value for value in (frame.qualification, aspect_note) if value)
    fig.text(0.02, 0.02, qualification, fontsize=6.5, color="#566573")
    fig.subplots_adjust(left=0.02, right=0.98, bottom=0.14, top=0.9)
    return figure_to_image(fig)


# --------------------------------------------------------------------------- data graphs


def _histogram_panel(ax, values: np.ndarray, *, label: str, colour: str, unit: str):
    finite = values[np.isfinite(values)]
    if finite.size:
        ax.hist(finite, bins=40, color=colour, alpha=0.8)
        rms = float(np.sqrt(np.mean(np.square(finite))))
        ax.axvline(0.0, color="black", lw=0.8)
        ax.text(
            0.97,
            0.93,
            f"RMS {rms:.2f} {unit}\nn = {finite.size:,}",
            transform=ax.transAxes,
            ha="right",
            va="top",
            fontsize=6.5,
        )
    ax.set_xlabel(label, fontsize=6.5)
    ax.set_ylabel("count", fontsize=6.5)
    ax.tick_params(labelsize=5.5)
    ax.set_title("Residuals", fontsize=8)


def _convergence_panel(
    ax, histories: Mapping[str, Mapping[str, Any]], targets: Mapping[str, float]
):
    drawn = False
    for name, history in histories.items():
        phi_d = np.asarray(history.get("phi_d", ()), dtype=float)
        if not phi_d.size:
            continue
        ax.semilogy(np.arange(1, phi_d.size + 1), phi_d, marker="o", ms=2.5, lw=1.2, label=name)
        drawn = True
        target = targets.get(name)
        if target is not None and math.isfinite(float(target)) and float(target) > 0:
            ax.axhline(float(target), color="grey", lw=0.8, ls="--")
    if drawn:
        ax.legend(fontsize=6, frameon=False)
    else:
        ax.text(0.5, 0.5, "no convergence history recorded", ha="center", va="center", fontsize=7)
    ax.set_xlabel("iteration", fontsize=6.5)
    ax.set_ylabel("data misfit (phi_d)", fontsize=6.5)
    ax.tick_params(labelsize=5.5)
    ax.set_title("Convergence; dashed = target", fontsize=8)


def _plan_scatter(ax, x, y, values, *, title: str, vmin: float, vmax: float, unit: str):
    scatter = ax.scatter(
        x,
        y,
        c=values,
        s=3,
        cmap=color_ramps.colormap("magnetic_anomaly"),
        vmin=vmin,
        vmax=vmax,
        linewidths=0,
    )
    ax.set_aspect("equal")
    ax.set_title(title, fontsize=8)
    ax.tick_params(labelsize=5.5)
    ax.ticklabel_format(style="plain", useOffset=False)
    ax.set_xlabel("E (m)", fontsize=6.5)
    bar = ax.figure.colorbar(scatter, ax=ax, fraction=0.046, pad=0.02)
    bar.ax.tick_params(labelsize=5.5)
    bar.set_label(unit, fontsize=6.5)


def magnetic_data_graphs(
    residuals, histories: Mapping[str, Mapping[str, Any]], *, heading: str
) -> pdf_map.PdfImage:
    """Observed and predicted field in plan, the residual histogram, and the convergence."""

    fig = _figure(10.0, 2.4)
    axes = fig.subplots(1, 4, gridspec_kw={"width_ratios": (1.15, 1.15, 0.9, 0.9), "wspace": 0.45})
    observed = residuals["observed_nt"].to_numpy(float)
    predicted = residuals["predicted_nt"].to_numpy(float)
    x = residuals["easting_m"].to_numpy(float)
    y = residuals["northing_m"].to_numpy(float)
    # The observed and predicted field are magnetic field maps: one rainbow stretch for both, so
    # a colour is the same value in either.
    low, high = color_ramps.stretch_limits(np.concatenate((observed, predicted)), "magnitude")
    _plan_scatter(axes[0], x, y, observed, title="Observed (nT)", vmin=low, vmax=high, unit="nT")
    _plan_scatter(axes[1], x, y, predicted, title="Predicted (nT)", vmin=low, vmax=high, unit="nT")
    axes[1].set_yticklabels([])
    _histogram_panel(
        axes[2],
        observed - predicted,
        label="observed - predicted (nT)",
        colour="#5d6d7e",
        unit="nT",
    )
    _convergence_panel(axes[3], histories, {name: float(len(observed)) for name in histories})
    fig.suptitle(heading, fontsize=8.5, x=0.01, ha="left", y=0.99)
    fig.subplots_adjust(left=0.05, right=0.99, bottom=0.2, top=0.8)
    return figure_to_image(fig)


def ip_data_graphs(readings, metadata: Mapping[str, Any], *, heading: str) -> pdf_map.PdfImage:
    """DC and IP observed against predicted, the normalised residuals, and the convergence."""

    fig = _figure(10.0, 2.4)
    axes = fig.subplots(1, 4, gridspec_kw={"wspace": 0.45})
    r_obs = readings["r_ohm"].to_numpy(float)
    r_pred = readings["r_predicted_ohm"].to_numpy(float)
    m_obs = readings["m_mv_v"].to_numpy(float)
    m_pred = readings["m_predicted_mv_v"].to_numpy(float)
    positive = (r_obs > 0) & (r_pred > 0)
    axes[0].loglog(r_obs[positive], r_pred[positive], ".", ms=2.5, color="#1f618d", alpha=0.7)
    if positive.any():
        lo, hi = float(np.nanmin(r_obs[positive])), float(np.nanmax(r_obs[positive]))
        axes[0].plot([lo, hi], [lo, hi], color="black", lw=0.8)
    axes[0].set_xlabel("observed resistance (ohm)", fontsize=6.5)
    axes[0].set_ylabel("predicted (ohm)", fontsize=6.5)
    axes[0].set_title("DC: observed vs predicted", fontsize=8)
    axes[1].plot(m_obs, m_pred, ".", ms=2.5, color="#6c3483", alpha=0.7)
    finite = np.isfinite(m_obs) & np.isfinite(m_pred)
    if finite.any():
        # A handful of wild readings would squash every other point into a corner; the axes
        # follow the central 99% and the histogram beside them carries the outliers.
        both = np.concatenate((m_obs[finite], m_pred[finite]))
        lo, hi = float(np.percentile(both, 0.5)), float(np.percentile(both, 99.5))
        axes[1].plot([lo, hi], [lo, hi], color="black", lw=0.8)
        axes[1].set_xlim(lo, hi)
        axes[1].set_ylim(lo, hi)
    axes[1].set_xlabel("observed chargeability (mV/V)", fontsize=6.5)
    axes[1].set_ylabel("predicted (mV/V)", fontsize=6.5)
    axes[1].set_title("IP: observed vs predicted", fontsize=8)
    for axis in axes[:2]:
        axis.tick_params(labelsize=5.5)
    dc_norm = readings["dc_normalised_residual"].to_numpy(float)
    ip_norm = readings["ip_normalised_residual"].to_numpy(float)
    axes[2].hist(dc_norm[np.isfinite(dc_norm)], bins=40, alpha=0.6, color="#1f618d", label="DC")
    axes[2].hist(ip_norm[np.isfinite(ip_norm)], bins=40, alpha=0.6, color="#6c3483", label="IP")
    axes[2].axvline(0.0, color="black", lw=0.8)
    axes[2].legend(fontsize=6, frameon=False)
    axes[2].set_xlabel("normalised residual (residual / uncertainty)", fontsize=6.5)
    axes[2].set_ylabel("count", fontsize=6.5)
    axes[2].set_title(
        f"Residuals: nRMS DC {metadata.get('dc', {}).get('normalised_rms', float('nan')):.2f}, "
        f"IP {metadata.get('ip', {}).get('normalised_rms', float('nan')):.2f}",
        fontsize=8,
    )
    axes[2].tick_params(labelsize=5.5)
    histories = {
        name: metadata.get(name, {}).get("history", {}) for name in ("dc", "ip") if name in metadata
    }
    targets = {
        name: float(metadata.get(name, {}).get("target_phi_d", float("nan"))) for name in histories
    }
    _convergence_panel(axes[3], histories, targets)
    fig.suptitle(heading, fontsize=8.5, x=0.01, ha="left", y=0.99)
    fig.subplots_adjust(left=0.05, right=0.99, bottom=0.2, top=0.8)
    return figure_to_image(fig)


# --------------------------------------------------------------------------- sources


def scope_of(target_id: str) -> tuple[str, str] | None:
    """``(inversion scope, tag)`` a body's id points at: ``B02-MVI-01`` -> ``block_MAG_B02``,
    ``G01-SCALAR-02`` -> ``block_GROUND_B01``, ``IP3D-01`` -> ``IP_3D``."""

    parts = str(target_id).split("-")
    if parts[0] == "IP3D":
        return "IP_3D", "IP3D"
    if len(parts) < 3 or parts[1] not in {"MVI", "SCALAR"}:
        return None
    prefix = parts[0]
    if prefix == "regional":
        # A single-block campaign inverts as one ``regional`` scope with no block token.
        return "regional", parts[1]
    if prefix.startswith("G"):
        return f"block_GROUND_B{prefix[1:]}", parts[1]
    return f"block_MAG_{prefix}", parts[1]


@dataclass
class FigureSources:
    """Where a body's data graphs come from: the campaign folder and its data prefix.

    Graphs are per inversion scope, so bodies from the same block share one image; it is
    rendered once and reused.
    """

    deliverables: Path
    data_prefix: str

    def __post_init__(self) -> None:
        self._cache: dict[tuple[str, str], pdf_map.PdfImage | None] = {}

    def graphs_for(self, target_id: str) -> pdf_map.PdfImage | None:
        located = scope_of(target_id)
        if located is None:
            return None
        if located not in self._cache:
            self._cache[located] = self._render(*located)
        return self._cache[located]

    def _render(self, scope: str, tag: str) -> pdf_map.PdfImage | None:
        import pandas as pd

        root = Path(self.deliverables)
        if scope == "IP_3D":
            from mining_pipeline.core.ip.storage import MANIFEST, read_collection

            with read_collection(root, self.data_prefix, "3D") as folder:
                base = folder if (folder / MANIFEST).is_file() else root
                data = base / f"{self.data_prefix}_Phase11_IP_Inversion_3D_Data_v01.parquet"
                meta = folder / "IP_3D_Inversion_Metadata_v01.json"
                if not data.is_file() or not meta.is_file():
                    return None
                metadata = json.loads(meta.read_text(encoding="utf-8"))
                lines = ", ".join(
                    str(item.get("line_id", item)) if isinstance(item, dict) else str(item)
                    for item in metadata.get("lines", ())
                )
                return ip_data_graphs(
                    pd.read_parquet(data),
                    metadata,
                    heading=f"Joint 3-D DC/IP inversion, lines {lines}: {metadata.get('readings', '?')} "
                    "readings",
                )
        stem = "MVI" if tag == "MVI" else "Scalar"
        data = root / "inversion" / scope / f"{scope}_{stem}_Data_Residuals_v01.parquet"
        meta = root / "inversion" / scope / f"{scope}_Inversion_Metadata_v01.json"
        if not data.is_file() or not meta.is_file():
            return None
        metadata = json.loads(meta.read_text(encoding="utf-8"))
        convergence = metadata.get("convergence", {})
        if tag == "MVI":
            mvi = convergence.get("mvi") or {}
            histories = {
                name: (mvi.get(name) or {}).get("history") or {}
                for name in ("cartesian", "spherical")
                if (mvi.get(name) or {}).get("history")
            }
            fit = metadata.get("fit", {}).get("mvi_normalized_rmse")
        else:
            histories = {"scalar": (convergence.get("scalar") or {}).get("history") or {}}
            fit = metadata.get("fit", {}).get("scalar_normalized_rmse")
        platform = metadata.get("platform", "")
        heading = (
            f"{scope.removeprefix('block_').replace('_', '-')} {tag} inversion"
            + (f", {platform}" if platform else "")
            + f": {metadata.get('observations', '?')} block-averaged readings"
            + (f", nRMS {float(fit):.2f}" if isinstance(fit, int | float) else "")
        )
        return magnetic_data_graphs(pd.read_parquet(data), histories, heading=heading)
