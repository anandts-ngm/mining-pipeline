"""The rock-chip targeting argument as a WebGL scene: bodies underground, markers on the ground.

The QGIS project is the working document; this is the one a reader opens without installing
anything. It answers the question a map cannot: whether a magnetic body actually sits beneath the
ground a marker stands on, or merely near it in plan. Two things that look coincident from above
are often hundreds of metres apart once depth is drawn, and that distinction is the whole basis
for walking to one outcrop rather than another.

**Lightness is a design constraint, not an afterthought.** The scene embeds its imagery as data
inside the page, so the orthomosaic is built from the block *previews* rather than the 3 cm
masters: 73 JPEGs totalling a few tens of megabytes, resampled once onto a single coarse drape.
The masters remain the detail source in QGIS. A page nobody can load is a page nobody reads.

The previews carry no georeferencing of their own, so each is placed by the bounds of the master
it was made from - safe only because a preview is a straight downsample of that master's grid,
which is checked by comparing their aspect ratios rather than assumed.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from mining_pipeline.core.spatial.vector_io import to_target_crs
from mining_pipeline.products import magnetic_scene

__all__ = [
    "TargetScene",
    "PreviewExtent",
    "preview_drape",
    "terrain_sampler",
    "write_preview_mosaic",
    "write_target_scene",
]

#: Longest edge of the embedded orthophoto drape, in pixels. The scene carries the image as a
#: PNG data URI, so this is the page's weight more than anything else; a few megapixels reads as
#: aerial imagery at licence scale and still loads over a field connection.
DRAPE_LONG_EDGE = 2400

#: Half-width of the square ring drawn for a point marker, in metres. Points have no outline of
#: their own, and the scene draws rings on the ground, so a marker is a small square.
MARKER_HALF_M = 22.0

#: Aspect ratios must agree this closely before a preview is trusted to be its master's grid.
ASPECT_TOLERANCE = 0.01


@dataclass(frozen=True)
class TargetScene:
    """The written page and what went into it."""

    path: Path
    bodies: int
    overlays: tuple[str, ...]
    terrain_sources: tuple[str, ...]
    drape_pixels: tuple[int, int] | None
    size_mb: float


#: A preview's nodata is painted white rather than left transparent, and JPEG ringing moves it a
#: few levels. A pixel this bright with almost no colour in it is that background, not ground:
#: bare rock here is tan and carries obvious colour even when brightly lit.
BACKGROUND_MIN_LEVEL = 247
BACKGROUND_MAX_CHROMA = 6


def _is_background(tile):
    """Which pixels of a preview are its painted-in background rather than ground.

    Getting this wrong in either direction is visible. Treated as ground, the background paints
    white over neighbouring blocks and, worse, claims the ground so no later block may fill it -
    which carves the mosaic into strips separated by white bands. Treated too eagerly, brightly
    lit rock is punched out of the image.
    """

    values = tile.astype("int16")
    bright = (values >= BACKGROUND_MIN_LEVEL).all(axis=2)
    chroma = values.max(axis=2) - values.min(axis=2)
    return bright & (chroma <= BACKGROUND_MAX_CHROMA)


def _master_for(preview: Path, masters: dict[str, Path]) -> Path | None:
    """The ortho master a preview was made from, matched on the block name in the filename."""

    stem = preview.stem.replace("_preview", "")
    return masters.get(stem)


class PreviewExtent(tuple):
    """Four coordinates with their master CRS, retaining ordinary tuple compatibility."""

    crs_wkt: str

    def __new__(cls, bounds, *, crs_wkt: str):
        value = super().__new__(cls, bounds)
        value.crs_wkt = crs_wkt
        return value


def preview_drape(
    preview_dir: Path,
    master_dir: Path,
    *,
    long_edge: int = DRAPE_LONG_EDGE,
    target_epsg: int | None = None,
):
    """One RGB drape over every block, built from the lightweight previews.

    Returns ``(rgb, extent, skipped)`` ready for the scene, or ``None`` when nothing could be
    placed. The extent retains its native CRS. A requested target must match the masters;
    reprojection and rotated-grid placement require the georeferenced source imagery instead
    of an axis-aligned JPEG placement. A
    preview whose aspect ratio disagrees with its master is skipped rather than stretched onto
    ground it does not cover.
    """

    import numpy as np
    import rasterio
    from PIL import Image

    if long_edge < 1:
        raise ValueError("preview long_edge must be positive")
    requested_crs = rasterio.crs.CRS.from_epsg(target_epsg) if target_epsg is not None else None
    previews = sorted(Path(preview_dir).glob("*_preview.jpg"))
    masters = {
        path.stem.replace("_ORTHO_MASTER", ""): path
        for path in Path(master_dir).rglob("*_ORTHO_MASTER.tif")
    }
    if not previews or not masters:
        return None

    placements: list[tuple[Path, tuple[float, ...]]] = []
    skipped: list[str] = []
    native_crs = None
    for preview in previews:
        master = _master_for(preview, masters)
        if master is None:
            skipped.append(preview.name)
            continue
        with rasterio.open(master) as source:
            master_aspect = source.width / source.height
            with Image.open(preview) as image:
                preview_aspect = image.width / image.height
            if abs(preview_aspect - master_aspect) / master_aspect > ASPECT_TOLERANCE:
                skipped.append(preview.name)
                continue
            if source.crs is None:
                raise ValueError(f"preview master has unknown CRS: {master}")
            if requested_crs is not None and source.crs != requested_crs:
                raise ValueError(
                    f"preview master CRS {source.crs} differs from requested {requested_crs}: {master}"
                )
            if native_crs is not None and source.crs != native_crs:
                raise ValueError(
                    f"preview masters have mixed CRS; explicit reprojection is required: {master}"
                )
            if (
                source.transform.b != 0
                or source.transform.d != 0
                or source.transform.a <= 0
                or source.transform.e >= 0
            ):
                raise ValueError(
                    f"preview placement requires north-up georeferencing; rotated or flipped master: {master}"
                )
            bounds = tuple(float(v) for v in source.bounds)
            native_crs = source.crs
        placements.append((preview, bounds))
    if not placements:
        return None

    xmin = min(b[0] for _p, b in placements)
    ymin = min(b[1] for _p, b in placements)
    xmax = max(b[2] for _p, b in placements)
    ymax = max(b[3] for _p, b in placements)
    span_x, span_y = xmax - xmin, ymax - ymin
    scale = long_edge / max(span_x, span_y)
    width = max(1, int(round(span_x * scale)))
    height = max(1, int(round(span_y * scale)))
    canvas = np.zeros((height, width, 3), dtype="uint8")

    for preview, (bx0, by0, bx1, by1) in placements:
        left = int(round((bx0 - xmin) * scale))
        right = int(round((bx1 - xmin) * scale))
        # Rows run north to south, matching the image the scene expects.
        top = int(round((ymax - by1) * scale))
        bottom = int(round((ymax - by0) * scale))
        target_w, target_h = max(1, right - left), max(1, bottom - top)
        with Image.open(preview) as image:
            tile = np.asarray(
                image.convert("RGB").resize((target_w, target_h), Image.Resampling.LANCZOS)
            )
        left, top = max(0, left), max(0, top)
        block = tile[: height - top, : width - left]
        if block.size == 0:
            continue
        window = canvas[top : top + block.shape[0], left : left + block.shape[1]]
        source = block[: window.shape[0], : window.shape[1]]
        # Fill only where this block has ground and the canvas has none yet. Overlaps keep the
        # first read rather than stamping a seam, and a block's background neither paints over a
        # neighbour nor claims ground the neighbour could have filled.
        paintable = (window.sum(axis=2) == 0) & ~_is_background(source)
        window[paintable] = source[paintable]

    assert native_crs is not None
    extent = PreviewExtent((xmin, ymin, xmax, ymax), crs_wkt=native_crs.to_wkt())
    return canvas, extent, tuple(sorted(skipped))


class DisplayTerrainSampler:
    """Scene-only resampled terrain retaining original coverage and fill provenance."""

    def __init__(self, values, observed, interpolated, source_index, extent, source_metadata):
        self.values = values
        self.observed = observed
        self.interpolated = interpolated
        self.source_index = source_index
        self.extent = extent
        self.source_metadata = source_metadata

    def sample_metadata(self, eastings, northings):
        import numpy as np

        x, y = np.broadcast_arrays(np.asarray(eastings, float), np.asarray(northings, float))
        xmin, ymin, xmax, ymax = self.extent
        height, width = self.values.shape
        inside = (
            np.isfinite(x) & np.isfinite(y) & (x >= xmin) & (x <= xmax) & (y >= ymin) & (y <= ymax)
        )
        columns = np.clip(
            np.floor(np.where(inside, (x - xmin) / (xmax - xmin) * width, 0)).astype(int),
            0,
            width - 1,
        )
        rows = np.clip(
            np.floor(np.where(inside, (ymax - y) / (ymax - ymin) * height, 0)).astype(int),
            0,
            height - 1,
        )
        return {
            "elevation": np.where(inside, self.values[rows, columns], np.nan),
            "observed_valid": inside & self.observed[rows, columns],
            "derived_interpolated": inside & self.interpolated[rows, columns],
            "source_index": np.where(inside, self.source_index[rows, columns], -1),
        }

    def __call__(self, eastings, northings):
        return self.sample_metadata(eastings, northings)["elevation"]


def terrain_sampler(
    sources, extent, *, target_epsg: int, max_side: int = 2048, fill_distance_m: float = 250.0
):
    """Sample elevation from several rasters in precedence order, reading each one once.

    Sources are tried in the order given, so a bare-earth DTM at half a metre answers wherever it
    has data and a coarser regional surface fills the rest. Each is read **decimated** over the
    scene's own extent: the drone DTM is 561 megapixels, and reading it whole to sample a grid of
    a few tens of thousands of points would cost gigabytes for nothing.

    Gaps within ``fill_distance_m`` may be nearest-value filled for display. Original coverage,
    fill status and contributing source indices remain separate from these display elevations.

    Returns ``(sampler, used)`` where ``used`` names the sources that contributed, or
    ``(None, ())`` when none could be read.
    """

    from types import SimpleNamespace

    import numpy as np
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.warp import reproject

    from mining_pipeline.core.spatial.raster_writers import (
        elevation_unit_factor,
        source_contract,
        warp_source,
    )

    xmin, ymin, xmax, ymax = (float(v) for v in extent)
    span = max(xmax - xmin, ymax - ymin)
    if span <= 0:
        return None, ()
    scale = max_side / span
    width = max(2, int(round((xmax - xmin) * scale)))
    height = max(2, int(round((ymax - ymin) * scale)))
    from rasterio.transform import from_origin

    cell = (xmax - xmin) / width
    transform = from_origin(xmin, ymax, cell, (ymax - ymin) / height)

    grids: list[tuple[str, np.ndarray]] = []
    source_metadata = []
    for label, path in sources:
        if path is None or not Path(path).is_file():
            continue
        block = np.full((height, width), np.nan, dtype="float32")
        try:
            with rasterio.open(path) as raster:
                if raster.crs is None:
                    continue
                with warp_source(raster) as warped:
                    reproject(
                        source=rasterio.band(warped, 1),
                        destination=block,
                        src_transform=warped.transform,
                        src_crs=warped.crs,
                        dst_transform=transform,
                        dst_crs=f"EPSG:{target_epsg}",
                        dst_nodata=np.nan,
                        resampling=Resampling.bilinear,
                    )
                    native = np.full((height, width), np.nan, dtype="float32")
                    reproject(
                        source=rasterio.band(warped, 1),
                        destination=native,
                        src_transform=warped.transform,
                        src_crs=warped.crs,
                        dst_transform=transform,
                        dst_crs=f"EPSG:{target_epsg}",
                        dst_nodata=np.nan,
                        resampling=Resampling.nearest,
                    )
                block[~np.isfinite(native)] = np.nan
                tags = {**raster.tags(), **raster.tags(1)}
                unit = raster.units[0] or next(
                    (
                        tags[key]
                        for key in ("vertical_unit", "elevation_unit", "unit", "units")
                        if tags.get(key)
                    ),
                    None,
                )
                if isinstance(unit, str) and unit.casefold() in {
                    "unknown",
                    "unrecorded",
                    "unspecified",
                    "undeclared",
                }:
                    unit = None
                factor = elevation_unit_factor(SimpleNamespace(units=(unit,), crs=raster.crs))
                block = (block * raster.scales[0] + raster.offsets[0]) * factor
                metadata = {
                    "label": str(label),
                    "path": str(Path(path).resolve()),
                    "source_crs": raster.crs.to_wkt(),
                    "source_resolution": list(raster.res),
                    "source_resolution_unit": "source CRS axis unit",
                    "processing_crs_epsg": target_epsg,
                    "resampling": "bilinear; original coverage sampled with nearest cells",
                    "quantity": "elevation",
                    "unit": unit,
                    "vertical_datum": tags.get("vertical_datum"),
                    "source_scale": float(raster.scales[0]),
                    "source_offset": float(raster.offsets[0]),
                    "source_contract": source_contract(raster),
                    "scale_offset_applied": True,
                    "display_elevation_unit": "m",
                    "display_unit_assumption": None
                    if unit
                    else "Undeclared elevation unit treated as metres for legacy display only; no physical unit declaration.",
                    "role": "derived_observation",
                    "planning_authority": False,
                }
        except Exception:  # noqa: BLE001 - an unreadable source is skipped, not fatal
            continue
        # A DEM that reads as a constant, or as an obviously non-terrestrial value, is not terrain.
        finite = block[np.isfinite(block)]
        if finite.size == 0 or finite.min() < -500.0:
            block[block < -500.0] = np.nan
            finite = block[np.isfinite(block)]
        if finite.size == 0:
            continue
        grids.append((label, block))
        source_metadata.append(metadata)
    if not grids:
        return None, ()

    combined = np.full(grids[0][1].shape, np.nan, dtype="float32")
    source_index = np.full(combined.shape, -1, dtype=int)
    for index, (_label, block) in enumerate(grids):
        missing = ~np.isfinite(combined) & np.isfinite(block)
        combined[missing] = block[missing]
        source_index[missing] = index
    known = np.isfinite(combined)
    interpolated = np.zeros_like(known)
    if known.any() and not known.all():
        from scipy.ndimage import distance_transform_edt

        distance, (rows_src, columns_src) = distance_transform_edt(~known, return_indices=True)
        reach_cells = max(0, float(fill_distance_m) / max(cell, 1e-6))
        fillable = (~known) & (distance <= reach_cells)
        if fillable.any():
            combined[fillable] = combined[rows_src[fillable], columns_src[fillable]]
            source_index[fillable] = source_index[rows_src[fillable], columns_src[fillable]]
            interpolated[fillable] = True
            grids.append(("interpolated between passes", combined))
    sample = DisplayTerrainSampler(
        combined, known, interpolated, source_index, (xmin, ymin, xmax, ymax), source_metadata
    )
    return sample, tuple(label for label, _block in grids)


def write_preview_mosaic(
    preview_dir: Path,
    master_dir: Path,
    destination: Path,
    *,
    target_epsg: int,
    cell_m: float = 1.0,
) -> tuple[Path, tuple[int, int]]:
    """The block previews as one georeferenced mosaic for a desktop GIS.

    The same placement the scene uses, written to disk instead of embedded, so the two can never
    disagree about where a block sits or about which pixels are ground. Resampling the 3 cm
    masters instead would read tens of gigabytes and take hours for a layer read at a metre; the
    previews are that imagery already downsampled by the photogrammetry pipeline.

    Background pixels are written as nodata rather than white, so a GIS shows the ground beneath
    them instead of a white rectangle.
    """

    import numpy as np
    import rasterio
    from pyproj import CRS
    from rasterio.enums import Resampling
    from rasterio.transform import from_origin

    target_crs = CRS.from_epsg(target_epsg)
    if not target_crs.is_projected or any(
        axis.unit_conversion_factor != 1 for axis in target_crs.axis_info[:2]
    ):
        raise ValueError("preview mosaic cell_m requires a projected CRS with metre axes")
    if not np.isfinite(cell_m) or cell_m <= 0:
        raise ValueError("preview mosaic cell_m must be finite and positive")
    preview_dir, master_dir = Path(preview_dir), Path(master_dir)
    # One pixel per cell across the longest side, so the drape is built at the asked resolution.
    probe = preview_drape(preview_dir, master_dir, long_edge=2, target_epsg=target_epsg)
    if probe is None:
        raise ValueError(f"no preview could be placed from {preview_dir}")
    _probe_rgb, extent, _skipped = probe
    long_edge = max(2, int(round(max(extent[2] - extent[0], extent[3] - extent[1]) / cell_m)))
    built = preview_drape(preview_dir, master_dir, long_edge=long_edge, target_epsg=target_epsg)
    if built is None:
        raise ValueError(f"no preview could be placed from {preview_dir}")
    rgb, extent, _skipped = built

    height, width = rgb.shape[:2]
    cell_x = (extent[2] - extent[0]) / width
    cell_y = (extent[3] - extent[1]) / height
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    profile = {
        "driver": "GTiff",
        "width": width,
        "height": height,
        "count": 3,
        "dtype": "uint8",
        "crs": f"EPSG:{target_epsg}",
        "transform": from_origin(extent[0], extent[3], cell_x, cell_y),
        "compress": "JPEG",
        "jpeg_quality": 88,
        "photometric": "YCBCR",
        "tiled": True,
        "blockxsize": 512,
        "blockysize": 512,
        "BIGTIFF": "IF_SAFER",
        "nodata": 0,
    }
    with rasterio.open(destination, "w", **profile) as sink:
        sink.write(np.transpose(rgb, (2, 0, 1)))
    with rasterio.open(destination, "r+") as sink:
        sink.build_overviews([2, 4, 8, 16, 32], Resampling.average)
        sink.update_tags(ns="rio_overview", resampling="average")
    return destination, (width, height)


def _marker_rings(
    frame, *, label_column: str | None, title_column: str | None, key: str, label_of=None
):
    """Point features as small square rings, which is how the scene draws on the ground."""

    rings = []
    for row in frame.itertuples():
        geometry = getattr(row, "geometry", None)
        if geometry is None or geometry.is_empty:
            continue
        point = geometry.representative_point()
        x, y = float(point.x), float(point.y)
        half = MARKER_HALF_M
        ring = {
            "cls": key,
            "attributes": {
                column: value
                for column, value in zip(frame.columns, row[1:], strict=True)
                if column not in {"Index", "geometry"}
                and isinstance(value, (str, int, float, bool))
            },
            "pts": [
                [x - half, y - half],
                [x + half, y - half],
                [x + half, y + half],
                [x - half, y + half],
                [x - half, y - half],
            ],
        }
        if label_column:
            value = getattr(row, label_column, None)
            if value is not None:
                ring["label"] = str(int(value)) if isinstance(value, (int, float)) else str(value)
        if title_column:
            value = getattr(row, title_column, None)
            if value:
                ring["title"] = str(value)
        if label_of is not None:
            label, title = label_of(row)
            if label:
                ring["label"] = label
            if title:
                ring["title"] = title
        rings.append(ring)
    return rings


def _format_ppm(value: float) -> str:
    """The same reading as the assay table, so a label and a column never disagree."""

    if value >= 1000:
        return f"{value:,.0f}"
    if value >= 10:
        return f"{value:.0f}"
    if value >= 1:
        return f"{value:.1f}"
    return f"{value:.3f}"


def _body_label(row) -> tuple[str, str]:
    """A magnetic body's label and the detail behind it.

    The label leads with the block, because that is what tells a reader where on the licence they
    are looking, then the quantity and the level it was cut at, then its size. Quantity and level
    alone are not a label: most bodies here are the same quantity at the same percentile, so
    without the block and the area seventy-three of them would read identically.

    The detail carries the depth to the top and the fraction of model cells passing the
    depth-of-investigation criterion. This criterion does not establish geological uniqueness.
    """

    import re

    identity = str(getattr(row, "body", "") or "")
    block = ""
    matched = re.search(r"block_[A-Z]+_(B\d+)", identity)
    if matched:
        block = matched.group(1)

    quantity = str(getattr(row, "quantity", "") or "")
    kind = {"mvi_amplitude": "MVI", "susceptibility": "SUS"}.get(quantity, quantity or "body")
    parts = [part for part in (block, kind) if part]
    percentile = _number(getattr(row, "percentile", None))
    if percentile is not None:
        parts.append(f"p{percentile:.0f}")
    area = _number(getattr(row, "area_m2", None))
    if area is not None:
        parts.append(f"{area / 1e4:.2f} ha")
    label = " ".join(parts)

    detail = [label]
    depth = _number(getattr(row, "depth_to_top_m", None))
    detail.append(f"top at {depth:.0f} m depth" if depth is not None else "depth to top unknown")
    level = _number(getattr(row, "level", None))
    if level is not None:
        unit = "A/m" if quantity == "mvi_amplitude" else "SI"
        detail.append(f"cut at {level:.4g} {unit}")
    doi = _number(getattr(row, "doi_constrained_fraction", None))
    if doi is not None:
        detail.append(f"{100 * doi:.0f}% of model cells within the DOI criterion")
    return label, ", ".join(detail)


def _number(value) -> float | None:
    """The value as a float, or ``None`` where a table carries ``None`` or ``NaN``.

    Returning the number rather than a verdict means a caller never converts twice, and never
    converts something a verdict has only promised is convertible.
    """

    import math

    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _polygon_rings(frame, key: str, *, label_of=None):
    """Plan-view outlines as scene rings, labelling one ring per feature.

    A multipart body yields several rings and only the first carries the text: repeating it on
    every part would stack the same words over one body until neither could be read.
    Source Z values are omitted because the viewer drapes overlays on its terrain surface.
    """

    from mining_pipeline.products.magnetic_scene import _rings

    rings = []
    for row in frame.itertuples():
        geometry = getattr(row, "geometry", None)
        if geometry is None or geometry.is_empty:
            continue
        labelled = False
        for ring in _rings(geometry):
            if len(ring) < 2:
                continue
            entry = {
                "cls": key,
                "pts": [[float(point[0]), float(point[1])] for point in ring],
                "attributes": {
                    column: value
                    for column, value in zip(frame.columns, row[1:], strict=True)
                    if column != "geometry" and isinstance(value, (str, int, float, bool))
                },
            }
            if label_of is not None and not labelled:
                label, title = label_of(row)
                if label:
                    entry["label"] = label
                    entry["title"] = title
                    labelled = True
            rings.append(entry)
    return rings


def _assay_rings(frame):
    """Anomalous samples as labelled markers: the sample, then its strongest element.

    The full element list stays in the detail rather than the label. Written out in full, 156
    labels of four or five elements each would cover the ground they are meant to point at.
    """

    return _marker_rings(
        frame, label_column=None, title_column=None, key="assay", label_of=_assay_label
    )


def _assay_label(row):
    sample = str(getattr(row, "sample_id", "") or "")
    element = str(getattr(row, "top_element", "") or "")
    value = _number(getattr(row, "top_element_ppm", None))
    label = sample
    if element and value is not None:
        label = f"{sample} {element} {_format_ppm(value)}".strip()
    found = str(getattr(row, "elements_found", "") or "")
    count = _number(getattr(row, "anomalous_count", None))
    detail = f"{found} ({int(count)} above background)" if count is not None and found else found
    return label, detail


def write_target_scene(
    output_dir: Path,
    prefix: str,
    *,
    project_name: str,
    run_id: str,
    target_epsg: int,
    inversion_dir: Path | None = None,
    targets: Path | None = None,
    sample_points: Path | None = None,
    ferric_anomalies: Path | None = None,
    magnetic_bodies: Path | None = None,
    dtm: Path | None = None,
    dsm: Path | None = None,
    terrain: Path | None = None,
    terrain_cells: int = 384,
    preview_dir: Path | None = None,
    master_dir: Path | None = None,
    boundary=None,
    status: str = "INTERPRETED",
) -> TargetScene:
    """Write the WebGL page: inverted bodies at depth, the evidence and markers on the terrain."""

    import geopandas as gpd
    import numpy as np

    from mining_pipeline.core.magnetics import bodies as body_module

    output_dir = Path(output_dir)

    body_records = []
    if inversion_dir is not None and Path(inversion_dir).is_dir():
        body_records = list(body_module.load_bodies(Path(inversion_dir)))

    def read(path: Path | None, layer: str):
        if path is None or not Path(path).is_file():
            return None
        try:
            frame = gpd.read_file(path, layer=layer)
        except Exception:  # noqa: BLE001 - a missing layer is simply not drawn
            return None
        if frame.empty:
            return None
        return to_target_crs(frame, target_epsg)

    target_frame = read(targets, "rock_chip_target")
    samples = read(sample_points, "sample_element_point")
    ferric = read(ferric_anomalies, "ferric_oxide_anomaly")
    footprints = read(magnetic_bodies, "magnetic_body")

    overlays: list[dict] = []
    if target_frame is not None:
        overlays.append(
            {
                "name": "Rock-chip targets",
                "title": "Where evidence lines agree by a heuristic, numbered by rank; "
                "places to sample, not results",
                "classes": [
                    {
                        "key": "target",
                        "label": f"Ranked target ({len(target_frame)})",
                        "colour": [0.85, 0.10, 0.10],
                        "count": int(len(target_frame)),
                    }
                ],
                "rings": _marker_rings(
                    target_frame,
                    label_column="rank" if "rank" in target_frame.columns else None,
                    title_column="rationale" if "rationale" in target_frame.columns else None,
                    key="target",
                ),
            }
        )
    if samples is not None:
        anomalous = (
            samples[samples["anomalous_count"] > 0]
            if "anomalous_count" in samples.columns
            else samples
        )
        if len(anomalous):
            rings = _assay_rings(anomalous)
            unlocated = len(anomalous) - len(rings)
            title = "Located SGS samples above this campaign's own background"
            if unlocated:
                title += f"; {unlocated} unlocated anomalous records remain in the source table"
            overlays.append(
                {
                    "name": "Anomalous assays",
                    "title": title,
                    "source_count": int(len(anomalous)),
                    "unlocated_count": int(unlocated),
                    "classes": [
                        {
                            "key": "assay",
                            "label": f"Anomalous sample ({len(rings)})",
                            "colour": [0.95, 0.72, 0.05],
                            "count": len(rings),
                        }
                    ],
                    "rings": rings,
                }
            )
    if ferric is not None:
        overlays.append(
            {
                "name": "Ferric-oxide anomalies",
                "title": "Iron-oxide staining, redder than this already-red landscape",
                "classes": [
                    {
                        "key": "ferric",
                        "label": f"Ferric anomaly ({len(ferric)})",
                        "colour": [0.80, 0.32, 0.08],
                        "count": int(len(ferric)),
                    }
                ],
                "rings": _polygon_rings(ferric, "ferric"),
            }
        )
    if footprints is not None:
        overlays.append(
            {
                "name": "Magnetic body footprints",
                "title": "Where the inverted bodies reach the surface in plan",
                "classes": [
                    {
                        "key": "body",
                        "label": f"Body footprint ({len(footprints)})",
                        "colour": [0.62, 0.25, 0.70],
                        "count": int(len(footprints)),
                    }
                ],
                "rings": _polygon_rings(footprints, "body", label_of=_body_label),
            }
        )

    drape = None
    skipped: tuple[str, ...] = ()
    if preview_dir is not None and master_dir is not None:
        built = preview_drape(Path(preview_dir), Path(master_dir), target_epsg=target_epsg)
        if built is not None:
            rgb, extent, skipped = built
            drape = (rgb, extent)

    # Precedence, best first: the bare-earth DTM at half a metre where the drone flew, then the
    # surface model if asked for, then the coarse terrain recovered from the draped flight. The
    # DTM leads rather than the DSM because a DSM stands on vegetation and structures, and a
    # ground surface that rides over a bush puts the depth to a body out by the height of the bush.
    extent_for_terrain = drape[1] if drape else None
    if extent_for_terrain is None and body_records:
        eastings = [float(record["centroid_easting_m"]) for record in body_records]
        northings = [float(record["centroid_northing_m"]) for record in body_records]
        pad = 1_000.0
        extent_for_terrain = (
            min(eastings) - pad,
            min(northings) - pad,
            max(eastings) + pad,
            max(northings) + pad,
        )

    terrain_of = None
    terrain_name = "no terrain model"
    terrain_used: tuple[str, ...] = ()
    if extent_for_terrain is not None:
        terrain_of, terrain_used = terrain_sampler(
            [
                ("drone DTM, 0.5 m", dtm),
                ("drone DSM, 0.5 m", dsm),
                ("terrain recovered from the draped flight, 25 m", terrain),
            ],
            extent_for_terrain,
            target_epsg=target_epsg,
        )
    if terrain_used:
        terrain_name = " then ".join(terrain_used)

    elevation = 0.0
    if body_records:
        elevation = float(
            np.nanmedian(
                [float(record.get("terrain_median_m") or np.nan) for record in body_records]
            )
        )
    if not np.isfinite(elevation):
        elevation = 0.0

    output_dir.mkdir(parents=True, exist_ok=True)
    path = magnetic_scene.write_scene_html(
        output_dir,
        prefix,
        project_name=project_name,
        run_id=run_id,
        epsg=target_epsg,
        bodies=body_records,
        surface_rgb=drape[0] if drape else None,
        surface_extent=drape[1] if drape else None,
        surface_elevation_m=elevation,
        boundary=boundary,
        status=status,
        surface_name="Orthophoto (harmonised block previews)",
        overlays=overlays,
        terrain_of=terrain_of,
        terrain_name=terrain_name,
        terrain_cells=terrain_cells,
    )
    size_mb = Path(path).stat().st_size / 1e6
    return TargetScene(
        path=Path(path),
        bodies=len(body_records),
        overlays=tuple(overlay["name"] for overlay in overlays),
        terrain_sources=terrain_used,
        drape_pixels=(drape[0].shape[1], drape[0].shape[0]) if drape else None,
        size_mb=size_mb,
    )
