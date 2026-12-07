import json

import pytest

from mining_pipeline.products import pdf_map


def test_scientific_figure_bundle_rejects_unverified_parent_escape(tmp_path):
    path = tmp_path / "Example_Scientific_Figures.json"
    path.write_text(
        json.dumps(
            {
                "format": "scientific-figures/1",
                "qualifications": [],
                "pages": [{"content": "", "images": {"Image": "../outside.png"}}],
            }
        ),
        encoding="utf8",
    )
    with pytest.raises(ValueError, match="portable"):
        pdf_map.figure_bundle_dependencies(path)


def test_map_furniture_labels_remain_visible_after_white_scale_segment():
    scale = pdf_map._scale_bar(10, 20, 1000, 0.1)
    assert scale[-3] == "0 0 0 rg"
    assert "(0)" in scale[-2]
    north = pdf_map._north_arrow(10, 20)
    assert north[0] == "0 0 0 rg"
    assert "(N)" in north[1]
    # The arrow is the sheets' one arrow, named as they name it (consistency audit of
    # 7 December 2026, F18).
    assert "(grid north)" in north[2]
