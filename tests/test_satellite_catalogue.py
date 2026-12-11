"""The public scene search: footprints, paging, SWIR status and visible failures, offline.

Catalogue answers are responses recorded from NASA CMR and the CDSE STAC API on 2026-10-28 over
Nergui Undur, trimmed to a few granules. The second STAC page had its ``next`` link removed so
that the listing ends there.
"""

from __future__ import annotations

import csv
import json
import urllib.error
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import geopandas as gpd
import pytest
from shapely.geometry import LineString, box
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.core.remote_sensing import catalogue, provider_names

FIXTURES = Path(__file__).parent / "fixtures" / "satellite_catalogue"
# The Nergui Undur licence's longitude/latitude extent.
LICENCE_BOX = box(113.3367, 49.1005, 113.5839, 49.2561)


def _area_file(path: Path, geometry=LICENCE_BOX, *, crs=32649) -> Path:
    frame = gpd.GeoDataFrame({"name": ["licence"]}, geometry=[geometry], crs=4326)  # ty: ignore[no-matching-overload]
    frame.to_crs(crs).to_file(path, driver="GPKG")
    return path


def _parse(name: str) -> provider_names.ProviderName:
    parsed = provider_names.parse(name)
    assert parsed is not None, name
    return parsed


def _footprint(entry: dict):
    footprint = catalogue._cmr_footprint(entry)
    assert footprint is not None
    return footprint


@pytest.fixture
def area(tmp_path) -> catalogue.SearchArea:
    return catalogue.read_area(_area_file(tmp_path / "licence.gpkg"))


def _recorded(name: str) -> catalogue.HttpResponse:
    document = json.loads((FIXTURES / name).read_text(encoding="utf8"))
    return catalogue.HttpResponse(
        document["status"], document["headers"], json.dumps(document["body"]).encode("utf8")
    )


def _empty_feed() -> catalogue.HttpResponse:
    body = json.dumps({"feed": {"entry": []}}).encode("utf8")
    return catalogue.HttpResponse(200, {"cmr-hits": "0"}, body)


class FakeCatalogue:
    """Answers each request from the recorded response its collection and page select."""

    def __init__(self, routes: dict | None = None):
        self.routes = {
            ("AST_L1B", "004", None): "cmr_ast_l1b_page1.json",
            ("AST_L1B", "004", '["lpcloud",1785549246000,4126821867]'): "cmr_ast_l1b_page2.json",
            ("AG100", "003", None): "cmr_ag100.json",
            ("EMITL2ARFL", "001", None): "cmr_emit_l2a.json",
            ("EMITL2BMIN", "001", None): "cmr_emit_l2b.json",
            ("ECO_L2G_LSTE", "003", None): "cmr_eco_l2g_v003.json",
            ("ECO_L2T_LSTE", "002", None): "cmr_eco_l2t_v002.json",
            ("sentinel-2-l2a", None, None): "stac_s2_page1.json",
            ("sentinel-2-l2a", None, "next"): "stac_s2_page2.json",
        } | (routes or {})
        self.requests: list[dict] = []

    def __call__(self, request) -> catalogue.HttpResponse:
        url = urlsplit(request.full_url)
        body = json.loads(request.data) if request.data else None
        self.requests.append(
            {
                "method": request.get_method(),
                "url": request.full_url,
                "query": parse_qs(url.query),
                "headers": dict(request.header_items()),
                "body": body,
            }
        )
        if url.netloc == "cmr.earthdata.nasa.gov":
            query = parse_qs(url.query)
            key = (
                query["short_name"][0],
                query["version"][0],
                request.get_header("Cmr-search-after"),
            )
        else:
            assert body is not None
            key = (body["collections"][0], None, "next" if body.get("token") else None)
        route = self.routes.get(key)
        if route is None:
            return _empty_feed()
        if isinstance(route, Exception):
            raise route
        return route if isinstance(route, catalogue.HttpResponse) else _recorded(route)


