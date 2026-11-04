"""GEM GSM-19 records as the field delivers them: clocks that step back, transfers that garble
rows, and files under the campaign folders that hold no readings the run can take."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from mining_pipeline.core.magnetics import acquisition, corrections, ground_readers
from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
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


def test_files_the_run_cannot_read_are_kept_with_their_reason_and_named_by_the_package(
    tmp_path,
):
    """A walking export whose rows hold degrees under the UTM ``X Y`` header, and the
    contractor's compiled TMI table, are bound with the run but read as nothing; the run says
    why and the magnetics package names them on its Methods sheet."""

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
    (raw / "NGM_XV-022904_Magnetic_TMI_Part1.csv").write_text(
        "X;Y;TMI_raw;TMI_diurnal_corrected;Elevation\n279101.24;5010594.5;58433.82;58525.5;1506\n",
        "utf-8",
    )

    inputs = acquisition.discover_campaign(raw)

    assert [path.name for path in inputs.ground_survey] == ["Walk_006_0807.txt"]
    reasons = {path.name: reason for path, reason in inputs.not_read}
    assert reasons == {
        "Walk_006_0807-2.txt": acquisition.NOT_READ_UNRECOGNISED,
        "NGM_XV-022904_Magnetic_TMI_Part1.csv": acquisition.NOT_READ_PROCESSED,
    }
    assert set(inputs.ignored) == {path for path, _ in inputs.not_read}

    from mining_pipeline.engine.workflows.magnetics import _provenance

    rows = _provenance(inputs, (), None, None, None)
    not_read = {row["source_file"]: row for row in rows if row["role"] == "not read"}
    assert not_read["Walk_006_0807-2.txt"]["not_read_reason"] == acquisition.NOT_READ_UNRECOGNISED
    assert not_read["Walk_006_0807-2.txt"]["processing_disposition"] == "NOT_READ"

    statement = acquisition.not_read_statement(rows)
    assert statement is not None
    assert "Walk_006_0807-2.txt (" + acquisition.NOT_READ_UNRECOGNISED + ")" in statement
    assert "NGM_XV-022904_Magnetic_TMI_Part1.csv (" + acquisition.NOT_READ_PROCESSED in statement
    assert (
        acquisition.not_read_statement([row for row in rows if row["role"] != "not read"]) is None
    )

    context = SimpleNamespace(
        run=SimpleNamespace(manifest={"sources": rows}), terrain=None, geology=()
    )
    assert statement in magnetics_package._methods(context)  # ty: ignore[invalid-argument-type]
