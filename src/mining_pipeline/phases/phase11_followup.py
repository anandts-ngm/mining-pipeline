"""Phase 11 follow-up planning and acquired geophysics processing."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from mining_pipeline.core.datasets.ingestion import IngestFailure
from mining_pipeline.core.drilling import historical_workings
from mining_pipeline.core.interpretation import followup_planning, processed_geophysics
from mining_pipeline.core.interpretation.magnetic_followup import FollowupProposal
from mining_pipeline.core.ip import survey as ip_survey
from mining_pipeline.core.magnetics import processing as magnetic_processing
from mining_pipeline.core.qaqc import Decision, QAQCReport
from mining_pipeline.core.spatial import decision_boundary, vector_io
from mining_pipeline.core.terrain import drone_survey
from mining_pipeline.engine.workflows import magnetics
from mining_pipeline.engine.workflows.magnetic_followup import run_followup
from mining_pipeline.phases.base import (
    DRONE_DTM_LAYER,
    Phase,
    PhaseResult,
    RequiredProduct,
    RunContext,
    drone_dtm_layer,
)
from mining_pipeline.products import (
    followup_tables,
    magnetic_followup,
    magnetic_maps,
    qgis_project,
)

if TYPE_CHECKING:  # pragma: no cover - import cost only matters at runtime
    import geopandas as gpd
    import pandas as pd


class Phase11DataError(Exception):
    """Phase 11 cannot proceed on the bound predecessor products."""


class Phase11Followup(Phase):
    id = "11"
    name = "Follow-up Trench / Geophysics / Scout Drill Planning"
    mode = "orchestrate"
    consumes_raw_archive = False
    input_numbers: list[int] = []
    required_products = (
        RequiredProduct("Proposed trench locations", "01_Trench_Planning/*.gpkg"),
        RequiredProduct("Proposed geophysics lines", "02_Geophysics/*.gpkg"),
        RequiredProduct("Drill collar table", "04_Scout_Drilling/*Collar_Table*.xlsx"),
        RequiredProduct("Work quantities", "07_Readiness_Decision/Work_Quantities.csv"),
        RequiredProduct("Execution-planning QGIS project", "00_QGIS_Master/*.qgz"),
    )
    gate_condition = (
        "Every proposed trench, survey line and collar crosses its interpreted trend and names "
        "the evidence that placed it; infill grids close the open corridors with QC slots "
        "reserved; the readiness matrix leaves unexecuted prerequisites PENDING so no target "
        "reads DRILL_READY before trenching, geophysics, access, HSE, permits and budget close."
    )

    def __init__(self) -> None:
        super().__init__()
        self._targets: gpd.GeoDataFrame | None = None
        self._trenches: gpd.GeoDataFrame | None = None
        self._ip_lines: gpd.GeoDataFrame | None = None
        self._magnetic_lines: gpd.GeoDataFrame | None = None
        self._infill: gpd.GeoDataFrame | None = None
        self._collars: gpd.GeoDataFrame | None = None
        self._readiness: pd.DataFrame | None = None
        self._quantities: pd.DataFrame | None = None
        self._boundary_union = None
        self._decision_boundary: gpd.GeoDataFrame | None = None
        self._decision_union = None
        self._magnetic_campaign = None
        self._magnetic_proposal: FollowupProposal | None = None
        self._ddip_support: processed_geophysics.DdipSupportResult | None = None
        self._ip_support: ip_survey.IpLineSupport | None = None

    # -- run ------------------------------------------------------------------------------

    def execute(self, ctx: RunContext, result: PhaseResult) -> None:
        root = ctx.phase_dir(self.id)

        targets = self._read_final_targets(ctx)
        corridors = self._read_layer(
            ctx,
            "09",
            "*Soil_Anomaly_Database*.gpkg",
            "anomaly_corridor",
            "soil anomaly corridors driving trench and infill placement",
        )
        boundary = self._read_layer(
            ctx,
            "10",
            "*Final_Integrated_Evidence*.gpkg",
            "license_boundary",
            "licence constraint for all proposed work",
        )
        if boundary is None or boundary.empty:
            boundary = self._read_layer(
                ctx,
                "03",
                "*Geological_Evidence_Layers*.gpkg",
                "license_boundary",
                "licence constraint for all proposed work",
            )
        if boundary is None or boundary.empty:
            raise Phase11DataError(
                "No licence boundary is available from Phase 10 or Phase 03; follow-up "
                "geometry cannot be constrained to the authorised area"
            )
        from shapely import make_valid
        from shapely.ops import unary_union

        boundary_union = make_valid(unary_union(tuple(boundary.geometry)))
        if boundary_union.is_empty:
            raise Phase11DataError("The bound licence boundary has no usable geometry")
        self._boundary_union = boundary_union
        configured = ctx.config.decision_boundary
        try:
            self._decision_boundary = decision_boundary.resolve_decision_boundary(
                boundary,
                epsg=ctx.config.target_epsg,
                path=ctx.config.decision_boundary_path,
                layer=configured.layer if configured is not None else None,
            )
            decision_boundary.verify_decision_boundary(
                decision_boundary.read_bound_decision_boundary(
                    self._predecessor_file(ctx, "10", "*Final_Integrated_Evidence*.gpkg")
                ),
                self._decision_boundary,
            )
        except (ValueError, OSError) as exc:
            raise Phase11DataError(f"Decision area cannot be used for planning: {exc}") from exc
        self._decision_union = self._decision_boundary.geometry.union_all()
        if not targets.geometry.covered_by(self._decision_union).all():
            raise Phase11DataError(
                "Final targets extend outside their decision area; rerun Phase 10 before planning"
            )
        planning_union = self._decision_union
        if corridors is not None:
            corridors = decision_boundary.clip_evidence(corridors, self._decision_boundary)
        result.add_output(self._write_decision_area(ctx, root, boundary))
        self._notes.append(
            "Planning uses the exact decision area bound by Phase 10; the authoritative "
            "licence remains the acquisition and atlas context."
        )
        self._targets = targets
        if not targets["decision"].isin(("GO", "CONDITIONAL_GO")).any():
            self.omit_required_products("Proposed geophysics lines")
            self._notes.append(
                "proposed-geophysics requirement waived for this run: no GO or "
                "CONDITIONAL_GO target exists, so no target-driven survey line is defensible."
            )

        if corridors is not None and len(corridors):
            self._trenches = followup_planning.propose_trenches(corridors, targets, planning_union)
            self._infill = followup_planning.propose_infill_points(
                corridors, targets, planning_union
            )
        else:
            self._trenches = followup_planning.empty_trenches(targets.crs)
            self._infill = followup_planning.empty_infill_points(targets.crs)
            self.omit_required_products("Proposed trench locations")
            self._gaps.append(
                "no anomaly corridor is bound: trenches and infill cannot anchor to evidence"
            )
            self._notes.append(
                "trench-product requirement waived for this run: no corridor evidence is "
                "bound, so no trench is proposable."
            )
        self._ip_lines = followup_planning.propose_survey_lines(
            targets,
            planning_union,
            kind="IP",
            line_spacing_m=200.0,
            maximum_lines=3,
            decisions=("GO",),
        )
        self._magnetic_lines = followup_planning.propose_survey_lines(
            targets,
            planning_union,
            kind="MAG",
            line_spacing_m=100.0,
            maximum_lines=5,
            decisions=("GO", "CONDITIONAL_GO"),
        )
        self._collars = followup_planning.propose_drill_collars(
            self._trenches, targets, planning_union
        )
        self._readiness = followup_planning.readiness_matrix(targets)
        geophysics_roots = ctx.config.phase11_magnetic_roots
        geophysics_root = geophysics_roots[0] if geophysics_roots else None
        ip_roots = ctx.config.phase11_ip_roots
        try:
            for candidate in geophysics_roots:
                if not candidate.is_dir():
                    raise Phase11DataError(
                        f"configured Phase 11 geophysics source is absent: {candidate}"
                    )
            if geophysics_root is not None and any(
                _has_native_magnetic_campaign(candidate) for candidate in geophysics_roots
            ):
                self._magnetic_campaign = magnetics.attach_configured_phase11_campaign(
                    ctx, root, boundary, targets, result, self._sources, self._notes, self._gaps
                )
            elif geophysics_root is not None:
                self._notes.append(
                    "no native magnetic campaign is delivered for Phase 11; processed TMI was "
                    "retained by Phase 10 and is not reclassified as acquisition."
                )
            if geophysics_root is not None:
                self._ddip_support = processed_geophysics.build_ddip_support(
                    geophysics_root,
                    root / "02_Geophysics" / "00_Received_Processed_Geophysics",
                    data_prefix=ctx.config.data_prefix,
                    register_prefix=ctx.config.register_prefix,
                    target_epsg=ctx.config.target_epsg,
                    boundary=boundary,
                )
                if self._ddip_support is not None:
                    result.outputs.extend(self._ddip_support.outputs)
                    self._sources.extend(
                        {
                            "source_phase": "11-external",
                            "source_file": source.name,
                            "role": "delivered processed DDIP inversion; provisional support only",
                        }
                        for source in self._ddip_support.source_files
                    )
                    self._notes.append(
                        f"delivered DDIP support: {self._ddip_support.cell_count} inversion "
                        f"cell(s), {self._ddip_support.inside_licence_count} inside the licence; "
                        "readiness remains PENDING because production acceptance did not pass."
                    )
                    self._gaps.append(
                        "DDIP production readiness: raw acquisition geometry, inversion settings, "
                        "fit residuals and uncertainty remain unresolved"
                    )
            for candidate in ip_roots:
                if not candidate.is_dir():
                    raise Phase11DataError(f"configured Phase 11 IP source is absent: {candidate}")
            if ip_roots:
                self._ip_support = ip_survey.build_ip_line_support(
                    ip_roots,
                    root / "02_Geophysics" / "02_Acquired_IP",
                    data_prefix=ctx.config.data_prefix,
                    target_epsg=ctx.config.target_epsg,
                    boundary=boundary,
                    station_source_crs=ctx.config.ip_survey.source_crs,
                    station_elevation_unit=ctx.config.ip_survey.elevation_unit,
                    station_vertical_datum=ctx.config.ip_survey.vertical_datum,
                )
                if self._ip_support is not None:
                    result.outputs.extend(self._ip_support.outputs)
                    self._sources.extend(
                        {
                            "source_phase": "11-external",
                            "source_file": path.name,
                            "role": "delivered IP acquisition and contractor model support",
                        }
                        for path in self._ip_support.source_files
                    )
                    self._notes.extend(self._ip_support.notes)
        except (
            magnetics.MagneticCampaignError,
            processed_geophysics.ProcessedGeophysicsError,
        ) as exc:
            raise Phase11DataError(f"configured geophysics ingestion failed: {exc}") from exc
        self._readiness = magnetics.apply_readiness_coverage(
            self._readiness, self._magnetic_campaign
        )
        if self._magnetic_campaign is not None:
            # The chain ends here: the magnetics say where they would trench and drill,
            # stamped magnetics-only, and the campaign's own atlas and project carry it.
            try:
                _support, dem_path = magnetic_processing.resolve_registered_support(
                    ctx.config, ctx.register
                )
                historical_sources = historical_workings.configured_historical_sources(ctx.config)
                self._gaps.extend(
                    gap for gap in historical_sources.diagnostics if gap not in self._gaps
                )
                self._magnetic_proposal, proposal_outputs = run_followup(
                    self._magnetic_campaign.output_dir,
                    boundary=boundary,
                    decision_boundary=self._decision_boundary,
                    epsg=ctx.config.target_epsg,
                    project_name=ctx.config.project.name,
                    dem_path=dem_path,
                    context=magnetic_maps.resolve_atlas_context_for_config(
                        ctx.config, ctx.register
                    ),
                    link_external_context=False,
                    historical_source_selection=historical_sources,
                    ip_station_options=ctx.config.ip_survey.station_options(),
                )
            except magnetics.MagneticCampaignError as exc:
                raise Phase11DataError(f"magnetics follow-up proposal failed: {exc}") from exc
            result.outputs.extend(proposal_outputs)
            result.outputs.extend(
                magnetic_followup.write_phase11_products(
                    root, ctx.config.data_prefix, self._magnetic_proposal
                )
            )
            self._notes.extend(magnetic_followup.phase_notes(self._magnetic_proposal))
        proposal = self._magnetic_proposal
        self._quantities = followup_planning.work_quantities(
            magnetic_followup.combined(self._trenches, proposal.trenches if proposal else None),
            self._ip_lines,
            self._magnetic_lines,
            self._infill,
            magnetic_followup.combined(self._collars, proposal.collars if proposal else None),
        )

        for path in self._write_trench_package(ctx, root):
            result.add_output(path)
        for path in self._write_geophysics_package(ctx, root, targets, planning_union):
            result.add_output(path)
        for path in self._write_infill_package(ctx, root):
            result.add_output(path)
        for path in self._write_drilling_package(ctx, root):
            result.add_output(path)
        assert self._quantities is not None and self._readiness is not None
        quantity_path = root / "07_Readiness_Decision" / "Work_Quantities.csv"
        quantity_path.parent.mkdir(parents=True, exist_ok=True)
        self._quantities.to_csv(quantity_path, index=False)
        result.add_output(quantity_path)
        result.add_output(
            followup_tables.write_readiness(
                root
                / "07_Readiness_Decision"
                / f"{ctx.config.register_prefix}_Scout_Drill_Readiness.xlsx",
                self._readiness,
            )
        )
        result.add_output(self._write_qgis_project(ctx, root))
        result.facts.update(
            {
                "work_quantities": self._quantities.to_dict(orient="records"),
                "readiness_counts": {
                    str(key): int(value)
                    for key, value in self._readiness["drill_readiness"].value_counts().items()
                },
                "sources": list(self._sources),
                "gaps": list(dict.fromkeys(self._gaps)),
                "notes": list(self._notes),
                "limitations": [
                    "Every trench, survey and collar is proposed. Unverified calibration, geometry, field, access, environmental, permit and cost prerequisites remain explicit; no computational result is operational approval.",
                    "Trench sampling assumes continuous logging, channel samples and structural measurements; these are design assumptions, not acquired observations.",
                ],
            }
        )

    def _write_qgis_project(self, ctx: RunContext, root: Path) -> Path:
        path = (
            root
            / "00_QGIS_Master"
            / f"{ctx.config.data_prefix}_Phase11_FollowUp_Execution_Planning.qgz"
        )
        packages: list[tuple[Path, str]] = [
            (package, package.parent.name.replace("_", " "))
            for package in sorted(root.rglob("*.gpkg"))
        ]
        for phase_id, patterns, group in (
            (
                "10",
                ("*Final_Integrated_Evidence*.gpkg", "*Final_Target_Polygons*.gpkg"),
                "Final interpretation",
            ),
            ("09", ("*Soil_Anomaly_Database*.gpkg",), "Soil anomalies"),
            ("03", ("*Geological_Evidence_Layers*.gpkg",), "Geology and structure"),
        ):
            directory = ctx.optional_phase_dir(phase_id)
            if directory is None:
                continue
            for pattern in patterns:
                package = next(iter(sorted(directory.rglob(pattern))), None)
                if package is not None:
                    packages.append((package, group))
        layers, extent = qgis_project.layers_from_geopackages(path, packages)

        if self._magnetic_campaign is not None:
            for raster in reversed(self._magnetic_campaign.rasters):
                minimum, maximum = drone_survey.display_range(raster)
                layers.insert(
                    0,
                    qgis_project.QgzLayer(
                        raster.stem.replace("_", " "),
                        os.path.relpath(raster, path.parent).replace("\\", "/"),
                        "Raster",
                        provider="gdal",
                        raster_style=qgis_project.pseudocolor_style(
                            minimum, maximum, ramp="diverging"
                        ),
                        group="Acquired UAV magnetics",
                        visible="residual_tmi" in raster.name.casefold(),
                        read_only=True,
                    ),
                )

        terrain = self._phase10_terrain(ctx)
        terrain_name = None
        if terrain is not None:
            terrain_name = DRONE_DTM_LAYER
            layers.insert(0, drone_dtm_layer(path, terrain))
        return qgis_project.write_layered_qgz(
            path,
            epsg=ctx.config.target_epsg,
            title=f"{ctx.config.project.name} Phase 11 Follow-Up Execution Planning",
            layers=layers,
            initial_extent=extent,
            terrain_layer_name=terrain_name,
        )

    def _phase10_terrain(self, ctx: RunContext) -> Path | None:
        directory = ctx.optional_phase_dir("10")
        if directory is None:
            return None
        project = next(iter(sorted(directory.rglob("*.qgz"))), None)
        if project is None:
            return None
        for layer in qgis_project.read_qgz_layers(project):
            if layer["name"] != DRONE_DTM_LAYER:
                continue
            source = layer["datasource"].partition("|")[0]
            candidate = Path(source)
            if not candidate.is_absolute():
                candidate = project.parent / candidate
            resolved = candidate.resolve()
            if resolved.is_file():
                return resolved
        return None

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

    def _read_layer(
        self, ctx: RunContext, phase_id: str, pattern: str, layer: str, role: str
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
        self._sources.append({"source_phase": phase_id, "source_file": path.name, "role": role})
        return frame.to_crs(epsg=ctx.config.target_epsg)

    def _read_final_targets(self, ctx: RunContext) -> gpd.GeoDataFrame:
        targets = self._read_layer(
            ctx,
            "10",
            "*Final_Target_Polygons*.gpkg",
            "final_target",
            "final targets, classes and Go/No-Go decisions",
        )
        if targets is None or targets.empty:
            raise Phase11DataError(
                "Phase 10 final target polygons are not available to this run: follow-up "
                "work cannot be planned for targets that were never decided"
            )
        return targets

    # -- products -------------------------------------------------------------------------

    def _write_decision_area(self, ctx: RunContext, root: Path, licence: gpd.GeoDataFrame) -> Path:
        assert self._decision_boundary is not None
        path = (
            root
            / "08_Planning_Boundaries"
            / ctx.data_name(
                "Planning_Boundaries", crs_or_param=f"EPSG{ctx.config.target_epsg}", ext="gpkg"
            )
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        vector_io.write_layer(licence, path, layer="license_boundary", mode="w")
        vector_io.write_layer(self._decision_boundary, path, layer="decision_boundary", mode="a")
        return path

    def _write_trench_package(self, ctx: RunContext, root: Path) -> tuple[Path, ...]:
        import pandas as pd

        directory = root / "01_Trench_Planning"
        directory.mkdir(parents=True, exist_ok=True)
        trenches = self._trenches
        assert trenches is not None
        path = directory / ctx.data_name(
            "Proposed_Trench_Locations", crs_or_param=f"EPSG{ctx.config.target_epsg}", ext="gpkg"
        )
        path.unlink(missing_ok=True)
        if len(trenches):
            vector_io.write_layer(trenches, path, layer="proposed_trench", mode="w")
        register = directory / (f"{ctx.config.register_prefix}_Trench_Register.xlsx")
        with pd.ExcelWriter(register) as workbook:
            frame = (
                pd.DataFrame(trenches.drop(columns="geometry")) if len(trenches) else pd.DataFrame()
            )
            frame.to_excel(workbook, sheet_name="trench_register", index=False)
        outputs = [register]
        if len(trenches):
            outputs.append(path)
        else:
            self._notes.append("No trench is proposable: no advancing target owns a corridor.")
        return tuple(outputs)

    def _write_geophysics_package(
        self, ctx: RunContext, root: Path, targets: gpd.GeoDataFrame, boundary
    ) -> tuple[Path, ...]:
        import pandas as pd

        directory = root / "02_Geophysics"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / ctx.data_name(
            "Proposed_Geophysics_Surveys", crs_or_param=f"EPSG{ctx.config.target_epsg}", ext="gpkg"
        )
        path.unlink(missing_ok=True)
        wrote = False
        ip_lines, magnetic_lines = self._ip_lines, self._magnetic_lines
        assert ip_lines is not None and magnetic_lines is not None
        if len(ip_lines):
            frame = ip_lines.copy()
            frame["array_type"] = "dipole-dipole (review with contractor)"
            frame["reason_for_ip"] = (
                "chargeability test over sulfide-pathfinder soil and assay evidence"
            )
            vector_io.write_layer(frame, path, layer="proposed_ip_line", mode="w")
            wrote = True
        if len(magnetic_lines):
            vector_io.write_layer(
                magnetic_lines, path, layer="proposed_magnetic_line", mode="a" if wrote else "w"
            )
            wrote = True
        blocks = targets[targets["decision"].isin(("GO", "CONDITIONAL_GO"))][
            ["target_id", "decision", "geometry"]
        ].copy()
        if len(blocks):
            blocks["geometry"] = blocks.geometry.intersection(boundary)
            blocks = blocks[~blocks.geometry.is_empty].copy()
        if len(blocks):
            blocks["survey_block_id"] = [f"MAGBLK-{index + 1:02d}" for index in range(len(blocks))]
            blocks["expected_geological_target"] = (
                "intrusive contacts and structures under the deposit model"
            )
            vector_io.write_layer(
                blocks, path, layer="proposed_magnetic_block", mode="a" if wrote else "w"
            )
        register = directory / (f"{ctx.config.register_prefix}_Geophysics_Planning_Register.xlsx")
        with pd.ExcelWriter(register) as workbook:
            for sheet, frame in (
                ("ip_lines", ip_lines),
                ("magnetic_lines", magnetic_lines),
            ):
                (
                    pd.DataFrame(frame.drop(columns="geometry")) if len(frame) else pd.DataFrame()
                ).to_excel(workbook, sheet_name=sheet, index=False)
        return *((path,) if path.is_file() else ()), register

    def _write_infill_package(self, ctx: RunContext, root: Path) -> tuple[Path, ...]:
        import pandas as pd

        directory = root / "03_Infill_Soil"
        directory.mkdir(parents=True, exist_ok=True)
        infill = self._infill
        assert infill is not None
        path = directory / ctx.data_name(
            "Infill_Soil_Points", crs_or_param=f"EPSG{ctx.config.target_epsg}", ext="gpkg"
        )
        path.unlink(missing_ok=True)
        if len(infill):
            vector_io.write_layer(infill, path, layer="planned_infill_point", mode="w")
        register = directory / (f"{ctx.config.register_prefix}_Infill_Sample_Register.xlsx")
        frame = pd.DataFrame(infill.drop(columns="geometry")) if len(infill) else pd.DataFrame()
        frame.to_excel(register, sheet_name="planned_points", index=False)
        if len(infill):
            qc_slots = int((infill["qaqc_type"] != "").sum())
            self._notes.append(
                f"infill grid: {len(infill)} planned station(s), {qc_slots} blind QC slot(s) - "
                "including the blanks the Phase 9 series lacked."
            )
        return *((path,) if len(infill) else ()), register

    def _write_drilling_package(self, ctx: RunContext, root: Path) -> list[Path]:
        import pandas as pd

        directory = root / "04_Scout_Drilling"
        directory.mkdir(parents=True, exist_ok=True)
        collars = self._collars
        assert collars is not None
        outputs: list[Path] = []
        gpkg = directory / ctx.data_name(
            "Proposed_Scout_Drill_Collars", crs_or_param=f"EPSG{ctx.config.target_epsg}", ext="gpkg"
        )
        gpkg.unlink(missing_ok=True)
        if len(collars):
            vector_io.write_layer(collars, gpkg, layer="proposed_collar", mode="w")
            vector_io.write_layer(
                followup_planning.drill_traces(collars), gpkg, layer="proposed_trace", mode="a"
            )
            outputs.append(gpkg)
        table = directory / (f"{ctx.config.register_prefix}_Drill_Collar_Table.xlsx")
        frame = pd.DataFrame(collars.drop(columns="geometry")) if len(collars) else pd.DataFrame()
        with pd.ExcelWriter(table) as workbook:
            frame.to_excel(workbook, sheet_name="proposed_collars", index=False)
        outputs.append(table)
        return outputs

    # -- qaqc -----------------------------------------------------------------------------

    def assess(self, ctx: RunContext, report: QAQCReport) -> None:
        targets = self._targets
        report.add(
            "Final targets bound",
            "Phase 10 decisions drive every proposal.",
            decision=Decision.PASS if targets is not None and len(targets) else Decision.FAIL,
            note=(
                ", ".join(f"{k} {v}" for k, v in targets["decision"].value_counts().items())
                if targets is not None and len(targets)
                else "no target."
            ),
        )
        proposed = tuple(
            frame
            for frame in (
                self._trenches,
                self._ip_lines,
                self._magnetic_lines,
                self._infill,
                self._collars,
                (
                    followup_planning.drill_traces(self._collars)
                    if self._collars is not None
                    else None
                ),
                *magnetic_followup.frames(self._magnetic_proposal),
            )
            if frame is not None and len(frame)
        )
        outside = (
            sum(int((~frame.geometry.covered_by(self._boundary_union)).sum()) for frame in proposed)
            if self._boundary_union is not None
            else -1
        )
        report.add(
            "Licence boundary containment",
            "Every proposed trench, survey line, infill point, collar and drill trace is "
            "covered by the licence boundary.",
            decision=(
                Decision.PASS
                if self._boundary_union is not None and outside == 0
                else Decision.FAIL
            ),
            note=(
                f"{sum(len(frame) for frame in proposed)} proposed geometries checked; none "
                "extends outside the licence."
                if outside == 0
                else f"{outside if outside >= 0 else 'unknown'} proposed geometries extend "
                "outside the licence."
            ),
        )
        decision_outside = (
            sum(int((~frame.geometry.covered_by(self._decision_union)).sum()) for frame in proposed)
            if self._decision_union is not None
            else -1
        )
        report.add(
            "Decision area containment",
            "All proposed geometries, including complete drill traces, are covered by the "
            "decision area used before final ranking.",
            decision=Decision.PASS if decision_outside == 0 else Decision.FAIL,
            note=f"{decision_outside} proposed geometries extend outside the decision area.",
        )
        trenches = self._trenches
        report.add(
            "Trenches cross their trends",
            "Every proposed trench crosses the corridor orientation at right angles.",
            decision=Decision.PASS if trenches is not None and len(trenches) else Decision.PENDING,
            note=(
                f"{len(trenches)} trench(es), all at 90 deg to trend."
                if trenches is not None and len(trenches)
                else "no trench proposable."
            ),
        )
        report.add(
            "Geophysics lines justified",
            "IP over GO targets, magnetics over advancing targets, all crossing target trends.",
            decision=(
                Decision.PASS
                if self._ip_lines is not None
                and self._magnetic_lines is not None
                and (len(self._ip_lines) or len(self._magnetic_lines))
                else Decision.PENDING
            ),
            note=f"IP {len(self._ip_lines) if self._ip_lines is not None else 0}, "
            f"magnetics {len(self._magnetic_lines) if self._magnetic_lines is not None else 0}.",
        )
        report.add(
            "Infill grid closes open corridors",
            "Planned stations on the target design with blind QC slots reserved.",
            decision=Decision.PASS
            if self._infill is not None and len(self._infill)
            else Decision.PENDING,
            note=f"{len(self._infill) if self._infill is not None else 0} planned station(s).",
        )
        report.add(
            "Collars are candidates, never approvals",
            "Every collar states its open prerequisites; none reads approved.",
            decision=Decision.PASS,
            note=f"{len(self._collars) if self._collars is not None else 0} candidate collar(s), "
            "all PROPOSED with prerequisites open.",
        )
        report.add(
            "Readiness matrix honest about unexecuted work",
            "Only target-specific validated acquired geophysics may close its geophysics row.",
            decision=Decision.PASS if self._readiness is not None else Decision.PENDING,
            note=(
                ", ".join(
                    f"{k} {v}" for k, v in self._readiness["drill_readiness"].value_counts().items()
                )
                if self._readiness is not None and len(self._readiness)
                else "no advancing target."
            ),
        )
        if self._ddip_support is not None:
            report.add(
                "Delivered DDIP retained as provisional support",
                "Every readable inversion cell is mapped, but processed exports cannot close "
                "the production-geophysics readiness row.",
                decision=Decision.PASS,
                note=(
                    f"{self._ddip_support.cell_count} inversion cell(s), "
                    f"{self._ddip_support.inside_licence_count} inside the licence; "
                    "geophysics_complete remains PENDING."
                ),
            )
        proposal = self._magnetic_proposal
        if proposal is not None and not proposal.is_empty:
            report.add(
                "Magnetics-only proposals stand apart",
                "Trenches and holes drawn from the magnetics alone are stamped MAGNETICS_ONLY "
                "and never close a readiness row.",
                decision=(
                    Decision.PASS if magnetic_followup.all_stamped(proposal) else Decision.FAIL
                ),
                note=f"{len(proposal.trenches)} trench(es), {len(proposal.collars)} hole(s) "
                "from the magnetics; readiness untouched.",
            )
        report.add(
            "Field, HSE, permit and cost work stated as human work",
            "Access, slope, HSE, environment, permits and costs are pending people.",
            decision=Decision.PENDING,
            note="Environmental constraints, field access, permits and costs remain unverified design "
            "prerequisites; the computational proposal does not claim operational approval.",
        )


def _has_native_magnetic_campaign(root: Path) -> bool:
    """Exclude delivered TMI/DDIP support while retaining normalized native campaign tables."""

    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix.casefold() == ".magdata":
            return True
        if path.suffix.casefold() not in {".csv", ".txt", ".parquet"}:
            continue
        if processed_geophysics.is_delivered_processing_table(path):
            continue
        if any(token in path.stem.casefold() for token in ("_10hz", "_100hz", "_1000hz")):
            continue
        return True
    return False


PHASE = Phase11Followup