def test_area_is_read_in_any_declared_crs_and_coverage_is_measured_in_metres(tmp_path, area):
    assert area.area_m2 == pytest.approx(311.9e6, rel=0.01)
    assert area.projected_crs.to_epsg() == 32649
    west, south, east, north = area.bounds
    middle = (west + east) / 2
    assert area.coverage(box(west - 1, south - 1, middle, north + 1)) == pytest.approx(
        0.5, abs=0.01
    )
    assert area.coverage(box(west - 1, south - 1, east + 1, north + 1)) == 1.0
    assert area.coverage(box(east + 1, south, east + 2, north)) == 0.0
    geographic = catalogue.read_area(_area_file(tmp_path / "geographic.gpkg", crs=4326))
    assert geographic.area_m2 == pytest.approx(area.area_m2, rel=1e-3)


def test_area_without_a_declared_crs_or_polygons_is_refused(tmp_path):
    shapefile = tmp_path / "no_crs.shp"
    frame = gpd.GeoDataFrame(geometry=[box(683000, 5450000, 684000, 5451000)], crs=32649)  # ty: ignore[no-matching-overload]
    frame.to_file(shapefile)
    shapefile.with_suffix(".prj").unlink()
    with pytest.raises(ValueError, match="declares no (coordinate reference system|CRS)"):
        catalogue.read_area(shapefile)
    lines = tmp_path / "lines.gpkg"
    track = LineString([(113.3, 49.1), (113.5, 49.2)])
    gpd.GeoDataFrame(geometry=[track], crs=4326).to_file(lines)  # ty: ignore[no-matching-overload]
    with pytest.raises(ValueError, match="must hold polygons"):
        catalogue.read_area(lines)


def test_cmr_footprints_read_lat_lon_polygons_and_boxes_including_the_antimeridian(tmp_path):
    def first_entry(name: str) -> dict:
        return json.loads((FIXTURES / name).read_text())["body"]["feed"]["entry"][0]

    assert _footprint(first_entry("cmr_ast_l1b_page1.json")).bounds == pytest.approx(
        (112.9105677, 48.9210117, 114.1117397, 49.6293654)
    )
    assert _footprint(first_entry("cmr_eco_l2g_v003.json")).bounds == pytest.approx(
        (110.581449, 48.441464, 117.303506, 52.890573)
    )
    crossing = _footprint({"boxes": ["-10 170 10 -170"]})
    assert crossing.bounds == pytest.approx((170, -10, 190, 10))
    island = catalogue.read_area(
        _area_file(tmp_path / "east.gpkg", box(-179.5, 0, -178.5, 1), crs=4326)
    )
    assert island.coverage(crossing) == pytest.approx(1.0)
    assert catalogue._cmr_footprint({"id": "G1"}) is None


def test_cmr_search_pages_with_search_after_and_flags_aster_swir(area):
    fake = FakeCatalogue()
    search = catalogue.search_scenes(
        area, start=date(2000, 1, 1), end=date(2026, 10, 28), sensors=["AST_L1B"], transport=fake
    )
    assert search.errors == () and search.incomplete == ()
    first, second = fake.requests
    assert first["query"]["short_name"] == ["AST_L1B"] and first["query"]["version"] == ["004"]
    bbox = [float(value) for value in first["query"]["bounding_box"][0].split(",")]
    assert bbox == pytest.approx(list(area.bounds))
    assert first["query"]["temporal"] == ["2000-01-01T00:00:00Z,2026-10-28T23:59:59Z"]
    assert "Cmr-search-after" not in first["headers"]
    assert second["headers"]["Cmr-search-after"] == '["lpcloud",1785549246000,4126821867]'
    scenes = {scene.id: scene for scene in search.scenes}
    early = scenes["AST_L1B_00408102001034705_20250211022406"]
    late = scenes["AST_L1B_00407242026015406_20260824091851"]
    night = scenes["AST_L1B_00404052005141204_20250515154855"]
    assert search.scenes[0] is early
    assert early.swir_usable is True and early.area_coverage == 1.0 and early.cloud_cover == 1.0
    assert early.download_urls == (
        "https://data.lpdaac.earthdatacloud.nasa.gov/lp-prod-protected/AST_L1B.004/"
        "AST_L1B_00408102001034705_20250211022406/AST_L1B_00408102001034705_20250211022406.hdf",
    )
    assert late.swir_usable is False
    assert any("SWIR unusable" in note and "2008-04-01" in note for note in late.notes)
    assert night.swir_usable is False and any("night acquisition" in n for n in night.notes)
    assert early.login == catalogue.EARTHDATA_LOGIN


