"""Phase 01 — audited licence boundary, buffers, master GIS, and handoff products."""

from __future__ import annotations

from pathlib import Path

from mining_pipeline.config import InputRecord
from mining_pipeline.core.datasets import naming, raw_guard, registers
from mining_pipeline.core.datasets.ingest import load_manifest
from mining_pipeline.core.qaqc import RECORDED_ACCEPTANCE, Decision, QAQCReport, new_report
from mining_pipeline.core.spatial import coverage, vector_io
from mining_pipeline.core.spatial import crs as crs_mod
from mining_pipeline.engine.workflows import boundary_validation
from mining_pipeline.phases.base import Phase, PhaseResult, RequiredProduct, RunContext
from mining_pipeline.products import pdf_map, qgis_project


def _polygonal_boundary(gdf):
    import geopandas as gpd
    from shapely import force_2d
    from shapely.geometry import LineString, MultiLineString, MultiPolygon, Polygon
    from shapely.ops import polygonize

    polygons = []
    linework = []
    converted = False
    for geometry in force_2d(gdf.geometry.to_numpy()):
        if isinstance(geometry, (Polygon, MultiPolygon)):
            polygons.append(geometry)
        elif isinstance(geometry, LineString):
            converted = True
            if geometry.is_ring:
                polygons.append(Polygon(geometry.coords))
            else:
                linework.append(geometry)
        elif isinstance(geometry, MultiLineString):
            converted = True
            linework.extend(geometry.geoms)
        else:
            raise boundary_validation.BoundaryValidationError(
                f"licence boundary geometry is not polygonal or polygonizable: {geometry.geom_type}"
            )
    polygons.extend(polygonize(linework))
    if not polygons:
        raise boundary_validation.BoundaryValidationError(
            "licence boundary linework does not form a closed polygon"
        )
    normalized = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=gpd.GeoSeries(  # ty: ignore[no-matching-overload]
            polygons, crs=gdf.crs
        ),
        crs=gdf.crs,
    )
    return normalized, converted


