"""Find public satellite scenes over an area, for the owner or the acquisition to choose from.

Two public catalogues are searched without a login: NASA's Common Metadata Repository (CMR) for
the LP DAAC ASTER, EMIT and ECOSTRESS collections, and the Copernicus Data Space Ecosystem
(CDSE) STAC API for Sentinel-2 L2A. The search downloads nothing. Each candidate keeps the
catalogue's identifier, acquisition time, cloud cover and download links, and the share of the
area its footprint covers; ``acquisition`` screens and selects from them, and downloads only
when asked.
"""

from __future__ import annotations

import csv
import http.client
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from mining_pipeline.core.datasets.values import optional_finite
from mining_pipeline.core.remote_sensing import provider_names

CMR_GRANULES_URL = "https://cmr.earthdata.nasa.gov/search/granules.json"
STAC_SEARCH_URL = "https://stac.dataspace.copernicus.eu/v1/search"
EARTHDATA_LOGIN = "NASA Earthdata Login (free): https://urs.earthdata.nasa.gov/"
CDSE_LOGIN = "Copernicus Data Space Ecosystem account (free): https://dataspace.copernicus.eu/"
SEARCH_FILES = ("Scene_Search.csv", "Scene_Search.json", "Download_List.txt")
_DATA_LINK = "http://esipfed.org/ns/fedsearch/1.1/data#"
_USER_AGENT = "mining-pipeline-satellite-search"
_TIMEOUT_S = 60.0
_MAX_RESPONSE_BYTES = 64 * 1024 * 1024
_CMR_PAGE = 200
_STAC_PAGE = 100
_MAX_PAGES = 50


@dataclass(frozen=True)
class CatalogueProduct:
    """One searchable collection. ``sensor`` and ``key`` are the names ``sensors`` selects by."""

    key: str
    sensor: str
    catalogue: str
    collection: str
    version: str | None
    spectral_range: str
    login: str
    dated: bool = True


# Collections confirmed on 2026-10-28 against CMR's public collection search
# (https://cmr.earthdata.nasa.gov/search/collections.json?short_name=<name>), which lists every
# published version of a short name with its provider (all LPCLOUD) and temporal extent:
# - AST_L1B: only version 004 is published; version 003 has been retired.
# - AST_05: version 004, 2000-03-04 to 2026-01-16.
# - AST_07XT: version 004, the surface reflectance of an L1B acquisition's VNIR and SWIR bands
#   with the SWIR crosstalk corrected (Iwasaki and Tonooka 2005), one GeoTIFF per band; it is
#   searched beside AST_L1B, which the geological mapping still reads for its thermal bands and
#   geometry (checked on CMR 2026-11-11: granule AST_07XT_00408102001034705_20250211025820).
# - AG100: version 003, the 2000-2008 ASTER GED composite in 1 x 1 degree tiles.
# - EMITL2ARFL and EMITL2BMIN: version 001 (2022-08-09 to 2026-08-31) is the granule layout the
#   hyperspectral adapter reads: RFL, RFLUNCERT and MASK in one granule, MIN and MINUNCERT in
#   another. Version 002 moves the masks to a separate EMITL2AMASK collection and drops the
#   orbit and scene numbers from its file names; the adapter has not been checked against it,
#   so it is not searched.
# - ECO_L2G_LSTE and ECO_L2T_LSTE: versions 002 and 003 are both published. Version 003 does
#   not reach back over the mission (a 2019 query over Nergui Undur found 105 v002 tiles and no
#   v003 ones), so both are searched and repeats of one acquisition are marked superseded.
# Sentinel-2 L2A is the collection "sentinel-2-l2a" of the CDSE STAC API, confirmed at
# https://stac.dataspace.copernicus.eu/v1/collections/sentinel-2-l2a (from 2015-06-27); a search
# there returns items whose "Product" asset is the zipped SAFE on download.dataspace.copernicus.eu.
PRODUCTS: tuple[CatalogueProduct, ...] = (
    CatalogueProduct(
        "S2_L2A", "SENTINEL2", "stac", "sentinel-2-l2a", None, "VNIR/SWIR", CDSE_LOGIN
    ),
    CatalogueProduct("AST_L1B", "ASTER", "cmr", "AST_L1B", "004", "VNIR/SWIR/TIR", EARTHDATA_LOGIN),
    CatalogueProduct("AST_07XT", "ASTER", "cmr", "AST_07XT", "004", "VNIR/SWIR", EARTHDATA_LOGIN),
    CatalogueProduct("AST_05", "ASTER", "cmr", "AST_05", "004", "TIR", EARTHDATA_LOGIN),
    CatalogueProduct(
        "AG100", "ASTER_GED", "cmr", "AG100", "003", "TIR", EARTHDATA_LOGIN, dated=False
    ),
    CatalogueProduct("EMIT_L2A", "EMIT", "cmr", "EMITL2ARFL", "001", "VNIR/SWIR", EARTHDATA_LOGIN),
    CatalogueProduct("EMIT_L2B", "EMIT", "cmr", "EMITL2BMIN", "001", "VNIR/SWIR", EARTHDATA_LOGIN),
    CatalogueProduct(
        "ECO_L2G_LSTE", "ECOSTRESS", "cmr", "ECO_L2G_LSTE", "003", "TIR", EARTHDATA_LOGIN
    ),
    CatalogueProduct(
        "ECO_L2G_LSTE", "ECOSTRESS", "cmr", "ECO_L2G_LSTE", "002", "TIR", EARTHDATA_LOGIN
    ),
    CatalogueProduct(
        "ECO_L2T_LSTE", "ECOSTRESS", "cmr", "ECO_L2T_LSTE", "003", "TIR", EARTHDATA_LOGIN
    ),
    CatalogueProduct(
        "ECO_L2T_LSTE", "ECOSTRESS", "cmr", "ECO_L2T_LSTE", "002", "TIR", EARTHDATA_LOGIN
    ),
)


