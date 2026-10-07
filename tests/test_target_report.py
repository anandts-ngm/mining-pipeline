"""The target report, checked for the things a persuasive document must not get wrong."""

from __future__ import annotations

import zlib

import pytest
from pypdf import PdfReader

from mining_pipeline.products import target_report

BODY = {
    "target_id": "B02-SCALAR-03",
    "source": "MAG_B02 SCALAR inversion",
    "dimensionality": "3-D voxel model",
    "quantity": "susceptibility",
    "unit": "SI",
    "centroid_easting_m": 686086.88,
    "centroid_northing_m": 5452053.39,
    "centroid_elevation_m": 729.19,
    "peak_easting_m": 686100.0,
    "peak_northing_m": 5452050.0,
    "peak_elevation_m": 740.0,
    "ground_elevation_m": 961.14,
    "elevation_top_m": 837.5,
    "elevation_bottom_m": 720.9,
    "depth_to_top_m": 123.64,
    "depth_to_top_m_low": 31.8,
    "depth_to_top_m_high": 123.64,
    "depth_to_bottom_m": 240.25,
    "length_m": 767.04,
    "length_m_low": 767.04,
    "length_m_high": 1777.3,
    "width_m": 385.9,
    "true_thickness_m": 195.69,
    "vertical_extent_m": 175.0,
    "volume_m3": 23328125.0,
    "volume_m3_low": 23140625.0,
    "volume_m3_high": 77812500.0,
    "dip_deg": 2.29,
    "dip_azimuth_deg": 72.21,
    "strike_deg": 342.21,
    "long_axis_plunge_deg": 2.15,
    "shape_class": "blob-like (no reliable attitude)",
    "value_max": 0.0666,
    "value_mean": 0.0512,
    "doi_constrained_fraction": 1.0,
    "level_basis": "p90 of the interpretable model",
    "band_basis": "span across thresholds; the body boundary is the dominant uncertainty",
    "depth_caveat": target_report.MAGNETIC_LIMIT,
}
ZONE = {
    "target_id": "ZN-L6-IP01",
    "line_id": "ZN-L6",
    "along_from_m": 1600.0,
    "along_to_m": 2900.0,
    "depth_to_top_m": 23.375,
    "depth_to_bottom_m": 334.25,
    "apparent_width_m": 1300.0,
    "apparent_dip_deg": 0.99,
    "value_max": 24.41,
    "resistivity_median_ohm_m": 1879.0,
    "doi_constrained_fraction": 0.135,
}
OVERLAP = {
    "volume_target_id": "B02-SCALAR-03",
    "section_target_id": "ZN-L6-IP01",
    "line_id": "ZN-L6",
    "shared_cells": 94,
    "along_from_m": 2337.5,
    "along_to_m": 2737.5,
    "depth_from_m": 92.125,
    "depth_to_m": 235.875,
    "body_centroid_distance_to_line_m": 17.39,
}


def _text(path) -> str:
    """Every content stream in the PDF, decompressed, as one string."""

    raw = path.read_bytes()
    found = []
    marker = b"stream\n"
    position = 0
    while (start := raw.find(marker, position)) != -1:
        end = raw.find(b"\nendstream", start)
        blob = raw[start + len(marker) : end]
        try:
            found.append(zlib.decompress(blob).decode("latin-1"))
        except zlib.error:
            found.append(blob.decode("latin-1", errors="replace"))
        position = end
    return "\n".join(found)


def test_the_first_page_says_what_the_numbers_are_before_showing_any(tmp_path):
    """A target table is the most persuasive document a programme produces.

    The distinction between an inversion estimate and a geological boundary has to arrive
    before the numbers do, not in a footnote after them.
    """

    result = target_report.write_target_report(
        tmp_path / "targets.pdf",
        title="Nergui Undur - drill targets",
        subtitle="XV-023099",
        bodies=[BODY],
        zones=[ZONE],
        overlaps=[OVERLAP],
    )

    body = _text(result.path)
    assert "The key point" in body
    assert "interpreted geophysical estimates, not exact geological boundaries" in body
    # The three quantities a single section cannot give are named on the cover, not buried.
    assert "Length - the body continues off the line" in body
    assert "3-D volume - there is no width perpendicular" in body


def test_every_dimension_is_printed_with_the_band_it_spans(tmp_path):
    """The band is the estimate; a bare number reads as a measurement."""

    result = target_report.write_target_report(
        tmp_path / "targets.pdf", title="T", subtitle="S", bodies=[BODY]
    )

    body = _text(result.path)
    assert "124  \\(32-124\\)" in body or "124  (32-124)" in body
    assert "767  (767-1,777)" in body or "767  \\(767-1,777\\)" in body
    assert "23.33  (23.14-77.81)" in body or "23.33  \\(23.14-77.81\\)" in body


