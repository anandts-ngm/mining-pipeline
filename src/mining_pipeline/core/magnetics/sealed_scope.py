"""The forward operator of a sealed magnetic inversion scope, read back from what its run wrote.

A scope's run writes its scalar model on its own octree (``{scope}_Scalar_Susceptibility_Model_v01
.vtu``: every cell of the mesh in the mesh's order with its refinement level, and no value outside
the active ground), the readings it fitted at the receiver positions it used, after the receivers
inside the ground were raised (``{scope}_Scalar_Data_Residuals_v01.parquet``), and its record
(``{scope}_Inversion_Metadata_v01.json``: the inducing field, the tile settings and the model's
decision state). From these the mesh is rebuilt cell for cell and the tiles are planned as the
inversion planned them (``tiling.plan_tiles``), so a susceptibility model on the scope's active
cells is forward-modelled with the inversion's own operator: its mesh, tiles, binned readings and
receiver heights. The run's own scalar model, put through the rebuilt operator, gives back the
prediction the run recorded (:func:`operator_check`), which shows the operator is the
inversion's.

This module is not imported by the inversion itself, so the inversions' numerical identity
(``cache.solver_identity``, which hashes the inversion's own source) does not depend on it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.model_support import ModelSupport

__all__ = ["SealedScope", "operator_check", "read_scope", "scope_response", "tree_mesh"]

#: The readings' columns the operator needs, as the inversion wrote them.
READING_COLUMNS = (
    "easting_m",
    "northing_m",
    "gps_altitude_m",
    "terrain_m",
    "observed_nt",
    "uncertainty_nt",
    "predicted_nt",
)


@dataclass(frozen=True, eq=False)
class SealedScope:
    """One sealed scope's scalar operator and readings.

    ``susceptibility`` is the run's scalar model on the active cells; ``receivers`` the positions
    the fit used (n, 3), ``terrain`` the terrain under each, ``observed`` the readings with the
    scope's level removed, ``uncertainty`` their standard deviations and ``predicted`` the run's
    own prediction, all in nT. ``field`` is the inducing field (strength in nT, inclination and
    grid declination in degrees). ``tile_size_m`` is ``None`` for a scope fitted without tiles.
    """

    model_path: Path
    name: str
    mesh: Any
    active: np.ndarray
    susceptibility: np.ndarray
    receivers: np.ndarray
    terrain: np.ndarray
    observed: np.ndarray
    uncertainty: np.ndarray
    predicted: np.ndarray
    field: tuple[float, float, float]
    tile_size_m: float | None
    tile_buffer_m: float
    model_cell_m: float | None
    support: ModelSupport

    @property
    def cells(self) -> int:
        return int(self.active.sum())

    @property
    def centres(self) -> np.ndarray:
        return np.asarray(self.mesh.cell_centers)[self.active]

    @property
    def sizes(self) -> np.ndarray:
        return np.asarray(self.mesh.h_gridded)[self.active]

    def prepared(self) -> dict[str, Any]:
        """The readings in the shape the inversion's own operators take them."""

        amplitude, inclination, declination = self.field
        return {
            "locations": self.receivers,
            "topography": np.column_stack((self.receivers[:, :2], self.terrain)),
            "observed": self.observed,
            "uncertainty": self.uncertainty,
            "amplitude": amplitude,
            "inclination": inclination,
            "declination": declination,
        }


def tree_mesh(grid):
    """The octree a scope's model was written on, rebuilt cell for cell from its VTK grid.

    discretize writes a tree mesh's cells in the mesh's own order with each cell's refinement
    level (``octreeLevel``). The base mesh is the finest cell repeated over the grid's extent;
    inserting every cell at its level rebuilds the tree, and the rebuilt cells must stand where
    the written ones do, in the same order, or the grid was not written from a tree mesh.
    """

    import pyvista as pv
    from discretize import TreeMesh

    cells = grid.cells_dict.get(pv.CellType.VOXEL)
    if cells is None or len(cells) != grid.n_cells or "octreeLevel" not in grid.cell_data:
        raise ValueError("the model was not written from a tree mesh: it holds other cells")
    corners = np.asarray(grid.points, dtype=float)[np.asarray(cells)]
    low, high = corners.min(axis=1), corners.max(axis=1)
    finest = (high - low).min(axis=0)
    origin = low.min(axis=0)
    counts = np.rint((high.max(axis=0) - origin) / finest).astype(int)
    if any(int(count) & (int(count) - 1) for count in counts):
        raise ValueError(f"the model's base mesh is {counts.tolist()} cells, not powers of two")
    mesh = TreeMesh(
        [np.full(int(count), float(size)) for count, size in zip(counts, finest, strict=True)],
        origin=origin,
        diagonal_balance=True,
    )
    centres = (low + high) / 2.0
    mesh.insert_cells(centres, np.asarray(grid.cell_data["octreeLevel"], dtype=int), finalize=True)
    if mesh.n_cells != len(centres) or not np.allclose(
        mesh.cell_centers, centres, rtol=0.0, atol=1e-6 * float(finest.min())
    ):
        raise ValueError("the rebuilt tree mesh does not reproduce the model's cells")
    return mesh


