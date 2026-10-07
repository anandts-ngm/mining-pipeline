"""Phase 99 - Final Deliverables (BUILD).

The hand-over phase collects every predecessor's sealed products into the guide's nine folders,
builds an authoritative master GIS/QField package, verifies the products, records full SHA-256
identities, and writes a self-contained ZIP64 archive. Oversized payloads are hard-linked where
possible and otherwise streamed directly into the archive, so storage optimization never removes
the delivered bytes.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from mining_pipeline.core import toolchain
from mining_pipeline.core.qaqc import Decision, QAQCReport, new_report
from mining_pipeline.core.spatial import vrt_mosaic
from mining_pipeline.core.terrain import drone_survey
from mining_pipeline.engine.publication import deliverables
from mining_pipeline.phases.base import Phase, PhaseResult, RequiredProduct, RunContext
from mining_pipeline.products import qgis_project, report_docx


class Phase99DataError(Exception):
    """Phase 99 cannot assemble a package from the bound predecessors."""


#: The guide's nine folders, byte-exact and in order.
_PACKAGE_FOLDERS: tuple[str, ...] = (
    "01_Reports",
    "02_GIS_GPKG_QGIS_QField",
    "03_Remote_Sensing_Products",
    "04_Drone_LiDAR_Orthomosaic_PointCloud",
    "05_Field_Forms_and_pXRF_Registers",
    "06_Assay_and_QAQC_Tables",
    "07_Target_Ranking_and_Decision_Matrix",
    "08_Follow_Up_Work_Plans",
    "09_Final_Report_Package",
)

_PREDECESSORS: tuple[str, ...] = ("01", "02", "03", "04", "05", "06", "07", "08", "09", "10", "11")


class Phase99Deliverables(Phase):
    id = "99"
    name = "Final Deliverables"
    mode = "build"
    consumes_raw_archive = False
    input_numbers: list[int] = []
    software = "File system, checksum utility, QGIS, Excel/Word"
    custom_subfolders = list(_PACKAGE_FOLDERS)
    output_summary = (
        "Nine-folder deliverable package with metadata register, complete file inventory, "
        "naming/CRS/readability verification, SHA256 checksums and archive"
    )
    required_products = (
        RequiredProduct("Metadata register", "*Metadata_Register*.xlsx"),
        RequiredProduct("File inventory", "*File_Inventory*.xlsx"),
        RequiredProduct("Checksum register", "*Checksum_SHA256*.txt"),
        RequiredProduct(
            "Final master GeoPackage", "02_GIS_GPKG_QGIS_QField/Master_GeoPackage/*.gpkg"
        ),
        RequiredProduct("Final master QGIS project", "02_GIS_GPKG_QGIS_QField/QGIS_Project/*.qgz"),
        RequiredProduct(
            "QField continuation package", "02_GIS_GPKG_QGIS_QField/QField_Package/*.qgz"
        ),
        RequiredProduct("Executive summary", "09_Final_Report_Package/*Executive_Summary*.docx"),
        RequiredProduct("Package README", "09_Final_Report_Package/*README*.txt"),
        RequiredProduct(
            "Acceptance checklist", "09_Final_Report_Package/*Acceptance_Checklist*.xlsx"
        ),
        RequiredProduct("Final QA/QC log", "09_Final_Report_Package/*Final_QAQC_Log*.xlsx"),
        RequiredProduct("Final ZIP64 archive", "09_Final_Report_Package/*.zip"),
    )
    non_overridable_qaqc_items = frozenset(
        {
            "CRS consistency",
            "Corrupt file check",
            "QGIS headless geometry validation",
            "Integrity registers written",
            "Final package completeness",
        }
    )
    gate_condition = (
        "Every bound predecessor's final products are collected into the guide's nine folders "
        "or reported missing, every packaged file is inventoried, checksummed and CRS/naming/"
        "readability-verified, oversized binaries remain real delivered bytes, and the package "
        "completeness verdict names every absent phase."
    )

    def __init__(self) -> None:
        self._notes: list[str] = []
        self._collected: list[deliverables.CollectedFile] = []
        self._missing_phases: list[str] = []
        self._duplicates: list[str] = []
        self._naming: list[str] = []
        self._crs_findings: list[str] = []
        self._unreadable: list[str] = []
        self._archive_members = 0
        self._master_layer_count = 0
        self._master_gpkg: Path | None = None
        self._master_qgz: Path | None = None
        self._qgis_available = False
        self._qgis_checks = 0
        self._qgis_invalid = 0
        self._package_root: Path | None = None
        self._unrebased_projects: list[str] = []
        self._externally_linked_projects: list[str] = []
        self._inventory_generated: list[Path] = []
        self._source_aliases: dict[Path, Path] = {}

    # -- run ------------------------------------------------------------------------------

    def run(self, ctx: RunContext) -> PhaseResult:
        result = PhaseResult(self.id, status="dry-run" if ctx.dry_run else "ok")
        root = ctx.phase_dir(self.id)
        if ctx.dry_run:
            self._notes.append("dry run: no predecessor product was opened.")
            result.add_output(self._write_summary_report(ctx, root))
            result.log("dry-run Phase 99 paths and report shape created")
            return result

        phase_dirs: dict[str, Path] = {}
        for phase_id in _PREDECESSORS:
            directory = ctx.optional_phase_dir(phase_id)
            if directory is not None and directory.is_dir():
                phase_dirs[phase_id] = directory
        if not phase_dirs:
            raise Phase99DataError(
                "no predecessor phase is bound to this run: there is nothing to hand over"
            )

        self._package_root = root
        phase_artifacts = {phase_id: ctx.output_artifacts_for(phase_id) for phase_id in phase_dirs}
        from mining_pipeline.phases.delivery_sources import preserved_drone_sources

        self._source_aliases, note = preserved_drone_sources(
            ctx, root, phase_dirs, phase_artifacts, result
        )
        if note:
            self._notes.append(note)
        generated = list(result.outputs)
        self._collected, self._missing_phases, self._duplicates = deliverables.collect(
            phase_dirs, phase_artifacts, root
        )
        if not self._collected:
            raise Phase99DataError(
                "the collection plan admitted no file from the bound predecessors"
            )
        for item in self._collected:
            if item.packaged_path is not None:
                result.add_output(item.packaged_path)
        self._rebase_collected_projects()
        self._verify(ctx)
        generated.extend(self._write_final_gis(ctx, root))
        self._validate_master_with_qgis()
        generated.extend(
            (
                self._write_summary_report(ctx, root),
                self._write_executive_summary(ctx, root),
                self._write_readme(ctx, root),
                self._write_acceptance_checklist(ctx, root),
                deliverables.write_final_qaqc_log(
                    root
                    / "09_Final_Report_Package"
                    / f"{ctx.config.register_prefix}_Final_QAQC_Log_v01.xlsx",
                    target_epsg=ctx.config.target_epsg,
                    qgis_available=self._qgis_available,
                    qgis_checks=self._qgis_checks,
                    qgis_invalid=self._qgis_invalid,
                    naming=self._naming,
                    crs_findings=self._crs_findings,
                    unreadable=self._unreadable,
                    duplicates=self._duplicates,
                    missing_phases=self._missing_phases,
                ),
            )
        )
        for path in generated:
            if path not in result.outputs:
                result.add_output(path)
        metadata = self._write_metadata_register(ctx, root, generated)
        self._inventory_generated = [*generated, metadata]
        inventory = self._write_inventory(ctx, root, self._inventory_generated)
        result.add_output(metadata)
        result.add_output(inventory)
        result.add_output(self._write_checksums(ctx, root))
        archive = self._write_archive(ctx, root)
        if archive is not None:
            result.add_output(archive)
        copied = sum(1 for item in self._collected if item.copied)
        result.log(
            f"packaged {copied} copied file(s), materialized or streamed "
            f"{len(self._collected) - copied} oversize "
            f"file(s), from {len(phase_dirs)} phase(s)"
        )
        return result

    def finalize_after_qaqc(
        self,
        ctx: RunContext,
        report: QAQCReport,
        qaqc_path: Path,
    ) -> None:
        if ctx.dry_run:
            return
        root = ctx.phase_dir(self.id)
        archive = next((root / "09_Final_Report_Package").glob("*.zip"), None)
        expected_members = sum(1 for path in root.rglob("*") if path.is_file() and path != archive)
        integrity = next(
            (item for item in report.items if item.item == "Integrity registers written"),
            None,
        )
        if integrity is not None:
            integrity.note = (
                f"archive holds {expected_members} member(s); every payload carries a full "
                "SHA-256 hash."
            )
            report.write_xlsx(qaqc_path)
        self._write_inventory(ctx, root, [*self._inventory_generated, qaqc_path])
        self._write_checksums(ctx, root)
        self._write_archive(ctx, root)

    def _rebase_collected_projects(self) -> None:
        """Rewrite every packaged QGIS project so its layers resolve from the package.

        Predecessor projects reference their sibling GeoPackages by relative path; a flat copy
        breaks every layer while still opening as a valid ZIP. Datasources whose files were
        packaged are rebased onto the packaged copies; anything not packaged stays linked to
        its sealed original and is reported, because a silently broken project is exactly what
        the final-package check exists to prevent.
        """

        mapping = {
            item.source_path.resolve(): item.packaged_path.resolve()
            for item in self._collected
            if item.packaged_path is not None and item.source_path.suffix.casefold() != ".qgz"
        }
        mapping.update(
            {
                source: mapping[target]
                for source, target in self._source_aliases.items()
                if target in mapping
            }
        )
        for item in self._collected:
            if item.source_path.suffix.casefold() != ".vrt" or item.packaged_path is None:
                continue
            try:
                vrt_mosaic.copy_vrt_rebased(
                    item.source_path,
                    item.packaged_path,
                    copied_sources=mapping,
                    require_mapped_sources=True,
                )
            except (vrt_mosaic.VrtMosaicError, OSError) as exc:
                self._unrebased_projects.append(f"{item.package_name}: {exc}")
        for item in self._collected:
            if item.source_path.suffix.casefold() != ".qgz" or item.packaged_path is None:
                continue
            try:
                qgis_project.copy_qgz_rebased(
                    item.source_path,
                    item.packaged_path,
                    copied_sources=mapping,
                    require_mapped_sources=True,
                )
            except (ValueError, OSError) as exc:
                self._unrebased_projects.append(f"{item.package_name}: {exc}")
                continue
            external = [
                layer["name"]
                for layer in qgis_project.read_qgz_layers(item.packaged_path)
                if not _datasource_resolves_inside(
                    layer["datasource"], item.packaged_path.parent, self._package_root
                )
            ]
            if external:
                self._externally_linked_projects.append(
                    f"{item.package_name}: {len(external)} layer(s) remain linked to the "
                    "sealed run outside the package: " + ", ".join(external[:5])
                )

    # -- verification ---------------------------------------------------------------------

    def _verify(self, ctx: RunContext) -> None:
        self._naming = deliverables.naming_findings([item.name for item in self._collected])
        expected = f"EPSG:{ctx.config.target_epsg}"
        for item in self._collected:
            path = item.packaged_path or item.source_path
            if path is None or path.suffix.casefold() not in deliverables.SPATIAL_SUFFIXES:
                continue
            crs = deliverables.crs_of(path)
            if crs == "not applicable":
                continue
            if crs is None:
                self._crs_findings.append(f"{item.name}: CRS unreadable")
            elif crs != expected:
                self._crs_findings.append(f"{item.name}: {crs} (expected {expected})")
        self._unreadable = deliverables.readability_findings(self._collected)
        # A project that could not be rebased has broken layers however cleanly its ZIP opens.
        self._unreadable.extend(
            f"packaged project not rebased: {finding}" for finding in self._unrebased_projects
        )
        self._unreadable.extend(
            f"packaged project has an external or invalid datasource: {finding}"
            for finding in self._externally_linked_projects
        )
        self._notes.extend(self._externally_linked_projects)
        if self._missing_phases:
            self._notes.append(
                "conditional predecessor products not bound; absence recorded for phase(s) "
                + ", ".join(self._missing_phases)
            )

    # -- products -------------------------------------------------------------------------

    def _write_final_gis(self, ctx: RunContext, root: Path) -> list[Path]:
        import pandas as pd

        gis = root / "02_GIS_GPKG_QGIS_QField"
        master_dir = gis / "Master_GeoPackage"
        project_dir = gis / "QGIS_Project"
        qfield_dir = gis / "QField_Package"
        self._master_gpkg = master_dir / (
            f"{ctx.config.data_prefix}_Final_Exploration_Master_EPSG"
            f"{ctx.config.target_epsg}_v01.gpkg"
        )
        sources = deliverables.write_master_geopackage(
            self._collected,
            self._master_gpkg,
            target_epsg=ctx.config.target_epsg,
        )
        self._master_layer_count = len(sources)
        source_register = master_dir / (
            f"{ctx.config.register_prefix}_Final_Master_Layer_Register_v01.xlsx"
        )
        pd.DataFrame(sources).to_excel(source_register, sheet_name="master_layers", index=False)

        self._master_qgz = project_dir / (
            f"{ctx.config.data_prefix}_Final_Exploration_Master_EPSG"
            f"{ctx.config.target_epsg}_v01.qgz"
        )
        layers, extent = qgis_project.layers_from_geopackages(
            self._master_qgz, ((self._master_gpkg, "Final Master GIS"),)
        )
        phase_groups = {
            "01": "00 Project Control",
            "02": "01 Remote Sensing",
            "03": "02 Geological Context",
            "04": "03 Preliminary Prospects",
            "05": "04 Drone and LiDAR",
            "06": "05 Field Geology and pXRF",
            "07": "06 Rock Chip and Assays",
            "08": "07 Orientation Geochemistry",
            "09": "08 Soil Geochemistry",
            "10": "09 Final Targets",
            "11": "10 Follow-up Planning",
        }
        phases_by_layer = {item["master_layer"]: item["source_phase"] for item in sources}
        layers = [
            replace(
                layer,
                group=phase_groups.get(
                    phases_by_layer.get(layer.source.rpartition("layername=")[2], ""),
                    "11 Other Evidence",
                ),
            )
            for layer in layers
        ]
        terrain_name = None
        terrain = self._packaged_terrain(root)
        if terrain is not None:
            minimum, maximum = drone_survey.display_range(terrain)
            terrain_name = "Drone DTM"
            layers.insert(
                0,
                qgis_project.QgzLayer(
                    terrain_name,
                    os.path.relpath(terrain, self._master_qgz.parent).replace("\\", "/"),
                    "Raster",
                    provider="gdal",
                    raster_style=qgis_project.pseudocolor_style(minimum, maximum, ramp="terrain"),
                    group="Terrain and 3D",
                ),
            )
        qgis_project.write_layered_qgz(
            self._master_qgz,
            epsg=ctx.config.target_epsg,
            title=f"{ctx.config.project.name} Final Exploration Master",
            layers=layers,
            initial_extent=extent,
            terrain_layer_name=terrain_name,
        )

        qfield_dir.mkdir(parents=True, exist_ok=True)
        qfield_gpkg = qfield_dir / self._master_gpkg.name
        shutil.copy2(self._master_gpkg, qfield_gpkg)
        copied_sources = {self._master_gpkg: qfield_gpkg}
        qfield_terrain = None
        if terrain is not None:
            qfield_terrain = qfield_dir / terrain.name
            try:
                os.link(deliverables.long_path(terrain), deliverables.long_path(qfield_terrain))
            except OSError:
                shutil.copy2(
                    deliverables.long_path(terrain), deliverables.long_path(qfield_terrain)
                )
            copied_sources[terrain] = qfield_terrain
        qfield_qgz = qfield_dir / self._master_qgz.name
        qgis_project.copy_qgz_rebased(
            self._master_qgz,
            qfield_qgz,
            copied_sources=copied_sources,
            require_mapped_sources=True,
        )
        generated = [
            self._master_gpkg,
            source_register,
            self._master_qgz,
            qfield_gpkg,
            qfield_qgz,
        ]
        if qfield_terrain is not None:
            generated.append(qfield_terrain)
        return generated

    def _packaged_terrain(self, root: Path) -> Path | None:
        candidate = next(
            (
                item
                for item in self._collected
                if item.source_phase == "05"
                and item.source_path.suffix.casefold() in {".tif", ".tiff"}
                and "_Drone_DTM_EPSG" in item.source_path.name
            ),
            None,
        )
        if candidate is None:
            return None
        expected = root / candidate.target_folder / candidate.name
        if expected.is_file():
            return expected
        expected.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(deliverables.long_path(candidate.source_path), deliverables.long_path(expected))
        except OSError:
            shutil.copy2(
                deliverables.long_path(candidate.source_path), deliverables.long_path(expected)
            )
        return expected

    def _validate_master_with_qgis(self) -> None:
        if self._master_gpkg is None:
            return
        self._qgis_available = toolchain.find_qgis_process() is not None
        if not self._qgis_available:
            return
        import fiona

        from mining_pipeline.products.qgis_process import (
            QgisProcessError,
            SubprocessQgisProcessAdapter,
        )

        layers = fiona.listlayers(self._master_gpkg)
        priority = (
            "final_target",
            "anomaly_corridor",
            "proposed_trench",
            "proposed_ip",
            "proposed_collar",
        )
        selected = [layer for token in priority for layer in layers if token in layer][:5]
        if not selected:
            selected = layers[:5]
        adapter = SubprocessQgisProcessAdapter(timeout_seconds=180)
        for layer in selected:
            try:
                response = adapter.run(
                    "native:checkvalidity",
                    {
                        "INPUT_LAYER": f"{self._master_gpkg}|layername={layer}",
                        "METHOD": "2",
                        "IGNORE_RING_SELF_INTERSECTION": "0",
                        "VALID_OUTPUT": "TEMPORARY_OUTPUT",
                        "INVALID_OUTPUT": "TEMPORARY_OUTPUT",
                        "ERROR_OUTPUT": "TEMPORARY_OUTPUT",
                    },
                )
            except QgisProcessError as exc:
                self._notes.append(f"QGIS headless validation failed for {layer}: {exc}")
                self._qgis_invalid += 1
                continue
            results = response.get("results")
            if not isinstance(results, dict):
                self._qgis_invalid += 1
                continue
            self._qgis_checks += 1
            counts = (results.get("INVALID_COUNT", 0), results.get("ERROR_COUNT", 0))
            self._qgis_invalid += sum(
                int(value) for value in counts if isinstance(value, (str, int, float))
            )

    def _write_metadata_register(self, ctx: RunContext, root: Path, generated: list[Path]) -> Path:
        import pandas as pd

        files = [*self._collected, *self._generated_records(root, generated)]
        from mining_pipeline.engine.storage.run_storage import RunStorageError
        from mining_pipeline.phases.delivery_sources import (
            lineage_tables,
            preserved_file_lineage,
            producing_source_lineage,
        )

        lineages = producing_source_lineage(ctx, {item.source_phase for item in files})
        origins, refresh_lineage = preserved_file_lineage(ctx, root)
        all_lineages = [*lineages.values(), *([refresh_lineage] if refresh_lineage else [])]
        lineage_ids = {id(item): item.identity for item in all_lineages}
        source_hashes: dict[Path, str] = {}
        rows = []
        for index, item in enumerate(files, start=1):
            lineage = lineages[item.source_phase]
            origin = origins.get(item.source_path.resolve(), {})
            if origin.get("source_origin") == "imagery-refresh":
                assert refresh_lineage is not None
                lineage = refresh_lineage
            source_run_id = origin.get("source_run_id", lineage.source_run_id)
            if origin.get(
                "source_origin"
            ) == "pipeline-output" and lineage.source_manifest_state in {
                "completed",
                "in_progress_snapshot",
            }:
                matches = [
                    artifact
                    for artifact in ctx.output_artifacts_for(item.source_phase)
                    if f"{source_run_id}/{artifact.path}" == origin["source_artifact_path"]
                ]
                if (
                    len(matches) != 1
                    or matches[0].sha256 != origin["source_sha256"]
                    or matches[0].size_bytes != origin["source_size_bytes"]
                ):
                    raise RunStorageError(
                        "preserved source origin contradicts its verified producing artifact"
                    )
            source_path = item.source_path.resolve()
            if source_path not in source_hashes:
                source_hashes[source_path] = origin.get(
                    "packaged_source_sha256"
                ) or deliverables.sha256_of(item.source_path)
            source_hash = source_hashes[source_path]
            artifact_path = str(item.source_path)
            if not origin and lineage.source_manifest_state in {
                "completed",
                "in_progress_snapshot",
            }:
                artifact_path = item.source_path.relative_to(
                    ctx.config.runs_root / lineage.source_run_id
                ).as_posix()
            processor = (
                f"mining-pipeline producing run {source_run_id}"
                if lineage.source_manifest_state in {"completed", "in_progress_snapshot"}
                or item.source_phase == "99"
                else f"declared producing run {source_run_id}; run evidence unavailable"
            )
            if origin.get("source_origin") == "imagery-refresh":
                processor = (
                    "verified imagery refresh archive"
                    if origin["source_archive_verification"] == "verified_refresh_archive"
                    else "verified imagery refresh view; archive bytes unavailable"
                )
            path = item.packaged_path or item.source_path
            assert path is not None
            crs = (
                deliverables.crs_of(path)
                if path.suffix.casefold() in deliverables.SPATIAL_SUFFIXES
                else "not applicable"
            )
            modified = datetime.fromtimestamp(
                os.stat(deliverables.long_path(item.source_path)).st_mtime, tz=UTC
            )
            rows.append(
                {
                    "file_id": f"F{index:03d}",
                    "folder_name": item.target_folder,
                    "file_name": item.name,
                    "file_type": path.suffix.casefold().lstrip("."),
                    "source_input": lineage.summary,
                    "processing_phase": item.source_phase,
                    "source_location": str(item.source_path),
                    "crs": crs or "unreadable",
                    "processing_date": "",
                    "source_file_modified_at": modified.isoformat(),
                    "source_run_started_at": lineage.source_run_started_at,
                    "source_run_finished_at": lineage.source_run_finished_at,
                    "processor": processor,
                    "source_run_id": source_run_id,
                    "packaging_run_id": ctx.run_id,
                    "source_lineage_id": lineage_ids[id(lineage)],
                    "source_lineage_status": lineage.status,
                    "source_manifest_sha256": lineage.source_manifest_sha256,
                    "source_phase_record_sha256": lineage.source_phase_record_sha256,
                    "source_manifest_state": lineage.source_manifest_state,
                    "source_manifest_snapshot_sha256": lineage.source_manifest_snapshot_sha256,
                    "source_origin": origin.get(
                        "source_origin",
                        "package-control" if item.source_phase == "99" else "phase-output",
                    ),
                    "source_artifact_path": origin.get("source_artifact_path", artifact_path),
                    "source_sha256": origin.get("source_sha256", source_hash),
                    "source_location_sha256": source_hash,
                    "source_location_size_bytes": origin.get(
                        "packaged_source_size_bytes", item.size_bytes
                    ),
                    "source_size_bytes": origin.get("source_size_bytes", item.size_bytes),
                    "source_archive_identity": origin.get("source_archive_identity", ""),
                    "source_archive_path": origin.get("source_archive_path", ""),
                    "source_archive_verification": origin.get("source_archive_verification", ""),
                    "results_view_id": origin.get("results_view_id", ""),
                    "results_view_manifest_sha256": origin.get("results_view_manifest_sha256", ""),
                    "included_as": item.included_as,
                    # Pass/Review/Fail is the guide's vocabulary. Review is the only status a
                    # computation may assign: Pass and Fail belong to the person who signs, and
                    # the reviewer fields stay blank until that person exists.
                    "qaqc_status": "Review",
                    "limitation_note": item.role,
                    "final_decision": "include",
                    "reviewer": "",
                    "review_date": "",
                }
            )
        path = root / (f"{ctx.config.register_prefix}_Final_Metadata_Register.xlsx")
        tables = lineage_tables(all_lineages)
        columns = {
            "source_lineage": (
                "source_lineage_id",
                "phase_id",
                "source_run_id",
                "source_lineage_status",
                "source_manifest_sha256",
                "source_phase_record_sha256",
                "source_manifest_state",
                "source_manifest_snapshot_sha256",
                "source_run_started_at",
                "source_run_finished_at",
                "qualification",
            ),
            "input_inventory": (
                "source_lineage_id",
                "phase_id",
                "source_run_id",
                "source_keys",
                "configured_path",
                "resolved_path",
                "sha256",
                "size_bytes",
                "disposition",
                "consumption_status",
                "reason",
                "snapshot_sha256",
                "source_manifest_sha256",
                "source_phase_record_sha256",
            ),
            "source_records": (
                "source_lineage_id",
                "phase_id",
                "source_run_id",
                "source_phase_id",
                "declared_source_phase",
                "predecessor_run_id",
                "source_file",
                "role",
                "record_status",
                "input_no",
                "source_artifact_path",
                "source_sha256",
                "source_size_bytes",
                "original_inventory_path",
                "original_inventory_sha256",
                "original_inventory_locator",
                "original_raw_path",
                "original_raw_sha256",
                "original_raw_size_bytes",
                "original_raw_verification",
                "provider_identity_status",
                "provider_size_status",
                "provider_identity",
                "source_archive_identity",
                "source_archive_path",
                "record_path",
                "record_sha256",
                "record_locator",
                "predecessor_manifest_sha256",
                "predecessor_phase_record_sha256",
            ),
            "lineage_gaps": ("source_lineage_id", "phase_id", "source_run_id", "reason"),
        }
        with pd.ExcelWriter(path) as writer:
            pd.DataFrame(rows).to_excel(writer, sheet_name="metadata_register", index=False)
            for name, entries in tables.items():
                pd.DataFrame(entries, columns=columns[name]).to_excel(
                    writer, sheet_name=name, index=False
                )
        return path

    def _write_inventory(self, ctx: RunContext, root: Path, generated: list[Path]) -> Path:
        import pandas as pd

        inventory = deliverables.build_inventory(
            [*self._collected, *self._generated_records(root, generated)]
        )
        path = root / (f"{ctx.config.register_prefix}_Final_File_Inventory.xlsx")
        # The guide forbids a package file that the inventory does not list. The three control
        # files finalized after this workbook cannot carry a measured size here, so they are
        # listed as explicit declared rows rather than silently omitted.
        declared = pd.DataFrame(
            [
                {
                    "folder_path": ".",
                    "file_name": path.name,
                    "file_extension": "xlsx",
                    "included_as": "control file",
                    "status": "final",
                    "include_decision": "include",
                    "remarks": "this inventory; finalized as it is written",
                },
                {
                    "folder_path": ".",
                    "file_name": (
                        f"{ctx.config.register_prefix}_Final_Deliverables_Checksum_SHA256_v01.txt"
                    ),
                    "file_extension": "txt",
                    "included_as": "control file",
                    "status": "final",
                    "include_decision": "include",
                    "remarks": "checksum register; written after this inventory",
                },
                {
                    "folder_path": "09_Final_Report_Package",
                    "file_name": (
                        f"{ctx.config.data_prefix}_99_Final_Deliverables_"
                        f"EPSG{ctx.config.target_epsg}_v01.zip"
                    ),
                    "file_extension": "zip",
                    "included_as": "control file",
                    "status": "final",
                    "include_decision": "include",
                    "remarks": "archive; written last, integrity via its own zip CRCs",
                },
            ]
        )
        inventory = pd.concat([inventory, declared], ignore_index=True)
        with pd.ExcelWriter(path) as workbook:
            inventory.to_excel(workbook, sheet_name="file_inventory", index=False)
            pd.DataFrame({"missing_phase": self._missing_phases}).to_excel(
                workbook, sheet_name="missing_phases", index=False
            )
            pd.DataFrame({"duplicate": self._duplicates}).to_excel(
                workbook, sheet_name="duplicate_findings", index=False
            )
        return path

    @staticmethod
    def _generated_records(root: Path, paths: list[Path]) -> list[deliverables.CollectedFile]:
        records = []
        for path in paths:
            relative = path.relative_to(root)
            records.append(
                deliverables.CollectedFile(
                    source_phase="99",
                    target_folder=relative.parent.as_posix(),
                    source_path=path,
                    packaged_path=path,
                    size_bytes=path.stat().st_size,
                    copied=True,
                    role="final package control product",
                    package_name=path.name,
                )
            )
        return records

    def _write_checksums(self, ctx: RunContext, root: Path) -> Path:
        path = root / (f"{ctx.config.register_prefix}_Final_Deliverables_Checksum_SHA256_v01.txt")
        materialized = tuple(
            (item, item.relative_to(root).as_posix())
            for item in sorted(root.rglob("*"))
            if item.is_file()
            and item != path
            and item.suffix.casefold() != ".zip"
            and "Checksum_SHA256" not in item.name
        )
        fallback = [
            item
            for item in self._collected
            if not (root / item.target_folder / item.name).is_file()
        ]
        rows = deliverables.checksum_rows(fallback, extra_paths=materialized)
        rows.sort(key=lambda row: row["file_path"].casefold())
        stamp = datetime.now(tz=UTC).isoformat(timespec="seconds")
        lines = [
            f"# Generated {stamp} by mining-pipeline run {ctx.run_id}",
            "# hash  algorithm  file",
        ]
        lines.extend(f"{row['hash']}  {row['algorithm']}  {row['file_path']}" for row in rows)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def _write_archive(self, ctx: RunContext, root: Path) -> Path:
        archive = (
            root
            / "09_Final_Report_Package"
            / (
                f"{ctx.config.data_prefix}_99_Final_Deliverables_EPSG{ctx.config.target_epsg}_v01.zip"
            )
        )
        archive.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._archive_members = deliverables.write_archive(
                root, archive, files=tuple(self._collected)
            )
        except OSError as exc:
            archive.unlink(missing_ok=True)
            raise Phase99DataError(f"final ZIP64 archive could not be written: {exc}") from exc
        return archive

    def _write_summary_report(self, ctx: RunContext, root: Path) -> Path:
        copied = sum(1 for item in self._collected if item.copied)
        linked = sum(
            1 for item in self._collected if not item.copied and item.packaged_path is not None
        )
        streamed = len(self._collected) - copied - linked
        by_folder: dict[str, int] = {}
        for item in self._collected:
            by_folder[item.target_folder] = by_folder.get(item.target_folder, 0) + 1
        contents = report_docx.Table(
            header=("Folder", "Files"),
            rows=tuple((folder, str(by_folder.get(folder, 0))) for folder in _PACKAGE_FOLDERS),
        )
        findings = report_docx.Bullets(
            (
                f"naming: {len(self._naming)} finding(s)",
                f"CRS: {len(self._crs_findings)} finding(s)",
                f"readability: {len(self._unreadable)} finding(s)",
                f"duplicates: {len(self._duplicates)} finding(s)",
                f"missing phases: {', '.join(self._missing_phases) or 'none'}",
            )
        )
        report = report_docx.Report(
            title="Phase 99 Final Deliverables Package Summary",
            subtitle=(
                f"Project: {ctx.config.project.project_code} / {ctx.config.project.name}  |  "
                f"Licence: {ctx.config.project.license_code}  |  run {ctx.run_id}",
            ),
            sections=(
                report_docx.Section(
                    "Package",
                    (
                        report_docx.Paragraph(
                            f"{copied} file(s) copied, {linked} oversized file(s) hard-linked, "
                            f"and {streamed} oversized file(s) staged for direct ZIP64 streaming."
                        ),
                        contents,
                    ),
                ),
                report_docx.Section("Verification findings", (findings,)),
                report_docx.Section(
                    "Notes", (report_docx.Bullets(tuple(self._notes) or ("none.",)),)
                ),
            ),
        )
        return report_docx.write_report(
            report,
            root
            / "09_Final_Report_Package"
            / (f"{ctx.config.data_prefix}_Final_Package_Summary_v01.docx"),
        )

    def _write_executive_summary(self, ctx: RunContext, root: Path) -> Path:
        report = report_docx.Report(
            title="Final Exploration Executive Summary",
            subtitle=(
                f"{ctx.config.project.project_code} / {ctx.config.project.name} | run {ctx.run_id}",
            ),
            sections=(
                report_docx.Section(
                    "Delivery status",
                    (
                        report_docx.Paragraph(
                            f"The package consolidates {len(self._collected)} predecessor "
                            f"product(s) and {self._master_layer_count} traced master GIS layer(s)."
                        ),
                        report_docx.Paragraph(
                            "The Phase 10 target ranking and Phase 11 execution plan are the "
                            "decision authorities; this summary does not replace their evidence."
                        ),
                    ),
                ),
                report_docx.Section(
                    "Automated verification",
                    (
                        report_docx.Bullets(
                            (
                                f"Missing predecessor phases: {', '.join(self._missing_phases) or 'none'}.",
                                f"Unreadable products: {len(self._unreadable)}.",
                                f"CRS findings: {len(self._crs_findings)}.",
                                f"Naming findings: {len(self._naming)}.",
                            )
                        ),
                    ),
                ),
            ),
        )
        return report_docx.write_report(
            report,
            root
            / "09_Final_Report_Package"
            / f"{ctx.config.data_prefix}_Final_Executive_Summary_v01.docx",
        )

    def _write_readme(self, ctx: RunContext, root: Path) -> Path:
        path = (
            root
            / "09_Final_Report_Package"
            / f"{ctx.config.data_prefix}_Final_Deliverables_README_v01.txt"
        )
        path.write_text(
            "\n".join(
                (
                    f"{ctx.config.project.project_code} {ctx.config.project.name}",
                    f"Run: {ctx.run_id}",
                    "",
                    "Start with 02_GIS_GPKG_QGIS_QField/QGIS_Project for the final map environment.",
                    "Use 09_Final_Report_Package for the integrated report, maps, and executive summary.",
                    "Use 08_Follow_Up_Work_Plans for trench, geophysics, infill, and scout-drill planning.",
                    "The SHA-256 register covers every payload and package-control file except itself and the ZIP archive, avoiding circular hashes.",
                    "The ZIP64 archive contains streamed oversized products as real members, not external references.",
                )
            )
            + "\n",
            encoding="utf-8",
        )
        return path

    def _write_acceptance_checklist(self, ctx: RunContext, root: Path) -> Path:
        import pandas as pd

        path = (
            root
            / "09_Final_Report_Package"
            / f"{ctx.config.register_prefix}_Final_Acceptance_Checklist_v01.xlsx"
        )
        rows = [
            {
                "check": "Conditional predecessor absences named",
                "status": "PASS",
                "note": (
                    ", ".join(self._missing_phases)
                    if self._missing_phases
                    else "all conditional predecessors contributed"
                ),
            },
            {
                "check": "Final master GeoPackage created",
                "status": (
                    "PASS"
                    if self._master_gpkg is not None and self._master_gpkg.is_file()
                    else "FINDING"
                ),
                "note": f"{self._master_layer_count} layers",
            },
            {
                "check": "Final master QGIS project created",
                "status": (
                    "PASS"
                    if self._master_qgz is not None and self._master_qgz.is_file()
                    else "FINDING"
                ),
                "note": "portable relative paths",
            },
            {
                "check": "Spatial CRS verified",
                "status": "PASS" if not self._crs_findings else "FINDING",
                "note": "; ".join(self._crs_findings[:5]),
            },
            {
                "check": "Files readable",
                "status": "PASS" if not self._unreadable else "FINDING",
                "note": "; ".join(self._unreadable[:5]),
            },
            {
                "check": "QGIS headless geometry validation",
                "status": (
                    "PASS"
                    if self._qgis_available and self._qgis_checks and not self._qgis_invalid
                    else "FINDING"
                    if self._qgis_available
                    else "NA"
                ),
                "note": f"{self._qgis_checks} priority layer(s) checked; "
                f"{self._qgis_invalid} invalid/error feature(s)",
            },
            {
                "check": "ZIP64 payload staged",
                "status": "PASS" if self._collected else "FINDING",
                "note": "archive written after checksum generation",
            },
        ]
        pd.DataFrame(rows).to_excel(path, sheet_name="acceptance", index=False)
        return path

    # -- qaqc -----------------------------------------------------------------------------

    def qaqc(self, ctx: RunContext) -> QAQCReport:
        report = new_report(self.id, self.name)
        copied = sum(1 for item in self._collected if item.copied)
        report.add(
            "Folder structure complete",
            "The guide's nine folders exist with their exact names.",
            decision=Decision.PASS if self._collected else Decision.FAIL,
            note=f"{copied} copied and {len(self._collected) - copied} oversized payload(s).",
        )
        report.add(
            "Files named consistently",
            "No spaces, no vague words, a version tag on every packaged file.",
            decision=Decision.PASS if not self._naming else Decision.PENDING,
            note="; ".join(self._naming[:5]) or "all names conform.",
        )
        report.add(
            "CRS consistency",
            "Every packaged spatial file declares the project CRS.",
            decision=Decision.PASS if not self._crs_findings else Decision.FAIL,
            note="; ".join(self._crs_findings[:5]) or f"EPSG:{ctx.config.target_epsg} throughout.",
        )
        report.add(
            "Corrupt file check",
            "Every packaged file opens.",
            decision=Decision.PASS if not self._unreadable else Decision.FAIL,
            note="; ".join(self._unreadable[:5]) or "all packaged files open.",
        )
        report.add(
            "QGIS headless geometry validation",
            "QGIS Processing validates priority target and planning layers in the final master.",
            decision=(
                Decision.PASS
                if self._qgis_checks and self._qgis_invalid == 0
                else Decision.FAIL
                if self._qgis_invalid
                else Decision.NA
            ),
            note=(
                f"{self._qgis_checks} layer(s) checked; "
                f"{self._qgis_invalid} invalid/error feature(s)."
                if self._qgis_checks or self._qgis_invalid
                else "qgis_process is unavailable; deterministic GeoPackage checks completed."
            ),
        )
        report.add(
            "Duplicate file check",
            "One basename enters the package once; collisions are reported.",
            decision=Decision.PASS if not self._duplicates else Decision.PENDING,
            note="; ".join(self._duplicates[:5]) or "no duplicate basename.",
        )
        report.add(
            "Integrity registers written",
            "Metadata register, complete inventory, SHA256 checksums and archive.",
            decision=Decision.PASS if self._archive_members and self._collected else Decision.FAIL,
            note=f"archive holds {self._archive_members} member(s); every payload carries a full SHA-256 hash.",
        )
        report.add(
            "Final package completeness",
            "Every expected phase contributes, or its absence is named.",
            decision=Decision.PASS,
            note=(
                "named conditional absence(s): " + ", ".join(self._missing_phases)
                if self._missing_phases
                else f"all {len(_PREDECESSORS)} predecessor phase(s) contributed."
            ),
        )
        report.add(
            "Human review pending",
            "Reviewer sign-off is a person's act; the computation never simulates it.",
            decision=Decision.PENDING,
            note="every metadata row carries qaqc_status Review with blank reviewer and "
            "review-date fields, awaiting the responsible geologist.",
        )
        return report


def _datasource_resolves_inside(
    datasource: str, project_dir: Path, package_root: Path | None
) -> bool:
    """Whether a map layer resolves to an openable dataset inside the package tree."""

    path_part = datasource.partition("|")[0]
    if not path_part:
        return False
    candidate = Path(path_part)
    if not candidate.is_absolute():
        candidate = project_dir / candidate
    try:
        resolved = candidate.resolve()
    except OSError:
        return False
    if not resolved.is_file():
        return False
    inside = True if package_root is None else resolved.is_relative_to(package_root.resolve())
    if not inside:
        return False
    suffix = resolved.suffix.casefold()
    try:
        if suffix == ".gpkg":
            import fiona

            parameters = {
                key.casefold(): value.strip("'\"")
                for token in datasource.split("|")[1:]
                if "=" in token
                for key, value in (token.split("=", 1),)
            }
            layer = parameters.get("layername")
            if layer is None or layer not in fiona.listlayers(deliverables.long_path(resolved)):
                return False
            with fiona.open(deliverables.long_path(resolved), layer=layer):
                pass
        elif suffix in {".tif", ".tiff", ".vrt"}:
            deliverables._open_raster(resolved)
            if suffix == ".vrt":
                deliverables.validate_vrt_sources(resolved, required_root=package_root)
    except Exception:  # noqa: BLE001 - a failed provider open is a closure failure
        return False
    return True


PHASE = Phase99Deliverables
