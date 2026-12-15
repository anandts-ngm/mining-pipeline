"""The GemPy geological model: units from the map, contacts and orientations, drill check, products."""

from __future__ import annotations

import math
import re

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.geology import geological_model as gm
from mining_pipeline.core.geology.cover_thickness import bracket_states, cover_model

EPSG = 32649
BLOCK = (600_000.0, 5_000_000.0, 601_200.0, 5_001_200.0)


def _geology():
    import geopandas as gpd
    from shapely.geometry import Point, box

    frame_box = box(BLOCK[0] - 600, BLOCK[1] - 600, BLOCK[2] + 600, BLOCK[3] + 600)
    intrusion = Point(600_600.0, 5_000_600.0).buffer(260.0)
    cover = box(BLOCK[0] - 600, 5_000_950.0, BLOCK[2] + 600, BLOCK[3] + 600).difference(intrusion)
    sediments = frame_box.difference(intrusion).difference(cover)
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "Индекс": ["Q₄", "γπJ", "D₂"],
            "age_value": ["Quaternary", "Jurassic", "Middle Devonian"],
            "utga_description": [
                "Q₄ — Дөрөвдөгчийн хурдас",
                "γπJ — Юрагийн настай интрузив бүрдэл",
                "D₂ — Дунд девоны хурдас",
            ],
            "lithology_description": ["Элс, хайрга", "Сиенит, боржин-порфир", "Занар, элсэн чулуу"],
        },
        geometry=[cover, intrusion, sediments],
        crs=f"EPSG:{EPSG}",
    )


def _terrain(e, n):
    return np.full(len(np.asarray(e)), 900.0)


class _Historical:
    def __init__(self):
        import geopandas as gpd
        from shapely.geometry import Point

        self.collars = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {
                "hole_id": ["DH-1", "DH-2", "DH-3"],
                "label": ["C1", "C2", "C3"],
                "easting": [600_600.0, 600_200.0, 600_900.0],
                "northing": [5_000_600.0, 5_001_050.0, 5_001_050.0],
                "elevation_m": [900.0, 900.0, 900.0],
            },
            geometry=[
                Point(600_600.0, 5_000_600.0),
                Point(600_200.0, 5_001_050.0),
                Point(600_900.0, 5_001_050.0),
            ],
            crs=f"EPSG:{EPSG}",
        )
        self.lithology = pd.DataFrame(
            {
                "hole_id": ["DH-1", "DH-1", "DH-2", "DH-2", "DH-3", "DH-3"],
                "from_m": [0.0, 3.0, 0.0, 18.0, 0.0, 12.0],
                "to_m": [3.0, 120.0, 18.0, 80.0, 12.0, 60.0],
                "description": [
                    "Почвенно-растительный слой",
                    "Трещиноватые гранодиорит-порфиры розовато-серого цвета",
                    "Глинисто-щебнистые отложения",
                    "Песчаники серые, алевролиты",
                    "Делювиально-элювийн тунамал давхарга",
                    "Сиенит-порфир красноватого цвета",  # intrusive under cover where the map says sediments
                ],
            }
        )


def test_units_contacts_orientations_and_logs_are_classified():
    units, polygons = gm.prepare_units(
        _geology(), (BLOCK[0] - 300, BLOCK[1] - 300, BLOCK[2] + 300, BLOCK[3] + 300)
    )
    assert [u.code for u in units] == ["Q₄", "γπJ", "D₂"]  # youngest first, basement last
    assert [u.kind for u in units] == ["cover", "intrusive", "sediment"]
    assert [u.key for u in units] == ["Q4", "gpJ", "D2"]
    # Ages are the chart intervals the legend names, not a representative point age.
    assert units[1].age_interval_ma == (143.1, 201.4)
    assert units[2].age_interval_ma == (382.31, 393.47)
    assert units[2].age_term == "Middle Devonian" and units[2].age_source == "Middle Devonian"
    contacts = gm.sample_contacts(units, polygons, _terrain)
    # The cover is a thickness layer and the basement has no surface: only the intrusion has one.
    assert set(contacts["unit"]) == {"γπJ"}
    hard = contacts[contacts["nugget"] <= 1e-5]
    assert (hard["elevation_m"] == 900.0).all() and len(hard) >= 10
    assert (contacts[contacts["unit"] == "γπJ"]["basis"].str.contains("D₂|soft", regex=True)).all()
    orientations = gm.derive_orientations(units, polygons, contacts)
    cover = orientations[orientations["unit"] == "Q₄"]
    intrusive = orientations[orientations["unit"] == "γπJ"]
    assert not len(cover)  # no implicit surface for the cover, so no orientation either
    assert len(intrusive) >= 1 and intrusive["dip_deg"].between(79.0, 81.0).all()
    # Poles of the intrusive contact point into the body: towards its centre.
    for row in intrusive.to_dict("records"):
        to_centre = np.array([600_600.0 - row["easting"], 5_000_600.0 - row["northing"]])
        assert np.dot(to_centre, [row["pole_x"], row["pole_y"]]) > 0
    assert gm.classify_log("Выветрелые гранодиориты") == "intrusive"
    assert gm.classify_log("Глинисто-щебнистые отложения") == "cover"
    assert gm.classify_log("Песчаники и алевролиты") == "sediment"
    assert gm.classify_log("Гүний хил ойролцоо тооцов") == "unknown"
    assert (
        gm.classify_unit("P₁gd", "Лав, туф, туфлав бүхий липарит; Газар формац", "Early Permian")
        == "volcanic"
    )
    assert gm.classify_unit("γT", "Биотит агуулсан саарал боржин", "Triassic") == "intrusive"
    # Sediments named before the tuffs: a sedimentary unit with volcanics, not a volcanic one.
    assert (
        gm.classify_unit(
            "D₂",
            "Занар, элсэн чулуу, алевролит, хөвөрөөр туф-элсэн чулуу; туф, лав",
            "Middle Devonian",
        )
        == "sediment"
    )
    summary = gm.hole_summary(_Historical().lithology[lambda f: f["hole_id"] == "DH-2"])
    assert summary == {
        "cover_thickness_m": 18.0,
        "bedrock_class": "sediment",
        "bedrock_from_m": 18.0,
        "cover_contact": "logged",
        "cover_min_m": 18.0,
        "cover_max_m": 18.0,
    }


def _three_units(codes, ages):
    import geopandas as gpd
    from shapely.geometry import box

    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"Индекс": list(codes), "age_value": list(ages)},
        geometry=[
            box(BLOCK[0] + 400 * i, BLOCK[1], BLOCK[0] + 400 * (i + 1), BLOCK[3])
            for i in range(len(codes))
        ],
        crs=f"EPSG:{EPSG}",
    )