def test_aster_swir_status_follows_the_processing_dates():
    assert catalogue.aster_swir_notes(date(2008, 3, 31)) == (True, [])
    assert catalogue.aster_swir_notes(date(2008, 4, 1))[0] is False
    usable, notes = catalogue.aster_swir_notes(date(2007, 6, 1))
    assert usable and "saturation advisory" in notes[0]


def test_stac_search_follows_post_next_links_with_their_token(area):
    fake = FakeCatalogue()
    search = catalogue.search_scenes(
        area, start=date(2025, 9, 1), end=date(2025, 9, 8), sensors=["SENTINEL2"], transport=fake
    )
    assert search.errors == ()
    first, second = fake.requests
    assert first["method"] == "POST" and first["url"] == catalogue.STAC_SEARCH_URL
    assert first["body"]["collections"] == ["sentinel-2-l2a"]
    assert first["body"]["datetime"] == "2025-09-01T00:00:00Z/2025-09-08T23:59:59Z"
    assert first["body"]["bbox"] == pytest.approx(list(area.bounds))
    # The recorded responses carry shortened paging cursors: the repository's secret scan reads
    # any long quoted value after a "token" key as a credential.
    assert second["body"]["token"] == "pg2"
    # Relative orbit 61 sees only the western part of the tile, so the full-coverage orbit 18
    # scene ranks first although it is cloudier.
    full, partial = search.scenes
    assert full.id == "S2B_MSIL2A_20250904T032519_N0511_R018_T49UFQ_20250904T071543"
    assert partial.id == "S2B_MSIL2A_20250907T033539_N0511_R061_T49UFQ_20250907T060056"
    assert (full.area_coverage, partial.area_coverage) == pytest.approx((1.0, 0.7095), abs=1e-4)
    assert (full.cloud_cover, partial.cloud_cover) == pytest.approx((90.088099, 67.17844))
    for scene in search.scenes:
        assert scene.catalogue == "CDSE STAC" and scene.login == catalogue.CDSE_LOGIN
        (url,) = scene.download_urls
        assert url.startswith("https://download.dataspace.copernicus.eu/odata/v1/Products(")


def test_listing_is_bounded_and_says_what_it_left_out(area):
    fake = FakeCatalogue()
    search = catalogue.search_scenes(
        area, sensors=["AST_L1B", "SENTINEL2"], transport=fake, max_per_product=1
    )
    stac, cmr = fake.requests
    assert stac["body"]["limit"] == 1
    assert cmr["query"]["page_size"] == ["1"]
    assert list(search.incomplete) == [
        {"product": "S2_L2A", "listed": 1, "available": None},
        {"product": "AST_L1B v004", "listed": 1, "available": 3},
    ]
    assert len(search.scenes) == 2
    with pytest.raises(ValueError, match="max_per_product"):
        catalogue.search_scenes(area, transport=fake, max_per_product=0)