class CatalogueError(RuntimeError):
    """A catalogue request failed or answered with something other than a search result."""


@dataclass(frozen=True)
class HttpResponse:
    status: int
    #: Header names in lower case: CMR sends ``cmr-hits``, other servers capitalise.
    headers: Mapping[str, str]
    body: bytes


Transport = Callable[[urllib.request.Request], HttpResponse]


def urllib_transport(request: urllib.request.Request) -> HttpResponse:
    """Send one request with the standard library; an HTTP error status is a response."""

    def lower(headers) -> dict[str, str]:
        return {str(name).lower(): str(value) for name, value in headers.items()}

    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_S) as response:
            body = response.read(_MAX_RESPONSE_BYTES + 1)
            return HttpResponse(response.status, lower(response.headers), body)
    except urllib.error.HTTPError as error:
        with error:
            return HttpResponse(error.code, lower(error.headers), error.read(4096))


def _projected_area(transformer, geometry) -> float:
    import numpy as np
    import shapely

    def project(xy):
        x, y = transformer.transform(xy[:, 0], xy[:, 1])
        return np.column_stack((x, y))

    return float(shapely.transform(geometry, project).area)


@dataclass(frozen=True)
class SearchArea:
    """The area as one WGS84 geometry, with a local projected CRS for measuring its parts."""

    path: Path
    geometry: Any
    bounds: tuple[float, float, float, float]
    projected_crs: Any
    area_m2: float
    transformer: Any = field(repr=False, compare=False)

    def coverage(self, footprint) -> float:
        """Share of the area inside a WGS84 footprint, measured in the local projected CRS.

        Footprint edges are straight lines in longitude and latitude. CMR draws geodetic polygon
        edges as great circles, which for a scene-sized footprint differ by a few hundred metres;
        that does not change which scenes are worth fetching.
        """
        from shapely import affinity

        overlap = self.geometry.intersection(footprint)
        # A footprint across the antimeridian is held with longitudes beyond 180 degrees, so the
        # area is also met there, shifted by a full turn.
        if footprint.bounds[2] > 180:
            shifted = affinity.translate(self.geometry, xoff=360).intersection(footprint)
            overlap = overlap.union(affinity.translate(shifted, xoff=-360))
        if overlap.is_empty:
            return 0.0
        return min(1.0, _projected_area(self.transformer, overlap) / self.area_m2)


