"""The declared contract between phases.

Every phase reads some of its input from an earlier phase's output tree, and every one of those
reads is written defensively: a missing or renamed upstream product returns ``None`` and the phase
carries on. That is correct for the seams that are genuinely optional and wrong for the ones that
are not, and the code cannot currently tell them apart - an ``if path.is_file()`` looks identical
either way. A per-phase audit cannot see the difference either, because each phase passes its own
QA/QC while quietly producing a degraded result.

This module states the difference. Each :class:`PhaseHandoff` records what one phase expects from
another, where, and whether its absence is a downgrade or a defect. Producer and consumer build
their filenames independently through :mod:`naming`, so the declared path is also the only place
the two constructions are compared: ``tests/test_phase_handoffs.py`` resolves every entry against
a real chain run, and fails when a producer renames something a consumer still looks for.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mining_pipeline.core.datasets import naming, paths


@dataclass(frozen=True)
class PhaseHandoff:
    """One product a phase expects from an earlier phase.

    ``filename`` builds the exact expected name from the project config, mirroring how the
    producer built it. ``pattern`` is a glob for the few seams the consumer resolves by search
    rather than by exact name. Exactly one of the two is set, or neither when the seam is a
    directory the consumer walks.
    """

    consumer: str
    producer: str
    label: str
    subfolder: str = ""
    layer: str | None = None
    required: bool = True
    rationale: str = ""
    filename: Callable[[Any], str] | None = None
    pattern: str | None = None

    def directory(self, cfg: Any) -> Path:
        root = Path(cfg.output_root) / paths.PHASE_DIRS[self.producer]
        return root / self.subfolder if self.subfolder else root

    def resolve(self, cfg: Any) -> Path | None:
        """The upstream product this consumer would find, or ``None`` if it is absent."""

        directory = self.directory(cfg)
        if self.filename is None and self.pattern is None:
            return directory if directory.is_dir() else None
        if not directory.is_dir():
            return None
        if self.filename is not None:
            candidate = directory / self.filename(cfg)
            return candidate if candidate.is_file() else None
        assert self.pattern is not None
        return next(iter(sorted(directory.glob(self.pattern))), None)


def _boundary_name(cfg: Any) -> str:
    return naming.data_name(
        cfg.data_prefix,
        f"{cfg.project.license_code}_LicenseBoundary",
        crs_or_param=naming.epsg_tag(cfg.target_epsg),
        version=1,
        ext="gpkg",
    )


def _buffer_name(cfg: Any) -> str:
    return naming.data_name(
        cfg.data_prefix,
        "Project",
        crs_or_param=(
            f"{naming.buffer_param(cfg.boundary.buffers_m)}_{naming.epsg_tag(cfg.target_epsg)}"
        ),
        version=None,
        ext="gpkg",
    )


def _evidence_name(cfg: Any) -> str:
    return naming.data_name(cfg.data_prefix, "Geological_Evidence_Layers", version=1, ext="gpkg")


def _score_matrix_name(cfg: Any) -> str:
    return naming.data_name(
        cfg.data_prefix, "deposit_model_candidate_score_matrix", version=1, ext="xlsx"
    )


def _prospect_polygons_name(cfg: Any) -> str:
    return naming.data_name(
        cfg.data_prefix,
        "Prospect_Polygons",
        crs_or_param=naming.epsg_tag(cfg.target_epsg),
        version=1,
        ext="gpkg",
    )


def _drone_interpretation_name(cfg: Any) -> str:
    return naming.data_name(
        cfg.data_prefix,
        "Drone_Structure_Outcrop_Interpretation",
        crs_or_param=naming.epsg_tag(cfg.target_epsg),
        version=1,
        ext="gpkg",
    )


#: Every cross-phase dependency in the pipeline. ``required=False`` means the consumer produces a
#: legitimately complete result without it; ``required=True`` means its absence is a defect the
#: consumer currently absorbs in silence.
HANDOFFS: tuple[PhaseHandoff, ...] = (
    PhaseHandoff(
        consumer="01",
        producer="00",
        label="Sealed raw working copies",
        required=True,
        rationale="Phase 01 audits the working copies; without them there is nothing to audit.",
    ),
    PhaseHandoff(
        consumer="02",
        producer="00",
        label="Sealed raw working copies",
        required=True,
        rationale="Every Phase 02 raster is read from a Phase 00 working copy.",
    ),
    PhaseHandoff(
        consumer="02",
        producer="01",
        label="Licence boundary",
        subfolder="05_KMZ_KML_to_GPKG",
        layer="license_boundary",
        filename=_boundary_name,
        required=True,
        rationale=(
            "The AOI every Phase 02 product is clipped to. Absent, the phase falls back to full "
            "scenes and silently delivers district-scale rasters where licence-scale was asked for."
        ),
    ),
    PhaseHandoff(
        consumer="02",
        producer="01",
        label="Project buffer rings",
        subfolder="05_KMZ_KML_to_GPKG",
        layer="project_buffers",
        filename=_buffer_name,
        required=True,
        rationale=(
            "The 5 km buffer is the statistics basis for the ASTER anomaly thresholds; without it "
            "thresholds are computed full-scene and the anomaly set changes meaning."
        ),
    ),
    PhaseHandoff(
        consumer="03",
        producer="00",
        label="Sealed raw working copies",
        required=True,
        rationale="The Phase 03 source-traceability contract is sealed over these exact copies.",
    ),
    PhaseHandoff(
        consumer="03",
        producer="01",
        label="Licence boundary",
        subfolder="05_KMZ_KML_to_GPKG",
        layer="license_boundary",
        filename=_boundary_name,
        required=True,
        rationale="The CMCS 5/10/20/25 km context rings are buffered off this geometry.",
    ),
    PhaseHandoff(
        consumer="03",
        producer="02",
        label="Remote-sensing support layers",
        required=False,
        rationale=(
            "Carried into the synthesis project's 08_PHASE2_SUPPORT group and the 3D terrain. A "
            "synthesis built before Phase 02 runs is still a complete geological argument."
        ),
    ),
    PhaseHandoff(
        consumer="06",
        producer="04",
        label="Preliminary prospect polygons",
        subfolder="02_Prospect_Polygon_Delineation",
        layer="prospect_candidate_areas",
        filename=_prospect_polygons_name,
        required=False,
        rationale=(
            "The targets recon is sent to check. Phase 06 exists to decide whether ground "
            "geology supports them, so without this the traverse has nothing to be measured "
            "against and no target can be upgraded or downgraded. Optional because a campaign "
            "may be walked before any desktop ranking exists."
        ),
    ),
    PhaseHandoff(
        consumer="06",
        producer="05",
        label="Drone structural and outcrop interpretation",
        subfolder="05_GIS_and_3D",
        layer="structure_interpretation_line",
        filename=_drone_interpretation_name,
        required=False,
        rationale=(
            "Every lineament Phase 05 drafts is stamped 'candidate for structural control - "
            "requires field validation'. Phase 06 carries the 100-plus field strike/dip readings "
            "that would validate them, and until this seam exists the two never meet: the drone "
            "asks a question the field answers, in different files. Optional because recon does "
            "not depend on a drone survey having flown."
        ),
    ),
    PhaseHandoff(
        consumer="04",
        producer="00",
        label="Sealed analytical geochemistry grids",
        required=False,
        rationale=(
            "Numerical grids strengthen the desktop geochemistry criterion when they exist. "
            "Phase 04 can still delineate and rank from the required Phase 03 evidence package, "
            "with the missing geochemistry support recorded as a data gap."
        ),
    ),
    PhaseHandoff(
        consumer="04",
        producer="01",
        label="Licence boundary",
        subfolder="05_KMZ_KML_to_GPKG",
        layer="license_boundary",
        filename=_boundary_name,
        required=True,
        rationale="The scoring grid is built over the licence plus its context margin.",
    ),
    PhaseHandoff(
        consumer="04",
        producer="03",
        label="Master geological evidence GeoPackage",
        subfolder="09_Geological_Evidence_Layers_GPKG",
        filename=_evidence_name,
        required=True,
        rationale=(
            "Geology, structure and occurrence scoring all read this. Absent, five of the eight "
            "criteria score zero and every prospect lands in the C or D band."
        ),
    ),
    PhaseHandoff(
        consumer="04",
        producer="03",
        label="Deposit-model score matrix (03A)",
        subfolder="10_Preliminary_Deposit_Model_03A",
        filename=_score_matrix_name,
        required=True,
        rationale=(
            "Supplies the model_fit criterion and the dominant model stamped on every prospect. "
            "Bound to the canonical name: a workbook under any other name confers no authority."
        ),
    ),
    PhaseHandoff(
        consumer="04",
        producer="02",
        label="Remote-sensing support layers",
        required=False,
        rationale=(
            "Used for the ranking project's 05_REMOTE_SENSING group and the slope statistics "
            "behind the access/safety screen, both of which degrade to 'unknown' explicitly."
        ),
    ),
    PhaseHandoff(
        consumer="05",
        producer="04",
        label="Prospect candidate polygons",
        layer="prospect_candidate_areas",
        required=False,
        rationale=(
            "Drawn into the field-planning package as an overlay. A campaign processed before any "
            "desktop ranking still yields a complete survey result."
        ),
    ),
    PhaseHandoff(
        consumer="09",
        producer="04",
        label="Prospect candidate polygons for the soil-updated ranking",
        subfolder="02_Prospect_Polygon_Delineation",
        layer="prospect_candidate_areas",
        pattern="*Prospect_Polygons*.gpkg",
        required=False,
        rationale=(
            "The updated target ranking rescores these polygons with laboratory-validated soil "
            "evidence. Absent, the soil dataset still stands alone and the ranking update is "
            "reported as awaiting a chained run."
        ),
    ),
    PhaseHandoff(
        consumer="10",
        producer="02",
        label="Remote-sensing support products",
        required=False,
        rationale=(
            "Preprocessed scenes and vectors are acknowledged in the source register and the "
            "final report. The remote-sensing criterion still needs a validated alteration "
            "anomaly, which does not exist yet - support products never score points."
        ),
    ),
    PhaseHandoff(
        consumer="10",
        producer="04",
        label="Prospect polygons and desktop criterion scores",
        subfolder="02_Prospect_Polygon_Delineation",
        layer="prospect_candidate_areas",
        pattern="*Prospect_Polygons*.gpkg",
        required=True,
        rationale=(
            "Final targets are these polygons rescored under the hundred-point matrix; without "
            "them Phase 10 has no geometry to decide over and refuses to run."
        ),
    ),
    PhaseHandoff(
        consumer="10",
        producer="03",
        label="Geological evidence layers",
        pattern="**/*Geological_Evidence_Layers*.gpkg",
        required=False,
        rationale=(
            "Geology, faults, occurrences and the licence frame for the integrated evidence "
            "database and the final map. Absent, those criteria score from Phase 04's numbers "
            "and the gap is named."
        ),
    ),
    PhaseHandoff(
        consumer="10",
        producer="05",
        label="Drone structural interpretation",
        pattern="**/*Structure_Outcrop_Interpretation*.gpkg",
        required=False,
        rationale="Independent structural evidence for the structure criterion and evidence count.",
    ),
    PhaseHandoff(
        consumer="10",
        producer="06",
        label="Recon field observations",
        pattern="**/*Field_Observation_Points*.gpkg",
        required=False,
        rationale="Field alteration and mineralization observations feed two criteria.",
    ),
    PhaseHandoff(
        consumer="10",
        producer="07",
        label="Rock-chip sampling database and assay import",
        pattern="**/*Sampling_Database*.gpkg",
        required=False,
        rationale=(
            "Laboratory assay evidence (15 of 100 points) joins sample locations to the "
            "certificate-backed assay import."
        ),
    ),
    PhaseHandoff(
        consumer="10",
        producer="08",
        label="pXRF-versus-laboratory verdicts",
        pattern="**/*pXRF_vs_Lab_Comparison.xlsx",
        required=False,
        rationale="The handheld's per-element reliability, republished in the decision package.",
    ),
    PhaseHandoff(
        consumer="10",
        producer="09",
        label="Systematic soil anomaly database",
        pattern="**/*Soil_Anomaly_Database*.gpkg",
        required=False,
        rationale=(
            "Laboratory-validated soil classes drive the geochemistry criterion wherever the "
            "grid reached; elsewhere the criterion falls back to desktop evidence and says so."
        ),
    ),
    PhaseHandoff(
        consumer="11",
        producer="10",
        label="Final target polygons and Go/No-Go decisions",
        subfolder="02_Final_Targets",
        layer="final_target",
        pattern="*Final_Target_Polygons*.gpkg",
        required=True,
        rationale=(
            "Follow-up work exists only for decided targets; without the Phase 10 decisions "
            "there is nothing defensible to plan and the phase refuses to run."
        ),
    ),
    PhaseHandoff(
        consumer="11",
        producer="09",
        label="Soil anomaly corridors for trench and infill placement",
        pattern="**/*Soil_Anomaly_Database*.gpkg",
        required=False,
        rationale=(
            "Trenches anchor to corridor trends and infill grids close the open corridors. "
            "Absent, geophysics still plans from target geometry and the gap is named."
        ),
    ),
    PhaseHandoff(
        consumer="11",
        producer="03",
        label="Licence boundary for the work-plan map",
        pattern="**/*Geological_Evidence_Layers*.gpkg",
        required=False,
        rationale="Map frame only; the plan is complete without it.",
    ),
    # Phase 99 packages every predecessor's final products under the deliverables guide's
    # nine-folder plan (core/deliverables.py names the per-phase patterns). The decision and
    # follow-up packages are the essence of the hand-over and are required; every other phase
    # degrades to a named completeness finding.
    PhaseHandoff(
        consumer="99",
        producer="10",
        label="Final decision package for hand-over",
        required=True,
        rationale="A final package without the final decisions is not a final package.",
    ),
    PhaseHandoff(
        consumer="99",
        producer="11",
        label="Follow-up execution package for hand-over",
        required=True,
        rationale="The hand-over's purpose is the next programme; its plans must be inside.",
    ),
    *(
        PhaseHandoff(
            consumer="99",
            producer=producer,
            label=f"Phase {producer} final products for hand-over",
            required=False,
            rationale="Collected per the deliverables plan; absence is a completeness finding.",
        )
        for producer in ("01", "02", "03", "04", "05", "06", "07", "08", "09")
    ),
)


@dataclass(frozen=True)
class HandoffStatus:
    """What one declared handoff resolved to on a given output tree."""

    handoff: PhaseHandoff
    path: Path | None

    @property
    def satisfied(self) -> bool:
        return self.path is not None

    @property
    def breaks_contract(self) -> bool:
        """A required product the consumer needs and would silently do without."""

        return self.handoff.required and self.path is None

    def describe(self) -> str:
        state = "OK" if self.satisfied else ("MISSING" if self.handoff.required else "absent")
        return f"[{state}] {self.handoff.consumer} <- {self.handoff.producer}: {self.handoff.label}"


def audit(cfg: Any, *, consumers: tuple[str, ...] | None = None) -> list[HandoffStatus]:
    """Resolve every declared handoff against an output tree.

    ``consumers`` limits the audit to phases that actually ran; a handoff into a phase that was
    never executed says nothing about the pipeline's health.
    """

    return [
        HandoffStatus(handoff=handoff, path=handoff.resolve(cfg))
        for handoff in HANDOFFS
        if consumers is None or handoff.consumer in consumers
    ]


def broken(cfg: Any, *, consumers: tuple[str, ...] | None = None) -> list[HandoffStatus]:
    """Only the required handoffs that did not resolve."""

    return [status for status in audit(cfg, consumers=consumers) if status.breaks_contract]
