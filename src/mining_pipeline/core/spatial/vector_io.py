"""Vector I/O helpers: layer inspection, empty typed layers, KMZ/KML boundary import and the
Master GeoPackage schema.

Every direct GDAL vector call goes through pyogrio, the engine geopandas already uses, so the
pipeline loads one GDAL build. Kept out of ``crs.py`` so the heavy pyogrio/geopandas imports stay
lazy and local to the vector code paths.
"""

from __future__ import annotations

import re
import shutil
import zipfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import Any, Literal

GEOMETRY_TYPES = frozenset(
    {"Polygon", "MultiPolygon", "LineString", "MultiLineString", "Point", "MultiPoint"}
)

#: Field types an empty layer can be created with, as the numpy dtype GDAL maps to it.
FIELD_TYPES: dict[str, str] = {"int": "int64", "float": "float64", "str": "object"}


class VectorDatasetError(ValueError):
    """GDAL could not open a vector dataset or one of its layers.

    A ValueError, so callers that treat an unreadable vector file as bad input keep doing so.
    """


@dataclass(frozen=True)
class VectorLayerInfo:
    """What a layer declares about itself, read without loading its features."""

    name: str
    #: GDAL's name, e.g. ``Point``, ``MultiPolygon Z`` or ``Unknown``; None for a table.
    geometry_type: str | None
    #: An authority code (``EPSG:32649``) when GDAL can identify one, otherwise WKT; None if unset.
    crs: str | None
    fields: tuple[str, ...]
    feature_count: int
    #: (minx, miny, maxx, maxy); None when not requested or the layer has no extent.
    bounds: tuple[float, float, float, float] | None

    @property
    def flat_geometry_type(self) -> str | None:
        """The geometry type without its Z/M dimension, e.g. ``LineString`` for ``LineString Z``."""
        if self.geometry_type is None:
            return None
        return self.geometry_type.split(" ")[0]


#: The files SQLite keeps beside a database whose latest writes are not all in its main file:
#: the write-ahead log, its shared-memory index and the rollback journal.
SQLITE_SIDECARS = ("-wal", "-shm", "-journal")


def sqlite_sidecars(path: Path | str) -> tuple[Path, ...]:
    """The SQLite files (:data:`SQLITE_SIDECARS`) lying beside the database ``path``."""

    path = Path(path)
    beside = (path.with_name(path.name + suffix) for suffix in SQLITE_SIDECARS)
    return tuple(sidecar for sidecar in beside if sidecar.is_file())


def copy_geopackage(path: Path | str, folder: Path | str) -> Path:
    """A copy of the GeoPackage ``path`` in ``folder``, under its own name, with each SQLite file
    beside it (:func:`sqlite_sidecars`). Opened, the copy holds what the latest commit wrote, and
    ``path``'s own folder is left as it was."""

    path, folder = Path(path), Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    copy = folder / path.name
    shutil.copy2(path, copy)
    for sidecar in sqlite_sidecars(path):
        shutil.copy2(sidecar, folder / sidecar.name)
    return copy


@contextmanager
def readable(path: Path | str) -> Iterator[tuple[Path, dict[str, str]]]:
    """Where ``path`` is opened to read what it holds without changing it, and the open options
    to open it with.

    A GeoPackage is an SQLite database, and opening one in place can change it. A database in
    write-ahead-log mode keeps its latest commits in its ``-wal`` file until a checkpoint copies
    them into the main file, as QField leaves the returns it syncs. Closing such a file, GDAL
    checkpoints the log into the main file and deletes the log and its ``-shm`` index, even
    when it opened the file with ``IMMUTABLE=YES``, which moreover reads the main file without
    the log's commits (GDAL 3.12; ``tests/test_vector_io_archive.py``). So a GeoPackage with an
    SQLite file beside it is copied with them into a scratch folder, deleted on leaving, and the
    copy is opened as SQLite opens a database, applying the log to the copy. A GeoPackage with
    none holds all it has in its main file and is opened immutable: SQLite then takes no lock and
    writes no file beside it. Any other file is opened where it is.
    """

    path = Path(path)
    if path.suffix.casefold() != ".gpkg":
        yield path, {}
    elif not sqlite_sidecars(path):
        yield path, {"IMMUTABLE": "YES"}
    else:
        with TemporaryDirectory(prefix="geopackage_") as scratch:
            yield copy_geopackage(path, scratch), {}


