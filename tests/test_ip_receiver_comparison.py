"""How chargeability measured under two definitions compares (``core.ip.receiver_comparison``)
and the decay windows a definition may declare for it."""

from __future__ import annotations

import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from shapely.geometry import LineString

from mining_pipeline.core.ip.contracts import ChargeabilityDefinition
from mining_pipeline.core.ip.declared_lines import ChargeabilityDeclaration
from mining_pipeline.core.ip.receiver_comparison import (
    closest_pairs,
    definition_factors,
    window_mean,
)

WINDOWS = [[0.0, 500.0], [500.0, 1000.0], [1000.0, 2000.0]]
GDP = ChargeabilityDefinition(
    receiver="Zonge GDP-32 Mx", window_ms=(450.0, 1100.0), unit="ms",
    decay_windows_ms=tuple(map(tuple, WINDOWS)), decay_window_mv_v=0.1,
)  # fmt: skip
IRIS = ChargeabilityDefinition(receiver="IRIS M", window_ms=(240.0, 1840.0), unit="mV/V")


def test_a_decays_mean_over_an_interval_holds_each_window_over_its_own_time():
    values = np.array([[1.0, 2.0, 3.0], [1.0, np.nan, 3.0]])
    # 50 ms of the first window, all 100 of the second and 50 of the third.
    mean = window_mean(values, [[0, 100], [100, 200], [200, 300]], (50, 250))
    assert mean[0] == pytest.approx(2.0)
    assert np.isnan(mean[1])
    # An interval the windows do not cover is no mean.
    assert np.isnan(window_mean(values, [[0, 100], [100, 200], [200, 300]], (50, 400))).all()


def test_a_mean_needs_every_moment_of_its_interval_observed_once():
    """IP-09: windows [0, 2] and [1, 3] sum to the length of [0, 4], but the last unit was never
    observed and [1, 2] twice. Summed length is not coverage."""

    values = np.array([[1.0, 2.0]])
    assert np.isnan(window_mean(values, [[0, 2], [1, 3]], (0, 4))).all()
    # Overlapping windows inside a covered interval are ambiguous too.
    assert np.isnan(
        window_mean(np.array([[1.0, 2.0, 3.0]]), [[0, 2], [1, 3], [2, 4]], (0, 4))
    ).all()
    # A gap between windows inside the interval leaves it uncovered.
    assert np.isnan(window_mean(np.array([[1.0, 2.0]]), [[0, 1.5], [2, 4]], (0, 4))).all()
    # Exactly tiled windows with fractional ends give the constant they hold, whatever the
    # windows outside the interval, and a value missing outside the interval does not matter.
    tiled = [[0.0, 0.25], [0.25, 1.75], [1.75, 4.0], [4.0, 9.0]]
    np.testing.assert_allclose(
        window_mean(np.array([[5.0, 5.0, 5.0, np.nan]]), tiled, (0.1, 3.9)), [5.0]
    )
    # Stored out of time order, the same windows give the same mean.
    order = [2, 0, 3, 1]
    np.testing.assert_allclose(
        window_mean(
            np.array([[1.0, 2.0, 3.0, np.nan]])[:, order], [tiled[i] for i in order], (0.1, 3.9)
        ),
        window_mean(np.array([[1.0, 2.0, 3.0, np.nan]]), tiled, (0.1, 3.9)),
    )


def test_a_definition_refuses_decay_windows_that_overlap():
    with pytest.raises(ValueError, match="overlap"):
        ChargeabilityDefinition(
            receiver="R", window_ms=(0.0, 4.0), unit="ms",
            decay_windows_ms=((0.0, 2.0), (1.0, 3.0)), decay_window_mv_v=0.1,
        )  # fmt: skip
    # Touching windows and gaps between them are a receiver's own layout.
    ChargeabilityDefinition(
        receiver="R", window_ms=(0.0, 4.0), unit="ms",
        decay_windows_ms=((0.0, 2.0), (2.0, 3.0), (3.5, 4.0)), decay_window_mv_v=0.1,
    )  # fmt: skip


def test_decay_windows_are_declared_with_their_unit_and_kept_in_the_record():
    with pytest.raises(ValueError, match="with the mV/V"):
        ChargeabilityDefinition(
            receiver="r", window_ms=(1, 2), unit="ms", decay_windows_ms=((0.0, 1.0),)
        )
    with pytest.raises(ValueError, match="later end"):
        ChargeabilityDefinition(
            receiver="r", window_ms=(1, 2), unit="ms", decay_windows_ms=((2.0, 1.0),),
            decay_window_mv_v=0.1,
        )  # fmt: skip
    record = GDP.record()
    assert record["decay_windows_ms"] == WINDOWS and record["decay_window_mv_v"] == 0.1
    assert "decay_windows_ms" not in IRIS.record()
    # A line support keeps the declaration as text and reads it back whole.
    assert ChargeabilityDefinition(**json.loads(json.dumps(GDP.declaration()))) == GDP
    declared = ChargeabilityDeclaration.model_validate(
        {"receiver": "Zonge GDP-32 Mx", "window_ms": [450, 1100], "unit": "ms", "basis": "b",
         "decay_windows_ms": WINDOWS, "decay_window_mv_v": 0.1}
    )  # fmt: skip
    assert declared.definition().decay_windows_ms == GDP.decay_windows_ms


