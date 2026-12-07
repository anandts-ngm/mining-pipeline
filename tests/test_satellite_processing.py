"""Public multi-sensor processing retains canonical masks and relocatable evidence."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np
import pytest
import rasterio

from mining_pipeline.core.remote_sensing import processing
from mining_pipeline.core.remote_sensing.satellite_common import verify_product
from mining_pipeline.engine.run_context import RunContext
from mining_pipeline.engine.workflows.operations import resolve_operation
from tests.helpers.emit import REFLECTANCE, emit_scene
from tests.helpers.rasters import write_raster
from tests.helpers.sentinel import _safe_zip


def test_public_workflow_publishes_verified_portable_science(tmp_path):
    scene = emit_scene(tmp_path / "emit.nc", flagged=((0, 1),))
    spec = {"profile": "all", "scenes": [{"id": "emit", **scene}]}
    output = tmp_path / "processed"
    result = processing.process(spec, output, base=tmp_path)
    assert result["layers"] == 1
    products = processing.load_evidence(output / processing.MANIFEST)
    reflectance = next(item for item in products if item["name"] == "EMIT_reflectance")
    with rasterio.open(reflectance["path"]) as raster:
        values = raster.read(1, masked=True)
    assert values[0, 0] == pytest.approx(REFLECTANCE)
    assert values.mask[0, 1]
    moved = tmp_path / "portable"
    shutil.move(output, moved)
    assert len(processing.load_evidence(moved / processing.MANIFEST)) == result["layers"]
    bad = moved / "emit" / Path(reflectance["path"]).name
    with bad.open("ab") as stream:
        stream.write(b"changed")
    with pytest.raises(ValueError, match="identity changed"):
        processing.load_evidence(moved / processing.MANIFEST)


def test_satellite_operation_binds_native_assets_and_produces_layers(project):
    cfg, register, _ = project
    folder = cfg.output_root / "satellite-input"
    folder.mkdir(parents=True)
    scene = emit_scene(folder / "emit.nc")
    native = folder / "scene.json"
    native.write_text(json.dumps({"scenes": [{"id": "emit", **scene}]}), encoding="utf8")
    invocation = folder / "operation.json"
    invocation.write_text(json.dumps({"source_spec": str(native)}), encoding="utf8")
    operation = resolve_operation("remote-sensing.process", invocation)
    operation.bind_context(cfg, register)
    assert (folder / "emit.nc").resolve() in operation._native_paths()
    context = RunContext(cfg, register, "satellite-op")
    result = operation.run(context)
    assert operation.qaqc(context).passed
    manifest = next(path for path in result.outputs if path.name == processing.MANIFEST)
    assert processing.load_evidence(manifest)


@pytest.mark.parametrize("ids", [["same", "same"], ["../escape"]])
def test_satellite_scene_names_cannot_collide_or_escape(tmp_path, ids):
    spec = {"scenes": [{"id": value, "sensor": "EMIT"} for value in ids]}
    with pytest.raises(ValueError, match="id"):
        processing.source_paths(spec, base=tmp_path)


def test_unknown_sensor_is_an_explicit_gap_not_a_processed_layer(tmp_path):
    with pytest.raises(ValueError, match="unsupported satellite"):
        processing.process(
            {"scenes": [{"id": "unknown", "sensor": "UNKNOWN"}]}, tmp_path / "out", base=tmp_path
        )


def _boundary(path, geometry, epsg):
    import geopandas as gpd

    frame = gpd.GeoDataFrame({"geometry": [geometry]})
    frame.set_crs(epsg=epsg, inplace=True)
    frame.to_file(path, driver="GPKG")
    return path


def _sentinel_spec(folder):
    from shapely.geometry import box

    folder.mkdir(parents=True, exist_ok=True)
    source = _safe_zip(folder)
    boundary = _boundary(folder / "boundary.gpkg", box(300000, 5099880, 300120, 5100000), 32647)
    return {
        "epsg": 32647,
        "boundary": str(boundary),
        "scenes": [
            {"id": "S2", "sensor": "SENTINEL2", "source": str(source), "resolution_m": 10.0}
        ],
    }


def test_sentinel_safe_public_workflow_keeps_pixel_qa_and_canonical_payloads(tmp_path):
    spec = _sentinel_spec(tmp_path / "source")
    spec["profile"] = "all"
    output = tmp_path / "out"
    result = processing.process(spec, output, base=tmp_path)
    products = {
        record["name"]: record for record in processing.load_evidence(output / processing.MANIFEST)
    }
    assert result["layers"] == 15
    with rasterio.open(products["NDVI"]["path"]) as dataset:
        values = dataset.read(1, masked=True)
        assert values[0, 0] == pytest.approx(0.5)
    with rasterio.open(products["CloudShadowMask"]["path"]) as dataset:
        assert dataset.read(1)[3, 3] == 1
    with rasterio.open(products["UsablePixelMask"]["path"]) as dataset:
        assert dataset.read(1)[3, 3] == 0
    with rasterio.open(products["ClaySWIRIndex_B11B12"]["path"]) as dataset:
        # A 20 m product: its cells over the vegetated upper half (10 m rows 0-5) are masked,
        # and the first bare 20 m row, which covers only bare 10 m cells, is kept, since each
        # 20 m cell takes the mean of its own four cells and nothing bleeds across the edge.
        mask = dataset.read(1, masked=True).mask
        assert dataset.res == (20.0, 20.0)
        assert mask[:3].all() and not mask[3:].any()
    contract = verify_product(products["NDVI"])
    assert contract.quality.decision_qualification == "diagnostic_only"
    assert {Path(spec["boundary"]), Path(spec["scenes"][0]["source"])} <= set(
        processing.source_paths(spec, base=tmp_path)
    )


def test_native_aster_wrapper_resolves_corrected_bands_masks_and_preserves_owned_cache(
    tmp_path, monkeypatch
):
    from rasterio.transform import from_origin

    from tests.helpers.aster import synthetic_scene

    source, geometry = synthetic_scene(tmp_path, monkeypatch)
    boundary = _boundary(tmp_path / "boundary.gpkg", geometry, 32649)
    cube, mask = tmp_path / "emissivity.tif", tmp_path / "valid.tif"
    transform = from_origin(600030, 5100030, 90, 90)
    write_raster(cube, np.full((5, 4, 4), 9000, dtype="uint16"), crs=32649, transform=transform)
    write_raster(mask, np.ones((4, 4), dtype="uint8"), crs=32649, transform=transform)
    corrected = {
        "product": "AST_05",
        "version": "003",
        "acquisition_date": "2003-01-04",
        "valid_mask": mask.name,
        "bands": {
            band: {
                "path": cube.name,
                "index": index,
                "scale": 0.0001,
                "offset": 0,
                "valid_range": [0, 10000],
            }
            for index, band in enumerate(("10", "11", "12", "13", "14"), 1)
        },
    }
    spec = {
        "epsg": 32649,
        "profile": "all",
        "boundary": str(boundary),
        "scenes": [
            {
                "id": "aster",
                "sensor": "ASTER",
                "source": source.name,
                "processing": {"corrected_products": [corrected]},
            }
        ],
    }
    assert {source, boundary, cube, mask} <= set(processing.source_paths(spec, base=tmp_path))
    output = tmp_path / "out"
    first = processing.process(spec, output, base=tmp_path)
    records = processing.load_evidence(output / processing.MANIFEST)
    emissivity = next(item for item in records if item["name"] == "ASTER_B10_Surface_Emissivity")
    with rasterio.open(emissivity["path"]) as dataset:
        assert dataset.read(1)[1, 1] == pytest.approx(0.9)
    native_record = output / "aster" / "native" / "ASTER_Support_Processing.json"
    original = native_record.read_bytes()
    assert processing.process(spec, output, base=tmp_path)["layers"] == first["layers"]
    assert native_record.read_bytes() == original
    moved = tmp_path / "moved"
    shutil.move(output, moved)
    assert len(processing.load_evidence(moved / processing.MANIFEST)) == first["layers"]


@pytest.mark.parametrize(("declared", "applied"), [(None, 0.3), (0.5, 0.5)])
def test_the_vegetation_cut_off_reaches_the_aster_vnir_flag(
    tmp_path, monkeypatch, declared, applied
):
    """One NDVI cut-off, 0.3 unless the specification states another, flags ASTER vegetation
    as it masks Sentinel-2 vegetation (the owner's decision of 11 November 2026)."""

    from tests.helpers.aster import synthetic_scene

    source, geometry = synthetic_scene(tmp_path, monkeypatch)
    spec = {
        "epsg": 32649,
        "boundary": str(_boundary(tmp_path / "boundary.gpkg", geometry, 32649)),
        "scenes": [{"id": "aster", "sensor": "ASTER", "source": source.name}],
    }
    if declared is not None:
        spec["vegetation_ndvi"] = declared
    processing.process(spec, tmp_path / "out", base=tmp_path)
    record = json.loads(
        (tmp_path / "out" / "aster" / "native" / "ASTER_Support_Processing.json").read_text(
            encoding="utf-8"
        )
    )
    assert record["dependencies"]["vegetation_ndvi"] == applied
    assert record["scene"]["qa_bits"]["2"] == f"NDVI > {applied:g}"


def test_mixed_hyperspectral_and_thermal_sources_share_a_portable_inventory(tmp_path):
    from rasterio.transform import from_origin

    spectral = tmp_path / "spectral.nc"
    scene = emit_scene(spectral, origin=(683000, 5454000), shape=(3, 4))
    thermal_folder = tmp_path / "thermal"
    for band in range(10, 15):
        write_raster(
            thermal_folder / f"AST_05_00408032025022445_SRE_TIR_B{band}.tif",
            np.full((3, 4), 950, dtype="uint16"),
            crs=32649,
            transform=from_origin(683000, 5454000, 90, 90),
        )
    for suffix in ("QA_DataPlane", "QA_DataPlane2"):
        write_raster(
            thermal_folder / f"AST_05_00408032025022445_SRE_TIR_{suffix}.tif",
            np.zeros((3, 4), dtype="uint32"),
            crs=32649,
            transform=from_origin(683000, 5454000, 90, 90),
        )
    spec = {
        "profile": "all",
        "scenes": [
            {"id": "emit", **scene},
            {
                "id": "ast05",
                "sensor": "ASTER",
                "product": "AST05",
                "version": "004",
                "acquisition_time": "2025-08-03T02:24:45Z",
                "source": thermal_folder.name,
            },
        ],
    }
    paths = set(processing.source_paths(spec, base=tmp_path))
    assert {spectral, *thermal_folder.glob("*.tif")} == paths
    output = tmp_path / "out"
    result = processing.process(spec, output, base=tmp_path)
    moved = tmp_path / "relocated"
    shutil.move(output, moved)
    products = processing.load_evidence(moved / processing.MANIFEST)
    assert len(products) == result["layers"]
    assert {item["sensor"] for item in products} == {"EMIT", "ASTER"}
    assert {item["quantity"] for item in products} >= {
        "surface_reflectance",
        "surface_emissivity",
        "quality_flags",
    }
    emissivity = next(item for item in products if item["name"] == "emissivity_10")
    with rasterio.open(emissivity["path"]) as dataset:
        assert dataset.read(1)[0, 0] == pytest.approx(0.95)


def test_registered_satellite_run_seals_relocatable_evidence(project):
    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.engine.storage.run_manifest import load_run_manifest
    from mining_pipeline.engine.storage.run_storage import RunLayout
    from mining_pipeline.pipeline import run_pipeline

    config, register, work = project
    spec = _sentinel_spec(work / "satellite_sources")
    native, invocation = work / "satellite-native.json", work / "satellite-operation.json"
    native.write_text(json.dumps(spec), encoding="utf8")
    invocation.write_text(json.dumps({"source_spec": str(native)}), encoding="utf8")
    result = run_pipeline(config, register, workflow="remote-sensing.process", spec=invocation)
    assert not result.error
    layout = RunLayout(config.runs_root, result.run_id)
    sealed = {path: sha256_file(path) for path in layout.run_dir.rglob("*") if path.is_file()}
    relocated = work / "relocated_evidence"
    shutil.copytree(layout.sealed_phase("02"), relocated)
    evidence = next(relocated.rglob(processing.MANIFEST))
    assert {item["name"] for item in processing.load_evidence(evidence)} == {
        "NaturalRGB",
        "IronOxideIndex_B04B02",
        "ClaySWIRIndex_B11B12",
        "UsablePixelMask",
    }
    assert sealed == {path: sha256_file(path) for path in sealed}
    assert load_run_manifest(layout).run_id == result.run_id


@pytest.mark.parametrize("extends_outside", [False, True])
def test_area_coverage_keeps_local_clear_pixels_and_uses_only_actual_overlap(
    tmp_path, extends_outside
):
    from shapely.geometry import box

    scene = emit_scene(tmp_path / "emit.nc")
    boundary = _boundary(
        tmp_path / "local_area.gpkg",
        box(
            599970 if extends_outside else 600000,
            5099970,
            600030,
            5100030 if extends_outside else 5100000,
        ),
        32649,
    )
    spec = {
        "boundary": str(boundary),
        "scenes": [{"id": "emit", **scene, "products": ["EMIT_reflectance"]}],
    }
    output = tmp_path / "out"
    processing.process(spec, output, base=tmp_path)
    manifest = json.loads((output / processing.MANIFEST).read_text(encoding="utf8"))
    reflectance = next(
        row for row in manifest["area_coverage"] if row["product"] == "EMIT_reflectance"
    )
    assert reflectance["area_pixels_in_raster_extent"] == 1
    assert reflectance["usable_all_declared_good_bands"] == 1
    assert reflectance["usable_fraction_of_overlap"] == 1.0
