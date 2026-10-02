"""Topography-following 2.5-D DC/IP sections."""

from __future__ import annotations

import math

import numpy as np

from .contracts import InversionSettings, LineInversion
from .geometry import (
    build_dc_survey,
    classify_array,
    geometric_factor,
    ip_survey_from,
    pseudo_positions,
)
from .inversion import solve_models
from .model_support import electrical_model_support
from .quality import assess_readings, qc_summary
from .results import attach_fit, inversion_metadata

IP_INVERSION_SUFFIX = "_Phase11_IP_Inversion"
LINE_LAYER = "ip_inversion_line"
ZONE_LAYER = "ip_chargeable_zone"
CELL_LAYER = "ip_model_cell"
REMOTE_M = 9.0e4
POLE_POLE_DEPTH_FRACTION = 0.35
DOI_DISPLAY_THRESHOLD = 0.4
CAVEAT = (
    "2.5-D DC conductivity followed by linearized IP chargeability with fixed conductivity. "
    "DC and IP have separate reference-model DOI indices. IP DOI is conditional on conductivity; "
    "neither index measures resolution or proves continuity between lines. Pseudodepth is schematic."
)


def _next_power_of_two(value: float) -> int:
    return int(2 ** math.ceil(math.log2(max(value, 2.0))))


