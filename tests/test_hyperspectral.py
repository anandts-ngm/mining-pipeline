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
from tests.helpers.emit import emit_scene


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
def test_emit_applies_cross_crs_polygon_aoi_and_declared_quality_flags(tmp_path, epsg):
    import geopandas as gpd
    from shapely.geometry import box

    spec = emit_scene(
        tmp_path / "science.nc",
        epsg=epsg,
        origin=(500000, 5100000),
        shape=(4, 4),
        flagged=((0, 1),),
    )
    polygon = box(500000, 5099940, 500060, 5100000).difference(
        box(500030, 5099940, 500060, 5099970)
    )
    aoi = gpd.GeoDataFrame({"geometry": [polygon]}, crs=epsg).to_crs(4326)  # ty: ignore[no-matching-overload]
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


def _dated(path, *, day="2026-01-01", line="emit20260101t000000_o00001_s000", wavelengths=None):
    with _h5().File(path, "a") as file:
        file.attrs["time_coverage_start"] = f"{day}T00:00:00+0000"
        file.attrs["flight_line"] = line
        file.attrs["product_version"] = "V001"
        if wavelengths is not None:
            del file["sensor_band_parameters/wavelengths"]
            file["sensor_band_parameters/wavelengths"] = wavelengths
    return path


def test_emit_companion_files_must_come_from_the_reflectance_acquisition(tmp_path):
    """SAT-09: masks and uncertainties of another flight of the same detector shape were bound
    to the reflectance by shape alone. A companion that names another date, flight line, grid or
    band order is refused; the exact counterpart is accepted, and a companion that names no
    identity is accepted with the missing identifiers recorded as not verified."""

    source = _dated(_emit(tmp_path / "rfl.nc"))
    twin = _dated(_emit(tmp_path / "twin.nc"))
    companions: dict[str, dict[str, str]] = {
        "quality": {"source": twin.name, "dataset": "quality"},
        "uncertainty": {"source": twin.name},
    }
    spec = {"sensor": "EMIT", "product": "L2A", "source": source.name, "tile_size": 2}
    spec.update(companions)
    with _h5().File(twin, "a") as file:
        file["reflectance_uncertainty"] = np.full((2, 2, 3), 0.02, dtype="float32")
    accepted = hyperspectral.process_scene(spec, tmp_path / "same", base=tmp_path)
    record = {row["role"]: row for row in accepted["facts"]["companions"]}
    assert set(record) == {"quality", "uncertainty"}
    assert "flight_line" in record["uncertainty"]["verified"]
    assert "wavelengths" in record["uncertainty"]["verified"]
    for change, value in (
        ("day", "2026-03-01"),
        ("line", "emit20260301t000000_o00002_s000"),
        ("wavelengths", [2200.0, 650.0, 2400.0]),
    ):
        other = tmp_path / f"other_{change}.nc"
        _dated(_emit(other), **{change: value})
        with _h5().File(other, "a") as file:
            file["reflectance_uncertainty"] = np.full((2, 2, 3), 0.02, dtype="float32")
        # A mask has no spectral bands: only a spectral companion is held to the band order.
        for role in ("uncertainty",) if change == "wavelengths" else ("quality", "uncertainty"):
            trial = {**spec, role: {**companions[role], "source": other.name}}
            with pytest.raises(ValueError, match="another acquisition|band order"):
                hyperspectral.process_scene(trial, tmp_path / f"{change}_{role}", base=tmp_path)
    shifted = _dated(_emit(tmp_path / "shifted.nc"))
    with _h5().File(shifted, "a") as file:
        file.attrs["geotransform"] = [104.0, 0.0005, 0.0, 44.0, 0.0, -0.0005]
    with pytest.raises(ValueError, match="another acquisition"):
        hyperspectral.process_scene(
            {**spec, "quality": {"source": shifted.name, "dataset": "quality"}},
            tmp_path / "shifted",
            base=tmp_path,
        )
    bare = tmp_path / "bare.nc"
    with _h5().File(bare, "w") as file:
        file["reflectance_uncertainty"] = np.full((2, 2, 3), 0.02, dtype="float32")
    result = hyperspectral.process_scene(
        {**spec, "uncertainty": {"source": bare.name}}, tmp_path / "bare", base=tmp_path
    )
    unverified = {row["role"]: row for row in result["facts"]["companions"]}["uncertainty"]
    assert {"flight_line", "time_coverage_start"} <= set(unverified["unverified"])
    assert not unverified["verified"]


def test_emit_quality_bands_must_name_flags_in_the_mask_legend(tmp_path):
    """SAT-09: a declared quality band that the mask's own legend names as a continuous
    quantity (aerosol depth, water vapour) is not a flag and cannot screen pixels."""

    source = _dated(_emit(tmp_path / "rfl.nc"))
    mask = _dated(_emit(tmp_path / "mask.nc", reflectance=False))
    with _h5().File(mask, "a") as file:
        file["mask"] = np.zeros((2, 2, 3), dtype="float32")
        file["sensor_band_parameters/mask_bands"] = np.array(
            [b"Cloud flag", b"AOD550", b"Aggregate Flag"]
        )
    spec = {
        "sensor": "EMIT",
        "product": "L2A",
        "source": source.name,
        "quality": {"source": mask.name, "dataset": "mask", "bands": [1, 3]},
        "tile_size": 2,
    }
    hyperspectral.process_scene(spec, tmp_path / "flags", base=tmp_path)
    with pytest.raises(ValueError, match="AOD550"):
        hyperspectral.process_scene(
            {**spec, "quality": {**spec["quality"], "bands": [1, 2]}},
            tmp_path / "aerosol",
            base=tmp_path,
        )
