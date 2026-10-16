"""Phase 01 (Data Audit & Master GIS Setup) tests against synthetic fixtures."""

from __future__ import annotations

from typing import cast

import pytest

from mining_pipeline.core.datasets import paths
from mining_pipeline.core.gates import GateStatus
from mining_pipeline.core.qaqc import Decision
from mining_pipeline.core.spatial import vector_io
from mining_pipeline.core.spatial.crs import RasterAudit
from mining_pipeline.phases.base import RunContext
from mining_pipeline.phases.phase00_archive import Phase00Archive
from mining_pipeline.phases.phase01_data_audit import Phase01DataAudit
from tests.helpers.rasters import write_raster as _write_test_raster


def test_closed_licence_linework_is_polygonized_before_boundary_validation() -> None:
    import geopandas as gpd
    from shapely.geometry import LineString

    from mining_pipeline.phases.phase01_data_audit import _polygonal_boundary

    source = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[LineString([(92.0, 46.0), (92.2, 46.0), (92.2, 46.2), (92.0, 46.0)])],
        crs="EPSG:4326",
    )

    normalized, converted = _polygonal_boundary(source)

    assert converted is True
    assert normalized.geom_type.tolist() == ["Polygon"]
    assert normalized.geometry.iloc[0].area > 0


def test_historical_ecw_without_reader_is_a_nonblocking_data_gap() -> None:
    from mining_pipeline.config import InputRecord
    from mining_pipeline.core.spatial.crs import is_nonblocking_reader_gap

    record = InputRecord(
        no=1,
        evidence_group="historical",
        filename="legacy.ecw",
        file_type="raster",
        primary_phase="03",
        processing_role="historical-geology",
    )
    unavailable = RasterAudit(
        path="legacy.ecw",
        readable=False,
        error="RasterioIOError: not recognized as being in a supported file format",
    )
    corrupt = RasterAudit(path="legacy.ecw", readable=False, error="unexpected end of file")

    assert is_nonblocking_reader_gap(
        unavailable,
        suffix=".ecw",
        processing_role=record.processing_role,
    )
    assert not is_nonblocking_reader_gap(
        corrupt,
        suffix=".ecw",
        processing_role=record.processing_role,
    )


_PHASE1_REQUIRED_DELIVERABLES = {
    "XV-023222_Buduunkhad_Master_GIS_Database.gpkg",
    "XV-023222_Buduunkhad_Master_QGIS_Project.qgz",
    "XV-023222_Buduunkhad_Phase1_File_Inventory.xlsx",
    "XV-023222_Buduunkhad_CRS_Georeference_QAQC_Log.xlsx",
    "XV-023222_Buduunkhad_Data_Confidence_Ranking.xlsx",
    "XV-023222_Buduunkhad_Data_Gap_Register.xlsx",
    "XV-023222_Buduunkhad_Phase2_Ready_Dataset_List.xlsx",
}


def _ctx(config, register, *, dry_run=False):
    return RunContext(config=config, register=register, run_id="test01", dry_run=dry_run)


def _run_phase00(config, register):
    ctx = _ctx(config, register)
    p0 = Phase00Archive()
    p0.prepare(ctx)
    p0.run(ctx)


def _assert_phase1_deliverables(pdir):
    produced = {p.name for p in pdir.rglob("*") if p.is_file()}
    missing = _PHASE1_REQUIRED_DELIVERABLES - produced
    assert not missing, f"missing Phase 1 deliverables: {sorted(missing)}"


