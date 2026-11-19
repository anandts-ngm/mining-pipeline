from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from mining_pipeline.core.datasets.json_values import numpy_values, numpy_values_or_text


def test_numpy_scalars_are_written_as_their_python_values():
    record = {
        "flag": np.float64(2.0) > np.float64(1.0),
        "count": np.int64(3),
        "value": np.float32(0.5),
    }
    assert json.loads(json.dumps(record, default=numpy_values)) == {
        "flag": True,
        "count": 3,
        "value": 0.5,
    }


def test_other_objects_are_still_refused():
    with pytest.raises(TypeError, match="Path"):
        json.dumps({"file": Path("a.json")}, default=numpy_values)


def test_the_text_fallback_writes_objects_as_text_but_a_numpy_flag_as_a_bool():
    record = {"file": Path("a.json"), "flag": np.bool_(False)}
    written = json.loads(json.dumps(record, default=numpy_values_or_text))
    assert written == {"file": str(Path("a.json")), "flag": False}
