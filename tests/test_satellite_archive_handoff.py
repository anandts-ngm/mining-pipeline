"""Metadata-declared satellite assets survive the actual archive/processing boundary."""

from __future__ import annotations

import hashlib
import json

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.config import InputRecord
from mining_pipeline.core.remote_sensing import landsat
from mining_pipeline.phases.base import RunContext
from mining_pipeline.phases.phase00_archive import Phase00Archive
from mining_pipeline.phases.phase02_remote_sensing import Phase02RemoteSensing


def _local_scene(project):
    config, _, _ = project
    config.input_register = config.input_register.model_copy(
        update={"phase_binding": "primary_phase"}
    )
    source = config.raw_root / "received" / "landsat"
    source.mkdir(parents=True)
    product = "LC08_L2SP_131027_20260101_20260105_02_T1"
    contents = {
        "LANDSAT_PRODUCT_ID": product,
        "PROCESSING_LEVEL": "L2SP",
        "COLLECTION_NUMBER": "02",
    }
    assets = {
        "SR_B4": ("FILE_NAME_BAND_4", [[18639, 18639], [18639, 18639]], "uint16", 0),
        "SR_B5": ("FILE_NAME_BAND_5", [[20000, 20000], [20000, 20000]], "uint16", 0),
        "QA_PIXEL": (
            "FILE_NAME_QUALITY_L1_PIXEL",
            [[21824, 8], [21824, 21824]],
            "uint16",
            None,
        ),
        "QA_RADSAT": (
            "FILE_NAME_QUALITY_L1_RADIOMETRIC_SATURATION",
            [[0, 0], [0, 0]],
            "uint16",
            None,
        ),
        "ST_B10": (
            "FILE_NAME_BAND_ST_B10",
            [[44947, 44947], [44947, 44947]],
            "uint16",
            0,
        ),
        "ST_QA": (
            "FILE_NAME_QUALITY_L2_SURFACE_TEMPERATURE",
            [[220, 220], [220, 220]],
            "int16",
            -9999,
        ),
    }
    for band, (key, values, dtype, nodata) in assets.items():
        filename = f"{product}_{band}.TIF"
        contents[key] = filename
        with rasterio.open(
            source / filename,
            "w",
            driver="GTiff",
            width=2,
            height=2,
            count=1,
            dtype=dtype,
            crs=32649,
            transform=from_origin(600000, 5100000, 30, 30),
            nodata=nodata,
        ) as output:
            output.write(np.asarray(values, dtype=dtype), 1)
    browse = f"{product}_thumb.jpg"
    contents["FILE_NAME_BROWSE"] = browse
    (source / browse).write_bytes(b"provider browse transport asset; not a science band")
    metadata = {
        "LANDSAT_METADATA_FILE": {
            "PRODUCT_CONTENTS": contents,
            "IMAGE_ATTRIBUTES": {
                "SPACECRAFT_ID": "LANDSAT_8",
                "SENSOR_ID": "OLI_TIRS",
                "DATE_ACQUIRED": "2026-01-01",
                "SCENE_CENTER_TIME": "03:10:00.0000000Z",
            },
            "LEVEL2_SURFACE_REFLECTANCE_PARAMETERS": {
                "REFLECTANCE_MULT_BAND_4": 0.0000275,
                "REFLECTANCE_ADD_BAND_4": -0.2,
                "REFLECTANCE_MULT_BAND_5": 0.0000275,
                "REFLECTANCE_ADD_BAND_5": -0.2,
            },
            "LEVEL2_SURFACE_TEMPERATURE_PARAMETERS": {
                "TEMPERATURE_MULT_BAND_ST_B10": 0.00341802,
                "TEMPERATURE_ADD_BAND_ST_B10": 149,
            },
        }
    }
    path = source / f"{product}_MTL.json"
    path.write_text(json.dumps(metadata), encoding="utf-8")
    record = InputRecord(
        no=91,
        evidence_group="Landsat",
        filename=path.name,
        relative_path=path.relative_to(config.raw_root).as_posix(),
        file_type="metadata",
        primary_phase="02",
        processing_role="landsat-scene",
    )
    return RunContext(config=config, register=[record], run_id="satellite-handoff"), path, metadata


