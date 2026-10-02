"""Geological age terms read as ICS intervals, in English, Mongolian and Russian (GEOL-03)."""

from __future__ import annotations

import pytest

from mining_pipeline.core.geology import chronostratigraphy as chrono

PRECAMBRIAN = (538.8, 4567.0)
CAMBRIAN = (485.4, 538.8)


def _read(text) -> chrono.AgeReading:
    reading = chrono.read_age(text)
    assert reading is not None, text
    return reading


@pytest.mark.parametrize(
    "text",
    [
        "Precambrian",
        "Pre-Cambrian",
        "pre Cambrian",
        "Докембрий",
        "докембрийский",
        "Кембрийн өмнөх үе",
    ],
)
def test_precambrian_names_read_as_precambrian(text):
    reading = chrono.read_age(text)
    assert reading is not None and reading.terms == ("Precambrian",)
    assert reading.interval_ma == PRECAMBRIAN
    assert reading.source == text


@pytest.mark.parametrize("text", ["Cambrian", "Кембрийн", "кембрийский", "Late Cambrian"])
def test_cambrian_names_stay_inside_the_cambrian(text):
    reading = chrono.read_age(text)
    assert reading is not None
    assert CAMBRIAN[0] <= reading.younger_ma and reading.older_ma <= CAMBRIAN[1]


def test_a_word_that_merely_starts_with_pre_is_not_precambrian():
    assert _read("present Cambrian outcrop").terms == ("Cambrian",)


@pytest.mark.parametrize(
    ("text", "interval"),
    [
        ("Middle Devonian", (382.7, 393.3)),
        ("Дунд девон", (382.7, 393.3)),
        ("среднедевонский", (382.7, 393.3)),
        ("Early Permian", (273.01, 298.9)),
        ("Доод пермийн настай", (273.01, 298.9)),
        ("Lower Permian", (273.01, 298.9)),
        ("Jurassic", (145.0, 201.4)),
        ("Юрагийн настай интрузив", (145.0, 201.4)),
        ("Юрийн", (145.0, 201.4)),
        ("Quaternary", (0.0, 2.58)),
        ("Дөрөвдөгч", (0.0, 2.58)),
        ("Proterozoic", (538.8, 2500.0)),
        ("Neoproterozoic", (538.8, 1000.0)),
        ("Средний карбон", (307.0, 323.2)),
    ],
)
def test_terms_in_three_languages_read_as_their_chart_interval(text, interval):
    reading = chrono.read_age(text)
    assert reading is not None and reading.interval_ma == interval


@pytest.mark.parametrize(
    "text", ["Upper Jurassic - Lower Cretaceous", "Дээд юра–доод цэрд", "верхнеюрский-нижнемеловой"]
)
def test_a_range_spans_both_terms(text):
    reading = chrono.read_age(text)
    assert reading is not None and reading.interval_ma == (100.5, 161.5)
    assert reading.terms == ("Late Jurassic", "Early Cretaceous")


def test_a_list_of_qualifiers_applies_each_to_the_period():
    reading = chrono.read_age("Early-Middle Jurassic")
    assert reading is not None and reading.interval_ma == (161.5, 201.4)
    assert set(reading.terms) == {"Early Jurassic", "Middle Jurassic"}
    assert _read("Доод ба дунд девон").interval_ma == (382.7, 419.2)


@pytest.mark.parametrize("text", ["", None, "Formation X", "J3-K1", "nan"])
def test_text_naming_no_term_is_unknown(text):
    assert chrono.read_age(text) is None


def test_the_table_keeps_the_chart_hierarchy():
    """Every subdivision sits inside its unit, and the periods tile the Phanerozoic in order."""

    periods = []
    for unit in chrono._UNITS:
        assert unit.younger_ma < unit.older_ma, unit.name
        for _qualifier, name, younger, older, _colour in unit.parts:
            assert unit.younger_ma <= younger < older <= unit.older_ma, name
        if unit.parts or unit.name in {"Quaternary", "Neogene", "Paleogene"}:
            periods.append((unit.younger_ma, unit.older_ma, unit.name))
    periods.sort()
    assert periods[0][0] == 0.0 and periods[-1][1] == CAMBRIAN[1]
    for (_y, older, name), (younger, _o, next_name) in zip(periods, periods[1:], strict=False):
        assert older == younger, f"{name} does not meet {next_name}"
    assert _read("Precambrian").older_ma > _read("Proterozoic").older_ma


def test_overlap_and_unknown_leave_the_order_open():
    jurassic = _read("Jurassic").interval_ma
    late_jurassic_cretaceous = _read("Upper Jurassic - Lower Cretaceous").interval_ma
    devonian = _read("Devonian").interval_ma
    assert chrono.intervals_overlap(jurassic, late_jurassic_cretaceous)
    assert not chrono.intervals_overlap(jurassic, devonian)
    assert not chrono.intervals_overlap(jurassic, _read("Cretaceous").interval_ma)
    assert chrono.intervals_overlap(None, devonian)


def test_precambrian_takes_the_proterozoic_colour_not_the_cambrian_one():
    assert _read("Precambrian").colour == "#F73563"
    assert _read("Cambrian").colour == "#7FA056"
