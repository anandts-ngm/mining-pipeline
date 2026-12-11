"""Different file containers must preserve the same magnetic observations."""

import json

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import box

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.magnetics import acquisition, qaqc
from mining_pipeline.core.magnetics.contracts import CampaignInputs, CampaignSettings, ExportSet
from tests.helpers.code_edits import add_comment
from tests.helpers.rasters import write_raster as _write_test_raster


def survey():
    from pyproj import Transformer

    n = 120
    lon, lat = Transformer.from_crs(32646, 4326, always_xy=True).transform(
        np.full(n, 450000), 5100000 + np.arange(n) * 5
    )
    return pd.DataFrame(
        {
            "Counter": np.arange(n),
            "Date": "2025/11/02",
            "Time": pd.date_range("2025-11-02T04:00:00Z", periods=n, freq="s").strftime(
                "%H:%M:%S.%f"
            ),
            "Latitude": lat,
            "Longitude": lon,
            "Mag": 58000 + np.arange(n) * 0.01,
            "MagValid": 1,
            "Track": 0.0,
            "Altitude": 1100.0,
            "SpeedOverGround": 9.7,
            "LocationSource": "G",
        }
    )


def test_independent_tabular_survey_is_not_discarded_beside_native(tmp_path):
    native = tmp_path / "flight.magdata"
    native.write_bytes(b"native")
    additional = tmp_path / "additional.csv"
    survey().to_csv(additional, index=False)
    inputs = acquisition.discover_campaign(tmp_path)
    assert set(inputs.survey) == {native, additional}
    assert additional not in inputs.ignored


def test_binary_flight_log_does_not_abort_magnetic_discovery(tmp_path):
    log = tmp_path / "DJIFlightRecord_2026-09-27.txt"
    log.write_bytes(b"\x00\x01\x02\xb4\x00\x00flight record")
    readings = tmp_path / "survey.csv"
    survey().to_csv(readings, index=False)
    inputs = acquisition.discover_campaign(tmp_path)
    assert inputs.survey == (readings,)
    assert log in inputs.ignored


def test_supplied_converter_export_preserves_rows_with_unquoted_nmea(tmp_path):
    from mining_pipeline.core.magnetics.normalization import normalize_source

    path = tmp_path / "supplied.csv"
    path.write_text(
        "Counter,Date,Time,Latitude,Longitude,Mag,MagValid,LocationSource,GgaSentence,RmcSentence\n"
        "1,2026/09/27,08:00:00.100,49.2,113.5,58001,1,I,,\n"
        "2,2026/09/27,08:00:00.200,49.2,113.5,58002,1,G,'$GNGGA,080000,4912.0,N','$GNRMC,080000,A'\n",
        encoding="utf8",
    )
    result = normalize_source(path)
    assert result.observations.mag_nt.tolist() == [58001, 58002]
    assert result.observations.location_source.tolist() == ["I", "G"]
    assert result.observations.counter.tolist() == [1, 2]


@pytest.mark.parametrize("extension", ["csv", "parquet", "gpkg"])
def test_adapters_preserve_observations_and_quality_flags(tmp_path, extension):
    from mining_pipeline.core.magnetics.normalization import normalize_source

    raw = survey()
    raw.loc[0, "MagValid"] = 0
    raw.loc[1, "Mag"] = np.nan
    path = tmp_path / ("survey." + extension)
    if extension == "gpkg":
        gpd.GeoDataFrame(
            raw, geometry=gpd.points_from_xy(raw.Longitude, raw.Latitude), crs=4326
        ).to_crs(32646).to_file(path, layer="survey")  # ty: ignore[no-matching-overload]
    elif extension == "parquet":
        raw.to_parquet(path, index=False)
    else:
        raw.to_csv(path, index=False)
    result = normalize_source(path)
    values = result.observations
    assert len(values) == len(raw)
    np.testing.assert_allclose(values.mag_nt, raw.Mag, equal_nan=True)
    np.testing.assert_allclose(values.latitude, raw.Latitude)
    assert values.timestamp_utc.iloc[0] == pd.Timestamp("2025-11-02T04:00:00Z")
    assert values.mag_valid.iloc[0] == 0
    assert values.source_record.nunique() == len(raw)
    assert values.source_id.nunique() == 1
    assert result.metadata["units"]["mag_nt"] == "nT"
    assert result.metadata["validation"]["missing_or_invalid_field"] == 1
    assert result.metadata["vertical_reference"] == "unspecified"
    if extension == "gpkg":
        assert result.metadata["source_crs"] == ["EPSG:32646"]


