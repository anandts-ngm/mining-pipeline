"""A headerless GEM base record takes its day from the folder or file name, and says so."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from mining_pipeline.core.magnetics import base_readers, corrections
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
