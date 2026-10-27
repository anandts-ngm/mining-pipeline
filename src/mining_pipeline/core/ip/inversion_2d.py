"""Topography-following 2.5-D DC/IP sections."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, NamedTuple

import numpy as np

from .contracts import InversionSettings, LineInversion
from .depth_of_investigation import DoiGeometry
from .geometry import (
    classify_array,
    drape_readings,
    line_electrodes,
    next_power_of_two,
    pseudo_positions,
)
from .inversion import solve_models
from .model_support import electrical_model_support
from .quality import assess_readings, qc_summary
from .results import attach_fit, inversion_metadata
from .section_products import (
    METAL_FACTOR,
    NORMALIZED_CHARGEABILITY,
    add_conductivity_scaled,
    chargeable_threshold,
)

IP_INVERSION_SUFFIX = "_Phase11_IP_Inversion"
LINE_LAYER = "ip_inversion_line"
ZONE_LAYER = "ip_chargeable_zone"
CELL_LAYER = "ip_model_cell"
STRIP_LAYER = "ip_depth_strip"
CAVEAT = (
    "2.5-D DC conductivity followed by linearized IP chargeability with fixed conductivity. "
    "DC and IP have separate DOI indices, from reference models or from the data-weighted "
    "sensitivity. IP DOI is conditional on conductivity; neither index measures resolution or "
    "proves continuity between lines. Pseudodepth is schematic."
)
#: The ``doi_support`` a chargeable zone states, by the DOI its cells were judged against.
ZONE_DOI_SUPPORT = {
    "reference_pair": "within_conditional_ip_doi",
    "sensitivity": "within_ip_sensitivity_doi",
}


class SectionMesh(NamedTuple):
    """The topography-following 2-D tree mesh one line is inverted on."""

    mesh: Any
    active: np.ndarray
    #: Ground elevation at any chainage, from the supplied topography.
    ground_of: Callable[[np.ndarray], np.ndarray]
    #: Modelled depth below the lowest electrode.
    depth_m: float
    core_cell_m: float
    first_electrode_m: float
    last_electrode_m: float
    #: Every reading's separation between its current and potential electrodes.
    separation_m: np.ndarray

    def locations(self, rows) -> dict[str, np.ndarray]:
        """Each electrode of ``rows`` at its chainage and the ground elevation there."""

        return {end: np.c_[rows[f"x_{end}"], self.ground_of(rows[f"x_{end}"])] for end in "abmn"}


def section_mesh(frame, topography, settings: InversionSettings, *, spacing: float) -> SectionMesh:
    """The mesh :func:`invert_line` inverts ``frame``'s readings on.

    It depends only on the readings' electrodes, the topography and the settings, so a stored
    line can be put back on the mesh it was inverted on.
    """

    from discretize import TreeMesh
    from discretize.utils import active_from_xyz, refine_tree_xyz

    electrodes = line_electrodes(frame)
    topo = np.asarray(topography, dtype=float)
    topo = topo[np.argsort(topo[:, 0])]

    def ground_of(x):
        return np.interp(x, topo[:, 0], topo[:, 1])

    xa, xm = frame["x_a"].to_numpy(float), frame["x_m"].to_numpy(float)
    xb = np.where(frame["remote_b"], np.nan, frame["x_b"].to_numpy(float))
    xn = np.where(frame["remote_n"], np.nan, frame["x_n"].to_numpy(float))
    separation = np.abs(np.nanmean(np.c_[xm, xn], axis=1) - np.nanmean(np.c_[xa, xb], axis=1))
    depth = max(settings.min_depth_m, settings.depth_fraction * float(separation.max()))
    cell = max(spacing * settings.cell_fraction, 1.0)
    x_min, x_max = float(electrodes.min()), float(electrodes.max())
    z_top = float(ground_of(electrodes).max()) + 2 * cell
    z_bottom = float(ground_of(electrodes).min()) - depth - settings.padding_m
    nx = next_power_of_two((x_max - x_min + 2 * settings.padding_m) / cell, minimum=2.0)
    nz = next_power_of_two((z_top - z_bottom) / cell, minimum=2.0)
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
    return SectionMesh(
        mesh=mesh,
        active=active_from_xyz(mesh, topo_full),
        ground_of=ground_of,
        depth_m=depth,
        core_cell_m=cell,
        first_electrode_m=x_min,
        last_electrode_m=x_max,
        separation_m=separation,
    )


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

    qc = assess_readings(readings, settings, line_id=line_id)
    frame = qc[qc["use_dc"]].copy().reset_index(drop=True)
    if frame.empty:
        raise ValueError(f"{line_id}: no valid DC observations after QC")
    notes: list[str] = []
    if len(frame) < len(qc):
        notes.append(f"{len(qc) - len(frame)} invalid DC readings excluded; retained in QC table")
    array = classify_array(frame)
    electrodes = line_electrodes(frame)
    spacing = float(
        station_spacing_m
        or (np.median(np.diff(np.sort(electrodes))) if len(electrodes) > 1 else 50.0)
    )
    section = section_mesh(frame, topography, settings, spacing=spacing)
    mesh, active, ground_of = section.mesh, section.active, section.ground_of
    depth, separation, cell = section.depth_m, section.separation_m, section.core_cell_m
    x_min, x_max = section.first_electrode_m, section.last_electrode_m
    xa, xm = frame["x_a"].to_numpy(float), frame["x_m"].to_numpy(float)
    n_active = int(active.sum())

    draped = drape_readings(frame, section.locations, mesh, active)
    frame, order, background_rho = draped.readings, draped.order, draped.background_rho
    notes.extend(draped.notes)

    # Model cells inside the core: under the line, down to the modelled depth.
    centres = mesh.cell_centers[active]
    widths = mesh.h_gridded[active]
    ground = ground_of(centres[:, 0])
    in_core = (
        (centres[:, 0] >= x_min - 2 * spacing)
        & (centres[:, 0] <= x_max + 2 * spacing)
        & (centres[:, 1] >= ground - depth)
    )
    fitted = solve_models(
        mesh,
        active,
        draped.survey,
        draped.ip_survey,
        frame,
        draped.ip_readings,
        settings,
        background_rho,
        checkpoint_dir=checkpoint_dir,
        doi_geometry=DoiGeometry(
            core=in_core,
            depths=ground - centres[:, 1],
            survey_columns=(centres[:, 0] >= x_min) & (centres[:, 0] <= x_max),
        ),
    )
    sigma, eta = np.exp(fitted.dc.model), fitted.ip.model
    attach_fit(frame, fitted, draped.ip_indices, draped.geometric_factors)
    pseudo_x, pseudo_depth = pseudo_positions(frame)
    frame["pseudo_x_m"] = pseudo_x
    frame["pseudo_depth_m"] = pseudo_depth
    frame["pseudo_elevation_m"] = ground_of(pseudo_x) - pseudo_depth
    frame["separation_m"] = (
        separation[order] if len(separation) == len(order) else np.abs(xm - xa)[order]
    )
    frame.insert(0, "line_id", line_id)

    dc_doi, _dc_basis = fitted.judged_doi("dc")
    ip_doi, ip_basis = fitted.judged_doi("ip")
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
            "doi_index": ip_doi,
            "doi_ip_index": ip_doi,
            "doi_dc_index": dc_doi,
            "sensitivity_doi_ip_index": _or_nan(fitted.ip_sensitivity_doi, n_active),
            "sensitivity_doi_dc_index": _or_nan(fitted.dc_sensitivity_doi, n_active),
            "in_core": in_core,
        }
    )
    if fitted.sparse_ip is not None:
        cells["chargeability_sparse_mv_v"] = fitted.sparse_ip.model * 1000
    for quantity, values in (fitted.ensemble_fields or {}).items():
        cells[quantity] = values
    cells = cells[in_core].reset_index(drop=True)
    add_conductivity_scaled(cells)
    zones, threshold = chargeable_zones(cells, settings, doi_basis=ip_basis)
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
        "derived_quantities": {
            "normalized_chargeability": NORMALIZED_CHARGEABILITY,
            "metal_factor": METAL_FACTOR,
        },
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


def chargeable_zones(
    cells, settings: InversionSettings = InversionSettings(), *, doi_basis="reference_pair"
):
    """Connected runs of chargeable, data-constrained cells along the line, as a table.

    A zone is a contiguous stretch of chainage whose column holds at least one cell above the
    threshold and inside the depth of investigation; its depth range is that of those cells.
    ``doi_basis`` names the DOI the cells' ``doi_index`` holds.
    """

    import pandas as pd

    if cells is None or not len(cells):
        return pd.DataFrame(), float("nan")
    assessed = np.isfinite(cells["doi_index"]).any()
    good = cells[cells["doi_index"] <= settings.doi_threshold] if assessed else cells
    good = good[np.isfinite(good["chargeability_mv_v"])]
    threshold = chargeable_threshold(cells, settings)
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
                "doi_support": ZONE_DOI_SUPPORT.get(str(doi_basis), "unknown")
                if assessed
                else "unknown",
            }
        )
    return pd.DataFrame(rows), threshold


def _or_nan(values, count: int) -> np.ndarray:
    return np.full(count, np.nan) if values is None else values


# --------------------------------------------------------------------------- products
