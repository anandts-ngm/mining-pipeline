"""Phase 04 (Preliminary Prospect Delineation & Ranking) tests against synthetic fixtures.

Phase 04 consumes Phase 03's evidence GPKG (for the scoring grid), so the real-run helper chains
Phase 00 → 01 → 03 → 04. On the bare synthetic archive most evidence layers are empty, so the grid
scores ~0 and no candidate reaches the threshold — that path is exercised too. The delineation test
writes a real #68 workbook (so Phase 03 ingests points) and injects a geology contact + fault near
those points so cells there score (geology-contact 20 + structure 15 + geochem 15) and prospects form.
"""

from __future__ import annotations

import openpyxl
import pytest

from mining_pipeline.core.datasets import paths
from mining_pipeline.core.datasets.run_artifacts import sha256_file
from mining_pipeline.core.gates import GateStatus
from mining_pipeline.core.qaqc import Decision
from mining_pipeline.core.spatial import vector_io
from mining_pipeline.engine.storage.evidence_manifest import (
    EvidenceExecutionMode,
    EvidenceLifecycleState,
    EvidenceOrigin,
    EvidenceRecord,
    EvidenceRole,
    EvidenceSourceKind,
    ResolvedEvidence,
)
from mining_pipeline.phases.base import RunContext
from mining_pipeline.phases.phase00_archive import Phase00Archive
from mining_pipeline.phases.phase01_data_audit import Phase01DataAudit
from mining_pipeline.phases.phase03_geology_synthesis import (
    EVIDENCE_FIELDS,
    Phase03GeologySynthesis,
)
from mining_pipeline.phases.phase04_prospect_ranking import (
    ACCESS_NEAR_M,
    GRID_CELL_M,
    OCCURRENCE_NEAR_M,
    PHASE04_DESKTOP_MATRIX_LABEL,
    PROSPECT_CRITERIA,
    PROSPECT_VALIDATION,
    SCORE_THRESHOLD,
    Phase04ProspectRanking,
    classify,
)
from mining_pipeline.products import prospect_maps


def _ctx(config, register, *, dry_run=False):
    return RunContext(config=config, register=register, run_id="test04", dry_run=dry_run)


def _p04_dir(config):
    return paths.phase_dir(config.output_root, "04")


def _run_to_03(ctx):
    Phase00Archive().run(ctx)
    p1 = Phase01DataAudit()
    p1.prepare(ctx)
    p1.run(ctx)


def _evidence_gpkg_03(config):
    p03 = paths.phase_dir(config.output_root, "03") / "09_Geological_Evidence_Layers_GPKG"
    return next(p03.glob("*Geological_Evidence*.gpkg"))


def test_phase04_qgis_layer_probe_skips_aspatial_tables(tmp_path):
    import pandas as pd

    package = tmp_path / "overlay.gpkg"
    vector_io.write_attribute_table(
        pd.DataFrame([{"element": "Au", "threshold_ppm": 0.003}]),
        package,
        layer="geochemical_grid_source_register",
    )

    assert (
        Phase04ProspectRanking._layer_geometry(package, "geochemical_grid_source_register") is None
    )


def test_phase04_display_copy_is_licence_clipped_rgb_cog(tmp_path):
    import numpy as np
    import rasterio
    from rasterio.coords import BoundingBox
    from rasterio.transform import from_origin
    from shapely.geometry import box

    source = tmp_path / "Sentinel2_Geology_RGB.tif"
    with rasterio.open(
        source,
        "w",
        driver="GTiff",
        width=20,
        height=20,
        count=3,
        dtype="float32",
        crs="EPSG:32647",
        transform=from_origin(300000, 5100000, 10, 10),
        nodata=-9999.0,
    ) as target:
        target.write(np.ones((3, 20, 20), dtype="float32"))

    phase = Phase04ProspectRanking()
    phase._boundary_geometries = (box(300040, 5099860, 300140, 5099960),)
    destination = tmp_path / "clipped.tif"
    assert (
        phase._write_licence_clipped_raster(source, destination, target_epsg=32647) == destination
    )
    with rasterio.open(destination) as clipped:
        assert tuple(item.name for item in clipped.colorinterp) == ("red", "green", "blue")
        assert clipped.bounds == BoundingBox(300040, 5099860, 300140, 5099960)


def _write_68(ctx, config):
    """Overwrite the #68 working copy with a real workbook of 2 points inside the AOI."""
    import openpyxl as pyxl

    rec = ctx.record_by_no(68)
    wc = paths.phase_dir(config.output_root, "00") / rec.evidence_group / rec.filename
    wc.parent.mkdir(parents=True, exist_ok=True)
    wb = pyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["name", "commodity", "lon", "lat"])
    ws.append(["OccA", "Au", 96.50, 45.50])
    ws.append(["OccB", "Cu", 96.52, 45.51])
    wb.save(wc)


