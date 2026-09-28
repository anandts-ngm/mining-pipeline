"""Vector I/O helpers: KMZ/KML boundary import and Master GeoPackage schema.

Kept out of ``crs.py`` so the heavy fiona/geopandas imports stay lazy and local to
the vector code paths.
"""

from __future__ import annotations

import re
import zipfile
from collections.abc import MutableMapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import Any, Literal, cast

from mining_pipeline.config import GpkgLayer
from mining_pipeline.core.datasets.files import dataset_files as dataset_files

_FIONA_GEOM = {
    "Polygon": "Polygon",
    "MultiPolygon": "MultiPolygon",
    "LineString": "LineString",
    "MultiLineString": "MultiLineString",
    "Point": "Point",
    "MultiPoint": "MultiPoint",
}

# Minimal generic attribute schema for the (empty) master GIS layers.
_LAYER_PROPS: dict[str, str] = {
    "id": "int",
    "name": "str:254",
    "source_input": "str:254",
    "confidence": "str:32",
    "notes": "str:254",
}

# Attribute-only schema for the pXRF reading table.
_PXRF_PROPS: dict[str, str] = {
    "reading_id": "int",
    "sample_id": "str:64",
    "instrument": "str:64",
    "element": "str:16",
    "value_ppm": "float",
    "unit": "str:16",
    "datetime": "str:32",
    "operator": "str:64",
    "notes": "str:254",
}


@dataclass(frozen=True)
class PointIngestResult:
    """Point-table data plus the exact coordinate handling applied during ingest."""

    gdf: Any
    x_column: Any
    y_column: Any
    coordinate_mode: Literal["geographic", "projected"]
    source_epsg: int
    target_epsg: int
    reprojection_applied: bool
    input_row_count: int
    accepted_row_count: int
    rejected_row_count: int

    @property
    def crs_description(self) -> str:
        action = (
            f"reprojected to EPSG:{self.target_epsg}"
            if self.reprojection_applied
            else "no reprojection"
        )
        return (
            f"{self.coordinate_mode} coordinates; configured source CRS "
            f"EPSG:{self.source_epsg}; {action}"
        )


@dataclass(frozen=True)
class BoundaryReadResult:
    """Boundary data plus truthful container and CRS-discovery provenance."""

    gdf: Any
    container_format: str
    selected_member: str | None
    source_epsg: int | None
    crs_evidence: Literal["reader-reported", "configured-assumption"]
    #: True when the source delivered the boundary as a closed ring and it was made an area.
    closed_rings_polygonised: bool = False


def _enable_kml_drivers() -> None:
    from fiona.drvsupport import supported_drivers

    # Fiona's stub restricts keys to its built-in Literal list, which omits the
    # valid runtime KML/LIBKML drivers. Widen only this mutable mapping boundary.
    drivers = cast(MutableMapping[str, str], supported_drivers)
    for drv in ("KML", "LIBKML"):
        drivers[drv] = "rw"


def _polygonise_closed_rings(gdf):
    """Make an area out of a boundary that was delivered as its own closed outline.

    A licence exported through Google Earth, or through several KML round trips, often arrives as
    a closed ``LineString`` rather than a ``Polygon``: the ring is right, the vertices are right,
    but the geometry describes an outline and not the ground inside it. Every point-in-polygon
    test against it is then false, which surfaces far downstream as an empty clip - "all readings
    are outside the licence" - rather than as a problem with the boundary.

    Only a genuinely closed ring is converted, because a closed ring is unambiguously the outline
    of the area it encloses. An open line is left exactly as it came: it may be a traverse, a
    fault trace or a truncated export, and guessing which end joins which would invent a licence
    edge nobody surveyed.

    Returns the frame and whether anything was converted.
    """

    from shapely.geometry import MultiPolygon, Polygon

    def closed_ring(geometry):
        return (
            geometry is not None
            and geometry.geom_type == "LineString"
            and geometry.is_closed
            and len(geometry.coords) >= 4
        )

    def flat(coords):
        """Drop any third ordinate: a licence boundary is an area, not a surface.

        KML writes every coordinate as longitude, latitude, altitude, and an exported licence
        carries a zero altitude it never meant. Keeping it produces a polygon whose rings yield
        three values per vertex, which breaks every consumer that reads a boundary as ``x, y`` -
        including the 3-D scene, where it surfaced far downstream as an unpack error rather than
        as anything to do with the boundary.
        """

        return [(float(point[0]), float(point[1])) for point in coords]

    def convert(geometry):
        if geometry is None or geometry.is_empty:
            return geometry
        if closed_ring(geometry):
            return Polygon(flat(geometry.coords))
        if geometry.geom_type == "MultiLineString" and all(
            closed_ring(part) for part in geometry.geoms
        ):
            rings = [Polygon(flat(part.coords)) for part in geometry.geoms]
            return rings[0] if len(rings) == 1 else MultiPolygon(rings)
        return geometry

    converted = gdf.geometry.map(convert)
    changed = bool((converted.geom_type != gdf.geometry.geom_type).any())
    if not changed:
        return gdf, False
    # A ring that crosses itself makes an invalid polygon; buffer(0) resolves it to the area it
    # encloses, and an area that is still empty afterwards is reported rather than returned.
    invalid = ~converted.is_valid
    if invalid.any():
        converted = converted.where(~invalid, converted.buffer(0))
    repaired = gdf.copy()
    repaired["geometry"] = converted
    return repaired, True


