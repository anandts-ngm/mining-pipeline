import numpy as np
import pytest

from mining_pipeline.core.drilling.logged_holes import (
    ClassRule,
    classify_map_code,
    classify_text,
    favour,
    sample_reliability,
    token_intervals,
)

RULES = (
    ClassRule("cover", ("почв", "отложен", "residual soil")),
    ClassRule("porphyry", ("порфир", "porphyr"), map_codes=("π",)),
    ClassRule("granodiorite", ("гранодиорит", "granodiorite"), map_codes=("γδ",)),
    ClassRule("granite", ("гранит",), exclude=("гранодиорит",), map_codes=("γP",)),
)


def test_the_first_matching_rule_names_the_interval_and_silence_is_unknown():
    assert classify_text("Гранодиорит-порфиры розовые", RULES) == 1
    assert classify_text("Хлоритизированные гранодиориты", RULES) == 2
    assert classify_text("Лейкократовые граниты", RULES) == 3
    assert classify_text("Зона дробления, ожелезнения", RULES) == -1
    assert classify_text(None, RULES) == -1


def test_crushed_intervals_merge_across_short_gaps_wherever_the_word_appears():
    intervals = [
        (10.0, 12.0, "Гранодиорит, зона ДРОБЛЕНИЯ"),
        (13.0, 15.0, "Катаклазиты по гранодиориту"),
        (15.0, 30.0, "Гранодиорит"),
        (30.0, 31.0, "FAULT ZONE - crushed granodiorite and clay gouge"),
        (40.0, 40.0, "дробленый, zero length"),
    ]
    spans = token_intervals(intervals, ("дроблен", "катаклаз", "gouge"), maximum_gap_m=2.0)
    assert spans == [(10.0, 15.0), (30.0, 31.0)]
    assert token_intervals(intervals, ("брекчи",), maximum_gap_m=2.0) == []


def test_map_codes_follow_the_same_declared_order():
    assert classify_map_code("δπJ", RULES) == 1
    assert classify_map_code("γδT", RULES) == 2
    assert classify_map_code("γP", RULES) == 3
    assert classify_map_code("Q_IV", RULES) == -1


def test_reliability_is_discounted_unchecked_and_withheld_when_flagged():
    assert sample_reliability(0.75, checked=True, unchecked_factor=0.6, flagged=False) == 0.75
    assert sample_reliability(
        0.75, checked=False, unchecked_factor=0.6, flagged=False
    ) == pytest.approx(0.45)
    assert sample_reliability(0.75, checked=True, unchecked_factor=0.6, flagged=True) == 0.0


def test_favour_is_one_half_at_the_threshold_and_missing_stays_missing():
    values = favour([0.05, 0.5, 0.005, np.nan, 0.0], 0.05, 0.25)
    assert values[0] == pytest.approx(0.5)
    assert values[1] > 0.98 and values[2] < 0.02
    assert np.isnan(values[3])
    assert values[4] == 0.0