def read_area(path: Path) -> SearchArea:
    """Read polygons of any declared CRS through the shared boundary reader."""
    from pyproj import Transformer

    from mining_pipeline.core.spatial.vector_io import (
        read_boundary_with_provenance,
        to_target_crs,
    )

    path = Path(path)
    result = read_boundary_with_provenance(path)
    if result.crs_evidence != "reader-reported":
        raise ValueError(f"{path} declares no coordinate reference system")
    frame = result.gdf
    if frame.empty or frame.geometry.isna().any() or frame.geometry.is_empty.any():
        raise ValueError(f"{path} holds no area geometry")
    if not frame.geom_type.isin(["Polygon", "MultiPolygon"]).all():
        raise ValueError(f"{path} must hold polygons, not {sorted(set(frame.geom_type))}")
    if not frame.geometry.is_valid.all():
        raise ValueError(f"{path} holds invalid polygons; repair them before searching")
    wgs84 = to_target_crs(frame, 4326)
    geometry = wgs84.geometry.union_all()
    projected = wgs84.estimate_utm_crs()
    transformer = Transformer.from_crs("EPSG:4326", projected, always_xy=True)
    area_m2 = _projected_area(transformer, geometry)
    if not area_m2 > 0:
        raise ValueError(f"{path} encloses no area")
    west, south, east, north = (float(value) for value in geometry.bounds)
    return SearchArea(
        path=path,
        geometry=geometry,
        bounds=(west, south, east, north),
        projected_crs=projected,
        area_m2=area_m2,
        transformer=transformer,
    )


@dataclass(frozen=True)
class SceneCandidate:
    id: str
    product: str
    version: str | None
    sensor: str
    catalogue: str
    collection: str
    acquired: str | None
    cloud_cover: float | None
    area_coverage: float | None
    day_night: str | None
    swir_usable: bool | None
    superseded_by: str | None
    login: str
    download_urls: tuple[str, ...]
    notes: tuple[str, ...]


@dataclass(frozen=True)
class SceneSearch:
    area: SearchArea
    start: date | None
    end: date | None
    products: tuple[CatalogueProduct, ...]
    scenes: tuple[SceneCandidate, ...]
    #: Products whose search failed: {"product", "version", "error"}.
    errors: tuple[dict[str, Any], ...]
    #: Products with more scenes than were listed: {"product", "version", "listed", "available"}.
    incomplete: tuple[dict[str, Any], ...]
    #: Catalogue results whose footprint reaches the area's bounding box but not the area.
    outside_area: dict[str, int]


def select_products(sensors: Sequence[str] | None) -> tuple[CatalogueProduct, ...]:
    """Collections named by sensor (``ASTER``) or product key (``AST_L1B``); all when empty."""
    wanted = {name.strip().upper() for name in sensors or () if name.strip()}
    if not wanted:
        return PRODUCTS
    known = {item.sensor for item in PRODUCTS} | {item.key for item in PRODUCTS}
    unknown = sorted(wanted - known)
    if unknown:
        raise ValueError(f"unknown sensors {unknown}; choose from {sorted(known)}")
    return tuple(item for item in PRODUCTS if item.sensor in wanted or item.key in wanted)


def _error_detail(body: bytes) -> str:
    text = body.decode("utf8", errors="replace").strip()
    try:
        document = json.loads(text)
    except ValueError:
        return text[:300] or "no response body"
    if isinstance(document, dict):
        for key in ("errors", "description", "detail", "message"):
            if document.get(key):
                value = document[key]
                return "; ".join(map(str, value)) if isinstance(value, list) else str(value)
    return text[:300]