def _hashes(directory):
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in directory.iterdir()
        if path.is_file()
    }


def _run_phase02(ctx, monkeypatch):
    phase = Phase02RemoteSensing()
    monkeypatch.setattr(phase, "_load_buffer_aoi", lambda *a: None)
    for name in (
        "_do_kompsat_inventory",
        "_do_kompsat_processing",
        "_do_hydrology",
        "_do_lineaments",
        "_do_anomaly_stack",
        "_write_handover",
    ):
        monkeypatch.setattr(phase, name, lambda *a: None)
    monkeypatch.setattr(phase, "_write_method_notes", lambda *a: ())
    monkeypatch.setattr(phase, "_write_geology_project", lambda *a: 0)
    result = phase.run(ctx)
    return phase, result


def test_registered_metadata_materializes_its_declared_scene_before_phase02(project, monkeypatch):
    ctx, metadata_path, _ = _local_scene(project)
    before = _hashes(metadata_path.parent)
    archive = Phase00Archive()
    archive.run(ctx)

    working = ctx.phase00_input_path(ctx.register[0])
    assert _hashes(working.parent) == before
    assert _hashes(metadata_path.parent) == before
    supplementary = ctx.phase_dir("00") / archive.SUPPLEMENTARY_DIR
    assert not list(supplementary.rglob("*.TIF"))
    phase, result = _run_phase02(ctx, monkeypatch)
    assert phase._rows[0]["decision"] == "Pass", phase._rows[0]["note"]
    assert phase._failed == 0
    scene_path = next(path for path in result.outputs if path.name == "Landsat_Scene.json")
    scene = json.loads(scene_path.read_text(encoding="utf-8"))
    with rasterio.open(scene_path.parent / scene["products"]["SR_B4"]["file"]) as reflectance:
        assert reflectance.crs.to_epsg() == 32649
        assert reflectance.res == (30, 30)
        assert reflectance.units == ("1",)
        assert reflectance.read(1)[0, 0] == pytest.approx(0.3125725)
        assert reflectance.read_masks(1)[0, 1] == 0
    with rasterio.open(scene_path.parent / scene["products"]["ST_B10"]["file"]) as temperature:
        assert temperature.units == ("K",)
        assert temperature.read(1)[0, 0] == pytest.approx(302.62974494)
    with rasterio.open(scene_path.parent / scene["products"]["ST_QA"]["file"]) as uncertainty:
        assert uncertainty.units == ("K",)
        assert uncertainty.read(1)[0, 0] == pytest.approx(2.2)
    assert "thumb" not in scene["products"]


def test_rearchiving_changed_scene_band_invalidates_normalization_cache(project, monkeypatch):
    ctx, metadata_path, metadata = _local_scene(project)
    Phase00Archive().run(ctx)
    first, result = _run_phase02(ctx, monkeypatch)
    assert first._rows[0]["decision"] == "Pass", first._rows[0]["note"]
    manifest_path = next(path for path in result.outputs if path.name == "Landsat_Scene.json")
    original_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    contents = metadata["LANDSAT_METADATA_FILE"]["PRODUCT_CONTENTS"]
    band_path = metadata_path.parent / contents["FILE_NAME_BAND_4"]
    with rasterio.open(band_path, "r+") as band:
        values = band.read(1)
        values[0, 0] = 20000
        band.write(values, 1)
    Phase00Archive().run(ctx)
    changed, _ = _run_phase02(ctx, monkeypatch)
    assert changed._rows[0]["decision"] == "Pass", changed._rows[0]["note"]
    assert "cache_reused=False" in changed._rows[0]["note"]
    updated_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert original_manifest["fingerprint"] != updated_manifest["fingerprint"]
    with rasterio.open(
        manifest_path.parent / updated_manifest["products"]["SR_B4"]["file"]
    ) as band:
        assert band.read(1)[0, 0] == pytest.approx(0.35)


def _external_mask(path, values):
    with rasterio.Env(GDAL_TIFF_INTERNAL_MASK=False), rasterio.open(path, "r+") as image:
        image.write_mask(np.asarray(values, dtype="uint8"))
    assert path.with_suffix(path.suffix + ".msk").is_file()


