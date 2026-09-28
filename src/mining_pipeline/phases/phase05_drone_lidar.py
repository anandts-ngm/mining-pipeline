"""Phase 05 — acquired drone/LiDAR intake, terrain QA and field handoff.

Physical acquisition is outside the pipeline.  This phase starts from the delivered DJI Terra,
Metashape, control and daily-report tree and produces compact products that can be sealed,
reviewed and delivered without copying the campaign's raw photos or LAS files.
"""

from __future__ import annotations

import json
import os
from multiprocessing import get_context
from pathlib import Path

from mining_pipeline.core import lineaments
from mining_pipeline.core.datasets import registers
from mining_pipeline.core.qaqc import Decision, QAQCReport, new_report
from mining_pipeline.core.remote_sensing import ortho_previews
from mining_pipeline.core.spatial import raster_writers, vector_io, vrt_mosaic
from mining_pipeline.core.terrain import drone_survey, lidar_grid
from mining_pipeline.phases.base import Phase, PhaseResult, RequiredProduct, RunContext
from mining_pipeline.products import pdf_map, qgis_project

_BLOCK_COLUMNS = [
    "block_id",
    "block_number",
    "sensor",
    "dem_path",
    "dsm_path",
    "dom_path",
    "preferred_ortho_path",
    "colour_corrected_ortho",
    "point_cloud_path",
    "point_count",
    "point_cloud_crs",
    "pdal_status",
    "pdal_message",
    "pdal_version",
    "quality_report_path",
    "core_products_complete",
    "raster_failures",
    "crs_mismatches",
    "data_gaps",
    "status",
    "ortho_selection",
]


