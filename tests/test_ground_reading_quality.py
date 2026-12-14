"""A walking reading is judged a spike against the valid readings around it, never against
readings the GSM-19 itself marked as cut short or weak."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.magnetics.ground import SPIKE_LIMIT_NT, SPIKE_WINDOW, flag_reading_quality

#: Walk_007_0802.txt (Nudengiin Khar, 2 August 2025) as recorded: time (hhmmss UTC), field (nT)
#: and GSM-19 quality code. Line GROUND-L275 is walked to 10:10:01, a two-minute stop in a steep
#: field lasts until 10:12:08, and line GROUND-L276 starts at 10:12:09. The stop's rows from
#: 10:10:41 to 10:10:59 and from 10:11:14 to 10:12:04 are left out; every one of them carries a
#: code below 99.
NOGOON_TOLGOI_STOP = """
100940 58529.22 99;100941 58528.88 89;100942 58530.06 99;100943 58533.25 69;100944 58530.47 59;
100945 58532.63 79;100946 58528.97 59;100947 58529.86 89;100948 58531.26 99;100949 58534.15 69;
100950 58534.96 89;100951 58525.38 59;100952 58521.38 99;100953 58512.16 99;100954 58505.97 69;
100955 58501.81 69;100956 58494.07 99;100957 58489.68 79;100958 58477.91 89;100959 58462.88 89;
101000 58439.54 59;101001 58408.11 99;101002 58321.82 69;101003 58081.35 79;101004 57793.18 69;
101005 57357.87 39;101006 58088.10 19;101007 59362.80 09;101008 00000.00 05;101009 63656.49 05;
101010 00000.00 05;101011 62673.59 06;101012 62400.21 79;101013 62400.63 39;101014 60669.52 09;
101015 61947.34 07;101016 62397.82 49;101017 62394.86 99;101018 62394.73 68;101019 62397.59 56;
101020 62395.64 66;101021 62398.36 66;101022 62395.62 15;101023 62397.92 45;101024 62395.66 55;
101025 62399.41 66;101026 62397.12 18;101027 62401.98 69;101028 62399.72 99;101029 62400.02 39;
101030 62391.32 39;101031 58857.94 09;101032 59702.99 09;101033 59324.75 19;101034 59405.20 19;
101035 59270.34 19;101036 59337.82 19;101037 59263.50 19;101038 59302.41 19;101039 59405.63 19;
101040 59439.31 09;101100 62414.74 36;101101 62419.15 99;101102 62418.57 69;101103 61087.16 09;
101104 62418.27 99;101105 62415.91 49;101106 60779.38 09;101107 61291.67 09;101108 61617.27 09;
101109 61614.04 09;101110 61881.68 09;101111 61205.84 09;101112 62426.02 99;101113 62430.46 69;
101205 57179.07 59;101206 57176.78 59;101207 57358.95 79;101208 57676.37 69;101209 57992.90 99;
101210 58147.17 99;101211 58248.77 99;101212 58329.82 99;101213 58380.15 99;101214 58419.72 99;
101215 58448.34 99;101216 58464.03 99;101217 58478.51 99;101218 58491.51 99;101219 58498.05 99;
101220 58504.99 99;101221 58506.94 09;101222 58509.22 99;101223 58510.96 09;101224 58507.52 69;
101225 58508.40 99
"""


def _readings(text: str, track: str = "Walk_007_0802.txt") -> pd.DataFrame:
    rows = [item.split() for item in text.replace("\n", "").split(";") if item.strip()]
    return pd.DataFrame(
        {
            "time": [row[0] for row in rows],
            "mag_nt": [float(row[1]) for row in rows],
            "signal_quality_code": [int(row[2]) for row in rows],
            "satellite_count": 9,
            "_track": track,
        }
    )


def test_a_quality_99_reading_inside_a_stop_of_low_codes_is_a_spike():
    raw = _readings(NOGOON_TOLGOI_STOP)
    at_1017 = raw["time"].eq("101017").to_numpy()
    # Judged among every reading, the stop's own low-coded values made the median and the
    # 10:10:17 reading passed.
    everything = raw["mag_nt"].rolling(SPIKE_WINDOW, center=True, min_periods=1).median()
    assert abs(float(raw["mag_nt"][at_1017].iloc[0] - everything[at_1017].iloc[0])) < SPIKE_LIMIT_NT

    flagged = flag_reading_quality(raw)
    stop = flagged["time"].between("101002", "101208").to_numpy()
    valid = flagged["signal_quality_valid"].to_numpy()
    assert valid[at_1017].all() and not flagged["spike_free"][at_1017].any()
    # Every reading of the stop is set aside: its five at quality 99 as spikes, the rest for
    # their codes or their zero values.
    assert not flagged["qa_usable"][stop].any()
    assert not flagged["spike_free"][stop & valid].any()
    # The lines walked either side keep their valid readings, but for five at the stop's edges
    # where the field falls or rises by 30-150 nT a second: with the stop's readings set aside
    # their running median takes in valid readings from the far side of the stop.
    times = flagged["time"].to_numpy()
    walked = ~stop & valid
    assert flagged["qa_usable"][walked & ((times < "101001") | (times > "101212"))].all()
    assert int((walked & ~flagged["qa_usable"].to_numpy()).sum()) == 5


def test_a_real_anomaly_of_valid_readings_is_kept():
    # Valid readings rising 3,000 nT over six of them and staying up, with low-coded readings
    # among them: the valid readings alone follow the field, and only the steepest of the rise
    # depart from their running median by more than the limit.
    field = np.concatenate(
        (np.full(15, 58_500.0), np.linspace(58_500.0, 61_500.0, 6), np.full(15, 61_500.0))
    )
    codes = np.full(len(field), 99)
    codes[[16, 18, 20]] = 39
    raw = pd.DataFrame(
        {"mag_nt": field, "signal_quality_code": codes, "satellite_count": 9, "_track": "one"}
    )
    flagged = flag_reading_quality(raw)
    position = np.arange(len(field))
    valid = flagged["signal_quality_valid"].to_numpy()
    assert flagged["spike_free"][valid & ((position < 15) | (position > 20))].all()
    assert flagged["spike_free"][valid].mean() > 0.9


def test_tracks_are_judged_apart_and_a_track_without_valid_readings_keeps_none():
    first = _readings("100000 58500.0 99;100001 58501.0 99;100002 58499.0 99")
    second = _readings("100000 62000.0 09;100001 62001.0 19", track="other.txt")
    flagged = flag_reading_quality(pd.concat((first, second), ignore_index=True))
    assert flagged["qa_usable"].tolist() == [True, True, True, False, False]
    assert not flagged["spike_free"].iloc[3:].any()


def _steady(field_nt: float, count: int = 11) -> pd.DataFrame:
    rows = ";".join(f"1200{second:02d} {field_nt:.2f} 99" for second in range(count))
    return _readings(rows)


def test_the_method_of_record_keeps_its_fixed_range_and_names_it():
    """MAG-05: the fixed 40,000-80,000 nT range stays the default, so a Nudengiin Khar reading is
    judged as before; a reading of the equator's main field fails it, which the record shows."""

    from mining_pipeline.core.magnetics.ground import FIXED_FIELD_RANGE_NT

    assert FIXED_FIELD_RANGE_NT == (40_000.0, 80_000.0)
    assert flag_reading_quality(_steady(58_500.0))["field_range_valid"].all()
    assert not flag_reading_quality(_steady(31_835.0))["field_range_valid"].any()


