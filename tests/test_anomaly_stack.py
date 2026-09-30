"""Tests for the unified Phase 02 remote-sensing anomaly layer."""

from __future__ import annotations

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import LineString, Polygon, box

from mining_pipeline.core.interpretation import anomaly_stack

EPSG = 32647
ORIGIN_X, ORIGIN_Y = 300_000.0, 5_100_000.0


def _frame(geometries, *, epsg: int = EPSG) -> gpd.GeoDataFrame:
    """Build a GeoDataFrame in one place; pandas-stubs has no overload for the dict form."""

    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"id": list(range(len(geometries)))},
        geometry=list(geometries),
        crs=f"EPSG:{epsg}",
    )


def _anomalies(*boxes: Polygon) -> gpd.GeoDataFrame:
    return _frame(boxes)


def _class_raster(tmp_path, values: np.ndarray, *, pixel: float = 10.0):
    path = tmp_path / "support_class.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=values.shape[1],
        height=values.shape[0],
        count=1,
        dtype="int16",
        crs=f"EPSG:{EPSG}",
        transform=from_origin(ORIGIN_X, ORIGIN_Y, pixel, pixel),
        nodata=-1,
    ) as dataset:
        dataset.write(values.astype("int16"), 1)
    return path


def test_anomaly_stack_reports_agreement_without_inventing_a_score(tmp_path):
    """Evidence lines are named and counted, never weighted into one number.

    A composite across ASTER, Sentinel, structure and exposure would carry authority none of the
    inputs has and would pre-empt Phase 04, which owns prospect scoring. So the contract is that
    no column in the output is a weighted total.
    """

    anomaly = box(ORIGIN_X, ORIGIN_Y - 200, ORIGIN_X + 200, ORIGIN_Y)
    classes = np.full((40, 40), 3, dtype="int16")
    lineaments = _frame(
        [LineString([(ORIGIN_X - 50, ORIGIN_Y - 100), (ORIGIN_X + 250, ORIGIN_Y - 100)])]
    )
    exposure = _frame([box(ORIGIN_X, ORIGIN_Y - 100, ORIGIN_X + 200, ORIGIN_Y)])

    out = anomaly_stack.stack_remote_sensing_anomalies(
        _anomalies(anomaly),
        support_class_raster=_class_raster(tmp_path, classes),
        vectors=anomaly_stack.EvidenceLines(lineaments=lineaments, exposure=exposure),
        target_epsg=EPSG,
    )

    assert len(out) == 1
    row = out.iloc[0]
    assert row["anomaly_id"] == "RS-ANOM-00001"
    assert row["aster_support_class_code"] == 3
    assert out["aster_indices_agreeing"].isna().all()
    assert row["aster_support_class"] == "High"
    assert row["lineaments_crossing"] == 1
    assert row["exposure_fraction"] == pytest.approx(0.5, abs=0.01)
    assert set(row["evidence_lines"].split(";")) == {"aster-alteration", "structure", "exposure"}
    assert row["evidence_line_count"] == 3

    # The contract: nothing here totals the lines into a rank.
    for column in out.columns:
        assert "score" not in column, f"{column} looks like a composite score"
    assert row["validation_status"] == anomaly_stack.VALIDATION_STATUS
    assert "Not a target and not ore proof" in row["limitation"]


def test_anomaly_stack_counts_only_the_lines_actually_present(tmp_path):
    """An anomaly with nothing corroborating it must say so, not inherit its neighbour's evidence."""

    near = box(ORIGIN_X, ORIGIN_Y - 200, ORIGIN_X + 200, ORIGIN_Y)
    far = box(ORIGIN_X + 1_000, ORIGIN_Y - 1_200, ORIGIN_X + 1_200, ORIGIN_Y - 1_000)
    lineaments = _frame(
        [LineString([(ORIGIN_X - 50, ORIGIN_Y - 100), (ORIGIN_X + 250, ORIGIN_Y - 100)])]
    )

    out = anomaly_stack.stack_remote_sensing_anomalies(
        _anomalies(near, far),
        vectors=anomaly_stack.EvidenceLines(lineaments=lineaments),
        target_epsg=EPSG,
    )

    assert list(out["lineaments_crossing"]) == [1, 0]
    assert list(out["evidence_line_count"]) == [2, 1]
    assert out.iloc[1]["evidence_lines"] == "aster-alteration"


