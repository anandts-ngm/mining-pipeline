"""Phase 03 (Geological, Metallogenic & CMCS Synthesis) tests against synthetic fixtures.

Phase 03 consumes Phase 01's licence-boundary AOI (for the CMCS buffer), so the real-run
test runs Phase 00 (working copies) and Phase 01 (boundary + master GPKG) first. The #68
mineralized-point XLSX ingest is expected to SKIP gracefully on the synthetic placeholder
(the raw archive writes a text placeholder, not a real workbook).
"""

from __future__ import annotations

import openpyxl
import pytest

from mining_pipeline.core.datasets import paths
from mining_pipeline.core.datasets.source_traceability import load_phase03_source_traceability
from mining_pipeline.core.gates import GateStatus
from mining_pipeline.core.qaqc import Decision
from mining_pipeline.core.spatial import vector_io
from mining_pipeline.phases.base import RunContext
from mining_pipeline.phases.phase00_archive import Phase00Archive
from mining_pipeline.phases.phase01_data_audit import Phase01DataAudit
from mining_pipeline.phases.phase03_geology_synthesis import (
    EVIDENCE_FIELDS,
    EVIDENCE_LAYERS,
    Phase03GeologySynthesis,
)

_MANDATORY = set(EVIDENCE_FIELDS)  # 13 provenance fields + feature_id = 14 columns


def test_phase02_support_ramps_render_with_current_palette():
    from mining_pipeline.products import qgis_project
    from mining_pipeline.products.geology_synthesis import PHASE02_SUPPORT

    for _marker, _display, ramp in PHASE02_SUPPORT:
        if ramp not in (None, "rgb"):
            style = qgis_project.pseudocolor_style(0.0, 100.0, ramp=ramp)
            assert len(style.ramp) >= 2


def _ctx(config, register, *, dry_run=False):
    return RunContext(config=config, register=register, run_id="test03", dry_run=dry_run)


def test_field_source_preserves_registered_geology_package(project, monkeypatch, tmp_path):
    import geopandas as gpd
    from shapely.geometry import box

    config, register, _ = project
    field_root = tmp_path / "field"
    field_root.mkdir()
    config = config.model_copy(
        update={"paths": config.paths.model_copy(update={"phase03_field_source": field_root})}
    )
    ctx = _ctx(config, register)
    phase = Phase03GeologySynthesis()
    evidence = tmp_path / "phase03/09_Geological_Evidence_Layers_GPKG/evidence.gpkg"
    support = (
        evidence.parents[1]
        / "06_Source_Materials_and_Prospectivity"
        / ctx.data_name(
            "Registered_Geological_Support", crs_or_param=f"EPSG{config.target_epsg}", ext="gpkg"
        )
    )
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"source": ["registered alteration"]},
        geometry=[box(0, 0, 10, 10)],
        crs=f"EPSG:{config.target_epsg}",
    )
    vector_io.write_layer(frame, support, "mapped_alteration_polygon")
    before = support.read_bytes()
    monkeypatch.setattr(phase, "_load_boundary_aoi", lambda _ctx: frame)

    outputs = phase._ingest_configured_field_source(ctx, evidence)

    assert support in outputs
    assert support.read_bytes() == before
    assert len(vector_io.read_layer(support, "mapped_alteration_polygon")) == 1


def _run_real(config, register):
    ctx = _ctx(config, register)
    Phase00Archive().run(ctx)
    p1 = Phase01DataAudit()
    p1.prepare(ctx)
    p1.run(ctx)
    phase = Phase03GeologySynthesis()
    phase.prepare(ctx)
    result = phase.run(ctx)
    return ctx, phase, result


def _evidence_gpkg(config):
    pdir = paths.phase_dir(config.output_root, "03")
    gpkgs = list((pdir / "09_Geological_Evidence_Layers_GPKG").glob("*Geological_Evidence*.gpkg"))
    assert gpkgs, "evidence GPKG not created"
    return gpkgs[0]


def test_phase03_scaffolds_twelve_folders(project):
    config, register, _tmp = project
    ctx = _ctx(config, register, dry_run=True)
    phase = Phase03GeologySynthesis()
    phase.prepare(ctx)
    pdir = paths.phase_dir(config.output_root, "03")
    subs = phase.custom_subfolders
    assert subs is not None
    for sub in subs:
        assert (pdir / sub).is_dir(), f"missing folder {sub}"
    assert len(subs) == 12


def test_phase03_evidence_schema_fields_and_geometry(project):
    config, register, _tmp = project
    ctx = _ctx(config, register, dry_run=True)
    phase = Phase03GeologySynthesis()
    phase.prepare(ctx)
    phase.run(ctx)

    gpkg = _evidence_gpkg(config)
    layers = vector_io.list_gpkg_layers(gpkg)
    expected = {name for name, _g, _p in EVIDENCE_LAYERS}
    assert set(layers) == expected
    assert len(layers) == 17

    import fiona

    for name, geom, _prefix in EVIDENCE_LAYERS:
        assert geom.startswith("Multi")  # layers are Multi* so promoted ingests append cleanly
        with fiona.open(gpkg, layer=name) as src:
            schema = src.schema
            assert schema is not None
            props = set(schema["properties"])
            assert props == _MANDATORY, f"{name} field mismatch: {props ^ _MANDATORY}"
            assert "feature_id" in props
            assert schema["geometry"] == geom, f"{name} geometry mismatch"


def test_phase03_feature_id_generation():
    fid = Phase03GeologySynthesis.feature_id
    assert fid("BUD-MIN", 1) == "BUD-MIN-0001"
    assert fid("BUD-GEO50", 42) == "BUD-GEO50-0042"
    assert fid("BUD-STR", 12345) == "BUD-STR-12345"


def test_phase03_dry_run_templates_only(project):
    config, register, _tmp = project
    ctx = _ctx(config, register, dry_run=True)
    phase = Phase03GeologySynthesis()
    phase.prepare(ctx)
    result = phase.run(ctx)
    assert result.status == "dry-run"

    pdir = paths.phase_dir(config.output_root, "03")
    # deposit model template + score matrix + registers present
    assert list(
        (pdir / "10_Preliminary_Deposit_Model_03A").glob("*Preliminary_Deposit_Model*.docx")
    )
    assert list((pdir / "10_Preliminary_Deposit_Model_03A").glob("*score_matrix*.xlsx"))
    assert list(
        (pdir / "02_Tectonic_Terrane_Context").glob("*Tectonic_Terrane_Context_Register*.xlsx")
    )
    assert list(
        (pdir / "12_Phase3_QAQC_and_Handover").glob("*Phase3_Technical_Processing_Log*.xlsx")
    )
    regional_map = next(
        (pdir / "03_Regional_Metallogenic_1M500K").glob("*RegionalMetallogenic_Context_Map*.pdf")
    )
    cmcs_map = next(
        (pdir / "08_CMCS_MRPAM_Buffer_Check_5km_10km_20km_25km").glob("*CMCS_Context_Map*.pdf")
    )
    assert regional_map.read_bytes().startswith(b"%PDF-1.4")
    assert cmcs_map.read_bytes().startswith(b"%PDF-1.4")
    # schema present but empty (no ingested points, no CMCS buffer built)
    gpkg = _evidence_gpkg(config)
    assert len(vector_io.list_gpkg_layers(gpkg)) == 17
    # no CMCS buffer gpkg in dry-run
    assert not list(
        (pdir / "08_CMCS_MRPAM_Buffer_Check_5km_10km_20km").glob("*CMCS_MRPAM_Buffer*.gpkg")
    )


