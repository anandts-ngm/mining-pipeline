"""Delineate and rank preliminary Phase 04 prospects from the Phase 03 evidence package."""

from __future__ import annotations

import math
from datetime import date
from pathlib import Path

from shapely.geometry.base import BaseGeometry

from mining_pipeline.core import geochem_grid, naming, pdf_map, registers, vector_io
from mining_pipeline.core.deposit_models import DEPOSIT_MODELS
from mining_pipeline.core.evidence_manifest import EvidenceExecutionMode, EvidenceRole
from mining_pipeline.core.qaqc import RECORDED_ACCEPTANCE, Decision, QAQCReport, new_report
from mining_pipeline.core.run_artifacts import sha256_file
from mining_pipeline.phases.base import Phase, PhaseResult, RequiredProduct, RunContext

# Preliminary-prospect status stamp (invariant #8: never ore proof).
PROSPECT_VALIDATION = "Preliminary — not ore proof"
PROSPECT_LIMITATION = (
    "Desktop evidence-scored prospect; requires field/lab validation (drone/recon/sampling)"
)
PHASE04_DESKTOP_MATRIX_LABEL = "Phase-4 guide §6 desktop 8-criterion matrix"

# Phase-4 guide §6 desktop scoring matrix — 8 weighted criteria summing to 100. The repository
# retains this exact implementation as the automated candidate generator and legacy regression
# baseline. The optional reviewed prospect-polygon workflow remains in phase04_migration.json.
# Master v9 §5 — which adds
# field/pXRF/drone criteria — remains the lifecycle matrix for Phase 10 final ranking. DISTINCT from
# Phase 03's SCORING_CRITERIA
# (the 03A deposit-model rubric): this scores prospect *polygons*, that scores deposit *models*.
# The bool marks criteria whose evidence exists in-pipeline by default; availability is
# re-derived from the actual evidence at run time.
PROSPECT_CRITERIA: list[tuple[str, int, bool]] = [
    ("geology", 20, True),  # geological setting: lithology/contact/alteration (§6.2)
    ("occurrence", 15, True),  # known occurrence / showing in or near the prospect (§6.3)
    ("geochem", 20, True),  # stream/soil/rock/heavy-mineral anomaly (§6.4)
    ("rs", 15, False),  # ASTER/Sentinel/KOMPSAT indication (§6.5); needs fed alteration
    ("structure", 10, True),  # fault/shear/lineament control (§6.6)
    ("model_fit", 10, False),  # Phase 03 03A deposit-model fit (§6.7); pending human matrix
    ("access", 5, False),  # road/terrain/logistics (§6.8); no exact-role adapter yet
    ("confidence", 5, True),  # evidence completeness / traceability (§6.9); always derivable
]
_CRIT_WEIGHT = {k: w for k, w, _ in PROSPECT_CRITERIA}

# Grid + proximity tuning (module constants, like Phase 03's CMCS_RINGS_M).
GRID_CELL_M = 250.0
CONTEXT_BUFFER_M = 1000.0  # grid the licence boundary + this context margin
SCORE_THRESHOLD = 35  # the C floor: only A/B/C-band cells become prospect polygons (D excluded)
OCCURRENCE_NEAR_M = 750.0  # "near a known occurrence" proximity (human-ref threshold)
ACCESS_NEAR_M = 1500.0  # frozen comparator threshold; inactive until exact-role access evidence

# The analytical score stays on its fixed 0-100 scale across every project. The QGIS raster uses
# a continuous colour shader; the dependency-free PDF renderer uses these bins to approximate the
# same chroma without drawing the underlying 250 m grid lines. No spatial smoothing is applied.
_PDF_SCORE_HEAT_BINS: tuple[tuple[int, int, str, tuple[float, float, float]], ...] = (
    (0, 19, "Score 0-19", (0.141, 0.267, 0.647)),
    (20, 34, "Score 20-34", (0.137, 0.525, 0.722)),
    (35, 49, "Score 35-49", (0.169, 0.718, 0.663)),
    (50, 64, "Score 50-64", (0.345, 0.741, 0.388)),
    (65, 74, "Score 65-74", (0.941, 0.831, 0.227)),
    (75, 84, "Score 75-84", (0.949, 0.557, 0.169)),
    (85, 100, "Score 85-100", (0.776, 0.145, 0.176)),
)
_PDF_SCORE_RAMP = pdf_map.MapColorRamp(
    name="Evidence score (blue low - red high)",
    colours=tuple(item[3] for item in _PDF_SCORE_HEAT_BINS),
    ticks=((0.0, "0"), (0.35, "35 C"), (0.55, "55 B"), (0.75, "75 A"), (1.0, "100")),
)
_LOCAL_EVIDENCE_CRITERIA = ("geology", "occurrence", "geochem", "rs", "structure", "access")
_HEATMAP_RESOLUTION_M = GRID_CELL_M / 10.0
_HEATMAP_NODATA = -9999.0

# Canonical Phase 03 schema layers carrying route/track access evidence. A manifest admits a layer
# to this name only under evidence_role "access", so the name is an authorized binding — unlike the
# filename keyword this previously matched on, which conferred no authority and never matched.
_ACCESS_LAYERS = ["source_material_route_line"]

_PROSPECT_LAYER = "prospect_candidate_areas"
_GRID_LAYER = "evidence_score_grid"
_FEATURE_PREFIX = "BUD-PSP"  # Appendix-A style id for preliminary prospects


# Frozen A/B/C/D automated-ranking class bands (Phase-4 guide §6).
def classify(score: float) -> str:
    if score >= 75:
        return "A"
    if score >= 55:
        return "B"
    if score >= 35:
        return "C"
    return "D"


_CLASS_VALIDATION_PRIORITY = {"A": "High", "B": "High", "C": "Medium", "D": "Low"}
_CLASS_DECISION = {
    "A": "Advance to next validation stage",
    "B": "Advance to next validation stage",
    "C": "Retain with explicit data gaps",
    "D": "Deprioritize; monitor for new evidence",
}

# ---- register / gpkg schemas ---------------------------------------------- #

_SCORE_COLS = [f"score_{k}" for k, _, _ in PROSPECT_CRITERIA]

# Prospect polygon attributes (mirrors the human reference Layer A, methodology-scored).
_PROSPECT_COLUMNS: list[str] = [
    "candidate_id",
    "rank",
    "prospect_class",
    "evidence_signature",
    "area_ha",
    "max_score",
    "mean_score",
    "centroid_E",
    "centroid_N",
    *_SCORE_COLS,
    "dist_fault_m",
    "dist_dyke_m",
    "dist_occ_m",
    "dist_min_point_m",
    "dist_road_m",
    "elements",
    "dominant_deposit_model",
    "model_confidence",
    "missing_model_evidence",
    "validation_priority",
    "target_interpretation",
    "recommended_followup",
    "validation_status",
    "limitation",
    "source_phase",
]

# fiona type strings for the empty dry-run schema.
_PROSPECT_PROPS: dict[str, str] = {
    "candidate_id": "str:32",
    "rank": "int",
    "prospect_class": "str:2",
    "evidence_signature": "str:96",
    "area_ha": "float",
    "max_score": "int",
    "mean_score": "float",
    "centroid_E": "float",
    "centroid_N": "float",
    **dict.fromkeys(_SCORE_COLS, "int"),
    "dist_fault_m": "float",
    "dist_dyke_m": "float",
    "dist_occ_m": "float",
    "dist_min_point_m": "float",
    "dist_road_m": "float",
    "elements": "str:128",
    "dominant_deposit_model": "str:64",
    "model_confidence": "str:32",
    "missing_model_evidence": "str:254",
    "validation_priority": "str:16",
    "target_interpretation": "str:254",
    "recommended_followup": "str:254",
    "validation_status": "str:32",
    "limitation": "str:254",
    "source_phase": "str:8",
}

_RANKING_TABLE_COLUMNS = [
    "candidate_id",
    "rank",
    "prospect_class",
    "evidence_signature",
    "area_ha",
    "max_score",
    "mean_score",
    *_SCORE_COLS,
    "dominant_deposit_model",
    "model_confidence",
    "validation_priority",
    "elements",
    "target_interpretation",
    "recommended_followup",
]
_GONOGO_COLUMNS = [
    "candidate_id",
    "prospect_class",
    "max_score",
    "desktop_decision",
    "rationale",
    "next_action",
]
_DATAGAP_COLUMNS = [
    "criterion",
    "weight",
    "status",
    "acquired_in_phase",
    "note",
]

_RECOMMENDED_FOLLOWUP = (
    "First-pass field traverse; verify fault/dyke/contact + alteration + quartz/vein/gossan; "
    "rock-chip + soil/stream-sediment follow-up."
)

# Attribute evidence enters only through selected, immutable evidence manifests and exact roles;
# filenames, layer-name keywords, copied files and directory proximity never establish authority.
# `rs` scores only FOCUSED alteration (argillic/porphyry/sericite/silica + hand-digitized alteration)
# — the methodology's high-score indicator. Regional chlorite-epidote *propylitic halo* is deliberately
# excluded: it blankets the district and would re-saturate the score (it's context, not a target).
_ELEMENT_COLS = ("main_element", "elements", "element", "element_gr", "commodity", "main_eleme")


