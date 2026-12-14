"""Physical calibration and pixel QA survive native thermal product normalization."""

from __future__ import annotations

import h5py
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.core.remote_sensing import satellite_common, thermal
from mining_pipeline.core.remote_sensing.spectral_contract import read_spectral_processing
from tests.helpers.rasters import write_raster


def _tif(path, values, *, spacing=70, **kwargs):
    return write_raster(
        path,
        np.asarray(values),
        crs=32649,
        transform=from_origin(683000, 5454000, spacing, spacing),
        **kwargs,
    )


def _products(result):
    return {item["name"]: item for item in result["products"]}


def _values(record):
    with rasterio.open(record["path"]) as dataset:
        return dataset.read(1)


def test_ged_native_hdf_preserves_climatology_scaling_dispersion_and_window_bound(
    tmp_path, monkeypatch
):
    source = tmp_path / "AG100.v003.50.113.0001.h5"
    with h5py.File(source, "w") as handle:
        handle.attrs.update(ShortName="AG100", VersionID="003")
        mean = np.full((5, 4, 4), 950, dtype="int16")
        mean[0, 1, 0] = -9999
        handle["Emissivity/Mean"] = mean
        handle["Emissivity/SDev"] = np.full((5, 4, 4), 150, dtype="int16")
        handle["Temperature/Mean"] = np.full((4, 4), 30000, dtype="int32")
        handle["Temperature/SDev"] = np.full((4, 4), 500, dtype="int16")
        count = np.full((4, 4), 4, dtype="int16")
        count[0, 1] = 2
        handle["Observations/Number"] = count
        handle["Geolocation/Latitude"] = np.broadcast_to(
            49.9995 - np.arange(4)[:, None] * 0.001, (4, 4)
        )
        handle["Geolocation/Longitude"] = np.broadcast_to(
            113.0005 + np.arange(4)[None, :] * 0.001, (4, 4)
        )
    reads = []
    original = thermal._Asset.read

    def observe(self, window, *, fill):
        reads.append(window)
        return original(self, window, fill=fill)

    monkeypatch.setattr(thermal._Asset, "read", observe)
    spec = {"sensor": "ASTER_GED", "product": "AG100V003", "source": source.name, "tile_size": 2}
    result = thermal.process_scene(spec, tmp_path / "out", base=tmp_path)
    products = _products(result)
    assert set(thermal.source_paths(spec, base=tmp_path)) == {source}
    assert all(window.width <= 2 and window.height <= 2 for window in reads)
    assert _values(products["emissivity_10"])[0, 0] == pytest.approx(0.95)
    assert np.isnan(_values(products["emissivity_10"])[0, 1])
    assert np.isnan(_values(products["uncertainty_emissivity_10"])[1, 0])
    assert _values(products["uncertainty_emissivity_11"])[0, 0] == pytest.approx(0.015)
    assert _values(products["temperature"])[0, 0] == pytest.approx(300)
    assert _values(products["uncertainty_temperature"])[0, 0] == pytest.approx(5)
    assert _values(products["observations"])[0, 1] == 2
    contract = satellite_common.verify_product(products["emissivity_10"])
    assert contract.quantities[0].uncertainty.kind == "standard_deviation"
    assert contract.provenance.parameters["temporal_extent"] == ["2000-01-01", "2008-12-31"]
    assert read_spectral_processing(contract).bands[0].native_resolution_m == 100
    assert not any("quartz" in name.lower() for name in products)


