"""A joint 3-D model's potential is solved on finer cells at its electrodes than the model's own.

Uniform flat ground has an analytic response, so the bias the core cells alone leave at the
nearest separations, and its removal on the forward mesh, are measured directly. The model's
own mesh, its cells and its ground do not change with the finer cells.
"""

from __future__ import annotations

import math
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.ip import inversion_3d
from mining_pipeline.core.ip.contracts import Settings3D
from mining_pipeline.core.ip.forward_mesh import ForwardMesh, solved_on
from mining_pipeline.core.ip.geometry import drape_readings

RHO, GROUND, SPACING = 500.0, 1000.0, 50.0
EAST, NORTH = 600_000.0, 5_000_000.0
STATIONS = np.arange(0.0, 600.1, SPACING)
#: The licence standard's core cell for 50 m lines, with less padding and depth than its models
#: take, so the test stays small; the nearest separations do not reach the padding.
SETTINGS = Settings3D(core_cell_m=25.0, padding_m=600.0, min_depth_m=150.0)
FACTS = [{"line_id": line, "electrode_spacing_m": SPACING} for line in ("PD", "DD")]


def _line(line_id: str, northing: float, pole: bool) -> pd.DataFrame:
    """A pole-dipole (``pole``, B at infinity) or dipole-dipole line along x, n = 1 to 6."""

    rows = []
    for xa in STATIONS:
        xb = np.nan if pole else xa + SPACING
        start = xa if pole else xb
        for n in range(1, 7):
            xm, xn = start + n * SPACING, start + (n + 1) * SPACING
            if xn <= STATIONS[-1]:
                rows.append({"n": n, "x_a": xa, "x_b": xb, "x_m": xm, "x_n": xn})
    frame = pd.DataFrame(rows)
    frame.insert(0, "line_id", line_id)
    frame["remote_b"], frame["remote_n"] = pole, False
    for end in "abmn":
        # A remote electrode keeps a position no electrode stands at, as a mapped line's does.
        frame[f"e_{end}"] = EAST + frame[f"x_{end}"].fillna(1e6)
        frame[f"n_{end}"] = NORTH + northing
        frame[f"z_{end}_terrain"] = GROUND
    return frame


def _half_space(frame: pd.DataFrame) -> np.ndarray:
    """V/I over uniform flat ground of ``RHO``."""

    def inverse(first, second):
        return 1.0 / np.abs(
            frame[f"x_{first}"].to_numpy(float) - frame[f"x_{second}"].to_numpy(float)
        )

    terms = inverse("a", "m") - inverse("a", "n")
    dipole = ~frame["remote_b"].to_numpy(bool)
    terms[dipole] += (inverse("b", "n") - inverse("b", "m"))[dipole]
    return RHO / (2 * math.pi) * terms


def _lines() -> pd.DataFrame:
    frame = pd.concat([_line("PD", 0.0, True), _line("DD", 200.0, False)], ignore_index=True)
    frame["r_ohm"], frame["m_mv_v"], frame["use_ip"] = _half_space(frame), 10.0, True
    return frame


def _flat(e, n):
    return np.full(np.broadcast_shapes(np.shape(e), np.shape(n)), GROUND)


def _joint(frame, settings=SETTINGS):
    return inversion_3d._build_mesh(frame, inversion_3d._electrodes(frame), _flat, settings, FACTS)


def _modelled_over_half_space(levels: int) -> pd.DataFrame:
    """Each reading's modelled V/I over the half-space's, solved where a run solves it."""

    from simpeg import maps
    from simpeg.electromagnetics.static import resistivity as dc

    from mining_pipeline.core.ip.linear_solver import select_solver

    frame = _lines()
    joint = _joint(frame, replace(SETTINGS, electrode_refinement_levels=levels))
    mesh, active = solved_on(joint.mesh, joint.active, joint.forward)
    draped = drape_readings(
        frame, inversion_3d._locations, mesh, active, factors_of=inversion_3d._physical_factors
    )
    volts = dc.Simulation3DNodal(
        mesh,
        survey=draped.survey,
        sigmaMap=maps.IdentityMap(mesh),
        solver=select_solver("auto", dimension=3),
    ).dpred(np.where(active, 1.0 / RHO, 1e-8))
    readings = draped.readings
    return readings.assign(ratio=volts / readings["r_ohm"].to_numpy(float))


def test_uniform_ground_reads_its_own_resistivity_at_the_nearest_separations():
    """On the core cells alone the nearest separations of 50 m electrodes read 13 % (pole-dipole)
    and 18 % (dipole-dipole) high; solved on one finer level at the electrodes, every separation
    from n = 1 to 6 reads the half-space's within 5 %."""

    coarse = _modelled_over_half_space(0).groupby(["line_id", "n"]).ratio.median()
    assert coarse[("PD", 1)] > 1.10 and coarse[("DD", 1)] > 1.15
    fine = _modelled_over_half_space(1)
    assert fine["ratio"].to_numpy() == pytest.approx(1.0, abs=0.05)
    nearest = fine[fine["n"] == 1].groupby("line_id").ratio.median()
    assert nearest.to_numpy() == pytest.approx(1.0, abs=0.02)


