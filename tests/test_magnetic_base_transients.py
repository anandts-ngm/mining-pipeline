"""A base record's start-up and shut-down transients are excluded before they reach the readings."""

import json

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.magnetics.contracts import CampaignSettings
from mining_pipeline.core.magnetics.corrections import apply_base_correction, parse_base_files


def _record(path, fields, start_s=3600, cadence_s=4):
    rows = []
    for index, value in enumerate(fields):
        seconds = start_s + index * cadence_s
        hours, rest = divmod(seconds, 3600)
        minutes, secs = divmod(rest, 60)
        rows.append(f"{hours:02d}{minutes:02d}{secs:02d}.0 {value:.2f} 99")
    path.write_text(
        "/Gem Systems GSM-19 1104708 v7.0\n"
        "/ID 1 file 28survey.b   07X26\n"
        "/datum 58950.00\n/\n/time nT sq\n" + "\n".join(rows) + "\n",
        encoding="utf-8",
    )
    return path


def _settled(count, rate_nt_per_min=0.3, seed=7):
    """A quiet record: a slow diurnal trend with 0.05 nT of reading noise."""

    minutes = np.arange(count) * 4 / 60.0
    noise = np.random.default_rng(seed).normal(0.0, 0.05, count)
    return 58957.6 + rate_nt_per_min * minutes + noise


def test_a_start_up_transient_is_excluded_and_recorded(tmp_path):
    fields = _settled(300)  # 20 minutes at 4 s, as Nergui Undur's GSM-19T records
    # The first 40 s sit 278 nT low and the next reading is still settling, as on 7 October 2026.
    fields[:10] -= 278.0
    fields[10] -= 28.5
    fields[11] -= 2.6
    path = _record(tmp_path / "Proton Magnetometer-10.07.txt", fields)

    base = parse_base_files((path,))

    qc = base.attrs["base_qc"]
    (transient,) = json.loads(qc["base_edge_transients"])
    assert transient["edge"] == "start"
    assert transient["readings"] == qc["base_edge_transient_rejected"] == 11
    assert transient["largest_departure_nt"] == pytest.approx(-278.0, abs=1.0)
    assert transient["threshold_nt"] == pytest.approx(5.0)
    assert transient["from_utc"].endswith("01:00:00+00:00")
    assert transient["to_utc"].endswith("01:00:40+00:00")
    # The reading 2.6 nT off is within the spike filter's 5 nT and stays.
    assert base["timestamp_utc"].iloc[0] == pd.Timestamp("2026-10-07T01:00:44Z")
    assert base["mag_nt"].min() > 58950.0


def test_a_transient_s_readings_fall_outside_the_record_and_leave_the_gap_term_small(tmp_path):
    fields = _settled(300)
    fields[:10] -= 278.0
    fields[-4:] -= 150.0  # packed up: the operator beside the sensor
    path = _record(tmp_path / "Proton Magnetometer-10.07.txt", fields)
    base = parse_base_files((path,))
    edges = [item["edge"] for item in json.loads(base.attrs["base_qc"]["base_edge_transients"])]
    assert edges == ["start", "end"]

    observations = pd.DataFrame(
        {
            "timestamp_utc": pd.to_datetime(
                ["2026-10-07T01:00:20Z", "2026-10-07T01:10:00Z", "2026-10-07T01:19:58Z"], utc=True
            ),
            "platform_corrected_nt": [59000.0, 59000.0, 59000.0],
        }
    )
    corrected, metrics = apply_base_correction(
        observations, base, CampaignSettings(target_epsg=32649)
    )

    # Before the first valid base reading and after the last, no base value is extrapolated.
    assert corrected["base_mag_nt"].notna().tolist() == [False, True, False]
    assert abs(corrected["diurnal_variation_nt"].iloc[1]) < 3.0
    # The transients would have made the record's RMS about its level some 50 nT.
    assert metrics["base_gap_uncertainty_nt"] < 2.0


def test_a_steady_diurnal_trend_is_not_taken_for_a_transient(tmp_path):
    # 1 nT a minute, faster than any record start at Nergui Undur, and a single spike that the
    # spike filter, not the edge rule, removes.
    fields = _settled(300, rate_nt_per_min=1.0)
    fields[150] += 40.0
    path = _record(tmp_path / "Proton Magnetometer-09.26.txt", fields)

    base = parse_base_files((path,))

    qc = base.attrs["base_qc"]
    assert qc["base_edge_transient_rejected"] == 0
    assert json.loads(qc["base_edge_transients"]) == []
    assert qc["base_spike_rejected"] == 1
    assert len(base) == 299


def test_a_record_too_short_to_judge_its_ends_is_kept_whole(tmp_path):
    fields = _settled(100)  # under 15 minutes
    fields[:5] -= 200.0
    path = _record(tmp_path / "Proton magnetometer.txt", fields)

    base = parse_base_files((path,))

    assert base.attrs["base_qc"]["base_edge_transient_rejected"] == 0
