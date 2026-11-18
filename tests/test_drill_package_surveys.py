"""The surveys a drill calculation valued, drawn by its drill package
(``core.drilling.package_surveys``, ``products.drill_package_surveys``)."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
from shapely.geometry import box

from mining_pipeline.engine.workflows.drill_package import execute
from mining_pipeline.products import color_ramps
from tests.helpers import proposed
from tests.test_drill_package import _no_hole, _synthetic_run


def with_surveys(run) -> None:
    """The run's surveys over F01, around TV01."""

    proposed.with_surveys(run, 600250.0, 5400250.0)


def test_a_package_of_no_hole_says_which_surveys_would_settle_it(tmp_path):
    import matplotlib.pyplot as plt

    from mining_pipeline.core.drilling.package_scene import PackageSettings, load_scene
    from mining_pipeline.products.drill_package_sections import prepare_drawing
    from mining_pipeline.products.drill_package_surveys import (
        draw_surveys,
        drawn_surveys,
        plan_handles,
        survey_colour,
    )

    spec, run = _synthetic_run(tmp_path)
    _no_hole(run)
    with_surveys(run)
    out = tmp_path / "package"
    execute(spec, run, out, area="Test Area", declination_date="2026-10-28", dpi=30)
    package = out / "package"
    facts = json.loads(
        (package / "Test_Area_Drill_Design_Package_Facts.json").read_text(encoding="utf-8")
    )
    assert "Test_Area_Survey_Table.png" in facts["pages"]
    assert [s["name"] for s in facts["surveys"]][0] == "F01-IP01"
    assert "geometry_wkt" not in facts["surveys"][0]
    table = pd.read_csv(package / "tables" / "Test_Area_Survey_Options.csv")
    assert table.survey_id.tolist()[0] == "F01-IP01" and len(table) == 4
    # The plan draws the best of each kind over the ground, in its kind's colour, the
    # recommended IP line bold and labelled.
    scene = load_scene(
        spec, run, PackageSettings(area="Test Area", declination_date="2026-10-28"),
        tmp_path / "cache",
    )  # fmt: skip
    from mining_pipeline.products.drill_package import summary_lines

    lines = summary_lines(scene)
    at = lines.index("SURVEYS THAT WOULD SETTLE IT")
    said = " ".join(lines[at + 1 : at + 3]).strip()
    assert said.startswith("F01 (near miss, peak persistence 0.25): F01-IP01, IP line")
    drawn = drawn_surveys(scene)
    assert [s["name"] for s in drawn] == ["F01-IP01", "F01-MAG01", "F01-SOIL01"]
    drawing = prepare_drawing(scene)
    fig, ax = plt.subplots()
    labels: list = []
    draw_surveys(ax, drawing, box(600000.0, 5400000.0, 600500.0, 5400500.0), True, labels)
    colours = {line.get_color() for line in ax.get_lines()}
    assert {survey_colour(kind) for kind in ("ip", "magnetics", "soil")} <= colours | {
        line.get_markerfacecolor() for line in ax.get_lines()
    }
    assert [label[2] for label in labels] == ["F01-IP01"]
    plt.close(fig)
    keys = [handle.get_label() for handle in plan_handles(drawing)]
    assert keys == [
        "IP line (best over its ground)",
        "magnetic infill lines (dashed: block)",
        "soil infill stations (dashed: block)",
    ]
    assert color_ramps.PROPOSED_SURVEY_COLOURS["ip"] == survey_colour("ip")


def test_the_survey_colours_stand_apart_from_the_holes_trenches_and_near_miss_shading():
    """Each survey colour lies far (CIEDE2000) from the drilled traces' magenta, the proposed
    holes' and trenches' colours, the historical trenches' browns, the packages' programme hole,
    option, volume and outline colours, the persistence palette the near misses are shaded in
    and the hillshade greys, and from the other survey colours."""

    import matplotlib
    from matplotlib.colors import to_rgb
    from skimage.color import deltaE_ciede2000, rgb2lab

    from mining_pipeline.core.drilling.hole_support import TRENCH_COLOUR
    from mining_pipeline.products.drill_package_sections import (
        OPTION_COLOUR,
        PROGRAMME_COLOURS,
        REGION_COLOUR,
    )

    def lab(colours):
        return rgb2lab(np.asarray(colours, float).reshape(-1, 1, 3)).reshape(-1, 3)

    def nearest(colour, others) -> float:
        others = lab(others)
        return float(deltaE_ciede2000(np.repeat(lab([colour]), len(others), 0), others).min())

    surveys = {k: to_rgb(v) for k, v in color_ramps.PROPOSED_SURVEY_COLOURS.items()}
    marks = [
        to_rgb(colour)
        for colour in (
            color_ramps.DRILL_TRACE_COLOUR,
            *color_ramps.PROPOSED_HOLE_COLOURS.values(),
            *color_ramps.PROPOSED_TRENCH_COLOURS,
            color_ramps.COINCIDENCE_COLOUR,
            *PROGRAMME_COLOURS,
            OPTION_COLOUR,
            REGION_COLOUR,
            "darkgreen",  # the area's outline on the plan
            "saddlebrown",  # the historical trenches on the plan
            "purple",  # the IP lines' labels on the plan
        )
    ] + [TRENCH_COLOUR]
    shading = color_ramps.colormap("persistence")(np.linspace(0, 1, 64))[:, :3]
    greys = matplotlib.colormaps["gray"](np.linspace(0, 1, 64))[:, :3]
    for kind, colour in surveys.items():
        assert nearest(colour, marks) > 20, kind
        assert nearest(colour, shading) > 20, kind
        assert nearest(colour, greys) > 20, kind
        others = [other for name, other in surveys.items() if name != kind]
        assert nearest(colour, others) > 45, kind
