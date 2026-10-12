"""Qualified evidence identities shared by domain calculations and execution."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal, Self

from pydantic import Field, field_validator, model_validator

from mining_pipeline.core.datasets.run_artifacts import (
    canonical_relative_path,
    has_symlink_component,
)
from mining_pipeline.core.datasets.run_records import RunStorageError, validate_run_id
from mining_pipeline.core.datasets.sealed_records import (
    NonEmpty,
    SealedIdentity,
    Sha256,
    StrictRecord,
    file_bytes_match,
)

_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
PhaseId = Literal["03", "04"]


@dataclass(frozen=True)
class PhaseEvidenceProduct:
    """An output a phase publishes as evidence for later phases.

    Declared by the producing phase with the path it actually wrote, because output filenames
    carry the area's own prefix and cannot be hardcoded. Registering at seal time is what keeps a
    downstream phase reading the current run's evidence instead of whichever run last had a human
    register it by hand - the failure that left the remote-sensing criterion scoring zero against
    alteration polygons the pipeline had produced three times over.
    """

    #: Path to the artifact, relative to the sealed phase directory.
    relative_path: str
    layer_name: str
    evidence_role: EvidenceRole
    eligible_phases: tuple[str, ...]
    eligible_modes: tuple[EvidenceExecutionMode, ...]
    target_layer_name: str | None = None
    limitations: tuple[str, ...] = ()
    registration_reason: str = "Machine registration of a sealed phase product as support evidence."


class EvidenceManifestError(ValueError):
    """Evidence authority cannot be resolved without ambiguity or mutation."""


class EvidenceSourceKind(StrEnum):
    PIPELINE_RUN = "pipeline-run-v2"
    LOCAL_INTAKE = "local-intake-v1"


class EvidenceOrigin(StrEnum):
    DETERMINISTIC_PIPELINE = "deterministic-pipeline"
    HUMAN_DIGITIZED = "human-digitized"


class EvidenceLifecycleState(StrEnum):
    SEALED_SUPPORT_EVIDENCE = "SEALED_SUPPORT_EVIDENCE"
    ACCEPTED_EVIDENCE = "ACCEPTED_EVIDENCE"


class EvidenceRole(StrEnum):
    GEOLOGY = "geology"
    STRUCTURE = "structure"
    OCCURRENCE = "occurrence"
    ALTERATION_SUPPORT = "alteration-support"
    GEOCHEMICAL_ANOMALY = "geochemical-anomaly"
    ACCESS = "access"
    DEPOSIT_MODEL = "deposit-model"
    PROSPECT_TARGET = "prospect-target"


class EvidenceExecutionMode(StrEnum):
    SUPPORT_EVIDENCE = "support-evidence"
    LEGACY_COMPARATOR = "legacy-comparator"


PHASE03_TARGET_ROLES: dict[str, frozenset[EvidenceRole]] = {
    "tectonic_terrane_context_polygon": frozenset({EvidenceRole.GEOLOGY}),
    "metallogenic_zones_polygon": frozenset({EvidenceRole.GEOLOGY}),
    "ore_district_node_context_polygon": frozenset({EvidenceRole.GEOLOGY}),
    "geology_units_200k_polygon": frozenset({EvidenceRole.GEOLOGY}),
    "geology_units_50k_polygon": frozenset({EvidenceRole.GEOLOGY}),
    "faults_structures_line": frozenset({EvidenceRole.STRUCTURE}),
    "intrusive_contacts_line": frozenset({EvidenceRole.STRUCTURE}),
    "dyke_vein_line": frozenset({EvidenceRole.STRUCTURE}),
    "mineral_occurrences_point": frozenset({EvidenceRole.OCCURRENCE}),
    "prospectivity_target_zones_polygon": frozenset({EvidenceRole.PROSPECT_TARGET}),
    "source_material_observation_point": frozenset({EvidenceRole.OCCURRENCE}),
    "source_material_route_line": frozenset({EvidenceRole.ACCESS}),
    "source_material_trench_pit_point": frozenset({EvidenceRole.OCCURRENCE}),
}

# These roles inform Phase 03 synthesis and 03A scoring but do not own one of the adopted
# seventeen consolidated layers. Their exact manifest record remains executable support evidence
# without implying that it was merged into a geological target layer.
PHASE03_STANDALONE_ROLES = frozenset(
    {EvidenceRole.ALTERATION_SUPPORT, EvidenceRole.GEOCHEMICAL_ANOMALY}
)


def phase03_target_accepts(target_layer: str, role: EvidenceRole) -> bool:
    """Return whether one exact role may populate one externally writable Phase 03 layer."""

    return role in PHASE03_TARGET_ROLES.get(target_layer, frozenset())


class EvidenceRecord(StrictRecord):
    """One exact source layer and its permitted pipeline use."""

    evidence_id: NonEmpty
    source_kind: EvidenceSourceKind
    source_run_id: NonEmpty
    source_authority_path: str
    source_authority_sha256: Sha256
    source_record_id: NonEmpty | None = None
    artifact_path: str
    artifact_sha256: Sha256
    artifact_size_bytes: int = Field(ge=0)
    layer_name: NonEmpty
    target_layer_name: NonEmpty | None = None
    evidence_role: EvidenceRole
    origin: EvidenceOrigin
    lifecycle_state: EvidenceLifecycleState
    review_record_id: NonEmpty | None = None
    reviewers: tuple[NonEmpty, ...] = ()
    reviewed_at: datetime | None = None
    eligible_phases: tuple[PhaseId, ...] = Field(min_length=1)
    eligible_modes: tuple[EvidenceExecutionMode, ...] = Field(min_length=1)
    authoritative_for_phase04: Literal[False] = False
    limitations: tuple[NonEmpty, ...] = ()

    _authority_path_is_portable = field_validator("source_authority_path")(canonical_relative_path)
    _artifact_path_is_portable = field_validator("artifact_path")(canonical_relative_path)

    @field_validator("evidence_id")
    @classmethod
    def _safe_evidence_id(cls, value: str) -> str:
        if _IDENTIFIER.fullmatch(value) is None:
            raise ValueError("evidence ID must be one safe portable identifier")
        return value

    @field_validator("source_run_id")
    @classmethod
    def _safe_run_id(cls, value: str) -> str:
        try:
            return validate_run_id(value)
        except RunStorageError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator("reviewed_at")
    @classmethod
    def _aware_review_time(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.utcoffset() is None:
            raise ValueError("reviewed_at must be timezone-aware")
        return value

    @model_validator(mode="after")
    def _consistent_authority(self) -> EvidenceRecord:
        if len(set(self.eligible_phases)) != len(self.eligible_phases):
            raise ValueError("eligible phases must be unique")
        if len(set(self.eligible_modes)) != len(self.eligible_modes):
            raise ValueError("eligible execution modes must be unique")
        if tuple(sorted(self.eligible_phases)) != self.eligible_phases:
            raise ValueError("eligible phases must use deterministic order")
        if tuple(sorted(self.eligible_modes, key=lambda item: item.value)) != self.eligible_modes:
            raise ValueError("eligible execution modes must use deterministic order")
        if tuple(sorted(self.reviewers)) != self.reviewers or len(set(self.reviewers)) != len(
            self.reviewers
        ):
            raise ValueError("reviewer identities must be unique and deterministically ordered")
        if len(set(self.limitations)) != len(self.limitations):
            raise ValueError("evidence limitations must be unique")
        review_fields = (self.review_record_id, self.reviewed_at)
        if self.lifecycle_state is EvidenceLifecycleState.ACCEPTED_EVIDENCE:
            if any(value is None for value in review_fields) or not self.reviewers:
                raise ValueError("accepted evidence requires its complete human-review binding")
        elif any(value is not None for value in review_fields) or self.reviewers:
            raise ValueError("sealed support evidence cannot claim human-review facts")
        if self.lifecycle_state is not EvidenceLifecycleState.SEALED_SUPPORT_EVIDENCE:
            raise ValueError(
                "pipeline-run evidence is sealed support evidence, not a human-review claim"
            )
        if "04" in self.eligible_phases and EvidenceExecutionMode.LEGACY_COMPARATOR not in (
            self.eligible_modes
        ):
            raise ValueError(
                "Phase 04 evidence must be explicitly limited to legacy-comparator mode"
            )
        if "03" in self.eligible_phases and EvidenceExecutionMode.SUPPORT_EVIDENCE not in (
            self.eligible_modes
        ):
            raise ValueError("Phase 03 evidence must be explicitly eligible as support evidence")
        expected_modes: set[str] = set()
        if "03" in self.eligible_phases:
            expected_modes.add(EvidenceExecutionMode.SUPPORT_EVIDENCE.value)
        if "04" in self.eligible_phases:
            expected_modes.add(EvidenceExecutionMode.LEGACY_COMPARATOR.value)
        if {item.value for item in self.eligible_modes} != expected_modes:
            raise ValueError("evidence execution modes must exactly match eligible phases")
        if "04" in self.eligible_phases and self.evidence_role not in {
            EvidenceRole.ALTERATION_SUPPORT,
            EvidenceRole.GEOCHEMICAL_ANOMALY,
        }:
            raise ValueError("the Phase 04 comparator accepts only implemented manifest roles")
        if (
            "03" in self.eligible_phases
            and self.source_kind
            in {EvidenceSourceKind.PIPELINE_RUN, EvidenceSourceKind.LOCAL_INTAKE}
            and (
                (
                    self.target_layer_name is None
                    and self.evidence_role not in PHASE03_STANDALONE_ROLES
                )
                or (
                    self.target_layer_name is not None
                    and not phase03_target_accepts(self.target_layer_name, self.evidence_role)
                )
            )
        ):
            raise ValueError(
                "pipeline support evidence role does not own its exact Phase 03 target layer"
            )
        return self


class _EvidenceManifestIdentity(StrictRecord):
    format_version: Literal["1.0.0"] = "1.0.0"
    records: tuple[EvidenceRecord, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_claims(self) -> _EvidenceManifestIdentity:
        ids = [record.evidence_id for record in self.records]
        if len(ids) != len(set(ids)):
            raise ValueError("evidence identities must be unique")
        if tuple(sorted(ids)) != tuple(ids):
            raise ValueError("evidence records must use deterministic identity order")
        layer_claims = [
            (record.source_run_id, record.artifact_path, record.layer_name)
            for record in self.records
        ]
        if len(layer_claims) != len(set(layer_claims)):
            raise ValueError("one physical source layer may have only one evidence claim")
        return self


class EvidenceManifest(SealedIdentity, _EvidenceManifestIdentity):
    identity_model = _EvidenceManifestIdentity
    identity_field = "manifest_id"
    identity_error = "evidence manifest identity is invalid"

    manifest_id: Sha256

    @classmethod
    def create(cls, *, records: tuple[EvidenceRecord, ...]) -> Self:
        return cls._seal(records=records)


class EvidenceManifestBinding(StrictRecord):
    manifest_id: Sha256
    manifest_sha256: Sha256
    catalog_entry_id: Sha256


class _EvidenceCatalogEntryIdentity(StrictRecord):
    format_version: Literal["1.0.0"] = "1.0.0"
    previous_entry_sha256: Sha256 | None = None
    manifest_id: Sha256
    manifest_sha256: Sha256
    registered_at: datetime
    registered_by: NonEmpty
    registration_reason: NonEmpty
    authorization_record_id: NonEmpty | None = None
    registration_component: Literal["buduunkhad.evidence.register"] = "buduunkhad.evidence.register"

    @field_validator("registered_at")
    @classmethod
    def _aware_registration_time(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("evidence registration timestamp must be timezone-aware")
        return value


class EvidenceCatalogEntry(SealedIdentity, _EvidenceCatalogEntryIdentity):
    identity_model = _EvidenceCatalogEntryIdentity
    identity_field = "entry_id"
    identity_error = "evidence catalog entry identity is invalid"

    entry_id: Sha256

    @classmethod
    def create(
        cls,
        *,
        previous_entry_sha256: str | None,
        manifest_id: str,
        manifest_sha256: str,
        registered_at: datetime,
        registered_by: str,
        registration_reason: str,
        authorization_record_id: str | None,
    ) -> Self:
        return cls._seal(
            previous_entry_sha256=previous_entry_sha256,
            manifest_id=manifest_id,
            manifest_sha256=manifest_sha256,
            registered_at=registered_at,
            registered_by=registered_by,
            registration_reason=registration_reason,
            authorization_record_id=authorization_record_id,
        )


@dataclass(frozen=True)
class ResolvedEvidence:
    """One revalidated record and its current exact local artifact."""

    manifest_id: str
    manifest_sha256: str
    catalog_entry_id: str
    record: EvidenceRecord
    artifact: Path

    def verify_current_artifact(self) -> None:
        """Fail if selected bytes are missing, linked, or changed since resolution."""

        if has_symlink_component(self.artifact) or not self.artifact.is_file():
            raise EvidenceManifestError(
                f"resolved evidence artifact is missing or unsafe: {self.record.evidence_id}"
            )
        if not file_bytes_match(
            self.artifact, self.record.artifact_sha256, self.record.artifact_size_bytes
        ):
            raise EvidenceManifestError(
                f"resolved evidence artifact changed while in use: {self.record.evidence_id}"
            )


def evidence_bindings(
    resolved: tuple[ResolvedEvidence, ...],
) -> tuple[EvidenceManifestBinding, ...]:
    """Return one deterministic binding for each selected manifest."""

    by_id: dict[str, tuple[str, str]] = {}
    for item in resolved:
        identity = (item.manifest_sha256, item.catalog_entry_id)
        previous = by_id.setdefault(item.manifest_id, identity)
        if previous != identity:
            raise EvidenceManifestError(
                "one evidence manifest has conflicting byte or catalog identities"
            )
    return tuple(
        EvidenceManifestBinding(
            manifest_id=manifest_id,
            manifest_sha256=identity[0],
            catalog_entry_id=identity[1],
        )
        for manifest_id, identity in sorted(by_id.items())
    )
