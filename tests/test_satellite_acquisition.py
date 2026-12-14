"""Satellite acquisition offline: screening, catalogue file lists, verified downloads, filing.

Every HTTP exchange is answered by a fake; no test reaches a network.
"""

from __future__ import annotations

import dataclasses
import hashlib
import io
import json
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime
from pathlib import Path
from typing import cast
from urllib.parse import parse_qs, urlsplit

import geopandas as gpd
import numpy as np
import pytest
import shapely
from shapely.geometry import box, mapping
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.core import logins
from mining_pipeline.core.logins import Login
from mining_pipeline.core.remote_sensing import (
    acquisition,
    catalogue,
    downloads,
    emit_screening,
)
from mining_pipeline.core.remote_sensing.catalogue import HttpResponse, SceneCandidate, SceneSearch
from mining_pipeline.core.remote_sensing.downloads import Answer, DownloadError, LoginRefused

REPOSITORY = Path(__file__).resolve().parents[1]
LAYOUT_FILE = REPOSITORY / "config" / "intake" / "satellite_filing_v10.json"
LICENCE_BOX = box(113.3367, 49.1005, 113.5839, 49.2561)
FILED = date(2026, 11, 4)
EMIT_A = "EMIT_L2A_RFL_001_20260607T032002_2615802_002"
EMIT_A_OTHER = "EMIT_L2A_RFL_001_20240526T084309_2414706_020"
EMIT_B = "EMIT_L2B_MIN_001_20260607T032002_2615802_002"
S2_CLEAR = "S2A_MSIL2A_20260914T043231_N0512_R133_T46TGR_20260914T073109"
S2_CLOUDY = "S2A_MSIL2A_20261004T043231_N0513_R133_T46TGR_20261004T104054"
TYPED = "never-written-anywhere"
ISSUED = "short-lived"


@pytest.fixture
def area_file(tmp_path) -> Path:
    path = tmp_path / "licence.gpkg"
    frame = gpd.GeoDataFrame({"name": ["licence"]}, geometry=[LICENCE_BOX], crs=4326)  # ty: ignore[no-matching-overload]
    frame.to_crs(32649).to_file(path, driver="GPKG")
    return path


@pytest.fixture
def area(area_file) -> catalogue.SearchArea:
    return catalogue.read_area(area_file)


def _scene(identifier: str, product: str, **facts) -> SceneCandidate:
    sentinel = product == "S2_L2A"
    collections = {"EMIT_L2A": "EMITL2ARFL", "EMIT_L2B": "EMITL2BMIN", "AG100": "AG100"}
    base = SceneCandidate(
        id=identifier,
        product=product,
        version=None if sentinel else "001",
        sensor="SENTINEL2" if sentinel else product.split("_")[0].replace("AG100", "ASTER_GED"),
        catalogue="CDSE STAC" if sentinel else "NASA CMR",
        collection="sentinel-2-l2a" if sentinel else collections[product],
        acquired="2026-06-07T03:20:02Z",
        cloud_cover=0.0,
        area_coverage=1.0,
        day_night=None,
        swir_usable=None,
        superseded_by=None,
        login="",
        download_urls=(),
        notes=(),
    )
    return dataclasses.replace(base, **facts)


def _search(area, *scenes: SceneCandidate) -> SceneSearch:
    return SceneSearch(area, None, None, (), tuple(scenes), (), (), {})


def _chosen(screened) -> dict[str, str]:
    return {item.scene.id: item.reason for item in screened if item.selected}


def test_screening_selects_the_clearest_scene_per_product_and_keeps_emit_pairs(area):
    search = _search(
        area,
        _scene(S2_CLOUDY, "S2_L2A", cloud_cover=5.0),
        _scene(S2_CLEAR, "S2_L2A", cloud_cover=1.0),
        _scene(
            "S2A_MSIL2A_20260914T043231_N0511_R133_T46TGR_20260914T060000",
            "S2_L2A",
            superseded_by=S2_CLEAR,
        ),
        _scene(EMIT_A_OTHER, "EMIT_L2A", cloud_cover=60.0, acquired="2024-05-26T08:43:09Z"),
        _scene(EMIT_A, "EMIT_L2A", area_coverage=0.2),
        _scene(EMIT_B, "EMIT_L2B", area_coverage=0.2),
        _scene("AG100.v003.49.113.0001", "AG100", area_coverage=0.6, cloud_cover=None),
        _scene("AG100.v003.50.113.0001", "AG100", area_coverage=0.4, cloud_cover=None),
    )
    screened = acquisition.screen_scenes(search, min_coverage=0.1)
    chosen = _chosen(screened)
    assert set(chosen) == {
        S2_CLEAR,
        EMIT_A_OTHER,
        EMIT_B,
        EMIT_A,
        "AG100.v003.49.113.0001",
        "AG100.v003.50.113.0001",
    }
    assert "its MASK file is the L2B pixel quality" in chosen[EMIT_A]
    by_id = {item.scene.id: item for item in screened}
    assert by_id[S2_CLOUDY].reason == "ranked below the selected scene(s)"
    assert by_id[S2_CLEAR].estimated_clear == pytest.approx(0.99)
    superseded = by_id["S2A_MSIL2A_20260914T043231_N0511_R133_T46TGR_20260914T060000"]
    assert not superseded.eligible and "newer processing" in superseded.reason

    measured: dict[tuple[str, ...], float] = {
        ("20240526T084309", "2414706", "020"): 0.1,
        ("20260607T032002", "2615802", "002"): 0.2,
    }
    masked = {
        item.scene.id: item for item in acquisition.screen_scenes(search, mask_clear=measured)
    }
    assert masked[EMIT_A].selected and masked[EMIT_A].mask_clear == 0.2
    assert not masked[EMIT_A_OTHER].selected

    strict = _chosen(acquisition.screen_scenes(search, max_cloud=50, min_coverage=0.5))
    assert EMIT_A_OTHER not in strict and EMIT_A not in strict
    assert {"AG100.v003.49.113.0001", "AG100.v003.50.113.0001"} <= set(strict)
    candidates = acquisition.emit_mask_candidates(screened, limit=1)
    assert [scene.id for scene in candidates] == [EMIT_A_OTHER]