def _exchange(
    transport: Transport, request: urllib.request.Request
) -> tuple[dict[str, Any], Mapping[str, str]]:
    label = f"{request.get_method()} {request.full_url}"
    try:
        response = transport(request)
    except (OSError, http.client.HTTPException) as error:
        raise CatalogueError(f"{label} failed: {getattr(error, 'reason', error)}") from error
    if len(response.body) > _MAX_RESPONSE_BYTES:
        raise CatalogueError(f"{label} returned more than {_MAX_RESPONSE_BYTES} bytes")
    if response.status != 200:
        raise CatalogueError(
            f"{label} returned HTTP {response.status}: {_error_detail(response.body)}"
        )
    try:
        document = json.loads(response.body)
    except ValueError as error:
        raise CatalogueError(f"{label} did not return JSON") from error
    if not isinstance(document, dict):
        raise CatalogueError(f"{label} returned JSON that is not an object")
    return document, response.headers


def _request(url: str, body: dict | None = None) -> urllib.request.Request:
    headers = {"Accept": "application/json", "User-Agent": _USER_AGENT}
    if body is None:
        return urllib.request.Request(url, headers=headers)
    headers["Content-Type"] = "application/json"
    return urllib.request.Request(
        url, data=json.dumps(body).encode("utf8"), headers=headers, method="POST"
    )


def get_json(url: str, transport: Transport | None = None) -> dict[str, Any]:
    """One public GET answered with a JSON object; any other answer is a CatalogueError."""

    document, _ = _exchange(transport or urllib_transport, _request(url))
    return document


def _instant(day: date | None, *, end: bool) -> str:
    if day is None:
        return ""
    return f"{day.isoformat()}T{'23:59:59' if end else '00:00:00'}Z"


def _cmr_entries(
    product: CatalogueProduct,
    area: SearchArea,
    start: date | None,
    end: date | None,
    transport: Transport,
    limit: int,
) -> tuple[list[dict], int | None]:
    """Granule entries over the area's bounding box, paged with CMR's search-after token."""
    west, south, east, north = area.bounds
    parameters = [
        ("short_name", product.collection),
        ("version", product.version or ""),
        ("bounding_box", f"{west},{south},{east},{north}"),
        ("page_size", str(min(limit, _CMR_PAGE))),
    ]
    if product.dated and (start or end):
        parameters.append(("temporal", f"{_instant(start, end=False)},{_instant(end, end=True)}"))
    url = f"{CMR_GRANULES_URL}?{urllib.parse.urlencode(parameters)}"
    entries: list[dict] = []
    hits: int | None = None
    cursor: str | None = None
    for _ in range(_MAX_PAGES):
        request = _request(url)
        if cursor:
            request.add_header("CMR-Search-After", cursor)
        document, headers = _exchange(transport, request)
        page = (
            document.get("feed", {}).get("entry")
            if isinstance(document.get("feed"), dict)
            else None
        )
        if not isinstance(page, list):
            raise CatalogueError(f"CMR answered {url} without a granule feed")
        if headers.get("cmr-hits", "").isdigit():
            hits = int(headers["cmr-hits"])
        entries.extend(item for item in page if isinstance(item, dict))
        cursor = headers.get("cmr-search-after")
        if (
            not page
            or not cursor
            or len(entries) >= limit
            or (hits is not None and len(entries) >= hits)
        ):
            break
    return entries[:limit], hits


def _stac_items(
    product: CatalogueProduct,
    area: SearchArea,
    start: date | None,
    end: date | None,
    transport: Transport,
    limit: int,
) -> tuple[list[dict], bool]:
    """Items over the area's bounding box, following the API's own ``next`` links."""
    body: dict[str, Any] = {
        "collections": [product.collection],
        "bbox": list(area.bounds),
        "limit": min(limit, _STAC_PAGE),
    }
    if start or end:
        body["datetime"] = f"{_instant(start, end=False) or '..'}/{_instant(end, end=True) or '..'}"
    host = urllib.parse.urlsplit(STAC_SEARCH_URL).netloc
    request = _request(STAC_SEARCH_URL, body)
    items: list[dict] = []
    for _ in range(_MAX_PAGES):
        document, _ = _exchange(transport, request)
        features = document.get("features")
        if document.get("type") != "FeatureCollection" or not isinstance(features, list):
            raise CatalogueError("the STAC search did not return a FeatureCollection")
        items.extend(item for item in features if isinstance(item, dict))
        following = next(
            (
                link
                for link in document.get("links", ())
                if isinstance(link, dict) and link.get("rel") == "next"
            ),
            None,
        )
        if following is None or not features:
            return items[:limit], False
        if len(items) >= limit:
            return items[:limit], True
        href = str(following.get("href", ""))
        if urllib.parse.urlsplit(href).netloc != host:
            raise CatalogueError(f"the STAC next link leaves {host}: {href}")
        if str(following.get("method", "GET")).upper() == "POST":
            page_body = following.get("body") or {}
            body = {**body, **page_body} if following.get("merge") else dict(page_body)
            request = _request(href, body)
        else:
            request = _request(href)
    return items[:limit], True


