"""Depth coverage and grid bearings retain their observational meaning."""

from __future__ import annotations

import hashlib
import math
from types import SimpleNamespace
from typing import Any

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import Point

from mining_pipeline.core.geochemistry import orientation_geochem, soil_grid
from mining_pipeline.core.qaqc import Decision
from mining_pipeline.phases.phase08_orientation_geochem import Phase08OrientationGeochem


def _lines(angles, *, rotation=0.0, reversed_lines=False, origin=(500000.0, 5500000.0)):
    rows = []
    rotation_radians = math.radians(rotation)
    normal = (math.cos(rotation_radians), -math.sin(rotation_radians))
    for line_id, angle in enumerate(angles):
        theta = math.radians(angle + rotation)
        distances = (25.0, 0.0, -25.0) if reversed_lines else (-25.0, 0.0, 25.0)
        for distance in distances:
            rows.append(
                {
                    "line_id": f"L{line_id}",
                    "geometry": Point(
                        origin[0] + 100.0 * line_id * normal[0] + distance * math.sin(theta),
                        origin[1] + 100.0 * line_id * normal[1] + distance * math.cos(theta),
                    ),
                }
            )
    return gpd.GeoDataFrame(rows, geometry="geometry", crs="EPSG:32649")  # ty: ignore[no-matching-overload]


@pytest.mark.parametrize("rotation", [0.0, 23.0, 70.0, 127.0])
def test_executed_grid_near_north_axes_are_rotation_invariant(rotation):
    points = _lines((358.0, 2.0), rotation=rotation)
    original = points.copy(deep=True)
    grid = soil_grid.executed_grid(points)

    assert grid.median_line_azimuth_deg is not None
    error = abs((grid.median_line_azimuth_deg - rotation + 90.0) % 180.0 - 90.0)
    assert error < 1e-7
    assert grid.median_line_separation_m == pytest.approx(100.0, abs=1e-7)
    assert grid.median_station_spacing_m == pytest.approx(25.0, abs=1e-7)
    assert grid.grid_type == "target"
    assert grid.lines.crs == points.crs
    pd.testing.assert_frame_equal(points, original)


def test_executed_grid_original_one_and_179_degree_case():
    grid = soil_grid.executed_grid(_lines((1.0, 179.0)))

    assert grid.median_line_azimuth_deg == pytest.approx(0.0, abs=1e-7)
    assert grid.median_line_separation_m == pytest.approx(100.0, abs=1e-7)
    assert grid.grid_type == "target"


def test_executed_grid_reversing_station_order_does_not_reverse_axis():
    forward = soil_grid.executed_grid(_lines((35.0, 35.0)))
    reverse = soil_grid.executed_grid(_lines((215.0, 215.0), reversed_lines=True))

    assert forward.median_line_azimuth_deg == pytest.approx(35.0)
    assert reverse.median_line_azimuth_deg == pytest.approx(35.0)
    assert reverse.median_station_spacing_m == pytest.approx(forward.median_station_spacing_m)
    assert reverse.median_line_separation_m == pytest.approx(forward.median_line_separation_m)


def test_balanced_orthogonal_lines_have_no_preferred_grid_axis():
    grid = soil_grid.executed_grid(_lines((0.0, 90.0)))

    assert grid.line_count == 2
    assert grid.lines.azimuth_deg.tolist() == [0.0, 90.0]
    assert grid.median_station_spacing_m == pytest.approx(25.0)
    assert grid.median_line_azimuth_deg is None
    assert grid.median_line_separation_m is None
    assert grid.grid_type is None


@pytest.mark.parametrize("rotation", [13.0, 23.0, 45.0, 70.0, 127.0])
@pytest.mark.parametrize("origin", [(0.0, 0.0), (500000.0, 5500000.0), (2.0**40, -(2.0**40))])
@pytest.mark.parametrize("reverse", [False, True])
def test_balanced_physical_axes_abstain_under_rotation_translation_and_record_order(
    rotation, origin, reverse
):
    points = _lines((0.0, 90.0), rotation=rotation, origin=origin)
    if reverse:
        points = points.iloc[::-1].reset_index(drop=True)
    original = points.copy(deep=True)
    grid = soil_grid.executed_grid(points)

    assert grid.line_count == 2 and grid.station_count == 6
    assert grid.median_station_spacing_m == pytest.approx(25.0, abs=0.001)
    assert grid.median_line_azimuth_deg is None
    assert grid.median_line_separation_m is None and grid.grid_type is None
    for line in grid.lines.itertuples():
        expected = (rotation + 90.0 * int(str(line.line_id)[1:])) % 180.0
        error = abs((line.azimuth_deg - expected + 90.0) % 180.0 - 90.0)
        numerical_error = line.axis_numerical_error_deg
        assert isinstance(numerical_error, float)
        assert error <= numerical_error + 1e-12
    pd.testing.assert_frame_equal(points, original)


