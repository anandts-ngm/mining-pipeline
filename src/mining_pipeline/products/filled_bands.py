"""A gridded field as filled colour bands, so a GeoPackage reads as a surface and not as lines.

Every vector we ship from a grid is currently an outline or a contour: coverage boundaries,
50 nT contours, footprints. Opened together they draw a wireframe, and the field itself is only
visible if the reader also loads the raster and styles it. This writes the field as polygons -
one per colour band, edges unstroked - so the layer alone carries the picture.

It is a presentation surface and says so in its own attributes. Banding quantises the field to
its class width, the polygons inherit whatever interpolation filled the grid, and a smoothed
input moves values. Nothing here should be measured off; the grid it came from is the
measurement, and ``bands_from_grid`` keeps a pointer to it in every row.

Neighbouring bands are given a small outward buffer. Simplifying each band on its own leaves
hairline gaps along the shared edge - a fraction of a percent of the area, and QGIS draws every
one of them as a white seam across the map. Overlapping by half a cell costs nothing that is
visible and removes them.
"""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from xml.etree import ElementTree as ET

import numpy as np

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.directory_transaction import destination_lock
from mining_pipeline.core.datasets.fingerprints import sha256_bytes, sha256_file

__all__ = ["FilledBands", "bands_from_grid", "write_filled_bands"]


@dataclass(frozen=True)
class FilledBands:
    #: the banded polygons, as a GeoDataFrame
    frame: Any
    band_count: int
    interior_gap_m2: float
    source: str
    minimum: float | None = None
    maximum: float | None = None
    class_edges: tuple[float, ...] = ()

    @property
    def seamless(self) -> bool:
        """True when the bands leave no gap a reader would see as a seam."""

        return self.interior_gap_m2 < 1.0


def bands_from_grid(
    values: np.ndarray,
    transform,
    *,
    epsg: int,
    minimum: float,
    maximum: float,
    classes: int = 28,
    simplify_cells: float = 0.3,
    overlap_cells: float = 0.45,
    source: str = "",
):
    """Cut ``values`` into ``classes`` bands between ``minimum`` and ``maximum`` as polygons.

    The range is the display stretch, not the data range: a band map is read against the same
    stretch as the raster beside it, and values outside it belong in the end bands rather than
    pushing every other band off the ramp. Two extra classes carry the tails.
    """

    import geopandas as gpd
    from rasterio.features import shapes
    from shapely.geometry import shape
    from shapely.ops import unary_union

    if classes < 2:
        raise ValueError("a banded surface needs at least two classes")
    if not (math.isfinite(minimum) and math.isfinite(maximum)) or maximum <= minimum:
        raise ValueError(f"band range must be finite and increasing, got {minimum}..{maximum}")
    finite = np.isfinite(values)
    if not finite.any():
        raise ValueError("the grid has no finite cells to band")

    inner = np.linspace(minimum, maximum, classes - 1)
    floor = min(float(values[finite].min()), minimum)
    ceiling = max(float(values[finite].max()), maximum)
    lower = min(floor - 1.0, math.nextafter(floor, -math.inf))
    upper = max(ceiling + 1.0, math.nextafter(ceiling, math.inf))
    edges = np.concatenate([[lower], inner, [upper]])
    if not np.isfinite(edges).all() or np.any(np.diff(edges) <= 0):
        raise ValueError("band class edges must be finite and increasing")
    code = np.full(values.shape, -1, dtype="int32")
    code[finite] = np.searchsorted(inner, values[finite], side="right")

    cell = float(abs(transform.a))
    # The ground the bands have to cover. A grid masked to surveyed ground has real holes in
    # it, and those must stay holes - measuring gaps against the union alone counts them as
    # seams and reports a faithful surface as broken.
    present = (code >= 0).astype("uint8")
    covered = unary_union(
        [
            shape(geometry)
            for geometry, _ in shapes(present, mask=present.astype(bool), transform=transform)
        ]
    )
    rows = []
    for geometry, value in shapes(code, mask=code >= 0, transform=transform):
        index = int(value)
        rows.append(
            {
                "band": index,
                "nt_low": float(edges[index]),
                "nt_high": float(edges[index + 1]),
                "nt_mid": float((edges[index] + edges[index + 1]) / 2.0),
                "presentation_only": 1,
                "source_grid": source,
                "geometry": shape(geometry),
            }
        )
    frame = gpd.GeoDataFrame(rows, crs=f"EPSG:{epsg}")  # ty: ignore[no-matching-overload]
    frame = frame.dissolve(
        by="band",
        aggfunc={
            "nt_low": "first",
            "nt_high": "first",
            "nt_mid": "first",
            "presentation_only": "first",
            "source_grid": "first",
        },
    ).reset_index()
    frame["geometry"] = (
        frame.geometry.simplify(cell * simplify_cells).buffer(cell * overlap_cells).buffer(0)
    )
    frame = frame.sort_values("band").reset_index(drop=True)

    union = unary_union(frame.geometry.values)
    # Surveyed ground no band reached: the seams, and nothing else.
    gap = float(covered.difference(union).area)
    return FilledBands(
        frame=frame,
        band_count=len(frame),
        interior_gap_m2=max(0.0, gap),
        source=source,
        minimum=float(minimum),
        maximum=float(maximum),
        class_edges=tuple(float(value) for value in edges),
    )


