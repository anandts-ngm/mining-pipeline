"""Core read by two pXRF instruments: pairs, the relation they measure and one series per hole."""

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling.core_pxrf import (
    CorePXRF,
    ScaleSpec,
    instrument_pairs,
    instrument_relation,
    reference_series,
)

SCALE = ScaleSpec(
    reference="Vanta",
    pair_tolerance_m=0.05,
    minimum_pairs=5,
    minimum_rank_correlation=0.5,
    maximum_slope_factor=1.5,
    maximum_log_sd=0.2,
    minimum_hole_pairs=5,
    maximum_hole_spread=1.5,
    basis="synthetic",
)


def _readings(instrument, depths, values, *, element="Cu", hole="H1", censored=()):
    return pd.DataFrame(
        {
            "hole_id": hole,
            "instrument": instrument,
            "mode": "",
            "serial": "",
            "reading_id": [f"{instrument}:{element}:{depth}:{i}" for i, depth in enumerate(depths)],
            "sample_id": [f"{hole}-{depth:g}" for depth in depths],
            "depth_m": np.asarray(depths, float),
            "element": element,
            "value_ppm": [
                np.nan if depth in censored else value
                for depth, value in zip(depths, values, strict=True)
            ],
            "censored": [depth in censored for depth in depths],
            "detection_limit_ppm": [5.0 if depth in censored else np.nan for depth in depths],
            "error_ppm": np.nan,
            "raw_value": "",
            "reported_unit": "ppm",
            "source_file": f"{instrument}.xlsx",
            "source_sheet": "",
            "source_record": 0,
        }
    )


def test_bruker_is_paired_by_depth_converted_where_only_it_read_and_never_averaged_with_vanta():
    rng = np.random.default_rng(7)
    # Vanta read 20-40 m every metre; the Bruker read 0-60 m, at 0.6 of the Vanta scale.
    vanta_depths = np.arange(20.0, 41.0)
    truth = rng.lognormal(np.log(300.0), 0.6, 61)
    vanta = _readings("Vanta", vanta_depths, truth[20:41])
    bruker_depths = np.arange(0.0, 61.0)
    bruker = _readings("Bruker", bruker_depths, truth * 0.6, censored=(5.0,))
    readings = pd.concat([vanta, bruker], ignore_index=True)

    pairs = instrument_pairs(readings, SCALE)
    assert len(pairs) == 21
    assert pairs.depth_m.tolist() == vanta_depths.tolist()
    relation = instrument_relation(readings, pairs, SCALE)
    row = relation.iloc[0]
    assert (row.instrument, row.element, row.pairs, bool(row.converted)) == (
        "Bruker",
        "Cu",
        21,
        True,
    )
    assert row.factor == pytest.approx(1 / 0.6)
    assert row.rank_correlation == pytest.approx(1.0)
    assert row.rma_slope == pytest.approx(1.0)

    series = reference_series(
        readings, relation, ranked=["Vanta", "Bruker"], maximum_spacing_m={"H1": 1.0}
    )
    # Vanta stands where it read (19.5-40.5 m); every other depth is a converted Bruker reading.
    assert series[~series.converted].instrument.eq("Vanta").all()
    assert series[~series.converted].depth_m.tolist() == vanta_depths.tolist()
    converted = series[series.converted]
    assert converted.instrument.eq("Bruker").all()
    assert not ((converted.depth_m >= 19.5) & (converted.depth_m < 40.5)).any()
    assert len(series) == 61
    one = converted[converted.depth_m == 50.0].iloc[0]
    assert one.value_ppm == pytest.approx(truth[50])
    assert one.read_value_ppm == pytest.approx(truth[50] * 0.6)
    # A reading below detection is converted with its limit.
    limit = converted[converted.depth_m == 5.0].iloc[0]
    assert bool(limit.censored) and limit.detection_limit_ppm == pytest.approx(5.0 / 0.6)