def test_lower_case_q_is_quartz_not_quaternary_and_dykes_are_intrusive():
    assert gm.classify_unit("qπJ", "Кварцевые порфиры") != "cover"
    assert gm.classify_unit("Q_IV", "Пески") == "cover"
    assert gm.classify_unit("δπJ [?]", "Лампрофиры") == "intrusive"
    assert gm.classify_unit("δπJ", "Диоритовые порфириты") == "intrusive"


def test_precambrian_is_not_read_as_cambrian():
    """GEOL-03: "cambrian" sits inside "precambrian" and "докембрий"; neither is Cambrian."""

    units, _ = gm.prepare_units(
        _three_units(["A", "B", "C"], ["Precambrian", "Cambrian", "Докембрий"]), BLOCK
    )
    assert units[0].code == "B"  # the only Cambrian unit is the youngest of the three
    by_code = {unit.code: unit for unit in units}
    assert by_code["B"].age_interval_ma == (486.85, 538.8)
    assert by_code["A"].age_interval_ma == by_code["C"].age_interval_ma == (538.8, 4567.0)
    assert by_code["A"].age_term == "Precambrian" and by_code["A"].age_source == "Precambrian"
    assert by_code["C"].age_source == "Докембрий"


def test_distinct_unit_codes_get_distinct_stable_keys():
    """GEOL-04: punctuation, subscripts and case must not merge two units into one key."""

    codes = ["J₂-₃", "J2-3", "J23", "D2", "d2", "γπJ"]
    frame = _three_units(codes, ["Jurassic"] * 3 + ["Devonian"] * 2 + ["Jurassic"])
    units, _ = gm.prepare_units(frame, (BLOCK[0], BLOCK[1], BLOCK[0] + 2400, BLOCK[3]))
    keys = {unit.code: unit.key for unit in units}
    assert len(keys) == len(codes)
    # Output files are named by key and the deployment file system ignores case.
    assert len({key.casefold() for key in keys.values()}) == len(codes)
    assert all(re.fullmatch(r"[A-Za-z0-9_]+", key) for key in keys.values())
    # A code whose slug is unique keeps its readable key.
    assert keys["γπJ"] == "gpJ"
    # The map is a property of the codes, not of the order the polygons arrive in.
    shuffled, _ = gm.prepare_units(
        frame.iloc[::-1], (BLOCK[0], BLOCK[1], BLOCK[0] + 2400, BLOCK[3])
    )
    assert {unit.code: unit.key for unit in shuffled} == keys


def test_canonically_equivalent_codes_are_one_unit():
    """GEOL-04: the same code typed composed and decomposed is one unit, not a key collision."""

    composed, decomposed = "Pé", "Pé"
    units, polygons = gm.prepare_units(
        _three_units([composed, decomposed, "D2"], ["Permian", "Permian", "Devonian"]),
        (BLOCK[0], BLOCK[1], BLOCK[0] + 1200, BLOCK[3]),
    )
    assert [unit.code for unit in units] == [composed, "D2"]
    assert len(polygons) == 2


def _cover_case(pins, *, cell=10.0, half=1500.0):
    """A cover sheet much wider than the influence radius, so the baseline is flat inside it."""

    import geopandas as gpd
    from shapely.geometry import box

    centre = (600_000.0, 5_000_000.0)
    unit = gm.UnitSpec(code="Q", key="Q", name="Q", kind="cover", age_ma=1.0, colour=(1, 1, 0))
    polygons = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"code": ["Q"]},
        geometry=[box(centre[0] - half, centre[1] - half, centre[0] + half, centre[1] + half)],
        crs=f"EPSG:{EPSG}",
    )
    axis = centre[0] - 600.0 + cell * np.arange(int(1200 / cell) + 1)
    xx, yy = np.meshgrid(axis, centre[1] - 600.0 + cell * np.arange(int(1200 / cell) + 1))
    summary = pd.DataFrame(
        [
            {
                "hole_id": f"H{i}",
                "label": f"H{i}",
                "easting": centre[0] + dx,
                "northing": centre[1] + dy,
                "ground_m": 900.0,
                "cover_thickness_m": logged,
                "bedrock_class": "sediment",
                "bedrock_from_m": logged,
            }
            for i, (dx, dy, logged) in enumerate(pins)
        ]
    )
    return (unit,), polygons, summary, xx, yy, centre


