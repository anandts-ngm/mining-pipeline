"""Delivery intake: what a survey must tell apart before anything is registered."""

from __future__ import annotations

import csv
from pathlib import Path

from mining_pipeline.core.intake import (
    Disposition,
    index_existing,
    survey,
    write_proposal,
)


def _file(path: Path, content: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def test_survey_separates_the_four_cases_a_file_browser_cannot(tmp_path):
    """Name and content disagree in both directions, and each disagreement means something else."""

    raw = tmp_path / "raw"
    _file(raw / "02_DEM" / "alos.tif", b"ALOS-BYTES")
    _file(raw / "03_Geology" / "map.jpg", b"MAP-BYTES")

    delivery = tmp_path / "delivery"
    _file(delivery / "alos.tif", b"ALOS-BYTES")  # already held, same name
    _file(delivery / "sub" / "alos_copy.tif", b"ALOS-BYTES")  # already held, new name
    _file(delivery / "new_assay.csv", b"ASSAY")  # genuinely new
    _file(delivery / "dup" / "assay_again.csv", b"ASSAY")  # second copy in this delivery
    _file(delivery / "99_Excluded_Backups" / "old.tif", b"OLD")  # producer excluded it

    proposal = survey(delivery, raw, verify_content=True)
    by_name = {c.path.name: c for c in proposal.candidates}

    assert by_name["alos.tif"].disposition is Disposition.REGISTERED
    assert by_name["alos_copy.tif"].disposition is Disposition.RENAMED
    assert by_name["alos_copy.tif"].matches == "alos.tif"
    assert by_name["new_assay.csv"].disposition is Disposition.NEW
    assert by_name["assay_again.csv"].disposition is Disposition.DUPLICATE
    assert by_name["old.tif"].disposition is Disposition.EXCLUDED

    # Only the genuinely new file counts toward what a transfer would cost.
    assert proposal.new_bytes == len(b"ASSAY")
    assert proposal.counts[Disposition.NEW.value] == 1


def test_same_name_different_content_is_flagged_rather_than_silently_registered(tmp_path):
    """The case that would corrupt an archive: a familiar name carrying unfamiliar bytes."""

    raw = tmp_path / "raw"
    _file(raw / "sample_master.xlsx", b"VERSION-ONE")
    delivery = tmp_path / "delivery"
    _file(delivery / "sample_master.xlsx", b"VERSION-TWO")

    candidate = survey(delivery, raw, verify_content=True).candidates[0]

    assert candidate.disposition is Disposition.NEW
    assert candidate.matches == "sample_master.xlsx"
    assert "resolve before registering" in candidate.note


def test_only_content_verification_sees_a_rename(tmp_path):
    """The cheap mode has a blind spot, and it should be an honest one.

    Name-and-size matching cannot recognise the same bytes under a different name, so it reports
    the file as new. That is the safe direction to be wrong in - it proposes a copy that turns out
    redundant, rather than skipping one that was needed."""

    raw = tmp_path / "raw"
    _file(raw / "held.tif", b"SAME")
    delivery = tmp_path / "delivery"
    _file(delivery / "renamed.tif", b"SAME")

    verified = survey(delivery, raw, verify_content=True).candidates[0]
    assert verified.disposition is Disposition.RENAMED
    assert verified.matches == "held.tif"
    assert survey(delivery, raw).candidates[0].disposition is Disposition.NEW


def test_exclusion_matches_a_parent_folder_not_just_a_filename(tmp_path):
    """One rule has to cover a directory, because that is how producers mark material."""

    raw = tmp_path / "raw"
    raw.mkdir()
    delivery = tmp_path / "delivery"
    _file(delivery / "Historical_Source_Scans_Not_For_Analysis" / "scan.jpg", b"S")
    _file(delivery / "90_Reference_Only" / "ref.tif", b"R")
    _file(delivery / "keep" / "real.csv", b"K")

    dispositions = {c.path.name: c.disposition for c in survey(delivery, raw).candidates}

    assert dispositions["scan.jpg"] is Disposition.EXCLUDED
    assert dispositions["ref.tif"] is Disposition.EXCLUDED
    assert dispositions["real.csv"] is Disposition.NEW


def test_proposal_puts_the_decisions_first(tmp_path):
    """A reviewer should meet what needs deciding before what is already settled."""

    raw = tmp_path / "raw"
    _file(raw / "held.tif", b"HELD")
    delivery = tmp_path / "delivery"
    _file(delivery / "held.tif", b"HELD")
    _file(delivery / "brand_new.csv", b"NEW")
    _file(delivery / "99_Excluded" / "junk.txt", b"J")

    destination = write_proposal(
        survey(delivery, raw, verify_content=True), tmp_path / "out" / "proposal.csv"
    )
    with destination.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))

    assert [r["disposition"] for r in rows][0] == Disposition.NEW.value
    assert rows[-1]["disposition"] == Disposition.REGISTERED.value
    assert {r["filename"] for r in rows} == {"held.tif", "brand_new.csv", "junk.txt"}


def test_missing_archive_makes_every_file_new_rather_than_failing(tmp_path):
    """A first delivery into an empty area is an ordinary case, not an error."""

    delivery = tmp_path / "delivery"
    _file(delivery / "first.csv", b"1")

    by_name, by_hash = index_existing(tmp_path / "does-not-exist")
    assert (by_name, by_hash) == ({}, {})
    assert (
        survey(delivery, tmp_path / "does-not-exist").candidates[0].disposition is Disposition.NEW
    )


def test_a_second_held_root_stops_the_campaign_reading_as_new(tmp_path):
    """An area keeps data in more than one tree, and a delivery normally contains both.

    Surveying Buduunkhad against the raw archive alone reported 116,260 camera frames and every
    per-block raster as new, because those live under the campaign root rather than under raw.
    The hand-written filters written to suppress them leaked three times; naming the other root is
    what removes the need for them.
    """

    raw = tmp_path / "raw"
    _file(raw / "register.csv", b"REGISTER")
    campaign = tmp_path / "campaign"
    _file(campaign / "B1" / "dom.tif", b"ORTHO-BYTES")

    delivery = tmp_path / "delivery"
    _file(delivery / "5. Drone" / "B1" / "dom.tif", b"ORTHO-BYTES")
    _file(delivery / "lab" / "assay.csv", b"ASSAY")

    without = {
        c.path.name: c.disposition for c in survey(delivery, raw, verify_content=True).candidates
    }
    assert without["dom.tif"] is Disposition.NEW, "precondition: raw alone cannot see the campaign"

    with_campaign = survey(delivery, raw, also_held=[campaign], verify_content=True)
    dispositions = {c.path.name: c.disposition for c in with_campaign.candidates}

    assert dispositions["dom.tif"] is Disposition.REGISTERED
    assert dispositions["assay.csv"] is Disposition.NEW
    assert with_campaign.new_bytes == len(b"ASSAY")


def test_index_spans_every_root_it_is_given(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    _file(a / "one.txt", b"ONE")
    _file(b / "two.txt", b"TWO")

    by_name, by_hash = index_existing(a, b, tmp_path / "absent")

    assert set(by_name) == {"one.txt", "two.txt"}
    assert set(by_hash.values()) == {"one.txt", "two.txt"}
