"""A window of a global terrain model over an area, read from the provider's public files and
filed into the raw archive.

GEDTM30 v1.1 (Ho et al. 2025) is published by OpenGeoHub as global cloud-optimised GeoTIFFs on
one grid of 0.00025 degrees: the elevation, the spread of its predictions and the mask saying
where the global or the local model was used. A licence needs a few hundred thousand of their
pixels, so the files are never downloaded whole: the window of whole pixels that holds the area
and its buffer is read over HTTP range requests on the provider's own grid, with no
interpolation, reprojection, datum conversion or change of value, and written as a GeoTIFF.
Each written file gets a retrieval record (``<file>.retrieval.json``) and the elevation a
terrain-source declaration (``<file>.terrain-source.json``), which ``terrain.process`` reads.

Planning reads only the files' headers and needs no login. The window is read and filed only
when asked: the remote files must still be the ones planned, each window must arrive whole, and
filing only adds files, never replacing one the archive holds.
"""

from __future__ import annotations

import csv
import io
import json
import math
import tempfile
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from mining_pipeline.core.datasets.fingerprints import sha256_and_size, sha256_bytes
from mining_pipeline.core.intake.add_only import AddOnlyError, os_path, place
from mining_pipeline.core.intake.mapping import portable
from mining_pipeline.core.remote_sensing.catalogue import Transport, urllib_transport
from mining_pipeline.strict_json import load_json

#: The archive folder global terrain windows are filed under, in the V10 layout of Nergui Undur,
#: Nudengiin Khar and Buduunkhad: ``<folder>/<filing date>/<product folder>/``.
TERRAIN_SOURCES = (
    "1. Geospatial Framework & Historical Data/1.1 Project Spatial Reference/Global Terrain Sources"
)
PLAN_FILES = ("Terrain_Plan.json", "Terrain_Plan.csv")
#: GDAL reads the remote file without listing its folder, asks only for ``.tif`` objects, and
#: retries patiently: the provider's object store answers a burst of range requests slowly.
GDAL_ENV = {
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif",
    "GDAL_HTTP_MAX_RETRY": "6",
    "GDAL_HTTP_RETRY_DELAY": "10",
    "GDAL_HTTP_TIMEOUT": "120",
}
PROCESSING = (
    "Native pixel-window extraction; no interpolation, reprojection, vertical datum conversion or "
    "elevation adjustment. GeoTIFF container re-encoded; whole remote object not downloaded or "
    "SHA256-asserted."
)
_USER_AGENT = "mining-pipeline terrain retrieval"


class TerrainAcquisitionError(RuntimeError):
    """A window cannot be read or filed as planned."""


@dataclass(frozen=True)
class Layer:
    role: str
    #: The provider's file name before the product's common suffix, and the local file's prefix.
    stem: str


@dataclass(frozen=True)
class Product:
    key: str
    #: The folder a filing's files share, below the filing date.
    folder: str
    version: str
    base_url: str
    suffix: str
    #: The elevation first: the terrain-source declaration belongs to it.
    layers: tuple[Layer, ...]
    #: The terrain-source declaration's fixed fields, as the earlier licences' declarations hold
    #: them, so every licence's GEDTM30 is declared in the same words.
    declaration: dict[str, Any]
    qualifications: tuple[str, ...]
    prediction_sd_interpretation: str

    def url(self, layer: Layer) -> str:
        return f"{self.base_url}{layer.stem}{self.suffix}"