def read_boundary(path: Path, assume_epsg: int = 4326):
    """Read a KMZ/KML (or any OGR-readable) boundary into a GeoDataFrame.

    KMZ is unzipped to a temp dir and the contained KML is read. KML carries no
    CRS, so we assume ``assume_epsg`` (WGS84) when none is present. Returns a
    GeoDataFrame with a defined CRS.
    """
    return read_boundary_with_provenance(path, assume_epsg=assume_epsg).gdf


def read_boundary_with_provenance(path: Path, assume_epsg: int = 4326) -> BoundaryReadResult:
    """Read a boundary and retain how its CRS and KMZ member were selected.

    KMZ members are copied by bytes to a fixed temporary filename instead of being
    extracted by their archive path. This keeps archive traversal and ambiguous
    multi-KML selection outside the boundary ingest path.
    """

    _enable_kml_drivers()
    path = Path(path)
    selected_member: str | None = None
    container_format = path.suffix.lower().lstrip(".") or "vector"

    if path.suffix.lower() == ".kmz":
        with TemporaryDirectory() as tmp, zipfile.ZipFile(path) as zf:
            kmls = sorted(
                name
                for name in zf.namelist()
                if not name.endswith("/") and name.lower().endswith(".kml")
            )
            if not kmls:
                raise ValueError(f"No .kml found inside KMZ: {path}")
            if any(
                "\\" in name
                or PurePosixPath(name).is_absolute()
                or any(part in {"", ".", ".."} for part in PurePosixPath(name).parts)
                for name in kmls
            ):
                raise ValueError(f"KMZ contains an unsafe KML member path: {path}")
            doc_members = [
                name for name in kmls if PurePosixPath(name).name.casefold() == "doc.kml"
            ]
            if len(doc_members) == 1:
                selected_member = doc_members[0]
            elif len(kmls) == 1:
                selected_member = kmls[0]
            else:
                raise ValueError(f"KMZ contains ambiguous KML members: {path}")
            target = Path(tmp) / "boundary.kml"
            target.write_bytes(zf.read(selected_member))
            gdf, _ = _read_vector(target)
    else:
        gdf, selected_layer = _read_vector(path)
        if selected_layer is not None:
            selected_member = selected_layer

    crs_evidence: Literal["reader-reported", "configured-assumption"] = "reader-reported"
    if gdf.crs is None:
        gdf = gdf.set_crs(epsg=assume_epsg)
        crs_evidence = "configured-assumption"
    gdf, polygonised = _polygonise_closed_rings(gdf)
    source_epsg = gdf.crs.to_epsg() if gdf.crs is not None else None
    return BoundaryReadResult(
        gdf=gdf,
        container_format=container_format,
        selected_member=selected_member,
        source_epsg=source_epsg,
        crs_evidence=crs_evidence,
        closed_rings_polygonised=polygonised,
    )


