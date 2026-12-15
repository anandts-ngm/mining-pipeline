"""Independent physical and data-support cases at interpretation boundaries."""

from __future__ import annotations

import json
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.geology.geological_model import grow_by_one_cell
from mining_pipeline.core.interpretation import section_geometry as sg
from mining_pipeline.core.interpretation import target_geometry
from mining_pipeline.core.remote_sensing import sentinel


@pytest.mark.parametrize("axis", [0, 1, 2])
def test_section_overlap_uses_bounded_cell_edges(axis):
    body = target_geometry.VolumeTarget("B1", "synthetic", "susceptibility", "SI")
    zone = sg.SectionTarget(
        "S1", "synthetic", "L1", "chargeability", "mV/V", ground_elevation_m=5.0
    )
    mask = np.zeros((2, 2, 2), dtype=bool)
    mask[0, 0, 0] = True
    points = np.full((9, 3), 0.25)
    points[:, axis] = [-1.0, 0.0, 0.75, 1.0, 2.0, 1000.0, np.nan, np.inf, -np.inf]
    cells = pd.DataFrame(points, columns=["easting", "northing", "elevation_m"])
    cells["along_m"] = np.arange(9, dtype=float)

    overlaps = sg.overlaps_with_sections(
        [body],
        [zone],
        masks={"B1": mask},
        origin=(0.0, 0.0, 0.0),
        cell=1.0,
        shape=mask.shape,
        section_cells={"S1": cells},
    )

    assert len(overlaps) == 1
    assert overlaps[0].shared_cells == 2
    assert overlaps[0].along_from_m == 1.0
    assert overlaps[0].along_to_m == 2.0
    assert overlaps[0].section_fraction_inside_body == pytest.approx(2 / 9)


def test_long_delivered_layer_collisions_terminate_and_are_deterministic():
    # A separate process bounds the regression if name generation stops making progress.
    script = """
import json
from pathlib import Path
from mining_pipeline.core.interpretation.delivered_vectors import DeliveredLayer, _uniquely_named
results = []
for _ in range(2):
    taken, names = set(), []
    for index in range(4):
        layer = DeliveredLayer('x' * 60, 'source.gpkg', 'x' * 60, None)
        name = _uniquely_named(layer, Path('source.gpkg'), taken).name
        taken.add(name)
        names.append(name)
    results.append(names)
print(json.dumps(results))
"""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    first, second = json.loads(completed.stdout)
    assert first == second
    assert len(set(first)) == 4
    assert all(len(name) <= 60 for name in first)


@pytest.mark.parametrize("axis", [0, 1, 2])
@pytest.mark.parametrize("edge", [0, 3])
def test_contact_dilation_does_not_connect_opposite_grid_faces(axis, edge):
    mask = np.zeros((4, 4, 4), dtype=bool)
    location = [1, 1, 1]
    location[axis] = edge
    mask[tuple(location)] = True
    expected = np.zeros_like(mask)
    expected[tuple(location)] = True
    for direction in range(3):
        for step in (-1, 1):
            neighbour = location.copy()
            neighbour[direction] += step
            if 0 <= neighbour[direction] < 4:
                expected[tuple(neighbour)] = True

    np.testing.assert_array_equal(grow_by_one_cell(mask), expected)


def _sentinel_arrays(scl):
    arrays = {
        name: np.full((100, 100), value, dtype="float32")
        for name, value in {
            "B02": 0.1,
            "B03": 0.1,
            "B04": 0.2,
            "B08": 0.21,
            "B11": 0.2,
            "B12": 0.1,
        }.items()
    }
    arrays["SCL"] = np.full((100, 100), scl, dtype="uint8")
    arrays["B11"][40:60, 40:60] = 0.8
    arrays["B04"][40:60, 40:60] = 0.8
    return arrays


@pytest.mark.parametrize("scl", [3, 6, 8, 9, 10, 11])
def test_sentinel_geological_indices_exclude_unusable_pixels(scl):
    products, _ = sentinel._build_products(_sentinel_arrays(scl), np.ones((100, 100), bool))
    assert not products["UsablePixelMask"][0].any()
    for name in (
        "LithologyIndex_B11B12_B08B11_B04B03",
        "IronOxideIndex_B04B02",
        "FerricIndex_B11B08",
        "ClaySWIRIndex_B11B12",
        "FerrousIndex_B12B08",
    ):
        assert not np.isfinite(products[name][0]).any(), name
    assert np.isfinite(products["NaturalRGB"][0]).all()