def read_scope(model_path) -> SealedScope:
    """The scalar operator and readings of the scope whose scalar model is ``model_path``."""

    import pandas as pd
    import pyvista as pv

    from mining_pipeline.core.magnetics.body_response import block_files
    from mining_pipeline.core.magnetics.model_quality import magnetic_model_support

    model_path = Path(model_path)
    readings_path, metadata_path = block_files(model_path, "scalar")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    grid = pv.read(model_path)
    mesh = tree_mesh(grid)
    values = np.asarray(grid.cell_data["susceptibility_si"], dtype=float)
    active = np.isfinite(values)
    table = pd.read_parquet(readings_path, columns=list(READING_COLUMNS))
    if not np.isfinite(table.to_numpy(float)).all():
        raise ValueError(f"{readings_path.name} holds readings without a finite value")
    field = metadata["inducing_field"]
    settings = metadata.get("settings", {})
    if settings.get("inversion_bin_operator", "centre") != "centre":
        # The residual table holds the bins at their centres; a pooled fit's operator needs each
        # bin's readings, which this reader does not rebuild.
        raise ValueError(
            f"{model_path.name}: its bins were fitted with the "
            f"{settings['inversion_bin_operator']} operator, which is not rebuilt from a sealed "
            "scope"
        )
    tile = settings.get("inversion_tile_size_m")
    return SealedScope(
        model_path=model_path,
        name=model_path.parent.name,
        mesh=mesh,
        active=active,
        susceptibility=values[active],
        receivers=table[["easting_m", "northing_m", "gps_altitude_m"]].to_numpy(float),
        terrain=table["terrain_m"].to_numpy(float),
        observed=table["observed_nt"].to_numpy(float),
        uncertainty=table["uncertainty_nt"].to_numpy(float),
        predicted=table["predicted_nt"].to_numpy(float),
        field=(
            float(field["amplitude_nt"]),
            float(field["inclination_deg"]),
            float(field["declination_deg"]),
        ),
        tile_size_m=float(tile) if tile else None,
        # The inversion's own default where a record names no buffer (``solvers._forward_plan``).
        tile_buffer_m=float(settings.get("inversion_tile_buffer_m") or 100.0),
        model_cell_m=float(metadata["base_cell_m"]) if metadata.get("base_cell_m") else None,
        support=magnetic_model_support(metadata, "scalar"),
    )


def _times(kernel, columns):
    """``kernel @ columns`` for a dense kernel and dense or sparse columns."""

    from scipy import sparse

    if sparse.issparse(columns):
        return np.asarray((columns.T @ np.asarray(kernel).T).T, dtype=float)
    return np.asarray(np.asarray(kernel) @ columns, dtype=float)


def scope_response(scope: SealedScope, columns) -> tuple[np.ndarray, int]:
    """The total-field anomaly (nT) at the scope's readings of each column of ``columns``, a
    susceptibility (SI) on every active cell, and the number of tiles it took.

    ``columns`` is (active cells, k), dense or sparse. A tiled scope is forward-modelled one tile
    at a time with the inversion's own tile operator (``tiling.tiled_simulation``): each tile's
    kernel is computed, applied to the columns averaged onto the tile's cells, and released, so
    only one tile's kernel is held at once.
    """

    from scipy import sparse
    from simpeg import maps

    count = scope.cells
    matrix = columns if sparse.issparse(columns) else np.asarray(columns, dtype=float)
    if matrix.ndim == 1:
        matrix = matrix.reshape(-1, 1)
    if matrix.shape[0] != count:
        raise ValueError(f"{scope.name}: one row per active cell ({count}) is needed")
    prepared = scope.prepared()
    out = np.empty((len(scope.observed), matrix.shape[1]))
    if not scope.tile_size_m:
        from simpeg.potential_fields import magnetics

        receiver = magnetics.receivers.Point(prepared["locations"], components=["tmi"])
        source = magnetics.sources.UniformBackgroundField(
            receiver_list=[receiver],
            amplitude=prepared["amplitude"],
            inclination=prepared["inclination"],
            declination=prepared["declination"],
        )
        simulation = magnetics.simulation.Simulation3DIntegral(
            survey=magnetics.survey.Survey(source),
            mesh=scope.mesh,
            chiMap=maps.IdentityMap(nP=count),
            active_cells=scope.active,
            engine="choclo",
            store_sensitivities="ram",
        )
        out[:] = _times(simulation.G, matrix)
        return out, 0
    from mining_pipeline.core.magnetics.inversion_mesh import levels_of
    from mining_pipeline.core.magnetics.tiling import plan_tiles, tiled_simulation

    tiles = plan_tiles(
        scope.mesh,
        scope.active,
        prepared["locations"],
        prepared["topography"],
        size_m=float(scope.tile_size_m),
        buffer_m=float(scope.tile_buffer_m),
        surface_levels=levels_of(scope.mesh, scope.model_cell_m),
    )
    for tile in tiles:
        simulation, _, order = tiled_simulation(
            [tile],
            prepared,
            kind="scalar",
            parameters={"store_sensitivities": "ram"},
            global_map=maps.IdentityMap(nP=count),
        )
        # The tile's own volume averaging of the global cells (``tiling.Tile``).
        averaging = sparse.csr_matrix(
            (tile.weight, (tile.cell, np.arange(count))), shape=(tile.local_cells, count)
        )
        out[order] = _times(simulation.simulations[0].G, averaging @ matrix)
        del simulation
    return out, len(tiles)


def operator_check(scope: SealedScope, response: np.ndarray) -> dict[str, float]:
    """How closely ``response``, the rebuilt operator's prediction of the run's own scalar model,
    gives back the prediction the run recorded."""

    difference = np.asarray(response, dtype=float) - scope.predicted
    return {
        "rms_difference_nt": float(np.sqrt(np.mean(difference**2))),
        "maximum_difference_nt": float(np.abs(difference).max()),
        "median_uncertainty_nt": float(np.median(scope.uncertainty)),
    }
