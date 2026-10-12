"""Hash-bound authority for evidence consumed by Phase 03 and Phase 04.

Directory proximity is discovery only.  An evidence record becomes executable only after this
module resolves its exact source authority, artifact bytes, GeoPackage layer, lifecycle, role,
and phase eligibility.  The manifest provides integrity and provenance reconciliation; it is not
an external authentication or scientific-approval mechanism.
"""

from __future__ import annotations

import os
import re
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import fiona
from pyproj import CRS
from pyproj.exceptions import CRSError

from mining_pipeline.core.datasets.evidence import (
    EvidenceCatalogEntry,
    EvidenceExecutionMode,
    EvidenceLifecycleState,
    EvidenceManifest,
    EvidenceManifestError,
    EvidenceOrigin,
    EvidenceRecord,
    EvidenceRole,
    EvidenceSourceKind,
    PhaseId,
    ResolvedEvidence,
)
from mining_pipeline.core.datasets.fingerprints import sha256_value
from mining_pipeline.core.datasets.run_artifacts import (
    ArtifactSealError,
    canonical_relative_path,
    has_symlink_component,
    require_regular_file_under,
    sha256_file,
)
from mining_pipeline.core.datasets.run_records import RunStorageError, validate_run_id
from mining_pipeline.core.datasets.sealed_records import file_bytes_match
from mining_pipeline.engine.input_snapshot import InputHashCache
from mining_pipeline.engine.phase_registry import SCIENTIFIC_OPERATIONS
from mining_pipeline.engine.storage.run_storage import RunLayout, resolve_source_phase
from mining_pipeline.strict_json import load_json, parse_json

EVIDENCE_MANIFEST_FORMAT_VERSION = "1.0.0"
EVIDENCE_MANIFEST_FILENAME = "evidence_manifest.json"
EVIDENCE_CATALOG_FILENAME = "evidence_catalog.jsonl"
EVIDENCE_CATALOG_FORMAT_VERSION = "1.0.0"


@dataclass(frozen=True)
class EvidenceDiscovery:
    """Catalogue entries admitted for a phase selection, and those that could not resolve."""

    selected: tuple[str, ...]
    #: ``(manifest_id, reason)`` for each eligible entry whose authority no longer resolves.
    skipped: tuple[tuple[str, str], ...] = ()