class Phase04ProspectRanking(Phase):
    id = "04"
    name = "Preliminary Prospect Delineation and Ranking"
    mode = "build"
    input_numbers = [*range(1, 9), *range(47, 79)]
    consumes_raw_archive = False
    required_products = (
        RequiredProduct(
            "Ranked prospect polygons", "02_Prospect_Polygon_Delineation/*Prospect_Polygons*.gpkg"
        ),
        RequiredProduct("Evidence score grid", "03_Scoring_Matrix/*.gpkg"),
        RequiredProduct("Prospectivity score heatmap", "03_Scoring_Matrix/*Score_Heatmap*.tif"),
        RequiredProduct("Prospect ranking table", "03_Scoring_Matrix/*Ranking_Table*.xlsx"),
        RequiredProduct("Field-priority map", "05_A_B_C_D_Field_Priority/*.pdf"),
        RequiredProduct("Prospect evidence sheets", "05_A_B_C_D_Field_Priority/*.docx"),
        RequiredProduct("Prospect-ranking QGIS project", "05_A_B_C_D_Field_Priority/*.qgz"),
    )
    gate_condition = (
        "Candidate prospects delineated and ranked from the resolved evidence; A/B advance to "
        "targeted validation planning, while C/D retain explicit data gaps. A run that resolves "
        "evidence and still ranks nothing does not pass."
    )
    custom_subfolders = [
        "01_Evidence_Overlay",
        "02_Prospect_Polygon_Delineation",
        "03_Scoring_Matrix",
        "04_Confidence_DataGap_NextAction",
        "05_A_B_C_D_Field_Priority",
    ]

    # run-state (set in run(), read in qaqc())
    _n_candidates: int
    _class_counts: dict[str, int]
    _grid_cells: int
    _data_gaps: list[str]
    _criteria_available: dict[str, bool]
    _notes: list[str]
    _model_wired: bool
    _model_fit: dict[str, object]
    _boundary_geometries: tuple[BaseGeometry, ...]
    _field_context: dict[str, list[BaseGeometry]]
    _handover_task_count: int
    _scoring_source_count: int

    def __init__(self) -> None:
        self._n_candidates = 0
        self._class_counts = {}
        self._grid_cells = 0
        self._field_context = {}
        self._handover_task_count = 0
        self._scoring_source_count = 0
        self._data_gaps = [k for k, _, avail in PROSPECT_CRITERIA if not avail]
        self._criteria_available = {k: avail for k, _, avail in PROSPECT_CRITERIA}
        self._notes = []
        self._model_wired = False
        self._model_fit = {
            "score": 0,
            "model": DEPOSIT_MODELS[0][0],
            "label": "pending (exact reviewed 03A adapter unavailable)",
            "available": False,
        }
        self._boundary_geometries = ()

    # ------------------------------------------------------------------ #

    def run(self, ctx: RunContext) -> PhaseResult:
        pdir = ctx.phase_dir(self.id)
        result = PhaseResult(self.id, status="dry-run" if ctx.dry_run else "ok")

        if ctx.dry_run:
            self._emit_prospect_schema(ctx, pdir, result)
            self._emit_registers(ctx, pdir, result, prospects=[])
            self._write_ranking_map(ctx, pdir, result, prospects=[])
            self._write_method_note(ctx, pdir, result)
            project_layers = self._write_ranking_project(
                ctx, pdir, result, prospect_path=self._prospect_path(ctx, pdir)
            )
            self._notes.append(
                "dry-run: 5 folders + prospect schema + empty ranking/GoNoGo templates"
            )
            result.log(
                "dry-run: Phase 04 scaffold + templates (no grid/scoring); "
                f"ranking project {project_layers} layer(s)"
            )
            self._write_technical_log(ctx, pdir, result)
            return result

        prospects = self._delineate_and_rank(ctx, pdir, result)
        self._emit_registers(ctx, pdir, result, prospects=prospects)
        self._write_ranking_map(ctx, pdir, result, prospects=prospects)
        self._write_field_priority_map(ctx, pdir, result, prospects=prospects)
        sheets = self._write_prospect_evidence_sheets(ctx, pdir, result, prospects=prospects)
        self._write_field_registers(ctx, pdir, result, prospects=prospects)
        self._write_method_note(ctx, pdir, result)
        project_layers = self._write_ranking_project(
            ctx, pdir, result, prospect_path=self._prospect_path(ctx, pdir)
        )
        self._write_technical_log(ctx, pdir, result)
        result.log(
            f"grid cells={self._grid_cells}; candidate prospects={self._n_candidates} "
            f"(classes {self._class_counts}); data-gap criteria={self._data_gaps}; "
            f"ranking project={project_layers} layer(s); evidence sheets={sheets}; "
            f"phase 05 tasks={self._handover_task_count}"
        )
        return result

    def _write_field_registers(
        self, ctx: RunContext, pdir: Path, result: PhaseResult, *, prospects: list[dict]
    ) -> None:
        """The access/safety screen and the Phase 05 task list, as separate registers.

        These are kept apart from the ranking table on purpose: the ranking is an assessment of
        evidence and these are instructions for a field season. Merging them invites a reader to
        treat a task list as if the evidence behind it had been confirmed.
        """

        access_rows = self._access_safety_rows(ctx, prospects)
        access_path = (
            pdir
            / "04_Confidence_DataGap_NextAction"
            / naming.register_name(
                ctx.config.register_prefix,
                "Prospect_Access_and_Safety_Assessment",
                ext="xlsx",
                version=1,
            )
        )
        registers.write_table_xlsx(
            access_rows, self._ACCESS_SAFETY_COLUMNS, access_path, sheet_title="Access & Safety"
        )
        result.add_output(access_path)

        handover_rows = self._handover_rows(prospects, access_rows)
        self._handover_task_count = len(handover_rows)
        handover_path = (
            pdir
            / "05_A_B_C_D_Field_Priority"
            / naming.register_name(
                ctx.config.register_prefix, "Phase5_Field_Task_Handover", ext="xlsx", version=1
            )
        )
        registers.write_table_xlsx(
            handover_rows, self._HANDOVER_COLUMNS, handover_path, sheet_title="Phase 5 Tasks"
        )
        result.add_output(handover_path)

    def _prospect_path(self, ctx: RunContext, pdir: Path) -> Path:
        return (
            pdir
            / "02_Prospect_Polygon_Delineation"
            / naming.data_name(
                ctx.config.data_prefix,
                "Prospect_Polygons",
                crs_or_param=naming.epsg_tag(ctx.config.target_epsg),
                version=1,
                ext="gpkg",
            )
        )

    # ------------------------------------------------------------------ #
    # inputs
    # ------------------------------------------------------------------ #

    def _evidence_gpkg(self, ctx: RunContext) -> Path | None:
        p03 = ctx.phase_dir("03") / "09_Geological_Evidence_Layers_GPKG"
        expected = p03 / naming.data_name(
            ctx.config.data_prefix,
            "Geological_Evidence_Layers",
            version=1,
            ext="gpkg",
        )
        return expected if expected.is_file() else None

    def _load_evidence(self, gpkg: Path) -> dict:
        """Load the non-empty layers of the Phase 03 evidence GPKG into {name: GeoDataFrame}."""
        ev: dict = {}
        for layer in vector_io.list_gpkg_layers(gpkg):
            try:
                g = vector_io.read_layer(gpkg, layer)
            except Exception as exc:
                raise RuntimeError(
                    f"Phase 03 evidence layer {layer!r} cannot be read for the comparator"
                ) from exc
            if g is not None and len(g):
                ev[layer] = g
        return ev

    def _load_boundary(self, ctx: RunContext, ev: dict):
        """Licence boundary AOI: prefer the evidence GPKG's license_boundary, else Phase 01's."""
        if "license_boundary" in ev:
            return ev["license_boundary"]
        cfg = ctx.config
        name = naming.data_name(
            cfg.data_prefix,
            f"{cfg.project.license_code}_LicenseBoundary",
            crs_or_param=naming.epsg_tag(cfg.target_epsg),
            version=1,
            ext="gpkg",
        )
        path = ctx.phase_dir("01") / "05_KMZ_KML_to_GPKG" / name
        return vector_io.read_layer(path, "license_boundary") if path.exists() else None

    @staticmethod
    def _clip_frame_to_licence(frame, licence_area, epsg: int):
        """Return only valid drawable geometry inside the licence boundary."""

        import geopandas as gpd
        from shapely import make_valid

        if not isinstance(frame, gpd.GeoDataFrame):
            return frame
        if frame.empty:
            return frame.to_crs(epsg=epsg) if frame.crs is not None else frame.copy()
        projected = (
            frame.set_crs(epsg=epsg, allow_override=True)
            if frame.crs is None
            else frame.to_crs(epsg=epsg)
        ).copy()
        projected["geometry"] = projected.geometry.map(
            lambda geometry: (
                make_valid(geometry)
                if isinstance(geometry, BaseGeometry) and not geometry.is_valid
                else geometry
            )
        )
        clipped = projected.clip(licence_area, keep_geom_type=True)
        clipped = clipped[
            clipped.geometry.notna() & ~clipped.geometry.is_empty & clipped.geometry.is_valid
        ].copy()
        return clipped.reset_index(drop=True)

    def _load_attribute_evidence(self, ctx: RunContext, licence_area) -> dict:
        """Load exact role-bound evidence through the compatibility evidence contract."""
        from shapely.ops import unary_union

        alter_geoms: list = []
        geochem_gdfs: list = []
        loaded_artifacts: set[Path] = set()
        roles = frozenset({EvidenceRole.ALTERATION_SUPPORT, EvidenceRole.GEOCHEMICAL_ANOMALY})
        for resolved in ctx.evidence_for(
            "04", mode=EvidenceExecutionMode.LEGACY_COMPARATOR, roles=roles
        ):
            record = resolved.record
            resolved.verify_current_artifact()
            gdf = vector_io.read_layer(resolved.artifact, record.layer_name)
            resolved.verify_current_artifact()
            gdf = self._clip_frame_to_licence(gdf, licence_area, ctx.config.target_epsg)
            loaded_artifacts.add(resolved.artifact.resolve())
            if gdf.empty:
                continue
            if record.evidence_role is EvidenceRole.GEOCHEMICAL_ANOMALY:
                geochem_gdfs.append(gdf)
            else:
                alter_geoms.append(gdf)

        phase02 = ctx.optional_phase_dir("02")
        if phase02 is not None:
            for output in ctx.source_phase_output_artifacts.get("02", ()):
                portable = Path(output.path)
                if (
                    portable.suffix.casefold() != ".gpkg"
                    or "Phase2_RemoteSensing_Anomalies" not in portable.name
                ):
                    continue
                parts = portable.parts
                relative = Path(*parts[2:]) if parts[:2] == ("phases", "02") else portable
                artifact = (phase02 / relative).resolve()
                if artifact in loaded_artifacts or not artifact.is_file():
                    continue
                layers = vector_io.list_gpkg_layers(artifact)
                if "remote_sensing_anomaly_polygon" not in layers:
                    continue
                frame = vector_io.read_layer(artifact, "remote_sensing_anomaly_polygon")
                if len(frame):
                    frame = self._clip_frame_to_licence(frame, licence_area, ctx.config.target_epsg)
                    if len(frame):
                        alter_geoms.append(frame)
                    loaded_artifacts.add(artifact)

        def _union(gdfs):
            parts = [
                (
                    h.geometry.union_all()
                    if hasattr(h.geometry, "union_all")
                    else h.geometry.unary_union
                )
                for h in gdfs
            ]
            return unary_union(parts) if parts else None

        return {
            "alteration": _union(alter_geoms),
            "alteration_gdfs": alter_geoms,
            "geochem_union": _union(geochem_gdfs),
            "geochem_gdfs": geochem_gdfs,
        }

    def _load_registered_support(
        self,
        ctx: RunContext,
        boundary,
        pdir: Path,
        result: PhaseResult,
    ) -> dict:
        """Resolve mapped alteration and numerical geochemical grids from sealed inputs."""

        import geopandas as gpd
        import pandas as pd
        import rasterio
        from shapely.geometry import GeometryCollection

        target_epsg = ctx.config.target_epsg
        licence_area = (
            boundary.to_crs(epsg=target_epsg).geometry.union_all()
            if hasattr(boundary.geometry, "union_all")
            else boundary.to_crs(epsg=target_epsg).geometry.unary_union
        )
        mapped_alteration: list = []
        delivered_geochemistry: list = []
        delivered_source_rows: list[dict[str, object]] = []
        phase03 = ctx.phase_dir("03") / "06_Source_Materials_and_Prospectivity"
        for package in sorted(phase03.glob("*Registered_Geological_Support*.gpkg")):
            layers = set(vector_io.list_gpkg_layers(package))
            if "mapped_alteration_polygon" in layers:
                frame = vector_io.read_layer(package, "mapped_alteration_polygon")
                if len(frame):
                    frame = self._clip_frame_to_licence(frame, licence_area, target_epsg)
                    if len(frame):
                        mapped_alteration.append(frame)
            if "mapped_geochemical_anomaly_polygon" in layers:
                frame = vector_io.read_layer(package, "mapped_geochemical_anomaly_polygon")
                if len(frame):
                    frame = self._clip_frame_to_licence(frame, licence_area, target_epsg)
                if len(frame):
                    delivered_geochemistry.append(frame)
                    for element, group in frame.groupby("element", dropna=False):
                        delivered_source_rows.append(
                            {
                                "element": str(element),
                                "analytical_source": "; ".join(
                                    sorted(set(group["source_file"].astype(str)))
                                ),
                                "phase00_relative_path": "",
                                "source_sha256": "",
                                "source_band": "",
                                "percentile": "",
                                "threshold_ppm": "; ".join(
                                    sorted(
                                        {
                                            f"{value:g} {unit}"
                                            for value, unit in zip(
                                                group["threshold"],
                                                group["threshold_unit"],
                                                strict=False,
                                            )
                                        }
                                    )
                                ),
                                "polygon_count": len(group),
                                "area_ha": round(float(group.geometry.area.sum() / 10_000), 3),
                                "registered_rendered_file": package.name,
                                "registration_state": "delivered interpreted polygon",
                                "use": "preliminary contractor geochemical anomaly support",
                            }
                        )

        phase00 = ctx.optional_phase_dir("00")
        registered_grids = [
            record
            for record in self.records(ctx)
            if record.filename.casefold().endswith("_ppm_grid.tif")
        ]
        if phase00 is None and registered_grids:
            self._notes.append(
                f"Phase 00 is not bound; {len(registered_grids)} registered geochemistry "
                "raster(s) remain unavailable to this Phase 04 execution"
            )

        rendered_by_stem: dict[str, tuple[object, Path]] = {}
        rendered_dir = pdir / "01_Evidence_Overlay" / "Registered_Geochemistry_Rasters"
        for record in registered_grids:
            if phase00 is None:
                continue
            source = ctx.phase00_input_path(record)
            with rasterio.open(source) as reader:
                try:
                    geochem_grid.analytical_band(reader)
                    analytical = True
                except ValueError:
                    analytical = False
            rendered_dir.mkdir(parents=True, exist_ok=True)
            copied = rendered_dir / source.name
            clipped = self._write_licence_clipped_raster(
                source,
                copied,
                target_epsg=target_epsg,
            )
            if clipped is None:
                self._notes.append(
                    f"Registered raster does not overlap the licence and was omitted: {source.name}"
                )
                continue
            rendered_by_stem[Path(record.filename).stem.casefold()] = (record, source)
            result.add_output(copied)
            if analytical:
                self._notes.append(
                    f"Registered numerical geochemistry raster retained: {record.filename}"
                )

        candidates: dict[str, Path] = {}
        search_roots = (
            []
            if phase00 is None
            else [
                phase00 / "08_Supplementary_Source_Documents" / "3. Geochemistry",
                phase00 / "3. Geochemistry",
            ]
        )
        for root in search_roots:
            if not root.is_dir():
                continue
            for path in sorted(root.rglob("*_PPM_Grid.grd")):
                element = geochem_grid.element_from_name(path).casefold()
                previous = candidates.get(element)
                if previous is not None and sha256_file(previous) != sha256_file(path):
                    raise ValueError(
                        f"conflicting analytical geochemistry grids for {element}: "
                        f"{previous.name}, {path.name}"
                    )
                candidates[element] = path

        for _stem, (_record, path) in rendered_by_stem.items():
            element = geochem_grid.element_from_name(path).casefold()
            if element in candidates:
                continue
            with rasterio.open(path) as reader:
                try:
                    geochem_grid.analytical_band(reader)
                except ValueError:
                    continue
            candidates[element] = path

        aoi = boundary.to_crs(epsg=target_epsg).copy()
        aoi["geometry"] = aoi.geometry.buffer(CONTEXT_BUFFER_M)
        geochem_frames: list = [*delivered_geochemistry]
        source_rows: list[dict[str, object]] = [*delivered_source_rows]
        for element, path in sorted(candidates.items()):
            frame = geochem_grid.anomaly_polygons(path, aoi, target_epsg=target_epsg)
            if not len(frame):
                raise ValueError(
                    f"resolved analytical geochemistry grid produced no coherent high-tail "
                    f"evidence: {path}"
                )
            frame = self._clip_frame_to_licence(frame, licence_area, target_epsg)
            if not len(frame):
                self._notes.append(
                    f"Registered geochemistry grid has no high-tail polygon inside the licence: "
                    f"{path.name}"
                )
                continue
            geochem_frames.append(frame)
            phase00_relative = (
                "" if phase00 is None else path.resolve().relative_to(phase00.resolve()).as_posix()
            )
            rendered = rendered_by_stem.get(path.stem.casefold())
            source_rows.append(
                {
                    "element": element[:1].upper() + element[1:],
                    "analytical_source": path.name,
                    "phase00_relative_path": phase00_relative,
                    "source_sha256": sha256_file(path),
                    "source_band": int(frame["source_band"].iloc[0]),
                    "percentile": float(frame["percentile"].iloc[0]),
                    "threshold_ppm": float(frame["threshold_ppm"].iloc[0]),
                    "polygon_count": len(frame),
                    "area_ha": round(float(frame["area_ha"].sum()), 3),
                    "registered_rendered_file": "" if rendered is None else rendered[1].name,
                    "registration_state": (
                        "registered companion"
                        if rendered is not None
                        else "discovered in sealed Phase 00 acquisition"
                    ),
                    "use": "preliminary desktop geochemical anomaly support",
                }
            )

        analytical_stems = {path.stem.casefold() for path in candidates.values()}
        for stem, (_record, path) in sorted(rendered_by_stem.items()):
            if stem in analytical_stems:
                continue
            source_rows.append(
                {
                    "element": geochem_grid.element_from_name(path),
                    "analytical_source": "",
                    "phase00_relative_path": "",
                    "source_sha256": sha256_file(path),
                    "source_band": "",
                    "percentile": "",
                    "threshold_ppm": "",
                    "polygon_count": 0,
                    "area_ha": 0.0,
                    "registered_rendered_file": path.name,
                    "registration_state": "rendered support; no numerical channel",
                    "use": "QGIS visualization only",
                }
            )

        def _union(frames):
            geometries = [
                geometry
                for frame in frames
                for geometry in frame.geometry
                if geometry is not None and not geometry.is_empty
            ]
            return GeometryCollection(geometries) if geometries else None

        if geochem_frames:
            combined_geochem = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                pd.concat(geochem_frames, ignore_index=True),
                geometry="geometry",
                crs=f"EPSG:{target_epsg}",
            )
        else:
            combined_geochem = None
        if mapped_alteration:
            combined_alteration = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                pd.concat(mapped_alteration, ignore_index=True),
                geometry="geometry",
                crs=f"EPSG:{target_epsg}",
            )
        else:
            combined_alteration = None
        return {
            "geochem_gdfs": geochem_frames,
            "geochem_union": _union(geochem_frames),
            "combined_geochem": combined_geochem,
            "mapped_alteration_gdfs": mapped_alteration,
            "mapped_alteration": _union(mapped_alteration),
            "combined_mapped_alteration": combined_alteration,
            "source_rows": source_rows,
        }

    def _write_licence_clipped_raster(
        self,
        source: Path,
        destination: Path,
        *,
        target_epsg: int,
    ) -> Path | None:
        """Write a COG display copy cropped and masked to the project licence."""

        import tempfile

        import geopandas as gpd
        import rasterio

        from mining_pipeline.core import raster_writers

        if not self._boundary_geometries:
            return None
        with rasterio.open(source) as reader:
            raster_crs = reader.crs
            dtype = reader.dtypes[0]
        if raster_crs is None:
            raise ValueError(f"display raster has no CRS: {source}")
        boundary = gpd.GeoSeries(  # ty: ignore[no-matching-overload]
            list(self._boundary_geometries), crs=f"EPSG:{target_epsg}"
        ).to_crs(raster_crs)
        geometry = boundary.union_all() if hasattr(boundary, "union_all") else boundary.unary_union
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="p04-raster-clip-") as temp:
            plain = Path(temp) / source.name
            if raster_writers.clip_to_aoi_raster(source, plain, geometry) is None:
                return None
            with rasterio.open(plain, "r+") as clipped:
                if clipped.count == 3:
                    from rasterio.enums import ColorInterp

                    clipped.colorinterp = (
                        ColorInterp.red,
                        ColorInterp.green,
                        ColorInterp.blue,
                    )
            raster_writers.write_cog(
                plain,
                destination,
                compress="DEFLATE",
                predictor=raster_writers.predictor_for(dtype),
                overview_resampling="AVERAGE",
            )
        return destination

    def _write_score_heatmaps(
        self,
        ctx: RunContext,
        pdir: Path,
        result: PhaseResult,
        cells,
    ) -> None:
        """Rasterize the scored cells without inventing values between them.

        The smaller display pixels remove polygon grid strokes and let QGIS apply a continuous
        colour shader, but every pixel still inherits the exact score of its source 250 m cell.
        A second, optional surface counts locally varying evidence types so a reviewer can tell a
        high weighted score from genuinely broad evidence.
        """

        products = (
            (
                "score",
                self._score_heatmap_path(ctx, pdir),
                "Phase 04 weighted prospectivity score (0-100)",
                0.0,
                100.0,
            ),
            (
                "local_evidence_count",
                self._breadth_heatmap_path(ctx, pdir),
                "Phase 04 local evidence breadth (criteria count)",
                0.0,
                float(len(_LOCAL_EVIDENCE_CRITERIA)),
            ),
        )
        for field, path, description, scale_min, scale_max in products:
            self._write_grid_heatmap(
                cells,
                path,
                field=field,
                epsg=ctx.config.target_epsg,
                description=description,
                scale_min=scale_min,
                scale_max=scale_max,
            )
            result.add_output(path)
        self._notes.append(
            "Phase 04 score and local-evidence-breadth heatmaps retain exact cell values; "
            "no spatial smoothing applied."
        )

    @staticmethod
    def _write_grid_heatmap(
        cells,
        path: Path,
        *,
        field: str,
        epsg: int,
        description: str,
        scale_min: float,
        scale_max: float,
    ) -> Path:
        import tempfile

        import numpy as np
        import rasterio
        from rasterio.features import rasterize
        from rasterio.transform import from_origin

        from mining_pipeline.core import raster_writers

        if cells.empty or field not in cells:
            raise ValueError(f"cannot create Phase 04 heatmap without populated {field!r} cells")
        xmin, ymin, xmax, ymax = (float(value) for value in cells.total_bounds)
        if not all(math.isfinite(value) for value in (xmin, ymin, xmax, ymax)):
            raise ValueError("Phase 04 heatmap bounds must be finite")
        width = max(1, math.ceil((xmax - xmin) / _HEATMAP_RESOLUTION_M))
        height = max(1, math.ceil((ymax - ymin) / _HEATMAP_RESOLUTION_M))
        transform = from_origin(xmin, ymax, _HEATMAP_RESOLUTION_M, _HEATMAP_RESOLUTION_M)
        shapes = (
            (geometry, float(value))
            for geometry, value in zip(cells.geometry, cells[field], strict=True)
            if isinstance(geometry, BaseGeometry) and not geometry.is_empty
        )
        array = rasterize(
            shapes,
            out_shape=(height, width),
            transform=transform,
            fill=_HEATMAP_NODATA,
            dtype="float32",
            all_touched=False,
        )
        finite = array[array != _HEATMAP_NODATA]
        if not finite.size:
            raise ValueError(f"Phase 04 {field} heatmap contains no licensed pixels")
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="p04-heatmap-") as temp:
            plain = Path(temp) / path.name
            with rasterio.open(
                plain,
                "w",
                driver="GTiff",
                width=width,
                height=height,
                count=1,
                dtype="float32",
                crs=f"EPSG:{epsg}",
                transform=transform,
                nodata=_HEATMAP_NODATA,
            ) as target:
                target.write(array.astype(np.float32, copy=False), 1)
                target.set_band_description(1, description)
                target.update_tags(
                    value_field=field,
                    fixed_scale_min=f"{scale_min:g}",
                    fixed_scale_max=f"{scale_max:g}",
                    source_cell_metres=f"{GRID_CELL_M:g}",
                    display_pixel_metres=f"{_HEATMAP_RESOLUTION_M:g}",
                    spatial_smoothing="none",
                )
            raster_writers.write_cog(
                plain,
                path,
                compress="DEFLATE",
                predictor="3",
                overview_resampling="NEAREST",
            )
        return path

    @staticmethod
    def _merge_attribute_support(manifest: dict, registered: dict) -> dict:
        from shapely.geometry import GeometryCollection

        geochem_frames = [
            *(manifest.get("geochem_gdfs") or []),
            *(registered.get("geochem_gdfs") or []),
        ]
        geometries = [
            geometry
            for frame in geochem_frames
            for geometry in frame.geometry
            if geometry is not None and not geometry.is_empty
        ]
        manifest["geochem_gdfs"] = geochem_frames
        manifest["geochem_union"] = GeometryCollection(geometries) if geometries else None
        manifest["mapped_alteration"] = registered.get("mapped_alteration")
        manifest["mapped_alteration_gdfs"] = registered.get("mapped_alteration_gdfs") or []
        return manifest

    def _load_model_fit(self, ctx: RunContext) -> None:
        """Take the 03A rubric totals Phase 03 scored from its own assembled evidence.

        Bound to the canonical Phase 03 output name, exactly as the evidence GeoPackage is: a
        workbook that merely sits in the folder under some other name still confers no authority.
        """

        import openpyxl

        matrix = (
            ctx.phase_dir("03")
            / "10_Preliminary_Deposit_Model_03A"
            / naming.data_name(
                ctx.config.data_prefix,
                "deposit_model_candidate_score_matrix",
                version=1,
                ext="xlsx",
            )
        )
        if not matrix.is_file():
            self._notes.append(
                "03A model fit excluded: a workbook filename does not establish reviewed evidence "
                "authority; no sealed Phase 03 score matrix was produced."
            )
            return
        sheet = openpyxl.load_workbook(matrix, data_only=True).active
        rows = list(sheet.iter_rows(values_only=True)) if sheet is not None else []
        if len(rows) < 2 or not rows[0]:
            self._notes.append("03A model fit excluded: the Phase 03 score matrix is unreadable.")
            return
        models = [str(name) for name in rows[0][2:] if name]
        totals = next(
            (row for row in rows[1:] if str(row[0]).strip().casefold() == "total"),
            None,
        )
        scored = {
            model: float(value)
            for model, value in zip(models, (totals or ())[2:], strict=False)
            if isinstance(value, int | float)
        }
        if not scored or max(scored.values()) <= 0:
            self._notes.append(
                "03A model fit scored zero: Phase 03 assembled no evidence the rubric can credit."
            )
            return
        model = max(scored, key=lambda name: scored[name])
        total = scored[model]
        self._model_fit = {
            # The 03A rubric is out of 100; §6.7 contributes 10 points to the prospect matrix.
            "score": round(total / 10),
            "model": model,
            "label": f"03A rubric {total:g}/100 from Phase 03 evidence",
            "available": True,
        }
        self._model_wired = True
        self._notes.append(
            f"03A model fit taken from the sealed Phase 03 score matrix: {model} "
            f"({total:g}/100 -> {self._model_fit['score']}/10)."
        )

    # ------------------------------------------------------------------ #
    # scoring + delineation
    # ------------------------------------------------------------------ #

    def _delineate_and_rank(self, ctx: RunContext, pdir: Path, result: PhaseResult) -> list[dict]:
        import geopandas as gpd

        cfg = ctx.config
        epsg = cfg.target_epsg
        gpkg = self._evidence_gpkg(ctx)
        if gpkg is None:
            self._notes.append(
                "Phase 03 evidence GPKG not found; run Phase 03 first — no prospects"
            )
            self._emit_prospect_schema(ctx, pdir, result)
            return []
        ev = self._load_evidence(gpkg)
        self._load_model_fit(ctx)
        boundary = self._load_boundary(ctx, ev)
        if boundary is None:
            self._notes.append(
                "Licence boundary not found; cannot build scoring grid — no prospects"
            )
            self._emit_prospect_schema(ctx, pdir, result)
            return []
        boundary = boundary.to_crs(epsg=epsg)
        licence_area = (
            boundary.geometry.union_all()
            if hasattr(boundary.geometry, "union_all")
            else boundary.geometry.unary_union
        )
        self._boundary_geometries = tuple(boundary.geometry)
        attr = self._load_attribute_evidence(ctx, licence_area)
        registered = self._load_registered_support(ctx, boundary, pdir, result)
        attr = self._merge_attribute_support(attr, registered)

        # evidence overlay (01): the non-empty layers actually used for scoring, for traceability
        overlay_path = (
            pdir
            / "01_Evidence_Overlay"
            / naming.data_name(
                cfg.data_prefix,
                "Evidence_Overlay",
                crs_or_param=naming.epsg_tag(epsg),
                version=1,
                ext="gpkg",
            )
        )
        # Rebuild from scratch: the per-layer appends below would otherwise accumulate duplicate
        # features into a file that survives between runs (a re-run must not double the overlay).
        overlay_path.unlink(missing_ok=True)
        for name, g in ev.items():
            # Phase 03's evidence package is not uniformly spatial: alongside the geometry layers
            # it carries the source-material attribute table, which joins to the observation
            # points and has no geometry of its own. Reprojecting it is meaningless and raises,
            # which is what stopped this phase the first time real evidence reached it - every
            # earlier run had empty layers, so the loop never met a table. The table is not lost
            # by being skipped here; it stays in the Phase 03 evidence GeoPackage, which is where
            # a join would read it from anyway.
            if not isinstance(g, gpd.GeoDataFrame):
                self._notes.append(
                    f"evidence overlay: '{name}' is a non-spatial attribute table "
                    f"({len(g)} row(s)); kept in the Phase 03 evidence package, not drawn here."
                )
                continue
            if name == "buffer_5km_10km_20km_25km":
                continue
            display = self._clip_frame_to_licence(g, licence_area, epsg)
            if len(display):
                vector_io.write_layer(display, overlay_path, layer=name, mode="w")
        combined_geochem = registered.get("combined_geochem")
        if combined_geochem is not None and len(combined_geochem):
            vector_io.write_layer(
                combined_geochem,
                overlay_path,
                layer="registered_geochemical_anomaly",
                mode="w",
            )
        combined_alteration = registered.get("combined_mapped_alteration")
        if combined_alteration is not None and len(combined_alteration):
            vector_io.write_layer(
                combined_alteration,
                overlay_path,
                layer="mapped_alteration_polygon",
                mode="w",
            )
        self._append_phase02_display_vectors(
            ctx,
            overlay_path,
            licence_area=licence_area,
            epsg=epsg,
        )
        if registered.get("source_rows"):
            import pandas as pd

            vector_io.write_attribute_table(
                pd.DataFrame(registered["source_rows"]),
                overlay_path,
                layer="geochemical_grid_source_register",
            )
        if overlay_path.exists():
            result.add_output(overlay_path)

        # Score only publishable ground. Context evidence may influence cells near the edge, but
        # the score surface itself is clipped to the licensed area and cannot imply tenure beyond
        # the project boundary.
        aoi = boundary.to_crs(epsg=epsg).copy()
        cells = vector_io.make_grid(aoi, GRID_CELL_M, epsg)
        cells["geometry"] = cells.geometry.intersection(licence_area)
        cells = cells[cells.geometry.notna() & ~cells.geometry.is_empty].reset_index(drop=True)
        self._grid_cells = len(cells)
        cells = self._score_cells(cells, ev, attr, epsg)
        grid_path = (
            pdir
            / "03_Scoring_Matrix"
            / naming.data_name(
                cfg.data_prefix,
                "Evidence_Score_Grid",
                crs_or_param=naming.epsg_tag(epsg),
                version=1,
                ext="gpkg",
            )
        )
        vector_io.write_layer(cells, grid_path, layer=_GRID_LAYER)
        result.add_output(grid_path)
        self._write_score_heatmaps(ctx, pdir, result, cells)

        # delineate PER CLASS BAND: contiguous A cells -> discrete A prospects, B cells -> B
        # prospects, C cells -> retained C prospects (D = below the C floor, not a prospect).
        # A single >=threshold dissolve would merge the whole evidence-rich zone into one blob;
        # banded dissolve yields the discrete, per-priority cores the methodology's A/B/C/D
        # comparator review signal acts on (A/B -> expert review; C retained with data gaps).
        prospects: list[dict] = []
        for cls in ("A", "B", "C"):
            sub = cells[cells["priority"] == cls].copy()
            if not len(sub):
                continue
            clusters = vector_io.dissolve_adjacent(sub)
            assert clusters is not None
            joined = gpd.sjoin(sub, clusters, predicate="within", how="left")
            prospects.extend(self._build_prospects(clusters, joined, ev, attr, epsg, licence_area))
        self._retain_field_context(ev, licence_area, epsg)
        # global rank + ids across all bands (score first, then size)
        prospects.sort(key=lambda r: (r["max_score"], r["area_ha"]), reverse=True)
        for i, r in enumerate(prospects, start=1):
            r["rank"] = i
            prefix = (
                _FEATURE_PREFIX
                if str(ctx.config.storage_path) == "buduunkhad"
                else f"{ctx.config.project.data_prefix_code}-PSP"
            )
            r["candidate_id"] = f"{prefix}-{i:04d}"

        # write the prospect polygons gpkg (02)
        prospect_path = (
            pdir
            / "02_Prospect_Polygon_Delineation"
            / naming.data_name(
                cfg.data_prefix,
                "Prospect_Polygons",
                crs_or_param=naming.epsg_tag(epsg),
                version=1,
                ext="gpkg",
            )
        )
        if prospects:
            geoms = [p["_geometry"] for p in prospects]
            attributes = [
                {key: value for key, value in prospect.items() if key != "_geometry"}
                for prospect in prospects
            ]
            gdf = gpd.GeoDataFrame(attributes, geometry=geoms, crs=f"EPSG:{epsg}")  # ty: ignore[no-matching-overload]
            gdf = gdf.reindex(columns=[*_PROSPECT_COLUMNS, "geometry"])
            vector_io.write_layer(gdf, prospect_path, layer=_PROSPECT_LAYER)
            result.add_output(prospect_path)
        else:
            # emits the empty schema AND records the output (avoid a duplicate manifest entry)
            self._emit_prospect_schema(ctx, pdir, result, path=prospect_path)

        self._n_candidates = len(prospects)
        counts: dict[str, int] = {}
        for p in prospects:
            counts[p["prospect_class"]] = counts.get(p["prospect_class"], 0) + 1
        self._class_counts = counts
        return prospects

    def _score_cells(self, cells, ev: dict, attr: dict, epsg: int):
        """Add per-criterion score columns + total ``score`` + ``priority`` to the grid cells."""
        import pandas as pd

        n = len(cells)
        falses = pd.Series([False] * n, index=cells.index)

        def hit(geom):
            return cells.geometry.intersects(geom) if geom is not None else falses

        def present(layer_names: list[str], buffer_m: float = 0.0, boundary: bool = False):
            import numpy as np
            from shapely import STRtree

            geoms = []
            for name in layer_names:
                g = ev.get(name)
                if g is not None and len(g):
                    for geometry in g.geometry:
                        if geometry is None or geometry.is_empty:
                            continue
                        geoms.append(geometry.boundary if boundary else geometry)
            if not geoms:
                return falses
            tree = STRtree(geoms)
            if buffer_m:
                pairs = tree.query(
                    cells.geometry.to_numpy(),
                    predicate="dwithin",
                    distance=buffer_m,
                )
            else:
                pairs = tree.query(cells.geometry.to_numpy(), predicate="intersects")
            matched = np.zeros(n, dtype=bool)
            if pairs.size:
                matched[np.unique(pairs[0])] = True
            return pd.Series(matched, index=cells.index)

        def _has(layers: list[str]) -> bool:
            for x in layers:
                g = ev.get(x)
                if g is not None and len(g) > 0:
                    return True
            return False

        # availability = the evidence SOURCE exists (drives the data-gap register, qaqc, and the
        # §6.9 confidence points), independent of whether any cell happened to flag it.
        self._criteria_available = {
            "geology": _has(
                [
                    "geology_units_50k_polygon",
                    "geology_units_200k_polygon",
                    "intrusive_contacts_line",
                ]
            )
            or attr.get("mapped_alteration") is not None,
            "occurrence": _has(
                [
                    "mineral_occurrences_point",
                    "mineralized_points_point",
                    "prospectivity_target_zones_polygon",
                ]
            ),
            "geochem": attr.get("geochem_union") is not None,
            "rs": attr.get("alteration") is not None,
            "structure": _has(
                ["faults_structures_line", "dyke_vein_line", "intrusive_contacts_line"]
            ),
            "model_fit": bool(self._model_fit["available"]),
            "access": _has(_ACCESS_LAYERS),
            "confidence": True,  # §6.9 completeness is always derivable
        }
        self._scoring_source_count = sum(
            bool(available)
            for criterion, available in self._criteria_available.items()
            if criterion != "confidence"
        )
        # §6.9 confidence points = evidence completeness across the 7 evidence criteria.
        n_avail = sum(1 for k, v in self._criteria_available.items() if k != "confidence" and v)
        confidence_pts = 5 if n_avail >= 6 else 3 if n_avail >= 4 else 1 if n_avail >= 2 else 0
        self._data_gaps = [k for k in self._criteria_available if not self._criteria_available[k]]

        trues = ~falses
        flags = {
            # geology (§6.2): favorable-CONTACT setting — near a geology-unit contact (polygon
            # boundary) or an intrusive contact — not merely inside any mapped unit (which
            # blankets the map).
            "geology": present(
                ["geology_units_50k_polygon", "geology_units_200k_polygon"],
                GRID_CELL_M,
                boundary=True,
            )
            | present(["intrusive_contacts_line"], GRID_CELL_M)
            | hit(attr.get("mapped_alteration")),
            # occurrence (§6.3): a known occurrence / mineralized point in or near the cell.
            "occurrence": present(
                ["mineral_occurrences_point", "mineralized_points_point"], OCCURRENCE_NEAR_M
            )
            | present(["prospectivity_target_zones_polygon"]),
            # geochem (§6.4): inside an attribute-bearing geochem-anomaly polygon.
            "geochem": hit(attr.get("geochem_union")),
            # rs (§6.5): overlaps a focused ASTER/alteration polygon (attribute-evidence path).
            "rs": hit(attr.get("alteration")),
            # structure (§6.6): near a fault / dyke / intrusive contact.
            "structure": present(
                ["faults_structures_line", "dyke_vein_line", "intrusive_contacts_line"], GRID_CELL_M
            ),
            # model_fit (§6.7) + confidence (§6.9) are run-level (not spatial): applied uniformly.
            "model_fit": trues if int(str(self._model_fit["score"])) > 0 else falses,
            # access (§6.8): within reach of a mapped route/track.
            "access": present(_ACCESS_LAYERS, ACCESS_NEAR_M),
            "confidence": trues if confidence_pts > 0 else falses,
        }
        # per-criterion points: spatial criteria award the full §6 band weight on presence;
        # model_fit/confidence award their derived (graded) points.
        points = dict(_CRIT_WEIGHT)
        points["model_fit"] = int(str(self._model_fit["score"]))
        points["confidence"] = confidence_pts
        total = pd.Series([0] * n, index=cells.index)
        for key, _w, _a in PROSPECT_CRITERIA:
            f = flags[key].astype(bool)
            cells[f"score_{key}"] = (f * points[key]).astype(int)
            cells[f"flag_{key}"] = f
            total = total + cells[f"score_{key}"]
        cells["local_evidence_count"] = sum(
            cells[f"flag_{criterion}"].astype(int) for criterion in _LOCAL_EVIDENCE_CRITERIA
        ).astype(int)
        cells["score"] = total.astype(int)
        cells["priority"] = cells["score"].map(classify)
        signature_labels = {
            "geology": "GEO",
            "occurrence": "OCC",
            "geochem": "GCH",
            "rs": "RS",
            "structure": "STR",
            "access": "ACC",
        }
        cells["evidence_signature"] = [
            "+".join(
                label
                for criterion, label in signature_labels.items()
                if bool(cells.iloc[index][f"flag_{criterion}"])
            )
            or "CONTEXT_ONLY"
            for index in range(len(cells))
        ]
        return cells

    #: Evidence layers the field-priority map needs: what a field lead has to see beside the
    #: prospects to judge a route - what the ground is (structure), what is already known
    #: (occurrences), and how to get there (routes).
    _FIELD_CONTEXT_LAYERS: tuple[tuple[str, str], ...] = (
        ("faults_structures_line", "structures"),
        ("dyke_vein_line", "structures"),
        ("mineral_occurrences_point", "occurrences"),
        ("mineralized_points_point", "occurrences"),
        ("source_material_route_line", "routes"),
    )

    def _retain_field_context(self, ev: dict, licence_area, epsg: int) -> None:
        """Keep the context geometries the field-priority map draws, once, as they are seen."""

        for layer, bucket in self._FIELD_CONTEXT_LAYERS:
            frame = ev.get(layer)
            if frame is None or not len(frame):
                continue
            frame = self._clip_frame_to_licence(frame, licence_area, epsg)
            existing = self._field_context.setdefault(bucket, [])
            existing.extend(
                geometry
                for geometry in frame.geometry
                if isinstance(geometry, BaseGeometry) and not geometry.is_empty
            )

    def _build_prospects(
        self, clusters, joined, ev: dict, attr: dict, epsg: int, licence_area
    ) -> list[dict]:
        """Aggregate scored cells per contiguous cluster into ranked prospect records."""
        import geopandas as gpd
        import pandas as pd

        geochem_gdfs = attr.get("geochem_gdfs") or []

        def elements_for(geom):
            """Distinct commodity/element tokens from geochem-anomaly polygons the prospect overlaps."""
            vals: set[str] = set()
            for gg in geochem_gdfs:
                cols = {c.lower(): c for c in gg.columns}
                ecol = next((cols[k] for k in _ELEMENT_COLS if k in cols), None)
                if ecol is None:
                    continue
                sel = gg[gg.geometry.intersects(geom)]
                for raw in sel[ecol].dropna().astype(str):
                    for tok in raw.replace("/", ",").replace(";", ",").split(","):
                        t = tok.strip()
                        if t and t.lower() != "nan":
                            vals.add(t)
            return ",".join(sorted(vals))

        # nearest-feature distance sources
        dist_src = {
            "dist_fault_m": ev.get("faults_structures_line"),
            "dist_dyke_m": ev.get("dyke_vein_line"),
            "dist_occ_m": ev.get("mineral_occurrences_point"),
            "dist_min_point_m": ev.get("mineralized_points_point"),
            "dist_road_m": next((ev[k] for k in _ACCESS_LAYERS if k in ev), None),
        }
        rows: list[dict] = []
        for _, cl in clusters.iterrows():
            cid = cl["cluster_id"]
            members = joined[joined["cluster_id"] == cid]
            if members.empty:
                continue
            max_score = int(members["score"].max())
            mean_score = round(float(members["score"].mean()), 1)
            cls = classify(max_score)
            geom = cl.geometry.intersection(licence_area)
            if geom.is_empty or geom.area <= 1.0:
                continue
            rep = geom.representative_point()
            signatures = members["evidence_signature"].value_counts()
            dominant_signature = str(signatures.index[0])
            evidence_signature = (
                dominant_signature
                if len(signatures) == 1
                else f"MIXED:{dominant_signature} ({int(signatures.iloc[0])}/{len(members)} cells)"
            )
            row: dict = {
                "_geometry": geom,
                "rank": 0,  # filled after sort
                "prospect_class": cls,
                "evidence_signature": evidence_signature,
                "area_ha": round(geom.area / 10_000.0, 2),
                "max_score": max_score,
                "mean_score": mean_score,
                "centroid_E": round(rep.x, 1),
                "centroid_N": round(rep.y, 1),
            }
            for key, _w, _a in PROSPECT_CRITERIA:
                # the cells already carry the correct per-criterion points (graded for
                # model_fit/confidence); the prospect takes the best member cell's value
                row[f"score_{key}"] = int(members[f"score_{key}"].max())
            # nearest-feature distances (from the cluster geometry)
            one = pd.DataFrame({"geometry": [geom]})
            one_gdf = gpd.GeoDataFrame(one, geometry="geometry", crs=f"EPSG:{epsg}")  # ty: ignore[no-matching-overload]
            for col, src in dist_src.items():
                d = vector_io.nearest_distance(one_gdf, src).iloc[0]
                row[col] = None if pd.isna(d) else round(float(d), 1)
            row.update(self._interpret(row))
            row["elements"] = elements_for(geom)  # from geochem-anomaly attributes (data-driven)
            rows.append(row)

        return rows  # rank + candidate_id are minted by the caller across all class bands

    def _interpret(self, row: dict) -> dict:
        """Deposit-model wiring + interpretive text for a prospect row (v9 §04 step 5 / guide §6.7)."""
        self._model_wired = True
        present_crit = [k for k, _w, _a in PROSPECT_CRITERIA if row.get(f"score_{k}", 0) > 0]
        interp = (
            "Structural/alteration + geochem/occurrence target"
            if {"geology", "structure", "geochem", "occurrence"} & set(present_crit)
            else "Contextual target (sparse desktop evidence)"
        )
        return {
            "elements": "",  # overwritten by the caller from geochem-anomaly attributes (if fed)
            "dominant_deposit_model": str(self._model_fit["model"]),
            "model_confidence": str(self._model_fit["label"]),
            "missing_model_evidence": "; ".join(self._data_gaps),
            "validation_priority": _CLASS_VALIDATION_PRIORITY[row["prospect_class"]],
            "target_interpretation": interp,
            "recommended_followup": _RECOMMENDED_FOLLOWUP,
            "validation_status": PROSPECT_VALIDATION,
            "limitation": PROSPECT_LIMITATION,
            "source_phase": "04",
        }

    # ------------------------------------------------------------------ #
    # outputs (registers / schema / notes)
    # ------------------------------------------------------------------ #

    # ---- geologist-facing ranking workspace ---------------------------- #

    #: Evidence-overlay layer -> layer-tree group, in the reading order a prospect is argued in.
    _OVERLAY_GROUPS: dict[str, str] = {
        "license_boundary": "00_PROJECT_CONTROL",
        "buffer_5km_10km_20km_25km": "00_PROJECT_CONTROL",
        "geology_units_200k_polygon": "01_GEOLOGY",
        "geology_units_50k_polygon": "01_GEOLOGY",
        "intrusive_contacts_line": "01_GEOLOGY",
        "metallogenic_zones_polygon": "01_GEOLOGY",
        "ore_district_node_context_polygon": "01_GEOLOGY",
        "tectonic_terrane_context_polygon": "01_GEOLOGY",
        "faults_structures_line": "02_STRUCTURE",
        "dyke_vein_line": "02_STRUCTURE",
        "mineral_occurrences_point": "03_MINERAL_OCCURRENCES",
        "mineralized_points_point": "03_MINERAL_OCCURRENCES",
        "cmcs_nearest_occurrences_point": "03_MINERAL_OCCURRENCES",
        "prospectivity_target_zones_polygon": "03_MINERAL_OCCURRENCES",
        "source_material_observation_point": "08_ACCESS_SAFETY",
        "source_material_route_line": "08_ACCESS_SAFETY",
        "source_material_trench_pit_point": "08_ACCESS_SAFETY",
        "registered_geochemical_anomaly": "04_GEOCHEMISTRY",
        "mapped_alteration_polygon": "01_GEOLOGY",
        "aster_high_alteration_support": "05_REMOTE_SENSING",
        "remote_sensing_anomaly_polygon": "05_REMOTE_SENSING",
        "lineament_interpretation_line": "02_STRUCTURE",
        "outcrop_interpretation_polygon": "05_REMOTE_SENSING",
        "access_track_line": "08_ACCESS_SAFETY",
        "disturbance_surface_polygon": "08_ACCESS_SAFETY",
        "contours": "06_TERRAIN",
        "drainage_network": "06_TERRAIN",
        "watersheds": "06_TERRAIN",
    }

    #: Phase 02 support: (filename marker, display name, ramp or "rgb"/None for a grey stretch).
    _RS_SUPPORT: tuple[tuple[str, str, str, str | None], ...] = (
        (
            "ASTER_Alteration_Support_Class",
            "ASTER alteration support class",
            "11_RASTER_REMOTE_SENSING",
            "intensity",
        ),
        (
            "Sentinel2_Geology_RGB",
            "Sentinel-2 geological composite",
            "11_RASTER_REMOTE_SENSING",
            "rgb",
        ),
        (
            "KOMPSAT2_Pansharpened_Orthobasemap",
            "KOMPSAT-2 pansharpened basemap",
            "11_RASTER_REMOTE_SENSING",
            "rgb",
        ),
        (
            "ALOS-PALSAR_DEM_12p5m_UTM47N_Clip5km",
            "Terrain (ALOS-PALSAR DEM)",
            "12_RASTER_TERRAIN",
            "terrain",
        ),
        (
            "ALOS-PALSAR_DEM_12p5m_UTM47N_Hillshade_Az315",
            "Hillshade 315 deg",
            "12_RASTER_TERRAIN",
            None,
        ),
        (
            "ALOS-PALSAR_DEM_12p5m_UTM47N_SlopeDeg",
            "Slope (degrees)",
            "12_RASTER_TERRAIN",
            "slope",
        ),
    )

    #: Class -> (display name, outline colour, width, dashed). The score heatmap carries colour;
    #: candidate polygons remain outline-only so they identify discrete work areas without hiding
    #: the evidence, imagery or within-prospect score variation beneath them.
    _CLASS_LAYERS: tuple[tuple[str, str, str, float, bool], ...] = (
        ("A", "A priority boundary (score >= 75)", "15,15,15,255", 1.25, False),
        ("B", "B priority boundary (55-74)", "20,20,20,245", 0.95, True),
        ("C", "C retained boundary (35-54)", "65,65,65,220", 0.65, True),
        ("D", "D low-priority boundary (< 35)", "105,105,105,180", 0.45, True),
    )

    _DEFAULT_VISIBLE_OVERLAYS = {
        "license_boundary",
        "faults_structures_line",
        "dyke_vein_line",
        "mineral_occurrences_point",
        "mineralized_points_point",
        "remote_sensing_anomaly_polygon",
    }

    def _append_phase02_display_vectors(
        self,
        ctx: RunContext,
        overlay_path: Path,
        *,
        licence_area,
        epsg: int,
    ) -> int:
        """Copy every drawable Phase 02 vector into the licence-clipped Phase 04 overlay."""

        phase02 = ctx.optional_phase_dir("02")
        if phase02 is None or not phase02.is_dir():
            return 0
        existing = (
            set(vector_io.list_gpkg_layers(overlay_path)) if overlay_path.is_file() else set()
        )
        written = 0
        for package in sorted(phase02.rglob("*.gpkg")):
            for source_layer in vector_io.list_gpkg_layers(package):
                try:
                    frame = vector_io.read_layer(package, source_layer)
                except Exception as exc:
                    raise RuntimeError(
                        f"Phase 02 display layer {package.name}:{source_layer} is unreadable"
                    ) from exc
                if not hasattr(frame, "geometry") or frame.empty:
                    continue
                frame = self._clip_frame_to_licence(frame, licence_area, epsg)
                if frame.empty:
                    continue
                target_layer = source_layer
                if target_layer in existing:
                    target_layer = f"phase02_{source_layer}"
                vector_io.write_layer(frame, overlay_path, layer=target_layer, mode="w")
                existing.add(target_layer)
                written += len(frame)
        if written:
            self._notes.append(
                f"Phase 02 QGIS display vectors clipped to the licence: {written} feature(s)."
            )
        return written

    def _write_ranking_project(
        self, ctx: RunContext, pdir: Path, result: PhaseResult, *, prospect_path: Path | None
    ) -> int:
        """The Evidence Overlay QGIS project - a formally required Phase 04 output.

        Phase 04 answers where to spend the next field day, and that judgement is made by looking
        at a prospect polygon against the evidence that scored it. Shipping the score as a
        spreadsheet and the polygons as a GeoPackage leaves the reviewer to rebuild the overlay
        by hand before they can disagree with a single number.
        """

        import os

        from mining_pipeline.core import qgis_project

        cfg = ctx.config
        qgz_path = (
            pdir
            / "05_A_B_C_D_Field_Priority"
            / (f"{cfg.data_prefix}_Phase4_Prospect_Ranking_Master.qgz")
        )

        def rel(path: Path) -> str:
            return Path(os.path.relpath(path, qgz_path.parent)).as_posix()

        # QGIS layer trees are top-to-bottom. Keep control and candidate outlines above the
        # evidence, the evidence above the translucent score surface, and imagery at the bottom.
        # This makes switching a layer on informative instead of letting the next polygon fill
        # silently cover it.
        control_layers: list[qgis_project.QgzLayer] = []
        prospect_layers: list[qgis_project.QgzLayer] = []
        evidence_layers: list[qgis_project.QgzLayer] = []
        surface_layers: list[qgis_project.QgzLayer] = []
        raster_layers: list[qgis_project.QgzLayer] = []
        overlay = self._overlay_path(ctx, pdir)
        if overlay is not None and overlay.is_file():
            for layer_name in vector_io.list_gpkg_layers(overlay):
                geometry = self._layer_geometry(overlay, layer_name)
                if geometry is None:
                    continue
                canonical_name = layer_name.removeprefix("phase02_")
                layer = qgis_project.QgzLayer(
                    name=layer_name,
                    source=f"{rel(overlay)}|layername={layer_name}",
                    geometry=geometry,
                    symbol=self._overlay_symbol(geometry, canonical_name),
                    visible=canonical_name in self._DEFAULT_VISIBLE_OVERLAYS,
                    group=self._OVERLAY_GROUPS.get(canonical_name, "01_GEOLOGY"),
                    hide_when_closer_than=self._regional_scale_floor(overlay, layer_name),
                )
                if canonical_name == "license_boundary":
                    control_layers.append(layer)
                else:
                    evidence_layers.append(layer)

        self._append_geochem_raster_support(pdir, raster_layers, rel)
        terrain_name = self._append_rs_support(ctx, pdir, result, raster_layers, rel)

        grid = self._grid_path(ctx, pdir)
        if grid is not None and grid.is_file():
            surface_layers.append(
                qgis_project.QgzLayer(
                    name="Scored-cell grid (query only)",
                    source=f"{rel(grid)}|layername={_GRID_LAYER}",
                    geometry="MultiPolygon",
                    symbol=qgis_project.polygon_outline("255,255,255,100", 0.08),
                    visible=False,
                    group="09_EVIDENCE_SCORE_SURFACE",
                )
            )

        score_heatmap = self._score_heatmap_path(ctx, pdir)
        if score_heatmap.is_file():
            surface_layers.insert(
                0,
                qgis_project.QgzLayer(
                    name="Prospectivity score heatmap (0-100)",
                    source=rel(score_heatmap),
                    geometry="Raster",
                    provider="gdal",
                    raster_style=qgis_project.pseudocolor_style(
                        0.0, 100.0, ramp="prospect_score", opacity=0.58
                    ),
                    visible=True,
                    group="09_EVIDENCE_SCORE_SURFACE",
                ),
            )
        breadth_heatmap = self._breadth_heatmap_path(ctx, pdir)
        if breadth_heatmap.is_file():
            surface_layers.append(
                qgis_project.QgzLayer(
                    name="Local evidence breadth (0-6 criteria; alternative view)",
                    source=rel(breadth_heatmap),
                    geometry="Raster",
                    provider="gdal",
                    raster_style=qgis_project.pseudocolor_style(
                        0.0,
                        float(len(_LOCAL_EVIDENCE_CRITERIA)),
                        ramp="evidence_breadth",
                        opacity=0.62,
                    ),
                    visible=False,
                    group="09_EVIDENCE_SCORE_SURFACE",
                )
            )

        if prospect_path is not None and prospect_path.is_file():
            for code, display, outline, width, dashed in self._CLASS_LAYERS:
                prospect_layers.append(
                    qgis_project.QgzLayer(
                        name=display,
                        source=f"{rel(prospect_path)}|layername={_PROSPECT_LAYER}",
                        geometry="MultiPolygon",
                        symbol=qgis_project.polygon_outline(outline, width, dash=dashed),
                        subset_string=f"prospect_class = '{code}'",
                        visible=code in ("A", "B"),
                        group="10_FINAL_PROSPECTS",
                    )
                )

        layers = [
            *control_layers,
            *prospect_layers,
            *evidence_layers,
            *surface_layers,
            *raster_layers,
        ]

        qgis_project.write_layered_qgz(
            qgz_path,
            epsg=cfg.target_epsg,
            title=f"{cfg.project.name} Phase 4 Prospect Ranking Master",
            layers=layers,
            initial_extent=self._ranking_extent(),
            terrain_layer_name=terrain_name,
        )
        result.add_output(qgz_path)
        return len(layers)

    @staticmethod
    def _append_geochem_raster_support(pdir: Path, layers: list, rel) -> None:
        """Add the registered rendered geochemistry grids copied into this phase."""

        import rasterio

        from mining_pipeline.core import qgis_project
        from mining_pipeline.core.drone_survey import display_range

        source_dir = pdir / "01_Evidence_Overlay" / "Registered_Geochemistry_Rasters"
        if not source_dir.is_dir():
            return
        for path in sorted(source_dir.glob("*_PPM_Grid.tif")):
            with rasterio.open(path) as reader:
                band_count = reader.count
            if band_count >= 3:
                low, high = display_range(path, bands=(1, 2, 3))
                style = qgis_project.rgb_style(minimum=low, maximum=high)
            else:
                style = qgis_project.pseudocolor_style(*display_range(path), ramp="intensity")
            layers.append(
                qgis_project.QgzLayer(
                    name=path.stem.replace("_", " "),
                    source=rel(path),
                    geometry="Raster",
                    provider="gdal",
                    raster_style=style,
                    visible=False,
                    group="13_RASTER_GEOCHEMISTRY",
                )
            )

    def _append_rs_support(
        self,
        ctx: RunContext,
        pdir: Path,
        result: PhaseResult,
        layers: list,
        rel,
    ) -> str | None:
        """Phase 02 remote sensing and terrain, and the raster the 3D review scene drapes onto.

        Phase 04's 3D is target-planning 3D: whether a prospect sits on an intrusive margin,
        whether a geochemical anomaly is upstream or downstream, whether the ground is exposed
        enough for a drone to see anything. Fitted planes and strike/dip belong to Phase 05.
        """

        from mining_pipeline.core import qgis_project
        from mining_pipeline.core.drone_survey import display_range

        phase02 = ctx.optional_phase_dir("02")
        if phase02 is None or not phase02.is_dir():
            return None
        rasters = {p.name: p for p in phase02.rglob("*.tif")}
        terrain_name: str | None = None
        clipped_dir = pdir / "01_Evidence_Overlay" / "Phase02_Licence_Clipped_Rasters"

        for marker, display, group, ramp in self._RS_SUPPORT:
            source = next((p for name, p in sorted(rasters.items()) if marker in name), None)
            if source is None:
                continue
            path = self._write_licence_clipped_raster(
                source,
                clipped_dir / source.name,
                target_epsg=ctx.config.target_epsg,
            )
            if path is None:
                self._notes.append(
                    f"Phase 02 display raster does not overlap the licence: {source.name}"
                )
                continue
            result.add_output(path)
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
                    visible=marker == "Sentinel2_Geology_RGB",
                    group=group,
                    raster_style=style,
                )
            )

        return terrain_name

    @staticmethod
    def _layer_geometry(path: Path, layer: str) -> str | None:
        """The layer's geometry type, or None when it holds no drawable feature."""

        import geopandas as gpd

        try:
            frame = gpd.read_file(path, layer=layer, rows=1)
        except Exception:
            return None
        if frame.empty or not hasattr(frame, "geometry") or frame.geometry.iloc[0] is None:
            return None
        return {
            "Point": "MultiPoint",
            "MultiPoint": "MultiPoint",
            "LineString": "MultiLineString",
            "MultiLineString": "MultiLineString",
            "Polygon": "MultiPolygon",
            "MultiPolygon": "MultiPolygon",
        }.get(frame.geometry.iloc[0].geom_type)

    @staticmethod
    def _overlay_symbol(geometry: str, layer: str):
        from mining_pipeline.core import qgis_project

        if geometry.endswith("LineString"):
            if "drainage" in layer:
                return qgis_project.line_symbol("0,105,210,255", 0.45)
            if "route" in layer or "track" in layer:
                return qgis_project.line_symbol("30,90,205,255", 0.65, dash=True)
            if "dyke" in layer or "vein" in layer:
                return qgis_project.line_symbol("215,0,125,255", 0.75)
            if "lineament" in layer:
                return qgis_project.line_symbol("120,35,175,255", 0.55, dash=True)
            return qgis_project.line_symbol("20,20,20,255", 0.6)
        if geometry.endswith("Polygon"):
            if layer == "license_boundary":
                return qgis_project.polygon_fill("255,255,255,0", "20,45,190,255", 1.2)
            if "remote_sensing_anomaly" in layer or "aster_high" in layer:
                return qgis_project.polygon_outline("255,255,255,235", 0.8, dash=True)
            if "alteration" in layer:
                return qgis_project.polygon_fill("215,35,145,45", "170,0,100,255", 0.65)
            if "geochemical" in layer:
                return qgis_project.polygon_fill("0,175,185,45", "0,110,125,255", 0.65)
            if "outcrop" in layer:
                return qgis_project.polygon_fill("120,70,35,35", "100,45,20,255", 0.55)
            return qgis_project.polygon_fill("125,115,90,20", "85,75,55,220", 0.35)
        colour = "145,0,180,255" if "occurrence" in layer else "220,25,35,255"
        return qgis_project.point_symbol(colour, 2.2)

    def _overlay_path(self, ctx: RunContext, pdir: Path) -> Path | None:
        name = naming.data_name(
            ctx.config.data_prefix,
            "Evidence_Overlay",
            crs_or_param=naming.epsg_tag(ctx.config.target_epsg),
            version=1,
            ext="gpkg",
        )
        return pdir / "01_Evidence_Overlay" / name

    def _grid_path(self, ctx: RunContext, pdir: Path) -> Path | None:
        name = naming.data_name(
            ctx.config.data_prefix,
            "Evidence_Score_Grid",
            crs_or_param=naming.epsg_tag(ctx.config.target_epsg),
            version=1,
            ext="gpkg",
        )
        return pdir / "03_Scoring_Matrix" / name

    def _score_heatmap_path(self, ctx: RunContext, pdir: Path) -> Path:
        return (
            pdir
            / "03_Scoring_Matrix"
            / naming.data_name(
                ctx.config.data_prefix,
                "Prospectivity_Score_Heatmap",
                crs_or_param=naming.epsg_tag(ctx.config.target_epsg),
                version=1,
                ext="tif",
            )
        )

    def _breadth_heatmap_path(self, ctx: RunContext, pdir: Path) -> Path:
        return (
            pdir
            / "03_Scoring_Matrix"
            / naming.data_name(
                ctx.config.data_prefix,
                "Local_Evidence_Breadth_Heatmap",
                crs_or_param=naming.epsg_tag(ctx.config.target_epsg),
                version=1,
                ext="tif",
            )
        )

    #: A layer reaching more than this many times the licence's width is regional context: it is
    #: about the setting rather than the ground being ranked.
    _REGIONAL_EXTENT_RATIO = 3.0

    #: Regional context stops drawing when the view is closer than 1:this. The licence is roughly
    #: 9 km across, which fills a screen at about 1:22,000, so at the scale the project opens on
    #: nothing regional is drawn; pull out past 1:60,000 and it returns. Chosen from the licence's
    #: own size rather than a house default, because the point is to match this map.
    _REGIONAL_SCALE_FLOOR = 60_000

    def _regional_scale_floor(self, overlay: Path, layer_name: str) -> int | None:
        """Scale below which a regional layer should stop drawing, or ``None`` for local ones.

        Measured from the layer rather than listed by name. Faults, metallogenic zones and
        ore-district nodes all reach far outside the licence, but which layers do is a property of
        the evidence a project happens to hold, and a hand-maintained list would be wrong for the
        next area. A layer is regional if it is wide compared to the licence, whatever it is.
        """

        if not self._boundary_geometries:
            return None
        try:
            frame = vector_io.read_layer(overlay, layer_name)
        except Exception:  # noqa: BLE001 - an unreadable layer keeps QGIS defaults
            return None
        if frame is None or not len(frame) or getattr(frame, "geometry", None) is None:
            return None
        bounds = frame.total_bounds
        licence_width = max(
            geometry.bounds[2] - geometry.bounds[0] for geometry in self._boundary_geometries
        )
        if licence_width <= 0:
            return None
        if (bounds[2] - bounds[0]) <= licence_width * self._REGIONAL_EXTENT_RATIO:
            return None
        return self._REGIONAL_SCALE_FLOOR

    def _ranking_extent(self):
        from mining_pipeline.core import qgis_project

        if not self._boundary_geometries:
            return None
        bounds = [geometry.bounds for geometry in self._boundary_geometries]
        try:
            return qgis_project.QgzExtent(
                min(b[0] for b in bounds),
                min(b[1] for b in bounds),
                max(b[2] for b in bounds),
                max(b[3] for b in bounds),
            )
        except ValueError:
            return None

    def _emit_prospect_schema(
        self, ctx: RunContext, pdir: Path, result: PhaseResult, path: Path | None = None
    ) -> None:
        cfg = ctx.config
        if path is None:
            path = (
                pdir
                / "02_Prospect_Polygon_Delineation"
                / naming.data_name(
                    cfg.data_prefix,
                    "Prospect_Polygons",
                    crs_or_param=naming.epsg_tag(cfg.target_epsg),
                    version=1,
                    ext="gpkg",
                )
            )
        vector_io.create_evidence_gpkg(
            path, [(_PROSPECT_LAYER, "MultiPolygon")], _PROSPECT_PROPS, cfg.target_epsg
        )
        result.add_output(path)

    def _emit_registers(
        self,
        ctx: RunContext,
        pdir: Path,
        result: PhaseResult,
        prospects: list[dict],
    ) -> None:
        cfg = ctx.config
        rp = cfg.register_prefix

        def reg(desc: str) -> str:
            return naming.register_name(rp, desc, ext="xlsx", version=1)

        ranking_rows = [{c: p.get(c, "") for c in _RANKING_TABLE_COLUMNS} for p in prospects]
        gonogo_rows = [
            {
                "candidate_id": p["candidate_id"],
                "prospect_class": p["prospect_class"],
                "max_score": p["max_score"],
                "desktop_decision": _CLASS_DECISION[p["prospect_class"]],
                "rationale": f"Automated evidence class {p['prospect_class']} (max score "
                f"{p['max_score']}/100, {p['validation_priority'].lower()} validation priority); "
                "not proof of mineralization.",
                "next_action": "Prepare targeted ground-validation plan"
                if p["prospect_class"] in ("A", "B")
                else "Retain and close the recorded data gaps",
            }
            for p in prospects
        ]
        gap_rows = [
            {
                "criterion": k,
                "weight": _CRIT_WEIGHT[k],
                "status": "AVAILABLE" if self._criteria_available.get(k) else "DATA GAP (scored 0)",
                "acquired_in_phase": {
                    "rs": "02 (ASTER/Sentinel — external SNAP/ILWIS) or ingested alteration layer",
                    "geochem": "ingested geochem-anomaly polygons (attribute evidence)",
                    "model_fit": "03 (exact reviewed 03A adapter required)",
                    "access": "separately admitted exact-role road evidence / field recon",
                }.get(k, "—"),
                "note": ""
                if self._criteria_available.get(k)
                else "Not available at desktop Phase 04; upgrades the score once acquired.",
            }
            for k, _w, _a in PROSPECT_CRITERIA
        ]

        tables: list[tuple[Path, list[str], list[dict], str]] = [
            (
                pdir / "03_Scoring_Matrix" / reg("Prospect_Ranking_Table"),
                _RANKING_TABLE_COLUMNS,
                ranking_rows,
                "Prospect Ranking",
            ),
            (
                pdir / "05_A_B_C_D_Field_Priority" / reg("Go_NoGo_Desktop_Decision_Matrix"),
                _GONOGO_COLUMNS,
                gonogo_rows,
                "Go NoGo Decision",
            ),
            (
                pdir / "04_Confidence_DataGap_NextAction" / reg("Prospect_DataGap_and_NextAction"),
                _DATAGAP_COLUMNS,
                gap_rows,
                "Data Gap NextAction",
            ),
        ]
        for path, columns, rows, title in tables:
            registers.write_table_xlsx(rows, columns, path, sheet_title=title)
            result.add_output(path)

    # ---- field-facing package (map, evidence sheets, Phase 05 tasks) ----- #

    #: Per-class field programme. The ranking map says which prospects matter; these say what a
    #: team is expected to come back with, which is what makes the class actionable.
    _FIELD_PROGRAMME: dict[str, tuple[str, ...]] = {
        "A": (
            "Drone survey (photogrammetry + terrain) over the prospect polygon",
            "Reconnaissance mapping traverse across the scoring evidence",
            "Rock-chip sampling of exposed mineralisation and alteration",
            "Structural traverse: fault/vein orientation and contact geometry",
            "Alteration ground-truthing against the remote-sensing support",
        ),
        "B": (
            "Reconnaissance mapping traverse",
            "Selective rock-chip sampling where exposure allows",
            "Structural check on the controlling fault or contact",
        ),
        "C": ("Targeted data-gap work only; no field programme until the gap closes",),
        "D": ("No action; retain for reassessment if new evidence arrives",),
    }

    _EVIDENCE_SHEET_CLASSES = ("A", "B")

    #: Slope above which a prospect is flagged for an access/safety look before a team is sent.
    #: Not a refusal - steep ground is often the best-exposed ground - but it changes the plan.
    SAFETY_SLOPE_DEG = 25.0

    #: Beyond this from a mapped route a prospect needs an approach planned rather than driven to.
    ACCESS_REMOTE_M = 3000.0

    _ACCESS_SAFETY_COLUMNS = [
        "candidate_id",
        "prospect_class",
        "area_ha",
        "dist_road_m",
        "access_rating",
        "mean_slope_deg",
        "max_slope_deg",
        "terrain_risk",
        "assessment_basis",
        "limitation",
    ]

    _HANDOVER_COLUMNS = [
        "candidate_id",
        "prospect_class",
        "max_score",
        "validation_priority",
        "task_type",
        "task",
        "question_to_answer",
        "dominant_deposit_model",
        "expected_elements",
        "access_rating",
        "terrain_risk",
    ]

    def _pdf_score_heatmap_layers(self, ctx: RunContext, pdir: Path) -> list[pdf_map.MapLayer]:
        """Display-bin the exact score cells for the small dependency-free PDF renderer."""

        grid_path = self._grid_path(ctx, pdir)
        if grid_path is None or not grid_path.is_file():
            return []
        grid = vector_io.read_layer(grid_path, _GRID_LAYER)
        if grid.empty or "score" not in grid:
            return []
        layers: list[pdf_map.MapLayer] = []
        for lower, upper, label, colour in _PDF_SCORE_HEAT_BINS:
            selected = grid[(grid["score"] >= lower) & (grid["score"] <= upper)]
            geometries = tuple(
                geometry
                for geometry in selected.geometry
                if isinstance(geometry, BaseGeometry) and not geometry.is_empty
            )
            if not geometries:
                continue
            layers.append(
                pdf_map.MapLayer(
                    name=label,
                    geometries=geometries,
                    stroke=colour,
                    fill=colour,
                    line_width=0.1,
                    show_in_legend=False,
                )
            )
        return layers

    def _pdf_context_layers(self, *, include_routes: bool) -> list[pdf_map.MapLayer]:
        """High-contrast context drawn above the heatmap, with white casings for dark cells."""

        layers: list[pdf_map.MapLayer] = []
        routes = tuple(self._field_context.get("routes", ()))
        if include_routes and routes:
            layers.extend(
                (
                    pdf_map.MapLayer(
                        name="Mapped routes casing",
                        geometries=routes,
                        stroke=(1.0, 1.0, 1.0),
                        line_width=2.0,
                        dashed=True,
                        show_in_legend=False,
                    ),
                    pdf_map.MapLayer(
                        name="Mapped routes/tracks",
                        geometries=routes,
                        stroke=(0.05, 0.22, 0.62),
                        line_width=0.9,
                        dashed=True,
                    ),
                )
            )
        structures = tuple(self._field_context.get("structures", ()))
        if structures:
            layers.extend(
                (
                    pdf_map.MapLayer(
                        name="Structures casing",
                        geometries=structures,
                        stroke=(1.0, 1.0, 1.0),
                        line_width=1.35,
                        show_in_legend=False,
                    ),
                    pdf_map.MapLayer(
                        name="Faults, dykes and veins",
                        geometries=structures,
                        stroke=(0.04, 0.04, 0.04),
                        line_width=0.55,
                    ),
                )
            )
        occurrences = tuple(self._field_context.get("occurrences", ()))
        if occurrences:
            layers.append(
                pdf_map.MapLayer(
                    name="Known occurrences",
                    geometries=occurrences,
                    stroke=(0.78, 0.0, 0.68),
                    fill=(1.0, 1.0, 1.0),
                    line_width=1.4,
                )
            )
        return layers

    @staticmethod
    def _pdf_prospect_boundary_layers(prospects: list[dict]) -> list[pdf_map.MapLayer]:
        layers: list[pdf_map.MapLayer] = []
        for prospect_class, stroke, width, dashed in (
            ("C", (0.30, 0.30, 0.30), 0.65, True),
            ("B", (0.08, 0.08, 0.08), 0.95, True),
            ("A", (0.03, 0.03, 0.03), 1.45, False),
        ):
            geometries = tuple(
                prospect["_geometry"]
                for prospect in prospects
                if prospect.get("prospect_class") == prospect_class
                and isinstance(prospect.get("_geometry"), BaseGeometry)
            )
            if geometries:
                layers.append(
                    pdf_map.MapLayer(
                        name=f"Class {prospect_class} prospect boundary",
                        geometries=geometries,
                        stroke=stroke,
                        line_width=width,
                        dashed=dashed,
                    )
                )
        return layers

    def _write_field_priority_map(
        self, ctx: RunContext, pdir: Path, result: PhaseResult, *, prospects: list[dict]
    ) -> None:
        """The practical bridge into Phase 05: where to go, past what, and in what order.

        The ranking map answers which prospects scored highest. This one answers the question a
        field lead actually asks - given a week and a vehicle, what is the route - so it carries
        the mapped tracks, the known occurrences and the structures alongside the classes.
        """

        path = (
            pdir
            / "05_A_B_C_D_Field_Priority"
            / f"{ctx.config.data_prefix}_Phase4_Field_Priority_Map.pdf"
        )
        heatmap_layers = self._pdf_score_heatmap_layers(ctx, pdir)
        layers: list[pdf_map.MapLayer] = [*heatmap_layers]
        layers.extend(self._pdf_context_layers(include_routes=True))
        layers.extend(self._pdf_prospect_boundary_layers(prospects))
        if self._boundary_geometries:
            layers.append(
                pdf_map.MapLayer(
                    name="Licence boundary",
                    geometries=self._boundary_geometries,
                    stroke=(0.05, 0.16, 0.55),
                    line_width=1.8,
                )
            )

        labels = [
            pdf_map.MapLabel(
                x=float(prospect["_geometry"].representative_point().x),
                y=float(prospect["_geometry"].representative_point().y),
                text=(
                    f"{str(prospect.get('candidate_id', ''))[-4:]} "
                    f"{int(prospect.get('max_score', 0))}"
                ),
            )
            for prospect in prospects
            if prospect.get("prospect_class") in self._EVIDENCE_SHEET_CLASSES
            and isinstance(prospect.get("_geometry"), BaseGeometry)
            and not prospect["_geometry"].is_empty
        ][:50]

        counts = {code: 0 for code, *_ in self._CLASS_LAYERS}
        for prospect in prospects:
            code = str(prospect.get("prospect_class", ""))
            if code in counts:
                counts[code] += 1
        pdf_map.write_map_pdf(
            path,
            title="Phase 4 Field Priority Map",
            subtitle=(
                f"{ctx.config.project.project_code} / {ctx.config.project.name} - "
                f"A:{counts['A']} B:{counts['B']} C:{counts['C']} D:{counts['D']}"
            ),
            crs_label=ctx.config.crs.target_authority,
            run_id=ctx.run_id,
            layers=tuple(layers),
            labels=tuple(labels),
            color_ramps=(_PDF_SCORE_RAMP,) if heatmap_layers else (),
            notes=(
                "Labels show candidate ID suffix and maximum score; C is retained for context "
                "and D is omitted.",
                "Colour is the exact 0-100 cell score; no spatial smoothing or inferred values.",
                "Routes are historical source-material tracks, not a verified access assessment.",
            ),
            footer="Preliminary - not ore proof. Desktop prioritisation for field planning only.",
            empty_message="No ranked prospects were delineated.",
            clip_boundary=self._boundary_geometries or None,
        )
        result.add_output(path)

    def _access_safety_rows(self, ctx: RunContext, prospects: list[dict]) -> list[dict]:
        """Access and terrain-risk read from distance-to-route and the Phase 02 slope raster.

        This is a desktop screen and nothing more. It measures how far a prospect sits from a
        *historical* track and how steep its ground is; it does not know whether that track is
        driveable, whether a river crossing exists, or what the weather does to either.
        """

        slope = self._slope_statistics(ctx, prospects)
        rows: list[dict] = []
        for prospect in prospects:
            distance = prospect.get("dist_road_m")
            if distance is None or distance == "":
                access = "Unknown - no route evidence"
            elif float(distance) <= self.ACCESS_REMOTE_M:
                access = "Near a mapped route"
            else:
                access = "Remote - approach must be planned"
            mean_slope, max_slope = slope.get(str(prospect.get("candidate_id")), (None, None))
            if max_slope is None:
                risk = "Unknown - no terrain raster"
            elif max_slope >= self.SAFETY_SLOPE_DEG:
                risk = "Steep ground present - assess before traverse"
            else:
                risk = "No steep-ground flag"
            rows.append(
                {
                    "candidate_id": prospect.get("candidate_id", ""),
                    "prospect_class": prospect.get("prospect_class", ""),
                    "area_ha": prospect.get("area_ha", ""),
                    "dist_road_m": distance if distance is not None else "",
                    "access_rating": access,
                    "mean_slope_deg": "" if mean_slope is None else round(mean_slope, 1),
                    "max_slope_deg": "" if max_slope is None else round(max_slope, 1),
                    "terrain_risk": risk,
                    "assessment_basis": (
                        f"distance to historical route; slope from the Phase 02 DEM at "
                        f"{self.SAFETY_SLOPE_DEG:g} deg"
                    ),
                    "limitation": (
                        "Desktop screen only: route driveability, crossings, seasonal conditions "
                        "and ground hazards are unassessed"
                    ),
                }
            )
        return rows

    def _slope_statistics(
        self, ctx: RunContext, prospects: list[dict]
    ) -> dict[str, tuple[float | None, float | None]]:
        """Mean and maximum slope inside each prospect, when Phase 02 produced a slope raster."""

        phase02 = ctx.optional_phase_dir("02")
        if phase02 is None or not phase02.is_dir():
            return {}
        candidates = sorted(phase02.rglob("*SlopeDeg*.tif"))
        if not candidates:
            return {}

        import numpy as np
        import rasterio
        from rasterio.mask import mask as rio_mask

        statistics: dict[str, tuple[float | None, float | None]] = {}
        with rasterio.open(candidates[0]) as reader:
            for prospect in prospects:
                geometry = prospect.get("_geometry")
                key = str(prospect.get("candidate_id"))
                if not isinstance(geometry, BaseGeometry) or geometry.is_empty:
                    statistics[key] = (None, None)
                    continue
                try:
                    window, _transform = rio_mask(reader, [geometry], crop=True, filled=False)
                except ValueError:
                    statistics[key] = (None, None)
                    continue
                values = np.ma.compressed(window[0])
                if reader.nodata is not None:
                    values = values[values != reader.nodata]
                statistics[key] = (
                    (float(values.mean()), float(values.max())) if values.size else (None, None)
                )
        return statistics

    def _handover_rows(self, prospects: list[dict], access: list[dict]) -> list[dict]:
        """One row per field task per A/B prospect: what to do and what it must answer."""

        by_id = {str(row["candidate_id"]): row for row in access}
        rows: list[dict] = []
        for prospect in prospects:
            code = str(prospect.get("prospect_class", ""))
            if code not in self._EVIDENCE_SHEET_CLASSES:
                continue
            key = str(prospect.get("candidate_id"))
            context = by_id.get(key, {})
            for task in self._FIELD_PROGRAMME.get(code, ()):
                rows.append(
                    {
                        "candidate_id": key,
                        "prospect_class": code,
                        "max_score": prospect.get("max_score", ""),
                        "validation_priority": prospect.get("validation_priority", ""),
                        "task_type": task.split(" ", 1)[0].rstrip(":"),
                        "task": task,
                        "question_to_answer": self._task_question(task, prospect),
                        "dominant_deposit_model": prospect.get("dominant_deposit_model", ""),
                        "expected_elements": prospect.get("elements", ""),
                        "access_rating": context.get("access_rating", ""),
                        "terrain_risk": context.get("terrain_risk", ""),
                    }
                )
        return rows

    @staticmethod
    def _task_question(task: str, prospect: dict) -> str:
        """What the task has to come back with, so the field day has a defined result."""

        model = prospect.get("dominant_deposit_model") or "the candidate model"
        if task.startswith("Drone"):
            return "Is there enough exposure and relief for structural and outcrop mapping?"
        if task.startswith("Reconnaissance"):
            return f"Does the mapped ground match {model}?"
        if task.startswith("Rock-chip") or task.startswith("Selective"):
            return "Does the exposed material carry the elements the desktop score assumed?"
        if task.startswith("Structural"):
            return "What controls the mineralisation - a fault, a contact, or a vein set?"
        if task.startswith("Alteration"):
            return "Is the remote-sensing alteration real on the ground, and what mineral is it?"
        return "Close the stated data gap."

    def _write_prospect_evidence_sheets(
        self, ctx: RunContext, pdir: Path, result: PhaseResult, *, prospects: list[dict]
    ) -> int:
        """A one-page summary per A/B prospect: the score, its evidence, its gaps, its next step.

        A ranking table sorts prospects; it does not explain them. A geologist about to argue for
        or against a prospect needs the score decomposed into the evidence that produced it, on
        one page, next to what is missing. That is the artefact a review meeting runs on.
        """

        from docx import Document

        selected = [
            prospect
            for prospect in prospects
            if prospect.get("prospect_class") in self._EVIDENCE_SHEET_CLASSES
        ]
        path = (
            pdir
            / "05_A_B_C_D_Field_Priority"
            / f"{ctx.config.data_prefix}_Phase4_Prospect_Evidence_Sheets_v01.docx"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        document = Document()
        document.add_heading("Phase 4 Prospect Evidence Sheets", level=1)
        document.add_paragraph(
            f"Project: {ctx.config.project.project_code} / {ctx.config.project.name}  |  "
            f"Licence: {ctx.config.project.license_code}  |  CRS: {ctx.config.crs.target_authority}"
        )
        document.add_paragraph(
            f"One sheet per class A and B prospect ({len(selected)} of {len(prospects)} ranked). "
            f"{PROSPECT_VALIDATION}."
        )
        if not selected:
            document.add_paragraph("No class A or B prospect was delineated in this run.")

        for prospect in selected:
            document.add_page_break()
            document.add_heading(
                f"{prospect.get('candidate_id', '')} - class {prospect.get('prospect_class', '')}",
                level=2,
            )
            document.add_paragraph(
                f"Score {prospect.get('max_score', '')}/100 (mean "
                f"{prospect.get('mean_score', '')})  |  area "
                f"{prospect.get('area_ha', '')} ha  |  validation priority "
                f"{prospect.get('validation_priority', '')}"
            )
            document.add_paragraph(
                f"Dominant model: {prospect.get('dominant_deposit_model', 'not assigned')} "
                f"(confidence {prospect.get('model_confidence', 'unstated')})"
            )

            document.add_heading("Score by evidence group", level=3)
            table = document.add_table(rows=1, cols=4)
            table.style = "Light Grid Accent 1"
            header = table.rows[0].cells
            for index, title in enumerate(("Criterion", "Score", "Max", "Scored on")):
                header[index].text = title
            for criterion, weight, _default in PROSPECT_CRITERIA:
                cells = table.add_row().cells
                scored = prospect.get(f"score_{criterion}", 0)
                cells[0].text = criterion
                cells[1].text = str(scored)
                cells[2].text = str(weight)
                cells[3].text = (
                    "evidence present"
                    if scored
                    else (
                        "no evidence at this prospect"
                        if self._criteria_available.get(criterion)
                        else "criterion has no evidence source in this run"
                    )
                )

            document.add_heading("Proximity", level=3)
            for label, key in (
                ("Nearest fault", "dist_fault_m"),
                ("Nearest dyke/vein", "dist_dyke_m"),
                ("Nearest occurrence", "dist_occ_m"),
                ("Nearest mineralized point", "dist_min_point_m"),
                ("Nearest mapped route", "dist_road_m"),
            ):
                value = prospect.get(key)
                document.add_paragraph(
                    f"{label}: {'not measured' if value in (None, '') else f'{float(value):,.0f} m'}",
                    style="List Bullet",
                )
            if prospect.get("elements"):
                document.add_paragraph(f"Elements indicated: {prospect['elements']}")

            document.add_heading("Data gaps", level=3)
            gaps = [
                f"{criterion} ({_CRIT_WEIGHT[criterion]} points) has no evidence source in this run"
                for criterion in self._data_gaps
            ]
            if prospect.get("missing_model_evidence"):
                gaps.append(f"model evidence: {prospect['missing_model_evidence']}")
            for gap in gaps or ["None recorded beyond the standing desktop limitation."]:
                document.add_paragraph(gap, style="List Bullet")

            document.add_heading("Recommended next action", level=3)
            for task in self._FIELD_PROGRAMME.get(str(prospect.get("prospect_class")), ()):
                document.add_paragraph(task, style="List Bullet")
            document.add_paragraph(f"Limitation: {PROSPECT_LIMITATION}")

        document.save(str(path))
        result.add_output(path)
        return len(selected)

    def _write_ranking_map(
        self,
        ctx: RunContext,
        pdir: Path,
        result: PhaseResult,
        *,
        prospects: list[dict],
    ) -> None:
        path = (
            pdir
            / "05_A_B_C_D_Field_Priority"
            / f"{ctx.config.register_prefix}_Preliminary_Prospect_Ranking_Map.pdf"
        )
        heatmap_layers = self._pdf_score_heatmap_layers(ctx, pdir)
        layers: list[pdf_map.MapLayer] = [*heatmap_layers]
        layers.extend(self._pdf_context_layers(include_routes=False))
        layers.extend(self._pdf_prospect_boundary_layers(prospects))
        if self._boundary_geometries:
            layers.append(
                pdf_map.MapLayer(
                    name="Licence boundary",
                    geometries=self._boundary_geometries,
                    stroke=(0.05, 0.16, 0.55),
                    line_width=1.8,
                )
            )
        labels: list[pdf_map.MapLabel] = []
        for prospect in (item for item in prospects if item.get("prospect_class") == "A"):
            if len(labels) >= 50:
                break
            geometry = prospect.get("_geometry")
            if not isinstance(geometry, BaseGeometry) or geometry.is_empty:
                continue
            point = geometry.representative_point()
            labels.append(
                pdf_map.MapLabel(
                    x=float(point.x),
                    y=float(point.y),
                    text=(
                        f"{str(prospect.get('candidate_id', ''))[-4:]} "
                        f"{int(prospect.get('max_score', 0))}"
                    ),
                )
            )
        notes = (
            "Fixed-grid score shown as a continuous 0-100 chroma; candidate outlines remain "
            "discrete and queryable.",
            "Blue is lower and red is higher; no spatial smoothing or inferred score between cells.",
            (
                "No A/B/C prospect polygons were produced; all cells remained class D."
                if not prospects
                else f"Automated prospect polygons produced: {len(prospects)}."
            ),
            f"Data gaps scored zero: {', '.join(self._data_gaps) or 'none'}.",
            "A/B/C classes are automated priorities, not proof of mineralization.",
        )
        pdf_map.write_map_pdf(
            path,
            title="Phase 4 Preliminary Prospect Ranking Map",
            subtitle=(
                f"{ctx.config.project.project_code} / {ctx.config.project.name} - automated ranking"
            ),
            crs_label=ctx.config.crs.target_authority,
            run_id=ctx.run_id,
            layers=tuple(layers),
            labels=tuple(labels),
            color_ramps=(_PDF_SCORE_RAMP,) if heatmap_layers else (),
            notes=notes,
            footer="Preliminary support evidence only - not ore proof or an operational decision.",
            empty_message=(
                "Dry-run layout only; no source geometry was opened."
                if ctx.dry_run
                else "No automated prospect geometry was produced; see the data-gap register."
            ),
            clip_boundary=self._boundary_geometries or None,
        )
        result.add_output(path)

    def _write_method_note(self, ctx: RunContext, pdir: Path, result: PhaseResult) -> None:
        cfg = ctx.config
        note = (
            pdir
            / "05_A_B_C_D_Field_Priority"
            / (f"{cfg.project.project_code}_{cfg.project.name}_Phase04_Method_Note.md")
        )
        note.parent.mkdir(parents=True, exist_ok=True)
        weights = ", ".join(f"{k} {w}" for k, w, _ in PROSPECT_CRITERIA)
        note.write_text(
            f"# Phase 04 — Preliminary Prospect Delineation & Ranking (method note)\n\n"
            f"Created {date.today().isoformat()}. All outputs are **{PROSPECT_VALIDATION}**.\n\n"
            f"## Scoring ({PHASE04_DESKTOP_MATRIX_LABEL}, weights sum 100)\n"
            f"{weights}\n\n"
            f"This fixed-grid binary/full-weight method is the default **automated candidate "
            f"ranking** under METH-DISC-076. It preserves the adopted weights and class bands, "
            f"while the separately reviewed ranged-judgment workflow remains optional. The "
            f"legacy-comparator execution mode is retained only for regression compatibility.\n\n"
            f"(The master v9 §5 lifecycle matrix — which adds field/pXRF and drone criteria — is "
            f"used at Phase 10 final ranking, not here; see "
            f"config/methodology/discrepancies.json, METH-DISC-006.)\n\n"
            f"Grid {int(GRID_CELL_M)} m clipped to the licence; each cell "
            f"scores a criterion's full weight when its evidence is present (occurrence proximity "
            f"{int(OCCURRENCE_NEAR_M)} m). Access remains a zero-scored data gap until a separately "
            f"reviewed exact-role adapter admits authoritative road evidence. Geology scores near unit "
            f"**contacts** (polygon boundaries + intrusive contacts), not blanket interiors, and CMCS "
            f"scores **localized** nearest-deposit/metallogenic context, not the whole filled buffer — "
            f"so scores discriminate rather than saturate. Cells are dissolved into candidate "
            f"polygons PER CLASS BAND (contiguous A cells -> discrete A prospects, likewise B and C; "
            f"D = below the {SCORE_THRESHOLD} C-floor, not a prospect); class bands A>=75, B 55-74, "
            f"C 35-54, D<35.\n\n"
            f"## Attribute-aware evidence\n"
            f"Only selected, immutable evidence manifests and their exact catalog-admitted roles "
            f"can supply attribute-bearing evidence. Focused alteration "
            f"(argillic/porphyry/sericite/silica or reviewed hand-digitized evidence) activates "
            f"`rs`; geochem-anomaly polygons drive `geochem` + populate `elements`. Filenames, "
            f"layer-name keywords, copied files and directory proximity have no authority. "
            f"Regional chlorite-epidote propylitic halo is excluded as context (it blankets the "
            f"district).\n\n"
            f"## Data gaps (scored 0)\n"
            f"`rs` without fed focused alteration; `model_fit` until an exact reviewed 03A "
            f"adapter is selected; `access` until a separately reviewed exact-role adapter admits "
            f"authoritative road evidence. `confidence` (5) grades evidence completeness. "
            f"Field/pXRF/drone evidence enters at Phases 05-06 and is scored by the v9 §5 "
            f"lifecycle matrix at Phase 10.\n\n"
            f"## Ranking map\n`..._Preliminary_Prospect_Ranking_Map.pdf` carries the fixed 0-100 "
            f"score chroma (blue low to red high), candidate boundaries and mapped context. The "
            f"GeoTIFF uses exact scored-cell values without spatial smoothing; the QGIS project "
            f"keeps the score surface translucent and provides evidence breadth as an alternative "
            f"view. The polygons, ranking table, compatibility decision matrix and data-gap "
            f"register remain queryable controls. Legacy names are retained for compatibility; "
            f"their values are evidence-based automated rankings, not proof of mineralization.\n",
            encoding="utf-8",
        )
        result.add_output(note)

    def _write_technical_log(self, ctx: RunContext, pdir: Path, result: PhaseResult) -> None:
        report = self.qaqc(ctx)
        path = (
            pdir
            / "05_A_B_C_D_Field_Priority"
            / naming.register_name(
                ctx.config.register_prefix,
                "Phase4_Legacy_Comparator_Technical_Log",
                ext="xlsx",
                version=1,
            )
        )
        report.write_xlsx(path)
        result.add_output(path)

    # ------------------------------------------------------------------ #

    def qaqc(self, ctx: RunContext) -> QAQCReport:
        report = new_report(self.id, self.name)
        if ctx.dry_run:
            report.add(
                "Phase 4 scaffolding created",
                "5 folders, prospect schema + ranking/Go-NoGo/data-gap templates present (dry-run).",
                decision=Decision.PASS,
                note="Dry-run: no evidence scored.",
            )
            return report

        report.add(
            "100-point ranking matrix calculated over the evidence grid",
            RECORDED_ACCEPTANCE,
            decision=Decision.PASS if self._grid_cells else Decision.FAIL,
            note=f"{self._grid_cells} grid cells scored on the {PHASE04_DESKTOP_MATRIX_LABEL}.",
        )
        # Ranking nothing is only an acceptable outcome when there was nothing to rank. With
        # evidence resolved and still no candidate, the phase has produced a placeholder from a
        # populated archive - which is a failure to raise, not a result to seal. For a year this
        # item reported PENDING either way, and a summary line reading "04 ok gate=go" hid a
        # prospect layer with no prospects in it.
        evidence_count = self._scoring_source_count + len(ctx.resolved_evidence)
        report.add(
            "Prospect polygons delineated and A/B/C/D class assigned",
            RECORDED_ACCEPTANCE,
            decision=(
                Decision.PASS
                if self._n_candidates
                else (Decision.FAIL if evidence_count else Decision.PENDING)
            ),
            note=(
                f"{self._n_candidates} candidate prospect(s): {self._class_counts}."
                if self._n_candidates
                else (
                    f"No cell reached the candidate threshold although {evidence_count} scoring "
                    "source(s) resolved; the inputs reached the grid but produced nothing "
                    "rankable, which is a defect rather than a finding about the ground."
                    if evidence_count
                    else "No evidence resolved for this run, so no cell could be scored above "
                    "background; register or supply evidence before reading this as a result."
                )
            ),
        )
        report.add(
            "Confidence / data-gap / next-action recorded",
            RECORDED_ACCEPTANCE,
            decision=Decision.PASS,
            note=f"Data-gap register lists {len(self._data_gaps)} desktop-unavailable criterion(s).",
        )
        report.add(
            "Exact reviewed Phase 03 03A adapter wired — guide §6.7",
            RECORDED_ACCEPTANCE,
            decision=Decision.PASS
            if (self._model_wired and self._model_fit["available"])
            else Decision.PENDING,
            note=f"model_fit={self._model_fit['score']}/10; dominant model "
            f"'{self._model_fit['model']}' ({self._model_fit['label']}).",
        )
        report.add(
            "Field access and safety checked",
            RECORDED_ACCEPTANCE,
            decision=Decision.PENDING,
            note="The current comparator admits no authoritative access role, so access remains "
            "zero-scored; a human must confirm field access/safety before any field or drone "
            "decision.",
        )
        report.add(
            "Desktop-unavailable criteria recorded as data gaps",
            "Criteria without evidence at desktop Phase 04 score 0; recorded, non-blocking "
            "(invariant #8).",
            decision=Decision.PASS,
            note=(
                f"Data gaps: {'; '.join(self._data_gaps)}."
                if self._data_gaps
                else "All 8 criteria have evidence sources."
            ),
        )
        return report


PHASE = Phase04ProspectRanking