GEDTM30 = Product(
    key="gedtm30",
    folder="GEDTM30_v1.1",
    version="v1.1",
    base_url="https://s3.opengeohub.org/global/edtm/",
    suffix="_30m_s_20060101_20151231_go_epsg.4326.3855_v20250611.tif",
    layers=(
        Layer("elevation", "gedtm_rf_m"),
        Layer("prediction_standard_deviation", "gedtm_rf_std"),
        Layer("global_local_selection_mask", "gedtm_mask_c"),
    ),
    declaration={
        "product_id": "GEDTM30",
        "product_version": "v1.1/v20250611; DOI10.5281/zenodo.15689805",
        "surface_type": "estimated_DTM",
        "vertical_datum": "EGM2008",
        "elevation_unit": "m",
        "native_resolution_m": 30.0,
        "access_use_terms": (
            "CC-BY4.0; cite Ho et al. GEDTM30 https://doi.org/10.7717/peerj.19673 and dataset "
            "https://doi.org/10.5281/zenodo.15689805 ."
        ),
        "calibration_status": "recorded",
        "calibration_basis": (
            "Officialv1.1 documentation stores elevation at10encodedunits/metre and predictionSD"
            "at100encodedunits/metre; actualInt32 elevation TIFF scale0.1 and UInt16SD TIFF "
            "scale0.01 agree. Apply declaredscale/offset once during canonical calibration. "
            "https://zenodo.org/records/15689805 ; https://github.com/openlandmap/GEDTM30/releases"
        ),
    },
    qualifications=(
        "Official current README lists v1.1 as usable; selected because current v1.2 source has "
        "unresolved calibration metadata conflict.",
        "Older provider grid is0.00025degree=0.9arcsecond while product family is nominal30m; "
        "exact native grid is preserved without interpolation or a claim of independent finer "
        "terrain resolution.",
        "Historical composite/modelled ground estimate with shared input information from "
        "Copernicus/AW3D and other predictors; comparison is not independent field validation.",
        "Elevation source uses Int32 encodeddecimetres, scale0.1; predictionSD uses UInt16 "
        "encodedcentimetres, scale0.01. Sourcefillcodes are taken from actual provider TIFFs and "
        "masks, not replaced by approximate documentation examples.",
        "Provider v1.1 mask TIFF explicitly labels0global,1global-to-local,2surfacewater. "
        "Preserve raw codes as supplied.",
    ),
    prediction_sd_interpretation=(
        "Spread of Random Forest tree predictions, not independent absolute-elevation "
        "validation or a calibrated confidence interval."
    ),
)
PRODUCTS = {GEDTM30.key: GEDTM30}


@dataclass(frozen=True)
class TerrainArea:
    """The area and its buffer as WGS84 geometries, the buffer drawn in ``epsg``."""

    path: Path
    epsg: int
    buffer_m: float
    licence: Any
    buffered: Any

    @property
    def extent(self) -> str:
        """The extent's name in the file names: ``licence_plus_5km``."""

        return "licence" if not self.buffer_m else f"licence_plus_{self.buffer_m / 1000:g}km"


def _metric(crs) -> bool:
    return bool(crs.is_projected) and all(
        axis.unit_name in ("metre", "meter") for axis in crs.axis_info[:2]
    )


def read_area(path: Path, *, buffer_m: float, epsg: int | None = None) -> TerrainArea:
    """The polygons of ``path`` united and buffered by ``buffer_m`` metres.

    The buffer is drawn in ``epsg``, by default the area's own CRS where it is projected in
    metres and otherwise the area's UTM zone, and its vertices are turned into longitude and
    latitude, whose bounds give the window.
    """

    from pyproj import CRS, Transformer
    from shapely.ops import transform

    from mining_pipeline.core.spatial.vector_io import (
        read_boundary_with_provenance,
        to_target_crs,
    )

    if buffer_m < 0:
        raise ValueError("the buffer cannot be negative")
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
        raise ValueError(f"{path} holds invalid polygons; repair them first")
    if epsg is None:
        epsg = frame.crs.to_epsg() if _metric(frame.crs) else None
        epsg = epsg or frame.estimate_utm_crs().to_epsg()
    if epsg is None or not _metric(CRS.from_epsg(epsg)):
        raise ValueError(f"the buffer needs a projected CRS in metres, not EPSG:{epsg}")
    licence = to_target_crs(frame, epsg).geometry.union_all()
    to_geo = Transformer.from_crs(epsg, 4326, always_xy=True)

    def geographic(geometry):
        return transform(lambda x, y, z=None: to_geo.transform(x, y), geometry)

    buffered = licence.buffer(float(buffer_m)) if buffer_m else licence
    return TerrainArea(path, int(epsg), float(buffer_m), geographic(licence), geographic(buffered))


@dataclass(frozen=True)
class RemoteFile:
    """What the provider's server says of a file, which a later read must find unchanged."""

    url: str
    etag: str | None
    content_length: int
    last_modified: str | None


def remote_file(url: str, transport: Transport | None = None) -> RemoteFile:
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": _USER_AGENT})
    answer = (transport or urllib_transport)(request)
    if answer.status != 200:
        raise TerrainAcquisitionError(f"{url}: HTTP {answer.status}")
    length = answer.headers.get("content-length")
    if length is None or not length.isdigit():
        raise TerrainAcquisitionError(f"{url}: the server states no size")
    return RemoteFile(
        url, answer.headers.get("etag"), int(length), answer.headers.get("last-modified")
    )