def test_source_cache_checks_content_and_invalidates_changed_input(tmp_path, monkeypatch):
    from mining_pipeline.core.magnetics import normalization

    source = tmp_path / "survey.csv"
    survey().to_csv(source, index=False)
    cache = tmp_path / "cache"
    first = normalization.normalize_source(source, cache_root=cache)
    reader = normalization._read_source
    monkeypatch.setattr(
        normalization,
        "_read_source",
        lambda *a, **kw: pytest.fail("unchanged source was parsed again"),
    )
    second = normalization.normalize_source(source, cache_root=cache)
    assert second.cache_reused
    pd.testing.assert_frame_equal(first.observations, second.observations)
    monkeypatch.setattr(normalization, "_read_source", reader)
    assert first.artifact is not None
    first.artifact.write_bytes(b"corrupt parquet")
    repaired = normalization.normalize_source(source, cache_root=cache)
    assert not repaired.cache_reused
    changed = survey()
    changed.loc[0, "Mag"] += 7
    changed.to_csv(source, index=False)
    updated = normalization.normalize_source(source, cache_root=cache)
    assert updated.metadata["source_id"] != first.metadata["source_id"]
    assert updated.observations.mag_nt.iloc[0] == pytest.approx(58007)


def test_airborne_dataset_uses_shared_portable_storage(tmp_path):
    from mining_pipeline.core.datasets.normalized_data import load_dataset
    from mining_pipeline.core.magnetics.normalization import normalize_source

    source = tmp_path / "survey.csv"
    original = survey()
    original.to_csv(source, index=False)
    normalized = normalize_source(source, cache_root=tmp_path / "cache")
    assert normalized.artifact is not None
    dataset = load_dataset(normalized.artifact.parent, family="magnetic_observations")
    pd.testing.assert_frame_equal(dataset.frame("observations"), normalized.observations)
    assert dataset.metadata["units"]["mag_nt"] == "nT"
    source.unlink()
    portable = tmp_path / "portable.parquet"
    portable.write_bytes(normalized.artifact.read_bytes())
    loaded = normalize_source(portable, cache_root=tmp_path / "portable_cache")
    np.testing.assert_array_equal(loaded.observations.mag_nt, normalized.observations.mag_nt)
    assert loaded.metadata["source_id"] == normalized.metadata["source_id"]


def test_residual_field_cannot_masquerade_as_measured_tmi(tmp_path):
    from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
    from mining_pipeline.core.magnetics.normalization import normalize_source

    frame = survey().rename(columns={"Mag": "rtp_nt"})
    path = tmp_path / "rtp.csv"
    frame.to_csv(path, index=False)
    with pytest.raises(MagneticCampaignError, match="measured total field"):
        normalize_source(path)


