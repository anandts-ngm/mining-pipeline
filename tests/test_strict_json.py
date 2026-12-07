from __future__ import annotations

from pathlib import Path

import numpy as np

from mining_pipeline.strict_json import finite_or_none, load_json, write_json


def test_the_writer_records_a_number_that_is_not_finite_as_null(tmp_path):
    path = tmp_path / "Summary_Facts.json"
    write_json(
        path,
        {
            "rms": float("nan"),
            "upper": float("inf"),
            "lower": -np.inf,
            "levels": np.array([0.5, np.nan]),
            "count": np.int64(3),
            "held": np.float64(2.0) > np.float64(1.0),
            "pair": (np.float32(0.25), float("nan")),
        },
    )

    # load_json refuses NaN and Infinity, so reading the file back proves the writer left none.
    assert load_json(path) == {
        "rms": None,
        "upper": None,
        "lower": None,
        "levels": [0.5, None],
        "count": 3,
        "held": True,
        "pair": [0.25, None],
    }
    assert path.read_text(encoding="utf-8").endswith("}\n")


def test_the_copy_holds_what_a_reader_of_the_file_gets_back():
    payload = {
        "a": float("nan"),
        "b": [1.0, np.float64("inf"), np.int64(3)],
        "c": (2.5, "x"),
        np.int64(4): {"kinds"},
        1.5: Path("folder/file.json"),
    }

    assert finite_or_none(payload) == {
        "a": None,
        "b": [1.0, None, 3],
        "c": [2.5, "x"],
        "4": ["kinds"],
        "1.5": str(Path("folder/file.json")),
    }