def test_an_aster_l1b_brings_the_surface_reflectance_of_its_own_acquisition(area):
    """AST_07XT is read in place of its L1B's VNIR and SWIR, so it is fetched with the L1B
    chosen and never ranked on its own."""

    chosen_l1b = "AST_L1B_00408102001034705_20250211022406"
    other_l1b = "AST_L1B_00410052004033830_20250401141400"
    own = "AST_07XT_00408102001034705_20250211025820"
    other = "AST_07XT_00410052004033830_20250211025821"
    collections = {"AST_L1B": "AST_L1B", "AST_07XT": "AST_07XT"}

    def aster(identifier, product, **facts):
        scene = _scene(identifier, "EMIT_L2A", **facts)
        return dataclasses.replace(
            scene, product=product, sensor="ASTER", collection=collections[product], version="004"
        )

    search = _search(
        area,
        aster(chosen_l1b, "AST_L1B", cloud_cover=0.0),
        aster(other_l1b, "AST_L1B", cloud_cover=40.0),
        aster(own, "AST_07XT", cloud_cover=0.0),
        aster(other, "AST_07XT", cloud_cover=0.0, area_coverage=1.0),
    )
    screened = {item.scene.id: item for item in acquisition.screen_scenes(search)}
    assert {key for key, item in screened.items() if item.selected} == {chosen_l1b, own}
    assert chosen_l1b in screened[own].reason
    assert "taken only with the selected AST_L1B" in screened[other].reason


def test_named_scenes_are_selected_exactly_and_unknown_names_refused(area):
    search = _search(area, _scene(S2_CLEAR, "S2_L2A"), _scene(S2_CLOUDY, "S2_L2A", cloud_cover=9))
    chosen = _chosen(acquisition.screen_scenes(search, scene_ids=[S2_CLOUDY]))
    assert chosen == {S2_CLOUDY: "named for download"}
    with pytest.raises(ValueError, match="not found by the search"):
        acquisition.screen_scenes(search, scene_ids=["S2Z_MSIL2A_unknown"])


def _umm(granule: str, files: dict[str, bytes]) -> dict:
    return {
        "GranuleUR": granule,
        "CollectionReference": {"ShortName": "EMITL2ARFL", "Version": "001"},
        "DataGranule": {
            "ArchiveAndDistributionInformation": [
                {
                    "Name": name,
                    "SizeInBytes": len(data),
                    "Checksum": {"Value": hashlib.sha512(data).hexdigest(), "Algorithm": "SHA-512"},
                }
                for name, data in files.items()
            ]
        },
        "RelatedUrls": [
            *(
                {
                    "URL": f"https://data.lpdaac.earthdatacloud.nasa.gov/x/{granule}/{name}",
                    "Type": "GET DATA",
                }
                for name in files
            ),
            {
                "URL": f"s3://lp-prod-protected/x/{granule}/{next(iter(files))}",
                "Type": "GET DATA VIA DIRECT ACCESS",
            },
            {
                "URL": f"https://data.lpdaac.earthdatacloud.nasa.gov/x/{granule}.png",
                "Type": "GET RELATED VISUALIZATION",
            },
        ],
    }


EMIT_FILES = {
    f"{EMIT_A}.nc": b"reflectance-bytes",
    f"{EMIT_A.replace('_RFL_', '_RFLUNCERT_')}.nc": b"uncertainty-bytes",
    f"{EMIT_A.replace('_RFL_', '_MASK_')}.nc": b"mask-bytes",
}
S2_BYTES = b"PK-not-really-a-zip"