@dataclass(frozen=True)
class Window:
    col_off: int
    row_off: int
    width: int
    height: int

    def record(self) -> dict[str, int]:
        return asdict(self)


def native_window(transform, width: int, height: int, bounds) -> Window:
    """The whole pixels of a north-up grid that cover ``bounds`` (west, south, east, north)."""

    if transform.b or transform.d or transform.a <= 0 or transform.e >= 0:
        raise TerrainAcquisitionError("the provider's grid is not north-up")
    west, south, east, north = bounds
    col0 = math.floor((west - transform.c) / transform.a)
    col1 = math.ceil((east - transform.c) / transform.a)
    row0 = math.floor((transform.f - north) / -transform.e)
    row1 = math.ceil((transform.f - south) / -transform.e)
    if col0 < 0 or row0 < 0 or col1 > width or row1 > height:
        raise TerrainAcquisitionError("the area reaches beyond the provider's grid")
    return Window(col0, row0, col1 - col0, row1 - row0)


#: Opens a remote raster for windowed reads: GDAL's ``/vsicurl/``, which fetches the header and
#: then only the tiles a window needs, each by an HTTP range request.
Reader = Callable[[str], Any]


def open_remote(url: str):
    import rasterio

    return rasterio.open("/vsicurl/" + url)


@contextmanager
def _remote(url: str, reader: Reader | None) -> Iterator[Any]:
    import rasterio

    with rasterio.Env(**GDAL_ENV), (reader or open_remote)(url) as source:
        yield source


def _grid(source) -> dict[str, Any]:
    return {
        "source_crs": source.crs.to_wkt(),
        "source_transform": list(source.transform),
        "source_width": source.width,
        "source_height": source.height,
    }


@dataclass(frozen=True)
class PlannedLayer:
    role: str
    url: str
    #: The file name the window is filed under.
    name: str
    #: Archive-relative folder it is filed into.
    destination: str
    remote: RemoteFile
    window: Window
    #: The provider's grid: ``source_crs``, ``source_transform``, ``source_width``,
    #: ``source_height``.
    grid: dict[str, Any]
    #: An archive file whose retrieval record names this file, window and remote file, with
    #: the bytes it records; such a window is not read again.
    held: str | None


@dataclass(frozen=True)
class TerrainPlan:
    product: Product
    area: TerrainArea
    label: str
    filed: date
    folder: str
    layers: tuple[PlannedLayer, ...]

    @property
    def held(self) -> bool:
        return all(layer.held for layer in self.layers)


def _file_name(product: Product, layer: Layer, label: str, area: TerrainArea) -> str:
    return f"{layer.stem}_{label}_{area.extent}_{product.version}.tif"


def _held(root: Path, url: str, window: Window, remote: RemoteFile) -> str | None:
    """An archive file below ``root`` that a retrieval record says was read from this remote
    file and window, with the bytes it records."""

    found = os_path(root)
    if not found.is_dir():
        return None
    for record_path in sorted(found.rglob("*.retrieval.json")):
        try:
            record = load_json(record_path, label="terrain retrieval record")
        except ValueError:
            continue
        if not isinstance(record, dict) or not isinstance(
            meta := record.get("source_retrieval_metadata"), dict
        ):
            continue
        etags = (meta.get("etag"), remote.etag)
        if (
            meta.get("url") != url
            or meta.get("window") != window.record()
            or meta.get("content_length") != remote.content_length
            or meta.get("last_modified") != remote.last_modified
            or (None not in etags and etags[0] != etags[1])
        ):
            continue
        tif = root / record_path.relative_to(found).with_suffix("").with_suffix("")
        if os_path(tif).is_file() and sha256_and_size(tif, resolve=False) == (
            record.get("sha256"),
            record.get("bytes"),
        ):
            return str(tif)
    return None