def test_one_hole_pulls_the_cover_continuously_back_to_the_baseline():
    """GEOL-S02: one pin honours its log and fades to the baseline with no step at the radius."""

    settings = gm.ModelSettings()
    units, polygons, summary, xx, yy, centre = _cover_case([(0.0, 0.0, 5.0)])
    cover = cover_model(units, polygons, summary, settings)
    thickness = cover.thickness_at(xx.ravel(), yy.ravel()).reshape(xx.shape)
    row = thickness[xx.shape[0] // 2]
    radius = np.abs(xx[xx.shape[0] // 2] - centre[0])
    assert row[np.argmin(radius)] == pytest.approx(5.0)
    assert np.allclose(row[radius >= settings.log_influence_m], settings.cover_thickness_m)
    # Continuous: between neighbouring 10 m cells the cover never jumps by a metre, and it
    # rises monotonically from the hole to the baseline.
    assert np.abs(np.diff(row)).max() < 1.0
    east = row[radius.argmin() :]
    assert (np.diff(east) >= -1e-9).all()


def test_several_holes_are_each_honoured_without_going_negative():
    settings = gm.ModelSettings()
    pins = [(0.0, 0.0, 2.0), (120.0, 0.0, 20.0), (0.0, 150.0, 0.0), (-90.0, -60.0, 8.0)]
    units, polygons, summary, xx, yy, centre = _cover_case(pins)
    cover = cover_model(units, polygons, summary, settings)
    thickness = cover.thickness_at(xx.ravel(), yy.ravel()).reshape(xx.shape)
    for dx, dy, logged in pins:
        iy = int(np.argmin(np.abs(yy[:, 0] - (centre[1] + dy))))
        ix = int(np.argmin(np.abs(xx[0] - (centre[0] + dx))))
        assert thickness[iy, ix] == pytest.approx(logged, abs=1e-6)
    assert thickness.min() >= 0.0
    assert np.abs(np.diff(thickness, axis=1)).max() < 3.0
    assert np.abs(np.diff(thickness, axis=0)).max() < 3.0


def test_the_held_out_cover_at_a_hole_does_not_use_that_hole():
    """A hole is checked against the model built without it, not against its own pin."""

    settings = gm.ModelSettings()
    units, polygons, summary, xx, yy, _centre = _cover_case([(0.0, 0.0, 4.0), (900.0, 0.0, 30.0)])
    cover = cover_model(units, polygons, summary, settings)
    with_holes = cover.thickness_at(summary["easting"], summary["northing"])
    held_out = cover.held_out_at_pins()
    np.testing.assert_allclose(with_holes, [4.0, 30.0])
    # The two holes are farther apart than the influence radius: without its own log each hole
    # sees only the baseline.
    np.testing.assert_allclose(held_out, [settings.cover_thickness_m] * 2)
    support = cover.support_at(summary["easting"] + 0.0, summary["northing"])
    np.testing.assert_allclose(support, [1.0, 1.0])
    assert (
        cover.support_at([summary["easting"].iloc[0] + 400.0], [summary["northing"].iloc[0]])[0]
        == 0.0
    )


def test_a_mapped_intrusion_persists_and_dips_outward_at_depth(tmp_path):
    """Synthetic known geometry: a 260 m plug whose contacts are assumed to dip 70 deg outward.

    GemPy's gradient points into the younger side, so a gradient that also pointed up tilted
    every intrusive contact inward and closed the plug into a bowl about 240 m down. The model
    must keep the plug to its base and never narrow it; it need not reproduce the cone exactly,
    because an implicit field honours the assumed dip near its data and goes vertical far from it.
    """

    import geopandas as gpd
    from shapely.geometry import Point, box

    pytest.importorskip("gempy")
    plug = Point(600_600.0, 5_000_600.0).buffer(260.0, 64)
    frame_box = box(BLOCK[0] - 600, BLOCK[1] - 600, BLOCK[2] + 600, BLOCK[3] + 600)
    geology = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "Индекс": ["γJ", "D₂"],
            "age_value": ["Jurassic", "Middle Devonian"],
            "utga_description": ["Боржин интрузив", "Занар, элсэн чулуу"],
        },
        geometry=[plug, frame_box.difference(plug)],
        crs=f"EPSG:{EPSG}",
    )
    model = gm.build_geological_model(
        geology,
        tmp_path,
        data_prefix="Plug",
        target_epsg=EPSG,
        extent_xy=BLOCK,
        terrain_of=_terrain,
        settings=gm.ModelSettings(
            cell_m=50.0,
            margin_m=200.0,
            depth_m=400.0,
            contact_spacing_m=40.0,
            orientation_spacing_m=80.0,
            intrusive_dip_deg=70.0,
            scenarios=False,
        ),
    )
    assert model is not None
    loaded = gm.load_geological_model(tmp_path, "Plug")
    assert loaded is not None
    voxels = gm.unit_grid_of(loaded)
    assert voxels is not None
    grid, origin, cell = voxels
    intrusive = next(i for i, unit in enumerate(model.units) if unit.kind == "intrusive")
    row = int((5_000_600.0 - origin[1]) // cell)
    below = [iz for iz in range(grid.shape[0]) if origin[2] + (iz + 0.5) * cell < 900.0]
    widths = [int((grid[iz, row] == intrusive).sum()) * cell for iz in below]
    top, base = widths[-1], widths[0]
    assert min(widths) > 0, f"the plug pinches out at depth: {widths}"
    assert base >= top >= 400.0
    poles = model.orientations[model.orientations["unit"] == "γJ"]
    assert poles["dip_deg"].between(69.9, 70.1).all()
    for row_ in poles.to_dict("records"):
        outward = np.array([row_["easting"] - 600_600.0, row_["northing"] - 5_000_600.0])
        azimuth = np.radians(row_["dip_azimuth_deg"])
        assert np.dot(outward, [np.sin(azimuth), np.cos(azimuth)]) > 0


def test_a_solve_writes_nothing_to_gempys_shared_weight_cache(tmp_path, monkeypatch):
    """Concurrent processes shared GemPy's weight files under the temp folder and collided."""

    import tempfile

    import geopandas as gpd
    from shapely.geometry import box

    pytest.importorskip("gempy")
    shared = tmp_path / "temp"
    shared.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(shared))
    west, east = (
        box(BLOCK[0] - 600, BLOCK[1] - 600, 600_600.0, BLOCK[3] + 600),
        box(600_600.0, BLOCK[1] - 600, BLOCK[2] + 600, BLOCK[3] + 600),
    )
    geology = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "Индекс": ["γJ", "D₂"],
            "age_value": ["Jurassic", "Middle Devonian"],
            "utga_description": ["Боржин интрузив", "Занар, элсэн чулуу"],
        },
        geometry=[west, east],
        crs=f"EPSG:{EPSG}",
    )
    model = gm.build_geological_model(
        geology,
        tmp_path / "out",
        data_prefix="Cache",
        target_epsg=EPSG,
        extent_xy=BLOCK,
        terrain_of=_terrain,
        settings=gm.ModelSettings(
            cell_m=100.0, margin_m=200.0, depth_m=300.0, contact_spacing_m=80.0, scenarios=False
        ),
    )
    assert model is not None
    assert not list(shared.rglob("*.pkl"))
    assert not (shared / "gempy_cache").exists()


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    pytest.importorskip("gempy")
    out = tmp_path_factory.mktemp("geomodel") / "deliverables"
    model = gm.build_geological_model(
        _geology(),
        out,
        data_prefix="XV_Test",
        target_epsg=EPSG,
        extent_xy=BLOCK,
        terrain_of=_terrain,
        historical=_Historical(),
        settings=gm.ModelSettings(
            cell_m=50.0,
            margin_m=200.0,
            depth_m=300.0,
            contact_spacing_m=80.0,
            orientation_spacing_m=320.0,
        ),
    )
    return model, out


