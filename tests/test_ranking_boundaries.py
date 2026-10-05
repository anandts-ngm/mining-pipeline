"""Independent physical and data-support cases at interpretation boundaries."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from types import SimpleNamespace

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

from mining_pipeline.core.geology.geological_model import grow_by_one_cell
from mining_pipeline.core.interpretation import anomaly_stack, target_geometry
from mining_pipeline.core.remote_sensing import aster, sentinel

EPSG = 32647
TRANSFORM = from_origin(300_000, 5_100_000, 10, 10)


def _raster(path, values, *, transform=TRANSFORM):
    data = np.asarray(values, dtype="float32")
    if data.ndim == 2:
        data = data[np.newaxis]
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=data.shape[2],
        height=data.shape[1],
        count=data.shape[0],
        dtype="float32",
        crs=f"EPSG:{EPSG}",
        transform=transform,
        nodata=-9999.0,
    ) as writer:
        writer.write(np.where(np.isfinite(data), data, -9999.0))
    return path


def _bind_sentinel_fixture(phase, index, mask):
    identities = []
    for product, path in (
        ("LithologyIndex_B11B12_B08B11_B04B03", index),
        ("UsablePixelMask", mask),
    ):
        with rasterio.open(path) as reader:
            data = reader.read(masked=True)
            identities.append(
                sentinel.SentinelOutputIdentity(
                    product=product,
                    path=path.name,
                    sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                    size_bytes=path.stat().st_size,
                    band_count=reader.count,
                    dtype=reader.dtypes[0],
                    finite_pixels=int(np.count_nonzero(~np.any(np.ma.getmaskarray(data), axis=0))),
                )
            )
    source = index.parent / "synthetic_source.zip"
    source.write_bytes(b"synthetic source identity; not a real SAFE archive")
    with rasterio.open(mask) as mask_reader:
        valid_pixel_count = int(np.count_nonzero(mask_reader.read(1) == 1))
    record = sentinel.SentinelProcessingRecord(
        source_run_id="synthetic-source",
        processing_run_id="synthetic-processing",
        source_path=source.name,
        source_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
        source_size_bytes=source.stat().st_size,
        metadata_member="synthetic/MTD_MSIL2A.xml",
        band_members={band: f"synthetic/{band}.jp2" for band in sentinel.REQUIRED_BANDS},
        quantification_value=10000,
        additive_offsets=dict.fromkeys(sentinel.SPECTRAL_BANDS, 0),
        target_epsg=EPSG,
        target_resolution_m=10,
        clip_buffer_m=0,
        valid_pixel_count=valid_pixel_count,
        outputs=tuple(identities),
    )
    record_path = index.with_suffix(".json")
    record_path.write_text(record.model_dump_json(), encoding="utf-8")
    phase._sentinel_usable_masks[index] = mask
    phase._sentinel_scene_products[index] = sentinel.SentinelSceneProducts(
        products={
            "LithologyIndex_B11B12_B08B11_B04B03": index,
            "UsablePixelMask": mask,
        },
        record_path=record_path,
        source_sha256=record.source_sha256,
        metadata_member=record.metadata_member,
        band_members=record.band_members,
        record_sha256=hashlib.sha256(record_path.read_bytes()).hexdigest(),
    )


@pytest.mark.parametrize("axis", [0, 1, 2])
def test_section_overlap_uses_bounded_cell_edges(axis):
    body = target_geometry.VolumeTarget("B1", "synthetic", "susceptibility", "SI")
    zone = target_geometry.SectionTarget(
        "S1", "synthetic", "L1", "chargeability", "mV/V", ground_elevation_m=5.0
    )
    mask = np.zeros((2, 2, 2), dtype=bool)
    mask[0, 0, 0] = True
    points = np.full((9, 3), 0.25)
    points[:, axis] = [-1.0, 0.0, 0.75, 1.0, 2.0, 1000.0, np.nan, np.inf, -np.inf]
    cells = pd.DataFrame(points, columns=["easting", "northing", "elevation_m"])
    cells["along_m"] = np.arange(9, dtype=float)

    overlaps = target_geometry.overlaps_with_sections(
        [body],
        [zone],
        masks={"B1": mask},
        origin=(0.0, 0.0, 0.0),
        cell=1.0,
        shape=mask.shape,
        section_cells={"S1": cells},
    )

    assert len(overlaps) == 1
    assert overlaps[0].shared_cells == 2
    assert overlaps[0].along_from_m == 1.0
    assert overlaps[0].along_to_m == 2.0
    assert overlaps[0].section_fraction_inside_body == pytest.approx(2 / 9)


def test_long_delivered_layer_collisions_terminate_and_are_deterministic():
    # A separate process bounds the regression if name generation stops making progress.
    script = """
