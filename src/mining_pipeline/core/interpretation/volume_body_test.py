"""Whether a joint 3-D DC/IP model's readings rule out a target body where the model cannot see.

This is the drill calculation's body test (:mod:`body_detection`) for a joint model, as
``core/ip/body_response.py`` is for a 2.5-D section. A cube of the declared size, centred on a
grid cell and cut off at the ground, with a chargeability of its own, would add its own apparent
chargeability to the readings of the chargeability fit whose ground holds it. The joint model's
chargeability is linear in the cells' chargeability once the conductivity is fixed (Li and
Oldenburg 2000), and the fit used exactly that operator, the readings' sensitivity at the
model's conductivity; the cube's signature is that operator applied to the cube. Nothing is
approximated beyond the fit's own linearisation.

A run keeps no sensitivity: it is assembled in a temporary store and removed with the fit. It is
computed again from what the run wrote (:func:`rebuild`). The model file holds every cell of the
model's octree with its level, so the octree is rebuilt cell for cell, and its active cells are
those the model gives a conductivity. The potential was solved on the same octree with its cells
at each electrode split further (``ip.forward_mesh``), which is made again from the fitted
readings' electrodes as the inversion made it (``inversion_3d._octree``). The rebuild is checked
against the run's own record: both meshes must hold the cells the run counted, and the potential
of every reading on the rebuilt meshes must give the resistance the fit predicted, within
:data:`PREDICTION_TOLERANCE`. A model that does not rebuild is refused rather than tested on a
mesh it was not fitted on.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from mining_pipeline.core.interpretation.body_detection import fit_background

if TYPE_CHECKING:
    from mining_pipeline.core.interpretation.body_test_cache import BodyTestCache

__all__ = [
    "PREDICTION_TOLERANCE",
    "JointModel",
    "VolumeTest",
    "cube_weights",
    "rebuild",
    "volume_test",
]

log = logging.getLogger(__name__)

#: How far, as a share of it, the resistance a rebuilt reading predicts may lie from the one the
#: fit predicted before the rebuild is refused. The rebuilt system is the fit's own, so the two
#: differ by the solver's rounding alone: at most 1.6e-14 on the four Nudengiin Khar models of 16
#: November 2026, whose rebuilt chargeability predictions also match the fits' to 7e-15. Two
#: meshes that drape a few electrodes one cell apart change about 7 % of Altan Jim's readings by
#: more than 5 % on uniform ground.
PREDICTION_TOLERANCE = 1e-6
#: Cubes whose signatures are formed in one pass over the stored sensitivities: each pass reads
#: the whole of a fit's sensitivity from its temporary store, and each cube's signature is a
#: column as long as the fit's readings.
CUBE_CHUNK = 2000
#: Rows of the sensitivity assembled and stored at a time, as the bounded inversion stores them.
SENSITIVITY_ROWS = 64


@dataclass(frozen=True, eq=False)
class JointModel:
    """A joint 3-D model's meshes and fitted readings, rebuilt from its run's files.

    ``mesh`` is the model's octree and ``active`` its ground; ``forward`` the finer mesh the
    potential was solved on (``None`` where the run solved it on the model's cells);
    ``conductivity`` the model's conductivity on its active cells, in S/m; ``fit`` each mesh
    cell's chargeability fit (``CHARGEABILITY_GROUP_FIELD``, 1 throughout a model of one fit);
    ``readings`` the readings the run fitted, in the order it wrote them, and ``fits`` each fit's
    number, scope and lines.
    """

    mesh: Any
    active: np.ndarray
    forward: Any
    conductivity: np.ndarray
    fit: np.ndarray
    readings: pd.DataFrame
    fits: tuple[tuple[int, str, tuple[str, ...]], ...]

    def record(self) -> dict[str, Any]:
        return {
            "model_cells": int(self.mesh.n_cells),
            "model_active_cells": int(self.active.sum()),
            "forward_cells": None if self.forward is None else int(self.forward.mesh.n_cells),
            "forward_active_cells": None
            if self.forward is None
            else int(self.forward.active.sum()),
        }


@dataclass(frozen=True, eq=False)
class VolumeTest:
    """Each tested cube's chargeability fit (0 where none was tested: its centre lies in no
    active model cell), estimated contrast and information, and the test's record."""

    fit: np.ndarray
    estimate: np.ndarray
    information: np.ndarray
    record: dict[str, Any]