def _cmr_footprint(entry: dict):
    """CMR polygons are rings of "lat lon" pairs (outer ring first); boxes are "S W N E"."""
    from shapely.geometry import Polygon, box
    from shapely.ops import unary_union

    def ring(text: str):
        values = [float(value) for value in text.split()]
        points = [(values[index + 1], values[index]) for index in range(0, len(values) - 1, 2)]
        longitudes = [point[0] for point in points]
        if max(longitudes) - min(longitudes) > 180:
            points = [(lon + 360 if lon < 0 else lon, lat) for lon, lat in points]
        return points

    shapes = []
    for polygon in entry.get("polygons") or ():
        rings = [ring(text) for text in polygon]
        if rings and len(rings[0]) >= 3:
            shapes.append(Polygon(rings[0], rings[1:]).buffer(0))
    for text in entry.get("boxes") or ():
        south, west, north, east = (float(value) for value in text.split())
        shapes.append(box(west, south, east + 360 if east < west else east, north))
    merged = unary_union(shapes) if shapes else None
    return None if merged is None or merged.is_empty else merged


def acquired_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def aster_swir_notes(acquired: date) -> tuple[bool, list[str]]:
    """Whether an ASTER L1B acquisition's SWIR is usable, with the reason when it is in doubt.

    The dates are the ones the ASTER spectral processing applies, so the search, the
    specification notes and the processing agree.
    """
    from mining_pipeline.core.remote_sensing.aster_spectral import (
        SWIR_FAILURE_DATE,
        swir_saturation_advisory,
    )

    if acquired >= SWIR_FAILURE_DATE:
        return False, [
            "SWIR unusable: the ASTER SWIR detectors failed and SWIR acquired from "
            f"{SWIR_FAILURE_DATE.isoformat()} is saturated and striped; VNIR and TIR remain "
            "usable. Prefer an earlier scene for SWIR mapping."
        ]
    if swir_saturation_advisory(acquired):
        return True, [
            "SWIR falls in the May 2007-January 2008 saturation advisory: check the scene's "
            "SWIR for saturation and striping before relying on it"
        ]
    return True, []


