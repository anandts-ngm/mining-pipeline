"""Mineral-system maps show where each declared surface assemblage is best expressed in an area."""

from __future__ import annotations

import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
from rasterio.transform import from_origin
from shapely.geometry import box

from mining_pipeline.core.remote_sensing import mineral_systems as ms
from tests.helpers.rasters import write_raster

LIBRARY = Path(__file__).resolve().parents[1] / "config" / "methodology" / "mineral_systems.json"
EPSG = 32649
X0, Y1, CELL, SIZE = 600000.0, 5403000.0, 30.0, 100


def _raster(tmp_path, name, values):
    path = tmp_path / f"{name}.tif"
    write_raster(
        path,
        values.astype("float32"),
        crs=EPSG,
        transform=from_origin(X0, Y1, CELL, CELL),
        nodata=np.nan,
    )
    return ms.Product("geology", "ASTER_TEST", "ASTER L1B", name, path, "0" * 64)


def _scene(tmp_path):
    """Background near 1 everywhere; a porphyry block (rows and columns 20-34) high in white mica,
    kaolinite, chlorite and ferric iron; an east-west silica strip (rows 70-72, columns 40-79);
    and a vegetated patch (rows 80-94, columns 5-19) high in white mica that NDVI must remove."""

    rng = np.random.default_rng(1)

    def background():
        return 1.0 + 0.05 * rng.random((SIZE, SIZE))

    porphyry = (slice(20, 35), slice(20, 35))
    products = []
    for name in (
        "SWIR_AlOH_Proxy",
        "SWIR_Kaolinite_Index",
        "SWIR_MgOH_Carbonate_Proxy",
        "VNIR_Ferric_Proxy",
    ):
        values = background()
        values[porphyry] = 2.0
        if name == "SWIR_AlOH_Proxy":
            values[80:95, 5:20] = 3.0
        products.append(_raster(tmp_path, name, values))
    quartz = background()
    quartz[70:73, 40:80] = 2.0
    products.append(_raster(tmp_path, "TIR_Quartz_Index", quartz))
    ndvi = np.full((SIZE, SIZE), 0.1)
    ndvi[80:95, 5:20] = 0.6
    products.append(_raster(tmp_path, "VNIR_NDVI", ndvi))
    return products


def _spec(**values):
    return ms.MineralSystemsSpec(
        project="Test",
        epsg=EPSG,
        boundary="area.gpkg",
        library=str(LIBRARY),
        percentile=97.0,
        **values,
    )


def test_the_shipped_library_declares_every_system_the_owner_named():
    library = ms.load_library(LIBRARY)
    assert {"porphyry", "epithermal", "skarn", "vms", "bif", "greisen", "quartz_veins"} <= set(
        library.systems
    )
    assert library.systems["porphyry"].minimum_groups == 3


def test_a_system_naming_an_undeclared_group_is_refused():
    library = json.loads(LIBRARY.read_text(encoding="utf-8"))
    library["systems"]["porphyry"]["groups"].append("topaz")
    with pytest.raises(ValueError, match="unknown groups"):
        ms.Library.model_validate(library)


def test_emissivity_indices_follow_ninomiya():
    e = {band: np.array([0.95]) for band in ms.EMISSIVITY_BANDS}
    e.update({"10": np.array([0.7]), "11": np.array([0.8]), "12": np.array([0.7])})
    assert ms.emissivity_index("quartz", e)[0] == pytest.approx(0.8**2 / (0.7 * 0.7))
    assert ms.emissivity_index("carbonate", e)[0] == pytest.approx(1.0)
    assert ms.emissivity_index("mafic", e)[0] == pytest.approx(0.7 * 0.95**3 / 0.95**4)