def test_native_and_point_reexport_use_same_preparation(tmp_path):
    from mining_pipeline.core.magnetics.normalization import normalize_campaign

    raw = survey()
    converted = tmp_path / "converted.csv"
    raw.to_csv(converted, index=False)
    native = tmp_path / "flight.magdata"
    native.write_bytes(b"native")
    export = ExportSet(
        native,
        sha256_file(native),
        "converter",
        tmp_path,
        converted,
        tmp_path / "absent100.parquet",
        tmp_path / "absent1000.parquet",
        tmp_path / "cache.json",
    )
    vector = tmp_path / "reexport.gpkg"
    gpd.GeoDataFrame(
        raw, geometry=gpd.points_from_xy(raw.Longitude, raw.Latitude), crs=4326
    ).to_file(vector, layer="survey")  # ty: ignore[no-matching-overload]
    inputs = CampaignInputs(tmp_path, (native,), point_survey=(vector,))
    normalized = normalize_campaign(inputs, (export,), cache_root=tmp_path / "normalized")
    assert normalized.records[1]["new_rows"] == 0
    assert normalized.records[1]["rows"] == len(raw)
    boundary = gpd.GeoDataFrame(geometry=[box(449900, 5099900, 450100, 5101000)], crs=32646)  # ty: ignore[no-matching-overload]
    settings = CampaignSettings(
        target_epsg=32646,
        production_speed_max_knots=20,
        line_min_duration_s=45,
        line_min_length_m=500,
    )
    a = qaqc.prepare_survey(
        inputs, (), boundary=boundary, dem_path=None, settings=settings, normalized=normalized
    )
    point_only = normalize_campaign(CampaignInputs(tmp_path, (), point_survey=(vector,)), ())
    b = qaqc.prepare_survey(
        CampaignInputs(tmp_path, (), point_survey=(vector,)),
        (),
        boundary=boundary,
        dem_path=None,
        settings=settings,
        normalized=point_only,
    )
    np.testing.assert_allclose(a[0].mag_nt, b[0].mag_nt)
    np.testing.assert_allclose(a[0].geometry.x, b[0].geometry.x)
    assert len(a[0]) == len(raw)


@pytest.mark.parametrize("unit_column", ["mag_unit", "MAG_UNIT"])
def test_quality_unknown_units_and_conflicting_fields_are_not_guessed(tmp_path, unit_column):
    from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
    from mining_pipeline.core.magnetics.normalization import normalize_source

    raw = survey()
    raw["MagValid"] = raw.MagValid.astype(object)
    raw.loc[0, "MagValid"] = "unreadable"
    raw[unit_column] = "uT"
    raw["Mag"] /= 1000
    source = tmp_path / "units.csv"
    raw.to_csv(source, index=False)
    result = normalize_source(source)
    assert pd.isna(result.observations.mag_valid.iloc[0])
    assert result.observations.mag_valid_recorded.iloc[0]
    assert result.observations.mag_nt.iloc[0] == pytest.approx(58000)
    raw["mag_nt"] = 1.0
    raw.to_csv(source, index=False)
    with pytest.raises(MagneticCampaignError, match="conflicting"):
        normalize_source(source)


def test_reexports_keep_distinct_instruments_and_changed_quality(tmp_path):
    from mining_pipeline.core.magnetics.normalization import normalize_campaign

    raw = survey()
    raw["instrument_id"] = "A"
    first, second = tmp_path / "one.csv", tmp_path / "two.csv"
    raw.to_csv(first, index=False)
    changed = raw.copy()
    changed.loc[0, "instrument_id"] = "B"
    changed.loc[1, "MagValid"] = 0
    changed.to_csv(second, index=False)
    result = normalize_campaign(CampaignInputs(tmp_path, (first, second)), ())
    assert [r["new_rows"] for r in result.records] == [120, 2]
    assert result.sources[1].observations.source_record.tolist() == [":0", ":1"]


def test_cache_identity_survives_relocation_and_reader_changes_invalidate(tmp_path, monkeypatch):
    from mining_pipeline.core.magnetics.normalization import normalize_source

    source = tmp_path / "one.csv"
    survey().to_csv(source, index=False)
    first = normalize_source(source, cache_root=tmp_path / "cache")
    copy = tmp_path / "renamed.csv"
    copy.write_bytes(source.read_bytes())
    relocated = normalize_source(copy, cache_root=tmp_path / "cache")
    assert relocated.source == copy and relocated.cache_reused
    assert relocated.metadata["source_id"] == first.metadata["source_id"]
    # The survey's columns are recognised by a module the normalizer reaches only through its
    # imports, which no list of reader files named.
    add_comment(monkeypatch, "core/magnetics/field_columns.py")
    changed = normalize_source(copy, cache_root=tmp_path / "cache")
    assert not changed.cache_reused
    assert changed.artifact is not None and first.artifact is not None
    assert changed.artifact.parent != first.artifact.parent


