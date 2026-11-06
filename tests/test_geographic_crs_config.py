"""Coordinate meaning is preserved across geographic tables and projected boundaries."""

from __future__ import annotations

import json
from pathlib import Path

import geopandas as gpd
import pytest
from pydantic import ValidationError
from shapely.geometry import box

from mining_pipeline.config import CRSConfig, load_config
from mining_pipeline.core.spatial import vector_io


@pytest.mark.parametrize("epsg", [32649, 4978, 5773, 999999])
def test_geographic_source_rejects_non_geographic_or_unknown_crs(epsg: int) -> None:
    with pytest.raises(ValidationError, match="geographic CRS"):
        CRSConfig(target_epsg=32649, target_name="UTM 49N", source_geographic_epsg=epsg)


@pytest.mark.parametrize("epsg", [4326, 4269, 4979])
def test_geographic_source_accepts_declared_geographic_crs(epsg: int) -> None:
    config = CRSConfig(target_epsg=32649, target_name="UTM 49N", source_geographic_epsg=epsg)
    assert config.source_geographic_epsg == epsg


@pytest.mark.licence_config
def test_public_config_load_rejects_projected_geographic_source(tmp_path: Path) -> None:
    document = json.loads(Path("config/areas/nergui_undur.json").read_text("utf-8"))
    document["crs"]["source_geographic_epsg"] = 32649
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(ValidationError, match="geographic CRS"):
        load_config(path)


@pytest.mark.licence_config
@pytest.mark.parametrize("area", ["nergui_undur", "nergui_undur-kheseg_uul"])
def test_nergui_declares_separate_geographic_and_boundary_sources(area: str) -> None:
    config = load_config(Path(f"config/areas/{area}.json"))
    assert config.crs.source_geographic_epsg == 4326
    assert config.boundary.source_epsg == 32649


@pytest.mark.licence_config
def test_nergui_declared_boundary_crs_is_preserved(tmp_path: Path) -> None:
    config = load_config(Path("config/areas/nergui_undur.json"))
    boundary = box(670245.5, 5441310.1, 688604.8, 5459139.5)
    path = tmp_path / "boundary.shp"
    frame = gpd.GeoDataFrame(geometry=[boundary], crs="EPSG:32649")  # ty: ignore[no-matching-overload]
    frame.to_file(path)

    result = vector_io.read_boundary_with_provenance(
        path,
        assume_epsg=config.boundary.source_epsg or config.crs.source_geographic_epsg,
    )
    geographic_fallback = vector_io.read_boundary_with_provenance(
        path, assume_epsg=config.crs.source_geographic_epsg
    )
    assert result.source_epsg == 32649
    assert result.crs_evidence == "reader-reported"
    assert result.gdf.geometry.iloc[0].equals(boundary)
    assert geographic_fallback.gdf.crs == result.gdf.crs
    assert geographic_fallback.gdf.geometry.iloc[0].equals(boundary)
