"""Public diagnostic processing retains measurements, support and qualifications."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio
from pypdf import PdfReader
from shapely import covered_by, points
from shapely.geometry import box

from mining_pipeline.core.datasets.normalized_data import load_dataset
from mining_pipeline.core.magnetics import processing
from mining_pipeline.engine.workflows.magnetics import run_magnetic_trial
from mining_pipeline.products.scientific_report import write_run_report
from tests.helpers.magnetic_diagnostic import diagnostic_trial as diagnostic_trial


def test_diagnostic_outputs_preserve_measured_field_and_unavailable_corrections(diagnostic_trial):
    result, sources, boundary = diagnostic_trial
    assert all(path.is_file() and path.stat().st_size for path in result.outputs)
    assert result.source_files == sources
    assert result.production_line_count == 3
    assert result.production_observation_count == 123
    assert not result.inversion_ready

    observations = gpd.read_file(result.geopackage, layer="production_observations")
    assert observations.crs.to_epsg() == 32649
    assert observations.geometry.covered_by(boundary.geometry.iloc[0]).all()
    for index in range(3):
        selected = observations[np.isclose(observations.easting_m, 500_000 + 100 * index)]
        np.testing.assert_allclose(
            selected.sort_values("northing_m").mag_nt,
            59_000 + 20 * index + np.arange(41) / 10,
            atol=1e-9,
        )
    np.testing.assert_allclose(
        observations.tmi_residual_nt,
        observations.mag_nt - observations.wmm_total_nt,
        atol=1e-9,
    )
    assert observations.terrain_m.isna().all()
    assert observations.agl_m.isna().all()
    for column in ("diurnal_corrected", "heading_compensated", "levelled"):
        assert not observations[column].any()
    assert observations.processing_status.eq("PROVISIONAL_NON_SCORING").all()

    manifest = json.loads(result.manifest.read_text(encoding="utf8"))
    assert manifest["status"] == "PROVISIONAL_NON_SCORING"
    assert not manifest["inversion_ready"]
    provenance = {row["source_path"]: row for row in manifest["source_files"]}
    assert set(provenance) == {str(source.resolve()) for source in sources}
    for source in sources:
        assert (
            provenance[str(source.resolve())]["source_sha256"]
            == hashlib.sha256(source.read_bytes()).hexdigest()
        )
    for path in result.rasters:
        with rasterio.open(path) as raster:
            assert raster.crs.to_epsg() == 32649
            assert raster.res == (25, 25)
            assert raster.read(1, masked=True).count() > 0
            tags = raster.tags()
            assert float(tags["grid_spacing_m"]) == manifest["parameters"]["grid_spacing_m"]
            assert tags["status"] == "PROVISIONAL_NON_SCORING"
            assert tags["target_scoring_allowed"] == "false"
            for key in ("diurnal_corrected", "heading_compensated", "levelled"):
                assert tags[key] == "false"
    assert not (result.output_dir / "inversion").exists()


def test_diagnostic_observations_retain_original_source_records(diagnostic_trial):
    result, sources, _boundary = diagnostic_trial
    observations = gpd.read_file(result.geopackage, layer="production_observations")
    assert {"source_id", "source_record"} <= set(observations.columns)
    assert observations.source_id.nunique() == 3
    assert not observations.duplicated(["source_id", "source_record"]).any()
    assert observations.source_record.notna().all()
    assert observations.groupby("source_id").source_record.nunique().tolist() == [41, 41, 41]
    assert result.normalization_manifest is not None
    assert result.normalization_manifest in result.outputs
    manifest = json.loads(result.manifest.read_text(encoding="utf8"))
    assert manifest["normalization_manifest"] == result.normalization_manifest.name
    assert result.normalization_manifest.name in manifest["outputs"]
    assert (
        manifest["normalization_sha256"]
        == hashlib.sha256(result.normalization_manifest.read_bytes()).hexdigest()
    )
    normalized = json.loads(result.normalization_manifest.read_text(encoding="utf8"))
    assert {record["source"] for record in normalized["sources"]} == {
        str(source) for source in sources
    }
    assert normalized["units"]["mag_nt"] == "nT"
    for record in normalized["sources"]:
        data = load_dataset(Path(record["artifact"]).parent, family="magnetic_observations")
        canonical = data.frame("observations")
        selected = observations[observations.source_id.eq(record["source_id"])]
        assert set(selected.source_record) == set(canonical.source_record)
        assert canonical.source_record.tolist() == [f":{index}" for index in range(41)]
        assert data.metadata["horizontal_crs"] == "EPSG:4326"
        assert (
            data.metadata["components"][0]["sha256"]
            == hashlib.sha256(Path(record["source"]).read_bytes()).hexdigest()
        )


def test_diagnostic_retains_outside_observations_while_clipping_products(diagnostic_trial):
    baseline, sources, _boundary = diagnostic_trial
    parameters = json.loads(baseline.manifest.read_text(encoding="utf8"))["parameters"]
    licence = box(499_900, 5_499_900, 500_150, 5_500_500)
    boundary = gpd.GeoDataFrame(geometry=[licence], crs=32649)  # ty: ignore[no-matching-overload]
    result = run_magnetic_trial(
        source_root=sources[0].parents[1],
        output_dir=baseline.output_dir.parent / "outside-support",
        project_name="Diagnostic synthetic survey",
        data_prefix="Diagnostic",
        target_epsg=32649,
        boundary=boundary,
        dem_path=None,
        run_id="synthetic-outside-support",
        converter_path=baseline.output_dir.parent / "converter.exe",
        export_cache=baseline.output_dir.parent / "exports",
        settings=processing.MagneticTrialSettings(**parameters),
    )
    observations = gpd.read_file(result.geopackage, layer="production_observations")
    original = gpd.read_file(baseline.geopackage, layer="production_observations")
    assert len(observations) == result.production_observation_count == 123
    assert (~observations.geometry.covered_by(licence)).sum() == 41
    keys = ["source_id", "source_record"]
    observations = observations.set_index(keys).sort_index()
    original = original.set_index(keys).sort_index()
    assert observations.index.equals(original.index)
    for column in ("easting_m", "northing_m", "mag_nt", "gps_altitude_m", "tmi_residual_nt"):
        np.testing.assert_array_equal(observations[column], original[column])
    np.testing.assert_array_equal(observations.geometry.to_wkb(), original.geometry.to_wkb())
    coverage = gpd.read_file(result.geopackage, layer="qualitative_coverage")
    assert coverage.geometry.covered_by(licence.buffer(1e-6)).all()
    assert result.normalization_manifest is not None
    normalized = json.loads(result.normalization_manifest.read_text(encoding="utf8"))
    assert all(record["cache_reused"] for record in normalized["sources"])
    for path in result.rasters:
        with rasterio.open(path) as raster:
            assert raster.crs.to_epsg() == boundary.crs.to_epsg()
            values = raster.read(1, masked=True)
            assert values.count() > 0
            assert np.isfinite(values.compressed()).all()
            rows, columns = np.nonzero(~np.ma.getmaskarray(values))
            x, y = rasterio.transform.xy(raster.transform, rows, columns)
            assert covered_by(points(x, y), licence.buffer(1e-6)).all()
    manifest = json.loads(result.manifest.read_text(encoding="utf8"))
    report = write_run_report(
        result.output_dir / "report.pdf",
        project_name=manifest["project"],
        run_id=manifest["run_id"],
        epsg=32649,
        phases=[],
        artifacts=[],
        facts=[manifest],
    )
    text = " ".join(" ".join(page.extract_text().split()) for page in PdfReader(report).pages)
    assert "Outside-licence acquisition remains in model support." in text
    assert "Gridded coverage is clipped to the licence." in text
    assert not list(result.output_dir.glob("*.docx"))


def test_diagnostic_copied_native_source_adds_provenance_without_observation_weight(
    diagnostic_trial,
):
    baseline, sources, boundary = diagnostic_trial
    duplicate = sources[0].parents[1] / "day3" / sources[0].name
    duplicate.parent.mkdir()
    duplicate.write_bytes(sources[0].read_bytes())
    parameters = json.loads(baseline.manifest.read_text(encoding="utf8"))["parameters"]
    result = run_magnetic_trial(
        source_root=sources[0].parents[1],
        output_dir=baseline.output_dir.parent / "duplicate-provenance",
        project_name="Diagnostic synthetic survey",
        data_prefix="Diagnostic",
        target_epsg=32649,
        boundary=boundary,
        dem_path=None,
        run_id="synthetic-duplicate-provenance",
        converter_path=baseline.output_dir.parent / "converter.exe",
        export_cache=baseline.output_dir.parent / "exports",
        settings=processing.MagneticTrialSettings(**parameters),
    )
    assert result.source_files == (*sources, duplicate)
    assert result.production_line_count == baseline.production_line_count == 3
    assert result.production_observation_count == baseline.production_observation_count == 123
    manifest = json.loads(result.manifest.read_text(encoding="utf8"))
    provenance = {record["source_path"]: record for record in manifest["source_files"]}
    assert set(provenance) == {str(source.resolve()) for source in (*sources, duplicate)}
    assert (
        provenance[str(duplicate.resolve())]["source_sha256"]
        == hashlib.sha256(sources[0].read_bytes()).hexdigest()
    )
    observations = gpd.read_file(result.geopackage, layer="production_observations")
    original = gpd.read_file(baseline.geopackage, layer="production_observations")
    assert not observations.duplicated(["source_id", "source_record"]).any()
    observations = observations.set_index(["source_id", "source_record"]).sort_index()
    original = original.set_index(["source_id", "source_record"]).sort_index()
    assert observations.index.equals(original.index)
    for column in ("mag_nt", "easting_m", "northing_m", "tmi_residual_nt"):
        np.testing.assert_array_equal(observations[column], original[column])
    np.testing.assert_array_equal(observations.geometry.to_wkb(), original.geometry.to_wkb())
    assert result.normalization_manifest is not None
    normalized = json.loads(result.normalization_manifest.read_text(encoding="utf8"))
    records = {record["source"]: record for record in normalized["sources"]}
    assert set(records) == set(provenance)
    assert records[str(duplicate)]["rows"] == records[str(duplicate)]["native_duplicates"] == 41
    assert records[str(duplicate)]["new_rows"] == 0
    assert sum(record["rows"] for record in records.values()) == 164
    assert sum(record["new_rows"] for record in records.values()) == 123
    for path in result.rasters:
        with (
            rasterio.open(path) as current,
            rasterio.open(baseline.output_dir / path.name) as previous,
        ):
            assert current.transform == previous.transform
            assert current.crs == previous.crs
            np.testing.assert_array_equal(current.read_masks(1), previous.read_masks(1))
            np.testing.assert_array_equal(current.read(1), previous.read(1))
