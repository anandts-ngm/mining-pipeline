import json

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.core.remote_sensing import landsat


def test_surface_reflectance_obeys_provider_encoded_range_without_nominal_clipping():
    values = landsat.surface_reflectance(np.array([1, 65455, 65456, 65535], dtype="uint16"))
    np.testing.assert_allclose(values[:2], [-0.1999725, 1.6000125])
    assert np.isnan(values[2:]).all()


def test_collection2_scaling_uses_offset_and_preserves_retrieval_artifacts():
    result = landsat.surface_reflectance(np.array([0, 1, 18639, 43636, 65455], dtype="uint16"))
    assert np.isnan(result[0])
    np.testing.assert_allclose(result[1:], [-0.1999725, 0.3125725, 0.99999, 1.6000125])
    temperature = landsat.surface_temperature(np.array([0, 44947], dtype="uint16"))
    assert np.isnan(temperature[0])
    assert temperature[1] == pytest.approx(302.62974494)
    np.testing.assert_allclose(
        landsat.thermal_intermediate(np.array([-9999, 0, 12000]), "ST_TRAD"),
        [np.nan, 0, 12],
        equal_nan=True,
    )
    np.testing.assert_allclose(
        landsat.thermal_intermediate(np.array([-9999, 0, 220]), "ST_QA"),
        [np.nan, 0, 2.2],
        equal_nan=True,
    )


def test_qa_literal_bits_are_band_specific_and_do_not_invent_thermal_flags():
    pixel = np.array([21824, 1, 2, 4, 8, 16, 32, 128, 512], dtype="uint16")
    expected = [True, False, False, False, False, False, False, True, False]
    np.testing.assert_array_equal(landsat.qa_valid(pixel, np.zeros(9, "uint16"), "SR_B4"), expected)
    saturation = np.array([0, 8, 16, 2048, 256], dtype="uint16")
    clear = np.full(5, 21824, "uint16")
    np.testing.assert_array_equal(landsat.qa_valid(clear, saturation, "SR_B4"), [1, 0, 1, 0, 1])
    np.testing.assert_array_equal(landsat.qa_valid(clear, saturation, "ST_B10"), [1, 1, 1, 0, 1])
    aerosol = np.array([66, 130, 194, 96, 1], dtype="uint8")
    np.testing.assert_array_equal(
        landsat.qa_valid(clear, np.zeros(5, "uint16"), "SR_B4", aerosol=aerosol),
        [1, 1, 0, 1, 0],
    )
    np.testing.assert_array_equal(
        landsat.qa_valid(clear, np.zeros(5, "uint16"), "ST_B10", aerosol=aerosol), np.ones(5)
    )
    keep_snow = landsat.QAPolicy(mask_snow=False, mask_water=True, reject_medium_cloud=False)
    np.testing.assert_array_equal(
        landsat.qa_valid(
            np.array([32, 128, 512], "uint16"), np.zeros(3, "uint16"), "SR_B4", policy=keep_snow
        ),
        [1, 0, 1],
    )


@pytest.mark.parametrize("values", [[-1], [65536], [0.5], [float("nan")], [True]])
def test_invalid_qa_codes_are_rejected(values):
    with pytest.raises(ValueError):
        landsat.qa_valid(np.asarray(values), np.zeros(1, "uint16"), "SR_B4")


@pytest.mark.parametrize("values", [[0.5], [float("nan")], [True]])
def test_science_calibration_rejects_nonintegral_digital_numbers(values):
    with pytest.raises(ValueError, match="integral"):
        landsat.surface_reflectance(np.asarray(values))


def _tif(path, values, *, dtype="uint16", nodata=None, transform=None):
    values = np.asarray(values, dtype=dtype)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=values.shape[1],
        height=values.shape[0],
        count=1,
        dtype=dtype,
        crs="EPSG:32649",
        transform=transform or from_origin(600000, 5100000, 30, 30),
        nodata=nodata,
    ) as output:
        output.write(values, 1)
    return path


