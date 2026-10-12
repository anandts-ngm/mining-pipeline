"""Acquisition values and scientific meaning survive the normalized-data boundary."""

import json
import shutil
import struct
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.datasets.normalized_data import load_dataset
from mining_pipeline.core.ip.normalization import normalize_ip
from mining_pipeline.core.ip.readers import read_elrec_bin


def _receiver(path, *, current=3000.0):
    gate = float(np.float32(1.2345678))
    duration = float(np.float32(80.123456))
    header = struct.pack("<Ic1024s", 0x80000002, b"\x08", b"Elrec Pro\0at 2026-09-17\0")
    record = struct.pack(
        "<h h f f h h 4f 4f 4f f f f f f f 20f 20f",
        1,
        0,
        2000.0,
        240.0,
        1,
        0,
        -50.0,
        99999.0,
        0.0,
        99999.0,
        *([0.0] * 8),
        5.0,
        1200.0,
        current,
        125.66,
        4.5,
        0.1,
        *([duration] * 20),
        *([gate] * 20),
    )
    path.write_bytes(header + record)
    return duration, gate


def test_ip_decay_preserves_binary_precision(tmp_path):
    source = tmp_path / "receiver.bin"
    duration, gate = _receiver(source)
    _, frame = read_elrec_bin(source)
    assert json.loads(frame.iloc[0].windows_ms) == [duration] * 20
    assert json.loads(frame.iloc[0].window_m_mv_v) == [gate] * 20


def test_ip_invalid_current_is_retained_and_flagged(tmp_path):
    source = tmp_path / "receiver.bin"
    _receiver(source, current=0)
    data = normalize_ip(source, cache_root=tmp_path / "cache")
    row = data.tables["readings"].iloc[0]
    assert row.iab_ma == 0 and not row.normalization_valid
    assert row.x_b == 99999 and row.remote_b
    assert data.metadata["coordinate_reference"] == "instrument_local"
    assert data.metadata["vertical_reference"] == "unspecified"


def test_cached_and_portable_readers_do_not_reparse_acquisition(tmp_path, monkeypatch):
    from mining_pipeline.core.ip import iris_binary as readers

    source = tmp_path / "receiver.bin"
    _receiver(source)
    data = normalize_ip(source, cache_root=tmp_path / "cache")
    copied_source = tmp_path / "renamed.bin"
    shutil.copyfile(source, copied_source)

    def no_parse(*args):
        raise AssertionError("raw parser called for a valid cache")

    monkeypatch.setattr(readers, "_read_elrec_bin", no_parse)
    reused = normalize_ip(copied_source, cache_root=tmp_path / "cache")
    assert reused.cache_reused and reused.directory == data.directory
    portable = tmp_path / "portable"
    shutil.copytree(data.directory, portable)
    source.unlink()
    metadata, frame = read_elrec_bin(portable)
    assert metadata["chargeability_unit"] == "mV/V"
    assert frame.iloc[0].vp_mv == 1200 and frame.iloc[0].r_ohm == pytest.approx(0.4)


def test_changed_acquisition_cannot_reuse_cache(tmp_path):
    source = tmp_path / "receiver.bin"
    _receiver(source, current=3000)
    first = normalize_ip(source, cache_root=tmp_path / "cache")
    _receiver(source, current=6000)
    second = normalize_ip(source, cache_root=tmp_path / "cache")
    assert second.directory != first.directory and not second.cache_reused
    assert second.tables["readings"].iloc[0].r_ohm == pytest.approx(0.2)


def test_corrupt_cache_is_rebuilt_but_corrupt_portable_input_fails(tmp_path):
    source = tmp_path / "receiver.bin"
    _receiver(source)
    first = normalize_ip(source, cache_root=tmp_path / "cache")
    table = first.directory / first.manifest["tables"]["readings"]["file"]
    table.write_bytes(b"damaged")
    with pytest.raises(ValueError, match="integrity"):
        read_elrec_bin(first.directory)
    repaired = normalize_ip(source, cache_root=tmp_path / "cache")
    assert not repaired.cache_reused
    assert read_elrec_bin(repaired.directory)[1].iloc[0].vp_mv == 1200


