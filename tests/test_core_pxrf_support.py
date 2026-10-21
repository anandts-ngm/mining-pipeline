"""Core pXRF readings stand for the core around them, whatever spacing each file was read at."""

from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from mining_pipeline.core.drilling import hole_evidence
from mining_pipeline.core.drilling.register_readers import sample_depth
from mining_pipeline.core.geochemistry import pxrf_readers


def _export(depths, *, below=()):
    keys = [f"r{index}" for index in range(len(depths))]
    readings = pd.DataFrame(
        {
            "reading_key": keys,
            "control_kind": "field",
            "sample_code": [f"NU26-ZHDH2601-{depth:g}" for depth in depths],
        }
    )
    results = pd.DataFrame(
        {
            "reading_key": keys,
            "element": "Mo",
            "missing": False,
            "censored": [depth in below for depth in depths],
            "concentration_ppm": [50.0] * len(depths),
            "detection_limit_ppm": [400.0] * len(depths),
        }
    )
    return SimpleNamespace(readings=readings, results=results)


def _recent(**changes):
    return {
        "spec": {
            "hole_id": "ZHDH2601",
            "pxrf_id_token": "2601",
            "pxrf_source": "2026 core pXRF",
            "pxrf_maximum_spacing_m": 1.0,
            "core_pxrf": ["sparse.csv", "dense.csv"],
            "pxrf_elements": {"Mo": {"unit": "%", "factor": 0.0001, "reliability": 0.35}},
            **changes,
        }
    }


def test_a_dense_re_read_and_sparse_readings_tile_the_core_and_keep_their_limits(monkeypatch):
    exports = {
        "sparse.csv": _export([66.0, 67.0, 68.0, 69.0], below=(67.0,)),
        "dense.csv": _export([66.8, 67.0, 67.2]),
    }
    monkeypatch.setattr(pxrf_readers, "read_vanta_export", lambda path: exports[path.name])
    rows = hole_evidence._core_pxrf_analyses(
        [_recent()], resolve=Path, notes=[], sample_depth=sample_depth
    )
    table = pd.DataFrame(rows).sort_values(["from_m", "to_m"])
    # Each stretch begins where the one above ends: nothing overlaps, so nothing is withheld.
    assert table.from_m.iloc[1:].tolist() == pytest.approx(table.to_m.iloc[:-1].tolist())
    # The top reading reaches as far up as it reaches down, to halfway to 66.8 m.
    assert (table.from_m.min(), table.to_m.max()) == pytest.approx((65.6, 69.5))
    # Both files read 67.0 m; the two readings share the core between 66.9 and 67.1 m.
    at_67 = table[table.depth_m == 67.0]
    assert at_67.source_file.tolist() == ["sparse.csv", "dense.csv"]
    assert at_67[["from_m", "to_m"]].to_numpy().ravel().tolist() == pytest.approx(
        [66.9, 67.0, 67.0, 67.1]
    )
    censored = table[table.censored]
    assert censored.value.tolist() == [0.0] and censored.detection_limit.tolist() == [0.04]


def test_a_specification_still_giving_one_support_per_reading_is_refused(monkeypatch):
    monkeypatch.setattr(pxrf_readers, "read_vanta_export", lambda path: _export([1.0]))
    with pytest.raises(ValueError, match="pxrf_maximum_spacing_m"):
        hole_evidence._core_pxrf_analyses(
            [_recent(pxrf_support_m=0.5)], resolve=Path, notes=[], sample_depth=sample_depth
        )