def test_model_fills_the_block_and_checks_the_holes(built):
    import rasterio

    from mining_pipeline.core.spatial import vector_io

    model, out = built
    assert model is not None and [u.code for u in model.units] == ["Q₄", "γπJ", "D₂"]
    manifest = model.manifest
    assert manifest["resolution"]["cell_m"] == 50.0 and manifest["contact_points"] >= 20
    assert manifest["contact_points_from_logs"] == 3 and manifest["orientations"] >= 2
    check = model.drill_check.set_index("label")
    # The hole in the mapped intrusion agrees; the one on the cover over sediments agrees; the
    # syenite under cover where the map says sediments is the disagreement the sheet must show.
    assert (
        check.loc["C1", "agreement"] == "AGREES" and check.loc["C1", "modelled_kind"] == "intrusive"
    )
    assert (
        check.loc["C2", "agreement"] == "AGREES" and check.loc["C2", "modelled_kind"] == "sediment"
    )
    assert check.loc["C3", "logged_bedrock"] == "intrusive"
    assert manifest["drill_check"]["holes"] == 3
    with rasterio.open(model.bedrock) as dataset:
        unit_index = dataset.read(1)
        thickness = dataset.read(2)
        support = dataset.read(4)
        assert dataset.crs.to_epsg() == EPSG and dataset.count == 5
        assert (dataset.read(5) == 1).all()  # this fixture supplies finite terrain everywhere
        assert "hole support" in dataset.descriptions[3]
    # The cover is pinned only near logged holes; far from all of them it is the baseline.
    assert support.max() > 0.5 and support.min() == 0.0
    assert set(np.unique(unit_index[unit_index >= 0])) <= {1, 2}  # bedrock is never the cover
    # Under the mapped intrusion the bedrock is the intrusion; the cover has a thickness there.
    assert unit_index[unit_index.shape[0] // 2, unit_index.shape[1] // 2] == 1
    assert np.nanmax(thickness[thickness > 0]) > 5.0
    assert set(vector_io.layer_names(model.geopackage)) >= {
        gm.CONTACT_LAYER,
        gm.ORIENTATION_LAYER,
        gm.UNIT_TABLE,
        gm.DRILL_CHECK_TABLE,
        gm.SURFACE_LAYER,
    }
    assert model.voxels is not None and model.voxels.is_file()
    assert {key for key, _p in model.surfaces} >= {"gpJ"}
    loaded = gm.load_geological_model(out, "XV_Test")
    assert loaded is not None and [u.key for u in loaded.units] == ["Q4", "gpJ", "D2"]
    voxels = gm.unit_grid_of(loaded)
    assert voxels is not None
    grid, origin, cell = voxels

    def unit_code(easting, northing, elevation):
        column = int((easting - origin[0]) // cell)
        row = int((northing - origin[1]) // cell)
        layer = int((elevation - origin[2]) // cell)
        return loaded.units[int(grid[layer, row, column])].code

    assert unit_code(600_600.0, 5_000_600.0, 800.0) == "γπJ"
    assert unit_code(600_150.0, 5_000_150.0, 800.0) == "D₂"
    assert gm.load_geological_model(out, "nobody") is None


def test_model_records_its_assumptions_and_their_sensitivity(built):
    """GEOL-S01: every assumption is named per unit, and the block is rebuilt under alternatives."""

    import pyvista as pv

    model, _out = built
    manifest = model.manifest
    rows = {row["code"]: row for row in manifest["units"]}
    intrusion, basement, cover = rows["γπJ"], rows["D₂"], rows["Q₄"]
    assert intrusion["age_source"] == "Jurassic" and intrusion["age_term"] == "Jurassic"
    assert (intrusion["age_younger_ma"], intrusion["age_older_ma"]) == (143.1, 201.4)
    assert (
        "outward" in intrusion["orientation_basis"] and "assumed" in intrusion["orientation_basis"]
    )
    assert "erodes" in intrusion["relation_basis"] and intrusion["reach_m"] >= 500.0
    assert basement["reach_m"] is None and "basement" in basement["relation_basis"]
    assert cover["orientation_basis"].startswith("none")
    for row in manifest["units"]:
        assert row["stack_basis"]

    # The stack has an intrusion but no stratified surface, and its ages do not overlap: dips,
    # contact position, reach and cover are tried; unconformity and order are not.
    ids = [scenario["id"] for scenario in manifest["scenarios"]]
    assert ids == [
        "intrusive dip 65",
        "intrusive dip 90",
        "contacts moved",
        "reach x0.5",
        "reach x2",
        "cover x0.5",
        "cover x2",
    ]
    for scenario in manifest["scenarios"]:
        assert 0.0 <= scenario["changed_cell_fraction"] <= 1.0
        assert scenario["gempy_run"] == (not scenario["id"].startswith(("reach", "cover")))
    # Halving the cover moves the bedrock map; doubling the reach cannot shrink any unit.
    by_id = {scenario["id"]: scenario for scenario in manifest["scenarios"]}
    assert by_id["cover x2"]["bedrock_map_changed_fraction"] >= 0.0
    stability = manifest["stability"]
    assert stability["count"] == len(ids)
    assert 0.0 < stability["cells_same_in_every_scenario_fraction"] <= 1.0
    assert "not a probability" in stability["basis"]
    assert set(stability["per_unit_stable_fraction"]) == {"Q4", "gpJ", "D2"}

    grid = pv.read(model.voxels)
    for scenario in manifest["scenarios"]:
        assert scenario["field"] in grid.cell_data
    agreement = np.asarray(grid.cell_data["scenario_agreement"])
    assert agreement.min() >= 0.0 and agreement.max() == pytest.approx(1.0)

    # Holes are checked against the cover the other holes predict: these three are farther
    # apart than the influence radius, so each held-out cover is the baseline at the hole.
    check = model.drill_check.set_index("label")
    assert check.loc["C1", "held_out_cover_m"] == pytest.approx(0.0)
    assert check.loc["C2", "held_out_cover_m"] == pytest.approx(15.0)
    assert check.loc["C3", "held_out_cover_m"] == pytest.approx(15.0)
    assert set(check["scenarios"]) == {len(ids)}
    assert manifest["drill_check"]["held_out_agree"] <= manifest["drill_check"]["holes"]
    assert manifest["cover_model"]["held_out"]["holes"] == 3
    assert "7 alternative-assumption models were computed" in manifest["caveat"]
    assert "3 logged holes were compared" in manifest["caveat"]
    assert "3 qualified held-out cover predictions were evaluated" in manifest["caveat"]
    reloaded = gm.load_geological_model(_out, "XV_Test")
    assert reloaded is not None and reloaded.units[1].age_interval_ma == (143.1, 201.4)


def test_overlapping_or_unknown_ages_leave_the_order_to_a_scenario():
    def unit(code, kind, interval):
        return gm.UnitSpec(
            code=code,
            key=code,
            name=code,
            kind=kind,
            age_ma=0.0,
            colour=(0, 0, 0),
            age_interval_ma=interval,
        )

    stack = (
        unit("J3K1", "volcanic", (100.5, 161.5)),
        unit("gJ", "intrusive", (145.0, 201.4)),  # overlaps the volcanics above
        unit("gX", "intrusive", None),  # age unknown
        unit("D2", "sediment", (382.7, 393.3)),
    )
    scenarios = gm.assumption_scenarios(stack, gm.ModelSettings())
    orders = [s.order for s in scenarios if s.order is not None]
    assert orders == [
        ("gJ", "J3K1", "gX", "D2"),
        ("J3K1", "gX", "gJ", "D2"),
        ("J3K1", "gJ", "D2", "gX"),
    ]
    assert any(s.id.startswith("unconformity") for s in scenarios)
    capped = gm.assumption_scenarios(stack, gm.ModelSettings(max_order_scenarios=0))
    assert all(s.order is None for s in capped)


def test_joint_scenarios_sample_complete_assumption_sets_stratified_and_reproducibly():
    def unit(code, kind, interval):
        return gm.UnitSpec(
            code=code,
            key=code,
            name=code,
            kind=kind,
            age_ma=0.0,
            colour=(0, 0, 0),
            age_interval_ma=interval,
        )

    stack = (
        unit("J3K1", "volcanic", (100.5, 161.5)),
        unit("gJ", "intrusive", (145.0, 201.4)),
        unit("gX", "intrusive", None),
        unit("D2", "sediment", (382.7, 393.3)),
    )
    settings = gm.ModelSettings(scenario_sampling="joint", scenario_samples=40, scenario_seed=7)
    scenarios = gm.joint_scenarios(stack, settings)
    assert len(scenarios) == 40
    dips = np.array([s.settings.intrusive_dip_deg for s in scenarios])
    # One draw in each fortieth of the dip range: a Latin hypercube, not clustered draws.
    strata = np.floor((dips - 55.0) / (35.0 / 40)).astype(int)
    assert sorted(strata.tolist()) == list(range(40))
    reach = np.array([s.settings.reach_factor for s in scenarios])
    assert reach.min() >= 0.5 and reach.max() <= 2.0
    assert all(s.jitter for s in scenarios)
    assert len({s.jitter_seed for s in scenarios}) == 40
    for scenario in scenarios:
        names = {name for name, _ in scenario.parameters}
        assert names == {
            "intrusive_dip_deg",
            "unconformity_dip_deg",
            "unconformity_dip_azimuth_deg",
            "reach_factor",
            "cover_factor",
            "order_swaps",
        }
        if scenario.order is not None:
            moved = sum(
                a != b for a, b in zip(scenario.order, [u.code for u in stack], strict=True)
            )
            assert moved % 2 == 0 and moved > 0
    assert any(s.order is not None for s in scenarios)
    assert any(s.order is None for s in scenarios)
    again = gm.joint_scenarios(stack, settings)
    assert [s.assumption for s in again] == [s.assumption for s in scenarios]


def test_scenarios_rebuild_when_the_base_folded_a_small_unit_into_the_basement(tmp_path):
    pytest.importorskip("gempy")
    import geopandas as gpd
    from shapely.geometry import box

    geology = _geology()
    # A unit too small to keep a surface: the base folds it, yet its polygon remains mapped.
    speck = box(600_150.0, 5_000_150.0, 600_180.0, 5_000_180.0)
    geology.loc[2, "geometry"] = geology.loc[2, "geometry"].difference(speck)
    extra = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "Индекс": ["D₃"],
            "age_value": ["Late Devonian"],
            "utga_description": ["D₃ — Дээд девоны хурдас"],
            "lithology_description": ["Занар"],
        },
        geometry=[speck],
        crs=geology.crs,
    )
    geology = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        pd.concat([geology, extra], ignore_index=True), crs=geology.crs
    )
    model = gm.build_geological_model(
        geology,
        tmp_path,
        data_prefix="XV_Fold",
        target_epsg=EPSG,
        extent_xy=BLOCK,
        terrain_of=_terrain,
        settings=gm.ModelSettings(
            cell_m=50.0,
            margin_m=200.0,
            depth_m=300.0,
            contact_spacing_m=80.0,
            orientation_spacing_m=320.0,
            scenario_sampling="joint",
            scenario_samples=2,
        ),
    )
    assert model is not None
    assert "D₃" not in [unit.code for unit in model.units]
    assert len(model.manifest["scenarios"]) == 2


def test_jointly_sampled_models_are_built_and_recorded(tmp_path):
    pytest.importorskip("gempy")
    import pyvista as pv

    model = gm.build_geological_model(
        _geology(),
        tmp_path,
        data_prefix="XV_Joint",
        target_epsg=EPSG,
        extent_xy=BLOCK,
        terrain_of=_terrain,
        historical=_Historical(),
        settings=gm.ModelSettings(
            cell_m=50.0,
            margin_m=200.0,
            depth_m=300.0,
            contact_spacing_m=80.0,
            orientation_spacing_m=320.0,
            scenario_sampling="joint",
            scenario_samples=3,
        ),
    )
    assert model is not None
    manifest = model.manifest
    assert manifest["scenario_design"]["sampling"] == "joint"
    assert len(manifest["scenarios"]) == 3
    assert all(s["parameters"]["intrusive_dip_deg"] >= 55.0 for s in manifest["scenarios"])
    assert model.voxels is not None
    grid = pv.read(model.voxels)
    for scenario in manifest["scenarios"]:
        assert scenario["field"] in grid.cell_data


def test_an_unknown_age_stays_unknown_and_its_place_is_labelled_assumed():
    units, _ = gm.prepare_units(
        _three_units(["A", "B"], ["Mapped unit, age not given", "Devonian"]), BLOCK
    )
    by_code = {u.code: u for u in units}
    assert by_code["A"].age_interval_ma is None and not math.isfinite(by_code["A"].age_ma)
    assert "assumed" in by_code["A"].stack_basis and "unknown" in by_code["A"].stack_basis
    assert by_code["A"].age_label == "age unknown"
    assert by_code["B"].age_label == "Devonian, 419.62-358.86 Ma"


def test_products_read_the_model(built):
    import geopandas as gpd
    from shapely.geometry import Point

    from mining_pipeline.products import inversion_figures as qc
    from mining_pipeline.products import magnetics as magnetic_products

    model, out = built
    boundary = gpd.GeoDataFrame(
        geometry=[Point(600_600.0, 5_000_600.0).buffer(800.0)], crs=f"EPSG:{EPSG}"
    )  # ty: ignore[no-matching-overload]
    empty = gpd.GeoDataFrame({"anomaly_id": []}, geometry=[], crs=f"EPSG:{EPSG}")  # ty: ignore[no-matching-overload]
    pages = qc.geomodel_pages(
        model,
        "test | run",
        7,
        extent=BLOCK,
        boundary=boundary,
        lines=empty,
        anomalies=empty,
        context=None,
        epsg=EPSG,
        terrain_of=_terrain,
    )
    assert (
        len(pages) == 2
        and "bedrock under cover" in pages[0].content
        and "cross-sections" in pages[1].content
    )
    assert "Geo0" in pages[1].images and "Geo1" in pages[1].images
    assert (
        qc.geomodel_pages(
            None,
            "s",
            1,
            extent=BLOCK,
            boundary=boundary,
            lines=empty,
            anomalies=empty,
            context=None,
            epsg=EPSG,
            terrain_of=_terrain,
        )
        == []
    )

    layers = magnetic_products._geomodel_qgis_layers(out / "p.qgz", out, "XV_Test")
    names = [layer.name for layer in layers]
    assert (
        "Unit γπJ intrusive surface (3D, GemPy)" in names
        and "Model vs historical log (agreement)" in names
    )
    assert any(name.startswith("Modelled bedrock unit") for name in names)
    assert {layer.group for layer in layers} == {magnetic_products.GEOMODEL_GROUP}
    assert magnetic_products._geomodel_qgis_layers(out / "p.qgz", out / "none", "x") == ()


def test_geological_gis_and_scene_share_full_surface_geometry(tmp_path, monkeypatch):
    import geopandas as gpd
    import pyvista as pv

    original = pv.PolyData.smooth
    monkeypatch.setattr(pv.PolyData, "smooth", lambda self, **kw: original(self, **kw).subdivide(2))
    model = gm.build_geological_model(
        _geology(),
        tmp_path,
        data_prefix="Shared",
        target_epsg=EPSG,
        extent_xy=BLOCK,
        terrain_of=_terrain,
        historical=_Historical(),
        settings=gm.ModelSettings(
            cell_m=50, margin_m=200, depth_m=300, contact_spacing_m=80, orientation_spacing_m=320
        ),
    )
    assert model is not None
    rows = gpd.read_file(model.geopackage, layer=gm.SURFACE_LAYER).set_index("unit_key")
    dense = False
    for key, path in model.surfaces:
        mesh = pv.read(path)
        faces = np.asarray(mesh.faces).reshape(-1, 4)[:, 1:]
        dense |= len(faces) > 4000
        polygons = rows.loc[key].geometry.geoms
        assert len(polygons) == len(faces)
        actual = np.asarray([np.asarray(p.exterior.coords)[:3] for p in polygons])
        np.testing.assert_array_equal(actual, mesh.points[faces])
    assert dense, "The fixture must exercise the former QGIS-only simplification"


def _two_cover_geology(margin_code: str, interior_code: str):
    """Two Quaternary units: one only in the model's margin, one inside the block."""

    import geopandas as gpd
    from shapely.geometry import Point, box

    frame_box = box(BLOCK[0] - 600, BLOCK[1] - 600, BLOCK[2] + 600, BLOCK[3] + 600)
    plug = Point(600_300.0, 5_000_300.0).buffer(220.0, 64)
    margin_cover = box(BLOCK[0] - 190, BLOCK[1] + 100, BLOCK[0] - 10, BLOCK[3] - 100)
    interior_cover = box(600_650.0, 5_000_650.0, 601_050.0, 5_001_050.0)
    sediments = frame_box.difference(plug).difference(margin_cover).difference(interior_cover)
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "Индекс": [margin_code, interior_code, "γJ", "D₂"],
            "age_value": ["Quaternary", "Quaternary", "Jurassic", "Middle Devonian"],
            "utga_description": [
                "Дөрөвдөгчийн хурдас",
                "Дөрөвдөгчийн хурдас",
                "Боржин интрузив",
                "Занар, элсэн чулуу",
            ],
        },
        geometry=[margin_cover, interior_cover, plug, sediments],
        crs=f"EPSG:{EPSG}",
    )


