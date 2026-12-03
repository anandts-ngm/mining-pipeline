from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
from shapely.geometry import box

from mining_pipeline.core.remote_sensing import aster_contracts, aster_spectral
from tests.helpers.rasters import write_raster as _write_test_raster


def test_scene_radiometry_and_tir_proxy_have_independent_analytical_values() -> None:
    metadata = {
        "INCL2": "0.5",
        "OFFSET2": "-0.5",
        "SOLARDIRECTION": "100,90",
        "CALENDARDATE": "2003-01-04",
    }
    radiance = aster_spectral.calibrate(np.array([0, 1, 21, 255]), "2", metadata)
    np.testing.assert_allclose(radiance[2], 10.0)
    assert np.isnan(radiance[[0, 1, 3]]).all()
    expected = 10 * np.pi * 0.98328**2 / 1549
    assert aster_spectral.toa_reflectance(radiance, "2", metadata)[2] == pytest.approx(
        expected, rel=1e-6
    )
    values = {
        band: np.array([[value]], dtype="float32")
        for band, value in {
            "1": 0.1,
            "2": 0.2,
            "10": 2.0,
            "11": 6.0,
            "12": 3.0,
            "13": 4.0,
            "14": 2.0,
        }.items()
    }
    indices = aster_spectral.spectral_indices(values)
    assert indices["VNIR_Ferric_Proxy"][0][0, 0] == pytest.approx(2.0)
    assert indices["TIR_Quartz_Index"][0][0, 0] == pytest.approx(6.0)
    assert not any(name.startswith("SWIR") for name in indices)


def test_aster_calibration_masks_saturation_and_applies_actual_offset():
    meta = {
        "INCL1": ".676",
        "OFFSET1": "-.676",
        "SOLARDIRECTION": "160, 40",
        "CALENDARDATE": "2002-09-27",
    }
    dn = np.array([0, 1, 2, 101, 254, 255], dtype=float)
    radiance = aster_spectral.calibrate(dn, "1", meta)
    assert np.isnan(radiance[[0, 1, 5]]).all()
    np.testing.assert_allclose(radiance[[2, 3, 4]], [0.676, 67.6, 171.028], rtol=1e-6)
    reflectance = aster_spectral.toa_reflectance(radiance, "1", meta)
    assert 0.17 < reflectance[3] < 0.19
    meta["INCL10"], meta["OFFSET10"] = ".006882", "-.006882"
    thermal = aster_spectral.calibrate(np.array([1, 101, 4094, 4095]), "10", meta)
    assert thermal[1] == pytest.approx(0.6882)
    assert np.isnan(thermal[-1])


def test_spectral_absorption_and_tir_curvature_are_not_raw_dn_ratios():
    bands = {str(i): np.full((2, 2), 0.4) for i in range(1, 15)}
    bands["3N"] = bands["3"]
    bands["6"] = np.full((2, 2), 0.2)
    bands["11"] = np.full((2, 2), 0.8)
    indices = aster_spectral.spectral_indices(bands)
    assert np.all(indices["SWIR_AlOH_Proxy"][0] == 2)
    np.testing.assert_allclose(indices["TIR_Quartz_Index"][0], 4)


def test_ninomiya_indices_rise_on_their_own_absorption():
    flat = {str(i): np.full((1, 1), 0.4) for i in range(1, 15)}
    flat["3N"] = flat["3"]
    names = ("SWIR_Alunite_Index", "SWIR_Kaolinite_Index", "SWIR_Calcite_Index")
    baseline = aster_spectral.spectral_indices(flat, products=names)
    # A flat spectrum gives 1 for every index.
    assert all(baseline[name][0][0, 0] == pytest.approx(1.0) for name in names)
    # Alunite absorbs at 2.17 um (band 5), kaolinite at 2.165/2.205 um (bands 5 and 6) and
    # calcite at 2.33 um (band 8); each index rises on its own absorption.
    for name, absorbing in (
        ("SWIR_Alunite_Index", ("5",)),
        ("SWIR_Kaolinite_Index", ("5", "6")),
        ("SWIR_Calcite_Index", ("8",)),
    ):
        dipped = dict(flat, **{band: np.full((1, 1), 0.3) for band in absorbing})
        value = aster_spectral.spectral_indices(dipped, products=(name,))[name][0][0, 0]
        assert value > 1.2, name


