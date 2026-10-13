import pandas as pd

from mining_pipeline.core.drilling.logged_holes import class_contacts
from mining_pipeline.core.geology.geological_model import (
    LOGGED_CONTACT_SOURCE,
    UnitSpec,
    assign_logged_contacts,
)


def test_class_contacts_absorb_thin_dykes_and_skip_cover():
    porphyry, granodiorite, cover = 0, 1, 2
    intervals = [
        (0.0, 6.0, cover),
        (6.0, 30.6, porphyry),
        (30.6, 120.0, granodiorite),
        (120.0, 122.0, porphyry),
        (122.0, 250.0, granodiorite),
    ]

    contacts = class_contacts(intervals, minimum_interval_m=10.0, maximum_gap_m=5.0, ignore=[cover])

    assert contacts == [(30.6, porphyry, granodiorite)]


def test_class_contacts_do_not_place_a_change_across_a_long_unread_gap():
    contacts = class_contacts(
        [(0.0, 40.0, 0), (40.0, 80.0, -1), (80.0, 150.0, 1)],
        minimum_interval_m=10.0,
        maximum_gap_m=5.0,
    )

    assert contacts == []


def test_one_class_split_by_unread_core_merges_without_a_contact():
    contacts = class_contacts(
        [(0.0, 30.0, 1), (30.0, 34.0, -1), (34.0, 90.0, 1), (90.0, 200.0, 0)],
        minimum_interval_m=10.0,
        maximum_gap_m=5.0,
    )

    assert contacts == [(90.0, 1, 0)]


def _unit(code):
    return UnitSpec(code=code, key=code, name=code, kind="intrusive", age_ma=1.0, colour=(0, 0, 0))


def test_logged_contact_lies_on_the_younger_unit_in_the_stack_order():
    logged = pd.DataFrame(
        [
            {"easting": 1.0, "northing": 2.0, "elevation_m": 900.0, "upper": "P", "lower": "G"},
            {"easting": 3.0, "northing": 4.0, "elevation_m": 700.0, "upper": "G", "lower": "S"},
            {"easting": 5.0, "northing": 6.0, "elevation_m": 600.0, "upper": "F", "lower": "B"},
        ]
    ).assign(nugget=1e-5, basis="log", hole_id="H1")
    kept = (_unit("P"), _unit("S"), _unit("G"), _unit("B"))

    rows = assign_logged_contacts(logged, kept)

    assert list(rows["unit"]) == ["P", "S"]
    assert set(rows["source"]) == {LOGGED_CONTACT_SOURCE}

    swapped = assign_logged_contacts(logged, (_unit("P"), _unit("G"), _unit("S"), _unit("B")))
    assert list(swapped["unit"]) == ["P", "G"]


def test_half_the_joint_scenarios_build_a_sheet_candidate_as_a_sheet():
    from mining_pipeline.core.geology.geological_model import ModelSettings, joint_scenarios

    settings = ModelSettings(
        scenario_sampling="joint",
        scenario_samples=20,
        sheet_candidates=("P",),
        scenario_sheet_dip_range_deg=(0.0, 30.0),
    )

    scenarios = joint_scenarios((_unit("P"), _unit("G"), _unit("B")), settings)

    sheets = [s for s in scenarios if s.settings.sheet_units == ("P",)]
    assert len(sheets) == 10
    assert all(0.0 <= s.settings.sheet_dip_deg <= 30.0 for s in sheets)
    assert all(dict(s.parameters)["sheet_units"] == "none" for s in scenarios if s not in sheets)


def test_without_sheet_candidates_joint_sampling_is_unchanged():
    from mining_pipeline.core.geology.geological_model import ModelSettings, joint_scenarios

    plain = ModelSettings(scenario_sampling="joint", scenario_samples=8, scenario_seed=3)
    named = ModelSettings(
        scenario_sampling="joint", scenario_samples=8, scenario_seed=3, sheet_candidates=("X",)
    )
    units = (_unit("P"), _unit("G"), _unit("B"))

    assert [s.parameters for s in joint_scenarios(units, plain)] == [
        s.parameters for s in joint_scenarios(units, named)
    ]