def test_supplied_lines_and_detected_paths_both_reach_preparation(tmp_path):
    first, second = tmp_path / "acquisition.csv", tmp_path / "assigned.parquet"
    raw = survey()
    raw.to_csv(first, index=False)
    assigned = survey()
    assigned["Longitude"] += 0.001
    assigned["line_id"] = "MAG-L001"
    assigned["block_id"] = "MAG-B01"
    assigned.to_parquet(second, index=False)
    inputs = CampaignInputs(tmp_path, (first, second))
    boundary = gpd.GeoDataFrame(geometry=[box(449900, 5099900, 450300, 5101000)], crs=32646)  # ty: ignore[no-matching-overload]
    settings = CampaignSettings(
        target_epsg=32646,
        production_speed_max_knots=20,
        line_min_duration_s=45,
        line_min_length_m=500,
    )
    result = qaqc.prepare_survey(inputs, (), boundary=boundary, dem_path=None, settings=settings)
    assert len(result[0]) == 240
    assert result[1].line_id.is_unique
    assert result[0].source_id.nunique() == 2
    assert result[-1]["normalized_unique_rows"] == 240


def test_counter_and_date_identify_reexport_with_lost_hour_without_filling_time(tmp_path):
    from mining_pipeline.core.magnetics.normalization import normalize_campaign

    first, second = tmp_path / "native_export.csv", tmp_path / "point_export.csv"
    raw = survey()
    raw.to_csv(first, index=False)
    raw["Time"] = raw.Time.str[3:]
    raw.to_csv(second, index=False)
    result = normalize_campaign(
        CampaignInputs(tmp_path, (first, second)), (), cache_root=tmp_path / "cache"
    )
    assert result.records[1]["native_duplicates"] == 120
    assert result.records[1]["new_rows"] == 0
    assert result.records[1]["metadata"]["validation"]["unresolved_timestamp"] == 120
    assert result.sources[1].artifact is not None
    saved = pd.read_parquet(result.sources[1].artifact)
    assert saved.timestamp_utc.isna().all()


def test_same_counter_on_same_day_at_different_times_is_not_a_duplicate(tmp_path):
    from mining_pipeline.core.magnetics.normalization import normalize_campaign

    first, second = tmp_path / "first.csv", tmp_path / "second.csv"
    raw = survey()
    raw.to_csv(first, index=False)
    raw["Time"] = "05" + raw.Time.str[2:]
    raw.to_csv(second, index=False)
    result = normalize_campaign(CampaignInputs(tmp_path, (first, second)), ())
    assert [r["new_rows"] for r in result.records] == [120, 120]


def test_ambiguous_counter_match_retains_incomplete_source_records(tmp_path):
    from mining_pipeline.core.magnetics.normalization import normalize_campaign

    first, second = tmp_path / "repeated_acquisitions.csv", tmp_path / "incomplete.csv"
    early = survey()
    late = early.copy()
    late["Time"] = "05" + late.Time.str[2:]
    pd.concat([early, late], ignore_index=True).to_csv(first, index=False)
    early["Time"] = early.Time.str[3:]
    early.to_csv(second, index=False)
    result = normalize_campaign(CampaignInputs(tmp_path, (first, second)), ())
    assert [r["new_rows"] for r in result.records] == [240, 120]
    assert result.sources[1].observations.timestamp_utc.isna().all()


def _prepare_all(inputs, *, dem=None, settings=None):
    boundary = gpd.GeoDataFrame(geometry=[box(449900, 5099900, 450400, 5101000)], crs=32646)  # ty: ignore[no-matching-overload]
    return qaqc.prepare_survey(
        inputs,
        (),
        boundary=boundary,
        dem_path=dem,
        settings=settings or CampaignSettings(target_epsg=32646, survey_selection="all_valid"),
    )