def test_support_adapter_preserves_method_outputs_and_detects_stale_cache(
    tmp_path: Path, monkeypatch
) -> None:
    import json

    from rasterio.transform import from_origin

    from mining_pipeline.core.remote_sensing import aster_support

    source = tmp_path / "scene.hdf"
    source.write_bytes(b"fixture observation")
    aoi = gpd.GeoDataFrame(geometry=[box(300000, 5100000 - 180, 300180, 5100000)], crs="EPSG:32647")  # ty: ignore[no-matching-overload]
    calls = []

    def process(hdf, output, geometry, **kwargs):
        calls.append(kwargs)
        raster = output / "TIR_Quartz_Index.tif"
        _write_test_raster(
            raster,
            height=2,
            width=2,
            count=1,
            dtype="float32",
            crs="EPSG:32647",
            transform=from_origin(300000, 5100000, 90, 90),
            nodata=-9999,
            values=np.full((2, 2), 6, dtype="float32"),
            indexes=1,
        )
        frame = gpd.GeoDataFrame(
            {
                "area_ha": [3.24],
                "interpretation": ["Synthetic spectral hypothesis"],
                "evidence_family": ["remote_sensing"],
                "alteration_id": ["ALT-001"],
            },
            geometry=[geometry],
            crs="EPSG:32647",
        )  # ty: ignore[no-matching-overload]
        return (
            [{"path": str(raster), "name": "TIR Quartz Index", "units": "ratio", "pixel_m": 90.0}],
            frame,
            {
                "canonical_source_manifest": "fixture-only",
                "swir_available": False,
                "statistics": [],
                "calibration": {"10": {"slope": 0.1, "offset": -0.1}},
            },
        )

    monkeypatch.setattr(aster_spectral, "process_scene", process)
    monkeypatch.setattr(aster_contracts, "verify_scientific_contracts", lambda *args: None)
    output = tmp_path / "support"
    first = aster_support.process_support_scene(
        source,
        output,
        aoi,
        target_epsg=32647,
        data_prefix="Test",
        source_run_id="raw",
        processing_run_id="one",
    )
    assert first.n_targets == 1 and not first.cache_reused
    metadata = json.loads(first.record_path.read_text(encoding="utf-8"))
    assert not metadata["scene"]["swir_available"]
    assert metadata["products"][0]["pixel_m"] == 90
    assert not Path(metadata["products"][0]["path"]).is_absolute()
    assert (
        gpd.read_file(first.polygon_file, layer="aster_high_alteration_support").crs.to_epsg()
        == 32647
    )
    assert aster_support.process_support_scene(
        source,
        output,
        aoi,
        target_epsg=32647,
        data_prefix="Test",
        source_run_id="raw",
        processing_run_id="two",
    ).cache_reused
    assert len(calls) == 1
    first.raster_outputs[0].write_bytes(b"corrupt payload")
    assert not aster_support.process_support_scene(
        source,
        output,
        aoi,
        target_epsg=32647,
        data_prefix="Test",
        source_run_id="raw",
        processing_run_id="three",
    ).cache_reused
    assert len(calls) == 2


def test_support_adapter_refuses_unknown_or_nonmetre_analysis_crs(tmp_path: Path) -> None:
    from mining_pipeline.core.remote_sensing import aster_support

    source = tmp_path / "scene.hdf"
    source.write_bytes(b"fixture")
    aoi = gpd.GeoDataFrame(geometry=[box(0, 0, 1, 1)])  # ty: ignore[no-matching-overload]
    with pytest.raises(ValueError, match="CRS"):
        aster_support.process_support_scene(
            source,
            tmp_path / "out",
            aoi,
            target_epsg=4326,
            data_prefix="Test",
            source_run_id="raw",
            processing_run_id="one",
        )