def test_phase03_score_matrix_shape(project):
    config, register, _tmp = project
    ctx = _ctx(config, register, dry_run=True)
    phase = Phase03GeologySynthesis()
    phase.prepare(ctx)
    phase.run(ctx)
    pdir = paths.phase_dir(config.output_root, "03")
    matrix = next((pdir / "10_Preliminary_Deposit_Model_03A").glob("*score_matrix*.xlsx"))
    wb = openpyxl.load_workbook(matrix)
    ws = wb.active
    assert ws is not None
    header = [c.value for c in ws[1]]
    # criterion + max_points + 6 models = 8 columns
    assert len(header) == 8
    # 8 criteria + total row + how often each model leads when the expert numbers are redrawn
    assert ws.max_row == 1 + 9 + 1
    leads = [c.value for c in ws[ws.max_row]]
    assert leads[0] == "Leads in redrawn weightings (share)"
    assert all(0 <= float(value) <= 1 for value in leads[2:])


def test_phase03_real_run_binds_exact_phase00_source_set(raw_archive):
    config, register, _raw = raw_archive
    _ctx_value, phase, result = _run_real(config, register)
    handover = paths.phase_dir(config.output_root, "03") / "12_Phase3_QAQC_and_Handover"
    record_path = next(handover.glob("*Phase3_Source_Traceability.json"))
    record = load_phase03_source_traceability(record_path)

    assert record.traceability_id == phase._source_traceability.traceability_id
    assert tuple(item.input_no for item in record.records) == (
        *range(1, 9),
        *range(53, 73),
    )
    assert all(len(item.source_sha256) == 64 for item in record.records)
    register_path = next(handover.glob("*Phase3_Source_Traceability_Register*.xlsx"))
    sheet = openpyxl.load_workbook(register_path, read_only=True).active
    assert sheet is not None and sheet.max_row == 29
    assert record_path in result.outputs and register_path in result.outputs


def test_phase03_cmcs_buffer_four_rings(raw_archive):
    config, register, _raw = raw_archive
    ctx, phase, result = _run_real(config, register)
    assert result.status == "ok"
    assert phase._cmcs_rings == 4  # v8/v9 Step 7 adds the 25 km ring

    pdir = paths.phase_dir(config.output_root, "03")
    buffers = list(
        (pdir / "08_CMCS_MRPAM_Buffer_Check_5km_10km_20km_25km").glob("*CMCS_MRPAM_Buffer*.gpkg")
    )
    assert buffers, "CMCS buffer gpkg not written"
    gdf = vector_io.read_layer(buffers[0], "cmcs_mrpam_buffer")
    assert len(gdf) == 4
    assert sorted(gdf["distance_m"]) == [5000, 10000, 20000, 25000]
    assert (gdf["validation_status"] == "Historical only").all()
    context_map = next(
        (pdir / "08_CMCS_MRPAM_Buffer_Check_5km_10km_20km_25km").glob("*CMCS_Context_Map*.pdf")
    )
    assert b"CMCS/MRPAM Context Map" in context_map.read_bytes()


def test_phase03_step7a_standalone_25km_buffer(raw_archive):
    # v8/v9 Step 7A: a standalone 25 km coverage buffer + the coverage-check register are emitted
    # even when #68 is the synthetic placeholder (buffer is boundary-derived; register is a template).
    config, register, _raw = raw_archive
    ctx, phase, result = _run_real(config, register)
    assert result.status == "ok"
    cmcs = (
        paths.phase_dir(config.output_root, "03") / "08_CMCS_MRPAM_Buffer_Check_5km_10km_20km_25km"
    )
    b25 = list(cmcs.glob("*Buffer_25km*.gpkg"))
    assert b25, "standalone 25 km coverage buffer not written"
    g = vector_io.read_layer(b25[0], "license_boundary_buffer_25km")
    assert len(g) == 1
    assert list(cmcs.glob("*25km_Near_Occurrence_Coverage_Check_Register*.xlsx")), (
        "25 km coverage-check register not emitted"
    )


def test_phase03_step7a_coverage_from_68(raw_archive):
    # A real #68 workbook (points inside the AOI) exercises the coverage check: per-occurrence
    # within-20/25 km flags in the register + the within-25 km selection layer written.
    import openpyxl as pyxl

    config, register, _raw = raw_archive
    ctx = _ctx(config, register)
    Phase00Archive().run(ctx)
    p1 = Phase01DataAudit()
    p1.prepare(ctx)
    p1.run(ctx)

    rec = ctx.record_by_no(68)
    wc = paths.phase_dir(config.output_root, "00") / rec.evidence_group / rec.filename
    wc.parent.mkdir(parents=True, exist_ok=True)
    wb = pyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["name", "commodity", "lon", "lat"])
    ws.append(["OccA", "Au", 96.50, 45.50])
    ws.append(["OccB", "Cu", 96.55, 45.52])
    wb.save(wc)

    phase = Phase03GeologySynthesis()
    phase.prepare(ctx)
    phase.run(ctx)

    cmcs = (
        paths.phase_dir(config.output_root, "03") / "08_CMCS_MRPAM_Buffer_Check_5km_10km_20km_25km"
    )
    sel = list(cmcs.glob("*near_mineral_occurrences_within_25km*.gpkg"))
    assert sel, "within-25 km selection layer not written"
    g = vector_io.read_layer(sel[0], "near_mineral_occurrences_within_25km")
    assert len(g) == 2

    reg = list(cmcs.glob("*25km_Near_Occurrence_Coverage_Check_Register*.xlsx"))
    assert reg
    ws2 = openpyxl.load_workbook(reg[0]).active
    assert ws2 is not None
    rows = list(ws2.iter_rows(values_only=True))
    header, data = rows[0], rows[1:]
    assert len(data) == 2, "coverage register should carry both ingested occurrences"
    assert "distance_to_boundary_km" in header
    assert all(r[header.index("within_25km")] == "yes" for r in data)


def test_phase03_xlsx_ingest_skips_gracefully(raw_archive):
    """The synthetic #68 raw is a text placeholder, not a real workbook: ingest must skip,
    record a note, and not crash — leaving 0 mineralized points."""
    config, register, _raw = raw_archive
    ctx, phase, result = _run_real(config, register)
    assert result.status == "ok"
    assert phase._mineralized_points == 0
    assert any("#68" in n for n in phase._notes)
    # the mineralized layer still exists in the evidence GPKG (empty)
    gpkg = _evidence_gpkg(config)
    assert "mineralized_points_point" in vector_io.list_gpkg_layers(gpkg)