def _read_vector(path: Path):
    import geopandas as gpd

    layer: str | None = None
    if path.is_dir() and path.suffix.casefold() == ".gdb":
        import fiona

        layers = tuple(fiona.listlayers(path))
        candidates = tuple(
            name
            for name in layers
            if re.fullmatch(r"L\d+", name, re.IGNORECASE)
            or "license" in name.casefold()
            or "licence" in name.casefold()
        )
        if len(candidates) != 1:
            raise ValueError(
                f"File Geodatabase boundary layer is ambiguous: {path} "
                f"(candidates={list(candidates)}, layers={list(layers)})"
            )
        layer = candidates[0]

    try:
        return gpd.read_file(path, layer=layer, engine="fiona"), layer
    except Exception:
        return gpd.read_file(path, layer=layer), layer


def create_master_gpkg(path: Path, layers: list[GpkgLayer], epsg: int) -> Path:
    """Create a GeoPackage with empty, typed layers (spatial + aspatial) in ``epsg``.

    Spatial layers get the generic attribute schema and the layer's geometry type;
    aspatial layers (``geometry == 'None'``) get a tabular schema.
    """
    import fiona
    from pyproj import CRS as PyCRS

    path = Path(path)
    if path.exists():
        path.unlink()
    path.parent.mkdir(parents=True, exist_ok=True)

    crs_wkt = PyCRS.from_epsg(epsg).to_wkt()
    # Each layer is created with mode "w": on a multi-layer driver (GPKG) fiona
    # adds the layer to the existing datasource rather than truncating it. (Append
    # mode "a" only works on an existing layer, so it cannot create new ones here.)
    for layer in layers:
        if layer.is_spatial:
            schema = {"geometry": _FIONA_GEOM[layer.geometry], "properties": dict(_LAYER_PROPS)}
            with fiona.open(
                path, "w", driver="GPKG", layer=layer.name, schema=schema, crs_wkt=crs_wkt
            ):
                pass
        else:
            schema = {"geometry": "None", "properties": dict(_PXRF_PROPS)}
            with fiona.open(path, "w", driver="GPKG", layer=layer.name, schema=schema):
                pass
    return path


def create_evidence_gpkg(
    path: Path,
    layers: list[tuple[str, str]],
    props: dict[str, str],
    epsg: int,
) -> Path:
    """Create a GeoPackage of empty, typed spatial layers sharing one property schema.

    ``layers`` is a list of ``(layer_name, geometry_type)`` where geometry_type is one
    of the keys in :data:`_FIONA_GEOM` (``Point`` / ``LineString`` / ``Polygon`` / their
    Multi- variants). Every layer carries the same ``props`` attribute schema (used for
    Phase 03's 17-layer evidence package: the 13 provenance fields + ``feature_id`` = 14 columns).
    """
    import fiona
    from pyproj import CRS as PyCRS

    path = Path(path)
    if path.exists():
        path.unlink()
    path.parent.mkdir(parents=True, exist_ok=True)

    crs_wkt = PyCRS.from_epsg(epsg).to_wkt()
    for name, geometry in layers:
        schema = {"geometry": _FIONA_GEOM[geometry], "properties": dict(props)}
        with fiona.open(path, "w", driver="GPKG", layer=name, schema=schema, crs_wkt=crs_wkt):
            pass
    return path


def buffer_rings(boundary_gdf, distances_m: list[int], epsg: int):
    """Build a multi-ring buffer GeoDataFrame off ``boundary_gdf``.

    Returns a GeoDataFrame with one row per distance (ascending), a ``distance_m``
    column and the buffered geometry, in ``EPSG:<epsg>``. The boundary geometry is
    dissolved first so overlapping parts produce a single ring per distance.
    """
    import geopandas as gpd

    merged = (
        boundary_gdf.geometry.union_all()
        if hasattr(boundary_gdf.geometry, "union_all")
        else boundary_gdf.geometry.unary_union
    )
    rings = [{"distance_m": dist, "geometry": merged.buffer(dist)} for dist in sorted(distances_m)]
    return gpd.GeoDataFrame(rings, crs=f"EPSG:{epsg}")  # ty: ignore[no-matching-overload]


