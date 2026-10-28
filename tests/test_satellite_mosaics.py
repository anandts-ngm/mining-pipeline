"""Temporal compositing preserves masked observations and their shared evidence ancestry."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.remote_sensing import mosaics, satellite_common
from mining_pipeline.core.remote_sensing.spectral_contract import (
    SpectralBand,
    SpectralProcessing,
    SpectralStage,
    read_spectral_processing,
)
from tests.helpers.rasters import write_raster


def _product(
    tmp_path,
    scene,
    values,
    *,
    sensor="Sentinel-2",
    quantity="surface_reflectance",
    calibration=None,
    offset=0,
    nodata=np.nan,
    mask=None,
):
    raw = tmp_path / f"{scene}.raw"
    raw.write_text(scene)
    path = write_raster(
        tmp_path / f"{scene}.tif",
        np.asarray(values, dtype="float32"),
        crs=32649,
        transform=from_origin(683000 + offset, 5454000, 30, 30),
        nodata=nodata,
        mask=mask,
    )
    processing = SpectralProcessing(
        sensor=sensor,
        source_product="L2A",
        processing_version="1",
        acquisition_time="2025-06-01T00:00:00Z" if scene == "first" else "2025-07-01T00:00:00Z",
        output_quantity=quantity,
        bands=(
            SpectralBand(
                band_id="B04",
                region="VNIR",
                radiometric_quantity=quantity,
                source_asset_sha256=sha256_file(raw),
                source_record_locator="band:1",
                native_resolution_m=90.0,
            ),
        ),
        stages=(
            SpectralStage(name="calibration", status="applied", basis="Physical fixture"),
            SpectralStage(name="quality_mask", status="applied", basis="Synthetic pixel validity"),
        ),
        method="Physical band",
    )
    record = satellite_common.publish_product(
        path,
        processing=processing,
        sources=[raw],
        name="band4",
        unit="bitfield" if quantity == "quality_flags" else "1",
        native_resolution_m=90,
        parameters={"calibration": calibration or {"scale": 1.0, "offset": 0.0}},
        evidence_role="surface_composition",
    )
    return {**record, "scene_id": scene, "sensor": sensor}


def _definition(*scenes, **values):
    return {
        "id": "summer",
        "inputs": [{"scene_id": scene, "name": "band4"} for scene in scenes],
        "target_crs": "EPSG:32649",
        "resolution_m": 30,
        "method": "first_valid",
        "basis": "Earlier acquisition has priority; later data fills its masked pixels",
        **values,
    }


def test_first_valid_mosaic_preserves_zero_masks_dates_and_original_hashes_without_raw_files(
    tmp_path,
):
    first = _product(tmp_path, "first", [[0, np.nan], [2, np.nan]])
    second = _product(tmp_path, "second", [[9, 3], [9, np.nan]])
    originals = {
        asset.sha256
        for item in (first, second)
        for asset in satellite_common.verify_product(item).provenance.source_components
    }
    for path in tmp_path.glob("*.raw"):
        path.unlink()
    result = mosaics.build_mosaics(
        [first, second], [_definition("first", "second")], tmp_path / "out", base=tmp_path
    )[0]
    with rasterio.open(result["path"]) as raster:
        np.testing.assert_allclose(raster.read(1), [[0, 3], [2, np.nan]], equal_nan=True)
        assert raster.res == (30, 30)
    contract = satellite_common.verify_product(result)
    assert contract.spatial.native_resolution == (90.0, 90.0)
    assert originals <= {asset.sha256 for asset in contract.provenance.source_components}
    assert {
        first["sha256"],
        second["sha256"],
        first["contract_sha256"],
        second["contract_sha256"],
    } <= {asset.sha256 for asset in contract.provenance.source_components}
    assert read_spectral_processing(contract).acquisition_time is None
    assert len(contract.acquisition_ids) == 2
    assert len(contract.provenance.payloads) == 1
    assert result["combination_rule"] == "alternative_representation_not_independent_evidence"
    Path(first["path"]).unlink()
    Path(second["path"]).unlink()
    satellite_common.verify_product(result)


def test_reversing_declared_order_changes_overlap_without_selecting_maximum(tmp_path):
    first = _product(tmp_path, "first", [[0, 2]])
    second = _product(tmp_path, "second", [[9, 3]])
    result = mosaics.build_mosaics(
        [first, second], [_definition("second", "first")], tmp_path / "out", base=tmp_path
    )[0]
    with rasterio.open(result["path"]) as raster:
        np.testing.assert_array_equal(raster.read(1), [[9, 3]])


def test_each_input_records_the_pixels_it_supplies_and_an_input_that_adds_none_is_named(
    tmp_path,
):
    first = _product(tmp_path, "first", [[0, np.nan], [2, np.nan]])
    second = _product(tmp_path, "second", [[9, 3], [9, np.nan]])
    third = _product(tmp_path, "third", [[np.nan, np.nan], [np.nan, np.nan]])
    result = mosaics.build_mosaics(
        [first, second, third],
        [_definition("first", "second", "third")],
        tmp_path / "out",
        base=tmp_path,
    )[0]
    supplied = {item["scene_id"]: item["pixels_supplied"] for item in result["parent_products"]}
    # The first input supplies its two valid pixels, the second only the one the first left
    # empty, and the third, masked everywhere, none.
    assert supplied == {"first": 2, "second": 1, "third": 0}
    parents = satellite_common.verify_product(result).provenance.parameters["parent_products"]
    assert [item["pixels_supplied"] for item in parents] == [2, 1, 0]


@pytest.mark.parametrize("resampling", ["nearest", "bilinear"])
def test_explicit_mask_preserves_valid_zero_and_rejects_masked_nonzero(tmp_path, resampling):
    first = _product(tmp_path, "first", [[0, 2, 4]], nodata=0, mask=[[255, 0, 255]])
    second = _product(tmp_path, "second", [[9, 3, 8]])
    result = mosaics.build_mosaics(
        [first, second],
        [_definition("first", "second", resampling=resampling)],
        tmp_path / "out",
        base=tmp_path,
    )[0]
    with rasterio.open(result["path"]) as raster:
        np.testing.assert_array_equal(raster.read(1), [[0, 3, 4]])


def _dated_landsat_scene(folder, *, date, level="L2SP", spacecraft=8, version="same", cloud=False):
    from tests.helpers.landsat import _scene

    folder.mkdir()
    metadata_path, document = _scene(folder, level=level, spacecraft=spacecraft, cloud=cloud)
    metadata = document["LANDSAT_METADATA_FILE"]
    content = metadata["PRODUCT_CONTENTS"]
    original_id = content["LANDSAT_PRODUCT_ID"]
    identifier = original_id.replace("20260101", date.replace("-", "")).replace(
        "20260105", date.replace("-", "")
    )
    for key, filename in list(content.items()):
        if key.startswith("FILE_NAME_"):
            replacement = filename.replace(original_id, identifier)
            (metadata_path.parent / filename).rename(metadata_path.parent / replacement)
            content[key] = replacement
    content["LANDSAT_PRODUCT_ID"] = identifier
    metadata["IMAGE_ATTRIBUTES"]["DATE_ACQUIRED"] = date
    metadata["LEVEL2_PROCESSING_RECORD"] = {"PROCESSING_SOFTWARE_VERSION": version}
    metadata_path.write_text(json.dumps(document), encoding="utf8")
    return metadata_path


def _landsat_mosaic_spec(first, second):
    return {
        "scenes": [
            {"id": "first", "sensor": "LANDSAT", "metadata": str(first)},
            {"id": "second", "sensor": "LANDSAT", "metadata": str(second)},
        ],
        "mosaics": [
            {
                **_definition("first", "second"),
                "inputs": [
                    {"scene_id": "first", "name": "SR_B4"},
                    {"scene_id": "second", "name": "SR_B4"},
                ],
            }
        ],
    }


def test_native_landsat_dates_share_a_product_family_and_keep_each_scene_identity(tmp_path):
    from mining_pipeline.core.remote_sensing import processing

    first = _dated_landsat_scene(tmp_path / "first", date="2026-01-01", cloud=True)
    second = _dated_landsat_scene(tmp_path / "second", date="2026-02-01")
    for metadata in (first, second):
        content = json.loads(metadata.read_text())["LANDSAT_METADATA_FILE"]["PRODUCT_CONTENTS"]
        with rasterio.open(
            metadata.parent / content["FILE_NAME_QUALITY_L2_AEROSOL"], "r+"
        ) as raster:
            aerosol = raster.read(1)
            aerosol[1, 1] = 66
            raster.write(aerosol, 1)
        if metadata == second:
            with rasterio.open(metadata.parent / content["FILE_NAME_BAND_4"], "r+") as raster:
                red = raster.read(1)
                red[1, 1] = 25000
                raster.write(red, 1)
    output = tmp_path / "out"
    processing.process(_landsat_mosaic_spec(first, second), output, base=tmp_path)
    records = processing.load_evidence(output / processing.MANIFEST)
    record = next(row for row in records if row["scene_id"] == "mosaic:summer")
    with rasterio.open(record["path"]) as raster:
        values = raster.read(1)
        assert values[0, 0] == pytest.approx(18639 * 0.0000275 - 0.2)
        assert values[1, 1] == pytest.approx(20000 * 0.0000275 - 0.2)
        assert np.isnan(values[0, 1]) and np.isnan(values[1, 0])
    contract = satellite_common.verify_product(record)
    assert len(contract.acquisition_ids) == 2
    parents = contract.provenance.parameters["parent_products"]
    assert {item["acquisition_time"][:10] for item in parents} == {"2026-01-01", "2026-02-01"}
    assert len({item["source_product"] for item in parents}) == 2
    status = json.loads((output / processing.MANIFEST).read_text())["mosaics"][0]
    assert status["status"] == "completed" and status["inputs_without_observations"] == []


@pytest.mark.parametrize("difference", [{"level": "L2SR"}, {"spacecraft": 9}, {"version": "other"}])
def test_native_landsat_mosaics_still_reject_different_levels_sensors_and_versions(
    tmp_path, difference
):
    from mining_pipeline.core.remote_sensing import processing

    first = _dated_landsat_scene(tmp_path / "first", date="2026-01-01")
    second = _dated_landsat_scene(tmp_path / "second", date="2026-02-01", **difference)
    with pytest.raises(ValueError, match="mosaic inputs differ"):
        processing.process(_landsat_mosaic_spec(first, second), tmp_path / "out", base=tmp_path)


@pytest.mark.parametrize("changed_taxonomy", [None, "index", "name", "library"])
def test_native_emit_mineral_mosaic_requires_the_complete_provider_taxonomy(
    tmp_path, changed_taxonomy
):
    from mining_pipeline.core.remote_sensing import hyperspectral

    h5py = pytest.importorskip("h5py")
    records = []
    for scene in ("first", "second"):
        source = tmp_path / f"{scene}.nc"
        with h5py.File(source, "w") as file:
            file.attrs["spatial_ref"] = "EPSG:32649"
            file.attrs["geotransform"] = [683000.0, 60.0, 0.0, 5454000.0, 0.0, -60.0]
            file["location/glt_x"] = [[1, 2]]
            file["location/glt_y"] = [[1, 1]]
            file["quality"] = [[0, 0]]
            for group in (1, 2):
                file[f"group_{group}_mineral_id"] = np.array([[0, 1]], dtype="int16")
                file[f"group_{group}_band_depth"] = np.array([[0.0, 0.25]], dtype="float32")
            file["mineral_metadata/index"] = [1, 2]
            file["mineral_metadata/name"] = [b"No_Match", b"Calcite"]
            file["mineral_metadata/library"] = [b"provider", b"provider"]
            if scene == "second" and changed_taxonomy:
                path = f"mineral_metadata/{changed_taxonomy}"
                file[path][1] = 3 if changed_taxonomy == "index" else b"Changed"
        result = hyperspectral.process_scene(
            {
                "sensor": "EMIT",
                "product": "L2B",
                "source": str(source),
                "quality": {"source": str(source), "dataset": "quality"},
            },
            tmp_path / scene,
            base=tmp_path,
        )
        record = next(
            item for item in result["products"] if item["name"] == "EMIT_group_1_mineral_id"
        )
        records.append({**record, "scene_id": scene})
    definition = {
        **_definition("first", "second"),
        "resolution_m": 60,
        "inputs": [
            {"scene_id": scene, "name": "EMIT_group_1_mineral_id"} for scene in ("first", "second")
        ],
    }
    if changed_taxonomy:
        with pytest.raises(ValueError, match="mosaic inputs differ"):
            mosaics.build_mosaics(records, [definition], tmp_path / "out", base=tmp_path)
    else:
        result = mosaics.build_mosaics(records, [definition], tmp_path / "out", base=tmp_path)[0]
        with rasterio.open(result["path"]) as raster:
            np.testing.assert_array_equal(raster.read(1), [[0, 1]])
        contract = satellite_common.verify_product(result)
        assert contract.provenance.parameters["class_legend"]["name"] == ["No_Match", "Calcite"]
        assert contract.provenance.parameters["category_schema"] is None


@pytest.mark.parametrize("difference", ["sensor", "quantity", "calibration"])
def test_incompatible_scientific_products_are_not_silently_mixed(tmp_path, difference):
    first = _product(tmp_path, "first", [[1]])
    values = (
        {"sensor": "Other sensor"}
        if difference == "sensor"
        else {"quantity": "spectral_index"}
        if difference == "quantity"
        else {"calibration": {"scale": 2.0, "offset": 0.0}}
    )
    second = _product(tmp_path, "second", [[2]], **values)
    with pytest.raises(ValueError, match="differ"):
        mosaics.build_mosaics(
            [first, second], [_definition("first", "second")], tmp_path / "out", base=tmp_path
        )


def test_categorical_codes_never_receive_bilinear_resampling(tmp_path):
    first = _product(tmp_path, "first", [[0, 1]], quantity="quality_flags")
    with pytest.raises(ValueError, match="nearest"):
        mosaics.build_mosaics(
            [first], [_definition("first", resampling="bilinear")], tmp_path / "out", base=tmp_path
        )


def test_declared_bounds_limit_the_grid_and_keep_uncovered_pixels_unknown(tmp_path):
    first = _product(tmp_path, "first", [[1]])
    definition = _definition("first", bounds=[683000, 5453940, 683060, 5454000])
    result = mosaics.build_mosaics([first], [definition], tmp_path / "out", base=tmp_path)[0]
    with rasterio.open(result["path"]) as raster:
        np.testing.assert_allclose(raster.read(1), [[1, np.nan], [np.nan, np.nan]], equal_nan=True)


def test_mosaic_refuses_modified_parent_rasters(tmp_path):
    first = _product(tmp_path, "first", [[1]])
    with rasterio.open(first["path"], "r+") as raster:
        raster.write(np.asarray([[2]], dtype="float32"), 1)
    with pytest.raises(ValueError, match="identity changed"):
        mosaics.build_mosaics([first], [_definition("first")], tmp_path / "out", base=tmp_path)


def test_mosaic_uses_existing_memory_bounded_merge(tmp_path, monkeypatch):
    first = _product(tmp_path, "first", [[0, 1]])
    called = []
    original = mosaics.merge_rasters

    def capture(sources, destination, **kwargs):
        called.append(kwargs)
        return original(sources, destination, **kwargs)

    monkeypatch.setattr(mosaics, "merge_rasters", capture)
    mosaics.build_mosaics([first], [_definition("first")], tmp_path / "out", base=tmp_path)
    assert len(called) == 1 and called[0]["mem_limit"] == 64


def test_satellite_qgis_uses_common_physical_limits_units_and_portable_paths(tmp_path):
    from mining_pipeline.products import satellite
    from mining_pipeline.products.qgis_project import read_qgz_layers

    first = _product(tmp_path, "first", [[0, 2]])
    second = _product(tmp_path, "second", [[9, 3]])
    result = satellite.write_project(
        [first, second], tmp_path / "view", target_epsg=32649, base=tmp_path, profile="all"
    )
    styles = json.loads(Path(result["styles"]).read_text())["layers"]
    assert len(styles) == 2
    assert styles[0]["scale"] == styles[1]["scale"]
    assert styles[0]["scale"]["minimum"] == 0
    assert styles[0]["scale"]["maximum"] == 9
    assert "cividis" in str(styles[0]["scale"])
    layers = read_qgz_layers(Path(result["project"]))
    assert len(layers) == 2
    assert all("[1]" in layer["name"] for layer in layers)
    assert all(not Path(layer["datasource"]).is_absolute() for layer in layers)