import json
from pathlib import Path
from mining_pipeline.core.interpretation.delivered_vectors import DeliveredLayer, _uniquely_named
results = []
for _ in range(2):
    taken, names = set(), []
    for index in range(4):
        layer = DeliveredLayer('x' * 60, 'source.gpkg', 'x' * 60, None)
        name = _uniquely_named(layer, Path('source.gpkg'), taken).name
        taken.add(name)
        names.append(name)
    results.append(names)
print(json.dumps(results))
"""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    first, second = json.loads(completed.stdout)
    assert first == second
    assert len(set(first)) == 4
    assert all(len(name) <= 60 for name in first)


@pytest.mark.parametrize("axis", [0, 1, 2])
@pytest.mark.parametrize("edge", [0, 3])
def test_contact_dilation_does_not_connect_opposite_grid_faces(axis, edge):
    mask = np.zeros((4, 4, 4), dtype=bool)
    location = [1, 1, 1]
    location[axis] = edge
    mask[tuple(location)] = True
    expected = np.zeros_like(mask)
    expected[tuple(location)] = True
    for direction in range(3):
        for step in (-1, 1):
            neighbour = location.copy()
            neighbour[direction] += step
            if 0 <= neighbour[direction] < 4:
                expected[tuple(neighbour)] = True

    np.testing.assert_array_equal(grow_by_one_cell(mask), expected)


def test_constant_spectral_field_has_no_high_tail_candidates(tmp_path):
    path = _raster(tmp_path / "constant.tif", np.ones((3, 30, 30)))
    candidates = anomaly_stack.spectral_contrast_candidates(
        path, target_epsg=EPSG, band_names=("a", "b", "c")
    )
    assert candidates.empty


def _sentinel_arrays(scl):
    arrays = {
        name: np.full((100, 100), value, dtype="float32")
        for name, value in {
            "B02": 0.1,
            "B03": 0.1,
            "B04": 0.2,
            "B08": 0.21,
            "B11": 0.2,
            "B12": 0.1,
        }.items()
    }
    arrays["SCL"] = np.full((100, 100), scl, dtype="uint8")
    arrays["B11"][40:60, 40:60] = 0.8
    arrays["B04"][40:60, 40:60] = 0.8
    return arrays


@pytest.mark.parametrize("scl", [3, 6, 8, 9, 10, 11])
def test_sentinel_geological_indices_exclude_unusable_pixels(scl):
    products, _ = sentinel._build_products(_sentinel_arrays(scl), np.ones((100, 100), bool))
    assert not products["UsablePixelMask"][0].any()
    for name in (
        "LithologyIndex_B11B12_B08B11_B04B03",
        "IronOxideIndex_B04B02",
        "FerricIndex_B11B08",
        "ClaySWIRIndex_B11B12",
        "FerrousIndex_B12B08",
    ):
        assert not np.isfinite(products[name][0]).any(), name
    assert np.isfinite(products["NaturalRGB"][0]).all()


def test_sentinel_all_cloud_scene_cannot_supply_spectral_candidates(tmp_path):
    products, _ = sentinel._build_products(_sentinel_arrays(9), np.ones((100, 100), bool))
    path = _raster(tmp_path / "cloud_lith.tif", products["LithologyIndex_B11B12_B08B11_B04B03"][0])
    candidates = anomaly_stack.spectral_contrast_candidates(
        path, target_epsg=EPSG, band_names=("B11/B12", "B08/B11", "B04/B03")
    )
    assert candidates.empty
    processing = candidates.attrs["candidate_processing"]
    assert processing["status"] == "processed"
    assert processing["jointly_valid_pixel_count"] == 0
    assert "No jointly valid pixels" in processing["empty_reason"]
    assert processing["threshold_values"] is None


def test_phase02_requires_declared_sentinel_quality_support(tmp_path):
    from mining_pipeline.phases.phase02_remote_sensing import Phase02RemoteSensing

    values = np.ones((3, 100, 100), dtype="float32")
    values[:2, 40:60, 40:60] = 10
    source = _raster(tmp_path / "received_lith.tif", values)
    phase = Phase02RemoteSensing()
    phase._outputs = [source]
    phase._aster_extras = []
    phase._sentinel_extras = []
    phase._vector_outputs = []
    phase._received_alteration_vectors = []
    context = SimpleNamespace(
        config=SimpleNamespace(target_epsg=EPSG, data_prefix="X"),
        data_name=lambda *args, **kwargs: "anomalies.gpkg",
    )

    phase._do_anomaly_stack(context, tmp_path)  # ty: ignore[invalid-argument-type]

    assert phase._vector_outputs == []
    assert "quality support" in phase._anomaly_note
    assert source.is_file()


def test_spectral_support_mask_excludes_invalid_tail_and_checks_alignment(tmp_path):
    values = np.ones((3, 100, 100), dtype="float32")
    values[:2, 40:60, 40:60] = 10
    source = _raster(tmp_path / "indices.tif", values)
    support = np.ones((100, 100), dtype="float32")
    support[40:60, 40:60] = 0
    mask = _raster(tmp_path / "usable.tif", support)
    candidates = anomaly_stack.spectral_contrast_candidates(
        source,
        target_epsg=EPSG,
        band_names=("a", "b", "c"),
        usable_mask=mask,
        require_usable_support=True,
    )
    assert candidates.empty
    shifted = _raster(
        tmp_path / "shifted.tif",
        support,
        transform=from_origin(300_010, 5_100_000, 10, 10),
    )
    with pytest.raises(ValueError, match="same grid"):
        anomaly_stack.spectral_contrast_candidates(
            source,
            target_epsg=EPSG,
            band_names=("a", "b", "c"),
            usable_mask=shifted,
        )


def test_declared_self_screened_indices_keep_their_internal_support(tmp_path):
    values = np.ones((3, 100, 100), dtype="float32")
    values[:2, 40:60, 40:60] = 10
    values[:, :20] = np.nan
    source = _raster(tmp_path / "screened.tif", values)
    with rasterio.open(source, "r+") as writer:
        writer.update_tags(quality_mask_applied="true")
    candidates = anomaly_stack.spectral_contrast_candidates(
        source,
        target_epsg=EPSG,
        band_names=("a", "b", "c"),
        require_usable_support=True,
    )
    assert len(candidates) == 1
    assert candidates.geometry.iloc[0].area == pytest.approx(40_000)


def test_phase02_prefers_quality_screened_generated_indices(tmp_path):
    from mining_pipeline.phases.phase02_remote_sensing import Phase02RemoteSensing

    arrays = _sentinel_arrays(5)
    arrays["SCL"][40:50, 40:60] = 9
    products, _ = sentinel._build_products(arrays, np.ones((100, 100), bool))
    index = _raster(
        tmp_path / "X_Sentinel2_LithologyIndex.tif",
        products["LithologyIndex_B11B12_B08B11_B04B03"][0],
    )
    mask = _raster(tmp_path / "X_Sentinel2_UsablePixelMask.tif", products["UsablePixelMask"][0])
    unmasked = np.ones((3, 100, 100), dtype="float32")
    unmasked[:2, 40:60, 40:60] = 10
    received = _raster(tmp_path / "aaa_received_lith.tif", unmasked)
    phase = Phase02RemoteSensing()
    phase._outputs = [received]
    phase._aster_extras = []
    phase._sentinel_extras = [index, mask]
    phase._vector_outputs = []
    phase._received_alteration_vectors = []
    _bind_sentinel_fixture(phase, index, mask)
    context = SimpleNamespace(
        config=SimpleNamespace(target_epsg=EPSG, data_prefix="X"),
        data_name=lambda *args, **kwargs: "screened_anomalies.gpkg",
    )

    phase._do_anomaly_stack(context, tmp_path)  # ty: ignore[invalid-argument-type]

    assert len(phase._vector_outputs) == 1
    result = gpd.read_file(phase._vector_outputs[0], layer=anomaly_stack.ANOMALY_LAYER)
    assert len(result) == 1
    assert result.crs.to_epsg() == EPSG
    assert result.geometry.iloc[0].equals(box(300_400, 5_099_400, 300_600, 5_099_500))
    assert result["source_file"].iloc[0] == index.name
    assert result["area_m2"].iloc[0] == pytest.approx(20_000)


def test_aster_classes_keep_the_producer_meaning_in_anomaly_outputs(tmp_path):
    classes = aster.classify_support(
        np.array([[0, 1, 3, 5]], dtype="uint8"), params=aster.AsterParams()
    )
    path = _raster(tmp_path / "classes.tif", classes)
    geometries = [
        box(300_000 + index * 10, 5_099_990, 300_010 + index * 10, 5_100_000) for index in range(4)
    ]
    anomalies = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=geometries, crs=f"EPSG:{EPSG}"
    )
    result = anomaly_stack.stack_remote_sensing_anomalies(
        anomalies, support_class_raster=path, target_epsg=EPSG, min_area_m2=0
    )
    assert list(result["aster_support_class"]) == ["None", "Low", "Moderate", "High"]
    assert list(result["aster_support_class_code"]) == [0, 1, 2, 3]
    assert result["aster_indices_agreeing"].isna().all()
