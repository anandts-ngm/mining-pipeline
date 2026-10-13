import json

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.engine.workflows.drill_targeting import (
    _within_line_ranks,
    downhole_favour,
    source_paths,
)

ELEMENTS = {
    "Cu": {"threshold": 0.1, "width_log10": 0.25},
    "Mo": {"threshold": 0.01, "width_log10": 0.25},
}


def test_an_interval_takes_its_strongest_metal_with_that_metal_reliability():
    table = pd.DataFrame(
        {
            "hole_id": ["A", "A", "A"],
            "from_m": [0.0, 0.0, 4.0],
            "to_m": [4.0, 4.0, 8.0],
            "element": ["Cu", "Mo", "Cu"],
            "value": [0.01, 0.05, 0.1],
            "reliability": [0.75, 0.5, 0.75],
        }
    )
    result = downhole_favour(table, ELEMENTS).set_index("from_m")
    # Mo at five times its threshold outranks a weak Cu value in the same interval.
    assert result.loc[0.0, "favour"] > 0.9
    assert result.loc[0.0, "reliability"] == 0.5
    assert result.loc[4.0, "favour"] == pytest.approx(0.5)


def test_an_unconfigured_element_never_counts_as_evidence():
    table = pd.DataFrame(
        {
            "hole_id": ["A"],
            "from_m": [0.0],
            "to_m": [4.0],
            "element": ["Au"],
            "value": [5.0],
            "reliability": [0.75],
        }
    )
    assert downhole_favour(table, ELEMENTS).empty


def test_line_ranks_ignore_unsupported_cells():
    values = np.array([5.0, 1.0, 100.0, 3.0])
    supported = np.array([True, True, False, True])
    ranks = _within_line_ranks(values, supported)
    assert np.isnan(ranks[2])
    assert ranks[[1, 3, 0]].tolist() == pytest.approx([1 / 3, 2 / 3, 1.0])


def test_missing_inputs_stop_the_calculation_before_it_starts(tmp_path):
    spec = {
        "terrain": str(tmp_path / "absent.tif"),
        "grid": {"extent": str(tmp_path / "area.gpkg")},
        "holes": {
            "historical": {
                "register_workbook": str(tmp_path / "register.xlsx"),
                "map_positions": [],
                "field_controls": {"path": str(tmp_path / "controls.gpkg")},
            }
        },
        "geology": {"map": {"path": str(tmp_path / "map.gpkg")}},
    }
    (tmp_path / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
    with pytest.raises(FileNotFoundError, match="absent.tif"):
        source_paths(spec, tmp_path)