def _inject_evidence(config):
    """Append a geology contact + a fault near the ingested #68 points so cells there score
    geology(20, contact-proximity) + occurrence(15) + structure(10) = C-class prospects."""
    import geopandas as gpd
    from shapely.geometry import LineString, MultiLineString, MultiPolygon

    gpkg = _evidence_gpkg_03(config)
    pts = vector_io.read_layer(gpkg, "mineralized_points_point")
    reps = [g.representative_point() for g in pts.geometry]
    coords = [(p.x, p.y) for p in reps]
    epsg = config.target_epsg

    def _row(fid):
        r = dict.fromkeys(EVIDENCE_FIELDS, "")
        r["feature_id"] = fid
        r["validation_status"] = "Historical only"
        return r

    # geology polygon whose contact (boundary) sits within a grid cell of each point
    poly = pts.geometry.union_all().buffer(150)
    geol = poly if poly.geom_type == "MultiPolygon" else MultiPolygon([poly])
    gg = gpd.GeoDataFrame([_row("BUD-GEO50-0001")], geometry=[geol], crs=f"EPSG:{epsg}")  # ty: ignore[no-matching-overload]
    vector_io.write_layer(
        gg.reindex(columns=[*EVIDENCE_FIELDS, "geometry"]),
        gpkg,
        layer="geology_units_50k_polygon",
        mode="a",
    )
    # a fault through the points
    line = (
        LineString(coords)
        if len(coords) >= 2
        else LineString([coords[0], (coords[0][0] + 300, coords[0][1])])
    )
    fg = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [_row("BUD-STR-0001")], geometry=[MultiLineString([line])], crs=f"EPSG:{epsg}"
    )
    vector_io.write_layer(
        fg.reindex(columns=[*EVIDENCE_FIELDS, "geometry"]),
        gpkg,
        layer="faults_structures_line",
        mode="a",
    )


def _inject_attribute_evidence(ctx, config):
    """Select exact alteration and geochemistry layers through resolved manifest records."""
    import geopandas as gpd

    p03in = _evidence_gpkg_03(config).parent.parent / "01_Input_Working_Copy"
    p03in.mkdir(parents=True, exist_ok=True)
    pts = vector_io.read_layer(_evidence_gpkg_03(config), "mineralized_points_point")
    cover = pts.geometry.union_all().buffer(400)
    epsg = config.target_epsg
    alteration = p03in / "human_aster_alteration.gpkg"
    geochem = p03in / "human_geochem_anomaly.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"alt_type": ["advanced_argillic"], "geometry": [cover]}, crs=f"EPSG:{epsg}"
    ).to_file(alteration, layer="aster_alteration_zones", driver="GPKG")
    gpd.GeoDataFrame({"main_element": ["Cu,Mo"], "geometry": [cover]}, crs=f"EPSG:{epsg}").to_file(  # ty: ignore[no-matching-overload]
        geochem, layer="geochem_anomaly_polygons", driver="GPKG"
    )

    def _resolved(path, layer, role, suffix):
        record = EvidenceRecord(
            evidence_id=f"EV-attribute-{suffix}",
            source_kind=EvidenceSourceKind.PIPELINE_RUN,
            source_run_id="attribute-run",
            source_authority_path="run_manifest.json",
            source_authority_sha256="a" * 64,
            artifact_path=f"phases/03/{path.name}",
            artifact_sha256=sha256_file(path),
            artifact_size_bytes=path.stat().st_size,
            layer_name=layer,
            evidence_role=role,
            origin=EvidenceOrigin.HUMAN_DIGITIZED,
            lifecycle_state=EvidenceLifecycleState.SEALED_SUPPORT_EVIDENCE,
            eligible_phases=("04",),
            eligible_modes=(EvidenceExecutionMode.LEGACY_COMPARATOR,),
        )
        return ResolvedEvidence(
            manifest_id=("b" if suffix == "alteration" else "c") * 64,
            manifest_sha256=("d" if suffix == "alteration" else "e") * 64,
            catalog_entry_id=("f" if suffix == "alteration" else "0") * 64,
            record=record,
            artifact=path,
        )

    ctx.resolved_evidence = (
        _resolved(
            alteration,
            "aster_alteration_zones",
            EvidenceRole.ALTERATION_SUPPORT,
            "alteration",
        ),
        _resolved(
            geochem,
            "geochem_anomaly_polygons",
            EvidenceRole.GEOCHEMICAL_ANOMALY,
            "geochem",
        ),
    )


# --------------------------------------------------------------------------- #
# unit: class bands + grid helpers
# --------------------------------------------------------------------------- #


def test_classify_bands():
    assert classify(75) == "A" and classify(74) == "B"
    assert classify(55) == "B" and classify(54) == "C"
    assert classify(35) == "C" and classify(34) == "D"
    assert classify(0) == "D"


def test_prospect_criteria_sum_100():
    assert PROSPECT_CRITERIA == [
        ("geology", 20, True),
        ("occurrence", 15, True),
        ("geochem", 20, True),
        ("rs", 15, False),
        ("structure", 10, True),
        ("model_fit", 10, False),
        ("access", 5, False),
        ("confidence", 5, True),
    ]
    assert sum(w for _k, w, _a in PROSPECT_CRITERIA) == 100
    assert (GRID_CELL_M, SCORE_THRESHOLD, OCCURRENCE_NEAR_M, ACCESS_NEAR_M) == (
        250.0,
        35,
        750.0,
        1500.0,
    )


def test_make_grid_and_dissolve(project):
    import geopandas as gpd
    from shapely.geometry import box

    aoi = gpd.GeoDataFrame({"geometry": [box(0, 0, 1000, 1000)]}, crs="EPSG:32647")  # ty: ignore[no-matching-overload]
    cells = vector_io.make_grid(aoi, 250, 32647)
    assert len(cells) == 16  # 4x4
    assert "grid_id" in cells.columns
    merged = vector_io.dissolve_adjacent(cells)
    assert len(merged) == 1  # all contiguous -> one cluster
    assert "cluster_id" in merged.columns


def test_phase04_refuses_unbound_03a_workbook(project):
    config, register, _tmp = project
    ctx = _ctx(config, register)
    matrix = (
        ctx.phase_dir("03")
        / "10_Preliminary_Deposit_Model_03A"
        / "deposit_model_candidate_score_matrix.xlsx"
    )
    matrix.parent.mkdir(parents=True)
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(["criterion", "max_points", "porphyry"])
    sheet.append(["Total", 100, 95])
    workbook.save(matrix)
    phase = Phase04ProspectRanking()

    phase._load_model_fit(ctx)

    assert phase._model_fit["available"] is False
    assert any("filename does not establish" in note for note in phase._notes)