def invert_line(
    readings,
    topography,
    *,
    line_id: str,
    settings: InversionSettings = InversionSettings(),
    station_spacing_m: float | None = None,
    checkpoint_dir=None,
) -> LineInversion:
    """Invert one line's readings on a topography-following 2-D tree mesh.

    ``topography`` is an ``(n, 2)`` array of chainage and elevation along the line, covering at
    least the electrodes. Returns the fitted readings, the model cells within the core and the
    chargeable zones the model contains.
    """

    import pandas as pd
    from discretize import TreeMesh
    from discretize.utils import active_from_xyz, refine_tree_xyz

    qc = assess_readings(readings, settings)
    frame = qc[qc["use_dc"]].copy().reset_index(drop=True)
    if frame.empty:
        raise ValueError(f"{line_id}: no valid DC observations after QC")
    notes: list[str] = []
    if len(frame) < len(qc):
        notes.append(f"{len(qc) - len(frame)} invalid DC readings excluded; retained in QC table")
    array = classify_array(frame)
    electrodes = np.unique(
        np.concatenate(
            [
                frame["x_a"],
                frame["x_m"],
                frame.loc[~frame["remote_b"], "x_b"],
                frame.loc[~frame["remote_n"], "x_n"],
            ]
        )
    )
    electrodes = electrodes[np.abs(electrodes) < REMOTE_M]
    spacing = float(
        station_spacing_m
        or (np.median(np.diff(np.sort(electrodes))) if len(electrodes) > 1 else 50.0)
    )
    topo = np.asarray(topography, dtype=float)
    topo = topo[np.argsort(topo[:, 0])]
    ground_of = lambda x: np.interp(x, topo[:, 0], topo[:, 1])  # noqa: E731

    xa, xm = frame["x_a"].to_numpy(float), frame["x_m"].to_numpy(float)
    xb = np.where(frame["remote_b"], np.nan, frame["x_b"].to_numpy(float))
    xn = np.where(frame["remote_n"], np.nan, frame["x_n"].to_numpy(float))
    separation = np.abs(np.nanmean(np.c_[xm, xn], axis=1) - np.nanmean(np.c_[xa, xb], axis=1))
    depth = max(settings.min_depth_m, settings.depth_fraction * float(separation.max()))
    cell = max(spacing * settings.cell_fraction, 1.0)
    x_min, x_max = float(electrodes.min()), float(electrodes.max())
    z_top = float(ground_of(electrodes).max()) + 2 * cell
    z_bottom = float(ground_of(electrodes).min()) - depth - settings.padding_m
    nx = _next_power_of_two((x_max - x_min + 2 * settings.padding_m) / cell)
    nz = _next_power_of_two((z_top - z_bottom) / cell)
    origin = [
        x_min - settings.padding_m - ((nx * cell) - (x_max - x_min + 2 * settings.padding_m)) / 2.0,
        z_top - nz * cell,
    ]
    mesh = TreeMesh([[(cell, nx)], [(cell, nz)]], origin=origin, diagonal_balance=True)
    pad_x = np.arange(origin[0], origin[0] + nx * cell + cell, cell)
    topo_full = np.c_[pad_x, ground_of(np.clip(pad_x, topo[0, 0], topo[-1, 0]))]
    mesh = refine_tree_xyz(
        mesh, topo_full, octree_levels=[2, 2, 2, 2], method="surface", finalize=False
    )
    mesh = refine_tree_xyz(
        mesh,
        np.c_[electrodes, ground_of(electrodes)],
        octree_levels=[6, 6, 4],
        method="radial",
        finalize=False,
    )
    mesh.finalize()
    active = active_from_xyz(mesh, topo_full)
    n_active = int(active.sum())

    locations = {end: np.c_[frame[f"x_{end}"], ground_of(frame[f"x_{end}"])] for end in "abmn"}
    survey, order = build_dc_survey(frame, locations)
    survey.drape_electrodes_on_topography(mesh, active, option="top")
    frame = frame.iloc[order].reset_index(drop=True)
    ip_indices = np.flatnonzero(frame["use_ip"].to_numpy(bool))
    ip_frame = frame.iloc[ip_indices].reset_index(drop=True)
    ip_locations = {end: locations[end][order][ip_indices] for end in "abmn"}
    ip_dc_survey, ip_order = build_dc_survey(ip_frame, ip_locations)
    if len(ip_frame):
        ip_dc_survey.drape_electrodes_on_topography(mesh, active, option="top")
    ip_frame = ip_frame.iloc[ip_order].reset_index(drop=True)
    ip_indices = ip_indices[ip_order]
    dobs = frame["r_ohm"].to_numpy(float)
    k = geometric_factor(frame)
    rho_a = k * dobs
    positive = rho_a > 0
    if not positive.all():
        notes.append(
            f"{int((~positive).sum())} reading(s) with a negative apparent resistivity kept as measured"
        )
    background_rho = float(np.median(rho_a[positive])) if positive.any() else 100.0

    fitted = solve_models(
        mesh,
        active,
        survey,
        ip_survey_from(ip_dc_survey),
        frame,
        ip_frame,
        settings,
        background_rho,
        checkpoint_dir=checkpoint_dir,
    )
    sigma, eta = np.exp(fitted.dc.model), fitted.ip.model
    attach_fit(frame, fitted, ip_indices, k)
    pseudo_x, pseudo_depth = pseudo_positions(frame)
    frame["pseudo_x_m"] = pseudo_x
    frame["pseudo_depth_m"] = pseudo_depth
    frame["pseudo_elevation_m"] = ground_of(pseudo_x) - pseudo_depth
    frame["separation_m"] = (
        separation[order] if len(separation) == len(order) else np.abs(xm - xa)[order]
    )
    frame.insert(0, "line_id", line_id)

    # Model cells inside the core: under the line, down to the modelled depth.
    centres = mesh.cell_centers[active]
    widths = mesh.h_gridded[active]
    ground = ground_of(centres[:, 0])
    in_core = (
        (centres[:, 0] >= x_min - 2 * spacing)
        & (centres[:, 0] <= x_max + 2 * spacing)
        & (centres[:, 1] >= ground - depth)
    )
    cells = pd.DataFrame(
        {
            "line_id": line_id,
            "along_m": centres[:, 0],
            "elevation_m": centres[:, 1],
            "depth_m": ground - centres[:, 1],
            "cell_m": widths[:, 0],
            "resistivity_ohm_m": 1.0 / sigma,
            "conductivity_s_m": sigma,
            "chargeability_mv_v": eta * 1000.0,
            "sensitivity_dc": fitted.dc.sensitivity,
            "sensitivity_ip": fitted.ip.sensitivity,
            "doi_index": fitted.ip_doi,
            "doi_ip_index": fitted.ip_doi,
            "doi_dc_index": fitted.dc_doi,
            "in_core": in_core,
        }
    )
    if fitted.sparse_ip is not None:
        cells["chargeability_sparse_mv_v"] = fitted.sparse_ip.model * 1000
    for quantity, values in (fitted.ensemble_fields or {}).items():
        cells[quantity] = values
    cells = cells[in_core].reset_index(drop=True)
    zones, threshold = chargeable_zones(cells, settings)
    metadata = {
        "line_id": line_id,
        "array": array,
        "readings": int(len(frame)),
        "electrodes": int(len(electrodes)),
        "electrode_spacing_m": spacing,
        "max_separation_m": float(separation.max()),
        "mesh": {
            "type": "TreeMesh 2D",
            "cells": int(mesh.nC),
            "active_cells": n_active,
            "core_cell_m": cell,
            "depth_m": depth,
            "padding_m": settings.padding_m,
        },
        **inversion_metadata(fitted, settings, background_rho, in_core, mesh.cell_volumes[active]),
        "qc": qc_summary(qc),
        "chargeable_zones": {"threshold_mv_v": threshold, "count": int(len(zones))},
        "caveat": CAVEAT,
        "notes": notes,
    }
    support = electrical_model_support(metadata)
    metadata["model_support"] = support.fields()
    if len(zones):
        zones = zones.assign(
            decision_use=support.decision_use, decision_basis=support.decision_basis
        )
    return LineInversion(
        line_id=line_id,
        array=array,
        readings=frame,
        cells=cells,
        zones=zones,
        metadata=metadata,
        notes=tuple(notes),
        qc_readings=qc,
    )


