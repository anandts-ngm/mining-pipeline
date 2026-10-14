"""Provider-shaped spectral fixtures exercise calibration, masks and native geolocation."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.core.remote_sensing import hyperspectral
from mining_pipeline.core.remote_sensing.satellite_common import verify_product
from mining_pipeline.core.remote_sensing.spectral_contract import read_spectral_processing
from tests.helpers.rasters import write_raster


def test_enmap_applies_per_band_gain_offset_quality_and_keeps_band_metadata(tmp_path):
    source, metadata, quality = (
        tmp_path / name for name in ("spectral.tif", "metadata.xml", "quality.tif")
    )
    values = np.array([[[100, 200], [300, -9999]], [[50, 60], [70, 80]]], dtype="int16")
    transform = from_origin(500000, 5100000, 30, 30)
    write_raster(
        source,
        values=values,
        count=2,
        height=2,
        width=2,
        dtype="int16",
        crs="EPSG:32649",
        transform=transform,
        nodata=-9999,
    )
    write_raster(
        quality,
        values=np.array([[0, 1], [0, 0]], dtype="uint8"),
        count=1,
        indexes=1,
        height=2,
        width=2,
        dtype="uint8",
        crs="EPSG:32649",
        transform=transform,
    )
    metadata.write_text(
        "<root><specific><bandCharacterisation>"
        + "".join(
            f"<bandID><wavelengthCenterOfBand>{wl}</wavelengthCenterOfBand><FWHMOfBand>10</FWHMOfBand><GainOfBand>{scale}</GainOfBand><OffsetOfBand>{offset}</OffsetOfBand></bandID>"
            for wl, scale, offset in ((650, 0.001, -0.1), (2200, 0.002, 0.2))
        )
        + "</bandCharacterisation></specific></root>"
    )
    result = hyperspectral.process_scene(
        {
            "sensor": "EnMAP",
            "product": "L2A",
            "source": source.name,
            "metadata": metadata.name,
            "quality": {"source": quality.name, "valid_values": [0]},
            "tile_size": 1,
        },
        tmp_path / "out",
        base=tmp_path,
    )
    record = result["products"][0]
    with rasterio.open(record["path"]) as raster:
        np.testing.assert_allclose(raster.read(1), [[0, -9999], [0.2, -9999]], atol=1e-7)
        np.testing.assert_allclose(raster.read(2), [[0.3, -9999], [0.34, 0.36]], atol=1e-7)
    contract = verify_product(record)
    processing = read_spectral_processing(contract)
    assert [band.wavelength_center_um for band in processing.bands] == [0.65, 2.2]
    assert [band.fwhm_um for band in processing.bands] == [0.01, 0.01]
    assert contract.provenance.parameters["valid_pixels_by_band"] == [2, 3]
    assert len(contract.provenance.source_components) == 3


def _h5():
    return pytest.importorskip("h5py")


def _emit(path, *, reflectance=True):
    with _h5().File(path, "w") as file:
        file.attrs["spatial_ref"] = "EPSG:4326"
        file.attrs["geotransform"] = [113.0, 0.0005, 0.0, 48.0, 0.0, -0.0005]
        file["location/glt_x"] = [[1, 2, 0], [2, 1, 99]]
        file["location/glt_y"] = [[1, 1, 0], [2, 2, 1]]
        if reflectance:
            cube = np.arange(1, 13, dtype="int16").reshape(2, 2, 3)
            file["reflectance"] = cube
            file["reflectance"].attrs["scale_factor"] = 0.01
            file["reflectance"].attrs["add_offset"] = 0.1
            file["sensor_band_parameters/wavelengths"] = [650.0, 2200.0, 2400.0]
            file["sensor_band_parameters/fwhm"] = [10.0, 10.0, 10.0]
            file["sensor_band_parameters/good_wavelengths"] = [1, 1, 0]
            file["quality"] = [[0, 1], [0, 0]]
        else:
            for group in (1, 2):
                file[f"group_{group}_mineral_id"] = np.array([[0, 1], [2, 1]], dtype="int16")
                file[f"group_{group}_band_depth"] = np.full((2, 2), 0.25, dtype="float32")
            file["mineral_metadata/index"] = [1, 2, 3]
            file["mineral_metadata/name"] = np.array([b"No_Match", b"Calcite", b"Kaolinite"])
    return path


def test_emit_glt_is_one_based_keeps_unknown_cells_and_binds_reflectance_uncertainty(tmp_path):
    source = _emit(tmp_path / "reflectance.nc")
    uncertainty = tmp_path / "uncertainty.nc"
    with _h5().File(uncertainty, "w") as file:
        file["reflectance_uncertainty"] = np.full((2, 2, 3), 0.02, dtype="float32")
    result = hyperspectral.process_scene(
        {
            "sensor": "EMIT",
            "product": "L2A",
            "source": source.name,
            "quality": {"source": source.name, "dataset": "quality"},
            "uncertainty": {"source": uncertainty.name},
            "tile_size": 1,
        },
        tmp_path / "out",
        base=tmp_path,
    )
    main, error = result["products"]
    with rasterio.open(main["path"]) as raster:
        np.testing.assert_allclose(
            raster.read(1), [[0.11, -9999, -9999], [0.20, 0.17, -9999]], atol=1e-7
        )
        assert np.all(raster.read(3) == -9999)
        assert raster.crs.to_epsg() == 4326
    contract = verify_product(main)
    assert contract.quantities[0].uncertainty.field == Path(error["path"]).name
    assert contract.quantities[0].uncertainty.kind == "standard_deviation"
    assert read_spectral_processing(contract).bands[2].bad_band
    assert contract.provenance.parameters["glt_index_base"] == 1


def test_emit_mineral_codes_are_categorical_and_preserve_provider_legend_and_fit(tmp_path):
    source = _emit(tmp_path / "mineral.nc", reflectance=False)
    uncertainty = tmp_path / "mineral_uncertainty.nc"
    with _h5().File(uncertainty, "w") as file:
        for group in (1, 2):
            file[f"group_{group}_band_depth_unc"] = np.full((2, 2), 0.03, dtype="float32")
            file[f"group_{group}_fit"] = np.full((2, 2), 0.85, dtype="float32")
    result = hyperspectral.process_scene(
        {
            "sensor": "EMIT",
            "product": "L2B",
            "source": source.name,
            "uncertainty": {"source": uncertainty.name},
        },
        tmp_path / "out",
        base=tmp_path,
    )
    assert len(result["products"]) == 8
    mineral = next(row for row in result["products"] if row["name"] == "EMIT_group_1_mineral_id")
    with rasterio.open(mineral["path"]) as raster:
        np.testing.assert_array_equal(raster.read(1), [[0, 1, -9999], [1, 2, -9999]])
        assert raster.dtypes == ("int32",)
    contract = verify_product(mineral)
    assert contract.evidence_kind == "interpretation"
    assert read_spectral_processing(contract).output_quantity == "mineral_identification"
    assert contract.quantities[0].unit == "class_code"
    legend = json.loads(Path(mineral["path"]).with_suffix(".legend.json").read_text())
    assert legend["name"] == ["No_Match", "Calcite", "Kaolinite"]
    depth = next(row for row in result["products"] if row["name"] == "EMIT_group_1_band_depth")
    assert (
        verify_product(depth).quantities[0].uncertainty.field == "EMIT_group_1_band_depth_unc.tif"
    )


def test_prisma_transposes_native_axes_calibrates_and_masks_bad_pixels_and_bands(tmp_path):
    source = tmp_path / "prisma.he5"
    prefix = "HDFEOS/SWATHS/PRS_L2D_HCO/Data Fields"
    with _h5().File(source, "w") as file:
        file.attrs["Epsg_Code"] = 32649
        for key, value in {
            "Product_ULcorner_easting": 500015,
            "Product_ULcorner_northing": 5100015,
            "Product_LRcorner_easting": 500045,
            "Product_LRcorner_northing": 5099985,
        }.items():
            file.attrs[key] = value
        file.attrs["List_Cw_Vnir"] = [650.0, 800.0, 0.0]
        file.attrs["List_Fwhm_Vnir"] = [10.0, 10.0, 0.0]
        file[f"{prefix}/VNIR_Cube"] = np.full((2, 3, 2), 32768, dtype="uint16")
        errors = np.zeros((2, 3, 2), dtype="uint8")
        errors[0, 0, 1] = 1
        file[f"{prefix}/VNIR_PIXEL_L2_ERR_MATRIX"] = errors
    result = hyperspectral.process_scene(
        {"sensor": "PRISMA", "product": "L2D", "source": source.name, "regions": ["VNIR"]},
        tmp_path / "out",
        base=tmp_path,
    )
    record = result["products"][0]
    with rasterio.open(record["path"]) as raster:
        assert raster.count == 3 and raster.width == raster.height == 2
        assert raster.transform == from_origin(500000, 5100030, 30, 30)
        np.testing.assert_allclose(
            raster.read(1), [[32768 / 65535, -9999], [32768 / 65535, 32768 / 65535]]
        )
        assert np.all(raster.read(3) == -9999)
    assert read_spectral_processing(verify_product(record)).bands[2].bad_band


def test_emit_refuses_missing_glt_and_categorical_calibration(tmp_path):
    source = _emit(tmp_path / "mineral.nc", reflectance=False)
    spec = {"sensor": "EMIT", "product": "L2B", "source": source.name}
    with pytest.raises(ValueError, match="categorical"):
        hyperspectral.process_scene(
            {**spec, "calibration": {"scale": 0.01}}, tmp_path / "bad_scale", base=tmp_path
        )
    with _h5().File(source, "a") as file:
        del file["location/glt_x"]
    with pytest.raises(ValueError, match="GLT"):
        hyperspectral.process_scene(spec, tmp_path / "no_glt", base=tmp_path)


def test_satellite_publication_moves_without_raw_access_and_detects_changed_payload(tmp_path):
    source = _emit(tmp_path / "mineral.nc", reflectance=False)
    result = hyperspectral.process_scene(
        {"sensor": "EMIT", "product": "L2B", "source": source.name}, tmp_path / "out", base=tmp_path
    )
    record = result["products"][0]
    moved = tmp_path / "moved"
    shutil.move(tmp_path / "out", moved)
    source.unlink()
    record.update(
        path=str(moved / Path(record["path"]).name),
        contract=str(moved / Path(record["contract"]).name),
    )
    verify_product(record)
    with rasterio.open(record["path"], "r+") as raster:
        raster.write(np.zeros((2, 3), dtype="int32"), 1)
    with pytest.raises(ValueError, match="identity changed"):
        verify_product(record)


def test_emit_combines_declared_cloud_flags_per_pixel_and_does_not_reject_a_cloudy_scene(tmp_path):
    source = _emit(tmp_path / "cloudy.nc")
    with _h5().File(source, "a") as file:
        mask = np.ones((2, 2, 2), dtype="uint8")
        mask[1, 0, :] = 0
        mask[0, 0, 0] = 0
        file["mask"] = mask
    spec = {
        "sensor": "EMIT",
        "product": "L2A",
        "source": source.name,
        "quality": {"source": source.name, "dataset": "mask"},
    }
    with pytest.raises(ValueError, match="explicit quality.bands"):
        hyperspectral.process_scene(spec, tmp_path / "undeclared", base=tmp_path)
    spec["quality"]["bands"] = [1, 2]
    result = hyperspectral.process_scene(spec, tmp_path / "out", base=tmp_path)
    with rasterio.open(result["products"][0]["path"]) as raster:
        values = raster.read(1, masked=True)
        assert values.count() == 1
        assert values[1, 1] == pytest.approx(0.17)


def test_declared_continuum_depth_uses_good_physical_bands_and_preserves_unknown(tmp_path):
    source = _emit(tmp_path / "feature.nc")
    with _h5().File(source, "a") as file:
        del file["reflectance"]
        file["reflectance"] = np.tile(np.array([0.2, 0.1, 0.2], dtype="float32"), (2, 2, 1))
        file["sensor_band_parameters/wavelengths"][...] = [2150, 2200, 2250]
        file["sensor_band_parameters/good_wavelengths"][...] = [1, 1, 1]
    spec = {
        "sensor": "EMIT",
        "product": "L2A",
        "source": source.name,
        "analysis": [
            {
                "name": "absorption_2200",
                "method": "continuum_band_depth",
                "left_um": 2.15,
                "center_um": 2.20,
                "right_um": 2.25,
                "max_distance_um": 0.01,
            }
        ],
    }
    result = hyperspectral.process_scene(spec, tmp_path / "out", base=tmp_path)
    feature = result["products"][-1]
    assert feature["quantity"] == "spectral_index"
    with rasterio.open(feature["path"]) as raster:
        np.testing.assert_allclose(raster.read(1), [[0.5, 0.5, -9999], [0.5, 0.5, -9999]])
    contract = verify_product(feature)
    assert contract.quality.decision_qualification == "diagnostic_only"
    assert any(
        "not a mineral identification" in limitation for limitation in contract.quality.limitations
    )
    with _h5().File(source, "a") as file:
        file["sensor_band_parameters/good_wavelengths"][...] = [1, 0, 1]
    with pytest.raises(ValueError, match="three good bands"):
        hyperspectral.process_scene(spec, tmp_path / "bad_band", base=tmp_path)


def test_emit_packed_band_mask_uses_msb_first_without_masking_other_bands(tmp_path):
    source = _emit(tmp_path / "bandmask.nc")
    with _h5().File(source, "a") as file:
        packed = np.zeros((2, 2, 1), dtype="uint8")
        packed[0, 0, 0] = 0b01000000
        file["band_mask"] = packed
    result = hyperspectral.process_scene(
        {
            "sensor": "EMIT",
            "product": "L2A",
            "source": source.name,
            "band_mask": {"source": source.name},
        },
        tmp_path / "out",
        base=tmp_path,
    )
    with rasterio.open(result["products"][0]["path"]) as raster:
        assert raster.read(1)[0, 0] == pytest.approx(0.11)
        assert raster.read(2)[0, 0] == -9999
        assert raster.read(2)[0, 1] == pytest.approx(0.15)


def test_coarser_supplied_grid_does_not_claim_nominal_sensor_resolution(tmp_path):
    source = _emit(tmp_path / "coarse.nc")
    with _h5().File(source, "a") as file:
        file.attrs["geotransform"] = [113.0, 0.01, 0.0, 48.0, 0.0, -0.01]
    result = hyperspectral.process_scene(
        {"sensor": "EMIT", "product": "L2A", "source": source.name}, tmp_path / "out", base=tmp_path
    )
    contract = verify_product(result["products"][0])
    band = read_spectral_processing(contract).bands[0]
    assert band.native_resolution_m == 60
    assert band.source_resolution_m is not None
    assert max(band.source_resolution_m) > 1000
    assert min(contract.spatial.native_resolution) > 1000


def test_emit_bounded_spectral_blocks_read_quality_once_per_window(tmp_path, monkeypatch):
    source = _emit(tmp_path / "batch.nc")
    reads = []
    original = hyperspectral._cube_block

    def capture(dataset, bands, rows, columns, *, band_axis):
        reads.append((dataset.name, bands.start, bands.stop))
        return original(dataset, bands, rows, columns, band_axis=band_axis)

    monkeypatch.setattr(hyperspectral, "_cube_block", capture)
    result = hyperspectral.process_scene(
        {
            "sensor": "EMIT",
            "product": "L2A",
            "source": source.name,
            "quality": {"source": source.name, "dataset": "quality"},
            "working_memory_mb": 1,
        },
        tmp_path / "out",
        base=tmp_path,
    )
    assert [row for row in reads if row[0] == "/reflectance"] == [("/reflectance", 0, 3)]
    assert [row for row in reads if row[0] == "/quality"] == [("/quality", 0, 1)]
    with rasterio.open(result["products"][0]["path"]) as raster:
        np.testing.assert_allclose(
            raster.read(1), [[0.11, -9999, -9999], [0.20, 0.17, -9999]], atol=1e-7
        )
    assert verify_product(result["products"][0]).provenance.parameters["working_memory_mb"] == 1


def test_emit_crop_shifts_provider_glt_indices_and_output_affine(tmp_path):
    source = _emit(tmp_path / "crop.nc")
    with _h5().File(source, "a") as file:
        file.attrs["spatial_ref"] = "EPSG:32649"
        file.attrs["geotransform"] = [100.0, 10.0, 0.0, 200.0, 0.0, -10.0]
    result = hyperspectral.process_scene(
        {
            "sensor": "EMIT",
            "product": "L2A",
            "source": source.name,
            "bounds": {"crs": "EPSG:32649", "coordinates": [110, 190, 120, 200]},
        },
        tmp_path / "out",
        base=tmp_path,
    )
    with rasterio.open(result["products"][0]["path"]) as raster:
        assert raster.shape == (1, 1)
        assert raster.transform == from_origin(110, 200, 10, 10)
        assert raster.read(1)[0, 0] == pytest.approx(0.14)
    assert verify_product(result["products"][0]).provenance.parameters["provider_grid_window"] == [
        1,
        0,
        1,
        1,
    ]


def test_discontinuous_glt_reads_bounded_row_chunks_and_keeps_exact_band_values(monkeypatch):
    from rasterio.windows import Window

    values = np.arange(4 * 100 * 3, dtype="float32").reshape(4, 100, 3)
    x, y = np.array([[1, 100], [0, 50]]), np.array([[1, 4], [0, 2]])
    spans = []
    original = hyperspectral._cube_block

    def capture(dataset, bands, rows, columns, *, band_axis):
        spans.append(columns.stop - columns.start)
        return original(dataset, bands, rows, columns, band_axis=band_axis)

    monkeypatch.setattr(hyperspectral, "_cube_block", capture)
    result = hyperspectral._glt_block(
        values, slice(0, 3), x, y, Window.from_slices((0, 2), (0, 2)), band_axis=2
    )
    np.testing.assert_array_equal(result[0, 0], values[0, 0])
    np.testing.assert_array_equal(result[0, 1], values[3, 99])
    np.testing.assert_array_equal(result[1, 1], values[1, 49])
    assert np.isnan(result[1, 0]).all()
    assert max(spans) <= 8


def test_emit_provider_time_and_version_are_preserved_and_conflicts_rejected(tmp_path):
    source = _emit(tmp_path / "dated.nc")
    with _h5().File(source, "a") as file:
        file.attrs["time_coverage_start"] = "2026-04-06T03:31:55+0000"
        file.attrs["product_version"] = "V001"
    spec = {"sensor": "EMIT", "product": "L2A", "source": source.name}
    result = hyperspectral.process_scene(spec, tmp_path / "out", base=tmp_path)
    declaration = read_spectral_processing(verify_product(result["products"][0]))
    assert declaration.acquisition_time == "2026-04-06T03:31:55+0000"
    assert declaration.processing_version == "001"
    for field, value in (("acquisition_time", "2025-01-01T00:00:00Z"), ("version", "002")):
        with pytest.raises(ValueError, match="conflicts"):
            hyperspectral.process_scene({**spec, field: value}, tmp_path / field, base=tmp_path)


@pytest.mark.parametrize("epsg", [32649, 32719])
def test_enmap_applies_cross_crs_polygon_aoi_and_explicit_qa_validity_mask(tmp_path, epsg):
    import geopandas as gpd
    from shapely.geometry import box

    source, quality, metadata = (
        tmp_path / name for name in ("science.tif", "quality.tif", "metadata.xml")
    )
    transform = from_origin(500000, 5100000, 30, 30)
    write_raster(source, values=np.full((4, 4), 100, dtype="int16"), crs=epsg, transform=transform)
    mask = np.full((4, 4), 255, dtype="uint8")
    mask[0, 1] = 0
    write_raster(
        quality, values=np.zeros((4, 4), dtype="uint8"), crs=epsg, transform=transform, mask=mask
    )
    metadata.write_text(
        "<root><bandCharacterisation><bandID><wavelengthCenterOfBand>650</wavelengthCenterOfBand><FWHMOfBand>10</FWHMOfBand><GainOfBand>0.001</GainOfBand><OffsetOfBand>0</OffsetOfBand></bandID></bandCharacterisation></root>"
    )
    polygon = box(500000, 5099940, 500060, 5100000).difference(
        box(500030, 5099940, 500060, 5099970)
    )
    aoi = gpd.GeoDataFrame({"geometry": [polygon]}, crs=epsg).to_crs(4326)  # ty: ignore[no-matching-overload]
    spec = {
        "sensor": "ENMAP",
        "product": "L2A",
        "source": source.name,
        "metadata": metadata.name,
        "quality": {"source": quality.name, "valid_values": [0]},
    }
    result = hyperspectral.process_scene(spec, tmp_path / "out", base=tmp_path, aoi=aoi)
    with rasterio.open(result["products"][0]["path"]) as raster:
        assert raster.crs.to_epsg() == epsg
        assert raster.read(1, masked=True).count() == 2
        assert raster.width < 4 and raster.height < 4


def _feature_emit(tmp_path):
    source = _emit(tmp_path / "features.nc")
    with _h5().File(source, "a") as file:
        for name in (
            "reflectance",
            "sensor_band_parameters/wavelengths",
            "sensor_band_parameters/fwhm",
            "sensor_band_parameters/good_wavelengths",
        ):
            del file[name]
        file["reflectance"] = np.tile(
            np.array([0.1, 0.2, 0.3, 0.2, 0.1, 0.2], dtype="float32"), (2, 2, 1)
        )
        file["sensor_band_parameters/wavelengths"] = [470, 550, 650, 2150, 2200, 2250]
        file["sensor_band_parameters/fwhm"] = [10] * 6
        file["sensor_band_parameters/good_wavelengths"] = [1] * 6
    uncertainty = tmp_path / "uncertainty.nc"
    with _h5().File(uncertainty, "w") as file:
        file["reflectance_uncertainty"] = np.full((2, 2, 6), 0.01, dtype="float32")
    return {
        "sensor": "EMIT",
        "product": "L2A",
        "source": source.name,
        "product_profile": "essentials",
        "uncertainty": {"source": uncertainty.name},
        "quality": {"source": source.name, "dataset": "quality"},
    }


@pytest.mark.parametrize("feature_only", [False, True])
def test_essentials_reads_only_needed_bands_and_keeps_portable_minimal_dependencies(
    tmp_path, monkeypatch, feature_only
):
    spec = _feature_emit(tmp_path)
    if feature_only:
        spec["analysis"] = [
            {
                "name": "absorption",
                "method": "continuum_band_depth",
                "left_um": 2.15,
                "center_um": 2.2,
                "right_um": 2.25,
                "max_distance_um": 0.01,
            }
        ]
        spec["products"] = ["absorption"]
    reads = []
    original = hyperspectral._cube_block

    def capture(dataset, bands, rows, columns, *, band_axis):
        if dataset.name == "/reflectance":
            reads.append((bands.start, bands.stop))
        return original(dataset, bands, rows, columns, band_axis=band_axis)

    monkeypatch.setattr(hyperspectral, "_cube_block", capture)
    output = tmp_path / "out"
    result = hyperspectral.process_scene(spec, output, base=tmp_path)
    assert reads == [(3, 6)] if feature_only else reads == [(0, 3)]
    assert [record["name"] for record in result["products"]] == [
        "absorption" if feature_only else "EMIT_visible_context"
    ]
    for path in output.rglob("*.tif"):
        with rasterio.open(path) as raster:
            assert raster.count <= 3
    record = result["products"][0]
    declaration = verify_product(record)
    assert any(
        asset.path and "dependencies/EMIT_reflectance_uncertainty.tif" in asset.path
        for asset in declaration.provenance.payloads
    )
    with rasterio.open(record["path"]) as raster:
        assert raster.read(1)[0, 0] == pytest.approx(0.5 if feature_only else 0.3)
    moved = tmp_path / "moved"
    shutil.move(output, moved)
    relocated = {
        **record,
        "path": str(moved / Path(record["path"]).name),
        "contract": str(moved / Path(record["contract"]).name),
    }
    verify_product(relocated)


def test_no_overlap_is_a_scene_outcome_but_unknown_products_are_configuration_errors(tmp_path):
    import geopandas as gpd
    from shapely.geometry import box

    from mining_pipeline.core.remote_sensing.satellite_common import NoUsableData

    spec = _feature_emit(tmp_path)
    outside = gpd.GeoDataFrame({"geometry": [box(0, 0, 1, 1)]}, crs=4326)  # ty: ignore[no-matching-overload]
    with pytest.raises(NoUsableData, match="overlap"):
        hyperspectral.process_scene(spec, tmp_path / "outside", base=tmp_path, aoi=outside)
    with pytest.raises(ValueError, match="unknown or repeated") as error:
        hyperspectral.process_scene(
            {**spec, "products": ["ore_grade"]}, tmp_path / "bad", base=tmp_path
        )
    assert not isinstance(error.value, NoUsableData)


def test_declared_native_dataset_aliases_keep_semantic_product_selection_and_uncertainty(tmp_path):
    spec = _feature_emit(tmp_path)
    with _h5().File(tmp_path / spec["source"], "a") as file:
        file.move("reflectance", "provider_reflectance")
    with _h5().File(tmp_path / spec["uncertainty"]["source"], "a") as file:
        file.move("reflectance_uncertainty", "provider_error")
    spec.update(products=["EMIT_reflectance"], datasets={"reflectance": "provider_reflectance"})
    spec["uncertainty"]["dataset"] = "provider_error"
    result = hyperspectral.process_scene(spec, tmp_path / "out", base=tmp_path)
    assert {record["name"] for record in result["products"]} == {
        "EMIT_reflectance",
        "EMIT_reflectance_uncertainty",
    }
    science = next(record for record in result["products"] if record["name"] == "EMIT_reflectance")
    contract = verify_product(science)
    assert contract.quantities[0].uncertainty.field == "EMIT_reflectance_uncertainty.tif"
    assert (
        read_spectral_processing(contract)
        .bands[0]
        .source_record_locator.startswith("provider_reflectance[")
    )
