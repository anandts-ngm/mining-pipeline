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
from mining_pipeline.engine.workflows.operations import resolve_operation
from mining_pipeline.phases.base import RunContext
from tests.helpers.landsat import _scene
from tests.helpers.rasters import write_raster
from tests.helpers.sentinel import _safe_zip


def test_landsat_public_workflow_publishes_verified_portable_science(tmp_path):
    metadata, _ = _scene(tmp_path)
    spec = {"scenes": [{"id": "landsat", "sensor": "LANDSAT", "metadata": str(metadata)}]}
    output = tmp_path / "processed"
    result = processing.process(spec, output, base=tmp_path)
    assert result["layers"] > 4
    products = processing.load_evidence(output / processing.MANIFEST)
    red = next(item for item in products if item["name"] == "SR_B4")
    with rasterio.open(red["path"]) as raster:
        values = raster.read(1)
    assert values[0, 0] == pytest.approx(18639 * 0.0000275 - 0.2)
    assert np.isnan(values[0, 1])
    moved = tmp_path / "portable"
    shutil.move(output, moved)
    assert len(processing.load_evidence(moved / processing.MANIFEST)) == result["layers"]
    bad = moved / "landsat" / Path(red["path"]).name
    with bad.open("ab") as stream:
        stream.write(b"changed")
    with pytest.raises(ValueError, match="identity changed"):
        processing.load_evidence(moved / processing.MANIFEST)


def test_satellite_operation_binds_native_assets_and_produces_layers(project):
    cfg, register, _ = project
    folder = cfg.output_root / "satellite-input"
    folder.mkdir(parents=True)
    metadata, _ = _scene(folder)
    native = folder / "scene.json"
    native.write_text(
        json.dumps({"scenes": [{"id": "L8", "sensor": "LANDSAT", "metadata": str(metadata)}]}),
        encoding="utf8",
    )
    invocation = folder / "operation.json"
    invocation.write_text(json.dumps({"source_spec": str(native)}), encoding="utf8")
    operation = resolve_operation("remote-sensing.process", invocation)
    operation.bind_context(cfg, register)
    assert metadata.resolve() in operation._native_paths()
    context = RunContext(cfg, register, "satellite-op", run_isolated=True, active_phase_id="02")
    result = operation.run(context)
    assert operation.qaqc(context).passed
    manifest = next(path for path in result.outputs if path.name == processing.MANIFEST)
    assert processing.load_evidence(manifest)


@pytest.mark.parametrize("ids", [["same", "same"], ["../escape"]])
def test_satellite_scene_names_cannot_collide_or_escape(tmp_path, ids):
    spec = {"scenes": [{"id": value, "sensor": "LANDSAT"} for value in ids]}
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
        assert dataset.read(1, masked=True).mask[3, 3]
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


def test_mixed_hyperspectral_and_thermal_sources_share_a_portable_inventory(tmp_path):
    from rasterio.transform import from_origin

    transform = from_origin(683000, 5454000, 30, 30)
    spectral = tmp_path / "spectral.tif"
    write_raster(spectral, np.full((2, 3, 4), 100, dtype="int16"), crs=32649, transform=transform)
    metadata = tmp_path / "metadata.xml"
    metadata.write_text(
        "<root><bandCharacterisation>"
        + "".join(
            f"<bandID><wavelengthCenterOfBand>{centre}</wavelengthCenterOfBand><FWHMOfBand>10</FWHMOfBand><GainOfBand>0.001</GainOfBand><OffsetOfBand>0</OffsetOfBand></bandID>"
            for centre in (650, 2200)
        )
        + "</bandCharacterisation></root>",
        encoding="utf8",
    )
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
            {
                "id": "enmap",
                "sensor": "ENMAP",
                "product": "L2A",
                "source": spectral.name,
                "metadata": metadata.name,
            },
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
    assert {spectral, metadata, *thermal_folder.glob("*.tif")} == paths
    output = tmp_path / "out"
    result = processing.process(spec, output, base=tmp_path)
    moved = tmp_path / "relocated"
    shutil.move(output, moved)
    products = processing.load_evidence(moved / processing.MANIFEST)
    assert len(products) == result["layers"]
    assert {item["sensor"] for item in products} == {"ENMAP", "ASTER"}
    assert {item["quantity"] for item in products} >= {
        "surface_reflectance",
        "surface_emissivity",
        "quality_flags",
    }
    emissivity = next(item for item in products if item["name"] == "emissivity_10")
    with rasterio.open(emissivity["path"]) as dataset:
        assert dataset.read(1)[0, 0] == pytest.approx(0.95)


def test_registered_satellite_run_exports_and_relocates_verified_evidence(project):
    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.engine.publication import deliverables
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
    destination = deliverables.export_run(config, result.run_id, work / "delivery")
    relocated = work / "relocated_delivery"
    shutil.move(destination, relocated)
    deliverables.verify_delivery(relocated)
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

    metadata, _ = _scene(tmp_path)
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
        "scenes": [{"id": "L8", "sensor": "LANDSAT", "metadata": str(metadata)}],
    }
    output = tmp_path / "out"
    processing.process(spec, output, base=tmp_path)
    manifest = json.loads((output / processing.MANIFEST).read_text(encoding="utf8"))
    red = next(row for row in manifest["area_coverage"] if row["product"] == "SR_B4")
    assert red["area_pixels_in_raster_extent"] == 1
    assert red["usable_all_declared_good_bands"] == 1
    assert red["usable_fraction_of_overlap"] == 1.0