def test_phase03_xlsx_ingest_real_workbook(raw_archive):
    """A real #68 workbook with lon/lat columns ingests, reprojects and generates BUD- IDs."""
    import openpyxl as pyxl

    config, register, _raw = raw_archive
    ctx = _ctx(config, register)
    Phase00Archive().run(ctx)
    p1 = Phase01DataAudit()
    p1.prepare(ctx)
    p1.run(ctx)

    # overwrite the #68 working copy with a real workbook (lon/lat over the AOI)
    rec = ctx.record_by_no(68)
    wc = paths.phase_dir(config.output_root, "00") / rec.evidence_group / rec.filename
    wc.parent.mkdir(parents=True, exist_ok=True)
    wb = pyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["name", "commodity", "lon", "lat"])
    ws.append(["OccA", "Au", 96.50, 45.50])
    ws.append(["OccB", "Cu", 96.55, 45.52])
    wb.save(wc)

    phase = Phase03GeologySynthesis()
    phase.prepare(ctx)
    phase.run(ctx)
    assert phase._mineralized_points == 2

    gpkg = _evidence_gpkg(config)
    gdf = vector_io.read_layer(gpkg, "mineralized_points_point")
    assert len(gdf) == 2
    assert gdf.crs is not None and gdf.crs.to_epsg() == config.target_epsg
    assert sorted(gdf["feature_id"]) == ["BUD-MIN-0001", "BUD-MIN-0002"]
    assert (gdf["validation_status"] == "Historical only").all()
    assert (gdf["reviewer"].fillna("") == "").all()
    assert (gdf["review_date"].fillna("") == "").all()

    pdir = paths.phase_dir(config.output_root, "03")
    coord_log = next(
        (pdir / "07_Occurrence_Register_and_Coordinate_QAQC").glob(
            "*Occurrence_Coordinate_QAQC_Log*.xlsx"
        )
    )
    coord_sheet = openpyxl.load_workbook(coord_log).active
    assert coord_sheet is not None
    coord_rows = list(coord_sheet.iter_rows(values_only=True))
    coord_header, coord_data = coord_rows[0], coord_rows[1:]
    crs_values = {str(row[coord_header.index("detected_crs")]) for row in coord_data}
    assert crs_values == {
        "geographic coordinates; configured source CRS EPSG:4326; reprojected to EPSG:32647"
    }
    assert {str(row[coord_header.index("decision")]) for row in coord_data} == {
        "Provisional — source cross-check pending"
    }


def test_phase03_xlsx_ingest_mongolian_dms(raw_archive):
    """The real #68 register uses Mongolian headers (Уртраг/Өргөрөг) with DMS coordinate
    strings (96°41'16"). Those must be detected, parsed to decimal degrees, and reprojected."""
    import openpyxl as pyxl

    config, register, _raw = raw_archive
    ctx = _ctx(config, register)
    Phase00Archive().run(ctx)
    p1 = Phase01DataAudit()
    p1.prepare(ctx)
    p1.run(ctx)

    rec = ctx.record_by_no(68)
    wc = paths.phase_dir(config.output_root, "00") / rec.evidence_group / rec.filename
    wc.parent.mkdir(parents=True, exist_ok=True)
    wb = pyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["№", "Цэгийн дугаар", "Уртраг", "Өргөрөг"])
    ws.append([1, "MO-1", "96°41'16\"", "45°57'32\""])
    ws.append([2, "MO-2", "96°40'46\"", "45°59'27\""])
    wb.save(wc)

    phase = Phase03GeologySynthesis()
    phase.prepare(ctx)
    phase.run(ctx)
    assert phase._mineralized_points == 2

    gpkg = _evidence_gpkg(config)
    gdf = vector_io.read_layer(gpkg, "mineralized_points_point")
    assert len(gdf) == 2
    assert gdf.crs is not None and gdf.crs.to_epsg() == config.target_epsg
    assert sorted(gdf["feature_id"]) == ["BUD-MIN-0001", "BUD-MIN-0002"]
    # DMS parsed to lon ~96.7 / lat ~46.0 then reprojected -> finite metre-scale UTM
    coords = gdf.geometry.get_coordinates()
    assert (coords["x"].abs() < 1e7).all() and (coords["y"].abs() < 1e7).all()


def test_phase03_occurrence_register_populated_from_68(raw_archive):
    """#68 source attributes are preserved into the occurrence registers (not discarded): the
    Mineral_Occurrences_Register carries name/commodity/coords, and unmapped columns (e.g. rock)
    survive in the cross-reference note."""
    import openpyxl as pyxl

    config, register, _raw = raw_archive
    ctx = _ctx(config, register)
    Phase00Archive().run(ctx)
    p1 = Phase01DataAudit()
    p1.prepare(ctx)
    p1.run(ctx)

    rec = ctx.record_by_no(68)
    wc = paths.phase_dir(config.output_root, "00") / rec.evidence_group / rec.filename
    wc.parent.mkdir(parents=True, exist_ok=True)
    wb = pyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["name", "commodity", "lon", "lat", "rock"])
    ws.append(["OccA", "Au", 96.50, 45.50, "granite"])
    ws.append(["OccB", "Cu", 96.55, 45.52, "diorite"])
    wb.save(wc)

    phase = Phase03GeologySynthesis()
    phase.prepare(ctx)
    phase.run(ctx)

    pdir = paths.phase_dir(config.output_root, "03")
    reg_files = list(
        (pdir / "05_Local_Geology_Occurrence_1M50K").glob("*Mineral_Occurrences_Register*.xlsx")
    )
    assert reg_files, "occurrence register not emitted"
    ws2 = openpyxl.load_workbook(reg_files[0]).active
    assert ws2 is not None
    rows = list(ws2.iter_rows(values_only=True))
    header, data = rows[0], rows[1:]
    assert len(data) == 2, "occurrence register should carry the 2 ingested #68 points"
    by_name = {r[header.index("occurrence_name")]: r for r in data}
    assert set(by_name) == {"OccA", "OccB"}
    assert by_name["OccA"][header.index("commodity")] == "Au"
    assert int(str(by_name["OccA"][header.index("source_raw_input_no")])) == 68
    assert by_name["OccA"][header.index("validation_status")] == "Historical only"
    # eastings are metre-scale UTM, not lon/lat degrees
    assert float(str(by_name["OccA"][header.index("easting_32647")])) > 1000

    # the unmapped 'rock' column is preserved verbatim in the cross-reference note
    xref_files = list(
        (pdir / "07_Occurrence_Register_and_Coordinate_QAQC").glob(
            "*Occurrence_CrossReference*.xlsx"
        )
    )
    assert xref_files
    wsx = openpyxl.load_workbook(xref_files[0]).active
    assert wsx is not None
    xrows = list(wsx.iter_rows(values_only=True))
    xheader, xdata = xrows[0], xrows[1:]
    notes = " ".join(str(r[xheader.index("note")]) for r in xdata)
    assert "rock=granite" in notes and "rock=diorite" in notes
    assert all(r[xheader.index("in_68_xlsx")] == "yes" for r in xdata)


def test_phase03_method_note_published_location(raw_archive):
    """The Phase 3 method note is written into the handover folder (not the publish-excluded
    01_Input_Working_Copy) so it ships in the deliverable package."""
    from mining_pipeline.engine.publication.publish import collect_deliverables

    config, register, _raw = raw_archive
    _ctx_, _phase, _result = _run_real(config, register)
    pdir = paths.phase_dir(config.output_root, "03")
    note_name = f"{config.register_prefix}_Phase3_Method_Note.md"
    note = pdir / "12_Phase3_QAQC_and_Handover" / note_name
    assert note.exists()
    note_text = note.read_text(encoding="utf-8")
    assert "17-layer support-evidence schema/package" in note_text
    assert "authoritative 17-layer" not in note_text
    assert "Layer presence is not evidence completeness" in note_text
    assert "unavailable observations empty rather than fabricating them" in note_text
    assert not (pdir / "01_Input_Working_Copy" / note_name).exists()
    assert note_name in {p.name for p in collect_deliverables(config.output_root)}


