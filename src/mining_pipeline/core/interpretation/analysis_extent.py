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

__all__ = [
    "declared_extent",
    "declared_footprint",
    "evidence_extent",
    "footprint",
    "grid_box",
]


#: The keys each kind of footprint may declare beside its ``basis``. A key outside them is
#: refused rather than ignored: a footprint that names one feature of a layer and is read by
#: code that does not know the key would silently take every feature of the layer instead.
FOOTPRINT_KEYS = {
    "vector": {"vector", "layer", "feature"},
    "ip_sections": {"ip_sections"},
    "magnetic_models": {"magnetic_models", "sensitivity_field", "sensitivity_percentile"},
}


def footprint(item: dict[str, Any], *, epsg: int, resolve: Callable[[Any], Path]):
    """One declared footprint as a geometry in ``epsg``.

    ``vector`` reads every feature of a vector layer (coverage polygons, survey lines, collar
    points), or only the ``feature``-th, counting from 1, for areas delivered as unnamed
    outlines of one layer; ``ip_sections`` traces each 2.5-D section model listed by its glob
    patterns along its stations; ``magnetic_models`` takes the horizontal outline of the cells
    each inversion model holds in its core (where the model marks it, ``in_core``) and above
    its sensitivity floor.
    """

    import glob

    import numpy as np
    import pandas as pd
    import shapely
    from shapely.geometry import LineString

    kind = next((name for name in FOOTPRINT_KEYS if name in item), None)
    if kind is None:
        raise ValueError(f"unknown footprint declaration: {sorted(item)}")
    unknown = set(item) - FOOTPRINT_KEYS[kind] - {"basis"}
    if unknown:
        raise ValueError(f"a {kind} footprint declares unknown keys {sorted(unknown)}")
    if kind == "vector":
        from mining_pipeline.core.spatial.vector_io import read_layer_in

        frame = read_layer_in(
            resolve(item["vector"]), item.get("layer"), epsg, feature=item.get("feature")
        )
        return frame.geometry.union_all()
    if kind == "ip_sections":
        lines = []
        for pattern in item["ip_sections"]:
            for path in sorted(glob.glob(str(resolve(pattern)))):
                model = pd.read_parquet(path, columns=["along_m", "easting", "northing"])
                ordered = model.sort_values("along_m")[["easting", "northing"]].to_numpy(float)
                lines.append(LineString(ordered))
        return shapely.union_all(lines) if lines else shapely.Point()
    if kind == "magnetic_models":
        import pyvista as pv

        from mining_pipeline.core.magnetics.bodies import scope_metadata
        from mining_pipeline.core.magnetics.model_quality import IN_CORE
        from mining_pipeline.core.sensitivity_doi import recorded_core, sensitivity_floor

        outlines = []
        for pattern in item["magnetic_models"]:
            for path in sorted(glob.glob(str(resolve(pattern)))):
                mesh = pv.read(path)
                centres = np.asarray(mesh.cell_centers().points)
                keep = np.ones(len(centres), bool)
                # A model's mesh is padded far beyond the ground its readings cover, and the
                # padding is not evidence. A model that marks its core is outlined by it.
                if IN_CORE in mesh.cell_data:
                    keep &= np.asarray(mesh.cell_data[IN_CORE], dtype=float) > 0
                field = item.get("sensitivity_field")
                if field and field in mesh.cell_data:
                    sensitivity = np.asarray(mesh.cell_data[field], dtype=float)
                    sizes = mesh.compute_cell_sizes(length=False, area=False, volume=True)
                    # The floor is a share of the model's core by volume; the outline then
                    # takes every cell at or above it, wherever it lies.
                    floor = sensitivity_floor(
                        sensitivity,
                        np.abs(np.asarray(sizes.cell_data["Volume"], dtype=float)),
                        float(item.get("sensitivity_percentile", 0)),
                        recorded_core(mesh.cell_data, scope_metadata(Path(path).parent)),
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


def declared_footprint(item: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    """A footprint that says ``declared`` takes the models the specification already reads."""

    if item.get("ip_sections") == "declared":
        ip = spec.get("geophysics", {}).get("ip")
        if ip is None:
            raise ValueError(
                "a footprint takes the declared IP sections, but the specification declares no "
                "geophysics.ip block"
            )
        return dict(item, ip_sections=list(ip["section_models"]))
    if item.get("magnetic_models") == "declared":
        return dict(
            item,
            magnetic_models=[
                model["pattern"] for model in spec["geophysics"]["magnetics"]["models"]
            ],
        )
    return item


def declared_extent(spec: dict[str, Any], *, resolve: Callable[[Any], Path]):
    """The analysis extent a drilling specification's ``grid.extent`` declares, in its ``epsg``.

    A declared block is the union of its footprints (:func:`evidence_extent`), clipped to the
    specification's ``boundary`` unless ``clip_to_boundary`` is false and narrowed by its
    ``window``; a path is a vector file whose features are the extent. Returns the extent, the
    record of each footprint (``None`` for a vector file) and the boundary it was clipped to.
    """

    import geopandas as gpd
    import shapely

    from mining_pipeline.core.spatial.vector_io import read_layer_in

    epsg = int(spec["epsg"])
    declared = spec["grid"]["extent"]
    if not isinstance(declared, dict):
        return read_layer_in(resolve(declared), None, epsg).geometry.union_all(), None, None
    boundary = (
        gpd.read_file(resolve(spec["boundary"])).to_crs(epsg).geometry.union_all()
        if declared.get("clip_to_boundary", True)
        else None
    )
    window = declared.get("window")
    area, records = evidence_extent(
        [declared_footprint(item, spec) for item in declared["footprints"]],
        epsg=epsg,
        resolve=resolve,
        buffer_m=float(declared["buffer_m"]),
        boundary=boundary,
        window=shapely.box(*window["bounds"]) if window else None,
    )
    return area, records, boundary


def grid_box(bounds, cell: float) -> tuple[float, float, float, float]:
    """The box of whole ``cell``-sized columns from the south-west corner of ``bounds`` (west,
    south, east, north) that covers them: the ground a drill calculation's grid spans."""

    import math

    west, south, east, north = (float(value) for value in bounds)
    columns = math.ceil((east - west) / cell)
    rows = math.ceil((north - south) / cell)
    return west, south, west + columns * cell, south + rows * cell