def _cover_thickness(tmp_path, geology, prefix):
    import rasterio

    model = gm.build_geological_model(
        geology,
        tmp_path / prefix,
        data_prefix=prefix,
        target_epsg=EPSG,
        extent_xy=BLOCK,
        terrain_of=_terrain,
        settings=gm.ModelSettings(
            cell_m=50.0,
            margin_m=200.0,
            depth_m=200.0,
            contact_spacing_m=80.0,
            orientation_spacing_m=320.0,
            scenarios=False,
        ),
    )
    assert model is not None
    with rasterio.open(model.bedrock) as dataset:
        thickness = np.flipud(dataset.read(2))
        left, bottom = dataset.bounds.left, dataset.bounds.bottom
        cell = dataset.res[0]
    return model, thickness, left, bottom, cell


def test_every_mapped_cover_unit_contributes_its_thickness(tmp_path):
    """STR-09: the cover model read only the first cover code, so a second mapped Quaternary unit
    was modelled as exposed bedrock. Both cover footprints must carry the mapped-edge taper, the
    result must not depend on which code sorts first, and bedrock stays bare."""

    pytest.importorskip("gempy")
    model, thickness, left, bottom, cell = _cover_thickness(
        tmp_path, _two_cover_geology("Q₁", "Q₂"), "Covers"
    )
    _relabelled, swapped, *_ = _cover_thickness(tmp_path, _two_cover_geology("Q₂", "Q₁"), "Swapped")

    def at(grid, easting, northing):
        return float(grid[int((northing - bottom) // cell), int((easting - left) // cell)])

    # The interior unit's centre is 200 m from its edge: the 15 m assumed thickness.
    assert at(thickness, 600_850.0, 5_000_850.0) == pytest.approx(15.0)
    # The unit confined to the margin is 180 m wide: 90 m from its edge at its centre line.
    assert at(thickness, BLOCK[0] - 100.0, 5_000_600.0) == pytest.approx(15.0, abs=3.0)
    assert at(thickness, 600_300.0, 5_000_300.0) == 0.0  # mapped intrusion: bedrock control
    assert at(thickness, 600_300.0, 5_000_900.0) == 0.0  # mapped sediments: bedrock control
    np.testing.assert_array_equal(thickness, swapped)
    recorded = model.manifest["cover_model"]
    assert sorted(recorded["mapped_cover_units"]) == ["Q₁", "Q₂"]
    assert recorded["written_as_unit"] == model.units[0].code


class _Logs:
    """Collars and logs as ``drill_ensemble.model_drill_logs`` hands them to the model."""

    def __init__(self, holes, intervals):
        import geopandas as gpd

        self.collars = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            pd.DataFrame(holes),
            geometry=gpd.points_from_xy(
                [h["easting"] for h in holes], [h["northing"] for h in holes]
            ),
            crs=f"EPSG:{EPSG}",
        )
        self.lithology = pd.DataFrame(
            intervals, columns=["hole_id", "from_m", "to_m", "description"]
        )


_COVER = "Глинисто-щебнистые отложения"
_GRANITE = "Гранит розовато-серый"
_UNREAD = "Керн не поднят"


def _cover_unit():
    return gm.UnitSpec(code="Q", key="Q", name="Q", kind="cover", age_ma=1.0, colour=(1, 1, 0))


def test_only_a_log_continuous_to_its_first_rock_pins_the_cover():
    """STR-11: a log that starts below the collar, or reaches its first rock through an interval
    it could not classify, brackets the cover base; it does not pin it, least of all at zero."""

    holes = [
        {"hole_id": h, "label": h, "easting": 600_000.0 + 500 * i, "northing": 5_000_000.0}
        for i, h in enumerate(("EXPOSED", "COVERED", "UNLOGGED", "UNREAD", "GAP"))
    ]
    intervals = [
        ("EXPOSED", 0.0, 50.0, _GRANITE),
        ("COVERED", 0.0, 6.0, _COVER),
        ("COVERED", 6.0, 50.0, _GRANITE),
        ("UNLOGGED", 20.0, 50.0, _GRANITE),
        ("UNREAD", 0.0, 20.0, _UNREAD),
        ("UNREAD", 20.0, 50.0, _GRANITE),
        ("GAP", 0.0, 5.0, _COVER),
        ("GAP", 8.0, 50.0, _GRANITE),
    ]
    _rows, summaries = gm.drill_constraints(
        [_cover_unit()], _Logs(holes, intervals), lambda e, n: np.full(len(e), 900.0)
    )
    summary = summaries.set_index("hole_id")
    assert summary.loc["EXPOSED", "cover_contact"] == "logged"
    assert summary.loc["COVERED", "cover_contact"] == "logged"
    for hole, bracket in (("UNLOGGED", (0.0, 20.0)), ("UNREAD", (0.0, 20.0)), ("GAP", (5.0, 8.0))):
        assert summary.loc[hole, "cover_contact"] == "bracketed"
        assert (summary.loc[hole, "cover_min_m"], summary.loc[hole, "cover_max_m"]) == bracket
        # The first rock is still known, so the bedrock check can read the hole.
        assert summary.loc[hole, "bedrock_class"] == "intrusive"
    import geopandas as gpd
    from shapely.geometry import box

    polygons = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"code": ["Q"]}, geometry=[box(598_000, 4_998_000, 605_000, 5_002_000)], crs=f"EPSG:{EPSG}"
    )
    cover = cover_model(
        (_cover_unit(),), polygons, summaries.assign(ground_m=900.0), gm.ModelSettings()
    )
    states = {row["hole_id"]: row["state"] for row in cover.observations}
    assert states["EXPOSED"] == states["COVERED"] == "accepted"
    assert {states[h] for h in ("UNLOGGED", "UNREAD", "GAP")} == {"withheld_bracketed_contact"}
    assert len(cover.pins) == 2
    np.testing.assert_allclose(
        cover.thickness_at([600_000.0, 600_500.0], [5_000_000.0] * 2), [0.0, 6.0], atol=1e-9
    )