def test_phase04_fails_loudly_on_an_unreadable_evidence_layer(project, monkeypatch):
    config, register, _tmp = project
    phase = Phase04ProspectRanking()
    gpkg = config.output_root / "evidence.gpkg"
    gpkg.parent.mkdir(parents=True, exist_ok=True)
    gpkg.write_bytes(b"synthetic")
    monkeypatch.setattr(vector_io, "list_gpkg_layers", lambda _path: ["broken_layer"])
    monkeypatch.setattr(
        vector_io,
        "read_layer",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("synthetic read failure")),
    )

    with pytest.raises(RuntimeError, match="broken_layer.*cannot be read"):
        phase._load_evidence(gpkg)


# --------------------------------------------------------------------------- #
# dry-run
# --------------------------------------------------------------------------- #


def test_phase04_scaffolds_five_folders(project):
    config, register, _tmp = project
    ctx = _ctx(config, register, dry_run=True)
    phase = Phase04ProspectRanking()
    phase.prepare(ctx)
    pdir = _p04_dir(config)
    subs = phase.custom_subfolders
    assert subs is not None and len(subs) == 5
    for sub in subs:
        assert (pdir / sub).is_dir(), f"missing folder {sub}"


def test_phase04_dry_run_templates(project):
    config, register, _tmp = project
    ctx = _ctx(config, register, dry_run=True)
    phase = Phase04ProspectRanking()
    phase.prepare(ctx)
    result = phase.run(ctx)
    assert result.status == "dry-run"
    pdir = _p04_dir(config)
    assert list((pdir / "03_Scoring_Matrix").glob("*Prospect_Ranking_Table*.xlsx"))
    assert list((pdir / "05_A_B_C_D_Field_Priority").glob("*Go_NoGo_Desktop_Decision_Matrix*.xlsx"))
    assert list((pdir / "04_Confidence_DataGap_NextAction").glob("*DataGap_and_NextAction*.xlsx"))
    assert list((pdir / "02_Prospect_Polygon_Delineation").glob("*Prospect_Polygons*.gpkg"))
    assert list((pdir / "05_A_B_C_D_Field_Priority").glob("*Method_Note.md"))
    ranking_map = next(
        (pdir / "05_A_B_C_D_Field_Priority").glob("*Preliminary_Prospect_Ranking_Map.pdf")
    )
    assert ranking_map.read_bytes().startswith(b"%PDF-1.4")


# --------------------------------------------------------------------------- #
# real run
# --------------------------------------------------------------------------- #


def test_phase04_real_run_grid_and_gate(raw_archive):
    # Full path on the bare synthetic archive: grid built, gate GO (provisional), data gaps recorded.
    config, register, _raw = raw_archive
    ctx = _ctx(config, register)
    _run_to_03(ctx)
    Phase03GeologySynthesis().run(ctx)

    phase = Phase04ProspectRanking()
    phase.prepare(ctx)
    result = phase.run(ctx)
    assert result.status == "ok"
    assert phase._grid_cells > 0  # a scoring grid was built over the AOI

    pdir = _p04_dir(config)
    assert list((pdir / "03_Scoring_Matrix").glob("*Evidence_Score_Grid*.gpkg"))
    ranking_map = next(
        (pdir / "05_A_B_C_D_Field_Priority").glob("*Preliminary_Prospect_Ranking_Map.pdf")
    )
    assert b"automated ranking" in ranking_map.read_bytes()
    assert b"No A/B/C prospect polygons" in ranking_map.read_bytes()

    # the three desktop-unavailable criteria are recorded as data gaps
    gap = next((pdir / "04_Confidence_DataGap_NextAction").glob("*DataGap_and_NextAction*.xlsx"))
    ws = openpyxl.load_workbook(gap).active
    assert ws is not None
    rows = list(ws.iter_rows(values_only=True))
    header, data = rows[0], rows[1:]
    gaps = {
        str(r[header.index("criterion")]) for r in data if "GAP" in str(r[header.index("status")])
    }
    # on the bare synthetic archive: no alteration fed, 03A matrix still a template, no roads
    assert {"rs", "model_fit", "access"} <= gaps
    assert "confidence" not in gaps  # §6.9 completeness is always derivable

    # Resolved evidence that ranks no prospect is a deterministic failure, not a ground claim.
    report = phase.qaqc(ctx)
    decision = phase.gate(report, ctx)
    assert decision.status is GateStatus.BLOCKED
    assert "Ranked prospect polygons" in decision.reason

    method_note = next((pdir / "05_A_B_C_D_Field_Priority").glob("*Method_Note.md"))
    method_text = method_note.read_text(encoding="utf-8")
    qaqc_log = next(
        (pdir / "05_A_B_C_D_Field_Priority").glob("*Phase4_Legacy_Comparator_Technical_Log*.xlsx")
    )
    qaqc_sheet = openpyxl.load_workbook(qaqc_log).active
    assert qaqc_sheet is not None
    qaqc_text = " ".join(
        str(value) for row in qaqc_sheet.iter_rows(values_only=True) for value in row if value
    )
    assert PHASE04_DESKTOP_MATRIX_LABEL in method_text
    assert PHASE04_DESKTOP_MATRIX_LABEL in qaqc_text
    assert (
        "fixed-grid binary/full-weight method is the default **automated candidate" in method_text
    )
    assert "reviewed ranged-judgment workflow remains optional" in method_text
    assert "configured weights and class bands" in method_text
    assert "unresolved geometry" not in method_text
    assert "evidence-based automated rankings, not proof of mineralization" in method_text
    assert "selected, immutable evidence manifests" in method_text
    assert "directory proximity have no authority" in method_text
    assert "dropped under the Phase 03/04 dirs" not in method_text
    assert "exact-role adapter admits authoritative road evidence" in method_text
    assert "advance to targeted validation planning" in phase.gate_condition
    assert "v9 §5 8-criterion matrix" not in method_text
    assert "v9 §5 8-criterion matrix" not in qaqc_text