def test_archived_ast05_native_planes_mask_each_band_and_preserve_flag_bits(tmp_path):
    source = tmp_path / "scene"
    for number in range(10, 15):
        _tif(
            source / f"AST_05_00408032025022445_SRE_TIR_B{number}.tif",
            np.full((2, 3), 950, dtype="uint16"),
            spacing=90,
        )
    _tif(
        source / "AST_05_00408032025022445_SRE_TIR_QA_DataPlane.tif",
        [[0, 0, 128], [0, 0, 0]],
        spacing=90,
        dtype="uint8",
    )
    qa2 = np.zeros((2, 3), dtype="uint32")
    qa2[0, 1] = 4 << (8 + 3 * 2)
    qa2[1, 0] = 2**31 + 1
    _tif(source / "AST_05_00408032025022445_SRE_TIR_QA_DataPlane2.tif", qa2, spacing=90)
    spec = {
        "sensor": "ASTER",
        "product": "AST05",
        "version": "004",
        "acquisition_time": "2025-08-03T02:24:45Z",
        "source": "scene",
    }
    products = _products(thermal.process_scene(spec, tmp_path / "out", base=tmp_path))
    assert _values(products["emissivity_10"])[0, 1] == pytest.approx(0.95)
    assert np.isnan(_values(products["emissivity_12"])[0, 1])
    assert all(np.isnan(_values(products[f"emissivity_{n}"])[0, 2]) for n in range(10, 15))
    assert _values(products["quality2"])[1, 0] == 2**31 + 1
    contract = satellite_common.verify_product(products["emissivity_10"])
    assert contract.quantities[0].uncertainty.kind == "unrecorded"
    assert len(thermal.source_paths(spec, base=tmp_path)) == 7


def _eco(tmp_path, *, physical=False):
    spec = {
        "sensor": "ECOSTRESS",
        "product": "ECO_L2T_LSTE",
        "version": "003",
        "acquisition_time": "2025-06-03T12:00:00Z",
        "active_bands": [2, 4, 5],
        "encoding": "physical" if physical else "packed",
        "assets": {},
    }
    values = {
        "temperature": 300 if physical else 15000,
        "uncertainty_temperature": 1 if physical else 25,
        "emissivity_2": 0.99 if physical else 250,
        "uncertainty_emissivity_2": 0.01 if physical else 100,
        "quality": 0,
        "cloud": 0,
    }
    for key, value in values.items():
        data = np.full((2, 3), value, dtype="float32" if physical else "uint16")
        if key == "cloud":
            data[0, 1] = 1
        if key == "quality":
            data[0, 2] = 1
        _tif(tmp_path / f"{key}.tif", data)
        spec["assets"][key] = {"path": f"{key}.tif"}
    return spec


@pytest.mark.parametrize("physical", [False, True])
def test_ecostress_packed_and_physical_products_have_identical_units_and_cloud_qa(
    tmp_path, physical
):
    spec = _eco(tmp_path, physical=physical)
    products = _products(thermal.process_scene(spec, tmp_path / "out", base=tmp_path))
    assert _values(products["emissivity_2"])[0, 0] == pytest.approx(0.99)
    assert _values(products["temperature"])[0, 0] == pytest.approx(300)
    assert _values(products["uncertainty_temperature"])[0, 0] == pytest.approx(1)
    assert np.isnan(_values(products["emissivity_2"])[0, 1:]).all()
    assert _values(products["cloud"])[0, 1] == 1
    contract = satellite_common.verify_product(products["emissivity_2"])
    assert contract.quantities[0].uncertainty.kind == "reported"
    assert read_spectral_processing(contract).bands[0].wavelength_center_um == 8.78
    assert contract.spatial.native_resolution == (70.0, 70.0)
    assert products["temperature"]["evidence_role"] == "thermal_context"


@pytest.mark.parametrize(
    "defect,match",
    [
        ("encoding", "encoding"),
        ("cloud", "separate cloud"),
        ("version", "version"),
        ("inactive", "inactive"),
        ("wrong_units", "temperature cannot"),
        ("source_scale", "metadata scale"),
        ("source_version", "version metadata"),
        ("misaligned", "align exactly"),
    ],
)
def test_thermal_refuses_unestablished_or_conflicting_physical_inputs(tmp_path, defect, match):
    spec = _eco(tmp_path)
    if defect == "encoding":
        spec.pop("encoding")
    elif defect == "cloud":
        spec["assets"].pop("cloud")
    elif defect == "version":
        spec["version"] = "009"
    elif defect == "inactive":
        spec["acquisition_time"] = "2021-06-01T10:00:00Z"
        spec["active_bands"] = [1, 2, 3, 4, 5]
    else:
        path = tmp_path / "emissivity_2.tif"
        if defect == "misaligned":
            _tif(path, np.full((2, 3), 250, dtype="uint16"), spacing=140)
        else:
            with rasterio.open(path, "r+") as raster:
                if defect == "wrong_units":
                    raster.set_band_unit(1, "K")
                elif defect == "source_scale":
                    raster.scales = (0.001,)
                else:
                    raster.update_tags(version="002")
    with pytest.raises(ValueError, match=match):
        thermal.process_scene(spec, tmp_path / "out", base=tmp_path)


