from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, cast

from mining_pipeline.core.datasets.ingestion import IngestFailure
from mining_pipeline.core.geochemistry import sample_ids, soil_grid
from mining_pipeline.core.interpretation import processed_geophysics, target_integration
from mining_pipeline.core.magnetics import processing as magnetic_processing
from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
from mining_pipeline.core.magnetics.support import CampaignSupport
from mining_pipeline.core.qaqc import Decision, QAQCReport
from mining_pipeline.core.spatial import decision_boundary, vector_io
from mining_pipeline.engine.workflows import magnetics as magnetic_workflow
from mining_pipeline.phases.base import (
    DRONE_DTM_LAYER,
    Phase,
    PhaseResult,
    RequiredProduct,
    RunContext,
    drone_dtm_layer,
)
from mining_pipeline.products import magnetics as magnetic_products
from mining_pipeline.products import qgis_project

if TYPE_CHECKING:  # pragma: no cover - import cost only matters at runtime
    import geopandas as gpd
    import pandas as pd


class Phase10DataError(Exception):
    pass


_BLANK_TEXT = {"", "nan", "none", "no", "-", "n/a"}


class Phase10Integration(Phase):
    id = "10"
    name = "Integrated Interpretation and Final Target Ranking"
    mode = "build"
    consumes_raw_archive = False
    input_numbers: list[int] = []
    required_products = (
        RequiredProduct("Final target polygons", "02_Final_Targets/*.gpkg"),
        RequiredProduct("Final target ranking table", "02_Final_Targets/*Ranking*.xlsx"),
        RequiredProduct("Final integrated QGIS project", "00_QGIS_Master/*.qgz"),
    )
    gate_condition = (
        "Final targets exist only where the Phase 04 polygons meet verified evidence: the "
        "hundred-point matrix is computed per target from sealed predecessor products, classes "
        "and exhaustive Data-Gap/Go/Conditional-Go/Hold/No-Go decisions follow the v2 schema "
        "and independent-family rules, and every absent evidence type is a named data gap "
        "on the target it weakens."
    )

    def __init__(self) -> None:
        super().__init__()
        self._targets: gpd.GeoDataFrame | None = None
        self._risks: pd.DataFrame | None = None
        self._assay_rows = 0
        self._assay_samples = 0
        self._soil_points = 0
        self._mineralized_observations = 0
        self._pxrf_verdicts: pd.DataFrame | None = None
        self._rs_support: tuple[int, int] | None = None
        self._satellite_policies: dict = {}
        self._project_path: Path | None = None
        self._boundary_union = None
        self._decision_boundary: gpd.GeoDataFrame | None = None
        self._decision_union = None
        self._magnetic_support: processed_geophysics.TmiSupportResult | CampaignSupport | None = (
            None
        )
        self._ddip_support: processed_geophysics.DdipSupportResult | None = None

    def execute(self, ctx: RunContext, result: PhaseResult) -> None:
        root = ctx.phase_dir(self.id)

        self._decision_boundary = None
        self._satellite_policies = {}
        prospects = self._read_targets(ctx)
        evidence = self._read_evidence(ctx)
        boundary = cast("gpd.GeoDataFrame | None", evidence.get("boundary"))
        assert self._decision_boundary is not None
        try:
            prospects, self._boundary_union = target_integration.clip_targets_to_boundary(
                prospects, boundary
            )
            self._decision_union = self._decision_boundary.geometry.union_all()
            if ctx.config.decision_boundary is not None:
                prospects, self._decision_union = target_integration.clip_targets_to_boundary(
                    prospects, self._decision_boundary
                )
        except ValueError as exc:
            raise Phase10DataError(str(exc)) from exc
        boundary = cast("gpd.GeoDataFrame", boundary)
        try:
            self._magnetic_support = magnetic_workflow.attach_configured_phase10_magnetics(
                ctx, root, boundary, result, self._sources, self._notes, self._gaps
            )
            if self._magnetic_support is not None:
                evidence["tmi_support"] = self._magnetic_support.display_points
            source_root = ctx.config.phase10_magnetic_root
            if source_root is not None and source_root.is_dir():
                self._ddip_support = processed_geophysics.build_ddip_support(
                    source_root,
                    root / "09_Magnetics_Trial",
                    data_prefix=ctx.config.data_prefix,
                    register_prefix=ctx.config.register_prefix,
                    target_epsg=ctx.config.target_epsg,
                    boundary=boundary,
                )
                if self._ddip_support is not None:
                    result.outputs.extend(self._ddip_support.outputs)
                    evidence["ddip_support"] = self._ddip_support.cells
                    evidence["ddip_high_chargeability"] = (
                        self._ddip_support.high_chargeability_cells
                    )
                    self._sources.extend(
                        {
                            "source_phase": "10-external",
                            "source_file": source.name,
                            "role": "delivered processed DDIP inversion; provisional support only",
                            "support_kind": "geophysics_non_scoring",
                        }
                        for source in self._ddip_support.source_files
                    )
                    self._notes.append(
                        f"delivered DDIP support: {self._ddip_support.cell_count} inversion "
                        f"cell(s), {self._ddip_support.inside_licence_count} inside the licence; "
                        "all retained as non-scoring provisional support."
                    )
                    self._gaps.append(
                        "delivered DDIP is processed support only: readable raw electrode and "
                        "current-potential geometry, inversion settings, fit residuals and "
                        "uncertainty are unavailable"
                    )
        except (
            magnetic_processing.MagneticProcessingError,
            MagneticCampaignError,
            processed_geophysics.ProcessedGeophysicsError,
        ) as exc:
            raise Phase10DataError(f"configured geophysics ingestion failed: {exc}") from exc
        if self._decision_boundary is not None:
            for key in ("tmi_support", "ddip_support", "ddip_high_chargeability"):
                frame = cast("gpd.GeoDataFrame | None", evidence.get(key))
                if frame is not None:
                    evidence[key] = decision_boundary.clip_evidence(frame, self._decision_boundary)
        targets = self._score(prospects, evidence)
        self._targets = targets
        self._risks = self._collect_risks(targets)

        result.add_output(self._write_evidence_gpkg(ctx, root, evidence, targets))
        for path in self._write_targets(ctx, root, targets):
            result.add_output(path)
        result.add_output(self._write_decision_log(ctx, root, targets))
        for path in self._write_analytical_confidence(ctx, root, evidence):
            result.add_output(path)
        result.add_output(self._write_source_register(ctx, root))
        self._project_path = self._write_qgis_project(ctx, root)
        result.add_output(self._project_path)
        result.facts.update(
            {
                "target_count": len(targets),
                "class_counts": {
                    str(key): int(value)
                    for key, value in targets["target_class"].value_counts().items()
                },
                "decision_counts": {
                    str(key): int(value)
                    for key, value in targets["decision"].value_counts().items()
                },
                "score_schema_id": target_integration.SCORE_SCHEMA_ID,
                "assay_rows": self._assay_rows,
                "assay_samples": self._assay_samples,
                "soil_points": self._soil_points,
                "mineralized_observations": self._mineralized_observations,
                "sources": list(self._sources),
                "target_sources": targets[["target_id", "supporting_sources"]].to_dict("records"),
                "gaps": list(dict.fromkeys(self._gaps)),
                "notes": list(self._notes),
                "remote_sensing": {
                    "status": "declared hypothesis support"
                    if self._satellite_policies
                    else "unavailable",
                    "basis": "verified product, screening rule and target mineral-system match; one capped family"
                    if self._satellite_policies
                    else "no support-class product",
                    "contribution": float(targets["remote_sensing_score"].max())
                    if self._satellite_policies
                    else 0.0,
                    "qualified_rules": len(self._satellite_policies),
                    "weight_retained_in_schema": target_integration.WEIGHTS["remote_sensing"],
                },
                "limitations": [
                    "Targets are independently rescored; prior desktop points are not added to final merit. Geological score, evidence qualification and operational readiness remain distinct.",
                    (
                        "Remote-sensing merit uses explicitly declared screening hypotheses matched to each target's mineral system; it is capped once per family and is not a calibrated discovery probability. Field confirmation remains separate."
                        if self._satellite_policies
                        else f"Remote-sensing merit is {target_integration.REMOTE_SENSING_UNAVAILABLE}: "
                        "the criterion contributes 0 points to every target, so no ranking, class or "
                        "decision depends on remote sensing; spectral candidate polygons remain "
                        "machine-draft support."
                    ),
                    self._pxrf_reliability(),
                ],
            }
        )

    def _pxrf_reliability(self) -> str:
        if self._pxrf_verdicts is None:
            return (
                "The Phase 08 pXRF-laboratory comparison is not bound; the handheld's "
                "per-element reliability is unquantified in this package and absolute grades "
                "remain the laboratory's."
            )
        if not len(self._pxrf_verdicts):
            return (
                "The Phase 08 pXRF-laboratory comparison is bound, but no sample has both pXRF "
                "and laboratory measurements; the handheld's per-element reliability is "
                "untested and unquantified, and absolute grades remain the laboratory's."
            )
        return (
            "pXRF-laboratory verdicts are Phase 08's and apply only to paired measurements: rank "
            "correlation decides field usability; absolute grades remain the laboratory's."
        )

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
            terrain_name = DRONE_DTM_LAYER
            layers.insert(0, drone_dtm_layer(path, terrain))
        layers[:0] = magnetic_products.qgis_support_raster_layers(path, root / "09_Magnetics_Trial")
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
        frame = frame.to_crs(epsg=ctx.config.target_epsg)
        if (
            ctx.config.decision_boundary is not None
            and self._decision_boundary is not None
            and layer != "license_boundary"
        ):
            return decision_boundary.clip_evidence(frame, self._decision_boundary)
        return frame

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
        support products the interpretation overlays, not validated alteration decision
        evidence. They must appear in the source register (a resolved input is used, never
        ignored); they never earn an independent decision-family count, and the remote-sensing
        criterion is unavailable until a qualified support-class product exists.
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

    def _read_satellite_support(self, ctx: RunContext, legacy):
        import geopandas as gpd
        import pandas as pd

        from mining_pipeline.core.remote_sensing.evidence_products import load_support

        directory = ctx.optional_phase_dir("02")
        if directory is None:
            return legacy
        frames = [legacy] if legacy is not None else []
        for manifest in sorted(directory.rglob("Satellite_Support.json")):
            try:
                frame, policies = load_support(manifest, target_epsg=ctx.config.target_epsg)
            except (ValueError, OSError) as exc:
                raise Phase10DataError(
                    f"Satellite support cannot be verified: {manifest.name}: {exc}"
                ) from exc
            self._satellite_policies.update(policies)
            frames.append(frame)
            self._record_source(
                "02",
                manifest,
                "qualified satellite mineral-system hypotheses",
                "qualified_remote_sensing_support",
            )
            self._sources[-1]["qualification_ids"] = "|".join(sorted(policies))
        if not frames:
            return None
        return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            pd.concat(frames, ignore_index=True),
            geometry="geometry",
            crs=f"EPSG:{ctx.config.target_epsg}",
        )

    def _read_evidence(self, ctx: RunContext) -> dict[str, object]:
        import pandas as pd

        evidence: dict[str, object] = {}
        self._decision_boundary = None
        boundary = self._read_layer(
            ctx,
            "04",
            "*Evidence_Overlay*.gpkg",
            "license_boundary",
            "authoritative licence boundary",
        )
        if boundary is None:
            raise Phase10DataError("No authoritative licence boundary is available")
        configured = ctx.config.decision_boundary
        try:
            self._decision_boundary = decision_boundary.resolve_decision_boundary(
                boundary,
                epsg=ctx.config.target_epsg,
                path=ctx.config.decision_boundary_path,
                layer=configured.layer if configured is not None else None,
            )
        except (ValueError, OSError) as exc:
            raise Phase10DataError(f"Decision area cannot be resolved: {exc}") from exc
        evidence["boundary"] = boundary
        evidence["decision_boundary"] = self._decision_boundary
        self._notes.append(
            "Decision area applied before routine assay fences and scoring; full analytical "
            "rows and QA/QC controls remain retained. Existing predecessor anomaly classes "
            "retain their original campaign background and qualification."
        )
        if configured is not None:
            self._record_source(
                "10-config",
                cast("Path", ctx.config.decision_boundary_path),
                f"decision area layer {self._decision_boundary.iloc[0]['source_layer']}; "
                f"SHA256 {self._decision_boundary.iloc[0]['source_sha256']}",
            )
        self._survey_remote_sensing(ctx)
        evidence["geology"] = self._read_layer(
            ctx,
            "03",
            "*Geological_Evidence_Layers*.gpkg",
            "geology_units_50k_polygon",
            "geological framework",
            "geology",
        )
        evidence["faults"] = self._read_layer(
            ctx,
            "03",
            "*Geological_Evidence_Layers*.gpkg",
            "faults_structures_line",
            "structure",
            "structure",
        )
        evidence["occurrences"] = self._read_layer(
            ctx,
            "03",
            "*Geological_Evidence_Layers*.gpkg",
            "mineral_occurrences_point",
            "occurrence context",
            "regional_context",
        )
        evidence["deposit_model_scores"] = self._read_workbook(
            ctx,
            "03",
            "*deposit_model_candidate_score_matrix*.xlsx",
            0,
            "deposit-model evidence matrix",
            "geology",
        )
        evidence["remote_anomalies"] = self._read_layer(
            ctx,
            "02",
            "*RemoteSensing_Anomalies*.gpkg",
            "remote_sensing_anomaly_polygon",
            "remote-sensing spectral candidate polygons (machine draft; not scored)",
            "remote_sensing_support",
        )
        evidence["remote_anomalies"] = self._read_satellite_support(
            ctx, evidence["remote_anomalies"]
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
            # Fences use mapped routine samples only; controls and unmapped ids stay excluded.
            rock["sample_id"] = rock["sample_id"].map(
                lambda value: sample_ids.normalise(str(value))
            )
            assays["sample_id"] = assays["sample_id"].map(
                lambda value: sample_ids.normalise(str(value))
            )
            rock_ids = set(rock["sample_id"])
            routine_assays = assays[assays["sample_id"].isin(rock_ids)]
            excluded = len(assays) - len(routine_assays)
            if excluded:
                self._notes.append(
                    f"{excluded} assay row(s) excluded from the decision-area fences: QC "
                    "controls, unmapped ids and routine samples outside the decision area."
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
        drone = evidence.get("drone_structures")
        geology_units = evidence.get("geology")
        structures = evidence.get("faults")
        occurrences = evidence.get("occurrences")
        tmi_support = evidence.get("tmi_support")
        ddip_support = evidence.get("ddip_support")
        model_scores = evidence.get("deposit_model_scores")
        remote_anomalies = evidence.get("remote_anomalies")
        critical_qaqc_passed = _qaqc_passed(evidence.get("phase07_qaqc"))

        rows = []
        for index, target in enumerate(targets.itertuples()):
            weights = target_integration.WEIGHTS
            geology_units_inside = _feature_count(geology_units, target.geometry)
            geology_coverage = _polygon_coverage(geology_units, target.geometry)
            model_fit = _deposit_model_fit(
                model_scores, str(getattr(target, "dominant_deposit_model", ""))
            )
            geology = min(10.0 * geology_coverage + 5.0 * model_fit, weights["geology"])
            geology_basis = (
                f"mapped geology covers {geology_coverage:.1%} of target; Phase 03 selected-model "
                f"fit {model_fit:.1%}"
            )
            drone_lines = (
                int(drone[drone.geometry.intersects(target.geometry)].shape[0])
                if drone is not None
                else 0
            )
            structure_features = _feature_count(structures, target.geometry)
            soil_points = soil_inside[index] if soil_inside is not None else None
            geochem_score, best_class = target_integration.soil_geochem_score(
                soil_points, class_columns
            )
            geochem_basis = f"best soil class {best_class}" if best_class else None
            if best_class is None:
                geochem_score = 0.0
                geochem_basis = "no accepted systematic target-scale geochemistry (data gap)"
            rocks = rock_inside[index] if rock_inside is not None else None
            assay, assay_basis = target_integration.assay_score(rocks)
            obs = obs_inside[index] if obs_inside is not None else None
            mineralized = _text_count(obs, "mineralization") + _text_count(rocks, "mineralization")
            altered = _text_count(obs, "alteration") + _text_count(rocks, "alteration")
            field_structures = _text_count(obs, "str_type")
            structure = target_integration.presence_score(
                structure_features + field_structures + drone_lines, weights["structure"]
            )
            structure_basis = (
                f"{structure_features} mapped structure(s), {field_structures} field structural "
                f"observation(s), {drone_lines} accepted drone structure(s) inside target"
            )
            field_min = target_integration.presence_score(
                mineralized, weights["field_mineralization"]
            )
            alteration = target_integration.presence_score(altered, weights["alteration"])
            remote_inside = (
                remote_anomalies[remote_anomalies.geometry.intersects(target.geometry)]
                if remote_anomalies is not None
                else None
            )
            remote, remote_status = target_integration.remote_support_score(
                remote_inside,
                policies=self._satellite_policies,
                mineral_system=str(getattr(target, "dominant_deposit_model", "")),
            )
            remote_count = int(len(remote_inside)) if remote_inside is not None else 0
            remote_ids = (
                sorted(set(remote_inside["qualification_id"]) & self._satellite_policies.keys())
                if remote_inside is not None and "qualification_id" in remote_inside
                else []
            )
            remote_qualified = remote > 0
            remote_basis = f"remote sensing {remote_status}; " + (
                f"{remote_count} spectral candidate polygon(s) intersect the target, retained "
                "with source qualification retained"
                if remote_count
                else "no spectral candidate polygon intersects the target"
            )
            regional_occurrences = _feature_count(occurrences, target.geometry)
            regional = target_integration.presence_score(
                regional_occurrences, weights["regional_context"]
            )
            tmi_points = _feature_count(tmi_support, target.geometry)
            ddip_cells = _feature_count(ddip_support, target.geometry)
            # Delivered processed TMI and DDIP are mapped and target-linked, but their missing
            # native/processing lineage bars them from the production-geophysics criterion.
            geophysics = 0.0
            geophysics_basis = (
                f"{tmi_points} displayed TMI support point(s), {ddip_cells} DDIP inversion "
                "cell(s); PROVISIONAL_SUPPORT, non-scoring"
                if tmi_points or ddip_cells
                else "no target-specific accepted or provisional geophysics coverage"
            )
            criterion_flags = {
                "geology": geology > 0,
                "structure": structure > 0 or drone_lines > 0,
                "alteration": altered > 0,
                "systematic_geochemistry": best_class is not None
                and soil_grid.class_rank(best_class) >= soil_grid.class_rank("moderate"),
                "assay": assay > 0,
                "field_mineralization": mineralized > 0,
                "production_geophysics": geophysics > 0,
                "remote_sensing_support": remote > 0,
                "regional_context": regional > 0,
            }
            criterion_count = sum(bool(value) for value in criterion_flags.values())
            family_flags = {
                "historical_geology_structure": geology > 0 or structure_features > 0,
                "systematic_geochemistry": criterion_flags["systematic_geochemistry"],
                "laboratory_assay": assay > 0,
                "field_observation": mineralized > 0 or altered > 0 or field_structures > 0,
                "production_geophysics": geophysics > 0,
            }
            independent_family_count = sum(bool(value) for value in family_flags.values())
            total = round(
                geology
                + structure
                + alteration
                + geochem_score
                + assay
                + field_min
                + geophysics
                + remote
                + regional,
                1,
            )
            confirmed = mineralized > 0 or altered > 0 or field_structures > 0
            analytical_or_geophysical = assay > 0 or geochem_score > 0 or geophysics > 0
            target_scale_test = (
                analytical_or_geophysical or mineralized > 0 or altered > 0 or field_structures > 0
            )
            minimum_coverage = bool(
                geology_units_inside and structure_features and target_scale_test
            )
            decision = target_integration.decide(
                total,
                independent_family_count,
                confirmed,
                minimum_coverage=minimum_coverage,
                analytical_or_geophysical=analytical_or_geophysical,
            )
            corridor_open = bool(
                corridors is not None
                and len(corridors)
                and corridors[corridors.geometry.intersects(target.geometry)][
                    ["open_north", "open_south", "open_east", "open_west"]
                ].any(axis=None)
            )
            row = {
                "target_id": str(target.candidate_id).replace("-PSP-", "-TGT-"),
                "previous_rank": target.rank,
                "previous_score": target.max_score,
                "score_schema_id": target_integration.SCORE_SCHEMA_ID,
                "geology_score": round(geology, 1),
                "structure_score": round(structure, 1),
                "alteration_score": round(alteration, 1),
                "geochem_score": round(geochem_score, 1),
                "assay_score": round(assay, 1),
                "field_score": round(field_min, 1),
                "geophysics_score": round(geophysics, 1),
                "remote_sensing_score": round(remote, 1),
                "regional_context_score": round(regional, 1),
                "total_score": total,
                "target_class": target_integration.classify(total),
                "criterion_count": criterion_count,
                "independent_family_count": independent_family_count,
                "evidence_count": independent_family_count,
                "confidence": target_integration.confidence(
                    independent_family_count,
                    critical_qaqc_passed=critical_qaqc_passed,
                ),
                "minimum_evaluation_coverage": minimum_coverage,
                "confirmed_on_ground": confirmed,
                "analytical_or_production_geophysics": analytical_or_geophysical,
                "decision": decision,
                "decision_condition": target_integration.decision_condition(
                    decision,
                    evidence_count=independent_family_count,
                    confirmed=confirmed,
                    analytical_or_geophysical=analytical_or_geophysical,
                ),
                "best_soil_class": best_class,
                "geology_basis": geology_basis,
                "structure_basis": structure_basis,
                "geochem_basis": geochem_basis,
                "assay_basis": assay_basis,
                "geophysics_basis": geophysics_basis,
                "remote_sensing_basis": remote_basis,
                "regional_context_basis": (
                    f"{regional_occurrences} qualified occurrence(s) inside target"
                    if regional_occurrences
                    else "no qualified regional occurrence intersects the target"
                ),
                "samples_inside": int(len(rocks)) if rocks is not None else 0,
                "assayed_samples_inside": (
                    int(rocks["assay_standing"].notna().sum())
                    if rocks is not None and "assay_standing" in rocks.columns
                    else 0
                ),
                "mineralized_observations": mineralized,
                "alteration_observations": altered,
                "drone_structure_lines": drone_lines,
                "geology_units_inside": geology_units_inside,
                "structure_features_inside": structure_features,
                "field_structure_observations": field_structures,
                "regional_occurrences_inside": regional_occurrences,
                "tmi_support_points": tmi_points,
                "ddip_support_cells": ddip_cells,
                "remote_support_anomalies": remote_count,
                "remote_sensing_qualified": remote_qualified,
                "remote_qualification_ids": "|".join(remote_ids),
                "corridor_open_inside": corridor_open,
            }
            row["supporting_sources"] = " | ".join(
                f"phase {item['source_phase']}: {item['role']} [{item['source_file']}]"
                for item in self._sources
                if target_integration.source_supports_target(item, row)
            )
            rows.append(row)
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
            "decision_boundary": "decision_boundary",
            "final_geology": "geology",
            "final_structures": "faults",
            "drone_structures": "drone_structures",
            "field_observations": "observations",
            "rock_assay_points": "rock",
            "soil_anomaly_points": "soil",
            "soil_anomaly_corridors": "corridors",
            "occurrences": "occurrences",
            "remote_sensing_support": "remote_anomalies",
            "delivered_tmi_support": "tmi_support",
            "delivered_ddip_inversion_cells": "ddip_support",
            "delivered_ddip_high_chargeability": "ddip_high_chargeability",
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
                    {
                        "score_schema_id": target_integration.SCORE_SCHEMA_ID,
                        "criterion": name,
                        "weight": weight,
                    }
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
                "score_schema_id",
                "criterion_count",
                "independent_family_count",
                "confidence",
                "minimum_evaluation_coverage",
                "confirmed_on_ground",
                "analytical_or_production_geophysics",
                "decision",
                "decision_condition",
                "geochem_basis",
                "assay_basis",
                "geophysics_basis",
            ]
        ]
        rules = pd.DataFrame(
            [
                {
                    "rule": "DATA_GAP",
                    "condition": "minimum geology, structure, and target-scale discriminating "
                    "coverage is not met",
                },
                {
                    "rule": "GO",
                    "condition": "class A, >= 3 independent decision families, direct ground "
                    "confirmation, accepted analytical or production-geophysical family, and "
                    "no critical contradiction",
                },
                {
                    "rule": "CONDITIONAL_GO",
                    "condition": "class B, or class A missing a GO confirmation condition",
                },
                {
                    "rule": "HOLD",
                    "condition": "class C with adequate minimum evaluation coverage",
                },
                {
                    "rule": "NO_GO",
                    "condition": "class D after adequate evaluation, or a documented fatal negative",
                },
            ]
        )
        with pd.ExcelWriter(path) as workbook:
            log.to_excel(workbook, sheet_name="decisions", index=False)
            rules.to_excel(workbook, sheet_name="decision_rules", index=False)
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
                ("bound_assay_rows", "assays"),
            ):
                frame = evidence.get(key)
                (frame if frame is not None else pd.DataFrame()).to_excel(
                    workbook, sheet_name=sheet, index=False
                )
            thresholds = evidence.get("assay_thresholds")
            (thresholds if thresholds is not None else pd.DataFrame()).to_excel(
                workbook, sheet_name="rock_assay_percentiles", index=False
            )
            verdicts = self._pxrf_verdicts
            if verdicts is not None:
                verdicts.to_excel(workbook, sheet_name="pxrf_lab_verdicts", index=False)
        return [log]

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

    def assess(self, ctx: RunContext, report: QAQCReport) -> None:
        targets = self._targets
        report.add(
            "Final targets scored",
            f"Every Phase 04 geometry is independently rescored under "
            f"{target_integration.SCORE_SCHEMA_ID}; desktop points are not carried forward.",
            decision=Decision.PASS if targets is not None and len(targets) else Decision.FAIL,
            note=(
                ", ".join(f"{k} {v}" for k, v in targets["target_class"].value_counts().items())
                if targets is not None and len(targets)
                else "no target."
            ),
        )
        report.add(
            "Independent-evidence rule applied",
            "GO requires class A, three independent decision families, direct ground "
            "confirmation, and accepted analytical or production-geophysical support.",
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
            "Decision area containment",
            "Every final target is covered by the decision area used for evidence selection.",
            decision=(
                Decision.PASS
                if targets is not None
                and len(targets)
                and self._decision_union is not None
                and targets.geometry.covered_by(self._decision_union).all()
                else Decision.FAIL
            ),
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
            "Alteration merit comes from field observations; remote-sensing merit is "
            "restricted to verified screening rules matched to the target mineral-system hypothesis, capped once per family.",
            decision=Decision.PENDING,
            note=(
                (
                    f"preprocessed remote-sensing support is bound ({self._rs_support[0]} "
                    f"raster(s), {self._rs_support[1]} GeoPackage(s)); spectral candidates "
                    f"include {len(self._satellite_policies)} verified screening rule(s); hypotheses still require field confirmation."
                )
                if self._rs_support
                else "DATA GAP: no remote-sensing product is bound; the criterion scores zero."
            ),
        )
        magnetic_processing.add_phase10_qaqc(
            report, ctx.config.phase10_magnetic_root, self._magnetic_support
        )
        if self._ddip_support is not None:
            report.add(
                "Delivered DDIP consumed without scoring",
                "Numerically coherent inversion cells are mapped as provisional support; "
                "missing acquisition and inversion lineage contributes no target points.",
                decision=Decision.PASS,
                note=(
                    f"{self._ddip_support.cell_count} cell(s), "
                    f"{self._ddip_support.inside_licence_count} inside the licence; production "
                    "acceptance remains PENDING."
                ),
            )


