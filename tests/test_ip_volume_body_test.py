"""The drill calculation's body test on a joint 3-D DC/IP model: the model's meshes and readings
are rebuilt from its run's files, and a cube is tested against the readings of the fit whose
ground holds it, as a section's is against its line's."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from mining_pipeline.core.interpretation.geophysical_members import (
    VOLUME_MODEL,
    ip_volume_members,
    volume_model_files,
)
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid
from tests.test_ip_inversion_3d import _invert

pytest.importorskip("simpeg")


@pytest.fixture(scope="module")
def joint(tmp_path_factory):
    """Two pole-pole lines 60 m apart (T1 at 0 m north, T2 at 60 m, electrodes 0-175 m east,
    800 m above the datum) over a conductive block chargeable at 80 mV/V, 60-120 m east, 10-50 m
    north and 15-60 m deep, inverted on a forward mesh one level finer at the electrodes. The
    readings carry 2 % noise and are fitted to 2 %, so both fits reach their targets and the
    model is decision evidence."""

    result, out, origin, _block, _cc = _invert(
        tmp_path_factory.mktemp("ip3d_body_test"),
        None,
        padding_m=250.0,
        min_depth_m=80.0,
        max_iterations=12,
        doi=False,
        slice_depths_m=(30.0,),
        dc_relative_error=0.02,
    )
    assert result is not None
    return out / "inversion" / "IP_3D" / VOLUME_MODEL, origin


def test_a_joint_model_is_rebuilt_on_the_meshes_its_readings_were_fitted_on(joint, tmp_path):
    from mining_pipeline.core.interpretation import volume_body_test

    path, _origin = joint
    files = volume_model_files(path)
    model = volume_body_test.rebuild(path, *files)
    metadata = json.loads(Path(files[0]).read_text(encoding="utf-8"))
    assert model.forward is not None
    assert model.record()["forward_cells"] == metadata["mesh"]["forward_mesh"]["cells"]
    ((number, scope, lines),) = model.fits
    assert (number, scope, lines) == (1, "IP_3D", ("T1", "T2"))
    rows = volume_body_test._fit_rows(model, number, lines)
    readings, simulation, store, scale = volume_body_test._sensitivity(model, rows)
    try:
        # The rebuilt potential gives the resistance the fit predicted, and the sensitivity
        # applied to the model's chargeability gives the chargeability the fit predicted.
        predicted = readings["r_predicted_ohm"].to_numpy(float)
        assert np.abs(1.0 / (scale * predicted) - 1.0).max() < volume_body_test.PREDICTION_TOLERANCE
        import pyvista as pv

        eta = np.asarray(pv.read(path).cell_data["chargeability_mv_v"], dtype=float)
        modelled = np.zeros(store.shape[0])
        for part, block in store.blocks():
            modelled[part] = block @ eta[model.active]
        assert scale * modelled == pytest.approx(readings["m_predicted_mv_v"], rel=1e-9, abs=1e-9)
    finally:
        simulation.close_sensitivities()
    # A record whose meshes do not match the model file is refused, not tested.
    record = json.loads(Path(files[0]).read_text(encoding="utf-8"))
    record["mesh"]["forward_mesh"]["cells"] += 1
    altered = tmp_path / "IP_3D_Inversion_Metadata_v01.json"
    altered.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(ValueError, match="do not hold the cells its run recorded"):
        volume_body_test.rebuild(path, altered, files[1])


def test_a_cube_the_survey_would_have_seen_is_ruled_out_and_one_below_its_reach_is_not(joint):
    path, (oe, on, z0) = joint
    # 20 m cells beside T1 (0 m north) and T2 (60 m north), from the ground at 800 m down to
    # 400 m below it, far past the 80 m the lines' 100 m separations reach.
    grid = VoxelGrid(origin=(oe - 10.0, on - 20.0, z0 - 400.0), cell=20.0, shape=(10, 5, 20))
    ground = np.full(grid.shape[:2], z0)
    spec = {
        "section_models": [],
        "lateral_support_m": 15.0,
        "doi_threshold": 0.4,
        "volume_models": [str(path)],
        "body_test": {"body_size_m": 40.0, "basis": "test"},
    }
    notes: list[str] = []
    found = ip_volume_members(spec, grid, ground, resolve=Path, notes=notes)
    (member,) = found["members"]
    (record,) = found["volumes"]
    assert record["body_test_applied"]
    bound = member.bound
    # It bounds the cells the member cannot see and those it sees under the fit's floor.
    assert bound is not None and not member.reads()[bound.cells].any()
    assert record["body_test"]["bounded_grid_cells_per_member"] == [len(bound.cells)]
    assert record["body_test"]["fits"][0]["prediction_relative_difference_max"] < 1e-6
    x, _y, z = np.meshgrid(*grid.centres(), indexing="ij")
    east, depth = (x.ravel() - oe)[bound.cells], (z0 - z.ravel())[bound.cells]
    against = bound.against(0.9)
    # A cube near the surface under a line and clear of the chargeable block would have stood out
    # in the readings and is not there.
    shallow = (depth < 40.0) & ((east < 40.0) | (east > 150.0))
    assert shallow.any() and np.median(against[shallow]) > 0.5
    # A cube 250 m and more below the ground is below the readings' reach: nothing is committed.
    deep = depth > 250.0
    assert deep.any() and against[deep].max() < 0.05
    assert any("tested for a 40 m cube" in note for note in notes)


def test_held_to_its_floor_a_joint_model_tests_the_ground_it_sees_under_the_floor(joint):
    """The block is chargeable at 80 mV/V in ground of a few: held to its fit's floor, the cells
    the member sees under the floor read nothing from their values, its body test bounds them
    as it bounds the unseen ones, and no body weaker than the floor is what it rules out."""

    path, (oe, on, z0) = joint
    grid = VoxelGrid(origin=(oe - 10.0, on - 20.0, z0 - 400.0), cell=20.0, shape=(10, 5, 20))
    ground = np.full(grid.shape[:2], z0)
    spec = {
        "section_models": [],
        "lateral_support_m": 15.0,
        "doi_threshold": 0.4,
        "volume_models": [str(path)],
        "body_test": {"body_size_m": 40.0, "basis": "test"},
    }

    def read(floored):
        found = ip_volume_members(spec, grid, ground, resolve=Path, notes=[], floored=floored)
        (member,) = found["members"]
        (record,) = found["volumes"]
        return member, record

    member, record = read(True)
    plain, before = read(False)
    under = member.below_floor
    assert under.any() and np.array_equal(member.supported, plain.supported)
    assert not member.reads()[under].any() and not member.positive[under].any()
    assert member.bound is not None and plain.bound is not None
    assert not member.reads()[member.bound.cells].any()
    held = np.zeros(grid.count, bool)
    held[member.bound.cells] = True
    assert held[under].any() and len(member.bound.cells) > len(plain.bound.cells)
    (fit,) = record["chargeability_fits"].values()
    floor = fit["chargeable_floor_mv_v"]
    assert floor is not None and (member.bound.absolute(0.5) >= floor).all()
    assert record["physical_floor_applied"] and not before["physical_floor_applied"]
    assert record["model_cell_states_per_member"] == before["model_cell_states_per_member"]


def _same_members(first, second):
    assert len(first["members"]) == len(second["members"])
    for one, other in zip(first["members"], second["members"], strict=True):
        assert one.label == other.label
        assert np.array_equal(one.values, other.values, equal_nan=True)
        assert np.array_equal(one.supported, other.supported)
        assert (one.weight is None) == (other.weight is None)
        if one.weight is not None:
            assert np.array_equal(one.weight, other.weight)
        assert (one.bound is None) == (other.bound is None)
        if one.bound is not None:
            for field in ("cells", "background", "estimate", "information"):
                assert np.array_equal(getattr(one.bound, field), getattr(other.bound, field))
            for threshold in (0.5, 0.9):
                assert np.array_equal(one.bound.against(threshold), other.bound.against(threshold))
    assert first["volumes"] == second["volumes"]


def test_a_variant_reuses_the_joint_models_test_and_gets_what_a_new_test_gets(joint, monkeypatch):
    """A sensitivity variant that leaves the tested cells alone is handed the run's test; one
    that reads the lines farther out tests the new centres against the run's REML fit; both give
    the members a test made from nothing gives, bit for bit."""

    from mining_pipeline.core.interpretation import body_detection
    from mining_pipeline.core.interpretation.body_test_cache import BodyTestCache

    path, (oe, on, z0) = joint
    grid = VoxelGrid(origin=(oe - 10.0, on - 20.0, z0 - 400.0), cell=20.0, shape=(10, 5, 20))
    ground = np.full(grid.shape[:2], z0)
    run = {
        "section_models": [],
        "lateral_support_m": 15.0,
        "doi_threshold": 0.4,
        "volume_models": [str(path)],
        "body_test": {"body_size_m": 40.0, "basis": "test"},
    }
    fits = []
    covariance = body_detection._covariance

    def counted(*args, **kwargs):
        fits.append(1)
        return covariance(*args, **kwargs)

    monkeypatch.setattr(body_detection, "_covariance", counted)
    cache = BodyTestCache()

    def read(spec, held):
        return ip_volume_members(spec, grid, ground, resolve=Path, notes=[], cache=held)

    read(run, cache)
    assert len(fits) == 1
    judged = {**run, "member_doi": "base_judged"}
    farther = {**run, "lateral_support_m": 30.0}
    same = read(judged, cache)
    assert len(fits) == 1 and cache.counts["ip volume"] == {"computed": 1, "reused": 1}
    wider = read(farther, cache)
    assert len(fits) == 1 and cache.counts["ip volume"]["computed"] == 2
    assert cache.counts["background covariance"] == {"computed": 1, "reused": 1}
    _same_members(same, read(judged, BodyTestCache()))
    _same_members(wider, read(farther, BodyTestCache()))
    assert len(fits) == 3
    assert (
        wider["volumes"][0]["body_test"]["tested_grid_cells"]
        > same["volumes"][0]["body_test"]["tested_grid_cells"]
    )