def test_a_missing_measurement_is_a_dash_not_a_zero(tmp_path):
    """A zero depth would read as an outcropping body rather than as an absent DEM."""

    result = target_report.write_target_report(
        tmp_path / "targets.pdf",
        title="T",
        subtitle="S",
        bodies=[{**BODY, "depth_to_top_m": float("nan"), "depth_to_top_m_low": None}],
    )

    body = _text(result.path)
    assert "Depth to top" in body
    assert "0 m" not in body.split("Depth to top")[1][:40]


def test_the_overlap_sheet_refuses_to_report_a_shared_volume(tmp_path):
    result = target_report.write_target_report(
        tmp_path / "targets.pdf",
        title="T",
        subtitle="S",
        bodies=[BODY],
        zones=[ZONE],
        overlaps=[OVERLAP],
    )

    body = _text(result.path)
    assert "no width to share" in body
    assert "B02-SCALAR-03" in body and "ZN-L6-IP01" in body
    assert "94" in body


def test_overlap_report_marks_diagnostic_sources_and_same_acquisition_consistency(tmp_path):
    overlap = {
        **OVERLAP,
        "decision_use": "diagnostic_only",
        "decision_basis": "IP fit ITERATION_LIMIT; no decision corroboration",
        "acquisition_relationship": "same_acquisition_consistency",
        "qualified_shared_cells": 0,
    }
    result = target_report.write_target_report(
        tmp_path / "targets.pdf",
        title="T",
        subtitle="S",
        bodies=[BODY],
        zones=[ZONE],
        overlaps=[overlap],
    )
    body = _text(result.path)
    assert "Diagnostic overlap" in body
    assert "Same acquisition" in body
    assert "ITERATION_LIMIT" in body
    assert "Two independent methods describing" not in body


def test_report_keeps_an_unassessed_body_inspectable_with_explicit_qualification(tmp_path):
    result = target_report.write_target_report(
        tmp_path / "targets.pdf",
        title="T",
        subtitle="S",
        bodies=[{**BODY, "decision_use": "not_assessed"}],
    )
    assert result.bodies == 1
    assert "Unassessed qualification" in _text(result.path)


def test_empty_positive_overlap_leaves_legacy_model_coverage_unrecorded(tmp_path):
    result = target_report.write_target_report(
        tmp_path / "targets.pdf", title="T", subtitle="S", bodies=[BODY], overlaps=[]
    )

    assert "IP model coverage is unrecorded" in _text(result.path)
    assert "No inverted IP line crosses this body" not in _text(result.path)


def test_an_area_with_nothing_still_produces_a_report(tmp_path):
    """Zuun has no geochemistry and no inverted line; the report must still state that."""

    result = target_report.write_target_report(
        tmp_path / "targets.pdf", title="Zuun", subtitle="S", bodies=[], zones=[], overlaps=[]
    )

    assert result.path.is_file()
    assert result.bodies == 0 and result.detail_sheets == ()
    body = _text(result.path)
    assert "No interpreted body meets the reporting threshold." in body
    assert "No positive IP zone is reported" in body
    assert "IP model coverage is unrecorded" in body


def test_a_detail_sheet_is_written_for_each_target_up_to_the_limit(tmp_path):
    bodies = [
        {**BODY, "target_id": f"T{index:02d}", "volume_m3": 1e6 * index} for index in range(1, 6)
    ]

    result = target_report.write_target_report(
        tmp_path / "targets.pdf", title="T", subtitle="S", bodies=bodies, detail_limit=3
    )

    # Largest first, so the three detail sheets are the three largest bodies.
    assert result.detail_sheets == ("T05", "T04", "T03")
    # cover + register + three detail sheets + IP zones + map picks + overlap + basis
    assert result.pages >= 1 + 1 + 3 + 1 + 1 + 1 + 1


def test_the_two_standing_limits_appear_whatever_the_area_holds(tmp_path):
    result = target_report.write_target_report(
        tmp_path / "targets.pdf", title="T", subtitle="S", bodies=[BODY]
    )

    body = _text(result.path)
    assert "no inherent depth resolution" in body
    assert "magnetisation vector is not a geological dip" in body.casefold()


