"""Depth inspection keeps working after AI core-photo prediction was retired."""

from __future__ import annotations

import json
import math

import numpy as np
import pandas as pd
import pytest
from rasterio.transform import from_origin

from mining_pipeline.engine.phase_registry import operation_spec
from mining_pipeline.engine.workflows.drill_depth import execute
from tests.helpers.rasters import write_raster as _write_test_raster


def _inputs(tmp_path):
    dem = tmp_path / "dem.tif"
    _write_test_raster(
        dem,
        width=40,
        height=40,
        count=1,
        dtype="float32",
        crs="EPSG:32649",
        transform=from_origin(500000, 5100200, 5, 5),
        values=np.full((40, 40), 1000, dtype="float32"),
        indexes=1,
    )
    scene = tmp_path / "scene.json"
    scene.write_text(
        json.dumps(
            {
                "epsg": 32649,
                "drillholes": [
                    {
                        "id": "H1",
                        "kind": "proposed",
                        "e": 500050,
                        "n": 5100050,
                        "z": 1000,
                        "e1": 500050,
                        "n1": 5100100,
                        "z1": 1000 - 50 * math.sqrt(3),
                        "depth_m": 100,
                        "path_basis": "straight design",
                    }
                ],
            }
        ),
        encoding="utf8",
    )
    return scene, dem


def test_depth_inspection_reports_the_three_depth_quantities_on_flat_ground(tmp_path):
    scene, dem = _inputs(tmp_path)
    intersections = tmp_path / "intersections.csv"
    pd.DataFrame(
        [{"drill_hole_id": "H1", "model": "MAG-01", "family": "magnetic", "from_m": 30, "to_m": 60}]
    ).to_csv(intersections, index=False)
    output = tmp_path / "depth"

    report = execute(
        scene, dem, output, hole_id="H1", reported_depth_m=40, intersections=intersections
    )

    assert set(report["inputs"]) == {"scene", "dem", "intersections"}
    reported = report["reported_depth"][0]
    # A 60 degree hole on flat ground: vertical drop and cover below the DEM are the same.
    assert reported["vertical_drop_from_collar_m"] == pytest.approx(20 * math.sqrt(3))
    assert reported["depth_below_local_ground_m"] == pytest.approx(20 * math.sqrt(3))
    assert report["collar_ground_difference_m"] == pytest.approx(0)
    assert [row["name"] for row in report["model_intervals"]] == ["MAG-01"]
    for name in (
        "Drill_Depth_Profile.csv",
        "Drill_Depth_Audit.json",
        "Drill_Depth_Section.png",
        "Drill_Depth_Review.html",
    ):
        assert (output / name).is_file()
    assert "Photo" not in (output / "Drill_Depth_Review.html").read_text(encoding="utf8")


def test_depth_operation_no_longer_accepts_photo_predictions():
    assert "photo_predictions" not in operation_spec("drilling.depth").input_keys
    with pytest.raises(ValueError, match="unknown scientific workflow"):
        operation_spec("drilling.predict-core")
