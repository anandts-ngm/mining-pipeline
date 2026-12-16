"""The mineral-system mapping's settings of the audit of 13 December 2026 (SAT-02 to SAT-06):
what each changes, and that the processing standard's method, as the owner's decision of
15 December 2026 set it, is what runs by default; SAT-02's alternative, not yet decided, runs only
where a specification turns it on."""

from __future__ import annotations

import math

import numpy as np
import pytest
from rasterio.transform import from_origin

from mining_pipeline.core.remote_sensing import mineral_inputs, mineral_support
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
from mining_pipeline.core.remote_sensing.silica_trends import SilicaTrend
from tests.helpers.rasters import write_raster
from tests.test_mineral_systems import CELL, LIBRARY, SIZE, _area, _raster, _spec

A, B = ACQUISITION + "A", ACQUISITION + "B"


def test_the_standards_method_runs_unless_a_specification_says_otherwise():
    """The owner's decision of 15 December 2026: the local footprint (SAT-03), the cells' areas
    (SAT-04) and the cell lineage (SAT-06) on, the site rule (SAT-05) off. The code's defaults
    are the standard's, so a mapping built without the standard reads the same method, and a
    mapping that reads another records it as a comparison."""

    from mining_pipeline.core.processing_standard import operation_standard, processing_standard

    spec = _spec()
    grid = mineral_inputs.area_grid(_area(), spec.epsg, spec.resolution_m)
    assert spec.combination(grid) == Combination() == Combination(None, True)
    assert spec.alternatives() == {}
    standard = operation_standard("interpretation.mineral-systems")
    decided = {
        "pixel_support": "local_footprint",
        "indicator_priority": "area",
        "site_radius_m": 500.0,
        "acquisition_lineage": "cell",
    }
    assert {key: standard[key] for key in decided} == decided
    for key in (*decided, "system_coverage"):
        assert standard[key] == ms.MineralSystemsSpec.model_fields[key].default, key
    assert standard["silica_trend"]["moments"] == SilicaTrend().moments == "cell_areas"
    basis = processing_standard()["operations"]["interpretation.mineral-systems"]["basis"]
    for key in (
        "pixel_support",
        "indicator_priority",
        "acquisition_lineage",
        "silica_trend.moments",
    ):
        assert "15 December 2026" in basis[key], key
    site = _spec(indicator_priority="site", site_radius_m=150.0, acquisition_lineage="reading")
    assert site.combination(grid) == Combination(150.0 / CELL, False)
    assert site.alternatives() == {
        "indicator_priority": "site",
        "site_radius_m": 150.0,
        "acquisition_lineage": "reading",
    }
    assert _spec(system_coverage="testable").alternatives() == {"system_coverage": "testable"}
    before = _spec(pixel_support="warp_spacing", silica_trend={"moments": "cell_centres"})
    assert before.alternatives() == {
        "pixel_support": "warp_spacing",
        "silica_trend.moments": "cell_centres",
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

    before = mapped("before", pixel_support="warp_spacing")
    assert before["systems"]["epithermal"]["candidates"] == 1
    assert before["method_alternatives"] == {"pixel_support": "warp_spacing"}
    assert all("footprint_support_m" not in item for item in before["indicators"])
    assert "not the method of record" in before["qualification"]
    monkeypatch.setattr(ms, "footprint_support_m", lambda path, contract, grid: 100.0)
    footprint = mapped("footprint")
    assert footprint["systems"]["epithermal"]["candidates"] == 0
    assert "method_alternatives" not in footprint
    assert {item["footprint_support_m"] for item in footprint["indicators"]} == {100.0}
    # The floors are the same under either pixel: the setting changes the size gate alone.
    for warped, local in zip(before["indicators"], footprint["indicators"], strict=True):
        assert (warped["floor"], warped["anomalous_cells"]) == (
            local["floor"],
            local["anomalous_cells"],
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


def test_distant_missing_support_changes_fixed_local_pixels_only_under_the_area_rule():
    """SAT-05 (review of 16 December 2026), missing support at fixed local pixels: the specific
    indicator's one detection lies far from a patch the broad indicator calls anomalous. Under
    the method of record, losing the specific indicator's readings over that distant ground (a
    cloud, a scene edge) turns the patch from overruled to anomalous, so the answer at the
    patch depends on what was or was not measured far away. Under the site rule it does not."""

    everywhere = np.ones(SHAPE, bool)
    clouded = everywhere.copy()
    clouded[30:, 30:] = False
    secondary = np.zeros(SHAPE, bool)
    secondary[5:8, 5:8] = True
    primary = np.zeros(SHAPE, bool)
    primary[35, 35] = True

    def patch(seen, combination):
        readings = [
            Reading(("specific",), [seen], [primary & seen]),
            Reading(("broad",), [everywhere], [secondary]),
        ]
        return GroupMap.of(SHAPE, readings, combination).anomalous[5:8, 5:8]

    area = Combination()
    assert not patch(everywhere, area).any() and patch(clouded, area).all()
    site = Combination(site_radius_cells=5.0)
    assert patch(everywhere, site).all() and patch(clouded, site).all()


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
    whole = GroupMap.of(shape, [reading], Combination(cell_lineage=False))
    assert whole.pixel is not None and whole.pixel.ravel().tolist() == [90.0, 90.0, 90.0]
    # A clipped scene: a date that sees no cell of the area is named nowhere.
    clipped = Reading(
        ("f1", A, B), [first, np.zeros(shape, bool)], [first, np.zeros(shape, bool)],
        acquisitions=[A, B], pixels=[30.0, 90.0],
    )  # fmt: skip
    assert set(GroupMap.of(shape, [clipped], Combination(cell_lineage=True)).responses) == {
        ("f1", A)
    }


# ---- SAT-02: the cells a system's coverage counts ----------------------------------------------
def test_testable_coverage_moves_only_the_denominator_and_the_ground_left_untested(tmp_path):
    """The white-mica, kaolinite and chlorite indices are read on the west 80 columns only, so
    east of them porphyry's ferric and silica groups are observed but its three groups can
    never be met. Counted over testable cells, the system raster leaves that ground out, the
    coverage and its null rise by one factor, the share of observed to testable cells, and the
    deposit evidence reads only testable cells; the candidates, the p-value and the support
    states stay as the method of record has them."""

    from rasterio import open as open_raster
    from shapely.geometry import box

    from mining_pipeline.core.interpretation.deposit_evidence import mineral_system_levels
    from mining_pipeline.core.interpretation.deposit_sources import system_rasters
    from tests.test_mineral_systems import EPSG, X0, Y1, _scene

    products = _scene(tmp_path)
    west = 80
    for product in products:
        if product.key.startswith("SWIR_"):
            with open_raster(product.path) as source:
                values, transform = source.read(1), source.transform
            values[:, west:] = np.nan
            write_raster(product.path, values, crs=EPSG, transform=transform, nodata=np.nan)
    library = ms.load_library(LIBRARY)
    library = library.model_copy(update={"null": library.null.model_copy(update={"draws": 99})})
    runs = {}
    for rule in ("any_group", "testable"):
        summary = ms.map_mineral_systems(
            _spec(systems=["porphyry"], system_coverage=rule), library, _area(), products,
            tmp_path / rule, read_vector=None,
        )  # fmt: skip
        with open_raster(tmp_path / rule / "systems" / "porphyry.tif") as source:
            runs[rule] = (summary, source.read(1))
    (before, raster_before), (after, raster_after) = runs["any_group"], runs["testable"]
    assert "method_alternatives" not in before
    assert after["method_alternatives"] == {"system_coverage": "testable"}
    assert (raster_after[:, west:] == 255).all() and (raster_before[:, west:] != 255).all()
    assert np.array_equal(raster_after[:, :west], raster_before[:, :west])
    old, new = (s["systems"]["porphyry"] for s in (before, after))
    assert new["support_states"] == old["support_states"]
    assert new["top_candidates"] == old["top_candidates"] and new["candidates"] >= 1
    factor = (raster_before != 255).sum() / (raster_after != 255).sum()
    assert factor >= SIZE / west
    for key in ("coverage", "null_median", "null_p95"):
        assert new["coverage"][key] == pytest.approx(old["coverage"][key] * factor, abs=1e-3)
    for key in ("p_value", "null_percentile"):
        assert new["coverage"][key] == old["coverage"][key], key
    # The ratio is taken to the null median as recorded, to four decimals, so it moves by that
    # rounding alone.
    ratio = old["coverage"]["coverage_over_chance"]
    assert new["coverage"]["coverage_over_chance"] == pytest.approx(ratio, rel=0.01)
    east = box(X0 + 85 * CELL, Y1 - 95 * CELL, X0 + 98 * CELL, Y1 - 75 * CELL)
    cuts = {"minimum_cells": 1, "expressed_from_ratio": 2.0, "weak_from_ratio": 1.0}
    read = {rule: system_rasters(tmp_path / rule, EPSG, ["porphyry"])["porphyry"] for rule in runs}
    assert (read["any_group"].coverage, read["testable"].coverage) == ("observed", "testable")
    assert read["testable"].run_share == pytest.approx(read["any_group"].run_share * factor)
    observed = mineral_system_levels(east, {"porphyry": read["any_group"]}, cuts)["porphyry"]
    untested = mineral_system_levels(east, {"porphyry": read["testable"]}, cuts)["porphyry"]
    assert observed.levels == ("not_expressed",)
    assert untested.levels is None and "0 testable cells" in untested.reason
    # The rule changes the label only: a mineral-system level is set aside from every score
    # (evidence_contract.SATELLITE_SET_ASIDE), and an untested one is not observed, so neither
    # is scored.
    assert (observed.status, untested.status) == ("set aside", "not observed")
    assert not observed.scored and not untested.scored
    assert (tmp_path / "testable" / new["support_states"]["support_state_path"]).exists()


def test_one_observed_three_dependent_and_three_distinct_responses_are_three_support_states():
    """SAT-02 (review of 16 December 2026): a system that needs three groups, on three strips
    of ground. West, one of its groups is observed: it is observed (any group) but not
    observable. Middle, all three are observed but read one feature of one acquisition, so they
    count once: observable, not testable. East, three distinct features: testable, the only
    ground where its absence could tell against it. The support raster keeps the three apart,
    and the shares agree with it."""

    from mining_pipeline.core.remote_sensing.mineral_inputs import Grid

    shape = (4, 9)
    strips = [np.zeros(shape, bool) for _ in range(3)]
    for index, strip in enumerate(strips):
        strip[:, 3 * index : 3 * index + 3] = True
    west, middle, east = strips
    nothing = np.zeros(shape, bool)

    def group(*readings):
        return GroupMap.of(
            shape, [Reading((feature,), [seen], [nothing]) for feature, seen in readings]
        )

    maps = {
        "g1": group(("f1", west | middle | east)),
        "g2": group(("f1", middle), ("f2", east)),
        "g3": group(("f1", middle), ("f3", east)),
    }
    system = ms.System(
        label="Three-group system", groups=["g1", "g2", "g3"], minimum_groups=3,
        minimum_groups_basis="test", basis="test",
    )  # fmt: skip
    grid = Grid(None, from_origin(0, 4, 1, 1), 9, 4, np.ones(shape, bool))
    raster, observable = mineral_support.system_support(system, maps, grid)
    capacity, states = mineral_support.support_states(system, maps, grid, observable)
    state = mineral_support.support_state(system, capacity, observable)

    assert (state[west] == 1).all() and (state[middle] == 2).all() and (state[east] == 3).all()
    assert (capacity[middle] == 1).all() and (capacity[east] == 3).all()
    assert states["any_group_observed"] == 1.0
    assert states["groups_observable"] == pytest.approx(6 / 9, abs=1e-4)
    assert states["testable"] == pytest.approx(3 / 9, abs=1e-4)
    # Nothing is anomalous: the method of record counts all three strips as observed ground
    # without the system; counted over testable cells only the east strip is.
    assert (raster != 255).all()
    assert mineral_support.covered_cells(system, raster, capacity, "testable").sum() == east.sum()
    assert mineral_support.covered_cells(system, raster, capacity, "any_group").sum() == state.size


def test_a_system_no_cell_can_show_is_untested_and_leaves_the_adjusted_family(tmp_path):
    """With no shortwave-infrared index anywhere, porphyry's three groups can be met nowhere,
    while the iron-formation system's ferric and silica groups meet over the block. The method
    of record still tests porphyry, at a coverage of nought, and counts its p-value among those
    the false-discovery adjustment is made over; counted over testable cells porphyry is not
    tested, says why, and leaves the family, so the iron-formation system is adjusted over one
    test instead of two (filtering on a property of the survey, not of the result: Bourgon et
    al. 2010). Its own coverage, null and p-value do not move."""

    from rasterio import open as open_raster
    from scipy.stats import false_discovery_control

    from tests.test_mineral_systems import EPSG, _scene

    products = _scene(tmp_path)
    for product in products:
        swir, quartz = product.key.startswith("SWIR_"), product.key == "TIR_Quartz_Index"
        if swir or quartz:
            with open_raster(product.path) as source:
                values, transform = source.read(1), source.transform
            if swir:
                values[:] = np.nan
            else:
                values[20:35, 20:35] = 3.0
            write_raster(product.path, values, crs=EPSG, transform=transform, nodata=np.nan)
    library = ms.load_library(LIBRARY)
    library = library.model_copy(update={"null": library.null.model_copy(update={"draws": 99})})
    records = {}
    for rule in ("any_group", "testable"):
        summary = ms.map_mineral_systems(
            _spec(systems=["porphyry", "bif"], system_coverage=rule), library, _area(),
            products, tmp_path / rule, read_vector=None,
        )  # fmt: skip
        records[rule] = {name: s["coverage"] for name, s in summary["systems"].items()}
    before, after = records["any_group"], records["testable"]
    assert before["porphyry"]["coverage"] == 0.0 and before["porphyry"]["p_value"] == 1.0
    assert after["porphyry"]["coverage"] is None and after["porphyry"]["p_value"] is None
    assert after["porphyry"]["not_tested"] == null.NOT_TESTABLE
    assert after["porphyry"]["p_value_adjusted"] is None
    bif_before, bif_after = before["bif"], after["bif"]
    for key in ("coverage", "null_median", "null_p95", "p_value", "null_percentile"):
        assert bif_after[key] == bif_before[key], key
    assert bif_before["p_value"] < 0.5
    assert bif_after["p_value_adjusted"] == bif_after["p_value"]
    family = [bif_before["p_value"], before["porphyry"]["p_value"]]
    assert bif_before["p_value_adjusted"] == pytest.approx(false_discovery_control(family)[0])
    assert bif_before["p_value_adjusted"] > bif_after["p_value_adjusted"]
