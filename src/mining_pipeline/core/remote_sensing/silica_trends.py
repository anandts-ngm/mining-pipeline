"""The elongate silica trends of the mineral-system mapping (``mineral_systems``): connected
silica anomalies long and narrow enough to be a silicified structure or a vein swarm, their count
against surrogate silica maps without a preferred direction (``mineral_systems_null.trend_null``)
and how much of each mapped structure layer lies on a silica anomaly. A single narrow vein is
below the thermal pixel; a trend is a shape of the anomaly, not a mapped structure."""

from __future__ import annotations

import math
from typing import Any, Literal

import numpy as np
from pydantic import Field

from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import Contract
from mining_pipeline.core.remote_sensing.mineral_features import (
    GroupMap,
    Limits,
    elongate_parts,
    pixel_weights,
)
from mining_pipeline.core.remote_sensing.mineral_inputs import Grid, cells_outline

__all__ = [
    "SilicaTrend",
    "Structure",
    "silica_trend_chance",
    "silica_trends",
    "structure_attribution",
    "trend_limits",
]


class Structure(Contract):
    path: str
    layer: str | None = None
    description: str = Field(min_length=1)


class SilicaTrend(Contract):
    minimum_length_m: float = Field(default=300.0, gt=0)
    minimum_elongation: float = Field(default=3.0, gt=1)
    #: How a part's length and width are measured (:func:`mineral_features.elongate_parts`):
    #: ``cell_areas``, which gives a filled rectangle its own length at any grid spacing (on
    #: since the owner's decision of 15 December 2026, audit SAT-04), or ``cell_centres``, the
    #: method before.
    moments: Literal["cell_centres", "cell_areas"] = "cell_areas"


def trend_limits(grid: Grid, trend: SilicaTrend, limits: Limits) -> tuple[Limits, float, float]:
    """The limits of an elongate silica trend as :func:`mineral_features.elongate_parts` takes
    them: the area's ``limits`` (at least two cells), its least length in grid cells and its
    least elongation."""

    return (
        Limits(max(2, limits.cells), limits.pixels),
        trend.minimum_length_m / abs(grid.transform.a),
        trend.minimum_elongation,
    )


def silica_trends(silica: GroupMap, grid: Grid, trend: SilicaTrend, limits: Limits):
    """Elongate silica anomalies: connected anomalous cells that reach ``limits`` in cells and
    in the silica indicators' own pixels, whose principal-axis length reaches
    ``minimum_length_m`` and is at least ``minimum_elongation`` times their width. Such a body
    may be a silicified structure or a vein swarm; a single narrow vein is below the thermal
    pixel."""

    import geopandas as gpd
    from shapely.geometry import LineString

    components, parts = elongate_parts(
        silica.anomalous,
        *trend_limits(grid, trend, limits),
        pixel_weights(silica.pixel, grid.cell_area, silica.observed.shape),
        moments=trend.moments,
    )
    size = abs(grid.transform.a)
    records: list[dict[str, Any]] = []
    for part in parts:
        cells = components == part.label
        centre = np.array(grid.transform * (part.centre[0] + 0.5, part.centre[1] + 0.5))
        # Rows run south on the north-up grid, so the long axis turns over into map coordinates.
        major = np.array([part.axis[0], -part.axis[1]])
        length, width = part.length * size, part.width * size
        half = major * length / 2.0
        records.append(
            {
                "length_m": round(length, 1),
                "width_m": round(width, 1),
                "elongation": round(length / width, 2),
                "grid_azimuth_deg": round(
                    float(math.degrees(math.atan2(major[0], major[1])) % 180.0), 1
                ),
                "area_ha": float(part.cells * grid.cell_area / 10000.0),
                "axis": LineString([tuple(centre - half), tuple(centre + half)]),
                "geometry": cells_outline(cells, grid),
            }
        )
    records.sort(key=lambda r: -float(r["length_m"]))
    for i, record in enumerate(records, 1):
        record["trend_id"] = f"SIL-{i:03d}"
    polygons = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [{k: v for k, v in r.items() if k != "axis"} for r in records],
        columns=[
            "trend_id",
            "length_m",
            "width_m",
            "elongation",
            "grid_azimuth_deg",
            "area_ha",
            "geometry",
        ],
        geometry="geometry",
        crs=grid.crs,
    )
    axes = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [
            {
                "trend_id": r["trend_id"],
                "length_m": r["length_m"],
                "grid_azimuth_deg": r["grid_azimuth_deg"],
                "geometry": r["axis"],
            }
            for r in records
        ],
        columns=["trend_id", "length_m", "grid_azimuth_deg", "geometry"],
        geometry="geometry",
        crs=grid.crs,
    )
    return polygons, axes


def structure_attribution(structures, silica: GroupMap, grid: Grid, read_vector) -> list[dict]:
    """For each mapped structure layer, the share of its length within one cell of a silica
    anomaly; a mapped quartz vein that thermal silica does not reach is not contradicted, it is
    below the pixel or not silicified at surface."""

    from rasterio.features import shapes
    from shapely.geometry import shape
    from shapely.ops import unary_union

    parts = [
        shape(geometry)
        for geometry, _ in shapes(
            silica.anomalous.astype("uint8"), mask=silica.anomalous, transform=grid.transform
        )
    ]
    near = unary_union(parts).buffer(abs(grid.transform.a)) if parts else None
    out = []
    for item in structures:
        frame = read_vector(item.path, item.layer)
        lines = [g for g in frame.geometry if g is not None and not g.is_empty]
        total = float(sum(g.length for g in lines))
        within = float(sum(g.intersection(near).length for g in lines)) if near is not None else 0.0
        out.append(
            {
                "description": item.description,
                "path": item.path,
                "layer": item.layer,
                "features": len(lines),
                "length_m": round(total, 1),
                "length_within_silica_m": round(within, 1),
                "share_within_silica": round(within / total, 3) if total > 0 else None,
            }
        )
    return out


def silica_trend_chance(
    silica: GroupMap, grid: Grid, trend: SilicaTrend, limits: Limits, null
) -> dict[str, Any]:
    """The count of elongate silica trends against surrogate silica maps that keep how its
    anomalies cluster and lose their direction (``mineral_systems_null.trend_null``), with its
    reading in words."""

    from mining_pipeline.core.remote_sensing.mineral_systems_null import trend_null

    record = trend_null(
        silica,
        *trend_limits(grid, trend, limits),
        grid.cell_area,
        null.draws,
        null.seed,
        moments=trend.moments,
    )
    if record["p_value"] is None:
        return record | {"reading": "No silica anomaly, so no elongate silica trend to test."}
    return record | {
        "reading": (
            f"{record['trends']} elongate silica trends, where {record['draws']} surrogate "
            "silica maps, which keep how the anomalies cluster and lose any preferred "
            f"direction, draw a median of {record['null_median']:g} and a 95th percentile of "
            f"{record['null_p95']:g} (p {record['p_value']:g}). A count within the surrogates' "
            "range is not evidence of structure; a count above it says only that the anomalies "
            "are more elongate than clusters of their size without a direction."
        )
    }
