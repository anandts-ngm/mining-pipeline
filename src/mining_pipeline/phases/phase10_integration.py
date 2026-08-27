"""Phase 10 integrated evidence scoring, target decisions, and deliverable assembly."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, cast

from mining_pipeline.core import (
    drone_survey,
    magnetic_processing,
    pdf_map,
    qgis_project,
    soil_grid,
    target_integration,
    vector_io,
)
from mining_pipeline.core.ingestion import IngestFailure
from mining_pipeline.core.qaqc import Decision, QAQCReport, new_report
from mining_pipeline.phases.base import Phase, PhaseResult, RequiredProduct, RunContext
from mining_pipeline.products import report_docx

if TYPE_CHECKING:  # pragma: no cover - import cost only matters at runtime
    import geopandas as gpd
    import pandas as pd


class Phase10DataError(Exception):
    """Phase 10 cannot proceed on the bound predecessor products."""


#: Free-text cells that mean "nothing observed", not an observation.
_BLANK_TEXT = {"", "nan", "none", "no", "-", "n/a"}


class Phase10Integration(Phase):
    id = "10"
    name = "Integrated Interpretation and Final Target Ranking"
    mode = "build"
    consumes_raw_archive = False
    input_numbers: list[int] = []
    software = "QGIS, Harmonica/WMM magnetic processing, statistical validation, Excel, Word"
    output_summary = (
        "Final integrated evidence database, hundred-point target ranking, target description "
        "sheets, Go/No-Go decision log, recommended-work package"
    )
    custom_subfolders = [
        "00_QGIS_Master",
        "01_Integrated_Evidence",
        "02_Final_Targets",
        "03_Target_Sheets",
        "04_Decision_Log",
        "05_Recommended_Work",
        "06_Analytical_Confidence",
        "07_Final_Maps",
        "08_Final_Report",
        "09_Magnetics_Trial",
    ]
    required_products = (
        RequiredProduct("Integrated interpretation report", "08_Final_Report/*.docx"),
        RequiredProduct("Integrated geology-geochemistry map", "07_Final_Maps/*.pdf"),
        RequiredProduct("Final target polygons", "02_Final_Targets/*.gpkg"),
        RequiredProduct("Final target ranking table", "02_Final_Targets/*Ranking*.xlsx"),
        RequiredProduct("Target description sheets", "03_Target_Sheets/*.docx"),
        RequiredProduct("Final integrated QGIS project", "00_QGIS_Master/*.qgz"),
    )
    non_overridable_qaqc_items = frozenset({"Licence boundary containment"})
    gate_condition = (
        "Final targets exist only where the Phase 04 polygons meet verified evidence: the "
        "hundred-point matrix is computed per target from sealed predecessor products, classes "
        "and Go/Conditional-Go/No-Go decisions follow the methodology's thresholds and the "
        "three-independent-evidence rule, and every absent evidence type is a named data gap "
        "on the target it weakens."
    )

    def __init__(self) -> None:
        self._notes: list[str] = []
        self._gaps: list[str] = []
        self._ingest_failures: list[IngestFailure] = []
        self._sources: list[dict[str, str]] = []
        self._targets: gpd.GeoDataFrame | None = None
        self._risks: pd.DataFrame | None = None
        self._assay_rows = 0
        self._assay_samples = 0
        self._soil_points = 0
        self._mineralized_observations = 0
        self._pxrf_verdicts: pd.DataFrame | None = None
        self._rs_support: tuple[int, int] | None = None
        self._project_path: Path | None = None
        self._boundary_union = None
        self._magnetic_trial: magnetic_processing.MagneticTrialResult | None = None

    def ingest_failures(self) -> tuple[IngestFailure, ...]:
        return tuple(self._ingest_failures)

    # -- run ------------------------------------------------------------------------------

    def run(self, ctx: RunContext) -> PhaseResult:
        result = PhaseResult(self.id, status="dry-run" if ctx.dry_run else "ok")
        root = ctx.phase_dir(self.id)
        if ctx.dry_run:
            self._notes.append("dry run: no predecessor product was opened.")
            result.add_output(self._write_report(ctx, root))
            result.log("dry-run Phase 10 paths and report shape created")
            return result

        prospects = self._read_targets(ctx)
        evidence = self._read_evidence(ctx)
        boundary = cast("gpd.GeoDataFrame | None", evidence.get("boundary"))
        try:
            prospects, self._boundary_union = target_integration.clip_targets_to_boundary(
                prospects, boundary
            )
        except ValueError as exc:
            raise Phase10DataError(str(exc)) from exc
        try:
            self._magnetic_trial = magnetic_processing.attach_configured_phase10_trial(
                ctx, root, boundary, result, self._sources, self._notes, self._gaps
            )
        except magnetic_processing.MagneticProcessingError as exc:
            raise Phase10DataError(f"configured magnetic acquisition failed: {exc}") from exc
        targets = self._score(prospects, evidence)
        self._targets = targets
        self._risks = self._collect_risks(targets)

        result.add_output(self._write_evidence_gpkg(ctx, root, evidence, targets))
        for path in self._write_targets(ctx, root, targets):
            result.add_output(path)
        for path in self._write_sheets(ctx, root, targets, evidence):
            result.add_output(path)
        result.add_output(self._write_decision_log(ctx, root, targets))
        recommended = self._write_recommended_work(ctx, root, targets, evidence)
        if recommended is not None:
            result.add_output(recommended)
        for path in self._write_analytical_confidence(ctx, root, evidence):
            result.add_output(path)
        result.add_output(self._write_map(ctx, root, evidence, targets))
        result.add_output(self._write_report(ctx, root))
        result.add_output(self._write_source_register(ctx, root))
        self._project_path = self._write_qgis_project(ctx, root)
        result.add_output(self._project_path)
        return result

    def _write_qgis_project(self, ctx: RunContext, root: Path) -> Path:
        path = (
            root
            / "00_QGIS_Master"
            / f"{ctx.config.data_prefix}_Phase10_Final_Integrated_Interpretation.qgz"
        )
        packages = sorted(root.rglob("*.gpkg"))
        layers, extent = qgis_project.layers_from_geopackages(
            path,
            ((package, package.parent.name.replace("_", " ")) for package in packages),
        )
        terrain_name = None
        phase05 = ctx.optional_phase_dir("05")
        terrain = (
            next(iter(sorted(phase05.rglob("*_Drone_DTM_EPSG*_v*.tif"))), None)
            if phase05 is not None
            else None
        )
        if terrain is not None:
            minimum, maximum = drone_survey.display_range(terrain)
            source = os.path.relpath(terrain, path.parent).replace("\\", "/")
            terrain_name = "Drone DTM"
            layers.insert(
                0,
                qgis_project.QgzLayer(
                    terrain_name,
                    source,
                    "Raster",
                    provider="gdal",
                    raster_style=qgis_project.pseudocolor_style(minimum, maximum, ramp="terrain"),
                    group="Terrain and 3D",
                ),
            )
        layers[:0] = magnetic_processing.qgis_raster_layers(path, root / "09_Magnetics_Trial")
        return qgis_project.write_layered_qgz(
            path,
            epsg=ctx.config.target_epsg,
            title=f"{ctx.config.project.name} Phase 10 Final Integrated Interpretation",
            layers=layers,
            initial_extent=extent,
            terrain_layer_name=terrain_name,
        )

    # -- readers --------------------------------------------------------------------------

    def _predecessor_file(self, ctx: RunContext, phase_id: str, pattern: str) -> Path | None:
        directory = ctx.optional_phase_dir(phase_id)
        if directory is None:
            self._gaps.append(f"phase {phase_id} is not bound to this run ({pattern})")
            return None
        found = next(iter(sorted(directory.rglob(pattern))), None)
        if found is None:
            self._gaps.append(f"phase {phase_id} carries no {pattern}")
        return found

    def _record_source(
        self, phase_id: str, path: Path, role: str, support_kind: str = "global"
    ) -> None:
        self._sources.append(
            {
                "source_phase": phase_id,
                "source_file": path.name,
                "role": role,
                "support_kind": support_kind,
            }
        )

    def _read_layer(
        self,
        ctx: RunContext,
        phase_id: str,
        pattern: str,
        layer: str,
        role: str,
        support_kind: str = "global",
    ) -> gpd.GeoDataFrame | None:
        import geopandas as gpd

        path = self._predecessor_file(ctx, phase_id, pattern)
        if path is None:
            return None
        try:
            frame = gpd.read_file(path, layer=layer)
        except Exception as exc:  # noqa: BLE001 - a bound product that fails to read must show
            failure = IngestFailure.from_exception(
                path, input_kind=f"phase{phase_id}_product", stage="read", error=exc
            )
            self._ingest_failures.append(failure)
            self._notes.append(f"bound product failed: {failure.note()}")
            return None
        self._record_source(phase_id, path, role, support_kind)
        frame.attrs["source_file"] = path.name
        return frame.to_crs(epsg=ctx.config.target_epsg)

    def _read_targets(self, ctx: RunContext) -> gpd.GeoDataFrame:
        prospects = self._read_layer(
            ctx,
            "04",
            "*Prospect_Polygons*.gpkg",
            "prospect_candidate_areas",
            "target geometry and desktop criterion scores",
        )
        if prospects is None or prospects.empty:
            raise Phase10DataError(
                "Phase 04 prospect polygons are not available to this run: final targets "
                "cannot exist without the geometry they refine"
            )
        return prospects

    def _survey_remote_sensing(self, ctx: RunContext) -> None:
        """Acknowledge the bound Phase 02 products for what they are.

        The preprocessing phase delivers reprojected scenes, indices and footprint vectors -
        support products the interpretation overlays, not validated alteration anomalies. They
        must appear in the source register (a resolved input is used, never ignored), and the
        remote-sensing criterion still scores from validated anomaly evidence, which does not
        exist yet.
        """

        directory = ctx.optional_phase_dir("02")
        if directory is None or not directory.is_dir():
            self._gaps.append("phase 02 is not bound to this run (remote-sensing support)")
            return
        rasters = sum(1 for _ in directory.rglob("*.tif"))
        vectors = sum(1 for _ in directory.rglob("*.gpkg"))
        self._rs_support = (rasters, vectors)
        self._sources.append(
            {
                "source_phase": "02",
                "source_file": f"{rasters} raster(s), {vectors} GeoPackage(s) under {directory.name}",
                "role": "remote-sensing support products (preprocessed scenes and vectors)",
                "support_kind": "global",
            }
        )

    def _read_evidence(self, ctx: RunContext) -> dict[str, object]:
        import pandas as pd

        evidence: dict[str, object] = {}
        self._survey_remote_sensing(ctx)
        evidence["geology"] = self._read_layer(
            ctx,
            "03",
            "*Geological_Evidence_Layers*.gpkg",
            "geology_units_50k_polygon",
            "geological framework",
        )
        evidence["faults"] = self._read_layer(
            ctx, "03", "*Geological_Evidence_Layers*.gpkg", "faults_structures_line", "structure"
        )
        evidence["occurrences"] = self._read_layer(
            ctx,
            "03",
            "*Geological_Evidence_Layers*.gpkg",
            "mineral_occurrences_point",
            "occurrence context",
        )
        evidence["boundary"] = self._read_layer(
            ctx,
            "04",
            "*Evidence_Overlay*.gpkg",
            "license_boundary",
            "authoritative licence boundary",
        )
        evidence["drone_structures"] = self._read_layer(
            ctx,
            "05",
            "*Structure_Outcrop_Interpretation*.gpkg",
            "structure_interpretation_line",
            "drone structural interpretation",
            "drone_structure",
        )
        observations = self._read_layer(
            ctx,
            "06",
            "*Field_Observation_Points*.gpkg",
            "recon_observation_point",
            "field observations",
            "field_observation",
        )
        evidence["observations"] = observations
        rock = self._read_layer(
            ctx,
            "07",
            "*Sampling_Database*.gpkg",
            "rockchip_sample_point",
            "rock-chip sample locations",
            "rock_sample",
        )
        assays = self._read_workbook(
            ctx,
            "07",
            "*Assay_Import.xlsx",
            "assay_import",
            "laboratory assays",
            "rock_assay",
        )
        if rock is not None and assays is not None and len(assays):
            # The campaign fences come from mapped routine rock samples only: the workbook also
            # carries blind controls and ids the sampling database cannot place, and a CRM in
            # the percentile population shifts every fence and therefore every target score.
            rock_ids = set(rock["sample_id"].astype(str))
            routine_assays = assays[assays["sample_id"].astype(str).isin(rock_ids)]
            excluded = len(assays) - len(routine_assays)
            if excluded:
                self._notes.append(
                    f"{excluded} assay row(s) excluded from the campaign fences: QC controls "
                    "and ids absent from the rock sampling database."
                )
            self._assay_rows = len(routine_assays)
            self._assay_samples = int(routine_assays["sample_id"].nunique())
            thresholds = target_integration.assay_thresholds(routine_assays)
            standings = target_integration.flag_assay_anomalies(routine_assays, thresholds)
            rock = rock.merge(standings, on="sample_id", how="left")
            evidence["assay_thresholds"] = thresholds
        evidence["rock"] = rock
        evidence["assays"] = assays
        soil = self._read_layer(
            ctx,
            "09",
            "*Soil_Anomaly_Database*.gpkg",
            "soil_anomaly_point",
            "systematic soil geochemistry",
            "soil",
        )
        evidence["soil"] = soil
        if soil is not None:
            self._soil_points = len(soil)
        evidence["corridors"] = self._read_layer(
            ctx,
            "09",
            "*Soil_Anomaly_Database*.gpkg",
            "anomaly_corridor",
            "soil anomaly corridors",
            "soil",
        )
        evidence["trench_candidates"] = self._read_layer(
            ctx,
            "09",
            "*Next_Phase_Targets*.gpkg",
            "trench_candidate",
            "trench candidates",
            "soil",
        )
        self._pxrf_verdicts = self._read_workbook(
            ctx,
            "08",
            "*pXRF_vs_Lab_Comparison.xlsx",
            "element_verdicts",
            "pXRF reliability verdicts",
            "global",
        )
        evidence["phase07_qaqc"] = self._read_workbook(
            ctx, "07", "*Phase07_QAQC_Log.xlsx", 0, "rock-chip QA/QC state", "rock_assay"
        )
        evidence["phase09_qaqc"] = self._read_workbook(
            ctx, "09", "*Phase09_QAQC_Log.xlsx", 0, "soil QA/QC state", "soil"
        )
        if isinstance(evidence.get("assays"), pd.DataFrame) and self._assay_samples:
            self._notes.append(
                f"laboratory evidence: {self._assay_rows} assay row(s) across "
                f"{self._assay_samples} sample(s)."
            )
        return evidence

    def _read_workbook(
        self,
        ctx: RunContext,
        phase_id: str,
        pattern: str,
        sheet: object,
        role: str,
        support_kind: str = "global",
    ) -> pd.DataFrame | None:
        import pandas as pd

        path = self._predecessor_file(ctx, phase_id, pattern)
        if path is None:
            return None
        try:
            frame = pd.read_excel(path, sheet_name=sheet)  # ty: ignore[no-matching-overload]
        except Exception as exc:  # noqa: BLE001 - a bound product that fails to read must show
            failure = IngestFailure.from_exception(
                path, input_kind=f"phase{phase_id}_product", stage="read", error=exc
            )
            self._ingest_failures.append(failure)
            self._notes.append(f"bound product failed: {failure.note()}")
            return None
        self._record_source(phase_id, path, role, support_kind)
        return frame

    # -- scoring --------------------------------------------------------------------------

    def _score(self, prospects: gpd.GeoDataFrame, evidence: dict) -> gpd.GeoDataFrame:
        import pandas as pd

        targets = prospects.copy()
        soil = evidence.get("soil")
        class_columns = (
            tuple(column for column in soil.columns if column.endswith("_class"))
            if soil is not None
            else ()
        )
        soil_inside = target_integration.points_within(targets, soil) if soil is not None else None
        rock = evidence.get("rock")
        rock_inside = target_integration.points_within(targets, rock) if rock is not None else None
        observations = evidence.get("observations")
        obs_inside = (
            target_integration.points_within(targets, observations)
            if observations is not None
            else None
        )
        corridors = evidence.get("corridors")
        trench = evidence.get("trench_candidates")
        drone = evidence.get("drone_structures")

        rows = []
        for index, target in enumerate(targets.itertuples()):
            weights = target_integration.WEIGHTS
            geology = target_integration.rescaled(target.score_geology, 20, weights["geology"])
            structure_desktop = target_integration.rescaled(
                target.score_structure, 10, weights["structure"]
            )
            drone_lines = (
                int(drone[drone.geometry.intersects(target.geometry)].shape[0])
                if drone is not None
                else 0
            )
            structure = max(structure_desktop, weights["structure"] * 0.6 if drone_lines else 0.0)
            soil_points = soil_inside[index] if soil_inside is not None else None
            geochem_score, best_class = target_integration.soil_geochem_score(
                soil_points, class_columns
            )
            geochem_basis = f"best soil class {best_class}" if best_class else None
            if best_class is None:
                geochem_score = (
                    target_integration.rescaled(target.score_geochem, 20, weights["geochemistry"])
                    * 2.0
                    / 3.0
                )
                geochem_basis = "historical maps only; no systematic soil coverage (data gap)"
            rocks = rock_inside[index] if rock_inside is not None else None
            assay, assay_basis = target_integration.assay_score(rocks)
            obs = obs_inside[index] if obs_inside is not None else None
            mineralized = _text_count(obs, "mineralization") + _text_count(rocks, "mineralization")
            altered = _text_count(obs, "alteration") + _text_count(rocks, "alteration")
            field_min = target_integration.presence_score(
                mineralized, weights["field_mineralization"]
            )
            alteration = target_integration.presence_score(altered, weights["alteration"])
            # Phase 02's current handoff is explicitly support-only. A contextual Phase 04
            # desktop score is not a validated alteration anomaly and cannot become target points.
            remote = 0.0
            cmcs = target_integration.rescaled(target.score_occurrence, 15, weights["cmcs"])
            quality = target_integration.rescaled(
                float(pd.to_numeric(pd.Series([target.score_access]), errors="coerce").iloc[0] or 0)
                + float(
                    pd.to_numeric(pd.Series([target.score_confidence]), errors="coerce").iloc[0]
                    or 0
                ),
                10,
                weights["data_quality"],
            )
            flags = {
                "geology": geology > 0,
                "structure": structure > 0 or drone_lines > 0,
                "alteration": altered > 0,
                "soil_anomaly": best_class is not None
                and soil_grid.class_rank(best_class) >= soil_grid.class_rank("moderate"),
                "assay": rocks is not None
                and len(rocks)
                and set(rocks.get("assay_standing", [])) & {"p90", "p95"},
                "mineralization": mineralized > 0,
                "occurrence": cmcs > 0,
                "remote_sensing": remote > 0,
            }
            evidence_count = sum(bool(value) for value in flags.values())
            total = round(
                geology
                + structure
                + alteration
                + geochem_score
                + assay
                + field_min
                + remote
                + cmcs
                + quality,
                1,
            )
            confirmed = bool(flags["assay"]) or mineralized > 0
            corridor_open = bool(
                corridors is not None
                and len(corridors)
                and corridors[corridors.geometry.intersects(target.geometry)][
                    ["open_north", "open_south", "open_east", "open_west"]
                ].any(axis=None)
            )
            trench_inside = bool(
                trench is not None
                and len(trench)
                and trench.geometry.intersects(target.geometry).any()
            )
            rows.append(
                {
                    "target_id": str(target.candidate_id).replace("-PSP-", "-TGT-"),
                    "previous_rank": target.rank,
                    "previous_score": target.max_score,
                    "geology_score": round(geology, 1),
                    "structure_score": round(structure, 1),
                    "alteration_score": round(alteration, 1),
                    "geochem_score": round(geochem_score, 1),
                    "assay_score": round(assay, 1),
                    "field_score": round(field_min, 1),
                    "remote_sensing_score": round(remote, 1),
                    "cmcs_score": round(cmcs, 1),
                    "data_quality_score": round(quality, 1),
                    "total_score": total,
                    "target_class": target_integration.classify(total),
                    "evidence_count": evidence_count,
                    "confirmed_on_ground": confirmed,
                    "decision": target_integration.decide(total, evidence_count, confirmed),
                    "best_soil_class": best_class,
                    "geochem_basis": geochem_basis,
                    "assay_basis": assay_basis,
                    "samples_inside": int(len(rocks)) if rocks is not None else 0,
                    "assayed_samples_inside": (
                        int(rocks["assay_standing"].notna().sum())
                        if rocks is not None and "assay_standing" in rocks.columns
                        else 0
                    ),
                    "mineralized_observations": mineralized,
                    "alteration_observations": altered,
                    "drone_structure_lines": drone_lines,
                    "corridor_open_inside": corridor_open,
                    "trench_candidate_inside": trench_inside,
                }
            )
            self._mineralized_observations += mineralized
        scored = pd.DataFrame(rows, index=targets.index)
        for column in scored.columns:
            targets[column] = scored[column]
        targets["final_rank"] = (
            targets["total_score"].rank(ascending=False, method="min").astype(int)
        )
        return targets.sort_values("final_rank")

    def _collect_risks(self, targets: gpd.GeoDataFrame) -> pd.DataFrame:
        import pandas as pd

        rows: list[dict[str, str]] = []
        for _, row in targets.iterrows():
            rows.extend(target_integration.risk_rows(row))
        return pd.DataFrame(
            rows,
            columns=["target_id", "risk_type", "risk_level", "description", "required_action"],
        )

    # -- products -------------------------------------------------------------------------

    def _write_evidence_gpkg(
        self, ctx: RunContext, root: Path, evidence: dict, targets: gpd.GeoDataFrame
    ) -> Path:
        path = (
            root
            / "01_Integrated_Evidence"
            / ctx.data_name(
                "Final_Integrated_Evidence",
                crs_or_param=f"EPSG{ctx.config.target_epsg}",
                ext="gpkg",
            )
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        wrote = False
        layer_map = {
            "license_boundary": "boundary",
            "final_geology": "geology",
            "final_structures": "faults",
            "drone_structures": "drone_structures",
            "field_observations": "observations",
            "rock_assay_points": "rock",
            "soil_anomaly_points": "soil",
            "soil_anomaly_corridors": "corridors",
            "occurrences": "occurrences",
        }
        for layer_name, key in layer_map.items():
            frame = evidence.get(key)
            if frame is None or not len(frame):
                continue
            enriched = frame.copy()
            enriched["evidence_type"] = layer_name
            enriched["source_file"] = frame.attrs.get("source_file", "")
            vector_io.write_layer(enriched, path, layer=layer_name, mode="a" if wrote else "w")
            wrote = True
        vector_io.write_layer(targets, path, layer="final_targets", mode="a" if wrote else "w")
        return path

    def _write_targets(self, ctx: RunContext, root: Path, targets: gpd.GeoDataFrame) -> list[Path]:
        import pandas as pd

        directory = root / "02_Final_Targets"
        directory.mkdir(parents=True, exist_ok=True)
        polygons = directory / ctx.data_name(
            "Final_Target_Polygons", crs_or_param=f"EPSG{ctx.config.target_epsg}", ext="gpkg"
        )
        polygons.unlink(missing_ok=True)
        vector_io.write_layer(targets, polygons, layer="final_target", mode="w")
        table = pd.DataFrame(targets.drop(columns="geometry"))
        ranking = directory / (f"{ctx.config.register_prefix}_Final_Target_Ranking_Table.xlsx")
        with pd.ExcelWriter(ranking) as workbook:
            table.to_excel(workbook, sheet_name="final_ranking", index=False)
            pd.DataFrame(
                [
                    {"criterion": name, "weight": weight}
                    for name, weight in target_integration.WEIGHTS.items()
                ]
            ).to_excel(workbook, sheet_name="scoring_matrix", index=False)
            assert self._risks is not None
            self._risks.to_excel(workbook, sheet_name="risk_data_gaps", index=False)
        risks_path = directory / ctx.data_name(
            "Final_Target_Risk_DataGap", crs_or_param=f"EPSG{ctx.config.target_epsg}", ext="gpkg"
        )
        risks_path.unlink(missing_ok=True)
        risk_frame = targets[["target_id", "geometry"]].merge(self._risks, on="target_id")
        if len(risk_frame):
            vector_io.write_layer(risk_frame, risks_path, layer="target_risk", mode="w")
            return [polygons, ranking, risks_path]
        return [polygons, ranking]

    def _write_sheets(
        self, ctx: RunContext, root: Path, targets: gpd.GeoDataFrame, evidence: dict
    ) -> list[Path]:
        directory = root / "03_Target_Sheets"
        directory.mkdir(parents=True, exist_ok=True)
        outputs = []
        assays = evidence.get("assays")
        rock = evidence.get("rock")
        for _, target in targets.iterrows():
            outputs.append(self._write_one_sheet(ctx, directory, target, assays, rock))
        return outputs

    def _write_one_sheet(self, ctx: RunContext, directory: Path, target, assays, rock) -> Path:
        import pandas as pd

        criterion_rows = tuple(
            (name.replace("_score", "").replace("_", " "), f"{target[name]:.1f}", str(weight))
            for name, weight in (
                ("geology_score", target_integration.WEIGHTS["geology"]),
                ("structure_score", target_integration.WEIGHTS["structure"]),
                ("alteration_score", target_integration.WEIGHTS["alteration"]),
                ("geochem_score", target_integration.WEIGHTS["geochemistry"]),
                ("assay_score", target_integration.WEIGHTS["assay"]),
                ("field_score", target_integration.WEIGHTS["field_mineralization"]),
                ("remote_sensing_score", target_integration.WEIGHTS["remote_sensing"]),
                ("cmcs_score", target_integration.WEIGHTS["cmcs"]),
                ("data_quality_score", target_integration.WEIGHTS["data_quality"]),
            )
        )
        evidence_rows = tuple(
            (item["role"], item["source_file"], f"phase {item['source_phase']}")
            for item in self._sources
            if target_integration.source_supports_target(item, target)
        )
        assay_blocks: tuple[report_docx.Block, ...] = (
            report_docx.Paragraph("No laboratory-assayed sample falls inside this target."),
        )
        if (
            assays is not None
            and rock is not None
            and len(rock)
            and int(target["assayed_samples_inside"])
        ):
            inside_ids = set(rock[rock.geometry.within(target.geometry)]["sample_id"].astype(str))
            table = assays[
                assays["sample_id"].astype(str).isin(inside_ids)
                & assays["element"].isin(("Cu", "Au", "Ag", "Pb", "Zn", "Mo", "As"))
                & ~assays["censored"]
            ]
            if len(table):
                assay_blocks = (
                    report_docx.Table(
                        header=("Sample", "Element", "Value ppm", "Method", "Certificate"),
                        rows=tuple(
                            (
                                str(r.sample_id),
                                str(r.element),
                                f"{r.value_ppm:,.2f}" + (" (over limit)" if r.over_limit else ""),
                                str(r.method),
                                str(r.lab_certificate),
                            )
                            for r in table.itertuples()
                        ),
                    ),
                )
        risk_rows = (
            self._risks[self._risks["target_id"] == target["target_id"]]
            if self._risks is not None
            else pd.DataFrame()
        )
        report = report_docx.Report(
            title=f"Target sheet {target['target_id']}",
            subtitle=(_subtitle(ctx),),
            sections=(
                report_docx.Section(
                    "Identification",
                    (
                        report_docx.Table(
                            header=("Field", "Value"),
                            rows=(
                                ("Target", str(target["target_id"])),
                                ("Class", str(target["target_class"])),
                                ("Decision", str(target["decision"])),
                                ("Total score", f"{target['total_score']:.1f} / 100"),
                                ("Final rank", str(target["final_rank"])),
                                (
                                    "Previous (Phase 04)",
                                    f"rank {target['previous_rank']}, "
                                    f"score {target['previous_score']}",
                                ),
                                ("Evidence types present", str(target["evidence_count"])),
                                ("Area (ha)", f"{target.get('area_ha', float('nan')):.1f}"),
                            ),
                        ),
                    ),
                ),
                report_docx.Section(
                    "Hundred-point criteria",
                    (
                        report_docx.Table(
                            header=("Criterion", "Score", "Weight"), rows=criterion_rows
                        ),
                        report_docx.Paragraph(
                            f"Geochemistry basis: {target['geochem_basis']}. Assay basis: "
                            f"{target['assay_basis']}."
                        ),
                    ),
                ),
                report_docx.Section("Laboratory results inside the target", assay_blocks),
                report_docx.Section(
                    "Evidence sources (exact files)",
                    (
                        report_docx.Table(
                            header=("Evidence", "Source file", "Phase"), rows=evidence_rows
                        ),
                    ),
                ),
                report_docx.Section(
                    "Risks and data gaps",
                    (
                        report_docx.Bullets(
                            tuple(
                                f"{r.risk_type} ({r.risk_level}): {r.description} - "
                                f"{r.required_action}"
                                for r in risk_rows.itertuples()
                            )
                            or ("none recorded",)
                        ),
                    ),
                ),
            ),
        )
        return report_docx.write_report(
            report, directory / (f"{ctx.config.data_prefix}_{target['target_id']}_Sheet_v01.docx")
        )

    def _write_decision_log(self, ctx: RunContext, root: Path, targets: gpd.GeoDataFrame) -> Path:
        import pandas as pd

        path = (
            root / "04_Decision_Log" / (f"{ctx.config.register_prefix}_Go_NoGo_Decision_Log.xlsx")
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        log = pd.DataFrame(targets.drop(columns="geometry"))[
            [
                "target_id",
                "final_rank",
                "total_score",
                "target_class",
                "evidence_count",
                "confirmed_on_ground",
                "decision",
                "geochem_basis",
                "assay_basis",
            ]
        ]
        rules = pd.DataFrame(
            [
                {
                    "rule": "GO",
                    "condition": "score strictly above 75, >= 3 independent evidence types, "
                    "ground-confirmed (assay or observed mineralization)",
                },
                {
                    "rule": "CONDITIONAL_GO",
                    "condition": "score 50 to 75 inclusive, or above 75 while failing an "
                    "independent-evidence or confirmation conjunct",
                },
                {"rule": "NO_GO", "condition": "score < 50 (class C targets stay under review)"},
            ]
        )
        with pd.ExcelWriter(path) as workbook:
            log.to_excel(workbook, sheet_name="decisions", index=False)
            rules.to_excel(workbook, sheet_name="decision_rules", index=False)
        return path

    def _write_recommended_work(
        self, ctx: RunContext, root: Path, targets: gpd.GeoDataFrame, evidence: dict
    ) -> Path | None:
        import geopandas as gpd

        rows = []
        for _, target in targets.iterrows():
            for kind in target_integration.recommended_work(target):
                rows.append(
                    {
                        "target_id": target["target_id"],
                        "work_type": kind,
                        "decision": target["decision"],
                        "priority": int(target["final_rank"]),
                        "geometry": target.geometry,
                    }
                )
        if not rows:
            self._notes.append("No recommended-work feature was derivable.")
            return None
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            rows, geometry="geometry", crs=targets.crs
        )
        path = (
            root
            / "05_Recommended_Work"
            / ctx.data_name(
                "Recommended_Next_Work", crs_or_param=f"EPSG{ctx.config.target_epsg}", ext="gpkg"
            )
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        vector_io.write_layer(frame, path, layer="recommended_work", mode="w")
        trench = evidence.get("trench_candidates")
        if trench is not None and len(trench):
            vector_io.write_layer(trench, path, layer="trench_corridor_from_phase09", mode="a")
        return path

    def _write_analytical_confidence(
        self, ctx: RunContext, root: Path, evidence: dict
    ) -> list[Path]:
        import pandas as pd

        directory = root / "06_Analytical_Confidence"
        directory.mkdir(parents=True, exist_ok=True)
        log = directory / (f"{ctx.config.register_prefix}_Assay_QAQC_Log.xlsx")
        with pd.ExcelWriter(log) as workbook:
            for sheet, key in (
                ("rock_chip_phase07", "phase07_qaqc"),
                ("soil_phase09", "phase09_qaqc"),
            ):
                frame = evidence.get(key)
                (frame if frame is not None else pd.DataFrame()).to_excel(
                    workbook, sheet_name=sheet, index=False
                )
            thresholds = evidence.get("assay_thresholds")
            (thresholds if thresholds is not None else pd.DataFrame()).to_excel(
                workbook, sheet_name="rock_assay_percentiles", index=False
            )
        correlation: tuple[report_docx.Block, ...]
        if self._pxrf_verdicts is None or not len(self._pxrf_verdicts):
            correlation = (
                report_docx.Paragraph(
                    "The Phase 08 comparison workbook is not bound; the handheld's per-element "
                    "reliability stands unquantified in this package."
                ),
            )
        else:
            frame = self._pxrf_verdicts.fillna("-")
            correlation = (
                report_docx.Table(
                    header=tuple(str(column) for column in frame.columns[:6]),
                    rows=tuple(
                        tuple(str(value)[:24] for value in row[:6])
                        for row in frame.itertuples(index=False)
                    ),
                ),
                report_docx.Paragraph(
                    "Verdicts are Phase 08's: rank correlation decides field usability; "
                    "absolute grades remain the laboratory's."
                ),
            )
        report = report_docx.Report(
            title="Phase 10 pXRF-Laboratory Correlation Summary",
            subtitle=(_subtitle(ctx),),
            sections=(report_docx.Section("Per-element verdicts", correlation),),
        )
        correlation_path = report_docx.write_report(
            report, directory / (f"{ctx.config.data_prefix}_pXRF_Lab_Correlation_v01.docx")
        )
        return [log, correlation_path]

    def _write_map(
        self, ctx: RunContext, root: Path, evidence: dict, targets: gpd.GeoDataFrame
    ) -> Path:
        directory = root / "07_Final_Maps"
        directory.mkdir(parents=True, exist_ok=True)
        layers = []

        def layer(key: str, name: str, stroke, fill=None, width=1.0, dashed=False) -> None:
            frame = evidence.get(key)
            if frame is not None and len(frame):
                layers.append(
                    pdf_map.MapLayer(
                        name=name,
                        geometries=tuple(frame.geometry),
                        stroke=stroke,
                        fill=fill,
                        line_width=width,
                        dashed=dashed,
                    )
                )

        layer("geology", "Geology (1:50k)", (0.55, 0.55, 0.55), width=0.5)
        layer("faults", "Faults / structures", (0.35, 0.2, 0.05), width=0.8)
        observations = evidence.get("observations")
        if observations is not None and len(observations):
            observed = observations[
                ~observations["alteration"].astype(str).str.strip().str.casefold().isin(_BLANK_TEXT)
                | ~observations["mineralization"]
                .astype(str)
                .str.strip()
                .str.casefold()
                .isin(_BLANK_TEXT)
            ]
            if len(observed):
                layers.append(
                    pdf_map.MapLayer(
                        name="Field alteration / mineralization observations",
                        geometries=tuple(observed.geometry.buffer(25)),
                        stroke=(0.15, 0.5, 0.35),
                        fill=(0.65, 0.85, 0.7),
                        line_width=0.5,
                    )
                )
        soil = evidence.get("soil")
        if soil is not None and len(soil):
            class_columns = [c for c in soil.columns if c.endswith("_class")]
            if class_columns:
                ranks = soil[class_columns].map(soil_grid.class_rank).max(axis=1)
                hot = soil[ranks >= soil_grid.class_rank("strong")]
                if len(hot):
                    layers.append(
                        pdf_map.MapLayer(
                            name="Soil anomaly (strong+)",
                            geometries=tuple(hot.geometry.buffer(40)),
                            stroke=(0.85, 0.35, 0.05),
                            fill=(0.98, 0.75, 0.5),
                            line_width=0.5,
                        )
                    )
        rock = evidence.get("rock")
        if rock is not None and len(rock) and "assay_standing" in rock.columns:
            anomalous = rock[rock["assay_standing"].isin(("p90", "p95"))]
            if len(anomalous):
                layers.append(
                    pdf_map.MapLayer(
                        name="Anomalous rock assays",
                        geometries=tuple(anomalous.geometry.buffer(30)),
                        stroke=(0.6, 0.05, 0.05),
                        fill=(0.9, 0.55, 0.55),
                        line_width=0.5,
                    )
                )
        layers.append(
            pdf_map.MapLayer(
                name="Final targets",
                geometries=tuple(targets.geometry),
                stroke=(0.1, 0.25, 0.65),
                line_width=1.6,
            )
        )
        boundary = evidence.get("boundary")
        if boundary is not None and len(boundary):
            layers.append(
                pdf_map.MapLayer(
                    name="Licence boundary",
                    geometries=tuple(boundary.geometry),
                    stroke=(0.75, 0.05, 0.05),
                    line_width=1.4,
                    dashed=True,
                )
            )
        labels = tuple(
            pdf_map.MapLabel(
                x=float(target.geometry.centroid.x),
                y=float(target.geometry.centroid.y),
                text=f"{target['target_id'][-4:]} {target['target_class']} "
                f"({target['total_score']:.0f})",
            )
            for _, target in targets.iterrows()
        )
        return pdf_map.write_map_pdf(
            directory
            / (f"{ctx.config.data_prefix}_Integrated_Geology_Geochemistry_Alteration_Map_v01.pdf"),
            title="Phase 10 Integrated Geology - Geochemistry - Alteration Map",
            subtitle=_subtitle(ctx),
            crs_label=f"EPSG:{ctx.config.target_epsg}",
            run_id=ctx.run_id,
            layers=tuple(layers),
            labels=labels,
            notes=(
                "Targets labelled class and hundred-point score; full evidence per target in "
                "its description sheet.",
                "Alteration is field-observation evidence only: no remote-sensing alteration "
                "product is registered (data gap).",
            ),
            footer="Final integrated interpretation - decisions live in the Go/No-Go log.",
        )

    def _write_report(self, ctx: RunContext, root: Path) -> Path:
        targets = self._targets
        if targets is None:
            body: tuple[report_docx.Block, ...] = (
                report_docx.Paragraph("dry run: no target was scored."),
            )
            ranking: tuple[report_docx.Block, ...] = body
        else:
            counts = targets["decision"].value_counts()
            classes = targets["target_class"].value_counts()
            body = (
                report_docx.Paragraph(
                    f"{len(targets)} final target(s) scored under the hundred-point matrix: "
                    + ", ".join(f"{k} {v}" for k, v in classes.items())
                    + "; decisions: "
                    + ", ".join(f"{k} {v}" for k, v in counts.items())
                    + "."
                ),
                report_docx.Paragraph(
                    f"Verified evidence behind the matrix: {self._assay_rows} laboratory assay "
                    f"row(s) over {self._assay_samples} rock sample(s), {self._soil_points} "
                    f"classified soil station(s), {self._mineralized_observations} mineralized "
                    "field observation(s) inside targets."
                ),
                report_docx.Paragraph(
                    "Targets tied at the matrix cap saturate every criterion the weights can "
                    "hold; the sample counts and mineralized-observation counts in the ranking "
                    "table are the tie-breaking evidence, and breaking the tie is the "
                    "responsible geologist's call, not this computation's."
                ),
            )
            ranking = (
                report_docx.Table(
                    header=("Rank", "Target", "Score", "Class", "Decision", "Evidence types"),
                    rows=tuple(
                        (
                            str(int(t["final_rank"])),
                            str(t["target_id"]),
                            f"{t['total_score']:.1f}",
                            str(t["target_class"]),
                            str(t["decision"]),
                            str(int(t["evidence_count"])),
                        )
                        for _, t in targets.iterrows()
                    ),
                ),
            )
        gaps = report_docx.Bullets(
            tuple(dict.fromkeys(self._gaps)) or ("every declared predecessor product resolved.",)
        )
        report = report_docx.Report(
            title="Phase 10 Integrated Interpretation Report",
            subtitle=(_subtitle(ctx),),
            sections=(
                report_docx.Section("Integrated result", body),
                report_docx.Section("Final target ranking", ranking),
                report_docx.Section(
                    "Data sources",
                    (
                        report_docx.Table(
                            header=("Phase", "File", "Role"),
                            rows=tuple(
                                (item["source_phase"], item["source_file"], item["role"])
                                for item in self._sources
                            )
                            or (("-", "-", "no source resolved"),),
                        ),
                    ),
                ),
                report_docx.Section("Unresolved inputs and gaps", (gaps,)),
                report_docx.Section("Notes", (report_docx.Bullets(tuple(self._notes)),)),
            ),
        )
        return report_docx.write_report(
            report,
            root
            / "08_Final_Report"
            / (f"{ctx.config.data_prefix}_Integrated_Interpretation_Report_v01.docx"),
        )

    def _write_source_register(self, ctx: RunContext, root: Path) -> Path:
        import pandas as pd

        path = (
            root
            / "01_Integrated_Evidence"
            / (f"{ctx.config.register_prefix}_Evidence_Source_Register.xlsx")
        )
        register = pd.DataFrame(
            self._sources,
            columns=["source_phase", "source_file", "role", "support_kind"],
        )
        gaps = pd.DataFrame({"gap": list(dict.fromkeys(self._gaps))})
        with pd.ExcelWriter(path) as workbook:
            register.to_excel(workbook, sheet_name="sources", index=False)
            gaps.to_excel(workbook, sheet_name="unresolved", index=False)
        return path

    # -- qaqc -----------------------------------------------------------------------------

    def qaqc(self, ctx: RunContext) -> QAQCReport:
        report = new_report(self.id, self.name)
        targets = self._targets
        report.add(
            "Final targets scored",
            "Every Phase 04 polygon rescored under the fixed hundred-point matrix.",
            decision=Decision.PASS if targets is not None and len(targets) else Decision.FAIL,
            note=(
                ", ".join(f"{k} {v}" for k, v in targets["target_class"].value_counts().items())
                if targets is not None and len(targets)
                else "no target."
            ),
        )
        report.add(
            "Independent-evidence rule applied",
            "GO requires at least three independent evidence types and ground confirmation.",
            decision=Decision.PASS if targets is not None else Decision.PENDING,
            note=(
                ", ".join(f"{k} {v}" for k, v in targets["decision"].value_counts().items())
                if targets is not None
                else "not computed."
            ),
        )
        outside = 0
        if targets is not None and self._boundary_union is not None:
            outside = int((~targets.geometry.covered_by(self._boundary_union)).sum())
        report.add(
            "Licence boundary containment",
            "Every final execution target is fully covered by the authoritative licence.",
            decision=(
                Decision.PASS
                if targets is not None and len(targets) and outside == 0
                else Decision.FAIL
            ),
            note=f"{outside} target(s) extend outside the licence.",
        )
        report.add(
            "Laboratory evidence integrated",
            "Rock-chip assays flow into the assay criterion with over-limit values respected.",
            decision=Decision.PASS if self._assay_samples else Decision.PENDING,
            note=f"{self._assay_rows} assay row(s), {self._assay_samples} sample(s).",
        )
        report.add(
            "Systematic soil evidence integrated",
            "Phase 09 anomaly classes drive the geochemistry criterion where coverage exists.",
            decision=Decision.PASS if self._soil_points else Decision.PENDING,
            note=f"{self._soil_points} classified soil station(s) bound."
            if self._soil_points
            else "Phase 09 soil database not bound (data gap).",
        )
        report.add(
            "Predecessor products resolved or reported",
            "Every declared upstream product resolves or is a named gap.",
            decision=Decision.PENDING if self._gaps or self._ingest_failures else Decision.PASS,
            note=(
                "; ".join(list(dict.fromkeys(self._gaps))[:5])
                + (
                    " | failures: "
                    + "; ".join(failure.note() for failure in self._ingest_failures[:3])
                    if self._ingest_failures
                    else ""
                )
                if self._gaps or self._ingest_failures
                else f"{len(self._sources)} product(s) consumed."
            ),
        )
        report.add(
            "Risk and data gaps registered per target",
            "Residual uncertainty is a first-class output, not an afterthought.",
            decision=Decision.PASS
            if self._risks is not None and len(self._risks)
            else Decision.PENDING,
            note=f"{len(self._risks) if self._risks is not None else 0} risk row(s).",
        )
        report.add(
            "Alteration and remote sensing stated honestly",
            "Alteration scores from field observations only; the remote-sensing criterion "
            "requires a validated anomaly product.",
            decision=Decision.PENDING,
            note=(
                (
                    f"preprocessed remote-sensing support is bound ({self._rs_support[0]} "
                    f"raster(s), {self._rs_support[1]} GeoPackage(s)) but no validated "
                    "alteration-anomaly product exists; the criterion scores zero."
                )
                if self._rs_support
                else "DATA GAP: no remote-sensing product is bound; the criterion scores zero."
            ),
        )
        magnetic_processing.add_phase10_qaqc(
            report, ctx.config.phase10_magnetic_root, self._magnetic_trial
        )
        return report


def _text_count(frame, column: str) -> int:
    """Observations whose free-text cell records something real."""

    if frame is None or column not in getattr(frame, "columns", ()):
        return 0
    values = frame[column].astype(str).str.strip().str.casefold()
    return int((~values.isin(_BLANK_TEXT)).sum())


def _subtitle(ctx: RunContext) -> str:
    return (
        f"Project: {ctx.config.project.project_code} / {ctx.config.project.name}  |  "
        f"Licence: {ctx.config.project.license_code}  |  run {ctx.run_id}"
    )


PHASE = Phase10Integration