def _notes(
    product: CatalogueProduct,
    acquired: datetime | None,
    day_night: str | None,
    urls: Sequence[str],
    *,
    has_footprint: bool,
) -> tuple[list[str], bool | None]:
    """Facts the owner needs before choosing the scene, and whether ASTER SWIR is usable."""
    from mining_pipeline.core.remote_sensing.thermal import (
        ecostress_acquired_bands,
        ecostress_band_mode,
    )

    notes: list[str] = []
    swir_usable: bool | None = None
    names = [url.rsplit("/", 1)[-1] for url in urls]
    if not has_footprint:
        notes.append("the catalogue gives no footprint, so area coverage is unknown")
    if not urls:
        notes.append("the catalogue lists no download link")
    if product.key in {"AST_L1B", "AST_07XT"} and acquired is not None:
        swir_usable, swir_notes = aster_swir_notes(acquired.date())
        if (day_night or "").upper() == "NIGHT":
            swir_usable = False
            notes.append("night acquisition: thermal infrared only, no VNIR or SWIR")
        notes.extend(swir_notes)
    if product.key == "AG100":
        notes.append("2000-2008 emissivity composite (climatology), not a dated acquisition")
    if product.key == "EMIT_L2A":
        missing = [
            kind for kind in ("RFLUNCERT", "MASK") if not any(f"_L2A_{kind}_" in n for n in names)
        ]
        if missing:
            notes.append(f"granule lists no {' or '.join(missing)} file")
    if product.key == "EMIT_L2B":
        notes.append(
            "pixel quality comes from the EMIT_L2A_MASK file of the same acquisition: "
            "download the EMIT L2A granule too"
        )
    if product.sensor == "ECOSTRESS" and acquired is not None:
        mode = ecostress_band_mode(acquired.date())
        bands = ", ".join(map(str, sorted(ecostress_acquired_bands(acquired.date()))))
        if mode == "three":
            notes.append(f"three-band mode: emissivity only in bands {bands}")
        elif mode == "mixed":
            notes.append(
                "acquired in the weeks of mixed three- and five-band modes (28 April to 17 May "
                f"2023): emissivity known only in bands {bands} unless the granule records "
                "five-band mode"
            )
        if product.key == "ECO_L2T_LSTE" and not any(re.search(r"_Emis\d\.tif$", n) for n in names):
            notes.append(
                "no band emissivity files (broadband EmisWB only): temperature context only"
            )
    return notes, swir_usable


def _candidate(
    product: CatalogueProduct,
    area: SearchArea,
    *,
    identifier: str,
    acquired_text: str | None,
    cloud_cover,
    footprint,
    day_night: str | None,
    urls: Sequence[str],
) -> SceneCandidate | None:
    coverage = None if footprint is None else area.coverage(footprint)
    if coverage == 0.0:
        return None
    acquired = acquired_time(acquired_text)
    notes, swir_usable = _notes(
        product, acquired, day_night, urls, has_footprint=footprint is not None
    )
    return SceneCandidate(
        id=identifier,
        product=product.key,
        version=product.version,
        sensor=product.sensor,
        catalogue="NASA CMR" if product.catalogue == "cmr" else "CDSE STAC",
        collection=product.collection,
        acquired=acquired.isoformat().replace("+00:00", "Z") if acquired else acquired_text,
        cloud_cover=optional_finite(cloud_cover),
        area_coverage=None if coverage is None else round(coverage, 4),
        day_night=day_night,
        swir_usable=swir_usable,
        superseded_by=None,
        login=product.login,
        download_urls=tuple(dict.fromkeys(urls)),
        notes=tuple(notes),
    )


def _from_cmr(product: CatalogueProduct, area: SearchArea, entry: dict) -> SceneCandidate | None:
    links = [
        str(link.get("href"))
        for link in entry.get("links", ())
        if isinstance(link, dict)
        and link.get("rel") == _DATA_LINK
        and not link.get("inherited")
        and str(link.get("href", "")).startswith("https://")
    ]
    return _candidate(
        product,
        area,
        identifier=str(entry.get("producer_granule_id") or entry.get("title") or entry.get("id")),
        acquired_text=entry.get("time_start"),
        cloud_cover=entry.get("cloud_cover"),
        footprint=_cmr_footprint(entry),
        day_night=entry.get("day_night_flag"),
        urls=links,
    )


def _from_stac(product: CatalogueProduct, area: SearchArea, item: dict) -> SceneCandidate | None:
    from shapely.geometry import shape

    properties = item.get("properties") or {}
    assets = item.get("assets") or {}
    product_asset = assets.get("Product") or next(
        (
            asset
            for asset in assets.values()
            if isinstance(asset, dict) and asset.get("type") == "application/zip"
        ),
        None,
    )
    urls = [str(product_asset["href"])] if product_asset and product_asset.get("href") else []
    geometry = item.get("geometry")
    return _candidate(
        product,
        area,
        identifier=str(item.get("id")),
        acquired_text=properties.get("datetime") or properties.get("start_datetime"),
        cloud_cover=properties.get("eo:cloud_cover"),
        footprint=shape(geometry).buffer(0) if geometry else None,
        day_night=None,
        urls=urls,
    )