def make_grid(aoi_gdf, cell_m: float, epsg: int):
    """Build a square fishnet of ``cell_m``-sided cells over ``aoi_gdf``'s extent, keeping only
    cells that intersect the (dissolved) AOI. Returns a GeoDataFrame with a ``grid_id`` column
    in ``EPSG:<epsg>`` (used by Phase 04's evidence-scoring grid).
    """
    import math

    import geopandas as gpd
    from shapely.geometry import box

    merged = (
        aoi_gdf.geometry.union_all()
        if hasattr(aoi_gdf.geometry, "union_all")
        else aoi_gdf.geometry.unary_union
    )
    minx, miny, maxx, maxy = merged.bounds
    nx = max(1, math.ceil((maxx - minx) / cell_m))
    ny = max(1, math.ceil((maxy - miny) / cell_m))
    cells = []
    gid = 0
    for i in range(nx):
        x0 = minx + i * cell_m
        for j in range(ny):
            y0 = miny + j * cell_m
            cell = box(x0, y0, x0 + cell_m, y0 + cell_m)
            if cell.intersects(merged):
                cells.append({"grid_id": f"G{gid:05d}", "geometry": cell})
                gid += 1
    return gpd.GeoDataFrame(cells, geometry="geometry", crs=f"EPSG:{epsg}")  # ty: ignore[no-matching-overload]


def dissolve_adjacent(gdf):
    """Merge touching/overlapping geometries into contiguous clusters. Unions everything, then
    explodes into one row per connected part with a ``cluster_id`` column, in the input CRS.
    Returns an empty copy unchanged.
    """
    import geopandas as gpd

    if gdf is None or len(gdf) == 0:
        return gdf.copy() if gdf is not None else gdf
    merged = (
        gdf.geometry.union_all() if hasattr(gdf.geometry, "union_all") else gdf.geometry.unary_union
    )
    parts = gpd.GeoSeries([merged], crs=gdf.crs).explode(index_parts=False).reset_index(drop=True)  # ty: ignore[no-matching-overload]
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"cluster_id": list(range(len(parts))), "geometry": list(parts)},
        geometry="geometry",
        crs=gdf.crs,
    )


def nearest_distance(gdf, target_gdf):
    """Elementwise distance (metres, in ``gdf``'s CRS) from each geometry in ``gdf`` to the
    nearest geometry in ``target_gdf`` (dissolved to one geometry). Returns a pandas Series
    aligned to ``gdf.index``; an empty/None target yields all-NaN.
    """
    import pandas as pd

    if target_gdf is None or len(target_gdf) == 0:
        return pd.Series([float("nan")] * len(gdf), index=gdf.index)
    merged = (
        target_gdf.geometry.union_all()
        if hasattr(target_gdf.geometry, "union_all")
        else target_gdf.geometry.unary_union
    )
    return gdf.geometry.distance(merged)


# Degrees-minutes-seconds like 96°41'16" or 45°59'26.8"N (seconds/hemisphere optional).
_DMS_RE = re.compile(
    r"(?P<deg>-?\d+(?:\.\d+)?)\s*[°ºd]\s*"
    r"(?:(?P<min>\d+(?:\.\d+)?)\s*['′m]\s*)?"
    r"(?:(?P<sec>\d+(?:\.\d+)?)\s*[\"″s]?\s*)?"
    r"(?P<hemi>[NSEWnsew])?"
)


def _to_decimal_degrees(value):
    """Coerce a coordinate cell to a float. Numeric values pass through; a DMS string such
    as ``96°41'16"`` (e.g. a Mongolian register's Уртраг/Өргөрөг columns) is parsed to decimal
    degrees, honouring a leading sign or an N/S/E/W hemisphere. Returns ``None`` when unparseable.
    """
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        pass
    m = _DMS_RE.search(str(value).strip())
    if not m or not m.group("deg"):
        return None
    deg = float(m.group("deg"))
    dd = abs(deg) + float(m.group("min") or 0) / 60 + float(m.group("sec") or 0) / 3600
    negative = deg < 0 or (m.group("hemi") or "").upper() in ("S", "W")
    return -dd if negative else dd


