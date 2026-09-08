"""Inversion QC, model sections and Euler depth sheets for the anomaly atlas.

These are the pages a geophysical reviewer turns to before believing a body: does the model fit
the data and where does it not (observed, predicted, misfit, normalised-residual histogram,
convergence); what does the model look like in a vertical cut through each core and along the
IP lines, with the depth of investigation hatched and the proposed holes projected; and do the
inversion-free Euler depths agree with the inverted core tops.
"""

from __future__ import annotations

import contextlib
import math
import textwrap
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core import color_ramps, pdf_map
from mining_pipeline.core.geological_model import CAVEAT as CAVEAT_GEO
from mining_pipeline.core.ip_inversion import CAVEAT as CAVEAT_IP
from mining_pipeline.core.ip_inversion import POLE_POLE_DEPTH_FRACTION
from mining_pipeline.core.magnetics import bodies as iso_bodies
from mining_pipeline.core.magnetics import euler as euler_module
from mining_pipeline.core.magnetics import sections as section_module
from mining_pipeline.core.magnetics import units
from mining_pipeline.core.magnetics.anomalies import grid_axes

PAGE_WIDTH, PAGE_HEIGHT = 842.0, 595.0
LEGEND_X = 664.0
SPECTRUM = color_ramps.ROLES["magnitude"]
DIVERGING = color_ramps.ROLES["signed"]
FOOTER = "Provisional, non-scoring magnetic interpretation."
RTP_CAVEAT = (
    "Reduction to the pole assumes the sources are magnetised along the inducing field; where "
    "remanence is present the pole-reduced anomaly sits displaced from its source, so read it "
    "beside the MVI remanent fraction."
)
#: Cells whose DOI index exceeds this are drawn hatched: the data no longer decide their value.
DOI_DISPLAY_THRESHOLD = 0.4
SI_MARKERS = {1.0: "square", 2.0: "diamond", 3.0: "circle"}


def _atlas():
    from mining_pipeline.products import magnetic_atlas

    return magnetic_atlas


def _place(name: str, x: float, y: float, width: float, height: float) -> list[str]:
    return ["q", f"{width:.3f} 0 0 {height:.3f} {x:.3f} {y:.3f} cm", f"/{name} Do", "Q"]


def _rect(
    x: float, y: float, width: float, height: float, *, stroke: str = "0.3 0.3 0.3"
) -> list[str]:
    return [f"{stroke} RG", "0.6 w", f"{x:.2f} {y:.2f} {width:.2f} {height:.2f} re S"]


def _header(title: str, subtitle: str, page_number: int) -> list[str]:
    return [
        "1 1 1 rg",
        f"0 0 {PAGE_WIDTH:.2f} {PAGE_HEIGHT:.2f} re f",
        "0 0 0 rg",
        pdf_map.pdf_text(48, 560, title, 15),
        pdf_map.pdf_text(48, 544, subtitle, 8),
        pdf_map.pdf_text(48, 30, FOOTER, 8),
        pdf_map.pdf_text(760, 30, f"Page {page_number}", 8),
    ]


def _notes(content: list[str], x: float, y: float, notes, *, width: int = 34, size: float = 6.0):
    for note in notes:
        for line in textwrap.wrap(str(note), width):
            content.append(pdf_map.pdf_text(x, y, line, size))
            y -= size * 1.42
        y -= 3
    return y


# --------------------------------------------------------------------------- inversion QC


def inversion_qc_pages(
    inversion_dir: Path, subtitle: str, first_page: int
) -> list[pdf_map.PdfPage]:
    """One QC sheet per inverted model (scalar, MVI) of every scope that wrote residuals."""

    import pandas as pd

    inversion_dir = Path(inversion_dir)
    if not inversion_dir.is_dir():
        return []
    pages: list[pdf_map.PdfPage] = []
    for scope_dir in sorted(path for path in inversion_dir.iterdir() if path.is_dir()):
        metadata = iso_bodies.scope_metadata(scope_dir)
        if not metadata:
            continue
        scope = scope_dir.name
        for label, stem, history_path, fit_key in (
            ("scalar susceptibility", "Scalar", ("scalar",), "scalar"),
            ("magnetisation vector (MVI)", "MVI", ("mvi", "spherical"), "mvi"),
        ):
            path = scope_dir / f"{scope}_{stem}_Data_Residuals_v01.parquet"
            if not path.is_file():
                continue
            try:
                frame = pd.read_parquet(path)
            except (OSError, ValueError):
                continue
            needed = {"easting_m", "northing_m", "observed_nt", "predicted_nt", "residual_nt"}
            if not needed.issubset(frame.columns) or frame.empty:
                continue
            pages.append(
                _qc_page(
                    scope,
                    label,
                    frame,
                    metadata,
                    history_path,
                    fit_key,
                    subtitle,
                    first_page + len(pages),
                )
            )
    return pages


def _bin_image(x, y, values, side: float, ramp, vmin: float, vmax: float):
    """Block means painted as one image on a ``side`` m raster, and the world extent it covers."""

    atlas = _atlas()
    xmin, ymin = float(np.nanmin(x)), float(np.nanmin(y))
    columns = int(math.floor((float(np.nanmax(x)) - xmin) / side)) + 1
    rows = int(math.floor((float(np.nanmax(y)) - ymin) / side)) + 1
    grid = np.full((rows, columns), np.nan)
    ix = np.clip(np.floor((x - xmin) / side).astype(int), 0, columns - 1)
    iy = np.clip(np.floor((y - ymin) / side).astype(int), 0, rows - 1)
    grid[iy, ix] = values
    image = atlas._render_image(np.flipud(grid), ramp, vmin, vmax, opacity=1.0)
    return image, (xmin, ymin, xmin + columns * side, ymin + rows * side)


def _history_of(metadata: dict, path: tuple[str, ...]) -> dict[str, Any]:
    node: Any = metadata.get("convergence", {})
    for key in path:
        node = node.get(key, {}) if isinstance(node, dict) else {}
    if not isinstance(node, dict):
        return {}
    history = node.get("history")
    if isinstance(history, dict):
        return {
            k: [float(v) for v in history.get(k, []) if v is not None]
            for k in ("beta", "phi_d", "phi_m")
        }
    return {"final": node} if node else {}


