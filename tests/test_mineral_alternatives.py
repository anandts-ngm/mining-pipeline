"""The mineral-system mapping's alternatives to its method of record (audit SAT-03, SAT-05 and
SAT-06), each off unless a specification turns it on: what each changes, and that the method of
record is what runs by default."""

from __future__ import annotations

import math

import numpy as np
import pytest
from rasterio.transform import from_origin

from mining_pipeline.core.remote_sensing import mineral_inputs
from mining_pipeline.core.remote_sensing import mineral_systems as ms
from mining_pipeline.core.remote_sensing import mineral_systems_null as null
from mining_pipeline.core.remote_sensing.mineral_features import (
    ACQUISITION,
    Combination,
    GroupMap,
    Reading,
    capacity_support,
    feature_support,
)
from tests.helpers.rasters import write_raster
from tests.test_mineral_systems import CELL, LIBRARY, SIZE, _area, _raster, _spec

A, B = ACQUISITION + "A", ACQUISITION + "B"


def test_the_method_of_record_runs_unless_a_specification_turns_an_alternative_on():
    from mining_pipeline.core.processing_standard import operation_standard

    spec = _spec()
    grid = mineral_inputs.area_grid(_area(), spec.epsg, spec.resolution_m)
    assert spec.combination(grid) == Combination() and spec.alternatives() == {}
    standard = operation_standard("interpretation.mineral-systems")
    for key in ("pixel_support", "indicator_priority", "site_radius_m", "acquisition_lineage"):
        assert standard[key] == ms.MineralSystemsSpec.model_fields[key].default, key
    site = _spec(indicator_priority="site", site_radius_m=150.0, acquisition_lineage="cell")
    assert site.combination(grid) == Combination(150.0 / CELL, True)
    assert site.alternatives() == {
        "indicator_priority": "site",
        "site_radius_m": 150.0,
        "acquisition_lineage": "cell",
    }


# ---- SAT-03: the size gate's pixel --------------------------------------------------------------
def _geographic(path, width, height, column, row):
    """A raster of 0.001-degree pixels whose pixel (``column``, ``row``) holds the same place,
    96.20 E 47.30 N, whatever the crop around it."""

    write_raster(
        path,
        np.ones((height, width), "float32"),
        crs=4326,
        transform=from_origin(96.2 - 0.001 * column, 47.3 + 0.001 * row, 0.001, 0.001),
        nodata=np.nan,
    )
    return path


def _grid_at(lon, lat, epsg=32647, cells=40):
    from pyproj import Transformer

    x, y = Transformer.from_crs(4326, epsg, always_xy=True).transform(lon, lat)
    x0, y1 = (
        math.floor(x / CELL) * CELL - cells / 2 * CELL,
        math.floor(y / CELL) * CELL + cells / 2 * CELL,
    )
    from pyproj import CRS

    return mineral_inputs.Grid(
        CRS.from_epsg(epsg),
        from_origin(x0, y1, CELL, CELL),
        cells,
        cells,
        np.ones((cells, cells), bool),
    )


def test_a_pixels_footprint_does_not_change_with_the_crop(tmp_path):
    """SAT-03: the spacing a warp of the whole raster chooses changed with the crop's shape
    (80.35 m against 110.10 m in the audit); the ground area of the raster's own pixel at the
    area does not, and it is the area the pixel covers."""

    from pyproj import Transformer

    grid = _grid_at(96.2005, 47.2995)
    wide = _geographic(tmp_path / "wide.tif", 200, 40, 100, 20)
    tall = _geographic(tmp_path / "tall.tif", 40, 200, 20, 100)
    warped = mineral_inputs.native_pixel_m(wide, grid), mineral_inputs.native_pixel_m(tall, grid)
    assert abs(warped[0] - warped[1]) > 10.0
    sides = [mineral_inputs.pixel_footprint_m(path, grid) for path in (wide, tall)]
    assert sides[0] == pytest.approx(sides[1], rel=1e-9)
    corners = [(96.2, 47.3), (96.201, 47.3), (96.201, 47.299), (96.2, 47.299)]
    xs, ys = Transformer.from_crs(4326, 32647, always_xy=True).transform(
        [lon for lon, _ in corners], [lat for _, lat in corners]
    )
    area = 0.5 * abs(sum(xs[k] * ys[k - 1] - xs[k - 1] * ys[k] for k in range(4)))
    assert sides[0] == pytest.approx(math.sqrt(area), rel=1e-9)
    # About 76 m east by 111 m north at 47.3 degrees north: neither crop's warp spacing.
    assert 85.0 < sides[0] < 95.0


def test_a_projected_pixels_footprint_is_its_own_size(tmp_path):
    grid = mineral_inputs.area_grid(_area(), 32649, CELL)
    product = _raster(tmp_path, "SWIR_AlOH_Proxy", np.ones((SIZE, SIZE)))
    assert mineral_inputs.pixel_footprint_m(product.path, grid) == pytest.approx(CELL)
    assert mineral_inputs.footprint_support_m(product.path, None, grid) == pytest.approx(CELL)


