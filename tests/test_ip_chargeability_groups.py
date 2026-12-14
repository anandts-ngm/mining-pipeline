"""A joint 3-D model whose lines measured chargeability over two decay windows: one DC fit of
every line, one chargeability fit per window on that conductivity, each in its own ground; and
the chargeable ground split by the resistivity around it."""

from __future__ import annotations

import json

import numpy as np
import pytest

from mining_pipeline.core.ip.chargeability_groups import owners, partition, run_support
from mining_pipeline.core.ip.contracts import (
    CHARGEABILITY_GROUP_FIELD,
    CHARGEABLE_CONDUCTIVE,
    CHARGEABLE_RESISTIVE,
    CLASS_FIELDS,
    IP3D_CLASS_SCOPE,
    IP3D_SCOPE,
    chargeability_views,
    recorded_chargeable_floor,
)
from mining_pipeline.core.model_support import ModelSupport
from tests.test_ip_inversion_3d import _invert

SETTINGS = {
    "padding_m": 250.0,
    "min_depth_m": 80.0,
    "max_iterations": 6,
    "doi": False,
    "slice_depths_m": (30.0,),
    # T3's window has a floor of its own, so each fit is seen keeping to its definition's.
    "chargeable_min_by_definition_mv_v": {
        "IRIS M chargeability over 160-1760 ms after turn-off": 9.0
    },
}


@pytest.fixture(scope="module")
def two_windows(tmp_path_factory):
    """T1 and T2 60 m apart over the block, and T3 60 m south of T1, whose receiver's windows
    start at 160 ms where the others' start at 240 ms."""

    return _invert(
        tmp_path_factory.mktemp("ip3d_two_windows"),
        {"T1": 0.0, "T2": 60.0, "T3": -60.0},
        delays={"T3": 160.0},
        **SETTINGS,
    )


@pytest.fixture(scope="module")
def one_window(tmp_path_factory):
    return _invert(tmp_path_factory.mktemp("ip3d_one_window"), None, **SETTINGS)


def _metadata(out) -> dict:
    scope = out / "inversion" / IP3D_SCOPE
    return json.loads((scope / "IP_3D_Inversion_Metadata_v01.json").read_text("utf-8"))


def test_each_decay_window_is_fitted_on_its_own_on_one_conductivity(two_windows):
    import pandas as pd

    result, out, _origin, _block, _cc = two_windows
    metadata = _metadata(out)
    groups = metadata["chargeability_groups"]
    assert [(g["group"], g["scope"], g["lines"]) for g in groups] == [
        (1, IP3D_SCOPE, ["T1", "T2"]),
        (2, "IP_3D_2", ["T3"]),
    ]
    assert "240-1840 ms" in groups[0]["chargeability"]
    assert "160-1760 ms" in groups[1]["chargeability"]
    # Every line's chargeability is inverted, each in its own fit; no line is left to the
    # resistivity alone.
    assert {
        line["line_id"]: (line["chargeability_inverted"], line["chargeability_group"])
        for line in metadata["lines"]
    } == {"T1": (True, 1), "T2": (True, 1), "T3": (True, 2)}
    assert "resistivity_only_lines" not in metadata
    fitted = pd.read_parquet(result.data)
    assert fitted[fitted.use_ip].m_predicted_mv_v.notna().all()
    assert fitted.r_predicted_ohm.notna().all()
    assert sum(g["readings"] for g in groups) == int(fitted.use_ip.sum())
    # The first fit's record stands at the top, as a model of one fit's does.
    assert metadata["chargeable_threshold_mv_v"] == groups[0]["chargeable_threshold_mv_v"]
    assert metadata["footprint_wkt"] == groups[0]["footprint_wkt"]
    assert any(
        n.startswith("Chargeability fitted once per decay window") for n in metadata["notes"]
    )
    views = chargeability_views(metadata)
    assert [v["chargeability_scope"] for v in views] == [IP3D_SCOPE, "IP_3D_2"]
    assert views[1]["chargeable_threshold_mv_v"] == groups[1]["chargeable_threshold_mv_v"]
    assert views[1]["ip"] == groups[1]["ip"]
    # Each fit records its weakly chargeable threshold beside its chargeable one, by the
    # sections' rule, and each view reads its own fit's.
    for group in groups:
        assert group["weakly_chargeable_threshold_mv_v"] == pytest.approx(
            0.5 * group["chargeable_threshold_mv_v"]
        )
        assert group["weakly_chargeable_basis"] == "0.5 of the chargeable threshold"
        assert group["chargeable_threshold_mv_v"] >= group["chargeable_floor_mv_v"]
    # Each fit records the floor of its own definition, which its threshold kept to.
    assert [g["chargeable_floor_mv_v"] for g in groups] == [8.0, 9.0]
    assert metadata["chargeable_floor_mv_v"] == 8.0
    assert [recorded_chargeable_floor(view) for view in views] == [8.0, 9.0]
    assert metadata["weakly_chargeable_threshold_mv_v"] == pytest.approx(
        0.5 * metadata["chargeable_threshold_mv_v"]
    )
    assert [v["weakly_chargeable_threshold_mv_v"] for v in views] == [
        g["weakly_chargeable_threshold_mv_v"] for g in groups
    ]
    assert {line["line_id"] for line in views[1]["lines"] if line["chargeability_inverted"]} == {
        "T3"
    }
    # A model of one window is its own single view.
    assert [v["chargeability_group"] for v in chargeability_views({"ip": {}})] == [1]