@pytest.mark.parametrize("digits", [0, 2])
def test_a_non_numeric_cell_never_becomes_a_number(digits):
    assert target_report._number("not a number", digits) == "-"
    assert target_report._number(None, digits) == "-"
    assert target_report._number(float("inf"), digits) == "-"


PICK = {
    "anomaly_id": "AN-001",
    "rank": 1,
    "easting_m": 673345.0,
    "northing_m": 5444975.0,
    "footprint_m": 155.0,
    "residual_tmi_nt": 44.058,
    "analytic_signal_nt_m": 0.285,
    "polarity": "positive",
    "strength": "high",
    "block_id": "GROUND-B01",
}


def test_a_map_pick_carries_position_and_refuses_depth(tmp_path):
    """The weakest of the three tiers and the one most often quoted as the strongest.

    Sant's campaign produced grids and picks and no inversion at all, so its whole report
    rests on this page - and a pick has no depth, thickness or volume.
    """

    result = target_report.write_target_report(
        tmp_path / "targets.pdf", title="Sant", subtitle="S", bodies=[], picks=[PICK]
    )

    body = _text(result.path)
    assert result.picks == 1
    assert "AN-001" in body and "155" in body
    assert "No depth, thickness, dip or volume is claimed" in body
    assert "A map pick cannot give you" in body
    assert "Depth - a map anomaly has none" in body


def test_an_area_with_no_picks_says_so_on_the_same_page(tmp_path):
    result = target_report.write_target_report(
        tmp_path / "targets.pdf", title="T", subtitle="S", bodies=[BODY]
    )

    assert "No anomaly pick covers this area." in _text(result.path)


def test_a_body_that_merges_at_the_looser_threshold_is_flagged_as_unresolved(tmp_path):
    """A volume that grows 1,500x across the bracket is not a range, it is a non-separation.

    B02-SCALAR-06 on the real licence spans 0.05 to 77.81 Mm3: at the looser level it has
    merged with the ground around it, and reporting that as a band invites a reader to take
    the midpoint.
    """

    merged = {
        **BODY,
        "target_id": "MERGES",
        "volume_m3": 120000.0,
        "volume_m3_low": 50000.0,
        "volume_m3_high": 77812500.0,
    }

    result = target_report.write_target_report(
        tmp_path / "targets.pdf", title="T", subtitle="S", bodies=[merged]
    )

    body = _text(result.path)
    assert "Not separable at this threshold" in body
    assert "merges with the ground around it" in body
    visible = " ".join(
        " ".join(page.extract_text().split()) for page in PdfReader(result.path).pages
    )
    assert "should be read as unresolved rather than as a range" in visible


def test_a_body_with_a_tight_band_carries_no_such_flag(tmp_path):
    result = target_report.write_target_report(
        tmp_path / "targets.pdf", title="T", subtitle="S", bodies=[BODY]
    )

    # BODY spans 23.14 to 77.81 Mm3, a factor of 3.4 - a real range, not a merge.
    assert "Not separable at this threshold" not in _text(result.path)


def test_a_diagnostic_only_target_is_marked_and_yields_its_detail_sheet_to_usable_ones(tmp_path):
    """A failed model's large blob must not take the detail sheet a decision-grade body needs."""

    failed = {
        **BODY,
        "target_id": "IP3D-01",
        "volume_m3": 9.0e9,
        "decision_use": "diagnostic_only",
        "decision_basis": "DC fit ITERATION_LIMIT. Drawn for diagnosis, not for decisions.",
    }
    usable = {**BODY, "decision_use": "not_assessed"}
    failed_zone = {**ZONE, "target_id": "ZN-L8-IP01", "line_id": "ZN-L8"}
    failed_zone["decision_use"] = "diagnostic_only"

    result = target_report.write_target_report(
        tmp_path / "targets.pdf",
        title="T",
        subtitle="S",
        bodies=[failed, usable],
        zones=[failed_zone, ZONE],
        detail_limit=1,
    )

    assert result.detail_sheets == ("B02-SCALAR-03",)
    text = _text(result.path)
    assert "IP3D-01 *" in text and "ZN-L8-IP01 *" in text
    assert "ZN-L6-IP01 *" not in text and "B02-SCALAR-03 *" not in text
    assert "* Diagnostic only: the inversion behind this target" in text

    both = target_report.write_target_report(
        tmp_path / "both.pdf", title="T", subtitle="S", bodies=[failed, usable], detail_limit=2
    )
    assert both.detail_sheets == ("B02-SCALAR-03", "IP3D-01")
    assert "Diagnostic only, not a drill target. DC fit ITERATION_LIMIT" in _text(both.path)
