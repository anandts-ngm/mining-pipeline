from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling.contracts import Settings
from mining_pipeline.core.drilling.evidence import read_volume
from mining_pipeline.core.drilling.surfaces import intersection_sensitivity


def _read_regions(tmp_path, edges, *, sensitivity=False, percentile=75):
    import pyvista as pv

    mesh = pv.RectilinearGrid(np.asarray(edges, float), [0.0, 1.0], [-2.0, -1.0])
    mesh = mesh.cast_to_unstructured_grid()
    x = mesh.cell_centers().points[:, 0]
    mesh.cell_data["susceptibility_si"] = np.where(x < 9, 1.0, 9.0)
    if sensitivity:
        mesh.cell_data["sensitivity"] = np.where(x < 9, 1.0, 3.0)
    path = tmp_path / "regions.vtu"
    mesh.save(path)
    return read_volume(
        {
            "name": "regions",
            "family": "magnetic",
            "quantity": "susceptibility_si",
            "path": path,
        },
        terrain=lambda x, y: np.zeros_like(x),
        settings=replace(Settings(), target_percentile=percentile),
    )


@pytest.mark.parametrize("percentile, expected", [(75, 1), (85, 1), (90, 1), (95, 9)])
def test_target_percentile_measures_physical_volume_not_cell_count(tmp_path, percentile, expected):
    coarse = _read_regions(tmp_path, [0, 9, 10], percentile=percentile)
    refined_background = _read_regions(
        tmp_path, [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10], percentile=percentile
    )
    refined_target = _read_regions(tmp_path, [0, 9, 9.2, 9.4, 9.6, 9.8, 10], percentile=percentile)
    # The analytical volume distribution is 90% at 1 SI and 10% at 9 SI.
    assert coarse.threshold == expected
    assert refined_background.threshold == expected
    assert refined_target.threshold == expected


def test_sensitivity_quartile_does_not_remove_a_large_cell_when_its_neighbour_is_refined(tmp_path):
    coarse = _read_regions(tmp_path, [0, 9, 10], sensitivity=True)
    refined = _read_regions(tmp_path, [0, 9, 9.2, 9.4, 9.6, 9.8, 10], sensitivity=True)
    assert coarse.valid.all()
    assert refined.valid.all()
    assert coarse.threshold == refined.threshold == 1


def test_intersection_scenarios_use_the_same_volume_distribution(tmp_path):
    coarse = _read_regions(tmp_path, [0, 9, 10])
    refined = _read_regions(tmp_path, [0, 9, 9.2, 9.4, 9.6, 9.8, 10])
    holes = pd.DataFrame(
        [
            {
                "drill_hole_id": "test",
                "source_model": "regions",
                "easting": 1.0,
                "northing": 0.5,
                "rl_m": 0.0,
                "azimuth_deg": 0.0,
                "dip_deg": -90.0,
                "planned_depth_m": 3.0,
            }
        ]
    )
    outputs = [
        intersection_sensitivity(
            holes, [volume], terrain=None, step_m=0.25, elevation_offsets_m=[0]
        )
        for volume in (coarse, refined)
    ]
    assert [row["threshold"] for row in outputs[0]] == [1, 1, 9]
    assert [row["intersection_m"] for row in outputs[0]] == [1, 1, 0]
    assert outputs[0] == outputs[1]
