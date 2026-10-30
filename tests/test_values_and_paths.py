"""A table cell read as a number, and a specification's path resolved beside its folder."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest

from mining_pipeline.core.datasets.paths import beside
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