class Phase01DataAudit(Phase):
    id = "01"
    name = "Data Audit and Master GIS Setup"
    mode = "build"
    consumes_raw_archive = False
    input_numbers = list(range(1, 80))
    required_products = (
        RequiredProduct("Master GIS database", "06_Master_GeoPackage_Schema/*.gpkg"),
        RequiredProduct("Portable master QGIS project", "08_Master_QGIS_Project_Setup/*.qgz"),
        RequiredProduct("CRS and georeference QA/QC log", "03_CRS_Check/*.xlsx"),
        RequiredProduct("Data confidence ranking", "07_Data_Confidence_Ranking/*.xlsx"),
        RequiredProduct("Master GIS index map", "09_Handover_Package/*.pdf"),
        RequiredProduct("Desktop-study handover", "09_Handover_Package/*.docx"),
    )
    gate_condition = (
        "Master GIS project opens without missing layers; critical data confidence recorded."
    )

    # populated during run() for qaqc()
    _boundary_ok: bool
    _boundary_epsg: int | None
    _boundary_path: Path | None
    _buffer_path: Path | None
    _n_buffers: int
    _boundary_validation: boundary_validation.BoundaryValidationRecord | None
    _boundary_validation_path: Path | None
    _project_extent: qgis_project.QgzExtent | None
    _raster_audits: list[crs_mod.RasterAudit]
    _master_layers: list[str]
    _handoff_paths: list[Path]

    def __init__(self) -> None:
        self._boundary_ok = False
        self._boundary_epsg = None
        self._boundary_path = None
        self._buffer_path = None
        self._n_buffers = 0
        self._boundary_validation = None
        self._boundary_validation_path = None
        self._project_extent = None
        self._raster_audits = []
        self._raster_reader_gaps: set[str] = set()
        self._master_layers = []
        self._handoff_paths = []
        self._coverage_counts: dict[str, int] = {}
        self._georeferenced_maps: list[tuple[str, Path]] = []
        self._georeference_crs_conflicts: list[str] = []
        self._missing_georeferenced: list[str] = []

    # ------------------------------------------------------------------ #

    def run(self, ctx: RunContext) -> PhaseResult:
        pdir = ctx.phase_dir(self.id)
        cfg = ctx.config
        epsg = cfg.target_epsg
        result = PhaseResult(self.id, status="dry-run" if ctx.dry_run else "ok")

        gpkg_dir = pdir / "05_KMZ_KML_to_GPKG"
        master_dir = pdir / "06_Master_GeoPackage_Schema"
        inventory_dir = pdir / "01_File_Inventory"
        crs_dir = pdir / "03_CRS_Check"
        conf_dir = pdir / "07_Data_Confidence_Ranking"
        qgis_dir = pdir / "08_Master_QGIS_Project_Setup"
        handoff_dir = pdir / "09_Handover_Package"

        # ---- 4. Master GeoPackage schema (created in both dry-run and real) ----
        master_path = master_dir / f"{cfg.register_prefix}_Master_GIS_Database.gpkg"
        vector_io.create_master_gpkg(master_path, cfg.master_gpkg_layers, epsg)
        self._master_layers = vector_io.list_gpkg_layers(master_path)
        result.add_output(master_path)

        # The layered master QGIS project is written at the end of run() (real runs add
        # the boundary/buffer layers on top of the master schema; dry-run gets schema only).
        qgz_path = qgis_dir / f"{cfg.register_prefix}_Master_QGIS_Project.qgz"

        crs_log = crs_dir / f"{cfg.register_prefix}_CRS_Georeference_QAQC_Log.xlsx"
        conf_path = conf_dir / f"{cfg.register_prefix}_Data_Confidence_Ranking.xlsx"
        inventory_path = inventory_dir / f"{cfg.register_prefix}_Phase1_File_Inventory.xlsx"
        gap_path = conf_dir / f"{cfg.register_prefix}_Data_Gap_Register.xlsx"
        index_map_path = handoff_dir / f"{cfg.register_prefix}_Phase1_Master_GIS_Index_Map.pdf"
        summary_path = handoff_dir / f"{cfg.register_prefix}_Phase1_Desktop_Study_Summary.docx"
        phase2_ready_path = handoff_dir / f"{cfg.register_prefix}_Phase2_Ready_Dataset_List.xlsx"

        if ctx.dry_run:
            registers.write_table_xlsx([], _CRS_LOG_COLUMNS, crs_log, sheet_title="CRS Georef QAQC")
            registers.write_confidence_ranking_xlsx([], conf_path)
            n_qgz_layers = self._write_master_project(ctx, qgz_path, master_path)
            self._write_handoff_outputs(
                ctx,
                inventory_path=inventory_path,
                gap_path=gap_path,
                index_map_path=index_map_path,
                summary_path=summary_path,
                phase2_ready_path=phase2_ready_path,
                qgis_layer_count=n_qgz_layers,
            )
            result.add_output(qgz_path)
            result.add_output(crs_log)
            result.add_output(conf_path)
            for path in self._handoff_paths:
                result.add_output(path)
            result.log(
                "dry-run: master GPKG schema + layered QGIS project + empty CRS/confidence "
                "logs + Phase 1 handoff scaffold"
            )
            return result

        # ---- 1. boundary import + 2. buffers (real run) ----
        boundary_rec = ctx.record_by_no(cfg.boundary.input_no)
        boundary_src = self._working_copy_path(ctx, boundary_rec)
        if boundary_src.exists():
            self._import_boundary_and_buffers(
                ctx, boundary_src, gpkg_dir, crs_dir, master_path, result
            )
        else:
            result.log(f"boundary working copy missing: {boundary_src}")

        # ---- 3. raster CRS/resolution/extent/nodata/band audit ----
        crs_rows = self._audit_rasters(ctx)
        registers.write_table_xlsx(
            crs_rows, _CRS_LOG_COLUMNS, crs_log, sheet_title="CRS Georef QAQC"
        )
        result.add_output(crs_log)

        # ---- 5. data confidence ranking ----
        registers.write_confidence_ranking_xlsx(self._confidence_rows(ctx), conf_path)
        result.add_output(conf_path)

        # ---- 5b. spatial coverage and quality (footprints, not just register rows) ----
        self._write_coverage_indexes(ctx, pdir, result)
        self._write_georeferenced_map_index(ctx, pdir, result)
        self._write_quality_indexes(ctx, pdir, result, gap_rows=self._data_gap_rows(ctx))

        # The handoff summary reports the actual portable project layer count, so write
        # the QGIS project before the summary rather than predicting its contents.
        n_qgz_layers = self._write_master_project(ctx, qgz_path, master_path)

        self._write_handoff_outputs(
            ctx,
            inventory_path=inventory_path,
            gap_path=gap_path,
            index_map_path=index_map_path,
            summary_path=summary_path,
            phase2_ready_path=phase2_ready_path,
            qgis_layer_count=n_qgz_layers,
        )
        for path in self._handoff_paths:
            result.add_output(path)

        # ---- 6. layered master QGIS project (boundary/buffers on top of the schema) ----
        result.add_output(qgz_path)

        result.log(
            f"boundary={'ok' if self._boundary_ok else 'missing'}, buffers={self._n_buffers}, "
            f"rasters audited={len(self._raster_audits)}, master layers={len(self._master_layers)}, "
            f"qgz layers={n_qgz_layers}, handoff outputs={len(self._handoff_paths)}, "
            f"coverage={self._coverage_counts}"
        )
        return result

    # ------------------------------------------------------------------ #

    def _working_copy_path(self, ctx: RunContext, rec: InputRecord) -> Path:
        """Phase 00 materialises working copies under the control archive by group."""
        return ctx.phase_dir("00") / rec.evidence_group / rec.filename

    def _import_boundary_and_buffers(
        self,
        ctx: RunContext,
        boundary_src: Path,
        gpkg_dir: Path,
        validation_dir: Path,
        master_path: Path,
        result: PhaseResult,
    ) -> None:
        cfg = ctx.config
        epsg = cfg.target_epsg
        boundary_rec = ctx.record_by_no(cfg.boundary.input_no)
        sidecars = tuple(
            boundary_src.parent / item.filename
            for item in ctx.register
            if item.is_sidecar and item.parent_file == boundary_rec.filename
        )
        source_phase_root = ctx.phase_dir("00")
        source_artifact_before = boundary_validation.capture_bound_file_identity(
            source_phase_root, boundary_src
        )
        source_sidecars_before = tuple(
            sorted(
                (
                    boundary_validation.capture_bound_file_identity(source_phase_root, path)
                    for path in sidecars
                ),
                key=lambda item: item.path,
            )
        )
        boundary_source_epsg = cfg.boundary.source_epsg or cfg.crs.source_geographic_epsg
        read_result = vector_io.read_boundary_with_provenance(
            boundary_src, assume_epsg=boundary_source_epsg
        )
        gdf, polygonized = _polygonal_boundary(read_result.gdf)
        read_result = vector_io.BoundaryReadResult(
            gdf=gdf,
            container_format=read_result.container_format,
            selected_member=read_result.selected_member,
            source_epsg=read_result.source_epsg,
            crs_evidence=read_result.crs_evidence,
        )
        self._boundary_epsg = gdf.crs.to_epsg() if gdf.crs else None
        gdf32 = crs_mod.reproject_gdf(gdf, epsg)
        # Drop source (KML) attribute columns - they collide case-insensitively with
        # our schema fields in GeoPackage - and keep only geometry + our attributes.
        geom_col = gdf32.geometry.name
        gdf32 = gdf32[[geom_col]].copy()
        if geom_col != "geometry":
            gdf32 = gdf32.rename_geometry("geometry")
        import geopandas as gpd
        from shapely.geometry import MultiPolygon, Polygon

        promoted = [
            MultiPolygon([geometry]) if isinstance(geometry, Polygon) else geometry
            for geometry in gdf32.geometry
        ]
        gdf32 = gdf32.set_geometry(gpd.GeoSeries(promoted, index=gdf32.index, crs=gdf32.crs))  # ty: ignore[no-matching-overload]
        gdf32["name"] = cfg.project.license_code
        gdf32["source_input"] = f"#{ctx.config.boundary.input_no} {boundary_src.name}"

        boundary_name = naming.data_name(
            cfg.data_prefix,
            f"{cfg.project.license_code}_LicenseBoundary",
            crs_or_param=naming.epsg_tag(epsg),
            version=1,
            ext="gpkg",
        )
        boundary_path = gpkg_dir / boundary_name

        # populate the master gpkg's (empty) license_boundary layer first, preserving
        # others - the master layer keeps the slim config schema (name/source_input),
        # while the standalone deliverable below carries the full 1B.3 provenance.
        vector_io.write_layer(gdf32, master_path, layer="license_boundary", mode="a")

        def _stamp_provenance(gdf, action: str, output_filename: str):
            """Attach the source-traceability fields the methodology (1A.3/1B.3) requires
            on every output layer."""
            gdf["source_raw_input_no"] = str(cfg.boundary.input_no)
            gdf["source_raw_filename"] = boundary_src.name
            gdf["processing_phase"] = self.id
            gdf["processing_software"] = "mining_pipeline pipeline (geopandas/pyproj)"
            gdf["processing_action"] = action
            gdf["output_filename"] = output_filename
            gdf["qaqc_status"] = "Checked"
            gdf["validation_status"] = "Historical only"
            gdf["limitation"] = (
                "Administrative licence boundary context layer - not mineral evidence."
            )
            return gdf

        processing_action = (
            "Closed boundary linework polygonization + " if polygonized else ""
        ) + f"reproject to EPSG:{epsg}"
        gdf32 = _stamp_provenance(gdf32, processing_action, boundary_name)
        vector_io.write_layer(gdf32, boundary_path, layer="license_boundary")
        result.add_output(boundary_path)

        # buffers
        buffers_gdf = vector_io.buffer_rings(gdf32, cfg.boundary.buffers_m, epsg)
        self._n_buffers = len(buffers_gdf)
        xmin, ymin, xmax, ymax = (float(value) for value in buffers_gdf.total_bounds)
        self._project_extent = qgis_project.QgzExtent(xmin, ymin, xmax, ymax)
        buffer_name = naming.data_name(
            cfg.data_prefix,
            "Project",
            crs_or_param=f"{naming.buffer_param(cfg.boundary.buffers_m)}_{naming.epsg_tag(epsg)}",
            version=None,
            ext="gpkg",
        )
        buffer_path = gpkg_dir / buffer_name
        buffers_gdf = _stamp_provenance(
            buffers_gdf, "Multi-ring buffer off the licence boundary", buffer_name
        )
        vector_io.write_layer(buffers_gdf, buffer_path, layer="project_buffers")
        result.add_output(buffer_path)

        manifest_path = cfg.manifest_path
        if manifest_path is None:
            raise boundary_validation.BoundaryValidationError(
                "boundary validation requires the registered raw manifest"
            )
        manifest_entry = load_manifest(manifest_path).get(boundary_src.name)
        if manifest_entry is None or not manifest_entry.drive_file_id:
            raise boundary_validation.BoundaryValidationError(
                "boundary validation requires the registered external source identity"
            )
        record = boundary_validation.create_boundary_validation_record(
            processing_run_id=ctx.run_id,
            source_run_id=ctx.source_run_id_for("00"),
            source=boundary_validation.RegisteredBoundarySource(
                input_no=boundary_rec.no,
                evidence_group=boundary_rec.evidence_group,
                filename=boundary_rec.filename,
                external_file_id=manifest_entry.drive_file_id,
                registered_external_size_bytes=manifest_entry.size_bytes,
            ),
            source_phase_root=source_phase_root,
            source_artifact=boundary_src,
            source_artifact_before=source_artifact_before,
            source_sidecars=sidecars,
            source_sidecars_before=source_sidecars_before,
            phase_root=ctx.phase_dir(self.id),
            boundary_derivative=boundary_path,
            buffer_derivative=buffer_path,
            read_result=read_result,
            derivative_gdf=gdf32,
            buffers_gdf=buffers_gdf,
            configured_source_epsg=boundary_source_epsg,
            target_epsg=epsg,
            requested_buffer_distances_metres=tuple(sorted(cfg.boundary.buffers_m)),
        )
        validation_path = (
            validation_dir / f"{cfg.register_prefix}_Licence_Boundary_Validation_Record.json"
        )
        boundary_validation.write_boundary_validation_record(record, validation_path)
        boundary_validation.verify_boundary_validation_files(
            record,
            source_phase_root=source_phase_root,
            phase_root=ctx.phase_dir(self.id),
        )
        result.add_output(validation_path)
        self._boundary_path = boundary_path
        self._buffer_path = buffer_path
        self._boundary_validation = record
        self._boundary_validation_path = validation_path
        self._boundary_ok = record.deterministic_status == "complete"

    def _write_master_project(self, ctx: RunContext, qgz_path: Path, master_path: Path) -> int:
        """Write the layered Master QGIS project (methodology §01: the master project
        opens with its layers, not as an empty scaffold).

        Layer tree, top to bottom: the boundary + buffer deliverables (when the real
        run produced them), then every master-schema layer. Datasources are relative
        to the .qgz so the output tree stays portable. Returns the layer count.
        """
        import os

        cfg = ctx.config

        def rel(target: Path) -> str:
            return Path(os.path.relpath(target, qgz_path.parent)).as_posix()

        layers: list[qgis_project.QgzLayer] = []
        if self._boundary_path is not None:
            layers.append(
                qgis_project.QgzLayer(
                    name=f"License Boundary ({cfg.project.license_code})",
                    source=f"{rel(self._boundary_path)}|layername=license_boundary",
                    geometry="MultiPolygon",
                    symbol=qgis_project.polygon_outline("227,26,28,255", 0.8),
                    group="00_PROJECT_CONTROL",
                )
            )
        if self._buffer_path is not None:
            layers.append(
                qgis_project.QgzLayer(
                    name="Project Buffers (500 m - 25 km)",
                    source=f"{rel(self._buffer_path)}|layername=project_buffers",
                    geometry="MultiPolygon",
                    symbol=qgis_project.polygon_outline("120,120,120,255", 0.4, dash=True),
                    group="00_PROJECT_CONTROL",
                )
            )
        layers.extend(self._reference_layers(ctx, rel))
        master_rel = rel(master_path)
        for layer in cfg.master_gpkg_layers:
            layers.append(
                qgis_project.QgzLayer(
                    name=layer.name,
                    source=f"{master_rel}|layername={layer.name}",
                    geometry=layer.geometry,
                    # the master license_boundary duplicates the styled deliverable on
                    # top - keep it in the project but unchecked to avoid double-draw
                    visible=not (layer.name == "license_boundary" and self._boundary_path),
                    group="20_MASTER_SCHEMA",
                )
            )
        # No 3D view here yet: a terrain scene needs a DEM layer in the project, and the only
        # DEM available to Phase 01 is a raw working copy that cannot be part of a published
        # project. Regional 3D becomes possible once Phase 01 emits a terrain derivative of its
        # own; structural 3D stays with Phase 05, which has the drone point clouds.
        qgis_project.write_layered_qgz(
            qgz_path,
            epsg=cfg.target_epsg,
            title=f"{cfg.project.name} Master",
            layers=layers,
            initial_extent=self._project_extent,
        )
        return len(layers)

    def _reference_layers(self, ctx: RunContext, rel) -> list[qgis_project.QgzLayer]:
        """Terrain, georeferenced maps and the coverage/quality indexes, in reading order.

        The point of Phase 01's project is that a geologist opens it and immediately sees what
        evidence exists, where, at what scale and how far it can be trusted. That needs the
        actual maps and their footprints in the tree, not thirteen empty schema layers.
        """

        epsg = ctx.config.target_epsg
        pdir = ctx.phase_dir(self.id)
        found: list[qgis_project.QgzLayer] = []

        # The regional DEM and the six georeferenced legacy maps are deliberately NOT layered
        # in here. Every datasource in a delivered project must have a curated copy, and those
        # rasters are a raw working copy and protected snapshot assets respectively - neither is
        # a Phase 01 output. Referencing them makes the project unpublishable, and copying 2.3 GB
        # of source imagery into every run is not a decision this phase should take on its own.
        # What ships instead is where each of them covers: georeferenced_map_index below carries
        # every map's footprint, source scale, native CRS and CRS-conflict flag.

        coverage_gpkg = (
            pdir
            / "02_Metadata_Check"
            / ctx.data_name("Coverage_Index", crs_or_param=f"EPSG{epsg}", ext="gpkg")
        )
        if coverage_gpkg.is_file():
            for layer, colour in (
                ("dem_extent_index", "80,140,80,255"),
                ("satellite_scene_index", "80,110,200,255"),
            ):
                found.append(
                    qgis_project.QgzLayer(
                        name=layer,
                        source=f"{rel(coverage_gpkg)}|layername={layer}",
                        geometry="Polygon",
                        symbol=qgis_project.polygon_outline(colour, 0.4),
                        visible=False,
                        group="40_COVERAGE_INDEX",
                    )
                )
        map_gpkg = (
            pdir
            / "04_Raster_Scan_Georeference_QAQC"
            / ctx.data_name("Georeferenced_Source_Maps", crs_or_param=f"EPSG{epsg}", ext="gpkg")
        )
        if map_gpkg.is_file():
            found.append(
                qgis_project.QgzLayer(
                    name="georeferenced_map_index",
                    source=f"{rel(map_gpkg)}|layername=georeferenced_map_index",
                    geometry="Polygon",
                    symbol=qgis_project.polygon_outline("200,120,40,255", 0.5),
                    group="40_COVERAGE_INDEX",
                )
            )
        quality_gpkg = (
            pdir
            / "07_Data_Confidence_Ranking"
            / ctx.data_name("Data_Quality_Index", crs_or_param=f"EPSG{epsg}", ext="gpkg")
        )
        if quality_gpkg.is_file():
            for layer, colour in (
                ("data_confidence_index", "60,160,60,255"),
                ("data_gap_index", "200,60,60,255"),
            ):
                found.append(
                    qgis_project.QgzLayer(
                        name=layer,
                        source=f"{rel(quality_gpkg)}|layername={layer}",
                        geometry="Polygon",
                        symbol=qgis_project.polygon_outline(colour, 0.4),
                        visible=False,
                        group="50_DATA_QUALITY",
                    )
                )
        return found

    # ---- spatial coverage and quality --------------------------------- #

    def _georeferenced_source_entries(self, ctx: RunContext) -> list[coverage.CoverageEntry]:
        """The human-georeferenced legacy map scans, as coverage entries.

        Rectifying a scan is a human QGIS Georeferencer operation - no phase does it, and none
        can. What Phase 01 owns is the result: registering each georeferenced map, recording the
        scale and CRS it carries, and publishing where on the ground it actually covers.
        """

        # Paths may be relative to the protected snapshot root that holds imported source assets,
        # so resolve them there first and fall back to a suffix search -
        # matching on the declared relative path rather than the bare filename, so a same-named
        # file elsewhere in the workspace cannot be mistaken for the registered source.
        project_root = ctx.config.project_root
        entries: list[coverage.CoverageEntry] = []
        for source in ctx.config.georeferenced_maps:
            declared = Path(source.path)
            found = None
            if declared.is_absolute() and declared.is_file():
                found = declared
            elif project_root is not None:
                exact = project_root / "snapshots" / declared
                if exact.is_file():
                    found = exact
                else:
                    suffix = declared.as_posix()
                    found = next(
                        (
                            candidate
                            for candidate in project_root.rglob(declared.name)
                            if candidate.as_posix().endswith(suffix)
                        ),
                        None,
                    )
            if found is None:
                self._missing_georeferenced.append(source.source_id)
                continue
            entries.append(
                coverage.CoverageEntry(
                    dataset_id=source.source_id,
                    category="georeferenced-map",
                    path=found,
                    source_scale=(
                        f"1:{source.source_scale:,}"
                        if source.source_scale is not None
                        else _scale_from_source_id(source.source_id)
                    ),
                    confidence="Needs verification",
                    note="Human-georeferenced legacy map scan; authority follows its source scale.",
                )
            )
        return entries

    def _raw_raster_entries(
        self, ctx: RunContext, *, groups: set[str], category: str
    ) -> list[coverage.CoverageEntry]:
        """Coverage entries for the registered raw rasters of one evidence-group set."""

        entries: list[coverage.CoverageEntry] = []
        for rec in sorted(ctx.register, key=lambda r: r.no):
            if rec.file_type != "raster" or rec.evidence_group not in groups or rec.is_sidecar:
                continue
            working_copy = self._working_copy_path(ctx, rec)
            if not working_copy.exists():
                continue
            entries.append(
                coverage.CoverageEntry(
                    dataset_id=f"input-{rec.no:02d}",
                    category=category,
                    path=working_copy,
                    confidence=_seed_confidence(rec),
                    note=_limitation_note(rec),
                )
            )
        return entries

    def _write_coverage_indexes(self, ctx: RunContext, pdir: Path, result: PhaseResult) -> None:
        """Publish what each dataset covers on the ground, not just that it exists.

        A file inventory answers "do we have terrain data". Only a footprint answers "does it
        reach the licence", which is the question that decides whether a later phase can run.
        """

        epsg = ctx.config.target_epsg
        path = (
            pdir
            / "02_Metadata_Check"
            / ctx.data_name("Coverage_Index", crs_or_param=f"EPSG{epsg}", ext="gpkg")
        )
        plan = (
            (
                "dem_extent_index",
                self._raw_raster_entries(ctx, groups={"02_DEM_ALOS_ASTERGDEM"}, category="dem"),
            ),
            (
                "satellite_scene_index",
                self._raw_raster_entries(
                    ctx,
                    groups={"03_KOMPSAT2_MSC_L1G", "07_Basemap_Sentinel2_ASTER"},
                    category="satellite-scene",
                ),
            ),
        )
        first = True
        for layer, entries in plan:
            frame = coverage.coverage_index(entries, target_epsg=epsg)
            vector_io.write_layer(frame, path, layer=layer, mode="w" if first else "a")
            first = False
            self._coverage_counts[layer] = len(frame)
        result.add_output(path)

    def _write_georeferenced_map_index(
        self, ctx: RunContext, pdir: Path, result: PhaseResult
    ) -> None:
        """Emit the georeferenced legacy maps as a Phase 01 deliverable."""

        epsg = ctx.config.target_epsg
        entries = self._georeferenced_source_entries(ctx)
        frame = coverage.coverage_index(entries, target_epsg=epsg)
        self._coverage_counts["georeferenced_map_index"] = len(frame)
        readable = {str(row["filename"]) for row in frame.to_dict("records")}
        self._georeferenced_maps = [
            (entry.dataset_id, entry.path) for entry in entries if entry.path.name in readable
        ]
        # A map whose declared CRS disagrees with the project CRS cannot be trusted to place
        # features correctly, so it is recorded rather than quietly drawn over the licence.
        self._georeference_crs_conflicts = [
            str(row["dataset_id"])
            for row in frame.to_dict("records")
            if not row["declared_crs_matches_target"]
        ]
        path = (
            pdir
            / "04_Raster_Scan_Georeference_QAQC"
            / ctx.data_name("Georeferenced_Source_Maps", crs_or_param=f"EPSG{epsg}", ext="gpkg")
        )
        vector_io.write_layer(frame, path, layer="georeferenced_map_index")
        result.add_output(path)

    def _write_quality_indexes(
        self, ctx: RunContext, pdir: Path, result: PhaseResult, *, gap_rows: list
    ) -> None:
        """Data confidence and data gaps as map layers, not only spreadsheet rows.

        A geologist comparing a fault from a 1:500,000 scan with one from the 1:50,000 sheet
        needs to see that difference on the map. Only datasets with a real footprint appear
        here - a report or a spreadsheet has no location, and inventing one for it would be
        worse than leaving it in the register where it already is.
        """

        import geopandas as gpd

        epsg = ctx.config.target_epsg
        confidence_by_no: dict[int, dict[str, object]] = {}
        for row in self._confidence_rows(ctx):
            number = row.get("no")
            if isinstance(number, int):
                confidence_by_no[number] = row
        gaps_by_no: dict[int, list] = {}
        for row in gap_rows:
            number = row.get("no")
            if isinstance(number, int):
                gaps_by_no.setdefault(number, []).append(row)

        entries = self._raw_raster_entries(
            ctx,
            groups={rec.evidence_group for rec in ctx.register},
            category="registered-raster",
        )
        confidence_rows: list[dict[str, object]] = []
        gap_geoms: list[dict[str, object]] = []
        for entry in entries:
            footprint = coverage.raster_coverage(entry, target_epsg=epsg)
            if footprint is None:
                continue
            number = int(entry.dataset_id.split("-")[1])
            meta = confidence_by_no.get(number, {})
            confidence_rows.append(
                {
                    "no": number,
                    "filename": footprint["filename"],
                    "evidence_group": meta.get("evidence_group", ""),
                    "data_confidence": meta.get("data_confidence", ""),
                    "evidence_role": meta.get("evidence_role", ""),
                    "native_epsg": footprint["native_epsg"],
                    "limitation_note": meta.get("limitation_note", ""),
                    "geometry": footprint["geometry"],
                }
            )
            for gap in gaps_by_no.get(number, []):
                gap_geoms.append(
                    {
                        "gap_id": gap.get("gap_id", ""),
                        "no": number,
                        "filename": footprint["filename"],
                        "gap_type": gap.get("gap_type", ""),
                        "severity": gap.get("severity", ""),
                        "recommended_action": gap.get("recommended_action", ""),
                        "geometry": footprint["geometry"],
                    }
                )

        path = (
            pdir
            / "07_Data_Confidence_Ranking"
            / ctx.data_name("Data_Quality_Index", crs_or_param=f"EPSG{epsg}", ext="gpkg")
        )
        layers = (
            (
                "data_confidence_index",
                confidence_rows,
                [
                    "no",
                    "filename",
                    "evidence_group",
                    "data_confidence",
                    "evidence_role",
                    "native_epsg",
                    "limitation_note",
                    "geometry",
                ],
            ),
            (
                "data_gap_index",
                gap_geoms,
                [
                    "gap_id",
                    "no",
                    "filename",
                    "gap_type",
                    "severity",
                    "recommended_action",
                    "geometry",
                ],
            ),
        )
        first = True
        for layer, rows, columns in layers:
            frame = (
                gpd.GeoDataFrame(rows, geometry="geometry", crs=f"EPSG:{epsg}")  # ty: ignore[no-matching-overload]
                if rows
                else gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                    {name: [] for name in columns}, geometry="geometry", crs=f"EPSG:{epsg}"
                )
            )
            vector_io.write_layer(
                frame.reindex(columns=columns),
                path,
                layer=layer,
                mode="w" if first else "a",
            )
            first = False
            self._coverage_counts[layer] = len(frame)
        result.add_output(path)

    def _audit_rasters(self, ctx: RunContext) -> list[dict[str, object]]:
        rows: list[dict[str, object]] = []
        target = ctx.config.target_epsg
        for rec in sorted(ctx.register, key=lambda r: r.no):
            if rec.file_type != "raster":
                continue
            wc = self._working_copy_path(ctx, rec)
            if not wc.exists():
                continue
            audit = crs_mod.audit_raster(wc, target_epsg=target)
            self._raster_audits.append(audit)
            findings = _raster_audit_findings(audit)
            reader_gap = crs_mod.is_nonblocking_reader_gap(
                audit, suffix=wc.suffix, processing_role=rec.processing_role
            )
            if reader_gap:
                self._raster_reader_gaps.add(audit.path)
            rows.append(
                {
                    "no": rec.no,
                    "filename": rec.filename,
                    "readable": audit.readable,
                    "native_epsg": audit.epsg if audit.epsg is not None else "",
                    "target_epsg": target,
                    "needs_reproject": audit.needs_reproject
                    if audit.needs_reproject is not None
                    else "",
                    "width": audit.width if audit.width is not None else "",
                    "height": audit.height if audit.height is not None else "",
                    "band_count": audit.band_count if audit.band_count is not None else "",
                    "dtype": audit.dtype or "",
                    "nodata": audit.nodata if audit.nodata is not None else "",
                    "res_x": audit.res_x if audit.res_x is not None else "",
                    "res_y": audit.res_y if audit.res_y is not None else "",
                    "extent": ", ".join(f"{v:.4f}" for v in audit.bounds) if audit.bounds else "",
                    "pixel_aligned": audit.pixel_aligned if audit.pixel_aligned is not None else "",
                    "sidecar_status": self._sidecar_status(ctx, rec, wc),
                    "decision": "Review" if reader_gap else "Fail" if findings else "Pass",
                    "note": (
                        "ECW reader is unavailable in this GDAL build; source bytes and sidecars "
                        "are archived, but structural/raster QA requires an ECW-capable reader."
                        if reader_gap
                        else "; ".join(findings)
                    ),
                }
            )
        return rows

    def _sidecar_status(self, ctx: RunContext, rec: InputRecord, wc: Path) -> str:
        """Register-driven sidecar availability beside the working copy (methodology
        Phase-1 step: 'sidecar availability-г шалгана')."""
        expected = [
            r.filename for r in ctx.register if r.is_sidecar and r.parent_file == rec.filename
        ]
        if not expected:
            return "n/a (no registered sidecars)"
        missing = [name for name in expected if not (wc.parent / name).exists()]
        if missing:
            return f"{len(expected) - len(missing)}/{len(expected)} present; missing: {', '.join(missing)}"
        return f"{len(expected)}/{len(expected)} present"

    def _confidence_rows(self, ctx: RunContext) -> list[dict[str, object]]:
        rows: list[dict[str, object]] = []
        for rec in sorted(ctx.register, key=lambda r: r.no):
            rows.append(
                {
                    "no": rec.no,
                    "evidence_group": rec.evidence_group,
                    "filename": rec.filename,
                    "primary_phase": rec.primary_phase,
                    "data_confidence": _seed_confidence(rec),
                    "evidence_role": _evidence_role(rec),
                    "limitation_note": _limitation_note(rec),
                    "reviewer": "",
                    "date": "",
                }
            )
        return rows

    def _write_handoff_outputs(
        self,
        ctx: RunContext,
        *,
        inventory_path: Path,
        gap_path: Path,
        index_map_path: Path,
        summary_path: Path,
        phase2_ready_path: Path,
        qgis_layer_count: int,
    ) -> None:
        """Write the methodology-required Phase 1 inventory and handoff artifacts."""
        gap_rows = self._data_gap_rows(ctx)
        registers.write_inventory_xlsx(self._phase1_inventory_rows(ctx), inventory_path)
        registers.write_table_xlsx(
            gap_rows,
            _DATA_GAP_COLUMNS,
            gap_path,
            sheet_title="Data Gaps",
            widths=[14, 5, 28, 44, 24, 14, 52, 16, 14],
        )
        registers.write_table_xlsx(
            self._phase2_ready_rows(ctx),
            _PHASE2_READY_COLUMNS,
            phase2_ready_path,
            sheet_title="Phase 2 Ready",
            widths=[5, 28, 44, 12, 40, 18, 18, 44],
        )
        _write_index_map(
            index_map_path,
            ctx,
            boundary_path=self._boundary_path,
            buffer_path=self._buffer_path,
        )
        _write_desktop_summary(
            summary_path,
            ctx,
            data_gaps=len(gap_rows),
            working_copies=sum(
                raw_guard.is_registered_dataset(self._working_copy_path(ctx, rec))
                for rec in ctx.register
            ),
            raster_audits=len(self._raster_audits),
            master_layers=len(self._master_layers),
            qgis_layers=qgis_layer_count,
            boundary_ready=self._boundary_ok,
            buffer_count=self._n_buffers,
        )
        self._handoff_paths = [
            inventory_path,
            gap_path,
            index_map_path,
            summary_path,
            phase2_ready_path,
        ]

    def _phase1_inventory_rows(self, ctx: RunContext) -> list[dict[str, object]]:
        rows: list[dict[str, object]] = []
        for rec in sorted(ctx.register, key=lambda r: r.no):
            wc = self._working_copy_path(ctx, rec)
            exists = wc.exists()
            rows.append(
                {
                    "no": rec.no,
                    "evidence_group": rec.evidence_group,
                    "primary_phase": rec.primary_phase,
                    "original_filename": rec.filename,
                    "standardized_filename": rec.filename,
                    "file_type": rec.file_type,
                    "is_sidecar": rec.is_sidecar,
                    "parent_file": rec.parent_file,
                    "raw_path": "",
                    "working_copy_path": str(wc),
                    "file_size_mb": round(raw_guard.dataset_size_bytes(wc) / (1024 * 1024), 4)
                    if exists and raw_guard.is_registered_dataset(wc)
                    else "",
                    "checksum_sha256": "",
                    "read_status": "dry-run not checked" if ctx.dry_run else "working copy checked",
                    "open_status": "Not checked (dry-run)"
                    if ctx.dry_run
                    else ("Present" if exists else "Missing"),
                    "processing_copy_status": "Not materialized (dry-run)"
                    if ctx.dry_run
                    else ("Available" if exists else "Missing"),
                    "scan_quality": "",
                    "has_coordinate_grid": "",
                    "georef_required": _georef_required(rec),
                    "georef_status": "Not started" if _georef_required(rec) == "Yes" else "N/A",
                    "vectorization_status": "Not started" if _needs_vectorization(rec) else "N/A",
                    "handover_status": "Use with caution"
                    if _requires_manual_review(rec)
                    else "Ready",
                    "source_note": "",
                    "owner": "",
                    "methodology_action": rec.methodology_action,
                }
            )
        return rows

    def _data_gap_rows(self, ctx: RunContext) -> list[dict[str, object]]:
        rows: list[dict[str, object]] = []
        gap_no = 1
        for rec in sorted(ctx.register, key=lambda r: r.no):
            wc = self._working_copy_path(ctx, rec)
            if not ctx.dry_run and not wc.exists():
                rows.append(
                    _gap_row(
                        gap_no,
                        rec,
                        "Missing working copy",
                        "High",
                        "Run Phase 00 and reconcile raw archive/register before Phase 1 closeout.",
                    )
                )
                gap_no += 1
                continue
            if ctx.dry_run:
                rows.append(
                    _gap_row(
                        gap_no,
                        rec,
                        "Dry-run placeholder",
                        "Medium",
                        "Populate raw archive, run Phase 00, then run Phase 01 for real QA/QC.",
                    )
                )
                gap_no += 1
                continue
            if rec.is_sidecar:
                rows.append(
                    _gap_row(
                        gap_no,
                        rec,
                        "Sidecar bundle verification",
                        "Medium",
                        "Confirm sidecar remains paired with parent raster/image in Phase 2.",
                    )
                )
                gap_no += 1
            elif _requires_manual_review(rec):
                rows.append(
                    _gap_row(
                        gap_no,
                        rec,
                        "Manual georeference/source review",
                        "Medium",
                        "Record GCP/residual/source confidence before using as decision evidence.",
                    )
                )
                gap_no += 1
            elif rec.file_type == "hdf":
                rows.append(
                    _gap_row(
                        gap_no,
                        rec,
                        "ASTER HDF compatibility",
                        "Medium",
                        "Confirm ASTER HDF opens in the selected SNAP/ILWIS/QGIS workflow.",
                    )
                )
                gap_no += 1
        return rows

    def _phase2_ready_rows(self, ctx: RunContext) -> list[dict[str, object]]:
        rows: list[dict[str, object]] = []
        for rec in sorted(ctx.records_by_numbers(_PHASE2_INPUT_NUMBERS), key=lambda r: r.no):
            wc = self._working_copy_path(ctx, rec)
            exists = wc.exists()
            rows.append(
                {
                    "no": rec.no,
                    "evidence_group": rec.evidence_group,
                    "filename": rec.filename,
                    "file_type": rec.file_type,
                    "working_copy_path": str(wc),
                    "phase1_status": "Dry-run placeholder"
                    if ctx.dry_run
                    else ("Available" if exists else "Missing"),
                    "ready_for_phase2": "Pending raw sync"
                    if ctx.dry_run
                    else ("Yes" if exists else "No"),
                    "limitation_note": _limitation_note(rec),
                }
            )
        return rows

    # ------------------------------------------------------------------ #

    def qaqc(self, ctx: RunContext) -> QAQCReport:
        report = new_report(self.id, self.name)
        if ctx.dry_run:
            report.add(
                "Master GPKG schema created",
                RECORDED_ACCEPTANCE,
                decision=Decision.PASS if self._master_layers else Decision.FAIL,
                note=f"{len(self._master_layers)} layers created (dry-run).",
            )
            report.add(
                "EPSG:32647 project CRS",
                RECORDED_ACCEPTANCE,
                decision=Decision.PASS,
                note="QGIS project written with project CRS EPSG:32647.",
            )
            report.add(
                "Phase 1 handoff scaffold emitted",
                RECORDED_ACCEPTANCE,
                decision=Decision.PASS if len(self._handoff_paths) == 5 else Decision.FAIL,
                note=(
                    f"{len(self._handoff_paths)} dry-run handoff artifact(s) written; "
                    "the index-map layout is explicitly marked as dry-run and contains no "
                    "source geometry."
                ),
            )
            return report

        expected = {layer.name for layer in ctx.config.master_gpkg_layers}
        layers_ok = expected.issubset(set(self._master_layers))
        validation = self._boundary_validation
        failed_raster_audits = [
            item
            for item in self._raster_audits
            if _raster_audit_findings(item) and item.path not in self._raster_reader_gaps
        ]
        boundary_validation_complete = self._boundary_ok and validation is not None
        if boundary_validation_complete and validation is not None:
            try:
                boundary_validation.verify_boundary_validation_files(
                    validation,
                    source_phase_root=ctx.phase_dir("00"),
                    phase_root=ctx.phase_dir(self.id),
                )
            except boundary_validation.BoundaryValidationError:
                boundary_validation_complete = False
        report.add(
            "EPSG:32647 project CRS",
            RECORDED_ACCEPTANCE,
            decision=Decision.PASS,
            note=f"Project CRS = {ctx.config.crs.target_name}, {ctx.config.crs.target_authority}.",
        )
        report.add(
            "Licence boundary deterministic validation complete",
            RECORDED_ACCEPTANCE,
            decision=Decision.PASS if boundary_validation_complete else Decision.FAIL,
            note=(
                f"Exact source and derivative bytes measured; native EPSG "
                f"{self._boundary_epsg}; {self._n_buffers} buffers; validation ID "
                f"{validation.validation_id}. No human acceptance is claimed."
            )
            if boundary_validation_complete and validation is not None
            else "Boundary working copy missing or deterministic validation failed.",
        )
        report.add(
            "Licence boundary qualified acceptance recorded",
            RECORDED_ACCEPTANCE,
            decision=Decision.PENDING,
            note=(
                "Qualified acceptance requires separately resolved records from a "
                "geospatial data custodian and a qualified geospatial reviewer."
            ),
        )
        report.add(
            "Raster CRS/resolution/extent/nodata/band count checked",
            RECORDED_ACCEPTANCE,
            decision=(
                Decision.PASS
                if self._raster_audits and not failed_raster_audits and not self._raster_reader_gaps
                else Decision.PENDING
                if self._raster_audits and not failed_raster_audits
                else Decision.FAIL
                if self._raster_audits
                else Decision.PENDING
            ),
            note=(
                f"{len(self._raster_audits)} raster(s) audited; "
                f"{sum(not item.readable for item in self._raster_audits)} unreadable; "
                f"{len(self._raster_reader_gaps)} require an optional ECW reader; "
                f"{sum(item.readable and not item.crs for item in self._raster_audits)} CRS-less; "
                f"{sum(item.readable and item.pixel_aligned is False for item in self._raster_audits)} rotated/sheared."
            ),
        )
        report.add(
            "Scan georeference residual and confidence logged",
            RECORDED_ACCEPTANCE,
            decision=Decision.PENDING,
            note=(
                "Phase 1 emits the QA/QC scaffold; final geology-scan georeferencing is a "
                "Phase 3 human sub-workflow and requires operator GCP/residual evidence."
            ),
        )
        report.add(
            "Master GPKG schema created",
            RECORDED_ACCEPTANCE,
            decision=Decision.PASS if layers_ok else Decision.FAIL,
            note=f"{len(self._master_layers)}/{len(expected)} expected layers present.",
        )
        report.add(
            "Phase 1 handoff scaffold emitted",
            RECORDED_ACCEPTANCE,
            decision=Decision.PASS if len(self._handoff_paths) == 5 else Decision.FAIL,
            note=(
                f"{len(self._handoff_paths)} handoff artifact(s) written; the index map was "
                f"rendered from the exact Phase 01 boundary and {self._n_buffers} project buffers."
            ),
        )
        return report