def test_an_element_whose_pairs_do_not_rise_together_stays_on_its_own_instrument():
    rng = np.random.default_rng(11)
    depths = np.arange(0.0, 30.0)
    vanta = _readings("Vanta", depths[:15], rng.lognormal(3, 0.5, 15), element="Mo")
    bruker = _readings("Bruker", depths, rng.lognormal(5, 0.5, 30), element="Mo")
    readings = pd.concat([vanta, bruker], ignore_index=True)
    pairs = instrument_pairs(readings, SCALE)
    relation = instrument_relation(readings, pairs, SCALE)
    row = relation.iloc[0]
    assert row.pairs == 15 and not bool(row.converted)
    assert "rise together" in row.reason or "scatter" in row.reason
    series = reference_series(
        readings, relation, ranked=["Vanta", "Bruker"], maximum_spacing_m={"H1": 1.0}
    )
    assert series.instrument.eq("Vanta").all() and len(series) == 15


def test_too_few_pairs_leave_an_element_unconverted_and_say_why():
    vanta = _readings("Vanta", [1.0, 2.0], [10.0, 20.0], element="Zn")
    bruker = _readings("Bruker", [1.0, 2.0, 9.0], [5.0, 10.0, 7.0], element="Zn")
    readings = pd.concat([vanta, bruker], ignore_index=True)
    relation = instrument_relation(readings, instrument_pairs(readings, SCALE), SCALE)
    assert not bool(relation.iloc[0].converted)
    assert relation.iloc[0].reason.startswith("2 depth(s) where both instruments detected it")


def test_pairs_that_rise_together_but_not_in_proportion_take_no_single_ratio():
    rng = np.random.default_rng(13)
    depths = np.arange(0.0, 20.0)
    reference = rng.lognormal(np.log(100.0), 0.8, 20)
    # The second instrument flattens the range: its logs run at a third of the reference's.
    reading = 50.0 * (reference / 100.0) ** (1 / 3)
    readings = pd.concat(
        [
            _readings("Vanta", depths, reference, element="Ni"),
            _readings("Bruker", depths, reading, element="Ni"),
        ],
        ignore_index=True,
    )
    relation = instrument_relation(readings, instrument_pairs(readings, SCALE), SCALE)
    row = relation.iloc[0]
    assert row.rank_correlation == pytest.approx(1.0)
    assert row.rma_slope == pytest.approx(3.0)
    assert not bool(row.converted) and "not proportional" in row.reason


def test_a_second_unit_fills_before_the_third_and_each_depth_keeps_one_instrument():
    scale = SCALE.model_copy(update={"reference": "Vanta A", "order": ("Vanta B", "Bruker")})
    depths = np.arange(0.0, 30.0)
    values = np.linspace(50.0, 500.0, 30)
    readings = pd.concat(
        [
            _readings("Vanta A", depths[10:20], values[10:20]),
            # Unit B read 0-19 m (pairs at 10-19 m) and the Bruker the whole hole.
            _readings("Vanta B", depths[:20], values[:20] * 2.0),
            _readings("Bruker", depths, values * 0.5),
        ],
        ignore_index=True,
    )
    relation = instrument_relation(readings, instrument_pairs(readings, scale), scale)
    assert relation.set_index("instrument").factor.to_dict() == pytest.approx(
        {"Bruker": 2.0, "Vanta B": 0.5}
    )
    series = reference_series(
        readings, relation, ranked=scale.ranked(readings.instrument), maximum_spacing_m={"H1": 1.0}
    )
    by_depth = series.set_index("depth_m").instrument
    assert by_depth.loc[0.0:9.0].eq("Vanta B").all()
    assert by_depth.loc[10.0:19.0].eq("Vanta A").all()
    assert by_depth.loc[20.0:29.0].eq("Bruker").all()
    assert series.value_ppm.to_numpy() == pytest.approx(values)
    with pytest.raises(ValueError, match="also read by"):
        SCALE.ranked(["Vanta", "Bruker", "Vanta B"])


