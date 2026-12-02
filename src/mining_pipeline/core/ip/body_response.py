"""The apparent-chargeability signature a compact body would leave in a line's readings.

A stored 2.5-D section is put back on the mesh it was inverted on (:func:`section_mesh`, from
its readings, the ground under its cells and its recorded settings), with its base model's
conductivity, and the linear IP sensitivity of those readings is computed there: the
apparent chargeability each reading gains per unit chargeability in each cell, the operator
the section's own IP fit uses.

That operator belongs to ground that continues across the line without end, which overstates
what a compact body does. A cube ``size`` on a side, centred ``offset`` from the line, keeps
only the part of each cell's strip between ``offset - size / 2`` and ``offset + size / 2``
across the line. The part beyond is taken out at its homogeneous half-space share, the
pole/dipole Frechet kernel ``(r - a).(r - m) / (|r - a|^3 |r - m|^3)`` integrated across the
line (Loke & Barker 1995), scaled so a uniform half-space reads back its own chargeability.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

import numpy as np

__all__ = ["LineSensitivity", "cube_responses", "line_sensitivity", "section_files"]

#: Gauss-Legendre nodes for the integral across the line, after ``y = depth * tan(t)`` maps
#: the kernel's own width onto a fixed interval.
_ACROSS_NODES = 48


@dataclass(frozen=True, eq=False)
class LineSensitivity:
    """A line's IP readings and their linear sensitivity on its own mesh's active cells.

    ``sensitivity`` is (readings, cells): apparent chargeability per unit chargeability, so a
    uniform chargeability reads back unchanged. ``centres`` and ``widths`` are (cells, 2) in
    chainage and elevation, ``depths`` each cell centre's depth below the ground above it.
    ``core_cells`` gives, for each row of the section's model table, its active cell, and
    ``matched`` how many rows found their cell exactly (all of them when the mesh is rebuilt as
    it was inverted).
    """

    line_id: str
    sensitivity: np.ndarray
    centres: np.ndarray
    widths: np.ndarray
    depths: np.ndarray
    readings: Any
    core_cells: np.ndarray
    matched: int


def section_ground(cells, stations) -> np.ndarray:
    """The (chainage, elevation) ground a stored section was inverted under.

    A line is inverted under the ground at its stations, joined by straight lines and held level
    beyond the ends, and every written cell keeps its depth below that ground. The station
    elevations are therefore the least-squares fit of such a line, with its knots at the
    stations, to the written cells' ground; the elevations recorded with the stations can be a
    different source (GPS rather than the terrain model) and are not used.
    """

    along = np.asarray(cells["along_m"], dtype=float)
    ground = np.asarray(cells["elevation_m"], dtype=float) + np.asarray(cells["depth_m"], float)
    knots = np.unique(np.asarray(stations, dtype=float))
    if len(knots) < 2:
        raise ValueError("a section's ground needs at least two stations")
    position = np.clip(along, knots[0], knots[-1])
    right = np.clip(np.searchsorted(knots, position, side="right"), 1, len(knots) - 1)
    left = right - 1
    share = (position - knots[left]) / (knots[right] - knots[left])
    design = np.zeros((len(along), len(knots)))
    rows = np.arange(len(along))
    design[rows, left] = 1.0 - share
    design[rows, right] += share
    fitted, *_ = np.linalg.lstsq(design, ground, rcond=None)
    return np.c_[knots, fitted]


def section_files(model_path) -> tuple[Path, Path, Path]:
    """The files :func:`line_sensitivity` reads for the section at ``model_path``: its model, the
    readings it fitted and its run's record."""

    model_path = Path(model_path)
    return (
        model_path,
        Path(str(model_path).replace("_Model_v01.parquet", "_Data_v01.parquet")),
        Path(str(model_path).replace("_Model_v01.parquet", "_Metadata_v01.json")),
    )