def test_each_fit_keeps_to_its_own_ground(two_windows):
    """T3's fit speaks for the ground around T3 and the other's for that of T1 and T2: their
    grounds never overlap, and each one's cells, shells and slices keep to its own."""

    import pyvista as pv
    import rasterio
    from shapely import wkt

    from mining_pipeline.core.magnetics import bodies

    result, out, (oe, on, _z0), _block, _cc = two_windows
    metadata = _metadata(out)
    first, second = (wkt.loads(g["footprint_wkt"]) for g in metadata["chargeability_groups"])
    assert first.intersection(second).area == pytest.approx(0.0, abs=1e-6)
    # T1 and T2 are 60 m apart, so their ground reaches 30 m beyond T1; T3 has no neighbour in
    # its fit, so its ground reaches one electrode spacing (25 m) beyond it.
    assert first.bounds[1] == pytest.approx(on - 30.0, abs=1.0)
    assert second.bounds[3] == pytest.approx(on - 35.0, abs=1.0)
    loaded = bodies.load_bodies(out / "inversion")
    for group in metadata["chargeability_groups"]:
        shells = [b for b in loaded if b["scope"] == group["scope"]]
        assert shells and {b["quantity"] for b in shells} == {"chargeability"}
        assert {b["footprint_wkt"] for b in shells} == {group["footprint_wkt"]}

    slices = {path.name: path for path in result.slices}
    on_t1, on_t3 = [(oe + 87.5, on)], [(oe + 87.5, on - 60.0)]
    for name, t1, t3 in (
        ("IP_3D_Chargeability", True, False),
        ("IP_3D_2_Chargeability", False, True),
        ("IP_3D_Resistivity", True, True),
    ):
        with rasterio.open(slices[f"{name}_Depth_030m_v01.tif"]) as raster:
            assert bool(next(raster.sample(on_t1))[0] != raster.nodata) == t1, name
            assert bool(next(raster.sample(on_t3))[0] != raster.nodata) == t3, name

    grid = pv.read(result.model)
    centres = np.asarray(grid.cell_centers().points)
    core = np.asarray(grid.cell_data["in_core"]) > 0.5
    along = np.abs(centres[:, 0] - oe - 87.5) < 75.0
    under_t1 = core & along & (np.abs(centres[:, 1] - on) < 10.0)
    under_t3 = core & along & (np.abs(centres[:, 1] - on + 60.0) < 10.0)
    fit = np.asarray(grid.cell_data[CHARGEABILITY_GROUP_FIELD])
    charge = np.asarray(grid.cell_data["chargeability_mv_v"])
    assert under_t1.any() and under_t3.any()
    assert (fit[under_t1] == 1).all() and (fit[under_t3] == 2).all()
    assert np.isfinite(charge[under_t1]).all() and np.isfinite(charge[under_t3]).all()


def test_the_body_inventory_reads_each_fit_as_a_model_of_its_own(two_windows):
    """Each fit is read by its own percentiles and threshold: its model holds its own
    chargeability alone, and its record is its fit's."""

    from mining_pipeline.core.interpretation import body_inventory as inventory
    from mining_pipeline.core.interpretation import inventory_volumes

    result, out, _origin, _block, _cc = two_windows
    metadata = _metadata(out)
    first, second = inventory_volumes.ip_volume_models(result.model, metadata)
    assert (first.scope, first.tag, second.scope, second.tag) == (
        IP3D_SCOPE, "IP3D", "IP_3D_2", "IP3D2"
    )  # fmt: skip
    fit = first.arrays[CHARGEABILITY_GROUP_FIELD]
    for number, model in ((1, first), (2, second)):
        values = np.asarray(model.arrays["chargeability_mv_v"], float)
        assert np.isfinite(values).any() and np.isnan(values[fit != number]).all()
    assert second.acquisition_ids == ("IP:T3",)
    assert second.support.fit_status.startswith("DC ")
    # Each fit's bodies are cut no lower than the chargeable threshold its run recorded, the
    # level its own sections and shells call chargeable, its cutoffs no lower than the floor of
    # its chargeability definition, and each body names the lines beside it.
    for model, group in zip((first, second), metadata["chargeability_groups"], strict=True):
        assert model.level_floor.nominal == group["chargeable_threshold_mv_v"]
        assert "chargeable threshold" in model.level_floor.nominal_basis
        assert model.level_floor.value == group["chargeable_floor_mv_v"]
        assert set(model.line_reach) == set(group["lines"])
        drawn = inventory.volume_inventory(model, variants=False)
        if drawn.level is not None:
            assert drawn.level >= group["chargeable_threshold_mv_v"]
        for body in drawn.bodies:
            assert body.record["value_max"] >= group["chargeable_threshold_mv_v"]
            assert set(body.record["supporting_lines"]) <= set(group["lines"])
            assert body.record["value_median"] <= body.record["value_max"]
            assert body.record["peak_depth_m"] >= 0.0