def test_an_inclined_hole_pins_the_cover_where_it_meets_the_contact():
    """STR-12: 20 m along a hole 30 degrees below horizontal is 10 m of depth, 17.32 m east of
    the collar; the cover's thickness there is the ground at that point less the contact."""

    holes = [
        {
            "hole_id": "INCLINED",
            "label": "INCLINED",
            "easting": 600_000.0,
            "northing": 5_000_000.0,
            "azimuth_deg": 90.0,
            "dip_deg": 30.0,
        },
        {
            "hole_id": "VERTICAL",
            "label": "VERTICAL",
            "easting": 601_000.0,
            "northing": 5_000_000.0,
            "azimuth_deg": 0.0,
            "dip_deg": 90.0,
        },
    ]
    intervals = [(h, 0.0, 20.0, _COVER) for h in ("INCLINED", "VERTICAL")] + [
        (h, 20.0, 80.0, _GRANITE) for h in ("INCLINED", "VERTICAL")
    ]

    def flat(e, n):
        return np.full(len(np.asarray(e)), 111.0)

    def sloping(e, n):
        return 111.0 + 0.1 * (np.asarray(e, dtype=float) - 600_000.0)

    for terrain, ground_at_contact in ((flat, 111.0), (sloping, 111.0 + 1.7320508075688772)):
        rows, summaries = gm.drill_constraints([_cover_unit()], _Logs(holes, intervals), terrain)
        pin = rows.set_index("hole_id").loc["INCLINED"]
        assert pin["easting"] == pytest.approx(600_000.0 + 20.0 * math.cos(math.radians(30)))
        assert pin["northing"] == pytest.approx(5_000_000.0)
        assert pin["elevation_m"] == pytest.approx(101.0)
        summary = summaries.set_index("hole_id")
        assert summary.loc["INCLINED", "cover_thickness_m"] == pytest.approx(
            ground_at_contact - 101.0
        )
        assert summary.loc["INCLINED", "logged_cover_along_hole_m"] == 20.0
        vertical = summary.loc["VERTICAL"]
        assert vertical["cover_thickness_m"] == pytest.approx(20.0)
        assert vertical["easting"] == 601_000.0
    # A hole whose direction is not supplied is read as vertical, and the record says so.
    undirected = [{k: v for k, v in holes[0].items() if k not in ("azimuth_deg", "dip_deg")}]
    _rows, summaries = gm.drill_constraints(
        [_cover_unit()], _Logs(undirected, intervals[:1] + intervals[2:3]), flat
    )
    assert summaries.loc[0, "cover_thickness_m"] == pytest.approx(20.0)
    assert "vertical assumed" in summaries.loc[0, "trajectory_basis"]