class EvidenceAuthorityResolver:
    """Resolve selected manifest IDs through their underlying immutable source records."""

    def __init__(
        self,
        *,
        runs_root: Path,
        evidence_root: Path,
        target_epsg: int,
        cache: InputHashCache | None = None,
    ) -> None:
        self.runs_root = Path(runs_root).absolute()
        self.evidence_root = Path(evidence_root).absolute()
        self.target_epsg = target_epsg
        self.cache = cache
        for name, root in (("runs root", self.runs_root), ("evidence root", self.evidence_root)):
            if has_symlink_component(root):
                raise EvidenceManifestError(f"{name} must not use a symlink: {root}")
        runs = self.runs_root.resolve(strict=False)
        evidence = self.evidence_root.resolve(strict=False)
        if runs == evidence or runs in evidence.parents or evidence in runs.parents:
            raise EvidenceManifestError("runs root and evidence root must not overlap")

    def resolve_selected(
        self, manifest_ids: tuple[str, ...] | list[str]
    ) -> tuple[ResolvedEvidence, ...]:
        if len(manifest_ids) != len(set(manifest_ids)):
            raise EvidenceManifestError("selected evidence manifest identities must be unique")
        resolved: list[ResolvedEvidence] = []
        claimed_layers: set[tuple[str, str, str]] = set()
        claimed_evidence_ids: set[str] = set()
        for manifest_id in sorted(manifest_ids):
            manifest, manifest_sha, catalog_entry = self.load(manifest_id)
            for record in manifest.records:
                if record.evidence_id in claimed_evidence_ids:
                    raise EvidenceManifestError(
                        "selected evidence manifests contain a duplicate evidence identity"
                    )
                claimed_evidence_ids.add(record.evidence_id)
                claim = (record.source_run_id, record.artifact_path, record.layer_name)
                if claim in claimed_layers:
                    raise EvidenceManifestError(
                        "selected evidence manifests contain a duplicate physical layer claim"
                    )
                claimed_layers.add(claim)
                artifact = self._resolve_record(record)
                resolved.append(
                    ResolvedEvidence(
                        manifest_id=manifest.manifest_id,
                        manifest_sha256=manifest_sha,
                        catalog_entry_id=catalog_entry.entry_id,
                        record=record,
                        artifact=artifact,
                    )
                )
        return tuple(sorted(resolved, key=lambda item: item.record.evidence_id))

    def load(self, manifest_id: str) -> tuple[EvidenceManifest, str, EvidenceCatalogEntry]:
        manifest, digest = self._load_package(manifest_id)
        entries = self._load_catalog()
        matches = [entry for entry in entries if entry.manifest_id == manifest_id]
        if len(matches) != 1 or matches[0].manifest_sha256 != digest:
            raise EvidenceManifestError(
                "evidence manifest is not registered exactly once in the authority catalog"
            )
        return manifest, digest, matches[0]

    def _load_package(self, manifest_id: str) -> tuple[EvidenceManifest, str]:
        if re.fullmatch(r"[0-9a-f]{64}", manifest_id) is None:
            raise EvidenceManifestError("evidence manifest ID must be lowercase SHA-256")
        path = self.evidence_root / manifest_id / EVIDENCE_MANIFEST_FILENAME
        try:
            safe = require_regular_file_under(
                self.evidence_root, path, description="evidence manifest"
            )
            manifest = EvidenceManifest.model_validate(load_json(safe, label="evidence manifest"))
        except (ArtifactSealError, OSError, UnicodeError, ValueError) as exc:
            raise EvidenceManifestError(f"evidence manifest is invalid: {manifest_id}") from exc
        if manifest.manifest_id != manifest_id or safe.parent.name != manifest_id:
            raise EvidenceManifestError("evidence manifest identity does not match its directory")
        return manifest, sha256_file(safe)

    def verify_manifest(self, manifest: EvidenceManifest) -> tuple[ResolvedEvidence, ...]:
        resolved = [
            ResolvedEvidence(
                manifest_id=manifest.manifest_id,
                manifest_sha256="",
                catalog_entry_id="",
                record=record,
                artifact=self._resolve_record(record),
            )
            for record in manifest.records
        ]
        return tuple(resolved)

    def write(
        self,
        manifest: EvidenceManifest,
        *,
        registered_by: str,
        registration_reason: str,
        authorization_record_id: str | None = None,
    ) -> Path:
        """Validate source authority, then atomically persist one immutable manifest package."""

        self.verify_manifest(manifest)
        root = self.evidence_root
        if root.exists() and (root.is_symlink() or has_symlink_component(root)):
            raise EvidenceManifestError(f"evidence root must not use a symlink: {root}")
        root.mkdir(parents=True, exist_ok=True)
        destination = root / manifest.manifest_id
        payload = manifest.model_dump_json(indent=2).encode("utf-8") + b"\n"
        if destination.exists():
            path = destination / EVIDENCE_MANIFEST_FILENAME
            existing, digest = self._load_package(manifest.manifest_id)
            if existing != manifest or path.read_bytes() != payload:
                raise EvidenceManifestError("existing evidence manifest package differs")
        else:
            temporary = root / f".{manifest.manifest_id}.{uuid.uuid4().hex}.tmp"
            try:
                temporary.mkdir()
                manifest_path = temporary / EVIDENCE_MANIFEST_FILENAME
                manifest_path.write_bytes(payload)
                os.replace(temporary, destination)
            finally:
                if temporary.exists():
                    manifest_path = temporary / EVIDENCE_MANIFEST_FILENAME
                    if manifest_path.exists():
                        manifest_path.unlink()
                    temporary.rmdir()
            digest = sha256_file(destination / EVIDENCE_MANIFEST_FILENAME)
        self._register_catalog_binding(
            manifest.manifest_id,
            digest,
            registered_by=registered_by,
            registration_reason=registration_reason,
            authorization_record_id=authorization_record_id,
        )
        return destination / EVIDENCE_MANIFEST_FILENAME

    def discover_eligible(self, phase_ids: Iterable[str]) -> tuple[str, ...]:
        """Every catalogued manifest that resolves cleanly and serves one of ``phase_ids``."""

        return self.discover(phase_ids).selected

    def discover(self, phase_ids: Iterable[str]) -> EvidenceDiscovery:
        """Select every catalogued manifest that resolves cleanly and serves one of ``phase_ids``.

        Selection used to default to nothing, so a phase read a complete evidence catalogue,
        ingested none of it and sealed empty layers behind a passing gate. Discovery makes the
        default "everything that resolves" instead, leaving an explicit selection to mean
        "only these" - which is what reproducing an exact historical run needs.

        A manifest is admitted by being resolved, not by being inspected: the same call the run
        makes, so a record whose artifact has moved, whose bytes no longer match, or whose source
        run was sealed under a superseded execution policy is left out rather than failing the
        run later. Every such omission is returned with its reason, because evidence that
        silently drops out of a run changes its results without anyone being told.
        """

        # A project with no catalogue file has registered no evidence yet, which is an ordinary
        # starting state and not a broken authority. A catalogue that exists but does not parse is
        # a real fault and still raises, because silently treating corruption as emptiness is how
        # evidence goes missing without anyone noticing.
        if not (self.evidence_root / EVIDENCE_CATALOG_FILENAME).is_file():
            return EvidenceDiscovery(selected=())

        wanted = {str(phase) for phase in phase_ids}
        eligible: list[str] = []
        skipped: list[tuple[str, str]] = []
        # One source layer is often catalogued more than once - re-registered as its limitations
        # or eligibility were revised, each registration appending a new manifest. Selecting all
        # of them makes a consumer that concatenates its inputs count the same ground twice: on
        # this project 33 faults arrived as 66 and 80 observations as 160, and the scoring grid
        # rewarded a cell once per copy. Identical artifact bytes under the same layer and role
        # are the same evidence, so only the newest registration of each is admitted.
        claimed: set[tuple[str, str, str | None, str]] = set()
        # Newest first: the catalogue is append-only, so a later entry is the current statement of
        # what that evidence is.
        for entry in reversed(self._load_catalog()):
            # Eligibility is read from the package before any source bytes are hashed, so an
            # entry that serves none of these phases neither costs verification nor is reported.
            try:
                package, _digest = self._load_package(entry.manifest_id)
            except EvidenceManifestError as exc:
                skipped.append((entry.manifest_id, str(exc)))
                continue
            if not any(set(record.eligible_phases) & wanted for record in package.records):
                continue
            try:
                resolved = self.resolve_selected((entry.manifest_id,))
            except (
                EvidenceManifestError,
                ArtifactSealError,
                RunStorageError,
                OSError,
                ValueError,
            ) as exc:
                skipped.append((entry.manifest_id, f"{type(exc).__name__}: {exc}"))
                continue
            signatures = {
                (
                    item.record.artifact_sha256,
                    item.record.layer_name,
                    item.record.target_layer_name,
                    item.record.evidence_role.value,
                )
                for item in resolved
            }
            if signatures <= claimed:
                continue
            claimed |= signatures
            eligible.append(entry.manifest_id)
        # Deduplicated because one manifest may be catalogued more than once across amendments,
        # and sorted so a run's evidence selection is reproducible from the catalogue alone.
        return EvidenceDiscovery(selected=tuple(sorted(set(eligible))), skipped=tuple(skipped))

    def consumers_of_run(self, run_id: str) -> tuple[str, ...]:
        """Catalogued manifests whose records bind the exact manifest bytes of ``run_id``."""

        if not (self.evidence_root / EVIDENCE_CATALOG_FILENAME).is_file():
            return ()
        bound: list[str] = []
        for entry in self._load_catalog():
            try:
                package, _digest = self._load_package(entry.manifest_id)
            except EvidenceManifestError:
                # A package that cannot be read is already unusable; rewriting the run it
                # names cannot invalidate it further.
                continue
            if any(
                record.source_kind is EvidenceSourceKind.PIPELINE_RUN
                and record.source_run_id == run_id
                for record in package.records
            ):
                bound.append(entry.manifest_id)
        return tuple(bound)

    def _load_catalog(self) -> tuple[EvidenceCatalogEntry, ...]:
        path = self.evidence_root / EVIDENCE_CATALOG_FILENAME
        try:
            safe = require_regular_file_under(
                self.evidence_root, path, description="evidence authority catalog"
            )
            lines = safe.read_text(encoding="utf-8").splitlines()
            entries = tuple(
                EvidenceCatalogEntry.model_validate(
                    parse_json(line, label="evidence catalog entry")
                )
                for line in lines
                if line.strip()
            )
        except (ArtifactSealError, OSError, UnicodeError, ValueError) as exc:
            raise EvidenceManifestError("evidence authority catalog is invalid") from exc
        previous: str | None = None
        manifests: set[str] = set()
        for entry in entries:
            if entry.previous_entry_sha256 != previous:
                raise EvidenceManifestError("evidence authority catalog hash chain is invalid")
            if entry.manifest_id in manifests:
                raise EvidenceManifestError("evidence manifest is registered more than once")
            manifests.add(entry.manifest_id)
            previous = entry.entry_id
        return entries

    def _register_catalog_binding(
        self,
        manifest_id: str,
        manifest_sha256: str,
        *,
        registered_by: str,
        registration_reason: str,
        authorization_record_id: str | None,
    ) -> None:
        catalog = self.evidence_root / EVIDENCE_CATALOG_FILENAME
        lock = self.evidence_root / ".evidence-catalog.lock"
        with _exclusive_catalog_lock(lock):
            entries = self._load_catalog() if catalog.exists() else ()
            matches = [entry for entry in entries if entry.manifest_id == manifest_id]
            if matches:
                if (
                    len(matches) != 1
                    or matches[0].manifest_sha256 != manifest_sha256
                    or matches[0].registered_by != registered_by
                    or matches[0].registration_reason != registration_reason
                    or matches[0].authorization_record_id != authorization_record_id
                ):
                    raise EvidenceManifestError(
                        "existing evidence catalog binding conflicts with the manifest"
                    )
                return
            entry = EvidenceCatalogEntry.create(
                previous_entry_sha256=entries[-1].entry_id if entries else None,
                manifest_id=manifest_id,
                manifest_sha256=manifest_sha256,
                registered_at=datetime.now(UTC),
                registered_by=registered_by,
                registration_reason=registration_reason,
                authorization_record_id=authorization_record_id,
            )
            try:
                with catalog.open("a", encoding="utf-8", newline="\n") as stream:
                    stream.write(entry.model_dump_json() + "\n")
                    stream.flush()
                    os.fsync(stream.fileno())
            except OSError as exc:
                raise EvidenceManifestError("evidence catalog registration failed") from exc
            self._load_catalog()

    def _resolve_record(self, record: EvidenceRecord) -> Path:
        if record.source_kind is EvidenceSourceKind.LOCAL_INTAKE:
            return self._resolve_local_intake(record)
        run = RunLayout(self.runs_root, record.source_run_id)
        run_directory = run.run_dir
        if run_directory.name != record.source_run_id:
            raise EvidenceManifestError("evidence source run identity is invalid")
        try:
            authority = require_regular_file_under(
                run_directory,
                run_directory / Path(record.source_authority_path),
                description="evidence source authority",
            )
            artifact = require_regular_file_under(
                run_directory,
                run_directory / Path(record.artifact_path),
                description="evidence source artifact",
            )
        except ArtifactSealError as exc:
            raise EvidenceManifestError(str(exc)) from exc
        if sha256_file(authority) != record.source_authority_sha256:
            raise EvidenceManifestError("evidence source authority bytes changed")
        if not file_bytes_match(artifact, record.artifact_sha256, record.artifact_size_bytes):
            raise EvidenceManifestError("evidence source artifact bytes changed")
        self._verify_pipeline_source(run, authority, artifact, record)
        self._verify_layer(artifact, record.layer_name)
        return artifact

    def _resolve_local_intake(self, record: EvidenceRecord) -> Path:
        """Resolve a copied local GIS source through its immutable intake authority."""

        from mining_pipeline.engine.workflows.local_evidence_intake import (
            LocalEvidenceIntakeAuthority,
        )

        try:
            authority = require_regular_file_under(
                self.evidence_root,
                self.evidence_root / Path(record.source_authority_path),
                description="local evidence intake authority",
            )
            artifact = require_regular_file_under(
                self.evidence_root,
                self.evidence_root / Path(record.artifact_path),
                description="local evidence intake artifact",
            )
        except ArtifactSealError as exc:
            raise EvidenceManifestError(str(exc)) from exc
        if sha256_file(authority) != record.source_authority_sha256:
            raise EvidenceManifestError("local evidence intake authority bytes changed")
        if not file_bytes_match(artifact, record.artifact_sha256, record.artifact_size_bytes):
            raise EvidenceManifestError("local evidence intake artifact bytes changed")
        try:
            intake = LocalEvidenceIntakeAuthority.model_validate(
                load_json(authority, label="local evidence intake authority")
            )
        except ValueError as exc:
            raise EvidenceManifestError("local evidence intake authority is invalid") from exc
        if (
            intake.intake_id != record.source_run_id
            or intake.authority_relative_path != record.source_authority_path
            or intake.artifact_relative_path != record.artifact_path
            or intake.artifact_sha256 != record.artifact_sha256
            or intake.artifact_size_bytes != record.artifact_size_bytes
            or intake.artifact_layer != record.layer_name
        ):
            raise EvidenceManifestError("local evidence record differs from its intake authority")
        for source in intake.source_files:
            try:
                source_path = require_regular_file_under(
                    self.evidence_root,
                    self.evidence_root / Path(source.relative_path),
                    description="local evidence intake source",
                )
            except ArtifactSealError as exc:
                raise EvidenceManifestError(str(exc)) from exc
            if not file_bytes_match(source_path, source.sha256, source.size_bytes):
                raise EvidenceManifestError("local evidence intake source bytes changed")
        self._verify_layer(artifact, record.layer_name)
        return artifact

    def _verify_pipeline_source(
        self,
        run: RunLayout,
        authority: Path,
        artifact: Path,
        record: EvidenceRecord,
    ) -> None:
        if record.source_authority_path != "run_manifest.json" or authority != run.manifest_path:
            raise EvidenceManifestError("pipeline evidence must bind the source run manifest")
        relative = artifact.relative_to(run.run_dir.resolve()).as_posix()
        parts = Path(relative).parts
        if len(parts) < 3 or parts[0] != "phases":
            raise EvidenceManifestError(
                "pipeline evidence artifact is not owned by one source phase"
            )
        phase_id = parts[1]
        try:
            # A record names one exact artifact, layer and role, so an operation's sealed result
            # cannot be mistaken for a numbered phase's product here; registration is the
            # explicit declaration that this operation output is evidence.
            source = resolve_source_phase(
                self.runs_root,
                phase_id,
                record.source_run_id,
                require_advance=False,
                require_qaqc_passed=True,
                accepted_workflows=frozenset(item.id for item in SCIENTIFIC_OPERATIONS),
                cache=self.cache,
            )
        except RunStorageError as exc:
            raise EvidenceManifestError(str(exc)) from exc
        matches = [item for item in source.output_artifacts if item.path == relative]
        if len(matches) != 1:
            raise EvidenceManifestError("evidence artifact must resolve to one source phase output")
        output = matches[0]
        if (
            output.sha256 != record.artifact_sha256
            or output.size_bytes != record.artifact_size_bytes
        ):
            raise EvidenceManifestError(
                "evidence source phase is incomplete or has a different seal"
            )

    def _verify_layer(self, artifact: Path, layer_name: str) -> None:
        if artifact.suffix.casefold() != ".gpkg":
            raise EvidenceManifestError("geospatial evidence artifacts must be GeoPackages")
        try:
            layers = fiona.listlayers(artifact)
            if layers.count(layer_name) != 1:
                raise EvidenceManifestError("evidence layer must exist exactly once")
            with fiona.open(artifact, layer=layer_name) as collection:
                if len(collection) == 0:
                    raise EvidenceManifestError("evidence layer must contain at least one feature")
                crs_value = collection.crs_wkt or collection.crs
                actual = CRS.from_user_input(crs_value)
        except EvidenceManifestError:
            raise
        except (CRSError, OSError, TypeError, ValueError) as exc:
            raise EvidenceManifestError(
                "evidence layer is unreadable or lacks valid CRS evidence"
            ) from exc
        # A declared, parseable source CRS is sufficient at this authority boundary. The phase
        # owns deterministic reprojection and records the target CRS; CRS-less layers fail above.
        del actual


