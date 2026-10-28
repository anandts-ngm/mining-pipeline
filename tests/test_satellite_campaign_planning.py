"""Product requests, per-area availability and portable delivery through the public campaign."""

from __future__ import annotations

import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

from mining_pipeline.core.remote_sensing import processing
from tests.helpers.landsat import _scene
from tests.helpers.rasters import write_raster


def _archived_thermal(root: Path, *, cloudy=False):
    for number in range(10, 15):
        write_raster(
            root / f"AST_05_00408032025022445_SRE_TIR_B{number}.tif",
            np.full((2, 2), 950, dtype="uint16"),
            crs=32649,
            transform=from_origin(600000, 5100000, 90, 90),
        )
    for suffix in ("QA_DataPlane", "QA_DataPlane2"):
        write_raster(
            root / f"AST_05_00408032025022445_SRE_TIR_{suffix}.tif",
            np.full((2, 2), 128 if cloudy and suffix == "QA_DataPlane" else 0, dtype="uint32"),
            crs=32649,
            transform=from_origin(600000, 5100000, 90, 90),
        )
    return {
        "id": root.name,
        "sensor": "ASTER",
        "product": "AST05",
        "version": "004",
        "acquisition_time": "2025-08-03T02:24:45Z",
        "source": str(root),
    }


def test_explicit_downstream_products_are_planned_before_any_source_is_read():
    spec = {
        "scenes": [
            {"id": "date1", "sensor": "ENMAP"},
            {"id": "date2", "sensor": "ENMAP", "products": ["visible_context"]},
        ],
        "mosaics": [
            {
                "id": "season",
                "inputs": [
                    {"scene_id": "date1", "name": "absorption"},
                    {"scene_id": "date2", "name": "absorption"},
                ],
            }
        ],
        "screening": [{"scene_id": "mosaic:season", "product_name": "season"}],
    }
    plan = processing.plan_scenes(spec)
    assert plan[0]["products"] == ["absorption"]
    assert plan[1]["products"] == ["visible_context", "absorption"]
    assert all(scene["product_profile"] == "essentials" for scene in plan)
    assert "products" not in spec["scenes"][0]


def test_detailed_profile_preserves_all_products_when_screening_is_also_requested():
    spec = {
        "profile": "all",
        "scenes": [{"id": "one", "sensor": "EMIT"}],
        "screening": [{"product_name": "EMIT_group_1_band_depth"}],
    }
    assert "products" not in processing.plan_scenes(spec)[0]


@pytest.mark.parametrize("scene_id", [None, "missing"])
def test_multidate_requests_require_an_identifiable_acquisition(scene_id):
    spec = {
        "scenes": [{"id": "first", "sensor": "ENMAP"}, {"id": "second", "sensor": "ENMAP"}],
        "screening": [{"scene_id": scene_id, "product_name": "absorption"}],
    }
    with pytest.raises(ValueError, match="scene"):
        processing.plan_scenes(spec)


def test_cloudy_scene_does_not_hide_valid_scene_or_publish_partial_rasters(tmp_path):
    metadata, _ = _scene(tmp_path)
    cloudy = _archived_thermal(tmp_path / "cloudy", cloudy=True)
    spec = {"scenes": [{"id": "valid", "sensor": "LANDSAT", "metadata": str(metadata)}, cloudy]}
    output = tmp_path / "out"
    result = processing.process(spec, output, base=tmp_path)
    assert result["status"] == "completed"
    rows = {item["id"]: item for item in result["scenes"]}
    assert rows["valid"]["status"] == "completed"
    assert rows["cloudy"]["status"] == "unavailable"
    assert not (output / "cloudy").exists()
    assert not list(output.glob(".cloudy-*"))
    products = processing.load_evidence(output / processing.MANIFEST)
    assert products and {record["scene_id"] for record in products} == {"valid"}
    assert not any(record["name"].startswith("ST_") for record in products)


def test_all_masked_campaign_retains_explicit_gap_with_no_analytical_payload(tmp_path):
    spec = {"scenes": [_archived_thermal(tmp_path / "cloudy", cloudy=True)]}
    output = tmp_path / "out"
    result = processing.process(spec, output, base=tmp_path)
    assert result["status"] == "unavailable"
    assert result["layers"] == 0 and not list(output.rglob("*.tif"))
    assert processing.load_evidence(output / processing.MANIFEST) == ()


def test_metadata_conflicts_are_not_silently_reclassified_as_unavailable(tmp_path):
    scene = _archived_thermal(tmp_path / "bad")
    scene["version"] = "999"
    with pytest.raises(ValueError, match="version|Version"):
        processing.process({"scenes": [scene]}, tmp_path / "out", base=tmp_path)
    assert not (tmp_path / "out" / processing.MANIFEST).exists()


