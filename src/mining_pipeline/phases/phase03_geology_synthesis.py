"""Phase 03 / 03A — Geological, Metallogenic & CMCS Synthesis + Preliminary Deposit Model.

ORCHESTRATE. This module binds the exact Phase 00 source set, scaffolds the 12-folder tree,
emits the registers and schemas, ingests machine-tractable inputs and exact
manifest-authorized evidence, builds the CMCS 5/10/20/25 km context, assembles the preliminary
17-layer support-evidence package, and runs content-aware QA/QC. Separate typed workflows handle
georeference acceptance, source interpretation, the 03A assessment and scientific
handoff; those workflows do not invent the qualified human decisions required by the methodology.

Every Phase 03 output is **historical / contextual / preliminary support only — not
decision-grade, not ore proof**:
each feature records ``validation_status = "Historical only"`` and a ``limitation`` note;
CMCS/MRPAM buffer hits are stamped "Context only — not proof of mineralization inside
license".
"""

from __future__ import annotations

import re
from pathlib import Path

from mining_pipeline.core.datasets import naming, registers
from mining_pipeline.core.datasets.fingerprints import sha256_value
from mining_pipeline.core.datasets.source_traceability import (
    Phase03SourceTraceability,
    create_phase03_source_traceability,
    phase03_source_trace_component,
    write_phase03_source_traceability,
)
from mining_pipeline.core.execution_policy import ExecutionMode
from mining_pipeline.core.gates import GateDecision, evaluate_gate
from mining_pipeline.core.interpretation import field_deliveries
from mining_pipeline.core.interpretation.deposit_models import (
    DEPOSIT_MODEL_SCORING_CRITERIA,
    DEPOSIT_MODELS,
    CriterionEvidence,
    deposit_model_total,
    score_deposit_models,
)
from mining_pipeline.core.interpretation.score_stability import deposit_model_stability
from mining_pipeline.core.qaqc import RECORDED_ACCEPTANCE, Decision, QAQCReport, new_report
from mining_pipeline.core.spatial import vector_io
from mining_pipeline.engine.storage.evidence_manifest import (
    EvidenceExecutionMode,
    EvidenceRole,
    ResolvedEvidence,
    phase03_target_accepts,
)
from mining_pipeline.phases.base import Phase, PhaseResult, RequiredProduct, RunContext
from mining_pipeline.products import geology_synthesis

# Historical-only stamp required on every Phase 03 feature (guide §03.1 / master 03A).
HISTORICAL_VALIDATION = "Historical only"
HISTORICAL_LIMITATION = (
    "Scale/scan/georef/coordinate uncertainty; not decision-grade, not ore proof"
)
CMCS_LIMITATION = "Context only — not proof of mineralization inside license"

# CMCS/MRPAM context screening rings (guide §03.4 Step 7). Methodology v8/v9 adds the 25 km ring:
# Step 7 makes the contextual check 5/10/20/25 km, and Step 7A uses 25 km as the near-occurrence
# coverage buffer (the 20 km ring did not include all near-occurrence points).
CMCS_RINGS_M = [5000, 10000, 20000, 25000]
_CMCS_FOLDER = "08_CMCS_MRPAM_Buffer_Check_5km_10km_20km_25km"
_CMCS_BUFFER_LAYER = "buffer_5km_10km_20km_25km"

# The evidence-layer attribute schema: the 13 provenance fields (guide §03.4 Step 8) plus the
# adopted Appendix-A feature_id = 14 columns total. Ordered; feature_id leads as the primary key.
EVIDENCE_FIELDS: dict[str, str] = {
    "feature_id": "str:32",
    "source_raw_input_no": "str:16",
    "source_raw_filename": "str:254",
    "source_group": "str:64",
    "processing_phase": "str:8",
    "source_scale": "str:32",
    "geometry_type": "str:16",
    "evidence_type": "str:32",
    "validation_status": "str:32",
    "confidence": "str:32",
    "limitation": "str:254",
    "processing_version": "str:16",
    "reviewer": "str:64",
    "review_date": "str:32",
}

# The preliminary 17-layer support-evidence GPKG: (layer_name, geometry_type, feature_id prefix).
# A prefix of "" means the layer has no Appendix-A feature-ID prefix (inherited/context
# layers). The 17-layer legacy schema remains the implemented deterministic contract.
EVIDENCE_LAYERS: list[tuple[str, str, str]] = [
    ("license_boundary", "MultiPolygon", ""),
    (_CMCS_BUFFER_LAYER, "MultiPolygon", ""),
    ("tectonic_terrane_context_polygon", "MultiPolygon", ""),
    ("metallogenic_zones_polygon", "MultiPolygon", "BUD-MET"),
    ("ore_district_node_context_polygon", "MultiPolygon", ""),
    ("geology_units_200k_polygon", "MultiPolygon", "BUD-GEO200"),
    ("geology_units_50k_polygon", "MultiPolygon", "BUD-GEO50"),
    ("faults_structures_line", "MultiLineString", "BUD-STR"),
    ("intrusive_contacts_line", "MultiLineString", ""),
    ("dyke_vein_line", "MultiLineString", ""),
    ("mineral_occurrences_point", "MultiPoint", "BUD-MIN"),
    ("mineralized_points_point", "MultiPoint", "BUD-MIN"),
    ("prospectivity_target_zones_polygon", "MultiPolygon", "BUD-TGT"),
    ("source_material_observation_point", "MultiPoint", "BUD-OBS"),
    ("source_material_route_line", "MultiLineString", "BUD-RTE"),
    ("source_material_trench_pit_point", "MultiPoint", "BUD-OBS"),
    ("cmcs_nearest_occurrences_point", "MultiPoint", ""),
]

# The layer the validated #68 mineralized points are ingested into.
_MINERALIZED_LAYER = "mineralized_points_point"

# Column aliases used to map the #68 register's source attributes into the occurrence registers.
# Includes the real Mongolian headers (Цэгийн дугаар = point id, Агуулга/элемент = content/element)
# alongside English fallbacks; matched case-insensitively. Coordinate columns are consumed by the
# geometry, and everything not otherwise mapped is preserved verbatim in the cross-reference note.
_OCC_NAME_KEYS = ("цэгийн дугаар", "occurrence_name", "occurrence", "name", "point", "цэг", "id")
_OCC_COMMODITY_KEYS = ("агуулга / элемент", "commodity", "element", "агуулга", "элемент", "mineral")

# Column-name prefixes that carry measured element/commodity tokens on geochemical-anomaly layers.
# Matched by prefix in priority order because layers that have been through a shapefile keep only
# the first ten characters of a field name: the real Buduunkhad halo layer spells it "main_eleme".
_ELEMENT_COLUMN_PREFIXES = ("main_elem", "commodit", "element")

#: Columns the authoring GIS writes about the record rather than about the ground. They carry no
#: geological meaning and are the only source columns the attribute sidecar discards.
_BOOKKEEPING_COLUMNS = frozenset(
    {"objectid", "fid", "shape_leng", "shape_length", "shape_area", "shape_le_1"}
)

#: The companion table holding whatever a source declared that the 14-column evidence schema has
#: no home for — lithology, map unit, age and any other source field.
SOURCE_ATTRIBUTE_LAYER = "source_material_attributes"

_REGISTERED_GEOLOGY_TARGETS = {
    "lithology_polygons_preliminary": "geology_units_50k_polygon",
    "fault_line_candidates_preliminary": "faults_structures_line",
}
_REGISTERED_ALTERATION_LAYERS = {"alteration_polygons_preliminary"}

# Mirrors crs.source_geographic_epsg in project.json: the CRS a degree-valued layer is read as when
# it declares a projected one it cannot possibly be in.
_GEOGRAPHIC_EPSG = 4326


def _declared_source_scale(gdf) -> str:
    """Return the map scale an admitted layer states about itself, when it states one clearly.

    The shared 14-field evidence schema keeps only ``source_scale``, so a layer arriving with its
    own ``scale`` column loses that provenance unless it is mapped across. Only an unambiguous
    single value is adopted: a layer mixing scales must not be stamped with one of them.
    """

    for name in gdf.columns:
        if str(name).casefold() not in {"scale", "map_scale", "source_scale"}:
            continue
        values = {str(value).strip() for value in gdf[name].dropna() if str(value).strip()}
        if len(values) == 1:
            return next(iter(values))
    return ""


# 100-point scoring rubric (Step 10; identical in both docs).
SCORING_CRITERIA: list[tuple[str, int]] = [
    (criterion, maximum) for _criterion_id, criterion, maximum in DEPOSIT_MODEL_SCORING_CRITERIA
]

# ---- register column schemas ----------------------------------------------- #

_TECTONIC_COLUMNS = [
    "terrane",
    "source_raw_input_no",
    "source_raw_filename",
    "evidence_type",
    "regional_relevance",
    "confidence",
    "validation_status",
    "limitation",
    "reviewer",
]
_LEGEND_COLUMNS = [
    "legend_code",
    "description",
    "map_scale",
    "source_raw_input_no",
    "source_raw_filename",
    "notes",
]
_METALLOGENIC_EVIDENCE_COLUMNS = [
    "feature_id",
    "metallogenic_zone",
    "commodity",
    "source_raw_input_no",
    "source_raw_filename",
    "distance_to_license",
    "validation_status",
    "limitation",
    "confidence",
    "reviewer",
]
_OCCURRENCE_REGISTER_COLUMNS = [
    "feature_id",
    "occurrence_name",
    "commodity",
    "easting_32647",
    "northing_32647",
    "source_scale",
    "source_raw_input_no",
    "source_raw_filename",
    "validation_status",
    "confidence",
    "limitation",
    "reviewer",
]
_OCCURRENCE_XREF_COLUMNS = [
    "feature_id",
    "in_66_text",
    "in_67_register",
    "in_68_xlsx",
    "coordinate_match",
    "commodity_code",
    "duplicate_flag",
    "confidence_flag",
    "note",
]
_COORDINATE_QAQC_COLUMNS = [
    "feature_id",
    "raw_lon_lat_or_xy",
    "detected_crs",
    "reprojected_epsg32647",
    "in_license_or_buffer",
    "duplicate_check",
    "decision",
    "note",
]
_CMCS_NEAREST_COLUMNS = [
    "deposit_name",
    "commodity",
    "distance_km",
    "ring",
    "rank",
    "source",
    "validation_status",
    "limitation",
    "note",
]
# Step 7A (methodology v8/v9) — 25 km near-occurrence coverage check register.
_STEP7A_COVERAGE_COLUMNS = [
    "feature_id",
    "occurrence_name",
    "commodity",
    "easting_32647",
    "northing_32647",
    "distance_to_boundary_km",
    "within_20km",
    "within_25km",
    "covered_by_ring",
    "source_raw_input_no",
    "validation_status",
    "note",
]
_EVIDENCE_TABLE_COLUMNS = [
    "candidate_model",
    "preliminary_confidence",
    "supporting_evidence",
    "missing_evidence",
    "validation_work",
    "reviewer",
]
_SCORE_MATRIX_COLUMNS = [
    "criterion",
    "max_points",
    *[m for m, _ in DEPOSIT_MODELS],
]
_DATA_GAP_COLUMNS = [
    "gap_id",
    "gap_type",
    "related_input_or_layer",
    "severity",
    "recommended_action",
    "validation_priority",
    "owner",
    "status",
]
_SOURCE_TRACE_COLUMNS = [
    "input_no",
    "evidence_group",
    "filename",
    "file_type",
    "methodology_action",
    "source_phase_id",
    "source_run_id",
    "source_relative_path",
    "source_sha256",
    "source_size_bytes",
]
_SUPPORT_AVAILABILITY_COLUMNS = [
    "evidence_id",
    "evidence_role",
    "origin",
    "lifecycle_state",
    "source_run_id",
    "artifact_path",
    "artifact_sha256",
    "layer_name",
    "target_layer_name",
    "phase03_use",
    "limitations",
]

