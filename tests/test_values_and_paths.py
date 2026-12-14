"""A table cell read as a number, a specification's path resolved beside its folder, and a
folder removed without entering a link."""

from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pytest

from mining_pipeline.core.datasets.paths import beside, is_link, remove_tree, tree_entries
from mining_pipeline.core.datasets.values import as_float, finite_float, optional_finite


@pytest.mark.parametrize(
    ("cell", "number", "finite", "optional"),
    [
        ("12.5", 12.5, 12.5, 12.5),
        (np.float32(3.0), 3.0, 3.0, 3.0),
        ("", math.nan, math.nan, None),
        (None, math.nan, math.nan, None),
        ("n/a", math.nan, math.nan, None),
        (float("inf"), math.inf, math.nan, None),
    ],
)
def test_a_cell_that_is_not_a_finite_number_reads_as_nan_or_none(cell, number, finite, optional):
    assert as_float(cell) == pytest.approx(number, nan_ok=True)
    assert finite_float(cell) == pytest.approx(finite, nan_ok=True)
    assert optional_finite(cell) == optional
    assert finite_float(cell, default=-1.0) == (finite if math.isfinite(finite) else -1.0)


def test_a_relative_path_is_taken_beside_the_specification_and_an_absolute_one_as_given(tmp_path):
    assert beside("terrain/dem.tif", tmp_path) == (tmp_path / "terrain" / "dem.tif").resolve()
    written = Path(tmp_path.anchor) / "data" / ".." / "data" / "dem.tif"
    # An absolute path keeps the form the specification gave it, so a mounted drive's path is
    # recorded as written.
    assert beside(written, tmp_path) == written


def _junction(target: Path, link: Path) -> None:
    import _winapi

    _winapi.CreateJunction(str(target), str(link))


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are a Windows folder link")
def test_removing_a_tree_unlinks_a_junction_and_leaves_what_it_points_to(tmp_path):
    """The cleanup of 14 December 2026 walked into junctions and deleted a sealed run's files;
    the walker lists a junction as a link and never enters it."""

    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "inner").mkdir(parents=True)
    (elsewhere / "inner" / "kept.gpkg").write_bytes(b"sealed")
    doomed = tmp_path / "doomed"
    (doomed / "a").mkdir(parents=True)
    (doomed / "a" / "own.txt").write_text("own", encoding="utf-8")
    _junction(elsewhere, doomed / "a" / "link")

    listed = {
        path.relative_to(doomed).as_posix(): is_link(status)
        for path, status in tree_entries(doomed)
    }

    assert listed == {"a": False, "a/link": True, "a/own.txt": False}
    remove_tree(doomed)
    assert not doomed.exists()
    assert (elsewhere / "inner" / "kept.gpkg").read_bytes() == b"sealed"
    _junction(elsewhere, tmp_path / "top")
    with pytest.raises(OSError, match="link"):
        remove_tree(tmp_path / "top")
    assert (elsewhere / "inner" / "kept.gpkg").exists()


def test_removing_a_tree_unlinks_a_symbolic_link_without_entering_it(tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "kept.txt").write_text("kept", encoding="utf-8")
    doomed = tmp_path / "doomed"
    doomed.mkdir()
    try:
        (doomed / "folder-link").symlink_to(elsewhere, target_is_directory=True)
        (doomed / "file-link").symlink_to(elsewhere / "kept.txt")
    except OSError as exc:
        pytest.skip(f"symbolic links cannot be made here: {exc}")
    (doomed / "read-only.txt").write_text("own", encoding="utf-8")
    (doomed / "read-only.txt").chmod(0o444)

    remove_tree(doomed)

    assert not doomed.exists()
    assert (elsewhere / "kept.txt").read_text(encoding="utf-8") == "kept"