def _mark_superseded(scenes: list[SceneCandidate]) -> list[SceneCandidate]:
    """Mark older processings of one acquisition, e.g. an ECOSTRESS tile in both v002 and v003."""
    groups: dict[tuple[str, ...], list[tuple[tuple[str, ...], int]]] = {}
    for index, scene in enumerate(scenes):
        parsed = provider_names.parse(scene.id)
        if parsed is not None:
            groups.setdefault(parsed.acquisition, []).append((parsed.processing, index))
    marked = list(scenes)
    for members in groups.values():
        newest = scenes[max(members)[1]].id
        for _processing, index in members:
            scene = scenes[index]
            if scene.id != newest:
                marked[index] = replace(
                    scene,
                    superseded_by=newest,
                    notes=(*scene.notes, f"newer processing of this acquisition: {newest}"),
                )
    return marked


def _rank(order: dict[tuple[str, str | None], int]):
    def key(scene: SceneCandidate):
        acquired = acquired_time(scene.acquired)
        return (
            order[(scene.product, scene.version)],
            scene.superseded_by is not None,
            scene.swir_usable is False,
            -(scene.area_coverage if scene.area_coverage is not None else -1.0),
            scene.cloud_cover if scene.cloud_cover is not None else 101.0,
            -(acquired.timestamp() if acquired else 0.0),
            scene.id,
        )

    return key


def search_scenes(
    area: SearchArea,
    *,
    start: date | None = None,
    end: date | None = None,
    sensors: Sequence[str] | None = None,
    transport: Transport | None = None,
    max_per_product: int = 500,
) -> SceneSearch:
    """Search every selected collection; a failed collection is reported, not hidden.

    The ASTER GED composite has no acquisition date and is searched without the date range.
    ``transport`` sends one HTTP request; it defaults to the standard library.
    """
    if start and end and start > end:
        raise ValueError("the search start date is after its end date")
    if not 1 <= max_per_product <= 2000:
        raise ValueError("max_per_product must be between 1 and 2000")
    transport = transport or urllib_transport
    products = select_products(sensors)
    scenes: list[SceneCandidate] = []
    errors: list[dict[str, Any]] = []
    incomplete: list[dict[str, Any]] = []
    outside: dict[str, int] = {}
    for product in products:
        label = f"{product.key} v{product.version}" if product.version else product.key
        try:
            if product.catalogue == "cmr":
                records, hits = _cmr_entries(product, area, start, end, transport, max_per_product)
                convert = _from_cmr
                more = hits is not None and hits > len(records)
            else:
                records, more = _stac_items(product, area, start, end, transport, max_per_product)
                convert, hits = _from_stac, None
        except CatalogueError as error:
            errors.append({"product": label, "error": str(error)})
            continue
        try:
            found = [convert(product, area, record) for record in records]
        except (ValueError, TypeError, AttributeError, KeyError) as error:
            errors.append({"product": label, "error": f"malformed catalogue record: {error}"})
            continue
        if more:
            incomplete.append({"product": label, "listed": len(records), "available": hits})
        scenes.extend(scene for scene in found if scene is not None)
        outside[label] = sum(scene is None for scene in found)
    order = {(item.key, item.version): index for index, item in enumerate(PRODUCTS)}
    ranked = sorted(_mark_superseded(scenes), key=_rank(order))
    return SceneSearch(
        area=area,
        start=start,
        end=end,
        products=products,
        scenes=tuple(ranked),
        errors=tuple(errors),
        incomplete=tuple(incomplete),
        outside_area=outside,
    )


def _endpoint(product: CatalogueProduct) -> str:
    return CMR_GRANULES_URL if product.catalogue == "cmr" else STAC_SEARCH_URL


def _percent(value: float | None) -> str:
    return "unknown" if value is None else f"{value * 100:.1f}%"


