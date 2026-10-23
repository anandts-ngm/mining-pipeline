"""Survey-line geometry and levelling on generic line frames and plain record tracks."""

from __future__ import annotations

import math

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import LineString

from mining_pipeline.core import survey_lines


def _line(name, block, start, end, *, cross=0.0):
    (x0, y0), (x1, y1) = start, end
    return {
        "name": name,
        "block_id": block,
        "azimuth_deg": math.degrees(math.atan2(x1 - x0, y1 - y0)) % 360.0,
        "length_m": math.hypot(x1 - x0, y1 - y0),
        "cross_coordinate_m": cross,
        "geometry": LineString([start, end]),
    }


def test_roles_come_from_each_blocks_own_directions():
    rows = [_line(f"N{x}", "north", (x, 0), (x, 1000), cross=x) for x in (0, 50, 100, 150)]
    rows[1] = _line("N50", "north", (50, 1000), (50, 0), cross=50)
    rows += [_line("NX", "north", (-20, 400), (170, 410), cross=75)]
    rows += [_line(f"S{y}", "south", (0, -y), (800, -y), cross=y) for y in (500, 600, 700)]
    lines = gpd.GeoDataFrame(rows, crs=32647)  # ty: ignore[no-matching-overload]

    roles = survey_lines.classify_line_roles(lines, 25.0)

    by_name = roles.set_index("name")
    # A line flown the other way along the axis is still a production line, and a block whose
    # lines all run one way keeps them all as production lines.
    assert by_name.loc["NX", "line_role"] == "tie"
    assert (by_name.drop(index="NX").line_role == "production").all()
    # The tie sits between N50 and N100 across the axis and does not count as a step.
    assert np.isnan(by_name.loc[["N0", "NX", "S500"], "spacing_from_previous_m"]).all()
    assert by_name.loc[["N50", "N100", "N150"], "spacing_from_previous_m"].tolist() == [50.0] * 3
    assert by_name.loc[["S600", "S700"], "spacing_from_previous_m"].tolist() == [100.0, 100.0]
    assert "line_role" not in lines


def test_axial_angles_cluster_by_gap_and_join_across_north():
    clusters = survey_lines.cluster_axial_angles(np.array([8.0, 12.0, 190.0, 98.0, 102.0, 280.0]))
    np.testing.assert_allclose(clusters, [10.0, 100.0])

    wrapped = survey_lines.cluster_axial_angles(np.array([178.0, 179.5, 1.0, 2.5, 90.0]))
    assert len(wrapped) == 2
    assert wrapped[0] == pytest.approx(0.25)
    assert wrapped[1] == pytest.approx(90.0)

    assert survey_lines.cluster_axial_angles([0.0, 20.0, 40.0]) == pytest.approx((10.0, 40.0))
    assert survey_lines.cluster_axial_angles([0.0, 20.0, 40.0], gap_deg=35.0) == pytest.approx(
        (20.0,)
    )


def _parallel_block(offsets, *, block="A"):
    rows = [_line(f"{block}{x:g}", block, (x, 0), (x, 1000)) for x in offsets]
    return gpd.GeoDataFrame(rows, crs=32647).assign(line_role="production")  # ty: ignore[no-matching-overload]


def test_spacing_is_measured_along_plain_lines_and_a_gap_is_not_a_spacing():
    lines = _parallel_block((0.0, 50.0, 100.0, 150.0, 300.0))

    spacing = dict(zip(lines["name"], survey_lines.line_spacings(lines), strict=True))

    assert spacing["A0"] == pytest.approx(50.0)
    assert spacing["A100"] == pytest.approx(50.0)
    # The line beyond the 150 m gap is held to 1.5 times the spacing of the line beside it.
    assert spacing["A300"] == pytest.approx(survey_lines.SPACING_NEIGHBOUR_LIMIT * 50.0)
    assert survey_lines.measured_line_spacing(lines) == {"A": pytest.approx(50.0)}
    assert survey_lines.dominant_axis(lines) == pytest.approx(0.0)


