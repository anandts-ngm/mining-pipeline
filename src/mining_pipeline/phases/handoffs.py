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

from mining_pipeline.core import naming, paths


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
