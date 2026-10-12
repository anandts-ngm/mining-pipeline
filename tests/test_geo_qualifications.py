"""Scientific qualifications travel with the geological, planning and integration results."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from PIL import Image
from rasterio.transform import from_origin
from shapely.geometry import Point, box

from tests.helpers.rasters import write_raster as _write_test_raster

EPSG = 32646


def _frame(records=None, *, geometry=None, crs=EPSG) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(records, geometry=geometry, crs=crs)  # ty: ignore[no-matching-overload]


def _limitations(result) -> list[str]:
    return cast(list[str], result.facts["limitations"])


# --------------------------------------------------------------------------------------------- #
# Rock-chip sampling targets
# --------------------------------------------------------------------------------------------- #


def test_sample_targets_call_agreement_heuristic_and_every_marker_a_place_to_sample(tmp_path):
    from mining_pipeline.core.interpretation import sample_targets

    left, top, cell, size = 450_000.0, 5_101_000.0, 25.0, 40
    # Measurement noise gives the background a spread on which a fence can be set.
    values = np.random.default_rng(7).normal(1.0, 0.05, (size, size)).astype("float32")
    values[9:12, 9:12] = 50.0
    magnetic = tmp_path / "mag.tif"
    _write_test_raster(
        magnetic,
        width=size,
        height=size,
        count=1,
        dtype="float32",
        crs=f"EPSG:{EPSG}",
        transform=from_origin(left, top, cell, cell),
        nodata=-9999.0,
        values=values,
        indexes=1,
    )
    corner = (left + 10 * cell, top - 12 * cell)
    ferric = tmp_path / "ferric.gpkg"
    _frame(
        {"ferric_index_max": [0.4]},
        geometry=[box(corner[0], corner[1], corner[0] + 2 * cell, corner[1] + 2 * cell)],
    ).to_file(ferric, layer="ferric_oxide_anomaly")

    result = sample_targets.write_sample_targets(
        tmp_path / "out",
        data_prefix="T",
        target_epsg=EPSG,
        magnetic_raster=magnetic,
        ferric_polygons=ferric,
        cell_m=cell,
    )

    assert len(result.table)
    assert "independent" not in result.metadata["ranking"]
    qualifications = " ".join(result.metadata["qualifications"])
    assert "heuristic" in qualifications
    assert "shared geology" in qualifications and "acquisition" in qualifications
    assert "place to sample, not a result" in qualifications
    published = gpd.read_file(tmp_path / "out" / "T_Rock_Chip_Targets.gpkg")
    assert published["qualification"].str.contains("place to sample, not a result").all()
    recorded = json.loads((tmp_path / "out" / "T_Rock_Chip_Targets.json").read_text())
    assert recorded["qualifications"] == result.metadata["qualifications"]


# --------------------------------------------------------------------------------------------- #
# Phase 10 integration
# --------------------------------------------------------------------------------------------- #


def _phase10_context(project, *, remote_sensing: bool):
    from mining_pipeline.phases.base import RunContext

    config, register, _root = project
    config = config.model_copy(update={"decision_boundary": None})
    ctx = RunContext(config=config, register=register, run_id="qualified-integration")
    epsg = config.target_epsg
    phase04 = ctx.phase_dir("04")
    phase04.mkdir(parents=True, exist_ok=True)
    _frame(
        [
            {
                "candidate_id": "PSP-0001",
                "rank": 1,
                "max_score": 80.0,
                "dominant_deposit_model": "skarn",
                "geometry": box(0, 0, 100, 100),
            },
            {
                "candidate_id": "PSP-0002",
                "rank": 2,
                "max_score": 60.0,
                "dominant_deposit_model": "skarn",
                "geometry": box(200, 0, 300, 100),
            },
        ],
        crs=epsg,
    ).to_file(phase04 / "test_Prospect_Polygons.gpkg", layer="prospect_candidate_areas")
    _frame(geometry=[box(0, 0, 300, 100)], crs=epsg).to_file(
        phase04 / "test_Evidence_Overlay.gpkg", layer="license_boundary"
    )
    phase07 = ctx.phase_dir("07")
    phase07.mkdir(parents=True, exist_ok=True)
    _frame(
        {"sample_id": ["R001", "R002"], "mineralization": ["chalcopyrite", "malachite"]},
        geometry=[Point(20, 20), Point(40, 60)],
        crs=epsg,
    ).to_file(phase07 / "test_Sampling_Database.gpkg", layer="rockchip_sample_point")
    if remote_sensing:
        phase02 = ctx.phase_dir("02") / "06_RemoteSensing_QAQC"
        phase02.mkdir(parents=True, exist_ok=True)
        _frame(
            {
                "anomaly_id": ["RS-ANOM-00001"],
                "aster_support_class": ["High"],
                "validation_status": ["Machine draft — requires geologist review"],
            },
            geometry=[box(210, 10, 290, 90)],
            crs=epsg,
        ).to_file(
            phase02 / "test_Phase2_RemoteSensing_Anomalies_v01.gpkg",
            layer="remote_sensing_anomaly_polygon",
        )
    return ctx


def _run_phase10(ctx):
    from mining_pipeline.phases.phase10_integration import Phase10Integration

    phase = Phase10Integration()
    phase.prepare(ctx)
    result = phase.run(ctx)
    polygons = next(ctx.phase_dir("10").rglob("*Final_Target_Polygons*.gpkg"))
    return result, gpd.read_file(polygons, layer="final_target").set_index("target_id")


def test_phase10_remote_sensing_is_reported_unavailable_and_changes_no_ranking(project):
    with_remote, targets = _run_phase10(_phase10_context(project, remote_sensing=True))
    for path in project[0].output_root.rglob("*Phase2_RemoteSensing_Anomalies*"):
        path.unlink()
    _without, baseline = _run_phase10(_phase10_context(project, remote_sensing=False))

    columns = ["total_score", "target_class", "final_rank", "decision"]
    pd.testing.assert_frame_equal(targets[columns], baseline.loc[targets.index, columns])
    assert (targets["remote_sensing_score"] == 0).all()
    assert targets["remote_sensing_basis"].str.contains("unavailable").all()
    remote = cast(dict[str, Any], with_remote.facts["remote_sensing"])
    assert remote["status"] == "unavailable"
    assert remote["contribution"] == 0
    assert any(
        "unavailable" in line and "no support-class product" in line
        for line in _limitations(with_remote)
    )


def test_phase10_targets_name_their_supporting_sources_and_pxrf_reliability(project):
    result, targets = _run_phase10(_phase10_context(project, remote_sensing=True))

    first, second = targets.loc["PSP-0001"], targets.loc["PSP-0002"]
    assert "rock-chip sample locations" in first["supporting_sources"]
    assert "rock-chip sample locations" not in second["supporting_sources"]
    assert "authoritative licence boundary" in first["supporting_sources"]
    # Candidate polygons are traced to the target they overlap, while staying unscored.
    assert "spectral candidate polygons (machine draft; not scored)" in second["supporting_sources"]
    assert "spectral candidate polygons" not in first["supporting_sources"]
    assert any(
        "per-element reliability" in line and "unquantified" in line
        for line in _limitations(result)
    )


# --------------------------------------------------------------------------------------------- #
# Remote-sensing merit
# --------------------------------------------------------------------------------------------- #


def test_remote_support_score_contributes_nothing_even_for_legacy_support_classes():
    from mining_pipeline.core.interpretation import target_integration

    legacy = _frame(
        {"aster_support_class": ["High", "Moderate"]}, geometry=[Point(0, 0), Point(1, 1)]
    )

    for frame in (legacy, legacy.iloc[:0], None):
        score, status = target_integration.remote_support_score(frame)
        assert score == 0.0
        assert status == target_integration.REMOTE_SENSING_UNAVAILABLE


# --------------------------------------------------------------------------------------------- #
# IP survey plan
# --------------------------------------------------------------------------------------------- #


def test_ip_plan_records_depth_scale_acquisition_and_edge_limits(tmp_path):
    from mining_pipeline.engine.workflows.ip_plan import execute

    package = tmp_path / "evidence.gpkg"
    _frame([{"geometry": box(448000, 5098000, 454000, 5104000)}]).to_file(package, layer="boundary")
    _frame(
        [{"target_id": "old", "rank": 1, "geometry": box(452500, 5099000, 454000, 5101000)}]
    ).to_file(package, layer="targets")
    _frame(
        [
            {
                "sample_id": "S1",
                "sample_type": "RockChip",
                "anomalous_count": 1,
                "Cu_anomalous": True,
                "Cu_ppm": 1000,
                "Au_ppm": 0.1,
                "geometry": Point(453500, 5100000),
            }
        ]
    ).to_file(package, layer="samples")
    spec = {
        "project": "Synthetic",
        "epsg": EPSG,
        "boundary": {"path": "{input}/evidence.gpkg"},
        "targets": [{"path": "{input}/evidence.gpkg", "layer": "targets", "id_prefix": "OLD"}],
        "samples": {"path": "{input}/evidence.gpkg", "layer": "samples"},
        "metal_elements": ["Cu"],
        "rock_sample_types": ["RockChip"],
    }
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec))
    output = tmp_path / "delivery"

    metadata = execute(path, output, input_root=tmp_path, work_root=tmp_path, render=False)

    lines = pd.read_csv(output / "IP_Lines.csv")
    assert metadata["boundary_limited_lines"] == sorted(
        lines.loc[lines.boundary_limited, "line_id"]
    )
    assert metadata["boundary_limited_lines"], "the fixture target abuts the licence edge"
    assert metadata["deep_aperture_limited_lines"] == sorted(
        lines.loc[~lines.deep_aperture_at_target, "line_id"]
    )
    text = " ".join(metadata["qualifications"])
    assert "Loke" in text and "not a depth of investigation" in text
    assert "electrode XYZ" in text and "current" in text and "decay windows" in text
    assert "do not extrapolate full depth beneath their edges" in text
    recorded = json.loads((output / "IP_Plan.json").read_text(encoding="utf-8"))
    assert recorded["qualifications"] == metadata["qualifications"]


# --------------------------------------------------------------------------------------------- #
# Core photograph logging
# --------------------------------------------------------------------------------------------- #


def test_core_photo_manifest_states_independence_datum_and_recovery_rules(tmp_path):
    from mining_pipeline.engine.workflows.core_logging import execute

    photos = tmp_path / "photos"
    photos.mkdir()
    Image.fromarray(np.zeros((20, 40, 3), dtype=np.uint8)).save(photos / "tray.png")

    manifest = execute(photos, tmp_path / "review", hole_id="H1")

    text = " ".join(manifest["qualifications"])
    assert "not independent geological samples" in text
    assert "uniform depth spacing" in text
    assert "north reference" in text and "vertical datum" in text
    assert "proposed and measured positions" in text.casefold()
    assert "Recovery (%) = 100 x recovered length / (run end depth - run start depth)" in text
    assert manifest["north_reference"] == "not_supplied"
    assert manifest["vertical_datum"] == "not_supplied"
    assert any("USBR" in reference for reference in manifest["references"])
    assert any("British Geological Survey" in reference for reference in manifest["references"])


# --------------------------------------------------------------------------------------------- #
# Phase 06 pXRF control qualifications
# --------------------------------------------------------------------------------------------- #


def test_phase06_states_unlabelled_reading_and_single_instrument_consequences(tmp_path):
    from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import (
        CampaignSpec,
        Population,
        Source,
    )
    from mining_pipeline.phases.phase06_recon_pxrf import Phase06ReconPXRF

    count = 5
    pd.DataFrame(
        {
            "Instrument Serial Num": [801119] * count,
            "Reading #": range(1, count + 1),
            "Date": ["2026-09-01"] * count,
            "Time": ["11:00:00"] * count,
            "Units": ["PPM"] * count,
            "Sample ID": ["A", "A", "B", "502d", "21f"],
            "Cu Concentration": [10, 30, 0, 200, 5],
            "Cu Error1s": [1.0] * count,
            "Easting_UTM49N": [600000.0] * count,
            "Northing_UTM49N": [5400000.0] * count,
        }
    ).to_excel(tmp_path / "vanta.xlsx", index=False)
    spec = CampaignSpec(
        name="Test campaign",
        epsg=32649,
        input_root=tmp_path,
        elements=("Cu",),
        populations=(
            Population(
                id="area",
                name="Area",
                sources=(Source(id="main", path=Path("vanta.xlsx")),),
                control_codes={"21f": "blank", "502d": "crm"},
            ),
        ),
    )
    campaign = tmp_path / "campaign.json"
    campaign.write_text(spec.model_dump_json(), encoding="utf8")
    config = SimpleNamespace(
        paths=SimpleNamespace(phase06_pxrf_campaign=campaign, phase06_pxrf_input_root=tmp_path),
        _resolve=lambda value: value,
        target_epsg=32649,
        phase06_capture_root=None,
        data_prefix="TEST",
        register_prefix="TEST",
        project=SimpleNamespace(name="Test", project_code="TEST", license_code="TEST"),
        crs=SimpleNamespace(target_authority="EPSG:32649"),
    )
    root = tmp_path / "phase06"
    ctx = SimpleNamespace(config=config, dry_run=False, phase_dir=lambda _: root, run_id="test")
    phase = Phase06ReconPXRF()

    result = phase.run(cast(Any, ctx))

    limitations = " ".join(_limitations(result))
    assert "Only one instrument serial" in limitations
    assert "does not apply" in limitations
    # The three readings of A and B carry no QA/QC code and are screened as ground.
    assert phase._unclassified == 3
    assert "3 reading(s) carry no QA/QC label" in limitations
    assert "would raise the background" in limitations


# --------------------------------------------------------------------------------------------- #
# Phase 08 stream sediment
# --------------------------------------------------------------------------------------------- #


def test_phase08_stream_samples_say_catchments_need_a_bound_drainage_product(tmp_path):
    from mining_pipeline.phases.phase08_orientation_geochem import Phase08OrientationGeochem

    journal = tmp_path / "journal.csv"
    pd.DataFrame(
        {
            "sample_id": ["SS-001", "SS-002", "SO-001"],
            "easting": [600000.0, 600200.0, 600400.0],
            "northing": [5400000.0, 5400100.0, 5400200.0],
            "sample_type": ["stream sediment", "stream sediment", "soil"],
        }
    ).to_csv(journal, index=False)
    root = tmp_path / "outputs"
    context: Any = SimpleNamespace(
        dry_run=False,
        run_id="stream-qualification",
        phase_dir=lambda _: root,
        data_name=lambda description, *, ext, **_kwargs: f"Observed_{description}.{ext}",
        config=SimpleNamespace(
            phase08_journal_root=journal,
            phase08_pxrf_root=None,
            phase08_geochem_root=None,
            register_prefix="Observed",
            data_prefix="Observed",
            target_epsg=32649,
            project=SimpleNamespace(project_code="EX", name="Observed", license_code="Test"),
        ),
    )

    result = Phase08OrientationGeochem().run(context)

    assert result.facts["stream_samples"] == 2
    assert any(
        "catchment" in line.casefold() and "drainage/DEM" in line for line in _limitations(result)
    )


# --------------------------------------------------------------------------------------------- #
# Drill programme
# --------------------------------------------------------------------------------------------- #


@pytest.mark.parametrize("historical", [False, True])
def test_drill_programme_qualifies_display_meshes_and_historical_analogues(historical):
    from mining_pipeline.core.drilling.integrated_evidence import IntegratedEvidence
    from mining_pipeline.engine.workflows.drill_programme import programme_qualifications

    integrated = IntegratedEvidence(
        chemistry=pd.DataFrame(),
        historical=pd.DataFrame({"sample_id": ["H1-1"]}) if historical else pd.DataFrame(),
    )

    qualifications = programme_qualifications(volumes=[object()], integrated=integrated)
    text = " ".join(qualifications)

    assert "display mesh does not improve the underlying measurement resolution" in text
    assert ("missing downhole surveys limit spatial transfer" in text) is historical
    assert programme_qualifications(volumes=[], integrated=None) == []