# --------------------------------------------------------------------------- #
# module-level helpers
# --------------------------------------------------------------------------- #


#: Map scale each configured legacy source was compiled at. A fault traced from a 1:500,000
#: sheet carries nowhere near the positional authority of one from the 1:50,000 sheet, and the
#: coverage layer has to say which it is.
_SOURCE_SCALES: dict[str, str] = {
    "regional-geology-1987-200k": "1:200,000",
    "detailed-geology-2013-50k": "1:50,000",
    "regional-metallogeny-2020-500k": "1:500,000",
    "mineral-distribution-2013-100k": "1:100,000",
    "prospectivity-2013-50k": "1:50,000",
    "source-materials-2013-50k": "1:50,000",
}


def _scale_from_source_id(source_id: str) -> str:
    return _SOURCE_SCALES.get(source_id, "")


def _raster_audit_findings(audit: crs_mod.RasterAudit) -> tuple[str, ...]:
    findings: list[str] = []
    if not audit.readable:
        findings.append(audit.error or "raster is unreadable")
        return tuple(findings)
    if not audit.crs:
        findings.append("raster has no declared CRS")
    if audit.pixel_aligned is False:
        findings.append("raster grid is rotated or sheared")
    if audit.pixel_aligned is None:
        findings.append("raster grid alignment was not measured")
    return tuple(findings)