def test_phase04_zero_candidates_fail_when_predecessor_scoring_evidence_loaded(
    raw_archive,
):
    config, register, _raw = raw_archive
    phase = Phase04ProspectRanking()
    phase._grid_cells = 10
    phase._n_candidates = 0
    phase._scoring_source_count = 2

    report = phase.qaqc(_ctx(config, register))
    item = next(
        value
        for value in report.items
        if value.item == "Prospect polygons delineated and A/B/C/D class assigned"
    )

    assert item.decision is Decision.FAIL
    assert "2 scoring source(s) resolved" in item.note


def test_phase04_delineates_prospects(raw_archive):
    # With ingested #68 points + a covering geology layer, cells score >= C and prospects form.
    config, register, _raw = raw_archive
    ctx = _ctx(config, register)
    _run_to_03(ctx)
    _write_68(ctx, config)
    Phase03GeologySynthesis().run(ctx)
    _inject_evidence(config)

    phase = Phase04ProspectRanking()
    phase.prepare(ctx)
    result = phase.run(ctx)
    assert result.status == "ok"
    assert phase._n_candidates >= 1

    pdir = _p04_dir(config)
    pp = next((pdir / "02_Prospect_Polygon_Delineation").glob("*Prospect_Polygons*.gpkg"))
    g = vector_io.read_layer(pp, "prospect_candidate_areas")
    assert len(g) >= 1
    assert set(g["prospect_class"]) <= {"A", "B", "C", "D"}
    # each polygon's class is consistent with its max_score band
    for _, r in g.iterrows():
        assert r["prospect_class"] == classify(r["max_score"])
    # candidate ids are the BUD-PSP scheme, ranked
    assert all(str(cid).startswith("BUD-PSP-") for cid in g["candidate_id"])

    # ranking table row count == polygon count
    rt = next((pdir / "03_Scoring_Matrix").glob("*Prospect_Ranking_Table*.xlsx"))
    ws = openpyxl.load_workbook(rt).active
    assert ws is not None
    assert ws.max_row == 1 + len(g)

    decision_matrix = next(
        (pdir / "05_A_B_C_D_Field_Priority").glob("*Go_NoGo_Desktop_Decision_Matrix*.xlsx")
    )
    decision_sheet = openpyxl.load_workbook(decision_matrix).active
    assert decision_sheet is not None
    decision_rows = list(decision_sheet.iter_rows(values_only=True))
    decision_header, decision_data = decision_rows[0], decision_rows[1:]
    decisions = {str(row[decision_header.index("desktop_decision")]) for row in decision_data}
    assert decisions <= {
        "Advance to next validation stage",
        "Retain with explicit data gaps",
        "Deprioritize; monitor for new evidence",
    }
    assert not decisions & {"Go", "Conditional", "No-Go (monitor)"}
    assert all(
        "not proof of mineralization" in str(row[decision_header.index("rationale")])
        for row in decision_data
    )
    assert all(
        str(row[decision_header.index("next_action")]) != "Drone survey + recon mapping"
        for row in decision_data
    )


def test_phase04_scores_access_from_the_route_evidence_layer(raw_archive):
    # Route lines reach Phase 04 as the canonical source_material_route_line layer. Access used to
    # be matched on a "road" filename keyword, which that name never satisfies, so the criterion
    # scored 0 while its evidence sat unread in the handover package.
    import geopandas as gpd
    from shapely.geometry import LineString, MultiLineString

    config, register, _raw = raw_archive
    ctx = _ctx(config, register)
    _run_to_03(ctx)
    _write_68(ctx, config)
    Phase03GeologySynthesis().run(ctx)
    _inject_evidence(config)

    gpkg = _evidence_gpkg_03(config)
    pts = vector_io.read_layer(gpkg, "mineralized_points_point")
    coords = [(p.x, p.y) for p in (g.representative_point() for g in pts.geometry)]
    track = LineString(
        coords if len(coords) >= 2 else [coords[0], (coords[0][0] + 300, coords[0][1])]
    )
    row = dict.fromkeys(EVIDENCE_FIELDS, "")
    row["feature_id"] = "BUD-RTE-0001"
    row["validation_status"] = "Historical only"
    routes = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [row], geometry=[MultiLineString([track])], crs=f"EPSG:{config.target_epsg}"
    )
    vector_io.write_layer(
        routes.reindex(columns=[*EVIDENCE_FIELDS, "geometry"]),
        gpkg,
        layer="source_material_route_line",
        mode="a",
    )

    phase = Phase04ProspectRanking()
    phase.prepare(ctx)
    assert phase.run(ctx).status == "ok"
    assert phase._criteria_available["access"] is True
    assert "access" not in phase._data_gaps

    grid = vector_io.read_layer(
        next((_p04_dir(config) / "03_Scoring_Matrix").glob("*Evidence_Score_Grid*.gpkg")),
        "evidence_score_grid",
    )
    assert grid["score_access"].max() == next(w for k, w, _ in PROSPECT_CRITERIA if k == "access")
    assert int((grid["score_access"] > 0).sum()) > 0

    pp = next(
        (_p04_dir(config) / "02_Prospect_Polygon_Delineation").glob("*Prospect_Polygons*.gpkg")
    )
    prospects = vector_io.read_layer(pp, "prospect_candidate_areas")
    assert prospects["dist_road_m"].notna().all()


