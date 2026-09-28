from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import PurePosixPath, PureWindowsPath

import pytest

from mining_pipeline.core.datasets.fingerprints import (
    CanonicalizationError,
    NaiveDatetimeError,
    canonical_json_bytes,
    canonical_json_text,
    canonical_value_from_text,
)


def test_canonical_values_are_order_stable_and_round_trip() -> None:
    left = {"second": [2, 1], "first": Decimal("1.00")}
    right = {"first": Decimal("1.0"), "second": [2, 1]}

    assert canonical_json_bytes(left) == canonical_json_bytes(right)
    text = canonical_json_text(left)
    assert canonical_value_from_text(text) == left


def test_aware_datetimes_and_platform_paths_are_normalized() -> None:
    utc = datetime(2026, 1, 1, tzinfo=UTC)
    offset = datetime(2026, 1, 1, 8, tzinfo=timezone(timedelta(hours=8)))

    assert canonical_json_bytes(utc) == canonical_json_bytes(offset)
    assert canonical_json_bytes(PureWindowsPath(r"folder\file.txt")) == canonical_json_bytes(
        PurePosixPath("folder/file.txt")
    )


def test_noncanonical_text_and_naive_datetime_fail_closed() -> None:
    canonical = canonical_json_text({"a": 1, "b": 2})
    with pytest.raises(CanonicalizationError, match="not in canonical form"):
        canonical_value_from_text(canonical.replace(",", ", "))
    with pytest.raises(NaiveDatetimeError, match="timezone-aware"):
        canonical_json_bytes(datetime(2026, 1, 1))


def test_cycles_and_unsupported_values_fail_explicitly() -> None:
    cycle: list[object] = []
    cycle.append(cycle)
    with pytest.raises(CanonicalizationError, match="reference cycle"):
        canonical_json_bytes(cycle)
    with pytest.raises(CanonicalizationError, match="unsupported"):
        canonical_json_bytes(b"not canonical")