def test_a_failed_catalogue_is_reported_and_the_others_are_still_listed(tmp_path, area):
    refusal = catalogue.HttpResponse(
        400,
        {"content-type": "application/json"},
        b'{"errors":["West must be within [-180.0] and [180.0] but was [200.0]."]}',
    )
    fake = FakeCatalogue(
        {
            ("AST_L1B", "004", None): refusal,
            ("EMITL2ARFL", "001", None): urllib.error.URLError("connection refused"),
            ("EMITL2BMIN", "001", None): catalogue.HttpResponse(200, {}, b"<html>busy</html>"),
        }
    )
    search = catalogue.search_scenes(area, sensors=["ASTER", "ASTER_GED", "EMIT"], transport=fake)
    errors = {item["product"]: item["error"] for item in search.errors}
    assert "HTTP 400" in errors["AST_L1B v004"] and "West must be within" in errors["AST_L1B v004"]
    assert "connection refused" in errors["EMIT_L2A v001"]
    assert "did not return JSON" in errors["EMIT_L2B v001"]
    assert [scene.id for scene in search.scenes] == ["AG100.v003.50.113.0001"]
    assert "2000-2008" in search.scenes[0].notes[0]
    ged_request = next(item for item in fake.requests if item["query"]["short_name"] == ["AG100"])
    assert "temporal" not in ged_request["query"]
    listing = (catalogue.write_search(search, tmp_path)["Download_List.txt"]).read_text()
    assert "SEARCH INCOMPLETE" in listing and "West must be within" in listing


def test_reprocessed_acquisitions_are_marked_and_ecostress_limits_noted(area):
    search = catalogue.search_scenes(area, sensors=["ECOSTRESS"], transport=FakeCatalogue())
    scenes = {scene.id: scene for scene in search.scenes}
    newer = "ECOv003_L2G_LSTE_46239_012_20260831T174317_03"
    older = scenes["ECOv003_L2G_LSTE_46239_012_20260831T174317_02"]
    assert older.superseded_by == newer and scenes[newer].superseded_by is None
    ids = [scene.id for scene in search.scenes]
    assert ids.index(newer) < ids.index(older.id)
    tile = scenes["ECOv002_L2T_LSTE_16477_007_49UFQ_20210602T074620_0712_01"]
    assert any("three-band mode" in note and "2, 4, 5" in note for note in tile.notes)
    assert any("temperature context only" in note for note in tile.notes)
    assert all(url.endswith(".tif") for url in tile.download_urls)