def register_pipeline_evidence(
    *,
    runs_root: Path,
    evidence_root: Path,
    target_epsg: int,
    source_run_id: str,
    artifact_path: str,
    layer_name: str,
    evidence_role: EvidenceRole,
    origin: EvidenceOrigin,
    eligible_phases: tuple[PhaseId, ...],
    eligible_modes: tuple[EvidenceExecutionMode, ...],
    target_layer_name: str | None = None,
    evidence_id: str | None = None,
    limitations: tuple[str, ...] = (),
    registered_by: str,
    registration_reason: str,
) -> EvidenceManifest:
    """Register one sealed pipeline output layer as support evidence without review claims."""

    run_id = validate_run_id(source_run_id)
    portable_artifact = canonical_relative_path(artifact_path)
    run_directory = Path(runs_root).absolute() / run_id
    authority = run_directory / "run_manifest.json"
    artifact = run_directory / Path(portable_artifact)
    try:
        authority = require_regular_file_under(
            run_directory, authority, description="evidence source run manifest"
        )
        artifact = require_regular_file_under(
            run_directory, artifact, description="evidence source artifact"
        )
    except ArtifactSealError as exc:
        raise EvidenceManifestError(str(exc)) from exc
    identity = evidence_id or f"EV-{sha256_value((run_id, portable_artifact, layer_name))[:24]}"
    record = EvidenceRecord(
        evidence_id=identity,
        source_kind=EvidenceSourceKind.PIPELINE_RUN,
        source_run_id=run_id,
        source_authority_path="run_manifest.json",
        source_authority_sha256=sha256_file(authority),
        artifact_path=portable_artifact,
        artifact_sha256=sha256_file(artifact),
        artifact_size_bytes=artifact.stat().st_size,
        layer_name=layer_name,
        target_layer_name=target_layer_name,
        evidence_role=evidence_role,
        origin=origin,
        lifecycle_state=EvidenceLifecycleState.SEALED_SUPPORT_EVIDENCE,
        eligible_phases=eligible_phases,
        eligible_modes=eligible_modes,
        limitations=limitations,
    )
    manifest = EvidenceManifest.create(records=(record,))
    EvidenceAuthorityResolver(
        runs_root=runs_root,
        evidence_root=evidence_root,
        target_epsg=target_epsg,
    ).write(
        manifest,
        registered_by=registered_by,
        registration_reason=registration_reason,
    )
    return manifest


@contextmanager
def _exclusive_catalog_lock(path: Path) -> Iterator[None]:
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise EvidenceManifestError(
            "another evidence registration is active or a stale lock requires inspection"
        ) from exc
    except OSError as exc:
        raise EvidenceManifestError("evidence catalog lock could not be created") from exc
    try:
        os.close(descriptor)
        descriptor = -1
        yield
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            raise EvidenceManifestError("evidence catalog lock could not be removed") from exc