_CRS_LOG_COLUMNS = [
    "no",
    "filename",
    "readable",
    "native_epsg",
    "target_epsg",
    "needs_reproject",
    "width",
    "height",
    "band_count",
    "dtype",
    "nodata",
    "res_x",
    "res_y",
    "extent",
    "pixel_aligned",
    "sidecar_status",
    "decision",
    "note",
]

_DATA_GAP_COLUMNS = [
    "gap_id",
    "no",
    "evidence_group",
    "filename",
    "gap_type",
    "severity",
    "recommended_action",
    "owner",
    "status",
]

_PHASE2_READY_COLUMNS = [
    "no",
    "evidence_group",
    "filename",
    "file_type",
    "working_copy_path",
    "phase1_status",
    "ready_for_phase2",
    "limitation_note",
]

_PHASE2_INPUT_NUMBERS = [*range(9, 47), *range(73, 79)]

_SUPPORT_GROUPS = {
    "01_Tectonic_Terrane_KMZ",
    "02_DEM_ALOS_ASTERGDEM",
    "03_KOMPSAT2_MSC_L1G",
    "06_Regional_Metallogenic_L47B",
    "07_Basemap_Sentinel2_ASTER",
}
_DECISION_GROUPS = {
    "04_HeavyMineral_StreamSediment_Field",
    "05_Geology_Mineral_Prospectivity",
}