def test_phase03_ingests_only_manifest_selected_human_layer(raw_archive):
    """A nearby layer has no authority; its exact resolved record does."""
    import geopandas as gpd
    from shapely.geometry import LineString

    from mining_pipeline.core.datasets.run_artifacts import sha256_file
    from mining_pipeline.engine.storage.evidence_manifest import (
        EvidenceExecutionMode,
        EvidenceLifecycleState,
        EvidenceOrigin,
        EvidenceRecord,
        EvidenceRole,
        EvidenceSourceKind,
        ResolvedEvidence,
    )

    config, register, _raw = raw_archive
    ctx = _ctx(config, register)
    Phase00Archive().run(ctx)
    p1 = Phase01DataAudit()
    p1.prepare(ctx)
    p1.run(ctx)

    phase = Phase03GeologySynthesis()
    phase.prepare(ctx)

    pdir = paths.phase_dir(config.output_root, "03")
    human = pdir / "04_Regional_Geology_Mineral_1M200K" / "human_faults.gpkg"
    gdf = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"note": ["fault A"]},
        geometry=[LineString([(400000, 5000000), (401000, 5001000)])],
        crs=f"EPSG:{config.target_epsg}",
    )
    vector_io.write_layer(gdf, human, layer="faults_structures_line")

    phase.run(ctx)
    assert "faults_structures_line" not in phase._ingested_layers
    assert len(vector_io.read_layer(_evidence_gpkg(config), "faults_structures_line")) == 0

    # A fresh run context receives evidence only after the authoritative resolver has validated
    # this binding. The phase consumes the resolved object and never searches the directory.
    phase = Phase03GeologySynthesis()
    phase.prepare(ctx)
    record = EvidenceRecord(
        evidence_id="EV-human-faults",
        source_kind=EvidenceSourceKind.PIPELINE_RUN,
        source_run_id="source-run",
        source_authority_path="run_manifest.json",
        source_authority_sha256="a" * 64,
        artifact_path="phases/03/human_faults.gpkg",
        artifact_sha256=sha256_file(human),
        artifact_size_bytes=human.stat().st_size,
        layer_name="faults_structures_line",
        target_layer_name="faults_structures_line",
        evidence_role=EvidenceRole.STRUCTURE,
        origin=EvidenceOrigin.HUMAN_DIGITIZED,
        lifecycle_state=EvidenceLifecycleState.SEALED_SUPPORT_EVIDENCE,
        eligible_phases=("03",),
        eligible_modes=(EvidenceExecutionMode.SUPPORT_EVIDENCE,),
    )
    ctx.resolved_evidence = (
        ResolvedEvidence(
            manifest_id="b" * 64,
            manifest_sha256="c" * 64,
            catalog_entry_id="d" * 64,
            record=record,
            artifact=human,
        ),
    )
    phase.run(ctx)
    assert "faults_structures_line" in phase._ingested_layers
    gpkg = _evidence_gpkg(config)
    ingested = vector_io.read_layer(gpkg, "faults_structures_line")
    assert len(ingested) == 1
    assert ingested["feature_id"].iloc[0] == "BUD-STR-0001"
    assert ingested["validation_status"].iloc[0] == "Historical only"


def test_phase03_merges_multiple_exact_sources_into_one_canonical_layer(raw_archive):
    """Several valid sources may contribute to one adopted layer without ID collisions."""

    import geopandas as gpd
    from shapely.geometry import Point

    from mining_pipeline.core.datasets.run_artifacts import sha256_file
    from mining_pipeline.engine.storage.evidence_manifest import (
        EvidenceExecutionMode,
        EvidenceLifecycleState,
        EvidenceOrigin,
        EvidenceRecord,
        EvidenceRole,
        EvidenceSourceKind,
        ResolvedEvidence,
    )

    config, register, _raw = raw_archive
    ctx = _ctx(config, register)
    Phase00Archive().run(ctx)
    phase1 = Phase01DataAudit()
    phase1.prepare(ctx)
    phase1.run(ctx)
    phase = Phase03GeologySynthesis()
    phase.prepare(ctx)
    source_root = paths.phase_dir(config.output_root, "03") / "exact-occurrence-sources"
    source_root.mkdir(parents=True, exist_ok=True)
    resolved = []
    for index, manifest_character in enumerate(("b", "c"), start=1):
        artifact = source_root / f"occurrences-{index}.gpkg"
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"feature_id": ["SOURCE-1"], "name": [f"Occurrence {index}"]},
            geometry=[Point(400_000 + index, 5_000_000 + index)],
            crs=f"EPSG:{config.target_epsg}",
        ).to_file(artifact, layer="occurrences", driver="GPKG")
        record = EvidenceRecord(
            evidence_id=f"EV-occurrence-{index}",
            source_kind=EvidenceSourceKind.PIPELINE_RUN,
            source_run_id=f"source-run-{index}",
            source_authority_path="run_manifest.json",
            source_authority_sha256="a" * 64,
            artifact_path=f"phases/03/{artifact.name}",
            artifact_sha256=sha256_file(artifact),
            artifact_size_bytes=artifact.stat().st_size,
            layer_name="occurrences",
            target_layer_name="mineral_occurrences_point",
            evidence_role=EvidenceRole.OCCURRENCE,
            origin=EvidenceOrigin.HUMAN_DIGITIZED,
            lifecycle_state=EvidenceLifecycleState.SEALED_SUPPORT_EVIDENCE,
            eligible_phases=("03",),
            eligible_modes=(EvidenceExecutionMode.SUPPORT_EVIDENCE,),
        )
        resolved.append(
            ResolvedEvidence(
                manifest_id=manifest_character * 64,
                manifest_sha256="d" * 64,
                catalog_entry_id="e" * 64,
                record=record,
                artifact=artifact,
            )
        )
    ctx.resolved_evidence = tuple(resolved)

    phase.run(ctx)

    ingested = vector_io.read_layer(_evidence_gpkg(config), "mineral_occurrences_point")
    assert list(ingested["feature_id"]) == ["BUD-MIN-0001", "BUD-MIN-0002"]
    assert len(set(ingested["source_group"])) == 2
    assert all(len(value) <= 64 for value in ingested["source_group"])
    assert phase._ingested_layers.count("mineral_occurrences_point") == 1


def _resolved_layer(ctx, frame, *, name, target, role, manifest_character):
    from mining_pipeline.core.datasets.run_artifacts import sha256_file
    from mining_pipeline.engine.storage.evidence_manifest import (
        EvidenceExecutionMode,
        EvidenceLifecycleState,
        EvidenceOrigin,
        EvidenceRecord,
        EvidenceSourceKind,
        ResolvedEvidence,
    )

    root = paths.phase_dir(ctx.config.output_root, "03") / "exact-geology-sources"
    root.mkdir(parents=True, exist_ok=True)
    artifact = root / f"{name}.gpkg"
    frame.to_file(artifact, layer="features", driver="GPKG")
    record = EvidenceRecord(
        evidence_id=f"EV-{name}",
        source_kind=EvidenceSourceKind.PIPELINE_RUN,
        source_run_id=f"source-run-{name}",
        source_authority_path="run_manifest.json",
        source_authority_sha256="a" * 64,
        artifact_path=f"phases/03/{artifact.name}",
        artifact_sha256=sha256_file(artifact),
        artifact_size_bytes=artifact.stat().st_size,
        layer_name="features",
        target_layer_name=target,
        evidence_role=role,
        origin=EvidenceOrigin.HUMAN_DIGITIZED,
        lifecycle_state=EvidenceLifecycleState.SEALED_SUPPORT_EVIDENCE,
        eligible_phases=("03",),
        eligible_modes=(EvidenceExecutionMode.SUPPORT_EVIDENCE,),
    )
    return ResolvedEvidence(
        manifest_id=manifest_character * 64,
        manifest_sha256="d" * 64,
        catalog_entry_id="e" * 64,
        record=record,
        artifact=artifact,
    )