@pytest.mark.parametrize("assigned", [False, True])
def test_review_clearance_and_height_rules_do_not_depend_on_supplied_line_ids(tmp_path, assigned):
    from rasterio.transform import from_origin

    dem = tmp_path / "terrain.tif"
    _write_test_raster(
        dem,
        height=140,
        width=60,
        count=1,
        dtype="float32",
        crs=32646,
        transform=from_origin(449900, 5101100, 10, 10),
        values=np.full((140, 60), 1095, dtype="float32"),
        indexes=1,
    )
    raw = survey()
    raw.loc[60:, "Altitude"] = 1145
    raw.loc[119, "Altitude"] = np.nan
    if assigned:
        raw["line_id"] = "L1"
    source = tmp_path / "survey.csv"
    raw.to_csv(source, index=False)
    result = _prepare_all(
        CampaignInputs(tmp_path, (source,)),
        dem=dem,
        settings=CampaignSettings(
            target_epsg=32646,
            survey_selection="all_valid",
            minimum_terrain_clearance_m=20,
            terrain_clearance_basis="Explicit test cutoff",
        ),
    )
    assert result[0].source_record.tolist() == [f":{i}" for i in range(60, 119)]
    assert result[0].agl_m.eq(50).all()
    assert result[-1]["below_minimum_terrain_clearance_removed"] == 60
    records = json.loads(result[-1]["measurement_selection_sources"])
    assert sum(r["missing_bracketed_height"] for r in records) == 1


@pytest.mark.parametrize("identity", ["instrument_id", "correction_history", "vertical_reference"])
def test_review_preparation_preserves_measurements_with_distinct_metadata(tmp_path, identity):
    first, second = tmp_path / "a.csv", tmp_path / "b.csv"
    raw = survey()
    raw[identity] = "A"
    raw.to_csv(first, index=False)
    raw[identity] = "B"
    raw.to_csv(second, index=False)
    result = _prepare_all(CampaignInputs(tmp_path, (first, second)))
    assert len(result[0]) == 240
    assert set(result[0][identity]) == {"A", "B"}


def test_review_portable_normalized_parquet_preserves_quality_and_provenance(tmp_path):
    from mining_pipeline.core.magnetics.normalization import normalize_source

    raw = survey().drop(columns="MagValid")
    raw["line_id"] = "L1"
    source = tmp_path / "source.csv"
    raw.to_csv(source, index=False)
    normalized = normalize_source(source, cache_root=tmp_path / "cache")
    assert normalized.artifact is not None
    portable = tmp_path / "portable.parquet"
    portable.write_bytes(normalized.artifact.read_bytes())
    loaded = normalize_source(portable, cache_root=tmp_path / "loaded_cache")
    pd.testing.assert_frame_equal(loaded.observations, normalized.observations)
    assert loaded.metadata["source_id"] == normalized.metadata["source_id"]
    assert normalize_source(portable, cache_root=tmp_path / "loaded_cache").cache_reused
    before = _prepare_all(CampaignInputs(tmp_path, (source,)))
    after = _prepare_all(CampaignInputs(tmp_path, (portable,)))
    assert len(after[0]) == 120
    assert not after[0].mag_valid_recorded.any()
    pd.testing.assert_series_equal(before[0].source_record, after[0].source_record)
    np.testing.assert_allclose(before[0].mag_nt, after[0].mag_nt)