def write_search(search: SceneSearch, output: Path) -> dict[str, Path]:
    """Write the candidate table (CSV and JSON) and the download list with its login notes.

    These are listings, regenerated by every search, so an earlier listing in the folder is
    replaced.
    """
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    paths = {name: output / name for name in SEARCH_FILES}
    rows = [asdict(scene) for scene in search.scenes]
    document = {
        "format_version": "1.0.0",
        "searched_at": datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "area": {
            "path": str(search.area.path),
            "bounds_wgs84": list(search.area.bounds),
            "area_km2": round(search.area.area_m2 / 1e6, 4),
            "measured_in": search.area.projected_crs.to_string(),
        },
        "dates": {
            "start": search.start.isoformat() if search.start else None,
            "end": search.end.isoformat() if search.end else None,
        },
        "catalogues": [
            {
                "product": item.key,
                "sensor": item.sensor,
                "endpoint": _endpoint(item),
                "collection": item.collection,
                "version": item.version,
                "spectral_range": item.spectral_range,
                "login": item.login,
                "date_filter": item.dated,
            }
            for item in search.products
        ],
        "scenes": rows,
        "errors": list(search.errors),
        "incomplete": list(search.incomplete),
        "outside_area": search.outside_area,
    }
    paths["Scene_Search.json"].write_text(
        json.dumps(document, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf8"
    )
    columns = [item.name for item in fields(SceneCandidate)]
    with paths["Scene_Search.csv"].open("w", encoding="utf8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    **row,
                    "download_urls": " ".join(row["download_urls"]),
                    "notes": "; ".join(row["notes"]),
                }
            )
    paths["Download_List.txt"].write_text(_download_list(search), encoding="utf8")
    return paths


def _download_list(search: SceneSearch) -> str:
    lines = [
        f"# Satellite scenes over {search.area.path.name}, listed by `mining-pipeline satellite "
        "search`.",
        "# This search downloads nothing. `mining-pipeline intake satellite --download` fetches,",
        "# verifies and files chosen scenes; or fetch the files below with your own accounts:",
        f"#   {EARTHDATA_LOGIN}",
        "#     for every data.lpdaac.earthdatacloud.nasa.gov link (ASTER L1B, AST_05, ASTER GED,",
        "#     EMIT, ECOSTRESS). Sign in when the browser or download tool asks.",
        f"#   {CDSE_LOGIN}",
        "#     for every download.dataspace.copernicus.eu link (Sentinel-2 L2A zipped SAFE).",
        "#     Save each one as <scene id>.SAFE.zip.",
        "# Keep the provider file names: `mining-pipeline satellite specs` recognises products by",
        "# them. Never put passwords or tokens in the download folder, the specifications or the",
        "# repository.",
        "# Scenes are listed per product, best first: ASTER L1B scenes with usable SWIR first, then",
        "# by the share of the area covered, by cloud cover and newest first. Lines starting with",
        "# '#' are comments; every other line is one URL.",
    ]
    if search.errors:
        lines.append("#")
        lines.append("# SEARCH INCOMPLETE: these catalogue searches failed and are not listed:")
        lines.extend(f"#   {item['product']}: {item['error']}" for item in search.errors)
    for item in search.incomplete:
        available = item["available"] if item["available"] is not None else "more"
        lines.append(
            f"# {item['product']}: {item['listed']} of {available} scenes listed; narrow the dates."
        )
    current = None
    for scene in search.scenes:
        heading = f"{scene.product} v{scene.version}" if scene.version else scene.product
        if heading != current:
            current = heading
            lines.extend(("", f"# == {heading} ({scene.catalogue} {scene.collection}) =="))
        facts = [
            (scene.acquired or "unknown time")[:19],
            f"covers {_percent(scene.area_coverage)} of the area",
        ]
        if scene.cloud_cover is not None:
            facts.append(f"cloud {scene.cloud_cover:g}%")
        if scene.swir_usable is not None:
            facts.append("SWIR usable" if scene.swir_usable else "SWIR unusable")
        lines.append(f"# {scene.id}: {', '.join(facts)}")
        lines.extend(f"#   {note}" for note in scene.notes)
        lines.extend(scene.download_urls)
    return "\n".join(lines) + "\n"
