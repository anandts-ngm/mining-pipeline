"""Geological age terms read as ICS intervals, in English, Mongolian and Russian (GEOL-03)."""

from __future__ import annotations

import pytest

from mining_pipeline.core.geology import chronostratigraphy as chrono

PRECAMBRIAN = (538.8, 4567.0)
CAMBRIAN = (486.85, 538.8)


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
        ("Middle Devonian", (382.31, 393.47)),
        ("Дунд девон", (382.31, 393.47)),
        ("среднедевонский", (382.31, 393.47)),
        ("Early Permian", (274.4, 298.9)),
        ("Доод пермийн настай", (274.4, 298.9)),
        ("Lower Permian", (274.4, 298.9)),
        ("Jurassic", (143.1, 201.4)),
        ("Юрагийн настай интрузив", (143.1, 201.4)),
        ("Юрийн", (143.1, 201.4)),
        ("Quaternary", (0.0, 2.58)),
        ("Дөрөвдөгч", (0.0, 2.58)),
        ("Proterozoic", (538.8, 2500.0)),
        ("Neoproterozoic", (538.8, 1000.0)),
        ("Средний карбон", (307.0, 323.4)),
    ],
)
def test_terms_in_three_languages_read_as_their_chart_interval(text, interval):
    reading = chrono.read_age(text)
    assert reading is not None and reading.interval_ma == interval


#: Each boundary the table uses that moved after v2023/09, at its v2026/06 value
#: (https://stratigraphy.org/ICSchart/ChronostratChart2026-06.pdf; the change log
#: https://stratigraphy.org/ICSchart/ChangeLog2012-2026.txt gives the earlier values in brackets).
#: The base of a unit is the base of its oldest stage.
@pytest.mark.parametrize(
    ("text", "interval"),
    [
        ("Miocene", (5.333, 23.04)),  # base Aquitanian (23.03)
        ("Oligocene", (23.04, 33.9)),
        ("Cretaceous", (66.0, 143.1)),  # base Berriasian (145.0)
        ("Late Jurassic", (143.1, 161.5)),
        ("Middle Triassic", (237.0, 247.0)),  # base Anisian (247.2, then 246.7 in v2024/12)
        ("Early Triassic", (247.0, 251.902)),
        ("Lopingian", (251.902, 259.857)),  # base Wuchiapingian (259.51)
        ("Guadalupian", (259.857, 274.4)),  # base Roadian (273.01)
        ("Cisuralian", (274.4, 298.9)),
        ("Pennsylvanian", (298.9, 323.4)),  # base Bashkirian (323.2)
        ("Mississippian", (323.4, 358.86)),  # base Tournaisian (358.9)
        ("Late Devonian", (358.86, 382.31)),  # base Frasnian (382.7)
        ("Middle Devonian", (382.31, 393.47)),  # base Eifelian (393.3)
        ("Early Devonian", (393.47, 419.62)),  # base Lochkovian (419.2)
        ("Upper Silurian", (419.62, 426.7)),  # base Gorstian, the Ludlow (427.4)
        ("Lower Silurian", (426.7, 443.1)),  # base Rhuddanian (443.8)
        ("Late Ordovician", (443.1, 458.2)),  # base Sandbian (458.4)
        ("Middle Ordovician", (458.2, 471.3)),  # base Dapingian (470.0)
        ("Early Ordovician", (471.3, 486.85)),  # base Tremadocian (485.4)
        ("Late Cambrian", (486.85, 497.0)),
        ("Middle Cambrian", (497.0, 506.5)),  # base Wuliuan (~509)
        ("Early Cambrian", (506.5, 538.8)),
    ],
)
def test_boundaries_follow_the_v2026_06_chart(text, interval):
    assert chrono.CHART.endswith("v2026/06")
    assert _read(text).interval_ma == interval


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
    assert _read("Доод ба дунд девон").interval_ma == (382.31, 419.62)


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


@pytest.mark.parametrize(
    ("name", "colour"),
    [
        ("Holocene", "#FEEBD2"),
        ("Pleistocene", "#FFEFAF"),
        ("Quaternary", "#F9F97F"),
        ("Pliocene", "#FFFF99"),
        ("Miocene", "#FFFF00"),
        ("Neogene", "#FFE619"),
        ("Oligocene", "#FEC07A"),
        ("Eocene", "#FDB46C"),
        ("Paleocene", "#FDA75F"),
        ("Paleogene", "#FD9A52"),
        ("Cretaceous", "#7FC64E"),
        ("Late Cretaceous", "#A6D84A"),
        ("Early Cretaceous", "#8CCD57"),
        ("Jurassic", "#34B2C9"),
        ("Late Jurassic", "#B3E3EE"),
        ("Middle Jurassic", "#80CFD8"),
        ("Early Jurassic", "#42AED0"),
        ("Triassic", "#812B92"),
        ("Late Triassic", "#BD8CC3"),
        ("Middle Triassic", "#B168B1"),
        ("Early Triassic", "#983999"),
        ("Permian", "#F04028"),
        ("Late Permian (Lopingian)", "#FBA794"),
        ("Middle Permian (Guadalupian)", "#FB745C"),
        ("Early Permian (Cisuralian)", "#EF5845"),
        ("Lopingian", "#FBA794"),
        ("Guadalupian", "#FB745C"),
        ("Cisuralian", "#EF5845"),
        ("Carboniferous", "#67A599"),
        ("Early Carboniferous", "#678F66"),
        ("Pennsylvanian", "#7EBCC6"),
        ("Mississippian", "#678F66"),
        ("Devonian", "#CB8C37"),
        ("Late Devonian", "#F1E19D"),
        ("Middle Devonian", "#F1C868"),
        ("Early Devonian", "#E5AC4D"),
        ("Silurian", "#B3E1B6"),
        ("Ordovician", "#009270"),
        ("Late Ordovician", "#7FCA93"),
        ("Middle Ordovician", "#4DB47E"),
        ("Early Ordovician", "#1A9D6F"),
        ("Cambrian", "#7FA056"),
        ("Late Cambrian (Furongian)", "#B3E095"),
        ("Middle Cambrian (Miaolingian)", "#A6CF86"),
        ("Precambrian", "#F74370"),
        ("Neoproterozoic", "#FEB342"),
        ("Mesoproterozoic", "#FDB462"),
        ("Paleoproterozoic", "#F74370"),
        ("Proterozoic", "#F73563"),
        ("Archean", "#F0047F"),
        ("Cenozoic", "#F2F91D"),
        ("Mesozoic", "#67C5CA"),
        ("Paleozoic", "#99C08D"),
    ],
)
def test_age_colours_match_the_pinned_cgmw_ics_rgb_reference(name, colour):
    assert _read(name).colour == colour