def _known_cover(brackets: str, logs):
    """A flat cover 30 m thick under ground at 900 m, mapped as a cover unit whose assumed
    thickness is 15 m, and its model from ``logs`` (hole, east offset, intervals) of vertical
    holes 0.5 km apart along one line, read under ``brackets``."""

    import geopandas as gpd
    from shapely.geometry import box

    holes = [
        {"hole_id": h, "label": h, "easting": 600_000.0 + dx, "northing": 5_000_000.0}
        | {"azimuth_deg": 0.0, "dip_deg": 90.0}
        for h, dx, _ in logs
    ]
    intervals = [(h, *interval) for h, _, rows in logs for interval in rows]
    settings = gm.ModelSettings(cover_brackets=brackets)
    _rows, summary = gm.drill_constraints(
        [_cover_unit()], _Logs(holes, intervals), lambda e, n: np.full(len(np.asarray(e)), 900.0),
        brackets=brackets,
    )  # fmt: skip
    polygons = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"code": ["Q"]}, geometry=[box(598_000, 4_998_000, 605_000, 5_002_000)], crs=f"EPSG:{EPSG}"
    )
    model = cover_model((_cover_unit(),), polygons, summary, settings)
    return model, {h: 600_000.0 + dx for h, dx, _ in logs}


#: Two holes that place the 30 m base, one beside a hole whose log ends in cover at 25 m (a
#: least thickness 150 m from a pin), and apart from them a log ending in cover at 25 m, one
#: reaching its rock through 22-38 m it could not read, and one starting at 35 m in rock.
_TRUE_COVER_M = 30.0
_LOGS = (
    ("PIN-A", 0.0, [(0.0, 30.0, _COVER), (30.0, 60.0, _GRANITE)]),
    ("PIN-B", 1_000.0, [(0.0, 30.0, _COVER), (30.0, 60.0, _GRANITE)]),
    ("NEAR-PIN", 150.0, [(0.0, 25.0, _COVER)]),
    ("ENDS-IN-COVER", 2_000.0, [(0.0, 25.0, _COVER)]),
    ("UNREAD", 2_500.0, [(0.0, 22.0, _COVER), (22.0, 38.0, _UNREAD), (38.0, 60.0, _GRANITE)]),
    ("STARTS-IN-ROCK", 3_000.0, [(35.0, 60.0, _GRANITE)]),
)


