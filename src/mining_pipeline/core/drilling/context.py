"""Attribute mapped surface context to drill aims without extrapolating across data gaps."""

from __future__ import annotations

import json

import geopandas as gpd
import numpy as np
import pandas as pd
from shapely.geometry import Point

from mining_pipeline.core.spatial.vector_io import to_target_crs


def summarize(holes, sources, *, resolve, epsg):
    records = []
    for item in sources:
        frame = to_target_crs(gpd.read_file(resolve(item["path"]), layer=item["layer"]), epsg)
        if frame.empty:
            raise ValueError(f"configured surface context is empty: {item['name']}")
        distance_limit = float(item.get("maximum_distance_m", 0))
        if not np.isfinite(distance_limit) or distance_limit < 0:
            raise ValueError("surface context distance must be finite and nonnegative")
        fields = item.get("attributes", [])
        missing = set(fields) - set(frame.columns)
        if missing:
            raise ValueError(f"surface context attributes are missing: {sorted(missing)}")
        for hole in holes.itertuples():
            distance = frame.distance(Point(hole.aim_easting, hole.aim_northing))
            selected = frame.loc[distance <= distance_limit + 1e-7, fields]
            records.append(
                {
                    "drill_hole_id": hole.drill_hole_id,
                    "source": item["name"],
                    "layer": item["layer"],
                    "relation": "mapped context near aim"
                    if len(selected)
                    else "no mapped support near aim",
                    "nearest_distance_m": float(distance.min()),
                    "maximum_distance_m": distance_limit,
                    "matched_features": len(selected),
                    "attributes": selected.drop_duplicates().to_json(
                        orient="records", force_ascii=False
                    ),
                    "role": "Surface context only; not a subsurface measurement or additional independent score",
                }
            )
    return pd.DataFrame(records)


def descriptions(context, hole_id):
    result = []
    for row in context[context.drill_hole_id == hole_id].itertuples():
        values = json.loads(row.attributes)
        details = "; ".join(
            ", ".join(f"{key}: {value}" for key, value in record.items() if value is not None)
            for record in values
        )
        result.append(
            f"{row.source}: {details}"
            if values
            else f"{row.source}: no mapped support at the aim within {row.maximum_distance_m:g} m "
            f"(nearest mapped feature {row.nearest_distance_m:.0f} m)."
        )
    return result