def layers(path: Path | str) -> list[tuple[str, str | None]]:
    """Each layer of a vector dataset with its geometry type (``None`` for a table), in the order
    GDAL reports them.

    The layers are listed through :func:`readable`. GDAL lists layers without open options, so
    a GeoPackage with no SQLite file beside it is opened as SQLite opens one: a database in
    write-ahead-log mode then gets a log and an index while it is open, which SQLite deletes
    again on closing it, so its folder is left as it was."""

    import pyogrio
    from pyogrio.errors import DataLayerError, DataSourceError

    with readable(path) as (source, _options):
        try:
            listed = pyogrio.list_layers(str(source))
        except (DataSourceError, DataLayerError) as exc:
            raise VectorDatasetError(f"cannot list the layers of {path}: {exc}") from exc
    return [(str(name), None if kind is None else str(kind)) for name, kind in listed]


def layer_names(path: Path | str) -> list[str]:
    """Names of the layers in a vector dataset, in the order GDAL reports them (:func:`layers`)."""

    return [name for name, _kind in layers(path)]


def layer_named(path: Path | str, name: str) -> str:
    """The one layer of ``path`` called ``name``, matched with surrounding spaces ignored:
    delivered layers carry names ending in spaces (Nudengiin Khar's Nogoon Tolgoi map)."""

    names = layer_names(path)
    matches = [layer for layer in names if layer.strip() == name.strip()]
    if len(matches) != 1:
        raise ValueError(f"{path} holds no single layer named {name!r}: {names}")
    return matches[0]


def layer_info(
    path: Path | str, layer: str | None = None, *, bounds: bool = False
) -> VectorLayerInfo:
    """Geometry type, CRS, fields and exact feature count of one layer (the first by default),
    read through :func:`readable`."""
    import pyogrio
    from pyogrio.errors import DataLayerError, DataSourceError

    with readable(path) as (source, options):
        try:
            info = pyogrio.read_info(
                str(source),
                layer=layer,
                force_feature_count=True,
                force_total_bounds=bounds,
                **options,
            )
        except (DataSourceError, DataLayerError) as exc:
            raise VectorDatasetError(f"cannot read layer {layer!r} of {path}: {exc}") from exc
    total = info.get("total_bounds") if bounds else None
    return VectorLayerInfo(
        name=str(info.get("layer_name") or layer or ""),
        geometry_type=info.get("geometry_type"),
        crs=info.get("crs"),
        fields=tuple(str(name) for name in info.get("fields", ())),
        feature_count=int(info.get("features", 0)),
        bounds=None if total is None else tuple(float(value) for value in total),  # ty: ignore[invalid-argument-type]
    )


def layer_fields(path: Path | str, layer: str | None = None) -> tuple[str, ...]:
    """The attribute fields of one layer (the first by default), read through :func:`readable`
    without counting its features."""

    import pyogrio
    from pyogrio.errors import DataLayerError, DataSourceError

    with readable(path) as (source, options):
        try:
            info = pyogrio.read_info(str(source), layer=layer, **options)
        except (DataSourceError, DataLayerError) as exc:
            raise VectorDatasetError(f"cannot read layer {layer!r} of {path}: {exc}") from exc
    return tuple(str(name) for name in info.get("fields", ()))


def read_attributes(
    path: Path | str, layer: str | None = None, *, columns: Sequence[str] | None = None
):
    """A layer's attribute table as a pandas DataFrame, without reading geometry."""

    return read_layer_as_written(
        path, layer, columns=None if columns is None else list(columns), read_geometry=False
    )


