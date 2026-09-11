"""One delivery for a licence worked as several areas."""

from __future__ import annotations

import json

import pytest
from docx import Document

from mining_pipeline.products.licence_view import AreaContribution, build_licence_view


def _campaign(folder, *, stage, picks, threshold, roots, lines=None, readings=None):
    folder.mkdir(parents=True, exist_ok=True)
    metrics = {"anomaly_picks": picks, "anomaly_threshold": threshold}
    if lines is not None:
        metrics |= {"production_lines": lines, "observations_10hz": readings}
    else:
        metrics |= {"ground_lines": 39, "ground_observations": 73_948}
    (folder / "XV_Magnetic_Campaign_Manifest_v01.json").write_text(
        json.dumps(
            {
                "stage": stage,
                "status": "PROVISIONAL_NON_SCORING",
                "metrics": metrics,
                "source_roots": [str(r) for r in roots],
            }
        ),
        encoding="utf-8",
    )
    (folder / "XV_Magnetic_Interpretation.qgz").write_bytes(b"qgz")
    return folder


def test_a_campaign_spanning_areas_is_the_licence_s_and_not_the_first_area_s(tmp_path):
    """Attributing a shared campaign to one area tells the others they were never surveyed.

    Kheseg Uul has over a gigabyte of magnetic data; a delivery that says "no survey covers
    this area" because its lines were filed under Zuun is worse than one that says nothing.
    """

    licence = _campaign(
        tmp_path / "licence",
        stage="INVERSION_READY",
        picks=23,
        threshold=229.35,
        roots=[tmp_path / "zuun", tmp_path / "kheseg_uul"],
        lines=205,
        readings=91_071,
    )
    areas = (
        AreaContribution(slug="kheseg_uul", name="Kheseg Uul"),
        AreaContribution(slug="zuun", name="Zuun"),
    )

    view = build_licence_view(
        licence_name="Nergui Undur",
        project_code="XV-023099",
        areas=areas,
        output_dir=tmp_path / "delivery",
        generated_at="2026-09-11",
        licence_magnetics=licence,
    )

    readme = (view.root / "01_kheseg_uul" / "README.txt").read_text(encoding="utf-8")
    assert "licence-wide campaign" in readme
    assert "no survey" not in readme.casefold()
    # The campaign is delivered once, under the licence, and its project is indexed where it
    # sits rather than copied away from the data it addresses.
    assert (view.root / "00_Licence" / "magnetics").is_dir()
    assert [p.parent.parent.name for p in view.qgis_projects] == ["00_Licence"]
    index = (view.root / "90_Interactive_Viewers" / "QGIS_Projects" / "README.txt").read_text(
        encoding="utf-8"
    )
    assert "00_Licence" in index


def test_an_area_with_its_own_campaign_keeps_its_own_threshold(tmp_path):
    """Sant is picked against its own background, which is 17x quieter than the licence's."""

    sant_campaign = _campaign(
        tmp_path / "sant_mag",
        stage="BASE_CORRECTED",
        picks=16,
        threshold=13.17,
        roots=[tmp_path / "sant"],
    )
    areas = (AreaContribution(slug="sant", name="Sant", magnetics=sant_campaign),)

    view = build_licence_view(
        licence_name="Nergui Undur",
        project_code="XV-023099",
        areas=areas,
        output_dir=tmp_path / "delivery",
        generated_at="2026-09-11",
    )

    assert view.report.is_file()
    assert (view.root / "01_sant" / "magnetics").is_dir()
    readme = (view.root / "01_sant" / "README.txt").read_text(encoding="utf-8")
    assert "magnetics: 2 file(s)" in readme