def _reject_sqlite_journals(path: Path) -> None:
    journals = [
        str(member)
        for database in dict.fromkeys((path.absolute(), path.resolve()))
        for suffix in ("-wal", "-shm", "-journal")
        if (member := database.with_name(database.name + suffix)).exists()
    ]
    if journals:
        raise ValueError(
            "SQLite journal sidecars prevent filled-band publication; close database clients "
            f"and resolve their journals first: {', '.join(journals)}"
        )


def write_filled_bands(
    bands: FilledBands,
    gpkg: Path,
    *,
    layer: str,
    ramp: str = "spectral",
    minimum: float | None = None,
    maximum: float | None = None,
) -> Path:
    """Write the bands to ``gpkg`` and embed the style that makes them read as a surface."""

    from mining_pipeline.products import qgis_project

    gpkg = Path(gpkg)
    frame = bands.frame
    required = {"band", "nt_low", "nt_high", "nt_mid", "presentation_only", "source_grid"}
    if not required.issubset(frame.columns) or frame.empty or frame.crs is None:
        raise ValueError("filled bands need attributed polygons and a declared CRS")
    if (
        frame.geometry.isna().any()
        or frame.geometry.is_empty.any()
        or not frame.geometry.is_valid.all()
    ):
        raise ValueError("filled band geometries must be nonempty and valid")
    values = frame[["nt_low", "nt_high", "nt_mid"]].to_numpy(dtype=float)
    if (
        not np.isfinite(values).all()
        or np.any(values[:, 1] <= values[:, 0])
        or not np.allclose(values[:, 2], values[:, 0] / 2 + values[:, 1] / 2)
        or frame["band"].duplicated().any()
    ):
        raise ValueError("filled band intervals need finite increasing bounds and their midpoints")
    low = bands.minimum if minimum is None else minimum
    high = bands.maximum if maximum is None else maximum
    if low is None or high is None:
        raise ValueError(
            "filled bands without generation stretch need explicit minimum and maximum"
        )
    # Empty classes still delimit values: removing them joins sparse bands into false ranges.
    band_edges = bands.class_edges or tuple(sorted(set(values[:, :2].ravel())))
    if not all(math.isfinite(value) for value in band_edges):
        raise ValueError("filled band class edges must be finite")
    intervals = set(zip(band_edges, band_edges[1:], strict=False))
    if any((row[0], row[1]) not in intervals for row in values):
        raise ValueError("filled band intervals must match their generation class edges")
    edges, symbols = qgis_project.graduated_symbols(
        ramp, low, high, geometry="fill", edges=band_edges, outline=False
    )
    document = qgis_project.graduated_qml("nt_mid", edges, symbols, geometry_type=2)
    declaration, _, xml = document.partition("\n")
    style_root = ET.fromstring(xml)
    # Decimal rounding of range limits can join narrow finite classes into false intervals.
    for item, lower, upper in zip(
        style_root.findall(".//ranges/range"), edges[:-1], edges[1:], strict=True
    ):
        item.set("lower", repr(float(lower)))
        item.set("upper", repr(float(upper)))
        item.set("label", f"{float(lower)} - {float(upper)}")
    document = declaration + "\n" + ET.tostring(style_root, encoding="unicode")
    if not layer:
        raise ValueError("filled bands need a layer name")
    gpkg.parent.mkdir(parents=True, exist_ok=True)
    with (
        destination_lock(gpkg),
        TemporaryDirectory(dir=gpkg.parent, prefix=".filled-bands-") as temporary,
    ):
        staged = Path(temporary) / gpkg.name
        _reject_sqlite_journals(gpkg)
        source_hash = None
        if gpkg.exists():
            source_hash = sha256_file(gpkg)
            original = gpkg.read_bytes()
            _reject_sqlite_journals(gpkg)
            if sha256_bytes(original) != source_hash or sha256_file(gpkg) != source_hash:
                raise ValueError("filled-band destination changed during snapshot capture")
            # Opening a WAL-mode source can create sidecars even for a read-only connection.
            atomic_bytes(staged, original)
            del original
        frame.to_file(staged, layer=layer, driver="GPKG")
        qgis_project.write_geopackage_styles(staged, {layer: document})
        import geopandas as gpd

        written = gpd.read_file(staged, layer=layer)
        if len(written) != len(frame) or written.crs != frame.crs:
            raise ValueError("staged filled bands do not preserve row count and CRS")
        for name in required:
            if written[name].tolist() != frame[name].tolist():
                raise ValueError(f"staged filled bands changed {name}")
        if not all(a.equals(b) for a, b in zip(written.geometry, frame.geometry, strict=True)):
            raise ValueError("staged filled bands changed geometry")
        connection = sqlite3.connect(staged)
        try:
            if connection.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise ValueError("staged filled bands are not a valid GeoPackage")
            style = connection.execute(
                "SELECT styleQML FROM layer_styles WHERE f_table_name=? AND useAsDefault=1",
                (layer,),
            ).fetchall()
            if style != [(document,)]:
                raise ValueError("staged filled bands have no matching default style")
        finally:
            connection.close()
        _reject_sqlite_journals(staged)
        current_hash = sha256_file(gpkg) if gpkg.exists() else None
        _reject_sqlite_journals(gpkg)
        if current_hash != source_hash:
            raise ValueError("filled-band destination changed before publication")
        atomic_bytes(gpkg, staged.read_bytes())
    return gpkg