def test_phase01_real_run(raw_archive):
    config, register, _raw = raw_archive
    _run_phase00(config, register)  # materialise working copies

    ctx = _ctx(config, register)
    phase = Phase01DataAudit()
    phase.prepare(ctx)
    result = phase.run(ctx)
    assert result.status == "ok"

    pdir = paths.phase_dir(config.output_root, "01")
    prefix = config.register_prefix

    # master gpkg with all 13 typed layers
    master = pdir / "06_Master_GeoPackage_Schema" / f"{prefix}_Master_GIS_Database.gpkg"
    assert master.exists()
    layers = set(vector_io.layer_names(master))
    expected = {layer.name for layer in config.master_gpkg_layers}
    assert expected.issubset(layers)

    # boundary gpkg in EPSG:32647 with one feature
    import geopandas as gpd

    gpkg_dir = pdir / "05_KMZ_KML_to_GPKG"
    boundary_files = list(gpkg_dir.glob("*LicenseBoundary*EPSG32647*.gpkg"))
    assert boundary_files, "boundary gpkg not written"
    bgdf = gpd.read_file(boundary_files[0])
    assert bgdf.crs is not None
    assert bgdf.crs.to_epsg() == config.target_epsg
    assert len(bgdf) >= 1

    # buffer gpkg with 5 rings
    buffer_files = list(gpkg_dir.glob("*Buffer*EPSG32647*.gpkg"))
    assert buffer_files, "buffer gpkg not written"
    bufgdf = gpd.read_file(buffer_files[0])
    assert len(bufgdf) == len(config.boundary.buffers_m)

    # 1A.3/1B.3 source-traceability fields on both vector deliverables
    provenance = {
        "source_raw_input_no",
        "source_raw_filename",
        "processing_phase",
        "processing_software",
        "processing_action",
        "output_filename",
        "qaqc_status",
        "validation_status",
        "limitation",
    }
    for gdf, label in ((bgdf, "boundary"), (bufgdf, "buffers")):
        missing = provenance - set(gdf.columns)
        assert not missing, f"{label} missing provenance fields: {missing}"
    assert bgdf.iloc[0]["source_raw_input_no"] == str(config.boundary.input_no)
    assert bgdf.iloc[0]["processing_phase"] == "01"
    assert bgdf.iloc[0]["validation_status"] == "Historical only"
    assert bufgdf.iloc[0]["output_filename"] == buffer_files[0].name

    from mining_pipeline.engine.workflows.boundary_validation import BoundaryValidationRecord

    validation_path = pdir / "03_CRS_Check" / f"{prefix}_Licence_Boundary_Validation_Record.json"
    validation = BoundaryValidationRecord.model_validate_json(
        validation_path.read_text(encoding="utf-8")
    )
    assert validation.deterministic_status == "complete"
    assert validation.processing_run_id == ctx.run_id
    assert validation.source_run_id == ctx.run_id
    assert validation.source.external_file_id == "1WA4jpRS2ng3pvtzpE_9M7iBV97S397VD"
    assert validation.source_artifact.sha256
    assert validation.crs.source_epsg == config.crs.source_geographic_epsg
    assert validation.crs.derivative_epsg == config.target_epsg
    assert validation.topology.total_area_square_metres > 0
    assert validation.topology.total_perimeter_metres > 0
    assert tuple(item.distance_metres for item in validation.buffers) == tuple(
        config.boundary.buffers_m
    )
    assert all(item.contains_boundary for item in validation.buffers)
    serialized = validation.model_dump(mode="json")
    assert "reviewer" not in serialized
    assert "reviewed_at" not in serialized

    # CRS/Georef QAQC log + confidence ranking + qgz
    crs_log = pdir / "03_CRS_Check" / f"{prefix}_CRS_Georeference_QAQC_Log.xlsx"
    assert crs_log.exists()

    # the log carries the methodology's extent / pixel-alignment / sidecar checks
    import pandas as pd

    log_df = pd.read_excel(crs_log)
    for col in ("extent", "pixel_aligned", "sidecar_status"):
        assert col in log_df.columns, f"CRS log missing '{col}' column"
    assert len(log_df) >= 1
    # synthetic fixture rasters are north-up GeoTIFFs -> all audited as aligned
    assert log_df["pixel_aligned"].astype(bool).all()
    assert log_df["extent"].astype(str).str.contains(",").all()
    assert (pdir / "07_Data_Confidence_Ranking" / f"{prefix}_Data_Confidence_Ranking.xlsx").exists()

    # layered master QGIS project: boundary + buffers on top of the 13 schema layers,
    # with datasources relative to the .qgz that resolve on disk
    from mining_pipeline.products.qgis_project import read_qgz_layers

    qgz = pdir / "08_Master_QGIS_Project_Setup" / f"{prefix}_Master_QGIS_Project.qgz"
    assert qgz.exists()
    entries = read_qgz_layers(qgz)
    names = [e["name"] for e in entries]
    assert names[0].startswith("License Boundary")
    assert names[1].startswith("Project Buffers")
    # Every master-schema layer is present, and so are the spatial deliverables that make the
    # project answer "what evidence exists, where, and how far can I trust it" rather than
    # opening onto thirteen empty tables. Content, not a count: the set grows on purpose.
    for layer in config.master_gpkg_layers:
        assert layer.name in names
    for expected in (
        "dem_extent_index",
        "satellite_scene_index",
        "data_confidence_index",
        "data_gap_index",
    ):
        assert expected in names, f"missing spatial index layer: {expected}"
    for e in entries:
        rel = e["datasource"].split("|", 1)[0]
        assert (qgz.parent / rel).resolve().exists(), f"datasource does not resolve: {rel}"
    import zipfile
    from xml.etree import ElementTree as ET

    with zipfile.ZipFile(qgz) as archive:
        root = ET.fromstring(
            archive.read(next(name for name in archive.namelist() if name.endswith(".qgs")))
        )
    extent = root.find("mapcanvas/extent")
    assert extent is not None
    assert float(extent.findtext("xmax", "0")) > float(extent.findtext("xmin", "0"))
    assert float(extent.findtext("ymax", "0")) > float(extent.findtext("ymin", "0"))
    _assert_phase1_deliverables(pdir)

    assert result.facts["boundary_usable"] is True
    assert result.facts["buffer_count"] == len(config.boundary.buffers_m)
    assert not list(pdir.rglob("*.pdf"))
    assert not list(pdir.rglob("*.docx"))

    report = phase.qaqc(ctx)
    deterministic = next(item for item in report.items if "deterministic validation" in item.item)
    acceptance = next(item for item in report.items if "qualified acceptance" in item.item)
    assert deterministic.decision is Decision.PASS
    assert acceptance.decision is Decision.PENDING
    assert "No human acceptance is claimed" in deterministic.note
    georef = next(item for item in report.items if "Scan georeference" in item.item)
    assert "GCP" in georef.note
    assert "performed in QGIS (Phase 1 sub-workflow)" not in georef.note
    handoff = next(
        item for item in report.items if "scientific handoff tables recorded" in item.item
    )
    assert handoff.decision is Decision.PASS
    assert "verified spatial products" in handoff.note
    assert not any(item.item == "Phase 1 handoff package complete" for item in report.items)
    assert 25000 in config.boundary.buffers_m
    decision = phase.gate(report, ctx)
    assert decision.status is GateStatus.GO, decision.reason


