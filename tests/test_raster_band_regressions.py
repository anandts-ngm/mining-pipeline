"""Quantity-aware raster pictures and complete publication of occupied value bands."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from xml.etree import ElementTree as ET

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import Point

from mining_pipeline.engine.workflows.render import render_tree
from mining_pipeline.products import qgis_project
from mining_pipeline.products.filled_bands import bands_from_grid, write_filled_bands


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize(
    ("name", "role", "ramp"),
    [
        ("Drone_DTM_SlopeDeg.tif", "magnitude", "spectral"),
        ("Drone_DTM_Roughness.tif", "magnitude", "spectral"),
        ("Drone_DTM_TRI.tif", "magnitude", "spectral"),
        ("Drone_DEM_SlopeDeg.tif", "magnitude", "spectral"),
        ("Drone_DSM_Roughness.tif", "magnitude", "spectral"),
        ("Drone_DEM_TRI.tif", "magnitude", "spectral"),
        ("Drone_DTM.tif", "elevation", "terrain"),
        ("Drone_DEM.tif", "elevation", "terrain"),
        ("Drone_DSM.tif", "elevation", "terrain"),
        ("Drone_DTM_curvature.tif", "signed", "diverging"),
        ("Drone_DTM_aspect.tif", "direction", "aspect"),
        ("Drone_DTM_hillshade.tif", "hillshade", "greyscale"),
        ("Drone_DTM_upward.tif", "signed", "diverging"),
        ("industry_unlabelled.tif", "magnitude", "spectral"),
    ],
)
def test_public_render_tree_prefers_quantity_and_preserves_ground(tmp_path, name, role, ramp):
    source_root = tmp_path / "source"
    source_root.mkdir()
    source = source_root / name
    values = np.arange(12, dtype="float32").reshape(3, 4)
    values[0, 0] = np.nan
    transform = from_origin(600000, 5400000, 10, 10)
    with rasterio.open(
        source,
        "w",
        driver="GTiff",
        height=3,
        width=4,
        count=1,
        dtype="float32",
        transform=transform,
        crs="EPSG:32649",
        nodata=np.nan,
    ) as writer:
        writer.write(values, 1)
        writer.set_band_unit(1, "degree" if "Slope" in name or role == "direction" else "m")
    before = _sha(source)

    result = render_tree(source_root, tmp_path / "pictures", target_cell_m=None)

    assert result.rendered == 1 and result.failed == 0
    row = json.loads(result.index.read_text(encoding="utf8"))["rendered"][0]
    assert (row["role"], row["ramp"]) == (role, ramp)
    with rasterio.open(result.output_dir / row["file"]) as picture:
        assert (picture.tags()["RENDER_ROLE"], picture.tags()["RENDER_RAMP"]) == (role, ramp)
        assert picture.tags()["RENDER_SOURCE_UNIT"] == (
            "degree" if "Slope" in name or role == "direction" else "m"
        )
        assert picture.crs.to_epsg() == 32649 and picture.transform == transform
        assert picture.shape == values.shape
        np.testing.assert_array_equal(picture.read(4), np.where(np.isfinite(values), 255, 0))
        if role == "magnitude":
            np.testing.assert_array_equal(picture.read()[:3, -1, -1], [184, 38, 161])
    assert _sha(source) == before


def _bands(values, *, maximum=10):
    return bands_from_grid(
        np.asarray(values, dtype="float32"),
        from_origin(600000, 5400000, 10, 10),
        epsg=32649,
        minimum=0,
        maximum=maximum,
        classes=6,
        simplify_cells=0,
        overlap_cells=0,
        source="measured_magnetic_grid.tif",
    )


def _qml(path, layer):
    connection = sqlite3.connect(path)
    try:
        row = connection.execute(
            "SELECT styleQML FROM layer_styles WHERE f_table_name=? AND useAsDefault=1", (layer,)
        ).fetchone()
        assert row is not None
        return row[0]
    finally:
        connection.close()


def _class_for(document, value):
    root = ET.fromstring(document)
    ranges = root.findall(".//ranges/range")
    matches = [
        item
        for item in ranges
        if float(item.attrib["lower"]) <= value < float(item.attrib["upper"])
    ]
    assert len(matches) == 1
    item = matches[0]
    labels = [float(value.replace(",", "")) for value in item.attrib["label"].split(" - ")]
    assert labels == [float(item.attrib["lower"]), float(item.attrib["upper"])]
    symbol = root.find(f".//symbols/symbol[@name='{item.get('symbol')}']")
    assert symbol is not None
    props = {prop.get("k"): prop.get("v") for prop in symbol.findall(".//prop")}
    return (float(item.attrib["lower"]), float(item.attrib["upper"])), props["color"]


def _prior_package(path):
    observed = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"observation_id": ["O-1"], "units": ["nT"]}, geometry=[Point(600005, 5399995)], crs=32649
    )
    observed.to_file(path, layer="observations", driver="GPKG")
    document = qgis_project.single_symbol_qml(
        qgis_project.point_symbol("10,20,30,255", 1), geometry_type=0
    )
    qgis_project.write_geopackage_styles(path, {"observations": document})
    return document


def test_constant_public_export_keeps_the_generation_stretch(tmp_path):
    bands = _bands([[3, 3], [3, np.nan]])
    path = write_filled_bands(bands, tmp_path / "constant.gpkg", layer="filled")

    frame = gpd.read_file(path, layer="filled")
    assert len(frame) == 1 and frame.crs.to_epsg() == 32649
    assert (frame.iloc[0].nt_low, frame.iloc[0].nt_high, frame.iloc[0].nt_mid) == (2.5, 5, 3.75)
    assert frame.iloc[0].source_grid == "measured_magnetic_grid.tif"
    assert frame.iloc[0].presentation_only == 1
    assert frame.geometry.union_all().area == pytest.approx(300)
    assert _class_for(_qml(path, "filled"), 3.75) == ((2.5, 5), "73,192,125,255")


@pytest.mark.parametrize("explicit", [False, True])
def test_sparse_export_keeps_actual_intervals_and_midpoint_colours(tmp_path, explicit):
    bands = _bands([[1, 9], [np.nan, 1]])
    bounds = {"minimum": 0, "maximum": 10} if explicit else {}
    path = write_filled_bands(bands, tmp_path / "sparse.gpkg", layer="filled", **bounds)

    frame = gpd.read_file(path, layer="filled").sort_values("nt_low")
    assert list(zip(frame.nt_low, frame.nt_high, strict=True)) == [(0, 2.5), (7.5, 10)]
    assert frame.geometry.union_all().area == pytest.approx(300)
    document = _qml(path, "filled")
    assert _class_for(document, 1.25) == ((0, 2.5), "29,82,184,255")
    assert _class_for(document, 8.75) == ((7.5, 10), "213,34,49,255")


@pytest.mark.parametrize("sparse", [False, True])
def test_narrow_finite_stretch_keeps_distinct_exact_public_style_ranges(tmp_path, sparse):
    values = [[1e-8, 9e-8]] if sparse else [[3e-8, 3e-8]]
    bands = _bands(values, maximum=1e-7)
    path = write_filled_bands(bands, tmp_path / "narrow.gpkg", layer="filled")
    document = _qml(path, "filled")
    if sparse:
        assert _class_for(document, 1.25e-8) == ((0, 2.5e-8), "29,82,184,255")
        assert _class_for(document, 8.75e-8) == ((7.5e-8, 1e-7), "213,34,49,255")
    else:
        assert _class_for(document, 3.75e-8) == ((2.5e-8, 5e-8), "73,192,125,255")


def test_occupied_tail_classes_keep_values_outside_the_stretch(tmp_path):
    bands = _bands([[-5, 0], [10, 15]])
    path = write_filled_bands(bands, tmp_path / "tails.gpkg", layer="filled")
    frame = gpd.read_file(path, layer="filled").sort_values("nt_low")
    assert frame.iloc[0].nt_low < -5 and frame.iloc[0].nt_high == 0
    assert frame.iloc[-1].nt_low == 10 and frame.iloc[-1].nt_high > 15
    document = _qml(path, "filled")
    assert _class_for(document, frame.iloc[0].nt_mid)[1] == "33,13,112,255"
    assert _class_for(document, frame.iloc[-1].nt_mid)[1] == "184,38,161,255"


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize(("minimum", "maximum"), [(10, 0), (0, 0), (np.nan, 10)])
def test_invalid_style_bounds_leave_destination_literal_bytes_unchanged(
    tmp_path, existing, minimum, maximum
):
    path = tmp_path / "product.gpkg"
    if existing:
        _prior_package(path)
    before = path.read_bytes() if existing else None

    with pytest.raises(ValueError):
        write_filled_bands(_bands([[1, 9]]), path, layer="filled", minimum=minimum, maximum=maximum)

    assert path.read_bytes() == before if existing else not path.exists()


@pytest.mark.parametrize("existing", [False, True])
def test_failed_style_publication_preserves_prior_product(tmp_path, monkeypatch, existing):
    path = tmp_path / "product.gpkg"
    if existing:
        _prior_package(path)
    before = path.read_bytes() if existing else None

    def fail_styles(*args, **kwargs):
        raise RuntimeError("injected style persistence failure")

    monkeypatch.setattr(qgis_project, "write_geopackage_styles", fail_styles)
    with pytest.raises(RuntimeError, match="injected style"):
        write_filled_bands(_bands([[1, 9]]), path, layer="filled", minimum=0, maximum=10)

    assert path.read_bytes() == before if existing else not path.exists()


def test_successful_bands_publication_preserves_unrelated_observations_and_style(tmp_path):
    path = tmp_path / "product.gpkg"
    prior_style = _prior_package(path)
    original = gpd.read_file(path, layer="observations")

    write_filled_bands(_bands([[1, 9]]), path, layer="filled", minimum=0, maximum=10)

    retained = gpd.read_file(path, layer="observations")
    assert retained.crs == original.crs
    assert retained.drop(columns="geometry").equals(original.drop(columns="geometry"))
    assert retained.geometry.equals(original.geometry)
    assert _qml(path, "observations") == prior_style
    assert len(gpd.read_file(path, layer="filled")) == 2


def _committed_wal_connection(path):
    _prior_package(path)
    connection = sqlite3.connect(path)
    assert connection.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
    connection.execute("PRAGMA wal_autocheckpoint=0")
    connection.execute("CREATE TABLE prior_facts(reading_id TEXT, value REAL, unit TEXT)")
    connection.execute("INSERT INTO prior_facts VALUES ('WAL-1', 123.25, 'nT')")
    connection.commit()
    return connection


def _sqlite_package_bytes(path):
    return {
        suffix: member.read_bytes()
        for suffix in ("", "-wal", "-shm", "-journal")
        if (member := path.with_name(path.name + suffix)).exists()
    }


def test_orphan_committed_wal_rejection_preserves_the_actual_previous_package(tmp_path):
    seed, path = tmp_path / "seed.gpkg", tmp_path / "orphan.gpkg"
    connection = _committed_wal_connection(seed)
    try:
        for suffix, content in _sqlite_package_bytes(seed).items():
            path.with_name(path.name + suffix).write_bytes(content)
    finally:
        connection.close()
    before = _sqlite_package_bytes(path)
    assert len(before["-wal"]) > 32
    assert b"WAL-1" in before["-wal"] and b"WAL-1" not in before[""]

    with pytest.raises(ValueError, match="SQLite.*journal"):
        write_filled_bands(_bands([[-5, 1, 3], [6, 9, 15]]), path, layer="filled")

    assert _sqlite_package_bytes(path) == before
    reopened = sqlite3.connect(path)
    try:
        assert reopened.execute("SELECT * FROM prior_facts").fetchall() == [("WAL-1", 123.25, "nT")]
        assert reopened.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert (
            reopened.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='filled'"
            ).fetchall()
            == []
        )
        assert (
            reopened.execute(
                "SELECT table_name FROM gpkg_contents WHERE table_name='filled'"
            ).fetchall()
            == []
        )
    finally:
        reopened.close()
    observed = gpd.read_file(path, layer="observations")
    assert observed.observation_id.tolist() == ["O-1"]
    assert observed.units.tolist() == ["nT"] and observed.crs.to_epsg() == 32649
    assert observed.geometry.iloc[0].equals(Point(600005, 5399995))


@pytest.mark.parametrize("journal_mode", ["DELETE", "WAL"])
def test_live_sqlite_handle_rejection_preserves_existing_observations(tmp_path, journal_mode):
    path = tmp_path / "live.gpkg"
    if journal_mode == "WAL":
        connection = _committed_wal_connection(path)
    else:
        _prior_package(path)
        connection = sqlite3.connect(path)
        assert connection.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",)
    before = path.read_bytes()
    try:
        with pytest.raises((OSError, ValueError)):
            write_filled_bands(_bands([[-5, 1, 3], [6, 9, 15]]), path, layer="filled")
        assert path.read_bytes() == before
        assert connection.execute("SELECT observation_id, units FROM observations").fetchall() == [
            ("O-1", "nT")
        ]
        if journal_mode == "WAL":
            assert connection.execute("SELECT * FROM prior_facts").fetchall() == [
                ("WAL-1", 123.25, "nT")
            ]
    finally:
        connection.close()
    assert gpd.read_file(path, layer="observations").observation_id.tolist() == ["O-1"]
    assert "filled" not in gpd.list_layers(path)["name"].tolist()


def test_closed_wal_mode_without_sidecars_allows_consistent_bands_replacement(tmp_path):
    path = tmp_path / "checkpointed.gpkg"
    connection = _committed_wal_connection(path)
    connection.close()
    assert set(_sqlite_package_bytes(path)) == {""}
    assert path.read_bytes()[18:20] == b"\x02\x02"

    write_filled_bands(_bands([[-5, 1, 3], [6, 9, 15]]), path, layer="filled")

    frame = gpd.read_file(path, layer="filled").sort_values("band")
    assert frame.nt_low.tolist() == [-6, 0, 2.5, 5, 7.5, 10]
    assert frame.nt_high.tolist() == [0, 2.5, 5, 7.5, 10, 16]
    assert frame.source_grid.tolist() == ["measured_magnetic_grid.tif"] * 6
    assert frame.presentation_only.tolist() == [1] * 6 and frame.crs.to_epsg() == 32649
    assert frame.geometry.union_all().area == pytest.approx(600)
    assert _class_for(_qml(path, "filled"), 3.75) == ((2.5, 5), "73,192,125,255")
    reopened = sqlite3.connect(path)
    try:
        assert reopened.execute("SELECT * FROM prior_facts").fetchall() == [("WAL-1", 123.25, "nT")]
        assert reopened.execute("SELECT COUNT(*) FROM filled").fetchone() == (6,)
        assert reopened.execute("PRAGMA quick_check").fetchone() == ("ok",)
    finally:
        reopened.close()
    observed = gpd.read_file(path, layer="observations")
    assert observed.observation_id.tolist() == ["O-1"] and observed.units.tolist() == ["nT"]
    assert observed.geometry.iloc[0].equals(Point(600005, 5399995))