def test_scene_external_source_mask_survives_archive_before_processing(project, monkeypatch):
    ctx, metadata_path, metadata = _local_scene(project)
    contents = metadata["LANDSAT_METADATA_FILE"]["PRODUCT_CONTENTS"]
    source_band = metadata_path.parent / contents["FILE_NAME_BAND_4"]
    _external_mask(source_band, [[255, 255], [255, 0]])
    before = _hashes(metadata_path.parent)
    Phase00Archive().run(ctx)
    working = ctx.phase00_input_path(ctx.register[0])
    assert _hashes(working.parent) == before
    phase, result = _run_phase02(ctx, monkeypatch)
    assert phase._rows[0]["decision"] == "Pass", phase._rows[0]["note"]
    manifest_path = next(path for path in result.outputs if path.name == "Landsat_Scene.json")
    scene = json.loads(manifest_path.read_text(encoding="utf-8"))
    with rasterio.open(manifest_path.parent / scene["products"]["SR_B4"]["file"]) as product:
        assert product.read_masks(1)[1, 1] == 0
        assert product.read_masks(1)[0, 0] != 0


def test_mask_only_source_change_invalidates_scene_cache(project):
    ctx, metadata_path, metadata = _local_scene(project)
    contents = metadata["LANDSAT_METADATA_FILE"]["PRODUCT_CONTENTS"]
    source_band = metadata_path.parent / contents["FILE_NAME_BAND_4"]
    _external_mask(source_band, [[255, 255], [255, 255]])
    original_tif_hash = hashlib.sha256(source_band.read_bytes()).hexdigest()
    output = ctx.phase_dir("02") / "isolated-mask-check"
    initial = landsat.normalize_scene(metadata_path, output)
    _external_mask(source_band, [[255, 255], [255, 0]])
    assert hashlib.sha256(source_band.read_bytes()).hexdigest() == original_tif_hash
    changed = landsat.normalize_scene(metadata_path, output)
    assert not changed.cache_reused
    assert initial.manifest["fingerprint"] != changed.manifest["fingerprint"]
    with rasterio.open(
        changed.directory / changed.manifest["products"]["SR_B4"]["file"]
    ) as product:
        assert product.read_masks(1)[1, 1] == 0


@pytest.mark.parametrize("asset", ["FILE_NAME_BAND_5", "FILE_NAME_QUALITY_L1_PIXEL"])
def test_missing_declared_asset_is_recorded_without_fabricating_data(project, monkeypatch, asset):
    ctx, metadata_path, metadata = _local_scene(project)
    missing = metadata["LANDSAT_METADATA_FILE"]["PRODUCT_CONTENTS"][asset]
    (metadata_path.parent / missing).unlink()
    Phase00Archive().run(ctx)
    working = ctx.phase00_input_path(ctx.register[0])
    assert not (working.parent / missing).exists()
    phase, result = _run_phase02(ctx, monkeypatch)
    if asset == "FILE_NAME_QUALITY_L1_PIXEL":
        assert phase._rows[0]["decision"] == "Fail"
        assert "mandatory Landsat QA asset is missing" in phase._rows[0]["note"]
        assert phase._failed == 1
        assert not any(path.name == "Landsat_Scene.json" for path in result.outputs)
    else:
        assert phase._rows[0]["decision"] == "Pass", phase._rows[0]["note"]
        manifest_path = next(path for path in result.outputs if path.name == "Landsat_Scene.json")
        scene = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert "SR_B5" not in scene["products"]
        assert any("SR_B5: declared file is unavailable" in gap for gap in scene["data_gaps"])


@pytest.mark.parametrize("filename", ["../outside.TIF", "C:\\outside.TIF", "OTHER_SR_B4.TIF"])
def test_metadata_asset_escape_or_cross_scene_identity_is_rejected_before_copy(project, filename):
    ctx, metadata_path, metadata = _local_scene(project)
    contents = metadata["LANDSAT_METADATA_FILE"]["PRODUCT_CONTENTS"]
    contents["FILE_NAME_BAND_4"] = filename
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
    original = _hashes(metadata_path.parent)
    with pytest.raises(ValueError):
        Phase00Archive().run(ctx)
    assert _hashes(metadata_path.parent) == original
    working = ctx.phase_dir("00") / ctx.register[0].evidence_group
    assert not working.exists() or not any(working.iterdir())
