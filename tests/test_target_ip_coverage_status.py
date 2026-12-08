"""IP processing and local model support are independent of positive anomalies."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest


def _canonical_inputs(root):
    import geopandas as gpd
    import pyvista as pv
    from shapely.geometry import LineString

    prefix = "Literal"
    scope = root / "inversion" / "block_B01"
    scope.mkdir(parents=True)
    grid = pv.ImageData(
        dimensions=(5, 3, 3), spacing=(25, 25, 25), origin=(600_000, 5_000_000, 600)
    )
    grid.cell_data["susceptibility_si"] = np.full(grid.n_cells, 0.02)
    grid.cell_data["depth_below_surface_m"] = np.full(grid.n_cells, 50.0)
    grid.cell_data["sensitivity"] = np.ones(grid.n_cells)
    grid.cell_data["doi_index"] = np.full(grid.n_cells, 0.1)
    grid.cast_to_unstructured_grid().save(scope / "block_B01_Scalar_Susceptibility_Model_v01.vtu")
    (scope / "block_B01_Inversion_Metadata_v01.json").write_text(
        json.dumps(
            {
                "mesh": {"depth_core_m": 250.0},
                "depth_of_investigation": {"status": "ESTIMATED", "threshold": 0.2},
                "model_quality": {"scalar": {"status": "FIT_TARGET_REACHED"}},
            }
        ),
        encoding="utf8",
    )
    records = []
    for identifier in ("L1", "L2", "L3"):
        along = np.array([12.5, 37.5, 62.5, 87.5])
        values = np.full(len(along), 2.0)
        if identifier == "L2":
            along = np.concatenate((along, np.arange(512.5, 1012.5, 25)))
            values = np.concatenate((values, np.full(20, 20.0)))
        cells = pd.DataFrame(
            {
                "line_id": identifier,
                "along_m": along,
                "easting": 600_000 + along,
                "northing": 5_000_012.5,
                "elevation_m": 612.5,
                "depth_m": 50.0,
                "cell_m": 25.0,
                "chargeability_mv_v": values,
                "resistivity_ohm_m": 100.0,
                "in_core": True,
                "doi_index": 0.1,
            }
        )
        base = root / f"{prefix}_Phase11_IP_Inversion_{identifier}"
        cells.to_parquet(f"{base}_Model_v01.parquet", index=False)
        # One pole-pole reading between electrodes at either end of the section's cells.
        pd.DataFrame(
            {
                "line_id": [identifier],
                "r_ohm": [1.0],
                "x_a": [0.0],
                "x_m": [float(along.max() + 12.5)],
                "x_b": [99999.99],
                "x_n": [99999.99],
                "remote_b": [True],
                "remote_n": [True],
                "use_ip": [True],
            }
        ).to_parquet(f"{base}_Data_v01.parquet", index=False)
        pair = {"usable": True, "method": "reference pair"}
        metadata = {
            "line_id": identifier,
            "array": "pole-pole",
            "dc": {"status": "FIT_TARGET_REACHED" if identifier != "L3" else "ITERATION_LIMIT"},
            "ip": {"status": "FIT_TARGET_REACHED"},
            "settings": {"doi": True},
            "depth_of_investigation": {"dc": pair, "ip": pair, "threshold": 0.4},
        }
        (root / f"{base.name}_Metadata_v01.json").write_text(json.dumps(metadata), encoding="utf8")
        records.append(
            {
                "line_id": identifier,
                "chargeable_threshold_mv_v": 10.0,
                "geometry": LineString([(600_000, 5_000_012.5), (601_100, 5_000_012.5)]),
            }
        )
    gpd.GeoDataFrame(records, geometry="geometry", crs=32649).to_file(  # ty: ignore[no-matching-overload]
        root / f"{prefix}_Phase11_IP_Inversion_v01.gpkg", layer="ip_inversion_line", driver="GPKG"
    )
    return prefix


def _interpret(inputs, prefix):
    """One campaign's interpreted bodies, zones and IP coverage as plain JSON values."""

    from dataclasses import asdict

    from mining_pipeline.core.interpretation import target_table

    interpreted = target_table.interpret_campaign(inputs, data_prefix=prefix, epsg=32649)
    document = {
        "bodies": [target_table.target_row(item) for item in interpreted.volume],
        "ip_zones": [
            target_table.target_row(item) for item in interpreted.section_processing.targets
        ],
        "overlaps": [asdict(item) for item in interpreted.overlaps],
        "ip_processing": interpreted.section_processing.document,
    }
    return json.loads(json.dumps(document, default=str))


