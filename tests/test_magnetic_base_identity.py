import hashlib
import json
import shutil
from datetime import timedelta, timezone
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import Point

from mining_pipeline.core.datasets.files import dataset_files
from mining_pipeline.core.magnetics.acquisition import discover_campaign
from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from mining_pipeline.core.magnetics.corrections import apply_base_correction, parse_base_files


def _gsm(path, values, *, day=1, start=0, header=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    date = f"/ID 1 file 01survey.b {day:02d} IX 26\n" if header else ""
    rows = []
    for seconds, value in enumerate(values, start=start):
        stamp = pd.Timestamp("2026-09-01") + pd.Timedelta(seconds=seconds)
        rows.append(f"{stamp:%H%M%S}.0 {value:.3f} 99")
    path.write_text(date + "/time nT sq\n" + "\n".join(rows) + "\n", encoding="utf8")
    return path


def test_discovery_identifies_entire_shapefile_and_retains_exact_copy_provenance(tmp_path):
    for name, magnetic in (("a", 59000.0), ("b", 59500.0)):
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"Mag": [magnetic], "Date": ["2026/09/01"], "Time": ["00:00:01"]},
            geometry=[Point(500_000, 5_500_000)],
            crs=32649,
        )
        frame.to_file(tmp_path / f"{name}.shp")
    original = tmp_path / "a.shp"
    for component in dataset_files(original):
        shutil.copy2(component, tmp_path / f"copy{component.suffix}")

    inputs = discover_campaign(tmp_path)

    assert len(inputs.point_survey) == 2
    assert sorted(gpd.read_file(path)["Mag"].iloc[0] for path in inputs.point_survey) == [
        59000,
        59500,
    ]
    assert tmp_path / "copy.shp" in inputs.duplicates


def test_discovery_keeps_identical_headerless_base_bytes_on_independent_dates(tmp_path):
    (tmp_path / "flight.magdata").write_bytes(b"native survey")
    for day in (1, 2):
        _gsm(tmp_path / f"2026.09.{day:02d}" / "Base.txt", [59000, 59001], header=False)

    inputs = discover_campaign(tmp_path)
    base = parse_base_files(inputs.base)

    assert len(inputs.base) == 2
    assert base["timestamp_utc"].dt.day.tolist() == [1, 1, 2, 2]
    assert len(base.attrs["base_sources"]) == 2


def test_equal_bytes_in_different_acquisition_roles_are_not_duplicates(tmp_path):
    (tmp_path / "flight.magdata").write_bytes(b"native")
    base, navigation = tmp_path / "base" / "record.csv", tmp_path / "navigation" / "record.csv"
    for path in (base, navigation):
        path.parent.mkdir()
        path.write_text("timestamp_utc,mag_nt\n2026-09-01T00:00:00Z,59000\n")
    inputs = discover_campaign(tmp_path)
    assert inputs.base == (base,)
    assert inputs.navigation == (navigation,)


@pytest.mark.parametrize("difference", [0.0, 0.4])
def test_similar_field_values_do_not_identify_an_acquisition_date(tmp_path, difference):
    a = _gsm(tmp_path / "a.txt", [59000, 59001, 59002], day=1)
    b = _gsm(
        tmp_path / "b.txt", [59000 + difference, 59001 + difference, 59002 + difference], day=2
    )
    base = parse_base_files((a, b))
    assert base["timestamp_utc"].dt.day.tolist() == [1, 1, 1, 2, 2, 2]
    np.testing.assert_allclose(
        base["mag_nt"].to_numpy(),
        [59000, 59001, 59002, 59000 + difference, 59001 + difference, 59002 + difference],
        rtol=0,
        atol=1e-6,
    )
    assert base["base_time_basis"].str.contains("unverified", case=False).all()
    assert not base["base_time_basis"].str.contains("GPS", case=False).any()


def test_overlapping_base_exports_preserve_unique_tails_and_row_provenance(tmp_path):
    a = _gsm(tmp_path / "a_short.txt", [59000, 59001, 59002])
    b = _gsm(tmp_path / "b_long.txt", [59000, 59001, 59002, 59003, 59004])
    base = parse_base_files((a, b))
    assert base["mag_nt"].tolist() == [59000, 59001, 59002, 59003, 59004]
    assert set(base.iloc[0]["base_source"].split(";")) == {a.name, b.name}
    assert base.iloc[-1]["base_source"] == b.name
    assert len(base.attrs["base_sources"]) == 2
    assert len(base.iloc[0]["base_source_records"].split(";")) == 2
    assert len(base.iloc[-1]["base_source_records"].split(";")) == 1


