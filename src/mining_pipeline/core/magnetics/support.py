"""Reuse a completed campaign in integrated interpretation without reprocessing flights."""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from mining_pipeline.core.magnetics.contracts import MagneticCampaignError

if TYPE_CHECKING:
    import geopandas as gpd


@dataclass(frozen=True)
class CampaignSupport:
    source_files: tuple[Path, ...]
    outputs: tuple[Path, ...]
    display_points: gpd.GeoDataFrame
    observation_count: int
    production_line_count: int
    stage: str
    status: str
    data_gaps: tuple[str, ...]


def load_campaign_support(
    source: Path, output: Path, *, target_epsg: int, boundary
) -> CampaignSupport:
    import geopandas as gpd
    import numpy as np

    def unique(pattern: str) -> Path:
        matches = list(source.glob(pattern))
        if len(matches) != 1:
            raise MagneticCampaignError(f"expected one {pattern} in {source}, found {len(matches)}")
        return matches[0]

    manifest = unique("*Campaign_Manifest*.json")
    package = unique("*Campaign_Data*.gpkg")
    raster = unique("*Merged_residual_tmi*.tif")
    document = json.loads(manifest.read_text(encoding="utf-8"))
    metrics = document["metrics"]
    points = gpd.read_file(package, layer="magnetic_observations_10hz")
    if points.empty or points.crs is None or len(points) != metrics["observations_10hz"]:
        raise MagneticCampaignError("campaign observations disagree with the completed manifest")
    if not np.isfinite(points[["levelled_nt"]].to_numpy(dtype=float)).all():
        raise MagneticCampaignError("campaign residual observations contain non-finite values")
    points = points.to_crs(epsg=target_epsg)
    inside = boundary.to_crs(epsg=target_epsg).geometry.union_all().covers(points.geometry)
    points = points.loc[inside].copy()
    if points.empty:
        raise MagneticCampaignError("campaign has no observations inside the project boundary")
    output.mkdir(parents=True, exist_ok=True)
    copied = []
    for path in (manifest, package, raster):
        destination = output / path.name
        shutil.copy2(path, destination)
        copied.append(destination)
    return CampaignSupport(
        source_files=(manifest, package, raster),
        outputs=tuple(copied),
        display_points=points,
        observation_count=len(points),
        production_line_count=int(metrics["production_lines"]),
        stage=str(document["stage"]),
        status=str(document["status"]),
        data_gaps=tuple(document.get("data_gaps", ())),
    )