def test_confidence_roles_follow_the_configured_boundary_input():
    """The licence boundary is whichever input the area config names, not register #8.

    Nergui Undur registers its boundary as input 1; its #8 is a shapefile sidecar of another
    area's outline.
    """

    from pathlib import Path

    from mining_pipeline.config import load_config, load_register

    config = load_config(Path("config/areas/nergui_undur.json"))
    register = load_register(config.register_path)
    assert config.boundary.input_no != 8
    rows = {row["no"]: row for row in Phase01DataAudit()._confidence_rows(_ctx(config, register))}

    assert rows[config.boundary.input_no]["evidence_role"] == "decision"
    assert rows[8]["evidence_role"] == "support"


def test_coverage_indexes_select_rasters_by_register_role(project, tmp_path):
    """Areas name their evidence groups differently, so the index cannot read group names."""

    import numpy as np
    from rasterio.transform import from_origin

    from mining_pipeline.config import InputRecord
    from mining_pipeline.phases.base import PhaseResult

    config, _register, _work = project
    roles = {
        "dem.tif": ("02_Topography", "dem-elevation"),
        "palsar.tif": ("02_Topography", "retired-palsar"),
        "scene.tif": ("06_Remote_Sensing", "sentinel-composite"),
        "ratio.tif": ("06_Remote_Sensing", "received-alteration"),
    }
    register = [
        InputRecord(
            no=number,
            evidence_group=group,
            filename=filename,
            file_type="raster",
            primary_phase="02",
            processing_role=role,
        )
        for number, (filename, (group, role)) in enumerate(roles.items(), 1)
    ]
    ctx = _ctx(config, register)
    for record in register:
        _write_test_raster(
            ctx.phase_dir("00") / record.evidence_group / record.filename,
            np.ones((4, 4), dtype="uint8"),
            crs=f"EPSG:{config.target_epsg}",
            transform=from_origin(314000, 5096000, 50, 50),
        )
    phase = Phase01DataAudit()

    phase._write_coverage_indexes(ctx, tmp_path, PhaseResult("01"))

    assert phase._coverage_counts == {"dem_extent_index": 1, "satellite_scene_index": 1}
    index = next(tmp_path.rglob("*Coverage_Index*.gpkg"))
    assert list(vector_io.read_layer(index, "dem_extent_index")["dataset_id"]) == ["input-01"]
    assert list(vector_io.read_layer(index, "satellite_scene_index")["dataset_id"]) == ["input-03"]