def test_exact_base_copies_share_readings_and_retain_both_hashed_sources(tmp_path):
    a = _gsm(tmp_path / "a.txt", [59000, 59001, 59002])
    b = tmp_path / "copy.txt"
    shutil.copy2(a, b)
    base = parse_base_files((a, b))
    assert len(base) == 3
    assert len(base.attrs["base_sources"]) == 1
    source = next(iter(base.attrs["base_sources"].values()))
    assert set(source["paths"]) == {str(a.resolve()), str(b.resolve())}
    assert source["source_sha256"] == hashlib.sha256(a.read_bytes()).hexdigest()
    assert base["base_source_records"].str.split(";").str.len().eq(1).all()


@pytest.mark.parametrize("size", [3, 401])
def test_all_aligned_field_values_use_an_absolute_conflict_tolerance(tmp_path, size):
    values = np.arange(size, dtype=float) * 0.01 + 59000
    changed = values.copy()
    index = (
        next(
            i
            for i in range(12, size)
            if i not in np.linspace(0, size - 1, min(200, size), dtype=int)
        )
        if size > 12
        else 1
    )
    changed[index] += 0.4
    a = _gsm(tmp_path / "a.txt", values)
    b = _gsm(tmp_path / "b.txt", changed)
    with pytest.raises(MagneticCampaignError, match="copies conflict"):
        parse_base_files((a, b))


@pytest.mark.parametrize("hours", [-7, 7])
def test_clock_shift_requires_declared_offset_and_preserves_its_basis(tmp_path, hours):
    local, utc = tmp_path / "local.csv", tmp_path / "utc.csv"
    for path, offset in ((local, hours), (utc, 0)):
        instant = pd.Timestamp("2026-09-01T00:00:00Z").tz_convert(timezone(timedelta(hours=offset)))
        pd.DataFrame(
            {
                "timestamp_utc": [
                    (instant + pd.Timedelta(seconds=seconds)).isoformat() for seconds in (0, 10)
                ],
                "mag_nt": [59000.0, 59002.0],
                "base_time_basis": [f"Independent acquisition clock declaration UTC{offset}"] * 2,
            }
        ).to_csv(path, index=False)
    base = parse_base_files((local, utc))
    assert base["timestamp_utc"].dt.hour.tolist() == [0, 0]
    assert base["base_time_basis"].str.contains("Independent acquisition clock declaration").all()
    assert set(base["base_source"].iloc[0].split(";")) == {local.name, utc.name}
    observations = pd.DataFrame(
        {"timestamp_utc": ["2026-09-01T00:00:05Z"], "platform_corrected_nt": [59100.0]}
    )
    corrected, metrics = apply_base_correction(
        observations, base, CampaignSettings(target_epsg=32649)
    )
    assert corrected["base_mag_nt"].tolist() == [59001.0]
    assert corrected["diurnal_corrected_nt"].tolist() == [59100.0]
    assert metrics["base_coverage_fraction"] == 1.0


def test_shifted_undeclared_instrument_clocks_remain_two_series(tmp_path):
    a = _gsm(tmp_path / "early.txt", [59000, 59001, 59002])
    b = _gsm(tmp_path / "late.txt", [59000, 59001, 59002], start=7 * 3600)
    base = parse_base_files((a, b))
    assert base["timestamp_utc"].dt.hour.tolist() == [0, 0, 0, 7, 7, 7]
    assert not base["base_reconciliation"].str.contains("earliest|shift|GPS", case=False).any()


@pytest.mark.parametrize("declared_basis", [False, True])
def test_naive_normalized_timestamp_is_labelled_as_an_assumption(tmp_path, declared_basis):
    path = tmp_path / "base.csv"
    path.write_text(
        "timestamp_utc,mag_nt" + (",base_time_basis" if declared_basis else "") + "\n"
        "2026-09-01T00:00:00,59000" + ("," if declared_basis else "") + "\n"
    )
    base = parse_base_files((path,))
    assert "unverified" in base["base_time_basis"].iloc[0].lower()


def test_unusable_base_records_are_counted_and_never_reach_the_correction(tmp_path):
    invalid = tmp_path / "invalid_base.csv"
    pd.DataFrame(
        {"timestamp_utc": ["bad", "2026-09-01T00:00:02Z"], "mag_nt": ["bad", "inf"]}
    ).to_csv(invalid, index=False)
    with pytest.raises(MagneticCampaignError, match="no valid UTC field values"):
        parse_base_files((invalid,))

    valid = tmp_path / "valid_base.csv"
    pd.DataFrame(
        {
            "timestamp_utc": pd.date_range("2026-09-01T00:00:00Z", periods=5, freq="s").strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            "mag_nt": [59000.0, np.inf, 59000.2, np.nan, 59000.4],
        }
    ).to_csv(valid, index=False)
    base = parse_base_files((invalid, valid))

    assert base.mag_nt.tolist() == [59000.0, 59000.2, 59000.4]
    assert base.attrs["base_qc"]["base_invalid_rejected"] == 4
    assert base.attrs["base_qc"]["base_sources_without_valid_records"] == '["invalid_base.csv"]'
    rejected = {
        Path(source["paths"][0]).name: source["invalid_records"]
        for source in base.attrs["base_sources"].values()
    }
    assert rejected == {"invalid_base.csv": 2, "valid_base.csv": 2}