def _three_overlapping_fault_sources(config):
    """A and B share fault 2 with conflicting lithology; C repeats fault 1 exactly.

    B lists its duplicate first and C its new fault first, so an ID counter that advances by the
    retained count instead of past the IDs it minted hands C's new fault an ID already in use.
    """

    import geopandas as gpd
    from shapely.geometry import LineString

    def faults(rows):
        return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"lithology": [lith for lith, _ in rows]},
            geometry=[
                LineString([(400_000 + 100 * n, 5_000_000), (400_050 + 100 * n, 5_000_900)])
                for _, n in rows
            ],
            crs=f"EPSG:{config.target_epsg}",
        )

    return {
        "A": faults([("granite contact", 1), ("sheared siltstone", 2)]),
        "B": faults([("brecciated quartzite", 2), ("chloritic schist", 3)]),
        "C": faults([("andesite dyke", 5), ("granite contact", 1)]),
    }


def _run_with_sources(raw_archive, order):
    import dataclasses as _dataclasses

    from mining_pipeline.engine.storage.evidence_manifest import EvidenceRole

    config, register, _raw = raw_archive
    config = config.model_copy(
        update={"project": config.project.model_copy(update={"slug": "testarea"})}
    )
    ctx = _ctx(config, register)
    Phase00Archive().run(ctx)
    phase1 = Phase01DataAudit()
    phase1.prepare(ctx)
    phase1.run(ctx)
    phase = Phase03GeologySynthesis()
    phase.prepare(ctx)
    sources = _three_overlapping_fault_sources(config)
    ctx.resolved_evidence = tuple(
        _resolved_layer(
            ctx,
            sources[name],
            name=name,
            target="faults_structures_line",
            role=EvidenceRole.STRUCTURE,
            manifest_character="bcd"[index],
        )
        for index, name in enumerate(order)
    )
    del _dataclasses
    phase.run(ctx)
    return config, _evidence_gpkg(config)


@pytest.mark.parametrize("order", [("A", "B", "C"), ("C", "B", "A")])
def test_phase03_feature_ids_and_attribute_rows_join_whatever_the_source_order(raw_archive, order):
    """GEOL-01: IDs are minted after reconciliation, per area, and the sidecar joins on them."""

    from mining_pipeline.core.spatial import vector_io
    from mining_pipeline.phases.phase03_geology_synthesis import SOURCE_ATTRIBUTE_LAYER

    config, gpkg = _run_with_sources(raw_archive, order)
    code = config.project.data_prefix_code
    keys = set()
    for layer, _geometry, _prefix in EVIDENCE_LAYERS:
        frame = vector_io.read_layer(gpkg, layer)
        ids = frame["feature_id"].fillna("").astype(str)
        assert (ids.str.strip() != "").all(), f"{layer} has features without an ID"
        assert not ids.duplicated().any(), f"{layer} repeats an ID: {sorted(ids)}"
        assert all(value.startswith(f"{code}-") for value in ids), f"{layer}: {sorted(ids)}"
        keys.update((layer, value) for value in ids)
    faults = vector_io.read_layer(gpkg, "faults_structures_line")
    assert len(faults) == 4  # faults 1, 2, 3, 5: the two repeats collapse onto the first copy
    sidecar = vector_io.read_layer(gpkg, SOURCE_ATTRIBUTE_LAYER)
    for row in sidecar.to_dict("records"):
        assert (row["evidence_layer"], row["feature_id"]) in keys, row
    # Every source's attributes survive, each joined to the one retained fault it describes:
    # fault 2 carries both conflicting lithologies; identical fault 1 descriptions retain
    # their separate source attribution while sharing the one reconciled feature.
    by_geometry = dict(zip(faults["feature_id"], faults.geometry.to_wkt(), strict=True))
    described = sorted(
        (by_geometry[row["feature_id"]], row["lithology"])
        for row in sidecar[sidecar["evidence_layer"] == "faults_structures_line"].to_dict("records")
    )
    assert [lith for _wkt, lith in described].count("granite contact") == 2
    assert len(described) == 6
    granite = sidecar[sidecar["lithology"] == "granite contact"]
    assert set(granite["source_raw_filename"]) == {"A.gpkg", "C.gpkg"}
    assert granite["feature_id"].nunique() == 1
    wkt_of_fault_2 = next(wkt for wkt, lith in described if lith == "sheared siltstone")
    assert (wkt_of_fault_2, "brecciated quartzite") in described
    assert set(sidecar["source_raw_filename"]) >= {f"{name}.gpkg" for name in order}


def test_phase03_never_discovers_nearby_unregistered_evidence(raw_archive):
    """Rich-looking evidence is not discovered or normalized because of file proximity."""

    import geopandas as gpd
    from shapely.geometry import LineString, MultiLineString

    config, register, _raw = raw_archive
    ctx = _ctx(config, register)
    Phase00Archive().run(ctx)
    phase1 = Phase01DataAudit()
    phase1.prepare(ctx)
    phase1.run(ctx)
    phase = Phase03GeologySynthesis()
    phase.prepare(ctx)
    source = paths.phase_dir(config.output_root, "03") / "01_Input_Working_Copy"
    source.mkdir(parents=True, exist_ok=True)
    tagged = source / "unregistered-evidence.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "feature_id": ["BUD-STR-ACCEPTED"],
            "source_label": ["unregistered nearby file"],
            "geometry": [MultiLineString([LineString([(500000, 5200000), (500100, 5200100)])])],
        },
        crs=f"EPSG:{config.target_epsg}",
    ).to_file(tagged, layer="faults_structures_line", driver="GPKG")

    phase.run(ctx)
    evidence = vector_io.read_layer(_evidence_gpkg(config), "faults_structures_line")
    assert len(evidence) == 0
    assert not phase._ingested_layers


def test_phase03_records_standalone_alteration_and_geochemical_evidence(raw_archive):
    from mining_pipeline.core.datasets.run_artifacts import sha256_file
    from mining_pipeline.engine.storage.evidence_manifest import (
        EvidenceExecutionMode,
        EvidenceLifecycleState,
        EvidenceOrigin,
        EvidenceRecord,
        EvidenceRole,
        EvidenceSourceKind,
        ResolvedEvidence,
    )

    config, register, _raw = raw_archive
    ctx = _ctx(config, register)
    Phase00Archive().run(ctx)
    phase1 = Phase01DataAudit()
    phase1.prepare(ctx)
    phase1.run(ctx)
    source_root = paths.phase_dir(config.output_root, "03") / "standalone"
    source_root.mkdir(parents=True, exist_ok=True)
    definitions = (
        ("EV-alteration", EvidenceRole.ALTERATION_SUPPORT),
        ("EV-geochemistry", EvidenceRole.GEOCHEMICAL_ANOMALY),
    )
    resolved = []
    for evidence_id, role in definitions:
        artifact = source_root / f"{evidence_id}.gpkg"
        artifact.write_bytes(evidence_id.encode("ascii"))
        record = EvidenceRecord(
            evidence_id=evidence_id,
            source_kind=EvidenceSourceKind.PIPELINE_RUN,
            source_run_id="phase02-source-run",
            source_authority_path="run_manifest.json",
            source_authority_sha256="a" * 64,
            artifact_path=f"phases/02/{artifact.name}",
            artifact_sha256=sha256_file(artifact),
            artifact_size_bytes=artifact.stat().st_size,
            layer_name=role.value,
            target_layer_name=None,
            evidence_role=role,
            origin=EvidenceOrigin.DETERMINISTIC_PIPELINE,
            lifecycle_state=EvidenceLifecycleState.SEALED_SUPPORT_EVIDENCE,
            eligible_phases=("03",),
            eligible_modes=(EvidenceExecutionMode.SUPPORT_EVIDENCE,),
        )
        resolved.append(
            ResolvedEvidence(
                manifest_id=("b" if role is EvidenceRole.ALTERATION_SUPPORT else "c") * 64,
                manifest_sha256="d" * 64,
                catalog_entry_id="e" * 64,
                record=record,
                artifact=artifact,
            )
        )
    ctx.resolved_evidence = tuple(resolved)
    phase = Phase03GeologySynthesis()
    phase.prepare(ctx)
    phase.run(ctx)

    assert phase._selected_role_counts[EvidenceRole.ALTERATION_SUPPORT] == 1
    assert phase._selected_role_counts[EvidenceRole.GEOCHEMICAL_ANOMALY] == 1
    assert len(phase._standalone_evidence) == 2
    assert not any(row["gap_id"] in {"P3-GAP-001", "P3-GAP-002"} for row in phase._data_gap_rows())
    support_path = next(
        (paths.phase_dir(config.output_root, "03") / "11_Evidence_Scoring_and_DataGap").glob(
            "*Selected_Support_Evidence_Availability*.xlsx"
        )
    )
    sheet = openpyxl.load_workbook(support_path, read_only=True).active
    assert sheet is not None and sheet.max_row == 3


