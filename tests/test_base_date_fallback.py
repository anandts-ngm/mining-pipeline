"""A headerless GEM base record takes its day from the folder or file name, and says so."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from mining_pipeline.core.magnetics import base_readers, corrections
from mining_pipeline.core.magnetics.acquisition import discover_campaign
from mining_pipeline.core.magnetics.contracts import MagneticCampaignError

ROWS = "/time nT sq \n012612.0  59157.20 99 \n012616.0  59158.74 99 \n"


def test_day_comes_from_the_dated_folder(tmp_path):
    path = tmp_path / "2026.09.06" / "Proton magnetometer09.06.txt"
    path.parent.mkdir()
    path.write_text(ROWS, encoding="utf-8")
    frame = corrections.parse_base_files((path,))
    assert frame["timestamp_utc"].iloc[0] == datetime(2026, 9, 6, 1, 26, 12, tzinfo=UTC)
    assert "no dated /ID header" in frame["base_time_basis"].iloc[0]
    assert "2026.09.06" in frame["base_time_basis"].iloc[0]


def test_day_comes_from_the_file_name_with_the_folder_year(tmp_path):
    path = tmp_path / "survey_2026" / "Proton magnetometer09.06.txt"
    path.parent.mkdir()
    path.write_text(ROWS, encoding="utf-8")
    inferred = base_readers.gsm_date_from_path(path)
    assert inferred is not None
    date, basis = inferred
    assert date == datetime(2026, 9, 6, tzinfo=UTC) and "file name" in basis


def test_no_date_anywhere_is_still_an_error(tmp_path):
    path = tmp_path / "base" / "proton.txt"
    path.parent.mkdir()
    path.write_text(ROWS, encoding="utf-8")
    assert base_readers.gsm_date_from_path(Path(path)) is None
    with pytest.raises(MagneticCampaignError, match="no date in its folder or file name"):
        corrections.parse_base_files((path,))


def test_a_base_record_behind_a_long_memory_directory_is_found_and_read(tmp_path):
    """The instrument lists every file in its memory before the readings; with 40 files stored
    (Khargant 2, 19 October 2026) the ``/time nT sq`` header sat on line 101. Its name carries
    no base token, so discovery has to recognise it by that header too."""

    directory = "".join(
        f"{number:03d}       .b   0005716 19   X  2026 000000.0 001E11D0\n"
        for number in range(1, 41)
    )
    path = tmp_path / "2026.10.19" / "Proton Magnetometer-10.19.txt"
    path.parent.mkdir()
    path.write_text(
        "Gem Systems GSM-19T 1104708 BL45 10 III 2023 Canada\n"
        + directory * 2
        + "006.0% mag\n094.0% free\n\n"
        + "/Gem Systems GSM-19T 1104708 v7.0 4 X 2023 M t-e2.v7 \n"
        + "/ID 1 file 40      .b   19  X 26\n"
        + ROWS,
        encoding="utf-8",
    )

    (path.parent / "SRVY0-ACQU22.magdata").write_bytes(b"MagArrow")

    inputs = discover_campaign(tmp_path)
    frame = corrections.parse_base_files(inputs.base)

    assert inputs.base == (path,)
    assert len(frame) == 2
    assert frame["timestamp_utc"].iloc[0] == datetime(2026, 10, 19, 1, 26, 12, tzinfo=UTC)
    assert "no dated /ID header" not in frame["base_time_basis"].iloc[0]
