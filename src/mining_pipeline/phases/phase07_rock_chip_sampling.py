"""Build traceable Phase 07 sampling, submission, certificate, photo, and QA/QC products."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from mining_pipeline.core.datasets import raw_guard
from mining_pipeline.core.datasets.ingestion import IngestFailure
from mining_pipeline.core.geochemistry import assay_lab, qc_controls, rock_sampling
from mining_pipeline.core.qaqc import Decision, QAQCReport, new_report
from mining_pipeline.core.spatial import vector_io
from mining_pipeline.phases.base import Phase, PhaseResult, RequiredProduct, RunContext
from mining_pipeline.products import pdf_map, qgis_project, report_docx

if TYPE_CHECKING:  # pragma: no cover - import cost only matters at runtime
    import pandas as pd


class Phase07DataError(Exception):
    """Phase 07 cannot proceed on the configured sources."""


#: Assay-import columns, fixed before results arrive so the database shape precedes the data.
_ASSAY_IMPORT_COLUMNS: tuple[str, ...] = (
    "sample_id",
    "batch_id",
    "lab_certificate",
    "analyte",
    "element",
    "method",
    "value_ppm",
    "censored",
    "over_limit",
    "qaqc_type",
    "validation_status",
)


class Phase07RockChipSampling(Phase):
    id = "07"
    name = "Rock Chip, Channel and Verification Sampling"
    mode = "orchestrate"
    consumes_raw_archive = False
    input_numbers = [55, 60, 63, 64, 66, 67, 68]
    software = "QField/QGIS, GPS/GNSS, SGS laboratory"
    output_summary = "Sample register, QA/QC insertion log, lab submission, assay import"
    custom_subfolders = [
        "00_QGIS_QField_Master",
        "01_Sample_Planning",
        "02_RockChip_Channel_Float_Registers",
        "03_QAQC_Insertion",
        "04_Chain_of_Custody",
        "05_Lab_Submission",
        "06_Assay_Import_Preparation",
    ]
    gate_condition = (
        "The sampling journal is registered with unique identifiers and coordinates, QA/QC "
        "insertion is accounted against the one-in-twenty rule, the laboratory submission "
        "reconciles with the register, and selected certificates are imported or accounted "
        "as failures. Unresolved support is reported within the configured source scope; "
        "unassessed acquisition and custody authority remain unverified."
    )
    required_products = (
        RequiredProduct("Sampling QGIS project", "00_QGIS_QField_Master/*.qgz"),
        RequiredProduct("Sampling location map", "01_Sample_Planning/*.pdf"),
        RequiredProduct("Master sample register", "02_RockChip_Channel_Float_Registers/*.xlsx"),
        RequiredProduct("Sampling database", "02_RockChip_Channel_Float_Registers/*.gpkg"),
        RequiredProduct("QA/QC insertion log", "03_QAQC_Insertion/*.xlsx"),
        RequiredProduct("Chain-of-custody register", "04_Chain_of_Custody/*.xlsx"),
        RequiredProduct("Laboratory submission register", "05_Lab_Submission/*.xlsx"),
        RequiredProduct("Assay import", "06_Assay_Import_Preparation/*.xlsx"),
    )

    def __init__(self) -> None:
        self._notes: list[str] = []
        self._journal_rows = 0
        self._georeferenced = 0
        self._duplicate_conflicts: list[str] = []
        self._superseded_certificates: list[str] = []
        self._journal_controls: dict[str, int] = {}
        self._submission_controls: dict[str, int] = {}
        self._insertion: pd.DataFrame | None = None
        self._summary: dict[str, int] = {}
        self._photos_total = 0
        self._photos_matched = 0
        self._samples_with_photos = 0
        self._certificates: list[str] = []
        self._foreign_certificates: list[str] = []
        self._channel_executed = False
        self._mode_counts: dict[str, int] = {}
        self._submission_failures: list[IngestFailure] = []
        self._submission_candidates = 0
        self._submissions_parsed = 0
        self._certificate_failures: list[IngestFailure] = []
        self._certificate_candidates = 0
        self._certificates_parsed = 0

    def ingest_failures(self) -> tuple[IngestFailure, ...]:
        return (*self._submission_failures, *self._certificate_failures)

    # -- run ------------------------------------------------------------------------------

    def run(self, ctx: RunContext) -> PhaseResult:
        result = PhaseResult(self.id, status="dry-run" if ctx.dry_run else "ok")
        root = ctx.phase_dir(self.id)
        if ctx.dry_run:
            self._notes.append("dry run: no sampling record was opened.")
            result.add_output(self._write_report(ctx, root))
            result.log("dry-run Phase 07 paths and report shape created")
            return result

        journal = self._read_journal(ctx)
        submission = self._read_submission(ctx, journal_ids=set(journal["sample_id"]))
        certificates = self._read_certificates(ctx, journal)
        photos = self._read_photos(ctx, journal)

        certificate_ids = {sample for cert in certificates for sample in cert.sample_ids}
        per_sample, extra, self._summary = rock_sampling.reconcile(
            journal, submission, certificate_ids
        )

        result.add_output(self._write_master_register(ctx, root, journal, photos))
        points_path = self._write_sampling_gpkg(ctx, root, journal, per_sample)
        if points_path is not None:
            result.add_output(points_path)
            result.add_output(self._write_qgis_project(ctx, root, points_path))
        map_path = self._write_location_map(ctx, root, journal)
        if map_path is not None:
            result.add_output(map_path)
        result.add_output(self._write_qaqc_workbook(ctx, root, journal, submission))
        result.add_output(self._write_submission_register(ctx, root, submission))
        result.add_output(self._write_custody_register(ctx, root, submission))
        result.add_output(self._write_assay_import(ctx, root, certificates, per_sample, extra))
        result.add_output(self._write_report(ctx, root))
        return result

    def _write_qgis_project(self, ctx: RunContext, root: Path, package: Path) -> Path:
        path = (
            root
            / "00_QGIS_QField_Master"
            / f"{ctx.config.data_prefix}_Phase07_Verification_Sampling_Master.qgz"
        )
        layers, extent = qgis_project.layers_from_geopackages(
            path, ((package, "Sampling and QAQC"),)
        )
        return qgis_project.write_layered_qgz(
            path,
            epsg=ctx.config.target_epsg,
            title=f"{ctx.config.project.name} Phase 07 Verification Sampling",
            layers=layers,
            initial_extent=extent,
        )

    # -- readers --------------------------------------------------------------------------

    def _read_journal(self, ctx: RunContext):
        source = ctx.config.phase07_journal_root
        if source is None or not Path(source).is_file():
            raise Phase07DataError(
                "Phase 07 needs paths.phase07_journal_source to point at the sampling journal "
                f"workbook (configured: {source!r})"
            )
        journal = rock_sampling.read_sampling_journal(source)
        channel_mask = journal["mode"].astype(str).str.contains("channel", case=False, na=False)
        self._journal_rows = len(journal)
        self._channel_executed = bool(channel_mask.any())
        self._mode_counts = {
            str(mode): int(count)
            for mode, count in journal["mode"].fillna("unspecified").value_counts().items()
        }
        if not self._channel_executed:
            self._notes.append(
                "No identified channel row was imported from the configured journal. "
                "The empty interval worksheet preserves the schema; it does not establish "
                "whether channel sampling occurred elsewhere."
            )
        self._georeferenced = int((journal["easting"].notna() & journal["northing"].notna()).sum())
        self._journal_controls = qc_controls.control_counts(journal["control_kind"])
        self._duplicate_conflicts = _duplicate_ids_at_distinct_places(journal)
        for conflict in self._duplicate_conflicts:
            self._notes.append(
                f"sample id {conflict} appears more than once at different coordinates; "
                "every row is kept and the identifier is reported as ambiguous."
            )
        return journal

    def _read_submission(self, ctx: RunContext, journal_ids: set[str] | None = None):
        import pandas as pd

        roots = {
            Path(root)
            for root in (ctx.config.phase07_geochem_root, *ctx.config.phase07_lab_roots)
            if root is not None and Path(root).is_dir()
        }
        candidates = sorted(
            {
                path
                for root in roots
                for path in root.rglob("*")
                if path.is_file() and rock_sampling.is_lab_submission_workbook(path)
            }
        )
        unique_candidates: dict[str, Path] = {}
        for path in candidates:
            digest = raw_guard.compute_sha256(path)
            if digest in unique_candidates:
                self._notes.append(
                    f"laboratory submission copy collapsed: {path} is byte-identical to "
                    f"{unique_candidates[digest]}"
                )
                continue
            unique_candidates[digest] = path
        candidates = list(unique_candidates.values())
        self._submission_candidates = len(candidates)
        if not candidates:
            self._notes.append(
                "No laboratory submission workbook found below the geochemistry source; "
                "the register cannot be reconciled against a declaration to the lab."
            )
            return pd.DataFrame(columns=["sample_id", "sample_id_raw", "control_kind", "batch"])
        frames = []
        for path in candidates:
            try:
                frame = rock_sampling.read_lab_submission(path)
            except Exception as exc:  # noqa: BLE001 - preserve every configured parse failure
                failure = IngestFailure.from_exception(
                    path,
                    input_kind="lab_submission",
                    stage="parse",
                    error=exc,
                )
                self._submission_failures.append(failure)
                self._notes.append(f"configured input failed: {failure.note()}")
                continue
            frame["source_workbook"] = path.name
            frames.append(frame)
            self._submissions_parsed += 1
        if not frames:
            raise Phase07DataError(
                f"none of {len(candidates)} configured laboratory submission workbook(s) "
                "could be parsed: "
                + "; ".join(failure.note() for failure in self._submission_failures[:6])
            )
        submission = pd.concat(frames, ignore_index=True, sort=False)
        if journal_ids is not None:
            exact = submission["sample_id"].isin(journal_ids)
            # Keep an attached RC suffix as a visible reconciliation finding when the journal
            # omits only that type suffix.  It is not silently treated as a match.
            possible_alias = submission["sample_id"].map(
                lambda value: value.endswith("RC") and value[:-2] in journal_ids
            )
            declared_control = ~qc_controls.routine_mask(submission["control_kind"])
            excluded = int((~(exact | possible_alias | declared_control)).sum())
            submission = submission[exact | possible_alias | declared_control].drop_duplicates(
                "sample_id", keep="first"
            )
            if excluded:
                self._notes.append(
                    f"laboratory movement workbook fully parsed; {excluded} row(s) from soil, "
                    "heavy-mineral and other non-Phase-07 sample streams were excluded from "
                    "the rock/channel reconciliation."
                )
            aliases = submission[
                submission["sample_id"].map(
                    lambda value: value.endswith("RC") and value[:-2] in journal_ids
                )
            ]
            if len(aliases):
                rendered = ", ".join(str(value) for value in aliases["sample_id"])
                self._notes.append(
                    f"submission identifier(s) {rendered} differ from the journal only by an "
                    "attached RC suffix; retained as unmatched rather than silently rewritten."
                )
        self._submission_controls = qc_controls.control_counts(submission["control_kind"])
        primaries = int((qc_controls.routine_mask(submission["control_kind"])).sum())
        self._insertion = qc_controls.insertion_rate(primaries, self._submission_controls)
        return submission

    def _read_certificates(self, ctx: RunContext, journal) -> list:
        roots = [
            root
            for root in (ctx.config.phase07_geochem_root, *ctx.config.phase07_lab_roots)
            if root is not None and Path(root).is_dir()
        ]
        if not roots:
            return []
        journal_ids = set(journal["sample_id"])
        kept = []
        # The same certificate may be archived under more than one root; byte-different copies
        # of one name are a laboratory revision and resolve to the latest-reported copy, with
        # every superseded copy recorded rather than silently ordered away.
        found = [
            path
            for root in roots
            for path in sorted(Path(root).rglob("*"))
            if path.is_file() and assay_lab.is_sgs_certificate_path(path)
        ]
        candidates, superseded = assay_lab.reconcile_certificate_copies(found)
        self._superseded_certificates.extend(superseded)
        for finding in superseded:
            self._notes.append(f"certificate copy superseded: {finding}")
        self._certificate_candidates = len(candidates)
        for path in candidates:
            try:
                certificate = assay_lab.read_sgs_certificate(path)
            except Exception as exc:  # noqa: BLE001 - account for the bad file and keep good ones
                failure = IngestFailure.from_exception(
                    path,
                    input_kind="sgs_certificate",
                    stage="parse",
                    error=exc,
                )
                self._certificate_failures.append(failure)
                self._notes.append(f"configured input failed: {failure.note()}")
                continue
            self._certificates_parsed += 1
            matched = sum(
                1 for sample in certificate.sample_ids if _normalised(sample) in journal_ids
            )
            if matched:
                kept.append(certificate)
                self._certificates.append(f"{certificate.job} ({matched} sample(s))")
            else:
                # A certificate whose samples belong to another campaign (the SS soil series
                # shares the folder) is not this phase's assay data.
                self._foreign_certificates.append(certificate.job)
        if candidates and not self._certificates_parsed:
            raise Phase07DataError(
                f"none of {len(candidates)} configured SGS certificate candidate(s) could be "
                "parsed: " + "; ".join(failure.note() for failure in self._certificate_failures[:6])
            )
        return kept

    def _read_photos(self, ctx: RunContext, journal):
        import pandas as pd

        root = ctx.config.phase07_photo_root
        if root is None or not Path(root).is_dir():
            self._notes.append("No photograph source configured; the photo index is empty.")
            return pd.DataFrame(columns=["photo", "photo_path", "sample_id"])
        declared = (
            journal.dropna(subset=["photo_ids"])
            .groupby("sample_id")["photo_ids"]
            .apply(lambda values: "; ".join(str(value) for value in values))
            .to_dict()
            if "photo_ids" in journal.columns
            else None
        )
        photos = rock_sampling.photo_index(
            root,
            set(journal["sample_id"]),
            declared_photo_ids=declared,
        )
        self._photos_total = len(photos)
        self._photos_matched = int(photos["sample_id"].notna().sum())
        self._samples_with_photos = int(photos["sample_id"].nunique())
        return photos

    # -- products -------------------------------------------------------------------------

    def _write_master_register(self, ctx: RunContext, root: Path, journal, photos) -> Path:
        import pandas as pd

        path = (
            root
            / "02_RockChip_Channel_Float_Registers"
            / f"{ctx.config.register_prefix}_Master_Sample_Register.xlsx"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        photo_counts = (
            photos.dropna(subset=["sample_id"]).groupby("sample_id").size().rename("photo_files")
        )
        register = journal.merge(photo_counts, left_on="sample_id", right_index=True, how="left")
        register["photo_files"] = register["photo_files"].fillna(0).astype(int)
        with pd.ExcelWriter(path) as workbook:
            register.to_excel(workbook, sheet_name="sample_register", index=False)
            photos.to_excel(workbook, sheet_name="photo_index", index=False)
            channel_mask = (
                register["mode"].astype(str).str.contains("channel", case=False, na=False)
            )
            register[channel_mask].to_excel(workbook, sheet_name="channel_intervals", index=False)
        return path

    def _write_sampling_gpkg(self, ctx: RunContext, root: Path, journal, per_sample) -> Path | None:
        import geopandas as gpd

        located = journal[journal["easting"].notna() & journal["northing"].notna()]
        if located.empty:
            self._notes.append("No journal sample carries coordinates; no spatial database.")
            return None
        merged = located.merge(
            per_sample[["sample_id", "in_submission", "has_certificate"]].drop_duplicates(
                "sample_id"
            ),
            on="sample_id",
            how="left",
        )
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            merged,
            geometry=gpd.points_from_xy(merged["easting"], merged["northing"]),
            crs=f"EPSG:{ctx.config.target_epsg}",
        )
        path = (
            root
            / "02_RockChip_Channel_Float_Registers"
            / ctx.data_name(
                "Sampling_Database",
                crs_or_param=f"EPSG{ctx.config.target_epsg}",
                ext="gpkg",
            )
        )
        path.unlink(missing_ok=True)
        controls = ~qc_controls.routine_mask(frame["control_kind"])
        vector_io.write_layer(frame[~controls], path, layer="rockchip_sample_point", mode="w")
        if bool(controls.any()):
            vector_io.write_layer(frame[controls], path, layer="qaqc_sample_point", mode="a")
        return path

    def _write_location_map(self, ctx: RunContext, root: Path, journal) -> Path | None:
        from shapely.geometry import Point

        located = journal[journal["easting"].notna() & journal["northing"].notna()]
        if located.empty:
            return None
        points = tuple(
            Point(float(x), float(y))
            for x, y in zip(located["easting"], located["northing"], strict=True)
        )
        return pdf_map.write_map_pdf(
            root / "01_Sample_Planning" / f"{ctx.config.register_prefix}_Sample_Location_Map.pdf",
            title="Phase 7 Sample Locations",
            subtitle=(
                f"{len(points)} georeferenced sample(s) of {self._journal_rows} registered; "
                "configured sampling journal"
            ),
            crs_label=ctx.config.crs.target_authority,
            run_id=ctx.run_id,
            layers=(
                pdf_map.MapLayer(
                    name="Registered journal samples",
                    geometries=points,
                    stroke=(0.75, 0.15, 0.1),
                    line_width=1.2,
                ),
            ),
            notes=(
                "Machine plot of the registered sampling journal. The plot does not establish "
                "the completeness of channel intervals or other field acquisitions.",
            ),
            footer=f"{ctx.config.project.project_code} {ctx.config.project.name}",
        )

    def _write_qaqc_workbook(self, ctx: RunContext, root: Path, journal, submission) -> Path:
        import pandas as pd

        path = root / "03_QAQC_Insertion" / f"{ctx.config.register_prefix}_QAQC_Insertion_Log.xlsx"
        path.parent.mkdir(parents=True, exist_ok=True)
        certified = self._certified_values(ctx)
        with pd.ExcelWriter(path) as workbook:
            if self._insertion is not None:
                self._insertion.to_excel(workbook, sheet_name="insertion_rates", index=False)
            controls = submission[~qc_controls.routine_mask(submission["control_kind"])]
            controls.to_excel(workbook, sheet_name="submission_controls", index=False)
            journal[~qc_controls.routine_mask(journal["control_kind"])].to_excel(
                workbook, sheet_name="journal_controls", index=False
            )
            pd.DataFrame([record.__dict__ for record in certified]).to_excel(
                workbook, sheet_name="certified_values", index=False
            )
        return path

    def _certified_values(self, ctx: RunContext):
        source = ctx.config.phase07_journal_root
        if source is None:
            return ()
        if Path(source).suffix.casefold() not in {".xls", ".xlsm", ".xlsx"}:
            self._notes.append("certified CRM values were not supplied in the compiled CSV journal")
            return ()
        try:
            return qc_controls.read_certified_values(source)
        except Exception as exc:  # noqa: BLE001 - certificates absent is a reportable gap
            self._notes.append(f"certified values unavailable: {exc}")
            return ()

    def _write_submission_register(self, ctx: RunContext, root: Path, submission) -> Path:
        import pandas as pd

        path = (
            root
            / "05_Lab_Submission"
            / f"{ctx.config.register_prefix}_Lab_Submission_Register.xlsx"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        with pd.ExcelWriter(path) as workbook:
            submission.to_excel(workbook, sheet_name="submission", index=False)
            if len(submission) and "batch" in submission.columns:
                batches = (
                    submission.groupby(submission["batch"].fillna("unbatched"))
                    .agg(
                        samples=("sample_id", "size"),
                        controls=(
                            "control_kind",
                            lambda s: int((~qc_controls.routine_mask(s)).sum()),
                        ),
                    )
                    .reset_index(names="batch")
                )
                batches.to_excel(workbook, sheet_name="batches", index=False)
        return path

    def _write_custody_register(self, ctx: RunContext, root: Path, submission) -> Path:
        import pandas as pd

        path = (
            root
            / "04_Chain_of_Custody"
            / f"{ctx.config.register_prefix}_Chain_of_Custody_Register.xlsx"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        columns = [
            "batch_id",
            "sample_count",
            "collector",
            "packed_by",
            "checked_by",
            "delivered_by",
            "received_by",
            "handover_date_time",
            "seal_number",
        ]
        rows = []
        if len(submission) and "batch" in submission.columns:
            for batch, group in submission.groupby(submission["batch"].fillna("unbatched")):
                rows.append(
                    {
                        "batch_id": batch,
                        "sample_count": len(group),
                        **dict.fromkeys(columns[2:], None),
                    }
                )
        pd.DataFrame(rows, columns=columns).to_excel(path, sheet_name="custody", index=False)
        self._notes.append(
            "The generated custody register lists imported submission batches with unverified "
            "handover fields. Signed source custody records are not assessed by this phase."
        )
        return path

    def _write_assay_import(
        self, ctx: RunContext, root: Path, certificates, per_sample, extra
    ) -> Path:
        import pandas as pd

        path = (
            root / "06_Assay_Import_Preparation" / f"{ctx.config.register_prefix}_Assay_Import.xlsx"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = []
        for certificate in certificates:
            tidy = certificate.results
            tidy = tidy[~tidy["not_analysed"]]
            for record in tidy.itertuples():
                rows.append(
                    {
                        "sample_id": _normalised(str(record.sample_id)),
                        "batch_id": certificate.batch,
                        "lab_certificate": certificate.job,
                        "analyte": record.analyte,
                        "element": record.element,
                        "method": record.method,
                        "value_ppm": record.value_ppm,
                        "censored": record.censored,
                        "over_limit": record.over_limit,
                        "qaqc_type": None,
                        "validation_status": "imported-from-certificate",
                    }
                )
        imported = pd.DataFrame(rows, columns=list(_ASSAY_IMPORT_COLUMNS))
        with pd.ExcelWriter(path) as workbook:
            imported.to_excel(workbook, sheet_name="assay_import", index=False)
            imported.head(0).to_excel(workbook, sheet_name="import_template", index=False)
            per_sample.to_excel(workbook, sheet_name="reconciliation", index=False)
            extra.to_excel(workbook, sheet_name="extra_in_submission", index=False)
            pd.DataFrame(
                [failure.as_dict() for failure in self.ingest_failures()],
                columns=["source", "input_kind", "stage", "layer", "error"],
            ).to_excel(workbook, sheet_name="ingest_failures", index=False)
        return path

    def _write_report(self, ctx: RunContext, root: Path) -> Path:
        summary = self._summary or {}
        traceability = report_docx.Bullets(
            (
                f"journal samples registered: {self._journal_rows}",
                f"georeferenced: {self._georeferenced}",
                f"declared to the laboratory: {summary.get('submitted', 0)}",
                f"with a delivered certificate: {summary.get('with_certificate', 0)}",
                f"submission rows not exactly matched to the rock/channel journal: "
                f"{summary.get('extra_in_submission', 0)}",
                f"photographs on disk: {self._photos_total}, matched to a sample: "
                f"{self._photos_matched} ({self._samples_with_photos} sample(s))",
            )
        )
        gaps = report_docx.Bullets(
            (
                "Sampling modes in the imported journal: "
                + (
                    ", ".join(
                        f"{mode}: {count}" for mode, count in sorted(self._mode_counts.items())
                    )
                    or "not assessed in this run"
                )
                + ". The source register retains the mode of every record.",
                "Channel interval rows are retained where recorded. An empty interval worksheet "
                "is a schema, not evidence of archive-wide acquisition absence.",
                "Signed chain-of-custody records are not assessed by this phase. The generated "
                "custody register has unverified handover fields; it does not establish "
                "whether authoritative records exist elsewhere.",
                "Certificate coverage reflects successfully imported files and matched sample "
                "identifiers above. Unmatched or failed configured inputs remain in the notes "
                "and ingest-failure register; no unprovided certificate is presumed missing.",
            )
        )
        controls = report_docx.Paragraph(
            "QA/QC insertion, declared to the laboratory: "
            + (
                ", ".join(
                    f"{kind} {count}" for kind, count in sorted(self._submission_controls.items())
                )
                or "none"
            )
            + ". Inline journal controls: "
            + (
                ", ".join(
                    f"{kind} {count}" for kind, count in sorted(self._journal_controls.items())
                )
                or "none"
            )
            + "."
        )
        certificates = report_docx.Paragraph(
            "Certificates imported: "
            + (", ".join(self._certificates) or "none")
            + (
                f". Certificates in the folder belonging to another campaign: "
                f"{', '.join(self._foreign_certificates)}."
                if self._foreign_certificates
                else "."
            )
        )
        report = report_docx.Report(
            title="Phase 7 Sampling QA/QC Report",
            subtitle=(
                f"Project: {ctx.config.project.project_code} / {ctx.config.project.name}  |  "
                f"Licence: {ctx.config.project.license_code}  |  run {ctx.run_id}",
            ),
            sections=(
                report_docx.Section("Traceability", (traceability,)),
                report_docx.Section("QA/QC controls", (controls,)),
                report_docx.Section("Laboratory certificates", (certificates,)),
                report_docx.Section("Acquisition scope and limitations", (gaps,)),
                report_docx.Section("Notes", (report_docx.Bullets(tuple(self._notes)),)),
            ),
        )
        return report_docx.write_report(
            report,
            root / "03_QAQC_Insertion" / f"{ctx.config.data_prefix}_Sampling_QAQC_Report_v01.docx",
        )

    # -- qaqc -----------------------------------------------------------------------------

    def qaqc(self, ctx: RunContext) -> QAQCReport:
        report = new_report(self.id, self.name)
        summary = self._summary or {}
        report.add(
            "Sampling journal registered",
            "The journal parses into a register with sample identifiers.",
            decision=Decision.PASS if self._journal_rows else Decision.FAIL,
            note=f"{self._journal_rows} identified sample record(s) registered; "
            + (
                "identified channel records were imported."
                if self._channel_executed
                else "no identified channel row was imported from the configured journal."
            ),
        )
        report.add(
            "Sample identifiers unique",
            "No identifier names two places (guide 12.1).",
            decision=Decision.FAIL if self._duplicate_conflicts else Decision.PASS,
            note=(
                f"ambiguous id(s): {', '.join(self._duplicate_conflicts)}"
                if self._duplicate_conflicts
                else "every identifier resolves to one location."
            ),
        )
        report.add(
            "Certificate copies reconciled",
            "Byte-different copies of one certificate resolve to the latest-reported copy.",
            decision=Decision.PENDING if self._superseded_certificates else Decision.PASS,
            note=(
                "; ".join(self._superseded_certificates)
                + " - a person should confirm the superseded copy carries no unique results."
                if self._superseded_certificates
                else "no byte-different certificate copies encountered."
            ),
        )
        located = self._georeferenced / self._journal_rows if self._journal_rows else 0.0
        report.add(
            "Coordinates recorded",
            "Samples can be placed on the map (guide 12.2).",
            decision=Decision.PASS if located >= 0.95 else Decision.PENDING,
            note=f"{self._georeferenced} of {self._journal_rows} georeferenced ({located:.0%}).",
        )
        report.add(
            "Photographs linked",
            "Each sample carries photographic evidence (guide 12.2).",
            decision=Decision.PENDING,
            note=f"{self._photos_matched} of {self._photos_total} photograph(s) matched to "
            f"{self._samples_with_photos} registered sample(s). Indexed-file counts do not "
            "assess photograph content or the authority of unmatched records.",
        )
        meets = (
            bool(self._insertion is not None and bool(self._insertion["meets_rate"].all()))
            if self._insertion is not None and len(self._insertion)
            else False
        )
        report.add(
            "QA/QC insertion at one-in-twenty",
            "Each control kind meets the insertion rate (guide 12.3).",
            decision=Decision.PASS if meets else Decision.PENDING,
            note=", ".join(
                f"{row.control_kind} {row.inserted}/{row.required_at_one_in}"
                for row in (self._insertion.itertuples() if self._insertion is not None else ())
            )
            or "no submission controls found.",
        )
        submitted = summary.get("submitted", 0)
        extra_in_submission = summary.get("extra_in_submission", 0)
        report.add(
            "Submission reconciles with the register",
            "What was declared to the laboratory is what the journal registered (guide 12.4).",
            decision=(
                Decision.PENDING
                # Missing selected support remains pending. A selected submission that
                # contradicts delivered matching certificates fails reconciliation.
                if not self._submission_candidates
                or not (submitted or extra_in_submission or self._certificates)
                else (
                    Decision.FAIL
                    if self._submission_failures or extra_in_submission or not submitted
                    else Decision.PASS
                    if submitted == self._journal_rows
                    else Decision.PENDING
                )
            ),
            note=f"{submitted} of {self._journal_rows} journal sample(s) in the submission; "
            f"{extra_in_submission} submission row(s) do not exactly match "
            "a rock/channel journal identifier. "
            + (
                f"{self._journal_rows - submitted} journal samples have no submission record."
                if submitted < self._journal_rows
                else "Every journal sample has a submission record."
            ),
        )
        report.add(
            "Delivered certificates imported",
            "At least one successfully imported certificate contains matched campaign samples.",
            decision=Decision.PASS if self._certificates else Decision.PENDING,
            note=(
                ", ".join(self._certificates)
                if self._certificates
                else "no matching certificate was successfully imported from the configured sources."
            ),
        )
        report.add(
            "Configured submission workbooks accounted",
            "Every selected laboratory submission workbook is parsed into the combined register.",
            decision=Decision.PENDING if self._submission_failures else Decision.PASS,
            note=(
                f"DATA GAP: {self._submissions_parsed} of {self._submission_candidates} parsed; "
                + "; ".join(failure.note() for failure in self._submission_failures[:6])
                if self._submission_failures
                else (
                    f"{self._submissions_parsed} of {self._submission_candidates} parsed."
                    if self._submission_candidates
                    else "no submission workbook was selected from the configured sources."
                )
            ),
        )
        report.add(
            "Configured SGS certificate failures accounted",
            "Every SGS certificate parses or is retained as a data gap before campaign matching.",
            decision=Decision.PENDING if self._certificate_failures else Decision.PASS,
            note=(
                f"DATA GAP: {self._certificates_parsed} of "
                f"{self._certificate_candidates} parsed; "
                + "; ".join(failure.note() for failure in self._certificate_failures[:6])
                if self._certificate_failures
                else (
                    f"{self._certificates_parsed} of {self._certificate_candidates} parsed."
                    if self._certificate_candidates
                    else "no SGS certificate candidate was selected from the configured sources."
                )
            ),
        )
        return report


def _normalised(value: str) -> str:
    from mining_pipeline.core.geochemistry import sample_ids

    return sample_ids.normalise(value)


def _duplicate_ids_at_distinct_places(journal) -> list[str]:
    """Identifiers that name more than one location - ambiguous keys, reported not merged."""

    located = journal[journal["easting"].notna() & journal["northing"].notna()]
    conflicts = []
    for sample_id, group in located.groupby("sample_id"):
        if len(group) < 2:
            continue
        spread_x = group["easting"].max() - group["easting"].min()
        spread_y = group["northing"].max() - group["northing"].min()
        if max(spread_x, spread_y) > 1.0:
            conflicts.append(str(sample_id))
    return sorted(conflicts)


PHASE = Phase07RockChipSampling