def _scene(tmp_path, *, level="L2SP", spacecraft=8, cloud=False):
    source = tmp_path / "input"
    source.mkdir()
    scene_id = f"LC0{spacecraft}_{level}_131027_20260101_20260105_02_T1"
    contents = {"LANDSAT_PRODUCT_ID": scene_id, "PROCESSING_LEVEL": level, "COLLECTION_NUMBER": 2}
    assets = {
        "SR_B4": ("FILE_NAME_BAND_4", [[18639, 0], [1, 20000]], "uint16", 0),
        "SR_B5": ("FILE_NAME_BAND_5", [[20000, 21000], [22000, 23000]], "uint16", 0),
        "QA_PIXEL": (
            "FILE_NAME_QUALITY_L1_PIXEL",
            [[8 if cloud else 21824, 21824], [21824, 21824]],
            "uint16",
            None,
        ),
        "QA_RADSAT": ("FILE_NAME_QUALITY_L1_RADIOMETRIC_SATURATION", [[0, 0], [8, 0]], "uint16", 0),
        "SR_QA_AEROSOL": ("FILE_NAME_QUALITY_L2_AEROSOL", [[66, 66], [66, 194]], "uint8", None),
    }
    if level == "L2SP":
        assets.update(
            {
                "ST_B10": ("FILE_NAME_BAND_ST_B10", [[44947, 0], [44947, 44947]], "uint16", 0),
                "ST_QA": (
                    "FILE_NAME_QUALITY_L2_SURFACE_TEMPERATURE",
                    [[220, -9999], [0, 350]],
                    "int16",
                    -9999,
                ),
                "ST_TRAD": (
                    "FILE_NAME_THERMAL_RADIANCE",
                    [[12000, -9999], [0, 13000]],
                    "int16",
                    -9999,
                ),
            }
        )
    for band, (key, values, dtype, nodata) in assets.items():
        filename = f"{scene_id}_{band}.TIF"
        contents[key] = filename
        _tif(source / filename, values, dtype=dtype, nodata=nodata)
    metadata = {
        "LANDSAT_METADATA_FILE": {
            "PRODUCT_CONTENTS": contents,
            "IMAGE_ATTRIBUTES": {
                "SPACECRAFT_ID": f"LANDSAT_{spacecraft}",
                "SENSOR_ID": "OLI_TIRS",
                "DATE_ACQUIRED": "2026-01-01",
                "SCENE_CENTER_TIME": "03:10:00.0000000Z",
            },
            "PROJECTION_ATTRIBUTES": {
                "MAP_PROJECTION": "UTM",
                "DATUM": "WGS84",
                "UTM_ZONE": 49,
                "GRID_CELL_SIZE_REFLECTIVE": 30,
                "GRID_CELL_SIZE_THERMAL": 30,
                "REFLECTIVE_LINES": 2,
                "REFLECTIVE_SAMPLES": 2,
                "THERMAL_LINES": 2,
                "THERMAL_SAMPLES": 2,
            },
            "LEVEL2_SURFACE_REFLECTANCE_PARAMETERS": {
                "REFLECTANCE_MULT_BAND_4": 0.0000275,
                "REFLECTANCE_ADD_BAND_4": -0.2,
                "REFLECTANCE_MULT_BAND_5": 0.0000275,
                "REFLECTANCE_ADD_BAND_5": -0.2,
            },
            "LEVEL2_SURFACE_TEMPERATURE_PARAMETERS": {
                "TEMPERATURE_MULT_BAND_ST_B10": 0.00341802,
                "TEMPERATURE_ADD_BAND_ST_B10": 149.0,
            },
        }
    }
    path = source / f"{scene_id}_MTL.json"
    path.write_text(json.dumps(metadata), encoding="utf-8")
    return path, metadata