@pytest.mark.parametrize("rotation", [23.0, 127.0])
@pytest.mark.parametrize("origin", [(500000.0, 5500000.0), (2.0**40, -(2.0**40))])
@pytest.mark.parametrize("departure", [-0.05, 0.05])
def test_resolvable_near_orthogonal_axes_keep_their_analytical_axial_mean(
    rotation, origin, departure
):
    grid = soil_grid.executed_grid(
        _lines((0.0, 90.0 + departure), rotation=rotation, origin=origin)
    )
    expected = (rotation + (45.0 if departure < 0 else -45.0) + departure / 2.0) % 180

    assert grid.median_line_azimuth_deg is not None
    error = abs((grid.median_line_azimuth_deg - expected + 90.0) % 180.0 - 90.0)
    assert error < 0.005
    assert grid.median_line_separation_m is not None and grid.grid_type is not None


@pytest.mark.parametrize("rotation", [0.0, 23.0])
@pytest.mark.parametrize("origin", [(500000.0, 5500000.0), (2.0**40, -(2.0**40))])
def test_isotropic_station_scatter_has_no_numerically_resolved_principal_axis(rotation, origin):
    theta = math.radians(rotation)
    points = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_id": ["L1"] * 4},
        geometry=[
            Point(
                origin[0] + x * math.cos(theta) - y * math.sin(theta),
                origin[1] + x * math.sin(theta) + y * math.cos(theta),
            )
            for x, y in ((-25.0, 0.0), (25.0, 0.0), (0.0, -25.0), (0.0, 25.0))
        ],
        crs="EPSG:32649",
    )
    grid = soil_grid.executed_grid(points)

    assert grid.line_count == 1 and grid.station_count == 4
    assert grid.lines.axis_numerical_error_deg.tolist() == [90.0]
    assert grid.median_line_azimuth_deg is None
    assert grid.median_line_separation_m is None and grid.grid_type is None


@pytest.mark.parametrize(
    ("angles", "expected"),
    [
        ((358.0, 2.0), 0.0),
        ((1.0, 179.0), 0.0),
        ((30.0, 210.0), 30.0),
        ((-2.0, 182.0), 0.0),
        ((90.0, 270.0), 90.0),
        ((17.0,), 17.0),
    ],
)
def test_axial_mean_uses_undirected_north_clockwise_degrees(angles, expected):
    assert soil_grid._mean_axial_azimuth(angles) == pytest.approx(expected, abs=1e-10)


@pytest.mark.parametrize("angles", [(), (0.0, 90.0), (45.0, 135.0), (0.0, 60.0, 120.0)])
def test_axial_mean_without_a_resultant_is_unknown(angles):
    assert soil_grid._mean_axial_azimuth(angles) is None


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
def test_axial_mean_rejects_nonfinite_observed_angles(value):
    with pytest.raises(ValueError, match="finite"):
        soil_grid._mean_axial_azimuth((0.0, value))


def test_a_single_station_keeps_unknown_line_orientation_and_design():
    station = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_id": ["L1"], "geometry": [Point(500000.0, 5500000.0)]},
        geometry="geometry",
        crs="EPSG:32649",
    )
    grid = soil_grid.executed_grid(station)

    assert grid.station_count == 1
    assert grid.line_count == 0
    assert grid.median_line_azimuth_deg is None
    assert grid.median_line_separation_m is None
    assert grid.grid_type is None