def test_phase03_detects_evidence_mutation_during_layer_read(raw_archive, monkeypatch):
    """The post-read seal check must catch a deterministic mutation in the consumption window."""

    import geopandas as gpd
    from shapely.geometry import LineString

    from mining_pipeline.core.datasets.run_artifacts import sha256_file
    from mining_pipeline.engine.storage.evidence_manifest import (
        EvidenceExecutionMode,
        EvidenceLifecycleState,
        EvidenceManifestError,
        EvidenceOrigin,
        EvidenceRecord,
        EvidenceRole,
        EvidenceSourceKind,
        ResolvedEvidence,
    )

    config, register, _raw = raw_archive
    ctx = _ctx(config, register)
    Phase00Archive().run(ctx)
    phase1 = Phase01DataAudit()
    phase1.prepare(ctx)
    phase1.run(ctx)
    phase = Phase03GeologySynthesis()
    phase.prepare(ctx)
    human = paths.phase_dir(config.output_root, "03") / "mutation-window.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"note": ["fault"]},
        geometry=[LineString([(400000, 5000000), (401000, 5001000)])],
        crs=f"EPSG:{config.target_epsg}",
    ).to_file(human, layer="faults_structures_line", driver="GPKG")
    record = EvidenceRecord(
        evidence_id="EV-mutation-window",
        source_kind=EvidenceSourceKind.PIPELINE_RUN,
        source_run_id="source-run",
        source_authority_path="run_manifest.json",
        source_authority_sha256="a" * 64,
        artifact_path="phases/03/mutation-window.gpkg",
        artifact_sha256=sha256_file(human),
        artifact_size_bytes=human.stat().st_size,
        layer_name="faults_structures_line",
        target_layer_name="faults_structures_line",
        evidence_role=EvidenceRole.STRUCTURE,
        origin=EvidenceOrigin.HUMAN_DIGITIZED,
        lifecycle_state=EvidenceLifecycleState.SEALED_SUPPORT_EVIDENCE,
        eligible_phases=("03",),
        eligible_modes=(EvidenceExecutionMode.SUPPORT_EVIDENCE,),
    )
    ctx.resolved_evidence = (
        ResolvedEvidence(
            manifest_id="b" * 64,
            manifest_sha256="c" * 64,
            catalog_entry_id="d" * 64,
            record=record,
            artifact=human,
        ),
    )
    original_read = vector_io.read_layer

    def read_then_mutate(path, layer):
        result = original_read(path, layer)
        if path == human and layer == "faults_structures_line":
            with human.open("ab") as stream:
                stream.write(b"mutated-after-read")
        return result

    monkeypatch.setattr(vector_io, "read_layer", read_then_mutate)

    with pytest.raises(EvidenceManifestError, match="changed while in use"):
        phase.run(ctx)


def test_phase03_pending_human_evidence_blocks_master_handoff(raw_archive):
    config, register, _raw = raw_archive
    ctx, phase, _result = _run_real(config, register)
    report = phase.qaqc(ctx)
    items = [i.item for i in report.items]
    assert any("Master GIS" in i for i in items)
    assert any("coordinate ingest provenance" in i for i in items)
    assert any("CMCS/MRPAM 5/10/20/25 km buffer" in i for i in items)
    assert any("Preliminary Deposit Model and score-matrix templates emitted" in i for i in items)
    assert any("Geology-scan georeferencing acceptance evidence complete" in i for i in items)
    assert any(
        "Licence-boundary identity, CRS and topology acceptance complete" in i for i in items
    )
    assert any("Historical only" in i for i in items)
    assert any("preliminary support-evidence schema/package emitted" in i for i in items)
    assert not any("ready for Phase 4" in i for i in items)
    schema_item = next(
        item for item in report.items if "preliminary support-evidence schema/package" in item.item
    )
    assert "not evidence completeness or scientific approval" in schema_item.note
    reviewed_item = next(
        item
        for item in report.items
        if "Human-digitized geology/structure/occurrence layers ingested" in item.item
    )
    assert "evidence catalog" in reviewed_item.note
    assert "manifest selected" in reviewed_item.note
    assert "re-run after QGIS digitizing" not in reviewed_item.note
    assert not report.has_failures

    decision = phase.gate(report, ctx)
    assert decision.status is GateStatus.BLOCKED, decision.reason
    assert "PENDING human completion" in decision.reason
    assert not decision.can_advance

    override_ctx = RunContext(
        config=config,
        register=register,
        run_id="test03-override",
        override=True,
    )
    overridden = phase.gate(report, override_ctx)
    assert overridden.status is GateStatus.BLOCKED
    assert not overridden.overridden

    report.add("Synthetic scientific handoff failure", "must fail", decision=Decision.FAIL)
    failed_with_override = phase.gate(report, override_ctx)
    assert failed_with_override.status is GateStatus.BLOCKED
    assert not failed_with_override.overridden


def test_phase03_human_layer_reprojected_from_4326(raw_archive):
    """A human layer supplied in EPSG:4326 is reprojected to the target CRS on ingest (invariant #4)."""
    import geopandas as gpd
    from shapely.geometry import LineString

    from mining_pipeline.core.datasets.run_artifacts import sha256_file
    from mining_pipeline.engine.storage.evidence_manifest import (
        EvidenceExecutionMode,
        EvidenceLifecycleState,
        EvidenceOrigin,
        EvidenceRecord,
        EvidenceRole,
        EvidenceSourceKind,
        ResolvedEvidence,
    )

    config, register, _raw = raw_archive
    ctx = _ctx(config, register)
    Phase00Archive().run(ctx)
    p1 = Phase01DataAudit()
    p1.prepare(ctx)
    p1.run(ctx)

    phase = Phase03GeologySynthesis()
    phase.prepare(ctx)
    pdir = paths.phase_dir(config.output_root, "03")
    human = pdir / "05_Local_Geology_Occurrence_1M50K" / "human_faults_4326.gpkg"
    gdf = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"note": ["fault B"]},
        geometry=[LineString([(96.50, 45.50), (96.52, 45.52)])],
        crs="EPSG:4326",
    )
    vector_io.write_layer(gdf, human, layer="faults_structures_line")

    record = EvidenceRecord(
        evidence_id="EV-human-faults-4326",
        source_kind=EvidenceSourceKind.PIPELINE_RUN,
        source_run_id="source-run",
        source_authority_path="run_manifest.json",
        source_authority_sha256="a" * 64,
        artifact_path="phases/03/human_faults_4326.gpkg",
        artifact_sha256=sha256_file(human),
        artifact_size_bytes=human.stat().st_size,
        layer_name="faults_structures_line",
        target_layer_name="faults_structures_line",
        evidence_role=EvidenceRole.STRUCTURE,
        origin=EvidenceOrigin.HUMAN_DIGITIZED,
        lifecycle_state=EvidenceLifecycleState.SEALED_SUPPORT_EVIDENCE,
        eligible_phases=("03",),
        eligible_modes=(EvidenceExecutionMode.SUPPORT_EVIDENCE,),
    )
    ctx.resolved_evidence = (
        ResolvedEvidence(
            manifest_id="b" * 64,
            manifest_sha256="c" * 64,
            catalog_entry_id="d" * 64,
            record=record,
            artifact=human,
        ),
    )

    phase.run(ctx)
    gpkg = _evidence_gpkg(config)
    ingested = vector_io.read_layer(gpkg, "faults_structures_line")
    assert len(ingested) == 1
    assert ingested.crs is not None and ingested.crs.to_epsg() == config.target_epsg
    # coordinates are now metre-scale UTM eastings, not lon/lat degrees
    coords = ingested.geometry.get_coordinates()
    assert not coords.empty and (coords["x"].abs() > 1000).all()