def test_the_finer_cells_split_the_models_cells_at_the_electrodes_and_nowhere_else():
    frame = _lines()
    joint = _joint(frame)
    alone = _joint(frame, replace(SETTINGS, electrode_refinement_levels=0))
    cell, forward = joint.cell, joint.forward
    assert alone.forward is None and forward is not None and cell == 25.0
    # The model's own mesh and ground are those of a model solved on its core cells.
    assert np.array_equal(joint.mesh.cell_centers, alone.mesh.cell_centers)
    assert np.array_equal(joint.mesh.h_gridded, alone.mesh.h_gridded)
    assert np.array_equal(joint.active, alone.active)
    assert joint.mesh.h_gridded.min() == cell
    assert forward.mesh.h_gridded.min() == cell / 2

    def cells(mesh):
        return {tuple(row) for row in np.c_[mesh.cell_centers, mesh.h_gridded[:, 0]].tolist()}

    split = np.array(sorted(cells(joint.mesh) - cells(forward.mesh)))
    electrodes = inversion_3d._electrodes(frame)
    nearest = np.min(np.linalg.norm(split[:, None, :3] - electrodes[None, :, :], axis=2), axis=1)
    # Only core cells are split, each within one core cell of an electrode.
    assert (split[:, 3] == cell).all() and nearest.max() <= cell * math.sqrt(3) / 2 + cell
    assert len(split) * 8 == len(cells(forward.mesh) - cells(joint.mesh))
    # The ground the potential is solved in is the model's own, cell for cell.
    volumes = joint.mesh.cell_volumes[joint.active]
    assert forward.mesh.cell_volumes[forward.active].sum() == pytest.approx(volumes.sum())
    assert np.bincount(
        forward.parents, weights=forward.mesh.cell_volumes[forward.active]
    ) == pytest.approx(volumes)


def test_each_finer_cell_takes_the_value_of_the_model_cell_it_lies_in():
    joint = _joint(_lines())
    forward = joint.forward
    assert forward is not None
    model = np.arange(int(joint.active.sum()), dtype=float) + 1.0
    on_forward = forward.inject(-1.0) * model
    assert (on_forward[~forward.active] == -1.0).all()
    parent = joint.mesh.get_containing_cells(forward.mesh.cell_centers[forward.active])
    on_model = np.full(joint.mesh.n_cells, np.nan)
    on_model[joint.active] = model
    assert on_forward[forward.active] == pytest.approx(on_model[parent])


def test_a_fit_solves_on_the_forward_mesh_and_keeps_the_models_cells(monkeypatch):
    """The DC fit's simulation is the forward mesh's, its parameters the model's active cells,
    and its regularisation the model's mesh."""

    from mining_pipeline.core.ip import inversion

    frame = _lines()
    joint = _joint(frame)
    forward = joint.forward
    assert forward is not None
    draped = drape_readings(
        frame,
        inversion_3d._locations,
        *solved_on(joint.mesh, joint.active, forward),
        factors_of=inversion_3d._physical_factors,
    )
    captured = {}

    class Built(Exception):
        pass

    def capture(simulation, observed, mesh, active, reference, settings, **kwargs):
        captured.update(simulation=simulation, mesh=mesh, active=active, reference=reference)
        raise Built

    monkeypatch.setattr(inversion, "solve", capture)
    with pytest.raises(Built):
        inversion.solve_models(
            joint.mesh,
            joint.active,
            draped.survey,
            draped.ip_survey,
            draped.readings,
            draped.ip_readings,
            replace(SETTINGS, sensitivity_mode="dense"),
            RHO,
            forward=forward,
        )
    cells = int(joint.active.sum())
    assert captured["simulation"].mesh is forward.mesh
    assert captured["simulation"].sigmaMap.shape == (forward.mesh.n_cells, cells)
    assert captured["mesh"] is joint.mesh and captured["active"] is joint.active
    assert captured["reference"].shape == (cells,)


def test_a_forward_mesh_must_refine_the_models():
    from discretize import TreeMesh

    joint = _joint(_lines())
    # The same box in cells eight core cells wide everywhere: coarser than the model's at its
    # electrodes, so a cell there would hold ground of several model cells.
    coarse = TreeMesh(joint.mesh.h, origin=joint.mesh.origin, diagonal_balance=True)
    coarse.refine(joint.mesh.max_level - 3)
    with pytest.raises(ValueError, match="does not refine"):
        ForwardMesh.nested(joint.mesh, joint.active, coarse)


@pytest.mark.parametrize("levels", [-1, 1.0, True])
def test_the_finer_levels_are_a_whole_number(levels):
    with pytest.raises(ValueError, match="electrode_refinement_levels"):
        Settings3D(electrode_refinement_levels=levels)
