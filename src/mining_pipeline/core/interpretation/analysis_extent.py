"""The ground a calculation covers, derived from where its declared evidence reaches.

A hand-drawn analysis polygon goes stale as soon as a survey line or a flight block is added,
and silently drops what lies outside it. The extent here is the union of each declared
source's own footprint, buffered by a declared distance and clipped to a declared boundary,
so new evidence widens it and the record says what shaped it. Ground inside the extent that no
source reaches stays uncommitted downstream, never absent.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

__all__ = ["evidence_extent", "footprint"]


def footprint(item: dict[str, Any], *, epsg: int, resolve: Callable[[Any], Path]):
    """One declared footprint as a geometry in ``epsg``.

    ``vector`` reads every feature of a vector layer (coverage polygons, survey lines, collar
    points); ``ip_sections`` traces each 2.5-D section model listed by its glob patterns along
    its stations; ``magnetic_models`` takes the horizontal outline of the cells each inversion
    model holds above its sensitivity floor.
    """

    import glob

    import geopandas as gpd
    import numpy as np
    import pandas as pd
    import shapely
    from shapely.geometry import LineString

    if "vector" in item:
        frame = gpd.read_file(resolve(item["vector"]), layer=item.get("layer")).to_crs(epsg)
        return frame.geometry.union_all()
    if "ip_sections" in item:
        lines = []
        for pattern in item["ip_sections"]:
            for path in sorted(glob.glob(str(resolve(pattern)))):
                model = pd.read_parquet(path, columns=["along_m", "easting", "northing"])
                ordered = model.sort_values("along_m")[["easting", "northing"]].to_numpy(float)
                lines.append(LineString(ordered))
        return shapely.union_all(lines) if lines else shapely.Point()
    if "magnetic_models" in item:
        import pyvista as pv

        outlines = []
        for pattern in item["magnetic_models"]:
            for path in sorted(glob.glob(str(resolve(pattern)))):
                mesh = pv.read(path)
                centres = np.asarray(mesh.cell_centers().points)
                keep = np.ones(len(centres), bool)
                field = item.get("sensitivity_field")
                if field and field in mesh.cell_data:
                    sensitivity = np.asarray(mesh.cell_data[field], dtype=float)
                    floor = np.nanpercentile(
                        sensitivity, float(item.get("sensitivity_percentile", 0))
                    )
                    keep &= sensitivity >= floor
                points = shapely.points(centres[keep, 0], centres[keep, 1])
                outlines.append(shapely.concave_hull(shapely.multipoints(points), ratio=0.1))
        return shapely.union_all(outlines) if outlines else shapely.Point()
    raise ValueError(f"unknown footprint declaration: {sorted(item)}")


def evidence_extent(
    items: Sequence[dict[str, Any]],
    *,
    epsg: int,
    resolve: Callable[[Any], Path],
    buffer_m: float,
    boundary=None,
    window=None,
):
    """Union of the buffered footprints, clipped to ``boundary`` and ``window`` when given.

    ``window`` is a declared study area, such as a corridor along one survey line: it can only
    narrow the extent, so ground inside it that no footprint reaches stays outside.

    Returns the extent and one record per footprint: what it is, its area and how much of the
    extent it alone accounts for.
    """

    import shapely

    if not items:
        raise ValueError("an evidence extent needs at least one declared footprint")
    shapes = []
    records = []
    for item in items:
        shape = footprint(item, epsg=epsg, resolve=resolve)
        if shape.is_empty:
            raise ValueError(f"declared footprint has no geometry: {item}")
        buffered = shape.buffer(float(buffer_m))
        shapes.append(buffered)
        records.append(
            {"footprint": {k: v for k, v in item.items() if k != "basis"}, "area_m2": buffered.area}
        )
    extent = shapely.union_all(shapes)
    if boundary is not None:
        extent = extent.intersection(boundary)
    if extent.is_empty:
        raise ValueError("the declared footprints do not reach inside the boundary")
    if window is not None:
        extent = extent.intersection(window)
        if extent.is_empty:
            raise ValueError("the declared footprints do not reach inside the study window")
    for record, shape in zip(records, shapes, strict=True):
        others = (
            shapely.union_all([s for s in shapes if s is not shape]) if len(shapes) > 1 else None
        )
        alone = shape.difference(others) if others is not None else shape
        record["area_only_this_footprint_m2"] = float(alone.intersection(extent).area)
    return extent, records
