"""GEM GSM-19 records as the field delivers them: clocks that step back, headers that keep the
day before, transfers that garble rows, and files under the campaign folders that hold no
readings the run can take."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from mining_pipeline.core.magnetics import acquisition, corrections, ground_readers
from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from mining_pipeline.products import magnetics_package
from tests.helpers.magnetics import GSM19W_V7_HEADER


def _walking_row(easting: float, northing: float, time: str) -> str:
    return f" {easting:010.2f}  {northing:010.2f}  001765  58400.00 99  000000.00 09 S {time} * *"


def test_a_short_step_back_keeps_the_day_and_only_midnight_starts_the_next(tmp_path):
    """Nudengiin Khar's Walk_007_0804.txt repeats a half-second time and Walk_006_0816.txt
    replays readings 28 s ahead; neither is the next day. A file running past midnight is."""

    path = tmp_path / "walk.txt"
    times = ["093234.0", "093234.5", "093234.0", "093235.0", "011035.0", "011007.0"]
    rows = [_walking_row(560_000.0 + i, 4_945_000.0 + i, t) for i, t in enumerate(times)]
    rows += [_walking_row(560_010.0, 4_945_010.0, "235959.0")]
    rows += [_walking_row(560_011.0, 4_945_011.0, "000001.0")]
    path.write_text(GSM19W_V7_HEADER + "\n".join(rows) + "\n", encoding="utf-8")

    frame = ground_readers._read_gsm_walking_file(path)

    days = frame["timestamp_utc"].dt.day.tolist()
    assert days == [2, 2, 2, 2, 2, 2, 2, 3]
    assert frame["timestamp_utc"].iloc[-1] == datetime(2025, 11, 3, 0, 0, 1, tzinfo=UTC)


BASE_HEADER = "/Gem Systems GSM-19 1104719 v7.0\n/ID 1 file 02survey.b   20VIII25\n/time nT sq \n"


def test_garbled_base_rows_are_skipped_and_listed_and_the_day_is_kept(tmp_path):
    """Base_0820.txt fuses two times, cuts rows short and writes a stray field; the other rows
    still correct the day instead of the whole file being set aside."""

    good = [f"0800{second:02d}.0  58653.{second:02d} 99" for second in range(0, 60, 5)]
    garbled = ["080107.080237.0  58653.38 99", "08080607.0  58652.18 99", "08", "0 99"]
    garbled += ["083327.0  5", "081 58654.20 99"]
    path = tmp_path / "Base Station" / "Base_0820.txt"
    path.parent.mkdir()
    path.write_text(BASE_HEADER + "\n".join(good[:6] + garbled + good[6:]) + "\n", "utf-8")

    frame = corrections.parse_base_files((path,))

    assert len(frame) == len(good)
    assert frame["timestamp_utc"].dt.date.astype(str).eq("2025-08-20").all()
    assert frame.attrs["base_rejected_sources"] == []
    assert frame.attrs["base_qc"]["base_malformed_rows_skipped"] == len(garbled)
    (source,) = frame.attrs["base_sources"].values()
    assert source["malformed_rows_skipped"] == len(garbled)


def test_a_base_file_of_garbled_rows_alone_names_why_it_holds_none(tmp_path):
    path = tmp_path / "base.txt"
    path.write_text(BASE_HEADER + "080107.080237.0  58653.38 99\n", "utf-8")

    with pytest.raises(MagneticCampaignError, match="no GSM-19W field rows; 1 unreadable row"):
        corrections.parse_base_files((path,))


def _stale_day_bases(folder):
    """Nudengiin Khar's files 42 and 43: the base wrote 23VIII25 on both, but file 43 was
    recorded the next day, so the two give different fields at the same times."""

    folder.mkdir(parents=True, exist_ok=True)
    for name, number, field in (("base_0823.txt", 42, "58657"), ("base_0824.txt", 43, "58664")):
        header = f"/Gem Systems GSM-19 1104719 v7.0\n/ID 1 file {number}      .b   23VIII25\n"
        rows = [f"0003{second:02d}.0  {field}.{second:02d} 99" for second in range(0, 60, 5)]
        (folder / name).write_text(header + "/time nT sq \n" + "\n".join(rows) + "\n", "utf-8")
    return tuple(sorted(folder.iterdir()))


BASIS = "file names and the walking records name the 24th"


def _declaring(dates: dict[str, str], basis: str = BASIS) -> CampaignSettings:
    return CampaignSettings(
        target_epsg=32647, base_record_dates=dates, base_record_dates_basis=basis
    )


def test_a_declared_day_places_a_base_record_whose_header_kept_the_day_before(tmp_path):
    paths = _stale_day_bases(tmp_path / "Base Station")
    with pytest.raises(MagneticCampaignError, match="base magnetometer copies conflict"):
        corrections.parse_base_files(paths)

    frame = corrections.parse_base_files(paths, _declaring({"base_0824.txt": "2025-08-24"}))

    days = frame.groupby(frame["timestamp_utc"].dt.date.astype(str))["base_source"].unique()
    assert {day: list(names) for day, names in days.items()} == {
        "2025-08-23": ["base_0823.txt"],
        "2025-08-24": ["base_0824.txt"],
    }
    moved = frame.loc[frame["base_source"].eq("base_0824.txt"), "base_time_basis"].unique()
    assert len(moved) == 1
    assert "declared day 2025-08-24 in place of the header day (2025-08-23)" in moved[0]
    assert BASIS in moved[0]
    by_name = {Path(s["paths"][0]).name: s for s in frame.attrs["base_sources"].values()}
    assert by_name["base_0824.txt"]["date_interpretation"]["declared_record_date"] == [
        "2025-08-24",
        BASIS,
    ]
    assert "declared_record_date" not in by_name["base_0823.txt"]["date_interpretation"]


def test_a_declared_day_for_a_record_outside_the_campaign_is_recorded_not_refused(tmp_path):
    """A licence declares its mis-dated records once; a campaign over one area or one day holds
    only some of them."""

    paths = _stale_day_bases(tmp_path / "Base Station")
    frame = corrections.parse_base_files(
        paths, _declaring({"BASE_0824.TXT": "2025-08-24", "base_0826.txt": "2025-08-26"})
    )

    qc = frame.attrs["base_qc"]
    assert json.loads(qc["base_record_dates_applied"]) == ["BASE_0824.TXT"]
    assert json.loads(qc["base_record_dates_absent"]) == ["base_0826.txt"]
    days = set(frame["timestamp_utc"].dt.date.astype(str))
    assert days == {"2025-08-23", "2025-08-24"}


def test_a_declared_name_matching_different_records_is_refused(tmp_path):
    paths = _stale_day_bases(tmp_path / "Base Station")
    other = tmp_path / "Another campaign" / "base_0824.txt"
    other.parent.mkdir()
    other.write_text(
        "/Gem Systems GSM-19 1104719 v7.0\n/ID 1 file 07      .b   02IX25\n/time nT sq \n"
        "090000.0  58700.00 99\n",
        "utf-8",
    )
    with pytest.raises(MagneticCampaignError, match="base records of different content"):
        corrections.parse_base_files((*paths, other), _declaring({"base_0824.txt": "2025-08-24"}))


def test_a_base_record_running_past_utc_midnight_keeps_its_later_readings_in_order(tmp_path):
    """A base started before 08:00 in Mongolia records across UTC midnight under one header."""

    path = tmp_path / "base.txt"
    rows = ["235950.0  58650.00 99", "235955.0  58650.10 99", "000000.0  58650.20 99"]
    rows += ["000005.0  58650.30 99"]
    path.write_text(BASE_HEADER + "\n".join(rows) + "\n", "utf-8")

    frame = corrections.parse_base_files((path,))

    assert frame["timestamp_utc"].tolist() == [
        datetime(2025, 8, 20, 23, 59, 50, tzinfo=UTC),
        datetime(2025, 8, 20, 23, 59, 55, tzinfo=UTC),
        datetime(2025, 8, 21, 0, 0, 0, tzinfo=UTC),
        datetime(2025, 8, 21, 0, 0, 5, tzinfo=UTC),
    ]


def test_a_declared_day_must_name_a_base_record_of_one_day(tmp_path):
    two_days = tmp_path / "two_days.txt"
    two_days.write_text(
        BASE_HEADER
        + "080000.0  58653.00 99\n/ID 1 file 03survey.b   21VIII25\n/time nT sq \n"
        + "080000.0  58650.00 99\n",
        "utf-8",
    )
    with pytest.raises(MagneticCampaignError, match="headers name 2025-08-20, 2025-08-21"):
        corrections.parse_base_files(
            (two_days,),
            _declaring({"two_days.txt": "2025-08-21"}),
        )

    with pytest.raises(MagneticCampaignError, match="not YYYY-MM-DD"):
        _declaring({"base_0824.txt": "24/08/2025"})
    with pytest.raises(MagneticCampaignError, match="needs its base_record_dates_basis"):
        _declaring({"base_0824.txt": "2025-08-24"}, basis="")


def test_files_the_run_cannot_read_are_kept_with_their_reason_and_named_by_the_package(
    tmp_path,
):
    """The contractor's compiled TMI table is bound with the run but read as nothing; the run
    says why and the magnetics package names it on its Methods sheet. A walking export whose rows
    hold degrees under the UTM ``X Y`` header is a walking survey like any other: its positions
    are projected when it is read."""

    raw = tmp_path / "Raw Data"
    day = raw / "Original Survey Raw" / "0807"
    day.mkdir(parents=True)
    rows = [_walking_row(560_000.0 + i, 4_945_000.0 + 2 * i, f"0100{i:02d}.0") for i in range(50)]
    (day / "Walk_006_0807.txt").write_text(GSM19W_V7_HEADER + "\n".join(rows) + "\n", "utf-8")
    degrees = [
        f" 045.21{i:05d}  096.09{i:05d}  001775  58454.31 99  000000.00 09 W 0852{i:02d}.0 * *"
        for i in range(50)
    ]
    (day / "Walk_006_0807-2.txt").write_text(GSM19W_V7_HEADER + "\n".join(degrees) + "\n", "utf-8")
    (day / "Walk_006_0807-3.txt").write_text(
        GSM19W_V7_HEADER + "memory cleared\nbattery 12.1 V\n", "utf-8"
    )
    (raw / "NGM_XV-022904_Magnetic_TMI_Part1.csv").write_text(
        "X;Y;TMI_raw;TMI_diurnal_corrected;Elevation\n279101.24;5010594.5;58433.82;58525.5;1506\n",
        "utf-8",
    )

    inputs = acquisition.discover_campaign(raw)

    assert sorted(path.name for path in inputs.ground_survey) == [
        "Walk_006_0807-2.txt",
        "Walk_006_0807.txt",
    ]
    reasons = {path.name: reason for path, reason in inputs.not_read}
    assert reasons == {
        "Walk_006_0807-3.txt": acquisition.NOT_READ_UNRECOGNISED,
        "NGM_XV-022904_Magnetic_TMI_Part1.csv": acquisition.NOT_READ_PROCESSED,
    }
    assert set(inputs.ignored) == {path for path, _ in inputs.not_read}

    from mining_pipeline.engine.workflows.magnetics import _provenance

    rows = _provenance(inputs, (), None, None, None)
    not_read = {row["source_file"]: row for row in rows if row["role"] == "not read"}
    table = not_read["NGM_XV-022904_Magnetic_TMI_Part1.csv"]
    assert table["not_read_reason"] == acquisition.NOT_READ_PROCESSED
    assert table["processing_disposition"] == "NOT_READ"
    assert "Walk_006_0807-2.txt" not in not_read
    assert not_read["Walk_006_0807-3.txt"]["not_read_reason"] == acquisition.NOT_READ_UNRECOGNISED

    many = [
        {"role": "not read", "source_file": f"photo_{n:02d}.jpg", "not_read_reason": "a photo"}
        for n in range(12)
    ]
    summary = acquisition.not_read_statement(many)
    assert summary is not None
    assert (
        "12 files, photo_00.jpg, photo_01.jpg, photo_02.jpg, photo_03.jpg, photo_04.jpg" in summary
    )
    assert "and 7 more (a photo)" in summary and "photo_05.jpg" not in summary
    assert all(row["sha256"] == "" for row in rows if row["role"] == "not read")

    statement = acquisition.not_read_statement(rows)
    assert statement is not None
    assert "NGM_XV-022904_Magnetic_TMI_Part1.csv (" + acquisition.NOT_READ_PROCESSED in statement
    assert "Walk_006_0807-3.txt (" + acquisition.NOT_READ_UNRECOGNISED + ")" in statement
    assert (
        acquisition.not_read_statement([row for row in rows if row["role"] != "not read"]) is None
    )

    context = SimpleNamespace(
        run=SimpleNamespace(manifest={"sources": rows}, lines={}), terrain=None, geology=()
    )
    assert statement in magnetics_package._methods(context)  # ty: ignore[invalid-argument-type]
