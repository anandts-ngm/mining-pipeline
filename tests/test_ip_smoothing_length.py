"""The smoothing length of a DC/IP fit is counted in cells, not metres.

The length is the square root of the smoothness weight over the smallness weight. Fixed in
metres (10 m, before) it was 0.8 of a 12.5 m section cell and 0.4 of a 25 m model cell, so the
smoothness term weighed a cell-to-cell contrast differently on each mesh. Counted in cells the
two terms keep one balance on every mesh.
"""

from __future__ import annotations

import math
from dataclasses import replace

import numpy as np
import pytest

from mining_pipeline.core.ip.contracts import InversionSettings, Settings3D
from mining_pipeline.core.ip.solvers import smoothness_weights


def _mesh(cell: float, dimension: int):
    from discretize import TreeMesh

    mesh = TreeMesh([[(cell, 16)]] * dimension, diagonal_balance=True)
    mesh.refine_points(np.full((1, dimension), 8 * cell), level=-1, finalize=True)
    return mesh


@pytest.mark.parametrize("cell", [6.25, 12.5, 25.0, 50.0])
def test_the_smoothing_length_is_one_cell_on_every_mesh(cell):
    settings = InversionSettings()
    weights = smoothness_weights(_mesh(cell, 2), settings)
    assert set(weights) == {"alpha_x", "alpha_y"}
    for weight in weights.values():
        assert math.sqrt(weight / settings.regularization_alpha_s) == pytest.approx(cell)
    volume = smoothness_weights(_mesh(cell, 3), Settings3D())
    assert set(volume) == {"alpha_x", "alpha_y", "alpha_z"}
    assert math.sqrt(volume["alpha_z"] / Settings3D().regularization_alpha_s) == pytest.approx(cell)


def test_the_length_is_stated_in_cells_whatever_the_smallness_weight():
    mesh = _mesh(12.5, 2)
    two = InversionSettings(regularization_length_cells=2.0, regularization_lengths=(1.0, 0.5))
    weights = smoothness_weights(mesh, two)
    assert math.sqrt(weights["alpha_x"] / two.regularization_alpha_s) == pytest.approx(25.0)
    # An axis's own factor is what the sensitivity ensemble halves and doubles.
    assert math.sqrt(weights["alpha_y"] / two.regularization_alpha_s) == pytest.approx(12.5)
    heavier = smoothness_weights(mesh, replace(two, regularization_alpha_s=1.0))
    assert heavier["alpha_x"] / 1.0 == pytest.approx(
        weights["alpha_x"] / two.regularization_alpha_s
    )
    with pytest.raises(ValueError, match="regularization_length_cells"):
        InversionSettings(regularization_length_cells=0.0)


def _block(result) -> dict[str, float]:
    """Where a section put the conductive block: its lowest resistivity, and the centre of the
    cells under the geometric mean of that and the section's median, weighted by their area."""

    cells = result.cells
    rho = cells["resistivity_ohm_m"].to_numpy(float)
    area = cells["cell_m"].to_numpy(float) ** 2
    low = rho <= math.sqrt(float(rho.min()) * float(np.median(rho)))
    return {
        "lowest": float(rho.min()),
        "along": float(np.average(cells["along_m"].to_numpy(float)[low], weights=area[low])),
        "depth": float(np.average(cells["depth_m"].to_numpy(float)[low], weights=area[low])),
    }


def _log_resistivity_on(result, along: np.ndarray, depth: np.ndarray) -> np.ndarray:
    """A section's log resistivity at the cells holding the points of a common grid."""

    from scipy.spatial import KDTree

    cells = result.cells
    points = np.c_[cells["along_m"], cells["depth_m"]]
    grid = np.c_[np.repeat(along, len(depth)), np.tile(depth, len(along))]
    _distance, nearest = KDTree(points).query(grid)
    return np.log10(cells["resistivity_ohm_m"].to_numpy(float)[nearest])


def test_one_block_is_recovered_alike_on_two_cell_sizes(tmp_path):
    from mining_pipeline.core.ip.inversion_2d import invert_line
    from mining_pipeline.core.ip.readers import read_elrec_bin
    from tests.test_ip_inversion import _synthetic_line

    # Forward-modelled over a 40 ohm m block in 200 ohm m ground, 150 to 250 m along the line
    # and 20 to 60 m deep, with 25 m electrodes.
    _synthetic_line(tmp_path)
    _metadata, readings = read_elrec_bin(next(tmp_path.rglob("*.bin")))
    along = np.arange(-800.0, 1200.1, 25.0)
    topography = np.c_[along, 800.0 + 3.0 * np.sin(along / 120.0)]
    sections = {}
    for fraction in (0.25, 0.5):
        settings = InversionSettings(
            cell_fraction=fraction,
            min_depth_m=120.0,
            padding_m=600.0,
            doi=False,
            dc_relative_error=0.02,
        )
        sections[fraction] = invert_line(
            readings.copy(), topography, line_id="S", settings=settings, station_spacing_m=25.0
        )
        mesh = sections[fraction].metadata["mesh"]
        assert mesh["core_cell_m"] == pytest.approx(25.0 * fraction)
        assert sections[fraction].metadata["dc"]["status"] == "FIT_TARGET_REACHED"
    fine, coarse = _block(sections[0.25]), _block(sections[0.5])
    # The block sits in the same place to within one coarse cell and is as conductive to
    # within a fifth, on 6.25 m cells and on 12.5 m cells.
    assert 150.0 < fine["along"] < 250.0 and 20.0 < fine["depth"] < 60.0
    assert abs(fine["along"] - coarse["along"]) < 12.5
    assert abs(fine["depth"] - coarse["depth"]) < 12.5
    assert coarse["lowest"] == pytest.approx(fine["lowest"], rel=0.2)
    assert fine["lowest"] < 80.0
    grid = (np.arange(106.25, 300.0, 12.5), np.arange(6.25, 100.0, 12.5))
    first = _log_resistivity_on(sections[0.25], *grid)
    second = _log_resistivity_on(sections[0.5], *grid)
    assert np.corrcoef(first, second)[0, 1] > 0.85