def test_phase04_prospect_polygons_stay_inside_the_licence(raw_archive):
    # Cells are scored over the licence plus a context margin, so an unclipped cluster can reach
    # past the boundary and claim ground the licence does not cover.
    config, register, _raw = raw_archive
    ctx = _ctx(config, register)
    _run_to_03(ctx)
    _write_68(ctx, config)
    Phase03GeologySynthesis().run(ctx)
    _inject_evidence(config)

    phase = Phase04ProspectRanking()
    phase.prepare(ctx)
    assert phase.run(ctx).status == "ok"

    licence = vector_io.read_layer(
        _evidence_gpkg_03(config), "license_boundary"
    ).geometry.union_all()
    pdir = _p04_dir(config)
    pp = next((pdir / "02_Prospect_Polygon_Delineation").glob("*Prospect_Polygons*.gpkg"))
    g = vector_io.read_layer(pp, "prospect_candidate_areas")
    assert len(g) >= 1
    assert g["evidence_signature"].astype(str).str.len().gt(0).all()
    for _, row in g.iterrows():
        outside_ha = row.geometry.difference(licence).area / 10_000.0
        assert outside_ha == pytest.approx(0.0, abs=1e-6), (
            f"{row['candidate_id']} claims {outside_ha:.2f} ha outside the licence"
        )
        # the reported area must describe the clipped polygon, not the pre-clip cluster
        assert row["area_ha"] == pytest.approx(row.geometry.area / 10_000.0, abs=0.01)

    grid_path = next((pdir / "03_Scoring_Matrix").glob("*Evidence_Score_Grid*.gpkg"))
    grid = vector_io.read_layer(grid_path, "evidence_score_grid")
    assert grid.geometry.union_all().difference(licence).area == pytest.approx(0.0, abs=1e-6)
    for prospect_class in ("A", "B", "C"):
        expected = vector_io.dissolve_adjacent(grid[grid["priority"] == prospect_class])
        expected_count = 0 if expected is None else int((expected.geometry.area > 1.0).sum())
        assert int((g["prospect_class"] == prospect_class).sum()) == expected_count

    overlay = next((pdir / "01_Evidence_Overlay").glob("*Evidence_Overlay*.gpkg"))
    for layer in vector_io.list_gpkg_layers(overlay):
        frame = vector_io.read_layer(overlay, layer)
        if not hasattr(frame, "geometry") or frame.empty:
            continue
        outside = frame.geometry.union_all().difference(licence)
        assert outside.is_empty or outside.length == pytest.approx(0.0, abs=1e-6), layer


def test_phase04_attribute_evidence_activates_rs_and_elements(raw_archive):
    # Attribute-aware path: feeding ASTER-alteration + a geochem-anomaly (with elements) activates
    # rs (0 -> 15) and geochem (0 -> 20), populates `elements`, and — per the guide §6 desktop
    # matrix (no field/drone criteria) — lifts a well-evidenced prospect to class A at desktop.
    config, register, _raw = raw_archive
    ctx = _ctx(config, register)
    _run_to_03(ctx)
    _write_68(ctx, config)
    Phase03GeologySynthesis().run(ctx)
    _inject_evidence(config)  # geology contact + fault
    _inject_attribute_evidence(ctx, config)  # exact role-bound alteration + geochemistry

    phase = Phase04ProspectRanking()
    phase.prepare(ctx)
    result = phase.run(ctx)
    assert result.status == "ok"
    assert phase._n_candidates >= 1
    assert phase._criteria_available["rs"] is True  # alteration fed -> rs available
    assert phase._criteria_available["access"] is False

    pdir = _p04_dir(config)
    pp = next((pdir / "02_Prospect_Polygon_Delineation").glob("*Prospect_Polygons*.gpkg"))
    g = vector_io.read_layer(pp, "prospect_candidate_areas")
    assert (g["score_rs"] == 15).any()  # rs criterion activated on >=1 prospect
    assert (g["score_geochem"] == 20).any()  # geochem-anomaly criterion activated
    assert g["elements"].astype(str).str.contains("Cu").any()  # elements from the anomaly attribute
    # geology 20 + occurrence 15 + geochem 20 + rs 15 + structure 10 + confidence -> class A
    assert int(g["max_score"].max()) >= 75
    assert (g["prospect_class"] == "A").any()

    decision_matrix = next(
        (pdir / "05_A_B_C_D_Field_Priority").glob("*Go_NoGo_Desktop_Decision_Matrix*.xlsx")
    )
    decision_sheet = openpyxl.load_workbook(decision_matrix).active
    assert decision_sheet is not None
    rows = list(decision_sheet.iter_rows(values_only=True))
    header, data = rows[0], rows[1:]
    class_a = [row for row in data if row[header.index("prospect_class")] == "A"]
    assert class_a
    assert all(
        row[header.index("desktop_decision")] == "Advance to next validation stage"
        for row in class_a
    )
    assert all(
        row[header.index("next_action")] == "Prepare targeted ground-validation plan"
        for row in class_a
    )