def test_anomaly_stack_drops_footprints_below_the_coarsest_sensor(tmp_path):
    """A sub-hectare 'anomaly' is a threshold artefact at 15-30 m ASTER resolution."""

    real = box(ORIGIN_X, ORIGIN_Y - 200, ORIGIN_X + 200, ORIGIN_Y)
    speck = box(ORIGIN_X + 500, ORIGIN_Y - 520, ORIGIN_X + 520, ORIGIN_Y - 500)  # 400 m2

    out = anomaly_stack.stack_remote_sensing_anomalies(_anomalies(real, speck), target_epsg=EPSG)

    assert len(out) == 1
    assert out.iloc[0]["area_m2"] == pytest.approx(40_000.0)


def test_anomaly_stack_reprojects_its_input(tmp_path):
    """Sources arrive in whatever CRS they were authored in; the output is always the project CRS."""

    anomaly = box(ORIGIN_X, ORIGIN_Y - 400, ORIGIN_X + 400, ORIGIN_Y)
    geographic = _anomalies(anomaly).to_crs(epsg=4326)

    out = anomaly_stack.stack_remote_sensing_anomalies(geographic, target_epsg=EPSG)

    assert out.crs is not None and out.crs.to_epsg() == EPSG
    assert out.iloc[0]["area_m2"] == pytest.approx(160_000.0, rel=0.01)


def test_anomaly_stack_survives_an_empty_source(tmp_path):
    """No alteration-support polygons is a legitimate outcome, not an error."""

    out = anomaly_stack.stack_remote_sensing_anomalies(_frame([]), target_epsg=EPSG)

    assert len(out) == 0
    assert "anomaly_id" in out.columns
    assert "evidence_lines" in out.columns


def test_exposure_below_the_floor_is_not_an_evidence_line(tmp_path):
    """A mostly-covered anomaly says something about the imagery, not about the ground."""

    anomaly = box(ORIGIN_X, ORIGIN_Y - 200, ORIGIN_X + 200, ORIGIN_Y)
    # 100 x 10 m of a 200 x 200 m anomaly = 1,000 of 40,000 m2.
    sliver = _frame([box(ORIGIN_X, ORIGIN_Y - 10, ORIGIN_X + 100, ORIGIN_Y)])

    out = anomaly_stack.stack_remote_sensing_anomalies(
        _anomalies(anomaly),
        vectors=anomaly_stack.EvidenceLines(exposure=sliver),
        target_epsg=EPSG,
    )

    assert out.iloc[0]["exposure_fraction"] == pytest.approx(0.025, abs=0.001)
    assert "exposure" not in out.iloc[0]["evidence_lines"]


def test_sentinel_spectral_contrast_candidates_are_support_only(tmp_path):
    rng = np.random.default_rng(42)
    values = rng.normal(size=(3, 200, 200)).astype("float32")
    values[0, 60:120, 70:130] = 10.0
    values[1, 60:120, 70:130] = 10.0
    path = tmp_path / "sentinel_lithology_indices.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=200,
        height=200,
        count=3,
        dtype="float32",
        crs=f"EPSG:{EPSG}",
        transform=from_origin(ORIGIN_X, ORIGIN_Y, 10, 10),
        nodata=-9999.0,
    ) as dataset:
        dataset.write(values)

    candidates = anomaly_stack.spectral_contrast_candidates(
        path,
        target_epsg=EPSG,
        band_names=("B11/B12", "B08/B11", "B04/B03"),
    )
    out = anomaly_stack.stack_remote_sensing_anomalies(
        candidates,
        evidence_rasters=(
            anomaly_stack.EvidenceRaster("b11_b12_mean", path, band=1),
            anomaly_stack.EvidenceRaster("b08_b11_mean", path, band=2),
        ),
        target_epsg=EPSG,
        spine_line="sentinel-spectral-contrast",
    )

    assert len(out) >= 1
    strongest = out.sort_values("area_m2", ascending=False).iloc[0]
    assert strongest["area_m2"] >= 300_000
    assert strongest["candidate_basis"] == "multi-index high-tail spectral contrast"
    assert strongest["spectral_indices_min"] == 2
    assert strongest["source_file"] == path.name
    assert strongest["evidence_lines"] == "sentinel-spectral-contrast"
    assert strongest["evidence_line_count"] == 1
    assert strongest["validation_status"] == anomaly_stack.VALIDATION_STATUS
    assert not any("score" in column for column in out.columns)
