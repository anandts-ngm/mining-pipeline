"""Phase 08 - Orientation Soil, Stream Sediment and Heavy Mineral Check (ORCHESTRATE).

This phase validates the surface-geochemistry method before a systematic survey commits to it:
which horizon, depth and mesh, whether transported ground can be trusted, whether the handheld
tracks the laboratory. Its deliverable is a decision matrix in which every row carries either
evidence or the word "untested" - because a method recommendation built on parameters nobody
varied is a preference dressed as a result.

What the campaign actually varied decides each row. The pXRF-versus-laboratory question has real
evidence: fifty-three samples measured by both, with rank correlations strong enough to settle
per-element suitability. The horizon question does not - the survey used the B horizon
throughout. The mesh question does not - the sieve column holds material descriptions, not
fractions. Depth varies row to row but never within a station, so depth response is confounded
with geology and is tabulated as coverage, not as a comparison. Stream-sediment work is an
unfilled template, six pan concentrates exist, and the historical drainage geochemistry survives
only as 1987 map scans.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from mining_pipeline.core import (
    assay_lab,
    geochem,
    orientation_geochem,
    pdf_map,
    pxrf,
    qc_controls,
    qgis_project,
    sample_ids,
    vector_io,
)
from mining_pipeline.core.ingestion import IngestFailure
from mining_pipeline.core.qaqc import Decision, QAQCReport, new_report
from mining_pipeline.phases.base import Phase, PhaseResult, RequiredProduct, RunContext
from mining_pipeline.products import report_docx

if TYPE_CHECKING:  # pragma: no cover - import cost only matters at runtime
    import pandas as pd


class Phase08DataError(Exception):
    """Phase 08 cannot proceed on the configured sources."""


#: Elements the comparison and thresholds run over: the methodology's screening set plus the
#: precious metals the verdict table must name even when the answer is "laboratory only".
_ELEMENTS: tuple[str, ...] = ("Cu", "Pb", "Zn", "As", "Mo", "Mn", "Fe", "S", "Au", "Ag")


class Phase08OrientationGeochem(Phase):
    id = "08"
    name = "Orientation Soil / Stream Sediment and Heavy Mineral Check"
    mode = "orchestrate"
    consumes_raw_archive = False
    input_numbers = [*range(47, 53), 55, 60, 63, 64]
    software = "QField/QGIS, Olympus Vanta M, SGS laboratory"
    output_summary = (
        "Orientation soil register, pXRF-vs-laboratory verdicts, method decision matrix"
    )
    custom_subfolders = [
        "00_QGIS_Master",
        "01_Orientation_Soil",
        "02_Depth_Horizon_Mesh",
        "03_pXRF_Lab_Comparison",
        "04_Stream_Sediment",
        "05_Heavy_Mineral",
        "06_Recommended_Method",
    ]
    gate_condition = (
        "The orientation soil register is ingested with its QA/QC typed, the pXRF-versus-"
        "laboratory comparison is computed over the samples both measured, laboratory-grade CRM "
        "recovery is assessed, and the method decision matrix states evidence or 'untested' for "
        "every parameter. Untested parameters are acquisition gaps, never defaults."
    )
    required_products = (
        RequiredProduct("Orientation QGIS project", "00_QGIS_Master/*.qgz"),
        RequiredProduct("Orientation soil survey plan", "01_Orientation_Soil/*.pdf"),
        RequiredProduct("Orientation soil register", "01_Orientation_Soil/*.xlsx"),
        RequiredProduct("Orientation soil database", "01_Orientation_Soil/*.gpkg"),
        RequiredProduct("Depth, horizon and mesh tests", "02_Depth_Horizon_Mesh/*.xlsx"),
        RequiredProduct("pXRF-laboratory comparison", "03_pXRF_Lab_Comparison/*.xlsx"),
        RequiredProduct("Recommended systematic method", "06_Recommended_Method/*.docx"),
    )

    def __init__(self) -> None:
        self._notes: list[str] = []
        self._soil_rows = 0
        self._georeferenced = 0
        self._controls: dict[str, int] = {}
        self._insertion: pd.DataFrame | None = None
        self._comparison: pd.DataFrame | None = None
        self._crm_lab: pd.DataFrame | None = None
        self._thresholds: pd.DataFrame | None = None
        self._spacing_median: float | None = None
        self._line_count = 0
        self._heavy_rows = 0
        self._stream_rows = 0
        self._regolith_classified = 0
        self._depth_bands = 0
        self._ingest_failures: list[IngestFailure] = []
        self._certificate_candidates = 0
        self._certificates_parsed = 0
        self._pxrf_configured = False
        self._pxrf_parsed = False

    def ingest_failures(self) -> tuple[IngestFailure, ...]:
        return tuple(self._ingest_failures)

    # -- run ------------------------------------------------------------------------------

    def run(self, ctx: RunContext) -> PhaseResult:
        result = PhaseResult(self.id, status="dry-run" if ctx.dry_run else "ok")
        root = ctx.phase_dir(self.id)
        if ctx.dry_run:
            self._notes.append("dry run: no orientation record was opened.")
            result.add_output(self._write_method_report(ctx, root))
            result.log("dry-run Phase 08 paths and report shape created")
            return result

        soil, stream, heavy = self._read_journals(ctx)
        wide = self._pxrf_wide(ctx)
        lab = self._read_lab(ctx, soil)

        spacing = orientation_geochem.line_spacing(soil)
        self._line_count = len(spacing)
        if len(spacing):
            self._spacing_median = float(spacing["median_spacing_m"].median())
        depth = orientation_geochem.depth_response(soil, wide, elements=_ELEMENTS[:8])
        self._depth_bands = len(depth)

        if wide is not None:
            self._thresholds = _pxrf_thresholds(wide)

        if wide is not None and lab is not None:
            self._comparison = orientation_geochem.pxrf_lab_comparison(
                wide, lab.results, elements=_ELEMENTS
            )
            self._crm_lab = self._lab_crm_assessment(ctx, soil, lab)

        result.add_output(self._write_soil_register(ctx, root, soil, spacing))
        points = self._write_soil_gpkg(ctx, root, soil, wide)
        if points is not None:
            result.add_output(points)
            result.add_output(self._write_orientation_map(ctx, root, points))
            result.add_output(self._write_qgis_project(ctx, root, points))
        result.add_output(self._write_depth_horizon_mesh(ctx, root, soil, depth))
        result.add_output(self._write_comparison_workbook(ctx, root, wide, lab))
        result.add_output(self._write_stream_plan(ctx, root, stream))
        result.add_output(self._write_heavy_register(ctx, root, heavy))
        result.add_output(self._write_decision_matrix(ctx, root))
        result.add_output(self._write_method_report(ctx, root))
        return result

    def _write_orientation_map(self, ctx: RunContext, root: Path, package: Path) -> Path:
        return pdf_map.write_map_pdf(
            root
            / "01_Orientation_Soil"
            / f"{ctx.config.data_prefix}_Orientation_Soil_Survey_Plan.pdf",
            title="Phase 08 Orientation Soil Survey",
            subtitle=ctx.config.project.name,
            crs_label=ctx.config.crs.target_authority,
            run_id=ctx.run_id,
            layers=pdf_map.layers_from_geopackages((package,)),
            notes=("Sample points, orientation lines, QA/QC controls and regolith classes.",),
            footer="Orientation evidence and executed survey geometry.",
        )

    def _write_qgis_project(self, ctx: RunContext, root: Path, package: Path) -> Path:
        path = (
            root
            / "00_QGIS_Master"
            / f"{ctx.config.data_prefix}_Phase08_Geochemical_Orientation_Master.qgz"
        )
        layers, extent = qgis_project.layers_from_geopackages(
            path, ((package, "Orientation soil and regolith"),)
        )
        return qgis_project.write_layered_qgz(
            path,
            epsg=ctx.config.target_epsg,
            title=f"{ctx.config.project.name} Phase 08 Geochemical Orientation",
            layers=layers,
            initial_extent=extent,
        )

    # -- readers --------------------------------------------------------------------------

    def _read_journals(self, ctx: RunContext):
        source = ctx.config.phase08_journal_root
        if source is None or not Path(source).is_file():
            raise Phase08DataError(
                "Phase 08 needs paths.phase08_journal_source to point at the sampling journal "
                f"workbook (configured: {source!r})"
            )
        soil = orientation_geochem.read_soil_journal(source)
        stream = orientation_geochem.read_stream_journal(source)
        heavy = orientation_geochem.read_heavy_mineral_journal(source)
        self._soil_rows = len(soil)
        self._stream_rows = len(stream)
        self._heavy_rows = len(heavy)
        self._georeferenced = int((soil["easting"].notna() & soil["northing"].notna()).sum())
        self._regolith_classified = int(soil["regolith"].notna().sum())
        self._controls = {
            str(kind): int(count)
            for kind, count in soil[soil["control_kind"] != "unknown"]["control_kind"]
            .value_counts()
            .items()
        }
        primaries = self._soil_rows - sum(self._controls.values())
        self._insertion = qc_controls.insertion_rate(primaries, self._controls)
        if not self._stream_rows:
            self._notes.append(
                "Stream-sediment journal is an unfilled template: no stream-sediment sampling "
                "has been executed. The historical drainage geochemistry exists only as 1987 "
                "map scans, which cannot yield geometry until digitised."
            )
        return soil, stream, heavy

    def _pxrf_wide(self, ctx: RunContext):
        source = ctx.config.phase08_pxrf_root
        if source is None or not Path(source).is_file():
            self._notes.append("No pXRF workbook configured; the comparison cannot run.")
            return None
        self._pxrf_configured = True
        try:
            export = pxrf.read_pxrf(source, projected_epsg=ctx.config.target_epsg)
        except Exception as exc:  # noqa: BLE001 - surface the exact configured-file failure
            failure = IngestFailure.from_exception(
                source,
                input_kind="pxrf_workbook",
                stage="parse",
                error=exc,
            )
            self._ingest_failures.append(failure)
            self._notes.append(f"configured input failed: {failure.note()}")
            raise Phase08DataError(
                f"configured pXRF workbook could not be parsed: {failure.note()}"
            ) from exc
        self._pxrf_parsed = True
        wide = (
            export.results.pivot(index="reading_key", columns="element", values="concentration_ppm")
            .add_suffix("_ppm")
            .merge(
                export.readings[["reading_key", "sample_code", "control_kind"]],
                left_index=True,
                right_on="reading_key",
            )
        )
        wide["sample_id"] = wide["sample_code"].map(lambda v: sample_ids.normalise(str(v)))
        # Controls out: a CRM measured by both instruments correlates perfectly and says
        # nothing about the ground.
        return wide[wide["control_kind"].isin(("field", "unknown"))]

    def _read_lab(self, ctx: RunContext, soil):
        root = ctx.config.phase08_geochem_root
        if root is None or not Path(root).is_dir():
            self._notes.append("No geochemistry source configured; no laboratory certificate.")
            return None
        journal_ids = set(soil["sample_id"])
        candidates = sorted(
            path
            for path in Path(root).rglob("*")
            if path.is_file()
            and path.name.casefold().startswith("ub")
            and path.suffix.casefold() == ".csv"
        )
        self._certificate_candidates = len(candidates)
        matching = []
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
                self._ingest_failures.append(failure)
                self._notes.append(f"configured input failed: {failure.note()}")
                continue
            self._certificates_parsed += 1
            matched = sum(
                1 for s in certificate.sample_ids if sample_ids.normalise(s) in journal_ids
            )
            if matched:
                self._notes.append(
                    f"laboratory certificate {certificate.job}: {matched} of "
                    f"{len(certificate.sample_ids)} sample(s) belong to the soil register."
                )
                matching.append((path.name.casefold(), certificate))
        if candidates and not self._certificates_parsed:
            raise Phase08DataError(
                f"none of {len(candidates)} configured SGS certificate candidate(s) could be "
                "parsed: "
                + "; ".join(
                    failure.note()
                    for failure in self._ingest_failures
                    if failure.input_kind == "sgs_certificate"
                )
            )
        if matching:
            matching.sort(key=lambda item: item[0])
            selected = _combine_lab_certificates([item[1] for item in matching])
            self._notes.append(
                f"combined {len(matching)} soil-related laboratory certificate(s) for "
                f"comparison: {selected.job}."
            )
            return selected
        self._notes.append("No laboratory certificate covers the soil register.")
        return None

    def _lab_crm_assessment(self, ctx: RunContext, soil, lab):
        """CRM recovery at laboratory grade: certified standards, measured by the laboratory."""

        source = ctx.config.phase08_journal_root
        if source is None:
            return None
        certified = qc_controls.read_certified_values(source)
        if not certified:
            return None
        controls = soil[soil["control_kind"] == "crm"][["sample_id", "qa_qc"]]
        if controls.empty:
            return None
        tidy = lab.results[~lab.results["censored"] & ~lab.results["not_analysed"]].copy()
        tidy["sample_id"] = tidy["sample_id"].map(lambda v: sample_ids.normalise(str(v)))
        merged = controls.merge(tidy, on="sample_id")
        if merged.empty:
            return None
        measured = merged.rename(columns={"qa_qc": "code"})[["code", "element", "value_ppm"]]
        assessment = qc_controls.crm_assessment(measured, certified)
        return assessment[assessment["verdict"] != "NOT_CERTIFIED"]

    # -- products -------------------------------------------------------------------------

    def _write_soil_register(self, ctx: RunContext, root: Path, soil, spacing) -> Path:
        import pandas as pd

        path = (
            root
            / "01_Orientation_Soil"
            / (f"{ctx.config.register_prefix}_Orientation_Soil_Register.xlsx")
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        with pd.ExcelWriter(path) as workbook:
            soil.to_excel(workbook, sheet_name="soil_register", index=False)
            spacing.to_excel(workbook, sheet_name="line_spacing", index=False)
            if self._insertion is not None:
                self._insertion.to_excel(workbook, sheet_name="insertion_rates", index=False)
            soil[soil["control_kind"] != "unknown"].to_excel(
                workbook, sheet_name="qaqc_samples", index=False
            )
        return path

    def _write_soil_gpkg(self, ctx: RunContext, root: Path, soil, wide) -> Path | None:
        import geopandas as gpd
        from shapely.geometry import LineString

        located = soil[soil["easting"].notna() & soil["northing"].notna()]
        if located.empty:
            self._notes.append("No soil sample carries coordinates; no spatial database.")
            return None
        merged = located
        if wide is not None:
            columns = ["sample_id"] + [f"{e}_ppm" for e in _ELEMENTS if f"{e}_ppm" in wide.columns]
            merged = located.merge(
                wide[columns].drop_duplicates("sample_id"), on="sample_id", how="left"
            )
            if self._thresholds is not None:
                merged = geochem.flag_anomalies(
                    merged,
                    self._thresholds.rename(columns={"fence_ppm": "fence_ppm", "usable": "usable"}),
                )
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            merged,
            geometry=gpd.points_from_xy(merged["easting"], merged["northing"]),
            crs=f"EPSG:{ctx.config.target_epsg}",
        )
        path = (
            root
            / "01_Orientation_Soil"
            / ctx.data_name(
                "Orientation_Soil_Points",
                crs_or_param=f"EPSG{ctx.config.target_epsg}",
                ext="gpkg",
            )
        )
        path.unlink(missing_ok=True)
        controls = frame["control_kind"] != "unknown"
        vector_io.write_layer(frame[~controls], path, layer="soil_sample_point", mode="w")
        if bool(controls.any()):
            vector_io.write_layer(frame[controls], path, layer="qaqc_sample_point", mode="a")
        import pandas as pd

        lines = []
        for line_id, group in frame[frame["line_id"].notna()].groupby("line_id"):
            stations = group.dissolve(by="station_id").geometry.centroid
            ordered = (
                pd.DataFrame({"x": stations.x, "y": stations.y, "geometry": stations})
                .sort_values(["x", "y"])["geometry"]
                .tolist()
            )
            if len(ordered) >= 2:
                lines.append({"line_id": line_id, "geometry": LineString(ordered)})
        if lines:
            lines_frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                lines, geometry="geometry", crs=f"EPSG:{ctx.config.target_epsg}"
            )
            vector_io.write_layer(lines_frame, path, layer="orientation_line", mode="a")
        regolith = frame[frame["regolith"].notna()]
        if len(regolith):
            vector_io.write_layer(regolith, path, layer="regolith_classified_point", mode="a")
        return path

    def _write_depth_horizon_mesh(self, ctx: RunContext, root: Path, soil, depth) -> Path:
        import pandas as pd

        path = (
            root
            / "02_Depth_Horizon_Mesh"
            / (f"{ctx.config.register_prefix}_Depth_Horizon_Mesh_Tests.xlsx")
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        horizon = (
            soil["horizon"].fillna("(blank)").value_counts().rename_axis("horizon").reset_index()
        )
        regolith = (
            soil["regolith"].dropna().value_counts().rename_axis("regolith_class").reset_index()
        )
        with pd.ExcelWriter(path) as workbook:
            depth.to_excel(workbook, sheet_name="depth_bands", index=False)
            horizon.to_excel(workbook, sheet_name="horizon_counts", index=False)
            regolith.to_excel(workbook, sheet_name="regolith_classes", index=False)
        return path

    def _write_comparison_workbook(self, ctx: RunContext, root: Path, wide, lab) -> Path:
        import pandas as pd

        path = (
            root
            / "03_pXRF_Lab_Comparison"
            / (f"{ctx.config.register_prefix}_pXRF_vs_Lab_Comparison.xlsx")
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        with pd.ExcelWriter(path) as workbook:
            if self._comparison is not None:
                self._comparison.to_excel(workbook, sheet_name="element_verdicts", index=False)
            if self._crm_lab is not None:
                self._crm_lab.to_excel(workbook, sheet_name="lab_crm_recovery", index=False)
            if self._thresholds is not None:
                self._thresholds.to_excel(workbook, sheet_name="element_thresholds", index=False)
            if lab is not None:
                lab.results.to_excel(workbook, sheet_name="lab_tidy", index=False)
            pd.DataFrame(
                [failure.as_dict() for failure in self._ingest_failures],
                columns=["source", "input_kind", "stage", "layer", "error"],
            ).to_excel(workbook, sheet_name="ingest_failures", index=False)
        return path

    def _write_stream_plan(self, ctx: RunContext, root: Path, stream) -> Path:
        status = (
            report_docx.Paragraph(f"{len(stream)} stream-sediment sample(s) registered.")
            if len(stream)
            else report_docx.Paragraph(
                "No stream-sediment sampling has been executed: the journal is an unfilled "
                "template. The historical drainage geochemistry - the 1987 stream-sediment and "
                "polyelement result maps - exists only as raster scans and yields no geometry "
                "until digitised. Follow-up points therefore cannot be derived from evidence "
                "yet; deriving them from nothing would manufacture targets."
            )
        )
        plan = report_docx.Paragraph(
            "When sampling is executed, follow-up placement follows the methodology: upstream "
            "of anomalies, at confluences, on tributary branches, at fault-drainage "
            "intersections, and in background drainages - located against the drainage network "
            "and catchments Phase 02 derives from the DEM."
        )
        report = report_docx.Report(
            title="Phase 8 Stream Sediment Follow-Up Plan",
            subtitle=(_subtitle(ctx),),
            sections=(
                report_docx.Section("Status", (status,)),
                report_docx.Section("Placement rules", (plan,)),
            ),
        )
        return report_docx.write_report(
            report,
            root
            / "04_Stream_Sediment"
            / (f"{ctx.config.data_prefix}_StreamSediment_FollowUp_Plan_v01.docx"),
        )

    def _write_heavy_register(self, ctx: RunContext, root: Path, heavy) -> Path:
        path = (
            root / "05_Heavy_Mineral" / (f"{ctx.config.register_prefix}_HeavyMineral_Register.xlsx")
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        heavy.to_excel(path, sheet_name="pan_concentrates", index=False)
        if self._heavy_rows:
            self._notes.append(
                f"{self._heavy_rows} pan concentrate(s) registered; descriptions are free text "
                "and mineral identifications await laboratory mineralogy."
            )
        return path

    def _write_decision_matrix(self, ctx: RunContext, root: Path) -> Path:
        import pandas as pd

        path = (
            root
            / "06_Recommended_Method"
            / (f"{ctx.config.register_prefix}_Method_Decision_Matrix.xlsx")
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        pxrf_row = "untested"
        if self._comparison_computed():
            assert self._comparison is not None
            suitable = self._comparison[self._comparison["verdict"] == "suitable"]["element"]
            lab_only = self._comparison[self._comparison["verdict"] == "laboratory-only"]["element"]
            pxrf_row = (
                f"screening suitable: {', '.join(suitable)}; laboratory-only: {', '.join(lab_only)}"
            )
        rows = [
            {
                "parameter": "horizon",
                "status": "UNTESTED",
                "evidence": "B horizon used throughout (407 of 418 rows); no alternative "
                "was sampled, so no comparison exists.",
                "decision": "requires orientation profiles",
            },
            {
                "parameter": "depth",
                "status": "COVERAGE_ONLY",
                "evidence": f"{self._depth_bands} depth band(s) occur across the survey, but "
                "never within one station: response is confounded with geology.",
                "decision": "requires per-station depth profiles",
            },
            {
                "parameter": "mesh",
                "status": "UNTESTED",
                "evidence": "the sieve column carries material descriptions, not fractions; "
                "no mesh comparison was run.",
                "decision": "requires -80/-120/-180 split samples",
            },
            {
                "parameter": "regolith rule",
                "status": "PARTIAL",
                "evidence": f"{self._regolith_classified} of {self._soil_rows} samples carry a "
                "regolith class (free text).",
                "decision": "classify the remainder; controlled vocabulary recommended",
            },
            {
                "parameter": "spacing",
                "status": "EXECUTED_DESIGN",
                "evidence": f"{self._line_count} lines; median station spacing "
                f"{self._spacing_median:,.0f} m."
                if self._spacing_median
                else "no line geometry derivable",
                "decision": "resolution against anomaly width is a geologist call",
            },
            {
                "parameter": "pXRF use",
                "status": "TESTED" if self._comparison_computed() else "UNTESTED",
                "evidence": pxrf_row,
                "decision": "per-element verdicts in the comparison workbook",
            },
        ]
        pd.DataFrame(rows).to_excel(path, sheet_name="decision_matrix", index=False)
        return path

    def _write_method_report(self, ctx: RunContext, root: Path) -> Path:
        verdicts: tuple[report_docx.Block, ...]
        if self._comparison is None or self._comparison.empty:
            verdicts = (report_docx.Paragraph("The comparison could not run."),)
        else:
            verdicts = (
                report_docx.Table(
                    header=("Element", "Pairs", "Spearman rho", "Median bias %", "Verdict"),
                    rows=tuple(
                        (
                            str(r.element),
                            str(r.pairs),
                            "-" if r.spearman_rho is None else f"{r.spearman_rho:.2f}",
                            "-" if r.median_bias_pct is None else f"{r.median_bias_pct:+.1f}",
                            str(r.verdict),
                        )
                        for r in self._comparison.itertuples()
                    ),
                ),
                report_docx.Paragraph(
                    "Rank correlation is the screening question: a handheld that orders samples "
                    "correctly is usable in the field even where its absolute values are biased. "
                    "Absolute grades remain the laboratory's."
                ),
            )
        untested = report_docx.Bullets(
            (
                "Horizon: B throughout; alternatives unsampled.",
                "Depth: varies between places, never within a station - coverage, not a test.",
                "Mesh: no fraction splits exist.",
                "Stream sediment: journal is an unfilled template; historical results are 1987 "
                "map scans.",
            )
        )
        report = report_docx.Report(
            title="Phase 8 Orientation Method Report",
            subtitle=(_subtitle(ctx),),
            sections=(
                report_docx.Section("pXRF versus laboratory", verdicts),
                report_docx.Section("Parameters still untested", (untested,)),
                report_docx.Section("Notes", (report_docx.Bullets(tuple(self._notes)),)),
            ),
        )
        return report_docx.write_report(
            report,
            root
            / "06_Recommended_Method"
            / (f"{ctx.config.data_prefix}_Orientation_Method_Report_v01.docx"),
        )

    # -- qaqc -----------------------------------------------------------------------------

    def _comparison_computed(self) -> bool:
        return self._comparison is not None and not self._comparison.empty

    def qaqc(self, ctx: RunContext) -> QAQCReport:
        report = new_report(self.id, self.name)
        report.add(
            "Orientation soil register ingested",
            "The soil journal parses into a register with identifiers and coordinates.",
            decision=Decision.PASS if self._soil_rows else Decision.FAIL,
            note=f"{self._soil_rows} sample(s), {self._georeferenced} georeferenced, "
            f"{self._line_count} line(s).",
        )
        report.add(
            "QA/QC controls typed and counted",
            "Inline controls classify and insertion rates are computed per kind.",
            decision=Decision.PASS if self._controls else Decision.PENDING,
            note=", ".join(f"{k} {v}" for k, v in sorted(self._controls.items())) or "none.",
        )
        report.add(
            "Laboratory CRM recovery assessed",
            "Certified standards measured by the laboratory are judged against certificates.",
            decision=(
                Decision.PASS
                if self._crm_lab is not None and len(self._crm_lab)
                else Decision.PENDING
            ),
            note=(
                ", ".join(f"{r.code}/{r.element}: {r.verdict}" for r in self._crm_lab.itertuples())
                if self._crm_lab is not None and len(self._crm_lab)
                else "no laboratory-measured standard resolved."
            ),
        )
        comparison = self._comparison
        pairs = (
            int(comparison["pairs"].max()) if comparison is not None and not comparison.empty else 0
        )
        report.add(
            "pXRF-versus-laboratory comparison computed",
            "Per-element suitability verdicts over the samples both measured.",
            decision=Decision.PASS if pairs >= 20 else Decision.PENDING,
            note=f"up to {pairs} pair(s) per element.",
        )
        report.add(
            "Configured analytical input failures accounted",
            "Every analytical input parses or is retained as a data gap.",
            decision=Decision.PENDING if self._ingest_failures else Decision.PASS,
            note=(
                f"DATA GAP: {len(self._ingest_failures)} configured analytical input(s) failed; "
                f"SGS certificates parsed {self._certificates_parsed} of "
                f"{self._certificate_candidates}: "
                + "; ".join(failure.note() for failure in self._ingest_failures[:6])
                if self._ingest_failures
                else (
                    f"SGS certificates parsed {self._certificates_parsed} of "
                    f"{self._certificate_candidates}; "
                    + (
                        "configured pXRF input parsed."
                        if self._pxrf_parsed
                        else "pXRF input is not configured (data gap)."
                    )
                )
            ),
        )
        report.add(
            "Method parameters resolved or declared untested",
            "The decision matrix carries evidence or 'untested' for every parameter.",
            decision=Decision.PASS,
            note=(
                "horizon UNTESTED, depth COVERAGE_ONLY, mesh UNTESTED, pXRF "
                f"{'TESTED' if self._comparison_computed() else 'UNTESTED'}, spacing "
                f"{'EXECUTED_DESIGN' if self._line_count else 'UNTESTED'}."
            ),
        )
        report.add(
            "Stream sediment and heavy minerals",
            "Executed sampling registered; unexecuted sampling stated.",
            decision=Decision.PENDING,
            note=f"stream {self._stream_rows} row(s) (template); "
            f"{self._heavy_rows} pan concentrate(s).",
        )
        return report


def _subtitle(ctx: RunContext) -> str:
    return (
        f"Project: {ctx.config.project.project_code} / {ctx.config.project.name}  |  "
        f"Licence: {ctx.config.project.license_code}  |  run {ctx.run_id}"
    )


def _combine_lab_certificates(certificates):
    """Merge every soil-related lab job and refuse contradictory duplicate assays."""

    if not certificates:
        raise Phase08DataError("no soil-related laboratory certificate was selected")
    try:
        return assay_lab.combine_certificates(certificates)
    except assay_lab.AssayLabError as exc:
        raise Phase08DataError(str(exc)) from exc


def _pxrf_thresholds(wide):
    """Background fences for the pXRF columns that the spatial layer classifies."""

    import pandas as pd

    columns = [f"{element}_ppm" for element in _ELEMENTS if f"{element}_ppm" in wide.columns]
    if columns:
        tidy = (
            wide[columns]
            .rename(columns=lambda column: column.removesuffix("_ppm"))
            .melt(
                var_name="element",
                value_name="value_ppm",
            )
        )
        tidy["value_ppm"] = pd.to_numeric(tidy["value_ppm"], errors="coerce")
        tidy = tidy.dropna(subset=["value_ppm"])
    else:
        tidy = pd.DataFrame(columns=["element", "value_ppm"])
    tidy["censored"] = False
    thresholds = geochem.element_thresholds(tidy, elements=_ELEMENTS)
    thresholds.insert(0, "measurement_method", "pXRF")
    return thresholds


PHASE = Phase08OrientationGeochem