@pytest.mark.parametrize("extension", ["csv", "gpkg"])
@pytest.mark.parametrize("unit_column", ["mag_unit", "MAG_UNIT"])
def test_review_conflicting_unit_declarations_are_rejected_in_every_container(
    tmp_path, extension, unit_column
):
    from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
    from mining_pipeline.core.magnetics.normalization import normalize_source

    raw = survey().rename(columns={"Mag": "mag_nt"})
    raw[unit_column] = "uT"
    source = tmp_path / ("survey." + extension)
    if extension == "gpkg":
        gpd.GeoDataFrame(
            raw, geometry=gpd.points_from_xy(raw.Longitude, raw.Latitude), crs=4326
        ).to_file(source, layer="survey")  # ty: ignore[no-matching-overload]
    else:
        raw.to_csv(source, index=False)
    with pytest.raises(MagneticCampaignError, match="unit declaration conflicts"):
        normalize_source(source)


def test_review_single_reading_line_survives_as_point_geometry(tmp_path):
    raw = survey()
    raw["line_id"] = "main"
    raw.loc[119, "line_id"] = "single"
    source = tmp_path / "survey.gpkg"
    gpd.GeoDataFrame(
        raw, geometry=gpd.points_from_xy(raw.Longitude, raw.Latitude), crs=4326
    ).to_file(source, layer="survey")  # ty: ignore[no-matching-overload]
    result = _prepare_all(CampaignInputs(tmp_path, (), point_survey=(source,)))
    assert len(result[0]) == len(raw)
    assert set(result[0].line_id) == set(result[1].line_id)
    assert result[1].set_index("line_id").loc["single"].geometry.geom_type == "Point"
    np.testing.assert_allclose(sorted(result[0].mag_nt), sorted(raw.Mag))


@pytest.mark.parametrize("with_native", [False, True])
def test_review_empty_non_survey_csv_is_accounted_for_without_blocking_discovery(
    tmp_path, with_native
):
    source = tmp_path / ("flight.magdata" if with_native else "flight.csv")
    if with_native:
        source.write_bytes(b"native")
    else:
        survey().to_csv(source, index=False)
    note = tmp_path / "notes.csv"
    note.write_bytes(b"")
    inputs = acquisition.discover_campaign(tmp_path)
    assert inputs.survey == (source,)
    assert note in inputs.ignored


def test_normalized_reader_validates_the_shared_contract_and_refuses_earlier_contracts(tmp_path):
    import pyarrow as arrow
    import pyarrow.parquet as parquet

    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
    from mining_pipeline.core.magnetics.normalization import normalize_source

    source = tmp_path / "survey.csv"
    survey().to_csv(source, index=False)
    normalized = normalize_source(source, cache_root=tmp_path / "cache")
    assert normalized.artifact is not None
    stored = parquet.read_table(normalized.artifact)
    key = b"mining_pipeline.normalized_data"
    contract = json.loads((stored.schema.metadata or {})[key])

    def write(path, frame, metadata):
        path.parent.mkdir(parents=True, exist_ok=True)
        table = arrow.Table.from_pandas(frame, preserve_index=False)
        parquet.write_table(
            table.replace_schema_metadata({**(table.schema.metadata or {}), **metadata}), path
        )
        return path

    altered = stored.to_pandas()
    altered.loc[0, "normalization_valid"] = False
    invalid = write(tmp_path / "invalid.parquet", altered, {key: json.dumps(contract).encode()})
    with pytest.raises(MagneticCampaignError, match="validation flags"):
        normalize_source(invalid)
    future = {**contract, "metadata": {**contract["metadata"], "schema_version": 999}}
    write(invalid, stored.to_pandas(), {key: json.dumps(future).encode()})
    with pytest.raises(MagneticCampaignError, match="schema"):
        normalize_source(invalid)

    # The same observations under the two contracts used before the shared dataset transport.
    embedded = write(
        tmp_path / "embedded" / "observations.parquet",
        normalized.observations,
        {b"mining_pipeline.magnetic_observations": json.dumps(normalized.metadata).encode()},
    )
    sidecar = write(tmp_path / "sidecar" / "observations.parquet", normalized.observations, {})
    (sidecar.parent / "dataset.json").write_text(
        json.dumps(
            {
                "metadata": normalized.metadata,
                "artifact": {"path": sidecar.name, "sha256": sha256_file(sidecar)},
            }
        ),
        encoding="utf8",
    )
    for earlier in (embedded, sidecar):
        with pytest.raises(MagneticCampaignError, match="current dataset contract"):
            normalize_source(earlier, cache_root=tmp_path / "earlier-cache")


