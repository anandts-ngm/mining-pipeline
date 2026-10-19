"""Repeat acquisitions of an IP line are recognised by their geometry, compared and not inverted."""

from __future__ import annotations

import json

import pytest

from mining_pipeline.core.ip import survey as ip_survey
from mining_pipeline.core.ip.readers import read_elrec_bin
from mining_pipeline.core.ip.repeats import assign_receivers, repeat_statistics
from tests.helpers.ip import _write_bin, pole_pole_readings, remeasured, station_folder

EPSG = 32649


def test_a_repeat_is_recognised_by_its_quadripoles_and_compared_not_inverted(tmp_path):
    folder = station_folder(tmp_path, "HRG-9")
    line = pole_pole_readings()
    _write_bin(folder / "HRG-9.bin", line)
    # As in HRG-2_davtalt.bin: the line's own readings stored again, each followed by a second
    # measurement, one quadripole measured twice more.
    repeat = [
        *line[:4],
        *(remeasured(row) for row in line[:10]),
        remeasured(line[0], factor=1.02),
    ]
    _write_bin(folder / "HRG-9_davtalt.bin", repeat)

    deliveries = ip_survey.discover_ip_lines(tmp_path)

    assert [d.line_id for d in deliveries] == ["HRG-9"]
    delivery = deliveries[0]
    assert delivery.raw_binary is not None and delivery.raw_binary.name == "HRG-9.bin"
    assert [p.name for p in delivery.repeat_binaries] == ["HRG-9_davtalt.bin"]
    assert folder / "HRG-9_davtalt.bin" in delivery.source_files

    support = ip_survey.build_ip_line_support(
        tmp_path, tmp_path / "out", data_prefix="T", target_epsg=EPSG, station_source_crs=EPSG
    )
    assert support is not None and len(support.repeats) == 1
    record = support.repeats[0]
    assert (record["line_id"], record["line_file"], record["repeat_file"]) == (
        "HRG-9",
        "HRG-9.bin",
        "HRG-9_davtalt.bin",
    )
    assert record["repeat_readings"] == 15 and record["copies_of_line_readings"] == 4
    assert record["pairs"] == 11 and record["quadripoles"] == 10
    resistance = record["resistance_relative_difference"]
    assert resistance["median"] == pytest.approx(0.04 / 1.02, rel=1e-5)
    assert resistance["median_signed"] > 0
    assert record["chargeability_difference_mv_v"]["median"] == pytest.approx(0.1, abs=1e-5)
    # The inversion reads the line's own file; the repeat is only a source of the comparison.
    lines = support.lines
    assert lines.loc[0, "source_file"] == "HRG-9.bin"
    assert (
        lines.loc[0, "repeat_files"] == "HRG-9_davtalt.bin" and lines.loc[0, "repeat_pairs"] == 11
    )
    assert lines.loc[0, "raw_readings"] == len(line)
    assert support.manifest is not None
    manifest = json.loads(support.manifest.read_text(encoding="utf-8"))
    assert manifest["repeats"][0]["pairs"] == 11
    assert {s["file"]: s["role"] for s in manifest["sources"]}["HRG-9_davtalt.bin"] == (
        "receiver repeat acquisition (compared, not inverted)"
    )
    assert any("Compared with the line, not inverted" in note for note in support.notes)
    loaded = ip_survey.load_ip_support(tmp_path / "out", "T")
    assert loaded is not None and loaded.repeats[0]["pairs"] == 11

    from mining_pipeline.products.ip import _repeat_fact

    assert "re-measured 10 quadripoles (11 readings; 4 stored copies" in _repeat_fact(record)


def test_a_second_file_measuring_other_quadripoles_is_not_a_repeat(tmp_path):
    folder = station_folder(tmp_path, "HRG-9")
    line = pole_pole_readings()
    _write_bin(folder / "HRG-9.bin", line[:-3])
    _write_bin(folder / "HRG-9_davtalt.bin", [remeasured(row) for row in line[-5:]])

    with pytest.raises(ValueError, match="Unassigned IP acquisition .*not a repeat of line HRG-9"):
        ip_survey.discover_ip_lines(tmp_path)


def test_without_a_file_named_after_the_line_the_file_holding_every_quadripole_is_the_line(
    tmp_path,
):
    folder = station_folder(tmp_path, "ZN-L9")
    line = pole_pole_readings()
    _write_bin(folder / "L9_b.bin", line)
    _write_bin(folder / "L9_a.bin", [remeasured(row) for row in line[5:9]])

    found = ip_survey.discover_ip_lines(tmp_path)

    assert found[0].raw_binary is not None and found[0].raw_binary.name == "L9_b.bin"
    assert [p.name for p in found[0].repeat_binaries] == ["L9_a.bin"]


def test_two_unnamed_files_holding_the_same_quadripoles_stay_ambiguous(tmp_path):
    folder = station_folder(tmp_path, "ZN-L9")
    line = pole_pole_readings()
    _write_bin(folder / "L9_b.bin", line)
    _write_bin(folder / "L9_a.bin", [remeasured(row) for row in line])

    with pytest.raises(ValueError, match="ambiguous receiver files"):
        ip_survey.discover_ip_lines(tmp_path)
    # Named after the line, the same pair is a line and its full repeat.
    (folder / "L9_b.bin").rename(folder / "ZN-L9.bin")
    line_file, repeats = assign_receivers("ZN-L9", sorted(folder.glob("*.bin")))
    assert line_file.name == "ZN-L9.bin" and [p.name for p in repeats] == ["L9_a.bin"]


def test_repeat_statistics_without_an_independent_measurement_report_none(tmp_path):
    line = pole_pole_readings()
    _write_bin(tmp_path / "line.bin", line)
    _write_bin(tmp_path / "copy.bin", line[:3])
    statistics = repeat_statistics(
        read_elrec_bin(tmp_path / "line.bin")[1], read_elrec_bin(tmp_path / "copy.bin")[1]
    )
    assert statistics["pairs"] == 0 and statistics["copies_of_line_readings"] == 3
    assert statistics["resistance_relative_difference"]["median"] is None
