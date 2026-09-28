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
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

__all__ = ["FilledBands", "bands_from_grid", "write_filled_bands"]


@dataclass(frozen=True)
class FilledBands:
    #: the banded polygons, as a GeoDataFrame
    frame: Any
    band_count: int
    interior_gap_m2: float
    source: str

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
    edges = np.concatenate(
        [[float(np.nanmin(values)) - 1.0], inner, [float(np.nanmax(values)) + 1.0]]
    )
    code = np.full(values.shape, -1, dtype="int32")
    for index in range(len(edges) - 1):
        code[finite & (values >= edges[index]) & (values < edges[index + 1])] = index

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
        frame=frame, band_count=len(frame), interior_gap_m2=max(0.0, gap), source=source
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
    frame.to_file(gpkg, layer=layer, driver="GPKG")
    # The stretch is the inner range - the first and last classes are the tails, and colouring
    # across them would push every real band into the middle of the ramp.
    low = float(frame["nt_low"].iloc[1]) if minimum is None else minimum
    high = float(frame["nt_high"].iloc[-2]) if maximum is None else maximum
    # The polygons already carry their own edges, tails included; those exact edges go in, so
    # each band is coloured at its own midpoint against the stretch and the legend matches.
    band_edges = [float(frame["nt_low"].iloc[0])] + [
        float(value) for value in frame["nt_high"].tolist()
    ]
    edges, symbols = qgis_project.graduated_symbols(
        ramp, low, high, geometry="fill", edges=band_edges, outline=False
    )
    document = qgis_project.graduated_qml("nt_mid", edges, symbols, geometry_type=2)
    qgis_project.write_geopackage_styles(gpkg, {layer: document})
    return gpkg