def line_sensitivity(model_path) -> LineSensitivity:
    """Rebuild a stored section's mesh and readings and compute their IP sensitivity."""

    import pandas as pd
    from scipy.spatial import KDTree
    from simpeg import maps

    from .contracts import InversionSettings, section_settings
    from .geometry import drape_readings
    from .inversion_2d import section_mesh
    from .linear_solver import select_solver
    from .simulations import simulation_classes

    model_path, data_path, metadata_path = section_files(model_path)
    cells = pd.read_parquet(model_path)
    frame = pd.read_parquet(data_path)
    meta = json.loads(metadata_path.read_text("utf-8"))
    known = {item.name for item in fields(InversionSettings)}
    settings = section_settings({k: v for k, v in meta["settings"].items() if k in known})
    stations = [record["station_m"] for record in meta.get("stations", [])] or np.unique(
        frame[["x_a", "x_m"]].to_numpy(float)
    )
    topography = section_ground(cells, stations)
    section = section_mesh(frame, topography, settings, spacing=float(meta["electrode_spacing_m"]))
    mesh, active = section.mesh, section.active
    draped = drape_readings(frame, section.locations, mesh, active)
    centres = mesh.cell_centers[active]
    gap, nearest = KDTree(cells[["along_m", "elevation_m"]].to_numpy(float)).query(centres)
    # Padding cells are not written with the section; they take the nearest written cell's
    # conductivity, which moves the base model's predicted chargeabilities by a fraction of
    # their uncertainty.
    conductivity = cells.conductivity_s_m.to_numpy(float)[nearest]
    _, ip_class = simulation_classes(2)
    simulation = ip_class(
        mesh,
        survey=draped.ip_survey,
        sigma=maps.InjectActiveCells(mesh, active, 1e-8) * conductivity,
        etaMap=maps.InjectActiveCells(mesh, active, 0.0),
        solver=select_solver(settings.linear_solver, dimension=2),
    )
    count = int(active.sum())
    # SimPEG's IP Jacobian is of the measured voltages; apparent chargeability divides each row
    # by its reading's DC voltage, as the simulation's own forward does.
    sensitivity = np.asarray(simulation._scale)[:, None] * np.asarray(
        simulation.getJ(np.zeros(count))
    )
    core = KDTree(centres).query(cells[["along_m", "elevation_m"]].to_numpy(float))
    return LineSensitivity(
        line_id=str(cells.line_id.iloc[0]),
        sensitivity=sensitivity,
        centres=centres,
        widths=mesh.h_gridded[active],
        depths=section.ground_of(centres[:, 0]) - centres[:, 1],
        readings=draped.ip_readings,
        core_cells=core[1],
        matched=int((core[0] < 1e-6).sum()),
    )


def _overlap(low, high, start, end):
    return np.clip(np.minimum(high, end) - np.maximum(low, start), 0.0, None)


def _electrodes(readings):
    """Per reading, each electrode's chainage and sign; a remote electrode is left out, as the
    section's own operator leaves it, whether or not its line declares where it stood: a
    section's plane cannot hold an electrode off its line."""

    out = []
    for end, sign, remote in (("a", 1.0, None), ("b", -1.0, "remote_b")):
        for rx, rsign, rremote in (("m", 1.0, None), ("n", -1.0, "remote_n")):
            present = np.ones(len(readings), dtype=bool)
            if remote is not None:
                present &= ~readings[remote].to_numpy(bool)
            if rremote is not None:
                present &= ~readings[rremote].to_numpy(bool)
            out.append(
                (
                    readings[f"x_{end}"].to_numpy(float),
                    readings[f"x_{rx}"].to_numpy(float),
                    np.where(present, sign * rsign, 0.0),
                )
            )
    return out


