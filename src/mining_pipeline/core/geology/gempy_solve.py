"""One GemPy solve of the geological model's bedrock stack, with its faults when it has any.

The stack is one ERODE group per unit with a surface, youngest first, the oldest unit left to
GemPy as the basement. A modelled fault is a FAULT group of its own placed before the units, so
it offsets every unit and no other fault (``FaultsRelationSpecialCase.OFFSET_FORMATIONS``). GemPy
enters each fault's block (zero on one side of the fault surface, one on the other) as a drift
term in the cokriging of every unit it offsets, and the size of the jump is solved from the
units' own contact points on both sides (de la Varga, Schaaf and Wellmann 2019, Geoscientific
Model Development 12, 1-32, section 2.2; GemPy 2026.0.3 and gempy-engine 2026.0.3.post1). No
offset is prescribed: none is measured.

A mapped fault ends, so its block is multiplied by a taper that is one at the centre of its
trace and falls to zero on an ellipse in the fault plane (gempy-engine's finite faults,
``FaultsData.finite_fault_data``, with its cubic Hermite taper): beyond the ellipse the fault no
longer offsets anything, even though its implicit surface runs on.

The jump is solved from a unit's contacts on both sides of the fault, so a fault offsets only
the units with contact points on both sides of it inside its ellipse (``offset_units``). Where a
unit's points all lie on one side, the fault's drift is the same at every one of them and the
cokriging system is singular; where a fault splits a unit's points as an earlier fault already
does, the two drifts are one and the system is singular again, so the later fault does not
offset that unit.
"""

from __future__ import annotations

import tempfile
from collections.abc import Sequence
from contextlib import contextmanager
from dataclasses import dataclass

import numpy as np

__all__ = ["FaultSurface", "compute", "hex_colour"]

#: Colour GemPy gives a fault group's elements; the fault surfaces are drawn in their own colour.
FAULT_COLOUR = "#527682"


def hex_colour(colour) -> str:
    return "#" + "".join(f"{int(round(v * 255)):02x}" for v in colour)


@dataclass(frozen=True)
class FaultSurface:
    """One fault as GemPy takes it, in world coordinates.

    ``points`` lie on the fault (its trace at the ground); ``orientation_points`` carry the
    fault plane's unit ``normals`` (any consistent side). The offset tapers to zero on the
    ellipse centred at ``centre`` in the plane of normal ``normal``, with radii
    ``strike_radius_m`` along strike and ``dip_radius_m`` down dip.
    """

    key: str
    points: np.ndarray
    orientation_points: np.ndarray
    normals: np.ndarray
    centre: np.ndarray
    normal: np.ndarray
    strike_radius_m: float
    dip_radius_m: float


@contextmanager
def _private_weight_cache():
    """Give one GemPy solve a weight-cache folder of its own, removed afterwards.

    GemPy writes every solve's weights to ``<temp>/gempy_cache/<project>.<group>.pkl`` whatever
    its cache mode, and prunes that folder on each solve. The folder is shared by every process
    of the user, so two processes solving at once (a test worker beside a pipeline run) collide
    on Windows file locks. Each model here is solved once, so nothing is lost by not sharing.
    """

    from gempy_engine.modules.weights_cache.weights_cache_interface import WeightCache

    shared = WeightCache.initialize_cache_dir
    with tempfile.TemporaryDirectory(prefix="gempy_cache_") as folder:
        WeightCache.initialize_cache_dir = staticmethod(  # ty: ignore[invalid-assignment]
            lambda disk_cache_dir=None: shared(disk_cache_dir or folder)
        )
        try:
            yield
        finally:
            WeightCache.initialize_cache_dir = shared


def _finite_taper(fault: FaultSurface, model):
    """The fault's ``FiniteFaultData``: its taper evaluated in world coordinates.

    GemPy hands the taper its own rescaled coordinates, so they are turned back into world
    coordinates by the model's input transform before the ellipse is measured.
    """

    from gempy_engine.config import AvailableBackends
    from gempy_engine.core.backend_tensor import BackendTensor
    from gempy_engine.core.data.kernel_classes.faults import FiniteFaultData
    from gempy_engine.core.data.transforms import Transform
    from gempy_engine.modules.faults.finite_faults import FiniteFault, TaperType

    ellipse = FiniteFault(
        center=np.asarray(fault.centre, dtype=float),
        strike_radius=float(fault.strike_radius_m),
        dip_radius=float(fault.dip_radius_m),
        taper=TaperType.CUBIC,
    )
    normal = np.asarray(fault.normal, dtype=float)

    def taper(points):
        xyz = np.asarray(
            points.detach().cpu().numpy() if hasattr(points, "detach") else points, dtype=float
        )
        values = ellipse.calculate_slip(model.input_transform.apply_inverse(xyz), normal)
        if BackendTensor.engine_backend is AvailableBackends.PYTORCH:
            import torch

            return torch.as_tensor(values, dtype=torch.float64)
        return values

    return FiniteFaultData(
        implicit_function=taper,
        implicit_function_transform=Transform.init_neutral(),
        pivot=np.zeros(3),
    )