def test_blanking_follows_each_lines_spacing_and_ties_take_their_blocks():
    lines = pd.concat(
        [
            _parallel_block((0.0, 50.0, 100.0, 150.0, 300.0)),
            gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                [_line("T", "A", (-20, 500), (320, 500))], crs=32647
            ).assign(line_role="tie"),
        ],
        ignore_index=True,
    )

    blanked, blanking = survey_lines.assign_blanking(lines, configured_m=None, floor_m=20.0)

    distance = dict(zip(blanked["name"], blanked["blanking_distance_m"], strict=True))
    fraction = survey_lines.GRID_BLANKING_SPACING_FRACTION
    assert distance["A0"] == pytest.approx(fraction * 50.0)
    assert distance["A300"] == pytest.approx(fraction * 75.0)
    assert np.isnan(blanked.loc[blanked["name"].eq("T"), "line_spacing_m"]).all()
    assert distance["T"] == pytest.approx(blanking["A"]["blanking_distance_m"])
    assert blanking["A"]["line_spacing_max_m"] == pytest.approx(75.0)
    assert blanking["A"]["blanking_distance_max_m"] == pytest.approx(fraction * 75.0)

    configured, _ = survey_lines.assign_blanking(lines, configured_m=45.0, floor_m=20.0)
    assert (configured["blanking_distance_m"] == 45.0).all()
    unmeasured, record = survey_lines.assign_blanking(
        lines, configured_m=None, floor_m=20.0, measure=False
    )
    assert (unmeasured["blanking_distance_m"] == 20.0).all()
    assert "no line spacing" in record["A"]["blanking_basis"]


def test_offsets_are_unit_free_and_hold_each_network_part_to_its_mean():
    offsets = survey_lines.solve_offsets(
        ["P1", "P2", "Q1"], ["T", "T", "U"], [0.2, -0.1, 0.05], [0.01, 0.01, 0.01]
    )

    assert offsets["P1"] - offsets["T"] == pytest.approx(-0.2, abs=1e-6)
    assert offsets["P2"] - offsets["T"] == pytest.approx(0.1, abs=1e-6)
    assert offsets["P1"] + offsets["P2"] + offsets["T"] == pytest.approx(0.0, abs=1e-6)
    assert offsets["Q1"] + offsets["U"] == pytest.approx(0.0, abs=1e-6)
    weighted = survey_lines.solve_offsets(["P"], ["T"], [1.0], [0.01], sizes={"P": 3.0})
    assert 3.0 * weighted["P"] + weighted["T"] == pytest.approx(0.0, abs=1e-6)
    assert survey_lines.network_parts(
        {"line_a": ["P1", "P2", "Q1"], "line_b": ["T", "T", "U"]}
    ) == [
        ["P1", "P2", "T"],
        ["Q1", "U"],
    ]


def test_levelling_verdicts_in_a_log_unit_report_that_units_figures():
    crossovers = pd.DataFrame(
        {
            "line_a": ["L1", "L2", "L1", "L2", "M1"],
            "line_b": ["T1", "T1", "T2", "T2", "U1"],
            "residual_ln": [0.20, -0.10, 0.18, -0.12, 0.30],
            "uncertainty_ln": [0.02, 0.02, 0.02, 0.02, 0.02],
            "counting_uncertainty_ln": [0.015] * 5,
        }
    )
    lines = pd.DataFrame(
        {
            "line_id": ["L1", "L2", "L3", "T1", "T2", "M1", "U1"],
            "block_id": ["A", "A", "A", "A", "A", "B", "B"],
        }
    )
    offsets = survey_lines.solve_offsets(
        crossovers.line_a, crossovers.line_b, crossovers.residual_ln, crossovers.uncertainty_ln
    )
    crossovers["residual_after_ln"] = survey_lines.crossover_residuals_after(
        crossovers, offsets, residual_column="residual_ln"
    )
    crossovers.loc[crossovers.line_a.eq("M1"), "residual_after_ln"] = 0.5

    status, (first, second) = survey_lines.levelling_verdicts(
        crossovers,
        lines,
        unit="ln",
        uncertainty_factor=3.0,
        uncertainty_terms=("counting",),
    )

    assert first["verdict"] == survey_lines.LEVEL_PARTLY_ACCEPTED
    assert first["untied_lines"] == ["L3"] and first["crossovers"] == 4
    assert first["rms_after_ln"] < first["rms_before_ln"]
    assert first["tolerance_ln"] == pytest.approx(3.0 * 0.02)
    assert first["counting_uncertainty_rms_ln"] == pytest.approx(0.015)
    assert second["verdict"] == survey_lines.LEVEL_REJECTED
    assert not [key for key in first if key.endswith("_nt")]
    assert status.loc["L3", "level_status"] == survey_lines.LEVEL_UNTIED
    assert status.loc["M1", "level_status"] == survey_lines.LEVEL_REJECTED
    assert survey_lines.campaign_level_verdict([first, second]) == survey_lines.LEVEL_REJECTED

    _status, [plain, _rejected] = survey_lines.levelling_verdicts(
        crossovers, lines, unit="ln", uncertainty_factor=3.0
    )
    assert not [key for key in plain if "counting" in key or "noise" in key or "height" in key]
    _status, [none, _other] = survey_lines.levelling_verdicts(
        crossovers.iloc[:0], lines, unit="ln", uncertainty_factor=3.0
    )
    assert none["verdict"] == survey_lines.LEVEL_NOT_LEVELLED and np.isnan(none["tolerance_ln"])