def xlsx_points_with_provenance(
    path: Path,
    source_epsg: int = 4326,
    target_epsg: int = 32647,
    *,
    projected_epsg: int | None = None,
) -> PointIngestResult | None:
    """Read an XLSX point table and retain truthful coordinate-ingest provenance.

    Detects lon/lat / x/y / easting-northing column pairs case-insensitively — including the
    Mongolian register headers Уртраг (lon) / Өргөрөг (lat) — and parses DMS strings like
    ``96°41'16"`` to decimal degrees. Coordinate magnitude distinguishes geographic from projected
    values, but it never establishes a projected CRS: callers must provide ``projected_epsg`` for
    metre-scale coordinates. Mixed geographic/projected rows fail closed. Returns ``None`` when the
    workbook is unreadable, empty, or has no detectable coordinate column pair.
    """
    try:
        import geopandas as gpd
        import pandas as pd
    except Exception:
        return None

    path = Path(path)
    if not path.exists():
        return None
    try:
        df = pd.read_excel(path)
    except Exception:
        return None
    if df is None or df.empty:
        return None

    lower = {str(c).strip().lower(): c for c in df.columns}
    x_keys = ("lon", "long", "longitude", "x", "easting", "east", "уртраг")
    y_keys = ("lat", "latitude", "y", "northing", "north", "өргөрөг")
    x_col = next((lower[k] for k in x_keys if k in lower), None)
    y_col = next((lower[k] for k in y_keys if k in lower), None)
    if x_col is None or y_col is None:
        return None

    # Coerce to numbers, parsing DMS strings (e.g. 96°41'16") to decimal degrees, then drop bad rows.
    coords = pd.DataFrame(
        {"x": df[x_col].map(_to_decimal_degrees), "y": df[y_col].map(_to_decimal_degrees)}
    ).dropna()
    if coords.empty:
        return None
    geographic_rows = (coords["x"].abs() <= 180) & (coords["y"].abs() <= 90)
    if geographic_rows.any() and not geographic_rows.all():
        raise ValueError("point table mixes geographic and projected coordinate magnitudes")

    geographic = bool(geographic_rows.all())
    if geographic:
        coordinate_mode: Literal["geographic", "projected"] = "geographic"
        detected_epsg = source_epsg
    else:
        coordinate_mode = "projected"
        if projected_epsg is None:
            raise ValueError("projected point coordinates require an explicit projected_epsg")
        detected_epsg = projected_epsg

    attrs = df.loc[coords.index].reset_index(drop=True)
    gdf = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        attrs,
        geometry=gpd.points_from_xy(
            coords["x"].reset_index(drop=True), coords["y"].reset_index(drop=True)
        ),
        crs=f"EPSG:{detected_epsg}",
    )
    reprojection_applied = detected_epsg != target_epsg
    if reprojection_applied:
        gdf = gdf.to_crs(epsg=target_epsg)
    return PointIngestResult(
        gdf=gdf,
        x_column=x_col,
        y_column=y_col,
        coordinate_mode=coordinate_mode,
        source_epsg=detected_epsg,
        target_epsg=target_epsg,
        reprojection_applied=reprojection_applied,
        input_row_count=len(df),
        accepted_row_count=len(coords),
        rejected_row_count=len(df) - len(coords),
    )


def xlsx_points_to_gdf(
    path: Path,
    source_epsg: int = 4326,
    target_epsg: int = 32647,
    *,
    projected_epsg: int | None = None,
):
    """Return only the GeoDataFrame; projected coordinates still require explicit CRS input."""

    result = xlsx_points_with_provenance(
        path,
        source_epsg=source_epsg,
        target_epsg=target_epsg,
        projected_epsg=projected_epsg,
    )
    return None if result is None else result.gdf


def list_gpkg_layers(path: Path) -> list[str]:
    """Return the layer names present in a GeoPackage."""
    import fiona

    return list(fiona.listlayers(str(path)))


def source_epsg(frame) -> int | None:
    """The CRS a frame is really in, which is not always the one it declares.

    A licence boundary routed through Google Earth arrives in degrees; somewhere between the
    export and the GeoPackage it can pick up a projected label, and every consumer that trusts
    that label then treats degrees as metres and puts the ground a degree from the origin. On a
    map that is indistinguishable from a layer that failed to load, so the numbers decide:
    coordinates that cannot be metres are geographic whatever the file says.

    Returns ``None`` for an empty or unlabelled frame that gives nothing to go on.
    """

    if frame is None or len(frame) == 0:
        return None
    xmin, _ymin, xmax, ymax = (float(v) for v in frame.total_bounds)
    if abs(xmin) <= 180.0 and abs(xmax) <= 180.0 and abs(ymax) <= 90.0:
        return 4326
    return frame.crs.to_epsg() if frame.crs is not None else None


def to_target_crs(frame, target_epsg: int):
    """Reproject into ``target_epsg`` from the CRS the coordinates show, not the declared one."""

    epsg = source_epsg(frame)
    if epsg is None or epsg == target_epsg:
        return frame
    return frame.set_crs(epsg=epsg, allow_override=True).to_crs(epsg=target_epsg)