@pytest.mark.parametrize("spacecraft", [8, 9])
def test_local_scene_preserves_physical_values_qa_grid_and_native_support(tmp_path, spacecraft):
    source, _ = _scene(tmp_path, spacecraft=spacecraft)
    result = landsat.normalize_scene(source, tmp_path / "normalized")
    with rasterio.open(result.directory / result.manifest["products"]["SR_B4"]["file"]) as raster:
        values = raster.read(1, masked=True)
        assert values[0, 0] == pytest.approx(0.3125725)
        np.testing.assert_array_equal(np.ma.getmaskarray(values), [[False, True], [True, True]])
        assert raster.crs.to_epsg() == 32649
        assert raster.transform == from_origin(600000, 5100000, 30, 30)
        assert raster.units == ("1",)
        assert raster.scales == (1,)
        assert raster.offsets == (0,)
        assert raster.tags(ns="IMAGE_STRUCTURE")["LAYOUT"] == "COG"
    with rasterio.open(result.directory / result.manifest["products"]["ST_B10"]["file"]) as raster:
        assert raster.read(1)[0, 0] == pytest.approx(302.62974494, abs=0.00002)
        assert raster.units == ("K",)
    with rasterio.open(result.directory / result.manifest["products"]["ST_QA"]["file"]) as raster:
        assert raster.read(1)[0, 0] == pytest.approx(2.2)
        assert raster.read(1, masked=True)[1, 0] == 0
    assert result.manifest["products"]["ST_B10"]["native_resolution_m"] == 100
    assert result.manifest["products"]["ST_B10"]["delivered_resolution_m"] == [30, 30]
    assert result.manifest["products"]["SR_B4"]["native_resolution_m"] == 30
    assert result.manifest["products"]["SR_B5"]["valid_pixels"] == 3
    assert result.manifest["source_hashes"]
    assert result.manifest["data_gaps"]
    assert not result.cache_reused
    contract = result.manifest["products"]["ST_B10"]["scientific_contract"]
    assert contract["quantities"][0]["uncertainty"]["kind"] == "reported"
    assert contract["quantities"][0]["uncertainty"]["field"] == "ST_QA"
    assert contract["quantities"][0]["uncertainty"]["coverage_probability"] is None
    assert contract["spatial"]["native_resolution"] == [100, 100]
    assert contract["quality"]["scientific_validation"] == "unrecorded"
    assert (
        contract["provenance"]["normalization_dependency_sha256"] == result.manifest["fingerprint"]
    )


def test_normalized_science_routes_bind_actual_acquisition_contract_and_channels(tmp_path):
    source, _ = _scene(tmp_path)
    result = landsat.normalize_scene(source, tmp_path / "normalized")
    optical = result.manifest["products"]["SR_B4"]
    thermal = result.manifest["products"]["ST_B10"]
    assert optical["scientific_routing"]["status"] == "READY"
    assert optical["scientific_routing"]["available_channels"] == ["SR_B4"]
    assert optical["scientific_routing"]["available_regions"] == ["VNIR"]
    assert optical["scientific_routing"]["rights_status"] == "UNRECORDED"
    assert (
        optical["satellite_source"]["acquisition_id"]
        in optical["scientific_contract"]["acquisition_ids"]
    )
    assert thermal["scientific_routing"]["status"] == "READY"
    assert thermal["scientific_routing"]["available_regions"] == []
    assert thermal["satellite_source"]["channels"] == [{"channel": "ST_B10", "quantity": "ST_B10"}]
    assert "QA_PIXEL" not in optical["scientific_routing"]["available_channels"]