def test_interpretation_retains_loaded_zero_zone_lines_and_exact_local_model_coverage(
    tmp_path,
):
    from mining_pipeline.core.interpretation import target_table

    inputs = tmp_path / "inputs"
    prefix = _canonical_inputs(inputs)
    originals = {
        path: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in inputs.rglob("*")
        if path.is_file()
    }
    document = _interpret(inputs, prefix)
    processing = document["ip_processing"]
    lines = {item["line_id"]: item for item in processing["lines"]}
    assert set(lines) == {"L1", "L2", "L3"}
    assert lines["L1"]["finite_model_cells"] == lines["L1"]["supported_model_cells"] == 4
    assert lines["L1"]["positive_zone_count"] == 0
    assert lines["L1"]["positive_status"] == "below_threshold"
    assert lines["L2"]["positive_zone_count"] > 0
    assert lines["L3"]["decision_use"] == "diagnostic_only"
    assert lines["L3"]["supported_model_cells"] == 0
    assert all(
        item["crs"] == "EPSG:32649" and item["threshold_bracket_mv_v"] == [8.0, 12.0]
        for item in lines.values()
    )
    coverage = processing["body_coverage"]
    assert len(document["bodies"]) == 1
    assert {item["line_id"] for item in coverage} == set(lines)
    assert all(item["model_cells_inside_body"] == 4 for item in coverage)
    assert all(
        item["above_threshold_cells_inside_body"] == 0 and item["qualifying_overlap_count"] == 0
        for item in coverage
    )
    assert not document["overlaps"]
    for line in lines.values():
        for source in line["source_files"]:
            assert source["sha256"] == originals[Path(source["path"])]
    assert originals == {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in originals}
    target_table._section_processing_for(inputs, prefix)


@pytest.mark.parametrize(
    ("crs", "unlocated"), [(None, False), ("EPSG:4326", False), ("EPSG:32649", True)]
)
def test_body_model_coverage_abstains_when_coordinate_alignment_is_unknown(crs, unlocated):
    from mining_pipeline.core.interpretation import section_coverage
    from mining_pipeline.core.interpretation import target_geometry as geometry

    body = geometry.VolumeTarget("B01-MVI-01", "literal", "magnetisation", "A/m")
    cells = pd.DataFrame(
        {
            "easting": [12.5],
            "northing": [12.5],
            "elevation_m": [12.5],
            "along_m": [12.5],
            "cell_m": [25.0],
            "chargeability_mv_v": [2.0],
            "decision_supported": [True],
        }
    )
    if unlocated:
        cells = cells.drop(columns="easting")
    records = section_coverage.section_model_coverage(
        [body],
        masks={body.target_id: np.ones((1, 1, 1), dtype=bool)},
        origin=(0, 0, 0),
        cell=25,
        shape=(1, 1, 1),
        line_models={"L1": cells},
        line_facts=[{"line_id": "L1", "crs": crs, "threshold_mv_v": 10.0}],
        comparison_crs="EPSG:32649",
    )
    assert records[0]["spatial_assessment"] == "unassessed"
    assert records[0]["model_cells_inside_body"] is None


def test_loaded_unlocated_legacy_positive_values_are_not_reported_below_threshold(tmp_path):
    from mining_pipeline.core.interpretation import target_table
    from mining_pipeline.core.ip.workflow import load_ip_inversion

    inputs = tmp_path / "inputs"
    prefix = _canonical_inputs(inputs)
    model_path = inputs / f"{prefix}_Phase11_IP_Inversion_L1_Model_v01.parquet"
    model = pd.read_parquet(model_path).drop(columns=["easting", "northing"])
    model["chargeability_mv_v"] = 20.0
    model.to_parquet(model_path, index=False)
    support = load_ip_inversion(inputs, prefix)
    assert support is not None
    held = next(line.cells for line in support.lines if line.line_id == "L1")
    pd.testing.assert_frame_equal(held, model)
    processing = target_table._section_processing_for(inputs, prefix)
    line = next(item for item in processing.document["lines"] if item["line_id"] == "L1")
    assert line["above_threshold_cells"] == 4
    assert line["finite_model_cells"] == 4
    assert line["positive_status"] == "zones_extracted"
    assert line["positive_zone_count"] == 1
    assert line["supported_above_threshold_cells"] == 0
    assert line["model_geometry_status"] == "incomplete"
