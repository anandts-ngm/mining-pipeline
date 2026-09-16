"""The body-dimension sheet: one table per method, the five numbers, nothing re-derived."""

from __future__ import annotations

import re

from mining_pipeline.products import dimension_sheet


def _body(target_id, volume, top=12.0, bottom=180.0, length=600.0, width=300.0, thick=120.0):
    return {
        "target_id": target_id,
        "volume_m3": volume,
        "volume_m3_low": volume * 0.7,
        "volume_m3_high": volume * 1.6,
        "depth_to_top_m": top,
        "depth_to_top_m_low": top - 5,
        "depth_to_top_m_high": top + 20,
        "depth_to_bottom_m": bottom,
        "true_thickness_m": thick,
        "length_m": length,
        "width_m": width,
        "vertical_extent_m": bottom - top,
        "value_max": 1.5,
        "doi_constrained_fraction": 1.0,
    }


def test_method_is_read_from_the_target_id():
    assert dimension_sheet.method_of("B02-MVI-03") == "MVI"
    assert dimension_sheet.method_of("B01-SCALAR-11") == "SCALAR"
    assert dimension_sheet.method_of("IP3D-01") == "IP3D"
    assert dimension_sheet.method_of("G02-MVI-01") == "MVI"  # a walked block's body
    assert dimension_sheet.method_of("ZN-L6-IP01") is None  # a 2.5-D zone, not a 3-D body


def test_one_table_per_method_and_no_body_lands_on_the_wrong_one(tmp_path):
    bodies = [
        _body("B01-MVI-01", 3.2e7),
        _body("B02-MVI-02", 4.8e6),
        _body("IP3D-01", 1.9e8, top=0.0, bottom=322.0),
        _body("B01-SCALAR-01", 1.0e7),  # not requested: must not appear
    ]
    result = dimension_sheet.write_dimension_sheet(
        tmp_path / "dims.pdf", title="T", subtitle="S", bodies=bodies, methods=("MVI", "IP3D")
    )

    assert result.pages == 2
    assert result.bodies_by_method == {"MVI": 2, "IP3D": 1}
    raw = result.path.read_bytes()
    assert len(re.findall(rb"/Type\s*/Page[^s]", raw)) == 2
    text = raw.decode("latin-1")
    assert "B01-MVI-01" in text and "IP3D-01" in text
    assert "B01-SCALAR-01" not in text
    # Largest first within a method, and the volume printed in Mm3 with its band.
    assert text.index("B01-MVI-01") < text.index("B02-MVI-02")
    # Parentheses are escaped inside a PDF string, so the band is matched in two halves.
    assert "32.00" in text and "22.40-51.20" in text
    # Each method states its own depth caveat.
    assert "Magnetic depth" in text and "Electrical depth" in text


def test_a_method_with_no_bodies_still_gets_its_page_and_says_so(tmp_path):
    result = dimension_sheet.write_dimension_sheet(
        tmp_path / "dims.pdf", title="T", subtitle="S", bodies=[_body("B01-MVI-01", 1e6)]
    )
    assert result.pages == 2 and result.bodies_by_method == {"MVI": 1, "IP3D": 0}
    assert "No body of this method meets the reporting threshold" in result.path.read_text(
        encoding="latin-1"
    )


def test_the_ip_page_says_which_line_each_body_stands_on(tmp_path):
    """A joint inversion puts model everywhere between its lines.

    So the sheet has to say which line a body actually sits on, and how far the nearest reading
    is when it sits on none - otherwise a number read off regularisation looks like a measurement.
    """

    result = dimension_sheet.write_dimension_sheet(
        tmp_path / "dims.pdf",
        title="T",
        subtitle="S",
        bodies=[_body("IP3D-01", 1.9e8), _body("IP3D-03", 5.0e5)],
        methods=("IP3D",),
        body_lines={
            "IP3D-01": "on ZN-L5 and ZN-L6, where the 2.5-D zones agree",
            "IP3D-03": "between lines - nearest ZN-L5 at 310 m, so the model there is "
            "regularisation",
        },
        method_context={"IP3D": "one octree over ZN-L1, ZN-L5, ZN-L6"},
    )
    text = result.path.read_bytes().decode("latin-1")
    assert "one octree over ZN-L1, ZN-L5, ZN-L6" in text
    assert "Which line each body stands on" in text
    assert "ZN-L6" in text and "nearest ZN-L5 at 310 m" in text
    # Without the attribution the page is unchanged, so other licences are not forced to carry it.
    plain = dimension_sheet.write_dimension_sheet(
        tmp_path / "plain.pdf",
        title="T",
        subtitle="S",
        bodies=[_body("IP3D-01", 1.9e8)],
        methods=("IP3D",),
    )
    assert "Which line each body stands on" not in plain.path.read_bytes().decode("latin-1")
