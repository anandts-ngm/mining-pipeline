"""The GemPy geological model: units from the map, contacts and orientations, drill check, products."""

from __future__ import annotations

import math
import re

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.geology import geological_model as gm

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
    assert units[1].age_interval_ma == (145.0, 201.4)
    assert units[2].age_interval_ma == (382.7, 393.3)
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
    assert by_code["B"].age_interval_ma == (485.4, 538.8)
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
    cover = gm.cover_model(units, polygons, summary, settings)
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
    cover = gm.cover_model(units, polygons, summary, settings)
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
    cover = gm.cover_model(units, polygons, summary, settings)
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
    import fiona
    import rasterio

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
    assert set(fiona.listlayers(model.geopackage)) >= {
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
    lookup = gm.unit_lookup(loaded)
    inside, outside = lookup([600_600.0, 600_150.0], [5_000_600.0, 5_000_150.0], [800.0, 800.0])
    assert inside is not None and inside.code == "γπJ"
    assert outside is not None and outside.code == "D₂"
    meshes = gm.scene_meshes(loaded)
    assert any(m["name"].startswith("γπJ") and len(m["vertices"]) > 10 for m in meshes)
    assert gm.load_geological_model(out, "nobody") is None


def test_model_records_its_assumptions_and_their_sensitivity(built):
    """GEOL-S01: every assumption is named per unit, and the block is rebuilt under alternatives."""

    import pyvista as pv

    model, _out = built
    manifest = model.manifest
    rows = {row["code"]: row for row in manifest["units"]}
    intrusion, basement, cover = rows["γπJ"], rows["D₂"], rows["Q₄"]
    assert intrusion["age_source"] == "Jurassic" and intrusion["age_term"] == "Jurassic"
    assert (intrusion["age_younger_ma"], intrusion["age_older_ma"]) == (145.0, 201.4)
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
    assert reloaded is not None and reloaded.units[1].age_interval_ma == (145.0, 201.4)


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
    assert by_code["B"].age_label == "Devonian, 419.2-358.9 Ma"


def test_evidence_stack_counts_only_contacts_every_scenario_keeps(tmp_path):
    """GEOL-S01: a contact that moves under another assumption is not evidence either way."""

    import json

    import pyvista as pv

    from mining_pipeline.core.geology.model_provenance import (
        model_identity,
        output_identity,
        seal_model_manifest,
    )
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid
    from mining_pipeline.core.spatial import vector_io
    from mining_pipeline.engine.workflows.evidence_stack import _geology_layer

    grid = pv.ImageData(dimensions=(5, 2, 3), spacing=(50.0, 50.0, 50.0), origin=(0.0, 0.0, 0.0))
    # Cells run x fastest: four columns, two levels, one row. Base: intrusion in x 0-1; the
    # scenario widens it to x 0-2, so its contact moves one cell east.
    base = np.array([1, 1, 2, 2] * 2)
    moved = np.array([1, 1, 1, 2] * 2)
    grid.cell_data["unit_index"] = base
    grid.cell_data["above_ground"] = np.zeros(8, dtype=np.uint8)
    grid.cell_data["terrain_support"] = np.ones(8, dtype=np.uint8)
    grid.cell_data["geological_support"] = np.ones(8, dtype=np.uint8)
    grid.cell_data["scenario_01_unit_index"] = moved
    grid.cast_to_unstructured_grid().save(tmp_path / "T_Phase11_Geological_Model_v01.vtu")
    meta = {
        "units": [
            {"unit_index": 0, "kind": "cover"},
            {"unit_index": 1, "kind": "intrusive"},
            {"unit_index": 2, "kind": "sediment"},
        ],
        "scenarios": [{"field": "scenario_01_unit_index", "id": "intrusive dip 65"}],
        "caveat": "test",
        "voxels": "T_Phase11_Geological_Model_v01.vtu",
    }
    package = tmp_path / "T_Phase11_Geological_Model_v01.gpkg"
    vector_io.write_attribute_table(pd.DataFrame(meta["units"]), package, gm.UNIT_TABLE)
    meta["provenance"] = model_identity(
        geology=pd.DataFrame(meta["units"]),
        terrain_samples=np.array([[0.0, 0.0, 100.0]]),
        target_epsg=EPSG,
        settings=gm.ModelSettings(scenarios=False),
    )
    meta["output_integrity"] = output_identity([package, tmp_path / meta["voxels"]])
    meta = seal_model_manifest(meta)
    (tmp_path / "T_Phase11_Geological_Model_v01.json").write_text(
        json.dumps(meta), encoding="utf-8"
    )
    voxels = VoxelGrid(origin=(0.0, 0.0, 0.0), cell=50.0, shape=(4, 1, 2))

    layer, below, facts = _geology_layer(tmp_path, voxels, data_prefix="T")
    assert layer is not None and facts is not None

    assert below.all()
    # Base contacts are x 1-2, the scenario's x 2-3: only x 2 is a contact in both, x 0 is
    # a contact in neither, and x 1 and x 3 are where the two disagree.
    assert layer.present[:, 0, 0].tolist() == [False, False, True, False]
    assert layer.support[:, 0, 0].tolist() == [True, False, True, False]
    assert (
        facts["contact_cells_in_every_scenario"] == 2
        and facts["cells_where_scenarios_disagree"] == 4
    )

    meta.pop("scenarios")
    meta = seal_model_manifest(meta)
    (tmp_path / "T_Phase11_Geological_Model_v01.json").write_text(
        json.dumps(meta), encoding="utf-8"
    )
    layer, _below, facts = _geology_layer(tmp_path, voxels, data_prefix="T")
    assert facts is not None
    assert layer is None and facts["decision_use"] == "not_assessed"


def test_the_model_map_sheet_keeps_long_ages_and_notes_on_the_page(built, tmp_path):
    """Real Nergui Undur: "J3K1cc volcanic, Late Jurassic - Early Cretaceous, 161.5-100.5 Ma"
    ran off the legend, and the scenario notes ran down beside the page number."""

    import dataclasses

    import geopandas as gpd
    import pypdfium2
    from shapely.geometry import Point

    from mining_pipeline.products import inversion_figures as qc
    from mining_pipeline.products import pdf_map

    model, _out = built
    long_age = {"age_term": "Late Jurassic - Early Cretaceous", "age_interval_ma": (100.5, 161.5)}
    folded = "unit(s) without enough contact points inside the block, folded into the basement: "
    model = dataclasses.replace(
        model,
        units=tuple(dataclasses.replace(unit, **long_age) for unit in model.units),
        manifest={**model.manifest, "notes": [folded + "Q1-2, J2, K1dz, P1gd"] * 4},
    )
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
    path = pdf_map.write_pdf_document(
        tmp_path / "map.pdf", pages[:1], page_width=qc.PAGE_WIDTH, page_height=qc.PAGE_HEIGHT
    )
    document = pypdfium2.PdfDocument(path)
    try:
        text = document[0].get_textpage()
        glyphs = [
            (index, text.get_charbox(index))
            for index in range(text.count_chars())
            if text.get_text_range(index, 1).strip()
        ]
        found = text.search("Page 7").get_next()
        words = " ".join(text.get_text_range().split())
    finally:
        document.close()
    assert all(left >= 0.0 and right <= qc.PAGE_WIDTH for _i, (left, _b, right, _t) in glyphs)
    assert found is not None
    page_number = set(range(found[0], found[0] + found[1]))
    footer_top = max(box[3] for index, box in glyphs if index in page_number)
    column = [box for index, box in glyphs if box[0] >= qc.LEGEND_X and index not in page_number]
    assert column and all(bottom > footer_top for _l, bottom, _r, _t in column)
    # The north arrow stands at x 778-792, y 485-513 on every map sheet.
    assert all(right < 778.0 or top < 485.0 for _l, _b, right, top in column if _b < 513.0)
    assert "Late Jurassic - Early Cretaceous, 161.5-100.5 Ma" in words
    assert words.count(folded.strip()) == 4


def test_products_read_the_model(built):
    import geopandas as gpd
    from shapely.geometry import Point

    from mining_pipeline.core.interpretation import magnetic_followup
    from mining_pipeline.products import inversion_figures as qc
    from mining_pipeline.products import magnetics as magnetic_products
    from mining_pipeline.products import pdf_map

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
    pdf = pdf_map.write_pdf_document(out / "geo.pdf", pages, page_width=842.0, page_height=595.0)
    assert b"/Count 2" in pdf.read_bytes()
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

    collars = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "drill_hole_id": ["MSC-01"],
            "rl_m": [900.0],
            "aim_depth_m": [100.0],
            "priority": [1],
            "aim_easting": [600_600.0],
            "aim_northing": [5_000_600.0],
            "aim_elevation_m": [800.0],
        },
        geometry=[Point(600_600.0, 5_000_600.0)],
        crs=f"EPSG:{EPSG}",
    )
    tagged = magnetic_followup._with_modelled_units(collars, model)
    assert (
        tagged.iloc[0]["modelled_unit_collar"] == "γπJ"
        and tagged.iloc[0]["modelled_unit_target"] == "γπJ"
    )
    scenarios = len(model.manifest["scenarios"])
    agreeing = tagged.iloc[0]["modelled_unit_target_scenarios"]
    assert agreeing.endswith(f" of {scenarios}") and 0 <= int(agreeing.split()[0]) <= scenarios
    columns = list(tagged.columns)
    assert columns.index("modelled_unit_target") == columns.index("priority") - 2
    notes = magnetic_followup._geomodel_notes(tagged)
    assert notes and notes[0].startswith(
        "scout hole MSC-01: the geological model puts the collar in γπJ"
    )
    assert f"in {agreeing} alternative-assumption models" in notes[0]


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