def test_scene_cache_binds_parameters_inputs_code_and_output_bytes(tmp_path):
    source, metadata = _scene(tmp_path)
    destination = tmp_path / "normalized"
    first = landsat.normalize_scene(source, destination)
    assert landsat.normalize_scene(source, destination).cache_reused
    changed = landsat.normalize_scene(
        source, destination, policy=landsat.QAPolicy(mask_high_aerosol=False)
    )
    assert changed.manifest["fingerprint"] != first.manifest["fingerprint"]
    assert not changed.cache_reused
    product = destination / changed.manifest["products"]["SR_B4"]["file"]
    product.write_bytes(b"corrupt")
    recovered = landsat.normalize_scene(
        source, destination, policy=landsat.QAPolicy(mask_high_aerosol=False)
    )
    assert not recovered.cache_reused
    with rasterio.open(product) as raster:
        assert raster.width == 2
    asset = (
        source.parent / metadata["LANDSAT_METADATA_FILE"]["PRODUCT_CONTENTS"]["FILE_NAME_BAND_4"]
    )
    _tif(asset, [[20000, 0], [1, 20000]], nodata=0)
    assert (
        landsat.normalize_scene(source, destination).manifest["fingerprint"]
        != first.manifest["fingerprint"]
    )


def test_sr_only_does_not_fabricate_thermal_and_all_clouds_are_evidenced_empty(tmp_path):
    source, metadata = _scene(tmp_path, level="L2SR")
    contents = metadata["LANDSAT_METADATA_FILE"]["PRODUCT_CONTENTS"]
    qa = source.parent / contents["FILE_NAME_QUALITY_L1_PIXEL"]
    _tif(qa, [[8, 8], [8, 8]])
    result = landsat.normalize_scene(source, tmp_path / "normalized")
    assert "ST_B10" not in result.manifest["products"]
    assert result.manifest["status"] == "EMPTY_VALID_DATA"
    assert result.manifest["products"]["SR_B4"]["valid_pixels"] == 0
    assert result.manifest["empty_reason"]
    with rasterio.open(result.directory / "SR_B4.tif") as raster:
        assert raster.read(1, masked=True).mask.all()


@pytest.mark.parametrize(
    "mutation",
    [
        "level",
        "collection",
        "spacecraft",
        "path",
        "coefficient",
        "missing_qa",
        "missing_stqa",
        "grid",
        "metadata_zone",
        "metadata_size",
        "metadata_resolution",
        "metadata_datum",
    ],
)
def test_invalid_scene_is_rejected_before_publication(tmp_path, mutation):
    source, metadata = _scene(tmp_path)
    root = metadata["LANDSAT_METADATA_FILE"]
    contents = root["PRODUCT_CONTENTS"]
    if mutation == "level":
        contents["PROCESSING_LEVEL"] = "L1TP"
    elif mutation == "collection":
        contents["COLLECTION_NUMBER"] = 1
    elif mutation == "spacecraft":
        root["IMAGE_ATTRIBUTES"]["SPACECRAFT_ID"] = "LANDSAT_7"
    elif mutation == "path":
        contents["FILE_NAME_BAND_4"] = "../escape.tif"
    elif mutation == "coefficient":
        root["LEVEL2_SURFACE_REFLECTANCE_PARAMETERS"]["REFLECTANCE_ADD_BAND_4"] = 0
    elif mutation == "missing_qa":
        (source.parent / contents["FILE_NAME_QUALITY_L1_PIXEL"]).unlink()
    elif mutation == "missing_stqa":
        (source.parent / contents["FILE_NAME_QUALITY_L2_SURFACE_TEMPERATURE"]).unlink()
    elif mutation == "grid":
        _tif(
            source.parent / contents["FILE_NAME_BAND_4"],
            [[1, 1], [1, 1]],
            transform=from_origin(600001, 5100000, 30, 30),
        )
    elif mutation == "metadata_zone":
        root["PROJECTION_ATTRIBUTES"]["UTM_ZONE"] = 48
    elif mutation == "metadata_size":
        root["PROJECTION_ATTRIBUTES"]["REFLECTIVE_LINES"] = 3
    elif mutation == "metadata_resolution":
        root["PROJECTION_ATTRIBUTES"]["GRID_CELL_SIZE_REFLECTIVE"] = 15
    elif mutation == "metadata_datum":
        root["PROJECTION_ATTRIBUTES"]["DATUM"] = "NAD83"
    source.write_text(json.dumps(metadata), encoding="utf-8")
    destination = tmp_path / "normalized"
    with pytest.raises((ValueError, FileNotFoundError)):
        landsat.normalize_scene(source, destination)
    assert not destination.exists()


