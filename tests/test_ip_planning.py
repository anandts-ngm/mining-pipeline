"""Survey plans must remain inside the licence and represent real, usable electrode geometry."""

from __future__ import annotations

import json

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely import affinity
from shapely.geometry import Point, box

from mining_pipeline.core.ip.planning import (
    PlanSettings,
    coverage_audit,
    design_lines,
    dipole_schedule,
    electrode_stations,
    true_flags,
)
from mining_pipeline.engine.workflows.ip_plan import assess_targets, execute


def frame(rows):
    return gpd.GeoDataFrame(pd.DataFrame(rows), geometry="geometry", crs=32646)  # ty: ignore[no-matching-overload]


def target(geometry, **kwargs):
    return frame([dict(target_id="T1", priority=1, geometry=geometry, **kwargs)])


@pytest.mark.parametrize("angle", [0, 12.671, 30, 73.891, 135])
def test_rotated_lines_keep_length_stations_and_cross_target(angle):
    polygon = affinity.rotate(box(449800, 5099950, 450200, 5100050), angle)
    lines, audit = design_lines(target(polygon), box(448000, 5098000, 452000, 5102000))
    assert audit.status.tolist() == ["DESIGNED"]
    assert len(lines) >= 3
    assert lines.length_m.min() >= 999.999
    assert lines.intersects(polygon).all()
    stations = electrode_stations(lines)
    assert stations.elevation_m.isna().all()
    for line in lines.itertuples():
        points = stations[stations.line_id == line.line_id]
        assert len(points) == line.stations
        assert points.geometry.iloc[-1].distance(Point(line.geometry.coords[-1])) < 1e-6
        assert np.allclose(np.diff(points.chainage_m), 50)
        xy = np.column_stack([points.easting, points.northing])
        assert np.allclose(np.linalg.norm(np.diff(xy, axis=0), axis=1), 50)
        assert np.isclose(line.length_m, (line.stations - 1) * 50)


def test_concave_licence_never_bridges_a_hole_or_selects_wrong_fragment():
    licence = box(449000, 5099000, 452000, 5101000).difference(
        box(450200, 5099800, 450500, 5100200)
    )
    lines, _ = design_lines(target(box(449900, 5099700, 450800, 5100300), trend_deg=0), licence)
    assert len(lines)
    assert all(licence.covers(line) for line in lines.geometry)
    assert lines.boundary_limited.any()
    assert (~lines.deep_aperture_at_target).any()


def test_schedule_indices_reciprocals_and_no_observations():
    lines, _ = design_lines(target(Point(450000, 5100000)), box(449000, 5099000, 451000, 5101000))
    schedule = dipole_schedule(lines)
    assert not {"voltage", "chargeability", "current"} & set(schedule.columns)
    for line in lines.itertuples():
        selected = schedule[schedule.line_id == line.line_id]
        assert (
            selected[["a_index", "b_index", "m_index", "n_index"]].to_numpy().max() < line.stations
        )
        forward = selected[selected.role == "FORWARD"].set_index("reading_id")
        reverse = selected[selected.role == "RECIPROCAL"]
        assert len(reverse) == int(np.ceil(len(forward) * 0.1))
        for row in reverse.itertuples():
            original = forward.loc[row.reciprocal_of]
            assert (row.a_index, row.b_index, row.m_index, row.n_index) == (
                original.m_index,
                original.n_index,
                original.a_index,
                original.b_index,
            )
        for row in forward.itertuples():
            multiple = row.dipole_m / 50
            assert row.b_index - row.a_index == multiple
            assert row.n_index - row.m_index == multiple
            assert row.m_index - row.b_index == row.separation_n * multiple


def test_unknown_exported_boolean_is_not_an_anomaly():
    assert true_flags(
        pd.Series([True, False, "True", "False", "<NA>", None, "1", "0"])
    ).tolist() == [True, False, True, False, False, False, True, False]
    samples = frame(
        [
            {
                "sample_id": "S1",
                "sample_type": "RockChip",
                "anomalous_count": 0,
                "Cu_anomalous": "<NA>",
                "Au_anomalous": "False",
                "geometry": Point(450000, 5100000),
            }
        ]
    )
    empty_magnetic = samples.iloc[:0]
    assessed, _ = assess_targets(
        target(box(449900, 5099900, 450100, 5100100)),
        samples,
        empty_magnetic,
        metal_elements=["Cu", "Au"],
        rock_types=["RockChip"],
    )
    assert not assessed.selected.any()
    assert assessed.bedrock_metal_samples.iloc[0] == 0