def read_records(
    path: Path | str, layer: str | None = None, *, columns: Sequence[str] | None = None
) -> list[dict[str, Any]]:
    """A layer's attributes as one dict per feature, with missing values as None, not NaN."""
    frame = read_attributes(path, layer, columns=columns)
    return frame.astype(object).where(frame.notna(), None).to_dict("records")


def write_typed_layer(
    path: Path | str,
    layer: str,
    geometry_type: str | None,
    fields: Mapping[str, str],
    records: Sequence[Mapping[str, Any]] = (),
    *,
    crs_wkt: str | None = None,
) -> None:
    """Write a GeoPackage layer whose field types are declared, not inferred from the values.

    ``fields`` maps names to ``int``, ``float`` or ``str``, so a layer keeps its schema even when
    it has no features or a column holds only nulls. Each record supplies those fields and, unless
    ``geometry_type`` is None (an attribute-only table), a shapely ``geometry``. ``Unknown``
    accepts mixed geometry types. The file is created if needed and its other layers are kept.
    """
    import numpy as np
    import shapely
    from pyogrio.raw import write

    if geometry_type is not None and geometry_type not in GEOMETRY_TYPES | {"Unknown"}:
        raise ValueError(f"unsupported geometry type {geometry_type!r}")
    try:
        dtypes = [FIELD_TYPES[kind] for kind in fields.values()]
    except KeyError as exc:
        raise ValueError(
            f"unsupported field type {exc.args[0]!r}: use {sorted(FIELD_TYPES)}"
        ) from exc
    geometry = None
    if geometry_type is not None:
        geometry = np.empty(len(records), dtype=object)
        geometry[:] = [shapely.to_wkb(record["geometry"]) for record in records]
    write(
        str(path),
        geometry,
        [
            np.array([record.get(name) for record in records], dtype=dtype)
            for name, dtype in zip(fields, dtypes, strict=True)
        ],
        list(fields),
        layer=layer,
        driver="GPKG",
        geometry_type=geometry_type,
        crs=crs_wkt if geometry_type is not None else None,
        append=False,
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


#: The formats whose coordinates are longitude and latitude on WGS84 by their own definition
#: (OGC KML 2.2, 07-147r2, section 6.2), so a layer of them that reports no CRS still has one.
GEOGRAPHIC_FORMATS = frozenset({".kml", ".kmz"})


def read_boundary(
    path: Path,
    assume_epsg: int = 4326,
    *,
    declared_epsg: int | None = None,
    layer: str | None = None,
):
    """A licence or area boundary as a GeoDataFrame in its own CRS
    (:func:`read_boundary_with_provenance`)."""

    return read_boundary_with_provenance(
        path, assume_epsg=assume_epsg, declared_epsg=declared_epsg, layer=layer
    ).gdf


def read_boundary_in(
    path: Path, epsg: int, *, declared_epsg: int | None = None, layer: str | None = None
):
    """A boundary (:func:`read_boundary`) reprojected to ``epsg``."""

    return to_target_crs(read_boundary(path, declared_epsg=declared_epsg, layer=layer), epsg)


def read_boundary_with_provenance(
    path: Path,
    assume_epsg: int = 4326,
    *,
    declared_epsg: int | None = None,
    layer: str | None = None,
) -> BoundaryReadResult:
    """Read a boundary (``layer``, else its file's first layer, or a File Geodatabase's one
    licence layer) and retain how its CRS and KMZ member were selected.

    A layer that reports its CRS is read in it. One that reports none takes ``declared_epsg``,
    the CRS its configuration declares for it, and failing that, only where it is KML or KMZ
    (:data:`GEOGRAPHIC_FORMATS`), ``assume_epsg``, the geographic CRS the format defines. Any
    other file without a CRS is refused: its numbers could be in any CRS, and stamping one on
    them would place the licence wherever they happen to fall.

    KMZ members are copied by bytes to a fixed temporary filename instead of being
    extracted by their archive path. This keeps archive traversal and ambiguous
    multi-KML selection outside the boundary ingest path.
    """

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
            gdf, _ = _read_vector(target, layer)
    else:
        gdf, selected_layer = _read_vector(path, layer)
        if selected_layer is not None:
            selected_member = selected_layer

    crs_evidence: Literal["reader-reported", "configured-assumption"] = "reader-reported"
    if gdf.crs is None:
        if declared_epsg is not None:
            gdf = gdf.set_crs(epsg=declared_epsg)
        elif path.suffix.casefold() in GEOGRAPHIC_FORMATS:
            gdf = gdf.set_crs(epsg=assume_epsg)
        else:
            raise ValueError(
                f"{path} ({layer or 'first layer'}) declares no CRS and none is declared for it"
            )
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


def _read_vector(path: Path, layer: str | None = None):
    if layer is None and path.is_dir() and path.suffix.casefold() == ".gdb":
        layers = tuple(layer_names(path))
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

    return read_layer_as_written(path, layer), layer


def source_epsg(frame) -> int | None:
    """The declared EPSG code, or None for an unknown or non-EPSG CRS.

    Coordinate magnitudes cannot distinguish degrees from projected metres near
    the origin. Repairing an incorrect declaration requires source evidence.
    """
    if frame is None or frame.crs is None:
        return None
    return frame.crs.to_epsg()


def to_target_crs(frame, target_epsg: int, *, source_crs=None):
    """Reproject a declared CRS; an unlabelled frame needs explicit ``source_crs``."""
    from pyproj import CRS

    if source_crs is not None:
        supplied = CRS.from_user_input(source_crs)
        if frame.crs is not None and frame.crs != supplied:
            raise ValueError("explicit source CRS conflicts with the frame's declared CRS")
        if frame.crs is None:
            frame = frame.set_crs(supplied)
    if frame.crs is None:
        raise ValueError("frame has no source CRS; supply source_crs explicitly")
    return frame if frame.crs == CRS.from_epsg(target_epsg) else frame.to_crs(epsg=target_epsg)


def read_layer_as_written(path: Path | str, layer: str | None = None, **read):
    """One layer (the first where ``layer`` is None) as its file holds it, in its own CRS or
    none: a GeoDataFrame, or a DataFrame for a table without geometry. ``read`` passes on what
    ``pyogrio.read_dataframe`` reads (``columns``, ``read_geometry``, ``fid_as_index``, ...).
    The file is opened through :func:`readable`, so its folder is left as it was."""

    import pyogrio
    from pyogrio.errors import DataLayerError, DataSourceError

    with readable(path) as (source, options):
        try:
            return pyogrio.read_dataframe(source, layer=layer, **read, **options)
        except (DataSourceError, DataLayerError) as exc:
            raise VectorDatasetError(f"cannot read layer {layer!r} of {path}: {exc}") from exc


def read_layer_in(
    path: Path | str,
    layer: str | None,
    epsg: int,
    *,
    feature: int | None = None,
    columns: Sequence[str] | None = None,
    bbox: tuple[float, float, float, float] | None = None,
):
    """A vector layer (the first where ``layer`` is None) in ``epsg``: only its ``columns`` and
    the features crossing ``bbox`` where given, and only the ``feature``-th of the features read,
    counting from 1, where given.

    A layer without a declared CRS is refused: stamping the project's on it would draw it, and
    measure against it, wherever its numbers happen to fall. The file is opened through
    :func:`readable`, so its folder is left as it was.
    """

    named = layer or "first layer"
    frame = read_layer_as_written(
        path, layer, columns=None if columns is None else list(columns), bbox=bbox
    )
    if frame.crs is None:
        raise ValueError(f"{path} ({named}) declares no CRS")
    if feature is not None:
        if not 1 <= feature <= len(frame):
            raise ValueError(f"{path} ({named}) holds {len(frame)} features, not feature {feature}")
        frame = frame.iloc[[feature - 1]]
    return to_target_crs(frame, epsg)


def write_layer(gdf, path: Path, layer: str, mode: str = "w") -> Path:
    """Write or append a GeoPackage layer without presentation dependencies."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    gdf.to_file(path, layer=layer, driver="GPKG", mode=mode)
    return path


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
