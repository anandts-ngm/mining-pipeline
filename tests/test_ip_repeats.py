"""Repeat acquisitions of an IP line are recognised by their geometry, compared and not inverted."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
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


def _fitted(dc_residuals, quadripoles, *, line="L1"):
    rows = []
    for residual, (a, b, m, n) in zip(dc_residuals, quadripoles, strict=True):
        rows.append(
            {
                "line_id": line,
                "x_a": a, "x_b": b, "x_m": m, "x_n": n,
                "remote_b": False, "remote_n": False,
                "dc_normalised_residual": residual,
                "ip_normalised_residual": np.nan,
            }
        )  # fmt: skip
    return pd.DataFrame(rows)


def test_a_fit_reports_how_far_repeated_quadripoles_carry_its_misfit():
    """IP-03: ten copies of one quadripole fitted exactly and two others at 1.5 make a fit of
    normalised misfit 0.61, inside its 1.2 tolerance; one vote per quadripole makes it 1.22,
    outside. The record says so beside the fit, whose status still counts every reading."""

    from mining_pipeline.core.ip.contracts import InversionSettings
    from mining_pipeline.core.ip.repeats import repetition

    settings = InversionSettings(data_loss="l2", maximum_nrms=1.2)
    frame = _fitted(
        [0.0] * 10 + [1.5, -1.5],
        [(0.0, 10.0, 20.0, 30.0)] * 10 + [(0.0, 10.0, 30.0, 40.0), (10.0, 20.0, 30.0, 40.0)],
    )
    record = repetition(frame, settings)["dc"]
    assert record["readings"] == 12 and record["quadripoles"] == 3
    assert record["readings_in_repeated_quadripoles"] == 10
    assert record["most_readings_of_one_quadripole"] == 10
    assert record["objective_normalised_rms"] == pytest.approx(np.sqrt(4.5 / 12))
    assert record["objective_normalised_rms_one_vote_per_quadripole"] == pytest.approx(np.sqrt(1.5))
    assert record["within_tolerance_one_vote_per_quadripole"] is False
    assert repetition(frame, settings)["ip"]["readings"] == 0

    # Without repeats both read alike; a quadripole on another line is another quadripole.
    once = _fitted([1.0, 0.5], [(0.0, 10.0, 20.0, 30.0)] * 2).assign(line_id=["L1", "L2"])
    record = repetition(once, settings)["dc"]
    assert record["quadripoles"] == 2
    assert record["objective_normalised_rms"] == pytest.approx(
        record["objective_normalised_rms_one_vote_per_quadripole"]
    )


def _surveyed(shared_sigma, repeat_sigma, *, readings=3, quadripoles=60, copies=False, seed=0):
    """``quadripoles`` normal readings and their reciprocals, each read ``readings`` times: a
    reading is the true transfer resistance times one plus an error its quadripole's readings
    share (a reciprocal has its own) and an error of its own. ``copies`` stores every reading
    twice, as a second download of the same file would."""

    rng = np.random.default_rng(seed)
    rows = []
    for index in range(quadripoles):
        a = 10.0 * index
        true = 5.0 + index % 7
        for source, receiver in (((a, a + 5.0), (a + 1000.0, a + 1005.0)),
                                 ((a + 1000.0, a + 1005.0), (a, a + 5.0))):  # fmt: skip
            offset = rng.normal(0.0, shared_sigma)
            for _ in range(readings):
                value = true * (1.0 + offset + rng.normal(0.0, repeat_sigma))
                row = {
                    "line_id": "L1",
                    "x_a": source[0], "x_b": source[1], "x_m": receiver[0], "x_n": receiver[1],
                    "y_a": 0.0, "y_b": 0.0, "y_m": 0.0, "y_n": 0.0,
                    "z_a": 0.0, "z_b": 0.0, "z_m": 0.0, "z_n": 0.0,
                    "remote_b": False, "remote_n": False,
                    "r_ohm": value, "vp_mv": value * 100.0, "iab_ma": 100.0,
                    "m_mv_v": 10.0, "q": 0.1,
                }  # fmt: skip
                rows.extend([row, dict(row)] if copies else [row])
    return pd.DataFrame(rows)


def test_repeats_that_share_an_error_hold_one_observation_and_independent_ones_each_one():
    """IP-03 (review of 16 December 2026): three readings of each quadripole hold three
    observations where their errors are independent, one where their errors are one shared
    offset, and a second download of the same readings adds none. The shared part is read from
    the reciprocals, whose shared error is their own."""

    from mining_pipeline.core.ip.repeats import error_components

    independent = error_components(_surveyed(0.0, 0.02), "dc")
    assert independent["status"] == "ESTIMATED"
    assert independent["readings"] == 360 and independent["quadripoles"] == 120
    assert independent["repeat_sigma"] == pytest.approx(0.02, rel=0.15)
    assert independent["shared_correlation"] < 0.2
    assert independent["effective_observations"] > 300

    shared = error_components(_surveyed(0.05, 0.002), "dc")
    assert shared["repeat_sigma"] == pytest.approx(0.002, rel=0.15)
    assert shared["shared_sigma"] == pytest.approx(0.05, rel=0.25)
    assert shared["shared_correlation"] > 0.95
    assert shared["effective_observations"] < 130

    copied = error_components(_surveyed(0.0, 0.02, copies=True), "dc")
    assert copied["copies_of_readings"] == 360 and copied["readings"] == 720
    assert copied["effective_observations"] == pytest.approx(independent["effective_observations"])
    assert copied["repeat_sigma"] == pytest.approx(independent["repeat_sigma"])

    # A quadripole's readings alone cannot tell a shared error from none: without reciprocals
    # the shared part is not estimated, and without repeats neither part is.
    frame = _surveyed(0.05, 0.002)
    normal = frame[frame["x_a"] < frame["x_m"]]
    assert error_components(normal, "dc")["status"] == "NO_RECIPROCALS"
    assert error_components(normal, "dc")["effective_observations"] is None
    once = _surveyed(0.05, 0.002, readings=1)
    assert error_components(once, "dc")["status"] == "NO_REPEATS"
    # Chargeability that every reading repeats exactly shares all its (nil) error.
    assert error_components(frame, "ip")["repeat_sigma"] == pytest.approx(0.0)