def test_a_censored_cover_honours_every_bracket_and_keeps_every_pin():
    """STR-11, on a cover of known thickness: read as censored constraints, the brackets hold
    the cover at least as thick as the cover a log reached and no thicker than its first rock;
    each pin is still honoured exactly; and where the method of record breaks a bracket, the
    censored cover lies nearer the true 30 m."""

    before, east = _known_cover("withheld", _LOGS)
    after, _ = _known_cover("censored", _LOGS)
    assert before.constraints is before.pins and not len(before.bounds)
    at = {h: (float(before.thickness_at([x], [5e6])[0]), float(after.thickness_at([x], [5e6])[0])) for h, x in east.items()}  # fmt: skip
    for pin in ("PIN-A", "PIN-B"):
        assert at[pin] == pytest.approx((_TRUE_COVER_M, _TRUE_COVER_M), abs=1e-6)
    brackets = {"NEAR-PIN": (25.0, None), "ENDS-IN-COVER": (25.0, None), "UNREAD": (22.0, 38.0)}
    brackets["STARTS-IN-ROCK"] = (None, 35.0)
    tolerance = 1e-5
    for hole, (least, greatest) in brackets.items():
        old, new = at[hole]
        assert least is None or new >= least - tolerance, hole
        assert greatest is None or new <= greatest + tolerance, hole
        broken = (least is not None and old < least) or (greatest is not None and old > greatest)
        if broken:
            assert abs(new - _TRUE_COVER_M) < abs(old - _TRUE_COVER_M), hole
    # The method of record breaks the least thicknesses (15 m of assumed cover, and 17.8 m
    # beside the pin), not the 35 m bound of the log starting in rock.
    assert at["ENDS-IN-COVER"][0] == pytest.approx(15.0) and at["NEAR-PIN"][0] < 25.0
    assert at["STARTS-IN-ROCK"] == pytest.approx((15.0, 15.0))
    states = {row["hole_id"]: row for row in after.observations}
    assert states["UNREAD"]["state"] == "censored_bracket"
    assert states["UNREAD"]["cover_bracket_m"] == [22.0, 38.0]
    assert {row["hole_id"]: row["state"] for row in before.observations}["UNREAD"] == (
        "withheld_bracketed_contact"
    )
    assert all(row["honoured"] for row in bracket_states(after))


def test_a_censored_cover_is_the_method_of_record_where_no_bracket_is_broken():
    """Brackets the method of record already keeps change nothing: the same constraints, so
    the same cover everywhere."""

    logs = (_LOGS[0], _LOGS[1], _LOGS[5])
    before, _ = _known_cover("withheld", logs)
    after, _ = _known_cover("censored", logs)
    assert len(after.bounds) == 1
    np.testing.assert_array_equal(after.constraints, before.pins)
    x = np.linspace(599_000.0, 604_000.0, 501)
    y = np.full(x.shape, 5_000_000.0)
    np.testing.assert_array_equal(after.thickness_at(x, y), before.thickness_at(x, y))
    np.testing.assert_array_equal(after.qualified_at(x, y), before.qualified_at(x, y))


def test_an_inclined_log_brackets_the_cover_where_it_was_logged():
    """A log 60 degrees below horizontal reaching cover to 20 m along the hole and rock from 30
    m bounds the vertical cover at 17.3 m, 10 m from the collar, and at 26.0 m, 15 m from it."""

    holes = [{"hole_id": "I", "label": "I", "easting": 600_000.0, "northing": 5_000_000.0, "azimuth_deg": 90.0, "dip_deg": 60.0}]  # fmt: skip
    intervals = [("I", 0.0, 20.0, _COVER), ("I", 20.0, 30.0, _UNREAD), ("I", 30.0, 60.0, _GRANITE)]
    _rows, summary = gm.drill_constraints(
        [_cover_unit()], _Logs(holes, intervals), lambda e, n: np.full(len(np.asarray(e)), 900.0),
        brackets="censored",
    )  # fmt: skip
    row = summary.iloc[0]
    assert row["cover_floor_m"] == pytest.approx(20.0 * math.sin(math.radians(60)))
    assert row["cover_floor_easting"] == pytest.approx(600_010.0)
    assert row["cover_ceiling_m"] == pytest.approx(30.0 * math.sin(math.radians(60)))
    assert row["easting"] == pytest.approx(600_015.0)
    _rows, plain = gm.drill_constraints(
        [_cover_unit()], _Logs(holes, intervals), lambda e, n: np.full(len(np.asarray(e)), 900.0)
    )
    assert "cover_floor_m" not in plain
    with pytest.raises(ValueError, match="cover_brackets"):
        gm.ModelSettings(cover_brackets="soft")


def test_the_order_of_a_codes_polygons_never_chooses_its_geology():
    """STR-10: one code mapped with three descriptions. Whatever order the polygons arrive in,
    the unit takes the description, age and kind of the variant covering the most ground, and
    every variant is reported with the rows giving it."""

    import itertools
    import json

    import geopandas as gpd
    from shapely.geometry import box

    x0, y0 = BLOCK[0], BLOCK[1]
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "Индекс": ["D₁ul", "D₁ul", "D₁ul", "γ₂C₂b"],
            "age_value": ["Early Devonian"] * 3 + ["Middle Carboniferous"],
            "description": [
                "basalt, andesite, their tuffs, siltstone",
                "siltstone and sandstone",
                "medium-grained granite",
                "leucogranite",
            ],
        },
        geometry=[
            box(x0, y0, x0 + 600, y0 + 1200),
            box(x0 + 600, y0, x0 + 800, y0 + 1200),
            box(x0 + 800, y0, x0 + 900, y0 + 1200),
            box(x0 + 900, y0, x0 + 1200, y0 + 1200),
        ],
        crs=f"EPSG:{EPSG}",
    )
    assert gm.classify_unit("D₁ul", "siltstone and sandstone", "Early Devonian") == "sediment"
    readings = set()
    for order in itertools.permutations(range(4)):
        shuffled = frame.iloc[list(order)]
        # Row labels as a filtered map gives them (numpy integers) must still be recorded.
        shuffled.index = shuffled.index.to_numpy(np.int64)
        units, _ = gm.prepare_units(shuffled, BLOCK)
        unit = next(u for u in units if u.code == "D₁ul")
        readings.add((unit.kind, unit.description, json.dumps(unit.variants)))
    assert len(readings) == 1
    kind, description, variants = readings.pop()
    variants = json.loads(variants)
    assert kind == "volcanic" and description.startswith("basalt")
    assert [(v["kind"], v["area_ha"], v["rows"]) for v in variants] == [
        ("volcanic", 72.0, [0]),
        ("sediment", 24.0, [1]),
        ("intrusive", 12.0, [2]),
    ]
    # A code whose polygons all agree reports no variants.
    assert next(u for u in units if u.code == "γ₂C₂b").variants == ()
