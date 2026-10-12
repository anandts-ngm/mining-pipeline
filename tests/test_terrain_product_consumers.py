"""Shared terrain identities select renderers and slope support without filename authority."""

from types import SimpleNamespace
from typing import cast

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

from mining_pipeline.phases.base import PhaseResult, RunContext
from mining_pipeline.phases.phase03_geology_synthesis import Phase03GeologySynthesis
from mining_pipeline.phases.phase04_prospect_ranking import Phase04ProspectRanking
from mining_pipeline.products.geology_synthesis import phase02_raster_support
from mining_pipeline.products.remote_sensing_project import write_geology_project
from tests.helpers.rasters import write_raster
from tests.helpers.terrain import terrain_products


def _retired(directory):
    path = directory / "ALOS-PALSAR_DEM_12p5m_SlopeDeg.tif"
    write_raster(
        path,
        np.full((4, 4), 80, dtype="float32"),
        crs=32647,
        transform=from_origin(300000, 5100000, 30, 30),
        units="degree",
    )
    return path


def test_shared_support_selects_current_family_and_preserves_original_archives(tmp_path):
    current = terrain_products(tmp_path)
    alternative = terrain_products(tmp_path, product_id="ALOS_AW3D30", prefix="alternative")
    retired = _retired(tmp_path)
    support = phase02_raster_support([retired, *alternative, *current])
    assert {item[0] for item in support} == set(current)
    assert {item[3] for item in support} == {"elevation", "slope_angle", "hillshade_intensity"}
    assert all("COPERNICUS_GLO30" in item[1] for item in support)
    assert retired.is_file()
    with rasterio.open(current[1], "r+") as dataset:
        dataset.write(np.full((4, 4), 80, dtype="float32"), 1)
    with pytest.raises(ValueError, match="payload"):
        phase02_raster_support(current)


def test_renderers_take_declared_terrain_and_retire_palsar_context(tmp_path, monkeypatch):
    current = terrain_products(tmp_path)
    retired = _retired(tmp_path)
    captured = []
    monkeypatch.setattr(
        "mining_pipeline.products.qgis_project.write_layered_qgz",
        lambda path, **kwargs: captured.append(kwargs),
    )
    count = write_geology_project(
        tmp_path / "view.qgz",
        raster_paths=[retired, *current],
        vector_paths=[],
        boundary=None,
        terrain_path=retired,
        epsg=32647,
        data_prefix="test",
        project_name="test",
    )
    assert count == 3
    assert captured[0]["terrain_layer_name"] == current[0].stem
    assert {layer.group for layer in captured[0]["layers"]} == {"05_TERRAIN"}
    assert all("PALSAR" not in layer.source for layer in captured[0]["layers"])
    context = cast(
        RunContext,
        SimpleNamespace(
            optional_phase_dir=lambda _: tmp_path, config=SimpleNamespace(target_epsg=32647)
        ),
    )
    layers = []
    terrain_name = Phase03GeologySynthesis()._append_phase02_support(
        context, layers, lambda path: path.name
    )
    assert terrain_name == "Terrain (COPERNICUS_GLO30)"
    assert len(layers) == 3
    phase = Phase04ProspectRanking()
    phase._boundary_geometries = (box(300000, 5099880, 300120, 5100000),)
    layers = []
    assert (
        phase._append_rs_support(
            context, tmp_path / "phase04", PhaseResult("04"), layers, lambda path: path.name
        )
        == terrain_name
    )
    assert len(layers) == 3
    assert [layer.name for layer in layers if layer.visible] == ["Hillshade (COPERNICUS_GLO30)"]
    assert phase._slope_statistics(
        context, [{"candidate_id": "T1", "_geometry": box(300000, 5099880, 300120, 5100000)}]
    ) == {"T1": (12.0, 12.0)}
