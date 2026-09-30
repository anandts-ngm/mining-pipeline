"""The GemPy geological model: units from the map, contacts and orientations, drill check, products."""

from __future__ import annotations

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
    assert units[1].age_ma == 170.0 and units[2].age_ma == 385.0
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
        assert dataset.crs.to_epsg() == EPSG and dataset.count == 3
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


def test_products_read_the_model(built):
    import geopandas as gpd
    from shapely.geometry import Point

    from mining_pipeline.products import magnetic_atlas_qc as qc
    from mining_pipeline.products import magnetic_followup, pdf_map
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
    columns = list(tagged.columns)
    assert columns.index("modelled_unit_target") == columns.index("priority") - 1
    notes = magnetic_followup._geomodel_notes(tagged)
    assert notes and notes[0].startswith(
        "scout hole MSC-01: the geological model puts the collar in γπJ"
    )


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