class FakeCatalogue:
    """Answers the catalogue requests a plan makes: CMR UMM-G and CDSE OData."""

    def __init__(self, umm: dict[str, dict] | None = None):
        self.umm = umm if umm is not None else {EMIT_A: _umm(EMIT_A, EMIT_FILES)}
        self.urls: list[str] = []

    def __call__(self, request: urllib.request.Request) -> HttpResponse:
        url = urlsplit(request.full_url)
        query = parse_qs(url.query)
        self.urls.append(request.full_url)
        if url.path.endswith("granules.umm_json"):
            record = self.umm.get(query["readable_granule_name"][0])
            items = [{"umm": record}] if record else []
            return HttpResponse(200, {}, json.dumps({"items": items}).encode())
        if url.netloc == "catalogue.dataspace.copernicus.eu":
            assert query["$filter"] == [f"Name eq '{S2_CLEAR}.SAFE'"]
            product = {
                "Id": "c3edeb72-8f78-4830-98fe-b2ee045987c3",
                "Name": f"{S2_CLEAR}.SAFE",
                "ContentLength": len(S2_BYTES),
                "Checksum": [
                    {"Algorithm": "MD5", "Value": hashlib.md5(S2_BYTES).hexdigest()},
                    {"Algorithm": "BLAKE3", "Value": "ignored"},
                ],
            }
            return HttpResponse(200, {}, json.dumps({"value": [product]}).encode())
        return search_answer(request)


@pytest.mark.licence_config
def test_files_come_from_the_catalogues_with_size_checksum_and_archive_folder(area):
    layout = acquisition.load_layout(LAYOUT_FILE)
    fake = FakeCatalogue()
    scenes = [
        _scene(EMIT_A, "EMIT_L2A"),
        _scene(S2_CLEAR, "S2_L2A", acquired="2026-09-14T04:32:31Z"),
    ]
    files, records, errors = acquisition.scene_files(scenes, layout, filed=FILED, transport=fake)
    assert errors == []
    emit = [item for item in files if item.product == "EMIT_L2A"]
    assert sorted(item.name for item in emit) == sorted(EMIT_FILES)
    assert {item.checksum_algorithm for item in emit} == {"SHA-512"}
    assert all(
        item.size == len(EMIT_FILES[item.name]) and item.login == "earthdata" for item in emit
    )
    assert emit[0].destination == (
        "2. Remote Sensing/2.1 Satellite Imagery/2.1.9 Other Imagery/01. Raw Data Collection/"
        f"Provider Products 2026-11-04/EMITL2ARFL/{EMIT_A}"
    )
    sentinel = next(item for item in files if item.product == "S2_L2A")
    assert sentinel.name == f"{S2_CLEAR}.SAFE.zip"
    assert sentinel.url.endswith("Products(c3edeb72-8f78-4830-98fe-b2ee045987c3)/$value")
    assert (sentinel.checksum_algorithm, sentinel.size, sentinel.login) == (
        "MD5",
        len(S2_BYTES),
        "copernicus",
    )
    assert sentinel.destination.endswith(
        "2.1.2 Sentinel-2/01. Raw Data Collection/2026/Whole Area/Source Imagery"
    )
    assert [record.granule for record in records] == [EMIT_A]

    missing, _, failures = acquisition.scene_files(
        [_scene(EMIT_A_OTHER, "EMIT_L2A")], layout, filed=FILED, transport=FakeCatalogue(umm={})
    )
    assert missing == [] and failures[0]["scene"] == EMIT_A_OTHER