def test_ecostress_native_gridded_hdf_reads_named_datasets_with_declared_georeference(tmp_path):
    source = tmp_path / "native.h5"
    with h5py.File(source, "w") as handle:
        handle["HDFEOS/GRIDS/ECO_L2G_LSTE/Data Fields/LST"] = np.full((2, 3), 15000, dtype="uint16")
        handle["HDFEOS/GRIDS/ECO_L2G_LSTE/Data Fields/Emis2"] = np.full((2, 3), 250, dtype="uint8")
        handle["HDFEOS/GRIDS/ECO_L2G_LSTE/Data Fields/QC"] = np.zeros((2, 3), dtype="uint16")
        handle["HDFEOS/GRIDS/ECO_L2G_LSTE/Data Fields/cloud_mask"] = np.zeros((2, 3), dtype="uint8")
    spec = {
        "product": "ECO_L2G_LSTE",
        "version": "002",
        "source": "native.h5",
        "active_bands": [2, 4, 5],
        "encoding": "packed",
        "acquisition_time": "2021-06-01T10:00:00Z",
        "grid": {
            "crs": "EPSG:32649",
            "transform": [70, 0, 683000, 0, -70, 5454000],
            "basis": "Synthetic provider grid metadata",
        },
    }
    products = _products(thermal.process_scene(spec, tmp_path / "out", base=tmp_path))
    assert _values(products["emissivity_2"])[0, 0] == pytest.approx(0.99)
    assert _values(products["temperature"])[0, 0] == pytest.approx(300)


def test_coarser_supplied_grid_does_not_become_nominal_sensor_resolution(tmp_path):
    spec = _eco(tmp_path)
    for key in spec["assets"]:
        path = tmp_path / f"{key}.tif"
        with rasterio.open(path, "r+") as dataset:
            dataset.transform = from_origin(683000, 5454000, 140, 140)
    products = _products(thermal.process_scene(spec, tmp_path / "out", base=tmp_path))
    contract = satellite_common.verify_product(products["emissivity_2"])
    band = read_spectral_processing(contract).bands[0]
    assert band.native_resolution_m == 70
    assert band.source_resolution_m == (140.0, 140.0)
    assert contract.spatial.native_resolution == (140.0, 140.0)


def test_missing_uncertainty_is_not_zero_error_and_does_not_erase_valid_measurements(tmp_path):
    spec = _eco(tmp_path)
    _tif(tmp_path / "uncertainty_emissivity_2.tif", np.zeros((2, 3), dtype="uint16"))
    result = thermal.process_scene(spec, tmp_path / "out", base=tmp_path)
    products = _products(result)
    assert "uncertainty_emissivity_2" not in products
    assert _values(products["emissivity_2"])[0, 0] == pytest.approx(0.99)
    contract = satellite_common.verify_product(products["emissivity_2"])
    assert contract.quantities[0].uncertainty.kind == "unrecorded"
    assert any("no valid provider uncertainty" in item for item in result["limitations"])


def test_ged_georeference_tolerates_native_float32_coordinate_quantization(tmp_path):
    path = tmp_path / "coordinates.h5"
    n = 1200
    with h5py.File(path, "w") as handle:
        handle["Geolocation/Latitude"] = np.broadcast_to(
            (49.999583333 - np.arange(n)[:, None] / n).astype("float32"), (n, n)
        )
        handle["Geolocation/Longitude"] = np.broadcast_to(
            (113.000416667 + np.arange(n)[None, :] / n).astype("float32"), (n, n)
        )
        grid = thermal._ged_grid(handle)
    assert grid is not None
    assert grid[1].a == pytest.approx(1 / 1200, abs=1e-8)
    assert grid[1].e == pytest.approx(-1 / 1200, abs=1e-8)