def test_metadata_parser_keeps_l2_and_l1_groups_separate(tmp_path):
    path = tmp_path / "MTL.txt"
    path.write_text(
        'GROUP = LANDSAT_METADATA_FILE\n GROUP = PRODUCT_CONTENTS\n  PROCESSING_LEVEL = "L2SR"\n END_GROUP = PRODUCT_CONTENTS\n GROUP = LEVEL1_PROCESSING_RECORD\n  PROCESSING_LEVEL = "L1TP"\n END_GROUP = LEVEL1_PROCESSING_RECORD\nEND_GROUP = LANDSAT_METADATA_FILE\nEND\n',
        encoding="utf-8",
    )
    parsed = landsat.read_metadata(path)
    assert parsed["PRODUCT_CONTENTS"]["PROCESSING_LEVEL"] == "L2SR"
    assert parsed["LEVEL1_PROCESSING_RECORD"]["PROCESSING_LEVEL"] == "L1TP"
    path.write_text('{"LANDSAT_METADATA_FILE":{"PRODUCT_CONTENTS":{},"PRODUCT_CONTENTS":{}}}')
    with pytest.raises(ValueError, match="duplicate"):
        landsat.read_metadata(path)


def test_foreign_files_and_raw_inputs_cannot_be_replaced(tmp_path):
    source, _ = _scene(tmp_path)
    with pytest.raises(ValueError):
        landsat.normalize_scene(source, source.parent)
    destination = tmp_path / "normalized"
    destination.mkdir()
    note = destination / "operator.txt"
    note.write_text("retain")
    with pytest.raises(ValueError):
        landsat.normalize_scene(source, destination)
    assert note.read_text() == "retain"


def test_failed_post_install_verification_restores_previous_generation(tmp_path, monkeypatch):
    source, _ = _scene(tmp_path)
    destination = tmp_path / "normalized"
    first = landsat.normalize_scene(source, destination)
    original_bytes = {path.name: path.read_bytes() for path in destination.iterdir()}
    original_load = landsat.load_scene

    def reject_new_generation(directory, *, expected_fingerprint=None):
        if (
            directory == destination
            and json.loads((directory / "Landsat_Scene.json").read_text())["fingerprint"]
            != first.manifest["fingerprint"]
        ):
            raise ValueError("injected installed generation verification failure")
        return original_load(directory, expected_fingerprint=expected_fingerprint)

    monkeypatch.setattr(landsat, "load_scene", reject_new_generation)
    with pytest.raises(ValueError, match="injected"):
        landsat.normalize_scene(
            source, destination, policy=landsat.QAPolicy(mask_high_aerosol=False)
        )
    assert {path.name: path.read_bytes() for path in destination.iterdir()} == original_bytes


def test_provider_qa_masks_remain_internal_when_operator_gdal_settings_differ(tmp_path):
    source, metadata = _scene(tmp_path)
    qa = (
        source.parent
        / metadata["LANDSAT_METADATA_FILE"]["PRODUCT_CONTENTS"]["FILE_NAME_QUALITY_L1_PIXEL"]
    )
    _tif(qa, [[21824, 1], [21824, 21824]])
    with rasterio.Env(GDAL_TIFF_INTERNAL_MASK=False):
        result = landsat.normalize_scene(source, tmp_path / "normalized")
    with rasterio.open(result.directory / "QA_PIXEL.tif") as raster:
        np.testing.assert_array_equal(raster.read_masks(1), [[255, 0], [255, 255]])
    with rasterio.open(result.directory / "QA_RADSAT.tif") as raster:
        assert raster.read(1, masked=True)[0, 0] == 0
        assert raster.read_masks(1)[0, 1] == 0
    assert not list(result.directory.glob("*.msk"))