def test_an_undatable_base_copy_is_set_aside_without_losing_the_dated_one(tmp_path):
    """Nergui Undur's Heseg Uul Hoid folder holds the 09.06 base twice: once in its dated day
    folder, once byte for byte in an undated Base_Station folder. The copy that cannot be placed
    in time is set aside with its reason; only when no base can be read does the campaign stop."""

    dated = _gsm(tmp_path / "2026.09.06" / "Base.txt", [59000, 59001, 59002], header=False)
    undated = tmp_path / "Base_Station" / "Base.txt"
    undated.parent.mkdir()
    undated.write_bytes(dated.read_bytes())

    base = parse_base_files((dated, undated))

    assert len(base) == 3 and base["timestamp_utc"].dt.day.unique().tolist() == [6]
    (rejected,) = base.attrs["base_rejected_sources"]
    assert Path(rejected["paths"][0]).parent.name == "Base_Station"
    assert "no dated /ID header" in rejected["reason"]
    assert "same bytes as" in rejected["reason"] and "2026.09.06" in rejected["reason"]
    assert base.attrs["base_qc"]["base_sources_rejected"] == 1
    with pytest.raises(MagneticCampaignError, match="no dated /ID header"):
        parse_base_files((undated,))


def test_each_base_record_is_taken_about_the_level_its_station_stood_at(tmp_path):
    """Two days' base records from stations 300 nT apart correct only the change in time.

    One level for both would shift the first day's readings up and the second day's down by
    half the difference between the two stations' local fields.
    """

    ramp = np.linspace(0.0, 20.0, 600)
    first = _gsm(tmp_path / "2026.09.01" / "base_a.txt", 59_000.0 + ramp, day=1)
    second = _gsm(tmp_path / "2026.09.02" / "base_b.txt", 59_300.0 - ramp, day=2)
    base = parse_base_files((first, second))
    readings = pd.DataFrame(
        {
            "timestamp_utc": pd.to_datetime(
                ["2026-09-01T00:05:00Z", "2026-09-02T00:05:00Z"], utc=True
            ),
            "platform_corrected_nt": [58_900.0, 58_900.0],
        }
    )

    corrected, metrics = apply_base_correction(readings, base, CampaignSettings(target_epsg=32649))

    # 300 s into each 600 s record the station has moved 10 nT, to its own median.
    np.testing.assert_allclose(corrected["diurnal_variation_nt"], [0.0, 0.0], atol=0.05)
    np.testing.assert_allclose(corrected["diurnal_corrected_nt"], 58_900.0, atol=0.05)
    np.testing.assert_allclose(corrected["base_mag_nt"], [59_010.0, 59_290.0], atol=0.05)
    levels = json.loads(metrics["base_record_levels_nt"])
    assert levels == pytest.approx({"base_a.txt": 59_010.0, "base_b.txt": 59_290.0}, abs=0.05)
    assert metrics["base_reference_nt"] == pytest.approx(59_150.0, abs=0.05)


def test_base_records_are_counted_by_content_not_by_file_name(tmp_path):
    """Three days' records all named Base.txt count three; a byte copy of one counts once.

    Khetsuu Khutul names nearly every day's record Base.txt or base.txt, and counting names
    reported its 32 records as 7.
    """

    ramp = np.linspace(0.0, 5.0, 120)
    days = [
        _gsm(tmp_path / f"2026.09.0{day}" / "Base.txt", 59_000.0 + 10 * day + ramp, day=day)
        for day in (1, 2, 3)
    ]
    copy = tmp_path / "2026.09.01" / "Base-copy.txt"
    shutil.copy2(days[0], copy)
    base = parse_base_files((*days, copy))
    readings = pd.DataFrame(
        {
            "timestamp_utc": pd.to_datetime(
                [f"2026-09-0{day}T00:01:00Z" for day in (1, 2, 3)], utc=True
            ),
            "platform_corrected_nt": [58_900.0] * 3,
        }
    )

    _corrected, metrics = apply_base_correction(readings, base, CampaignSettings(target_epsg=32649))

    assert metrics["base_source_count"] == 3