def test_shared_aoi_clips_before_landsat_outputs_and_preserves_source_grid(tmp_path):
    metadata, _ = _scene(tmp_path)
    boundary = tmp_path / "licence.gpkg"
    frame = gpd.GeoDataFrame({"geometry": [box(600000, 5099970, 600030, 5100000)]})
    frame.set_crs(32649, inplace=True)
    frame.to_file(boundary)
    output = tmp_path / "out"
    processing.process(
        {
            "epsg": 32749,
            "boundary": str(boundary),
            "scenes": [{"id": "landsat", "sensor": "LANDSAT", "metadata": str(metadata)}],
        },
        output,
        base=tmp_path,
    )
    red = next(
        item
        for item in processing.load_evidence(output / processing.MANIFEST)
        if item["name"] == "SR_B4"
    )
    with rasterio.open(red["path"]) as dataset:
        assert dataset.shape == (1, 1)
        assert dataset.crs.to_epsg() == 32649
        assert dataset.read(1)[0, 0] == pytest.approx(18639 * 0.0000275 - 0.2)


def test_a_scenes_bounds_restrict_the_campaign_area_for_an_optical_adapter(tmp_path):
    metadata, _ = _scene(tmp_path)
    boundary = tmp_path / "licence.gpkg"
    frame = gpd.GeoDataFrame({"geometry": [box(600000, 5099940, 600060, 5100000)]})
    frame.set_crs(32649, inplace=True)
    frame.to_file(boundary)
    within = {"coordinates": [600000, 5099970, 600030, 5100000], "crs": "EPSG:32649"}
    outside = {"coordinates": [610000, 5090000, 610030, 5090030], "crs": "EPSG:32649"}
    output = tmp_path / "out"
    result = processing.process(
        {
            "boundary": str(boundary),
            "scenes": [
                {"id": "within", "sensor": "LANDSAT", "metadata": str(metadata), "bounds": within},
                {
                    "id": "outside",
                    "sensor": "LANDSAT",
                    "metadata": str(metadata),
                    "bounds": outside,
                },
            ],
        },
        output,
        base=tmp_path,
    )
    rows = {item["id"]: item for item in result["scenes"]}
    assert rows["within"]["status"] == "completed" and rows["outside"]["status"] == "unavailable"
    red = next(
        item
        for item in processing.load_evidence(output / processing.MANIFEST)
        if item["name"] == "SR_B4"
    )
    # The licence covers the scene's four pixels; the bounds keep only the north-west one.
    with rasterio.open(red["path"]) as dataset:
        assert dataset.shape == (1, 1)


def test_coverage_retains_separate_licence_ids(tmp_path):
    metadata, _ = _scene(tmp_path)
    boundary = tmp_path / "licences.gpkg"
    frame = gpd.GeoDataFrame(
        {
            "license": ["clear", "masked"],
            "geometry": [
                box(600000, 5099970, 600030, 5100000),
                box(600030, 5099970, 600060, 5100000),
            ],
        },
    )
    frame.set_crs(32649, inplace=True)
    frame.to_file(boundary)
    output = tmp_path / "out"
    processing.process(
        {
            "boundary": str(boundary),
            "area_id_column": "license",
            "scenes": [{"id": "landsat", "sensor": "LANDSAT", "metadata": str(metadata)}],
        },
        output,
        base=tmp_path,
    )
    manifest = json.loads((output / processing.MANIFEST).read_text())
    rows = {
        item["area_id"]: item for item in manifest["area_coverage"] if item["product"] == "SR_B4"
    }
    assert rows["clear"]["usable_fraction_of_overlap"] == 1.0
    assert rows["masked"]["usable_fraction_of_overlap"] == 0.0


def test_owned_cache_reuse_binds_selection_and_aoi_inputs(tmp_path):
    metadata, _ = _scene(tmp_path)
    spec = {"scenes": [{"id": "L8", "sensor": "LANDSAT", "metadata": str(metadata)}]}
    output = tmp_path / "out"
    processing.process(spec, output, base=tmp_path)
    times = {p: p.stat().st_mtime_ns for p in output.rglob("*") if p.is_file()}
    assert processing.process(spec, output, base=tmp_path)["cache_reused"]
    assert times == {p: p.stat().st_mtime_ns for p in times}
    with pytest.raises(ValueError, match="dependencies changed"):
        processing.process(spec | {"profile": "all"}, output, base=tmp_path)