def test_mutating_result_units_does_not_relabel_independent_raw_measurements(tmp_path, monkeypatch):
    from mining_pipeline.core.magnetics import normalization

    monkeypatch.setattr(normalization, "_UNITS", normalization._UNITS.copy())
    paths = []
    for name, reading in (("first.csv", 58001.0), ("second.csv", 58002.0)):
        path = tmp_path / name
        pd.DataFrame(
            {
                "Date": ["2025/11/02"],
                "Time": ["04:00:00.000"],
                "Latitude": [49.2],
                "Longitude": [113.5],
                "Mag": [reading],
                "MagValid": [1],
            }
        ).to_csv(path, index=False)
        paths.append(path)
    first = normalization.normalize_source(paths[0], cache_root=tmp_path / "cache")
    assert first.observations.mag_nt.tolist() == [58001.0]
    first.metadata["units"]["mag_nt"] = "T"
    second = normalization.normalize_source(paths[1], cache_root=tmp_path / "cache")
    assert second.observations.mag_nt.tolist() == [58002.0]
    assert second.metadata["units"]["mag_nt"] == "nT"


def test_missing_primary_source_preserves_file_error(tmp_path):
    from mining_pipeline.core.magnetics.normalization import normalize_source

    with pytest.raises(FileNotFoundError):
        normalize_source(tmp_path / "missing.csv", cache_root=tmp_path / "cache")


def test_filtering_all_supplied_readings_keeps_other_valid_acquisitions(tmp_path):
    first, second = tmp_path / "detected.csv", tmp_path / "supplied.csv"
    raw = survey()
    raw.to_csv(first, index=False)
    assigned = raw.copy()
    assigned["line_id"] = "L1"
    assigned["Longitude"] += 0.001
    assigned["Altitude"] = np.nan
    assigned.to_csv(second, index=False)
    result = _prepare_all(CampaignInputs(tmp_path, (first, second)))
    assert len(result[0]) == 120
    records = json.loads(result[-1]["measurement_selection_sources"])
    assert sum(r["missing_bracketed_height"] for r in records) == 120
    assert sum(r["selected_rows"] for r in records) == 120


def _survey_rows(observations):
    elapsed = pd.to_datetime(observations.timestamp_utc, utc=True) - pd.Timestamp(
        "2025-11-02T04:00:00Z"
    )
    return elapsed.dt.total_seconds().round().astype(int).to_numpy()


def _settings(selection):
    return CampaignSettings(
        target_epsg=32646,
        survey_selection=selection,
        production_speed_max_knots=20,
        line_min_duration_s=45,
        line_min_length_m=500,
    )


@pytest.mark.parametrize("selection", ["production_lines", "all_valid"])
@pytest.mark.parametrize("assigned", [False, True])
def test_recorded_uncertainty_and_geoid_separation_reach_every_prepared_reading(
    tmp_path, selection, assigned
):
    raw = survey()
    raw["uncertainty_nt"] = 17.0
    raw["HeightOverEllipsoid"] = -21.0
    if assigned:
        raw["line_id"] = "MAG-L001"
    source = tmp_path / "survey.csv"
    raw.to_csv(source, index=False)
    observations = _prepare_all(CampaignInputs(tmp_path, (source,)), settings=_settings(selection))[
        0
    ]
    assert len(observations) > 100
    assert observations.measurement_uncertainty_nt.eq(17.0).all()
    assert observations.geoid_separation_m.eq(-21.0).all()


