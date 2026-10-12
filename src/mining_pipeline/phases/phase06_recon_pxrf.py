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
from mining_pipeline.core.geochemistry.pxrf_campaign import (
    CampaignSpec,
    load_spec,
    process_campaign,
)
from mining_pipeline.core.geochemistry.pxrf_campaign.ingest import resolve
from mining_pipeline.core.geology import field_mapping
from mining_pipeline.core.qaqc import Decision, QAQCReport
from mining_pipeline.core.spatial import vector_io
from mining_pipeline.phases.base import Phase, PhaseResult, RequiredProduct, RunContext
from mining_pipeline.products.pxrf import write_delivery


class Phase06DataError(Exception):
    """Phase 06 cannot proceed on the configured source."""


#: Stated in place of pXRF products when an area configures no campaign specification. Screening
#: individual readings against one pooled fence mixed instruments, populations and repeat readings
#: of one sample, so the campaign processor is the only screening path.
PXRF_CAMPAIGN_GAP = (
    "pXRF screening requires a campaign specification; legacy per-reading screening retired"
)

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

_PXRF_PRODUCTS = ("pXRF screening register", "pXRF screening points")


def configured_pxrf_campaign(config) -> CampaignSpec | None:
    """The area's pXRF campaign specification with its input root resolved, if it has one."""

    path = config.paths.phase06_pxrf_campaign
    if not path:
        return None
    input_root = config.paths.phase06_pxrf_input_root
    return load_spec(
        config._resolve(path),
        input_root=config._resolve(input_root) if input_root is not None else None,
    )


def pxrf_campaign_inputs(config) -> list[Path]:
    """Every file the configured pXRF campaign reads: its specification and declared tables."""

    spec = configured_pxrf_campaign(config)
    if spec is None:
        return []
    selected = {config._resolve(config.paths.phase06_pxrf_campaign)}
    for population in spec.populations:
        selected.update(resolve(spec, source.path) for source in population.sources)
        for table in (population.control_register, population.reference_samples):
            if table is not None:
                selected.add(resolve(spec, table.path))
    if spec.certificates is not None:
        selected.add(resolve(spec, spec.certificates.path))
    return sorted(selected)