@pytest.mark.licence_config
def test_the_filing_layout_refuses_unknown_placeholders_and_products(tmp_path):
    path = tmp_path / "layout.json"
    path.write_text(
        json.dumps({"format_version": "1.0.0", "folders": {"S2_L2A": "x/{tile}"}}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="not usable"):
        acquisition.load_layout(path)
    layout = acquisition.load_layout(LAYOUT_FILE)
    with pytest.raises(ValueError, match="declares no folder for LANDSAT"):
        layout.folder("LANDSAT", granule="g", collection="c", year="2026", filed=FILED)


def _planned(name: str, data: bytes, *, algorithm="SHA-512", size=True) -> acquisition.PlannedFile:
    digest = (
        hashlib.sha512(data).hexdigest()
        if algorithm == "SHA-512"
        else hashlib.md5(data).hexdigest()
    )
    return acquisition.PlannedFile(
        scene=EMIT_A,
        product="EMIT_L2A",
        version="001",
        collection="EMITL2ARFL",
        catalogue="NASA CMR",
        granule=EMIT_A,
        name=name,
        url=f"https://data.lpdaac.earthdatacloud.nasa.gov/x/{name}",
        size=len(data) if size else None,
        checksum_algorithm=algorithm,
        checksum=digest,
        login="earthdata",
        destination=f"2. Remote Sensing/Provider Products/EMITL2ARFL/{EMIT_A}",
        catalogue_query="https://cmr.earthdata.nasa.gov/search/granules.umm_json?x=1",
    )


class Dropping(io.BytesIO):
    """A body whose connection drops after ``limit`` bytes."""

    def __init__(self, data: bytes, limit: int):
        super().__init__(data)
        self.limit = limit

    def read(self, size: int | None = -1, /) -> bytes:
        if self.tell() >= self.limit:
            raise ConnectionResetError("connection reset by peer")
        wanted = self.limit - self.tell()
        return super().read(min(size, wanted) if size is not None and size > 0 else wanted)


class FakeServer:
    """Serves one file's bytes, honouring Range, with scripted failures first."""

    def __init__(self, data: bytes, *script):
        self.data = data
        self.script = list(script)
        self.requests: list[urllib.request.Request] = []

    def __call__(self, request: urllib.request.Request) -> Answer:
        self.requests.append(request)
        step = self.script.pop(0) if self.script else "ok"
        start = int((request.get_header("Range") or "bytes=0-")[6:].rstrip("-"))
        body = self.data[start:]
        headers = {"content-length": str(len(body)), "content-type": "application/octet-stream"}
        if start:
            headers["content-range"] = f"bytes {start}-{len(self.data) - 1}/{len(self.data)}"
        status = 206 if start else 200
        if step == "drop":
            return Answer(status, headers, Dropping(body, len(body) // 2))
        if isinstance(step, int):
            return Answer(step, {"content-type": "text/plain"}, io.BytesIO(b"no"))
        if step == "html":
            return Answer(200, {"content-type": "text/html; charset=utf-8"}, io.BytesIO(b"<html>"))
        if step == "corrupt":
            return Answer(200, headers, io.BytesIO(bytes(len(body))))
        return Answer(status, headers, io.BytesIO(body))


def test_an_interrupted_download_resumes_and_is_verified_against_the_catalogue(tmp_path):
    data = bytes(range(256)) * 40
    server = FakeServer(data, "drop")
    pauses: list[float] = []
    wanted = _planned("granule.nc", data)
    got = downloads.fetch(wanted, tmp_path, server, sleep=pauses.append, wait_s=5)
    assert got.status == "resumed"
    assert (tmp_path / "granule.nc").read_bytes() == data
    assert not (tmp_path / "granule.nc.part").exists()
    assert server.requests[1].get_header("Range") == f"bytes={len(data) // 2}-"
    assert got.sha256 == hashlib.sha256(data).hexdigest()
    assert got.verification == "size and SHA-512 equal the catalogue's"
    assert pauses == [5]
    again = downloads.fetch(wanted, tmp_path, FakeServer(b""), sleep=pauses.append)
    assert again.status == "present"


def test_throttling_is_waited_out_but_refusals_and_sign_in_pages_stop(tmp_path):
    data = b"emissivity"
    pauses: list[float] = []
    got = downloads.fetch(
        _planned("a.tif", data),
        tmp_path,
        FakeServer(data, 400, 503),
        sleep=pauses.append,
        wait_s=90,
    )
    assert got.status == "downloaded" and pauses == [90, 180]
    for step, error in ((401, "refused the login"), ("html", "web page")):
        server = FakeServer(data, step)
        with pytest.raises(LoginRefused, match=error):
            downloads.fetch(_planned(f"{step}.tif", data), tmp_path, server, sleep=pauses.append)
        assert len(server.requests) == 1


def test_bytes_that_never_match_the_checksum_are_not_kept(tmp_path):
    data = b"the catalogue's bytes"
    server = FakeServer(data, "corrupt", "corrupt", "corrupt")
    with pytest.raises(DownloadError, match="not downloaded and verified after 3 attempts"):
        downloads.fetch(_planned("b.nc", data), tmp_path, server, attempts=3, sleep=lambda _: None)
    assert list(tmp_path.iterdir()) == []


def test_a_file_without_published_size_or_checksum_is_recorded_as_unverified(tmp_path):
    data = b"ged-tile"
    wanted = dataclasses.replace(
        _planned("c.h5", data), size=None, checksum=None, checksum_algorithm=None
    )
    got = downloads.fetch(wanted, tmp_path, FakeServer(data), sleep=lambda _: None)
    assert got.verification == "no size or checksum published; not verified"


class CapturingOpener:
    def __init__(self):
        self.requests: list[urllib.request.Request] = []

    def open(self, request, timeout=None):
        self.requests.append(request)
        response = io.BytesIO(b"")
        response.status = 200  # ty: ignore[unresolved-attribute]
        response.headers = {}  # ty: ignore[unresolved-attribute]
        return response


def test_the_earthdata_login_goes_to_the_login_host_and_nowhere_else():
    login = Login("nasa-user", TYPED)
    handler = downloads._AuthorisedRedirect(downloads.earthdata_authorisation(login))
    data_request = urllib.request.Request("https://data.lpdaac.earthdatacloud.nasa.gov/x.nc")
    to_login = handler.redirect_request(
        data_request, None, 302, "Found", {}, "https://urs.earthdata.nasa.gov/oauth/authorize?c=1"
    )
    assert to_login.get_header("Authorization").startswith("Basic ")
    back = handler.redirect_request(
        to_login, None, 302, "Found", {}, "https://data.lpdaac.earthdatacloud.nasa.gov/login?code=x"
    )
    signed = handler.redirect_request(
        back, None, 307, "Temporary", {}, "https://d1.cloudfront.net/x.nc?Signature=y"
    )
    assert back.get_header("Authorization") is None and signed.get_header("Authorization") is None
    plain = handler.redirect_request(
        data_request, None, 302, "Found", {}, "http://urs.earthdata.nasa.gov/oauth/authorize"
    )
    assert plain.get_header("Authorization") is None
    opener = CapturingOpener()
    downloads._sender(cast(urllib.request.OpenerDirector, opener))(
        urllib.request.Request("https://data.lpdaac.earthdatacloud.nasa.gov/x")
    )
    assert opener.requests[0].get_header("Authorization") is None
    assert opener.requests[0].get_header("User-agent") == "mining-pipeline-satellite-intake"


def test_a_copernicus_token_is_sent_only_to_copernicus_hosts_and_errors_hide_the_login():
    sent: list[urllib.request.Request] = []

    def token_service(status: int):
        def answer(request):
            sent.append(request)
            return HttpResponse(status, {}, json.dumps({"access_token": ISSUED}).encode())

        return answer

    login = Login("owner@example.org", TYPED)
    assert downloads.cdse_access(login, token_service(200)) == ISSUED
    form = parse_qs(sent[0].data.decode())  # ty: ignore[unresolved-attribute]
    assert form["grant_type"] == ["password"] and form["client_id"] == ["cdse-public"]
    with pytest.raises(LoginRefused) as refused:
        downloads.cdse_access(login, token_service(401))
    assert TYPED not in str(refused.value) and "HTTP 401" in str(refused.value)
    bearer = downloads.cdse_authorisation(ISSUED)
    assert bearer("download.dataspace.copernicus.eu") == f"Bearer {ISSUED}"
    assert bearer("zipper.dataspace.copernicus.eu") == f"Bearer {ISSUED}"
    assert bearer("dataspace.copernicus.eu.example.com") is None
    assert bearer("s3.example.com") is None


def _fetched(path: Path, data: bytes) -> downloads.Fetched:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return downloads.Fetched(
        path,
        len(data),
        hashlib.sha256(data).hexdigest(),
        "size and SHA-512 equal the catalogue's",
        "downloaded",
    )


def test_filing_adds_each_file_with_its_provenance_and_never_replaces_one(tmp_path):
    archive = tmp_path / "archive"
    data = b"mask-bytes"
    item = _planned(f"{EMIT_A.replace('_RFL_', '_MASK_')}.nc", data)
    staged = tmp_path / "staging" / item.granule / item.name
    record = acquisition.CatalogueRecord(
        EMIT_A, item.destination, item.catalogue_query, {"GranuleUR": EMIT_A}
    )
    now = datetime(2026, 11, 4, 9, 30, tzinfo=UTC)
    results = acquisition.file_downloads(
        [item], {item.name: _fetched(staged, data)}, archive, [record], now=now
    )
    target = acquisition.filed_copy(item, archive)
    assert target.read_bytes() == data and not staged.exists()
    provenance = json.loads(
        target.with_name(target.name + ".provenance.json").read_text(encoding="utf-8")
    )
    assert provenance["url"] == item.url
    assert provenance["sha256"] == hashlib.sha256(data).hexdigest()
    assert provenance["catalogue_checksum"]["algorithm"] == "SHA-512"
    assert provenance["verified"] == "size and SHA-512 equal the catalogue's"
    assert provenance["filed_at"] == "2026-11-04T09:30:00Z"
    assert (target.parent / f"{EMIT_A}.cmr.json").is_file()
    assert [result["status"] for result in results] == ["filed", "filed"]
    assert acquisition.archive_holding(item, archive) is not None

    again = acquisition.file_downloads(
        [item], {item.name: _fetched(staged, data)}, archive, [record]
    )
    assert again == [{"file": str(target), "status": "already filed with the same bytes"}]

    other = _planned("other.nc", b"new")
    target.write_bytes(b"changed")
    with pytest.raises(acquisition.FilingError, match="nothing was filed"):
        acquisition.file_downloads(
            [other, item],
            {
                other.name: _fetched(tmp_path / "s" / "other.nc", b"new"),
                item.name: _fetched(staged, data),
            },
            archive,
        )
    assert not acquisition.filed_copy(other, archive).exists()


def _archive_copy(archive: Path, item: acquisition.PlannedFile, data: bytes) -> Path:
    target = acquisition.filed_copy(item, archive)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


def _filing_record(target: Path, data: bytes, granule: str) -> None:
    record = {"granule": granule, "sha256": hashlib.sha256(data).hexdigest()}
    target.with_name(target.name + ".provenance.json").write_text(
        json.dumps(record), encoding="utf-8"
    )


def test_an_archive_copy_counts_as_held_only_when_its_bytes_are_shown_to_be_the_catalogues(
    tmp_path,
):
    """INT-01: a copy of the right name and size is not the catalogue's file until its bytes
    pass the check a fresh download passes, and agree with what the archive recorded filing it."""

    archive = tmp_path / "archive"
    data = b"abcd"
    item = _planned("granule.nc", data)
    assert acquisition.archive_holding(item, archive) is None

    target = _archive_copy(archive, item, b"bad!")
    assert acquisition.archive_holding(item, archive) is None, "same size, other bytes"

    target.write_bytes(data[:2])
    assert acquisition.archive_holding(item, archive) is None, "an interrupted transfer"

    target.write_bytes(data)
    assert acquisition.archive_holding(item, archive) == "size and SHA-512 equal the catalogue's"

    _filing_record(target, b"what was filed first", item.granule)
    assert acquisition.archive_holding(item, archive) is None, "changed since it was filed"
    _filing_record(target, data, "another granule")
    assert acquisition.archive_holding(item, archive) is None, "same name, other granule"
    _filing_record(target, data, item.granule)
    assert acquisition.archive_holding(item, archive) == (
        "size and SHA-512 equal the catalogue's; SHA-256 equals the archive's filing record"
    )

    unpublished = dataclasses.replace(item, size=None, checksum=None, checksum_algorithm=None)
    assert acquisition.archive_holding(unpublished, archive) == (
        "no size or checksum published; SHA-256 equals the archive's filing record"
    )
    target.with_name(target.name + ".provenance.json").unlink()
    assert acquisition.archive_holding(unpublished, archive) is None, "no evidence of identity"
    sized_only = dataclasses.replace(item, checksum=None, checksum_algorithm=None)
    assert acquisition.archive_holding(sized_only, archive) is None, "size alone is no identity"

    target.write_bytes(b"")
    _filing_record(target, b"", item.granule)
    assert acquisition.archive_holding(unpublished, archive) is None, "an empty file"


def test_a_copy_that_is_not_held_is_downloaded_again_and_never_overwritten(tmp_path):
    """INT-01: a same-size copy with other bytes stops the filing and stays as it was."""

    archive = tmp_path / "archive"
    data = b"abcd"
    item = _planned("granule.nc", data)
    target = _archive_copy(archive, item, b"bad!")
    pending = [entry for entry in [item] if acquisition.archive_holding(entry, archive) is None]
    assert pending == [item]
    staged = tmp_path / "staging" / item.granule / item.name
    with pytest.raises(acquisition.FilingError, match="already holds different files"):
        acquisition.file_downloads(pending, {item.name: _fetched(staged, data)}, archive)
    assert target.read_bytes() == b"bad!"
    assert not target.with_name(target.name + ".provenance.json").exists()


def _emit_files(folder: Path, *, cloudy_columns: int) -> tuple[Path, Path]:
    import h5py

    lon, lat = np.meshgrid(np.linspace(113.2, 113.7, 20), np.linspace(49.35, 49.0, 20))
    mask = np.zeros((20, 20, 8), dtype="float32")
    mask[:, :cloudy_columns, 0] = 1.0
    mask[..., 5] = 0.3
    wavelengths = np.linspace(380.0, 2500.0, 285)
    cube = np.full((20, 20, 285), 0.3, dtype="float32")
    cube[..., np.argmin(np.abs(wavelengths - 660))] = 0.1
    cube[..., np.argmin(np.abs(wavelengths - 2200))] = 0.27
    paths = folder / "mask.nc", folder / "rfl.nc"
    for path, dataset in zip(paths, (("mask", mask), ("reflectance", cube)), strict=True):
        with h5py.File(path, "w") as handle:
            handle[dataset[0]] = dataset[1]
            handle["location/lat"] = lat
            handle["location/lon"] = lon
            handle["sensor_band_parameters/wavelengths"] = wavelengths
            handle["sensor_band_parameters/good_wavelengths"] = np.ones(285)
    return paths


def test_emit_clear_cover_is_measured_on_the_mask_over_the_area(tmp_path, area):
    mask, reflectance = _emit_files(tmp_path, cloudy_columns=10)
    lon, lat = np.meshgrid(np.linspace(113.2, 113.7, 20), np.linspace(49.35, 49.0, 20))
    inside = shapely.contains_xy(area.geometry, lon, lat)
    clear = inside.copy()
    clear[:, :10] = False
    cover = emit_screening.mask_cover(mask, area)
    assert (cover.pixels_in_area, cover.clear_pixels) == (int(inside.sum()), int(clear.sum()))
    assert cover.clear_of_observed == pytest.approx(clear.sum() / inside.sum(), abs=1e-4)
    assert cover.clear_of_area == pytest.approx(clear.sum() * 3600 / area.area_m2, abs=1e-4)
    look = emit_screening.spectral_look(reflectance, mask, area)
    assert look["clear_pixels"] == int(clear.sum())
    assert look["ndvi_median"] == pytest.approx(0.5)
    features = {item["name"]: item for item in look["features"]}
    assert features["EMIT_AlOH_Sericite_2p20um"]["share_at_least_2pct"] == 1.0
    assert features["EMIT_Ferric_0p88um"]["share_at_least_2pct"] == 0.0


def test_the_spectral_look_measures_band_depth_as_the_processed_feature_does(tmp_path, area):
    """SAT-10: the screening report had its own continuum arithmetic and let a slightly
    negative centre reflectance through, so shoulders of 0.01 around -0.005 read as a depth of
    1.5, which the processed feature leaves without a value. Both now pick their bands and
    compute the depth with one implementation, and a pixel without a usable depth is left out
    of the share and counted."""

    import h5py

    from mining_pipeline.core.remote_sensing.download_specs import EMIT_L2A_FEATURES
    from mining_pipeline.core.remote_sensing.spectral_features import (
        continuum_depth,
        feature_bands,
    )

    mask, reflectance = _emit_files(tmp_path, cloudy_columns=10)
    with h5py.File(reflectance, "a") as handle:
        wavelengths = handle["sensor_band_parameters/wavelengths"][:] / 1000.0
        good = np.ones(len(wavelengths), bool)
        feature = next(f for f in EMIT_L2A_FEATURES if f["name"] == "EMIT_AlOH_Sericite_2p20um")
        (left, centre, right), fraction = feature_bands(wavelengths, good, feature)
        cube = handle["reflectance"][...]
        cube[:, 12:, [left, right]] = 0.01
        cube[:, 12:, centre] = -0.005
        handle["reflectance"][...] = cube
    look = emit_screening.spectral_look(reflectance, mask, area)
    features = {item["name"]: item for item in look["features"]}
    aloh = features["EMIT_AlOH_Sericite_2p20um"]
    expected = continuum_depth(np.array([0.3]), np.array([0.27]), np.array([0.3]), fraction)
    assert aloh["median_depth"] == pytest.approx(float(expected[0]), abs=1e-4)
    assert aloh["pixels_without_depth"] > 0
    assert aloh["pixels_with_depth"] + aloh["pixels_without_depth"] == look["clear_pixels"]
    assert aloh["share_at_least_2pct"] == 1.0


@pytest.mark.parametrize(
    ("centres", "good", "match"),
    [
        ([2.15, 2.20, 2.25], [True, False, True], "three good bands"),
        ([2.15, 2.30, 2.40, 2.50], [True, True, True, True], "cannot resolve"),
        ([2.10, 2.30, 2.50], [True, True, True], "cannot resolve"),
    ],
)
def test_a_feature_needs_three_distinct_good_bands_within_its_tolerance(centres, good, match):
    """SAT-10: two requests resolving to one band, or a band beyond the tolerance, give no
    depth in either the processed feature or the spectral look."""

    from mining_pipeline.core.remote_sensing.spectral_features import feature_bands

    definition = {"left_um": 2.15, "center_um": 2.20, "right_um": 2.25, "max_distance_um": 0.04}
    with pytest.raises(ValueError, match=match):
        feature_bands(centres, good, definition)


@pytest.mark.parametrize(
    ("left", "centre", "right", "depth"),
    [
        (0.3, 0.3, 0.3, 0.0),
        (0.2, 0.15, 0.4, 0.5),
        (0.4, 0.15, 0.2, 0.5),
        (0.2, 0.1, 0.2, 0.5),
        (0.01, -0.005, 0.01, None),
        (0.0, 0.1, 0.0, None),
        (-0.1, 0.0, 0.1, None),
    ],
)
def test_band_depth_is_known_for_flat_and_sloping_continua_and_absent_where_unphysical(
    left, centre, right, depth
):
    from mining_pipeline.core.remote_sensing.spectral_features import (
        continuum_depth,
        feature_bands,
    )

    bands, fraction = feature_bands(
        [2.15, 2.20, 2.25],
        [True, True, True],
        {"left_um": 2.15, "center_um": 2.20, "right_um": 2.25, "max_distance_um": 0.01},
    )
    assert (bands, fraction) == ((0, 1, 2), pytest.approx(0.5))
    value = continuum_depth(np.array([left]), np.array([centre]), np.array([right]), fraction)[0]
    if depth is None:
        assert np.isnan(value)
    else:
        assert value == pytest.approx(depth)


# --- the command, end to end against fake catalogues and archives --------------------------


def _square() -> dict:
    return mapping(box(113.0, 48.9, 114.0, 49.5))


def search_answer(request: urllib.request.Request) -> HttpResponse:
    url = urlsplit(request.full_url)
    if url.netloc == "cmr.earthdata.nasa.gov":
        short_name = parse_qs(url.query)["short_name"][0]
        entries = []
        if short_name == "EMITL2ARFL":
            ring = "49.6 112.9 48.8 112.9 48.8 114.1 49.6 114.1 49.6 112.9"
            entries = [
                {
                    "producer_granule_id": EMIT_A,
                    "time_start": "2026-06-07T03:20:02.000Z",
                    "cloud_cover": "1",
                    "day_night_flag": "DAY",
                    "polygons": [[ring]],
                    "links": [
                        {
                            "rel": "http://esipfed.org/ns/fedsearch/1.1/data#",
                            "href": f"https://data.lpdaac.earthdatacloud.nasa.gov/x/{EMIT_A}/{name}",
                        }
                        for name in EMIT_FILES
                    ],
                }
            ]
        body = {"feed": {"entry": entries}}
        return HttpResponse(200, {"cmr-hits": str(len(entries))}, json.dumps(body).encode())
    item = {
        "type": "Feature",
        "id": S2_CLEAR,
        "geometry": _square(),
        "properties": {"datetime": "2026-09-14T04:32:31Z", "eo:cloud_cover": 0.5},
        "assets": {
            "Product": {
                "href": "https://download.dataspace.copernicus.eu/odata/v1/Products(c3edeb72)/$value",
                "type": "application/zip",
            }
        },
    }
    body = {"type": "FeatureCollection", "features": [item], "links": []}
    return HttpResponse(200, {}, json.dumps(body).encode())


def _no_login(*args, **kwargs):
    raise AssertionError("a plan must not ask for a login")


@pytest.mark.licence_config
def test_the_command_plans_without_logins_and_files_downloads_only_when_asked(
    tmp_path, area_file, monkeypatch
):
    archive, out = tmp_path / "archive", tmp_path / "work"
    archive.mkdir()
    monkeypatch.setattr(catalogue, "urllib_transport", FakeCatalogue())
    monkeypatch.setattr(logins, "earthdata_login", _no_login)
    monkeypatch.setattr(logins, "copernicus_login", _no_login)
    arguments = [
        "intake",
        "satellite",
        "--area",
        str(area_file),
        "--archive",
        str(archive),
        "--out",
        str(out),
        "--filing",
        str(LAYOUT_FILE),
        "--sensors",
        "EMIT,SENTINEL2",
        "--start",
        "2026-01-01",
        "--end",
        "2026-10-31",
    ]
    runner = CliRunner()
    planned = runner.invoke(app, arguments)
    assert planned.exit_code == 0, planned.output
    report = json.loads(planned.stdout)
    assert {item["id"] for item in report["selected"]} == {EMIT_A, S2_CLEAR}
    assert report["files"] == 4 and report["filed"] == []
    assert not (out / "staging").exists() and list(archive.iterdir()) == []
    plan = json.loads((out / "Acquisition_Plan.json").read_text(encoding="utf-8"))
    assert {item["name"] for item in plan["files"]} == {*EMIT_FILES, f"{S2_CLEAR}.SAFE.zip"}

    served = EMIT_FILES | {f"{S2_CLEAR}.SAFE.zip": S2_BYTES}

    def serve(request: urllib.request.Request) -> Answer:
        path = urllib.parse.unquote(urlsplit(request.full_url).path)
        name = next((key for key in served if path.endswith(key)), f"{S2_CLEAR}.SAFE.zip")
        data = served[name]
        return Answer(200, {"content-length": str(len(data))}, io.BytesIO(data))

    monkeypatch.setattr(logins, "earthdata_login", lambda console=None: Login("nasa", TYPED))
    monkeypatch.setattr(logins, "copernicus_login", lambda console=None: Login("esa", TYPED))
    monkeypatch.setattr(downloads, "earthdata_sender", lambda login: serve)
    monkeypatch.setattr(downloads, "cdse_senders", lambda login: lambda: serve)
    monkeypatch.setattr(downloads.time, "sleep", lambda _: None)
    fetched = runner.invoke(app, [*arguments, "--download"])
    assert fetched.exit_code == 0, fetched.output
    filed = json.loads(fetched.stdout)["filed"]
    assert sum(item["status"] == "filed" for item in filed) == 5
    sentinel = next(archive.rglob(f"{S2_CLEAR}.SAFE.zip"))
    assert sentinel.read_bytes() == S2_BYTES
    assert "2026/Whole Area/Source Imagery" in sentinel.parent.as_posix()
    assert (sentinel.parent / f"{S2_CLEAR}.SAFE.zip.provenance.json").is_file()
    for path in [*archive.rglob("*"), *out.rglob("*")]:
        if path.is_file():
            assert TYPED.encode() not in path.read_bytes(), path

    rerun = runner.invoke(app, [*arguments, "--download"])
    assert rerun.exit_code == 0, rerun.output
    again = json.loads(rerun.stdout)
    assert again["filed"] == []
    assert len(again["held"]) == 4
    assert all("equal the catalogue's" in item["verified"] for item in again["held"])