@pytest.mark.parametrize("selection", ["production_lines", "all_valid"])
def test_geoid_separation_recorded_at_fixes_is_carried_to_the_readings_between_them(
    tmp_path, selection
):
    raw = survey()
    # MagArrow writes the GGA altitude and geoid separation on navigation fixes only.
    between = raw.index % 2 == 1
    raw["LocationSource"] = np.where(between, "I", "G")
    raw["HeightOverEllipsoid"] = np.where(between, np.nan, -21.0 + 0.001 * raw.index)
    raw.loc[between, "Altitude"] = np.nan
    source = tmp_path / "survey.csv"
    raw.to_csv(source, index=False)
    observations = _prepare_all(CampaignInputs(tmp_path, (source,)), settings=_settings(selection))[
        0
    ]
    rows = _survey_rows(observations)
    assert (rows % 2 == 1).sum() > 50
    np.testing.assert_allclose(observations.geoid_separation_m, -21.0 + 0.001 * rows)


_REJECTED = {30: ("Mag", np.inf), 40: ("Mag", np.nan), 50: ("MagValid", 0), 60: ("Mag", -5.0)}


# A converter export always carries MagValid and never line IDs, so it appears only that way.
@pytest.mark.parametrize(
    ("container", "assigned", "quality_recorded"),
    [
        *(
            (container, assigned, quality)
            for container in ("csv", "gpkg")
            for assigned in (False, True)
            for quality in (True, False)
        ),
        ("converter", False, True),
    ],
)
@pytest.mark.parametrize("selection", ["production_lines", "all_valid"])
def test_every_geometry_adapter_accepts_the_same_readings(
    tmp_path, container, assigned, selection, quality_recorded
):
    raw = survey()
    for row, (column, value) in _REJECTED.items():
        raw.loc[row, column] = value
    if not quality_recorded:
        raw = raw.drop(columns="MagValid")
    if assigned:
        raw["line_id"] = "MAG-L001"
    if container == "gpkg":
        source = tmp_path / "survey.gpkg"
        gpd.GeoDataFrame(
            raw, geometry=gpd.points_from_xy(raw.Longitude, raw.Latitude), crs=4326
        ).to_file(source, layer="survey")  # ty: ignore[no-matching-overload]
    else:
        if container == "converter":
            raw["GgaSentence"], raw["RmcSentence"] = "", ""
        source = tmp_path / "survey.csv"
        raw.to_csv(source, index=False)
    observations = _prepare_all(CampaignInputs(tmp_path, (source,)), settings=_settings(selection))[
        0
    ]
    rows = set(_survey_rows(observations))
    rejected = {
        row for row, (column, _) in _REJECTED.items() if column == "Mag" or quality_recorded
    }
    assert rows.isdisjoint(rejected)
    assert {29, 31, 39, 41, 49, 51, 59, 61} <= rows
    assert (50 in rows) is not quality_recorded
    assert np.isfinite(observations.mag_nt).all() and observations.mag_nt.gt(0).all()


@pytest.mark.parametrize("extension", ["csv", "parquet", "gpkg"])
@pytest.mark.parametrize("unit", ["µT", "μT", " µt ", "uT"])
def test_microtesla_spellings_convert_to_nanotesla_in_every_container(tmp_path, extension, unit):
    from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
    from mining_pipeline.core.magnetics.normalization import normalize_source

    def written(frame, name):
        path = tmp_path / f"{name}.{extension}"
        if extension == "gpkg":
            gpd.GeoDataFrame(
                frame, geometry=gpd.points_from_xy(frame.Longitude, frame.Latitude), crs=4326
            ).to_file(path, layer="survey")  # ty: ignore[no-matching-overload]
        elif extension == "parquet":
            frame.to_parquet(path, index=False)
        else:
            frame.to_csv(path, index=False, encoding="utf8")
        return path

    raw = survey()
    raw["Mag"] = 59.0
    raw["mag_unit"] = unit
    result = normalize_source(written(raw, "microtesla"))
    np.testing.assert_allclose(result.observations.mag_nt, 59000.0)
    with pytest.raises(MagneticCampaignError, match="unit declaration conflicts"):
        normalize_source(written(raw.rename(columns={"Mag": "mag_nt"}), "conflict"))