def plan_terrain(
    product: Product,
    area: TerrainArea,
    *,
    label: str,
    archive: Path,
    filed: date,
    folder: str = TERRAIN_SOURCES,
    transport: Transport | None = None,
    reader: Reader | None = None,
) -> TerrainPlan:
    """The window of each of the product's files over the area, from the files' headers."""

    if not label or not all(char.isalnum() or char in "_-" for char in label):
        raise ValueError(f"the name {label!r} must be letters, digits, '_' or '-'")
    root = portable(folder)
    destination = (root / filed.isoformat() / product.folder).as_posix()
    layers = []
    for layer in product.layers:
        url = product.url(layer)
        remote = remote_file(url, transport)
        with _remote(url, reader) as source:
            window = native_window(
                source.transform, source.width, source.height, area.buffered.bounds
            )
            grid = _grid(source)
        layers.append(
            PlannedLayer(
                role=layer.role,
                url=url,
                name=_file_name(product, layer, label, area),
                destination=destination,
                remote=remote,
                window=window,
                grid=grid,
                held=_held(Path(archive).joinpath(*root.parts), url, window, remote),
            )
        )
    if len({(item.window, json.dumps(item.grid)) for item in layers}) != 1:
        raise TerrainAcquisitionError(f"{product.key}'s files do not share one grid")
    return TerrainPlan(product, area, label, filed, root.as_posix(), tuple(layers))


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _layer_row(layer: PlannedLayer) -> dict[str, Any]:
    return {
        "role": layer.role,
        "url": layer.url,
        "name": layer.name,
        "destination": layer.destination,
        **layer.window.record(),
        "content_length": layer.remote.content_length,
        "etag": layer.remote.etag,
        "last_modified": layer.remote.last_modified,
        "held": layer.held,
    }