def test_the_size_gate_counts_the_coarsest_declared_support_only_when_asked(tmp_path, monkeypatch):
    """A 25-cell patch of 30 m cells spans 25 pixels of the 30 m raster it is read from, and
    2.25 of the 100 m support its contract might declare: below the four-pixel minimum."""

    rng = np.random.default_rng(3)
    products = []
    for name in ("SWIR_AlOH_Proxy", "SWIR_Argillic_Proxy"):
        values = 1.0 + 0.05 * rng.random((SIZE, SIZE))
        values[20:25, 20:25] = 2.0
        products.append(_raster(tmp_path, name, values))
    library = ms.load_library(LIBRARY)

    def mapped(folder, **settings):
        return ms.map_mineral_systems(
            _spec(systems=["epithermal"], **settings), library, _area(), products,
            tmp_path / folder, read_vector=None,
        )  # fmt: skip

    record = mapped("record")
    assert record["systems"]["epithermal"]["candidates"] == 1
    assert "method_alternatives" not in record
    assert all("footprint_support_m" not in item for item in record["indicators"])
    monkeypatch.setattr(ms, "footprint_support_m", lambda path, contract, grid: 100.0)
    footprint = mapped("footprint", pixel_support="local_footprint")
    assert footprint["systems"]["epithermal"]["candidates"] == 0
    assert footprint["method_alternatives"] == {"pixel_support": "local_footprint"}
    assert {item["footprint_support_m"] for item in footprint["indicators"]} == {100.0}
    assert "not the method of record" in footprint["qualification"]
    # The floors keep the method of record: the alternative changes the size gate alone.
    for before, after in zip(record["indicators"], footprint["indicators"], strict=True):
        assert (before["floor"], before["anomalous_cells"]) == (
            after["floor"],
            after["anomalous_cells"],
        )


# ---- SAT-05: where an indicator answers ---------------------------------------------------------
SHAPE = (40, 40)


def _group(primary_hits, combination=Combination()):
    everywhere = np.ones(SHAPE, bool)
    secondary = np.zeros(SHAPE, bool)
    secondary[5:8, 5:8] = True
    primary = np.zeros(SHAPE, bool)
    for row, column in primary_hits:
        primary[row, column] = True
    readings = [
        Reading(("specific",), [everywhere], [primary]),
        Reading(("broad",), [everywhere], [secondary]),
    ]
    return GroupMap.of(SHAPE, readings, combination), secondary


def test_under_the_site_rule_a_remote_detection_does_not_decide_a_cell():
    """SAT-05: one anomalous cell of the first indicator far away removed the second
    indicator's anomaly; under the site rule a change beyond the radius leaves it."""

    quiet, secondary = _group([])
    remote, _ = _group([(35, 35)])
    assert (quiet.anomalous == secondary).all()
    assert not remote.anomalous[secondary].any()  # the method of record
    site = Combination(site_radius_cells=5.0)
    quiet, _ = _group([], site)
    remote, _ = _group([(35, 35)], site)
    other, _ = _group([(30, 2)], site)
    assert (remote.anomalous[secondary]).all() and (quiet.anomalous == secondary).all()
    assert remote.anomalous[35, 35] and remote.anomalous.sum() == secondary.sum() + 1
    for found in (remote, other):
        far = np.ones(SHAPE, bool)
        far[25:, 25:] = far[25:, :8] = False
        assert (found.anomalous[far] == quiet.anomalous[far]).all()


def test_under_the_site_rule_a_near_detection_answers_and_its_disagreement_is_recorded():
    site = Combination(site_radius_cells=6.0)
    near, secondary = _group([(9, 9)], site)
    # The first indicator answers within 6 cells of its hit and calls the patch not anomalous.
    assert not near.anomalous[secondary].any() and near.anomalous[9, 9]
    assert near.overruled is not None and (near.overruled == secondary).all()
    # The second answers where only it is near a detection of its own: a fallback.
    assert near.fallback is not None and near.fallback[1, 5] and not near.fallback[9, 9]
    # Far from every detection no reading answers, though both observe.
    assert near.answered is not None and not near.answered[35, 35] and near.observed[35, 35]


def test_an_indicator_that_detects_nothing_answers_nowhere_under_either_rule():
    """All of its values below its floor (or no noise to set one): it cannot say the group is
    absent, so the next indicator decides, by either rule."""

    for combination in (Combination(), Combination(site_radius_cells=5.0)):
        found, secondary = _group([], combination)
        assert (found.anomalous == secondary).all()