def test_phase01_dry_run_does_not_create_empty_scientific_products(project):
    config, register, _tmp = project
    ctx = _ctx(config, register, dry_run=True)
    phase = Phase01DataAudit()
    phase.prepare(ctx)
    result = phase.run(ctx)
    assert result.status == "dry-run"
    assert result.outputs == []
    assert not any(path.is_file() for path in ctx.phase_dir("01").rglob("*"))
    assert phase.qaqc(ctx).items[0].decision is Decision.NA


def test_phase01_qaqc_fails_when_any_raster_is_unreadable(project):
    config, register, _tmp = project
    ctx = _ctx(config, register)
    phase = Phase01DataAudit()
    phase._raster_audits = [
        RasterAudit(path="valid.tif", readable=True, crs="EPSG:32647", pixel_aligned=True),
        RasterAudit(path="broken.tif", readable=False, error="synthetic read failure"),
    ]

    report = phase.qaqc(ctx)
    raster = next(item for item in report.items if item.item.startswith("Raster CRS"))

    assert raster.decision is Decision.FAIL
    assert "1 unreadable" in raster.note


@pytest.mark.parametrize(
    ("audit", "finding"),
    [
        (RasterAudit(path="crsless.tif", readable=True, pixel_aligned=True), "1 CRS-less"),
        (
            RasterAudit(
                path="rotated.tif",
                readable=True,
                crs="EPSG:32647",
                pixel_aligned=False,
            ),
            "1 rotated/sheared",
        ),
    ],
)
def test_phase01_qaqc_fails_closed_on_crsless_or_rotated_raster(project, audit, finding):
    config, register, _tmp = project
    phase = Phase01DataAudit()
    phase._raster_audits = [audit]

    report = phase.qaqc(_ctx(config, register))
    raster = next(item for item in report.items if item.item.startswith("Raster CRS"))

    assert raster.decision is Decision.FAIL
    assert finding in raster.note


def _georeferenced_map(path, epsg):
    import numpy as np
    from rasterio.transform import from_origin

    path.parent.mkdir(parents=True, exist_ok=True)
    _write_test_raster(
        path,
        width=4,
        height=4,
        count=1,
        dtype="uint8",
        crs=f"EPSG:{epsg}",
        transform=from_origin(314000, 5096000, 50, 50),
        values=np.ones((1, 4, 4), dtype="uint8"),
    )
    return path


def _measured_record(work, source, derivative):
    from mining_pipeline.core.spatial.georeference import (
        GcpMeasurement,
        create_georeference_record,
        write_georeference_record,
    )

    record = create_georeference_record(
        processing_run_id="georeference-run",
        source_run_id="not-produced-by-a-pipeline-run",
        source_root=source.parent,
        source_path=source,
        derivative_root=derivative.parent,
        derivative_path=derivative,
        proposed_source_crs="EPSG:4284",
        source_crs_evidence=("printed graticule",),
        target_epsg=32647,
        transformation="first-order polynomial",
        resampling="nearest",
        gcps=(
            GcpMeasurement(
                gcp_id="G1",
                source_pixel_x=1.0,
                source_pixel_y=1.0,
                target_x=314000.0,
                target_y=5096000.0,
                residual_x_metres=3.0,
                residual_y_metres=4.0,
                residual_metres=5.0,
                evidence_source="graticule intersection",
            ),
        ),
        spatial_distribution_findings=("One GCP only.",),
        limitations=("One GCP cannot constrain rotation.",),
        recorded_by="Automated validation (no human review)",
    )
    return write_georeference_record(record, work / f"{derivative.stem}_record.json")