def test_metric_coordinates_and_settings_are_required():
    with pytest.raises(ValueError, match="projected CRS"):
        design_lines(target(Point(450000, 5100000)).to_crs(4326), box(90, 45, 94, 48))
    for kwargs in [
        {"line_spacing_m": 0},
        {"dipole_multiples": [0]},
        {"maximum_n": 0},
        {"maximum_n": 6.0},
        {"dipole_multiples": [1.0]},
        {"reciprocal_fraction": 1.1},
    ]:
        with pytest.raises(ValueError):
            PlanSettings(**kwargs)  # ty: ignore[invalid-argument-type]


def test_coverage_audit_does_not_hide_a_missed_disconnected_component():
    from shapely.geometry import MultiPolygon

    first = box(449900, 5099900, 450100, 5100100)
    second = box(452900, 5102900, 453100, 5103100)
    lines, _ = design_lines(target(first), box(448000, 5098000, 454000, 5104000))
    coverage = coverage_audit(target(MultiPolygon([first, second])), lines)
    assert coverage.crossed.iloc[0]
    assert coverage.components.iloc[0] == 2
    assert coverage.crossed_components.iloc[0] == 1
    assert not coverage.all_components_crossed.iloc[0]


@pytest.mark.parametrize("add_magnetic", [False, True])
def test_real_delivery_uses_every_resolved_target_and_adds_uncovered_anomalies(
    tmp_path, add_magnetic
):
    package = tmp_path / "evidence.gpkg"
    frame([{"geometry": box(448000, 5098000, 454000, 5104000)}]).to_file(package, layer="boundary")
    frame(
        [
            {
                "target_id": "old",
                "rank": 1,
                "decision": "DATA_GAP",
                "geometry": box(449000, 5099000, 451000, 5101000),
            }
        ]
    ).to_file(package, layer="targets")
    samples = frame(
        [
            {
                "sample_id": f"S{i}",
                "sample_type": "RockChip",
                "anomalous_count": 1,
                "Cu_anomalous": True,
                "Cu_ppm": 1000,
                "Au_ppm": 0.1,
                "geometry": Point(x, y),
            }
            for i, (x, y) in enumerate([(450000, 5100000), (453000, 5102000)])
        ]
    )
    samples.to_file(package, layer="samples")
    spec = {
        "project": "Synthetic",
        "epsg": 32646,
        "boundary": {"path": "{input}/evidence.gpkg"},
        "targets": [{"path": "{input}/evidence.gpkg", "layer": "targets", "id_prefix": "OLD"}],
        "samples": {"path": "{input}/evidence.gpkg", "layer": "samples"},
        "metal_elements": ["Cu"],
        "rock_sample_types": ["RockChip"],
        "focus_to_support_distance_m": 150,
    }
    if add_magnetic:
        frame(
            [
                {"geometry": Point(449500, 5103000)},
                {"geometry": Point(449550, 5103000)},
                {"geometry": Point(450000, 5100000)},
                {"geometry": Point(455000, 5105000)},
            ]
        ).to_file(package, layer="magnetic")
        spec["magnetic"] = {"path": "{input}/evidence.gpkg", "layer": "magnetic"}
        spec["include_uncovered_magnetic_anomalies"] = True
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec))
    output = tmp_path / "delivery"
    result = execute(path, output, input_root=tmp_path, work_root=tmp_path)
    assert result["targets_selected"] == 2 + add_magnetic
    assert result["supported_targets_crossed"] == 2 + add_magnetic
    assert result["terrain_station_coverage_fraction"] == 0
    assert result["line_km"] > 0
    assert len(result["sources"]) == 4 + add_magnetic
    expected = {"OLD-01", "ASSAY-01"} | ({"MAG-01"} if add_magnetic else set())
    assert expected == set(pd.read_csv(output / "IP_Target_Coverage.csv").target_id)
    if add_magnetic:
        assessed = pd.read_csv(output / "IP_Target_Assessment.csv").set_index("target_id")
        assert assessed.loc["MAG-01", "tier"] == 2
        assert assessed.loc["MAG-01", "magnetic_bodies"] == 2
    assert not (output / "IP_Survey_Plan.pdf").exists()
    assert (output / "IP_Survey_Plan.qgz").is_file()
    page = (output / "IP_Survey_Plan.html").read_text(encoding="utf-8")
    assert "ip_metal_anomaly" in page
    assert all(json.dumps(line)[1:-1] in page for line in result["qualifications"])
    assert "original_target_hypothesis" in set(gpd.list_layers(output / "IP_Survey_Plan.gpkg").name)
