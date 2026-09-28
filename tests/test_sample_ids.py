"""Sample-id vocabulary, pinned against the spellings the campaign actually produced."""

from __future__ import annotations

import pytest

from mining_pipeline.core.geochemistry import sample_ids


@pytest.mark.parametrize(
    ("raw", "campaign", "sequence", "subsample", "kind"),
    [
        ("BK26-303SP", "BK26", 303, None, "SP"),
        ("BK26-230-1SS", "BK26", 230, 1, "SS"),
        ("Bk-26-180", "BK26", 180, None, ""),
        ("bk26-032-1F", "BK26", 32, 1, "F"),
        ("BK-10RC", "BK", 10, None, "RC"),
        ("BK-10/1", "BK", 10, 1, ""),
    ],
)
def test_every_observed_dialect_parses(raw, campaign, sequence, subsample, kind):
    parsed = sample_ids.parse(raw)
    assert parsed is not None
    assert (parsed.campaign, parsed.sequence, parsed.subsample, parsed.kind) == (
        campaign,
        sequence,
        subsample,
        kind,
    )


@pytest.mark.parametrize("stub", ["BK26-", "BK26-S", "", "  ", "granite"])
def test_a_stub_is_rejected_rather_than_treated_as_a_key(stub):
    # The capture layers carry these on records kilometres apart; parsing one to an id is how
    # distinct field measurements get merged.
    assert sample_ids.parse(stub) is None


def test_normalise_collapses_the_prefix_hyphen_and_nothing_else():
    assert sample_ids.normalise("Bk-26-180") == "BK26-180"
    assert sample_ids.normalise(" bk26 - 180 ") == "BK26-180"
    # A two-part id from another numbering keeps its identity: BK-10 is not campaign BK10.
    assert sample_ids.normalise("BK-10RC") == "BK-10RC"


def test_combined_register_cells_inherit_the_campaign_prefix():
    assert sample_ids.split_combined("BK26-280, 280-1SS") == ("BK26-280", "BK26-280-1SS")
    assert sample_ids.split_combined("BK26-220S; 220-1S") == ("BK26-220S", "BK26-220-1S")
    # A bare fragment with nothing to inherit from is returned as written, for the caller
    # to report - not guessed into an id.
    assert sample_ids.split_combined("280-1SS") == ("280-1SS",)


def test_match_status_grades_how_two_ids_relate():
    assert sample_ids.match_status("BK26-180", "BK26-180") == "exact"
    assert sample_ids.match_status("Bk-26-180", "BK26-180") == "normalised"
    assert (
        sample_ids.match_status("BAK26-205RC", "BK26-205RC", aliases={"BAK26-205RC": "BK26-205RC"})
        == "alias"
    )
    # Without a person-verified alias, a typo stays unmatched - never repaired by loosening.
    assert sample_ids.match_status("BAK26-205RC", "BK26-205RC") == "unmatched"


def test_missing_numbers_reports_gaps_over_parseable_ids_only():
    ids = ["BK26-1SS", "BK26-2SS", "BK26-5SS", "BK26-", "granite"]
    assert sample_ids.missing_numbers(ids) == (3, 4)
    assert sample_ids.missing_numbers(["BK26-7SS"]) == ()
    assert sample_ids.missing_numbers([]) == ()