def test_ecostress_native_crop_preserves_hdf_scalar_calibration_and_source_pixel_identity(tmp_path):
    source = tmp_path / "cropped-native.h5"
    prefix = "HDFEOS/GRIDS/ECO_L2G_LSTE_70m/Data Fields/"
    with h5py.File(source, "w") as handle:
        for name, value, dtype, scale, offset, unit in (
            ("LST", 15000, "uint16", 0.02, 0.0, b"K"),
            ("Emis2", 250, "uint8", 0.002, 0.49, b"n/a"),
        ):
            dataset = handle.create_dataset(prefix + name, data=np.full((4, 5), value, dtype=dtype))
            dataset.attrs["scale_factor"] = np.array([scale])
            dataset.attrs["add_offset"] = np.array([offset])
            dataset.attrs["units"] = np.array([unit])
            dataset.attrs["_FillValue"] = np.array([0], dtype=dtype)
        handle[prefix + "QC"] = np.zeros((4, 5), dtype="uint16")
        cloud = np.zeros((4, 5), dtype="uint8")
        cloud[2, 2] = 1
        handle[prefix + "cloud_mask"] = cloud
    spec = {
        "sensor": "ECOSTRESS",
        "product": "ECO_L2G_LSTE",
        "version": "003",
        "source": source.name,
        "active_bands": [2],
        "encoding": "packed",
        "acquisition_time": "2026-09-12T16:18:22Z",
        "grid": {
            "crs": "EPSG:32649",
            "transform": [70, 0, 683000, 0, -70, 5454000],
            "basis": "Analytical provider grid",
        },
        "bounds": {"crs": "EPSG:32649", "coordinates": [683070, 5453790, 683210, 5453930]},
        "tile_size": 1,
    }
    products = _products(thermal.process_scene(spec, tmp_path / "out", base=tmp_path))
    with rasterio.open(products["emissivity_2"]["path"]) as dataset:
        assert dataset.shape == (2, 2)
        assert dataset.transform == from_origin(683070, 5453930, 70, 70)
        assert dataset.read(1)[0, 0] == pytest.approx(0.99)
        assert np.isnan(dataset.read(1)[1, 1])
    assert _values(products["temperature"])[0, 0] == pytest.approx(300.0)
    contract = satellite_common.verify_product(products["emissivity_2"])
    assert contract.provenance.parameters["source_window"] == [1, 1, 2, 2]
    assert contract.provenance.parameters["source_grid"]["width"] == 5
    spec["bounds"]["coordinates"] = [0, 0, 1, 1]
    with pytest.raises(ValueError, match="do not overlap"):
        thermal.process_scene(spec, tmp_path / "outside", base=tmp_path)


def test_thermal_essentials_excludes_temperature_reads_and_keeps_emissivity_uncertainty(
    tmp_path, monkeypatch
):
    spec = _eco(tmp_path)
    spec["product_profile"] = "essentials"
    reads = []
    original = thermal._Asset.read

    def capture(self, window, *, fill):
        reads.append(self.path.stem)
        return original(self, window, fill=fill)

    monkeypatch.setattr(thermal._Asset, "read", capture)
    result = thermal.process_scene(spec, tmp_path / "out", base=tmp_path)
    assert set(_products(result)) == {"emissivity_2", "uncertainty_emissivity_2"}
    assert "temperature" not in reads and "uncertainty_temperature" not in reads
    assert "quality" in reads and "cloud" in reads
    assert (
        satellite_common.verify_product(_products(result)["emissivity_2"])
        .quantities[0]
        .uncertainty.field
        == "uncertainty_emissivity_2.tif"
    )