def _voxels(grid) -> tuple[np.ndarray, np.ndarray]:
    """Each cell's lower and upper corner in a model file of axis-aligned voxels."""

    cells = np.asarray(grid.cells).reshape(grid.n_cells, -1)
    if cells.shape[1] != 9 or (cells[:, 0] != 8).any():
        raise ValueError("a joint model file holds voxels of eight corners")
    corners = np.asarray(grid.points, dtype=float)[cells[:, 1:]]
    return corners.min(axis=1), corners.max(axis=1)


def _octree(low, high, levels, finer: int):
    """The octree of the model file's cells with base cells ``2**finer`` times finer than its
    finest, left unfinalised so a forward mesh can be refined further."""

    from discretize import TreeMesh

    widths = high - low
    smallest = float(widths.min())
    origin = low.min(axis=0)
    counts = np.rint((high.max(axis=0) - origin) / smallest).astype(int) * 2**finer
    mesh = TreeMesh(
        [[(smallest / 2**finer, int(count))] for count in counts],
        origin=origin,
        diagonal_balance=True,
    )
    mesh.insert_cells((low + high) / 2.0, levels, finalize=False)
    return mesh


def rebuild(path, metadata_path, data_path) -> JointModel:
    """The joint 3-D model at ``path`` (``IP_3D_Chargeability_Model_v01.vtu``) with the meshes
    its readings were fitted on, checked against the counts its run recorded; ``metadata_path``
    and ``data_path`` are the run's record and fitted readings beside it
    (``geophysical_members.volume_model_files``)."""

    import pyvista as pv

    from mining_pipeline.core.ip.contracts import CHARGEABILITY_GROUP_FIELD, chargeability_views
    from mining_pipeline.core.ip.forward_mesh import ForwardMesh
    from mining_pipeline.core.ip.inversion_3d import ELECTRODE_PADDING_CELLS, _electrodes

    metadata = json.loads(Path(metadata_path).read_text(encoding="utf-8"))
    readings = pd.read_parquet(data_path)
    grid = pv.read(path)
    low, high = _voxels(grid)
    levels = np.asarray(grid.cell_data["octreeLevel"], dtype=int)
    mesh = _octree(low, high, levels, 0)
    mesh.finalize()
    if mesh.n_cells != grid.n_cells or not np.allclose(
        mesh.cell_centers, (low + high) / 2.0, rtol=0.0, atol=1e-6
    ):
        raise ValueError(f"{path}: its cells do not rebuild the octree the model was written on")
    conductivity = np.asarray(grid.cell_data["conductivity_s_m"], dtype=float)
    active = np.isfinite(conductivity)
    recorded = metadata.get("mesh") or {}
    finer = int(recorded.get("electrode_refinement_levels") or 0)
    forward = None
    if finer:
        fine = _octree(low, high, levels, finer)
        fine.refine_points(
            _electrodes(readings),
            level=-1,
            padding_cells_by_level=[ELECTRODE_PADDING_CELLS] * finer,
            finalize=False,
        )
        fine.finalize()
        forward = ForwardMesh.nested(mesh, active, fine)
    fit = (
        np.asarray(grid.cell_data[CHARGEABILITY_GROUP_FIELD], dtype=float)
        if CHARGEABILITY_GROUP_FIELD in grid.cell_data
        else np.ones(grid.n_cells)
    )
    model = JointModel(
        mesh=mesh,
        active=active,
        forward=forward,
        conductivity=conductivity[active],
        fit=np.where(np.isfinite(fit), fit, 0).astype(int),
        readings=readings,
        fits=tuple(
            (
                int(view["chargeability_group"]),
                str(view["chargeability_scope"]),
                tuple(
                    str(line["line_id"])
                    for line in view.get("lines") or ()
                    if line.get("chargeability_inverted") is not False
                ),
            )
            for view in chargeability_views(metadata)
        ),
    )
    built = model.record()
    expected = {
        "model_cells": recorded.get("cells"),
        "model_active_cells": recorded.get("active_cells"),
        "forward_cells": (recorded.get("forward_mesh") or {}).get("cells"),
        "forward_active_cells": (recorded.get("forward_mesh") or {}).get("active_cells"),
    }
    differ = {key: (built[key], value) for key, value in expected.items() if value != built[key]}
    if differ:
        raise ValueError(
            f"{path}: the rebuilt meshes do not hold the cells its run recorded "
            f"(rebuilt, recorded): {differ}"
        )
    return model


