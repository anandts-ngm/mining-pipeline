from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from mining_pipeline.core.datasets.fingerprints import (
    CanonicalizationError,
    NaiveDatetimeError,
    canonical_json_bytes,
    sha256_and_size,
    sha256_file,
    sha256_json,
)
from mining_pipeline.core.datasets.paths import accessible_path


def test_canonical_values_are_order_stable() -> None:
    left = {"second": [2, 1], "first": Decimal("1.00")}
    right = {"first": Decimal("1.0"), "second": [2, 1]}

    assert canonical_json_bytes(left) == canonical_json_bytes(right)
    assert canonical_json_bytes(left) != canonical_json_bytes({**left, "second": (2, 1)})


def test_aware_datetimes_and_platform_paths_are_normalized() -> None:
    utc = datetime(2026, 1, 1, tzinfo=UTC)
    offset = datetime(2026, 1, 1, 8, tzinfo=timezone(timedelta(hours=8)))

    assert canonical_json_bytes(utc) == canonical_json_bytes(offset)
    assert canonical_json_bytes(PureWindowsPath(r"folder\file.txt")) == canonical_json_bytes(
        PurePosixPath("folder/file.txt")
    )


def test_naive_datetime_fails_closed() -> None:
    with pytest.raises(NaiveDatetimeError, match="timezone-aware"):
        canonical_json_bytes(datetime(2026, 1, 1))


def test_cycles_and_unsupported_values_fail_explicitly() -> None:
    cycle: list[object] = []
    cycle.append(cycle)
    with pytest.raises(CanonicalizationError, match="reference cycle"):
        canonical_json_bytes(cycle)
    with pytest.raises(CanonicalizationError, match="unsupported"):
        canonical_json_bytes(b"not canonical")


def test_compact_json_hash_matches_the_recorded_manifest_form() -> None:
    value = {"b": [1, 2.5], "a": "\u00e9"}
    encoded = b'{"a":"\\u00e9","b":[1,2.5]}'

    assert sha256_json(value) == hashlib.sha256(encoded).hexdigest()


def test_file_hash_is_independent_of_chunking(tmp_path: Path) -> None:
    path = tmp_path / "bytes.bin"
    data = bytes(range(256)) * 9000
    path.write_bytes(data)

    assert sha256_file(path) == hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize("resolve", [True, False])
def test_a_file_past_the_windows_path_limit_is_hashed_and_measured_in_one_read(
    tmp_path: Path, resolve: bool
) -> None:
    folder = tmp_path
    while len(str(folder)) < 280:
        folder = folder / ("f" * 40)
    accessible_path(folder, resolve=False).mkdir(parents=True)
    path = folder / "bytes.bin"
    data = bytes(range(256)) * 9000
    accessible_path(path, resolve=False).write_bytes(data)

    assert sha256_and_size(path, resolve=resolve) == (hashlib.sha256(data).hexdigest(), len(data))
    assert sha256_file(path) == hashlib.sha256(data).hexdigest()
