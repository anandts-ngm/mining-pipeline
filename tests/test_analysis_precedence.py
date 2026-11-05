"""A sample analysed by two methods is composited from the declared preferred one."""

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling.hole_evidence import (
    READING_COLUMNS,
    _historical_analyses,
    method_precedence,
    preferred_analyses,
)

PRECEDENCE = ("historical chemical", "historical spectral")


def _analyses(rng):
    rows = []
    for index in range(60):
        start = 2.0 * index
        # Every third sample has a spectral value only, and every fifth sample's chemical value
        # was unreadable and withheld.
        methods = ["historical spectral"] if index % 3 == 0 else list(PRECEDENCE)
        for method in methods:
            rows.append(
                {
                    "hole_id": "DH-1",
                    "element": "Mo",
                    "source": "historical analysis",
                    "from_m": start,
                    "to_m": start + 2.0,
                    "method": method,
                    "value": float(index) + (0.5 if method == "historical spectral" else 0.0),
                    "reliability": 0.0 if method == PRECEDENCE[0] and index % 5 == 0 else 0.6,
                }
            )
    table = pd.DataFrame(rows)
    return table.iloc[rng.permutation(len(table))].reset_index(drop=True)


def test_the_chemical_value_wins_and_the_spectral_one_fills_only_where_none_was_read():
    for seed in range(5):
        table = _analyses(np.random.default_rng(seed))
        kept = preferred_analyses(table[table.reliability > 0], PRECEDENCE)
        assert kept.from_m.tolist() == [2.0 * index for index in range(60)]
        expected = [
            "historical spectral" if index % 3 == 0 or index % 5 == 0 else "historical chemical"
            for index in range(60)
        ]
        # Whatever order the rows arrive in, the same analysis of each sample is kept.
        assert kept.method.tolist() == expected


def test_which_method_counts_must_be_declared_not_left_to_column_order():
    analysis = {
        "elements": {
            "Cu": {
                "columns": [
                    {"column": "cu_chem_pct", "method": "historical chemical"},
                    {"column": "cu_pct", "method": "historical spectral"},
                ]
            },
            "Ag": {"columns": [{"column": "ag_gpt", "method": "historical fire assay"}]},
        }
    }
    with pytest.raises(ValueError, match="method_precedence"):
        method_precedence(analysis)
    assert method_precedence(dict(analysis, method_precedence=list(PRECEDENCE))) == PRECEDENCE


def test_a_per_cent_spectral_silver_cannot_enter_as_a_fire_assay_in_grams_per_tonne():
    # DH-3694-1's register order names a spectral Ag beside a fire assay, and its one Ag column
    # holds the spectral result in per cent; read as g/t it would be 10,000 times too small.
    samples = pd.DataFrame(
        {
            "hole_id": ["DH-3694-1", "DH-3694-26"],
            "sample_id": ["1-1", "26-1"],
            "from_m": [0.0, 89.3],
            "to_m": [2.0, 93.3],
            "ag_gpt": [0.0015, 65.6],
            "column_order": ["Mo|Cu|Pb|Ag(спектр); Au|Ag(пробирный)", "Mo|Cu|Au(г/т)|Ag(г/т)"],
        }
    )
    analysis = {
        "elements": {
            "Ag": {
                "unit": "g/t",
                "requires_order_token": ["Ag(пробирный)", "Ag(г/т)"],
                "excludes_order_token": ["Ag(спектр)"],
                "columns": [
                    {"column": "ag_gpt", "method": "historical fire assay", "method_weight": 0.75}
                ],
            }
        },
        "verification_tiers": {
            "default": 0.85,
            "checked_tokens": [],
            "withheld_tokens": [],
            "notes": [],
        },
    }
    rows = pd.DataFrame(_historical_analyses(samples, analysis))
    assert rows.hole_id.tolist() == ["DH-3694-26"]
    assert rows.value.tolist() == [65.6]
    # An undrilled area's empty analyses table is given these same columns.
    assert list(rows.columns) == READING_COLUMNS