def test_portable_manifest_cannot_escape_dataset_directory(tmp_path):
    source = tmp_path / "receiver.bin"
    _receiver(source)
    data = normalize_ip(source, cache_root=tmp_path / "cache")
    manifest = data.manifest
    manifest["tables"]["readings"]["file"] = "../outside.parquet"
    (data.directory / "dataset.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="local filename"):
        load_dataset(data.directory)


def test_concurrent_normalization_publishes_one_readable_contract(tmp_path):
    source = tmp_path / "receiver.bin"
    _receiver(source)
    with ThreadPoolExecutor(max_workers=8) as executor:
        datasets = list(
            executor.map(lambda _: normalize_ip(source, cache_root=tmp_path / "cache"), range(16))
        )
    assert len({data.directory for data in datasets}) == 1
    assert read_elrec_bin(datasets[0].directory)[1].iloc[0].vp_mv == 1200
    assert not list(datasets[0].directory.glob("tmp*"))


def test_source_changed_during_parse_is_not_published(tmp_path, monkeypatch):
    from mining_pipeline.core.ip import iris_binary as readers

    source = tmp_path / "receiver.bin"
    _receiver(source)
    original = readers._read_elrec_bin

    def changing(path):
        result = original(path)
        _receiver(path, current=6000)
        return result

    monkeypatch.setattr(readers, "_read_elrec_bin", changing)
    with pytest.raises(ValueError, match="source changed"):
        normalize_ip(source, cache_root=tmp_path / "cache")
    assert not list((tmp_path / "cache").rglob("dataset.json"))


def test_pxrf_preserves_controls_replicates_censoring_and_unknown_positions(tmp_path):
    from mining_pipeline.core.geochemistry.normalization import normalize_pxrf
    from tests.helpers.geochemistry import write_vanta_export

    source = write_vanta_export(
        tmp_path / "vanta.xlsx",
        cu=[0, 120, 120],
        cu_error=[3, 5, 5],
        extra={"Sample ID": ["502d", "A", "A"], "Latitude": [None] * 3, "Longitude": [None] * 3},
    )
    data = normalize_pxrf(source, cache_root=tmp_path / "cache")
    assert len(data.tables["readings"]) == 3
    assert data.tables["readings"].reading_key.is_unique
    assert data.tables["readings"].control_kind.iloc[0] == "crm"
    assert data.tables["readings"].coordinate_source.eq("none").all()
    result = data.tables["results"].iloc[0]
    assert result.censored and not result.missing and result.detection_limit_ppm == 9
    assert pd.isna(result.concentration_ppm)
    assert data.tables["results"].concentration_ppm.iloc[1:].tolist() == [120, 120]


def test_native_unit_declaration_changes_normalized_values_and_identity(tmp_path):
    from mining_pipeline.core.geochemistry.normalization import normalize_pxrf

    source = tmp_path / "native.xlsx"
    pd.DataFrame(
        {"File #": [1], "Cu": [0.25], "Mo": [0.1], "Zn": [0.2], "Pb": [0.3], "As": [0.4]}
    ).to_excel(source, index=False)
    unknown = normalize_pxrf(source, native_table=True, cache_root=tmp_path / "cache")
    declared = normalize_pxrf(
        source, native_table=True, native_unit="%", cache_root=tmp_path / "cache"
    )
    assert unknown.tables["results"].concentration_ppm.isna().all()
    copper = declared.tables["results"].query("element == 'Cu'").iloc[0]
    assert copper.reported_value == 0.25 and copper.concentration_ppm == 2500
    assert unknown.directory != declared.directory


def test_pxrf_mixed_labels_survive_normalization_and_cache(tmp_path):
    from mining_pipeline.core.geochemistry.normalization import normalize_pxrf
    from tests.helpers.geochemistry import write_vanta_export

    source = write_vanta_export(
        tmp_path / "mixed.xlsx",
        cu=[10.125, 20.25],
        cu_error=[1, 2],
        extra={"Test Label": [1001, "A-2"], "Sample ID": [1001, "A-2"]},
    )
    for _ in range(2):
        data = normalize_pxrf(source, cache_root=tmp_path / "cache")
        assert data.frame("readings").test_label.tolist() == ["1001", "A-2"]
        assert data.frame("readings").sample_code.tolist() == ["1001", "A-2"]
        assert data.frame("results").concentration_ppm.tolist() == [10.125, 20.25]
    assert data.cache_reused


def test_declared_table_mixed_identifiers_and_censored_values(tmp_path):
    from mining_pipeline.core.datasets.tabular_normalization import normalize_table

    source = tmp_path / "samples.xlsx"
    pd.DataFrame({"id": [1001, "A-2"], "e": [500000.25, 500010.5], "Cu": [10.125, "<2"]}).to_excel(
        source, index=False
    )
    for _ in range(2):
        data = normalize_table(
            source,
            family="geochemistry_declared_table",
            declaration={"sample_id": "id"},
            required_columns={"id", "e", "Cu"},
            cache_root=tmp_path / "cache",
        )
        frame = data.frame("records")
        assert frame.id.tolist() == ["1001", "A-2"]
        assert frame.e.tolist() == [500000.25, 500010.5]
        assert frame.Cu.tolist() == ["10.125", "<2"]
    assert data.cache_reused


def test_portable_native_pxrf_inherits_declarations_and_rejects_conflicts(tmp_path):
    from mining_pipeline.core.geochemistry.normalization import normalize_pxrf
    from mining_pipeline.core.geochemistry.pxrf import read_native_element_table

    source = tmp_path / "native.xlsx"
    pd.DataFrame({"File #": [1], "Cu": [0.0014]}).to_excel(source, index=False)
    data = normalize_pxrf(
        source,
        native_table=True,
        native_unit="%",
        sheet_name="Sheet1",
        cache_root=tmp_path / "cache",
    )
    source.unlink()
    frame = read_native_element_table(data.directory).results
    assert frame.concentration_ppm.tolist() == [14.0]
    assert frame.reported_unit.tolist() == ["%"]
    with pytest.raises(ValueError, match="parameters differ"):
        read_native_element_table(data.directory, native_unit="ppm")


@pytest.mark.parametrize("domain", ["pxrf", "assays", "sampling", "ground-magnetics"])
def test_normalize_cli_reports_domain_input_errors(tmp_path, domain):
    from typer.testing import CliRunner

    from mining_pipeline.cli import app

    source = tmp_path / "unsupported.csv"
    source.write_text("unknown\n1\n")
    result = CliRunner().invoke(app, ["normalize", domain, str(source)])
    assert result.exit_code == 1
    assert result.output.strip()
    assert "Traceback" not in result.output
    assert isinstance(result.exception, SystemExit)


def test_lab_annotations_limits_methods_and_repeats_survive(tmp_path):
    from mining_pipeline.core.geochemistry.assay_lab import read_sgs_certificate
    from mining_pipeline.core.geochemistry.normalization import normalize_assays
    from tests.helpers.geochemistry import SGS_CERTIFICATE

    source = tmp_path / "certificate.csv"
    source.write_bytes(SGS_CERTIFICATE.encode("cp1252"))
    data = normalize_assays(source, cache_root=tmp_path / "cache")
    certificate = read_sgs_certificate(data.directory)
    results = certificate.results.set_index(["sample_id", "analyte"])
    annotation = results.loc[("BK26-228SS", "Cu")]
    assert isinstance(annotation, pd.Series)
    assert annotation.raw_value == "I.S." and annotation.not_analysed
    iron = results.loc[("BK26-228SS", "Fe")]
    assert isinstance(iron, pd.Series)
    assert iron.raw_value == ">15" and iron.value_ppm == 150000 and iron.over_limit
    assert iron.reported_unit == "%" and iron.lower_detection_ppm == 100
    assert results.loc[("BK26-228SS", "Au(R)"), "value_ppm"] == 0.49


def test_unlocated_drilling_intervals_and_assays_are_not_discarded(tmp_path):
    from mining_pipeline.core.drilling.historical_workings import read_register
    from mining_pipeline.core.drilling.normalization import normalize_drilling
    from tests.helpers.historical import write_register_workbook

    source = tmp_path / "register.xlsx"
    write_register_workbook(source)
    data = normalize_drilling(source, cache_root=tmp_path / "cache")
    before = read_register(source)
    after = read_register(data.directory)
    for expected, actual in zip(before, after, strict=True):
        pd.testing.assert_frame_equal(expected, actual)
    assert len(data.tables["holes"]) > 0 and len(data.tables["samples"]) > 0
    assert "not_supplied" in data.metadata["coordinate_reference"]
    assert "ocr_raw" in data.tables["samples"] and "qa_note" in data.tables["samples"]


def test_ground_keeps_measurements_quality_and_rejected_source_lines(tmp_path):
    from mining_pipeline.core.magnetics.ground import _parse_gsm_walking_file
    from mining_pipeline.core.magnetics.ground_normalization import normalize_ground
    from tests.helpers.magnetics import GSM19W_V9_HEADER, GSM_MALFORMED_ROWS

    source = tmp_path / "ground.txt"
    source.write_text(
        GSM19W_V9_HEADER.format(zone="47T")
        + "560100 4945500 1700 58394.45 99 0 10 1 120000.0 0 0\n"
        + GSM_MALFORMED_ROWS[0]
        + "\n"
    )
    data = normalize_ground(source, cache_root=tmp_path / "cache")
    frame = _parse_gsm_walking_file(data.directory)
    assert frame.iloc[0].mag_nt == 58394.45
    assert frame.iloc[0].declared_utm_zone == "47T"
    assert frame.iloc[0].signal_quality_code == 99
    assert str(frame.timestamp_utc.dt.tz) == "UTC"
    assert data.tables["rejected_records"].iloc[0].raw_text == GSM_MALFORMED_ROWS[0]
    assert frame.attrs["malformed_rows"] == 1


def test_configured_spatial_tables_preserve_geometry_crs_and_unlocated_rows(tmp_path):
    import geopandas as gpd
    from shapely.geometry import Point

    from mining_pipeline.core.datasets.tabular_normalization import normalize_table, table_frame

    source = tmp_path / "collars.gpkg"
    original = gpd.GeoDataFrame(
        {"hole_id": ["A", "B"], "depth_m": [100.5, 200.0]},
        geometry=[Point(500000, 5100000, 900), None],
        crs=32649,
    )  # ty: ignore[no-matching-overload]
    original.to_file(source, layer="collars")
    data = normalize_table(
        source,
        family="drilling_collars",
        declaration={"layer": "collars"},
        required_columns={"hole_id"},
        cache_root=tmp_path / "cache",
    )
    frame = table_frame(data)
    assert frame.crs.to_epsg() == 32649
    assert frame.geometry.iloc[0].equals_exact(original.geometry.iloc[0], tolerance=0)
    assert frame.geometry.iloc[0].z == 900
    assert len(frame) == 2 and frame.geometry.iloc[1] is None


def test_normalize_cli_runs_without_inversion(tmp_path):
    from typer.testing import CliRunner

    from mining_pipeline.cli import app

    source = tmp_path / "receiver.bin"
    _receiver(source)
    result = CliRunner().invoke(
        app, ["normalize", "ip", str(source), "--cache-root", str(tmp_path / "cache")]
    )
    assert result.exit_code == 0, result.output
    output = json.loads(result.output)
    assert output["family"] == "ip_observations" and output["tables"] == {"readings": 1}


def test_identical_headerless_base_bytes_on_different_days_are_distinct_acquisitions(tmp_path):
    from mining_pipeline.core.magnetics.corrections import parse_base_files
    from mining_pipeline.core.magnetics.ground_normalization import normalize_base

    sources = []
    for day in ("2026.09.01", "2026.09.02"):
        folder = tmp_path / day
        folder.mkdir()
        source = folder / "base.txt"
        source.write_text("/time nT sq\n120000.0 58000.125 99\n120001.0 58000.25 99\n")
        sources.append(source)
    first = normalize_base(sources[0], cache_root=tmp_path / "cache")
    second = normalize_base(sources[1], cache_root=tmp_path / "cache")
    assert first.directory != second.directory
    combined = parse_base_files(tuple(sources))
    assert len(combined) == 4
    assert combined.timestamp_utc.dt.date.nunique() == 2
    assert combined.mag_nt.tolist() == [58000.125, 58000.25] * 2


def test_reader_code_change_invalidates_dataset(tmp_path, monkeypatch):
    from mining_pipeline.core.datasets import normalized_data

    source = tmp_path / "receiver.bin"
    _receiver(source)
    first = normalize_ip(source, cache_root=tmp_path / "cache")
    original = normalized_data.sha256_file
    monkeypatch.setattr(
        normalized_data,
        "sha256_file",
        lambda path: "f" * 64 if path.suffix == ".py" else original(path),
    )
    second = normalize_ip(source, cache_root=tmp_path / "cache")
    assert first.directory != second.directory and not second.cache_reused


def test_shapefile_attribute_change_invalidates_normalized_collars(tmp_path):
    import geopandas as gpd
    from shapely.geometry import Point

    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.core.datasets.tabular_normalization import normalize_table, table_frame

    source = tmp_path / "collars.shp"
    frame = gpd.GeoDataFrame(
        {"hole_id": ["A"], "depth_m": [100.0]}, geometry=[Point(500000, 5100000)], crs=32649
    )  # ty: ignore[no-matching-overload]
    frame.to_file(source)
    geometry_hash = sha256_file(source)
    options = {
        "family": "drilling_collars",
        "declaration": {},
        "required_columns": {"hole_id"},
        "cache_root": tmp_path / "cache",
    }
    first = normalize_table(source, allow_empty=False, **options)
    frame["depth_m"] = 250.0
    frame.to_file(source)
    assert sha256_file(source) == geometry_hash
    second = normalize_table(source, allow_empty=False, **options)
    assert first.directory != second.directory
    assert table_frame(second).iloc[0].depth_m == 250.0


def test_historical_discovery_retains_same_geometry_with_different_attributes(tmp_path):
    import geopandas as gpd
    from shapely.geometry import Point

    from mining_pipeline.core.drilling.historical_workings import discover_sources

    folder = tmp_path / "historical"
    folder.mkdir()
    frame = gpd.GeoDataFrame(
        {"hole_id": ["A"], "depth_m": [100.0]}, geometry=[Point(500000, 5100000)], crs=32649
    )  # ty: ignore[no-matching-overload]
    frame.to_file(folder / "wells_one.shp")
    frame["depth_m"] = 250.0
    frame.to_file(folder / "wells_two.shp")
    found = discover_sources([tmp_path])
    assert {path.name for path, _ in found["wells"]} == {"wells_one.shp", "wells_two.shp"}


def test_optional_empty_spatial_table_preserves_schema_crs_and_provenance(tmp_path):
    import geopandas as gpd

    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.core.datasets.tabular_normalization import normalize_table, table_frame

    source = tmp_path / "logs.gpkg"
    original = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"hole_id": pd.Series(dtype=str), "from_m": pd.Series(dtype=float)},
        geometry=[],
        crs=32649,
    )
    original.to_file(source, layer="lithology")
    options = {
        "family": "drilling_lithology",
        "declaration": {"layer": "lithology", "depth_unit": "m"},
        "required_columns": {"hole_id", "from_m"},
        "cache_root": tmp_path / "cache",
    }
    with pytest.raises(ValueError, match="no observations"):
        normalize_table(source, allow_empty=False, **options)
    first = normalize_table(source, allow_empty=True, **options)
    cached = normalize_table(source, allow_empty=True, **options)
    assert cached.cache_reused
    assert cached.manifest["dependency"]["source_id"] == sha256_file(source)
    assert cached.metadata["declaration"]["depth_unit"] == "m"
    assert cached.manifest["tables"]["records"]["rows"] == 0
    with pytest.raises(ValueError, match="no observations"):
        normalize_table(source, allow_empty=False, **options)
    source.unlink()
    portable = normalize_table(first.directory, allow_empty=True, **options)
    for data in (first, cached, portable):
        frame = table_frame(data)
        assert frame.empty and list(frame.columns) == list(original.columns)
        assert frame.crs.to_epsg() == 32649
        assert frame.from_m.dtype == original.from_m.dtype
    with pytest.raises(ValueError, match="no observations"):
        normalize_table(first.directory, allow_empty=False, **options)
    options["required_columns"] = {"missing_column"}
    with pytest.raises(ValueError, match="missing normalized columns"):
        normalize_table(first.directory, allow_empty=True, **options)


@pytest.mark.parametrize("contents", ["wrong_column\n", ""])
def test_optional_empty_table_still_requires_successful_parse_and_schema(tmp_path, contents):
    from mining_pipeline.core.datasets.tabular_normalization import normalize_table

    source = tmp_path / "invalid.csv"
    source.write_text(contents)
    with pytest.raises(ValueError):
        normalize_table(
            source,
            family="drilling_lithology",
            declaration={},
            required_columns={"hole_id"},
            allow_empty=True,
            cache_root=tmp_path / "cache",
        )
    assert not list((tmp_path / "cache").rglob("dataset.json"))