def test_holes_whose_factors_disagree_are_each_converted_by_their_own_pairs_or_not_at_all():
    rng = np.random.default_rng(11)
    frames = []
    # H1: Vanta 20-40 m beside a Bruker reading 0-60 m at 0.6 of the Vanta scale. H2: Vanta and
    # Bruker over 0-30 m with the Bruker at 0.25 of it, a different calibration. H3: the Bruker
    # alone over 0-30 m with only 3 Vanta depths beside it.
    for hole, vanta_depths, bruker_depths, ratio in (
        ("H1", np.arange(20.0, 41.0), np.arange(0.0, 61.0), 0.6),
        ("H2", np.arange(0.0, 31.0), np.arange(0.0, 31.0), 0.25),
        ("H3", np.array([10.0, 11.0, 12.0]), np.arange(0.0, 31.0), 0.25),
    ):
        truth = dict(
            zip(bruker_depths, rng.lognormal(np.log(300.0), 0.6, len(bruker_depths)), strict=True)
        )
        frames.append(_readings("Vanta", vanta_depths, [truth[d] for d in vanta_depths], hole=hole))
        frames.append(
            _readings("Bruker", bruker_depths, [truth[d] * ratio for d in bruker_depths], hole=hole)
        )
    readings = pd.concat(frames, ignore_index=True)
    relation = instrument_relation(readings, instrument_pairs(readings, SCALE), SCALE)
    pooled = relation[relation.hole_id == ""].iloc[0]
    assert not pooled.converted and "differ by a factor" in pooled.reason
    assert pooled.hole_spread == pytest.approx(0.6 / 0.25, rel=0.05)
    own = relation[relation.hole_id != ""].set_index("hole_id")
    assert own.loc["H1", "converted"] and own.loc["H1", "factor"] == pytest.approx(1 / 0.6)
    assert own.loc["H2", "converted"] and own.loc["H2", "factor"] == pytest.approx(1 / 0.25)
    assert not own.loc["H3", "converted"] and "fewer than" in str(own.loc["H3", "reason"])
    series = reference_series(
        readings,
        relation,
        ranked=["Vanta", "Bruker"],
        maximum_spacing_m={"H1": 1, "H2": 1, "H3": 1},
    )
    converted = series[series.converted.astype(bool)]
    # H1's Bruker core outside its Vanta takes H1's own factor; H3's Bruker is left unconverted.
    assert set(converted.hole_id) == {"H1"}
    assert converted.conversion_factor.unique() == pytest.approx([1 / 0.6])


def _three_holes(h1_factor: float) -> CorePXRF:
    """A Bruker reading each hole to 40 m and the Vanta beside it, in H1 to 30 m and in H2 and
    H3 to 10 m, so H1 holds most of the pairs; the Bruker reads 0.6 of the Vanta scale in H2
    and H3 and ``h1_factor`` of it in H1."""

    rng = np.random.default_rng(17)
    frames = []
    for hole, factor, paired in (("H1", h1_factor, 30), ("H2", 0.6, 10), ("H3", 0.6, 10)):
        truth = rng.lognormal(np.log(300.0), 0.6, 40)
        frames.append(_readings("Vanta", np.arange(0.0, paired), truth[:paired], hole=hole))
        frames.append(_readings("Bruker", np.arange(0.0, 40.0), truth * factor, hole=hole))
    readings = pd.concat(frames, ignore_index=True)
    scale = SCALE.model_copy(update={"maximum_hole_spread": 10.0, "order": ["Bruker"]})
    pairs = instrument_pairs(readings, scale)
    relation = instrument_relation(readings, pairs, scale)
    spacing = dict.fromkeys(("H1", "H2", "H3"), 1.0)
    series = reference_series(
        readings, relation, ranked=["Vanta", "Bruker"], maximum_spacing_m=spacing
    )
    return CorePXRF(
        readings, pd.DataFrame(), [], pairs, relation, series, "Vanta", scale,
        maximum_spacing_m=spacing,
    )  # fmt: skip


def test_a_conversion_fitted_without_a_hole_learns_nothing_of_that_holes_pairs():
    """Audit ML-01: the pooled conversion takes every hole's pairs, so changing H1's moves the
    scale H2 and H3 are read on, which a classifier tested on H1 learns from. Fitted without H1
    (``series_without``), H2's and H3's converted values do not move whatever H1's pairs say."""

    def converted(series, hole):
        part = series[(series.hole_id == hole) & series.converted.astype(bool)]
        return part.sort_values("depth_m").value_ppm.to_numpy()

    alike, apart = _three_holes(0.6), _three_holes(0.3)
    assert not np.allclose(converted(alike.series, "H2"), converted(apart.series, "H2"))
    for hole in ("H2", "H3"):
        assert converted(alike.series_without("H1"), hole) == pytest.approx(
            converted(apart.series_without("H1"), hole)
        )
    # H1's own Bruker readings are converted by the other holes' factor, 1 / 0.6.
    without = apart.series_without("H1")
    h1 = without[(without.hole_id == "H1") & without.converted.astype(bool)]
    assert h1.conversion_factor.to_numpy() == pytest.approx(1 / 0.6)