def write_plan(plan: TerrainPlan, output: Path) -> dict[str, Path]:
    """The plan as JSON (the area, buffer and each file's window and destination) and CSV."""

    output.mkdir(parents=True, exist_ok=True)
    paths = {name: output / name for name in PLAN_FILES}
    rows = [_layer_row(layer) for layer in plan.layers]
    document = {
        "format_version": "1.0.0",
        "planned_at": _stamp(datetime.now(UTC)),
        "product": {"key": plan.product.key, "folder": plan.product.folder},
        "area": str(plan.area.path),
        "name": plan.label,
        "buffer_m": plan.area.buffer_m,
        "buffer_epsg": plan.area.epsg,
        "extent": plan.area.extent,
        "bounds_wgs84": list(plan.area.buffered.bounds),
        "layers": rows,
    }
    paths["Terrain_Plan.json"].write_text(
        json.dumps(document, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf8"
    )
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    paths["Terrain_Plan.csv"].write_text(buffer.getvalue(), encoding="utf8", newline="")
    return paths


@dataclass
class _Retrieved:
    layer: PlannedLayer
    staged: Path
    target: Path
    record: dict[str, Any]
    data: Any
    mask: Any


def _read_window(
    layer: PlannedLayer,
    staged: Path,
    target: Path,
    transport: Transport | None,
    reader: Reader | None,
) -> _Retrieved:
    """Read one planned window and write it to ``staged`` as the provider stores it."""

    import rasterio
    from rasterio.windows import Window as RasterWindow

    if remote_file(layer.url, transport) != layer.remote:
        raise TerrainAcquisitionError(f"{layer.url} changed since it was planned; plan again")
    planned = layer.window
    window = RasterWindow.from_slices(
        (planned.row_off, planned.row_off + planned.height),
        (planned.col_off, planned.col_off + planned.width),
    )
    with _remote(layer.url, reader) as source:
        grid = _grid(source)
        if grid != layer.grid:
            raise TerrainAcquisitionError(f"{layer.url}: its grid changed since it was planned")
        data = source.read(1, window=window)
        mask = source.read_masks(1, window=window)
        if data.shape != (layer.window.height, layer.window.width) or mask.shape != data.shape:
            raise TerrainAcquisitionError(f"{layer.url}: the window arrived incomplete")
        profile = {
            "driver": "GTiff",
            "dtype": source.dtypes[0],
            "count": 1,
            "width": layer.window.width,
            "height": layer.window.height,
            "crs": source.crs,
            "transform": source.window_transform(window),
            "nodata": source.nodata,
            "compress": "deflate",
            "tiled": True,
            "blockxsize": 256,
            "blockysize": 256,
        }
        tags = source.tags()
        band_tags = source.tags(1)
        meta = {
            "url": layer.url,
            "etag": layer.remote.etag,
            "content_length": layer.remote.content_length,
            "last_modified": layer.remote.last_modified,
            **grid,
            "window": layer.window.record(),
            "source_dtype": list(source.dtypes),
            "source_nodata": source.nodata,
            "scales": list(source.scales),
            "offsets": list(source.offsets),
            "units": list(source.units),
            "tags": tags,
            "processing": PROCESSING,
            "pixel_array_sha256": sha256_bytes(data.tobytes()),
            "mask_sha256": sha256_bytes(mask.tobytes()),
        }
    # The order of writing, then scales, offsets and tags, is the one-off scripts' order, which
    # keeps a window read again byte-identical to the files they filed.
    with rasterio.open(staged, "w", **profile) as written:
        written.write(data, 1)
        written.scales = tuple(meta["scales"])
        written.offsets = tuple(meta["offsets"])
        written.update_tags(**tags)
        if band_tags:
            written.update_tags(1, **band_tags)
    retrieved = datetime.now(UTC).isoformat()
    meta["retrieved_utc"] = retrieved
    digest, size = sha256_and_size(staged, resolve=False)
    record = {
        "role": layer.role,
        "path": str(target),
        "sha256": digest,
        "bytes": size,
        "retrieved_utc": retrieved,
        "source_retrieval_metadata": meta,
    }
    return _Retrieved(layer, staged, target, record, data, mask)


def _coverage(path: Path, data, mask, areas: dict[str, Any]) -> dict[str, Any]:
    """Pixels whose centres lie in each area, the valid ones and their range of values."""

    import numpy as np
    import rasterio
    from rasterio.transform import xy
    from shapely import contains_xy

    with rasterio.open(path) as written:
        rows, cols = np.mgrid[0 : written.height, 0 : written.width]
        xs, ys = xy(written.transform, rows.ravel(), cols.ravel())
        xs, ys = np.asarray(xs), np.asarray(ys)
        scale = written.scales[0]
        shape = written.shape
    coverage = {}
    for name, geometry in areas.items():
        inside = contains_xy(geometry, xs, ys).reshape(shape)
        valid = inside & (mask > 0)
        values = data[valid]
        found = bool(values.size)
        coverage[name] = {
            "pixels": int(inside.sum()),
            "valid_pixels": int(valid.sum()),
            "raw_min": float(values.min()) if found else None,
            "raw_max": float(values.max()) if found else None,
            "calibrated_min_m": float(values.min()) * scale if found else None,
            "calibrated_max_m": float(values.max()) * scale if found else None,
        }
    return coverage


def _inspection(elevation: _Retrieved, area: TerrainArea) -> dict[str, Any]:
    import rasterio

    with rasterio.open(elevation.staged) as written:
        inspection = {
            "path": str(elevation.target),
            "sha256": elevation.record["sha256"],
            "bytes": elevation.record["bytes"],
            "crs": written.crs.to_string(),
            "width": written.width,
            "height": written.height,
            "native_grid_spacing_degrees": [written.transform.a, -written.transform.e],
            "transform": list(written.transform),
            "bounds": list(written.bounds),
            "dtype": written.dtypes[0],
            "nodata": written.nodata,
            "scales": list(written.scales),
            "offsets": list(written.offsets),
            "unit_tags": list(written.units),
            "tags": written.tags(),
        }
    inspection["coverage"] = _coverage(
        elevation.staged,
        elevation.data,
        elevation.mask,
        {"licence": area.licence, area.extent: area.buffered},
    )
    return inspection


def _record_text(record: dict[str, Any]) -> str:
    return json.dumps(record, indent=2) + "\n"


def _declaration(
    plan: TerrainPlan, retrieved: dict[str, _Retrieved], record_hashes: dict[str, str]
) -> dict[str, Any]:
    """The elevation's terrain-source declaration, naming its sibling files with their hashes."""

    import numpy as np

    elevation = retrieved["elevation"]
    meta = elevation.record["source_retrieval_metadata"]
    deviation = retrieved["prediction_standard_deviation"]
    deviation_meta = deviation.record["source_retrieval_metadata"]
    spread = deviation.data[deviation.mask > 0]
    scale = deviation_meta["scales"][0]
    selection = retrieved["global_local_selection_mask"]
    codes, counts = np.unique(selection.data[selection.mask > 0], return_counts=True)
    declaration = {
        **{
            key: plan.product.declaration[key]
            for key in (
                "product_id",
                "product_version",
                "surface_type",
                "vertical_datum",
                "elevation_unit",
                "native_resolution_m",
            )
        },
        "source_url": elevation.layer.url,
        "access_use_terms": plan.product.declaration["access_use_terms"],
        "source_record_locator": "Original global COG band1; nativepixelwindow "
        + json.dumps(meta["window"], sort_keys=True),
        "calibration_status": plan.product.declaration["calibration_status"],
        "calibration_basis": plan.product.declaration["calibration_basis"],
    }
    source = dict(meta)
    source["inspection"] = _inspection(elevation, plan.area)
    source["prediction_sd"] = {
        "encoded_nodata": deviation_meta["source_nodata"],
        "scale": scale,
        "offset": deviation_meta["offsets"][0],
        "valid_pixels": int(spread.size),
        "all_pixels": int(deviation.data.size),
        "minimum_prediction_sd_m": round(float(spread.min()) * scale, 2) if spread.size else None,
        "maximum_prediction_sd_m": round(float(spread.max()) * scale, 2) if spread.size else None,
        "interpretation": plan.product.prediction_sd_interpretation,
    }
    source["selection_mask"] = {
        "tags": selection.record["source_retrieval_metadata"]["tags"],
        "nodata": selection.record["source_retrieval_metadata"]["source_nodata"],
        "counts": {str(int(code)): int(count) for code, count in zip(codes, counts, strict=True)},
    }
    source["qualifications"] = list(plan.product.qualifications)
    declaration["source_retrieval_metadata"] = source
    declaration["related_assets"] = [
        {
            "role": role,
            "path": retrieved[role].layer.name,
            "sha256": retrieved[role].record["sha256"],
        }
        for role in ("prediction_standard_deviation", "global_local_selection_mask")
    ] + [
        {
            "role": "retrieval_record",
            "path": retrieved[layer.role].layer.name + ".retrieval.json",
            "sha256": record_hashes[layer.role],
        }
        for layer in plan.product.layers
    ]
    return declaration


def acquire(
    plan: TerrainPlan,
    archive: Path,
    staging: Path,
    *,
    transport: Transport | None = None,
    reader: Reader | None = None,
) -> list[dict[str, Any]]:
    """Read every planned window, write its records, and file them all into the archive.

    Nothing is read when the archive already holds the windows, and nothing is filed when any
    destination exists: a filing is the three windows with their records and declaration,
    or none of them.
    """

    if plan.held:
        return [{"file": layer.held, "status": "already held"} for layer in plan.layers]
    held = [layer.held for layer in plan.layers if layer.held]
    if held:
        raise TerrainAcquisitionError(
            f"the archive holds part of this window ({', '.join(map(str, held))}); "
            "file the rest by hand"
        )
    folder = Path(archive).joinpath(*portable(plan.layers[0].destination).parts)
    elevation_name = plan.layers[0].name
    names = [
        name for layer in plan.layers for name in (layer.name, layer.name + ".retrieval.json")
    ] + [elevation_name + ".terrain-source.json"]
    existing = [str(folder / name) for name in names if os_path(folder / name).exists()]
    if existing:
        raise TerrainAcquisitionError(
            "the archive already holds " + "; ".join(existing[:5]) + ": nothing was read or filed"
        )
    staging.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix="terrain_", dir=staging))
    retrieved = {
        layer.role: _read_window(
            layer, scratch / layer.name, folder / layer.name, transport, reader
        )
        for layer in plan.layers
    }
    record_hashes = {}
    staged = []
    for role, item in retrieved.items():
        text = _record_text(item.record)
        path = scratch / (item.layer.name + ".retrieval.json")
        path.write_text(text, encoding="utf-8", newline="")
        record_hashes[role] = sha256_bytes(text.encode("utf-8"))
        staged += [(item.staged, item.target), (path, folder / path.name)]
    declaration = scratch / (elevation_name + ".terrain-source.json")
    declaration.write_text(
        _record_text(_declaration(plan, retrieved, record_hashes)), encoding="utf-8", newline=""
    )
    staged.append((declaration, folder / declaration.name))
    filed = []
    for source, target in staged:
        digest, size = sha256_and_size(source, resolve=False)
        try:
            place(source, target, sha256=digest, size=size, mtime=None)
        except AddOnlyError as error:
            raise TerrainAcquisitionError(str(error)) from error
        filed.append({"file": str(target), "status": "filed", "sha256": digest, "bytes": size})
    scratch.rmdir()
    return filed


def summary(plan: TerrainPlan) -> dict[str, Any]:
    return {
        "product": plan.product.key,
        "name": plan.label,
        "buffer_m": plan.area.buffer_m,
        "buffer_epsg": plan.area.epsg,
        "bounds_wgs84": list(plan.area.buffered.bounds),
        "window": plan.layers[0].window.record(),
        "held": plan.held,
        "layers": [_layer_row(layer) for layer in plan.layers],
    }