def test_phase03_crsless_human_layer_fails_closed(raw_archive):
    """Directory proximity cannot turn a CRS-less geometry into target-CRS evidence."""

    import geopandas as gpd
    from shapely.geometry import LineString

    config, register, _raw = raw_archive
    phase = Phase03GeologySynthesis()
    gdf = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"note": ["ambiguous fault"]},
        geometry=[LineString([(400000, 5000000), (401000, 5001000)])],
    )

    with pytest.raises(ValueError, match="has no CRS; explicit source CRS is required"):
        phase._prepare_evidence_gdf(
            gdf,
            "faults_structures_line",
            target_epsg=config.target_epsg,
        )


def test_phase03_xlsx_ingest_utm_easting_northing(raw_archive):
    """A #68 workbook in UTM easting/northing (metre-scale) is NOT mislabeled as lon/lat -> no (inf, inf)."""
    import openpyxl as pyxl

    config, register, _raw = raw_archive
    ctx = _ctx(config, register)
    Phase00Archive().run(ctx)
    p1 = Phase01DataAudit()
    p1.prepare(ctx)
    p1.run(ctx)

    rec = ctx.record_by_no(68)
    wc = paths.phase_dir(config.output_root, "00") / rec.evidence_group / rec.filename
    wc.parent.mkdir(parents=True, exist_ok=True)
    wb = pyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["name", "commodity", "easting", "northing"])
    ws.append(["OccU", "Au", 305000.0, 5040000.0])
    ws.append(["OccV", "Cu", 310000.0, 5042000.0])
    wb.save(wc)

    phase = Phase03GeologySynthesis()
    phase.prepare(ctx)
    phase.run(ctx)
    assert phase._mineralized_points == 2

    gpkg = _evidence_gpkg(config)
    gdf = vector_io.read_layer(gpkg, "mineralized_points_point")
    assert len(gdf) == 2
    assert gdf.crs is not None and gdf.crs.to_epsg() == config.target_epsg
    coords = gdf.geometry.get_coordinates()
    assert (coords["x"].abs() < 1e7).all() and (
        coords["y"].abs() < 1e7
    ).all()  # finite, not (inf, inf)

    pdir = paths.phase_dir(config.output_root, "03")
    coord_log = next(
        (pdir / "07_Occurrence_Register_and_Coordinate_QAQC").glob(
            "*Occurrence_Coordinate_QAQC_Log*.xlsx"
        )
    )
    coord_sheet = openpyxl.load_workbook(coord_log).active
    assert coord_sheet is not None
    coord_rows = list(coord_sheet.iter_rows(values_only=True))
    coord_header, coord_data = coord_rows[0], coord_rows[1:]
    crs_values = {str(row[coord_header.index("detected_crs")]) for row in coord_data}
    assert crs_values == {
        "projected coordinates; configured source CRS EPSG:32647; no reprojection"
    }
    assert not any("WGS84" in value for value in crs_values)


def test_projected_xlsx_requires_an_explicit_crs(tmp_path):
    import openpyxl as pyxl

    workbook = tmp_path / "projected.xlsx"
    wb = pyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["easting", "northing"])
    ws.append([305000.0, 5040000.0])
    wb.save(workbook)

    with pytest.raises(ValueError, match="require an explicit projected_epsg"):
        vector_io.xlsx_points_with_provenance(workbook)


def test_xlsx_mixed_coordinate_modes_fail_closed(tmp_path):
    import openpyxl as pyxl

    workbook = tmp_path / "mixed.xlsx"
    wb = pyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["x", "y"])
    ws.append([96.5, 45.5])
    ws.append([305000.0, 5040000.0])
    wb.save(workbook)

    with pytest.raises(ValueError, match="mixes geographic and projected"):
        vector_io.xlsx_points_with_provenance(workbook, projected_epsg=32647)


def test_phase03_license_boundary_populated(raw_archive):
    """The evidence GPKG's license_boundary layer is populated from the Phase 01 boundary."""
    config, register, _raw = raw_archive
    _ctx_, phase, _result = _run_real(config, register)
    gpkg = _evidence_gpkg(config)
    boundary = vector_io.read_layer(gpkg, "license_boundary")
    assert len(boundary) >= 1
    assert boundary.crs is not None and boundary.crs.to_epsg() == config.target_epsg


def test_phase03_input_numbers():
    phase = Phase03GeologySynthesis()
    assert phase.input_numbers == [*range(1, 9), *range(53, 73)]
    assert 8 in phase.input_numbers


def test_source_attributes_survive_the_fixed_evidence_schema(tmp_path):
    """Lithology must be relocated, not discarded.

    The 14-column evidence schema is a shared contract, so a geology polygon's ``unit_code``,
    ``Lithology`` and ``age`` are projected away when it is conformed. Dropping them loses the
    only record of what rock a feature is, so they travel beside the geometry in a companion
    table keyed by ``feature_id``.
    """

    import geopandas as gpd
    from shapely.geometry import box

    from mining_pipeline.core.spatial import vector_io
    from mining_pipeline.phases.phase03_geology_synthesis import (
        SOURCE_ATTRIBUTE_LAYER,
        Phase03GeologySynthesis,
    )

    phase = Phase03GeologySynthesis()
    source = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "unit_code": ["Q1-2", "J2"],
            "Lithology": ["sandstone, siltstone", "biotite granite"],
            "age": ["Quaternary", "Jurassic"],
            "index": ["Q1-2", "J2"],
            # Authoring-GIS bookkeeping: carried by the source, about the record not the ground.
            "OBJECTID": [1, 2],
            "SHAPE_Area": [231.96, 395.65],
            "geometry": [box(0, 0, 1, 1), box(2, 2, 3, 3)],
        },
        geometry="geometry",
        crs="EPSG:32647",
    )

    path = tmp_path / "evidence.gpkg"
    prepared, _repeated = phase._admit(
        path,
        "geology_units_50k_polygon",
        phase._prepare_evidence_gdf(
            source,
            "geology_units_50k_polygon",
            target_epsg=32647,
            evidence_type="geology",
            filename="Geology.shp",
        ),
    )

    # The geometry layer keeps its fixed schema.
    assert "Lithology" not in prepared.columns
    assert "unit_code" not in prepared.columns
    assert list(prepared["feature_id"]) == ["BUD-GEO50-0001", "BUD-GEO50-0002"]

    assert phase._write_source_attributes(path) == SOURCE_ATTRIBUTE_LAYER

    kept = vector_io.read_layer(path, SOURCE_ATTRIBUTE_LAYER)
    assert len(kept) == 2
    assert set(kept["feature_id"]) == set(prepared["feature_id"])
    assert set(kept["evidence_layer"]) == {"geology_units_50k_polygon"}
    assert set(kept["source_raw_filename"]) == {"Geology.shp"}
    by_id = {row["feature_id"]: row for _, row in kept.iterrows()}
    first = by_id[prepared["feature_id"].iloc[0]]
    assert first["lithology"] == "sandstone, siltstone"
    assert first["unit_code"] == "Q1-2"
    assert first["age"] == "Quaternary"
    # Bookkeeping the authoring GIS wrote about itself is the only thing dropped.
    assert "objectid" not in kept.columns
    assert "shape_area" not in kept.columns