def test_phase04_results_ignore_unregistered_nearby_evidence(raw_archive):
    """File proximity alone cannot activate evidence in the Phase 04 comparator."""

    import geopandas as gpd

    config, register, _raw = raw_archive
    ctx = _ctx(config, register)
    _run_to_03(ctx)
    Phase03GeologySynthesis().run(ctx)

    baseline = Phase04ProspectRanking()
    baseline.prepare(ctx)
    baseline.run(ctx)
    baseline_candidates = baseline._n_candidates
    baseline_available = dict(baseline._criteria_available)

    p03_input = _evidence_gpkg_03(config).parent.parent / "01_Input_Working_Copy"
    p03_input.mkdir(parents=True, exist_ok=True)
    boundary = vector_io.read_layer(_evidence_gpkg_03(config), "license_boundary")
    geometry = boundary.geometry.union_all().buffer(100)
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "source_label": ["unregistered nearby file"],
            "geometry": [geometry],
        },
        crs=f"EPSG:{config.target_epsg}",
    ).to_file(
        p03_input / "unreviewed_aster_alteration.gpkg",
        layer="aster_alteration_zones",
        driver="GPKG",
    )

    after = Phase04ProspectRanking()
    after.prepare(ctx)
    after.run(ctx)
    assert after._n_candidates == baseline_candidates
    assert after._criteria_available == baseline_available
    assert after._criteria_available["rs"] is False


def test_phase04_uses_only_the_exact_legacy_evidence_package_identity(raw_archive):
    """A lookalike GeoPackage cannot replace the configured Phase 03 evidence input by sorting."""

    import geopandas as gpd

    config, register, _raw = raw_archive
    ctx = _ctx(config, register)
    _run_to_03(ctx)
    Phase03GeologySynthesis().run(ctx)

    baseline = Phase04ProspectRanking()
    baseline.prepare(ctx)
    baseline.run(ctx)
    baseline_candidates = baseline._n_candidates
    baseline_available = dict(baseline._criteria_available)

    evidence_directory = _evidence_gpkg_03(config).parent
    boundary = vector_io.read_layer(_evidence_gpkg_03(config), "license_boundary")
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "source_label": ["unregistered lookalike"],
            "geometry": [boundary.geometry.union_all()],
        },
        crs=f"EPSG:{config.target_epsg}",
    ).to_file(
        evidence_directory / "000_Geological_Evidence_Lookalike.gpkg",
        layer="geology_units_50k_polygon",
        driver="GPKG",
    )

    after = Phase04ProspectRanking()
    after.prepare(ctx)
    after.run(ctx)
    assert after._n_candidates == baseline_candidates
    assert after._criteria_available == baseline_available


def test_phase04_ships_the_evidence_overlay_project_with_class_layers(raw_archive):
    """The Evidence Overlay QGIS project is a formally required Phase 04 output.

    Phase 04 answers where to spend the next field day, and that is judged by looking at a prospect
    against the evidence that scored it. Handing over the score as a spreadsheet and the polygons
    as a GeoPackage makes a reviewer rebuild the overlay before they can disagree with a number.
    """

    from mining_pipeline.products import qgis_project

    config, register, _raw = raw_archive
    ctx = _ctx(config, register)
    _run_to_03(ctx)
    Phase03GeologySynthesis().run(ctx)
    phase = Phase04ProspectRanking()
    phase.prepare(ctx)
    assert phase.run(ctx).status == "ok"

    pdir = paths.phase_dir(config.output_root, "04")
    qgz = (
        pdir
        / "05_A_B_C_D_Field_Priority"
        / (f"{config.data_prefix}_Phase4_Prospect_Ranking_Master.qgz")
    )
    assert qgz.is_file(), "Phase 04 ranking project not written"

    entries = qgis_project.read_qgz_layers(qgz)
    groups = {entry["group"] for entry in entries}
    assert {
        "00_PROJECT_CONTROL",
        "09_EVIDENCE_SCORE_SURFACE",
        "10_FINAL_PROSPECTS",
    } <= groups

    score_surface = [entry for entry in entries if entry["group"] == "09_EVIDENCE_SCORE_SURFACE"]
    names = {entry["name"] for entry in score_surface}
    assert {
        "Prospectivity score heatmap (0-100)",
        "Local evidence breadth (0-6 criteria; alternative view)",
        "Scored-cell grid (query only)",
    } <= names
    # The per-licence relative stretch exists only when the licence's scores actually vary; the
    # bare synthetic archive scores every cell alike, so it must not invent a stretch here.
    grid = vector_io.read_layer(
        next((pdir / "03_Scoring_Matrix").glob("*Evidence_Score_Grid*.gpkg")), "evidence_score_grid"
    )
    relative_name = "Score, relative stretch (this licence p2-p98; not comparable across areas)"
    assert (relative_name in names) == (
        prospect_maps.relative_range(grid["score"].tolist()) is not None
    )
    assert len(score_surface) == 3 + (relative_name in names)
    # One layer per criterion, all off by default, in their own group below the score surface.
    contribution = [entry for entry in entries if entry["group"] == "09B_CRITERION_CONTRIBUTION"]
    assert len(contribution) == 8
    assert all(entry["checked"] == "Qt::Unchecked" for entry in contribution)
    assert all("Criterion_Contribution_Heatmap" in entry["datasource"] for entry in contribution)
    score_heatmap = next(
        entry for entry in score_surface if entry["name"] == "Prospectivity score heatmap (0-100)"
    )
    assert score_heatmap["geometry"] == "Raster"
    assert score_heatmap["checked"] == "Qt::Checked"
    assert score_heatmap["datasource"].endswith(".tif")
    assert all(not entry["subset"] for entry in score_surface)

    # A/B/C/D are separate layers, not one rule-based style: a field lead switches the A
    # prospects on and plans around those, which a single styled layer cannot do.
    final = [entry for entry in entries if entry["group"] == "10_FINAL_PROSPECTS"]
    assert len(final) == 4
    assert {entry["subset"] for entry in final} == {
        "prospect_class = 'A'",
        "prospect_class = 'B'",
        "prospect_class = 'C'",
        "prospect_class = 'D'",
    }
    # The heatmap carries score colour. A and B start as outline-only controls; C and D can be
    # enabled deliberately without adding another opaque fill over the evidence.
    visible = {entry["name"]: entry["checked"] for entry in final}
    assert sum(state == "Qt::Checked" for state in visible.values()) == 2