def test_written_tables_hold_every_candidate_and_the_login_notes(tmp_path, area):
    search = catalogue.search_scenes(area, transport=FakeCatalogue())
    paths = catalogue.write_search(search, tmp_path / "search")
    assert set(paths) == set(catalogue.SEARCH_FILES)
    document = json.loads(paths["Scene_Search.json"].read_text(encoding="utf8"))
    assert len(document["scenes"]) == len(search.scenes) == 11
    assert {item["endpoint"] for item in document["catalogues"]} == {
        catalogue.CMR_GRANULES_URL,
        catalogue.STAC_SEARCH_URL,
    }
    with paths["Scene_Search.csv"].open(encoding="utf8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [row["id"] for row in rows] == [scene.id for scene in search.scenes]
    assert {row["product"] for row in rows} == {
        "S2_L2A",
        "AST_L1B",
        "AG100",
        "EMIT_L2A",
        "EMIT_L2B",
        "ECO_L2G_LSTE",
        "ECO_L2T_LSTE",
    }
    listing = paths["Download_List.txt"].read_text(encoding="utf8")
    assert catalogue.EARTHDATA_LOGIN in listing and catalogue.CDSE_LOGIN in listing
    urls = [line for line in listing.splitlines() if line and not line.startswith("#")]
    assert urls == [url for scene in search.scenes for url in scene.download_urls]
    emit = next(scene for scene in search.scenes if scene.product == "EMIT_L2A")
    assert {url.rsplit("/", 1)[-1].split("_001_")[0] for url in emit.download_urls} == {
        "EMIT_L2A_RFL",
        "EMIT_L2A_RFLUNCERT",
        "EMIT_L2A_MASK",
    }


def test_unknown_sensors_and_reversed_dates_are_refused(area):
    with pytest.raises(ValueError, match="unknown sensors"):
        catalogue.select_products(["LANDSAT"])
    assert {item.key for item in catalogue.select_products(["aster"])} == {
        "AST_L1B",
        "AST_07XT",
        "AST_05",
    }
    with pytest.raises(ValueError, match="after its end"):
        catalogue.search_scenes(area, start=date(2020, 1, 2), end=date(2020, 1, 1))


def test_provider_names_group_files_and_reprocessings_of_one_acquisition():
    rfl = _parse("EMIT_L2A_RFL_001_20260406T033155_2609602_016.nc")
    mask = _parse("EMIT_L2A_MASK_001_20260406T033155_2609602_016.nc")
    minerals = _parse("EMIT_L2B_MIN_001_20260406T033155_2609602_016.nc")
    assert rfl.acquisition == mask.acquisition and (rfl.part, mask.part) == ("RFL", "MASK")
    assert minerals.product == "EMIT_L2B" and minerals.acquisition[1:] == rfl.acquisition[1:]
    assert provider_names.parse("EMIT_L2B_RFL_001_20260406T033155_2609602_016.nc") is None
    band = _parse("AST_05_00408032025022445_20251010163416_SRE_TIR_B10.tif")
    plane = _parse("AST_05_00408032025022445_SRE_TIR_QA_DataPlane2.tif")
    assert band.acquired is not None and band.version == "004"
    assert band.acquired.isoformat() == "2025-08-03T02:24:45+00:00"
    assert band.acquisition == plane.acquisition and plane.part == "QA_DataPlane2"
    assert _parse("AST_05_00408032025022445_20251010163416.cmr.json").suffix == ".cmr.json"
    l1b = _parse("AST_L1B_00408102001034705_20250211022406.hdf")
    assert l1b.product == "AST_L1B" and l1b.acquired is not None
    assert l1b.acquired.date() == date(2001, 8, 10)
    old = _parse("ECOv002_L2G_LSTE_46239_012_20260831T174317_0713_02.h5")
    new = _parse("ECOv003_L2G_LSTE_46239_012_20260831T174317_03.h5")
    assert old.acquisition == new.acquisition and new.processing > old.processing
    tile = _parse("ECOv003_L2T_LSTE_46164_015_49UFQ_20260826T214104_02_Emis4_err.tif")
    assert tile.product == "ECO_L2T_LSTE" and tile.part == "Emis4_err"
    assert provider_names.parse("ECOv003_L2G_LSTE_46164_015_49UFQ_20260826T214104_02.h5") is None
    safe = _parse("S2A_MSIL2A_20250901T033151_N0511_R018_T49UFQ_20250901T061016.SAFE.zip")
    assert safe.acquisition == ("S2_L2A", "20250901T033151", "49UFQ")
    ged = _parse("AG100.v003.50.113.0001.h5")
    assert ged.acquired is None and ged.acquisition == ("AG100", "50", "113")
    assert provider_names.parse("notes.docx") is None


def test_cli_search_writes_the_tables_and_fails_visibly(tmp_path, monkeypatch):
    area_path = _area_file(tmp_path / "licence.gpkg")
    fake = FakeCatalogue()
    monkeypatch.setattr(catalogue, "urllib_transport", fake)
    out = tmp_path / "search"
    result = CliRunner().invoke(
        app,
        [
            "satellite",
            "search",
            "--area",
            str(area_path),
            "--out",
            str(out),
            "--start",
            "2000-01-01",
            "--end",
            "2026-10-28",
            "--sensors",
            "ASTER,SENTINEL2",
        ],
    )
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["scenes"] == {"S2_L2A": 2, "AST_L1B v004": 3}
    assert all((out / name).is_file() for name in catalogue.SEARCH_FILES)
    monkeypatch.setattr(
        catalogue,
        "urllib_transport",
        FakeCatalogue({("AST_L1B", "004", None): urllib.error.URLError("offline")}),
    )
    failed = CliRunner().invoke(
        app,
        [
            "satellite",
            "search",
            "--area",
            str(area_path),
            "--out",
            str(out),
            "--sensors",
            "AST_L1B",
        ],
    )
    assert failed.exit_code == 1
    assert "offline" in failed.output