def _fit_rows(model: JointModel, number: int, lines: tuple[str, ...]) -> np.ndarray:
    rows = model.readings["use_ip"].to_numpy(bool)
    if len(model.fits) > 1:
        rows = rows & model.readings["line_id"].astype(str).isin(lines).to_numpy()
    return rows


def _sensitivity(model: JointModel, rows: np.ndarray):
    """The readings of one chargeability fit as the fit modelled them, their linear sensitivity
    at the model's conductivity (a store of row blocks, apparent chargeability before the
    division by each reading's potential) and that potential, whose inverse is the scale."""

    from simpeg import maps

    from mining_pipeline.core.ip.forward_mesh import solved_on
    from mining_pipeline.core.ip.geometry import drape_chargeability
    from mining_pipeline.core.ip.inversion_3d import _locations
    from mining_pipeline.core.ip.linear_solver import select_solver
    from mining_pipeline.core.ip.simulations import simulation_classes

    mesh, active = solved_on(model.mesh, model.active, model.forward)
    draped = drape_chargeability(model.readings, rows, _locations, mesh, active, place_remotes=True)

    def onto(value: float):
        if model.forward is None:
            return maps.InjectActiveCells(model.mesh, model.active, value)
        return model.forward.inject(value)

    _, ip_class = simulation_classes(3, sensitivity_mode="bounded")
    simulation = ip_class(
        mesh,
        survey=draped.survey,
        sigma=onto(1e-8) * model.conductivity,
        etaMap=onto(0.0),
        storeJ=True,
        solver=select_solver("auto", dimension=3),
        sensitivity_batch_rows=SENSITIVITY_ROWS,
    )
    store = simulation.getJ(np.zeros(len(model.conductivity)))
    return draped.readings, simulation, store, np.asarray(simulation._scale, dtype=float)


def cube_weights(mesh, active: np.ndarray, centres: np.ndarray, size: float):
    """(active cells, cubes) share of each active cell inside a cube ``size`` on a side centred
    on each of ``centres``, as a sparse matrix. The air is no active cell, so a cube reaching
    above the ground is cut off there.

    The cells a cube meets are found from a lattice of points through it no more than half the
    finest cell apart, which every cell meeting it holds one of, and the share is then the exact
    overlap of the cell with the cube.
    """

    from scipy import sparse

    centres = np.asarray(centres, dtype=float).reshape(-1, 3)
    half = float(size) / 2.0
    steps = int(np.ceil(size / (float(mesh.h_gridded.min()) / 2.0))) + 1
    # Just inside the faces, so a cell touching the cube only on a face is not counted.
    along = np.linspace(-half, half, steps) * (1.0 - 1e-9)
    lattice = np.stack(np.meshgrid(along, along, along, indexing="ij"), axis=-1).reshape(-1, 3)
    points = (centres[:, None, :] + lattice[None, :, :]).reshape(-1, 3)
    owner = np.asarray(mesh.get_containing_cells(points)).reshape(len(centres), -1)
    cube = np.repeat(np.arange(len(centres)), owner.shape[1])
    pairs = np.unique(np.c_[cube, owner.ravel()], axis=0)
    index = np.full(mesh.n_cells, -1, dtype=np.int64)
    index[active] = np.arange(int(active.sum()))
    pairs = pairs[index[pairs[:, 1]] >= 0]
    width = mesh.h_gridded[pairs[:, 1]]
    low = mesh.cell_centers[pairs[:, 1]] - width / 2.0
    middle = centres[pairs[:, 0]]
    overlap = np.prod(
        np.clip(np.minimum(low + width, middle + half) - np.maximum(low, middle - half), 0.0, None),
        axis=1,
    )
    share = overlap / np.prod(width, axis=1)
    return sparse.csc_matrix(
        (share, (index[pairs[:, 1]], pairs[:, 0])), shape=(int(active.sum()), len(centres))
    )


