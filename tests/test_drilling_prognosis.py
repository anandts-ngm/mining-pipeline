"""Prognoses report physical responses only within supported hole intersections."""

from pathlib import Path

import numpy as np
import pandas as pd
import pyvista as pv

from mining_pipeline.core.drilling.evidence import Volume
from mining_pipeline.core.drilling.prognosis import describe_intersections
from mining_pipeline.core.drilling.surfaces import supported_surface


def volume():
    mesh = pv.ImageData(dimensions=(5, 2, 2), spacing=(10, 10, 10), origin=(0, 0, -10))
    mesh.cell_data["chargeability_mv_v"] = [10.0, 20.0, 9999.0, 40.0]
    mesh.cell_data["resistivity_ohm_m"] = [100.0, 200.0, 99999.0, np.nan]
    mesh.cell_data["chargeability_sparse_mv_v"] = [1.0, 2.0, 9999.0, 4.0]
    return Volume(
        "IP",
        "ip",
        mesh,
        "chargeability_mv_v",
        np.array([True, True, False, True]),
        15.0,
        True,
        Path("synthetic.vtu"),
    )


def test_prognosis_excludes_outside_cells_unsupported_values_and_nonfinite_responses():
    holes = pd.DataFrame(
        [
            {
                "drill_hole_id": "H1",
                "candidate_id": "C1",
                "target_intercept_from_m": 10.0,
                "target_intercept_to_m": 45.0,
            }
        ]
    )
    profile = pd.DataFrame(
        {
            "downhole_m": [5.0, 15.0, 25.0, 35.0, 45.0],
            "easting": [5.0, 15.0, 25.0, 35.0, 45.0],
            "northing": [5.0] * 5,
            "elevation_m": [-5.0] * 5,
        }
    )
    result = describe_intersections(holes, [volume()], {"C1": profile}).set_index("quantity")
    assert result.loc["chargeability_mv_v", ["minimum", "median", "maximum"]].tolist() == [
        20,
        30,
        40,
    ]
    assert result.loc["resistivity_ohm_m", ["minimum", "median", "maximum"]].tolist() == [
        200,
        200,
        200,
    ]
    assert result.loc["chargeability_sparse_mv_v", "median"] == 3
    assert (result.sample_step_m == 10).all()
    assert result.basis.str.contains("not an assay").all()
    rejected = volume()
    rejected.valid[:] = False
    assert describe_intersections(holes, [rejected], {"C1": profile}).empty


def test_constant_target_surface_falls_back_to_supported_cells_without_filling_gaps():
    model = volume()
    model.mesh[model.quantity] = np.full(model.mesh.n_cells, 20.0)
    surface = supported_surface(model)
    assert "Boundary of supported target cells" in str(surface.field_data["render_method"])
    assert np.isfinite(surface.points).all()
    np.testing.assert_allclose(surface.volume, 3000.0)
    assert not ((surface.points[:, 0] > 20) & (surface.points[:, 0] < 30)).any()