def test_phase04_project_only_references_phase_outputs(raw_archive):
    """A datasource with no curated copy fails the whole results view, not just its layer."""

    from mining_pipeline.products import qgis_project

    config, register, _raw = raw_archive
    ctx = _ctx(config, register)
    _run_to_03(ctx)
    Phase03GeologySynthesis().run(ctx)
    phase = Phase04ProspectRanking()
    phase.prepare(ctx)
    phase.run(ctx)

    pdir = paths.phase_dir(config.output_root, "04")
    qgz = (
        pdir
        / "05_A_B_C_D_Field_Priority"
        / (f"{config.data_prefix}_Phase4_Prospect_Ranking_Master.qgz")
    )
    output_root = config.output_root.resolve()
    for entry in qgis_project.read_qgz_layers(qgz):
        resolved = (qgz.parent / entry["datasource"].partition("|")[0]).resolve()
        assert resolved.is_file(), f"{entry['name']} points at a missing file: {resolved}"
        assert output_root in resolved.parents, f"{entry['name']} escapes the output root"


def _run_to_04(config, register):
    """Run through Phase 04 with enough evidence that class A and B prospects actually form.

    The bare synthetic archive scores every cell near zero, so the field-facing deliverables would
    have nothing to describe. Injecting the geology contact, fault, alteration and geochemistry is
    what the delineation tests already do to reach the A band.
    """

    ctx = _ctx(config, register)
    _run_to_03(ctx)
    _write_68(ctx, config)
    Phase03GeologySynthesis().run(ctx)
    _inject_evidence(config)
    _inject_attribute_evidence(ctx, config)
    phase = Phase04ProspectRanking()
    phase.prepare(ctx)
    result = phase.run(ctx)
    assert result.status == "ok"
    return ctx, phase, paths.phase_dir(config.output_root, "04")


def test_phase04_writes_queryable_score_and_evidence_breadth_heatmaps(raw_archive):
    import numpy as np
    import rasterio

    from mining_pipeline.core.spatial import raster_writers

    config, register, _raw = raw_archive
    _ctx_value, _phase, pdir = _run_to_04(config, register)
    grid_path = next((pdir / "03_Scoring_Matrix").glob("*Evidence_Score_Grid*.gpkg"))
    grid = vector_io.read_layer(grid_path, "evidence_score_grid")
    expected_breadth = sum(
        grid[f"flag_{criterion}"].astype(int)
        for criterion in ("geology", "occurrence", "geochem", "rs", "structure", "access")
    )
    assert np.array_equal(grid["local_evidence_count"].to_numpy(), expected_breadth.to_numpy())

    score_path = next((pdir / "03_Scoring_Matrix").glob("*Prospectivity_Score_Heatmap*.tif"))
    breadth_path = next((pdir / "03_Scoring_Matrix").glob("*Local_Evidence_Breadth_Heatmap*.tif"))
    criteria_path = next((pdir / "03_Scoring_Matrix").glob("*Criterion_Contribution_Heatmap*.tif"))
    with rasterio.open(criteria_path) as source:
        assert source.count == 8
        assert source.descriptions[0] == "geology (percent of 20 points)"
        assert source.tags()["spatial_smoothing"] == "none"
    for path in (score_path, breadth_path):
        assert raster_writers.is_cog(path)
        with rasterio.open(path) as source:
            assert source.crs.to_epsg() == config.target_epsg
            assert source.res == pytest.approx((25.0, 25.0))
            assert source.tags()["spatial_smoothing"] == "none"

    with rasterio.open(score_path) as source:
        score = source.read(1, masked=True).compressed()
    assert score.min() == pytest.approx(float(grid["score"].min()))
    assert score.max() == pytest.approx(float(grid["score"].max()))

    with rasterio.open(breadth_path) as source:
        breadth = source.read(1, masked=True).compressed()
    assert breadth.min() >= 0
    assert breadth.max() <= 6


def test_phase04_ships_the_field_facing_package(raw_archive):
    """Ranking says which prospects matter; the field package says what to do about them."""

    config, register, _raw = raw_archive
    _ctx_value, phase, pdir = _run_to_04(config, register)

    field_map = (
        pdir / "05_A_B_C_D_Field_Priority" / (f"{config.data_prefix}_Phase4_Field_Priority_Map.pdf")
    )
    sheets = (
        pdir
        / "05_A_B_C_D_Field_Priority"
        / (f"{config.data_prefix}_Phase4_Prospect_Evidence_Sheets_v01.docx")
    )
    handover = (
        pdir
        / "05_A_B_C_D_Field_Priority"
        / (f"{config.register_prefix}_Phase5_Field_Task_Handover_v01.xlsx")
    )
    access = (
        pdir
        / "04_Confidence_DataGap_NextAction"
        / (f"{config.register_prefix}_Prospect_Access_and_Safety_Assessment_v01.xlsx")
    )
    for path in (field_map, sheets, handover, access):
        assert path.is_file(), f"missing Phase 04 deliverable: {path.name}"
    assert field_map.read_bytes().startswith(b"%PDF-1.4")


