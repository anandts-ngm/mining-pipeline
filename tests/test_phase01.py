"""Phase 01 (Data Audit & Master GIS Setup) tests against synthetic fixtures."""

from __future__ import annotations

import pytest

from mining_pipeline.core.datasets import paths
from mining_pipeline.core.gates import GateStatus
from mining_pipeline.core.qaqc import Decision
from mining_pipeline.core.spatial import vector_io
from mining_pipeline.core.spatial.crs import RasterAudit
from mining_pipeline.phases.base import RunContext
from mining_pipeline.phases.phase00_archive import Phase00Archive
from mining_pipeline.phases.phase01_data_audit import Phase01DataAudit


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
    "XV-023222_Buduunkhad_Phase1_Master_GIS_Index_Map.pdf",
    "XV-023222_Buduunkhad_Phase1_Desktop_Study_Summary.docx",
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
    layers = set(vector_io.list_gpkg_layers(master))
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

    from mining_pipeline.engine.workflows.boundary_validation import load_boundary_validation_record

    validation_path = pdir / "03_CRS_Check" / f"{prefix}_Licence_Boundary_Validation_Record.json"
    validation = load_boundary_validation_record(validation_path)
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

    handoff_dir = pdir / "09_Handover_Package"
    index_map = handoff_dir / f"{prefix}_Phase1_Master_GIS_Index_Map.pdf"
    pdf_bytes = index_map.read_bytes()
    assert pdf_bytes.startswith(b"%PDF-1.4")
    assert b"Phase 1 Master GIS Index Map" in pdf_bytes
    assert b"Licence boundary" in pdf_bytes
    assert b"Project buffers" in pdf_bytes
    assert b"Deterministic project index" in pdf_bytes
    assert b"Placeholder" not in pdf_bytes
    assert b" re W n" in pdf_bytes  # the real map frame clips drawn vector geometry

    from docx import Document

    summary = Document(str(handoff_dir / f"{prefix}_Phase1_Desktop_Study_Summary.docx"))
    summary_text = "\n".join(
        [paragraph.text for paragraph in summary.paragraphs]
        + [cell.text for table in summary.tables for row in table.rows for cell in row.cells]
    )
    assert "This summary reports deterministic measurements" in summary_text
    assert "Working copies available\n79/79" in summary_text
    # Derived from the project that was actually written, not a fixed number: the summary's
    # whole claim is that it reports measurements rather than expectations.
    assert f"Portable QGIS project layers\n{len(entries)}" in summary_text
    assert "placeholder" not in summary_text.casefold()
    assert "does not interpret ore potential or process real raw data" not in summary_text

    report = phase.qaqc(ctx)
    deterministic = next(item for item in report.items if "deterministic validation" in item.item)
    acceptance = next(item for item in report.items if "qualified acceptance" in item.item)
    assert deterministic.decision is Decision.PASS
    assert acceptance.decision is Decision.PENDING
    assert "No human acceptance is claimed" in deterministic.note
    georef = next(item for item in report.items if "Scan georeference" in item.item)
    assert "Phase 3 human sub-workflow" in georef.note
    assert "performed in QGIS (Phase 1 sub-workflow)" not in georef.note
    handoff = next(item for item in report.items if "handoff scaffold emitted" in item.item)
    assert handoff.decision is Decision.PASS
    assert "rendered from the exact Phase 01 boundary" in handoff.note
    assert not any(item.item == "Phase 1 handoff package complete" for item in report.items)
    assert 25000 in config.boundary.buffers_m
    decision = phase.gate(report, ctx)
    assert decision.status is GateStatus.GO, decision.reason


def test_phase01_dry_run_creates_schema(project):
    config, register, _tmp = project
    ctx = _ctx(config, register, dry_run=True)
    phase = Phase01DataAudit()
    phase.prepare(ctx)
    result = phase.run(ctx)
    assert result.status == "dry-run"

    pdir = paths.phase_dir(config.output_root, "01")
    master = (
        pdir / "06_Master_GeoPackage_Schema" / f"{config.register_prefix}_Master_GIS_Database.gpkg"
    )
    assert master.exists()
    layers = set(vector_io.list_gpkg_layers(master))
    assert {layer.name for layer in config.master_gpkg_layers}.issubset(layers)

    # dry-run project carries the schema layers only (no boundary/buffers yet)
    from mining_pipeline.products.qgis_project import read_qgz_layers

    qgz = (
        pdir / "08_Master_QGIS_Project_Setup" / f"{config.register_prefix}_Master_QGIS_Project.qgz"
    )
    assert qgz.exists()
    assert len(read_qgz_layers(qgz)) == len(config.master_gpkg_layers)
    _assert_phase1_deliverables(pdir)

    handoff_dir = pdir / "09_Handover_Package"
    index_map = handoff_dir / f"{config.register_prefix}_Phase1_Master_GIS_Index_Map.pdf"
    pdf_bytes = index_map.read_bytes()
    assert b"Phase 1 Master GIS Index Map - Dry Run" in pdf_bytes
    assert b"No source geometry was opened" in pdf_bytes
    assert b"Licence boundary" not in pdf_bytes

    from docx import Document

    summary = Document(
        str(handoff_dir / f"{config.register_prefix}_Phase1_Desktop_Study_Summary.docx")
    )
    summary_text = "\n".join(
        [paragraph.text for paragraph in summary.paragraphs]
        + [cell.text for table in summary.tables for row in table.rows for cell in row.cells]
    )
    assert "Dry-run planning summary" in summary_text
    assert "Working copies available\n0/79" in summary_text
    assert "placeholder" not in summary_text.casefold()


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