def test_a_file_the_platform_cannot_read_is_named_rather_than_fatal(tmp_path):
    """A delivery that stops on a path length is worse than one that says which file it is."""

    source = tmp_path / "delivered"
    source.mkdir()
    (source / "kept.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    areas = (AreaContribution(slug="urtiin_gol", name="Urtiin Gol", delivered=source),)

    view = build_licence_view(
        licence_name="Nergui Undur",
        project_code="XV-023099",
        areas=areas,
        output_dir=tmp_path / "delivery",
        generated_at="2026-09-11",
    )

    assert (view.root / "01_urtiin_gol" / "delivered_geochemistry" / "kept.csv").is_file()
    assert view.uncarried == ()


def test_a_delivery_never_deletes_a_folder_it_did_not_write(tmp_path):
    """Building starts by removing what is there, which is only safe for its own output.

    An output_dir aimed by accident at an archive would be recursively deleted before
    anything was validated, so the two are told apart by a marker, not by hope.
    """

    import pytest

    archive = tmp_path / "raw"
    archive.mkdir()
    (archive / "UB125476.CSV").write_text("precious", encoding="utf-8")

    with pytest.raises(ValueError, match="not written by this product"):
        build_licence_view(
            licence_name="Nergui Undur",
            project_code="XV-023099",
            areas=(AreaContribution(slug="sant", name="Sant"),),
            output_dir=archive,
            generated_at="2026-09-11",
        )

    assert (archive / "UB125476.CSV").read_text(encoding="utf-8") == "precious"


def test_a_delivery_refuses_to_build_inside_a_source_it_is_copying(tmp_path):
    import pytest

    source = tmp_path / "campaign"
    source.mkdir()
    (source / "model.vtu").write_text("x", encoding="utf-8")

    with pytest.raises(ValueError, match="overlaps a source"):
        build_licence_view(
            licence_name="Nergui Undur",
            project_code="XV-023099",
            areas=(AreaContribution(slug="sant", name="Sant", magnetics=source),),
            output_dir=source / "delivery",
            generated_at="2026-09-11",
        )


def test_rebuilding_its_own_delivery_is_allowed(tmp_path):
    areas = (AreaContribution(slug="sant", name="Sant"),)
    first = build_licence_view(
        licence_name="Nergui Undur",
        project_code="XV-023099",
        areas=areas,
        output_dir=tmp_path / "delivery",
        generated_at="2026-09-11",
    )
    assert (first.root / ".licence-view").is_file()

    second = build_licence_view(
        licence_name="Nergui Undur",
        project_code="XV-023099",
        areas=areas,
        output_dir=tmp_path / "delivery",
        generated_at="2026-09-12",
    )

    assert second.report.is_file()


def test_licence_wide_interpretation_is_carried_and_reported(tmp_path):
    """A target table derived from sealed area work belongs in the delivery, not beside it.

    The first act of a rebuild is to delete the delivery folder, so a product written into it
    by hand is lost on the next build. Naming it here is what makes it survive.
    """

    interpretation = tmp_path / "derived" / "target_geometry"
    interpretation.mkdir(parents=True)
    (interpretation / "targets.csv").write_text("target_id,depth_to_top_m\nT01,60\n", "utf-8")
    (interpretation / "targets.json").write_text("{}", "utf-8")

    view = build_licence_view(
        licence_name="Nergui Undur",
        project_code="XV-023099",
        areas=(AreaContribution(slug="zuun", name="Zuun"),),
        output_dir=tmp_path / "delivery",
        generated_at="2026-09-11",
        licence_interpretation=(("target_geometry", interpretation),),
    )

    carried = view.root / "00_Licence" / "target_geometry"
    assert sorted(path.name for path in carried.iterdir()) == ["targets.csv", "targets.json"]
    body = "\n".join(p.text for p in Document(str(view.report)).paragraphs)
    assert "Licence-wide interpretation" in body
    assert "target geometry: 2 file(s)" in body
    # And the estimate/measurement distinction is stated where the products are listed.
    assert "not measurements of geological boundaries" in body


def test_an_interpretation_folder_inside_the_delivery_is_refused(tmp_path):
    """Generating into the delivery is the mistake the rebuild would silently punish."""

    root = tmp_path / "delivery"
    inside = root / "00_Licence" / "target_geometry"
    inside.mkdir(parents=True)

    with pytest.raises(ValueError, match="overlaps a source"):
        build_licence_view(
            licence_name="Nergui Undur",
            project_code="XV-023099",
            areas=(AreaContribution(slug="zuun", name="Zuun"),),
            output_dir=root,
            generated_at="2026-09-11",
            licence_interpretation=(("target_geometry", inside),),
        )


def test_the_viewers_are_grouped_apart_from_the_reports(tmp_path):
    """A QGIS project needs software and an archive; a PDF needs neither.

    Seven sibling folders leave a reader to work out which of them they can actually open, so
    the two that are viewers sit together under one heading that says what they are.
    """

    view = build_licence_view(
        licence_name="Nergui Undur",
        project_code="XV-023099",
        areas=(AreaContribution(slug="zuun", name="Zuun"),),
        output_dir=tmp_path / "delivery",
        generated_at="2026-09-11",
    )

    viewers = view.root / "90_Interactive_Viewers"
    assert (viewers / "QGIS_Projects" / "README.txt").is_file()
    assert (viewers / "WebGL_3D_Scenes" / "README.txt").is_file()
    note = (viewers / "README.txt").read_text(encoding="utf-8")
    assert "not the deliverable itself" in note
    assert "00_Licence" in note
    # And the old flat folders are gone, so nothing is indexed in two places.
    assert not (view.root / "90_GIS").exists()
    assert not (view.root / "91_3D_Scene").exists()