def offset_units(faults: Sequence[FaultSurface], units, contacts) -> list[list[int]]:
    """For each fault, the positions in ``units`` (those with a surface) of the units it
    offsets: the units with contact points on both sides of it where its taper is above zero,
    whose points it splits otherwise than the faults before it (longest first) do."""

    from gempy_engine.modules.faults.finite_faults import FiniteFault

    blocks: list[dict[int, np.ndarray]] = []
    for fault in faults:
        ellipse = FiniteFault(
            center=np.asarray(fault.centre, dtype=float),
            strike_radius=float(fault.strike_radius_m),
            dip_radius=float(fault.dip_radius_m),
        )
        trace = np.asarray(fault.orientation_points, dtype=float)
        normals = np.asarray(fault.normals, dtype=float)
        mine: dict[int, np.ndarray] = {}
        for position, unit in enumerate(units[:-1]):
            points = contacts.loc[
                contacts["unit"] == unit.code, ["easting", "northing", "elevation_m"]
            ].to_numpy(float)
            if not len(points):
                continue
            nearest = np.argmin(
                np.hypot(
                    points[:, None, 0] - trace[None, :, 0], points[:, None, 1] - trace[None, :, 1]
                ),
                axis=1,
            )
            side = np.einsum("ij,ij->i", points - trace[nearest], normals[nearest]) > 0
            weight = ellipse.calculate_slip(points, np.asarray(fault.normal, dtype=float))
            live = weight > 1e-3
            if (live & side).any() and (live & ~side).any():
                mine[position] = np.where(side, weight, 0.0)
        blocks.append(mine)
    offsets: list[list[int]] = [[] for _ in faults]
    for position in range(len(units) - 1):
        columns: list[np.ndarray] = []
        for number, mine in enumerate(blocks):
            if position not in mine:
                continue
            trial = np.column_stack([np.ones(len(mine[position])), *columns, mine[position]])
            if np.linalg.matrix_rank(trial, tol=1e-6) == trial.shape[1]:
                columns.append(mine[position])
                offsets[number].append(position)
    return offsets