def test_a_model_of_one_window_holds_no_fit_field(one_window):
    import pyvista as pv

    result, out, _origin, _block, _cc = one_window
    assert "chargeability_groups" not in _metadata(out)
    assert CHARGEABILITY_GROUP_FIELD not in pv.read(result.model).cell_data


def test_the_chargeable_ground_is_split_by_the_resistivity_around_it(one_window):
    """The block is chargeable and five times as conductive as its host, so it is drawn as
    chargeable conductive ground; each class holds its cells' chargeability over the threshold
    on its own side of the model's resistivity split."""

    import pyvista as pv

    from mining_pipeline.core.magnetics import bodies

    result, out, (oe, on, _z0), _block, _cc = one_window
    metadata = _metadata(out)
    record = metadata["chargeable_classes"]
    split = record["resistivity_split_ohm_m"]
    assert record["scope"] == IP3D_CLASS_SCOPE and 40.0 < split < 400.0
    grid = pv.read(result.model)
    rho = np.asarray(grid.cell_data["resistivity_ohm_m"])
    charge = np.asarray(grid.cell_data["chargeability_mv_v"])
    conductive = np.asarray(grid.cell_data[CLASS_FIELDS[CHARGEABLE_CONDUCTIVE]])
    resistive = np.asarray(grid.cell_data[CLASS_FIELDS[CHARGEABLE_RESISTIVE]])
    c, r = np.isfinite(conductive), np.isfinite(resistive)
    assert c.any() and r.any() and not (c & r).any()
    assert (rho[c] < split).all() and (rho[r] >= split).all()
    threshold = metadata["chargeable_threshold_mv_v"]
    np.testing.assert_allclose(conductive[c], charge[c] / threshold)

    loaded = bodies.load_bodies(out / "inversion")
    shells = [b for b in loaded if b["scope"] == IP3D_CLASS_SCOPE]
    conductive_shells = [b for b in shells if b["quantity"] == CHARGEABLE_CONDUCTIVE]
    assert conductive_shells
    shell = conductive_shells[0]
    assert shell["level"] == 1.0 and shell["level_kind"] == "absolute"
    assert shell["quantity_field"] == CLASS_FIELDS[CHARGEABLE_CONDUCTIVE]
    # Between the lines, over the block (60-120 m along them, 10-50 m north of T1).
    assert oe + 40.0 < shell["centroid_easting_m"] < oe + 140.0
    assert on - 10.0 < shell["centroid_northing_m"] < on + 70.0


def test_two_fits_grounds_meet_midway_between_their_nearest_electrodes():
    from shapely.geometry import box

    a, b = box(0, 0, 100, 100), box(60, 0, 160, 100)
    near_a = np.array([[20.0, 50.0], [40.0, 50.0]])
    near_b = np.array([[120.0, 50.0], [140.0, 50.0]])
    ground_a, ground_b = partition([a, b], [near_a, near_b])
    assert ground_a.intersection(ground_b).area == pytest.approx(0.0, abs=1e-6)
    assert ground_a.bounds[2] == pytest.approx(80.0)
    assert ground_b.bounds[0] == pytest.approx(80.0)
    assert ground_a.union(ground_b).area == pytest.approx(a.union(b).area)
    # A cell takes the fit whose ground holds it, and beyond both the fit nearest it.
    x = np.array([10.0, 79.0, 81.0, 150.0, 300.0, -50.0])
    owner = owners(x, np.full(len(x), 50.0), [ground_a, ground_b], [near_a, near_b])
    assert owner.tolist() == [1, 1, 2, 2, 2, 1]