class Phase06ReconPXRF(Phase):
    id = "06"
    name = "Recon Mapping and Portable XRF Field Screening"
    mode = "orchestrate"
    consumes_raw_archive = False
    input_numbers = [51, 52, 60, 63, 64]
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
    )

    def __init__(self) -> None:
        super().__init__()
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
        self._pxrf_candidates = 0
        self._pxrf_parsed = 0

    # -- run ------------------------------------------------------------------------------

    def execute(self, ctx: RunContext, result: PhaseResult) -> None:
        root = ctx.phase_dir(self.id)

        capture_root = ctx.config.phase06_capture_root
        campaign = configured_pxrf_campaign(ctx.config)
        dataset = None
        spatial_outputs: list[Path] = []
        if capture_root is None or not Path(capture_root).is_dir():
            if campaign is None:
                raise Phase06DataError(
                    "Phase 06 needs paths.phase06_capture_source to point at the QField archive "
                    f"set (configured: {capture_root!r}) or a pXRF campaign specification"
                )
            self._notes.append(
                "No QField captures supplied; configured pXRF campaign processed independently."
            )
        else:
            dataset = self._read_campaign(ctx, Path(capture_root))
            spatial_outputs = self._write_field_packages(ctx, root, dataset)
        for path in spatial_outputs:
            result.add_output(path)

        if campaign is None:
            self._gaps.append(PXRF_CAMPAIGN_GAP)
            self._notes.append(f"DATA GAP: {PXRF_CAMPAIGN_GAP}.")
            self.omit_required_products(*_PXRF_PRODUCTS)
        else:
            for path in self._write_pxrf_products(ctx, root, campaign):
                result.add_output(path)
                if path.suffix.casefold() == ".gpkg":
                    spatial_outputs.append(path)

        if dataset is not None and capture_root is not None:
            result.add_output(
                self._write_source_inventory(ctx, root, capture_root, dataset, campaign)
            )
        if not spatial_outputs:
            raise Phase06DataError("Phase 06 produced no spatial layer for its QGIS project")
        result.add_output(
            self.write_geopackage_project(
                ctx,
                root
                / "00_QGIS_QField_Master"
                / f"{ctx.config.data_prefix}_Phase06_Field_Geology_Master.qgz",
                "Phase 06 Field Geology",
                ((package, package.parent.name.replace("_", " ")) for package in spatial_outputs),
            )
        )
        result.facts.update(
            {
                "field_counts": dict(self._counts),
                "pxrf_readings": self._readings,
                "georeferenced_readings": self._georeferenced,
                "instruments": list(self._instruments),
                "control_counts": dict(self._control_counts),
                "unclassified_controls": self._unclassified,
                "data_gaps": list(self._gaps),
                "notes": list(self._notes),
                "limitations": [
                    "Portable XRF concentrations are field screening, not validated interval grades. Gold requires laboratory assay; unsupported control assessments remain explicit gaps.",
                    *self._gaps,
                    *self._control_limitations(),
                ],
            }
        )

    def _control_limitations(self) -> list[str]:
        """What the readings' QA/QC labelling and instrument count mean for the screening."""

        if not self._readings:
            return []
        lines = []
        if self._unclassified:
            lines.append(
                f"{self._unclassified} reading(s) carry no QA/QC label and were screened as "
                "ground; a mislabelled control among them would raise the background."
            )
        if len(self._instruments) < 2:
            lines.append(
                "Only one instrument serial is present in the data, so the between-instrument "
                "systematic bias comparison does not apply to this campaign."
                if self._instruments
                else "No instrument serial is recorded, so a between-instrument systematic bias "
                "comparison cannot be evaluated."
            )
        return lines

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

    def _write_pxrf_products(
        self, ctx: RunContext, root: Path, campaign: CampaignSpec
    ) -> list[Path]:
        """Screen the configured campaign exactly as the ``pxrf.process`` operation does."""

        if campaign.epsg != ctx.config.target_epsg:
            raise Phase06DataError("pXRF campaign and Phase 06 must use the same target CRS")
        self._pxrf_candidates = sum(len(population.sources) for population in campaign.populations)
        specification = ctx.config.paths.phase06_pxrf_campaign
        assert specification is not None, "a campaign is processed only when it is configured"
        try:
            data = process_campaign(campaign)
        except Exception as exc:
            failure = IngestFailure.from_exception(
                Path(ctx.config._resolve(specification)),
                input_kind="pxrf_campaign",
                stage="process",
                error=exc,
            )
            self._ingest_failures.append(failure)
            self._notes.append(f"configured input failed: {failure.note()}")
            raise Phase06DataError(f"configured pXRF campaign failed: {failure.note()}") from exc
        self._pxrf_parsed = self._pxrf_candidates
        output = root / "03_pXRF_VantaM_Primary"
        write_delivery(data, output)
        readings = data.readings
        self._readings = len(readings)
        self._georeferenced = int((readings.coordinate_source != "none").sum())
        self._instruments = tuple(sorted(readings.instrument.astype(str).unique()))
        self._screening = data.thresholds
        self._unclassified = int((readings.control_kind == "unknown").sum())
        self._control_counts = {
            str(kind): int(count)
            for kind, count in data.controls.groupby("control_kind").readings.sum().items()
        }
        self._controls_identifiable = any(
            self._control_counts.get(kind) for kind in ("crm", "blank", "field_duplicate")
        )
        self._notes.append(
            f"Configured pXRF campaign: {len(data.samples)} mapped samples; separate population "
            "fences. Control assessments and unit provenance: "
            "03_pXRF_VantaM_Primary/pXRF_Field_Screening_Register.xlsx and "
            "03_pXRF_VantaM_Primary/pXRF_Provenance.json."
        )
        return sorted(output.iterdir())

    def _write_source_inventory(
        self, ctx: RunContext, root: Path, source: Path, dataset, campaign: CampaignSpec | None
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
                    "pxrf_campaign": campaign.name if campaign is not None else None,
                    "pxrf_campaign_sources_parsed": self._pxrf_parsed,
                    "pxrf_readings": self._readings,
                    "pxrf_georeferenced_readings": self._georeferenced,
                    "pxrf_instrument_serials": list(self._instruments),
                    "data_gaps": list(self._gaps),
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

    # -- qaqc -----------------------------------------------------------------------------

    def assess(self, ctx: RunContext, report: QAQCReport) -> None:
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
        if PXRF_CAMPAIGN_GAP in self._gaps:
            report.add(
                "pXRF readings ingested",
                "A configured pXRF campaign was screened by the campaign processor.",
                decision=Decision.PENDING,
                note=f"DATA GAP: {PXRF_CAMPAIGN_GAP}; no pXRF reading was screened.",
            )
        else:
            report.add(
                "pXRF readings ingested",
                "The configured pXRF campaign was parsed into a screening register.",
                decision=Decision.PASS if self._readings else Decision.FAIL,
                note=f"{self._readings} reading(s).",
            )
        report.add(
            "Configured input failures accounted",
            "Every discovered QField candidate and configured pXRF campaign source parses or is "
            "retained as a data gap.",
            decision=Decision.PENDING if self._ingest_failures else Decision.PASS,
            note=(
                f"DATA GAP: {len(self._ingest_failures)} failed candidate/layer read(s): "
                + "; ".join(failure.note() for failure in self._ingest_failures[:6])
                if self._ingest_failures
                else f"All capture candidates parsed; {self._pxrf_parsed} of "
                f"{self._pxrf_candidates} configured pXRF campaign source(s) parsed."
            ),
        )
        if not self._readings:
            return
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
            "CRM, blank and duplicate readings are distinguishable in the campaign sources.",
            decision=Decision.PASS if self._controls_identifiable else Decision.PENDING,
            note=(
                "declared reading kinds: "
                + ", ".join(
                    f"{kind} {count}" for kind, count in sorted(self._control_counts.items())
                )
                + f"; {self._unclassified} unlabelled."
                if self._control_counts
                else "No control reading is identified in the configured pXRF campaign, so CRM "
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
        screens = 0 if self._screening is None else len(self._screening)
        screened = 0 if self._screening is None else int(self._screening["screenable"].sum())
        report.add(
            "Anomaly screening produced",
            "Per methodology section 12.3, each screening element carries a background threshold.",
            decision=Decision.PASS if screened else Decision.FAIL,
            note=f"{screened} of {screens} population/element screen(s) carry a threshold.",
        )


PHASE = Phase06ReconPXRF
