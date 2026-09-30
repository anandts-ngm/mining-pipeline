"""Phase 09 - Systematic Soil Grid and Laboratory QA/QC (BUILD).

Phase 8 asked which method works; this phase reports where the laboratory-confirmed anomaly is.
Its dataset is the campaign's single-S soil series: 226 routine stations walked on grid lines,
259 analyses across three SGS jobs, with blind OREAS standards and field duplicates inserted
every twenty samples. Gold is absent from the assay suite by the campaign's own laboratory
strategy - a decision this phase reports as a decision, and the Tier-1 gold follow-up dispatch
as work whose results are not yet held.
The grid geometry is a reconstruction: no planned-point design was archived, so extent, lines
and spacing derive from the executed stations and every product says so. The raw handheld-XRF
export for this series lives only in the team's Google Drive; its values survive on disk inside
the team's comparison workbook, which is used here with that provenance stated.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from mining_pipeline.core.datasets.ingestion import IngestFailure
from mining_pipeline.core.geochemistry import (
    assay_lab,
    geochem,
    orientation_geochem,
    qc_controls,
    sample_ids,
    soil_grid,
)
from mining_pipeline.core.qaqc import Decision, QAQCReport, new_report
from mining_pipeline.core.spatial import vector_io
from mining_pipeline.phases.base import Phase, PhaseResult, RequiredProduct, RunContext
from mining_pipeline.products import pdf_map, qgis_project, report_docx

if TYPE_CHECKING:  # pragma: no cover - import cost only matters at runtime
    import geopandas as gpd
    import pandas as pd

    from mining_pipeline.core.geochemistry.soil_grid import ExecutedGrid


class Phase09DataError(Exception):
    """Phase 09 cannot proceed on the configured sources."""


#: Elements the methodology's single-element anomaly maps call for, minus nothing: elements the
#: laboratory never assayed (Au) simply produce no threshold and the absence is reported.
_ELEMENTS: tuple[str, ...] = ("Cu", "Au", "Ag", "Pb", "Zn", "Mo", "As", "Sb", "Bi", "W")

#: Deposit-model pathfinder suites, restricted to the assayed ICP suite. Au belongs in the
#: porphyry and epithermal associations but was not assayed; every index computed without it is
#: labelled accordingly rather than silently narrowed.
_DEPOSIT_SUITES: dict[str, tuple[str, ...]] = {
    "porphyry_cu_index": ("Cu", "Mo", "Ag"),
    "epithermal_index": ("Ag", "As", "Sb"),
    "polymetallic_vein_index": ("Pb", "Zn", "Ag", "Cu"),
    "skarn_index": ("Cu", "Fe", "W", "Mo"),
}

_BASE_REQUIRED_PRODUCTS = (
    RequiredProduct("Systematic soil grid plan", "01_Grid_Design/*.docx"),
    RequiredProduct("Soil sample points GeoPackage", "02_Field_Collection/*.gpkg"),
    RequiredProduct("Soil sample register", "02_Field_Collection/*Register*.xlsx"),
    RequiredProduct("Soil QA/QC report", "05_QAQC/*QAQC_Report*.docx"),
    RequiredProduct("Soil geochemistry QGIS project", "00_QGIS_Master/*.qgz"),
)
_LAB_REQUIRED_PRODUCTS = (RequiredProduct("Validated soil assay results", "04_Lab_Assay/*.xlsx"),)
_ANOMALY_REQUIRED_PRODUCTS = (
    RequiredProduct("Soil anomaly database", "06_Anomaly_Interpretation/*.gpkg"),
    RequiredProduct("Integrated soil anomaly map", "06_Anomaly_Interpretation/*.pdf"),
)


class Phase09SoilGrid(Phase):
    id = "09"
    name = "Systematic Soil Grid and Laboratory QA/QC"
    mode = "build"
    consumes_raw_archive = False
    input_numbers = [55, 60, 63, 64]
    software = "QGIS, Olympus Vanta M, SGS laboratory"
    output_summary = (
        "Executed grid reconstruction, validated soil assay database, laboratory QA/QC verdicts, "
        "percentile anomaly classes, corridors and updated target ranking"
    )
    custom_subfolders = [
        "00_QGIS_Master",
        "01_Grid_Design",
        "02_Field_Collection",
        "03_pXRF_Screening",
        "04_Lab_Assay",
        "05_QAQC",
        "06_Anomaly_Interpretation",
        "07_Target_Update",
        "08_Next_Actions",
    ]
    required_products = (
        *_BASE_REQUIRED_PRODUCTS,
        *_LAB_REQUIRED_PRODUCTS,
        *_ANOMALY_REQUIRED_PRODUCTS,
    )
    gate_condition = (
        "The systematic-grid register is ingested with every QC insert typed or reported "
        "untyped, the laboratory assays are validated with CRM and duplicate verdicts computed, "
        "anomaly classes follow the percentile ladder over uncensored routine values, and every "
        "absence - blanks, gold, custody, the raw handheld export - is stated as a gap, never "
        "papered over."
    )

    def __init__(self) -> None:
        self._notes: list[str] = []
        self._ingest_failures: list[IngestFailure] = []
        self._grid_rows = 0
        self._primaries = 0
        self._georeferenced = 0
        self._controls: dict[str, int] = {}
        self._untyped_inserts: tuple[str, ...] = ()
        self._insertion: pd.DataFrame | None = None
        self._grid: ExecutedGrid | None = None
        self._assayed_primaries = 0
        self._crm: pd.DataFrame | None = None
        self._duplicates: pd.DataFrame | None = None
        self._lab_repeats: pd.DataFrame | None = None
        self._repeat_certificates: tuple = ()
        self._thresholds: pd.DataFrame | None = None
        self._corridors: gpd.GeoDataFrame | None = None
        self._ranking: gpd.GeoDataFrame | None = None
        self._screening_rows = 0
        self._certificate_candidates = 0
        self._certificates_parsed = 0
        self._lab_state = "absent"

    def ingest_failures(self) -> tuple[IngestFailure, ...]:
        return tuple(self._ingest_failures)

    # -- run ------------------------------------------------------------------------------

    def run(self, ctx: RunContext) -> PhaseResult:
        result = PhaseResult(self.id, status="dry-run" if ctx.dry_run else "ok")
        root = ctx.phase_dir(self.id)
        if ctx.dry_run:
            self._notes.append("dry run: no journal or certificate was opened.")
            result.add_output(self._write_grid_plan(ctx, root))
            result.log("dry-run Phase 09 paths and report shape created")
            return result

        grid = self._read_grid_register(ctx)
        lab = self._read_lab(ctx, grid)
        qc_key = self._qc_key(ctx, grid, lab)
        grid = self._apply_qc_key(grid, qc_key)
        points = _points(grid, ctx.config.target_epsg)
        self._grid = soil_grid.executed_grid(
            points[qc_controls.routine_mask(points["control_kind"])]
        )

        validated_wide, tidy = self._validate(grid, lab)
        if lab is not None and not self._assayed_primaries:
            raise Phase09DataError(
                "a laboratory certificate covers the systematic grid but supplies no usable "
                "routine assay result"
            )
        self._thresholds = soil_grid.percentile_thresholds(
            tidy[tidy["routine"]], elements=_ELEMENTS
        )
        classified = soil_grid.classify_percentiles(validated_wide, self._thresholds)
        class_columns = tuple(
            f"{row.element}_class" for row in self._thresholds.itertuples() if row.usable
        )
        assay_points = points.merge(classified, on="sample_id", how="left")
        self._crm = self._crm_assessment(ctx, qc_key, lab)
        self._duplicates = self._duplicate_assessment(qc_key, lab)
        self._lab_repeats = self._repeat_assessment(grid, lab)
        buffer = (self._grid.median_line_separation_m or 200.0) / 2.0
        routine_points = assay_points[qc_controls.routine_mask(assay_points["control_kind"])]
        corridors = soil_grid.anomaly_corridors(routine_points, class_columns, buffer_m=buffer)
        self._corridors = soil_grid.open_directions(corridors, self._grid.extent, edge_m=buffer)

        result.add_output(self._write_grid_gpkg(ctx, root))
        result.add_output(self._write_grid_plan(ctx, root))
        result.add_output(self._write_register(ctx, root, grid, qc_key, lab))
        result.add_output(self._write_points_gpkg(ctx, root, points))
        result.add_output(self._write_screening(ctx, root))
        if lab is not None:
            result.add_output(self._write_assay_package(ctx, root, validated_wide, tidy, lab))
            assay_gpkg = self._write_assay_gpkg(ctx, root, assay_points)
            if assay_gpkg is not None:
                result.add_output(assay_gpkg)
        result.add_output(self._write_qaqc_workbook(ctx, root, qc_key))
        result.add_output(self._write_qaqc_report(ctx, root))
        has_usable_classes = bool(class_columns)
        if has_usable_classes:
            for path in self._write_anomaly_db(ctx, root, routine_points):
                result.add_output(path)
            for path in self._write_target_update(ctx, root, routine_points, class_columns):
                result.add_output(path)
        for path in self._write_next_actions(ctx, root):
            result.add_output(path)
        packages = sorted(root.rglob("*.gpkg"))
        if has_usable_classes:
            result.add_output(self._write_anomaly_map(ctx, root, packages))
        result.add_output(self._write_qgis_project(ctx, root, packages))
        self.required_products = (  # ty: ignore[invalid-assignment]
            _BASE_REQUIRED_PRODUCTS
            + (_LAB_REQUIRED_PRODUCTS if lab is not None else ())
            + (_ANOMALY_REQUIRED_PRODUCTS if has_usable_classes else ())
        )
        if lab is None:
            self._notes.append(
                "laboratory-dependent assay, anomaly and target-update products were omitted; "
                "the executed grid and field records remain complete"
            )
        elif not has_usable_classes:
            self._notes.append(
                "no analyte has enough valid routine results for percentile classes; anomaly "
                "and target-update products were omitted as a laboratory data gap"
            )
        return result

    def _write_anomaly_map(self, ctx: RunContext, root: Path, packages: list[Path]) -> Path:
        return pdf_map.write_map_pdf(
            root
            / "06_Anomaly_Interpretation"
            / f"{ctx.config.data_prefix}_Integrated_Soil_Anomaly_Map.pdf",
            title="Phase 09 Integrated Soil Anomalies",
            subtitle=ctx.config.project.name,
            crs_label=ctx.config.crs.target_authority,
            run_id=ctx.run_id,
            layers=pdf_map.layers_from_geopackages(packages),
            notes=("Executed grid, validated assays, anomaly corridors and next-stage targets.",),
            footer="Laboratory-validated systematic soil geochemistry.",
        )

    def _write_qgis_project(self, ctx: RunContext, root: Path, packages: list[Path]) -> Path:
        path = (
            root
            / "00_QGIS_Master"
            / f"{ctx.config.data_prefix}_Phase09_Soil_Geochemistry_Master.qgz"
        )
        layers, extent = qgis_project.layers_from_geopackages(
            path,
            ((package, package.parent.name.replace("_", " ")) for package in packages),
        )
        return qgis_project.write_layered_qgz(
            path,
            epsg=ctx.config.target_epsg,
            title=f"{ctx.config.project.name} Phase 09 Soil Geochemistry",
            layers=layers,
            initial_extent=extent,
        )

    # -- readers --------------------------------------------------------------------------

    def _read_grid_register(self, ctx: RunContext) -> pd.DataFrame:
        source = ctx.config.phase09_journal_root
        if source is None or not Path(source).is_file():
            raise Phase09DataError(
                "Phase 09 needs paths.phase09_journal_source to point at the sampling journal "
                f"workbook (configured: {source!r})"
            )
        soil = orientation_geochem.read_soil_journal(source)
        grid = soil_grid.grid_series(soil, pattern=ctx.config.phase09_soil_grid.series_pattern)
        if grid.empty:
            raise Phase09DataError(
                "the sampling journal holds no systematic-grid (single-S) soil series"
            )
        self._grid_rows = len(grid)
        self._georeferenced = int((grid["easting"].notna() & grid["northing"].notna()).sum())
        return grid

    def _read_lab(self, ctx: RunContext, grid: pd.DataFrame):
        root = ctx.config.phase09_lab_root
        if root is None or not Path(root).is_dir():
            self._notes.append("No laboratory source configured; assays cannot be validated.")
            self._lab_state = "absent"
            return None
        grid_ids = set(grid["sample_id"])
        harvest = assay_lab.read_certificates_under(root)
        self._certificate_candidates = len(harvest.candidates)
        for path, reason in harvest.not_certificates:
            self._notes.append(f"not a certificate, skipped: {path.name} ({reason})")
        for path, error in harvest.unreadable:
            failure = IngestFailure.from_exception(
                path, input_kind="sgs_certificate", stage="parse", error=error
            )
            self._ingest_failures.append(failure)
            self._notes.append(f"configured input failed: {failure.note()}")
        matching = []
        for certificate in harvest.certificates:
            path = certificate.source
            self._certificates_parsed += 1
            matched = sum(1 for s in certificate.sample_ids if sample_ids.normalise(s) in grid_ids)
            if matched:
                matching.append((path.name.casefold(), certificate, matched))
        if self._ingest_failures:
            self._lab_state = "invalid"
            raise Phase09DataError(
                f"{len(self._ingest_failures)} configured SGS certificate candidate(s) failed "
                "to parse: "
                + "; ".join(
                    failure.note()
                    for failure in self._ingest_failures
                    if failure.input_kind == "sgs_certificate"
                )
            )
        if not matching:
            self._notes.append("No laboratory certificate covers the systematic grid.")
            self._lab_state = "absent"
            return None
        matching.sort(key=lambda item: item[0])
        primaries, repeats = soil_grid.split_primary_and_repeat_jobs(
            [(certificate, matched) for _, certificate, matched in matching]
        )
        for certificate in primaries:
            self._notes.append(f"primary laboratory batch: {certificate.job}.")
        for certificate in repeats:
            self._notes.append(
                f"laboratory job {certificate.job} revisits grid sample(s) inside another "
                "batch: held as inter-batch lab repeats, not merged into the assay database."
            )
        self._repeat_certificates = tuple(repeats)
        if not primaries:
            self._notes.append("No primary laboratory batch covers the systematic grid.")
            self._lab_state = "absent"
            return None
        try:
            combined = assay_lab.combine_certificates(primaries)
            self._lab_state = "valid"
            return combined
        except assay_lab.AssayLabError as exc:
            self._lab_state = "invalid"
            raise Phase09DataError(str(exc)) from exc

    def _qc_key(self, ctx: RunContext, grid: pd.DataFrame, lab) -> pd.DataFrame:
        """Type every QC insert: the journal is primary, the team workbook covers its gaps.

        Three lab-reported inserts never made it into the journal's QA/QC column. Their identity
        survives only in the team's QA/QC workbook, so those rows carry their source with them.
        """

        import pandas as pd

        rows = [
            {
                "sample_id": row.sample_id,
                "kind": row.control_kind,
                "code": str(row.qa_qc),
                "typing_source": "journal",
            }
            for row in grid[~qc_controls.routine_mask(grid["control_kind"])].itertuples()
        ]
        typed = {row["sample_id"] for row in rows}
        lab_ids = set(lab.results["sample_id"].unique()) if lab is not None else set()
        primaries = set(grid.loc[qc_controls.routine_mask(grid["control_kind"]), "sample_id"])
        workbook = self._team_qaqc_workbook(ctx)
        if workbook is not None:
            # Every id the journal did not type is a candidate - including ones the register
            # currently classes as ground. A control misfiled as a station is exactly the case
            # the workbook key exists to catch.
            crm_map, duplicate_ids = workbook
            for sample_id in sorted((lab_ids | primaries) - typed):
                if sample_id in crm_map:
                    kind, code = "crm", crm_map[sample_id]
                elif sample_id in duplicate_ids:
                    kind, code = "field_duplicate", "dub"
                else:
                    continue
                rows.append(
                    {
                        "sample_id": sample_id,
                        "kind": kind,
                        "code": code,
                        "typing_source": "team_qaqc_workbook",
                    }
                )
                typed.add(sample_id)
        untyped = sorted(lab_ids - primaries - typed)
        self._untyped_inserts = tuple(untyped)
        if untyped:
            self._notes.append(
                f"{len(untyped)} laboratory insert(s) have no QC typing in any held source: "
                + ", ".join(untyped)
            )
        return pd.DataFrame(rows, columns=["sample_id", "kind", "code", "typing_source"])

    def _apply_qc_key(self, grid: pd.DataFrame, qc_key: pd.DataFrame) -> pd.DataFrame:
        """Reclassify the register from the full QC key, then count what remains as ground.

        The journal's own column misses inserts written in shorthand the reader cannot type; a
        control left classed as ground would enter thresholds as a fake station. Every typed
        insert overrides the register row, and the routine count is taken only afterwards.
        """

        grid = grid.copy()
        typed = qc_key.set_index("sample_id")["kind"]
        mask = grid["sample_id"].isin(typed.index)
        grid.loc[mask, "control_kind"] = grid.loc[mask, "sample_id"].map(typed)
        self._controls = qc_controls.control_counts(grid["control_kind"])
        self._primaries = self._grid_rows - sum(self._controls.values())
        self._insertion = qc_controls.insertion_rate(self._primaries, self._controls)
        return grid

    def _team_qaqc_workbook(self, ctx: RunContext):
        root = ctx.config.phase09_lab_root
        if root is None or not Path(root).is_dir():
            return None
        path = next(
            (
                p
                for p in sorted(Path(root).rglob("*.xlsx"))
                if "soil_lab_qaqc_workbook" in p.name.casefold()
            ),
            None,
        )
        if path is None:
            self._notes.append("No team QA/QC workbook held; workbook-typed inserts unavailable.")
            return None
        try:
            import pandas as pd

            crm = pd.read_excel(path, sheet_name="CRM_All_Results")
            pairs = pd.read_excel(path, sheet_name="Duplicate_Pairs")
        except Exception as exc:  # noqa: BLE001 - a bad workbook is a data gap, not a crash
            failure = IngestFailure.from_exception(
                path, input_kind="team_qaqc_workbook", stage="parse", error=exc
            )
            self._ingest_failures.append(failure)
            self._notes.append(f"configured input failed: {failure.note()}")
            return None
        crm_map = {
            sample_ids.normalise(str(row.Sample_ID)): str(row.CRM)
            for row in crm.drop_duplicates("Sample_ID").itertuples()
        }
        duplicate_ids = {
            sample_ids.normalise(str(value)) for value in pairs["Duplicate_ID"].dropna()
        }
        return crm_map, duplicate_ids

    # -- validation -----------------------------------------------------------------------

    def _validate(self, grid: pd.DataFrame, lab):
        """Validated assay table: ppm-standardised, censoring substituted under a stated rule."""

        primaries = set(grid.loc[qc_controls.routine_mask(grid["control_kind"]), "sample_id"])
        wide, tidy = soil_grid.validate_assays(lab, primaries)
        if lab is not None:
            self._assayed_primaries = int(tidy.loc[tidy["routine"], "sample_id"].nunique())
        return wide, tidy

    def _crm_assessment(self, ctx: RunContext, qc_key: pd.DataFrame, lab):
        source = ctx.config.phase09_journal_root
        if lab is None or source is None:
            return None
        certified = qc_controls.read_certified_values(source)
        if not certified:
            self._notes.append("No certified-value sheet resolves; CRM verdicts cannot compute.")
            return None
        crm_rows = qc_key[qc_key["kind"] == "crm"]
        if crm_rows.empty:
            return None
        tidy = lab.results[lab.results["element"].notna()].copy()
        merged = crm_rows.merge(tidy, on="sample_id")
        if merged.empty:
            return None
        # A journal cell that carries only the shorthand ("24d") must still find its
        # certificate ("Oreos 24d"): resolve a bare code to the unique certified code that
        # ends with it, and leave it alone when the match is absent or ambiguous.
        certified_codes = sorted({item.code for item in certified})

        def _canonical(code: str) -> str:
            folded = str(code).casefold()
            if any(folded == known.casefold() for known in certified_codes):
                return code
            suffix_matches = [
                known for known in certified_codes if known.casefold().endswith(f" {folded}")
            ]
            return suffix_matches[0] if len(suffix_matches) == 1 else code

        measured = merged.copy()
        measured["code"] = measured["code"].map(_canonical)
        assessment = qc_controls.crm_assessment(measured, certified)
        return assessment

    def _duplicate_assessment(self, qc_key: pd.DataFrame, lab):
        if lab is None:
            return None
        pairs = soil_grid.duplicate_pairs(qc_key, lab.results)
        return qc_controls.duplicate_rpd(pairs) if len(pairs) else None

    def _repeat_assessment(self, grid: pd.DataFrame, lab):
        """Inter-batch laboratory repeats: grid soils the lab re-ran inside other jobs."""

        if lab is None or not self._repeat_certificates:
            return None
        survey_ids = set(grid["sample_id"])
        pairs = soil_grid.repeat_pairs(lab.results, self._repeat_certificates, survey_ids)
        return qc_controls.duplicate_rpd(pairs) if len(pairs) else None

    # -- products -------------------------------------------------------------------------

    def _write_grid_gpkg(self, ctx: RunContext, root: Path) -> Path:
        assert self._grid is not None
        path = (
            root
            / "01_Grid_Design"
            / ctx.data_name(
                "Soil_Grid_Executed", crs_or_param=f"EPSG{ctx.config.target_epsg}", ext="gpkg"
            )
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        vector_io.write_layer(self._grid.extent, path, layer="grid_extent", mode="w")
        if len(self._grid.lines):
            vector_io.write_layer(self._grid.lines, path, layer="grid_line", mode="a")
        return path

    def _write_grid_plan(self, ctx: RunContext, root: Path) -> Path:
        grid = self._grid
        if grid is None:
            body: tuple[report_docx.Block, ...] = (
                report_docx.Paragraph("dry run: geometry not computed."),
            )
        else:
            body = (
                report_docx.Table(
                    header=("Property", "Executed value"),
                    rows=(
                        ("Stations", str(grid.station_count)),
                        ("Lines", str(grid.line_count)),
                        (
                            "Median station spacing",
                            _metres(grid.median_station_spacing_m),
                        ),
                        ("Median line separation", _metres(grid.median_line_separation_m)),
                        ("Median line azimuth", _degrees(grid.median_line_azimuth_deg)),
                        ("Nearest methodology design", grid.grid_type or "unclassifiable"),
                    ),
                ),
                report_docx.Paragraph(
                    "This plan is a reconstruction from the executed stations: no planned-point "
                    "design was archived, so planned-versus-actual offsets cannot be computed. "
                    "The methodology's staged designs are recon 200 x 50 m, target 100 x 25 m, "
                    "infill 50 x 25 m and vein detail 25 x 10 m; the executed grid classifies "
                    "as the nearest of these in log-space. Lines run broadly perpendicular to "
                    "the structural grain established in Phases 3-5, per the Phase 8 method "
                    "recommendation."
                ),
            )
        report = report_docx.Report(
            title="Phase 9 Systematic Soil Grid Plan (executed reconstruction)",
            subtitle=(_subtitle(ctx),),
            sections=(report_docx.Section("Executed grid", body),),
        )
        return report_docx.write_report(
            report,
            root
            / "01_Grid_Design"
            / (f"{ctx.config.data_prefix}_Systematic_Soil_Grid_Plan_v01.docx"),
        )

    def _write_register(
        self, ctx: RunContext, root: Path, grid: pd.DataFrame, qc_key: pd.DataFrame, lab
    ) -> Path:
        import pandas as pd

        path = (
            root
            / "02_Field_Collection"
            / (f"{ctx.config.register_prefix}_Soil_Sample_Register.xlsx")
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        lab_ids = set(lab.results["sample_id"].unique()) if lab is not None else set()
        reconciliation = grid[["sample_id", "control_kind"]].copy()
        reconciliation["assayed"] = reconciliation["sample_id"].isin(lab_ids)
        submission = self._read_submission_register(ctx, set(grid["sample_id"]), lab_ids)
        with pd.ExcelWriter(path) as workbook:
            grid.to_excel(workbook, sheet_name="soil_register", index=False)
            qc_key.to_excel(workbook, sheet_name="qc_key", index=False)
            if self._insertion is not None:
                self._insertion.to_excel(workbook, sheet_name="insertion_rates", index=False)
            reconciliation.to_excel(workbook, sheet_name="lab_reconciliation", index=False)
            if submission is not None:
                submission.to_excel(workbook, sheet_name="submission_register", index=False)
        return path

    def _read_submission_register(self, ctx: RunContext, register_ids: set[str], lab_ids: set[str]):
        """The dispatched-sample list, reconciled: an input the run selects must be consumed."""

        import pandas as pd

        path = self._geochem_file(ctx, "soil_sample_lab_submit")
        if path is None:
            self._notes.append("No soil submission workbook is held; dispatch unreconciled.")
            return None
        try:
            frame = pd.read_excel(path)
        except Exception as exc:  # noqa: BLE001 - a configured input that fails must show
            failure = IngestFailure.from_exception(
                path, input_kind="soil_submission_register", stage="parse", error=exc
            )
            self._ingest_failures.append(failure)
            self._notes.append(f"configured input failed: {failure.note()}")
            return None
        id_column = next(
            (column for column in frame.columns if "дугаар" in str(column).casefold()), None
        )
        if id_column is None:
            self._notes.append(f"submission workbook {path.name} carries no sample-id column.")
            return None
        submitted = frame[[id_column]].dropna().rename(columns={id_column: "submitted_id"})
        submitted["sample_id"] = submitted["submitted_id"].map(
            lambda value: sample_ids.normalise(str(value))
        )
        submitted = submitted[submitted["sample_id"].str.len() > 0]
        submitted["in_register"] = submitted["sample_id"].isin(register_ids)
        submitted["assayed"] = submitted["sample_id"].isin(lab_ids)
        self._notes.append(
            f"submission register {path.name} consumed: {len(submitted)} dispatched id(s), "
            f"{int(submitted['in_register'].sum())} in the field register, "
            f"{int(submitted['assayed'].sum())} with laboratory results. Its handover lines "
            "remain unsigned in the held copy; the custody gap stands."
        )
        return submitted

    def _write_points_gpkg(self, ctx: RunContext, root: Path, points: gpd.GeoDataFrame) -> Path:
        path = (
            root
            / "02_Field_Collection"
            / ctx.data_name(
                "Soil_Sample_Points", crs_or_param=f"EPSG{ctx.config.target_epsg}", ext="gpkg"
            )
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        located = points[points.geometry.notna()]
        controls = ~qc_controls.routine_mask(located["control_kind"])
        vector_io.write_layer(located[~controls], path, layer="soil_sample_point", mode="w")
        if bool(controls.any()):
            vector_io.write_layer(located[controls], path, layer="qaqc_sample_point", mode="a")
        regolith = located[located["regolith"].notna()]
        if len(regolith):
            vector_io.write_layer(regolith, path, layer="regolith_classified_point", mode="a")
        return path

    def _write_screening(self, ctx: RunContext, root: Path) -> Path:
        """The handheld-XRF screening register, recovered from the team comparison workbook."""

        import pandas as pd

        path = (
            root
            / "03_pXRF_Screening"
            / (f"{ctx.config.register_prefix}_pXRF_Screening_Register.xlsx")
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        screening = pd.DataFrame()
        verdicts = pd.DataFrame()
        tiers = pd.DataFrame()
        comparison = self._geochem_file(ctx, "vanta_xrf_vs_sgs_comparison_workbook")
        if comparison is not None:
            try:
                differences = pd.read_excel(comparison, sheet_name="All Differences", header=2)
                verdicts = pd.read_excel(comparison, sheet_name="Element Comparison", header=2)
            except Exception as exc:  # noqa: BLE001 - configured workbook must account
                failure = IngestFailure.from_exception(
                    comparison, input_kind="comparison_workbook", stage="parse", error=exc
                )
                self._ingest_failures.append(failure)
                self._notes.append(f"configured input failed: {failure.note()}")
            else:
                screening = (
                    differences.pivot_table(index="Sample ID", columns="Element", values="XRF_ppm")
                    .add_suffix("_ppm")
                    .reset_index()
                    .rename(columns={"Sample ID": "sample_id"})
                )
                self._screening_rows = len(screening)
        else:
            self._notes.append(
                "The raw VANTA XRF export for the grid series is not held on disk (Google "
                "Drive only); no comparison workbook substitutes for it."
            )
        dispatch = self._geochem_file(ctx, "au_pathfinder_dispatch")
        if dispatch is not None:
            try:
                tiers = pd.read_excel(dispatch, sheet_name=-1)
            except Exception as exc:  # noqa: BLE001
                failure = IngestFailure.from_exception(
                    dispatch, input_kind="au_dispatch_workbook", stage="parse", error=exc
                )
                self._ingest_failures.append(failure)
                self._notes.append(f"configured input failed: {failure.note()}")
        provenance = pd.DataFrame(
            [
                {
                    "item": "raw VANTA export (BK26_001_226_VANTA_XRF.xlsx)",
                    "status": "NOT HELD - Google Drive only; values below are recovered from "
                    "the team comparison workbook",
                },
                {
                    "item": "Tier-1 gold follow-up dispatch",
                    "status": "proposed in the dispatch workbook; no laboratory job for it is "
                    "held on disk",
                },
            ]
        )
        with pd.ExcelWriter(path) as workbook:
            screening.to_excel(workbook, sheet_name="screening_register", index=False)
            verdicts.to_excel(workbook, sheet_name="team_element_verdicts", index=False)
            tiers.to_excel(workbook, sheet_name="au_dispatch_tiers", index=False)
            provenance.to_excel(workbook, sheet_name="provenance", index=False)
        return path

    def _geochem_file(self, ctx: RunContext, stem_fragment: str) -> Path | None:
        root = ctx.config.phase09_geochem_root
        if root is None or not Path(root).is_dir():
            return None
        return next(
            (
                p
                for p in sorted(Path(root).rglob("*.xlsx"))
                if stem_fragment in p.name.casefold().replace(" ", "_")
            ),
            None,
        )

    def _write_assay_package(
        self, ctx: RunContext, root: Path, wide: pd.DataFrame, tidy: pd.DataFrame, lab
    ) -> Path:
        import pandas as pd

        path = root / "04_Lab_Assay" / (f"{ctx.config.register_prefix}_Soil_Assay_Validated.xlsx")
        path.parent.mkdir(parents=True, exist_ok=True)
        detection = pd.DataFrame(
            [
                {
                    "analyte": analyte.name,
                    "element": analyte.element,
                    "method": analyte.method,
                    "unit": analyte.unit,
                    "lower_detection_ppm": analyte.lower_detection_ppm,
                    "upper_detection_ppm": analyte.upper_detection_ppm,
                }
                for analyte in (lab.analytes if lab is not None else ())
            ]
        )
        censoring = (
            tidy.groupby("element")["censored"].agg(["sum", "count"]).reset_index()
            if len(tidy)
            else pd.DataFrame()
        )
        convention = pd.DataFrame(
            [
                {
                    "rule": "censored values",
                    "convention": "substituted at half the detection limit; the raw bound and "
                    "the censored flag are preserved in the tidy sheet",
                },
                {
                    "rule": "raw laboratory files",
                    "convention": "never modified; jobs "
                    + (lab.job if lab is not None else "(none)")
                    + " remain the analytical authority",
                },
            ]
        )
        with pd.ExcelWriter(path) as workbook:
            wide.to_excel(workbook, sheet_name="validated_wide", index=False)
            tidy.to_excel(workbook, sheet_name="assay_tidy", index=False)
            detection.to_excel(workbook, sheet_name="detection_limits", index=False)
            censoring.to_excel(workbook, sheet_name="censoring_by_element", index=False)
            convention.to_excel(workbook, sheet_name="validation_conventions", index=False)
        return path

    def _write_assay_gpkg(
        self, ctx: RunContext, root: Path, assay_points: gpd.GeoDataFrame
    ) -> Path | None:
        located = assay_points[
            assay_points.geometry.notna() & (qc_controls.routine_mask(assay_points["control_kind"]))
        ]
        if located.empty:
            self._notes.append("No georeferenced assayed sample; no spatial assay database.")
            return None
        path = (
            root
            / "04_Lab_Assay"
            / ctx.data_name(
                "Soil_Assay_Validated", crs_or_param=f"EPSG{ctx.config.target_epsg}", ext="gpkg"
            )
        )
        path.unlink(missing_ok=True)
        vector_io.write_layer(located, path, layer="soil_assay_point", mode="w")
        return path

    def _write_qaqc_workbook(self, ctx: RunContext, root: Path, qc_key: pd.DataFrame) -> Path:
        import pandas as pd

        path = root / "05_QAQC" / (f"{ctx.config.register_prefix}_Soil_QAQC_Registers.xlsx")
        path.parent.mkdir(parents=True, exist_ok=True)
        failed = pd.DataFrame()
        if self._crm is not None and len(self._crm):
            failed = self._crm[self._crm["verdict"].isin(("FAIL", "WARNING"))]
        untyped = pd.DataFrame({"sample_id": list(self._untyped_inserts)})
        blanks = pd.DataFrame(
            [
                {
                    "finding": "no blank was inserted anywhere in the 259-sample series",
                    "requirement": "the methodology asks for roughly one blank per twenty "
                    "samples; contamination through preparation is untested for this batch",
                }
            ]
        )
        with pd.ExcelWriter(path) as workbook:
            (self._crm if self._crm is not None else pd.DataFrame()).to_excel(
                workbook, sheet_name="crm_register", index=False
            )
            (self._duplicates if self._duplicates is not None else pd.DataFrame()).to_excel(
                workbook, sheet_name="field_duplicate_rpd", index=False
            )
            (self._lab_repeats if self._lab_repeats is not None else pd.DataFrame()).to_excel(
                workbook, sheet_name="lab_repeat_rpd", index=False
            )
            (self._insertion if self._insertion is not None else pd.DataFrame()).to_excel(
                workbook, sheet_name="insertion_rates", index=False
            )
            qc_key.to_excel(workbook, sheet_name="qc_key", index=False)
            failed.to_excel(workbook, sheet_name="flagged_results", index=False)
            untyped.to_excel(workbook, sheet_name="untyped_inserts", index=False)
            blanks.to_excel(workbook, sheet_name="blank_gap", index=False)
        return path

    def _write_qaqc_report(self, ctx: RunContext, root: Path) -> Path:
        crm_blocks: tuple[report_docx.Block, ...]
        if self._crm is None or not len(self._crm):
            crm_blocks = (report_docx.Paragraph("No CRM verdict could be computed."),)
        else:
            counts = self._crm["verdict"].value_counts()
            crm_blocks = (
                report_docx.Table(
                    header=("Verdict", "Standard/element pairs"),
                    rows=tuple((str(k), str(v)) for k, v in counts.items()),
                ),
                report_docx.Paragraph(
                    "Verdicts follow the certificate: inside 2SD passes, inside 3SD warns, "
                    "beyond fails. Every assessed row is in the CRM register."
                ),
            )
        duplicate_blocks: tuple[report_docx.Block, ...]
        if self._duplicates is None or not len(self._duplicates):
            duplicate_blocks = (report_docx.Paragraph("No duplicate pair could be computed."),)
        else:
            verdicts = self._duplicates["verdict"].value_counts()
            duplicate_blocks = (
                report_docx.Table(
                    header=("RPD verdict", "Element pairs"),
                    rows=tuple((str(k), str(v)) for k, v in verdicts.items()),
                ),
            )
        if self._lab_repeats is not None and len(self._lab_repeats):
            repeat_verdicts = self._lab_repeats["verdict"].value_counts()
            duplicate_blocks = (
                *duplicate_blocks,
                report_docx.Paragraph(
                    "Inter-batch laboratory repeats - grid soils the laboratory re-ran inside "
                    "the rock-chip jobs - precision bands apply only to matching methods; "
                    "inter-method RPD is descriptive: "
                    + ", ".join(f"{k} {v}" for k, v in repeat_verdicts.items())
                    + "."
                ),
            )
        gaps = report_docx.Bullets(
            (
                "No blank was inserted in this series: preparation contamination is untested.",
                "Gold was not assayed, by the campaign's laboratory strategy; the Tier-1 gold "
                "follow-up dispatch has no results on disk.",
                "Chain-of-custody forms are not held; the submission register carries "
                "unsigned handover lines.",
                f"Untyped laboratory inserts: {', '.join(self._untyped_inserts) or 'none'}.",
            )
        )
        report = report_docx.Report(
            title="Phase 9 Soil QA/QC Report",
            subtitle=(_subtitle(ctx),),
            sections=(
                report_docx.Section("CRM performance", crm_blocks),
                report_docx.Section("Field duplicate precision", duplicate_blocks),
                report_docx.Section("Scheme gaps", (gaps,)),
                report_docx.Section("Notes", (report_docx.Bullets(tuple(self._notes)),)),
            ),
        )
        return report_docx.write_report(
            report, root / "05_QAQC" / (f"{ctx.config.data_prefix}_Soil_QAQC_Report_v01.docx")
        )

    def _write_anomaly_db(
        self, ctx: RunContext, root: Path, routine_points: gpd.GeoDataFrame
    ) -> list[Path]:
        import pandas as pd

        directory = root / "06_Anomaly_Interpretation"
        directory.mkdir(parents=True, exist_ok=True)
        thresholds_path = directory / (f"{ctx.config.register_prefix}_Anomaly_Thresholds.xlsx")
        assert self._thresholds is not None
        with pd.ExcelWriter(thresholds_path) as workbook:
            self._thresholds.to_excel(workbook, sheet_name="percentile_thresholds", index=False)
        path = directory / ctx.data_name(
            "Soil_Anomaly_Database", crs_or_param=f"EPSG{ctx.config.target_epsg}", ext="gpkg"
        )
        path.unlink(missing_ok=True)
        located = routine_points[routine_points.geometry.notna()].copy()
        for name, suite in _DEPOSIT_SUITES.items():
            index = geochem.deposit_index(located, suite)
            if index is None:
                self._notes.append(
                    f"{name} not computed: a suite element is unassayed or constant."
                )
            else:
                located[name] = index
        vector_io.write_layer(located, path, layer="soil_anomaly_point", mode="w")
        if self._corridors is not None and len(self._corridors):
            vector_io.write_layer(self._corridors, path, layer="anomaly_corridor", mode="a")
        return [thresholds_path, path]

    def _write_target_update(
        self, ctx: RunContext, root: Path, routine_points: gpd.GeoDataFrame, class_columns
    ) -> list[Path]:
        import pandas as pd

        prospects = self._prospects(ctx)
        if prospects is None:
            self._notes.append(
                "Phase 04 prospect polygons are not bound to this run; the ranking update "
                "awaits a chained run."
            )
            return []
        assert self._corridors is not None
        self._ranking = soil_grid.updated_ranking(
            prospects, routine_points, self._corridors, tuple(class_columns)
        )
        path = (
            root
            / "07_Target_Update"
            / ctx.data_name(
                "Updated_Target_Ranking", crs_or_param=f"EPSG{ctx.config.target_epsg}", ext="gpkg"
            )
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        vector_io.write_layer(self._ranking, path, layer="updated_target_ranking", mode="w")
        table = path.with_suffix(".xlsx")
        pd.DataFrame(self._ranking.drop(columns="geometry")).to_excel(
            table, sheet_name="updated_ranking", index=False
        )
        return [path, table]

    def _prospects(self, ctx: RunContext):
        import geopandas as gpd

        phase04 = ctx.optional_phase_dir("04")
        if phase04 is None:
            return None
        candidates = sorted(phase04.rglob("*Prospect_Polygons*.gpkg"))
        if not candidates:
            self._notes.append("The bound Phase 04 directory holds no prospect polygons.")
            return None
        frame = gpd.read_file(candidates[0], layer="prospect_candidate_areas")
        return frame.to_crs(epsg=ctx.config.target_epsg)

    def _write_next_actions(self, ctx: RunContext, root: Path) -> list[Path]:
        import geopandas as gpd
        import pandas as pd

        directory = root / "08_Next_Actions"
        directory.mkdir(parents=True, exist_ok=True)
        outputs: list[Path] = []
        corridors = self._corridors
        assert corridors is not None and self._grid is not None
        infill = soil_grid.infill_recommendations(corridors, current_grid_type=self._grid.grid_type)
        strong = corridors[
            (corridors["max_class"].map(soil_grid.class_rank) >= soil_grid.class_rank("strong"))
            & (corridors["sample_count"] >= 3)
            & (corridors["element_suite"].str.contains(","))
        ].copy()
        strong["recommended_orientation_deg"] = (strong["orientation_deg"] + 90.0) % 180.0
        strong["design_rule"] = "trench crosses the interpreted anomaly trend"
        separation = self._grid.median_line_separation_m or 200.0
        geophysics = corridors[
            (corridors["length_m"] >= 2 * separation)
            & (corridors["element_suite"].str.contains(","))
        ].copy()
        if len(geophysics):
            sulfide = geophysics["element_suite"].str.contains("Cu|Mo|As", regex=True)
            geophysics["category"] = sulfide.map({True: "IP_RESISTIVITY", False: "MAGNETICS"})
        path = directory / ctx.data_name(
            "Next_Phase_Targets", crs_or_param=f"EPSG{ctx.config.target_epsg}", ext="gpkg"
        )
        path.unlink(missing_ok=True)
        wrote = False
        if len(corridors):
            frame = corridors.merge(
                infill[["corridor_id", "recommendation", "reason"]], on="corridor_id"
            )
            frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                frame, geometry="geometry", crs=corridors.crs
            )
            vector_io.write_layer(frame, path, layer="infill_recommendation", mode="w")
            wrote = True
        if len(strong):
            vector_io.write_layer(
                strong, path, layer="trench_candidate", mode="a" if wrote else "w"
            )
            wrote = True
        if len(geophysics):
            vector_io.write_layer(
                geophysics, path, layer="geophysics_candidate", mode="a" if wrote else "w"
            )
            wrote = True
        if wrote:
            outputs.append(path)
        table = directory / (f"{ctx.config.register_prefix}_Next_Action_Decisions.xlsx")
        with pd.ExcelWriter(table) as workbook:
            infill.to_excel(workbook, sheet_name="infill_recommendations", index=False)
            pd.DataFrame(corridors.drop(columns="geometry")).to_excel(
                workbook, sheet_name="anomaly_corridors", index=False
            )
            if self._ranking is not None:
                pd.DataFrame(self._ranking.drop(columns="geometry")).to_excel(
                    workbook, sheet_name="target_decisions", index=False
                )
        outputs.append(table)
        outputs.append(self._write_summary_report(ctx, directory))
        return outputs

    def _write_summary_report(self, ctx: RunContext, directory: Path) -> Path:
        grid = self._grid
        corridors = self._corridors
        summary = report_docx.Bullets(
            (
                f"{self._primaries} routine station(s), {sum(self._controls.values())} QC "
                f"insert(s), {self._assayed_primaries} routine sample(s) laboratory-assayed.",
                f"Executed grid: {grid.line_count if grid else 0} line(s), nearest design "
                f"{grid.grid_type if grid else 'unknown'}.",
                f"{len(corridors) if corridors is not None else 0} anomaly corridor(s) at "
                "moderate class or better.",
                "Gold: not assayed by laboratory strategy; anomaly statements exclude it.",
            )
        )
        decisions = report_docx.Paragraph(
            "Decisions per prospect are in the updated target ranking; corridor-level "
            "follow-up is in the infill, trench-candidate and geophysics-candidate layers. "
            "Advancement is supported only where an anomaly is multi-sample, multi-element, "
            "QA/QC-acceptable and consistent with the structural and rock-chip evidence."
        )
        report = report_docx.Report(
            title="Phase 9 Soil Geochemistry Summary and Next Actions",
            subtitle=(_subtitle(ctx),),
            sections=(
                report_docx.Section("Dataset", (summary,)),
                report_docx.Section("Decisions", (decisions,)),
            ),
        )
        return report_docx.write_report(
            report, directory / (f"{ctx.config.data_prefix}_Phase9_Summary_v01.docx")
        )

    # -- qaqc -----------------------------------------------------------------------------

    def qaqc(self, ctx: RunContext) -> QAQCReport:
        report = new_report(self.id, self.name)
        report.add(
            "Systematic grid register ingested",
            "The single-S soil series parses with identifiers and coordinates.",
            decision=Decision.PASS if self._grid_rows else Decision.FAIL,
            note=f"{self._grid_rows} row(s), {self._primaries} routine, "
            f"{self._georeferenced} georeferenced.",
        )
        report.add(
            "QC inserts typed",
            "Every laboratory insert resolves to CRM or duplicate, or is reported untyped.",
            decision=Decision.PENDING if self._untyped_inserts else Decision.PASS,
            note=(
                "untyped: " + ", ".join(self._untyped_inserts)
                if self._untyped_inserts
                else ", ".join(f"{k} {v}" for k, v in sorted(self._controls.items())) or "none."
            ),
        )
        report.add(
            "Laboratory assays validated",
            "Certificates parse, combine without contradiction, and standardise to ppm.",
            decision=(
                Decision.PASS
                if self._lab_state == "valid" and self._assayed_primaries
                else Decision.FAIL
                if self._lab_state == "invalid"
                else Decision.PENDING
            ),
            note=f"{self._assayed_primaries} of {self._primaries} routine sample(s) assayed; "
            f"certificates parsed {self._certificates_parsed} of "
            f"{self._certificate_candidates}; laboratory state {self._lab_state}.",
        )
        # A computed table full of adverse verdicts is not a PASS: the decision follows the
        # verdicts themselves, and adverse rows demand a person - PASS would treat laboratory
        # QA/QC failures as passable, which the automation boundary prohibits.
        crm_decision, crm_note = _verdict_decision(
            self._crm,
            "verdict",
            adverse=("WARNING", "FAIL", "UNASSESSABLE", "NOT_CERTIFIED"),
            absent="no verdict computed.",
        )
        if self._crm is not None and len(self._crm) and self._crm["verdict"].eq("FAIL").any():
            crm_decision = Decision.FAIL
        report.add(
            "CRM performance assessed",
            "Blind standards judged against certificates on the 2SD/3SD ladder; adverse "
            "verdicts await a person's review.",
            decision=crm_decision,
            note=crm_note,
        )
        duplicate_decision, duplicate_note = _verdict_decision(
            self._duplicates,
            "verdict",
            adverse=("WARNING", "INVESTIGATE"),
            absent="no pair resolved.",
        )
        report.add(
            "Field duplicate precision assessed",
            "RPD per element pair with the methodology's verdict bands; adverse verdicts "
            "await a person's review.",
            decision=duplicate_decision,
            note=duplicate_note,
        )
        repeat_decision, repeat_note = _verdict_decision(
            self._lab_repeats,
            "verdict",
            adverse=("WARNING", "INVESTIGATE"),
            absent="no inter-batch repeat resolved.",
        )
        report.add(
            "Laboratory repeats assessed",
            "Grid samples the laboratory re-ran inside other jobs, judged on RPD bands. "
            "The repeats span different analytical methods, so adverse RPD here flags a "
            "method offset for review, not necessarily a laboratory error.",
            decision=repeat_decision,
            note=repeat_note,
        )
        report.add(
            "Blank coverage",
            "The methodology asks for one blank per twenty samples.",
            decision=Decision.PENDING,
            note="DATA GAP: no blank exists anywhere in the series; preparation "
            "contamination is untested.",
        )
        report.add(
            "Anomaly classes computed",
            "Percentile ladder over uncensored routine values, per element.",
            decision=(
                Decision.PASS
                if self._thresholds is not None and bool(self._thresholds["usable"].any())
                else Decision.PENDING
            ),
            note=(
                f"{int(self._thresholds['usable'].sum())} element(s) usable; "
                f"{len(self._corridors) if self._corridors is not None else 0} corridor(s)."
                if self._thresholds is not None
                else "not computed."
            ),
        )
        report.add(
            "Target ranking updated",
            "Phase 04 prospects rescored with laboratory-validated soil evidence.",
            decision=Decision.PASS if self._ranking is not None else Decision.PENDING,
            note=(
                ", ".join(
                    f"{decision} {count}"
                    for decision, count in self._ranking["decision"].value_counts().items()
                )
                if self._ranking is not None
                else "Phase 04 polygons not bound to this run."
            ),
        )
        report.add(
            "Configured analytical input failures accounted",
            "Every analytical input parses or is retained as a data gap.",
            decision=Decision.PENDING if self._ingest_failures else Decision.PASS,
            note=(
                f"DATA GAP: {len(self._ingest_failures)} input(s) failed: "
                + "; ".join(failure.note() for failure in self._ingest_failures[:6])
                if self._ingest_failures
                else "all configured inputs parsed "
                f"(screening rows recovered: {self._screening_rows})."
            ),
        )
        report.add(
            "Gold absence stated",
            "The assay suite excludes Au by laboratory strategy; follow-up is dispatched, "
            "not resulted.",
            decision=Decision.PENDING,
            note="Tier-1 Au dispatch has no laboratory job on disk; anomaly products exclude Au.",
        )
        return report


def _verdict_decision(frame, column: str, *, adverse: tuple[str, ...], absent: str):
    """PASS only when every verdict is clean; adverse rows resolve to PENDING with counts."""

    from mining_pipeline.core.qaqc import Decision

    if frame is None or not len(frame):
        return Decision.PENDING, absent
    counts = frame[column].value_counts()
    note = ", ".join(f"{key} {value}" for key, value in counts.items())
    adverse_total = int(counts.reindex(adverse).fillna(0).sum())
    if adverse_total:
        return (
            Decision.PENDING,
            f"{note} - {adverse_total} adverse row(s) require review; adverse laboratory "
            "verdicts are never passable by computation.",
        )
    return Decision.PASS, note


def _points(grid: pd.DataFrame, epsg: int) -> gpd.GeoDataFrame:
    import geopandas as gpd

    located = grid[grid["easting"].notna() & grid["northing"].notna()]
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        located,
        geometry=gpd.points_from_xy(located["easting"], located["northing"]),
        crs=f"EPSG:{epsg}",
    )


def _metres(value: float | None) -> str:
    return f"{value:,.0f} m" if value is not None else "not derivable"


def _degrees(value: float | None) -> str:
    return f"{value:,.0f} deg" if value is not None else "not derivable"


def _subtitle(ctx: RunContext) -> str:
    return (
        f"Project: {ctx.config.project.project_code} / {ctx.config.project.name}  |  "
        f"Licence: {ctx.config.project.license_code}  |  run {ctx.run_id}"
    )


PHASE = Phase09SoilGrid
