"""Phase 06 - Recon Mapping and Portable XRF Field Screening (ORCHESTRATE).

Turns a field campaign back into a dataset. What comes off the hill is a pile of per-device
QField syncs and an instrument export, and the job here is to union them into the traverse,
observation and screening layers the guide's section 14 asks for, then say plainly how far the
QA/QC in section 7 could actually be taken.

That last part matters more than it sounds. Section 7 is built around control samples - a CRM to
prove the calibration held, a blank to prove the window is clean, a duplicate to prove the
surface was representative - and none of them can be evaluated unless the export says which
readings they are. Where it does not, this phase reports the check as unavailable rather than
computing a recovery figure against a standard nobody identified.
"""

from __future__ import annotations

import json
from pathlib import Path

from mining_pipeline.core.datasets.ingestion import IngestFailure
from mining_pipeline.core.geochemistry import pxrf
from mining_pipeline.core.geology import field_mapping
from mining_pipeline.core.qaqc import Decision, QAQCReport, new_report
from mining_pipeline.core.spatial import vector_io
from mining_pipeline.phases.base import Phase, PhaseResult, RequiredProduct, RunContext
from mining_pipeline.products import pdf_map, qgis_project, report_docx


class Phase06DataError(Exception):
    """Phase 06 cannot proceed on the configured source."""


#: Layers written to the observation package, and the merged kind each is built from.
_OBSERVATION_LAYERS: tuple[tuple[str, str], ...] = (
    ("recon_observation_point", "observation"),
    ("recon_sample_point", "sample"),
    ("recon_structure_point", "structure"),
)

#: Layers written to the traverse package.
_TRAVERSE_LAYERS: tuple[tuple[str, str], ...] = (
    ("recon_traverse_line", "track"),
    ("recon_planned_route", "plan_route"),
    ("recon_planned_point", "plan_point"),
)