def test_two_dates_that_disagree_make_no_detection_and_answer_nowhere_under_the_site_rule():
    everywhere = np.ones(SHAPE, bool)
    one = np.zeros(SHAPE, bool)
    one[20, 20] = True
    secondary = np.zeros(SHAPE, bool)
    secondary[18:23, 18:23] = True
    readings = [
        Reading(("specific",), [everywhere, everywhere], [one, np.zeros(SHAPE, bool)]),
        Reading(("broad",), [everywhere], [secondary]),
    ]
    found = GroupMap.of(SHAPE, readings, Combination(site_radius_cells=5.0))
    assert (found.anomalous == secondary).all()


def test_the_site_rules_answer_states_cover_the_area_once(tmp_path):
    rng = np.random.default_rng(5)
    products = []
    for name in ("SWIR_AlOH_Proxy", "SWIR_Argillic_Proxy", "VNIR_Ferric_Proxy"):
        values = 1.0 + 0.05 * rng.random((SIZE, SIZE))
        values[20:35, 20:35] = 2.0
        products.append(_raster(tmp_path, name, values))
    summary = ms.map_mineral_systems(
        _spec(systems=["epithermal"], indicator_priority="site"), ms.load_library(LIBRARY),
        _area(), products, tmp_path / "site", read_vector=None,
    )  # fmt: skip
    inside = SIZE * SIZE
    for name, group in summary["groups"].items():
        states = group["answer_states"]
        total = states["no_data"] + states["no_capability"] + states["no_signal"]
        assert total + states["anomalous"] == inside, name
        assert states["anomalous"] == group["anomalous_cells"]
    assert summary["method_alternatives"] == {"indicator_priority": "site", "site_radius_m": 500.0}


def test_the_chance_test_combines_its_surrogates_by_the_mappings_rule():
    found, _ = _group([(9, 9)], Combination(site_radius_cells=5.0))
    dates = {"g": [null._dates(reading) for reading in found.readings]}
    drawn = null._drawn({"g": found}, dates, null._phases(SHAPE, np.random.default_rng(0)), SHAPE)
    assert drawn["g"].combination == found.combination


# ---- SAT-06: which acquisitions a cell rests on -------------------------------------------------
def _two_dates(pixels=(30.0, 30.0)):
    """A group read on acquisition A at cell 0 only and on B at cell 1 only, anomalous at both,
    beside a group read from A at both cells (the audit's case)."""

    shape = (1, 2)
    first, second = np.array([[True, False]]), np.array([[False, True]])
    split = Reading(
        ("f1", A, B), [first, second], [first, second], pixel_m=max(pixels),
        acquisitions=[A, B], pixels=list(pixels),
    )  # fmt: skip
    both = np.ones(shape, bool)
    other = Reading(("f2", A), [both], [both], pixel_m=30.0, acquisitions=[A], pixels=[30.0])
    return shape, split, other


@pytest.mark.parametrize(("by_cell", "counted"), [(False, [1, 1]), (True, [1, 2])])
def test_a_cell_rests_only_on_the_acquisitions_that_saw_it_when_asked(by_cell, counted):
    shape, split, other = _two_dates()
    combination = Combination(cell_lineage=by_cell)
    maps = {
        "g1": GroupMap.of(shape, [split], combination),
        "g2": GroupMap.of(shape, [other], combination),
    }
    assert feature_support(["g1", "g2"], maps, shape).ravel().tolist() == counted
    assert capacity_support(["g1", "g2"], maps, shape).ravel().tolist() == counted
    if by_cell:
        assert set(maps["g1"].responses) == {("f1", A), ("f1", B)}
    else:
        assert set(maps["g1"].responses) == {("f1", A, B)}


def test_a_cell_two_dates_see_names_both_and_takes_the_coarser_pixel_only_there():
    shape = (1, 3)
    first = np.array([[True, True, False]])
    second = np.array([[False, True, True]])
    reading = Reading(
        ("f1", A, B), [first, second], [first, second], pixel_m=90.0,
        acquisitions=[A, B], pixels=[30.0, 90.0],
    )  # fmt: skip
    by_cell = GroupMap.of(shape, [reading], Combination(cell_lineage=True))
    assert by_cell.pixel is not None and by_cell.pixel.ravel().tolist() == [30.0, 90.0, 90.0]
    assert by_cell.responses[("f1", A, B)].ravel().tolist() == [False, True, False]
    whole = GroupMap.of(shape, [reading])
    assert whole.pixel is not None and whole.pixel.ravel().tolist() == [90.0, 90.0, 90.0]
    # A clipped scene: a date that sees no cell of the area is named nowhere.
    clipped = Reading(
        ("f1", A, B), [first, np.zeros(shape, bool)], [first, np.zeros(shape, bool)],
        acquisitions=[A, B], pixels=[30.0, 90.0],
    )  # fmt: skip
    assert set(GroupMap.of(shape, [clipped], Combination(cell_lineage=True)).responses) == {
        ("f1", A)
    }