def test_the_porphyry_block_the_silica_strip_and_the_ranking_are_found(tmp_path):
    area = gpd.GeoDataFrame(geometry=[box(X0, Y1 - SIZE * CELL, X0 + SIZE * CELL, Y1)], crs=EPSG)  # ty: ignore[no-matching-overload]
    out = tmp_path / "out"
    summary = ms.map_mineral_systems(
        _spec(), ms.load_library(LIBRARY), area, _scene(tmp_path), out, read_vector=None
    )
    porphyry = summary["systems"]["porphyry"]
    assert porphyry["candidates"] >= 1
    best = porphyry["top_candidates"][0]
    assert set(best["groups_anomalous"].split(", ")) == {
        "sericite",
        "kaolinite",
        "chlorite_epidote",
        "ferric_oxide",
    }
    # The block's centre lies 27.5 cells from the north-west corner.
    assert best["centroid"] == pytest.approx([X0 + 27.5 * CELL, Y1 - 27.5 * CELL], abs=CELL)
    # Groups no product observes are reported, not counted against the system.
    assert "jarosite" in porphyry["groups_not_observed"]
    # The vegetated patch's high white-mica values are masked by its scene's NDVI.
    candidates = gpd.read_file(out / "Mineral_Systems.gpkg", layer="porphyry_candidates")
    assert not candidates.intersects(
        box(X0 + 5 * CELL, Y1 - 95 * CELL, X0 + 20 * CELL, Y1 - 80 * CELL)
    ).any()
    # The silica strip is one elongate east-west trend.
    trends = gpd.read_file(out / "Mineral_Systems.gpkg", layer="silica_trends")
    assert len(trends) == 1
    assert trends.grid_azimuth_deg.iloc[0] == pytest.approx(90.0, abs=5.0)
    assert trends.length_m.iloc[0] == pytest.approx(40 * CELL, rel=0.1)
    # The ranking calls the block's assemblage most like porphyry and keeps it a ranking.
    zone = summary["assemblage_zones"][0]
    # The zone shows white mica, kaolinite, chlorite and ferric iron: four of porphyry's six
    # groups and nothing porphyry does not predict, so 4/6; greisen shares two groups but leaves
    # two shown groups unexplained (2/5).
    assert zone["most_like"] == "porphyry" and zone["most_like_share"] == pytest.approx(
        4 / 6, abs=1e-3
    )
    assert zone["runner_up"] and zone["shared_groups"]
    assert "not that a deposit exists" not in summary["qualification"]
    assert "never that a deposit exists" in summary["qualification"]
    assert (out / "systems" / "porphyry.tif").is_file() and (
        out / "groups" / "silica.tif"
    ).is_file()


def test_the_package_draws_every_sheet_into_one_pdf(tmp_path):
    from PIL import Image
    from pypdf import PdfReader
    from shapely.geometry import LineString

    from mining_pipeline.products import map_sheets
    from mining_pipeline.products.mineral_systems_sheets import write_sheets

    area = gpd.GeoDataFrame(geometry=[box(X0, Y1 - SIZE * CELL, X0 + SIZE * CELL, Y1)], crs=EPSG)  # ty: ignore[no-matching-overload]
    out = tmp_path / "out"
    summary = ms.map_mineral_systems(
        _spec(systems=["porphyry", "greisen", "quartz_veins"]),
        ms.load_library(LIBRARY),
        area,
        _scene(tmp_path),
        out,
        read_vector=None,
    )
    terrain = tmp_path / "terrain.tif"
    rows, columns = np.mgrid[0:SIZE, 0:SIZE]
    write_raster(
        terrain,
        (1500.0 + 2.0 * columns + 20.0 * np.sin(rows / 8.0)).astype("float32"),
        crs=EPSG,
        transform=from_origin(X0, Y1, CELL, CELL),
        nodata=np.nan,
    )
    vein = LineString([(X0 + 40 * CELL, Y1 - 71.5 * CELL), (X0 + 80 * CELL, Y1 - 71.5 * CELL)])
    block = box(X0 + 15 * CELL, Y1 - 40 * CELL, X0 + 40 * CELL, Y1 - 15 * CELL)
    sheets = write_sheets(
        summary,
        out,
        area=area,
        terrain=terrain,
        structures=[("Mapped quartz vein", [vein])],
        details=[("Porphyry block", block)],
    )
    names = [page.split("_", 2)[2].removesuffix(".png") for page in sheets["pages"]]
    assert names == [
        "Summary",
        "Ranking",
        "System_porphyry",
        "System_greisen",
        "System_quartz_veins",
        "Silica",
        "Groups",
        "Detail_Porphyry_block",
        "Zones",
    ]
    folder = out / sheets["folder"]
    assert len(PdfReader(folder / sheets["pdf"]).pages) == len(sheets["pages"])
    width, height = map_sheets.SHEET_SIZE_IN
    with Image.open(folder / sheets["pages"][1]) as image:
        assert image.size == (
            round(width * map_sheets.SHEET_DPI),
            round(height * map_sheets.SHEET_DPI),
        )


def test_a_structure_layer_without_a_crs_is_refused_not_stamped(tmp_path):
    from shapely.geometry import LineString

    from mining_pipeline.engine.workflows.mineral_systems import read_layer_in

    lines = gpd.GeoDataFrame(geometry=[LineString([(0, 0), (1, 1)])], crs=None)  # ty: ignore[no-matching-overload]
    lines.to_file(tmp_path / "veins.gpkg", layer="veins")
    with pytest.raises(ValueError, match="declares no CRS"):
        read_layer_in(tmp_path / "veins.gpkg", "veins", EPSG)
    gpd.GeoDataFrame(geometry=lines.geometry.values, crs=4326).to_file(  # ty: ignore[no-matching-overload]
        tmp_path / "veins.gpkg", layer="veins"
    )
    assert read_layer_in(tmp_path / "veins.gpkg", "veins", EPSG).crs.to_epsg() == EPSG