def _across(readings, x, z, start, end) -> np.ndarray:
    """(readings, cells) half-space kernel integrated across the line from ``start`` to ``end``.

    ``x`` and ``z`` are the cells' chainages and depths; ``start`` and ``end`` may be infinite.
    """

    nodes, weights = np.polynomial.legendre.leggauss(_ACROSS_NODES)
    scale = np.maximum(z, 1.0)
    low = np.arctan(np.asarray(start, float) / scale)
    high = np.arctan(np.asarray(end, float) / scale)
    theta = (low + high)[None, :] / 2.0 + np.outer(nodes, (high - low) / 2.0)
    y = scale[None, :] * np.tan(theta)
    jacobian = scale[None, :] / np.cos(theta) ** 2 * ((high - low) / 2.0)[None, :]
    total = np.zeros((len(readings), len(x)))
    for source, receiver, sign in _electrodes(readings):
        used = sign != 0
        if not used.any():
            continue
        ds = x[None, :] - source[used, None]
        dr = x[None, :] - receiver[used, None]
        p = ds * dr + z[None, :] ** 2
        qs = ds**2 + z[None, :] ** 2
        qr = dr**2 + z[None, :] ** 2
        value = np.zeros((int(used.sum()), len(x)))
        for node in range(_ACROSS_NODES):
            yy = y[node][None, :] ** 2
            kernel = (p + yy) / ((qs + yy) ** 1.5 * (qr + yy) ** 1.5)
            value += kernel * (weights[node] * jacobian[node])[None, :]
        total[used] += sign[used, None] * value
    return total


def cube_responses(
    line: LineSensitivity, rows: np.ndarray, *, size_m: float, offsets_m
) -> np.ndarray:
    """(offsets, readings, bodies) apparent chargeability per unit chargeability of cube bodies.

    One cube ``size_m`` on a side is centred under each of the section's model-table ``rows``,
    at each distance in ``offsets_m`` across the line from it.
    """

    centres, widths = line.centres, line.widths
    low, high = centres - widths / 2.0, centres + widths / 2.0
    area = widths[:, 0] * widths[:, 1]
    middle = centres[line.core_cells[np.asarray(rows, dtype=int)]]
    half = float(size_m) / 2.0
    weights = _cube_weights(low, high, area, middle, half)
    touched = np.unique(weights.indices)
    weights = weights.tocsr()[touched]
    depth = np.maximum(line.depths, 0.5)
    whole = _across(line.readings, centres[:, 0], depth, -np.inf, np.inf)
    # A uniform half-space reads back its own chargeability.
    norm = 1.0 / np.sum(whole * area[None, :], axis=1)
    strips = np.asarray(weights.T @ line.sensitivity[:, touched].T).T
    out = []
    for offset in np.atleast_1d(np.asarray(offsets_m, dtype=float)):
        inside = _across(
            line.readings,
            centres[touched, 0],
            depth[touched],
            np.full(len(touched), offset - half),
            np.full(len(touched), offset + half),
        )
        beyond = norm[:, None] * (whole[:, touched] - inside) * area[None, touched]
        out.append(strips - np.asarray(weights.T @ beyond.T).T)
    return np.stack(out)


def _cube_weights(low, high, area, middle, half, *, chunk: int = 256):
    """(cells, bodies) share of each section cell inside each body's cube, as a sparse matrix.

    A cube covers a handful of a section's cells, so the dense (cells, bodies) table is almost
    all zeros and, for a long line, several gigabytes; it is built a block of bodies at a time.
    """

    from scipy import sparse

    blocks = [
        sparse.csc_matrix(
            _overlap(low[:, 0, None], high[:, 0, None], m[None, :, 0] - half, m[None, :, 0] + half)
            * _overlap(
                low[:, 1, None], high[:, 1, None], m[None, :, 1] - half, m[None, :, 1] + half
            )
            / area[:, None]
        )
        for m in (middle[start : start + chunk] for start in range(0, len(middle), chunk))
    ]
    if not blocks:
        return sparse.csc_matrix((len(low), 0))
    return sparse.hstack(blocks, format="csc")
