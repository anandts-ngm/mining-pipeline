"""The body-dimension sheet: one table per method, the five numbers, nothing re-derived."""

from __future__ import annotations

import re

from pypdf import PdfReader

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
    text = " ".join(PdfReader(result.path).pages[0].extract_text().split())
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


def test_populated_sheet_keeps_all_rows_and_long_line_qualifications_visible(tmp_path):
    identifiers = [f"IP3D-{index:02}" for index in range(1, 19)]
    qualification = " ".join(
        f"Qualification {index:03} describes unsupported interpolation between survey lines."
        for index in range(80)
    )
    result = dimension_sheet.write_dimension_sheet(
        tmp_path / "populated.pdf",
        title="Populated model dimensions",
        subtitle="Non-unique interpretation",
        bodies=[_body(identifier, 1e6 * index) for index, identifier in enumerate(identifiers, 1)],
        methods=("IP3D",),
        body_lines=dict.fromkeys(identifiers, qualification),
    )
    reader = PdfReader(result.path)
    assert result.pages == len(reader.pages)
    texts = []
    for number, page in enumerate(reader.pages, 1):
        positions = []

        def collect(text, _cm, tm, _font, size, positions=positions):
            if text.strip():
                positions.append((text.strip(), tm[4], tm[5], size))

        texts.append(page.extract_text(visitor_text=collect))
        assert f"Page {number}" in texts[-1]
        for text, _x, y, _size in positions:
            assert 28 <= y <= 565, f"Text outside printable page: {text[:80]} at {y}"
            if y != 30:
                assert y >= 70, f"Body text overlaps footer: {text[:80]} at {y}"
    text = " ".join(" ".join(texts).split())
    for identifier in identifiers:
        assert text.count(identifier) == 2, f"Missing table row or line attribution: {identifier}"
    assert text.count("Qualification 079") == len(identifiers)
    assert len(reader.pages) > 1
    assert "Electrical depth" in text
    assert "Peak is the largest model value inside the body" in text
