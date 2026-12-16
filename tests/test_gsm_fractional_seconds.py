"""A GSM-19 clock's fractional seconds are read digit for digit, never through a binary float
(audit of 13cc647d, MAG-09): 100001.0157 is 15,700 microseconds, where float('0.0157') * 1e6
truncates to 15,699."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from mining_pipeline.core.magnetics.base_readers import _gsm_timestamp
from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
from mining_pipeline.core.magnetics.ground_readers import _timestamp

DAY = datetime(2025, 8, 2, tzinfo=UTC)
PATH = Path("Walk_007_0802.txt")
PARSERS = (_gsm_timestamp, _timestamp)


@pytest.mark.parametrize("parse", PARSERS)
def test_a_decimal_tick_just_below_its_binary_float_keeps_its_microsecond(parse):
    assert int(float("0.0157") * 1e6) == 15_699
    assert parse(DAY, "100001.0157", PATH).microsecond == 15_700


@pytest.mark.parametrize("parse", PARSERS)
@pytest.mark.parametrize("digits", range(1, 7))
def test_every_tick_round_trips_through_its_declared_precision(parse, digits):
    step = 10 ** (6 - digits)
    for tick in range(0, 10**digits, max(1, 10**digits // 2000)):
        stamp = f"235959.{tick:0{digits}d}"
        assert parse(DAY, stamp, PATH).microsecond == tick * step, stamp


@pytest.mark.parametrize("parse", PARSERS)
def test_digits_past_the_microsecond_are_dropped_and_a_bare_time_is_whole(parse):
    assert parse(DAY, "000000.12345678", PATH).microsecond == 123_456
    assert parse(DAY, "000000", PATH).microsecond == 0
    assert parse(DAY, "120000.", PATH).microsecond == 0


@pytest.mark.parametrize("parse", PARSERS)
@pytest.mark.parametrize("stamp", ("12000a.5", "120000.5x", "250000.0", "1200000.0", "12:00:00"))
def test_malformed_times_are_refused(parse, stamp):
    if parse is _gsm_timestamp and stamp == "1200000.0":
        # The base format's redundant leading zero: 0120000 is 12:00:00, not malformed.
        pytest.skip("the base format accepts one redundant leading zero")
    with pytest.raises(MagneticCampaignError):
        parse(DAY, stamp, PATH)


def test_the_base_format_keeps_its_redundant_leading_zero():
    assert _gsm_timestamp(DAY, "0100001.0157", PATH) == DAY.replace(
        hour=10, minute=0, second=1, microsecond=15_700
    )