def test_optional_pxrf_absence_keeps_depth_coverage_without_assays():
    journal = pd.DataFrame(
        {
            "sample_id": ["S1", "S2", "S3", "missing"],
            "depth_from": [0.15, 0.15, 0.30, None],
            "depth_to": [0.30, 0.30, 0.50, None],
            "qa_qc": ["Primary", "Primary", "Blank", "Primary"],
            "source_record": ["Soil!2", "Soil!3", "Soil!4", "Soil!5"],
        }
    )
    original = journal.copy(deep=True)
    depth = orientation_geochem.depth_response(journal, None, elements=("Cu", "Au"))

    assert depth.depth_band.tolist() == ["0.15-0.3", "0.3-0.5"]
    assert depth.samples.tolist() == [2, 1]
    assert depth[["Cu_median_ppm", "Au_median_ppm"]].isna().all(axis=None)
    pd.testing.assert_frame_equal(journal, original)


def test_depth_response_retains_existing_measured_values_and_input_flags():
    journal = pd.DataFrame(
        {"sample_id": ["A", "B", "C"], "depth_from": [10.0] * 3, "depth_to": [20.0] * 3}
    )
    values = pd.DataFrame(
        {
            "sample_id": ["A", "B"],
            "Cu_ppm": [10.0, 30.0],
            "Cu_censored": [False, False],
            "source_record": ["instrument:7", "instrument:9"],
        }
    )
    original = values.copy(deep=True)
    result = orientation_geochem.depth_response(journal, values, elements=("Cu", "Au"))

    assert result.depth_band.tolist() == ["10.0-20.0"]
    assert result.samples.tolist() == [3]
    assert result.Cu_median_ppm.tolist() == [20.0]
    assert result.Au_median_ppm.isna().all()
    pd.testing.assert_frame_equal(values, original)


def test_soil_only_phase08_publishes_coverage_and_untested_pxrf(tmp_path):
    source = tmp_path / "journal.xlsx"
    soil = pd.DataFrame(
        {
            "Master Sample ID": ["BK26-001S", "BK26-002S", "BK26-003S"],
            "QA_QC": ["Primary", "Primary", "Blank"],
            "Depth from cm": [0.15, 0.30, None],
            "Depth to cm": [0.30, 0.50, None],
            "Soil horizon": ["B", "B", None],
            "Grid/Line": ["L1", "L1", None],
        }
    )
    with pd.ExcelWriter(source) as workbook:
        soil.to_excel(workbook, sheet_name="05_Soil_Хөрс", index=False)
        pd.DataFrame(columns=["Master Sample ID"]).to_excel(
            workbook, sheet_name="03_heavy_mineral", index=False
        )
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    root = tmp_path / "outputs"
    context: Any = SimpleNamespace(
        dry_run=False,
        run_id="soil-only",
        phase_dir=lambda _: root,
        config=SimpleNamespace(
            phase08_journal_root=source,
            phase08_pxrf_root=None,
            phase08_geochem_root=None,
            register_prefix="Observed",
            data_prefix="Observed",
            target_epsg=32649,
            project=SimpleNamespace(project_code="EX", name="Observed", license_code="Test"),
        ),
    )
    phase = Phase08OrientationGeochem()
    result = phase.run(context)

    assert result.status == "ok"
    bands = pd.read_excel(
        root / "02_Depth_Horizon_Mesh" / "Observed_Depth_Horizon_Mesh_Tests.xlsx",
        sheet_name="depth_bands",
    )
    assert bands.depth_band.tolist() == ["0.15-0.3", "0.3-0.5"]
    assert bands.samples.tolist() == [1, 1]
    assert bands.filter(like="_median_ppm").isna().all(axis=None)
    delivered_soil = pd.read_excel(
        root / "01_Orientation_Soil" / "Observed_Orientation_Soil_Register.xlsx",
        sheet_name="soil_register",
    )
    assert delivered_soil.depth_from.iloc[:2].tolist() == [0.15, 0.30]
    assert delivered_soil.control_kind.tolist() == ["field", "field", "blank"]
    matrix = pd.read_excel(
        root / "06_Recommended_Method" / "Observed_Method_Decision_Matrix.xlsx",
        sheet_name="decision_matrix",
    ).set_index("parameter")
    assert matrix.loc["depth", "status"] == "COVERAGE_ONLY"
    assert matrix.loc["pXRF use", "status"] == "UNTESTED"
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_hash
    report = phase.qaqc(context)
    assert any(item.decision is Decision.PENDING for item in report.items if "pXRF" in item.item)