class Phase05DroneLidar(Phase):
    id = "05"
    name = "DJI Matrice 400 Drone / LiDAR / Photogrammetry Survey"
    mode = "orchestrate"
    input_numbers = [*range(9, 23), *range(75, 79)]
    consumes_raw_archive = False
    custom_subfolders = [
        "01_Source_Inventory",
        "02_Flight_and_Control_Records",
        "03_Raster_Products",
        "04_Point_Cloud_Products",
        "05_GIS_and_3D",
        "06_Field_Planning",
        "07_Final_Deliverables",
        "08_QAQC_and_Confidence",
    ]
    gate_condition = (
        "Acquired survey products inventoried, spatial products verified in the project target "
        "CRS, and usable terrain/GIS handoff produced."
    )
    required_products = (
        RequiredProduct(
            "block asset register", "01_Source_Inventory/*_Drone_Block_Asset_Register.xlsx"
        ),
        RequiredProduct("campaign DTM", "03_Raster_Products/*_Drone_DTM_EPSG*_v*.tif"),
        RequiredProduct("campaign DSM", "03_Raster_Products/*_Drone_DSM_EPSG*_v*.tif"),
        RequiredProduct(
            "orthomosaic preview", "03_Raster_Products/*_Drone_Orthomosaic_EPSG*_v*.tif"
        ),
        RequiredProduct(
            "portable orthomosaic VRT",
            "03_Raster_Products/*_Drone_Orthomosaic_Portable_*m_EPSG*_v*.vrt",
        ),
        RequiredProduct("block coverage", "05_GIS_and_3D/*_Drone_Block_Coverage_EPSG*_v*.gpkg"),
        RequiredProduct(
            "interpretation package",
            "05_GIS_and_3D/*_Drone_Structure_Outcrop_Interpretation_EPSG*_v*.gpkg",
        ),
        RequiredProduct("coverage map", "07_Final_Deliverables/*_Drone_Flight_Plan.pdf"),
        RequiredProduct("field QGIS project", "07_Final_Deliverables/*_Drone_3D_Field_Project.qgz"),
        RequiredProduct(
            "survey handoff report", "07_Final_Deliverables/*_Drone_Survey_Handoff_Report.docx"
        ),
    )
    non_overridable_qaqc_items = frozenset(
        {
            "Full terrain product stack",
            "Terrain interpretations",
            "Field observation targets",
            "Sample planning targets",
            "DSM and orthomosaic products",
            "PDAL point-cloud verification",
        }
    )

    def __init__(self) -> None:
        self._survey: drone_survey.DroneSurvey | None = None
        self._block_rows: list[dict[str, object]] = []
        self._terrain_outputs: tuple[Path, ...] = ()
        self._coverage_path: Path | None = None
        self._interpretation_path: Path | None = None
        self._project_path: Path | None = None
        self._prospect_count = 0
        self._survey_spec = drone_survey.DEFAULT_SURVEY_LAYOUT
        self._final_dem: drone_survey.RasterMetadata | None = None
        self._built_mosaic: Path | None = None
        self._notes: list[str] = []
        self._terrain_stack: tuple[Path, ...] = ()
        self._surface_outputs: tuple[Path, ...] = ()
        self._mosaics: dict[str, drone_survey.MosaicResult] = {}
        self._drainage_path: Path | None = None
        self._drainage_counts: dict[str, int] = {}
        self._terrain_stack_by_key: dict[str, Path] = {}
        self._structure_line_count = 0
        self._outcrop_count = 0
        self._field_point_count = 0
        self._sample_point_count = 0
        self._object_height_path: Path | None = None
        self._grid_results: dict[str, lidar_grid.GridResult] = {}
        self._block_terrain_outputs: tuple[Path, ...] = ()
        self._ortho_vrt: vrt_mosaic.VrtResult | None = None
        self._pdal_audit: dict[str, tuple[str, str, str]] = {}
        self._preview_products: dict[str, drone_survey.MosaicResult] = {}

    def run(self, ctx: RunContext) -> PhaseResult:
        self.__init__()
        result = PhaseResult(self.id, status="dry-run" if ctx.dry_run else "ok")
        root = ctx.phase_dir(self.id)
        register_path = (
            root
            / "01_Source_Inventory"
            / f"{ctx.config.register_prefix}_Drone_Block_Asset_Register.xlsx"
        )
        if ctx.dry_run:
            registers.write_table_xlsx(
                [], _BLOCK_COLUMNS, register_path, sheet_title="Drone blocks"
            )
            plan = (
                root
                / "07_Final_Deliverables"
                / (f"{ctx.config.register_prefix}_Drone_Flight_Plan.pdf")
            )
            pdf_map.write_text_pdf(
                plan,
                [
                    "Phase 05 acquired drone/LiDAR campaign - dry run",
                    "No survey source was opened.",
                    f"Target CRS: {ctx.config.crs.target_authority}",
                ],
            )
            report = self._write_handoff_report(ctx, root, dry_run=True)
            result.outputs.extend((register_path, plan, report))
            result.log("dry-run Phase 05 paths and register schema created")
            return result

        source_root = ctx.config.phase05_source_root
        if source_root is None:
            raise drone_survey.Phase05DataError(
                "Phase 05 requires MINING_PIPELINE_PHASE05_SOURCE_ROOT pointing to the acquired "
                "Drone campaign directory"
            )
        drone_survey.validate_source_separation(
            source_root,
            ctx.config.output_root,
            ctx.config.runs_root,
            ctx.config.results_root,
        )
        configured = ctx.config.phase05_survey
        if ctx.config.phase05_ortho_preview_sources:
            ortho_previews.inspect_sources(
                ctx.config.phase05_ortho_preview_sources, target_epsg=ctx.config.target_epsg
            )
            for preview in ctx.config.phase05_ortho_preview_sources.values():
                drone_survey.validate_source_separation(
                    preview, ctx.config.output_root, ctx.config.runs_root, ctx.config.results_root
                )
        if ctx.config.phase05_processed_ortho_root is not None:
            drone_survey.validate_source_separation(
                ctx.config.phase05_processed_ortho_root,
                ctx.config.output_root,
                ctx.config.runs_root,
                ctx.config.results_root,
            )
        spec = drone_survey.SurveyLayoutSpec(
            block_pattern=configured.block_pattern,
            expected_block_count=configured.expected_block_count,
            block_range=configured.block_range,
            original_exports_prefix=configured.original_exports_prefix,
            colour_ortho_prefix=configured.colour_ortho_prefix,
            processed_ortho_root=ctx.config.phase05_processed_ortho_root,
            ortho_preview_sources=tuple(ctx.config.phase05_ortho_preview_sources.values()),
            final_dem_prefix=configured.final_dem_prefix,
        )
        self._survey_spec = spec
        survey = drone_survey.inspect_survey(
            source_root,
            target_epsg=ctx.config.target_epsg,
            survey=spec,
        )
        self._pdal_audit = drone_survey.audit_point_clouds_with_pdal(survey)
        survey = self._regrid_terrain_from_point_clouds(ctx, survey, root)
        self._survey = survey
        self._block_rows = drone_survey.block_rows(
            survey,
            target_epsg=ctx.config.target_epsg,
        )
        for row in self._block_rows:
            status, message, version = self._pdal_audit[str(row["block_id"])]
            row.update(
                pdal_status=status,
                pdal_message=message,
                pdal_version=version,
            )
        registers.write_table_xlsx(
            self._block_rows,
            _BLOCK_COLUMNS,
            register_path,
            sheet_title="Drone blocks",
            widths=[12, 10, 8, 45, 45, 45, 45, 14, 45, 16, 18, 14, 48, 18, 45, 16, 35, 35, 35, 12],
        )
        final_dem = survey.final_dem
        if final_dem is None:
            final_dem = drone_survey.build_full_area_dem(
                survey.blocks,
                root
                / "03_Raster_Products"
                / ctx.data_name(
                    "Drone_DEM_Mosaic",
                    crs_or_param=f"EPSG{ctx.config.target_epsg}",
                    ext="tif",
                ),
                target_epsg=ctx.config.target_epsg,
            )
            self._built_mosaic = final_dem.path
            result.log(
                f"merged a full-area DEM from {len(survey.blocks)} block DEM(s); the campaign "
                "supplied no mosaic"
            )
        self._final_dem = final_dem

        tree_identity = drone_survey.source_tree_identity(survey.layout.root, survey=spec)
        source_record = (
            root
            / "01_Source_Inventory"
            / (f"{ctx.config.register_prefix}_Drone_Source_Inventory.json")
        )
        source_record.write_text(
            json.dumps(
                {
                    "format_version": "1.1.0",
                    "project": ctx.config.project.name,
                    "run_id": ctx.run_id,
                    "source_root": str(survey.layout.root),
                    "processed_ortho_root": str(ctx.config.phase05_processed_ortho_root)
                    if ctx.config.phase05_processed_ortho_root is not None
                    else None,
                    "ortho_compression": configured.ortho_compression,
                    "ortho_preview_sources": {
                        name: str(path)
                        for name, path in ctx.config.phase05_ortho_preview_sources.items()
                    },
                    "ortho_source_kind": "photogrammetry_preview"
                    if ctx.config.phase05_ortho_preview_sources
                    else "block_orthophoto",
                    "ortho_quality": configured.ortho_quality
                    if configured.ortho_compression == "JPEG"
                    else None,
                    "source_tree_metadata_identity": tree_identity,
                    "identity_basis": (
                        "This phase inventory records a fast metadata identity; the run input "
                        "snapshot content-hashes every selected campaign file."
                    ),
                    "block_count": len(survey.blocks),
                    "control_file_count": len(survey.control_files),
                    "daily_report_file_count": len(survey.daily_report_files),
                    "final_dem": final_dem.relative_path,
                    "final_dem_size_bytes": final_dem.size_bytes,
                    "limitations": [
                        "Large campaign assets are read in place and are not duplicated in the run.",
                        "Exported derivatives are sealed in the immutable run directory.",
                    ],
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )

        coverage = drone_survey.coverage_geodataframe(
            survey,
            target_epsg=ctx.config.target_epsg,
        )
        if coverage.empty:
            raise drone_survey.Phase05DataError("no valid block coverage could be derived")
        self._coverage_path = (
            root
            / "05_GIS_and_3D"
            / ctx.data_name(
                "Drone_Block_Coverage",
                crs_or_param=f"EPSG{ctx.config.target_epsg}",
                ext="gpkg",
            )
        )
        vector_io.write_layer(coverage, self._coverage_path, layer="drone_block_coverage")

        raster_dir = root / "03_Raster_Products"
        dtm = raster_dir / ctx.data_name(
            "Drone_DTM",
            crs_or_param=f"EPSG{ctx.config.target_epsg}",
            ext="tif",
        )
        raster_writers.write_cog(
            final_dem.path,
            dtm,
            compress="DEFLATE",
            predictor="3",
            overview_resampling="AVERAGE",
        )
        self._terrain_outputs = (dtm,)
        stack_labels = {
            "slope": "SlopeDeg",
            "aspect": "Aspect",
            "curvature_profile": "Curvature_Profile",
            "curvature_plan": "Curvature_Plan",
            "tpi": "TPI",
            "tri": "TRI",
            "roughness": "Roughness",
        }

        def _stack_name(key: str) -> str:
            if key.startswith("hillshade_"):
                label = f"Hillshade_{key.split('_')[1]}deg"
            elif key.startswith("lrm_"):
                label = f"LRM_{key.split('_')[1]}"
            else:
                label = stack_labels[key]
            return f"Drone_DTM_{label}"

        stack_paths = {
            key: raster_dir
            / ctx.data_name(
                _stack_name(key),
                crs_or_param=f"EPSG{ctx.config.target_epsg}",
                ext="tif",
            )
            for key in drone_survey.terrain_stack_keys()
        }
        self._terrain_stack = drone_survey.write_terrain_stack(final_dem.path, stack_paths)
        self._terrain_stack_by_key = dict(stack_paths)
        result.log(f"derived {len(self._terrain_stack)} terrain rasters from the bare-earth DEM")

        def _raster(name: str) -> Path:
            return raster_dir / ctx.data_name(
                name, crs_or_param=f"EPSG{ctx.config.target_epsg}", ext="tif"
            )

        surface = drone_survey.build_mosaic(
            tuple(block.dsm for block in survey.blocks if block.dsm is not None),
            _raster("Drone_DSM"),
            target_epsg=ctx.config.target_epsg,
            resolution=final_dem.x_resolution,
            resampling="bilinear",
            label="DSM",
            bounds=final_dem.bounds,
        )
        height = drone_survey.write_object_height(
            surface.raster.path, final_dem.path, _raster("Drone_Object_Height")
        )
        self._object_height_path = height

        self._drainage_path = self._write_drainage(ctx, root, final_dem.path)
        if self._drainage_path is not None:
            counts = self._drainage_counts
            result.log(
                f"derived drainage: {counts['contours']} contour(s) at "
                f"{configured.contour_interval_m:g} m, {counts['channels']} channel(s), "
                f"{counts['watersheds']} watershed(s)"
            )

        self._interpretation_path = self._write_interpretation_package(ctx, root, coverage)
        flight_plan = self._write_coverage_map(ctx, root, coverage)

        preview_inventory = None
        if ctx.config.phase05_ortho_preview_sources:
            preview_inventory = (
                root
                / "01_Source_Inventory"
                / (f"{ctx.config.register_prefix}_Drone_Preview_Sources.json")
            )
            self._preview_products = ortho_previews.write_products(
                ctx.config.phase05_ortho_preview_sources,
                {
                    name: _raster(
                        "Drone_Orthomosaic" if index == 0 else f"Drone_Orthomosaic_{name}"
                    )
                    for index, name in enumerate(ctx.config.phase05_ortho_preview_sources)
                },
                preview_inventory,
                target_epsg=ctx.config.target_epsg,
                compress=configured.ortho_compression,
                quality=configured.ortho_quality,
            )
            ortho = next(iter(self._preview_products.values()))
        else:
            ortho = drone_survey.build_mosaic(
                tuple(
                    block.preferred_ortho
                    for block in survey.blocks
                    if block.preferred_ortho is not None
                ),
                _raster("Drone_Orthomosaic"),
                target_epsg=ctx.config.target_epsg,
                resolution=configured.ortho_preview_resolution_m,
                resampling="average",
                label="orthomosaic",
                compress=configured.ortho_compression,
                quality=configured.ortho_quality
                if configured.ortho_compression == "JPEG"
                else None,
            )
        self._mosaics = {"surface": surface, "orthomosaic": ortho}
        self._surface_outputs = (
            surface.raster.path,
            height,
            ortho.raster.path,
            *(item.raster.path for item in list(self._preview_products.values())[1:]),
            *((preview_inventory,) if preview_inventory else ()),
        )
        result.log(
            f"produced a {ortho.output_resolution_m:g} m orthomosaic from {ortho.source_count} "
            f"source(s); {len(self._preview_products)} photogrammetry preview layer(s)"
        )

        portable_resolution = f"{ortho.output_resolution_m:.2f}".replace(".", "p") + "m"
        self._ortho_vrt = vrt_mosaic.build_vrt_mosaic(
            (ortho.raster.path,),
            raster_dir
            / ctx.data_name(
                f"Drone_Orthomosaic_Portable_{portable_resolution}",
                crs_or_param=f"EPSG{ctx.config.target_epsg}",
                ext="vrt",
            ),
        )
        if self._ortho_vrt is not None:
            self._surface_outputs = (*self._surface_outputs, self._ortho_vrt.path)
            result.log(
                f"portable virtual mosaic: {self._ortho_vrt.gigapixels:,.1f} Gpx at "
                f"{self._ortho_vrt.resolution_m:.2f} m, backed by the included orthomosaic COG"
            )
        self._project_path = self._write_qgis_project(
            ctx,
            root,
            dtm=dtm,
            hillshade=stack_paths["hillshade_315"],
            slope=stack_paths["slope"],
            extra_terrain={
                "Drone hillshade 000": stack_paths["hillshade_000"],
                "Drone hillshade 045": stack_paths["hillshade_045"],
                "Drone hillshade 090": stack_paths["hillshade_090"],
                "Drone aspect": stack_paths["aspect"],
                "Drone profile curvature": stack_paths["curvature_profile"],
                "Drone plan curvature": stack_paths["curvature_plan"],
                "Drone TPI": stack_paths["tpi"],
                "Drone LRM 10 m": stack_paths["lrm_10m"],
                "Drone LRM 25 m": stack_paths["lrm_25m"],
                "Drone LRM 50 m": stack_paths["lrm_50m"],
                "Drone TRI": stack_paths["tri"],
                "Drone roughness": stack_paths["roughness"],
            },
            coverage_path=self._coverage_path,
            interpretation_path=self._interpretation_path,
            orthomosaic=ortho.raster.path,
            object_height=height,
            extent=final_dem.bounds,
            drainage_path=self._drainage_path,
        )
        handoff = self._write_handoff_report(ctx, root, dry_run=False)

        result.outputs.extend(
            (
                register_path,
                source_record,
                self._coverage_path,
                *((self._built_mosaic,) if self._built_mosaic is not None else ()),
                *self._terrain_outputs,
                *self._block_terrain_outputs,
                *self._terrain_stack,
                *self._surface_outputs,
                *((self._drainage_path,) if self._drainage_path is not None else ()),
                self._interpretation_path,
                flight_plan,
                self._project_path,
                handoff,
            )
        )
        for note in self._notes:
            result.log(note)
        missing_clouds = sum(block.point_cloud is None for block in survey.blocks)
        result.log(
            f"inventoried {len(survey.blocks)} blocks; {missing_clouds} missing point cloud(s); "
            f"{len(survey.daily_report_files)} daily report file(s)"
        )
        return result

    def qaqc(self, ctx: RunContext) -> QAQCReport:
        report = new_report(self.id, self.name)
        if ctx.dry_run:
            report.add(
                "Phase 05 output layout",
                "Dry-run register, coverage-plan path and handoff path created.",
                decision=Decision.PASS,
            )
            return report
        assert self._survey is not None
        expected = self._survey_spec.expected_block_count
        found = len(self._survey.blocks)
        report.add(
            "Acquired block inventory",
            "Every processed block is represented once in the block register.",
            decision=Decision.PASS if expected is None or found == expected else Decision.FAIL,
            note=(
                f"{found} block(s) found matching {self._survey_spec.block_pattern!r}"
                + (f"; {expected} expected." if expected is not None else "; no count configured.")
            ),
        )
        invalid_rasters = sum(
            bool(row["raster_failures"] or row["crs_mismatches"]) for row in self._block_rows
        )
        report.add(
            "Raster open and CRS checks",
            f"DEM, DSM, DOM and selected orthos open in EPSG:{ctx.config.target_epsg}.",
            decision=Decision.PASS if invalid_rasters == 0 else Decision.FAIL,
            note=f"{invalid_rasters} block(s) contain a raster failure or CRS mismatch.",
        )
        terrain = (*self._terrain_outputs, *self._terrain_stack)
        expected_derivatives = len(drone_survey.terrain_stack_keys())
        report.add(
            "Full terrain product stack",
            "The campaign DTM and every configured terrain derivative are non-empty COGs.",
            decision=(
                Decision.PASS
                if len(self._terrain_outputs) == 1
                and len(self._terrain_stack) == expected_derivatives
                and all(
                    path.is_file() and path.stat().st_size and raster_writers.is_cog(path)
                    for path in terrain
                )
                else Decision.FAIL
            ),
            note=(
                f"{len(self._terrain_outputs)} DTM and {len(self._terrain_stack)}/"
                f"{expected_derivatives} terrain derivative(s)."
            ),
        )
        point_cloud_count = sum(block.point_cloud is not None for block in self._survey.blocks)
        invalid_clouds = sum(
            block.point_cloud is not None and block.point_cloud.open_status == "fail"
            for block in self._survey.blocks
        )
        report.add(
            "Point-cloud source readiness",
            "Available LAS/LAZ headers open and their gaps remain explicit.",
            decision=Decision.PASS if invalid_clouds == 0 else Decision.FAIL,
            note=(
                f"{point_cloud_count}/{len(self._survey.blocks)} block point clouds; "
                "LAZ/COPC conversion is not part of this first processing slice."
            ),
        )
        pdal_decision, pdal_note = drone_survey.pdal_audit_decision(self._survey, self._pdal_audit)
        report.add(
            "PDAL point-cloud verification",
            "PDAL independently confirms each available LAS/LAZ point count, bounds and CRS.",
            decision=pdal_decision,
            note=pdal_note,
        )
        report.add(
            "GIS and 3D handoff",
            "Coverage, interpretation package, PDF map and QGIS terrain project were produced.",
            decision=(
                Decision.PASS
                if all(
                    path is not None and path.is_file()
                    for path in (
                        self._coverage_path,
                        self._interpretation_path,
                        self._project_path,
                    )
                )
                else Decision.FAIL
            ),
            note=f"{self._prospect_count} Phase 04 prospect polygon(s) embedded.",
        )
        required_layers = (
            "structure_interpretation_line",
            "outcrop_interpretation_polygon",
            "field_observation_point",
            "sample_planning_point",
        )
        layer_counts: dict[str, int] = {}
        if self._interpretation_path is not None and self._interpretation_path.is_file():
            available = set(vector_io.list_gpkg_layers(self._interpretation_path))
            for layer in required_layers:
                if layer in available:
                    layer_counts[layer] = len(
                        vector_io.read_layer(self._interpretation_path, layer)
                    )
        structure_count = layer_counts.get("structure_interpretation_line", 0)
        outcrop_count = layer_counts.get("outcrop_interpretation_polygon", 0)
        field_count = layer_counts.get("field_observation_point", 0)
        sample_count = layer_counts.get("sample_planning_point", 0)
        interpretation_decisions = drone_survey.interpretation_decisions(layer_counts)
        report.add(
            "Terrain interpretations",
            "Resolved terrain produces populated structure and outcrop candidate layers.",
            decision=interpretation_decisions["terrain"],
            note=(
                f"structure_interpretation_line={structure_count}; "
                f"outcrop_interpretation_polygon={outcrop_count}."
            ),
        )
        field_prerequisites = structure_count >= 2
        report.add(
            "Field observation targets",
            "Distinct structure candidates produce at least one resolution-tolerant junction.",
            decision=interpretation_decisions["field"],
            note=(
                f"structure candidates={structure_count}; field_observation_point={field_count}; "
                f"prerequisites={'met' if field_prerequisites else 'not met'}."
            ),
        )
        sample_prerequisites = bool(structure_count and outcrop_count)
        report.add(
            "Sample planning targets",
            "Structure and outcrop candidates produce at least one co-located sample target.",
            decision=interpretation_decisions["sample"],
            note=(
                f"structure candidates={structure_count}; outcrop candidates={outcrop_count}; "
                f"sample_planning_point={sample_count}; "
                f"prerequisites={'met' if sample_prerequisites else 'not met'}."
            ),
        )
        surface = self._mosaics.get("surface")
        orthomosaic = self._mosaics.get("orthomosaic")
        mosaics_valid = (
            surface is not None
            and orthomosaic is not None
            and surface.source_count > 0
            and orthomosaic.source_count > 0
            and raster_writers.is_cog(surface.raster.path)
            and raster_writers.is_cog(orthomosaic.raster.path)
            and self._ortho_vrt is not None
            and self._ortho_vrt.source_count > 0
            and self._ortho_vrt.path.is_file()
            and self._ortho_vrt.path.stat().st_size > 0
            and len(self._preview_products) == len(ctx.config.phase05_ortho_preview_sources)
            and all(
                raster_writers.is_cog(item.raster.path) for item in self._preview_products.values()
            )
        )
        report.add(
            "DSM and orthomosaic products",
            "Campaign DSM and selected imagery COGs plus a portable VRT were produced; preview footprints retain their source coverage.",
            decision=Decision.PASS if mosaics_valid else Decision.FAIL,
            note=(
                f"DSM sources={surface.source_count if surface else 0}; orthomosaic sources="
                f"{orthomosaic.source_count if orthomosaic else 0}; VRT sources="
                f"{self._ortho_vrt.source_count if self._ortho_vrt else 0}."
            ),
        )
        return self.apply_product_contract(report, ctx)

    def _regrid_terrain_from_point_clouds(self, ctx: RunContext, survey, root: Path):
        """Grid DTM and DSM on one lattice; retain delivered rasters where clouds are absent."""

        import dataclasses
        from concurrent.futures import ProcessPoolExecutor

        resolution = ctx.config.phase05_survey.terrain_grid_resolution_m
        target = root / "03_Raster_Products" / "01_Block_Terrain"
        target.mkdir(parents=True, exist_ok=True)

        pending, blocks, notes = drone_survey.point_cloud_grid_jobs(
            survey.blocks, target, resolution=resolution, target_epsg=ctx.config.target_epsg
        )
        self._notes.extend(notes)
        regridded = 0

        workers = min(
            vrt_mosaic.worker_count(ctx.config.phase05_survey.terrain_workers),
            max(1, len(pending)),
        )
        if pending:
            from mining_pipeline.core.resource_budget import memory_limited_workers

            workers = memory_limited_workers(workers, max(item[4] for item in pending))
            with ProcessPoolExecutor(max_workers=workers, mp_context=get_context("spawn")) as pool:
                futures = {
                    pool.submit(
                        lidar_grid.grid_point_cloud,
                        block.point_cloud.path,
                        dtm_path=dtm_path,
                        dsm_path=dsm_path,
                        resolution=resolution,
                        target_epsg=ctx.config.target_epsg,
                        source_crs=cloud_crs,
                    ): (block, dtm_path, dsm_path)
                    for block, dtm_path, dsm_path, cloud_crs, _memory in pending
                }
                written: list[Path] = []
                for future, (block, dtm_path, dsm_path) in futures.items():
                    self._grid_results[block.block_id] = future.result()
                    written.extend((dtm_path, dsm_path))
                    regridded += 1
                    blocks.append(
                        dataclasses.replace(
                            block,
                            dem=drone_survey.inspect_raster(dtm_path, root),
                            dsm=drone_survey.inspect_raster(dsm_path, root),
                        )
                    )
            self._block_terrain_outputs = tuple(sorted(written))
            blocks.sort(key=lambda item: item.block_number)
            self._notes.append(f"block terrain gridded across {workers} worker process(es)")
            if ctx.config.phase05_survey.write_terrain_to_campaign:
                self._notes.append(
                    "write_terrain_to_campaign is deprecated and ignored; acquired campaign "
                    "sources remain immutable"
                )
        if regridded:
            mean_cover = sum(r.dtm_coverage for r in self._grid_results.values()) / regridded
            self._notes.append(
                f"gridded {regridded} block terrain pair(s) from point clouds at {resolution:g} m; "
                f"mean DTM coverage {mean_cover:.1%}"
            )
        return dataclasses.replace(survey, blocks=tuple(blocks), final_dem=None)

    def _write_interpretation_package(self, ctx: RunContext, root: Path, coverage) -> Path:
        import fiona
        from pyproj import CRS

        path = (
            root
            / "05_GIS_and_3D"
            / ctx.data_name(
                "Drone_Structure_Outcrop_Interpretation",
                crs_or_param=f"EPSG{ctx.config.target_epsg}",
                ext="gpkg",
            )
        )
        vector_io.write_layer(coverage, path, layer="drone_block_coverage")
        generic_props = {
            "feature_id": "str:64",
            "source": "str:254",
            "confidence": "str:32",
            "notes": "str:254",
        }
        crs_wkt = CRS.from_epsg(ctx.config.target_epsg).to_wkt()
        structures = self._draft_structure_lines(ctx, path)
        outcrops = self._draft_outcrop_candidates(ctx, path)
        drafted = {
            "structure_interpretation_line": structures is not None,
            "outcrop_interpretation_polygon": outcrops is not None,
            **self._draft_field_targets(ctx, path, structures, outcrops),
        }
        empty_layers = [
            (name, geometry)
            for name, geometry in (
                ("structure_interpretation_line", "LineString"),
                ("outcrop_interpretation_polygon", "MultiPolygon"),
                ("field_observation_point", "Point"),
                ("sample_planning_point", "Point"),
            )
            if not drafted.get(name)
        ]
        for name, geometry in empty_layers:
            with fiona.open(
                path,
                "w",
                driver="GPKG",
                layer=name,
                schema={"geometry": geometry, "properties": generic_props},
                crs_wkt=crs_wkt,
            ):
                pass

        prospect_source = self._phase04_prospects(ctx)
        if prospect_source is not None:
            prospects = vector_io.read_layer(prospect_source, "prospect_candidate_areas")
            if prospects.crs is None:
                raise drone_survey.Phase05DataError("Phase 04 prospect layer has no CRS")
            prospects = prospects.to_crs(epsg=ctx.config.target_epsg)
            if not prospects.empty:
                vector_io.write_layer(
                    prospects,
                    path,
                    layer="phase04_prospect_candidates",
                    mode="w",
                )
                self._prospect_count = len(prospects)
        return path

    def _draft_structure_lines(self, ctx: RunContext, path: Path):
        """Trace lineament candidates from the illumination set into the structure layer.

        These are candidates for structural control and nothing more. The traced geometry is
        deterministic; whether a line is a fault, a dyke margin, a track or a drainage course is
        geology, so every feature carries the machine-draft stamp and ``interpretation`` stays
        "candidate". Nothing here may be read as a mapped structure.

        Extraction failures and zero candidates remain explicit; QA/QC prevents an empty
        interpretation from being sealed as a successful Phase 05 result.
        """

        shades = [path for key, path in self._terrain_stack_by_key.items() if "hillshade" in key]
        if len(shades) < 2:
            self._notes.append("structure draft skipped: fewer than 2 hillshades available")
            return None
        pixel_size_m = abs(self._final_dem.x_resolution) if self._final_dem is not None else 0.5
        params = self._drone_lineament_params(pixel_size_m)
        try:
            traced = lineaments.extract_curvilinear_lineaments(sorted(shades), params=params)
        except lineaments.LineamentError as exc:
            self._notes.append(f"structure draft skipped: {exc}")
            return None
        except Exception as exc:  # noqa: BLE001 - a draft product must not fail the phase
            self._notes.append(f"structure draft skipped: {type(exc).__name__}: {exc}")
            return None
        if traced.empty:
            self._notes.append(
                "structure draft: no lineament agreed across independent illumination axes"
            )
            return None

        traced = traced.copy()
        traced["feature_id"] = [f"LIN-{order:04d}" for order in range(1, len(traced) + 1)]
        traced["confidence"] = traced["evidence_axes"].map(
            lambda axes: f"{int(axes)} of {int(traced['n_illumination_axes'].iloc[0])} axes"
        )
        traced["interpretation"] = "candidate"
        traced["notes"] = traced.apply(
            lambda row: (
                f"sinuosity {row['sinuosity']:.2f}; azimuth {row['azimuth_deg']:.0f} deg; "
                "candidate for structural control - requires field validation"
            ),
            axis=1,
        )
        vector_io.write_layer(traced, path, layer="structure_interpretation_line", mode="w")
        self._structure_line_count = len(traced)
        self._notes.append(
            f"structure draft: {len(traced)} lineament candidate(s) traced across "
            f"{int(traced['n_illumination_axes'].iloc[0])} independent illumination axes at a "
            f"{params.min_length_m:g} m minimum length"
        )
        return traced

    @staticmethod
    def _drone_lineament_params(pixel_size_m: float) -> lineaments.CurvilinearParams:
        return lineaments.CurvilinearParams(
            min_length_m=max(50.0, 100.0 * pixel_size_m),
            simplify_tolerance_m=max(1.5, 3.0 * pixel_size_m),
        )

    def _draft_outcrop_candidates(self, ctx: RunContext, path: Path):
        """Draft candidate bedrock exposure from the terrain stack.

        Steep, sub-metre-rough ground carrying nothing above the surface is a reasonable first
        pass at where rock reaches daylight, and all three signals come from products this phase
        already writes. It reads shape rather than composition, so it stays a candidate layer.
        """

        slope = self._terrain_stack_by_key.get("slope")
        roughness = self._terrain_stack_by_key.get("roughness")
        height = self._object_height_path
        if slope is None or roughness is None or height is None:
            self._notes.append("outcrop draft skipped: slope, roughness or object height missing")
            return None
        try:
            outcrops = drone_survey.draft_outcrop_candidates(
                slope, roughness, height, target_epsg=ctx.config.target_epsg
            )
        except Exception as exc:  # noqa: BLE001 - a draft product must not fail the phase
            self._notes.append(f"outcrop draft skipped: {type(exc).__name__}: {exc}")
            return None
        if outcrops.empty:
            self._notes.append(
                "outcrop draft: no ground met the steep, rough and uncovered criteria"
            )
            return None
        vector_io.write_layer(outcrops, path, layer="outcrop_interpretation_polygon", mode="w")
        self._outcrop_count = len(outcrops)
        self._notes.append(
            f"outcrop draft: {len(outcrops)} candidate exposure(s) totalling "
            f"{outcrops.area.sum() / 10_000:.2f} ha"
        )
        return outcrops

    def _draft_field_targets(self, ctx: RunContext, path: Path, structures, outcrops) -> dict:
        """Where the drafts say a field day is best spent.

        Two derivations, both geometric rather than interpretive. Field observation points are
        the crossings of differently-oriented lineament candidates: cross-cutting relationships
        establish relative age, and intersections concentrate the most information per metre
        walked. Sample planning points are where a candidate structure meets candidate exposure —
        structure with rock actually visible at it is where a sample can be taken at all.

        Neither asserts that anything is mineralised. They rank where to look, nothing more.
        """

        import geopandas as gpd

        drafted = {"field_observation_point": False, "sample_planning_point": False}
        if structures is None or structures.empty:
            self._notes.append("field targets skipped: no structure candidates to work from")
            return drafted

        pixel_size_m = (
            float(structures["pixel_size_m"].median()) if "pixel_size_m" in structures else 0.0
        )
        match_tolerance_m = 3.0 * pixel_size_m
        crossings = lineaments.lineament_intersections(structures, tolerance_m=match_tolerance_m)
        if not crossings.empty:
            vector_io.write_layer(crossings, path, layer="field_observation_point", mode="w")
            drafted["field_observation_point"] = True
            self._field_point_count = len(crossings)
            self._notes.append(
                f"field targets: {len(crossings)} lineament intersection(s) proposed for checking"
            )
        else:
            self._notes.append("field targets: no lineament candidates cross at a usable angle")

        if outcrops is None or outcrops.empty:
            self._notes.append("sample planning skipped: no candidate exposure to sample")
            return drafted

        structure_search = structures[["feature_id", "geometry"]].rename(
            columns={"feature_id": "structure_id"}
        )
        if match_tolerance_m:
            structure_search = structure_search.copy()
            structure_search.geometry = structure_search.geometry.buffer(match_tolerance_m)
        joined = gpd.sjoin(
            structure_search,
            outcrops[["feature_id", "geometry"]].rename(columns={"feature_id": "outcrop_id"}),
            predicate="intersects",
            how="inner",
        )
        if joined.empty:
            self._notes.append("sample planning: no candidate structure meets candidate exposure")
            return drafted

        by_outcrop = outcrops.set_index("feature_id").geometry
        by_structure = structures.set_index("feature_id").geometry
        records = []
        for _position, row in joined.iterrows():
            structure = by_structure.loc[row["structure_id"]]
            exposure = by_outcrop.loc[row["outcrop_id"]]
            overlap = structure.intersection(exposure)
            separation = 0.0
            if overlap.is_empty:
                from shapely.ops import nearest_points

                _on_structure, target = nearest_points(structure, exposure)
                separation = float(structure.distance(exposure))
                if separation > match_tolerance_m:
                    continue
            else:
                target = overlap.centroid
            records.append(
                {
                    "structure_id": row["structure_id"],
                    "outcrop_id": row["outcrop_id"],
                    "interpretation": "candidate",
                    "validation_status": "Machine draft — requires geologist review",
                    "separation_m": round(separation, 3),
                    "match_tolerance_m": round(match_tolerance_m, 3),
                    "limitation": (
                        "Proposed where a machine-drafted structure meets or falls within the "
                        "terrain-grid tolerance of machine-drafted exposure; neither is confirmed"
                    ),
                    "geometry": target,
                }
            )
        if not records:
            return drafted
        for order, record in enumerate(records, start=1):
            record["feature_id"] = f"SMP-{order:04d}"
        samples = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            records, geometry="geometry", crs=f"EPSG:{ctx.config.target_epsg}"
        )
        vector_io.write_layer(samples, path, layer="sample_planning_point", mode="w")
        drafted["sample_planning_point"] = True
        self._sample_point_count = len(samples)
        self._notes.append(
            f"sample planning: {len(samples)} point(s) where a candidate structure meets "
            "candidate exposure"
        )
        return drafted

    def _phase04_prospects(self, ctx: RunContext) -> Path | None:
        from mining_pipeline.engine.storage.run_storage import RunStorageError

        try:
            phase04 = ctx.phase_dir("04")
        except RunStorageError:
            self._notes.append(
                "No Phase 04 prospects were available; the field-planning package carries the "
                "survey products without a desktop-ranking overlay."
            )
            return None
        for path in sorted(phase04.rglob("*.gpkg")):
            try:
                if "prospect_candidate_areas" in vector_io.list_gpkg_layers(path):
                    return path
            except Exception:  # noqa: BLE001 - unrelated GeoPackages are not prospect inputs
                continue
        return None

    def _write_drainage(self, ctx: RunContext, root: Path, terrain: Path) -> Path | None:
        """Contours, channels and watersheds from the drone terrain.

        Drainage on a 0.5 m surface is read structurally: channels that run straight, turn sharply
        or align across catchments follow something in the rock. The layers are geometry, not an
        interpretation — a channel is a candidate for structural control, not evidence of it.
        """

        import tempfile

        from mining_pipeline.core.terrain import hydrology

        wbt = hydrology.find_whitebox()
        if wbt is None:
            self._notes.append(
                "Drainage skipped: WhiteboxTools is unavailable (pip install whitebox)."
            )
            return None
        configured = ctx.config.phase05_survey
        path = (
            root
            / "05_GIS_and_3D"
            / ctx.data_name(
                "Drone_Drainage",
                crs_or_param=f"EPSG{ctx.config.target_epsg}",
                ext="gpkg",
            )
        )
        params = hydrology.HydrologyParams(
            contour_interval_m=configured.contour_interval_m,
            contour_resolution_m=configured.contour_resolution_m,
            stream_threshold_cells=configured.drainage_threshold_cells,
            min_basin_area_ha=configured.min_basin_area_ha,
        )
        try:
            with tempfile.TemporaryDirectory(prefix="p05-wbt-") as temp:
                # WhiteboxTools' GeoTIFF reader rejects the floating-point predictor the delivered
                # DTM is compressed with, and reports success while producing nothing. Hand it a
                # plain copy rather than weaken the deliverable's compression.
                readable = Path(temp) / "terrain_for_hydrology.tif"
                drone_survey.write_plain_copy(terrain, readable)
                contours, streams, basins = hydrology.build_hydrology(
                    readable, Path(temp), wbt=wbt, params=params
                )
        except Exception as exc:  # noqa: BLE001 - a drainage failure must not lose the survey
            self._notes.append(f"Drainage skipped: {type(exc).__name__}: {exc}")
            return None
        path.unlink(missing_ok=True)
        for layer, frame in (
            ("drone_contours", contours),
            ("drone_drainage_line", streams),
            ("drone_watershed_polygon", basins),
        ):
            if frame is not None and len(frame):
                vector_io.write_layer(frame, path, layer=layer, mode="a")
        self._drainage_counts = {
            "contours": len(contours) if contours is not None else 0,
            "channels": len(streams) if streams is not None else 0,
            "watersheds": len(basins) if basins is not None else 0,
        }
        return path if path.is_file() else None

    def _write_coverage_map(self, ctx: RunContext, root: Path, coverage) -> Path:
        path = (
            root / "07_Final_Deliverables" / (f"{ctx.config.register_prefix}_Drone_Flight_Plan.pdf")
        )
        labels = []
        for row in coverage.itertuples():
            point = row.geometry.representative_point()
            labels.append(pdf_map.MapLabel(float(point.x), float(point.y), str(row.block_id)))
        return pdf_map.write_map_pdf(
            path,
            title="Phase 5 Acquired Drone Coverage and Flight Record",
            subtitle=f"{ctx.config.project.project_code} / {ctx.config.project.name}",
            crs_label=ctx.config.crs.target_authority,
            run_id=ctx.run_id,
            layers=(
                pdf_map.MapLayer(
                    name="Acquired drone blocks",
                    geometries=tuple(coverage.geometry),
                    stroke=(0.0, 0.25, 0.85),
                    line_width=1.4,
                ),
            ),
            labels=tuple(labels),
            notes=(
                "Retrospective coverage derived from the acquired orthomosaic footprints.",
                "This map records completed coverage; it does not authorize a future flight.",
            ),
            footer="Acquired campaign record and field-planning support product.",
        )

    def _write_qgis_project(
        self,
        ctx: RunContext,
        root: Path,
        *,
        dtm: Path,
        hillshade: Path,
        slope: Path,
        coverage_path: Path,
        interpretation_path: Path,
        extent: tuple[float, float, float, float],
        extra_terrain: dict[str, Path] | None = None,
        drainage_path: Path | None = None,
        orthomosaic: Path | None = None,
        object_height: Path | None = None,
    ) -> Path:
        path = (
            root
            / "07_Final_Deliverables"
            / (f"{ctx.config.register_prefix}_Drone_3D_Field_Project.qgz")
        )

        def source(value: Path, layer: str | None = None) -> str:
            relative = os.path.relpath(value, path.parent).replace("\\", "/")
            return f"{relative}|layername={layer}" if layer else relative

        def style(name: str, value: Path) -> qgis_project.RasterStyle:
            """Symbology chosen for what the product means, stretched to what it contains."""
            if "hillshade" in name:
                return qgis_project.gray_style(0.0, 255.0)
            if name == "Drone aspect":
                return qgis_project.pseudocolor_style(0.0, 360.0, ramp="aspect")
            if name == "Drone object height":
                _, tall = drone_survey.display_range(value, lower=0.0, upper=99.9)
                return qgis_project.pseudocolor_style(0.0, max(tall, 1.0), ramp="spectral")
            low, high = drone_survey.display_range(value)
            if "curvature" in name or "TPI" in name or "LRM" in name:
                return qgis_project.diverging_style(max(abs(low), abs(high)))
            if name == "Drone slope":
                return qgis_project.pseudocolor_style(0.0, max(high, 1.0), ramp="spectral")
            if name in {"Drone TRI", "Drone roughness"}:
                return qgis_project.pseudocolor_style(low, high, ramp="spectral")
            return qgis_project.pseudocolor_style(low, high, ramp="terrain")

        def raster_layer(
            name: str, value: Path, *, group: str, visible: bool
        ) -> qgis_project.QgzLayer:
            return qgis_project.QgzLayer(
                name,
                source(value),
                "Raster",
                visible=visible,
                group=group,
                provider="gdal",
                raster_style=style(name, value),
            )

        layers = [
            raster_layer("Drone DTM", dtm, group="Terrain", visible=False),
            raster_layer("Drone hillshade", hillshade, group="Terrain", visible=True),
            raster_layer("Drone slope", slope, group="Terrain", visible=False),
            *(
                raster_layer(name, value, group="Terrain derivatives", visible=False)
                for name, value in sorted((extra_terrain or {}).items())
            ),
            *(
                [raster_layer("Drone object height", object_height, group="Surface", visible=False)]
                if object_height is not None
                else []
            ),
            *(
                [
                    qgis_project.QgzLayer(
                        "Drone orthomosaic",
                        source(orthomosaic),
                        "Raster",
                        visible=False,
                        group="Imagery",
                        provider="gdal",
                        raster_style=qgis_project.rgb_style(),
                    )
                ]
                if orthomosaic is not None and not self._preview_products
                else []
            ),
            *(
                [
                    qgis_project.QgzLayer(
                        "Drone drainage",
                        source(drainage_path, "drone_drainage_line"),
                        "LineString",
                        symbol=qgis_project.line_symbol("30,120,220,255", 0.4),
                        group="Drainage",
                    ),
                    qgis_project.QgzLayer(
                        "Drone watersheds",
                        source(drainage_path, "drone_watershed_polygon"),
                        "MultiPolygon",
                        symbol=qgis_project.polygon_outline("120,120,120,255", 0.3),
                        visible=False,
                        group="Drainage",
                    ),
                    qgis_project.QgzLayer(
                        "Drone contours",
                        source(drainage_path, "drone_contours"),
                        "LineString",
                        symbol=qgis_project.line_symbol("150,110,60,255", 0.2),
                        visible=False,
                        group="Drainage",
                    ),
                ]
                if drainage_path is not None
                else []
            ),
            qgis_project.QgzLayer(
                "Drone block coverage",
                source(coverage_path, "drone_block_coverage"),
                "MultiPolygon",
                symbol=qgis_project.polygon_outline("20,80,220,255", 0.6),
                group="Survey coverage",
            ),
        ]
        if self._prospect_count:
            layers.append(
                qgis_project.QgzLayer(
                    "Phase 04 prospect candidates",
                    source(interpretation_path, "phase04_prospect_candidates"),
                    "MultiPolygon",
                    symbol=qgis_project.polygon_outline("220,60,20,255", 0.8),
                    group="Field planning",
                )
            )
        layers[0:0] = ortho_previews.qgis_layers(self._preview_products, path.parent, visible=False)
        return qgis_project.write_layered_qgz(
            path,
            epsg=ctx.config.target_epsg,
            title=f"{ctx.config.project.name} Phase 05 Drone 3D and Field Planning",
            layers=layers,
            initial_extent=qgis_project.QgzExtent(*extent),
            terrain_layer_name="Drone DTM",
            qgis_version="4.0.3",
        )

    def _write_handoff_report(self, ctx: RunContext, root: Path, *, dry_run: bool) -> Path:
        from mining_pipeline.products.drone_handoff import write_handoff

        return write_handoff(
            root
            / "07_Final_Deliverables"
            / f"{ctx.config.register_prefix}_Drone_Survey_Handoff_Report.docx",
            subtitle=(
                f"Project: {ctx.config.project.name} ({ctx.config.project.project_code})",
                f"Run: {ctx.run_id}",
                f"Target CRS: {ctx.config.crs.target_authority}",
            ),
            survey=None if dry_run else self._survey,
            counts={
                "Structure candidates": self._structure_line_count,
                "Outcrop candidates": self._outcrop_count,
                "Field observation targets": self._field_point_count,
                "Sample planning targets": self._sample_point_count,
            },
            prospect_count=self._prospect_count,
        )


PHASE = Phase05DroneLidar