def test_phase01_reports_measured_georeference_and_positional_uncertainty(raw_archive):
    import geopandas as gpd
    from pypdf import PdfReader

    from mining_pipeline.config import GeoreferencedMapConfig
    from mining_pipeline.products.scientific_report import write_run_report

    config, register, work = raw_archive
    scan = work / "scans" / "scan.png"
    scan.parent.mkdir()
    scan.write_bytes(b"original scan")
    measured = _georeferenced_map(work / "maps" / "measured.tif", config.target_epsg)
    stale = _georeferenced_map(work / "maps" / "stale.tif", config.target_epsg)
    measured_record = _measured_record(work, scan, measured)
    stale_record = _measured_record(work, scan, stale)
    stale.write_bytes(stale.read_bytes() + b"edited after measurement")
    config = config.model_copy(
        update={
            "georeferenced_maps": (
                GeoreferencedMapConfig(
                    source_id="measured-map-50k",
                    path=measured,
                    source_scale=50000,
                    positional_uncertainty_m=25.0,
                    georeference_record=measured_record,
                ),
                GeoreferencedMapConfig(
                    source_id="stale-map-50k", path=stale, georeference_record=stale_record
                ),
            )
        }
    )
    _run_phase00(config, register)
    ctx = _ctx(config, register)
    phase = Phase01DataAudit()
    phase.prepare(ctx)
    result = phase.run(ctx)

    from mining_pipeline.engine.input_discovery import phase_input_candidates

    bound = {
        candidate.source_key: candidate
        for candidate in phase_input_candidates(
            config, register, phase, raw_index={}, dry_run=False
        )
    }
    for source_id, map_path, record_path in (
        ("measured-map-50k", measured, measured_record),
        ("stale-map-50k", stale, stale_record),
    ):
        assert bound[f"phase01_georeferenced_map:{source_id}"].path == map_path
        assert bound[f"phase01_georeference_record:{source_id}"].path == record_path

    rows = {row["source_id"]: row for row in cast(list, result.facts["georeferenced_maps"])}
    assert rows["measured-map-50k"]["georeference_status"] == "measured"
    assert rows["measured-map-50k"]["rmse_m"] == pytest.approx(5.0)
    assert rows["measured-map-50k"]["positional_uncertainty_m"] == 25.0
    assert rows["measured-map-50k"]["recorded_by"] == "Automated validation (no human review)"
    assert "does not bind" in rows["stale-map-50k"]["georeference_status"]
    assert rows["stale-map-50k"]["positional_uncertainty_m"] is None
    index = next(
        paths.phase_dir(config.output_root, "01").rglob("*Georeferenced_Source_Maps*.gpkg")
    )
    frame = gpd.read_file(index, layer="georeferenced_map_index").set_index("dataset_id")
    assert frame.loc["measured-map-50k", "georeference_rmse_m"] == pytest.approx(5.0)
    assert frame.loc["measured-map-50k", "positional_uncertainty_m"] == 25.0
    assert any("reserved schema" in item for item in cast(list, result.facts["limitations"]))
    report_path = write_run_report(
        work / "report.pdf",
        project_name="Georeference",
        run_id=ctx.run_id,
        epsg=config.target_epsg,
        phases=[],
        artifacts=[],
        facts=[result.facts],
    )
    text = " ".join(" ".join(page.extract_text() for page in PdfReader(report_path).pages).split())
    assert "measured-map-50k" in text
    assert "georeferenced_maps[1].rmse_m 5" in text
    assert "georeferenced_maps[1].max_residual_m 5" in text
    assert "does not bind" in text
