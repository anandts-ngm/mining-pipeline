"""A drill package of an area no magnetic survey covers (Buduunkhad's BT-1) draws no empty
magnetic page: its long sections have no susceptibility page, and its colour caption says no
susceptibility is drawn (the owner's report of 2 December 2026)."""

from types import SimpleNamespace

from mining_pipeline.products.drill_package_long import long_section_sheets
from mining_pipeline.products.drill_package_sections import colour_caption


def _drawing(mag_paths):
    return SimpleNamespace(scene=SimpleNamespace(mag_paths=mag_paths, mvi_paths=[]), chi_top=0.005)


def test_an_area_with_no_magnetic_model_gets_no_susceptibility_long_section():
    line = SimpleNamespace(name="BT-1B-03", joints=[])
    sheets = long_section_sheets(_drawing([]), [line], "BT-1")  # ty: ignore[invalid-argument-type]
    without = [name for _, name in sheets]
    assert without == [
        "BT-1_Sections_Notes.png",
        "BT-1_Long_Section_BT-1B-03_Chargeability.png",
        "BT-1_Long_Section_BT-1B-03_Resistivity.png",
    ]
    sheets = long_section_sheets(_drawing(["block.vtu"]), [line], "BT-1")  # ty: ignore[invalid-argument-type]
    with_model = [name for _, name in sheets]
    assert with_model[-1] == "BT-1_Long_Section_BT-1B-03_Susceptibility.png"


def test_the_colour_caption_says_no_susceptibility_is_drawn_without_a_magnetic_model():
    assert "no magnetic survey covers the area" in colour_caption(_drawing([]))
    assert "susceptibility" in colour_caption(_drawing(["block.vtu"]))
    assert "no magnetic survey" not in colour_caption(_drawing(["block.vtu"]))