def _evidence_role(rec: InputRecord) -> str:
    if rec.no == 8:  # license boundary is administrative/decision context
        return "decision"
    if rec.evidence_group in _DECISION_GROUPS:
        return "decision"
    return "support"


def _seed_confidence(rec: InputRecord) -> str:
    if rec.is_sidecar:
        return "Needs verification"
    if rec.file_type in ("image_scan", "browse_image", "thumbnail", "pdf"):
        return "Low"
    return "Medium"


def _limitation_note(rec: InputRecord) -> str:
    if rec.is_sidecar:
        return "Support sidecar; not usable without its parent."
    if rec.file_type in ("image_scan", "browse_image", "thumbnail", "pdf"):
        return "Scanned/non-native; georeference + source check required before use."
    return "Confirm CRS/metadata in audit; native CRS recorded."


def _georef_required(rec: InputRecord) -> str:
    if rec.file_type in ("image_scan", "browse_image", "thumbnail"):
        return "Yes"
    if rec.file_type == "pdf":
        return "Context only"
    return "No"


def _needs_vectorization(rec: InputRecord) -> bool:
    return rec.file_type in ("image_scan", "browse_image", "thumbnail") and rec.primary_phase in {
        "03",
        "08",
    }


def _requires_manual_review(rec: InputRecord) -> bool:
    return rec.file_type in ("image_scan", "browse_image", "thumbnail", "pdf")


