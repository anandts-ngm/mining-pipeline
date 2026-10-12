"""Prognoses report physical responses only within supported hole intersections."""

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import pyvista as pv

from mining_pipeline.core.drilling.evidence import Volume
from mining_pipeline.core.drilling.prognosis import describe_intersections
from mining_pipeline.core.drilling.surfaces import supported_surface


def test_each_model_keeps_separate_threshold_spans_over_the_complete_trajectory():
    mesh = pv.ImageData(dimensions=(9, 2, 2), spacing=(10, 10, 10), origin=(0, 0, -10))
    mesh.cell_data["chargeability_mv_v"] = [20.0, 0.0, 9999.0, 30.0, 0.0, 9999.0, 40.0, 0.0]
    model = Volume(
        "IP",
        "ip",
        mesh,
        "chargeability_mv_v",
        np.array([True, True, False, True, True, False, True, True]),
        15.0,
        True,
        Path("independent_cell_fixture.vtu"),
        unit="mV/V",
    )
    other = model.mesh.copy()
    other.cell_data["chargeability_mv_v"] = [0.0] * 5 + [50.0, 0.0, 0.0]
    secondary = Volume(
        "SECOND",
        "ip",
        other,
        "chargeability_mv_v",
        np.ones(8, bool),
        15.0,
        True,
        Path("secondary.vtu"),
        unit="mV/V",
    )
    depths = np.arange(5.0, 80.0, 10.0)
    profile = pd.DataFrame(
        {
            "downhole_m": depths,
            "easting": depths,
            "northing": 5.0,
            "elevation_m": -5.0,
        }
    )
    holes = pd.DataFrame(
        [
            {
                "drill_hole_id": "H1",
                "candidate_id": "C1",
                "planned_depth_m": 80.0,
                "target_intercept_from_m": 0.0,
                "target_intercept_to_m": 10.0,
            }
        ]
    )
    result = describe_intersections(holes, [model, secondary], {"C1": profile})
    ip = result[result.source_model == "IP"]
    assert ip[["from_m", "to_m"]].values.tolist() == [[0, 10], [30, 40], [60, 70]]
    assert ip["median"].tolist() == [20, 30, 40]
    assert result[result.source_model == "SECOND"][["from_m", "to_m"]].values.tolist() == [[50, 60]]
    assert ip.entry_easting_m.tolist() == [0, 30, 60]
    assert ip.exit_easting_m.tolist() == [10, 40, 70]
    assert (ip.downhole_length_m == 10).all()
    assert (ip.unit == "mV/V").all()
    assert ip.interval_basis.str.contains("not true thickness").all()


def test_oblique_intercepts_match_independent_box_slab_geometry_and_clip_to_planned_toe():
    collar = np.array([500000.0, 5400000.0, 1000.0])
    vector = np.array([0.5, 0.0, -np.sqrt(3) / 2])
    mesh = pv.ImageData(
        dimensions=(2, 2, 2),
        spacing=(100, 40, 200),
        origin=collar + [100, -20, -200],
    )
    mesh.cell_data["chargeability_mv_v"] = [20]
    model = Volume(
        "IP",
        "ip",
        mesh,
        "chargeability_mv_v",
        np.ones(1, bool),
        15,
        True,
        Path("analytic_box.vtu"),
        unit="mV/V",
    )
    depth = np.arange(2.5, 400, 5)
    points = collar + depth[:, None] * vector
    profile = pd.DataFrame(points, columns=["easting", "northing", "elevation_m"])
    profile["downhole_m"] = depth
    holes = pd.DataFrame([{"drill_hole_id": "H1", "candidate_id": "C1", "planned_depth_m": 400}])
    result = describe_intersections(holes, [model], {"C1": profile}).iloc[0]
    # Independent slab bounds: x requires MD >= 100/0.5, z requires MD <= 200/(sqrt(3)/2).
    assert result.from_m == pytest.approx(200, abs=2.5)
    assert result.to_m == pytest.approx(200 / (np.sqrt(3) / 2), abs=2.5)
    np.testing.assert_allclose(
        result[["entry_easting_m", "entry_northing_m", "entry_elevation_m"]].to_numpy(float),
        collar + result.from_m * vector,
    )
    holes["planned_depth_m"] = 212
    clipped = describe_intersections(holes, [model], {"C1": profile}).iloc[0]
    assert clipped.to_m == 210
    assert clipped.to_m <= holes.planned_depth_m.iloc[0]


def test_prognosis_does_not_bridge_missing_trajectory_samples():
    profile = pd.DataFrame(
        {
            "downhole_m": [5, 15, 35],
            "easting": [5, 15, 35],
            "northing": 5,
            "elevation_m": -5,
        }
    )
    holes = pd.DataFrame([{"drill_hole_id": "H1", "candidate_id": "C1", "planned_depth_m": 40}])
    with pytest.raises(ValueError, match="regularly spaced"):
        describe_intersections(holes, [volume()], {"C1": profile})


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
    result = describe_intersections(holes, [volume()], {"C1": profile}).set_index(
        ["quantity", "interval_id"]
    )
    assert result.loc[("chargeability_mv_v", 1), ["from_m", "to_m", "median"]].tolist() == [
        10,
        20,
        20,
    ]
    assert result.loc[("chargeability_mv_v", 2), ["from_m", "to_m", "median"]].tolist() == [
        30,
        40,
        40,
    ]
    assert result.loc[("resistivity_ohm_m", 1), ["minimum", "median", "maximum"]].tolist() == [
        200,
        200,
        200,
    ]
    assert ("resistivity_ohm_m", 2) not in result.index
    assert result.loc[("chargeability_sparse_mv_v", 1), "median"] == 2
    assert result.loc[("chargeability_sparse_mv_v", 2), "median"] == 4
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