def test_thermal_polygon_mask_and_empty_scene_outcomes_are_separate_from_bad_metadata(tmp_path):
    import geopandas as gpd
    from shapely.geometry import box

    spec = _eco(tmp_path)
    spec["products"] = ["temperature"]
    polygon = box(683000, 5453860, 683140, 5454000).difference(
        box(683070, 5453860, 683140, 5453930)
    )
    aoi = gpd.GeoDataFrame({"geometry": [polygon]}, crs=32649)  # ty: ignore[no-matching-overload]
    result = thermal.process_scene(spec, tmp_path / "cropped", base=tmp_path, aoi=aoi)
    assert set(_products(result)) == {"temperature", "uncertainty_temperature"}
    with rasterio.open(_products(result)["temperature"]["path"]) as raster:
        assert raster.shape == (2, 2)
        assert raster.read(1, masked=True).count() == 2
    with rasterio.open(tmp_path / "cloud.tif", "r+") as raster:
        raster.write(np.ones((2, 3), dtype="uint16"), 1)
    with pytest.raises(satellite_common.NoUsableData):
        thermal.process_scene(spec, tmp_path / "cloudy", base=tmp_path, aoi=aoi)
    with pytest.raises(ValueError, match="encoding") as error:
        thermal.process_scene({**spec, "encoding": "bad"}, tmp_path / "invalid", base=tmp_path)
    assert not isinstance(error.value, satellite_common.NoUsableData)


def test_a_native_hdf5_reader_names_the_missing_satellite_extra(monkeypatch):
    import sys

    from mining_pipeline.core.remote_sensing import satellite_common

    monkeypatch.setitem(sys.modules, "h5py", None)
    with pytest.raises(ValueError, match="satellite extra"):
        satellite_common.h5py_module("Native thermal HDF5")


@pytest.mark.parametrize(
    ("day", "mode", "bands"),
    [
        ("2019-05-14", None, {1, 2, 3, 4, 5}),
        ("2019-05-15", None, {2, 4, 5}),
        ("2023-04-27", None, {2, 4, 5}),
        ("2023-04-28", None, {2, 4, 5}),
        ("2023-05-17", None, {2, 4, 5}),
        ("2023-05-01", "three", {2, 4, 5}),
        ("2023-05-01", "five", {1, 2, 3, 4, 5}),
        ("2023-05-18", None, {1, 2, 3, 4, 5}),
        ("2026-09-01", None, {1, 2, 3, 4, 5}),
    ],
)
def test_ecostress_bands_1_and_3_in_the_mixed_mode_weeks_need_the_granules_mode(day, mode, bands):
    """SAT-12: from 28 April to 17 May 2023 ECOSTRESS acquired in three- and five-band modes
    (JPL mission page, Table 2), so the date alone does not say whether bands 1 and 3 were
    measured; only a declared mode read from the granule does."""

    from datetime import date

    acquired = date.fromisoformat(day)
    assert thermal.ecostress_acquired_bands(acquired, mode) == bands
    assert thermal.ecostress_band_mode(acquired) == (
        "mixed"
        if "2023-04-28" <= day <= "2023-05-17"
        else "three"
        if bands == {2, 4, 5}
        else "five"
    )


def test_ecostress_declared_band_mode_needs_a_basis_and_agrees_with_the_date(tmp_path):
    spec = _eco(tmp_path)
    spec["acquisition_time"] = "2023-05-01T10:00:00Z"
    spec["active_bands"] = [1, 2, 3, 4, 5]
    with pytest.raises(ValueError, match="inactive"):
        thermal.process_scene(spec, tmp_path / "undeclared", base=tmp_path)
    with pytest.raises(ValueError, match="band_mode_basis"):
        thermal.process_scene({**spec, "band_mode": "five"}, tmp_path / "bare", base=tmp_path)
    declared = {**spec, "band_mode": "five", "band_mode_basis": "granule metadata"}
    products = _products(thermal.process_scene(declared, tmp_path / "five", base=tmp_path))
    parameters = satellite_common.verify_product(products["emissivity_2"]).provenance.parameters
    assert parameters["band_mode"] == {"mode": "five", "basis": "granule metadata"}
    late = {**declared, "acquisition_time": "2021-06-01T10:00:00Z"}
    with pytest.raises(ValueError, match="three-band"):
        thermal.process_scene(late, tmp_path / "late", base=tmp_path)