_STANDALONE_PHASE03_ROLES = frozenset(
    {
        EvidenceRole.ALTERATION_SUPPORT,
        EvidenceRole.GEOCHEMICAL_ANOMALY,
    }
)
_CONTENT_DOMAINS: dict[str, frozenset[str]] = {
    "tectonic": frozenset({"tectonic_terrane_context_polygon"}),
    "metallogenic": frozenset({"metallogenic_zones_polygon", "ore_district_node_context_polygon"}),
    "geology": frozenset({"geology_units_200k_polygon", "geology_units_50k_polygon"}),
    "structure": frozenset({"faults_structures_line", "intrusive_contacts_line", "dyke_vein_line"}),
    "occurrence": frozenset(
        {
            "mineral_occurrences_point",
            "mineralized_points_point",
            "cmcs_nearest_occurrences_point",
        }
    ),
    "prospectivity/source-material": frozenset(
        {
            "prospectivity_target_zones_polygon",
            "source_material_observation_point",
            "source_material_route_line",
            "source_material_trench_pit_point",
        }
    ),
}


class Phase03GeologySynthesis(Phase):
    id = "03"
    name = "Geological, Metallogenic and CMCS Synthesis (incl. 03A Deposit Model)"
    mode = "orchestrate"
    consumes_raw_archive = False
    # Input 79 is absent deliberately, not by oversight. The register names Phase 03 as its
    # owner, but 79 is the hand-interpreted 1:25,000 geology scan and its methodology action is
    # "scan QA/QC; georeference; digitize" — work that must happen before any phase can read it,
    # through a separate georeferencing workflow it is not yet registered with. This set is also
    # pinned as the sealed Phase 03 source-traceability contract, so adding an input nothing
    # processes would invalidate every record already sealed under it. See the exception recorded
    # in tests/test_config.py.
    input_numbers = [*range(1, 9), *range(53, 73)]
    required_products = (
        RequiredProduct(
            "Geological evidence database", "09_Geological_Evidence_Layers_GPKG/*.gpkg"
        ),
        RequiredProduct("Geological synthesis QGIS project", "12_Phase3_QAQC_and_Handover/*.qgz"),
        RequiredProduct("Preliminary deposit model", "10_Preliminary_Deposit_Model_03A/*.docx"),
        RequiredProduct(
            "Source traceability register", "12_Phase3_QAQC_and_Handover/*Traceability*.xlsx"
        ),
    )
    gate_condition = (
        "Geology/structure/occurrence/prospectivity/metallogenic context from #1-8,#53-72 in "
        "Master GIS; occurrence coordinate QA/QC done; CMCS 5/10/20/25 km buffer register ready; "
        "Preliminary Deposit Model and score-matrix templates emitted; all evidence stamped "
        "'Historical only'; 17-layer support-evidence schema emitted. Completed digitizing, "
        "georeferencing evidence, deposit-model scoring and qualified review are required before "
        "the Phase 03 handoff can advance."
    )
    custom_subfolders = [
        "01_Input_Working_Copy",
        "02_Tectonic_Terrane_Context",
        "03_Regional_Metallogenic_1M500K",
        "04_Regional_Geology_Mineral_1M200K",
        "05_Local_Geology_Occurrence_1M50K",
        "06_Source_Materials_and_Prospectivity",
        "07_Occurrence_Register_and_Coordinate_QAQC",
        _CMCS_FOLDER,
        "09_Geological_Evidence_Layers_GPKG",
        "10_Preliminary_Deposit_Model_03A",
        "11_Evidence_Scoring_and_DataGap",
        "12_Phase3_QAQC_and_Handover",
    ]

    def gate(self, qaqc: QAQCReport, ctx: RunContext) -> GateDecision:
        """Require the master's human/scientific Phase 03 handoff items to be complete."""

        self.apply_product_contract(qaqc, ctx)
        return evaluate_gate(
            qaqc,
            condition=self.gate_condition,
            override=False,
            pending_blocks=ctx.execution_mode_for(self.id) is not ExecutionMode.AUTOMATED,
            pending_override_allowed=False,
        )

    # populated during run() for qaqc()
    _evidence_layers: list[str]
    _cmcs_rings: int
    _mineralized_points: int
    _ingested_layers: list[str]
    _notes: list[str]
    _buffer_ok: bool
    _templates: list[Path]
    _occurrence_rows: list[dict[str, object]]
    _coord_qaqc_rows: list[dict[str, object]]
    _xref_rows: list[dict[str, object]]
    _coverage_rows: list[dict[str, object]]
    _point_ingest: vector_io.PointIngestResult | None
    _source_traceability: Phase03SourceTraceability | None
    _standalone_evidence: list[ResolvedEvidence]
    _selected_role_counts: dict[EvidenceRole, int]
    _selected_role_evidence: dict[EvidenceRole, list[str]]
    _model_scores: dict[str, tuple] | None
    _coordinate_corrections: list[str]
    _layer_feature_counts: dict[str, int]

    def __init__(self) -> None:
        self._evidence_layers = []
        self._cmcs_rings = 0
        self._mineralized_points = 0
        self._ingested_layers = []
        self._notes = []
        self._buffer_ok = False
        self._templates = []
        self._occurrence_rows = []
        self._coord_qaqc_rows = []
        self._xref_rows = []
        self._coverage_rows = []
        self._point_ingest = None
        self._source_traceability = None
        self._standalone_evidence = []
        self._selected_role_counts = {}
        self._selected_role_evidence = {}
        self._model_scores = None
        self._coordinate_corrections = []
        self._layer_feature_counts = {}
        self._source_attributes = []

    # ------------------------------------------------------------------ #

    def run(self, ctx: RunContext) -> PhaseResult:
        pdir = ctx.phase_dir(self.id)
        result = PhaseResult(self.id, status="dry-run" if ctx.dry_run else "ok")

        # The evidence GPKG schema is created first (the #68 ingest appends into it). On a real run
        # we ingest #68 BEFORE emitting the registers so the occurrence registers are populated
        # from the ingested points rather than shipped as empty templates (dry-run keeps them empty).
        evidence_path = self._emit_evidence_schema(ctx, pdir, result)

        if not ctx.dry_run:
            self._emit_source_traceability(ctx, pdir, result)
            self._build_cmcs_buffer(ctx, pdir, evidence_path, result)
            self._ingest_mineralized_points(ctx, pdir, evidence_path, result)
            self._ingest_registered_layers(ctx, pdir, evidence_path, result)
            for output in self._ingest_configured_field_source(ctx, evidence_path):
                if output not in result.outputs:
                    result.add_output(output)
            self._ingest_human_layers(ctx, evidence_path)
            sidecar = self._write_source_attributes(evidence_path)
            if sidecar is not None:
                self._notes.append(
                    f"{len(self._source_attributes)} source attribute record(s) kept in "
                    f"{sidecar}; join to a geometry layer on feature_id"
                )
            self._refresh_layer_feature_counts(evidence_path)

        # ---- templates / registers (dry-run AND real run; occurrence registers now populated) ----
        self._emit_templates(ctx, pdir, result)
        self._write_context_maps(ctx, pdir, evidence_path, result)
        project_layers = self._write_synthesis_project(ctx, pdir, evidence_path, result)

        if ctx.dry_run:
            self._notes.append("dry-run: templates + empty 17-layer evidence GPKG schema only")
            result.log(
                "dry-run: 12 folders + all templates + Preliminary_Deposit_Model.docx "
                f"+ empty {len(self._evidence_layers)}-layer evidence GPKG schema "
                f"+ synthesis project ({project_layers} layer(s))"
            )
            self._write_technical_log(ctx, pdir, result)
            return result

        self._write_technical_log(ctx, pdir, result)
        populated = sum(1 for count in self._layer_feature_counts.values() if count)
        result.log(
            f"CMCS rings={self._cmcs_rings}; mineralized points ingested={self._mineralized_points}; "
            f"human layers ingested={len(self._ingested_layers)}; "
            f"evidence layers={len(self._evidence_layers)} ({populated} populated); "
            f"synthesis project={project_layers} layer(s)"
        )
        return result

    # ------------------------------------------------------------------ #
    # feature IDs (Appendix-A BUD- scheme)
    # ------------------------------------------------------------------ #

    @staticmethod
    def feature_id(prefix: str, row_number: int) -> str:
        """Appendix-A feature id: ``BUD-<PREFIX>-0001`` (equivalent to the QGIS
        ``concat('BUD-MIN-', lpad(@row_number, 4, '0'))`` expression). ``prefix`` is the
        already-``BUD-``-qualified token from :data:`EVIDENCE_LAYERS`, e.g. ``BUD-MIN``.
        """
        return f"{prefix}-{row_number:04d}"

    # ------------------------------------------------------------------ #
    # AOI (Phase 01 licence boundary)
    # ------------------------------------------------------------------ #

    def _load_boundary_aoi(self, ctx: RunContext):
        cfg = ctx.config
        name = naming.data_name(
            cfg.data_prefix,
            f"{cfg.project.license_code}_LicenseBoundary",
            crs_or_param=naming.epsg_tag(cfg.target_epsg),
            version=1,
            ext="gpkg",
        )
        path = ctx.phase_dir("01") / "05_KMZ_KML_to_GPKG" / name
        if not path.exists():
            return None
        return vector_io.read_layer(path, "license_boundary")

    # ------------------------------------------------------------------ #
    # Step 1 — exact source traceability over sealed Phase 00 copies
    # ------------------------------------------------------------------ #

    def _emit_source_traceability(
        self,
        ctx: RunContext,
        pdir: Path,
        result: PhaseResult,
    ) -> None:
        trace = create_phase03_source_traceability(
            phase03_run_id=ctx.run_id,
            phase00_source_run_id=ctx.source_run_id_for("00"),
            phase00_root=ctx.phase_dir("00"),
            records=self.records(ctx),
            # Each area seals its own source set under its own component. Buduunkhad resolves to
            # the original identifier, so records already sealed under it keep validating.
            component=phase03_source_trace_component(str(ctx.config.storage_path)),
        )
        folder = pdir / "12_Phase3_QAQC_and_Handover"
        json_path = folder / f"{ctx.config.register_prefix}_Phase3_Source_Traceability.json"
        write_phase03_source_traceability(trace, json_path)
        result.add_output(json_path)
        rows = [item.model_dump(mode="json") for item in trace.records]
        xlsx_path = folder / naming.register_name(
            ctx.config.register_prefix,
            "Phase3_Source_Traceability_Register",
            ext="xlsx",
            version=1,
        )
        registers.write_table_xlsx(
            rows,
            _SOURCE_TRACE_COLUMNS,
            xlsx_path,
            sheet_title="Source Traceability",
        )
        result.add_output(xlsx_path)
        self._source_traceability = trace

    # ------------------------------------------------------------------ #
    # Step 7 — CMCS/MRPAM 5/10/20/25 km buffer
    # ------------------------------------------------------------------ #

    def _build_cmcs_buffer(
        self, ctx: RunContext, pdir: Path, evidence_path: Path, result: PhaseResult
    ) -> None:
        cfg = ctx.config
        boundary = self._load_boundary_aoi(ctx)
        if boundary is None:
            self._notes.append("CMCS buffer skipped: Phase 01 licence boundary not found")
            return
        rings = vector_io.buffer_rings(boundary, CMCS_RINGS_M, cfg.target_epsg)
        rings["validation_status"] = HISTORICAL_VALIDATION
        rings["limitation"] = CMCS_LIMITATION
        self._cmcs_rings = len(rings)
        self._buffer_ok = True

        buffer_name = naming.data_name(
            cfg.data_prefix,
            "CMCS_MRPAM_Buffer_5km_10km_20km_25km",
            crs_or_param=naming.epsg_tag(cfg.target_epsg),
            version=1,
            ext="gpkg",
        )
        buffer_path = pdir / _CMCS_FOLDER / buffer_name
        vector_io.write_layer(rings, buffer_path, layer="cmcs_mrpam_buffer")
        result.add_output(buffer_path)

        # populate the evidence GPKG's buffer + license_boundary layers (schema-aligned, 32647)
        ring_geom = self._prepare_evidence_gdf(
            rings[["geometry"]].copy(),
            _CMCS_BUFFER_LAYER,
            target_epsg=cfg.target_epsg,
            evidence_type="buffer",
            limitation=CMCS_LIMITATION,
        )
        vector_io.write_layer(ring_geom, evidence_path, layer=_CMCS_BUFFER_LAYER, mode="a")

        boundary_geom = self._prepare_evidence_gdf(
            boundary[[boundary.geometry.name]].copy(),
            "license_boundary",
            target_epsg=cfg.target_epsg,
            input_no=str(cfg.boundary.input_no),
            evidence_type="boundary",
        )
        vector_io.write_layer(boundary_geom, evidence_path, layer="license_boundary", mode="a")

        # Step 7A (methodology v8/v9) — standalone 25 km near-occurrence coverage buffer.
        buf25 = vector_io.buffer_rings(boundary, [25000], cfg.target_epsg)
        buf25["validation_status"] = HISTORICAL_VALIDATION
        buf25["limitation"] = CMCS_LIMITATION
        buf25_name = naming.data_name(
            cfg.data_prefix,
            f"{cfg.project.license_code}_Buffer_25km",
            crs_or_param=naming.epsg_tag(cfg.target_epsg),
            version=1,
            ext="gpkg",
        )
        buf25_path = pdir / _CMCS_FOLDER / buf25_name
        vector_io.write_layer(buf25, buf25_path, layer="license_boundary_buffer_25km")
        result.add_output(buf25_path)

    # ------------------------------------------------------------------ #
    # Step 5 — #68 mineralized-point XLSX -> validated points
    # ------------------------------------------------------------------ #

    def _ingest_mineralized_points(
        self, ctx: RunContext, pdir: Path, evidence_path: Path, result: PhaseResult
    ) -> None:
        cfg = ctx.config
        try:
            rec = ctx.record_by_no(68)
        except KeyError:
            self._notes.append("#68 mineralized-point XLSX not in register; skipped")
            return
        wc = ctx.phase_dir("00") / rec.evidence_group / rec.filename
        ingest = vector_io.xlsx_points_with_provenance(
            wc,
            source_epsg=cfg.crs.source_geographic_epsg,
            target_epsg=cfg.target_epsg,
            projected_epsg=cfg.target_epsg,
        )
        if ingest is None:
            self._notes.append(
                f"#68 XLSX ingest skipped (missing working copy or no detectable coordinate "
                f"columns): {rec.filename}"
            )
            return
        raw_gdf = ingest.gdf
        self._point_ingest = ingest

        # The evidence GPKG keeps its fixed 14-column shared schema (geometry-only in), but the
        # #68 source attributes (occurrence id, commodity, rock, mineralization, ...) are preserved
        # into the occurrence registers rather than discarded.
        gdf = self._prepare_evidence_gdf(
            raw_gdf[[raw_gdf.geometry.name]].copy(),
            _MINERALIZED_LAYER,
            target_epsg=cfg.target_epsg,
            input_no=str(rec.no),
            scale="1:50k",
            evidence_type="occurrence",
            filename=rec.filename,
            source_group=rec.evidence_group,
        )
        self._mineralized_points = len(gdf)
        self._build_occurrence_rows(raw_gdf, gdf, rec, ingest)

        validated_name = naming.data_name(
            cfg.data_prefix,
            "Validated_Historical_Occurrence_Points",
            crs_or_param=naming.epsg_tag(cfg.target_epsg),
            version=1,
            ext="gpkg",
        )
        validated_path = pdir / "05_Local_Geology_Occurrence_1M50K" / validated_name
        vector_io.write_layer(gdf, validated_path, layer="Validated_Historical_Occurrence_Points")
        result.add_output(validated_path)
        vector_io.write_layer(gdf, evidence_path, layer=_MINERALIZED_LAYER, mode="a")

        # Step 7A (v8/v9) — 25 km near-occurrence coverage check on the ingested points.
        self._build_step7a_coverage(ctx, pdir, gdf, rec, result)

    def _build_occurrence_rows(
        self,
        raw_gdf,
        evidence_gdf,
        rec,
        ingest: vector_io.PointIngestResult,
    ) -> None:
        """Map #68 source attributes into the occurrence/coordinate/cross-reference register rows.

        The minted feature ids and reprojected coordinates come from ``evidence_gdf`` (positionally
        aligned with ``raw_gdf``); ``occurrence_name`` and ``commodity`` are picked from the source
        columns by alias, and every remaining source column is preserved verbatim in the
        cross-reference note so nothing from #68 is lost.
        """
        lower = {str(c).strip().lower(): c for c in raw_gdf.columns}

        def pick(keys: tuple[str, ...]) -> str | None:
            return next((lower[k] for k in keys if k in lower), None)

        name_col = pick(_OCC_NAME_KEYS)
        commodity_col = pick(_OCC_COMMODITY_KEYS)
        lon_col, lat_col = ingest.x_column, ingest.y_column
        consumed = {c for c in (name_col, commodity_col, lon_col, lat_col) if c}
        consumed.add(raw_gdf.geometry.name)
        extra_cols = [c for c in raw_gdf.columns if c not in consumed and str(c).strip() != "№"]

        feature_ids = list(evidence_gdf["feature_id"])
        reps = evidence_gdf.geometry.representative_point()
        xs, ys = list(reps.x), list(reps.y)
        raw = raw_gdf.reset_index(drop=True)

        def cell(row, col: str | None) -> str:
            if not col:
                return ""
            val = row[col]
            text = "" if val is None else str(val).strip()
            return "" if text.lower() == "nan" else text

        occ, coord, xref = [], [], []
        for i, fid in enumerate(feature_ids):
            row = raw.iloc[i]
            east, north = round(xs[i], 2), round(ys[i], 2)
            commodity = cell(row, commodity_col)
            extras = "; ".join(f"{c}={cell(row, c)}" for c in extra_cols if cell(row, c))
            occ.append(
                {
                    "feature_id": fid,
                    "occurrence_name": cell(row, name_col),
                    "commodity": commodity,
                    "easting_32647": east,
                    "northing_32647": north,
                    "source_scale": "1:50k",
                    "source_raw_input_no": rec.no,
                    "source_raw_filename": rec.filename,
                    "validation_status": HISTORICAL_VALIDATION,
                    "confidence": "Needs verification",
                    "limitation": HISTORICAL_LIMITATION,
                    "reviewer": "",
                }
            )
            raw_ll = f"{cell(row, lon_col)}, {cell(row, lat_col)}" if (lon_col and lat_col) else ""
            coord.append(
                {
                    "feature_id": fid,
                    "raw_lon_lat_or_xy": raw_ll,
                    "detected_crs": ingest.crs_description,
                    "reprojected_epsg32647": f"{east}, {north}",
                    "in_license_or_buffer": "",
                    "duplicate_check": "",
                    "decision": "Provisional — source cross-check pending",
                    "note": (
                        "Auto-ingested from #68 using the recorded configured CRS; verify "
                        "coordinates against #66 text / #67 register."
                    ),
                }
            )
            xref.append(
                {
                    "feature_id": fid,
                    "in_66_text": "",
                    "in_67_register": "",
                    "in_68_xlsx": "yes",
                    "coordinate_match": "",
                    "commodity_code": commodity,
                    "duplicate_flag": "",
                    "confidence_flag": "",
                    "note": extras,
                }
            )
        self._occurrence_rows, self._coord_qaqc_rows, self._xref_rows = occ, coord, xref

    # ------------------------------------------------------------------ #
    # Step 7A — 25 km near-occurrence coverage check (methodology v8/v9)
    # ------------------------------------------------------------------ #

    def _build_step7a_coverage(self, ctx, pdir, gdf, rec, result) -> None:
        """Distance of each ingested occurrence to the licence boundary + the within-25 km
        selection layer + coverage-check register rows.

        The methodology's regional ``BH_near_min_occurrences`` layer is a human/CMCS input; here
        the automatable check runs on the #68 points we ingest (all inside the licence, so all
        covered by the smallest ring — the register documents that honestly). When the regional
        near-occurrence layer is later dropped in as a human layer, the same check applies.
        """
        cfg = ctx.config
        boundary = self._load_boundary_aoi(ctx)
        if boundary is None or len(gdf) == 0:
            return
        merged = (
            boundary.geometry.union_all()
            if hasattr(boundary.geometry, "union_all")
            else boundary.geometry.unary_union
        )
        dist_m = gdf.geometry.distance(merged)
        self._build_coverage_rows(list(dist_m), rec)

        within25 = gdf[dist_m <= 25000]
        if len(within25):
            sel_name = naming.data_name(
                cfg.data_prefix,
                "near_mineral_occurrences_within_25km",
                crs_or_param=naming.epsg_tag(cfg.target_epsg),
                version=1,
                ext="gpkg",
            )
            sel_path = pdir / _CMCS_FOLDER / sel_name
            vector_io.write_layer(within25, sel_path, layer="near_mineral_occurrences_within_25km")
            result.add_output(sel_path)

    def _build_coverage_rows(self, distances_m: list[float], rec) -> None:
        rows: list[dict[str, object]] = []
        for i, orow in enumerate(self._occurrence_rows):
            dm = float(distances_m[i]) if i < len(distances_m) else float("nan")
            km = round(dm / 1000.0, 3)
            w20, w25 = dm <= 20000, dm <= 25000
            covered = (
                "<=5km"
                if dm <= 5000
                else "<=10km"
                if dm <= 10000
                else "<=20km"
                if dm <= 20000
                else "<=25km"
                if dm <= 25000
                else ">25km"
            )
            rows.append(
                {
                    "feature_id": orow.get("feature_id", ""),
                    "occurrence_name": orow.get("occurrence_name", ""),
                    "commodity": orow.get("commodity", ""),
                    "easting_32647": orow.get("easting_32647", ""),
                    "northing_32647": orow.get("northing_32647", ""),
                    "distance_to_boundary_km": km,
                    "within_20km": "yes" if w20 else "no",
                    "within_25km": "yes" if w25 else "no",
                    "covered_by_ring": covered,
                    "source_raw_input_no": rec.no,
                    "validation_status": HISTORICAL_VALIDATION,
                    "note": (
                        "Within 25 km but NOT 20 km — Step 7A coverage extension"
                        if (w25 and not w20)
                        else CMCS_LIMITATION
                    ),
                }
            )
        self._coverage_rows = rows

    # ------------------------------------------------------------------ #
    # Step 8 — ingest registered and explicitly selected support evidence
    # ------------------------------------------------------------------ #

    @staticmethod
    def _area_feature_ids(ctx: RunContext, layer: str, start: int, count: int) -> list[str] | None:
        prefix = next(spec[2] for spec in EVIDENCE_LAYERS if spec[0] == layer)
        if not prefix:
            return None
        if str(ctx.config.storage_path) != "buduunkhad" and prefix.startswith("BUD-"):
            prefix = f"{ctx.config.project.data_prefix_code}-{prefix.removeprefix('BUD-')}"
        return [f"{prefix}-{number:04d}" for number in range(start, start + count)]

    def _ingest_registered_layers(
        self,
        ctx: RunContext,
        pdir: Path,
        evidence_path: Path,
        result: PhaseResult,
    ) -> None:
        """Consume machine-readable geology assigned to Phase 03 by the input register."""

        support_path = (
            pdir
            / "06_Source_Materials_and_Prospectivity"
            / naming.data_name(
                ctx.config.data_prefix,
                "Registered_Geological_Support",
                crs_or_param=naming.epsg_tag(ctx.config.target_epsg),
                version=1,
                ext="gpkg",
            )
        )
        support_written = False
        for record in self.records(ctx):
            suffix = Path(record.filename).suffix.casefold()
            role = record.processing_role
            if suffix == ".shp" and role in {
                "mapped-alteration-polygon",
                "mapped-mineralization-polygon",
            }:
                import geopandas as gpd

                source = ctx.phase00_input_path(record)
                raw = gpd.read_file(source)
                if raw.crs is None:
                    raise ValueError(f"registered vector input has no CRS: {record.filename}")
                raw = raw[raw.geometry.notna() & ~raw.geometry.is_empty].copy()
                if not len(raw):
                    self._notes.append(
                        f"Registered input #{record.no} contains no usable geometry: "
                        f"{record.filename}"
                    )
                    continue
                if role == "mapped-mineralization-polygon":
                    target = "prospectivity_target_zones_polygon"
                    existing = vector_io.read_layer(evidence_path, target)
                    start = len(existing) + 1
                    prepared = self._prepare_evidence_gdf(
                        raw,
                        target,
                        target_epsg=ctx.config.target_epsg,
                        input_no=str(record.no),
                        evidence_type="mapped mineralization zone",
                        filename=record.filename,
                        source_group=record.evidence_group,
                        limitation=(
                            "Mapped field mineralization zone; geometry and interpretation "
                            "require field and analytical confirmation"
                        ),
                        feature_id_start=start,
                        replace_feature_ids=True,
                    )
                    vector_io.write_layer(prepared, evidence_path, layer=target, mode="a")
                    if target not in self._ingested_layers:
                        self._ingested_layers.append(target)
                    continue

                alteration = raw.to_crs(epsg=ctx.config.target_epsg)
                alteration["source_raw_input_no"] = str(record.no)
                alteration["source_raw_filename"] = record.filename
                alteration["source_group"] = record.evidence_group
                alteration["processing_phase"] = self.id
                alteration["evidence_type"] = "mapped alteration zone"
                alteration["validation_status"] = "Preliminary mapped support"
                alteration["limitation"] = (
                    "Mapped alteration zone; usable for desktop targeting and subject to "
                    "field and analytical confirmation"
                )
                vector_io.write_layer(
                    alteration,
                    support_path,
                    layer="mapped_alteration_polygon",
                    mode="a" if support_written else "w",
                )
                support_written = True
                if "mapped_alteration_polygon" not in self._ingested_layers:
                    self._ingested_layers.append("mapped_alteration_polygon")
                continue
            if suffix != ".gpkg":
                continue
            source = ctx.phase00_input_path(record)
            source_layers = vector_io.list_gpkg_layers(source)
            consumed_layers: set[str] = set()
            for source_layer, target in _REGISTERED_GEOLOGY_TARGETS.items():
                actual = next(
                    (name for name in source_layers if name.casefold() == source_layer.casefold()),
                    None,
                )
                if actual is None:
                    continue
                raw = vector_io.read_layer(source, actual)
                if "confidence" in raw:
                    raw["source_confidence"] = raw["confidence"]
                    raw = raw.drop(columns="confidence")
                existing = vector_io.read_layer(evidence_path, target)
                start = len(existing) + 1
                prepared = self._prepare_evidence_gdf(
                    raw,
                    target,
                    target_epsg=ctx.config.target_epsg,
                    input_no=str(record.no),
                    evidence_type="registered geological mapping",
                    filename=record.filename,
                    source_group=record.evidence_group,
                    limitation=(
                        "Preliminary digitised mapping; usable for desktop targeting and subject "
                        "to field verification"
                    ),
                    feature_id_start=start,
                    replace_feature_ids=True,
                )
                feature_ids = self._area_feature_ids(ctx, target, start, len(prepared))
                if feature_ids is not None:
                    prepared["feature_id"] = feature_ids
                existing_signatures = set(existing.geometry.to_wkb())
                fresh = prepared[~prepared.geometry.to_wkb().isin(existing_signatures)]
                if len(fresh):
                    vector_io.write_layer(fresh, evidence_path, layer=target, mode="a")
                    if target not in self._ingested_layers:
                        self._ingested_layers.append(target)
                consumed_layers.add(actual)

            for source_layer in _REGISTERED_ALTERATION_LAYERS:
                actual = next(
                    (name for name in source_layers if name.casefold() == source_layer.casefold()),
                    None,
                )
                if actual is None:
                    continue
                alteration = vector_io.read_layer(source, actual).to_crs(
                    epsg=ctx.config.target_epsg
                )
                alteration = alteration[alteration.geometry.notna()].copy()
                alteration = alteration[~alteration.geometry.is_empty].reset_index(drop=True)
                if len(alteration):
                    prefix = (
                        "BUD-ALT"
                        if str(ctx.config.storage_path) == "buduunkhad"
                        else f"{ctx.config.project.data_prefix_code}-ALT"
                    )
                    alteration["feature_id"] = [
                        f"{prefix}-{index:04d}" for index in range(1, len(alteration) + 1)
                    ]
                    alteration["source_raw_input_no"] = str(record.no)
                    alteration["source_raw_filename"] = record.filename
                    alteration["source_group"] = record.evidence_group
                    alteration["processing_phase"] = self.id
                    alteration["validation_status"] = "Preliminary mapped support"
                    alteration["limitation"] = (
                        "Preliminary digitised alteration; usable for desktop targeting and "
                        "subject to field verification"
                    )
                    vector_io.write_layer(
                        alteration,
                        support_path,
                        layer="mapped_alteration_polygon",
                        mode="a" if support_written else "w",
                    )
                    support_written = True
                    if "mapped_alteration_polygon" not in self._ingested_layers:
                        self._ingested_layers.append("mapped_alteration_polygon")
                consumed_layers.add(actual)

            ignored = {
                name
                for name in source_layers
                if name.casefold() in {"license_boundary", "license_boundary_1km_buffer"}
            }
            consumed_layers.update(ignored)
            unresolved = sorted(set(source_layers) - consumed_layers)
            if unresolved:
                self._notes.append(
                    f"Registered input #{record.no}: retained but did not map unrecognized "
                    f"layer(s) into the Phase 03 schema: {', '.join(unresolved)}"
                )
        if support_written:
            result.add_output(support_path)

    def _ingest_configured_field_source(
        self, ctx: RunContext, evidence_path: Path
    ) -> tuple[Path, ...]:
        """Ingest an explicitly configured field campaign and retain its delivered layers."""

        import fiona
        import geopandas as gpd
        import pandas as pd

        root = ctx.config.phase03_field_root
        if root is None:
            return ()
        root = Path(root)
        if not root.is_dir():
            raise ValueError(f"configured Phase 03 field source does not exist: {root}")

        waypoints = []
        tracks = []
        sources = sorted(root.rglob("*.gpx"))
        for source in sources:
            try:
                layers = set(fiona.listlayers(source))
                if "waypoints" in layers:
                    frame = gpd.read_file(source, layer="waypoints")
                    if len(frame):
                        frame["source_file"] = source.relative_to(root).as_posix()
                        waypoints.append(frame)
                if "tracks" in layers:
                    frame = gpd.read_file(source, layer="tracks")
                    if len(frame):
                        frame["source_file"] = source.relative_to(root).as_posix()
                        tracks.append(frame)
            except Exception as exc:
                raise ValueError(f"configured GPX source is unreadable: {source}: {exc}") from exc

        def combine(frames):
            if not frames:
                return None
            combined = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                pd.concat(frames, ignore_index=True),
                geometry="geometry",
                crs=frames[0].crs,
            )
            combined = combined[combined.geometry.notna() & ~combined.geometry.is_empty].copy()
            combined["_geometry_key"] = combined.geometry.to_wkb(hex=True)
            return combined.drop_duplicates("_geometry_key").drop(columns="_geometry_key")

        waypoint_frame = combine(waypoints)
        track_frame = combine(tracks)

        def append(frame, layer: str, evidence_type: str, limitation: str) -> int:
            if frame is None or not len(frame):
                return 0
            existing = vector_io.read_layer(evidence_path, layer)
            start = len(existing) + 1
            prefix = next(spec[2] for spec in EVIDENCE_LAYERS if spec[0] == layer)
            if str(ctx.config.storage_path) != "buduunkhad" and prefix.startswith("BUD-"):
                prefix = f"{ctx.config.project.data_prefix_code}-{prefix.removeprefix('BUD-')}"
            prepared_source = frame.copy()
            prepared_source["feature_id"] = [
                f"{prefix}-{number:04d}" for number in range(start, start + len(frame))
            ]
            prepared = self._prepare_evidence_gdf(
                prepared_source,
                layer,
                target_epsg=ctx.config.target_epsg,
                evidence_type=evidence_type,
                filename="configured GPX field campaign",
                source_group="Phase 03 configured field source",
                limitation=limitation,
                feature_id_start=start,
                replace_feature_ids=True,
                validation_status="Executed contractor field campaign",
                confidence="Medium",
            )
            area_ids = self._area_feature_ids(ctx, layer, start, len(prepared))
            if area_ids is not None:
                prepared["feature_id"] = area_ids
            vector_io.write_layer(prepared, evidence_path, layer=layer, mode="a")
            if layer not in self._ingested_layers:
                self._ingested_layers.append(layer)
            return len(prepared)

        route_count = append(
            track_frame,
            "source_material_route_line",
            "executed field traverse",
            "Recorded GNSS traverse; route access does not establish vehicle suitability or "
            "seasonal safety",
        )
        observation_count = append(
            waypoint_frame,
            "source_material_observation_point",
            "field waypoint observation",
            "Waypoint labels are retained exactly; unlabeled or coded points require field-log "
            "reconciliation",
        )

        occurrence_count = 0
        if waypoint_frame is not None and "name" in waypoint_frame:
            labels = waypoint_frame["name"].fillna("").astype(str)

            def names_mineral_occurrence(value: str) -> bool:
                tokens = set(re.sub(r"[^a-z0-9]+", " ", value.casefold()).split())
                return bool(
                    "au" in tokens
                    or "occur" in tokens
                    or "qv" in tokens
                    or ("q" in tokens and bool(tokens & {"mag", "vein"}))
                )

            mineralized = waypoint_frame[labels.map(names_mineral_occurrence)].copy()
            occurrence_count = append(
                mineralized,
                "mineral_occurrences_point",
                "labelled mineral occurrence",
                "Occurrence classification follows the supplied waypoint label only; commodity, "
                "geometry and significance require field-log and assay reconciliation",
            )

        boundary = self._load_boundary_aoi(ctx)
        delivered = field_deliveries.read_field_delivery(
            root,
            target_epsg=ctx.config.target_epsg,
            boundary=boundary,
        )
        support_path = (
            evidence_path.parents[1]
            / "06_Source_Materials_and_Prospectivity"
            / ctx.data_name(
                "Registered_Geological_Support",
                crs_or_param=f"EPSG{ctx.config.target_epsg}",
                ext="gpkg",
            )
        )
        # Registered geology and field deliveries share this package within one phase run.
        support_written = support_path.is_file()
        canonical: dict[str, list] = {}
        mapped_alteration = []
        mapped_geochemistry = []

        for item in delivered:
            frame = item.frame
            if len(frame):
                vector_io.write_layer(
                    frame,
                    support_path,
                    layer=item.support_layer,
                    mode="a" if support_written else "w",
                )
                support_written = True
            role = item.evidence_role
            if role == "mapped_alteration_polygon":
                mapped_alteration.append(frame)
            elif role == "mapped_geochemical_anomaly_polygon":
                identity = field_deliveries.geochemical_identity(item.source)
                enriched = frame.copy()
                if identity is not None:
                    enriched["element"], enriched["threshold"], enriched["threshold_unit"] = (
                        identity[0],
                        identity[1],
                        identity[2],
                    )
                mapped_geochemistry.append(enriched)
            elif role == "mixed_structure_line":
                type_column = next(
                    (column for column in frame.columns if str(column).casefold() == "type"),
                    None,
                )
                if type_column is None:
                    canonical.setdefault("dyke_vein_line", []).append(frame)
                else:
                    fault = (
                        frame[type_column].astype(str).str.contains("fault", case=False, na=False)
                    )
                    canonical.setdefault("faults_structures_line", []).append(frame[fault])
                    canonical.setdefault("dyke_vein_line", []).append(frame[~fault])
            elif role in {name for name, _geometry, _prefix in EVIDENCE_LAYERS}:
                canonical.setdefault(role, []).append(frame)

            if item.invalid_geometries or item.null_geometries or item.clipped_features:
                self._notes.append(
                    f"{item.relative_path}: repaired {item.invalid_geometries} invalid, removed "
                    f"{item.null_geometries} null, retained {item.retained_features}/"
                    f"{item.source_features}, and clipped {item.clipped_features} feature(s) "
                    "to the licence."
                )

        def combined(frames):
            available = [frame for frame in frames if len(frame)]
            if not available:
                return None
            return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                pd.concat(available, ignore_index=True, sort=False),
                geometry="geometry",
                crs=available[0].crs,
            )

        for frames, layer_name in (
            (mapped_alteration, "mapped_alteration_polygon"),
            (mapped_geochemistry, "mapped_geochemical_anomaly_polygon"),
        ):
            merged = combined(frames)
            if merged is None:
                continue
            vector_io.write_layer(
                merged,
                support_path,
                layer=layer_name,
                mode="a" if support_written else "w",
            )
            support_written = True

        routed_counts: dict[str, int] = {}
        for layer, frames in sorted(canonical.items()):
            merged = combined(frames)
            if merged is None:
                continue
            routed_counts[layer] = append(
                merged,
                layer,
                "executed contractor field evidence",
                "Received contractor field/interpreted evidence; geometries repaired and clipped "
                "to the licence; analytical and interpretive claims remain source-attributed",
            )

        self._notes.append(
            f"Configured field source consumed {len(sources)} GPX and {len(delivered)} shapefile "
            f"source(s): {route_count} GPX route(s), {observation_count} GPX waypoint(s), "
            f"{occurrence_count} labelled GPX occurrence(s); canonical routing "
            + ", ".join(f"{layer} {count}" for layer, count in routed_counts.items())
            + "."
        )
        return (support_path,) if support_written else ()

    def _ingest_human_layers(self, ctx: RunContext, evidence_path: Path) -> None:
        """Ingest exact manifest-authorized layers; directory proximity has no authority."""

        layer_names = {name for name, _geom, _pref in EVIDENCE_LAYERS}
        reserved = {_CMCS_BUFFER_LAYER, _MINERALIZED_LAYER, "license_boundary"}
        next_feature_number: dict[str, int] = {}
        # One source layer is often catalogued more than once, each registration copying the
        # geometry into its own intake artifact - so the bytes differ while the ground does not,
        # and selection cannot tell them apart. Appending both put 33 faults in as 66 and 80
        # observations as 160, and the scoring grid rewarded a cell once per copy.
        #
        # Geometry alone is the key. The provenance columns this phase stamps - feature id,
        # source group, limitation - are deliberately different for each registration, so any
        # comparison that included them would find nothing to collapse.
        written_geometry: dict[str, set[bytes]] = {}
        for target in layer_names - reserved:
            existing = vector_io.read_layer(evidence_path, target)
            if len(existing):
                written_geometry[target] = set(existing.geometry.to_wkb())
                next_feature_number[target] = len(existing) + 1
        selected = ctx.evidence_for("03", mode=EvidenceExecutionMode.SUPPORT_EVIDENCE)
        for resolved in selected:
            record = resolved.record
            self._selected_role_counts[record.evidence_role] = (
                self._selected_role_counts.get(record.evidence_role, 0) + 1
            )
            self._selected_role_evidence.setdefault(record.evidence_role, []).append(
                record.evidence_id
            )
            resolved.verify_current_artifact()
            target = record.target_layer_name
            if target is None and record.evidence_role in _STANDALONE_PHASE03_ROLES:
                self._standalone_evidence.append(resolved)
                self._notes.append(
                    "Selected support evidence remains standalone because the adopted 17-layer "
                    f"schema has no canonical target for {record.evidence_role.value}: "
                    f"{record.evidence_id}:{record.layer_name}"
                )
                continue
            if (
                target is None
                or target not in layer_names
                or target in reserved
                or not phase03_target_accepts(target, record.evidence_role)
            ):
                raise ValueError(
                    f"evidence {record.evidence_id} has no permitted Phase 03 target layer"
                )
            gdf = vector_io.read_layer(resolved.artifact, record.layer_name)
            resolved.verify_current_artifact()
            feature_id_start = next_feature_number.get(target, 1)
            gdf = self._prepare_evidence_gdf(
                gdf,
                target,
                target_epsg=ctx.config.target_epsg,
                evidence_type=record.evidence_role.value,
                filename=resolved.artifact.name,
                source_group=(
                    f"manifest:{resolved.manifest_id[:24]}:{sha256_value(record.evidence_id)[:24]}"
                ),
                limitation="; ".join(record.limitations) or HISTORICAL_LIMITATION,
                feature_id_start=feature_id_start,
                replace_feature_ids=True,
            )
            feature_ids = self._area_feature_ids(ctx, target, feature_id_start, len(gdf))
            if feature_ids is not None:
                gdf["feature_id"] = feature_ids
            seen = written_geometry.setdefault(target, set())
            signature = gdf.geometry.to_wkb()
            fresh = gdf[~signature.isin(seen)]
            repeated = len(gdf) - len(fresh)
            if repeated:
                self._notes.append(
                    f"{target}: dropped {repeated} feature(s) from {record.evidence_id} already "
                    "present from an earlier registration of the same geometry."
                )
            if not len(fresh):
                continue
            seen.update(signature[~signature.isin(seen)])
            next_feature_number[target] = feature_id_start + len(fresh)
            vector_io.write_layer(fresh, evidence_path, layer=target, mode="a")
            if target not in self._ingested_layers:
                self._ingested_layers.append(target)

    def _refresh_layer_feature_counts(self, evidence_path: Path) -> None:
        """Measure content separately from schema presence."""

        counts: dict[str, int] = {}
        for layer, _geometry, _prefix in EVIDENCE_LAYERS:
            counts[layer] = len(vector_io.read_layer(evidence_path, layer))
        self._layer_feature_counts = counts

    def _content_domain_status(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        populated: list[str] = []
        empty: list[str] = []
        for domain, layers in _CONTENT_DOMAINS.items():
            if any(self._layer_feature_counts.get(layer, 0) > 0 for layer in layers):
                populated.append(domain)
            else:
                empty.append(domain)
        return tuple(populated), tuple(empty)

    def _correct_mislabelled_degrees(self, gdf, layer: str, *, target_epsg: int):
        """Reproject a layer whose coordinates contradict the projected CRS it declares.

        A metre CRS cannot hold values inside the geographic domain, so a layer declaring
        EPSG:32647 while carrying degrees is mislabelled rather than located near the origin.
        Reprojecting from the geographic interpretation is the only reading that puts the features
        anywhere real; leaving them as declared plots them thousands of kilometres away. The
        correction is recorded so the delivered package states that it happened.
        """

        if gdf.empty or gdf.crs is None or gdf.crs.is_geographic:
            return gdf
        bounds = gdf.total_bounds
        if not all(abs(float(value)) < 1e5 for value in bounds):
            return gdf
        if not (abs(bounds[0]) <= 180 and abs(bounds[1]) <= 90):
            raise ValueError(
                f"evidence layer '{layer}' declares EPSG:{target_epsg} but its coordinates are "
                f"neither projected nor geographic: {[round(float(v), 4) for v in bounds]}"
            )
        corrected = gdf.set_crs(epsg=_GEOGRAPHIC_EPSG, allow_override=True).to_crs(epsg=target_epsg)
        self._notes.append(
            f"Corrected '{layer}': {len(gdf)} feature(s) declared EPSG:{target_epsg} but held "
            f"degrees; reprojected from EPSG:{_GEOGRAPHIC_EPSG}."
        )
        self._coordinate_corrections.append(layer)
        return corrected

    def _prepare_evidence_gdf(
        self,
        gdf,
        layer: str,
        *,
        target_epsg: int = 0,
        input_no: str = "",
        scale: str = "",
        evidence_type: str = "",
        filename: str = "",
        source_group: str = "",
        limitation: str = HISTORICAL_LIMITATION,
        feature_id_start: int = 1,
        replace_feature_ids: bool = False,
        validation_status: str = HISTORICAL_VALIDATION,
        confidence: str = "Needs verification",
    ):
        """Enforce ``target_epsg``, promote to the layer's Multi* geometry, stamp mandatory
        provenance fields, mint ``feature_id`` where missing/blank, and reindex to *exactly* the
        evidence schema columns + geometry so appending aligns by name (fiona/pyogrio otherwise
        matches positionally and scrambles values across columns)."""
        import geopandas as gpd
        from shapely import force_2d
        from shapely.geometry import (
            LineString,
            MultiLineString,
            MultiPoint,
            MultiPolygon,
            Point,
            Polygon,
        )

        gdf = gdf.reset_index(drop=True).copy()
        _, geom_type, prefix = next(spec for spec in EVIDENCE_LAYERS if spec[0] == layer)

        # invariant #4: every deliverable is EPSG:32647. Human-digitized layers may arrive in any
        # identified CRS and are reprojected. A missing CRS is ambiguous and must fail closed.
        if target_epsg and gdf.crs is not None and gdf.crs.to_epsg() != target_epsg:
            gdf = gdf.to_crs(epsg=target_epsg)
        elif target_epsg and gdf.crs is None:
            raise ValueError(
                f"human evidence layer '{layer}' has no CRS; explicit source CRS is required"
            )
        if target_epsg:
            gdf = self._correct_mislabelled_degrees(gdf, layer, target_epsg=target_epsg)

        # promote to the layer's declared Multi* type so appends match the schema (no pyogrio warning)
        def _multi(g):
            if isinstance(g, Polygon):
                return MultiPolygon([g])
            if isinstance(g, LineString):
                return MultiLineString([g])
            if isinstance(g, Point):
                return MultiPoint([g])
            return g

        if gdf.geometry.name != "geometry":
            gdf = gdf.rename_geometry("geometry")
        gdf["geometry"] = gpd.GeoSeries(  # ty: ignore[no-matching-overload]
            [_multi(g) for g in force_2d(gdf.geometry.to_numpy())], index=gdf.index, crs=gdf.crs
        )

        def setdefault(col: str, value: object) -> None:
            if (
                col not in gdf
                or gdf[col].isna().all()
                or (gdf[col].astype(str).str.strip() == "").all()
            ):
                gdf[col] = value

        blank_ids = (
            "feature_id" not in gdf
            or gdf["feature_id"].isna().all()
            or (gdf["feature_id"].astype(str).str.strip() == "").all()
        )
        if prefix and (blank_ids or replace_feature_ids):
            gdf["feature_id"] = [
                self.feature_id(prefix, feature_id_start + i) for i in range(len(gdf))
            ]
        setdefault("feature_id", "")
        setdefault("source_raw_input_no", input_no)
        setdefault("source_raw_filename", filename)
        setdefault("source_group", source_group)
        setdefault("processing_phase", self.id)
        setdefault("source_scale", scale or _declared_source_scale(gdf))
        gdf["geometry_type"] = geom_type.lower().replace("multi", "")
        setdefault("evidence_type", evidence_type)
        setdefault("validation_status", validation_status)
        setdefault("confidence", confidence)
        setdefault("limitation", limitation)
        setdefault("processing_version", naming.version_tag(1))
        setdefault("reviewer", "")
        # ``review_date`` is retained for the adopted 14-column legacy schema, but processing is
        # not a human review. Leave it empty until a genuine named review supplies the date.
        setdefault("review_date", "")

        reviewers = gdf["reviewer"].fillna("").astype(str).str.strip()
        review_dates = gdf["review_date"].fillna("").astype(str).str.strip()
        if ((reviewers == "") != (review_dates == "")).any():
            raise ValueError("reviewer and review_date must both be present or both be empty")

        self._capture_source_attributes(gdf, layer)
        return gdf[[*EVIDENCE_FIELDS.keys(), "geometry"]]

    def _capture_source_attributes(self, gdf, layer: str) -> None:
        """Keep what the schema is about to drop, keyed to the feature it describes.

        The 14-column evidence schema is a shared contract and widening it would change every
        layer built on it, so a geology polygon's ``unit_code``, ``Lithology`` and ``age`` are
        projected away. Discarding them outright loses the only record of what rock a feature
        is. They are therefore relocated rather than dropped: the geometry layer keeps its fixed
        schema, and the source's own attributes travel beside it keyed by ``feature_id``.

        Everything the source declared is kept except the authoring GIS's own bookkeeping — the
        module cannot know which field a geologist will need, and guessing is how ``Lithology``
        came to be lost in the first place.
        """

        schema_columns = {name.casefold() for name in EVIDENCE_FIELDS}
        extras = [
            column
            for column in gdf.columns
            if column != "geometry"
            and str(column).casefold() not in schema_columns
            and str(column).casefold() not in _BOOKKEEPING_COLUMNS
        ]
        if not extras:
            return
        # strict: a length mismatch would silently attach one feature's lithology to another,
        # which is worse than losing it.
        for feature_id, row in zip(
            gdf["feature_id"].astype(str), gdf[extras].to_dict("records"), strict=True
        ):
            values = {
                str(key).casefold(): "" if value is None else str(value).strip()
                for key, value in row.items()
            }
            if not any(values.values()):
                continue
            self._source_attributes.append(
                {"feature_id": feature_id, "evidence_layer": layer, **values}
            )

    def _write_source_attributes(self, evidence_path: Path) -> str | None:
        """Emit the captured attributes as an aspatial companion table."""

        if not self._source_attributes:
            return None
        import pandas as pd

        frame = pd.DataFrame(self._source_attributes).fillna("")
        leading = ["feature_id", "evidence_layer"]
        ordered = leading + sorted(name for name in frame.columns if name not in leading)
        vector_io.write_attribute_table(frame[ordered], evidence_path, SOURCE_ATTRIBUTE_LAYER)
        return SOURCE_ATTRIBUTE_LAYER

    # ------------------------------------------------------------------ #
    # schema + template emission
    # ------------------------------------------------------------------ #

    def _emit_evidence_schema(self, ctx: RunContext, pdir: Path, result: PhaseResult) -> Path:
        cfg = ctx.config
        name = naming.data_name(
            cfg.data_prefix,
            "Geological_Evidence_Layers",
            version=1,
            ext="gpkg",
        )
        path = pdir / "09_Geological_Evidence_Layers_GPKG" / name
        vector_io.create_evidence_gpkg(
            path,
            [(layer, geom) for layer, geom, _pref in EVIDENCE_LAYERS],
            EVIDENCE_FIELDS,
            cfg.target_epsg,
        )
        self._evidence_layers = vector_io.list_gpkg_layers(path)
        result.add_output(path)
        return path

    def _emit_templates(self, ctx: RunContext, pdir: Path, result: PhaseResult) -> None:
        cfg = ctx.config
        rp = cfg.register_prefix

        def reg(desc: str) -> str:
            return naming.register_name(rp, desc, ext="xlsx", version=1)

        def dat(desc: str) -> str:
            return naming.data_name(cfg.data_prefix, desc, version=1, ext="xlsx")

        tables: list[tuple[Path, list[str], list[dict[str, object]], str]] = [
            (
                pdir / "02_Tectonic_Terrane_Context" / reg("Tectonic_Terrane_Context_Register"),
                _TECTONIC_COLUMNS,
                [],
                "Tectonic Terrane",
            ),
            (
                pdir
                / "03_Regional_Metallogenic_1M500K"
                / reg("L47B_RegionalMetallogenic_Legend_Dictionary"),
                _LEGEND_COLUMNS,
                [],
                "Metallogenic Legend",
            ),
            (
                pdir
                / "03_Regional_Metallogenic_1M500K"
                / reg("RegionalMetallogenic_Evidence_Register"),
                _METALLOGENIC_EVIDENCE_COLUMNS,
                [],
                "Metallogenic Evidence",
            ),
            (
                pdir
                / "04_Regional_Geology_Mineral_1M200K"
                / reg("Regional_Geology_Mineral_Legend_Dictionary"),
                _LEGEND_COLUMNS,
                [],
                "Geology Legend",
            ),
            (
                pdir / "05_Local_Geology_Occurrence_1M50K" / reg("Mineral_Occurrences_Register"),
                _OCCURRENCE_REGISTER_COLUMNS,
                self._occurrence_rows,
                "Mineral Occurrences",
            ),
            (
                pdir
                / "07_Occurrence_Register_and_Coordinate_QAQC"
                / reg("Occurrence_CrossReference"),
                _OCCURRENCE_XREF_COLUMNS,
                self._xref_rows,
                "Occurrence XRef",
            ),
            (
                pdir
                / "07_Occurrence_Register_and_Coordinate_QAQC"
                / reg("Occurrence_Coordinate_QAQC_Log"),
                _COORDINATE_QAQC_COLUMNS,
                self._coord_qaqc_rows,
                "Coordinate QAQC",
            ),
            (
                pdir / _CMCS_FOLDER / reg("CMCS_Nearest_Deposit_Register"),
                _CMCS_NEAREST_COLUMNS,
                [],
                "CMCS Nearest Deposit",
            ),
            (
                pdir / _CMCS_FOLDER / reg("25km_Near_Occurrence_Coverage_Check_Register"),
                _STEP7A_COVERAGE_COLUMNS,
                self._coverage_rows,
                "25km Coverage Check",
            ),
            (
                pdir
                / "10_Preliminary_Deposit_Model_03A"
                / dat("preliminary_deposit_model_evidence_table"),
                _EVIDENCE_TABLE_COLUMNS,
                self._deposit_model_rows(),
                "Deposit Model Evidence",
            ),
            (
                pdir
                / "10_Preliminary_Deposit_Model_03A"
                / dat("deposit_model_candidate_score_matrix"),
                _SCORE_MATRIX_COLUMNS,
                self._score_matrix_rows(),
                "Score Matrix",
            ),
            (
                pdir
                / "11_Evidence_Scoring_and_DataGap"
                / reg("Phase3_DataGap_and_Validation_Priority"),
                _DATA_GAP_COLUMNS,
                self._data_gap_rows(),
                "Data Gap",
            ),
            (
                pdir
                / "11_Evidence_Scoring_and_DataGap"
                / reg("Phase3_Selected_Support_Evidence_Availability"),
                _SUPPORT_AVAILABILITY_COLUMNS,
                self._support_availability_rows(ctx),
                "Support Evidence",
            ),
        ]
        for path, columns, rows, title in tables:
            registers.write_table_xlsx(rows, columns, path, sheet_title=title)
            result.add_output(path)
            self._templates.append(path)

        # Preliminary Deposit Model .docx template
        docx_path = (
            pdir
            / "10_Preliminary_Deposit_Model_03A"
            / naming.data_name(cfg.data_prefix, "Preliminary_Deposit_Model", version=1, ext="docx")
        )
        _write_deposit_model_docx(docx_path, ctx)
        result.add_output(docx_path)
        self._templates.append(docx_path)

        # method note (guide framing + BUD- scheme + evidence rule). Written into the handover
        # folder (NOT 01_Input_Working_Copy, which publish excludes as a working-copy dir) so the
        # note ships in the published deliverable package.
        note_path = (
            pdir / "12_Phase3_QAQC_and_Handover" / f"{cfg.register_prefix}_Phase3_Method_Note.md"
        )
        note_path.parent.mkdir(parents=True, exist_ok=True)
        note_path.write_text(_PHASE3_NOTE, encoding="utf-8")
        result.add_output(note_path)
        self._templates.append(note_path)

    def _write_context_maps(
        self,
        ctx: RunContext,
        pdir: Path,
        evidence_path: Path,
        result: PhaseResult,
    ) -> None:
        cfg = ctx.config
        boundary = ()
        if not ctx.dry_run:
            boundary_gdf = self._load_boundary_aoi(ctx)
            if boundary_gdf is not None:
                boundary = tuple(boundary_gdf.geometry)
        for path in geology_synthesis.write_context_maps(
            pdir,
            evidence_path,
            self._evidence_layers,
            boundary,
            target_epsg=cfg.target_epsg,
            data_prefix=cfg.data_prefix,
            project_code=cfg.project.project_code,
            project_name=cfg.project.name,
            crs_label=cfg.crs.target_authority,
            run_id=ctx.run_id,
            dry_run=ctx.dry_run,
        ):
            result.add_output(path)

    def _write_synthesis_project(
        self,
        ctx: RunContext,
        pdir: Path,
        evidence_path: Path,
        result: PhaseResult,
    ) -> int:
        """The Phase 03 master project: every evidence layer, grouped by scale, over terrain.

        Phase 03's product is an argument, not a dataset - which deposit models the evidence
        currently supports, and what is missing. A geologist cannot assess that from a flat
        17-layer GeoPackage plus two PDFs; the layers have to be openable together, in an order
        that reflects how the evidence stacks, against the Phase 02 remote-sensing support and
        the terrain the structures sit on.
        """

        import os

        from mining_pipeline.products import qgis_project

        cfg = ctx.config
        qgz_path = (
            pdir
            / "12_Phase3_QAQC_and_Handover"
            / (f"{cfg.data_prefix}_Phase3_Geological_Synthesis_Master.qgz")
        )

        def rel(path: Path) -> str:
            return Path(os.path.relpath(path, qgz_path.parent)).as_posix()

        layers: list[qgis_project.QgzLayer] = []
        for layer, geometry, _prefix in EVIDENCE_LAYERS:
            if layer not in self._evidence_layers:
                continue
            count = self._layer_feature_counts.get(layer, 0)
            colour, size = geology_synthesis.SYNTHESIS_SYMBOLS[layer]
            if geometry.endswith("Polygon"):
                symbol = qgis_project.polygon_outline(
                    colour, size, dash=layer == _CMCS_BUFFER_LAYER
                )
            elif geometry.endswith("LineString"):
                symbol = qgis_project.line_symbol(colour, size)
            else:
                symbol = qgis_project.point_symbol(colour, size)
            layers.append(
                qgis_project.QgzLayer(
                    # An empty slot is a Phase 03 finding, not a broken layer - the data-gap
                    # register says the same thing in a spreadsheet nobody opens next to the map.
                    name=layer if count else f"{layer} - NO FEATURES",
                    source=f"{rel(evidence_path)}|layername={layer}",
                    geometry=geometry,
                    symbol=symbol,
                    visible=bool(count) and layer != _CMCS_BUFFER_LAYER,
                    group=geology_synthesis.SYNTHESIS_GROUPS[layer],
                )
            )

        terrain_name = self._append_phase02_support(ctx, layers, rel)
        qgis_project.write_layered_qgz(
            qgz_path,
            epsg=cfg.target_epsg,
            title=f"{cfg.project.name} Phase 3 Geological Synthesis Master",
            layers=layers,
            initial_extent=self._synthesis_extent(evidence_path),
            terrain_layer_name=terrain_name,
        )
        result.add_output(qgz_path)
        return len(layers)

    def _append_phase02_support(self, ctx: RunContext, layers: list, rel) -> str | None:
        """Add the Phase 02 support layers, and name the raster the 3D scene drapes onto.

        Phase 03 is the first phase where a 3D view earns its place: draping the 1:50k geology and
        the structural lines over terrain is how a geologist checks whether a fault trace follows a
        valley because it controls it or because the interpreter followed the valley. It stays a
        context view - Phase 03 has no cross sections and no measured geometry, so nothing here
        implies subsurface shape.
        """

        from mining_pipeline.core.terrain.drone_survey import display_range
        from mining_pipeline.products import qgis_project

        phase02 = ctx.optional_phase_dir("02")
        if phase02 is None or not phase02.is_dir():
            return None
        rasters = {p.name: p for p in phase02.rglob("*.tif")}
        vectors = {p.name: p for p in phase02.rglob("*.gpkg")}
        terrain_name: str | None = None

        for marker, display, ramp in geology_synthesis.PHASE02_SUPPORT:
            path = next((p for name, p in sorted(rasters.items()) if marker in name), None)
            if path is None:
                continue
            if ramp == "rgb":
                low, high = display_range(path, bands=(1, 2, 3))
                style = qgis_project.rgb_style(minimum=low, maximum=high)
            elif ramp is None:
                style = qgis_project.gray_style(*display_range(path))
            else:
                style = qgis_project.pseudocolor_style(*display_range(path), ramp=ramp)
            if terrain_name is None and "DEM" in marker and "Clip" in marker:
                terrain_name = display
            layers.append(
                qgis_project.QgzLayer(
                    name=display,
                    source=rel(path),
                    geometry="Raster",
                    provider="gdal",
                    visible=False,
                    group="08_PHASE2_SUPPORT",
                    raster_style=style,
                )
            )

        for marker, colour, width in geology_synthesis.PHASE02_SUPPORT_VECTORS:
            path = next((p for name, p in sorted(vectors.items()) if marker in name), None)
            if path is None:
                continue
            for layer_name in vector_io.list_gpkg_layers(path):
                gdf = vector_io.read_layer(path, layer_name)
                if gdf.empty:
                    continue
                layers.append(
                    qgis_project.QgzLayer(
                        name=layer_name,
                        source=f"{rel(path)}|layername={layer_name}",
                        geometry="MultiLineString",
                        symbol=qgis_project.line_symbol(colour, width),
                        visible=False,
                        group="08_PHASE2_SUPPORT",
                    )
                )
        return terrain_name

    def _synthesis_extent(self, evidence_path: Path):
        """Frame the canvas on the outermost context ring, falling back to the licence."""

        from mining_pipeline.products import qgis_project

        for layer in (_CMCS_BUFFER_LAYER, "license_boundary"):
            if self._layer_feature_counts.get(layer, 0) == 0:
                continue
            bounds = vector_io.read_layer(evidence_path, layer).total_bounds
            try:
                return qgis_project.QgzExtent(*(float(value) for value in bounds))
            except ValueError:
                continue
        return None

    def _deposit_model_rows(self) -> list[dict[str, object]]:
        return [
            {
                "candidate_model": model,
                "preliminary_confidence": conf,
                "supporting_evidence": "",
                "missing_evidence": "",
                "validation_work": "",
                "reviewer": "",
            }
            for model, conf in DEPOSIT_MODELS
        ]

    def _criterion_evidence(self) -> tuple[CriterionEvidence, ...]:
        """Measure what each 03A criterion actually has behind it after this run."""

        def from_layers(*layers: str) -> tuple[int, tuple[str, ...]]:
            counts = {name: self._layer_feature_counts.get(name, 0) for name in layers}
            populated = {name: n for name, n in counts.items() if n > 0}
            return sum(populated.values()), tuple(f"layer:{name}" for name in sorted(populated))

        def from_role(role: EvidenceRole) -> tuple[int, tuple[str, ...]]:
            ids = tuple(sorted(self._selected_role_evidence.get(role, ())))
            return len(ids), ids

        sources: dict[str, tuple[int, tuple[str, ...]]] = {
            "favorable-geology": from_layers(
                "geology_units_50k_polygon", "geology_units_200k_polygon"
            ),
            "structure-contact": from_layers(
                "faults_structures_line", "dyke_vein_line", "intrusive_contacts_line"
            ),
            "known-occurrence": from_layers(
                "mineral_occurrences_point", "mineralized_points_point"
            ),
            "historical-geochemistry": from_role(EvidenceRole.GEOCHEMICAL_ANOMALY),
            "metallogenic-context": from_layers(
                "metallogenic_zones_polygon", "ore_district_node_context_polygon"
            ),
            "remote-sensing-alteration": from_role(EvidenceRole.ALTERATION_SUPPORT),
            # Field mapping and pXRF are acquired in Phase 06, which this engine does not run.
            "field-pxrf": (0, ()),
            "access-workability": from_layers("source_material_route_line"),
        }
        items: list[CriterionEvidence] = []
        for criterion_id, criterion, maximum in DEPOSIT_MODEL_SCORING_CRITERIA:
            count, ids = sources[criterion_id]
            detail = (
                f"{count} feature(s) from {', '.join(ids)}"
                if ids
                else "no admitted evidence in this run"
            )
            items.append(CriterionEvidence(criterion_id, criterion, maximum, ids, count, detail))
        return tuple(items)

    def _observed_elements(self) -> tuple[str, ...]:
        """Distinct element tokens actually measured in the admitted geochemical anomalies."""

        found: set[str] = set()
        for resolved in self._standalone_evidence:
            if resolved.record.evidence_role is not EvidenceRole.GEOCHEMICAL_ANOMALY:
                continue
            try:
                gdf = vector_io.read_layer(resolved.artifact, resolved.record.layer_name)
            except Exception:  # noqa: BLE001 - a geochem layer that cannot be read adds no elements
                continue
            columns = [(str(name).casefold(), name) for name in gdf.columns]
            column = next(
                (
                    original
                    for prefix in _ELEMENT_COLUMN_PREFIXES
                    for lowered, original in columns
                    if lowered.startswith(prefix)
                ),
                None,
            )
            if column is None:
                continue
            for raw in gdf[column].dropna().astype(str):
                for token in raw.replace("/", ",").replace(";", ",").split(","):
                    value = token.strip()
                    if value and value.casefold() != "nan":
                        found.add(value)
        return tuple(sorted(found))

    def _deposit_model_scores(self) -> dict[str, tuple]:
        if self._model_scores is None:
            self._model_scores = score_deposit_models(
                self._criterion_evidence(),
                observed_elements=self._observed_elements(),
            )
        return self._model_scores

    def dominant_deposit_model(self) -> tuple[str, float]:
        """The best-supported candidate model and its rubric total out of 100."""

        scored = self._deposit_model_scores()
        model = max(scored, key=lambda name: deposit_model_total(scored[name]))
        return model, deposit_model_total(scored[model])

    def _score_matrix_rows(self) -> list[dict[str, object]]:
        scored = self._deposit_model_scores()
        rows: list[dict[str, object]] = []
        for index, (criterion, pts) in enumerate(SCORING_CRITERIA):
            row: dict[str, object] = {"criterion": criterion, "max_points": pts}
            for model, _conf in DEPOSIT_MODELS:
                row[model] = scored[model][index].proposed_points
            rows.append(row)
        total: dict[str, object] = {"criterion": "Total", "max_points": 100}
        for model, _conf in DEPOSIT_MODELS:
            total[model] = deposit_model_total(scored[model])
        rows.append(total)
        # The shares and points are expert priors. How often each model still leads when they
        # are redrawn says whether the lead is earned by evidence or by the chosen numbers.
        leads = deposit_model_stability(
            self._criterion_evidence(), observed_elements=self._observed_elements()
        )
        rows.append({"criterion": "Leads in redrawn weightings (share)", **leads})
        return rows

    def _support_availability_rows(self, ctx: RunContext) -> list[dict[str, object]]:
        rows: list[dict[str, object]] = []
        for resolved in ctx.evidence_for("03", mode=EvidenceExecutionMode.SUPPORT_EVIDENCE):
            record = resolved.record
            rows.append(
                {
                    "evidence_id": record.evidence_id,
                    "evidence_role": record.evidence_role.value,
                    "origin": record.origin.value,
                    "lifecycle_state": record.lifecycle_state.value,
                    "source_run_id": record.source_run_id,
                    "artifact_path": record.artifact_path,
                    "artifact_sha256": record.artifact_sha256,
                    "layer_name": record.layer_name,
                    "target_layer_name": record.target_layer_name or "",
                    "phase03_use": (
                        "standalone-support"
                        if record.target_layer_name is None
                        else "consolidated-legacy-schema-layer"
                    ),
                    "limitations": "; ".join(record.limitations),
                }
            )
        return rows

    def _data_gap_rows(self) -> list[dict[str, object]]:
        rows: list[dict[str, object]] = []
        if self._selected_role_counts.get(EvidenceRole.ALTERATION_SUPPORT, 0) == 0:
            rows.append(
                {
                    "gap_id": "P3-GAP-001",
                    "gap_type": "No selected alteration-support evidence manifest",
                    "related_input_or_layer": "Phase 02 ASTER/Sentinel/KOMPSAT derivatives",
                    "severity": "Medium",
                    "recommended_action": (
                        "Register an exact sealed Phase 02 alteration-support layer and select "
                        "its evidence manifest for the Phase 03 run."
                    ),
                    "validation_priority": "Medium",
                    "owner": "",
                    "status": "Open",
                }
            )
        if self._selected_role_counts.get(EvidenceRole.GEOCHEMICAL_ANOMALY, 0) == 0:
            rows.append(
                {
                    "gap_id": "P3-GAP-002",
                    "gap_type": "No selected historical geochemical-anomaly evidence manifest",
                    "related_input_or_layer": "Historical geochemistry/shlich/stream sediment",
                    "severity": "Medium",
                    "recommended_action": (
                        "Register the exact reviewed geochemical layer as standalone Phase 03 "
                        "support evidence."
                    ),
                    "validation_priority": "Medium",
                    "owner": "",
                    "status": "Open",
                }
            )
        _populated, empty = self._content_domain_status()
        if empty:
            rows.append(
                {
                    "gap_id": "P3-GAP-003",
                    "gap_type": "One or more required geological evidence domains are empty",
                    "related_input_or_layer": ", ".join(empty),
                    "severity": "High",
                    "recommended_action": (
                        "Complete source-specific extraction/review and select exact evidence "
                        "manifests for the empty domains."
                    ),
                    "validation_priority": "High",
                    "owner": "",
                    "status": "Open",
                }
            )
        rows.extend(self._empty_layer_gap_rows())
        return rows

    #: What an unfilled evidence layer costs the Phase 04 argument, and who has to fix it. Keyed by
    #: layer so the register names the work rather than the schema slot.
    _EMPTY_LAYER_GAPS: dict[str, tuple[str, str]] = {
        "tectonic_terrane_context_polygon": (
            "High",
            "Digitize the terrane/tectonic-zone boundaries from the 1:500,000 tectonic sources "
            "so the licence can be placed in a terrane.",
        ),
        "geology_units_200k_polygon": (
            "High",
            "Digitize the 1:200,000 units from the georeferenced regional sheet; without them the "
            "1:50,000 mapping has no regional lithological frame.",
        ),
        "intrusive_contacts_line": (
            "High",
            "Digitize intrusive contacts from the 1:50,000 sheet - intrusion-related Cu-Au-Mo and "
            "skarn models cannot be scored on contact control without them.",
        ),
        "prospectivity_target_zones_polygon": (
            "Medium",
            "Digitize the historical prospect polygons from the source reports so Phase 04 ranks "
            "against prior work instead of restarting from it.",
        ),
        "source_material_trench_pit_point": (
            "Medium",
            "Capture historical trench/pit locations from the source materials; they are the only "
            "record of where the ground has already been opened.",
        ),
        "cmcs_nearest_occurrences_point": (
            "Medium",
            "Load the CMCS/MRPAM occurrence extract for the 25 km context; the rings and the "
            "nearest-deposit register are both empty of external occurrences without it.",
        ),
    }

    def _empty_layer_gap_rows(self) -> list[dict[str, object]]:
        """One row per unfilled evidence layer.

        The domain-level row above reports a domain as populated when any of its layers has
        features, so a 162-polygon 1:50,000 map hides an empty 1:200,000 one and an empty intrusive
        -contacts layer hides behind 411 dykes. Those are exactly the gaps that decide whether a
        deposit model can be scored on contact control, so the register has to name them one by one.
        """

        rows: list[dict[str, object]] = []
        for index, (layer, _geometry, _prefix) in enumerate(EVIDENCE_LAYERS):
            if layer not in self._EMPTY_LAYER_GAPS:
                continue
            if self._layer_feature_counts.get(layer, 0) > 0:
                continue
            severity, action = self._EMPTY_LAYER_GAPS[layer]
            rows.append(
                {
                    "gap_id": f"P3-GAP-{100 + index:03d}",
                    "gap_type": "Evidence layer present in the schema but carrying no features",
                    "related_input_or_layer": layer,
                    "severity": severity,
                    "recommended_action": action,
                    "validation_priority": severity,
                    "owner": "",
                    "status": "Open",
                }
            )
        return rows

    def _write_technical_log(self, ctx: RunContext, pdir: Path, result: PhaseResult) -> None:
        cfg = ctx.config
        report = self.qaqc(ctx)
        log_path = (
            pdir
            / "12_Phase3_QAQC_and_Handover"
            / naming.register_name(
                cfg.register_prefix, "Phase3_Technical_Processing_Log", ext="xlsx", version=1
            )
        )
        report.write_xlsx(log_path)
        result.add_output(log_path)

    # ------------------------------------------------------------------ #

    def qaqc(self, ctx: RunContext) -> QAQCReport:
        report = new_report(self.id, self.name)
        if ctx.dry_run:
            report.add(
                "Phase 3 scaffolding created",
                "12 folders, all templates, deposit-model .docx and empty 17-layer evidence "
                "GPKG schema present (dry-run).",
                decision=Decision.PASS,
                note="Dry-run: no raw data ingested.",
            )
            return report

        layers_ok = len(self._evidence_layers) == len(EVIDENCE_LAYERS)
        populated_domains, empty_domains = self._content_domain_status()
        # Against the sources this phase actually selected, not against Buduunkhad's pinned count:
        # an area binding by its register's primary_phase column has a different number of them,
        # and comparing to 28 failed a traceability record that had bound every one of its inputs.
        selected_sources = len(self.records(ctx))
        source_trace_ok = (
            self._source_traceability is not None
            and len(self._source_traceability.records) == selected_sources
        )
        report.add(
            "Exact Phase 03 source traceability recorded",
            RECORDED_ACCEPTANCE,
            decision=Decision.PASS if source_trace_ok else Decision.FAIL,
            note=(
                f"Bound {len(self._source_traceability.records)} registered inputs to exact "
                f"Phase 00 source run {self._source_traceability.phase00_source_run_id}."
                if self._source_traceability is not None
                else "The exact Phase 00 source set was not recorded."
            ),
        )
        report.add(
            "Geology/structure/occurrence/prospectivity/metallogenic content in Master GIS "
            "(from #1-8, #53-72)",
            RECORDED_ACCEPTANCE,
            decision=Decision.PASS if not empty_domains else Decision.PENDING,
            note=(
                f"Populated domains: {', '.join(populated_domains) or 'none'}; "
                f"empty domains: {', '.join(empty_domains) or 'none'}. Schema presence is "
                "reported separately and does not satisfy evidence completeness."
            ),
        )
        coordinate_provenance = (
            self._point_ingest.crs_description
            if self._point_ingest is not None
            else "no point-coordinate ingest provenance"
        )
        report.add(
            "Occurrence / mineralized-point coordinate ingest provenance recorded",
            RECORDED_ACCEPTANCE,
            decision=Decision.PASS,
            note=(
                f"#68 ingested {self._point_ingest.accepted_row_count}/"
                f"{self._point_ingest.input_row_count} parsed point row(s); "
                f"{self._point_ingest.rejected_row_count} rejected; "
                f"{coordinate_provenance}; coordinate QA/QC log emitted."
                if self._mineralized_points and self._point_ingest is not None
                else "Coordinate QA/QC log emitted; #68 points ingested where available."
            ),
        )
        report.add(
            "CMCS/MRPAM 5/10/20/25 km buffer register ready",
            RECORDED_ACCEPTANCE,
            decision=Decision.PASS if self._buffer_ok else Decision.FAIL,
            note=(
                f"{self._cmcs_rings}-ring CMCS buffer built + nearest-deposit register template."
                if self._buffer_ok
                else "CMCS buffer NOT built: Phase 01 licence boundary missing (run Phase 01 first)."
            ),
        )
        report.add(
            "Step 7A — 25 km near-occurrence coverage check done",
            RECORDED_ACCEPTANCE,
            decision=Decision.PASS,
            note=(
                f"{len(self._coverage_rows)} occurrence(s) checked vs 20/25 km; standalone 25 km "
                "buffer + within-25 km selection + coverage register emitted."
                if self._coverage_rows
                else "25 km coverage register emitted as template (regional near-occurrence layer "
                "is a human/CMCS input)."
            ),
        )
        report.add(
            "Preliminary Deposit Model and score-matrix templates emitted",
            RECORDED_ACCEPTANCE,
            decision=Decision.PENDING,
            note="Template + 6-model evidence table + 8x6 score matrix emitted; missing values remain explicit data gaps until source evidence completes them.",
        )
        report.add(
            "Geology-scan georeferencing acceptance evidence complete",
            RECORDED_ACCEPTANCE,
            decision=Decision.PENDING,
            note=(
                "Source/target CRS, GCPs, transformation, residual/RMSE and derivative hashes are "
                "recorded when available; missing control evidence remains an accuracy data gap."
            ),
        )
        report.add(
            "Licence-boundary identity, CRS and topology acceptance complete",
            RECORDED_ACCEPTANCE,
            decision=Decision.PENDING,
            note=(
                "Exact bundle/derivative identity, parse, CRS, topology, measurements and buffers "
                "must pass deterministic validation; a separate reviewer attestation is optional "
                "for automated execution."
            ),
        )
        report.add(
            "All historical evidence stamped validation_status = 'Historical only'",
            "Every evidence feature carries validation_status/limitation (invariant #8).",
            decision=Decision.PASS,
            note="Stamped on ingested points/layers and CMCS buffer; empty layers carry the schema.",
        )
        report.add(
            "17-layer preliminary support-evidence schema/package emitted",
            RECORDED_ACCEPTANCE,
            decision=Decision.PASS if layers_ok else Decision.FAIL,
            note=(
                f"Preliminary support-evidence GPKG holds {len(self._evidence_layers)} schema "
                "layers; layer presence is not evidence completeness or scientific approval."
            ),
        )
        report.add(
            "Human-digitized geology/structure/occurrence layers ingested",
            RECORDED_ACCEPTANCE,
            decision=(
                Decision.PASS
                if {EvidenceRole.GEOLOGY, EvidenceRole.STRUCTURE} <= set(self._selected_role_counts)
                and "occurrence" in populated_domains
                else Decision.PENDING
            ),
            note=(
                f"Consolidated layers: {', '.join(sorted(set(self._ingested_layers))) or 'none'}; "
                f"selected roles: {', '.join(sorted(role.value for role in self._selected_role_counts)) or 'none'}."
                if self._ingested_layers or self._selected_role_counts
                else (
                    "No eligible reviewed layer was selected; complete QGIS review, register the "
                    "exact artifact in the evidence catalog, and rerun with its manifest selected."
                )
            ),
        )
        report.add(
            "Remote-sensing alteration support availability recorded",
            RECORDED_ACCEPTANCE,
            decision=(
                Decision.PASS
                if self._selected_role_counts.get(EvidenceRole.ALTERATION_SUPPORT, 0)
                else Decision.PENDING
            ),
            note=(
                f"{self._selected_role_counts.get(EvidenceRole.ALTERATION_SUPPORT, 0)} exact "
                "alteration-support evidence record(s) selected."
                if self._selected_role_counts.get(EvidenceRole.ALTERATION_SUPPORT, 0)
                else "No alteration-support evidence manifest was selected; the data-gap register "
                "does not claim that Phase 02 products are physically absent."
            ),
        )
        report.add(
            "Legend dictionaries + evidence/occurrence registers emitted",
            RECORDED_ACCEPTANCE,
            decision=Decision.PASS if self._templates else Decision.FAIL,
            note=f"{len(self._templates)} template/register artifact(s) written.",
        )
        return report


# --------------------------------------------------------------------------- #
# module-level helpers
# --------------------------------------------------------------------------- #


def _write_deposit_model_docx(path: Path, ctx: RunContext) -> Path:
    from docx import Document

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = Document()
    doc.add_heading("Preliminary Deposit Model (03A)", level=1)
    doc.add_paragraph(f"Project: {ctx.config.project.project_code} / {ctx.config.project.name}")
    doc.add_paragraph(f"License: {ctx.config.project.license_code}")
    doc.add_paragraph(f"Target CRS: {ctx.config.crs.target_authority}")
    doc.add_paragraph(
        "PRELIMINARY / HISTORICAL support only — not decision-grade, not ore proof. "
        "Remote sensing enters as support evidence (worth 10/100 in scoring)."
    )

    doc.add_heading("Candidate deposit models", level=2)
    table = doc.add_table(rows=1, cols=4)
    table.style = "Light Grid Accent 1"
    hdr = table.rows[0].cells
    for i, label in enumerate(
        ["Candidate model", "Preliminary confidence", "Supporting evidence", "Missing evidence"]
    ):
        hdr[i].text = label
    for model, conf in DEPOSIT_MODELS:
        cells = table.add_row().cells
        cells[0].text = model
        cells[1].text = conf
        cells[2].text = ""
        cells[3].text = ""

    doc.add_heading("100-point scoring rubric", level=2)
    stable = doc.add_table(rows=1, cols=2)
    stable.style = "Light Grid Accent 1"
    stable.rows[0].cells[0].text = "Criterion"
    stable.rows[0].cells[1].text = "Points"
    for criterion, pts in SCORING_CRITERIA:
        cells = stable.add_row().cells
        cells[0].text = criterion
        cells[1].text = str(pts)
    total = stable.add_row().cells
    total[0].text = "Total"
    total[1].text = "100"

    doc.add_heading("Confidence class", level=2)
    for line in [
        ">=70 High priority",
        "50-69 Moderate priority",
        "30-49 Low / conceptual",
        "<30 Insufficient evidence",
    ]:
        doc.add_paragraph(line, style="List Bullet")

    doc.save(str(path))
    return path


_PHASE3_NOTE = (
    "# Phase 03 / 03A — Geological, Metallogenic & CMCS Synthesis (orchestrated)\n\n"
    "The pipeline scaffolds the 12-folder tree, emits every register/template/schema, builds\n"
    "the CMCS 5/10/20/25 km context buffer off the Phase 01 licence boundary, ingests the #68\n"
    "mineralized-point XLSX (4326->32647) and exact manifest-authorized reviewed layers, and\n"
    "assembles the\n"
    "17-layer support-evidence schema/package in "
    "`Geological_Evidence_Layers_v01.gpkg`. Layer presence is not evidence completeness, "
    "evidence completeness; missing content is recorded as a data gap.\n\n"
    "**Evidence rule (non-negotiable):** every Phase 03 output is historical / contextual /\n"
    "preliminary support only — not decision-grade, not ore proof. Every feature records\n"
    '`validation_status = "Historical only"` and a `limitation` note; CMCS/MRPAM buffer hits\n'
    'are stamped "Context only — not proof of mineralization inside license".\n\n'
    "Optional specialist work in QGIS/Excel/Word may correct georeferencing, digitized features\n"
    "or the deposit-model matrix. Automated outputs retain exact source provenance and leave\n"
    "unavailable observations empty rather than fabricating them.\n\n"
    "**Feature IDs (Appendix A):** `BUD-<PREFIX>-0001` via `concat('BUD-MIN-', lpad(@row_number,\n"
    "4,'0'))`. Prefixes: BUD-MET / BUD-GEO200 / BUD-GEO50 / BUD-STR / BUD-MIN / BUD-TGT /\n"
    "BUD-OBS / BUD-RTE. (BUD-HM-AN / BUD-SS-AN are reserved for Phase 8/9 anomaly layers; the\n"
    "BUD-RC/CH/SOIL/STR sample IDs elsewhere are a different Phase-7/8 namespace.)\n"
)


PHASE = Phase03GeologySynthesis