def _midpoints(readings: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Each reading's plan position, the midpoint of its grounded electrodes, and its
    pseudo-depth (``ip.geometry.pseudo_positions``, from the separation along its line)."""

    from mining_pipeline.core.ip.geometry import pseudo_positions

    _, depth = pseudo_positions(readings)
    middle = []
    for axis in "en":
        a, m = readings[f"{axis}_a"].to_numpy(float), readings[f"{axis}_m"].to_numpy(float)
        b = np.where(readings["remote_b"].to_numpy(bool), a, readings[f"{axis}_b"].to_numpy(float))
        n = np.where(readings["remote_n"].to_numpy(bool), m, readings[f"{axis}_n"].to_numpy(float))
        middle.append(((a + b) / 2.0 + (m + n) / 2.0) / 2.0)
    return middle[0], middle[1], np.asarray(depth, dtype=float)


def _fit_test(
    model: JointModel,
    rows: np.ndarray,
    centres: np.ndarray,
    size: float,
    cache: BodyTestCache | None = None,
):
    """One chargeability fit's cubes at ``centres`` tested against its readings: each cube's
    estimated chargeability and its information, and the fit's record. ``cache`` keeps the
    background's REML fit (``body_detection.fit_background``)."""

    readings, simulation, store, scale = _sensitivity(model, rows)
    try:
        predicted = readings["r_predicted_ohm"].to_numpy(float)
        difference = np.abs(1.0 / (scale * predicted) - 1.0)
        if not difference.max(initial=0.0) <= PREDICTION_TOLERANCE:
            raise ValueError(
                "the rebuilt joint model does not reproduce the resistances its fit predicted "
                f"(largest relative difference {difference.max():.3g})"
            )
        east, north, depth = _midpoints(readings)
        background = fit_background(
            np.c_[east, north, depth],
            readings["m_mv_v"].to_numpy(float),
            readings["m_uncertainty_mv_v"].to_numpy(float),
            np.column_stack([np.ones(len(readings)), depth / 100.0]),
            anisotropic=True,
            cache=cache,
        )
        estimate = np.full(len(centres), np.nan)
        information = np.full(len(centres), np.nan)
        for start in range(0, len(centres), CUBE_CHUNK):
            weights = cube_weights(
                model.mesh, model.active, centres[start : start + CUBE_CHUNK], size
            ).T.tocsr()
            responses = np.empty((len(readings), weights.shape[0]))
            for part, block in store.blocks():
                responses[part] = (weights @ block.T).T
            responses *= scale[:, None]
            found = background.estimates(responses)
            estimate[start : start + CUBE_CHUNK], information[start : start + CUBE_CHUNK] = found
    finally:
        simulation.close_sensitivities()
    return (
        estimate,
        information,
        {
            **background.record(),
            "prediction_relative_difference_max": float(difference.max(initial=0.0)),
        },
    )


def volume_test(
    path, files, size: float, centres: np.ndarray, *, cache: BodyTestCache | None = None
) -> VolumeTest:
    """A cube ``size`` on a side at each of ``centres`` tested against the readings of the
    chargeability fit whose ground holds the model cell the centre lies in; ``files`` are the
    model's record and fitted readings (:func:`rebuild`). With ``cache`` (a drill calculation's
    :class:`~mining_pipeline.core.interpretation.body_test_cache.BodyTestCache`) each fit's
    background is fitted once for its readings, whatever centres are tested against it."""

    started = time.perf_counter()
    model = rebuild(path, *files)
    centres = np.asarray(centres, dtype=float).reshape(-1, 3)
    holder = np.asarray(model.mesh.get_containing_cells(centres)).reshape(-1)
    fit = np.where(model.active[holder], model.fit[holder], 0)
    estimate = np.full(len(centres), np.nan)
    information = np.full(len(centres), np.nan)
    fits = []
    for number, scope, lines in model.fits:
        own = fit == number
        rows = _fit_rows(model, number, lines)
        record: dict[str, Any] = {"scope": scope, "lines": list(lines), "cubes": int(own.sum())}
        if own.any():
            found = _fit_test(model, rows, centres[own], size, cache)
            estimate[own], information[own] = found[0], found[1]
            record.update(found[2])
        fits.append(record)
    log.info(
        "%s: %d cubes tested in %.0f s", path, int((fit > 0).sum()), time.perf_counter() - started
    )
    return VolumeTest(
        fit=fit,
        estimate=estimate,
        information=information,
        record={
            "body_size_m": float(size),
            "response": "linear chargeability sensitivity of the fitted readings at the model's "
            "conductivity, on the model's meshes rebuilt from its run's files",
            **model.record(),
            "tested_grid_cells": int((fit > 0).sum()),
            "fits": fits,
        },
    )