def _history(directive) -> dict[str, list[float]]:
    out: dict[str, list[float]] = {}
    for name in ("beta", "phi_d", "phi_m"):
        values = getattr(directive, name, None)
        try:
            out[name] = [float(v) for v in (values or [])]
        except (TypeError, ValueError):
            out[name] = []
    return out


def chargeable_zones(cells, settings: InversionSettings = InversionSettings()):
    """Connected runs of chargeable, data-constrained cells along the line, as a table.

    A zone is a contiguous stretch of chainage whose column holds at least one cell above the
    threshold and inside the depth of investigation; its depth range is that of those cells.
    """

    import pandas as pd

    if cells is None or not len(cells):
        return pd.DataFrame(), float("nan")
    assessed = np.isfinite(cells["doi_index"]).any()
    good = cells[cells["doi_index"] <= settings.doi_threshold] if assessed else cells
    good = good[np.isfinite(good["chargeability_mv_v"])]
    values = good["chargeability_mv_v"].to_numpy(float) if len(good) else np.array([])
    threshold = (
        float(max(settings.chargeable_min_mv_v, np.percentile(values, 90)))
        if values.size
        else settings.chargeable_min_mv_v
    )
    hot = good[good["chargeability_mv_v"] >= threshold]
    if not len(hot):
        return pd.DataFrame(), threshold
    starts = (hot["along_m"] - hot["cell_m"] / 2.0).to_numpy(float)
    ends = (hot["along_m"] + hot["cell_m"] / 2.0).to_numpy(float)
    order = np.argsort(starts, kind="stable")
    starts, ends = starts[order], ends[order]
    hot = hot.iloc[order]
    # A projected column zone may contain disconnected depths. Only an actual
    # chainage gap separates runs; unrelated fine cells cannot change adjacency.
    tolerance = np.finfo(float).eps * max(1.0, float(np.abs(np.r_[starts, ends]).max())) * 8
    breaks = np.flatnonzero(starts[1:] > np.maximum.accumulate(ends)[:-1] + tolerance) + 1
    rows = []
    for index, group_index in enumerate(np.split(np.arange(len(hot)), breaks)):
        group = hot.iloc[group_index]
        rows.append(
            {
                "zone_id": f"{cells['line_id'].iloc[0]}-IP{index + 1:02d}",
                "line_id": cells["line_id"].iloc[0],
                "along_from_m": float((group["along_m"] - group["cell_m"] / 2.0).min()),
                "along_to_m": float((group["along_m"] + group["cell_m"] / 2.0).max()),
                "depth_from_m": float((group["depth_m"] - group["cell_m"] / 2.0).min()),
                "depth_to_m": float((group["depth_m"] + group["cell_m"] / 2.0).max()),
                "chargeability_max_mv_v": float(group["chargeability_mv_v"].max()),
                "chargeability_mean_mv_v": float(group["chargeability_mv_v"].mean()),
                "resistivity_median_ohm_m": float(group["resistivity_ohm_m"].median()),
                "cells": int(len(group)),
                "threshold_mv_v": threshold,
                "doi_support": "within_conditional_ip_doi" if assessed else "unknown",
            }
        )
    return pd.DataFrame(rows), threshold


# --------------------------------------------------------------------------- products