def _text_count(frame, column: str) -> int:
    """Observations whose free-text cell records something real."""

    if frame is None or column not in getattr(frame, "columns", ()):
        return 0
    values = frame[column].astype(str).str.strip().str.casefold()
    return int((~values.isin(_BLANK_TEXT)).sum())


def _feature_count(frame, geometry) -> int:
    """Count usable target-intersecting features without turning absence into evidence."""

    if frame is None or not len(frame):
        return 0
    return int(frame.geometry.intersects(geometry).sum())


def _polygon_coverage(frame, geometry) -> float:
    return target_integration.polygon_coverage(frame, geometry)


def _deposit_model_fit(frame, model_name: str) -> float:
    """Selected Phase 03 model score as a 0..1 fit fraction, not Phase 04 points."""

    import pandas as pd

    if frame is None or not len(frame) or not model_name.strip():
        return 0.0
    columns = {str(column).strip().casefold(): column for column in frame.columns}
    criterion_column = columns.get("criterion")
    model_column = columns.get(model_name.strip().casefold())
    maximum_column = columns.get("max_points")
    if criterion_column is None or model_column is None:
        return 0.0
    total = frame[frame[criterion_column].astype(str).str.strip().str.casefold() == "total"]
    if total.empty:
        return 0.0
    score = pd.to_numeric(total[model_column], errors="coerce").iloc[0]
    maximum = (
        pd.to_numeric(total[maximum_column], errors="coerce").iloc[0]
        if maximum_column is not None
        else 100.0
    )
    if pd.isna(score) or pd.isna(maximum) or float(maximum) <= 0:
        return 0.0
    return float(min(max(float(score) / float(maximum), 0.0), 1.0))


def _qaqc_passed(frame) -> bool:
    """True only when a bound critical QA/QC table contains no open or failed decision."""

    if frame is None or not len(frame):
        return False
    decision_column = next(
        (column for column in frame.columns if str(column).strip().casefold() == "decision"), None
    )
    if decision_column is None:
        return False
    decisions = set(frame[decision_column].dropna().astype(str).str.strip().str.casefold())
    return bool(decisions) and decisions <= {"pass", "accepted", "go"}


PHASE = Phase10Integration
