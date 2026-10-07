"""Phase 08 orientation geochemistry orchestration."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from mining_pipeline.core.datasets import raw_guard
from mining_pipeline.core.datasets.ingestion import IngestFailure
from mining_pipeline.core.geochemistry import (
    assay_lab,
    geochem,
    orientation_geochem,
    pxrf,
    qc_controls,
    sample_ids,
    soil_grid,
)
from mining_pipeline.core.qaqc import Decision, QAQCReport, new_report
from mining_pipeline.core.spatial import vector_io
from mining_pipeline.phases.base import Phase, PhaseResult, RequiredProduct, RunContext
from mining_pipeline.products import pdf_map, qgis_project, report_docx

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
        self._lab_repeats: pd.DataFrame | None = None
        self._thresholds: pd.DataFrame | None = None
        self._spacing_median: float | None = None
        self._line_count = 0
        self._heavy_rows = 0
        self._stream_rows = 0
        self._stream_routine = 0
        self._stream_assayed = 0
        self._stream_controls_measured = 0
        self._stream_lab = None
        self._stream_lab_results: pd.DataFrame | None = None
        self._stream_thresholds: pd.DataFrame | None = None
        self._regolith_classified = 0
        self._depth_bands = 0
        self._ingest_failures: list[IngestFailure] = []
        self._certificate_candidates = 0
        self._certificates_parsed = 0
        self._pxrf_configured = False
        self._pxrf_parsed = False
        self._pxrf_readings: pd.DataFrame | None = None
        self._pxrf_results: pd.DataFrame | None = None
        self._depth_readings: pd.DataFrame | None = None
        self._parsed_certificates: list = []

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
        stream, stream_assay = self._read_stream_support(ctx, stream)

        spacing = orientation_geochem.line_spacing(soil)
        self._line_count = len(spacing)
        if len(spacing):
            import pandas as pd

            measured_spacing = pd.to_numeric(spacing["median_spacing_m"], errors="coerce").dropna()
            if len(measured_spacing):
                self._spacing_median = float(measured_spacing.median())
        depth = orientation_geochem.depth_response(
            soil, self._depth_readings, elements=_ELEMENTS[:8]
        )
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
        stream_products, stream_points = self._write_stream_products(
            ctx, root, stream, stream_assay
        )
        for product in stream_products:
            result.add_output(product)
        result.add_output(self._write_stream_plan(ctx, root, stream))
        result.add_output(self._write_heavy_register(ctx, root, heavy))
        heavy_points = self._write_heavy_gpkg(ctx, root, heavy)
        if heavy_points is not None:
            result.add_output(heavy_points)
        spatial_packages = [
            (package, label)
            for package, label in (
                (points, "Orientation soil and regolith"),
                (stream_points, "Executed stream-sediment samples"),
                (heavy_points, "Heavy-mineral pan concentrates"),
            )
            if package is not None
        ]
        if points is not None:
            result.add_output(points)
        if spatial_packages:
            result.add_output(self._write_orientation_map(ctx, root, spatial_packages))
            result.add_output(self._write_qgis_project(ctx, root, spatial_packages))
        result.add_output(self._write_depth_horizon_mesh(ctx, root, soil, depth))
        result.add_output(self._write_comparison_workbook(ctx, root, wide, lab))
        result.add_output(self._write_decision_matrix(ctx, root, soil))
        result.add_output(self._write_method_report(ctx, root))
        if not self._soil_rows:
            self.required_products = tuple(  # ty: ignore[invalid-assignment]
                requirement
                for requirement in type(self).required_products
                if requirement.label != "Orientation soil database"
            )
            self._notes.append(
                "the soil-specific spatial-product requirement does not apply: the resolved "
                "orientation acquisition is stream sediment"
            )
        return result

    def _write_orientation_map(self, ctx: RunContext, root: Path, packages) -> Path:
        return pdf_map.write_map_pdf(
            root
            / "01_Orientation_Soil"
            / f"{ctx.config.data_prefix}_Orientation_Soil_Survey_Plan.pdf",
            title="Phase 08 Orientation Soil Survey",
            subtitle=ctx.config.project.name,
            crs_label=ctx.config.crs.target_authority,
            run_id=ctx.run_id,
            layers=pdf_map.layers_from_geopackages(tuple(package for package, _ in packages)),
            notes=(
                "Orientation soil, executed stream-sediment and heavy-mineral evidence where "
                "available.",
            ),
            footer="Orientation evidence and executed survey geometry.",
        )

    def _write_qgis_project(self, ctx: RunContext, root: Path, packages) -> Path:
        path = (
            root
            / "00_QGIS_Master"
            / f"{ctx.config.data_prefix}_Phase08_Geochemical_Orientation_Master.qgz"
        )
        layers, extent = qgis_project.layers_from_geopackages(path, tuple(packages))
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
        self._controls = qc_controls.control_counts(soil["control_kind"])
        primaries = self._soil_rows - sum(self._controls.values())
        self._insertion = qc_controls.insertion_rate(primaries, self._controls)
        return soil, stream, heavy

    def _read_stream_support(self, ctx: RunContext, journal_stream):
        """Use the executed stream catalogue and assays filed beside the laboratory archive."""

        import pandas as pd

        root = ctx.config.phase08_geochem_root
        if root is None or not Path(root).is_dir():
            if journal_stream.empty:
                self._notes.append("No executed stream-sediment register was resolved.")
            return journal_stream, None
        candidates = sorted(
            path
            for path in Path(root).rglob("*.xlsx")
            if path.is_file() and orientation_geochem.is_stream_support_workbook(path)
        )
        by_kind: dict[str, dict[str, Path]] = {"catalog": {}, "assay": {}}
        for path in candidates:
            kind = "assay" if "assay_compiled" in path.stem.casefold() else "catalog"
            digest = raw_guard.compute_sha256(path)
            by_kind[kind].setdefault(digest, path)
        for kind, versions in by_kind.items():
            if len(versions) > 1:
                names = "; ".join(str(path) for path in versions.values())
                raise Phase08DataError(
                    f"byte-different stream {kind} workbooks require reconciliation: {names}"
                )

        stream = journal_stream
        catalog_path = next(iter(by_kind["catalog"].values()), None)
        if catalog_path is not None:
            catalog = orientation_geochem.read_stream_catalog(catalog_path)
            if stream.empty:
                stream = catalog
            else:
                combined = pd.concat([stream, catalog], ignore_index=True, sort=False)
                conflicts = combined.groupby("sample_id")[["easting", "northing"]].nunique(
                    dropna=True
                )
                if bool((conflicts > 1).any(axis=None)):
                    sample = conflicts[(conflicts > 1).any(axis=1)].index[0]
                    raise Phase08DataError(
                        f"stream sample {sample} has conflicting catalogue coordinates"
                    )
                stream = combined.drop_duplicates("sample_id", keep="first")
            self._notes.append(
                f"executed stream catalogue ingested: {len(catalog)} sample location(s) from "
                f"{catalog_path.name}; byte-identical archive copies collapsed."
            )

        assay = None
        assay_path = next(iter(by_kind["assay"].values()), None)
        if assay_path is not None:
            assay = orientation_geochem.read_stream_assay_workbook(assay_path)
            self._stream_assayed = int(assay["sample_id"].isin(set(stream["sample_id"])).sum())
            self._notes.append(
                f"stream assay workbook ingested: {self._stream_assayed} of {len(stream)} "
                f"registered sample(s) carry analytical results."
            )
        elif (
            ctx.config.phase08_journal_root is not None
            and ctx.config.phase08_journal_root.suffix.casefold() == ".csv"
        ):
            assay = orientation_geochem.read_stream_assay_csv(ctx.config.phase08_journal_root)
            self._stream_assayed = int(assay["sample_id"].isin(set(stream["sample_id"])).sum())
            self._notes.append(
                f"stream analytical columns ingested from the configured CSV: "
                f"{self._stream_assayed} of {len(stream)} registered sample(s)."
            )
        self._stream_rows = len(stream)
        self._stream_routine = int(qc_controls.routine_mask(stream["control_kind"]).sum())
        stream_ids = set(stream["sample_id"])
        related_certificates = [
            certificate
            for certificate in self._parsed_certificates
            if any(sample_ids.normalise(value) in stream_ids for value in certificate.sample_ids)
        ]
        if related_certificates:
            frames = []
            for certificate in related_certificates:
                frame = certificate.results.copy()
                frame["sample_id"] = frame["sample_id"].map(
                    lambda value: sample_ids.normalise(str(value))
                )
                frame["source_job"] = certificate.job
                frames.append(frame)
            self._stream_lab_results = pd.concat(frames, ignore_index=True, sort=False)
            result_ids = {
                sample_ids.normalise(value)
                for value in self._stream_lab_results.loc[
                    ~self._stream_lab_results["not_analysed"], "sample_id"
                ]
            }
            routine_ids = set(
                stream.loc[qc_controls.routine_mask(stream["control_kind"]), "sample_id"]
            )
            control_ids = set(
                stream.loc[~qc_controls.routine_mask(stream["control_kind"]), "sample_id"]
            )
            self._stream_assayed = len(routine_ids & result_ids)
            self._stream_controls_measured = len(control_ids & result_ids)
            try:
                self._stream_lab = _combine_lab_certificates(related_certificates)
                jobs = self._stream_lab.job
            except Phase08DataError:
                jobs = " + ".join(certificate.job for certificate in related_certificates)
                self._notes.append(
                    "stream SGS jobs use more than one named analytical method; their "
                    "job-level results and methods are retained instead of being represented "
                    "as one homogeneous certificate"
                )
            self._notes.append(
                f"stream laboratory certificates {jobs} cover "
                f"{self._stream_assayed} of {self._stream_routine} routine sample(s) and "
                f"{self._stream_controls_measured} control sample(s)."
            )
        if not self._stream_rows:
            self._notes.append(
                "No populated stream-sediment register was found; stream products remain a "
                "genuine acquisition gap."
            )
        return stream, assay

    def _pxrf_wide(self, ctx: RunContext):
        import pandas as pd

        self._pxrf_readings = None
        self._pxrf_results = None
        self._depth_readings = None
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
        self._pxrf_readings = export.readings.copy(deep=True)
        self._pxrf_results = export.results.copy(deep=True)
        metadata = export.readings.attrs.copy()
        export = pxrf.combine_exports([export])
        wide = (
            export.results.pivot(index="reading_key", columns="element", values="concentration_ppm")
            .add_suffix("_ppm")
            .merge(
                export.readings,
                left_index=True,
                right_on="reading_key",
            )
        )
        wide = wide.reindex(
            columns=list(dict.fromkeys((*self._pxrf_readings.columns, *wide.columns)))
        )
        for field in export.results.columns:
            if field in {"reading_key", "element", "concentration_ppm"}:
                continue
            declared = export.results.pivot(index="reading_key", columns="element", values=field)
            declared.columns = [f"{element}_{field}" for element in declared.columns]
            wide = wide.merge(
                declared, left_on="reading_key", right_index=True, how="left", validate="one_to_one"
            )
        wide.attrs.update(metadata)
        wide["sample_id"] = wide["sample_code"].map(
            lambda value: (
                sample_ids.normalise(str(value)) if pd.notna(value) and str(value).strip() else None
            )
        )
        self._depth_readings = wide.copy(deep=True)
        unattributed = int(wide.sample_id.isna().sum())
        if unattributed:
            self._notes.append(
                f"{unattributed} parsed pXRF acquisition(s) lack a recognized sample identifier; "
                "original readings/results retained without a physical sample association."
            )
        # Controls out: a CRM measured by both instruments correlates perfectly and says
        # nothing about the ground.
        routine = wide[qc_controls.routine_mask(wide["control_kind"]) & wide.sample_id.notna()]
        if routine.empty:
            self._notes.append(
                "Parsed pXRF source has no attributed routine sample response; depth coverage "
                "is retained and pXRF comparison remains UNTESTED."
            )
            return None
        return routine

    def _read_lab(self, ctx: RunContext, soil):
        root = ctx.config.phase08_geochem_root
        if root is None or not Path(root).is_dir():
            self._notes.append("No geochemistry source configured; no laboratory certificate.")
            return None
        journal_ids = set(soil["sample_id"])
        candidates = sorted(
            path
            for path in Path(root).rglob("*")
            if path.is_file() and assay_lab.is_sgs_certificate_path(path)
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
            self._parsed_certificates.append(certificate)
            matched = sum(
                1 for s in certificate.sample_ids if sample_ids.normalise(s) in journal_ids
            )
            if matched:
                self._notes.append(
                    f"laboratory certificate {certificate.job}: {matched} of "
                    f"{len(certificate.sample_ids)} sample(s) belong to the soil register."
                )
                matching.append((path.name.casefold(), certificate, matched))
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
            primaries, repeats = soil_grid.split_primary_and_repeat_jobs(
                [(certificate, matched) for _, certificate, matched in matching]
            )
            if not primaries:
                self._notes.append(
                    "Only inter-batch repeats cover the soil register; no primary job."
                )
                return None
            selected = _combine_lab_certificates(primaries)
            pairs = soil_grid.repeat_pairs(selected.results, repeats, journal_ids)
            if not pairs.empty:
                self._lab_repeats = qc_controls.duplicate_rpd(pairs)
            self._notes.append(
                f"combined {len(primaries)} primary soil certificate(s): {selected.job}; "
                f"{len(repeats)} inter-batch repeat job(s), {len(pairs)} QA/QC result pair(s)."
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
        tidy = lab.results[lab.results["element"].notna()].copy()
        tidy["sample_id"] = tidy["sample_id"].map(lambda v: sample_ids.normalise(str(v)))
        merged = controls.merge(tidy, on="sample_id")
        if merged.empty:
            return None
        measured = merged.rename(columns={"qa_qc": "code"})
        assessment = qc_controls.crm_assessment(measured, certified)
        return assessment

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
            soil[~qc_controls.routine_mask(soil["control_kind"])].to_excel(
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
        controls = ~qc_controls.routine_mask(frame["control_kind"])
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
        import json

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
            for attribute, sheet in (
                ("sample_responses", "sample_responses"),
                ("sample_depth_records", "sample_depth_records"),
                ("reading_records", "response_readings"),
            ):
                depth.attrs[attribute].to_excel(workbook, sheet_name=sheet, index=False)
            if self._pxrf_readings is not None:
                self._pxrf_readings.to_excel(workbook, sheet_name="pxrf_readings", index=False)
            if self._pxrf_results is not None:
                self._pxrf_results.to_excel(workbook, sheet_name="pxrf_results", index=False)
            pd.DataFrame(
                [
                    {
                        "table": table,
                        "normalized_dataset": frame.attrs.get("normalized_dataset"),
                        "scientific_contract": json.dumps(
                            frame.attrs.get("scientific_contract"), ensure_ascii=False
                        ),
                    }
                    for table, frame in (
                        ("pxrf_readings", self._pxrf_readings),
                        ("pxrf_results", self._pxrf_results),
                    )
                    if frame is not None
                ],
                columns=["table", "normalized_dataset", "scientific_contract"],
            ).to_excel(workbook, sheet_name="source_contracts", index=False)
            pd.DataFrame(
                [
                    {
                        "policy": depth.attrs["response_policy"],
                        "qualification": "diagnostic_only",
                        "scope": "Depth workbook descriptive associations only; not a calibration or the soil screening map response policy",
                        "depth_unit_qualification": (
                            "Depth numbers remain unconverted in their source numeric scale. "
                            "Original headers and source-declared units, where available, "
                            "are retained in sample_depth_records and are unvalidated. "
                            "The physical sampling-depth scale requires field confirmation "
                            "before comparing depths across sources or designing profiles."
                        ),
                    }
                ]
            ).to_excel(workbook, sheet_name="response_policy", index=False)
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
            comparison = (
                self._comparison
                if self._comparison is not None
                else pd.DataFrame(
                    columns=(
                        "element",
                        "pairs",
                        "spearman_rho",
                        "median_bias_pct",
                        "verdict",
                        "criterion",
                    )
                )
            )
            comparison.to_excel(workbook, sheet_name="element_verdicts", index=False)
            if self._crm_lab is not None:
                self._crm_lab.to_excel(workbook, sheet_name="lab_crm_recovery", index=False)
            if self._lab_repeats is not None:
                self._lab_repeats.to_excel(
                    workbook, sheet_name="lab_interbatch_repeats", index=False
                )
            if self._thresholds is not None:
                self._thresholds.to_excel(workbook, sheet_name="element_thresholds", index=False)
            if lab is not None:
                lab.results.to_excel(workbook, sheet_name="lab_tidy", index=False)
            pd.DataFrame(
                [failure.as_dict() for failure in self._ingest_failures],
                columns=["source", "input_kind", "stage", "layer", "error"],
            ).to_excel(workbook, sheet_name="ingest_failures", index=False)
        return path

    def _write_stream_products(self, ctx: RunContext, root: Path, stream, assay):
        import geopandas as gpd
        import pandas as pd

        if stream.empty:
            return [], None
        merged, thresholds = orientation_geochem.merge_stream_assays(
            stream, self._stream_lab_results, assay
        )
        if not thresholds.empty:
            self._stream_thresholds = thresholds

        workbook_path = (
            root
            / "04_Stream_Sediment"
            / f"{ctx.config.register_prefix}_Stream_Sediment_Register.xlsx"
        )
        workbook_path.parent.mkdir(parents=True, exist_ok=True)
        with pd.ExcelWriter(workbook_path) as workbook:
            merged.to_excel(workbook, sheet_name="stream_register", index=False)
            if assay is not None:
                assay.to_excel(workbook, sheet_name="assay_wide", index=False)
            if self._stream_lab_results is not None:
                self._stream_lab_results.to_excel(
                    workbook, sheet_name="lab_certificate_tidy", index=False
                )
            if not thresholds.empty:
                thresholds.to_excel(workbook, sheet_name="element_thresholds", index=False)

        located = merged[merged["easting"].notna() & merged["northing"].notna()].copy()
        if located.empty:
            self._notes.append(
                "The stream catalogue has no usable coordinates; its register is tabular only."
            )
            return [workbook_path], None
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            located,
            geometry=gpd.points_from_xy(located["easting"], located["northing"]),
            crs=f"EPSG:{ctx.config.target_epsg}",
        )
        package_path = (
            root
            / "04_Stream_Sediment"
            / ctx.data_name(
                "Stream_Sediment_Points",
                crs_or_param=f"EPSG{ctx.config.target_epsg}",
                ext="gpkg",
            )
        )
        package_path.unlink(missing_ok=True)
        vector_io.write_layer(frame, package_path, layer="stream_sediment_sample_point")
        return [workbook_path, package_path], package_path

    def _write_stream_plan(self, ctx: RunContext, root: Path, stream) -> Path:
        status = (
            report_docx.Paragraph(
                f"{len(stream)} executed stream-sediment sample(s) registered; "
                f"{self._stream_assayed} of {self._stream_routine} routine samples carry "
                "laboratory results. Point geometry and per-element background screening are "
                "delivered. Catchment delineation remains dependent on a bound drainage/DEM "
                "product."
            )
            if len(stream)
            else report_docx.Paragraph(
                "No identified stream-sediment samples were registered from the configured "
                "journal. This phase does not assess acquisitions or historical records "
                "outside those sources. No evidence-based follow-up points were generated "
                "from this empty register."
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

    def _write_heavy_gpkg(self, ctx: RunContext, root: Path, heavy) -> Path | None:
        import geopandas as gpd

        located = heavy[heavy["easting"].notna() & heavy["northing"].notna()].copy()
        if located.empty:
            return None
        located["evidence_state"] = "field description; mineralogy pending"
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            located,
            geometry=gpd.points_from_xy(located["easting"], located["northing"]),
            crs=f"EPSG:{ctx.config.target_epsg}",
        )
        path = (
            root
            / "05_Heavy_Mineral"
            / ctx.data_name(
                "Heavy_Mineral_Pan_Points",
                crs_or_param=f"EPSG{ctx.config.target_epsg}",
                ext="gpkg",
            )
        )
        path.unlink(missing_ok=True)
        vector_io.write_layer(frame, path, layer="heavy_mineral_sample_point")
        return path

    def _write_decision_matrix(self, ctx: RunContext, root: Path, soil) -> Path:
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
        horizons = soil["horizon"].dropna().astype(str).str.strip().value_counts()
        horizon_evidence = (
            "; ".join(f"{name}: {count}" for name, count in horizons.items())
            if len(horizons)
            else "no horizon recorded"
        )
        rows = [
            {
                "parameter": "horizon",
                "status": "UNTESTED",
                "evidence": f"{horizon_evidence}; controlled alternative-horizon responses "
                "are not evaluated by this workflow.",
                "decision": "requires orientation profiles",
            },
            {
                "parameter": "depth",
                "status": "COVERAGE_ONLY",
                "evidence": f"{self._depth_bands} recorded depth band(s). Distribution and "
                "cross-location associations do not establish a controlled depth response; "
                "paired station profiles are not evaluated by this workflow.",
                "decision": "requires per-station depth profiles",
            },
            {
                "parameter": "mesh",
                "status": "UNTESTED",
                "evidence": "Recorded sieve values are retained in the source register. "
                "Comparable split-sample responses are not evaluated by this workflow.",
                "decision": "requires -80/-120/-180 split samples",
            },
            {
                "parameter": "regolith rule",
                "status": "PARTIAL" if self._regolith_classified else "UNTESTED",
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
                "Horizon: recorded counts are in the horizon workbook. Controlled "
                "alternative-horizon responses are not evaluated by this workflow.",
                "Depth: recorded bands and signal associations describe coverage. Controlled "
                "paired-station responses are not evaluated by this workflow.",
                "Mesh: source sieve records are retained. Comparable split-sample responses "
                "are not evaluated by this workflow.",
                (
                    f"Stream sediment: {self._stream_rows} executed location(s), "
                    f"{self._stream_assayed} of {self._stream_routine} routine samples with "
                    "laboratory assays; catchment analysis awaits a bound drainage/DEM product."
                    if self._stream_rows
                    else "Stream sediment: no executed register resolved."
                ),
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
        media_rows = self._soil_rows + self._stream_rows + self._heavy_rows
        report.add(
            "Resolved orientation acquisition registered",
            "At least one configured orientation medium contains acquired sample records.",
            decision=Decision.PASS if media_rows else Decision.FAIL,
            note=(
                f"soil {self._soil_rows}, stream {self._stream_rows}, heavy mineral "
                f"{self._heavy_rows} sample(s)."
            ),
        )
        report.add(
            "Orientation soil register ingested",
            "The soil journal parses into a register with identifiers and coordinates.",
            decision=Decision.PASS if self._soil_rows else Decision.PENDING,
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
                Decision.FAIL
                if self._crm_lab is not None
                and len(self._crm_lab)
                and self._crm_lab["verdict"].eq("FAIL").any()
                else Decision.PASS
                if self._crm_lab is not None
                and len(self._crm_lab)
                and self._crm_lab["verdict"].eq("PASS").all()
                else Decision.PENDING
            ),
            note=(
                ", ".join(f"{r.code}/{r.element}: {r.verdict}" for r in self._crm_lab.itertuples())
                if self._crm_lab is not None and len(self._crm_lab)
                else (
                    f"{self._stream_controls_measured} stream CRM sample(s) were measured, but "
                    "their certified values were not supplied."
                    if self._stream_controls_measured
                    else "no laboratory-measured standard resolved."
                )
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
                "Controlled horizon/depth/mesh responses are not evaluated by this workflow; "
                "depth products describe recorded coverage. pXRF "
                f"{'TESTED' if self._comparison_computed() else 'UNTESTED'}, spacing "
                f"{'EXECUTED_DESIGN' if self._line_count else 'UNTESTED'}."
            ),
        )
        report.add(
            "Stream sediment and heavy minerals",
            "Executed sampling registered; unexecuted sampling stated.",
            decision=(
                Decision.PASS if self._stream_rows and self._heavy_rows else Decision.PENDING
            ),
            note=(
                f"stream {self._stream_rows} row(s), {self._stream_assayed} of "
                f"{self._stream_routine} routine sample(s) assayed; "
                f"{self._heavy_rows} pan concentrate(s)."
            ),
        )
        if self._stream_rows:
            report.add(
                "Stream-sediment analytical coverage",
                "Every routine stream sample has a supplied laboratory result.",
                decision=(
                    Decision.PASS
                    if self._stream_assayed == self._stream_routine
                    else Decision.PENDING
                ),
                note=(
                    f"{self._stream_assayed} of {self._stream_routine} routine sample(s) "
                    f"assayed; {self._stream_controls_measured} control sample(s) measured."
                ),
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
    return orientation_geochem.pxrf_thresholds(wide, elements=_ELEMENTS)


PHASE = Phase08OrientationGeochem