def test_the_main_field_range_keeps_a_low_latitude_survey_and_refuses_what_no_sensor_reads():
    """The alternative, off by default: the window is the IGRF-14 main field at the survey's
    middle, a declared half-width either side, within the GSM-19's operating range."""

    from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
    from mining_pipeline.core.magnetics.ground import (
        GSM19_OPERATING_RANGE_NT,
        walking_field_range,
    )

    def survey(latitude, longitude):
        frame = _steady(31_835.0)
        return frame.assign(
            timestamp_utc=pd.Timestamp("2025-08-02T12:00:00Z"),
            latitude=latitude,
            longitude=longitude,
        )

    default = CampaignSettings(target_epsg=32649)
    assert default.walking_field_range == "fixed"
    fixed = walking_field_range(survey(0.0, 30.0), default)
    assert (fixed["minimum_nt"], fixed["maximum_nt"]) == (40_000.0, 80_000.0)

    chosen = CampaignSettings(target_epsg=32649, walking_field_range="main_field")
    equator = walking_field_range(survey(-20.0, -45.0), chosen)
    assert equator["main_field_nt"] < 25_000.0
    assert equator["minimum_nt"] == GSM19_OPERATING_RANGE_NT[0]
    assert equator["minimum_nt"] < 22_847.0 < equator["maximum_nt"]
    flagged = flag_reading_quality(
        _steady(22_847.0), field_range=(equator["minimum_nt"], equator["maximum_nt"])
    )
    assert flagged["field_range_valid"].all() and flagged["qa_usable"].all()
    mongolia = walking_field_range(survey(46.1, 112.4), chosen)
    assert mongolia["minimum_nt"] < 58_500.0 < mongolia["maximum_nt"]
    # A sensor zero and a saturated count are outside every range.
    for reading in (0.0, 130_000.0):
        flagged = flag_reading_quality(
            _steady(reading), field_range=(equator["minimum_nt"], equator["maximum_nt"])
        )
        assert not flagged["field_range_valid"].any()
    with pytest.raises(MagneticCampaignError, match="walking_field_range"):
        CampaignSettings(target_epsg=32649, walking_field_range="local")
    with pytest.raises(MagneticCampaignError, match="half-width"):
        CampaignSettings(target_epsg=32649, walking_field_range_half_width_nt=0.0)