def compute(
    units,
    contacts,
    orientations,
    extent,
    resolution,
    topography_xyz,
    backend="numpy",
    faults: Sequence[FaultSurface] = (),
):
    """Run GemPy on the bedrock units: one ERODE group per unit, youngest first, oldest as
    basement, after a FAULT group per fault.

    Returns the per-series scalar fields of the units on the regular grid with the value each
    surface takes, GemPy's own lithology ids renumbered as if no fault were there (so series
    ``s`` is lithology ``s + 1``), the cell indices, and the element ids. With ``faults`` the
    record also holds each fault's scalar field and the value on its surface (``fault_fields``,
    ``fault_values``).
    """

    import gempy as gp

    nx, ny, nz = resolution
    elements = []
    for unit in units[:-1]:
        points = contacts[contacts["unit"] == unit.code]
        poles = orientations[orientations["unit"] == unit.code]
        sp = gp.data.SurfacePointsTable.from_arrays(
            x=points["easting"].to_numpy(float),
            y=points["northing"].to_numpy(float),
            z=points["elevation_m"].to_numpy(float),
            names=[unit.key] * len(points),
            nugget=points["nugget"].to_numpy(float),
        )
        ori = gp.data.OrientationsTable.from_arrays(
            x=poles["easting"].to_numpy(float),
            y=poles["northing"].to_numpy(float),
            z=poles["elevation_m"].to_numpy(float),
            G_x=poles["pole_x"].to_numpy(float),
            G_y=poles["pole_y"].to_numpy(float),
            G_z=poles["pole_z"].to_numpy(float),
            names=[unit.key] * len(poles),
        )
        elements.append(
            gp.data.StructuralElement(
                name=unit.key, color=hex_colour(unit.colour), surface_points=sp, orientations=ori
            )
        )
    fault_groups = []
    for fault in faults:
        points = np.asarray(fault.points, dtype=float).reshape(-1, 3)
        at = np.asarray(fault.orientation_points, dtype=float).reshape(-1, 3)
        normals = np.asarray(fault.normals, dtype=float).reshape(-1, 3)
        element = gp.data.StructuralElement(
            name=fault.key,
            color=FAULT_COLOUR,
            surface_points=gp.data.SurfacePointsTable.from_arrays(
                x=points[:, 0], y=points[:, 1], z=points[:, 2], names=[fault.key] * len(points)
            ),
            orientations=gp.data.OrientationsTable.from_arrays(
                x=at[:, 0],
                y=at[:, 1],
                z=at[:, 2],
                G_x=normals[:, 0],
                G_y=normals[:, 1],
                G_z=normals[:, 2],
                names=[fault.key] * len(at),
            ),
        )
        fault_groups.append(
            gp.data.StructuralGroup(
                name=f"{fault.key}_fault",
                elements=[element],
                structural_relation=gp.data.StackRelationType.FAULT,
                fault_relations=gp.data.FaultsRelationSpecialCase.OFFSET_FORMATIONS,
            )
        )
    # One group per unit with a surface, youngest first; GemPy appends the basement (the oldest
    # unit) itself, so it gets no element of its own.
    unit_groups = [
        gp.data.StructuralGroup(
            name=f"{element.name}_group",
            elements=[element],
            structural_relation=gp.data.StackRelationType.ERODE,
        )
        for element in elements
    ]
    offsets = offset_units(faults, units, contacts)
    for group, offset in zip(fault_groups, offsets, strict=True):
        group.fault_relations = (
            [unit_groups[position] for position in offset]
            if offset
            else gp.data.FaultsRelationSpecialCase.OFFSET_NONE
        )
    groups = fault_groups + unit_groups
    frame = gp.data.StructuralFrame(structural_groups=groups, color_gen=gp.data.ColorsGenerator())
    if hasattr(frame, "basement_color"):
        frame.basement_color = hex_colour(units[-1].colour)
    model = gp.create_geomodel(
        project_name="block",
        extent=list(extent),
        resolution=[nx, ny, nz],
        refinement=1,
        structural_frame=frame,
    )
    # Surfaces are contoured from the unit grid this module assigns, so GemPy's own
    # dual-contouring meshes would be computed and discarded; skipping them leaves every cell's
    # unit unchanged and saves about a fifth of each solve.
    model.interpolation_options.evaluation_options.mesh_extraction = False
    gp.set_topography_from_arrays(model.grid, xyz_vertices=np.asarray(topography_xyz, dtype=float))
    model.update_transform()
    for group, fault in zip(fault_groups, faults, strict=True):
        from gempy_engine.core.data.kernel_classes.faults import FaultsData

        data = FaultsData.from_user_input(thickness=None)
        data.finite_fault_data = _finite_taper(fault, model)
        group.faults_input_data = data
    config = None
    if backend == "pytorch":
        config = gp.data.GemPyEngineConfig(
            backend=gp.data.AvailableBackends.PYTORCH, dtype="float64"
        )
    elif backend != "numpy":
        raise ValueError(f"unknown GemPy backend {backend!r}: use numpy or pytorch")
    with _private_weight_cache():
        solution = gp.compute_model(model, engine_config=config)
    values = model.grid.regular_grid.values  # (n, 3) cell centres
    n_cells = len(values)
    lith = np.asarray(solution.raw_arrays.lith_block, dtype=float)[:n_cells]
    scalar = np.asarray(solution.raw_arrays.scalar_field_matrix, dtype=float)[:, :n_cells]
    at_surface = np.asarray(solution.raw_arrays.scalar_field_at_surface_points, dtype=float)
    # Each fault takes the first lithology id, so the units' ids are shifted by their count.
    count = len(faults)
    surface_values = []
    for series in range(count + len(elements)):
        row = (
            np.atleast_1d(at_surface[series]) if at_surface.ndim > 1 else np.atleast_1d(at_surface)
        )
        nonzero = np.flatnonzero(row != 0)
        surface_values.append(
            float(row[nonzero[0]] if len(nonzero) == 1 else row[min(series, len(row) - 1)])
        )
    cell = (extent[1] - extent[0]) / nx
    element_ids = {
        element.name: int(element.id) for element in model.structural_frame.structural_elements
    }
    record = {
        "scalar_fields": scalar[count:],
        "surface_values": np.asarray(surface_values[count:]),
        "lith_ids": np.rint(lith).astype(int) - count,
        "ix": np.clip(((values[:, 0] - extent[0]) // cell).astype(int), 0, nx - 1),
        "iy": np.clip(((values[:, 1] - extent[2]) // cell).astype(int), 0, ny - 1),
        "iz": np.clip(((values[:, 2] - extent[4]) // cell).astype(int), 0, nz - 1),
        "agreement": {"lith_ids_seen": [int(v) for v in np.unique(np.rint(lith) - count)]},
    }
    if count:
        record["fault_fields"] = scalar[:count]
        record["fault_values"] = np.asarray(surface_values[:count])
        record["fault_offsets"] = {
            fault.key: [units[position].key for position in offset]
            for fault, offset in zip(faults, offsets, strict=True)
        }
    return record, element_ids