class Phase06ReconPXRF(Phase):
    id = "06"
    name = "Recon Mapping and Portable XRF Field Screening"
    mode = "orchestrate"
    consumes_raw_archive = False
    input_numbers = [51, 52, 60, 63, 64]
    software = "QField/QGIS, Olympus Vanta M, Bruker Titan S1"
    output_summary = "Recon traverse, field observations, pXRF register and QA/QC report"
    custom_subfolders = [
        "00_QGIS_QField_Master",
        "01_Traverse_Planning",
        "02_Field_Mapping_Forms",
        "03_pXRF_VantaM_Primary",
        "04_pXRF_TitanS1_Duplicate_Check",
        "05_pXRF_QAQC_CRM_Blank_Duplicate",
        "06_Field_Database",
        "07_Recon_Report",
    ]
    gate_condition = (
        "Field observations and pXRF readings ingested from the acquired capture set, screened "
        "against a background-derived threshold, and every QA/QC control that the export can "
        "support evaluated."
    )
    required_products = (
        RequiredProduct("Recon traverse database", "01_Traverse_Planning/*.gpkg"),
        RequiredProduct("Field observation database", "06_Field_Database/*Observation*.gpkg"),
        RequiredProduct("pXRF screening register", "03_pXRF_VantaM_Primary/*.xlsx"),
        RequiredProduct("pXRF screening points", "03_pXRF_VantaM_Primary/*.gpkg"),
        RequiredProduct("Phase 06 QGIS project", "00_QGIS_QField_Master/*.qgz"),
        RequiredProduct("Field-validated geology map", "07_Recon_Report/*.pdf"),
        RequiredProduct("Recon mapping report", "07_Recon_Report/*.docx"),
    )

    def __init__(self) -> None:
        self._notes: list[str] = []
        self._counts: dict[str, int] = {}
        self._screening = None
        self._readings = 0
        self._georeferenced = 0
        self._instruments: tuple[str, ...] = ()
        self._controls_identifiable = False
        self._control_counts: dict[str, int] = {}
        self._unclassified = 0
        self._identifier_conflicts: dict[str, tuple[str, ...]] = {}
        self._unrecognised_layers: dict[str, int] = {}
        self._ingest_failures: list[IngestFailure] = []
        self._pxrf_candidates = 0
        self._pxrf_parsed = 0
        self._pxrf_support = 0

    def ingest_failures(self) -> tuple[IngestFailure, ...]:
        return tuple(self._ingest_failures)

    # -- run ------------------------------------------------------------------------------

    def run(self, ctx: RunContext) -> PhaseResult:
        result = PhaseResult(self.id, status="dry-run" if ctx.dry_run else "ok")
        root = ctx.phase_dir(self.id)
        if ctx.dry_run:
            # A dry run proves the tree and the report shapes without opening a capture set,
            # which on this campaign means not reading 6 GB of sync archives to learn nothing.
            self._notes.append("dry run: no capture set was opened.")
            result.add_output(self._write_qaqc_report(ctx, root))
            result.add_output(self._write_recon_report(ctx, root))
            result.log("dry-run Phase 06 paths and report shapes created")
            return result

        capture_root = ctx.config.phase06_capture_root
        dataset = None
        if capture_root is None or not Path(capture_root).is_dir():
            if not ctx.config.paths.phase06_pxrf_campaign:
                raise Phase06DataError(
                    "Phase 06 needs paths.phase06_capture_source to point at the QField archive set "
                    f"(configured: {capture_root!r})"
                )
            self._notes.append(
                "No QField captures supplied; configured pXRF campaign processed independently."
            )
            spatial_outputs = []
        else:
            dataset = self._read_campaign(ctx, Path(capture_root))
            spatial_outputs = self._write_field_packages(ctx, root, dataset)
        for path in spatial_outputs:
            result.add_output(path)

        exports = _discover_pxrf_workbooks(ctx.config.phase06_pxrf_roots)
        if exports or ctx.config.paths.phase06_pxrf_campaign:
            pxrf_outputs = self._write_pxrf_products(ctx, root, exports)
            for path in pxrf_outputs:
                result.add_output(path)
                if path.suffix.casefold() == ".gpkg":
                    spatial_outputs.append(path)
        else:
            self._notes.append(
                "No Vanta export found below the capture set; pXRF screening not attempted."
            )

        if dataset is not None and capture_root is not None:
            result.add_output(
                self._write_source_inventory(ctx, root, capture_root, dataset, exports)
            )
        result.add_output(self._write_field_map(ctx, root, spatial_outputs))
        result.add_output(self._write_qgis_project(ctx, root, spatial_outputs))
        result.add_output(self._write_qaqc_report(ctx, root))
        result.add_output(self._write_recon_report(ctx, root))
        return result

    def _write_field_map(self, ctx: RunContext, root: Path, packages: list[Path]) -> Path:
        layers = pdf_map.layers_from_geopackages(packages)
        return pdf_map.write_map_pdf(
            root
            / "07_Recon_Report"
            / f"{ctx.config.data_prefix}_Phase06_Field_Validated_Geology_Map.pdf",
            title="Phase 06 Field-Validated Geology",
            subtitle=ctx.config.project.name,
            crs_label=ctx.config.crs.target_authority,
            run_id=ctx.run_id,
            layers=layers,
            notes=("Recon observations, traverses, structures, samples and pXRF screening.",),
            footer="Automated field handoff map; source attributes remain authoritative.",
        )

    def _write_qgis_project(self, ctx: RunContext, root: Path, packages: list[Path]) -> Path:
        path = (
            root
            / "00_QGIS_QField_Master"
            / f"{ctx.config.data_prefix}_Phase06_Field_Geology_Master.qgz"
        )
        layers, extent = qgis_project.layers_from_geopackages(
            path,
            ((package, package.parent.name.replace("_", " ")) for package in packages),
        )
        if not layers:
            raise Phase06DataError("Phase 06 produced no spatial layer for its QGIS project")
        return qgis_project.write_layered_qgz(
            path,
            epsg=ctx.config.target_epsg,
            title=f"{ctx.config.project.name} Phase 06 Field Geology",
            layers=layers,
            initial_extent=extent,
        )

    def _read_campaign(self, ctx: RunContext, source: Path):
        try:
            dataset = field_mapping.read_campaign(source, target_epsg=ctx.config.target_epsg)
        except field_mapping.FieldMappingError as exc:
            self._ingest_failures.extend(exc.ingest_failures)
            for failure in exc.ingest_failures:
                self._notes.append(f"configured input failed: {failure.note()}")
            raise Phase06DataError(f"recon capture set unreadable: {exc}") from exc
        self._counts = {
            kind: dataset.count(kind)
            for kind in ("observation", "sample", "structure", "track", "plan_route")
        }
        self._notes.append(
            f"merged {len(dataset.captures)} capture database(s) from "
            f"{len({c.archive for c in dataset.captures})} archive(s): "
            + ", ".join(f"{kind} {count}" for kind, count in self._counts.items())
        )
        if dataset.duplicates:
            self._notes.append(
                "dropped repeated records carried by more than one archive: "
                + ", ".join(f"{kind} {count}" for kind, count in sorted(dataset.duplicates.items()))
            )
        self._identifier_conflicts = dataset.identifier_conflicts
        for kind, ids in sorted(dataset.identifier_conflicts.items()):
            self._notes.append(
                f"{kind}: identifier(s) {', '.join(ids)} carried by records at more than one "
                "location; both kept, but any join on that identifier is ambiguous."
            )
        self._notes.extend(dataset.reconciliation_notes())
        self._unrecognised_layers = dataset.unrecognised_layers
        if dataset.unrecognised_layers:
            top = sorted(dataset.unrecognised_layers.items(), key=lambda item: -item[1])[:6]
            self._notes.append(
                "capture layers not mapped to a recon product (reported, not ingested): "
                + ", ".join(f"{name} {count}" for name, count in top)
            )
        self._ingest_failures.extend(dataset.ingest_failures)
        for failure in dataset.ingest_failures:
            self._notes.append(f"configured input failed: {failure.note()}")
        return dataset

    def _write_field_packages(self, ctx: RunContext, root: Path, dataset) -> list[Path]:
        written: list[Path] = []
        crs = f"EPSG{ctx.config.target_epsg}"
        for description, folder, layers in (
            ("Recon_Traverse_Lines", "01_Traverse_Planning", _TRAVERSE_LAYERS),
            ("Field_Observation_Points", "06_Field_Database", _OBSERVATION_LAYERS),
        ):
            path = root / folder / ctx.data_name(description, crs_or_param=crs, ext="gpkg")
            path.unlink(missing_ok=True)
            wrote = False
            for layer, kind in layers:
                frame = dataset.layers.get(kind)
                if frame is None or frame.empty:
                    continue
                vector_io.write_layer(frame, path, layer=layer, mode="a" if wrote else "w")
                wrote = True
            if wrote:
                written.append(path)
            else:
                self._notes.append(f"{description}: no records available, package not written.")
        return written

    def _write_pxrf_products(self, ctx: RunContext, root: Path, exports: list[Path]) -> list[Path]:
        import pandas as pd

        if ctx.config.paths.phase06_pxrf_campaign:
            from mining_pipeline.phases.pxrf_campaign import write_configured_campaign

            return write_configured_campaign(self, ctx, root)

        parsed = []
        written: list[Path] = []
        self._pxrf_candidates = len(exports)
        for index, path in enumerate(exports, start=1):
            try:
                parsed.append(pxrf.read_pxrf(path, projected_epsg=ctx.config.target_epsg))
            except Exception as exc:  # noqa: BLE001 - account for the bad file and keep good ones
                try:
                    support = pxrf.read_support_workbook(path)
                except Exception:  # noqa: BLE001 - retain the original parser failure below
                    support = None
                if support is not None:
                    destination = (
                        root
                        / "05_pXRF_QAQC_CRM_Blank_Duplicate"
                        / ctx.data_name(f"pXRF_Supporting_Records_{index:02}", ext="xlsx")
                    )
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with pd.ExcelWriter(destination) as workbook:
                        for sheet, table in support.items():
                            table.to_excel(workbook, sheet_name=sheet, header=False, index=False)
                        pd.DataFrame({"source_path": [str(path.resolve())]}).to_excel(
                            workbook, sheet_name="source_provenance", index=False
                        )
                    written.append(destination)
                    self._pxrf_support += 1
                    self._notes.append(
                        f"retained {path.name}: {len(support)} sampling/QC source table(s); "
                        "excluded from instrument reading counts"
                    )
                    continue
                failure = IngestFailure.from_exception(
                    path,
                    input_kind="pxrf_workbook",
                    stage="parse",
                    error=exc,
                )
                self._ingest_failures.append(failure)
                self._notes.append(f"configured input failed: {failure.note()}")
        self._pxrf_parsed = len(parsed)
        if not parsed:
            raise Phase06DataError(
                f"none of {len(exports)} configured pXRF workbook candidate(s) could be parsed: "
                + "; ".join(failure.note() for failure in self._ingest_failures[-len(exports) :])
            )

        # Rows already carry a source-namespaced ``reading_key``; concatenating on the bare row
        # number would merge two days of readings into one and average different rocks.
        merged = pxrf.combine_exports(parsed)
        self._readings = len(merged.readings)
        self._georeferenced = merged.georeferenced
        instrument_serial = merged.readings.get("instrument_serial")
        self._instruments = (
            tuple(sorted({str(v) for v in instrument_serial.dropna().unique()}))
            if instrument_serial is not None
            else ()
        )
        # Section 7 turns on being able to tell a control reading from the ground. Both dialects
        # are searched for that label, because only one of them carries it.
        self._control_counts = {
            str(kind): int(count)
            for kind, count in merged.readings["control_kind"].value_counts().items()
        }
        self._unclassified = merged.unclassified_readings
        self._controls_identifiable = any(
            kind in self._control_counts
            for kind in (
                pxrf.ControlKind.CRM.value,
                pxrf.ControlKind.BLANK.value,
                pxrf.ControlKind.FIELD_DUPLICATE.value,
            )
        )
        self._screening = pxrf.screen_anomalies(merged)

        register = (
            root
            / "03_pXRF_VantaM_Primary"
            / ctx.data_name("pXRF_Field_Screening_Register", ext="xlsx")
        )
        register.parent.mkdir(parents=True, exist_ok=True)
        with pd.ExcelWriter(register) as workbook:
            merged.readings.to_excel(workbook, sheet_name="readings", index=False)
            merged.results.to_excel(workbook, sheet_name="results_tidy", index=False)
            merged.detection_summary().to_excel(
                workbook, sheet_name="detection_summary", index=False
            )
            self._screening.to_excel(workbook, sheet_name="screening", index=False)
        written.append(register)
        self._notes.append(
            f"pXRF register written: {self._readings} reading(s), {len(merged.elements)} element(s), "
            f"{self._georeferenced} georeferenced."
        )

        points = self._anomaly_points(ctx, root, merged, self._screening)
        if points is not None:
            written.append(points)
        return written

    def _anomaly_points(self, ctx: RunContext, root: Path, export, screening) -> Path | None:
        """The georeferenced readings, wide by element, with the screening flags attached."""

        import pandas as pd

        located = export.readings[export.readings["coordinate_source"] != "none"]
        if located.empty:
            self._notes.append(
                "No pXRF reading carries a position; the anomaly layer cannot be written."
            )
            return None
        wide = (
            export.results.pivot(index="reading_key", columns="element", values="concentration_ppm")
            .add_suffix("_ppm")
            .reset_index()
        )
        attributes = located.merge(wide, on="reading_key", how="left")
        projected = attributes["coordinate_source"] == "easting_northing"
        frame = _points_from_mixed_coordinates(attributes, projected, ctx.config.target_epsg)
        # Control readings stay on the map - where a standard was read is QA context - but they
        # can never be anomalies. The campaign's calibration coin is 316 stainless, and one such
        # reading reached this layer through the instrument's own GPS fix carrying two percent
        # molybdenum; against a ground threshold of tens of ppm it published as the strongest Mo
        # "anomaly" on the property.
        is_control = frame["control_kind"].isin({kind.value for kind in pxrf.CONTROL_KINDS})
        for row in screening.itertuples():
            column = f"{row.element}_ppm"
            # ``screenable`` rather than a null test: the threshold column is float64, so a
            # missing threshold arrives as NaN and ``is None`` never fires. An element with no
            # threshold gets a null flag, not False - "not screened" is not "not anomalous".
            if column not in frame.columns:
                continue
            if not row.screenable:
                # Typed nullable boolean, not a bare NA object column: OGR writes an object
                # column as TEXT, and a map filter comparing strings called "False" truthy is
                # exactly the kind of quiet wrongness this layer exists to avoid.
                frame[f"{row.element}_anomalous"] = pd.array([pd.NA] * len(frame), dtype="boolean")
                continue
            flags = (frame[column] > row.threshold_ppm).astype("boolean")
            flags[is_control] = pd.NA
            frame[f"{row.element}_anomalous"] = flags
        path = (
            root
            / "03_pXRF_VantaM_Primary"
            / ctx.data_name(
                "pXRF_Screening_Points", crs_or_param=f"EPSG{ctx.config.target_epsg}", ext="gpkg"
            )
        )
        vector_io.write_layer(frame, path, layer="pxrf_screening_point")
        return path

    def _write_source_inventory(
        self, ctx: RunContext, root: Path, source: Path, dataset, exports: list[Path]
    ) -> Path:
        path = (
            root
            / "02_Field_Mapping_Forms"
            / (f"{ctx.config.register_prefix}_Recon_Source_Inventory.json")
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "format_version": "1.0.0",
                    "project": ctx.config.project.name,
                    "run_id": ctx.run_id,
                    "source_root": str(source),
                    "capture_archives": sorted({c.archive.name for c in dataset.captures}),
                    "capture_databases": len(dataset.captures),
                    "geologists": sorted({c.geologist for c in dataset.captures}),
                    "record_counts": self._counts,
                    "repeated_records_dropped": dataset.duplicates,
                    "superseded_edits": dataset.superseded_edits,
                    "edit_conflicts": {k: list(v) for k, v in dataset.edit_conflicts.items()},
                    "alias_conflicts": dataset.alias_conflicts,
                    "pxrf_exports": [p.name for p in exports],
                    "pxrf_exports_parsed": self._pxrf_parsed,
                    "pxrf_support_workbooks": self._pxrf_support,
                    "pxrf_readings": self._readings,
                    "pxrf_georeferenced_readings": self._georeferenced,
                    "pxrf_instrument_serials": list(self._instruments),
                    "ingest_failures": [failure.as_dict() for failure in self._ingest_failures],
                    "limitations": [
                        "Capture archives are read in place and are not duplicated into the run.",
                        "Control samples are identified from the export's own labelling; where "
                        "the instrument recorded none, the CRM, blank and duplicate checks are "
                        "reported as unavailable rather than estimated.",
                    ],
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        return path

    def _write_qaqc_report(self, ctx: RunContext, root: Path) -> Path:
        controls: list[report_docx.Block] = []
        if self._control_counts:
            controls.append(
                report_docx.Paragraph(
                    "Reading kinds declared by the source workbooks: "
                    + ", ".join(
                        f"{kind} {count}" for kind, count in sorted(self._control_counts.items())
                    )
                    + f". {self._unclassified} reading(s) carry no QA/QC label and were screened "
                    "as ground; a mislabelled control among them would raise the background."
                )
            )
        if ctx.config.paths.phase06_pxrf_campaign and self._readings:
            controls.append(
                report_docx.Paragraph(
                    "CRM recovery, blank concentrations, duplicate RPD and insertion rates have been assessed against the configured controls and certificates. Results, missing certificates and population-specific screening thresholds are in 03_pXRF_VantaM_Primary/pXRF_Report.pdf and pXRF_Field_Screening_Register.xlsx."
                )
            )
        elif self._controls_identifiable:
            controls.append(
                report_docx.Paragraph(
                    "Control readings are identified, so CRM, blank and duplicate readings are "
                    "separated from the screened population and reported here. Recovery against "
                    "the certified values remains outstanding: the certificates are recorded in "
                    "the project sampling workbook (sheet 03_QAQC_Etalon) rather than with the "
                    "readings, and no recovery figure has been estimated in their absence."
                )
            )
        else:
            controls.append(
                report_docx.Paragraph(
                    "The export identifies no control readings - every reading is labelled with "
                    "its sequence number only, and no separate pXRF QA/QC log accompanies the "
                    "data. The CRM recovery, blank contamination and field duplicate checks "
                    "required by the methodology therefore cannot be evaluated for this campaign. "
                    "They are recorded as unavailable; no recovery or bias figure has been "
                    "estimated in their place. To close this, the field team should label control "
                    "readings on the instrument or keep a QA/QC log that maps reading numbers to "
                    "control types."
                )
            )
        if len(self._instruments) < 2:
            controls.append(
                report_docx.Paragraph(
                    "Only one instrument is present in the data, so the Vanta-versus-Titan "
                    "systematic bias comparison in section 7.5 does not apply to this campaign."
                )
            )

        screening: tuple[report_docx.Block, ...]
        if self._screening is None or self._screening.empty:
            screening = (report_docx.Paragraph("No screening was performed."),)
        else:
            screening = (
                report_docx.Table(
                    header=("Element", "Detections", "Threshold ppm", "Anomalies", "Max ppm"),
                    rows=tuple(
                        (
                            str(row.element),
                            str(row.detections),
                            (
                                f"{row.threshold_ppm:,.0f}"
                                if row.screenable
                                else f"not screened - {row.reason}"
                            ),
                            str(row.anomalies) if row.screenable else "-",
                            "-" if not row.detections else f"{row.max_ppm:,.0f}",
                        )
                        for row in self._screening.itertuples()
                    ),
                ),
                report_docx.Paragraph(
                    "Thresholds are the Tukey upper fence on log concentrations of detected "
                    "readings. Non-detects are excluded rather than substituted, so an element "
                    "detected in few readings reports no threshold instead of a misleadingly "
                    "low one."
                ),
            )

        report = report_docx.Report(
            title="Phase 6 pXRF QA/QC Report",
            subtitle=(
                f"Project: {ctx.config.project.project_code} / {ctx.config.project.name}  |  "
                f"Licence: {ctx.config.project.license_code}  |  run {ctx.run_id}",
            ),
            sections=(
                report_docx.Section(
                    "Input accounting",
                    (
                        report_docx.Paragraph(
                            f"{self._pxrf_candidates} pXRF candidates: "
                            f"{self._pxrf_parsed} parsed as instrument readings; "
                            f"{self._pxrf_support} retained as supporting sampling/QC tables. "
                            f"{len(self._ingest_failures)} capture/workbook/layer read failure(s)."
                        ),
                    ),
                ),
                report_docx.Section(
                    "Readings",
                    (
                        report_docx.Paragraph(
                            f"{self._readings} reading(s) ingested, {self._georeferenced} "
                            "carrying a position. Instrument serial(s): "
                            f"{', '.join(self._instruments) or 'not recorded'}."
                        ),
                    ),
                ),
                report_docx.Section("Control samples", tuple(controls)),
                report_docx.Section("Screening", screening),
            ),
        )
        return report_docx.write_report(
            report,
            root
            / "05_pXRF_QAQC_CRM_Blank_Duplicate"
            / (f"{ctx.config.data_prefix}_pXRF_QAQC_Report_v01.docx"),
        )

    def _write_recon_report(self, ctx: RunContext, root: Path) -> Path:
        coverage = report_docx.Bullets(
            tuple(f"{kind.replace('_', ' ')}: {count}" for kind, count in self._counts.items())
        )

        if self._screening is None or self._screening.empty:
            screening = report_docx.Paragraph("No pXRF screening was performed for this campaign.")
        else:
            anomalous = self._screening[self._screening["anomalies"] > 0]
            if anomalous.empty:
                screening = report_docx.Paragraph(
                    "No sample exceeded a usable background threshold. Elements without a "
                    "usable threshold remain unassessed."
                    if self._screening["screenable"].any()
                    else "No usable background threshold could be established. The available "
                    "readings cannot establish whether the ground is anomalous."
                )
            else:
                screening = report_docx.Paragraph(
                    "Elements carrying readings above their background threshold: "
                    + ", ".join(
                        f"{row.element} ({row.anomalies})" for row in anomalous.itertuples()
                    )
                    + "."
                )

        gold_measured = self._screening is not None and "Au" in (
            self._screening["element"].tolist()
        )
        gold = report_docx.Paragraph(
            "Portable XRF gold is not decision-grade evidence. Detection limits sit far above "
            "the concentrations that matter, the nugget effect makes a single reading "
            "unrepresentative, and matrix effects bias the result; gold must be confirmed by "
            "laboratory assay. Vector on the pathfinder association instead - As, Sb, Bi, Cu, "
            "Pb, Zn, Mn, Fe, S as the deposit model directs."
            + (
                ""
                if not gold_measured
                else " This method did report an Au channel; it is carried for completeness and "
                "must not be read as an assay."
            )
        )

        report = report_docx.Report(
            title="Phase 6 Recon Mapping Report",
            subtitle=(
                f"Project: {ctx.config.project.project_code} / {ctx.config.project.name}  |  "
                f"Licence: {ctx.config.project.license_code}  |  "
                f"CRS: {ctx.config.crs.target_authority}  |  run {ctx.run_id}",
            ),
            sections=(
                report_docx.Section("Field coverage", (coverage,)),
                report_docx.Section("Screening result", (screening,)),
                report_docx.Section("Gold", (gold,)),
                report_docx.Section("Notes", (report_docx.Bullets(tuple(self._notes)),)),
            ),
        )
        return report_docx.write_report(
            report,
            root / "07_Recon_Report" / (f"{ctx.config.data_prefix}_Recon_Mapping_Report_v01.docx"),
        )

    # -- qaqc -----------------------------------------------------------------------------

    def qaqc(self, ctx: RunContext) -> QAQCReport:
        report = new_report(self.id, self.name)
        observations = self._counts.get("observation", 0)
        report.add(
            "Field observations ingested",
            "At least one recon observation was captured and merged.",
            decision=Decision.PASS if observations else Decision.FAIL,
            note=f"{observations} observation(s), {self._counts.get('sample', 0)} sample(s), "
            f"{self._counts.get('structure', 0)} structure reading(s).",
        )
        report.add(
            "Traverse recorded",
            "A walked track or a planned route is present.",
            decision=(
                Decision.PASS
                if self._counts.get("track") or self._counts.get("plan_route")
                else Decision.FAIL
            ),
            note=f"{self._counts.get('track', 0)} track(s), "
            f"{self._counts.get('plan_route', 0)} planned route(s).",
        )
        report.add(
            "pXRF readings ingested",
            "The instrument export was parsed into a screening register.",
            decision=Decision.PASS if self._readings else Decision.FAIL,
            note=f"{self._readings} reading(s).",
        )
        report.add(
            "Configured input failures accounted",
            "Every discovered QField and pXRF candidate parses or is retained as a data gap.",
            decision=Decision.PENDING if self._ingest_failures else Decision.PASS,
            note=(
                f"DATA GAP: {len(self._ingest_failures)} failed candidate/layer read(s); "
                f"pXRF workbooks parsed {self._pxrf_parsed} of {self._pxrf_candidates}: "
                + "; ".join(failure.note() for failure in self._ingest_failures[:6])
                if self._ingest_failures
                else (
                    f"All capture candidates parsed; {self._pxrf_parsed} of "
                    f"{self._pxrf_candidates} pXRF candidates parsed as readings, "
                    f"{self._pxrf_support} retained as supporting sampling/QC tables."
                )
            ),
        )
        if self._readings:
            located = self._georeferenced / self._readings
            report.add(
                "pXRF readings carry a position",
                "Readings can be placed on the map rather than only tabulated.",
                decision=Decision.PASS if located >= 0.9 else Decision.PENDING,
                note=f"{self._georeferenced} of {self._readings} georeferenced "
                f"({located:.0%}) from surveyed eastings where present and the instrument fix "
                "otherwise; the remainder can be tabulated but not mapped.",
            )
        report.add(
            "pXRF control samples identifiable",
            "CRM, blank and duplicate readings are distinguishable in the source workbooks.",
            decision=Decision.PASS if self._controls_identifiable else Decision.PENDING,
            note=(
                "declared reading kinds: "
                + ", ".join(
                    f"{kind} {count}" for kind, count in sorted(self._control_counts.items())
                )
                + f"; {self._unclassified} unlabelled."
                if self._control_counts
                else "No control reading is identified in any configured pXRF workbook, so CRM "
                "recovery, blank contamination and duplicate repeatability cannot be evaluated. "
                "No figure has been estimated in their place."
            ),
        )
        report.add(
            "Second-instrument comparison",
            "Vanta and Titan readings compared for systematic bias.",
            decision=Decision.NA if len(self._instruments) < 2 else Decision.PENDING,
            note=f"instrument serial(s) present: {', '.join(self._instruments) or 'none'}.",
        )
        screened = 0 if self._screening is None else int(self._screening["screenable"].sum())
        report.add(
            "Anomaly screening produced",
            "Per methodology section 12.3, each screening element carries a background threshold.",
            decision=Decision.PASS if screened else Decision.FAIL,
            note=f"{screened} of {len(pxrf.SCREENING_ELEMENTS)} screening elements measured.",
        )
        return report


def _points_from_mixed_coordinates(attributes, projected, target_epsg: int):
    """Point geometry for readings positioned either in the target CRS or in lat/lon.

    A campaign usually carries both: a surveyed easting/northing where the crew recorded one, and
    the handheld's own fix where they did not. Projecting the geographic subset separately keeps
    the second kind on the map instead of discarding it, and keeps the first kind exact.
    """

    import geopandas as gpd
    import pandas as pd

    frames = []
    if bool(projected.any()):
        block = attributes[projected]
        frames.append(
            gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                block,
                geometry=gpd.points_from_xy(block["easting"], block["northing"]),
                crs=f"EPSG:{target_epsg}",
            )
        )
    geographic = ~projected
    if bool(geographic.any()):
        block = attributes[geographic]
        frames.append(
            gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                block,
                geometry=gpd.points_from_xy(block["longitude"], block["latitude"]),
                crs="EPSG:4326",
            ).to_crs(epsg=target_epsg)
        )
    combined = pd.concat(frames, ignore_index=True) if len(frames) > 1 else frames[0]
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        combined, geometry="geometry", crs=f"EPSG:{target_epsg}"
    )


def _discover_pxrf_workbooks(roots) -> list[Path]:
    """Workbooks under the configured pXRF sources, de-duplicated and ordered.

    Each root is either a directory to search or a single workbook named outright. Naming one
    outright matters: the processed QA/QC workbook does not live with the instrument exports,
    and it is the only file on this campaign that says which readings are controls.
    """

    found: list[Path] = []
    for root in roots:
        root = Path(root)
        if root.is_file():
            found.append(root)
            continue
        if not root.is_dir():
            continue
        found.extend(
            path
            for path in sorted(root.rglob("*"))
            if path.is_file() and pxrf.is_pxrf_workbook_candidate(path)
        )
    seen: set[Path] = set()
    ordered: list[Path] = []
    for path in found:
        resolved = path.resolve()
        if resolved not in seen:
            seen.add(resolved)
            ordered.append(path)
    return ordered


PHASE = Phase06ReconPXRF
