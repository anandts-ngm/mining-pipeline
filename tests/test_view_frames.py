"""Drawing a 3-D view from fixed camera positions and comparing two drawings of it
(``engine/publication/view_frames``), the check that a change to how the view draws leaves the
picture as it was."""

from __future__ import annotations

import numpy as np

from mining_pipeline.engine.publication.view_frames import VIEWS, capture, compare, with_viewer
from tests.helpers.browser import require_browser


def test_a_page_takes_another_checkouts_viewer_scripts_in_its_lists_order(tmp_path):
    viewer = tmp_path / "viewer"
    viewer.mkdir()
    names = (
        "scene_i18n.js",
        "scene_loading.js",
        "vendor_three.js",
        "scene_tools.js",
        "scene_page.js",
    )
    for name in names:
        (viewer / name).write_text(
            f"// {name} is generated from it\nconst NEW_{name.split('_', 1)[1][:-3]}=1;",
            encoding="utf-8",
        )
    page = (
        "<html><head></head><body>"
        "<script>\n// scene_i18n.js is generated from it\nconst OLD_i18n=1;\n"
        "// scene_loading.js is generated from it\nconst OLD_loading=1;</script>"
        '<script id="scene" type="application/json">{"a": 1}</script>'
        "<script>SceneLoading.read(0.5)</script>"
        "<script>\n// vendor_three.js is generated from it\nconst OLD_three=1;\n"
        "// scene_tools.js is generated from it\nconst OLD_tools=1;\n"
        "// scene_camera.js is generated from it\nconst OLD_camera=1;\n"
        "// scene_page.js is generated from it\nconst OLD_page=1;</script>"
        "</body></html>"
    )
    swapped = with_viewer(page, viewer)
    assert "OLD_" not in swapped
    # Each element takes the scripts of its list the folder holds, in the list's order; a script
    # the folder lacks (scene_camera.js here) is left out, and the data are untouched.
    assert swapped.index("NEW_i18n") < swapped.index("NEW_loading") < swapped.index("NEW_three")
    assert swapped.index("NEW_three") < swapped.index("NEW_tools")
    # The vendored three.js is found as the compiled scripts are, so it is taken once.
    assert swapped.count("NEW_three") == 1
    assert swapped.index("NEW_tools") < swapped.index("NEW_page")
    assert '{"a": 1}' in swapped and "SceneLoading.read(0.5)" in swapped


def test_two_drawings_are_compared_pixel_by_pixel():
    one = np.zeros((4, 5, 4), np.uint8)
    other = one.copy()
    assert compare(one, other) == {
        "identical": True,
        "pixels": 0,
        "share": 0.0,
        "max_levels": 0,
        "over_2_levels": 0,
    }
    other[0, 0, 1] = 2
    other[1, 2, 0] = 9
    found = compare(one, other)
    assert not found["identical"] and found["pixels"] == 2 and found["max_levels"] == 9
    assert found["over_2_levels"] == 1 and found["share"] == 2 / 20
    assert compare(None, None) == {"identical": True, "drawn": False}
    assert compare(one, None)["identical"] is False


def test_a_view_drawn_twice_from_each_position_is_the_same_picture(tmp_path):
    """Drawn twice by software WebGL, the trench view gives the same picture to the byte from each
    position. Each position the view has something to frame in its area is drawn; the view has a
    trench but no shell or hole, so those two positions draw nothing."""

    from tests.test_dug_trenches import _trench_view

    _, page = _trench_view(tmp_path)
    browser = require_browser("drawing a view from fixed camera positions")
    first = capture(page, browser=browser, area="Block", window=(700, 500))
    second = capture(page, browser=browser, area="Block", window=(700, 500))
    assert first["errors"] == [] and second["errors"] == []
    assert set(first["frames"]) == set(VIEWS)
    for name in ("opening", "area", "trench"):
        assert first["frames"][name] is not None, name
    assert first["frames"]["shell"] is None and first["frames"]["holes"] is None
    for name in VIEWS:
        assert compare(first["frames"][name], second["frames"][name])["identical"], name
    # The positions differ: no two frame the view alike.
    drawn = [first["frames"][name] for name in VIEWS if first["frames"][name] is not None]
    assert all(not compare(a, b)["identical"] for k, a in enumerate(drawn) for b in drawn[k + 1 :])


def test_a_view_that_reports_an_error_to_the_console_fails_its_capture(tmp_path):
    """The capture collects the errors the view check collects: what the page reports through
    ``console.error`` as well as what it throws, so a comparison cannot pass a view the site
    check would refuse."""

    from tests.test_dug_trenches import _trench_view

    _, page = _trench_view(tmp_path)
    browser = require_browser("drawing a view from fixed camera positions")
    drawn = capture(
        page, browser=browser, views=("opening",), window=(500, 400),
        splice="console.error('a layer did not load', 3);",
    )  # fmt: skip
    assert drawn["errors"] == ["console.error: a layer did not load 3"]
    assert drawn["frames"]["opening"] is not None