def test_evidence_sheets_cover_every_a_and_b_prospect_and_decompose_the_score(raw_archive):
    """A ranking table sorts prospects; it does not explain them.

    The sheet has to break the score back into the criteria that produced it, because that is what
    a reviewer argues with. A sheet that only restates the total adds nothing to the table.
    """

    import docx

    config, register, _raw = raw_archive
    ctx, phase, pdir = _run_to_04(config, register)
    prospects = vector_io.read_layer(
        pdir
        / "02_Prospect_Polygon_Delineation"
        / (f"{config.data_prefix}_Prospect_Polygons_EPSG{config.target_epsg}_v01.gpkg"),
        "prospect_candidate_areas",
    )
    expected = {
        str(row["candidate_id"])
        for _, row in prospects.iterrows()
        if row["prospect_class"] in ("A", "B")
    }

    document = docx.Document(
        str(
            pdir
            / "05_A_B_C_D_Field_Priority"
            / f"{config.data_prefix}_Phase4_Prospect_Evidence_Sheets_v01.docx"
        )
    )
    text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    headings = {
        paragraph.text.split(" - ")[0]
        for paragraph in document.paragraphs
        if paragraph.style is not None and paragraph.style.name == "Heading 2"
    }
    assert expected <= headings, f"prospects with no evidence sheet: {sorted(expected - headings)}"

    # Every criterion is accounted for on every sheet, scored or explicitly not.
    for table in document.tables:
        criteria = {row.cells[0].text for row in table.rows[1:]}
        assert {name for name, _w, _a in PROSPECT_CRITERIA} <= criteria
    assert PROSPECT_VALIDATION in text


def test_phase5_handover_gives_every_task_a_question_to_answer(raw_archive):
    """A task list without a defined result sends a team out to 'have a look'."""

    config, register, _raw = raw_archive
    _ctx_value, phase, pdir = _run_to_04(config, register)
    sheet = openpyxl.load_workbook(
        pdir
        / "05_A_B_C_D_Field_Priority"
        / f"{config.register_prefix}_Phase5_Field_Task_Handover_v01.xlsx",
        read_only=True,
    ).active
    header = [cell.value for cell in next(sheet.iter_rows())]
    rows = [
        dict(zip(header, row, strict=True)) for row in sheet.iter_rows(min_row=2, values_only=True)
    ]

    assert rows, "no Phase 05 tasks emitted"
    assert {row["prospect_class"] for row in rows} <= {"A", "B"}
    for row in rows:
        assert row["question_to_answer"], f"{row['candidate_id']} task has no defined result"
        assert row["task"]
    # Class A carries the full programme; class B is a lighter one, and they must differ.
    a_tasks = {row["task"] for row in rows if row["prospect_class"] == "A"}
    b_tasks = {row["task"] for row in rows if row["prospect_class"] == "B"}
    if a_tasks and b_tasks:
        assert a_tasks != b_tasks
        assert len(a_tasks) > len(b_tasks)


def test_access_and_safety_screen_states_what_it_cannot_know(raw_archive):
    """Distance to a historical track is not an access assessment, and must not read as one."""

    config, register, _raw = raw_archive
    _ctx_value, phase, pdir = _run_to_04(config, register)
    sheet = openpyxl.load_workbook(
        pdir
        / "04_Confidence_DataGap_NextAction"
        / f"{config.register_prefix}_Prospect_Access_and_Safety_Assessment_v01.xlsx",
        read_only=True,
    ).active
    header = [cell.value for cell in next(sheet.iter_rows())]
    rows = [
        dict(zip(header, row, strict=True)) for row in sheet.iter_rows(min_row=2, values_only=True)
    ]

    assert len(rows) == phase._n_candidates
    for row in rows:
        assert row["access_rating"]
        assert row["terrain_risk"]
        assert "driveability" in row["limitation"]


def test_a_prospect_score_decomposes_into_its_peak_cells_own_criteria():
    """Two 35-point neighbours scored by different evidence must not sum to a 70-point breakdown."""

    import geopandas as gpd
    from shapely.geometry import box

    from mining_pipeline.phases.phase04_prospect_ranking import PROSPECT_CRITERIA

    keys = [key for key, _weight, _available in PROSPECT_CRITERIA]
    west = dict.fromkeys(keys, 0) | {"geology": 20, "occurrence": 15}
    east = dict.fromkeys(keys, 0) | {"geochem": 20, "structure": 10, "confidence": 5}
    cells = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [
            {"grid_id": "G00002", **{f"score_{k}": v for k, v in east.items()}, "score": 35},
            {"grid_id": "G00001", **{f"score_{k}": v for k, v in west.items()}, "score": 35},
        ],
        geometry=[box(250, 0, 500, 250), box(0, 0, 250, 250)],
        crs="EPSG:32647",
    )
    cells["evidence_signature"] = ["GCH+STR", "GEO+OCC"]
    clusters = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"cluster_id": [1]}, geometry=[box(0, 0, 500, 250)], crs="EPSG:32647"
    )
    joined = gpd.sjoin(cells, clusters, predicate="within", how="left")

    phase = Phase04ProspectRanking()
    (row,) = phase._build_prospects(clusters, joined, {}, {}, 32647, box(-10, -10, 510, 260))

    breakdown = {key: row[f"score_{key}"] for key in keys}
    assert sum(breakdown.values()) == row["max_score"] == 35
    # Ties go to the lowest grid id, so the cited cell does not depend on row order.
    assert row["peak_grid_id"] == "G00001" and breakdown == west
    assert row["cluster_criteria"] == "geology,occurrence,geochem,structure,confidence"