def _gap_row(
    gap_no: int,
    rec: InputRecord,
    gap_type: str,
    severity: str,
    recommended_action: str,
) -> dict[str, object]:
    return {
        "gap_id": f"P1-GAP-{gap_no:03d}",
        "no": rec.no,
        "evidence_group": rec.evidence_group,
        "filename": rec.filename,
        "gap_type": gap_type,
        "severity": severity,
        "recommended_action": recommended_action,
        "owner": "",
        "status": "Open",
    }


def _write_desktop_summary(
    path: Path,
    ctx: RunContext,
    *,
    data_gaps: int,
    working_copies: int,
    raster_audits: int,
    master_layers: int,
    qgis_layers: int,
    boundary_ready: bool,
    buffer_count: int,
) -> Path:
    from docx import Document

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = Document()
    doc.core_properties.title = "Buduunkhad Phase 1 Desktop Study Summary"
    doc.core_properties.subject = "Run-derived Phase 1 deterministic setup and limitations"
    doc.add_heading("Buduunkhad Phase 1 Desktop Study Summary", level=1)
    doc.add_paragraph(f"Project: {ctx.config.project.project_code} / {ctx.config.project.name}")
    doc.add_paragraph(f"License: {ctx.config.project.license_code}")
    doc.add_paragraph(
        f"Target CRS: {ctx.config.crs.target_name}, {ctx.config.crs.target_authority}"
    )
    doc.add_paragraph(f"Run ID: {ctx.run_id}")
    if ctx.dry_run:
        doc.add_paragraph(
            "Dry-run planning summary: no raw or Phase 00 working-copy bytes were opened."
        )
    else:
        doc.add_paragraph(
            "This summary reports deterministic measurements from the exact Phase 00 working "
            "copies used by this run. It does not make a geological or mineralization decision."
        )

    doc.add_heading("Measured Phase 1 Status", level=2)
    status_rows = [
        ("Execution", "Dry run" if ctx.dry_run else "Real run"),
        ("Registered inputs", str(len(ctx.register))),
        ("Working copies available", f"{working_copies}/{len(ctx.register)}"),
        ("Rasters audited", str(raster_audits)),
        (
            "Licence boundary",
            "Deterministically validated; qualified acceptance remains separate"
            if boundary_ready
            else ("Not opened in dry run" if ctx.dry_run else "Unavailable or invalid"),
        ),
        ("Project buffers produced", str(buffer_count)),
        ("Master GeoPackage layers", str(master_layers)),
        ("Portable QGIS project layers", str(qgis_layers)),
        ("Open data-gap records", str(data_gaps)),
    ]
    table = doc.add_table(rows=1, cols=2)
    table.style = "Table Grid"
    table.rows[0].cells[0].text = "Measurement"
    table.rows[0].cells[1].text = "Result"
    for label, value in status_rows:
        cells = table.add_row().cells
        cells[0].text = label
        cells[1].text = value

    doc.add_heading("Produced Handoff", level=2)
    checks = (
        "Master GIS database created with the adopted 13-layer schema; only exact available "
        "evidence is populated.",
        "Portable Master QGIS project created with relative data sources.",
        "Index map rendered from the exact licence boundary and configured project buffers."
        if boundary_ready
        else "Dry-run index-map layout created without source geometry.",
        "CRS/georeference QA/QC, data confidence and data-gap registers created.",
        "Phase 2-ready dataset list created from the registered remote-sensing inputs.",
    )
    for check in checks:
        doc.add_paragraph(check, style="List Bullet")

    doc.add_heading("Limitations", level=2)
    for note in [
        "An empty Master GeoPackage layer is a reserved schema, not evidence that a feature is absent.",
        "Scanned maps require operator georeference review, GCP residual logging and confidence flags.",
        "Remote sensing, DEM, drone/LiDAR and pXRF products are support evidence only.",
        "Final target confidence requires field geology, sampling, laboratory assay and structural control.",
    ]:
        doc.add_paragraph(note, style="List Bullet")
    doc.save(str(path))
    return path