def _nearest_eligible(points, outlines, electrodes):
    """The oracle: each point's fit among those whose outline holds it, by nearest electrode;
    0 outside every outline."""

    from shapely import contains_xy

    out = np.zeros(len(points), dtype=int)
    best = np.full(len(points), np.inf)
    for number, (outline, positions) in enumerate(zip(outlines, electrodes, strict=True), 1):
        held = contains_xy(outline, points[:, 0], points[:, 1])
        distance = np.min(np.linalg.norm(points[:, None, :] - positions[None, :, :2], axis=2), 1)
        closer = held & (distance < best)
        out[closer], best[closer] = number, distance[closer]
    return out


def _three_fits():
    """IP-07: two coincident outlines whose electrodes stand at opposite sides, and a small
    third outline whose electrode stands at the centre, nearer much of the first two's ground
    than their own electrodes are."""

    from shapely.geometry import box

    outlines = [box(0, 0, 10, 10), box(0, 0, 10, 10), box(4, 4, 6, 6)]
    electrodes = [np.array([[0.0, 5.0]]), np.array([[10.0, 5.0]]), np.array([[5.0, 5.0]])]
    return outlines, electrodes


def test_three_fits_grounds_keep_every_part_of_their_union():
    from shapely.ops import unary_union

    rng = np.random.default_rng(7)
    points = rng.uniform(0.0, 10.0, (4000, 2))
    for order in ([0, 1, 2], [2, 0, 1], [1, 2, 0]):
        outlines, electrodes = _three_fits()
        outlines = [outlines[i] for i in order]
        electrodes = [electrodes[i] for i in order]
        grounds = partition(outlines, electrodes)
        union = unary_union(outlines)
        assert unary_union(grounds).area == pytest.approx(union.area)
        for i, first in enumerate(grounds):
            for second in grounds[i + 1 :]:
                assert first.intersection(second).area == pytest.approx(0.0, abs=1e-9)
        # Each column goes to the fit nearest it among those whose outline holds it.
        owner = owners(points[:, 0], points[:, 1], grounds, electrodes)
        np.testing.assert_array_equal(owner, _nearest_eligible(points, outlines, electrodes))
        # The small fit keeps its whole outline, whatever the order the fits come in.
        assert grounds[order.index(2)].area == pytest.approx(4.0)


def test_a_column_on_two_fits_shared_edge_takes_one_of_them():
    """A column on the edge two fits' grounds share goes to the nearer of those two, the first
    on a tie, not to a third fit whose ground does not reach it."""

    from shapely.geometry import box

    outlines = [box(0, 0, 10, 10), box(0, 0, 10, 10), box(4.5, 8.5, 5.5, 9.5)]
    electrodes = [np.array([[0.0, 5.0]]), np.array([[10.0, 5.0]]), np.array([[5.0, 9.0]])]
    grounds = partition(outlines, electrodes)
    owner = owners(np.array([5.0, 5.0]), np.array([7.0, 2.0]), grounds, electrodes)
    assert owner.tolist() == [1, 1]


def test_an_electrode_two_fits_share_goes_to_the_first():
    from shapely.geometry import box

    outlines = [box(0, 0, 10, 10), box(0, 0, 10, 10)]
    electrodes = [np.array([[2.0, 5.0], [5.0, 5.0]]), np.array([[5.0, 5.0], [8.0, 5.0]])]
    grounds = partition(outlines, electrodes)
    assert grounds[0].union(grounds[1]).area == pytest.approx(100.0)
    assert grounds[0].intersection(grounds[1]).area == pytest.approx(0.0, abs=1e-9)
    # The shared electrode at 5 m is the first fit's, so its ground reaches midway to 8 m.
    assert grounds[0].bounds[2] == pytest.approx(6.5)


def test_a_model_is_for_decisions_only_when_every_fit_is():
    good = ModelSupport(
        "DC FIT_TARGET_REACHED; IP FIT_TARGET_REACHED", "computed", "eligible", "ok"
    )
    short = ModelSupport("DC FIT_TARGET_REACHED; IP ITERATION_LIMIT", "computed",
                         "diagnostic_only", "IP fit ITERATION_LIMIT.")  # fmt: skip
    assert run_support([good]) == good
    both = run_support([good, good])
    assert both.eligible and "fit 2:" in both.fit_status
    mixed = run_support([good, short])
    assert not mixed.eligible
    assert mixed.decision_basis == "chargeability fit 2: IP fit ITERATION_LIMIT."


def test_an_ensemble_of_a_model_with_two_windows_is_refused(tmp_path):
    with pytest.raises(ValueError, match="an ensemble perturbs one chargeability fit"):
        _invert(
            tmp_path,
            {"T1": 0.0, "T2": 60.0},
            delays={"T2": 160.0},
            **{**SETTINGS, "sensitivity_ensemble": True},
        )