def test_a_missing_source_value_is_left_empty_not_written_as_text():
    """Real Khetsuu Khutul and Zuun attribute rows carried 2,840 and 1,612 values reading "nan"."""

    import geopandas as gpd
    import pandas as pd
    from shapely.geometry import box

    from mining_pipeline.core.geology.evidence_ledger import source_attributes

    source = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "Lithology": ["granite", None],
            "thickness_m": [1.5, float("nan")],
            "samples": pd.array([3, None], dtype="Int64"),
            "geometry": [box(0, 0, 1, 1), box(2, 2, 3, 3)],
        },
        geometry="geometry",
        crs="EPSG:32647",
    )
    first, second = source_attributes(source, (), ())
    assert first == {"lithology": "granite", "thickness_m": "1.5", "samples": "3"}
    assert second == {"lithology": "", "thickness_m": "", "samples": ""}


def test_phase03_ships_a_grouped_synthesis_project_over_terrain(raw_archive):
    """Phase 03's argument has to be readable, not just archived.

    The phase computes hundreds of features across 17 layers and, before this, handed them over as
    one flat GeoPackage and two PDFs. A geologist assessing which deposit model the evidence
    supports has to see regional metallogeny, 1:50k lithology, structure and occurrences together,
    in that order - so the master project groups them by scale and role rather than by filename.
    """

    from mining_pipeline.products import qgis_project

    config, register, _raw = raw_archive
    _ctx_, _phase, _result = _run_real(config, register)
    pdir = paths.phase_dir(config.output_root, "03")
    qgz = (
        pdir
        / "12_Phase3_QAQC_and_Handover"
        / (f"{config.data_prefix}_Phase3_Geological_Synthesis_Master.qgz")
    )
    assert qgz.is_file(), "Phase 03 master synthesis project not written"

    entries = qgis_project.read_qgz_layers(qgz)
    groups = {entry["group"] for entry in entries}
    assert {
        "00_PROJECT_CONTROL",
        "01_TECTONIC_TERRANE",
        "02_REGIONAL_METALLOGENY",
        "03_REGIONAL_GEOLOGY_200K",
        "04_LOCAL_GEOLOGY_50K",
        "05_MINERAL_OCCURRENCES",
        "06_HISTORICAL_PROSPECTIVITY",
        "07_CMCS_MRPAM_CONTEXT",
    } <= groups

    # Every evidence layer reaches the tree; the licence and the context rings are the frame.
    names = {entry["name"] for entry in entries}
    for layer, _geometry, _prefix in EVIDENCE_LAYERS:
        assert layer in names or f"{layer} - NO FEATURES" in names, layer


def test_phase03_project_declares_its_empty_layers_on_the_map(raw_archive):
    """An unfilled evidence slot is a Phase 03 finding and must read as one.

    A layer that draws nothing looks broken; the data-gap register says otherwise but lives in a
    spreadsheet. Naming the slot on the layer tree puts the gap where the geologist is looking.
    """

    from mining_pipeline.products import qgis_project

    config, register, _raw = raw_archive
    _ctx_, phase, _result = _run_real(config, register)
    pdir = paths.phase_dir(config.output_root, "03")
    qgz = (
        pdir
        / "12_Phase3_QAQC_and_Handover"
        / (f"{config.data_prefix}_Phase3_Geological_Synthesis_Master.qgz")
    )
    names = {entry["name"] for entry in qgis_project.read_qgz_layers(qgz)}
    for layer, count in phase._layer_feature_counts.items():
        expected = layer if count else f"{layer} - NO FEATURES"
        assert expected in names, f"{layer} ({count} features) labelled wrongly"


def test_phase03_data_gap_register_names_each_empty_evidence_layer(raw_archive):
    """A gap hidden behind a populated sibling layer is a gap the geologist never sees.

    The domain-level row treats a domain as covered when any of its layers has features, so the
    empty 1:200,000 units hide behind 162 polygons of 1:50,000 mapping and the empty intrusive
    contacts hide behind 411 dykes. Contact control is a scored deposit-model criterion, so that
    particular silence is expensive.
    """

    import openpyxl

    config, register, _raw = raw_archive
    _ctx_, phase, _result = _run_real(config, register)
    gap_path = (
        paths.phase_dir(config.output_root, "03")
        / "11_Evidence_Scoring_and_DataGap"
        / f"{config.register_prefix}_Phase3_DataGap_and_Validation_Priority_v01.xlsx"
    )
    sheet = openpyxl.load_workbook(gap_path, read_only=True).active
    header = [cell.value for cell in next(sheet.iter_rows())]
    column = header.index("related_input_or_layer")
    reported = {row[column] for row in sheet.iter_rows(min_row=2, values_only=True)}

    empty = {
        layer for layer in phase._EMPTY_LAYER_GAPS if phase._layer_feature_counts.get(layer, 0) == 0
    }
    assert empty, "fixture produced no empty evidence layer to report on"
    assert empty <= reported, f"unreported empty layers: {sorted(empty - reported)}"
    # A layer that did get features must not be reported as a gap.
    for layer, count in phase._layer_feature_counts.items():
        if count:
            assert layer not in reported, f"{layer} has {count} features but is listed as a gap"


def test_phase03_project_only_references_phase_outputs(raw_archive):
    """Every datasource must live under the output root, or the curated results view fails.

    Curation rebases each .qgz with ``require_mapped_sources=True``: a datasource with no curated
    copy raises and takes the whole results view down with it, not just the layer. Phase 01's
    project hit exactly that by pointing at raw working copies. Phase 03's 08_PHASE2_SUPPORT group
    reaches into Phase 02 deliberately, so the boundary worth pinning is the output root - a
    reference to a snapshot or intake directory would be curateable nowhere.
    """

    from mining_pipeline.products import qgis_project

    config, register, _raw = raw_archive
    _ctx_, _phase, _result = _run_real(config, register)
    pdir = paths.phase_dir(config.output_root, "03")
    qgz = (
        pdir
        / "12_Phase3_QAQC_and_Handover"
        / f"{config.data_prefix}_Phase3_Geological_Synthesis_Master.qgz"
    )
    output_root = config.output_root.resolve()
    for entry in qgis_project.read_qgz_layers(qgz):
        datasource = entry["datasource"].partition("|")[0]
        assert datasource, f"{entry['name']} has an empty datasource"
        resolved = (qgz.parent / datasource).resolve()
        assert resolved.is_file(), f"{entry['name']} points at a missing file: {resolved}"
        assert output_root in resolved.parents, (
            f"{entry['name']} references {resolved}, outside the output root - "
            "curation has no copy of it and the whole results view would fail"
        )