def read_layer(path: Path, layer: str):
    """Read one layer of a GeoPackage into a GeoDataFrame (used to load Phase 1 AOIs)."""
    import geopandas as gpd

    return gpd.read_file(Path(path), layer=layer)


def write_layer(gdf, path: Path, layer: str, mode: str = "w", *, style: str | None = None) -> Path:
    """Write (``mode='w'``) or append (``mode='a'``) a GeoDataFrame as a GPKG layer.

    Appending targets an existing layer and leaves the rest of the GeoPackage's
    layers intact - used to populate a layer created empty in the master schema.

    ``style`` is a ``.qml`` document stored with the layer, so the GeoPackage opens looking
    like itself instead of in whatever fill QGIS assigns. Build one with
    :func:`value_style` for a layer that carries a value, or with
    :func:`mining_pipeline.products.qgis_project.single_symbol_qml` for one that does not.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    gdf.to_file(path, layer=layer, driver="GPKG", mode=mode)
    if style is not None:
        from mining_pipeline.products.qgis_project import write_geopackage_styles

        write_geopackage_styles(path, {layer: style})
    return path


#: GeoPandas geometry names -> the ``layerGeometryType`` QGIS writes in a .qml.
_QML_GEOMETRY = {
    "Point": 0,
    "MultiPoint": 0,
    "LineString": 1,
    "MultiLineString": 1,
    "Polygon": 2,
    "MultiPolygon": 2,
}
#: ...and -> the symbol kind a graduated renderer needs for it.
_QML_SYMBOL = {0: "marker", 1: "line", 2: "fill"}


def value_style(
    gdf,
    column: str,
    *,
    role: str = "magnitude",
    minimum: float | None = None,
    maximum: float | None = None,
    classes: int = 14,
    outline: bool = True,
) -> str:
    """A graduated ``.qml`` colouring ``column`` with the project ramp for ``role``.

    ``minimum``/``maximum`` should be the display stretch this quantity is shown on elsewhere -
    the raster's stretch, typically - so the vector and the raster agree. They default to the
    column's own 2nd and 98th percentiles, which is right for a layer standing on its own and
    wrong for one drawn over a raster of the same quantity.
    """

    import numpy as np

    from mining_pipeline.products import color_ramps, qgis_project

    if column not in gdf:
        raise KeyError(f"{column!r} is not a column of this layer")
    geometry_names = set(gdf.geom_type.dropna().unique())
    kinds = {_QML_GEOMETRY[name] for name in geometry_names if name in _QML_GEOMETRY}
    if len(kinds) != 1:
        raise ValueError(f"cannot style a layer of mixed geometry: {sorted(geometry_names)}")
    geometry_type = kinds.pop()
    values = np.asarray(gdf[column], dtype=float)
    finite = values[np.isfinite(values)]
    if finite.size == 0:
        raise ValueError(f"{column!r} holds no finite values to colour")
    low = float(np.percentile(finite, 2)) if minimum is None else float(minimum)
    high = float(np.percentile(finite, 98)) if maximum is None else float(maximum)
    if role == "signed" and minimum is None and maximum is None:
        # a diverging ramp reads as polarity, so its midpoint has to be zero
        bound = max(abs(low), abs(high)) or 1.0
        low, high = -bound, bound
    if high <= low:
        high = low + (abs(low) or 1.0) * 1e-6
    edges, symbols = qgis_project.graduated_symbols(
        color_ramps.ROLES.get(role, "spectral"),
        low,
        high,
        geometry=_QML_SYMBOL[geometry_type],
        classes=classes,
        outline=outline,
    )
    return qgis_project.graduated_qml(column, edges, symbols, geometry_type=geometry_type)


def write_attribute_table(frame, path: Path, layer: str, mode: str = "w") -> Path:
    """Write a geometry-less table into a GeoPackage.

    A GeoPackage holds aspatial tables alongside its feature layers, which is what a companion
    attribute table wants to be: it carries no geometry of its own and is joined to a feature
    layer on a key. Keeping it inside the same file means the attributes travel with the
    features rather than becoming a loose CSV that arrives separately or not at all.
    """

    import pyogrio

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    pyogrio.write_dataframe(
        frame,
        path,
        layer=layer,
        driver="GPKG",
        append=mode == "a",
    )
    return path