def _write_index_map(
    path: Path,
    ctx: RunContext,
    *,
    boundary_path: Path | None,
    buffer_path: Path | None,
) -> Path:
    if ctx.dry_run:
        return pdf_map.write_map_pdf(
            path,
            title="Phase 1 Master GIS Index Map - Dry Run",
            subtitle=(
                f"{ctx.config.project.project_code} / {ctx.config.project.name} - "
                f"{ctx.config.project.license_code}"
            ),
            crs_label=ctx.config.crs.target_authority,
            run_id=ctx.run_id,
            layers=(),
            notes=(),
            footer="Dry-run planning output only.",
            empty_message=(
                "No source geometry was opened; this file verifies the planned output path only."
            ),
        )
    if boundary_path is None or buffer_path is None:
        raise ValueError("a real Phase 1 index map requires the boundary and buffer derivatives")

    boundary = vector_io.read_layer(boundary_path, "license_boundary")
    buffers = vector_io.read_layer(buffer_path, "project_buffers")
    if boundary.empty or buffers.empty or boundary.crs is None or buffers.crs is None:
        raise ValueError("Phase 1 index-map geometry is empty or lacks a CRS")
    if (
        boundary.crs.to_epsg() != ctx.config.target_epsg
        or buffers.crs.to_epsg() != ctx.config.target_epsg
    ):
        raise ValueError("Phase 1 index-map geometry is not in the configured target CRS")

    boundary_source = ctx.record_by_no(ctx.config.boundary.input_no).filename
    buffer_labels = ", ".join(
        f"{value / 1000:g} km" if value >= 1000 else f"{value:g} m"
        for value in ctx.config.boundary.buffers_m
    )
    return pdf_map.write_map_pdf(
        path,
        title="Phase 1 Master GIS Index Map",
        subtitle=(
            f"{ctx.config.project.project_code} / {ctx.config.project.name} - "
            f"{ctx.config.project.license_code}"
        ),
        crs_label=ctx.config.crs.target_authority,
        run_id=ctx.run_id,
        layers=(
            pdf_map.MapLayer(
                name="Project buffers",
                geometries=tuple(buffers.geometry),
                stroke=(0.45, 0.45, 0.45),
                line_width=0.7,
                dashed=True,
            ),
            pdf_map.MapLayer(
                name="Licence boundary",
                geometries=tuple(boundary.geometry),
                stroke=(0.75, 0.05, 0.05),
                line_width=1.6,
            ),
        ),
        notes=(
            f"Buffers: {buffer_labels}.",
            f"Source: input #{ctx.config.boundary.input_no}, {boundary_source}.",
        ),
        footer="Deterministic project index - administrative context only; not geological evidence.",
    )


PHASE = Phase01DataAudit
