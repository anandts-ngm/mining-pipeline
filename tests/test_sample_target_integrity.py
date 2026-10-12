"""Decision qualification and consistent publication of sampling recommendations."""

from __future__ import annotations

import hashlib
import json
from typing import Any, cast

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import box

from mining_pipeline.core.interpretation.sample_targets import write_sample_targets

EPSG = 32649
STEM = "TEST_Rock_Chip_Targets"


def _sources(tmp_path, *, status="FIT_TARGET_REACHED", decision="eligible"):
    geometries = [
        box(600_000, 5_000_000, 600_100, 5_000_100),
        box(600_500, 5_000_000, 600_600, 5_000_100),
    ]
    bodies = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "body_id": ["supported", "other"],
            "level": [0.02, 0.02],
            "doi_constrained_fraction": [0.9, 0.9],
            "fit_status": ["scalar susceptibility FIT_TARGET_REACHED", f"scalar {status}"],
            "doi_state": ["computed", "computed"],
            "decision_use": ["eligible", decision],
            "decision_basis": ["Recorded successful fit and computed DOI", f"Recorded {status}"],
        },
        geometry=geometries,
        crs=f"EPSG:{EPSG}",
    )
    body_path = tmp_path / "bodies.gpkg"
    bodies.to_file(body_path, layer="magnetic_body")
    ferric_path = tmp_path / "ferric.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"ferric_index_max": [0.5, 0.5]}, geometry=geometries, crs=f"EPSG:{EPSG}"
    ).to_file(ferric_path, layer="ferric")
    return body_path, ferric_path


def _run(output, bodies, ferric=None):
    return write_sample_targets(
        output,
        data_prefix="TEST",
        target_epsg=EPSG,
        magnetic_bodies=bodies,
        ferric_polygons=ferric,
    )


@pytest.mark.parametrize("status", ["ITERATION_LIMIT", "MISFIT_ABOVE_TARGET", "UNRECORDED"])
def test_diagnostic_fit_cannot_supply_sampling_agreement(tmp_path, status):
    bodies, ferric = _sources(tmp_path, status=status, decision="diagnostic_only")
    result = _run(tmp_path / "targets", bodies, ferric)
    assert len(result.table) == 1
    assert result.table.iloc[0]["easting"] < 600_200
    assert result.table.iloc[0]["lines_agreeing"] == 2
    assert result.metadata["magnetic_body_qualification"]["excluded"] == 1


def test_legacy_body_without_fit_record_is_unassessed_not_eligible(tmp_path):
    bodies, ferric = _sources(tmp_path)
    frame = gpd.read_file(bodies).drop(
        columns=["fit_status", "doi_state", "decision_use", "decision_basis"]
    )
    bodies.unlink()
    frame.to_file(bodies, layer="magnetic_body")
    result = _run(tmp_path / "targets", bodies, ferric)
    assert result.table.empty
    assert "magnetics" not in result.lines_available
    assert result.metadata["magnetic_body_qualification"]["excluded"] == 2
    assert "unrecorded" in json.dumps(result.metadata).lower()


def test_successful_empty_rerun_replaces_all_target_representations(tmp_path):
    bodies, ferric = _sources(tmp_path)
    output = tmp_path / "targets"
    first = _run(output, bodies, ferric)
    assert len(first.table) == 2
    note = output / "operator-note.txt"
    note.write_text("Keep the access note", encoding="utf-8")
    empty = _run(output, bodies)
    assert empty.table.empty
    csv = pd.read_csv(output / f"{STEM}.csv")
    spatial = gpd.read_file(output / f"{STEM}.gpkg", layer="rock_chip_target")
    metadata = json.loads((output / f"{STEM}.json").read_text(encoding="utf-8"))
    assert csv.empty and spatial.empty and metadata["targets"] == 0
    assert {"easting", "northing", "rank", "rationale"} <= set(csv.columns)
    assert spatial.crs.to_epsg() == EPSG
    assert note.read_text(encoding="utf-8") == "Keep the access note"
    for name in (f"{STEM}.csv", f"{STEM}.gpkg"):
        assert (
            metadata["products"][name]["sha256"]
            == hashlib.sha256((output / name).read_bytes()).hexdigest()
        )


def test_empty_sampling_manifest_is_standards_compliant_and_explains_no_agreement(tmp_path):
    from mining_pipeline.strict_json import parse_json

    bodies, _ferric = _sources(tmp_path)
    output = tmp_path / "targets"
    _run(output, bodies)
    metadata = cast(
        dict[str, Any], parse_json((output / f"{STEM}.json").read_text(encoding="utf8"))
    )
    assert isinstance(metadata, dict)
    assert metadata["evidence_grid"]["cells_with_two_or_more_lines_agreeing"] == 0
    assert metadata["evidence_grid"]["lines"]["magnetics"]["anomalous_cells"] > 0
    assert metadata["evidence_grid"]["lines"]["ferric oxide"]["supported_cells"] == 0


def test_unavailable_sampling_fence_is_json_null(tmp_path):
    from mining_pipeline.strict_json import parse_json

    bodies, ferric = _sources(tmp_path)
    frame = gpd.read_file(bodies).drop(
        columns=["fit_status", "doi_state", "decision_use", "decision_basis"]
    )
    bodies.unlink()
    frame.to_file(bodies, layer="magnetic_body")
    output = tmp_path / "targets"
    _run(output, bodies, ferric)
    metadata = cast(
        dict[str, Any], parse_json((output / f"{STEM}.json").read_text(encoding="utf8"))
    )
    assert isinstance(metadata, dict) and metadata["magnetic_fence"] is None


def test_failed_product_write_preserves_last_complete_generation(tmp_path, monkeypatch):
    bodies, ferric = _sources(tmp_path)
    output = tmp_path / "targets"
    _run(output, bodies, ferric)
    previous = {
        suffix: (output / f"{STEM}.{suffix}").read_bytes() for suffix in ("csv", "gpkg", "json")
    }

    def fail_write(*args, **kwargs):
        raise OSError("simulated GeoPackage write failure")

    monkeypatch.setattr(gpd.GeoDataFrame, "to_file", fail_write)
    with pytest.raises(OSError, match="simulated GeoPackage"):
        _run(output, bodies, ferric)
    for suffix, data in previous.items():
        assert (output / f"{STEM}.{suffix}").read_bytes() == data


@pytest.mark.parametrize("prefix", ["../outside", "..\\outside", "C:\\escaped", "BAD:stream"])
def test_unsafe_product_prefix_is_rejected_before_creating_output(tmp_path, prefix):
    output = tmp_path / "targets"
    with pytest.raises(ValueError, match="safe portable path component"):
        write_sample_targets(output, data_prefix=prefix, target_epsg=EPSG)
    assert not output.exists()


def test_cli_does_not_publish_targets_without_its_configured_licence_boundary(project, tmp_path):
    from typer.testing import CliRunner

    from mining_pipeline.cli import app

    _config, _register, work = project
    bodies, ferric = _sources(tmp_path)
    invocation = tmp_path / "operation.json"
    invocation.write_text(
        json.dumps({"inputs": {"magnetic_bodies": str(bodies), "ferric_polygons": str(ferric)}}),
        encoding="utf8",
    )
    result = CliRunner().invoke(
        app,
        [
            "run",
            "--config",
            str(work / "config/areas/buduunkhad.json"),
            "--workflow",
            "interpretation.sample-targets",
            "--spec",
            str(invocation),
        ],
    )
    assert result.exit_code == 2
    assert "registered boundary does not resolve" in result.output
    assert not list(_config.runs_root.glob("*/phases/10/scientific/*Rock_Chip_Targets*"))