def _line(line_id, definition, *, northing, chargeability, windows=None):
    """A package line along the easting at ``northing``, 50 m electrodes over 0-500 m, its cells
    holding ``chargeability`` and 100 ohm m, and readings storing ``windows`` (tenths of mV/V)
    with their own chargeability twice their mean over IRIS's interval."""

    along = np.arange(25.0, 500.0, 50.0)
    depth = np.arange(10.0, 100.0, 20.0)
    a, d = (grid.ravel() for grid in np.meshgrid(along, depth))
    cells = pd.DataFrame(
        {"along_m": a, "easting": a, "northing": northing, "depth_m": d,
         "chargeability_mv_v": chargeability, "resistivity_ohm_m": 100.0}
    )  # fmt: skip
    stored = np.array([[30.0, 20.0, 10.0], [60.0, 40.0, 20.0]]) if windows is None else windows
    mean = window_mean(stored * 0.1, WINDOWS, IRIS.window_ms)
    readings = pd.DataFrame(
        {"window_values": [json.dumps(list(row)) for row in stored], "m_mv_v": 2.0 * mean,
         "use_ip": True}
    )  # fmt: skip
    return SimpleNamespace(
        line_id=line_id, readings=readings, cells=cells, electrode_from=0.0, electrode_to=500.0,
        trace=LineString([(0.0, northing), (500.0, northing)]),
        metadata={"chargeability_definition": [definition.record()], "electrode_spacing_m": 50.0},
        admitted=lambda quantity, n=len(cells): np.ones(n, bool),
    )  # fmt: skip


def test_the_factor_is_each_readings_own_chargeability_over_its_windows_across_the_other():
    lines = [
        _line("G1", GDP, northing=0.0, chargeability=8.0),
        _line("I1", IRIS, northing=60.0, chargeability=2.0),
    ]
    (factor,) = definition_factors(lines)
    assert (factor.source, factor.target) == (GDP.label, IRIS.label)
    assert factor.readings == 2 and factor.median == pytest.approx(2.0)
    assert factor.by_line == {"G1": pytest.approx(2.0)}
    # Without declared windows a definition gives no factor.
    plain = ChargeabilityDefinition(receiver="Zonge GDP-32 Mx", window_ms=(450, 1100), unit="ms")
    assert definition_factors([_line("G1", plain, northing=0.0, chargeability=8.0), lines[1]]) == []


def test_the_closest_lines_of_two_definitions_compare_their_models_over_the_factor():
    lines = [
        _line("G1", GDP, northing=0.0, chargeability=8.0),
        _line("I1", IRIS, northing=60.0, chargeability=2.0),
        # Farther than two electrode spacings from every line of the other definition.
        _line("I2", IRIS, northing=400.0, chargeability=2.0),
    ]
    factors = definition_factors(lines)
    (pair,) = closest_pairs(lines, factors)
    assert pair["lines"] == ["G1", "I1"] and pair["closest_m"] == 60.0
    assert pair["chargeability_median_mv_v"] == [8.0, 2.0]
    assert pair["resistivity_median_ohm_m"] == [100.0, 100.0]
    assert (pair["source"], pair["target"]) == (GDP.label, IRIS.label)
    # The models differ four times; the windows explain twice of it.
    assert pair["chargeability_ratio"] == pytest.approx(4.0)
    assert pair["unexplained_ratio"] == pytest.approx(2.0)
    # Without a factor the pair is still compared, with nothing to say what is unexplained.
    (bare,) = closest_pairs(lines, [])
    assert "unexplained_ratio" not in bare


def test_the_package_states_the_factor_and_the_closest_pairs():
    from mining_pipeline.products.ip_package_diagnostics import receiver_sheet

    lines = [
        _line("G1", GDP, northing=0.0, chargeability=8.0),
        _line("I1", IRIS, northing=60.0, chargeability=2.0),
    ]
    factors = definition_factors(lines)
    context = SimpleNamespace(project="P")
    pairs = closest_pairs(lines, factors)
    figure = receiver_sheet(context, factors, pairs)  # ty: ignore[invalid-argument-type]
    text = " ".join(item.get_text() for item in figure.texts)
    assert "One decay reads 2.00 times as high as" in text
    assert "G1 / I1" in text and "4.00" in text