def _qc_page(scope, label, frame, metadata, history_path, fit_key, subtitle, page_number):
    atlas = _atlas()
    x = frame["easting_m"].to_numpy(float)
    y = frame["northing_m"].to_numpy(float)
    observed = frame["observed_nt"].to_numpy(float)
    predicted = frame["predicted_nt"].to_numpy(float)
    residual = frame["residual_nt"].to_numpy(float)
    if "uncertainty_nt" in frame:
        sigma = frame["uncertainty_nt"].to_numpy(float)
    else:
        sigma = np.full(len(frame), float(metadata.get("uncertainty_median_nt") or 1.0))
    sigma = np.where(
        np.isfinite(sigma) & (sigma > 0),
        sigma,
        np.nanmedian(sigma[sigma > 0]) if (sigma > 0).any() else 1.0,
    )
    count = len(frame)
    span_x = max(float(np.ptp(x)), 1.0)
    span_y = max(float(np.ptp(y)), 1.0)
    side = max(math.sqrt(span_x * span_y / max(count, 1)), 1.0)
    content = _header(f"Inversion QC: {scope}, {label}", subtitle, page_number)
    limit = float(np.nanpercentile(np.abs(np.concatenate((observed, predicted))), 99.0)) or 1.0
    misfit_limit = float(np.nanpercentile(np.abs(residual), 98.0)) or 1.0
    images: dict[str, pdf_map.PdfImage] = {}
    panels = (
        ("Observed (nT)", observed, DIVERGING, -limit, limit),
        ("Predicted (nT)", predicted, DIVERGING, -limit, limit),
        ("Misfit: observed - predicted (nT)", residual, DIVERGING, -misfit_limit, misfit_limit),
    )
    panel_w, panel_h, bottom = 186.0, 200.0, 300.0
    for index, (title, values, ramp, vmin, vmax) in enumerate(panels):
        left = 48.0 + index * 262.0
        image, extent = _bin_image(x, y, values, side, ramp, vmin, vmax)
        name = f"Qc{index}"
        images[name] = image
        ex = extent[2] - extent[0]
        ey = extent[3] - extent[1]
        scale = min(panel_w / ex, panel_h / ey)
        width, height = ex * scale, ey * scale
        px = left + (panel_w - width) / 2.0
        py = bottom + (panel_h - height) / 2.0
        content.append(pdf_map.pdf_text(left, bottom + panel_h + 8, title, 8.5))
        content.extend(_place(name, px, py, width, height))
        content.extend(_rect(left, bottom, panel_w, panel_h))
        content.append("0 0 0 rg")
        content.append(pdf_map.pdf_text(left, bottom - 9, f"{extent[0]:,.0f} E", 5.5))
        content.append(
            pdf_map.pdf_text(left + panel_w - 46, bottom - 9, f"{extent[2]:,.0f} E", 5.5)
        )
        content.append(pdf_map.pdf_text(left - 2, bottom + panel_h - 6, f"{extent[3]:,.0f} N", 5.5))
        content.extend(
            atlas._colour_bar(left + panel_w + 8, bottom + 20, panel_h - 50, ramp, vmin, vmax, "nT")
        )
    # Normalised residual histogram against the unit normal the chi-factor-one fit expects.
    normalised = residual / sigma
    finite = normalised[np.isfinite(normalised)]
    hx, hy, hw, hh = 48.0, 80.0, 330.0, 160.0
    content.append(
        pdf_map.pdf_text(
            hx, hy + hh + 8, "Normalised residual (observed - predicted) / uncertainty", 8.5
        )
    )
    edges = np.arange(-5.0, 5.01, 0.25)
    counts, _ = np.histogram(np.clip(finite, -4.999, 4.999), bins=edges)
    expected = (
        len(finite) * 0.25 * np.exp(-0.5 * ((edges[:-1] + 0.125) ** 2)) / math.sqrt(2 * math.pi)
    )
    top = max(float(counts.max()) if counts.size else 1.0, float(expected.max()), 1.0)
    bar_w = hw / len(counts)
    for index, value in enumerate(counts):
        height = hh * 0.9 * value / top
        content.append(
            f"0.35 0.55 0.85 rg {hx + index * bar_w:.2f} {hy:.2f} {bar_w * 0.9:.2f} {height:.2f} re f"
        )
    content.extend(("0.85 0.15 0.15 RG", "0.9 w"))
    for index, value in enumerate(expected):
        px = hx + (index + 0.5) * bar_w
        py = hy + hh * 0.9 * value / top
        content.append(f"{px:.2f} {py:.2f} {'m' if index == 0 else 'l'}")
    content.append("S")
    content.extend(_rect(hx, hy, hw, hh))
    content.append("0 0 0 rg")
    for tick in (-4, -2, 0, 2, 4):
        px = hx + (tick + 5.0) / 10.0 * hw
        content.append(f"{px:.2f} {hy:.2f} m {px:.2f} {hy - 3:.2f} l S")
        content.append(pdf_map.pdf_text(px - 4, hy - 11, f"{tick:+d}" if tick else "0", 6))
    mean = float(np.mean(finite)) if finite.size else float("nan")
    std = float(np.std(finite)) if finite.size else float("nan")
    rmse = float(np.sqrt(np.mean(residual**2)))
    nrms = float(np.sqrt(np.mean((residual / sigma) ** 2)))
    content.append(
        pdf_map.pdf_text(
            hx + 6,
            hy + hh - 12,
            f"n = {count:,}; mean {mean:+.2f}, sd {std:.2f} (unit normal expected); "
            f"RMSE {rmse:.2f} nT; normalised RMSE {nrms:.2f}",
            6.5,
        )
    )
    content.append(
        pdf_map.pdf_text(hx + 6, hy + hh - 22, "blue: data; red: N(0,1) for the same count", 6)
    )
    # Convergence: data misfit per iteration against the chi-factor-one target.
    cx, cy, cw, ch = 440.0, 80.0, 354.0, 160.0
    content.append(
        pdf_map.pdf_text(
            cx,
            cy + ch + 8,
            "Convergence: data misfit phi_d, model norm phi_m and beta per iteration (log10)",
            8.5,
        )
    )
    history = _history_of(metadata, history_path)
    target = float(metadata.get("observations") or count)
    phi_d = history.get("phi_d") or []
    content.extend(_rect(cx, cy, cw, ch))
    if phi_d:
        series = {
            "phi_d": (phi_d, "0.1 0.1 0.6", "[] 0 d"),
            "phi_m": (history.get("phi_m") or [], "0.1 0.55 0.2", "[3 2] 0 d"),
            "beta": (history.get("beta") or [], "0.5 0.5 0.5", "[1 2] 0 d"),
        }
        positive = [v for values, _c, _d in series.values() for v in values if v > 0]
        lo = math.floor(math.log10(min(positive + [target]))) if positive else 0
        hi = math.ceil(math.log10(max(positive + [target]))) if positive else 1
        hi = max(hi, lo + 1)
        iterations = max(len(phi_d), 2)

        def px_of(i: int) -> float:
            return cx + 12 + (cw - 24) * i / (iterations - 1)

        def py_of(v: float) -> float:
            return cy + 8 + (ch - 16) * (math.log10(max(v, 10.0**lo)) - lo) / (hi - lo)

        content.extend(("0.85 0.15 0.15 RG", "0.6 w", "[4 2] 0 d"))
        content.append(f"{cx:.2f} {py_of(target):.2f} m {cx + cw:.2f} {py_of(target):.2f} l S")
        content.append("0 0 0 rg")
        content.append(
            pdf_map.pdf_text(
                cx + cw - 118, py_of(target) + 3, f"target phi_d = N = {target:,.0f}", 6
            )
        )
        for values, colour, dash in series.values():
            if not values:
                continue
            content.extend((f"{colour} RG", "1.0 w", dash))
            started = False
            for i, v in enumerate(values[:iterations]):
                if not (v > 0 and math.isfinite(v)):
                    continue
                content.append(f"{px_of(i):.2f} {py_of(v):.2f} {'l' if started else 'm'}")
                started = True
            if started:
                content.append("S")
        content.append("[] 0 d")
        content.append("0 0 0 rg")
        for decade in range(lo, hi + 1):
            py = py_of(10.0**decade)
            content.append(f"{cx:.2f} {py:.2f} m {cx - 3:.2f} {py:.2f} l S")
            content.append(pdf_map.pdf_text(cx - 16, py - 2, f"{decade}", 6))
        for i in range(0, iterations, max(1, iterations // 8)):
            content.append(pdf_map.pdf_text(px_of(i) - 3, cy - 10, f"{i + 1}", 6))
        content.append(pdf_map.pdf_text(cx + cw - 40, cy - 10, "iteration", 6))
        content.append(
            pdf_map.pdf_text(
                cx + 6,
                cy + ch - 12,
                f"{len(phi_d)} iterations; final phi_d {phi_d[-1]:,.0f}"
                + (f", beta {history['beta'][-1]:.3g}" if history.get("beta") else "")
                + "; blue phi_d, green dashed phi_m, grey dotted beta",
                6.5,
            )
        )
    else:
        final = history.get("final", {}) if isinstance(history, dict) else {}
        content.append("0 0 0 rg")
        _notes(
            content,
            cx + 8,
            cy + ch - 16,
            (
                "No per-iteration history was recorded for this model (the run predates convergence "
                "logging); the final state is:",
                f"iterations {final.get('iterations', 'n/a')} of {final.get('maximum_iterations', 'n/a')}; "
                f"phi_d {final.get('phi_d', float('nan')):,.0f} against a target of {target:,.0f}; "
                f"phi_m {final.get('phi_m', float('nan')):,.0f}; beta {final.get('beta', float('nan')):.3g}.",
            ),
            width=80,
            size=6.5,
        )
    fit = metadata.get("fit", {})
    doi = metadata.get("depth_of_investigation") or {}
    constraints = metadata.get("constraints") or {}
    cutoff = metadata.get("display_cutoff") or {}
    field = metadata.get("inducing_field") or {}
    facts = [
        f"Fit: RMSE {fit.get(f'{fit_key}_rmse_nt', float('nan')):.2f} nT, normalised RMSE "
        f"{fit.get(f'{fit_key}_normalized_rmse', float('nan')):.2f}; uncertainty "
        f"{metadata.get('uncertainty_min_nt', float('nan')):.1f}-{metadata.get('uncertainty_max_nt', float('nan')):.1f} nT "
        f"({metadata.get('uncertainty', 'basis not recorded')}). Mesh: {metadata.get('active_cells', 0):,} active "
        f"octree cells, base cell {metadata.get('base_cell_m', float('nan')):.1f} m, core depth {metadata.get('depth_core_m', float('nan')):.0f} m.",
        f"Depth of investigation: {doi.get('status', 'NOT COMPUTED')}"
        + (
            f", threshold {doi['threshold']:g}, DOI depth {doi.get('doi_depth_m', float('nan')):.0f} m"
            if doi.get("threshold") is not None
            else ""
        )
        + f". Constraints: {constraints.get('status', 'NONE')} ({constraints.get('constrained_cells', 0):,} cells). "
        + (
            f"Display cutoff: sensitivity below P{cutoff['min_sensitivity_percentile']:g} blanked in voxels, shells and sections."
            if isinstance(cutoff.get("min_sensitivity_percentile"), int | float)
            else "Display cutoff: not recorded for this run."
        )
        + (
            f" Inducing field {field['amplitude_nt']:,.0f} nT, inclination {field['inclination_deg']:.1f}, declination {field['declination_deg']:.1f}"
            f" (H = {field.get('h_a_per_m', 0.0):.1f} A/m)."
            if field.get("amplitude_nt")
            else ""
        ),
    ]
    y = 62.0
    for fact in facts:
        for line in textwrap.wrap(fact, 175):
            content.append(pdf_map.pdf_text(48, y, line, 6.2))
            y -= 7.5
    return pdf_map.PdfPage("\n".join(content), images)


# --------------------------------------------------------------------------- model sections


def section_pages(
    output_dir: Path,
    prefix: str,
    *,
    epsg: int,
    grids: dict[str, np.ndarray],
    transform,
    terrain_of,
    parts,
    ip_lines,
    collars,
    boundary,
    subtitle: str,
    first_page: int,
    count: int = 4,
    cutoff_percentile: float | None = None,
    historical=None,
) -> tuple[list[pdf_map.PdfPage], Path | None]:
    """Plan the sections, write their lines beside the campaign, and render one sheet each."""

    import pandas as pd

    output_dir = Path(output_dir)
    inversion_dir = output_dir / "inversion"
    if not inversion_dir.is_dir():
        return [], None
    lines = section_module.plan_sections(parts, ip_lines, count=count)
    if not lines:
        return [], None
    scopes: dict[str, dict[str, Any]] = {}
    core_depths: dict[str, float] = {}
    residuals: dict[str, Any] = {}
    field_nt: float | None = None
    for scope_dir in sorted(path for path in inversion_dir.iterdir() if path.is_dir()):
        try:
            loaded = section_module.load_scope_grids(
                scope_dir, epsg=epsg, terrain_of=terrain_of, cutoff_percentile=cutoff_percentile
            )
        except Exception:  # noqa: BLE001 - a scope without a readable model has no section
            continue
        if loaded:
            scopes[scope_dir.name] = loaded
            metadata = iso_bodies.scope_metadata(scope_dir)
            core_depths[scope_dir.name] = float(metadata.get("depth_core_m") or 0.0)
            field_nt = field_nt or (metadata.get("inducing_field") or {}).get("amplitude_nt")
            parquet = scope_dir / f"{scope_dir.name}_Scalar_Data_Residuals_v01.parquet"
            if parquet.is_file():
                with contextlib.suppress(OSError, ValueError, KeyError):
                    residuals[scope_dir.name] = pd.read_parquet(
                        parquet, columns=["easting_m", "northing_m", "observed_nt", "predicted_nt"]
                    )
    if not scopes:
        return [], None
    written = section_module.write_sections(output_dir, prefix, epsg, lines)
    residual = grids.get("residual_tmi")
    pages = []
    for index, line in enumerate(lines):
        scope = _scope_for(line, scopes)
        pages.append(
            _section_page(
                line,
                lines,
                scopes[scope],
                scope,
                residual_grid=residual,
                transform=transform,
                residuals=residuals.get(scope),
                terrain_of=terrain_of,
                collars=collars,
                historical_collars=_historical_collar_records(historical),
                boundary=boundary,
                field_nt=field_nt,
                cutoff_percentile=cutoff_percentile,
                core_depth_m=core_depths.get(scope, 0.0),
                subtitle=subtitle,
                page_number=first_page + index,
            )
        )
    return pages, written


def _historical_collar_records(historical) -> list[dict[str, Any]]:
    """Historical collars as vertical-hole records the section projector understands."""

    if historical is None or historical.collars is None or not len(historical.collars):
        return []
    records = []
    for record in historical.collars.to_dict("records"):
        elevation = record.get("elevation_m")
        depth = record.get("depth_m")
        if not (
            isinstance(elevation, int | float)
            and math.isfinite(float(elevation))
            and isinstance(depth, int | float)
            and math.isfinite(float(depth))
        ):
            continue
        records.append(
            {
                "drill_hole_id": str(record.get("label") or record.get("hole_id") or ""),
                "geometry": record["geometry"],
                "rl_m": float(elevation),
                "azimuth_deg": 0.0,
                "dip_deg": -90.0,
                "planned_depth_m": float(depth),
            }
        )
    return records


def _scope_for(line: section_module.SectionLine, scopes: dict[str, dict[str, Any]]) -> str:
    mid_e = (line.start_easting + line.end_easting) / 2.0
    mid_n = (line.start_northing + line.end_northing) / 2.0
    for scope, loaded in scopes.items():
        quantity = next(iter(loaded.values()))
        origin, cell, grid = quantity["origin"], quantity["cell"], quantity["grid"]
        if (
            origin[0] <= mid_e <= origin[0] + grid.shape[2] * cell
            and origin[1] <= mid_n <= origin[1] + grid.shape[1] * cell
        ):
            return scope
    return next(iter(scopes))


def _log_limits(grid: np.ndarray) -> tuple[float, float]:
    finite = grid[np.isfinite(grid) & (grid > 0)]
    if finite.size == 0:
        return -4.0, -1.0
    low = math.log10(max(float(np.percentile(finite, 5.0)), 1e-5))
    high = math.log10(max(float(np.percentile(finite, 99.5)), 10 ** (low + 0.5)))
    return low, high


def _section_page(
    line,
    all_lines,
    loaded,
    scope,
    *,
    residual_grid,
    transform,
    residuals,
    terrain_of,
    collars,
    boundary,
    field_nt,
    cutoff_percentile,
    subtitle,
    page_number,
    core_depth_m: float = 0.0,
    historical_collars=(),
):
    atlas = _atlas()
    content = _header(
        f"Model section {line.section_id}: {line.basis} ({scope})", subtitle, page_number
    )
    images: dict[str, pdf_map.PdfImage] = {}
    left, right = 60.0, 560.0
    bar_x, column_x = 572.0, 628.0
    sx = (right - left) / line.length_m
    step = min(q["cell"] for q in loaded.values() if "grid" in q)
    distance, east, north = line.coordinates(step_m=step)
    ground = np.asarray(terrain_of(east, north), dtype=float)
    if not np.isfinite(ground).any():
        ground = np.full_like(
            distance,
            float(
                np.nanmax(
                    [q["origin"][2] + q["grid"].shape[0] * q["cell"] for q in loaded.values()]
                )
            ),
        )
    z_top = float(np.nanmax(ground)) + 20.0
    z_bottom = min(q["origin"][2] for name, q in loaded.items() if name != "doi_index")
    # Show the inverted core plus a margin, not the padding cells below it.
    window = (core_depth_m + 150.0) if core_depth_m > 0 else 900.0
    z_bottom = max(z_bottom, z_top - 20.0 - window)
    slots = ((255.0, 415.0), (70.0, 230.0))
    quantities = [
        (name, label, units_label)
        for name, label, units_label in (
            ("susceptibility", "Scalar susceptibility", "log10 SI"),
            ("mvi_amplitude", "MVI magnetisation amplitude (effective susceptibility)", "log10 SI"),
        )
        if name in loaded
    ]
    sy = (slots[0][1] - slots[0][0]) / (z_top - z_bottom)
    doi = loaded.get("doi_index")
    holes = []
    if collars is not None and len(collars):
        holes = [
            h
            for h in (section_module.project_hole(c, line) for c in collars.to_dict("records"))
            if h
        ]
    old_holes = [h for h in (section_module.project_hole(c, line) for c in historical_collars) if h]
    for slot_index, (bottom, top) in enumerate(slots):
        if slot_index >= len(quantities):
            content.append("0 0 0 rg")
            content.append(pdf_map.pdf_text(left, top - 12, "No second model for this scope.", 7))
            continue
        name, label, units_label = quantities[slot_index]
        quantity = loaded[name]
        _distance, elevations, values = section_module.sample_section(
            quantity["grid"], quantity["origin"], quantity["cell"], line, step_m=step
        )
        vmin, vmax = _log_limits(quantity["grid"])
        logged = np.log10(np.where(values > 0, values, np.nan))
        image_name = f"Sec{slot_index}"
        images[image_name] = atlas._render_image(
            np.flipud(logged), SPECTRUM, vmin, vmax, opacity=1.0
        )
        cell = quantity["cell"]
        z0 = float(elevations[0]) - cell / 2.0
        img_y = bottom + (z0 - z_bottom) * sy
        img_h = len(elevations) * cell * sy
        content.append("0 0 0 rg")
        content.append(pdf_map.pdf_text(left, top + 8, f"{label} ({units_label})", 8.5))
        content.extend(
            ("q", f"{left:.2f} {bottom:.2f} {right - left:.2f} {top - bottom:.2f} re W n")
        )
        content.extend(_place(image_name, left, img_y, right - left, img_h))
        if doi is not None:
            _d, d_elev, d_values = section_module.sample_section(
                doi["grid"], doi["origin"], doi["cell"], line, step_m=step
            )
            mask = np.isfinite(d_values) & (d_values > DOI_DISPLAY_THRESHOLD)
            if mask.any():
                hatch_name = f"Doi{slot_index}"
                fine = np.repeat(np.repeat(np.flipud(mask), 6, axis=0), 6, axis=1)
                images[hatch_name] = atlas._hatch_image(fine)
                d_y = bottom + (float(d_elev[0]) - doi["cell"] / 2.0 - z_bottom) * sy
                content.extend(
                    _place(hatch_name, left, d_y, right - left, len(d_elev) * doi["cell"] * sy)
                )
        # Topography, then the proposed holes that lie in this plane.
        content.extend(("0 0 0 RG", "0.9 w"))
        started = False
        for d, g in zip(distance, ground, strict=True):
            if not math.isfinite(g):
                started = False
                continue
            content.append(
                f"{left + d * sx:.2f} {bottom + (g - z_bottom) * sy:.2f} {'l' if started else 'm'}"
            )
            started = True
        if started:
            content.append("S")
        content.extend(("0.85 0.1 0.1 RG", "1.4 w"))
        for hole in holes:
            x0 = left + hole["along_start_m"] * sx
            y0 = bottom + (hole["elevation_start_m"] - z_bottom) * sy
            x1 = left + hole["along_end_m"] * sx
            y1 = bottom + (hole["elevation_end_m"] - z_bottom) * sy
            content.append(f"{x0:.2f} {y0:.2f} m {x1:.2f} {y1:.2f} l S")
            content.append("0.85 0.1 0.1 rg")
            content.append(pdf_map.pdf_text(x0 + 3, y0 + 4, hole["hole_id"], 6))
        content.extend(("0.47 0.04 0.35 RG", "1.2 w"))
        for hole in old_holes:
            x0 = left + hole["along_start_m"] * sx
            y0 = bottom + (hole["elevation_start_m"] - z_bottom) * sy
            y1 = bottom + (hole["elevation_end_m"] - z_bottom) * sy
            content.append(f"{x0:.2f} {y0:.2f} m {x0:.2f} {y1:.2f} l S")
            content.append("0.47 0.04 0.35 rg")
            content.append(pdf_map.pdf_text(x0 + 3, y1 - 8, hole["hole_id"], 6))
        content.append("Q")
        content.extend(_rect(left, bottom, right - left, top - bottom))
        content.append("0 0 0 rg")
        tick = 500.0 if line.length_m > 2500 else 250.0
        for d in np.arange(0.0, line.length_m + 0.1, tick):
            px = left + d * sx
            content.append(f"{px:.2f} {bottom:.2f} m {px:.2f} {bottom - 3:.2f} l S")
            content.append(pdf_map.pdf_text(px - 8, bottom - 11, f"{d:.0f}", 6))
        for z in np.arange(math.ceil(z_bottom / 100.0) * 100.0, z_top + 0.1, 100.0):
            py = bottom + (z - z_bottom) * sy
            content.append(f"{left:.2f} {py:.2f} m {left - 3:.2f} {py:.2f} l S")
            content.append(pdf_map.pdf_text(left - 30, py - 2, f"{z:.0f}", 6))
        content.append(pdf_map.pdf_text(left - 34, top + 3, "m RL", 5.5))
        content.extend(
            atlas._colour_bar(
                bar_x, bottom + 6, top - bottom - 28, SPECTRUM, vmin, vmax, units_label
            )
        )
        if field_nt:
            content.append(
                pdf_map.pdf_text(
                    bar_x, bottom - 4, f"top = {units.si_and_a_per_m(10**vmax, field_nt)}", 5.5
                )
            )
    # Profile: the gridded residual along the line, and the inversion's own observed and predicted block means.
    p_bottom, p_top = 445.0, 525.0
    content.append("0 0 0 rg")
    content.append(
        pdf_map.pdf_text(
            left,
            p_top + 8,
            "Field along the section (nT): inversion observed (black) and predicted (orange) block "
            "means at sensor height; blue line: residual grid on the common prediction surface",
            7.5,
        )
    )
    profile_values: list[tuple[np.ndarray, np.ndarray, str, str]] = []
    if residual_grid is not None and transform is not None:
        eastings, northings = grid_axes(residual_grid.shape, transform)
        spacing = float(transform.a)
        ix = np.rint((east - eastings[0]) / spacing).astype(int)
        iy = np.rint((north - northings[0]) / spacing).astype(int)
        inside = (ix >= 0) & (ix < len(eastings)) & (iy >= 0) & (iy < len(northings))
        sampled = np.full(len(distance), np.nan)
        sampled[inside] = np.asarray(residual_grid, dtype=float)[iy[inside], ix[inside]]
        if np.isfinite(sampled).any():
            profile_values.append(
                (distance, sampled - np.nanmedian(sampled), "0.1 0.1 0.6", "line")
            )
    if residuals is not None and len(residuals):
        dx, dy = section_module._direction(line.azimuth_deg)
        rel_x = residuals["easting_m"].to_numpy(float) - line.start_easting
        rel_y = residuals["northing_m"].to_numpy(float) - line.start_northing
        along = rel_x * dx + rel_y * dy
        offset = np.abs(-rel_x * dy + rel_y * dx)
        near = (offset <= 1.5 * step) & (along >= 0) & (along <= line.length_m)
        if near.sum() >= 3:
            # At most ~160 block means per series, so a line that follows a flight line does
            # not smear into a bar.
            order = np.flatnonzero(near)[np.argsort(along[near])]
            order = order[:: max(1, len(order) // 160)]
            near = np.zeros_like(near)
            near[order] = True
            obs = residuals["observed_nt"].to_numpy(float)[near]
            pred = residuals["predicted_nt"].to_numpy(float)[near]
            shift = np.nanmedian(obs)
            profile_values.append((along[near], obs - shift, "0 0 0", "dots"))
            profile_values.append((along[near], pred - shift, "0.9 0.5 0.05", "dots"))
    if profile_values:
        stacked = np.concatenate([v for _d, v, _c, _k in profile_values])
        finite = stacked[np.isfinite(stacked)]
        lo, hi = (float(finite.min()), float(finite.max())) if finite.size else (-1.0, 1.0)
        if hi <= lo:
            hi = lo + 1.0
        pad = (hi - lo) * 0.08
        lo, hi = lo - pad, hi + pad
        py_of = lambda v: p_bottom + (v - lo) / (hi - lo) * (p_top - p_bottom)  # noqa: E731
        content.extend(
            ("q", f"{left:.2f} {p_bottom:.2f} {right - left:.2f} {p_top - p_bottom:.2f} re W n")
        )
        if lo < 0 < hi:
            content.extend(
                (
                    "0.6 0.6 0.6 RG",
                    "0.4 w",
                    f"{left:.2f} {py_of(0.0):.2f} m {right:.2f} {py_of(0.0):.2f} l S",
                )
            )
        for d_values, values, colour, kind in profile_values:
            if kind == "line":
                content.extend((f"{colour} RG", "1.0 w"))
                started = False
                for d, v in zip(d_values, values, strict=True):
                    if not math.isfinite(v):
                        started = False
                        continue
                    content.append(f"{left + d * sx:.2f} {py_of(v):.2f} {'l' if started else 'm'}")
                    started = True
                if started:
                    content.append("S")
            else:
                content.extend((f"{colour} rg", f"{colour} RG", "0.3 w"))
                for d, v in zip(d_values, values, strict=True):
                    if math.isfinite(v):
                        content.extend(
                            pdf_map.circle_commands(left + d * sx, py_of(v), 1.1, fill=True)
                        )
        content.append("Q")
        content.append("0 0 0 rg")
        for value in (lo + pad, 0.0 if lo < 0 < hi else (lo + hi) / 2, hi - pad):
            content.append(pdf_map.pdf_text(left - 34, py_of(value) - 2, f"{value:+.0f}", 6))
    content.extend(_rect(left, p_bottom, right - left, p_top - p_bottom))
    # Location inset.
    if residual_grid is not None and transform is not None:
        extent = atlas._grid_extent(np.asarray(residual_grid).shape, transform)
        inset = pdf_map.map_frame(
            extent,
            map_left=column_x,
            map_bottom=440.0,
            map_width=PAGE_WIDTH - 48.0 - column_x,
            map_height=100.0,
            padding_fraction=0.01,
        )
        vmin, vmax = atlas._stretch(np.asarray(residual_grid, dtype=float), "symmetric")
        images["Loc"] = atlas._render_image(
            np.flipud(np.asarray(residual_grid, dtype=float)), DIVERGING, vmin, vmax, opacity=0.9
        )
        content.extend(
            (
                "q",
                f"{inset.map_left:.2f} {inset.map_bottom:.2f} {inset.map_width:.2f} {inset.map_height:.2f} re W n",
            )
        )
        content.extend(inset.image_commands("Loc", *extent))
        if boundary is not None:
            content.extend(("0.75 0.05 0.05 RG", "0.6 w", "[2 2] 0 d"))
            for geometry in boundary.geometry:
                content.extend(inset.geometry_commands(geometry))
            content.append("[] 0 d")
        for other in all_lines:
            bold = other.section_id == line.section_id
            content.extend(
                ("0 0 0 RG" if bold else "0.35 0.35 0.35 RG", "1.6 w" if bold else "0.5 w")
            )
            x0, y0 = inset.transform(other.start_easting, other.start_northing)
            x1, y1 = inset.transform(other.end_easting, other.end_northing)
            content.append(f"{x0:.2f} {y0:.2f} m {x1:.2f} {y1:.2f} l S")
            if bold:
                content.append("0 0 0 rg")
                content.append(pdf_map.pdf_text(x0 - 4, y0 - 8, "A", 7))
                content.append(pdf_map.pdf_text(x1 + 2, y1 + 2, "A'", 7))
        content.append("Q")
        content.extend(_rect(inset.map_left, inset.map_bottom, inset.map_width, inset.map_height))
    content.append("0 0 0 rg")
    content.append(pdf_map.pdf_text(left + 4, p_top - 10, "A", 8))
    content.append(pdf_map.pdf_text(right - 12, p_top - 10, "A'", 8))
    ve = (sy / sx) if sx > 0 else 1.0
    notes = [
        f"Section {line.section_id} {line.basis}; azimuth {line.azimuth_deg:.0f} deg, {line.length_m:,.0f} m; "
        f"vertical exaggeration {ve:.1f}x; distance along section (m) and elevation (m RL).",
        f"Colour: log10 effective susceptibility (SI); cells with sensitivity below P{cutoff_percentile:g} are blanked."
        if cutoff_percentile
        else "Colour: log10 effective susceptibility (SI).",
        f"Hatched: DOI index above {DOI_DISPLAY_THRESHOLD:g}, where the two smooth reference-model runs disagree and the data no longer decide the value.",
        "Red: proposed scout holes within 150 m of the plane, projected; black: ground.",
        *(
            (
                "Dark magenta: historical holes within 150 m of the plane, drawn vertical to their "
                "register depth (no survey record).",
            )
            if old_holes
            else ()
        ),
    ]
    _notes(content, column_x, 428.0, notes, width=46, size=5.8)
    return pdf_map.PdfPage("\n".join(content), images)


# --------------------------------------------------------------------------- Euler depths


def _marker(kind: str, x: float, y: float, r: float) -> list[str]:
    if kind == "square":
        return [f"{x - r:.2f} {y - r:.2f} {2 * r:.2f} {2 * r:.2f} re f"]
    if kind == "diamond":
        return [
            f"{x:.2f} {y + r:.2f} m {x + r:.2f} {y:.2f} l {x:.2f} {y - r:.2f} l {x - r:.2f} {y:.2f} l h f"
        ]
    return pdf_map.circle_commands(x, y, r, fill=True)


def core_tops_near_picks(parts, picks, *, radius_m: float = 300.0) -> dict[str, float]:
    """Shallowest core top (tightest percentile) within reach of each pick, by anomaly id."""

    result: dict[str, float] = {}
    if parts is None or len(parts) == 0 or picks is None or len(picks) == 0:
        return result
    table = parts[parts["percentile"].notna()]
    if not len(table):
        return result
    cores = table[table["percentile"] >= float(table["percentile"].max())]
    cx = cores["centroid_easting_m"].to_numpy(float)
    cy = cores["centroid_northing_m"].to_numpy(float)
    tops = cores["depth_to_top_m"].to_numpy(float)
    for pick in picks.to_dict("records"):
        geometry = pick.get("geometry")
        if geometry is None:
            continue
        near = np.hypot(cx - geometry.x, cy - geometry.y) <= radius_m
        if near.any() and np.isfinite(tops[near]).any():
            result[str(pick.get("anomaly_id", ""))] = float(np.nanmin(tops[near]))
    return result


def euler_page(
    frame,
    residual_top_first,
    extent,
    solutions,
    picks,
    parts,
    boundary,
    lines,
    anomalies,
    *,
    subtitle: str,
    page_number: int,
    underlay=None,
    window_m: float | None = None,
) -> pdf_map.PdfPage:
    """Euler solution cloud over the residual field, with per-pick depths against core tops."""

    atlas = _atlas()
    content = _header(
        "Euler deconvolution depths, independent of the inversion", subtitle, page_number
    )
    vmin, vmax = atlas._stretch(residual_top_first, "symmetric")
    images = {"Im1": atlas._render_image(residual_top_first, DIVERGING, vmin, vmax, opacity=0.4)}
    content.extend(frame.open_commands())
    if underlay is not None:
        images["Im0"] = underlay
        content.extend(frame.image_commands("Im0", frame.xmin, frame.ymin, frame.xmax, frame.ymax))
    content.extend(frame.image_commands("Im1", *extent))
    content.extend(frame.graticule_commands())
    depths = solutions["depth_below_ground_m"].to_numpy(float)
    finite = depths[np.isfinite(depths)]
    dmin, dmax = 0.0, float(np.percentile(finite, 95.0)) if finite.size else 100.0
    dmax = dmax if dmax > 0 else 100.0
    lookup = atlas._ramp(SPECTRUM)
    counts: dict[float, int] = {}
    for record in solutions.to_dict("records"):
        depth = float(record.get("depth_below_ground_m", float("nan")))
        if not math.isfinite(depth):
            continue
        index = int(np.clip(round((depth - dmin) / (dmax - dmin) * 255), 0, 255))
        colour = lookup[index] / 255.0
        si = float(record.get("structural_index", 3.0))
        counts[si] = counts.get(si, 0) + 1
        x, y = frame.transform(float(record["easting"]), float(record["northing"]))
        content.append(f"{colour[0]:.3f} {colour[1]:.3f} {colour[2]:.3f} rg")
        content.extend(_marker(SI_MARKERS.get(si, "circle"), x, y, 1.7))
    content.extend(atlas._overlay_commands(frame, boundary, lines, anomalies, label=True))
    content.extend(frame.close_commands())
    content.extend(
        atlas._colour_bar(LEGEND_X, 400, 110, SPECTRUM, dmin, dmax, "depth below ground (m)")
    )
    content.append("0 0 0 rg")
    y = 380.0
    content.append(pdf_map.pdf_text(LEGEND_X, y, "Structural index", 8))
    y -= 14
    for si in sorted(counts):
        content.append("0.2 0.2 0.2 rg")
        content.extend(_marker(SI_MARKERS.get(si, "circle"), LEGEND_X + 6, y + 2, 2.6))
        content.append("0 0 0 rg")
        meaning = euler_module.STRUCTURAL_INDEX_MEANING.get(si, "")
        content.append(
            pdf_map.pdf_text(LEGEND_X + 16, y, f"N={si:g} {meaning}: {counts[si]:,}", 6.5)
        )
        y -= 11
    near = euler_module.depths_near_picks(solutions, picks)
    tops = core_tops_near_picks(parts, picks)
    y -= 6
    columns = (
        (0.0, "Pick"),
        (32.0, "N"),
        (44.0, "n"),
        (60.0, "Euler m (p25-p75)"),
        (124.0, "Core top m"),
    )
    for dx, heading in columns:
        content.append(pdf_map.pdf_text(LEGEND_X + dx, y, heading, 6.2))
    y -= 3
    content.append(f"{LEGEND_X:.2f} {y:.2f} m {LEGEND_X + 166:.2f} {y:.2f} l S")
    y -= 9
    rows = near.to_dict("records") if len(near) else []
    for record in rows[:21]:
        top = tops.get(record["anomaly_id"])
        cells = (
            record["anomaly_id"],
            f"{record['structural_index']:.0f}",
            f"{record['solutions']}",
            f"{record['depth_median_m']:.0f} ({record['depth_p25_m']:.0f}-{record['depth_p75_m']:.0f})",
            "-" if top is None else f"{top:.0f}",
        )
        for (dx, _heading), cell in zip(columns, cells, strict=True):
            content.append(pdf_map.pdf_text(LEGEND_X + dx, y, cell, 6.2))
        y -= 8.5
    if not rows:
        content.append(
            pdf_map.pdf_text(LEGEND_X, y, "No solution cluster within 200 m of a pick.", 6.2)
        )
        y -= 8.5
    y -= 6
    notes = [
        (
            "Moving-window Euler deconvolution of the residual field"
            + (f" ({window_m:,.0f} m windows)" if window_m else "")
            + ": solutions kept where the depth uncertainty is under 20 % and the source falls inside the window."
        ),
        "Depths are below ground under each solution. Where the Euler depth for the fitting index agrees with the inversion core top the two independent methods support one another; where they part, the structural index or the model is wrong.",
    ]
    _notes(content, LEGEND_X, y, notes, width=36, size=5.8)
    return pdf_map.PdfPage("\n".join(content), images)


# --------------------------------------------------------------------------- IP inversion


def _cells_to_grid(cells, column: str, step: float | None = None):
    """Paint irregular 2-D model cells (along, elevation, size) onto a regular grid.

    Returns ``(grid, (x0, z0), step)`` with ``grid[iz, ix]`` and NaN where no cell paints.
    """

    along = cells["along_m"].to_numpy(float)
    elevation = cells["elevation_m"].to_numpy(float)
    size = cells["cell_m"].to_numpy(float)
    values = cells[column].to_numpy(float)
    step = float(step or np.nanmin(size))
    x0 = float(np.floor((along - size / 2.0).min() / step) * step)
    z0 = float(np.floor((elevation - size / 2.0).min() / step) * step)
    nx = int(np.ceil(((along + size / 2.0).max() - x0) / step))
    nz = int(np.ceil(((elevation + size / 2.0).max() - z0) / step))
    grid = np.full((nz, nx), np.nan)
    order = np.argsort(-size)  # large cells first so refinements overwrite them
    for index in order:
        ix0 = int(np.floor((along[index] - size[index] / 2.0 - x0) / step + 1e-6))
        ix1 = int(np.ceil((along[index] + size[index] / 2.0 - x0) / step - 1e-6))
        iz0 = int(np.floor((elevation[index] - size[index] / 2.0 - z0) / step + 1e-6))
        iz1 = int(np.ceil((elevation[index] + size[index] / 2.0 - z0) / step - 1e-6))
        grid[max(iz0, 0) : max(iz1, iz0 + 1), max(ix0, 0) : max(ix1, ix0 + 1)] = values[index]
    return grid, (x0, z0), step


def _ip_line_geometry(stations):
    """Chainage origin, a SectionLine along the stations and the ground profile."""

    frame = stations.sort_values("station_m")
    chain = frame["station_m"].to_numpy(float)
    east = frame["easting"].to_numpy(float)
    north = frame["northing"].to_numpy(float)
    ground = (
        frame["elevation_m"].to_numpy(float)
        if "elevation_m" in frame
        else np.full(len(chain), np.nan)
    )
    length = float(math.hypot(east[-1] - east[0], north[-1] - north[0]))
    azimuth = float(math.degrees(math.atan2(east[-1] - east[0], north[-1] - north[0])) % 360.0)
    line = section_module.SectionLine(
        section_id=str(frame["line_id"].iloc[0]) if "line_id" in frame else "IP",
        kind="ip_line",
        start_easting=float(east[0]),
        start_northing=float(north[0]),
        end_easting=float(east[-1]),
        end_northing=float(north[-1]),
        azimuth_deg=azimuth,
        length_m=length,
        basis="acquired IP line",
    )
    return float(chain[0]), line, (chain, ground)


def ip_inversion_pages(
    support,
    subtitle: str,
    first_page: int,
    *,
    stations=None,
    collars=None,
    historical_records=(),
) -> list[pdf_map.PdfPage]:
    """Two sheets per inverted IP line: the data fit, then the resistivity and chargeability models."""

    if support is None or support.is_empty:
        return []
    pages: list[pdf_map.PdfPage] = []
    for line in support.lines:
        line_stations = None
        if stations is not None and len(stations):
            line_stations = stations[stations["line_id"] == line.line_id]
            if not len(line_stations):
                line_stations = None
        pages.append(_ip_fit_page(line, subtitle, first_page + len(pages)))
        pages.append(
            _ip_model_page(
                line,
                subtitle,
                first_page + len(pages),
                stations=line_stations,
                collars=collars,
                historical_records=historical_records,
            )
        )
    return pages


def _pseudo_image(x, depth, values, ramp, vmin, vmax, dx: float, dz: float):
    """Pseudo-section cells painted as one image; returns the image and its (x, depth) extent."""

    atlas = _atlas()
    xmin = float(np.nanmin(x)) - dx / 2.0
    columns = int(np.floor((float(np.nanmax(x)) - xmin) / dx)) + 1
    dmin = float(np.nanmin(depth)) - dz / 2.0
    rows = int(np.floor((float(np.nanmax(depth)) - dmin) / dz)) + 1
    grid = np.full((rows, columns), np.nan)
    ix = np.clip(np.floor((x - xmin) / dx).astype(int), 0, columns - 1)
    iz = np.clip(np.floor((depth - dmin) / dz).astype(int), 0, rows - 1)
    grid[iz, ix] = values
    # row 0 is the shallowest level; the image's top row must be the surface, so no flip.
    image = atlas._render_image(grid, ramp, vmin, vmax, opacity=1.0)
    return image, (xmin, dmin, xmin + columns * dx, dmin + rows * dz)


def _ip_fit_page(line, subtitle: str, page_number: int) -> pdf_map.PdfPage:
    atlas = _atlas()
    readings = line.readings
    meta = line.metadata
    content = _header(
        f"IP inversion QC: line {line.line_id} ({line.array}, {len(readings)} readings)",
        subtitle,
        page_number,
    )
    images: dict[str, pdf_map.PdfImage] = {}
    x = readings["pseudo_x_m"].to_numpy(float)
    depth = readings["pseudo_depth_m"].to_numpy(float)
    spacing = float(meta.get("electrode_spacing_m") or 50.0)
    # One column per station: a pole-pole level's midpoints step by the spacing, offset by half
    # a spacing between odd and even levels, so half-spacing columns would alternate empty.
    dx = spacing
    levels = np.unique(np.round(depth, 3))
    dz = float(np.min(np.diff(levels))) if len(levels) > 1 else spacing * 0.35
    rho_obs = np.log10(np.abs(readings["rho_a_ohm_m"].to_numpy(float)))
    rho_pred = np.log10(np.abs(readings["rho_a_predicted_ohm_m"].to_numpy(float)))
    lim = (
        float(np.nanpercentile(np.r_[rho_obs, rho_pred], 2)),
        float(np.nanpercentile(np.r_[rho_obs, rho_pred], 98)),
    )
    m_obs = readings["m_mv_v"].to_numpy(float)
    m_pred = readings["m_predicted_mv_v"].to_numpy(float)
    mlim = (float(np.nanmin(np.r_[m_obs, m_pred])), float(np.nanmax(np.r_[m_obs, m_pred])))
    rows = (
        (330.0, "Apparent resistivity, observed (log10 ohm-m)", rho_obs, SPECTRUM, lim),
        (330.0, "Apparent resistivity, predicted (log10 ohm-m)", rho_pred, SPECTRUM, lim),
        (
            330.0,
            "Resistivity misfit / uncertainty",
            readings["dc_normalised_residual"].to_numpy(float),
            DIVERGING,
            (-3.0, 3.0),
        ),
        (140.0, "Apparent chargeability, observed (mV/V)", m_obs, SPECTRUM, mlim),
        (140.0, "Apparent chargeability, predicted (mV/V)", m_pred, SPECTRUM, mlim),
        (
            140.0,
            "Chargeability misfit / uncertainty",
            readings["ip_normalised_residual"].to_numpy(float),
            DIVERGING,
            (-3.0, 3.0),
        ),
    )
    panel_w, panel_h = 190.0, 150.0
    for index, (bottom, title, values, ramp, (vmin, vmax)) in enumerate(rows):
        left = 48.0 + (index % 3) * 262.0
        image, extent = _pseudo_image(x, depth, values, ramp, vmin, vmax, dx, dz)
        name = f"Ip{index}"
        images[name] = image
        # Pseudo-sections are drawn with the depth stretched to fill the panel, as the trade
        # does: a pole-pole line is ten times wider than it is deep.
        width, height = panel_w, panel_h
        px = left
        py = bottom
        content.append("0 0 0 rg")
        content.append(pdf_map.pdf_text(left, bottom + panel_h + 8, title, 7.5))
        content.extend(_place(name, px, py, width, height))
        content.extend(_rect(left, bottom, panel_w, panel_h))
        content.append("0 0 0 rg")
        content.append(pdf_map.pdf_text(left, bottom - 9, f"{extent[0]:.0f} m", 5.5))
        content.append(pdf_map.pdf_text(left + width - 30, bottom - 9, f"{extent[2]:.0f} m", 5.5))
        content.append(pdf_map.pdf_text(left + width + 3, py + height - 6, f"{extent[1]:.0f}", 5.5))
        content.append(pdf_map.pdf_text(left + width + 3, py + 2, f"{extent[3]:.0f} m", 5.5))
        content.extend(
            atlas._colour_bar(left + panel_w + 18, bottom + 10, panel_h - 30, ramp, vmin, vmax, "")
        )
    dc, ipm, doi = meta.get("dc", {}), meta.get("ip", {}), meta.get("depth_of_investigation", {})
    facts = [
        f"Array {line.array}; {len(readings)} readings on {meta.get('electrodes', '?')} electrodes at "
        f"{spacing:g} m; largest separation {meta.get('max_separation_m', float('nan')):.0f} m; instrument "
        f"{(meta.get('instrument') or {}).get('instrument', '')} {(meta.get('instrument') or {}).get('acquired', '')}; "
        f"raw file {meta.get('source_file', '')}. Mesh: {meta.get('mesh', {}).get('active_cells', 0):,} active cells of "
        f"{meta.get('mesh', {}).get('core_cell_m', float('nan')):g} m in the core, modelled to {meta.get('mesh', {}).get('depth_m', float('nan')):.0f} m.",
        f"Resistivity: {dc.get('iterations', '?')} iterations, phi_d {dc.get('phi_d', float('nan')):.0f} against a target of "
        f"{dc.get('target_phi_d', '?')}, normalised RMS {dc.get('normalised_rms', float('nan')):.2f}, uncertainty {dc.get('uncertainty', '')}; "
        f"background {dc.get('background_resistivity_ohm_m', float('nan')):.0f} ohm-m. Chargeability: {ipm.get('iterations', '?')} iterations, phi_d "
        f"{ipm.get('phi_d', float('nan')):.0f} against {ipm.get('target_phi_d', '?')}, normalised RMS {ipm.get('normalised_rms', float('nan')):.2f}, "
        f"uncertainty {ipm.get('uncertainty', '')}, {ipm.get('bounds', '')}.",
        f"Depth of investigation: {doi.get('constrained_fraction_of_core', float('nan')):.0%} of the core within the threshold "
        f"{doi.get('threshold', float('nan')):g}. Pseudo-sections plot each reading at the midpoint of its active electrodes and "
        f"{POLE_POLE_DEPTH_FRACTION:g} x separation; misfit panels are (observed - predicted) / uncertainty.",
    ]
    y = 106.0
    for fact in facts:
        for text_line in textwrap.wrap(fact, 175):
            content.append(pdf_map.pdf_text(48, y, text_line, 6.0))
            y -= 7.3
        y -= 2
    return pdf_map.PdfPage("\n".join(content), images)


def _ip_model_page(
    line, subtitle: str, page_number: int, *, stations, collars, historical_records
) -> pdf_map.PdfPage:
    atlas = _atlas()
    cells = line.cells
    meta = line.metadata
    content = _header(
        f"IP inversion models: line {line.line_id} resistivity and chargeability",
        subtitle,
        page_number,
    )
    images: dict[str, pdf_map.PdfImage] = {}
    left, right = 60.0, 560.0
    bar_x, column_x = 572.0, 628.0
    x_min = float(cells["along_m"].min() - cells["cell_m"].max() / 2.0)
    x_max = float(cells["along_m"].max() + cells["cell_m"].max() / 2.0)
    sx = (right - left) / (x_max - x_min)
    ground_top = float(cells["elevation_m"].max() + cells["cell_m"].max())
    z_top = ground_top + 15.0
    z_bottom = float(cells["elevation_m"].min() - cells["cell_m"].max() / 2.0)
    slots = ((312.0, 520.0), (62.0, 270.0))
    sy = (slots[0][1] - slots[0][0]) / (z_top - z_bottom)
    doi_grid, doi_origin, step = _cells_to_grid(cells, "doi_index")
    doi_mask = np.isfinite(doi_grid) & (
        doi_grid
        > float(meta.get("depth_of_investigation", {}).get("threshold", DOI_DISPLAY_THRESHOLD))
    )
    chain0, section_line = 0.0, None
    chain, ground = np.zeros(0), np.zeros(0)
    if stations is not None and len(stations) > 1:
        chain0, section_line, (chain, ground) = _ip_line_geometry(stations)
    has_ground = bool(len(chain)) and bool(np.isfinite(ground).any())
    holes = []
    if section_line is not None:
        if collars is not None and len(collars):
            holes += [
                (h, "0.85 0.1 0.1")
                for h in (
                    section_module.project_hole(c, section_line) for c in collars.to_dict("records")
                )
                if h
            ]
        holes += [
            (h, "0.47 0.04 0.35")
            for h in (section_module.project_hole(c, section_line) for c in historical_records)
            if h
        ]
    for slot_index, (bottom, top) in enumerate(slots):
        if slot_index == 0:
            column, label, units, log = "resistivity_ohm_m", "Resistivity", "log10 ohm-m", True
        else:
            column, label, units, log = "chargeability_mv_v", "Chargeability", "mV/V", False
        grid, origin, step = _cells_to_grid(cells, column)
        shown = np.log10(np.where(grid > 0, grid, np.nan)) if log else grid
        finite = shown[np.isfinite(shown)]
        if finite.size:
            vmin, vmax = float(np.percentile(finite, 2)), float(np.percentile(finite, 98))
            if vmax <= vmin:
                vmax = vmin + 1.0
        else:
            vmin, vmax = 0.0, 1.0
        name = f"Sec{slot_index}"
        images[name] = atlas._render_image(np.flipud(shown), SPECTRUM, vmin, vmax, opacity=1.0)
        img_x = left + (origin[0] - x_min) * sx
        img_w = grid.shape[1] * step * sx
        img_y = bottom + (origin[1] - z_bottom) * sy
        img_h = grid.shape[0] * step * sy
        content.append("0 0 0 rg")
        content.append(pdf_map.pdf_text(left, top + 8, f"{label} ({units}), SimPEG 2.5-D", 8.5))
        content.extend(
            ("q", f"{left:.2f} {bottom:.2f} {right - left:.2f} {top - bottom:.2f} re W n")
        )
        content.extend(_place(name, img_x, img_y, img_w, img_h))
        if doi_mask.any():
            hatch = f"Doi{slot_index}"
            fine = np.repeat(np.repeat(np.flipud(doi_mask), 6, axis=0), 6, axis=1)
            images[hatch] = atlas._hatch_image(fine)
            content.extend(
                _place(
                    hatch,
                    left + (doi_origin[0] - x_min) * sx,
                    bottom + (doi_origin[1] - z_bottom) * sy,
                    doi_grid.shape[1] * step * sx,
                    doi_grid.shape[0] * step * sy,
                )
            )
        # Chargeable zones as outlines on both panels.
        content.extend(("0.95 0.95 0.2 RG", "0.9 w", "[3 2] 0 d"))
        for zone in (
            line.zones.to_dict("records") if line.zones is not None and len(line.zones) else []
        ):
            zx0 = left + (float(zone["along_from_m"]) - x_min) * sx
            zx1 = left + (float(zone["along_to_m"]) - x_min) * sx
            g_mid = (
                float(np.interp((zone["along_from_m"] + zone["along_to_m"]) / 2.0, chain, ground))
                if has_ground
                else ground_top
            )
            zy1 = bottom + (g_mid - float(zone["depth_from_m"]) - z_bottom) * sy
            zy0 = bottom + (g_mid - float(zone["depth_to_m"]) - z_bottom) * sy
            content.append(f"{zx0:.2f} {zy0:.2f} {zx1 - zx0:.2f} {zy1 - zy0:.2f} re S")
        content.append("[] 0 d")
        # Ground and electrodes.
        if has_ground:
            content.extend(("0 0 0 RG", "0.9 w"))
            pts = [
                f"{left + (c - x_min) * sx:.2f} {bottom + (g - z_bottom) * sy:.2f} {'l' if i else 'm'}"
                for i, (c, g) in enumerate(zip(chain, ground, strict=True))
                if math.isfinite(g)
            ]
            if pts:
                content.extend((*pts, "S"))
            content.append("0.2 0.2 0.2 rg")
            for c, g in zip(chain, ground, strict=True):
                if math.isfinite(g):
                    content.append(
                        f"{left + (c - x_min) * sx - 1.2:.2f} {bottom + (g - z_bottom) * sy - 1.2:.2f} 2.4 2.4 re f"
                    )
        for hole, colour in holes:
            hx0 = left + (chain0 + hole["along_start_m"] - x_min) * sx
            hy0 = bottom + (hole["elevation_start_m"] - z_bottom) * sy
            hx1 = left + (chain0 + hole["along_end_m"] - x_min) * sx
            hy1 = bottom + (hole["elevation_end_m"] - z_bottom) * sy
            content.extend(
                (
                    f"{colour} RG",
                    "1.3 w",
                    f"{hx0:.2f} {hy0:.2f} m {hx1:.2f} {hy1:.2f} l S",
                    f"{colour} rg",
                )
            )
            content.append(pdf_map.pdf_text(hx0 + 3, hy0 + 4, hole["hole_id"], 6))
        content.append("Q")
        content.extend(_rect(left, bottom, right - left, top - bottom))
        content.append("0 0 0 rg")
        tick = 250.0 if (x_max - x_min) > 1200 else 100.0
        for d in np.arange(math.ceil(x_min / tick) * tick, x_max + 0.1, tick):
            px = left + (d - x_min) * sx
            content.append(f"{px:.2f} {bottom:.2f} m {px:.2f} {bottom - 3:.2f} l S")
            content.append(pdf_map.pdf_text(px - 8, bottom - 11, f"{d:.0f}", 6))
        for z in np.arange(math.ceil(z_bottom / 50.0) * 50.0, z_top + 0.1, 50.0):
            py = bottom + (z - z_bottom) * sy
            content.append(f"{left:.2f} {py:.2f} m {left - 3:.2f} {py:.2f} l S")
            content.append(pdf_map.pdf_text(left - 30, py - 2, f"{z:.0f}", 6))
        content.append(pdf_map.pdf_text(left - 34, top + 3, "m RL", 5.5))
        content.extend(
            atlas._colour_bar(bar_x, bottom + 6, top - bottom - 28, SPECTRUM, vmin, vmax, units)
        )
    zones = line.zones if line.zones is not None else None
    notes = [
        f"Line {line.line_id}: chainage along the line (m) and elevation (m RL); vertical exaggeration "
        f"{(sy / sx) if sx else 1.0:.1f}x. Resistivity inverted first (smooth, L2), chargeability with the resistivity fixed.",
        f"Hatched: depth-of-investigation index above {meta.get('depth_of_investigation', {}).get('threshold', DOI_DISPLAY_THRESHOLD):g} "
        "(two reference models disagree). Yellow dashed: chargeable zones, cells above "
        f"{meta.get('chargeable_zones', {}).get('threshold_mv_v', float('nan')):.1f} mV/V inside the DOI"
        + (f" ({len(zones)} zone(s))." if zones is not None and len(zones) else " (none)."),
        "Red: proposed scout holes within 150 m of the line; dark magenta: historical holes; squares: electrodes.",
        CAVEAT_IP,
    ]
    _notes(content, column_x, 520.0, notes, width=46, size=5.8)
    return pdf_map.PdfPage("\n".join(content), images)


def ip_scene_panels(
    support, stations, *, column: str = "chargeability_mv_v", pixels_per_cell: int = 2
):
    """Vertical textured panels of the inverted sections for the 3-D scene.

    One panel per line and quantity: an RGBA image of the model grid (transparent where no cell
    or beyond the depth of investigation) and the four world corners of the section plane.
    """

    if support is None or support.is_empty or stations is None or not len(stations):
        return []
    from mining_pipeline.core import color_ramps
    from mining_pipeline.core.ip_inversion import chainage_mapper

    panels = []
    lookup = color_ramps.lut(SPECTRUM, 256)
    for line in support.lines:
        line_stations = stations[stations["line_id"] == line.line_id]
        if len(line_stations) < 2:
            continue
        mapper = chainage_mapper(line_stations)
        grid, origin, step = _cells_to_grid(line.cells, column)
        doi_grid, _o, _s = _cells_to_grid(line.cells, "doi_index")
        threshold = float(
            line.metadata.get("depth_of_investigation", {}).get("threshold", DOI_DISPLAY_THRESHOLD)
        )
        values = (
            np.log10(np.where(grid > 0, grid, np.nan)) if column == "resistivity_ohm_m" else grid
        )
        finite = values[np.isfinite(values)]
        if not finite.size:
            continue
        vmin, vmax = float(np.percentile(finite, 2)), float(np.percentile(finite, 98))
        scaled = np.clip((values - vmin) / (vmax - vmin if vmax > vmin else 1.0), 0, 1)
        index = np.nan_to_num(np.round(scaled * 255.0), nan=0).astype(int)
        rgba = np.zeros((*values.shape, 4), dtype=np.uint8)
        rgba[..., :3] = lookup[index]
        alpha = np.where(np.isfinite(values), 235, 0)
        alpha = np.where(
            np.isfinite(doi_grid) & (doi_grid > threshold) & np.isfinite(values), 90, alpha
        )
        rgba[..., 3] = alpha.astype(np.uint8)
        rgba = np.flipud(rgba)  # top row = highest elevation
        if pixels_per_cell > 1:
            rgba = np.repeat(np.repeat(rgba, pixels_per_cell, axis=0), pixels_per_cell, axis=1)
        x0, z0 = origin
        x1 = x0 + grid.shape[1] * step
        z1 = z0 + grid.shape[0] * step
        (e0, e1), (n0, n1), _z = mapper(np.array([x0, x1]))
        label = (
            "chargeability (mV/V)"
            if column == "chargeability_mv_v"
            else "resistivity (log10 ohm-m)"
        )
        panels.append(
            {
                "name": f"IP inversion {line.line_id}: {label}, {vmin:.2g}-{vmax:.2g}",
                "rgba": rgba,
                "corners": [
                    [float(e0), float(n0), float(z0)],
                    [float(e1), float(n1), float(z0)],
                    [float(e1), float(n1), float(z1)],
                    [float(e0), float(n0), float(z1)],
                ],
            }
        )
    return panels


# --------------------------------------------------------------------------- geological model


def geomodel_pages(
    model,
    subtitle: str,
    first_page: int,
    *,
    extent,
    boundary,
    lines,
    anomalies,
    context,
    epsg: int,
    terrain_of,
    collars=None,
    historical_records=(),
) -> list[pdf_map.PdfPage]:
    """Two sheets: the modelled bedrock under cover with the drill check, then two cross-sections."""

    if model is None or model.bedrock is None or not Path(model.bedrock).is_file():
        return []
    pages = [
        _geomodel_map_page(
            model,
            subtitle,
            first_page,
            extent=extent,
            boundary=boundary,
            lines=lines,
            anomalies=anomalies,
            context=context,
            epsg=epsg,
        )
    ]
    pages.append(
        _geomodel_section_page(
            model,
            subtitle,
            first_page + 1,
            extent=extent,
            terrain_of=terrain_of,
            collars=collars,
            historical_records=historical_records,
        )
    )
    return pages


def _unit_label(unit) -> str:
    """The unit's ASCII key: the PDF base font has no Greek letters or subscript digits."""

    return unit.key


def _unit_rgb(model):
    return np.array([[int(round(v * 255)) for v in u.colour] for u in model.units], dtype=np.uint8)


def _geomodel_map_page(
    model, subtitle, page_number, *, extent, boundary, lines, anomalies, context, epsg
):
    import rasterio

    atlas = _atlas()
    frame = pdf_map.map_frame(extent)
    content = _header(
        "Geological model (GemPy): bedrock under cover, checked against the old holes",
        subtitle,
        page_number,
    )
    with rasterio.open(model.bedrock) as dataset:
        unit_index = dataset.read(1)
        thickness = dataset.read(2)
        bounds = dataset.bounds
    palette = _unit_rgb(model)
    rgb = np.full((*unit_index.shape, 3), 247, dtype=np.uint8)
    valid = unit_index >= 0
    rgb[valid] = palette[np.clip(unit_index[valid].astype(int), 0, len(palette) - 1)]
    alpha = np.where(valid, 200, 0).astype(np.uint8)
    # Cover thickness darkens the colour a little, so thick cover reads as such.
    shade = np.where(
        np.isfinite(thickness) & (thickness > 0), np.clip(1.0 - thickness / 400.0, 0.55, 1.0), 1.0
    )
    rgb = np.clip(rgb.astype(float) * shade[..., None], 0, 255).astype(np.uint8)
    images = {
        "Im1": pdf_map.PdfImage(
            width=rgb.shape[1], height=rgb.shape[0], rgb=rgb.tobytes(), alpha=alpha.tobytes()
        )
    }
    underlay = (
        atlas._underlay_image(context or atlas.AtlasContext(), frame, epsg)
        if context is not None
        else None
    )
    content.extend(frame.open_commands())
    if underlay is not None:
        images["Im0"] = underlay
        content.extend(frame.image_commands("Im0", frame.xmin, frame.ymin, frame.xmax, frame.ymax))
    content.extend(
        frame.image_commands("Im1", bounds.left, bounds.bottom, bounds.right, bounds.top)
    )
    content.extend(frame.graticule_commands())
    # Contacts used, faint; drill check, bold.
    contacts = model.contacts
    if contacts is not None and len(contacts):
        content.append("0.25 0.25 0.25 rg")
        for x, y in zip(contacts["easting"], contacts["northing"], strict=True):
            px, py = frame.transform(float(x), float(y))
            if frame.map_left <= px <= frame.map_left + frame.map_width:
                content.append(f"{px - 0.7:.2f} {py - 0.7:.2f} 1.4 1.4 re f")
    check = model.drill_check
    if check is not None and len(check):
        for row in check.to_dict("records"):
            px, py = frame.transform(float(row["easting"]), float(row["northing"]))
            agrees = str(row.get("agreement", "")).startswith("AGREES")
            content.append("0.1 0.55 0.2 rg" if agrees else "0.8 0.1 0.1 rg")
            content.extend(_marker("square", px, py, 2.8))
            content.append("0 0 0 rg")
            content.append(
                pdf_map.pdf_text(
                    px + 4,
                    py - 2,
                    f"{row.get('label', '')} {row.get('logged_bedrock', '')[:4]}/{row.get('modelled_kind', '')[:4]}",
                    5.5,
                )
            )
    no_lines = lines.iloc[0:0] if lines is not None and len(lines) else lines
    content.extend(atlas._overlay_commands(frame, boundary, no_lines, anomalies, label=False))
    content.extend(frame.close_commands())
    y = 500.0
    content.append("0 0 0 rg")
    content.append(pdf_map.pdf_text(LEGEND_X, y, "Modelled units (young to old)", 8))
    y -= 14
    for unit, colour in zip(model.units, palette, strict=True):
        content.append(f"{colour[0] / 255:.3f} {colour[1] / 255:.3f} {colour[2] / 255:.3f} rg")
        content.append(f"{LEGEND_X:.2f} {y - 2:.2f} 10 8 re f")
        content.append("0 0 0 rg")
        content.append(
            pdf_map.pdf_text(
                LEGEND_X + 14, y, f"{_unit_label(unit)} {unit.kind}, {unit.age_ma:g} Ma", 6.5
            )
        )
        y -= 11
    y -= 6
    content.append(pdf_map.pdf_text(LEGEND_X, y, "Drill check (square at the collar)", 7.5))
    y -= 11
    content.append("0.1 0.55 0.2 rg")
    content.extend(_marker("square", LEGEND_X + 5, y + 2, 2.6))
    content.append("0 0 0 rg")
    content.append(
        pdf_map.pdf_text(LEGEND_X + 14, y, "log and model agree on the bedrock kind", 6.2)
    )
    y -= 10
    content.append("0.8 0.1 0.1 rg")
    content.extend(_marker("square", LEGEND_X + 5, y + 2, 2.6))
    content.append("0 0 0 rg")
    content.append(
        pdf_map.pdf_text(LEGEND_X + 14, y, "they disagree (label: logged/modelled)", 6.2)
    )
    y -= 14
    manifest = model.manifest
    dc = manifest.get("drill_check", {})
    notes = [
        f"Bedrock unit beneath the Quaternary cover from the implicit model; darker where the cover is thicker; "
        "unit codes in ASCII (gamma as g, pi as p, subscripts as digits). "
        f"{manifest.get('contact_points', 0)} contact points ({manifest.get('contact_points_from_logs', 0)} from logs), "
        f"{manifest.get('orientations', 0)} derived orientations, {manifest.get('resolution', {}).get('cell_m', 0):g} m cells.",
        f"Drill check: {dc.get('agree', 0)} of {dc.get('holes', 0)} logged holes agree with the model on the bedrock kind.",
        "Unit colours: "
        + "; ".join(sorted({u.colour_source for u in model.units if u.colour_source}))
        + ".",
        *(manifest.get("notes") or []),
        CAVEAT_GEO,
    ]
    _notes(content, LEGEND_X, y, notes, width=36, size=5.8)
    return pdf_map.PdfPage("\n".join(content), images)


def rasterio_rowcol(transform, xs, ys):
    """Row and column index arrays of points in a north-up raster (integer floor)."""

    xs = np.asarray(xs, dtype=float)
    ys = np.asarray(ys, dtype=float)
    cols = np.floor((xs - transform.c) / transform.a).astype(int)
    rows = np.floor((ys - transform.f) / transform.e).astype(int)
    return rows, cols


def _geomodel_section_page(
    model, subtitle, page_number, *, extent, terrain_of, collars, historical_records
):
    from mining_pipeline.core import geological_model

    content = _header(
        "Geological model (GemPy): cross-sections through the block", subtitle, page_number
    )
    images: dict[str, pdf_map.PdfImage] = {}
    lookup_grid = geological_model.unit_grid_of(model)
    if lookup_grid is None:
        content.append(
            pdf_map.pdf_text(60, 300, "The voxel block is not available; no sections.", 8)
        )
        return pdf_map.PdfPage("\n".join(content), images)
    grid, origin, cell = lookup_grid
    # ``sample_section`` wants the first cell centre; the voxel origin is the corner.
    centre_origin = tuple(float(v) + cell / 2.0 for v in origin)
    rasters = geological_model.bedrock_rasters(model)
    palette = _unit_rgb(model)
    cover_colour = next((u.colour for u in model.units if u.kind == "cover"), None)
    xmin, ymin, xmax, ymax = (float(v) for v in extent)
    # Two sections: east-west through the historical holes if any, else the centre; north-south through the centre.
    ew_north = (ymin + ymax) / 2.0
    if historical_records:
        ys = [
            float(r["geometry"].y)
            for r in historical_records
            if xmin <= r["geometry"].x <= xmax and ymin <= r["geometry"].y <= ymax
        ]
        if ys:
            ew_north = float(np.median(ys))
    ns_east = (xmin + xmax) / 2.0
    lines = (
        section_module.SectionLine(
            "G1",
            "geology",
            xmin,
            ew_north,
            xmax,
            ew_north,
            90.0,
            xmax - xmin,
            f"east-west at N {ew_north:,.0f}",
        ),
        section_module.SectionLine(
            "G2",
            "geology",
            ns_east,
            ymin,
            ns_east,
            ymax,
            0.0,
            ymax - ymin,
            f"north-south at E {ns_east:,.0f}",
        ),
    )
    left, right = 60.0, 560.0
    slots = ((312.0, 520.0), (62.0, 270.0))
    for slot, ((bottom, top), line) in enumerate(zip(slots, lines, strict=True)):
        step = max(cell / 2.0, 10.0)
        distance, east, north = line.coordinates(step_m=step)
        ground = np.asarray(terrain_of(east, north), dtype=float)
        cover = np.zeros(len(distance))
        if rasters is not None:
            # The ground the model was built on, and its cover thickness, beat the atlas terrain.
            _units, thickness, model_ground, transform = rasters
            rows, cols = rasterio_rowcol(transform, east, north)
            ok = (
                (rows >= 0)
                & (rows < model_ground.shape[0])
                & (cols >= 0)
                & (cols < model_ground.shape[1])
            )
            sampled = np.where(
                ok,
                model_ground[
                    rows.clip(0, model_ground.shape[0] - 1), cols.clip(0, model_ground.shape[1] - 1)
                ],
                np.nan,
            )
            ground = np.where(np.isfinite(sampled), sampled, ground)
            cover = np.where(
                ok,
                thickness[
                    rows.clip(0, thickness.shape[0] - 1), cols.clip(0, thickness.shape[1] - 1)
                ],
                0.0,
            )
            cover = np.where(np.isfinite(cover), cover, 0.0)
        z_top = (
            float(np.nanmax(ground)) + 20.0
            if np.isfinite(ground).any()
            else origin[2] + grid.shape[0] * cell
        )
        z_bottom = float(origin[2])
        sx = (right - left) / line.length_m
        sy = (top - bottom) / (z_top - z_bottom)
        _d, elevations, values = section_module.sample_section(
            grid.astype(float), centre_origin, cell, line, step_m=step
        )
        # Blank only cells wholly above ground; the ground clip below trims the partial ones.
        for k, g in enumerate(ground):
            if math.isfinite(g):
                values[elevations - cell / 2.0 > g, k] = np.nan
        rgb = np.full((*values.shape, 3), 247, dtype=np.uint8)
        finite = np.isfinite(values)
        rgb[finite] = palette[np.clip(values[finite].astype(int), 0, len(palette) - 1)]
        alpha = np.where(finite, 235, 0).astype(np.uint8)
        name = f"Geo{slot}"
        images[name] = pdf_map.PdfImage(
            width=rgb.shape[1],
            height=rgb.shape[0],
            rgb=np.flipud(rgb).tobytes(),
            alpha=np.flipud(alpha).tobytes(),
        )
        img_y = bottom + (float(elevations[0]) - cell / 2.0 - z_bottom) * sy
        content.append("0 0 0 rg")
        content.append(
            pdf_map.pdf_text(
                left, top + 8, f"Section {line.section_id}, {line.basis}: modelled units", 8.5
            )
        )
        content.extend(
            ("q", f"{left:.2f} {bottom:.2f} {right - left:.2f} {top - bottom:.2f} re W n")
        )
        # Clip the voxel image to the ground polygon: cells are 50 m tall, the ground is not.
        ground_pts = [
            (left + d * sx, bottom + (g - z_bottom) * sy)
            for d, g in zip(distance, ground, strict=True)
            if math.isfinite(g)
        ]
        if ground_pts:
            content.extend(
                (
                    "q",
                    f"{left:.2f} {bottom:.2f} m",
                    *(f"{x:.2f} {min(y, top):.2f} l" for x, y in ground_pts),
                    f"{right:.2f} {bottom:.2f} l h W n",
                )
            )
        content.extend(_place(name, left, img_y, right - left, len(elevations) * cell * sy))
        if ground_pts:
            content.append("Q")
        # The cover as a band from the ground down to its thickness (sub-cell, so not from voxels).
        if cover_colour is not None and (cover > 0).any():
            content.append(" ".join(f"{v:.3f}" for v in cover_colour) + " rg")
            k = 0
            while k < len(distance):
                if cover[k] <= 0 or not math.isfinite(ground[k]):
                    k += 1
                    continue
                start = k
                while k < len(distance) and cover[k] > 0 and math.isfinite(ground[k]):
                    k += 1
                run = range(start, k)
                top_edge = [
                    f"{left + distance[i] * sx:.2f} {bottom + (ground[i] - z_bottom) * sy:.2f} {'l' if i > start else 'm'}"
                    for i in run
                ]
                base_edge = [
                    f"{left + distance[i] * sx:.2f} {bottom + (ground[i] - cover[i] - z_bottom) * sy:.2f} l"
                    for i in reversed(run)
                ]
                content.extend((*top_edge, *base_edge, "h f"))
        content.extend(("0 0 0 RG", "0.9 w"))
        pts = [
            f"{left + d * sx:.2f} {bottom + (g - z_bottom) * sy:.2f} {'l' if i else 'm'}"
            for i, (d, g) in enumerate(zip(distance, ground, strict=True))
            if math.isfinite(g)
        ]
        if pts:
            content.extend((*pts, "S"))
        holes = []
        if collars is not None and len(collars):
            holes += [
                (h, "0.85 0.1 0.1")
                for h in (
                    section_module.project_hole(c, line, max_offset_m=200.0)
                    for c in collars.to_dict("records")
                )
                if h
            ]
        holes += [
            (h, "0.47 0.04 0.35")
            for h in (
                section_module.project_hole(c, line, max_offset_m=200.0) for c in historical_records
            )
            if h
        ]
        for hole, colour in holes:
            hx0 = left + hole["along_start_m"] * sx
            hy0 = bottom + (hole["elevation_start_m"] - z_bottom) * sy
            hx1 = left + hole["along_end_m"] * sx
            hy1 = bottom + (hole["elevation_end_m"] - z_bottom) * sy
            content.extend(
                (
                    f"{colour} RG",
                    "1.3 w",
                    f"{hx0:.2f} {hy0:.2f} m {hx1:.2f} {hy1:.2f} l S",
                    f"{colour} rg",
                )
            )
            content.append(pdf_map.pdf_text(hx0 + 3, hy0 + 4, hole["hole_id"], 6))
        content.append("Q")
        content.extend(_rect(left, bottom, right - left, top - bottom))
        content.append("0 0 0 rg")
        tick = 1000.0 if line.length_m > 3000 else 500.0
        for d in np.arange(0.0, line.length_m + 0.1, tick):
            px = left + d * sx
            content.append(f"{px:.2f} {bottom:.2f} m {px:.2f} {bottom - 3:.2f} l S")
            content.append(pdf_map.pdf_text(px - 8, bottom - 11, f"{d:.0f}", 6))
        for z in np.arange(math.ceil(z_bottom / 100.0) * 100.0, z_top + 0.1, 100.0):
            py = bottom + (z - z_bottom) * sy
            content.append(f"{left:.2f} {py:.2f} m {left - 3:.2f} {py:.2f} l S")
            content.append(pdf_map.pdf_text(left - 30, py - 2, f"{z:.0f}", 6))
        content.append(pdf_map.pdf_text(left - 34, top + 3, "m RL", 5.5))
    y = 500.0
    content.append("0 0 0 rg")
    content.append(pdf_map.pdf_text(628.0, y, "Units", 8))
    y -= 14
    for unit, colour in zip(model.units, palette, strict=True):
        content.append(f"{colour[0] / 255:.3f} {colour[1] / 255:.3f} {colour[2] / 255:.3f} rg")
        content.append(f"628.00 {y - 2:.2f} 10 8 re f")
        content.append("0 0 0 rg")
        content.append(pdf_map.pdf_text(642.0, y, f"{_unit_label(unit)} {unit.kind}", 6.5))
        y -= 11
    y -= 8
    _notes(
        content,
        628.0,
        y,
        (
            "Distance along the section (m) and elevation (m RL); black: ground; red: proposed scout holes within 200 m; dark magenta: historical holes within 200 m.",
            "Units below the ground only; the model is not evaluated in the air. The cover is drawn as a band from the ground to its modelled thickness (a few metres, thinner than a voxel).",
            "Unit codes in ASCII: gamma written g, pi written p, subscript digits written plain.",
            CAVEAT_GEO,
        ),
        width=44,
        size=5.8,
    )
    return pdf_map.PdfPage("\n".join(content), images)
