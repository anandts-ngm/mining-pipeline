"""Delivered interpretation vectors: discovery, portable copy, scene outlines and project layers."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from mining_pipeline.core.interpretation import delivered_vectors

EPSG = 32649


def _write_anomaly_map(path: Path) -> Path:
    """A digitised contour map the way it arrived: an odd layer name, style codes, provenance."""

    import geopandas as gpd
    from shapely.geometry import LineString, Point, box

    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "anomaly_type": ["Эерэг аномаль", "Сөрөг аномаль", "Тэг утгатай аномаль", None],
            "line_style_code": ["solid", "dashed", "dashdot", None],
            "dZ_nT": [500.0, 100.0, 0.0, None],
            "src_report_no": [3694, 3694, 3694, None],
            "src_year": [1983, 1983, 1983, None],
            "lineage": ["digitised from the 1983 scan"] * 3 + [None],
        },
        geometry=[
            box(1000.0, 1000.0, 1400.0, 1300.0).buffer(0.0),
            box(2000.0, 2000.0, 2300.0, 2200.0),
            box(1500.0, 500.0, 1600.0, 600.0),
            box(9000.0, 9000.0, 9100.0, 9100.0),  # far outside the scene frame
        ],
        crs=f"EPSG:{EPSG}",
    )
    frame.to_file(path, layer="hesegUul_magnetic_anomaly_final — h", driver="GPKG")
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["fault"]},
        geometry=[LineString([(900.0, 900.0), (2500.0, 2400.0)])],
        crs=f"EPSG:{EPSG}",
    ).to_file(path, layer="structures", driver="GPKG", mode="a")
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"note": ["a sample"]}, geometry=[Point(1200.0, 1100.0)], crs=f"EPSG:{EPSG}"
    ).to_file(path, layer="points", driver="GPKG", mode="a")
    return path


def test_discovery_skips_pipeline_products_and_reads_every_geometry_layer(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    _write_anomaly_map(source / "HesegUul_magnetic_anomaly.gpkg")
    (source / "X_Phase11_Magnetic_Campaign_Data_v01.gpkg").write_bytes(b"not a real package")

    found = delivered_vectors.discover_delivered_vectors(source)
    assert [p.name for p in found] == ["HesegUul_magnetic_anomaly.gpkg"]
    assert delivered_vectors.discover_delivered_vectors(tmp_path / "missing") == ()

    layers = delivered_vectors.read_delivered_layers(found[0], epsg=EPSG)
    assert [layer.name for layer in layers] == [
        "hesegUul_magnetic_anomaly_final_h",
        "structures",
        "points",
    ]
    anomaly = layers[0]
    assert anomaly.class_column == "line_style_code"
    assert anomaly.classes == ("dashdot", "dashed", "solid")
    assert anomaly.feature_count == 4 and anomaly.geometry_type == "Polygon"
    assert layers[1].class_column is None and layers[1].frame.crs.to_epsg() == EPSG
    assert delivered_vectors.sanitize_layer_name(" — ", "Some Map") == "Some_Map"


def test_support_copy_scene_outlines_and_project_layers(tmp_path):
    import fiona

    source = tmp_path / "source"
    source.mkdir()
    _write_anomaly_map(source / "HesegUul_magnetic_anomaly.gpkg")
    out = tmp_path / "deliverables"

    support = delivered_vectors.build_delivered_vector_support(
        source, out, data_prefix="XV_Test", target_epsg=EPSG
    )

    assert support is not None and support.geopackage is not None and support.manifest is not None
    assert [p.name for p in support.outputs] == [
        "XV_Test_Phase11_Delivered_Interpretation_v01.gpkg",
        "XV_Test_Phase11_Delivered_Interpretation_v01.json",
    ]
    assert fiona.listlayers(support.geopackage) == [
        "hesegUul_magnetic_anomaly_final_h",
        "structures",
        "points",
        "source_provenance",
    ]
    manifest = json.loads(support.manifest.read_text(encoding="utf-8"))
    first = manifest["layers"][0]
    assert first["source_layer"] == "hesegUul_magnetic_anomaly_final — h"
    assert first["classes"] == "dashdot; dashed; solid" and len(first["sha256"]) == 64
    assert first["src_report_no"].startswith("3694") and first["lineage"].startswith("digitised")
    assert support.notes[0].startswith(
        "delivered interpretation HesegUul_magnetic_anomaly.gpkg / hesegUul_magnetic_anomaly_final — h: "
        "4 Polygon feature(s) as layer hesegUul_magnetic_anomaly_final_h; classes by line_style_code"
    )
    assert support.feature_count == 6
    assert (
        delivered_vectors.build_delivered_vector_support(
            tmp_path / "empty", out, data_prefix="X", target_epsg=EPSG
        )
        is None
    )

    loaded = delivered_vectors.load_delivered_vectors(out, "XV_Test")
    assert loaded is not None and [layer.name for layer in loaded.layers] == [
        "hesegUul_magnetic_anomaly_final_h",
        "structures",
        "points",
    ]
    assert loaded.layers[0].class_column == "line_style_code"
    assert loaded.layers[0].source_layer == "hesegUul_magnetic_anomaly_final — h"
    assert delivered_vectors.load_delivered_vectors(out, "nobody") is None

    # Scene outlines: clipped to the frame, coloured by the contour convention, capped per ring.
    overlays = delivered_vectors.scene_overlays(
        loaded, bounds=(800.0, 400.0, 2600.0, 2600.0), max_vertices=4
    )
    assert [ov["name"] for ov in overlays] == [
        "hesegUul_magnetic_anomaly_final_h",
        "structures",
        "points",
    ]
    anomaly = overlays[0]
    assert anomaly["title"] == "HesegUul_magnetic_anomaly.gpkg: hesegUul_magnetic_anomaly_final — h"
    classes = {c["key"]: c for c in anomaly["classes"]}
    assert classes["solid"]["label"] == "solid (positive)" and classes["solid"]["colour"] == [
        0.9,
        0.2,
        0.15,
    ]
    assert classes["dashed"]["label"] == "dashed (negative)" and classes["dashdot"]["count"] == 1
    # The far-away square is outside the frame and the unclassified one has no geometry inside it.
    assert sum(c["count"] for c in anomaly["classes"]) == 3
    assert len(anomaly["rings"]) == 3 and all(len(r["pts"]) <= 4 for r in anomaly["rings"])
    assert {r["cls"] for r in anomaly["rings"]} == {"solid", "dashed", "dashdot"}
    assert overlays[1]["classes"][0]["label"] == "outline"
    assert len(overlays[2]["rings"]) == 2  # a point becomes a small cross
    assert delivered_vectors.scene_overlays(None) == []
    assert all(
        np.isfinite(np.asarray(r["pts"], dtype=float)).all() for ov in overlays for r in ov["rings"]
    )

    # The QGIS project lists one toggleable layer per class, styled like the scene.
    from mining_pipeline.products import magnetics as magnetic_products

    layers = magnetic_products._delivered_qgis_layers(out / "p.qgz", out, "XV_Test")
    names = [layer.name for layer in layers]
    assert names[:3] == [
        "hesegUul_magnetic_anomaly_final — h: dashdot (zero)",
        "hesegUul_magnetic_anomaly_final — h: dashed (negative)",
        "hesegUul_magnetic_anomaly_final — h: solid (positive)",
    ]
    assert "structures" in names and "points" in names
    assert all(
        layer.group == magnetic_products.DELIVERED_GROUP and layer.read_only for layer in layers
    )
    solid = next(layer for layer in layers if layer.name.endswith("solid (positive)"))
    assert solid.subset_string == "\"line_style_code\" = 'solid'"
    assert solid.symbol is not None and solid.symbol[1]["outline_color"] == "230,51,38,255"
    dashed = next(layer for layer in layers if layer.name.endswith("dashed (negative)"))
    assert dashed.symbol is not None and dashed.symbol[1]["outline_style"] == "dash"
    assert magnetic_products._delivered_qgis_layers(out / "p.qgz", out, "nobody") == ()


def test_scene_html_carries_the_overlays_and_their_toggle(tmp_path):
    from mining_pipeline.core.magnetics import bodies

    overlays = [
        {
            "name": "anomaly",
            "title": "Old map: anomaly",
            "classes": [
                {
                    "key": "solid",
                    "label": "solid (positive)",
                    "colour": [0.9, 0.2, 0.15],
                    "count": 1,
                }
            ],
            "rings": [
                {"cls": "solid", "pts": [[1000.0, 1000.0], [1100.0, 1000.0], [1100.0, 1100.0]]}
            ],
        }
    ]
    scene = bodies.write_scene_html(
        tmp_path,
        "XV_Test",
        project_name="Test",
        run_id="overlay-test",
        epsg=EPSG,
        bodies=[],
        surface_rgb=np.full((2, 2, 3), 128, dtype=np.uint8),
        surface_extent=(900.0, 900.0, 1200.0, 1200.0),
        surface_elevation_m=900.0,
        boundary=None,
        status="PROVISIONAL_NON_SCORING",
        overlays=overlays,
    )
    html = scene.read_text(encoding="utf-8")
    assert '"overlays": [{"name": "anomaly"' in html
    # One toggle per outline set, named after the set rather than one switch for all of them.
    assert 'input type="checkbox" data-ov=' in html and 'id="ovl"' not in html
    assert "Outlines on the ground" in html and "Delivered interpretation outlines" in html
    assert "overlayBufs" in html and "overlayVisible" in html


def test_atlas_sheets_carry_the_delivered_outlines(tmp_path):
    import geopandas as gpd
    from affine import Affine
    from shapely.geometry import box

    from mining_pipeline.products import magnetic_atlas

    source = tmp_path / "source"
    source.mkdir()
    _write_anomaly_map(source / "HesegUul_magnetic_anomaly.gpkg")
    out = tmp_path / "deliverables"
    delivered = delivered_vectors.build_delivered_vector_support(
        source, out, data_prefix="XV_Test", target_epsg=EPSG
    )
    extent = (800.0, 400.0, 2600.0, 2600.0)
    overlays = magnetic_atlas.delivered_overlay_vectors(delivered, extent)
    labels = [(o.legend_label, o.dashed, o.stroke) for o in overlays]
    assert ("Delivered solid (positive)", False, (0.9, 0.2, 0.15)) in labels
    assert ("Delivered dashed (negative)", True, (0.15, 0.4, 0.9)) in labels
    assert all(len(o.frame) for o in overlays)
    assert magnetic_atlas.delivered_overlay_vectors(None, extent) == []

    grid = np.ones((40, 60)) * 10.0
    grid[10:30, 20:40] = 80.0
    transform = Affine(50.0, 0.0, 500.0, 0.0, -50.0, 2800.0)
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["licence"]}, geometry=[box(600.0, 900.0, 3400.0, 2700.0)], crs=f"EPSG:{EPSG}"
    )
    empty = gpd.GeoDataFrame({"line_id": []}, geometry=[], crs=f"EPSG:{EPSG}")  # ty: ignore[no-matching-overload]
    picks = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"anomaly_id": [], "pick_basis": []}, geometry=[], crs=f"EPSG:{EPSG}"
    )
    atlas, *side_reports = magnetic_atlas.write_anomaly_atlas(
        out,
        "XV_Test",
        project_name="Test",
        run_id="delivered-test",
        epsg=EPSG,
        grids={"residual_tmi": grid},
        transform=transform,
        boundary=boundary,
        lines=empty,
        anomalies=picks,
        status="PROVISIONAL_NON_SCORING",
        stage="INTERPRETATION_READY",
        grid_spacing_m=50.0,
        delivered=delivered,
    )
    data = atlas.read_bytes()
    assert b"/Count 3" in data  # residual sheet with the outlines, anomaly table, sources
    assert b"(Delivered solid \\(positive\\))" in data
    assert b"(Delivered dashed \\(negative\\))" in data
    assert b"(Context layers and their sources)" in data


def test_two_packages_with_the_same_layer_name_are_kept_apart(tmp_path):
    """One contractor's packages can repeat a layer name with different columns; merging them
    into one output layer appends rows to a schema that lacks their fields and the write fails."""

    import fiona
    import geopandas as gpd
    from shapely.geometry import LineString

    source = tmp_path / "source"
    source.mkdir()
    first = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"zone_id": ["Z1"], "peak_eta_pct": [3.4]},
        geometry=[LineString([(600_000.0, 5_000_000.0), (600_500.0, 5_000_000.0)])],
        crs="EPSG:32649",
    )
    second = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"zone_id": ["Z9"], "peak_chainage_m": [120.0], "note": ["from the section"]},
        geometry=[LineString([(601_000.0, 5_000_000.0), (601_500.0, 5_000_000.0)])],
        crs="EPSG:32649",
    )
    first.to_file(source / "profile_targeting.gpkg", layer="ip_anomaly_segments", driver="GPKG")
    second.to_file(source / "profile_constraints.gpkg", layer="ip_anomaly_segments", driver="GPKG")

    support = delivered_vectors.build_delivered_vector_support(
        source, tmp_path / "out", data_prefix="XV_Test", target_epsg=32649
    )

    assert support is not None
    names = [layer.name for layer in support.layers]
    assert len(names) == 2 and len(set(names)) == 2
    assert "ip_anomaly_segments" in names
    assert any(name.startswith("ip_anomaly_segments_") for name in names)
    assert set(names) <= set(fiona.listlayers(support.geopackage))
    # Each keeps its own columns, which is the point: one has a field the other never had.
    columns = {name: set(gpd.read_file(support.geopackage, layer=name).columns) for name in names}
    assert sum("peak_chainage_m" in cols for cols in columns.values()) == 1
    assert sum("peak_eta_pct" in cols for cols in columns.values()) == 1
