"""Phase 00 — Raw Files Archive (BUILD).

Inventory the registered raw inputs, compute SHA-256 checksums, verify the raw archive is
unchanged (read-only), and materialise working copies (parent + sidecars) into the
control archive under the output root. Raw originals in ``raw_root`` are never
touched.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import asdict
from pathlib import Path

from mining_pipeline.config import InputRecord
from mining_pipeline.core import toolchain
from mining_pipeline.core.datasets import paths, raw_guard, registers
from mining_pipeline.core.datasets.ingest import RawSource, load_manifest
from mining_pipeline.core.datasets.raw_guard import assert_not_raw_write
from mining_pipeline.core.qaqc import RECORDED_ACCEPTANCE, Decision, QAQCReport, new_report
from mining_pipeline.core.spatial import sidecars
from mining_pipeline.phases.base import Phase, PhaseResult, RequiredProduct, RunContext


def _require_archive_path(archive_dir: Path, target: Path) -> None:
    if not target.resolve().is_relative_to(archive_dir.resolve()):
        raise ValueError(f"Working-copy destination escapes the archive: {target}")


class Phase00Archive(Phase):
    id = "00"
    name = "Raw Files Archive"
    mode = "build"
    input_numbers = list(range(1, 80))
    required_products = (
        RequiredProduct("Raw input inventory", "*Input_Master_Inventory.xlsx"),
        RequiredProduct("Raw data integrity log", "*_Raw_Data_Integrity_Log.xlsx"),
        RequiredProduct("SHA-256 checksum register", "SHA-256_Checksum_Register.csv"),
        RequiredProduct("Source-data readme", "*_Source_Data_Readme.docx"),
        RequiredProduct("Geospatial toolchain inventory", "*_Geospatial_Toolchain_Inventory.json"),
    )
    gate_condition = "All files archived, checksum complete, processing copies available."

    #: Raw files present in raw_root but not listed in the register (DataRoom register/
    #: explanation docs, folder readmes) are archived here so the control archive mirrors the
    #: full checksummed raw set, not just the register-listed inputs.
    SUPPLEMENTARY_DIR = "08_Supplementary_Source_Documents"

    # filled during run() so qaqc() can report on it
    _checksums: list[raw_guard.ChecksumRecord]
    _copied_parents: int
    _supplementary: int
    _missing: list[str]
    _known_gaps: list[str]
    _raw_unchanged: bool

    def __init__(self) -> None:
        self._checksums = []
        self._copied_parents = 0
        self._supplementary = 0
        self._missing = []
        self._known_gaps = []
        self._raw_unchanged = True
        self._toolchain: tuple[toolchain.Capability, ...] = ()

    # ------------------------------------------------------------------ #

    def run(self, ctx: RunContext) -> PhaseResult:
        archive_dir = ctx.phase_dir(self.id)
        for record in ctx.register:
            # Revalidate here because model_copy can bypass InputRecord's field validators.
            InputRecord.model_validate(record.model_dump())
            _require_archive_path(
                archive_dir, archive_dir / record.evidence_group / record.filename
            )
        archive_dir.mkdir(parents=True, exist_ok=True)
        result = PhaseResult(self.id, status="dry-run" if ctx.dry_run else "ok")

        reg_prefix = ctx.config.register_prefix
        inv_path = archive_dir / f"{reg_prefix}_{len(ctx.register)}Input_Master_Inventory.xlsx"
        integ_path = archive_dir / f"{reg_prefix}_Raw_Data_Integrity_Log.xlsx"
        checksum_path = archive_dir / "SHA-256_Checksum_Register.csv"
        readme_path = archive_dir / f"{reg_prefix}_Source_Data_Readme.docx"
        toolchain_path = archive_dir / f"{reg_prefix}_Geospatial_Toolchain_Inventory.json"
        self._toolchain = toolchain.capabilities()
        toolchain_path.write_text(
            json.dumps([asdict(item) for item in self._toolchain], indent=2) + "\n",
            encoding="utf-8",
        )

        mpath = ctx.config.manifest_path
        manifest = load_manifest(mpath) if (mpath and mpath.exists()) else {}
        source = RawSource(ctx.raw_root, manifest)

        if ctx.dry_run:
            # No raw data needed: catalog from the manifest (Drive metadata) if present,
            # else header-only. Integrity/checksum stay empty (no hashing in dry-run).
            registers.write_inventory_xlsx(self._catalog_rows(ctx, source), inv_path)
            registers.write_integrity_log_xlsx([], integ_path)
            registers.write_checksum_register_csv([], checksum_path)
            self._write_readme(ctx, readme_path)
            for p in (inv_path, integ_path, checksum_path, readme_path, toolchain_path):
                result.add_output(p)
            result.log(
                f"dry-run: catalog ({len(manifest)} manifest entries) + empty "
                "integrity/checksum + readme scaffolding written"
            )
            return result

        # --- real run --------------------------------------------------- #
        raw_root = ctx.raw_root
        index = raw_guard.registered_input_index(raw_root, ctx.register)

        # 1. checksums of the originals (integrity baseline)
        self._checksums = raw_guard.build_checksum_records(raw_root)
        before = {r.relative_path: r.sha256 for r in self._checksums}

        # 2. working copies (parent + sidecars) into the control archive by group
        checksums_by_path = {r.relative_path: r for r in self._checksums}
        inv_rows: list[dict[str, object]] = []
        copied_targets: list[Path] = []
        copied_sources: set[Path] = set()
        for rec in sorted(ctx.register, key=lambda r: r.no):
            group_dir = archive_dir / rec.evidence_group
            src = index.get(rec.filename)
            working_copy = group_dir / rec.filename
            if src is None:
                entry = source.entry(rec)
                if entry is not None and not entry.present_in_archive:
                    # documented gap (manifest-flagged absent) -> record, don't block
                    self._known_gaps.append(rec.filename)
                    open_status, copy_status = "Known gap (manifest)", "Acknowledged absent"
                else:
                    self._missing.append(rec.filename)
                    open_status, copy_status = "Missing", "Not copied"
            else:
                assert_not_raw_write(working_copy, raw_root)  # never write into raw
                if not rec.is_sidecar:
                    companions = ()
                    if rec.processing_role == "landsat-scene":
                        from mining_pipeline.core.remote_sensing.landsat import scene_files

                        companions = scene_files(src)[1:]
                    members = (
                        paths.iter_tree_paths(src)
                        if src.is_dir()
                        else iter(sidecars.bundle_members(src, companions=companions))
                    )
                    for member in members:
                        _require_archive_path(
                            archive_dir, group_dir / member.relative_to(src.parent)
                        )
                        if member.is_file():
                            copied_sources.add(member)
                    bundle = sidecars.copy_bundle(
                        src, group_dir, overwrite=True, companions=companions
                    )
                    copied_targets.extend(bundle.all_files)
                    self._copied_parents += 1
                open_status, copy_status = "Present (not format-validated)", "Copied"
            inv_rows.append(
                self._inventory_row(
                    ctx,
                    rec,
                    src,
                    working_copy,
                    checksums_by_path,
                    open_status,
                    copy_status,
                    source,
                )
            )

        # 2b. archive raw files NOT listed in the register (supplementary source docs — the
        # DataRoom register/explanation .docx, folder readmes). The checksum baseline (step 1)
        # covers the WHOLE raw archive, so the control archive must mirror that full set, not
        # only the register-listed inputs — otherwise it certifies more than it safeguards.
        registered_paths = {
            member.relative_to(raw_root).as_posix()
            for source_path in index.values()
            for member in raw_guard.iter_dataset_files(source_path)
        }
        registered_paths.update(
            member.relative_to(raw_root).as_posix() for member in copied_sources
        )
        supp_dir = archive_dir / self.SUPPLEMENTARY_DIR
        for f in raw_guard.iter_files(raw_root):
            relative = f.relative_to(raw_root)
            if relative.as_posix() in registered_paths:
                continue  # a register-listed input (parent or sidecar) — copied above
            target = supp_dir / relative  # preserve the raw sub-path
            _require_archive_path(archive_dir, target)
            assert_not_raw_write(target, raw_root)
            # Mirroring a deep raw sub-path under the archive root can exceed Windows' 260-char
            # limit; one area's tree reaches 265. Both the mkdir and the copy need the opt-out.
            paths.make_long_dirs(target.parent)
            shutil.copy2(paths.windows_long_path(f), paths.windows_long_path(target))
            self._supplementary += 1

        # 3. verify raw archive unchanged after all copying
        after = raw_guard.verify_against(raw_root, before)
        self._raw_unchanged = after.ok
        ctx.logger.info("Phase 00: %s", after.summary())

        # 4. write registers + readme
        registers.write_inventory_xlsx(inv_rows, inv_path)
        registers.write_integrity_log_xlsx(self._checksums, integ_path)
        registers.write_checksum_register_csv(self._checksums, checksum_path)
        self._write_readme(ctx, readme_path)
        for p in (inv_path, integ_path, checksum_path, readme_path, toolchain_path):
            result.add_output(p)
        result.log(
            f"archived {self._copied_parents} parent bundles + {self._supplementary} "
            f"supplementary source doc(s), {len(self._checksums)} files checksummed, "
            f"{len(self._missing)} missing, {len(self._known_gaps)} acknowledged gap(s)"
        )
        return result

    # ------------------------------------------------------------------ #

    def _inventory_row(
        self,
        ctx: RunContext,
        rec,
        src: Path | None,
        working_copy: Path,
        checksums_by_path: dict[str, raw_guard.ChecksumRecord],
        open_status: str,
        copy_status: str,
        source: RawSource,
    ) -> dict[str, object]:
        source_record = None
        if src is not None and src.is_file():
            source_record = checksums_by_path.get(src.relative_to(ctx.raw_root).as_posix())
        size_bytes = (
            raw_guard.dataset_size_bytes(src)
            if src is not None and raw_guard.is_registered_dataset(src)
            else source_record.size_bytes
            if source_record
            else 0
        )
        size_mb = round(size_bytes / (1024 * 1024), 4)
        checksum = (
            raw_guard.compute_dataset_sha256(src)
            if src is not None and src.is_dir()
            else source_record.sha256
            if source_record
            else ""
        )
        return {
            "no": rec.no,
            "evidence_group": rec.evidence_group,
            "primary_phase": rec.primary_phase,
            "original_filename": rec.filename,
            "standardized_filename": rec.filename,
            "file_type": rec.file_type,
            "is_sidecar": rec.is_sidecar,
            "parent_file": rec.parent_file,
            "raw_path": str(src) if src else "",
            "working_copy_path": str(ctx.stable_output_path(working_copy)),
            "file_size_mb": size_mb,
            "checksum_sha256": checksum,
            "read_status": "read-only",
            "open_status": open_status,
            "processing_copy_status": copy_status,
            "scan_quality": "",
            "has_coordinate_grid": "",
            "georef_required": "",
            "georef_status": "Not started",
            "vectorization_status": "Not started",
            "handover_status": "",
            "source_note": "",
            "owner": "",
            "methodology_action": rec.methodology_action,
            **source.provenance(rec),
        }

    def _catalog_rows(self, ctx: RunContext, source: RawSource) -> list[dict[str, object]]:
        """Inventory rows built from the register + manifest metadata (no raw data).

        This is the metadata-only catalog used in dry-run: when a manifest is present
        every input is listed with its canonical Drive file ID and size without a
        single byte being downloaded.
        """
        rows: list[dict[str, object]] = []
        for rec in sorted(ctx.register, key=lambda r: r.no):
            prov = source.provenance(rec)
            size = prov.get("manifest_size_bytes")
            size_mb = round(size / (1024 * 1024), 4) if isinstance(size, int) and size else ""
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
                    "working_copy_path": "",
                    "file_size_mb": size_mb,
                    "checksum_sha256": "",
                    "read_status": "catalog only (dry-run)",
                    "open_status": "Not checked (dry-run)",
                    "processing_copy_status": "Not materialized (dry-run)",
                    "scan_quality": "",
                    "has_coordinate_grid": "",
                    "georef_required": "",
                    "georef_status": "Not started",
                    "vectorization_status": "Not started",
                    "handover_status": "",
                    "source_note": "",
                    "owner": "",
                    "methodology_action": rec.methodology_action,
                    **prov,
                }
            )
        return rows

    def _write_readme(self, ctx: RunContext, path: Path) -> Path:
        groups = [(g.name, g.count) for g in ctx.config.evidence_groups]
        return registers.write_source_readme_docx(
            path,
            title=f"{ctx.config.project.name} ({ctx.config.project.project_code}) — Source Data Readme",
            project=ctx.config.project.name,
            license_code=ctx.config.project.license_code,
            target_crs=f"{ctx.config.crs.target_name}, {ctx.config.crs.target_authority}",
            evidence_groups=groups,
        )

    # ------------------------------------------------------------------ #

    def qaqc(self, ctx: RunContext) -> QAQCReport:
        report = new_report(self.id, self.name)
        if ctx.dry_run:
            report.add(
                "Archive scaffolding created",
                "Inventory/integrity/checksum/readme present (dry-run).",
                decision=Decision.PASS,
                note="Dry-run: no raw data processed.",
            )
            return report

        report.add(
            "Checksum baseline written",
            RECORDED_ACCEPTANCE,
            decision=Decision.PASS if self._checksums else Decision.FAIL,
            note=f"{len(self._checksums)} files checksummed; later runs perform baseline comparison.",
        )
        report.add(
            "Raw overwrite not done",
            RECORDED_ACCEPTANCE,
            decision=Decision.PASS if self._raw_unchanged else Decision.FAIL,
            note="Raw archive checksums unchanged after copying."
            if self._raw_unchanged
            else "Raw archive changed during run!",
        )
        gap_note = (
            f" {len(self._known_gaps)} acknowledged gap(s): {', '.join(self._known_gaps[:5])}."
            if self._known_gaps
            else ""
        )
        report.add(
            "Sidecar completeness",
            RECORDED_ACCEPTANCE,
            decision=Decision.PASS if not self._missing else Decision.FAIL,
            note=("All registered files present (or acknowledged gaps)." + gap_note)
            if not self._missing
            else f"Missing: {', '.join(self._missing[:10])}.{gap_note}",
        )
        report.add(
            "Source note and owner registered",
            RECORDED_ACCEPTANCE,
            decision=Decision.PENDING,
            note="Source note / owner columns to be completed by the operator.",
        )
        available = sum(item.status in {"available", "integrated"} for item in self._toolchain)
        report.add(
            "Geospatial toolchain inventoried",
            "Installed, integrated, optional and future capabilities are recorded.",
            decision=Decision.PASS if self._toolchain else Decision.FAIL,
            note=f"{available} of {len(self._toolchain)} capability rows available or integrated.",
        )
        return report


# Registered with the pipeline.
PHASE = Phase00Archive
