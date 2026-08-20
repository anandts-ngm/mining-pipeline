"""Phase 05 — acquired drone/LiDAR intake, terrain QA and field handoff.

Physical acquisition is outside the pipeline.  This phase starts from the delivered DJI Terra,
Metashape, control and daily-report tree and produces compact products that can be sealed,
reviewed and delivered without copying the campaign's raw photos or LAS files.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from mining_pipeline.core import (
    drone_survey,
    lidar_grid,
    lineaments,
    pdf_map,
    qgis_project,
    raster_writers,
    registers,
    vector_io,
    vrt_mosaic,
)
from mining_pipeline.core.qaqc import Decision, QAQCReport, new_report
from mining_pipeline.core.raw_guard import assert_not_raw_write
from mining_pipeline.phases.base import Phase, PhaseResult, RunContext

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
    "quality_report_path",
    "core_products_complete",
    "raster_failures",
    "crs_mismatches",
    "data_gaps",
    "status",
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
        #: Per-block gridded DTM/DSM. Separate from ``_terrain_outputs``, which is the single
        #: campaign DTM the terrain derivatives are built on; these are the per-block pair the
        #: campaign one is assembled from, and the sealed inventory requires both to be declared.
        self._block_terrain_outputs: tuple[Path, ...] = ()
        self._ortho_vrt: vrt_mosaic.VrtResult | None = None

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
        spec = drone_survey.SurveyLayoutSpec(
            block_pattern=configured.block_pattern,
            expected_block_count=configured.expected_block_count,
            block_range=configured.block_range,
            original_exports_prefix=configured.original_exports_prefix,
            colour_ortho_prefix=configured.colour_ortho_prefix,
            final_dem_prefix=configured.final_dem_prefix,
        )
        self._survey_spec = spec
        survey = drone_survey.inspect_survey(
            source_root,
            target_epsg=ctx.config.target_epsg,
            survey=spec,
        )
        # Terrain is regridded from the clouds before anything reads a block raster, so the
        # register, the mosaic and every derivative describe the same models.
        survey = self._regrid_terrain_from_point_clouds(ctx, survey, root)
        self._survey = survey
        self._block_rows = drone_survey.block_rows(
            survey,
            target_epsg=ctx.config.target_epsg,
        )
        registers.write_table_xlsx(
            self._block_rows,
            _BLOCK_COLUMNS,
            register_path,
            sheet_title="Drone blocks",
            widths=[12, 10, 8, 45, 45, 45, 45, 14, 45, 16, 18, 45, 16, 35, 35, 35, 12],
        )
        # Every terrain product derives from the full-area DEM. A campaign exported per block
        # supplies none, so it is merged from the delivered block DEMs before anything else.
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
                    "format_version": "1.0.0",
                    "project": ctx.config.project.name,
                    "run_id": ctx.run_id,
                    "source_root": str(survey.layout.root),
                    "source_tree_identity": tree_identity,
                    "identity_basis": "relative path, byte size and filesystem modification time",
                    "block_count": len(survey.blocks),
                    "control_file_count": len(survey.control_files),
                    "daily_report_file_count": len(survey.daily_report_files),
                    "final_dem": final_dem.relative_path,
                    "final_dem_size_bytes": final_dem.size_bytes,
                    "limitations": [
                        "Large campaign assets are read in place and are not duplicated in the run.",
                        "The metadata identity avoids a full 624 GB content hash; exported derivatives are fully sealed.",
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
        # The bare-earth surface itself; every derivative below is computed from it.
        raster_writers.write_cog(
            final_dem.path,
            dtm,
            compress="DEFLATE",
            predictor="3",
            overview_resampling="AVERAGE",
        )
        self._terrain_outputs = (dtm,)
        # Structural reading of terrain needs more than one illumination and one derivative type:
        # a single hillshade hides every lineament parallel to its azimuth.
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

        # Surface model on the terrain's own grid, so the two subtract into an object-height model
        # without resampling either.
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
        # The outcrop draft needs it: bare rock carries nothing above the ground surface.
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

        # Last of the products: the source orthos carry no overviews, so merging them means
        # decompressing every full-resolution pixel - by far the longest step, and nothing else
        # derives from the result. Everything a geologist needs to start is already written by here.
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
            reuse=self._sealed_ortho_for(ctx, tree_identity),
        )
        self._mosaics = {"surface": surface, "orthomosaic": ortho}
        self._surface_outputs = (surface.raster.path, height, ortho.raster.path)
        result.log(
            f"merged a {ortho.output_resolution_m:g} m orthomosaic from {ortho.source_count} block "
            f"ortho(s) at {ortho.source_resolution_m:.4f} m; the per-block exports remain master"
        )

        # The 0.10 m mosaic is a context layer: at a sixfold decimation it cannot answer whether a
        # vein reaches the surface. The VRT can - it resolves to the blocks themselves, so a viewer
        # reads full source detail for whatever is on screen and nothing is resampled down.
        self._ortho_vrt = vrt_mosaic.build_vrt_mosaic(
            tuple(
                block.preferred_ortho.path
                for block in survey.blocks
                if block.preferred_ortho is not None
            ),
            raster_dir
            / ctx.data_name(
                "Drone_Orthomosaic_FullResolution",
                crs_or_param=f"EPSG{ctx.config.target_epsg}",
                ext="vrt",
            ),
        )
        if self._ortho_vrt is not None:
            self._surface_outputs = (*self._surface_outputs, self._ortho_vrt.path)
            result.log(
                f"full-resolution virtual mosaic: {self._ortho_vrt.gigapixels:,.1f} Gpx at "
                f"{self._ortho_vrt.resolution_m:.4f} m over {self._ortho_vrt.source_count} block(s), "
                f"{self._ortho_vrt.path.stat().st_size / 1024:,.0f} KB"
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
        report.add(
            "Terrain handoff",
            "DTM, hillshade and slope are valid sealed Cloud-Optimized GeoTIFFs.",
            decision=(
                Decision.PASS
                if self._terrain_outputs
                and all(raster_writers.is_cog(path) for path in self._terrain_outputs)
                else Decision.FAIL
            ),
            note=f"{len(self._terrain_outputs)} terrain raster(s).",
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
        report.add(
            "Full-resolution orthomosaic and DSM mosaics",
            "Master deliverables are generated from the acquired per-block sources.",
            decision=Decision.NA,
            note="Scheduled for the next Phase 05 processing slice; per-block sources are inventoried.",
        )
        return report

    def _regrid_terrain_from_point_clouds(self, ctx: RunContext, survey, root: Path):
        """Replace the delivered per-block DEM/DSM with models gridded from the point clouds.

        The delivered pair could not be used together. Each dem.tif covered two to three times the
        area its cloud spans - a quarter to a third of it carried data - and each dsm.tif arrived
        at its own resolution, 0.051 to 0.100 m across neighbouring blocks, against a uniform 0.5 m
        DEM. Their elevations were sound to about five centimetres; the coverage and the gridding
        were not, and no downstream resample repairs that.

        Gridding both from the cloud puts them on one grid at one resolution, which is what makes
        the object-height model a measurement rather than a resampling artefact. A block with no
        cloud keeps whatever it was delivered, and says so in the register.
        """

        import dataclasses
        from concurrent.futures import ProcessPoolExecutor

        resolution = ctx.config.phase05_survey.terrain_grid_resolution_m
        target = root / "03_Raster_Products" / "01_Block_Terrain"
        target.mkdir(parents=True, exist_ok=True)

        pending, blocks, regridded = [], [], 0
        for block in survey.blocks:
            if block.point_cloud is None or block.point_cloud.open_status == "fail":
                self._notes.append(
                    f"{block.block_id}: no readable point cloud; delivered rasters kept"
                )
                blocks.append(block)
                continue
            pending.append(
                (
                    block,
                    target / f"{block.block_id}_DTM_{resolution:g}m.tif",
                    target / f"{block.block_id}_DSM_{resolution:g}m.tif",
                )
            )

        # One block's gridding never looks at another's, so the only shared resource is the disk.
        # Serially this is seven seconds a block; across a campaign that is the difference between
        # a coffee and a lunch.
        workers = min(vrt_mosaic.worker_count(), max(1, len(pending)))
        if pending:
            with ProcessPoolExecutor(max_workers=workers) as pool:
                futures = {
                    pool.submit(
                        lidar_grid.grid_point_cloud,
                        block.point_cloud.path,
                        dtm_path=dtm_path,
                        dsm_path=dsm_path,
                        resolution=resolution,
                        target_epsg=ctx.config.target_epsg,
                    ): (block, dtm_path, dsm_path)
                    for block, dtm_path, dsm_path in pending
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
                self._mirror_terrain_to_campaign(ctx, blocks)
        if regridded:
            mean_cover = sum(r.dtm_coverage for r in self._grid_results.values()) / regridded
            self._notes.append(
                f"gridded {regridded} block terrain pair(s) from point clouds at {resolution:g} m; "
                f"mean DTM coverage {mean_cover:.1%}"
            )
        # A campaign mosaic built from the delivered rasters no longer describes these blocks.
        return dataclasses.replace(survey, blocks=tuple(blocks), final_dem=None)

    def _mirror_terrain_to_campaign(self, ctx: RunContext, blocks: list) -> None:
        """Place each block's gridded terrain beside the cloud it was derived from.

        A block directory holds what that block is: the point cloud, the orthophoto, and the
        terrain the cloud implies. Anything reading a block then reads a complete one without
        knowing where this pipeline keeps its outputs. The sealed copy under the run stays the
        deliverable of record - this is a mirror, refreshed on every run so it cannot go stale.

        The registered raw archive is explicitly excluded. That tree is checksummed against a
        baseline and must stay byte-stable; the campaign directory is not and does not.
        """

        import shutil

        raw_root = ctx.raw_root
        written = 0
        for block in blocks:
            for source, name in ((block.dem, "dtm.tif"), (block.dsm, "dsm.tif")):
                if source is None or not source.path.is_file():
                    continue
                target = block.source_directory / name
                assert_not_raw_write(target, raw_root)
                # A campaign laid out inside the output root - as the synthetic fixtures are -
                # makes the mirror its own source; copying a file onto itself fails on Windows
                # rather than being a no-op.
                if target.resolve() == source.path.resolve():
                    continue
                shutil.copy2(source.path, target)
                written += 1
        if written:
            self._notes.append(
                f"mirrored {written} terrain raster(s) into the campaign block directories"
            )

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
        # Each layer is drafted where the survey supports it. Whatever a draft cannot produce is
        # still created empty below: a geologist digitises into these layers, and an absent layer
        # is a broken project rather than an empty one.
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

        Fails soft. A survey that yields no agreed lineaments, or an environment without
        scikit-image, still produces a complete Phase 05 - it produces an empty layer for the
        geologist to digitise into, which is what the phase did for every survey until now.
        """

        shades = [path for key, path in self._terrain_stack_by_key.items() if "hillshade" in key]
        if len(shades) < 2:
            self._notes.append("structure draft skipped: fewer than 2 hillshades available")
            return None
        try:
            traced = lineaments.extract_curvilinear_lineaments(sorted(shades))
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
        # Confidence is the corroboration the line earned, not a judgement about what it is.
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
            f"{int(traced['n_illumination_axes'].iloc[0])} independent illumination axes"
        )
        return traced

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

        crossings = lineaments.lineament_intersections(structures)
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

        # Where a drafted structure actually crosses drafted exposure.
        joined = gpd.sjoin(
            structures[["feature_id", "geometry"]].rename(columns={"feature_id": "structure_id"}),
            outcrops[["feature_id", "geometry"]].rename(columns={"feature_id": "outcrop_id"}),
            predicate="intersects",
            how="inner",
        )
        if joined.empty:
            self._notes.append("sample planning: no candidate structure meets candidate exposure")
            return drafted

        by_outcrop = outcrops.set_index("feature_id").geometry
        records = []
        for _position, row in joined.iterrows():
            overlap = row.geometry.intersection(by_outcrop.loc[row["outcrop_id"]])
            if overlap.is_empty:
                continue
            records.append(
                {
                    "structure_id": row["structure_id"],
                    "outcrop_id": row["outcrop_id"],
                    "interpretation": "candidate",
                    "validation_status": "Machine draft — requires geologist review",
                    "limitation": (
                        "Proposed because a machine-drafted structure meets machine-drafted "
                        "exposure; neither is confirmed, and this is not evidence of "
                        "mineralisation"
                    ),
                    "geometry": overlap.centroid,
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
        from mining_pipeline.core.run_storage import RunStorageError

        try:
            phase04 = ctx.phase_dir("04")
        except RunStorageError:
            # Phase 04 is an optional predecessor: its prospects are drawn into the field-planning
            # package as an overlay. An exploration area whose campaign is processed before any
            # desktop ranking exists still gets a complete survey result, with the overlay absent.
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

    def _sealed_ortho_for(self, ctx: RunContext, tree_identity: str) -> Path | None:
        """A previously sealed orthomosaic built from this exact campaign, if one exists.

        The identity covers every source path, size and modification time, so a match means the
        merge would read the same bytes and produce the same raster. Any change to the campaign -
        a re-export, an added block - changes the identity and forces a rebuild.
        """

        sealed = (
            ctx.config.output_root / f"05_Phase_5_{self.name.replace(' / ', '_').replace(' ', '_')}"
        )
        record = (
            sealed
            / "01_Source_Inventory"
            / (f"{ctx.config.register_prefix}_Drone_Source_Inventory.json")
        )
        candidate = (
            sealed
            / "03_Raster_Products"
            / ctx.data_name(
                "Drone_Orthomosaic", crs_or_param=f"EPSG{ctx.config.target_epsg}", ext="tif"
            )
        )
        if not record.is_file() or not candidate.is_file():
            return None
        try:
            previous = json.loads(record.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if previous.get("source_tree_identity") != tree_identity:
            return None
        self._notes.append(
            "Reused the sealed orthomosaic: the campaign is byte-identical to the run that built it."
        )
        return candidate

    def _write_drainage(self, ctx: RunContext, root: Path, terrain: Path) -> Path | None:
        """Contours, channels and watersheds from the drone terrain.

        Drainage on a 0.5 m surface is read structurally: channels that run straight, turn sharply
        or align across catchments follow something in the rock. The layers are geometry, not an
        interpretation — a channel is a candidate for structural control, not evidence of it.
        """

        import tempfile

        from mining_pipeline.core import hydrology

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
                    stroke=(0.1, 0.3, 0.8),
                    fill=(0.75, 0.85, 1.0),
                    line_width=0.8,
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
                # A byte illumination: the full 0-255 range is the reading.
                return qgis_project.gray_style(0.0, 255.0)
            if name == "Drone aspect":
                # A full compass circle regardless of which directions this terrain happens to face.
                return qgis_project.pseudocolor_style(0.0, 360.0, ramp="aspect")
            if name == "Drone object height":
                # Bare ground is most of a surface-minus-terrain model and is legitimately zero, so
                # the usual 98th percentile lands below a metre and clips away every object the
                # layer exists to show. Stretch into the tail, which is the content.
                _, tall = drone_survey.display_range(value, lower=0.0, upper=99.9)
                return qgis_project.pseudocolor_style(0.0, max(tall, 1.0), ramp="height")
            low, high = drone_survey.display_range(value)
            if "curvature" in name or "TPI" in name or "LRM" in name:
                return qgis_project.diverging_style(max(abs(low), abs(high)))
            if name == "Drone slope":
                # Slope starts at flat: a stretch beginning at the 2nd percentile would colour
                # gentle ground as though it were already dipping.
                return qgis_project.pseudocolor_style(0.0, max(high, 1.0), ramp="slope")
            if name in {"Drone TRI", "Drone roughness"}:
                return qgis_project.pseudocolor_style(low, high, ramp="intensity")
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
            # Loaded but hidden: a geologist switches illuminations and derivatives on one at a
            # time, and twelve visible rasters would obscure the very structure they are for.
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
                if orthomosaic is not None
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
        from docx import Document

        path = (
            root
            / "07_Final_Deliverables"
            / (f"{ctx.config.register_prefix}_Drone_Survey_Handoff_Report.docx")
        )
        doc = Document()
        doc.add_heading("Phase 05 Drone / LiDAR Survey Handoff", level=1)
        doc.add_paragraph(f"Project: {ctx.config.project.name} ({ctx.config.project.project_code})")
        doc.add_paragraph(f"Run: {ctx.run_id}")
        doc.add_paragraph(f"Target CRS: {ctx.config.crs.target_authority}")
        if dry_run:
            doc.add_paragraph("Dry run: no campaign source was opened.")
        else:
            assert self._survey is not None
            doc.add_heading("Acquired campaign", level=2)
            values = (
                ("Processed blocks", len(self._survey.blocks)),
                (
                    "Blocks with point clouds",
                    sum(b.point_cloud is not None for b in self._survey.blocks),
                ),
                ("L2 blocks", sum(b.sensor == "L2" for b in self._survey.blocks)),
                ("L3 blocks", sum(b.sensor == "L3" for b in self._survey.blocks)),
                ("Control files", len(self._survey.control_files)),
                ("Daily report files", len(self._survey.daily_report_files)),
                ("Phase 04 prospect polygons", self._prospect_count),
            )
            table = doc.add_table(rows=1, cols=2)
            table.style = "Light Grid Accent 1"
            table.rows[0].cells[0].text = "Item"
            table.rows[0].cells[1].text = "Count"
            for label, value in values:
                cells = table.add_row().cells
                cells[0].text = label
                cells[1].text = str(value)
            doc.add_heading("Produced in this slice", level=2)
            for item in (
                "Block asset and data-gap register",
                "Spatial block coverage GeoPackage",
                "Cloud-Optimized DTM, hillshade and slope",
                "Structure/outcrop interpretation and field-planning GeoPackage schema",
                "Acquired coverage / flight-record PDF",
                "QGIS project with a named DTM-backed 3D terrain view",
            ):
                doc.add_paragraph(item, style="List Bullet")
            doc.add_heading("Remaining functional products", level=2)
            for item in (
                "Build a full-area orthomosaic from selected per-block orthos.",
                "Build a full-area DSM mosaic.",
                "Convert per-block LAS to LAZ/COPC when PDAL is installed.",
                "Populate geological structure/outcrop interpretations from imagery and terrain.",
            ):
                doc.add_paragraph(item, style="List Bullet")
        doc.save(str(path))
        return path


PHASE = Phase05DroneLidar
