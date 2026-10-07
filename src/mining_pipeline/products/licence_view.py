"""One delivery for a licence that was worked as several areas.

Nergui Undur is surveyed as four areas that do not share a dataset. Sant has a soil grid,
a walking magnetic survey and its own laboratory stream; Zuun has airborne magnetics and the
two IP lines and no geochemistry at all; Kheseg Uul has magnetics and samples submitted but
not yet assayed; Urtiin Gol has a contractor's finished geochemistry package. Each is run on
its own terms, and each produces its own folder.

What a reader wants is neither four deliveries nor one average of them: it is the licence
first - what was surveyed, by what, and what it found - and then each area on its own ground,
stated in the same order every time so two areas can be compared line by line. This module
assembles that, and says plainly where an area has nothing rather than leaving a reader to
infer it from a missing heading.

Nothing here interprets: the counts, thresholds and gaps are read from the manifests and
registers the phases and campaigns already sealed.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from mining_pipeline.core.datasets import directory_transaction
from mining_pipeline.core.datasets.directory_transaction import (
    _journal_path,
    destination_lock,
    install_directory,
)
from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.run_artifacts import has_symlink_component
from mining_pipeline.products.report_docx import (
    Bullets,
    Paragraph,
    Report,
    Section,
    Table,
    write_report,
)

__all__ = [
    "AreaContribution",
    "LicenceView",
    "LicenceDeliveryError",
    "build_licence_view",
]

log = logging.getLogger(__name__)

#: Folder each area occupies in the delivery, numbered so the order is the reading order.
_AREA_DIRECTORY = "{index:02d}_{slug}"
_LICENCE_DIRECTORY = "00_Licence"
#: The interactive viewers, kept together and kept apart from the reports. A QGIS project and
#: a WebGL scene both need software and a working archive to be worth anything, while the PDFs
#: and the report in 00_Licence stand on their own - so a reader who has only a laptop and a
#: deadline should not have to work out which of seven top-level folders they can open.
_VIEWER_DIRECTORY = "90_Interactive_Viewers"
_GIS_DIRECTORY = f"{_VIEWER_DIRECTORY}/QGIS_Projects"
_SCENE_DIRECTORY = f"{_VIEWER_DIRECTORY}/WebGL_3D_Scenes"
_VIEWER_NOTE = """Interactive viewers - not the deliverable itself
================================================

Everything in this folder needs software to open and, in the case of the QGIS projects, the
working archive the campaign was run from. Nothing here carries a finding that is not also in
the reports.

The deliverable that stands on its own is in 00_Licence:
  - the drill-target reports (PDF), one for the licence and one per area
  - the licence report (DOCX)
  - the magnetic anomaly atlas and the MVI and IP reports (PDF)

Open these viewers to interrogate the data. Read the reports to know what it says.
"""


@dataclass(frozen=True)
class AreaContribution:
    """One area's finished work, as folders that already exist.

    ``magnetics`` and ``geochemistry`` are sealed output folders - a magnetic campaign's
    deliverables and a composed phase view. ``delivered`` is a contractor package carried
    across as received, for an area whose geochemistry was not run through the phases.
    """

    slug: str
    name: str
    magnetics: Path | None = None
    geochemistry: Path | None = None
    delivered: Path | None = None
    #: Geophysics that arrived already interpreted rather than as an acquisition the pipeline
    #: can process - a historical profile reconstructed from a report figure, say. Carried as
    #: received, because re-deriving it would assert an acquisition nobody recovered.
    delivered_geophysics: Path | None = None
    #: Anything else this area contributes, as ``(folder name, source)``. Prior exploration and
    #: decision studies belong to an area without being this round's geochemistry or
    #: geophysics, and naming a slot per kind would need a new field for every licence.
    supporting: tuple[tuple[str, Path], ...] = ()
    #: Stated in the area's section verbatim: what is outstanding and why.
    gaps: tuple[str, ...] = ()


@dataclass(frozen=True)
class LicenceView:
    """Where the delivery landed and what went into it."""

    root: Path
    report: Path
    areas: tuple[str, ...]
    files: int
    bytes: int
    qgis_projects: tuple[Path, ...] = field(default_factory=tuple)
    scenes: tuple[Path, ...] = field(default_factory=tuple)
    #: Complete deliveries have no uncarried files; failed attempts raise instead of returning.
    uncarried: tuple[str, ...] = field(default_factory=tuple)
    delivery_manifest: Path | None = None
    cleanup_pending: bool = False
    cleanup_manifest: Path | None = None


class LicenceDeliveryError(ValueError):
    """A failed delivery attempt, with a persistent failure inventory."""

    def __init__(self, message: str, failure_manifest: Path, report: Path | None = None):
        super().__init__(f"{message}; failure inventory: {failure_manifest}")
        self.failure_manifest = failure_manifest
        self.report = report


#: Written into every delivery root. A rebuild replaces a folder only if it finds this, so
#: an output_dir aimed by accident at an archive or a results root is refused rather than
#: recursively deleted before anything has been validated.
_MARKER = ".licence-view"


def _check_destination_location(root: Path, sources: Sequence[Path]) -> None:
    if has_symlink_component(root) or root.is_junction():
        raise ValueError(f"delivery root contains a linked path: {root}")
    resolved = root.expanduser().resolve(strict=False)
    for source in sources:
        other = Path(source).expanduser().resolve(strict=False)
        if resolved == other or resolved in other.parents or other in resolved.parents:
            raise ValueError(
                f"delivery root overlaps a source it is being built from: {resolved} ; {other}"
            )


def _refuse_unsafe_destination(root: Path, sources: Sequence[Path]) -> None:
    """Accept an empty folder or an owned delivery at a safe source-independent location."""
    _check_destination_location(root, sources)
    resolved = root.expanduser().resolve(strict=False)
    if not resolved.exists():
        return
    if not resolved.is_dir():
        raise ValueError(f"delivery root is not a directory: {resolved}")
    if any(resolved.iterdir()) and not (resolved / _MARKER).is_file():
        raise ValueError(
            f"delivery root is not empty and was not written by this product: {resolved}. "
            "Remove it deliberately, or build into a new folder."
        )


def _copy_tree(
    source: Path, destination: Path, *, package_root: Path, entries: list[dict]
) -> tuple[int, tuple[str, ...]]:
    """Collect verified copies and actual errors without publishing an incomplete tree."""

    source = source.expanduser().absolute()
    copied = 0
    unreadable: list[str] = []

    def failed(item: Path, status: str, error: Exception, target=None, digest=None, stage=None):
        unreadable.append(str(item))
        entries.append(
            {
                "source": str(item),
                "destination": target.relative_to(package_root).as_posix() if target else None,
                "status": status,
                "stage": stage or status.removesuffix("_failed"),
                "source_sha256": digest,
                "copied_sha256": None,
                "error_type": type(error).__name__,
                "error_reason": str(error),
            }
        )

    if has_symlink_component(source) or source.is_junction():
        failed(source, "source_failed", ValueError("source contains a linked path"))
        return (0, tuple(unreadable))
    try:
        source.stat()
        if not source.is_dir():
            raise NotADirectoryError(f"source is not a directory: {source}")
    except OSError as error:
        failed(
            source,
            "source_missing" if isinstance(error, FileNotFoundError) else "source_failed",
            error,
        )
        return (0, tuple(unreadable))

    def _unwalkable(error: OSError) -> None:
        failed(Path(error.filename or source), "traversal_failed", error)

    for directory, subdirs, names in os.walk(source, onerror=_unwalkable):
        for name in tuple(subdirs):
            child = Path(directory) / name
            if child.is_symlink() or child.is_junction():
                subdirs.remove(name)
                failed(child, "source_failed", ValueError("source directory is linked"))
        for name in sorted(names):
            item = Path(directory) / name
            target = destination / item.relative_to(source)
            digest = None
            stage = "source_hash"
            try:
                if item.is_symlink():
                    raise ValueError("source file is linked")
                digest = sha256_file(item)
                stage = "copy"
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, target)
                stage = "copy_verification"
                copied_digest = sha256_file(target)
                if copied_digest != digest or sha256_file(item) != digest:
                    raise ValueError("source changed or copied bytes do not match the source hash")
                entries.append(
                    {
                        "source": str(item),
                        "destination": target.relative_to(package_root).as_posix(),
                        "status": "copied_verified",
                        "stage": stage,
                        "source_sha256": digest,
                        "copied_sha256": copied_digest,
                        "error_type": None,
                        "error_reason": None,
                    }
                )
                copied += 1
            except (OSError, ValueError) as error:
                failed(item, "copy_failed", error, target, digest, stage)
    return (copied, tuple(unreadable))


def _area_readme(
    area: AreaContribution, counts: dict[str, int], *, covered_by_licence: bool
) -> str:
    """What this folder holds, and where the rest of the area's work is."""

    lines = [f"{area.name} ({area.slug})", "=" * len(f"{area.name} ({area.slug})"), ""]
    if counts:
        lines.append("Held here:")
        lines.extend(f"  {label}: {count} file(s)" for label, count in sorted(counts.items()))
    else:
        lines.append("Nothing is held in this folder.")
    lines.append("")
    if covered_by_licence:
        lines.append(
            "This area's magnetic lines belong to the licence-wide campaign and are delivered"
        )
        lines.append("once, in 00_Licence, rather than copied into each area they cover.")
        lines.append("")
    if area.gaps:
        lines.append("Outstanding:")
        lines.extend(f"  - {gap}" for gap in area.gaps)
        lines.append("")
    lines.append("The licence report in 00_Licence carries this area's section in full.")
    return "\n".join(lines) + "\n"


def _write_index(path: Path, title: str, targets: Sequence[Path], root: Path, note: str) -> None:
    lines = [title, "=" * len(title), "", note, ""]
    if targets:
        lines.extend(f"  {target.relative_to(root)}" for target in targets)
    else:
        lines.append("  (none)")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _manifest(folder: Path | None) -> dict:
    """The campaign manifest a magnetic deliverables folder carries, if it has one."""

    if folder is None or not folder.is_dir():
        return {}
    for path in sorted(folder.glob("*_Magnetic_Campaign_Manifest_v01.json")):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
    return {}


def _covered_slugs(manifest: dict) -> frozenset[str]:
    """Which areas a campaign covers, taken from the roots it was actually run over.

    A campaign built from three sub-area folders belongs to the licence, not to whichever
    area happens to be listed first. Saying otherwise would report the other two as having
    no magnetic survey when their lines are in this very campaign.
    """

    return frozenset(
        Path(root).name.casefold() for root in (manifest.get("source_roots") or ()) if root
    )


def _metric(manifest: dict, name: str, default: str = "-") -> str:
    value = (manifest.get("metrics") or {}).get(name)
    if value is None:
        return default
    if isinstance(value, float):
        return f"{value:,.2f}"
    if isinstance(value, int):
        return f"{value:,}"
    return str(value)


def _lines(manifest: dict) -> str:
    """Production lines where the survey flew, ground lines where it walked."""

    flown = (manifest.get("metrics") or {}).get("production_lines")
    return _metric(manifest, "production_lines" if flown else "ground_lines")


def _observations(manifest: dict) -> str:
    flown = (manifest.get("metrics") or {}).get("production_lines")
    return _metric(manifest, "observations_10hz" if flown else "ground_observations")


def _survey_table(
    areas: Sequence[AreaContribution],
    manifests: dict[str, dict],
    licence_manifest: dict | None = None,
    covered: frozenset[str] = frozenset(),
) -> Table:
    rows = []
    if licence_manifest:
        rows.append(
            (
                f"Licence-wide ({', '.join(sorted(covered))})",
                licence_manifest.get("stage", "-"),
                _lines(licence_manifest),
                _observations(licence_manifest),
                _metric(licence_manifest, "anomaly_picks"),
                _metric(licence_manifest, "anomaly_threshold"),
            )
        )
    for area in areas:
        manifest = manifests.get(area.slug, {})
        if not manifest and area.slug.casefold() in covered:
            rows.append((area.name, "in the licence-wide campaign", "-", "-", "-", "-"))
            continue
        rows.append(
            (
                area.name,
                manifest.get("stage", "-"),
                _lines(manifest),
                _observations(manifest),
                _metric(manifest, "anomaly_picks"),
                _metric(manifest, "anomaly_threshold"),
            )
        )
    return Table(
        header=("Area", "Stage", "Lines", "Observations", "Picks", "Pick threshold (nT)"),
        rows=tuple(rows),
    )


def _licence_section(
    areas: Sequence[AreaContribution],
    manifests: dict[str, dict],
    uncarried: Sequence[str] = (),
    licence_manifest: dict | None = None,
    covered: frozenset[str] = frozenset(),
    interpretation: dict[str, int] | None = None,
) -> Section:
    surveyed = [a.name for a in areas if a.magnetics is not None or a.slug.casefold() in covered]
    assayed = [a.name for a in areas if a.geochemistry is not None or a.delivered is not None]
    blocks: list = [
        Paragraph(
            "The licence is worked as separate areas. Magnetic coverage exists over "
            f"{len(surveyed)} of {len(areas)} ({', '.join(surveyed) or 'none'}); geochemistry "
            f"exists for {len(assayed)} ({', '.join(assayed) or 'none'}). The areas are not "
            "averaged together: a pick threshold set by the loudest ground would bury the "
            "quietest, so each area is picked against its own background and reported on its "
            "own sheet below."
        ),
    ]
    if licence_manifest:
        blocks.append(
            Paragraph(
                "One magnetic campaign spans "
                f"{', '.join(sorted(covered)) or 'several areas'}: "
                f"{_lines(licence_manifest)} production line(s), "
                f"{_observations(licence_manifest)} reading(s), "
                f"{_metric(licence_manifest, 'anomaly_picks')} anomaly pick(s) against a "
                f"{_metric(licence_manifest, 'anomaly_threshold')} nT threshold, and "
                f"{_metric(licence_manifest, 'ip_inverted_lines')} inverted IP line(s). "
                "Its products are in 00_Licence; the areas it covers do not repeat them."
            )
        )
    blocks.append(_survey_table(areas, manifests, licence_manifest, covered))
    if interpretation:
        blocks.append(
            Paragraph(
                "Licence-wide interpretation derived from the sealed area work, in 00_Licence. "
                "These are model-derived estimates over ground the surveys covered, not "
                "measurements of geological boundaries, and each product states the threshold "
                "it was cut at and the band that threshold is worth:"
            )
        )
        blocks.append(
            Bullets(
                items=tuple(
                    f"{label.replace('_', ' ')}: {count} file(s)"
                    for label, count in sorted(interpretation.items())
                )
            )
        )
    gaps = [f"{area.name}: {gap}" for area in areas for gap in area.gaps]
    if uncarried:
        gaps.append(
            f"{len(uncarried)} source entry or entries could not be copied. This attempt "
            "is incomplete; their actual errors are recorded in the failure inventory."
        )
    if gaps:
        blocks.append(Paragraph("Outstanding across the licence:"))
        blocks.append(Bullets(items=tuple(gaps)))
    return Section(heading="The licence", blocks=tuple(blocks), level=1)


def _area_section(
    area: AreaContribution,
    manifest: dict,
    holdings: dict[str, int],
    *,
    covered_by_licence: bool = False,
) -> Section:
    blocks: list = []
    if manifest:
        blocks.append(
            Paragraph(
                f"Magnetics: {manifest.get('stage', 'unknown stage')}, "
                f"{_metric(manifest, 'anomaly_picks')} anomaly pick(s) against a "
                f"{_metric(manifest, 'anomaly_threshold')} nT threshold. "
                f"Status {manifest.get('status', 'unknown')}."
            )
        )
    elif covered_by_licence:
        blocks.append(
            Paragraph(
                "Magnetics: this area's lines are part of the licence-wide campaign, which is "
                "reported under The licence above and delivered in 00_Licence. They are not "
                "repeated here, and the area is not separately picked."
            )
        )
    elif area.magnetics is None:
        blocks.append(Paragraph("Magnetics: no survey covers this area."))
    if area.delivered_geophysics is not None:
        blocks.append(
            Paragraph(
                "Geophysics carried as delivered: an interpretation that arrived finished "
                "rather than as an acquisition. It is reproduced unchanged and its own "
                "metadata states its limits; the pipeline does not re-derive it."
            )
        )
    if area.geochemistry is not None:
        blocks.append(
            Paragraph(
                "Geochemistry: run through the pipeline phases; the sealed products are in "
                "this folder and carry their own QA/QC logs."
            )
        )
    elif area.delivered is not None:
        blocks.append(
            Paragraph(
                "Geochemistry: carried across as the contractor delivered it. The package is "
                "reproduced unchanged; its interpretation is the contractor's, not this "
                "pipeline's."
            )
        )
    else:
        blocks.append(Paragraph("Geochemistry: none held for this area."))
    if holdings:
        blocks.append(
            Table(
                header=("Folder", "Files"),
                rows=tuple((name, f"{count:,}") for name, count in sorted(holdings.items())),
            )
        )
    if area.gaps:
        blocks.append(Paragraph("Outstanding:"))
        blocks.append(Bullets(items=area.gaps))
    return Section(heading=area.name, blocks=tuple(blocks), level=1)


def _inventory(root: Path) -> dict[str, str]:
    if not root.exists():
        return {}
    entries = {}
    for path in (root, *root.rglob("*")):
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"delivery contains a linked entry: {path}")
        entries[path.relative_to(root).as_posix()] = (
            sha256_file(path) if path.is_file() else "directory"
        )
    return entries


def _verify_delivery(root: Path) -> None:
    import zipfile

    payload = json.loads((root / "Delivery_Manifest.json").read_text(encoding="utf-8"))
    if payload["status"] != "complete" or not (root / _MARKER).is_file():
        raise ValueError("licence delivery is not a complete owned generation")
    actual = {
        name: digest
        for name, digest in _inventory(root).items()
        if digest != "directory" and name != "Delivery_Manifest.json"
    }
    if actual != payload["products"]:
        raise ValueError("licence delivery product inventory or hashes changed")
    for entry in payload["source_files"]:
        if (
            entry["status"] != "copied_verified"
            or entry["source_sha256"] != entry["copied_sha256"]
            or actual.get(entry["destination"]) != entry["copied_sha256"]
        ):
            raise ValueError("licence delivery contains an unverified source copy")
    with zipfile.ZipFile(root / payload["report"]) as document:
        if document.testzip() is not None or "word/document.xml" not in document.namelist():
            raise ValueError("licence report is not a readable Word document")


def _relative_slot(value: str) -> None:
    path = Path(value)
    if not value or path.is_absolute() or path.drive or any(p in {".", ".."} for p in path.parts):
        raise ValueError(f"delivery folder name is not contained: {value!r}")


def _publication_failure(root: Path, previous: dict, *, install_attempted: bool) -> dict:
    if not install_attempted:
        return {"status": "failed", "publication_status": "not_published"}
    # Installation can fail after moving the new generation into place. The shared journal
    # distinguishes unfinished recovery from a rollback that restored the initial bytes.
    journal = _journal_path(root)
    try:
        if journal.is_file():
            return {
                "status": "recovery_required",
                "publication_status": "unknown",
                "transaction_journal": {
                    "path": str(journal),
                    "sha256": sha256_file(journal),
                    "document": json.loads(journal.read_text(encoding="utf-8")),
                },
            }
        if _inventory(root) == previous:
            return {"status": "failed", "publication_status": "not_published"}
    except (OSError, ValueError) as error:
        return {
            "status": "failed",
            "publication_status": "unknown",
            "publication_verification_error_type": type(error).__name__,
            "publication_verification_error_reason": str(error),
        }
    return {"status": "failed", "publication_status": "unknown"}


def _validate_recovery_ownership(root: Path, sources: Sequence[Path]) -> None:
    journal = _journal_path(root)
    if not journal.exists():
        return
    if has_symlink_component(journal) or journal.is_junction():
        raise ValueError("licence recovery journal contains a linked path")
    document = json.loads(journal.read_text(encoding="utf-8"))
    name = document.get("backup")
    if (
        document.get("version") != 1
        or document.get("destination") != root.name
        or not isinstance(name, str)
        or Path(name).name != name
        or not name.startswith(".tx-backup-")
        or "/" in name
        or "\\" in name
    ):
        raise ValueError("licence recovery journal has no valid local backup")
    backup = root.parent / name
    _check_destination_location(backup, sources)
    for generation in (root, backup):
        marker = generation / _MARKER
        if marker.is_symlink() or marker.is_junction():
            raise ValueError("licence recovery ownership marker is linked")
    if backup.exists():
        if not backup.is_dir():
            raise ValueError("licence recovery backup is not a directory")
        if any(backup.iterdir()):
            # The current generation cannot establish ownership of a different backup.
            # An early interrupted move without a marker stays recoverable for inspection.
            if not (backup / _MARKER).is_file():
                raise ValueError(
                    "licence recovery backup ownership is unproved; preserve it for review"
                )
            return
    if (root / _MARKER).is_file():
        return
    if any(
        generation.exists() and (not generation.is_dir() or any(generation.iterdir()))
        for generation in (root, backup)
    ):
        raise ValueError("pending transaction was not written by the licence delivery product")


def _destination_inventory(root: Path, sources: Sequence[Path]) -> dict[str, str]:
    with destination_lock(root):
        _validate_recovery_ownership(root, sources)
        journal = _journal_path(root)
        if journal.exists():
            # Recovery and its resulting snapshot must observe the same locked generation.
            directory_transaction._recover(root, journal)
        _refuse_unsafe_destination(root, sources)
        return _inventory(root)


def _cleanup_stage(
    temporary: TemporaryDirectory, root: Path, publication_status: str
) -> tuple[bool, Path | None]:
    try:
        temporary.cleanup()
    except OSError as error:
        manifest = root.parent / f".{root.name}.cleanup-{uuid4().hex}.json"
        payload = {
            "schema": "LicenceDeliveryCleanup1.0",
            "status": "cleanup_pending",
            "publication_status": publication_status,
            "destination": str(root),
            "staging_directory": str(temporary.name),
            "error_type": type(error).__name__,
            "error_reason": str(error),
        }
        try:
            manifest.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as manifest_error:
            log.warning(
                "Staging cleanup remains pending at %s: %s; cleanup inventory could not be written: %s",
                temporary.name,
                error,
                manifest_error,
            )
            return True, None
        log.warning("Staging cleanup remains pending; inventory: %s", manifest)
        return True, manifest
    return False, None


def build_licence_view(
    *,
    licence_name: str,
    project_code: str,
    areas: Sequence[AreaContribution],
    output_dir: Path,
    generated_at: str,
    licence_magnetics: Path | None = None,
    licence_interpretation: Sequence[tuple[str, Path]] = (),
) -> LicenceView:
    """Stage verified source copies and a report before replacing an owned delivery.

    Failed attempts raise with a persistent error inventory. Interrupted rollback retains
    the shared transaction journal and recoverable originals; the inventory records unknown
    publication state rather than claiming that installed bytes have been removed.
    """
    root = Path(output_dir).expanduser()
    sources = [
        Path(path)
        for area in areas
        for path in (area.magnetics, area.geochemistry, area.delivered, area.delivered_geophysics)
        if path is not None
    ]
    sources.extend(Path(path) for area in areas for _label, path in area.supporting)
    sources.extend(Path(path) for _label, path in licence_interpretation)
    if licence_magnetics is not None:
        sources.append(Path(licence_magnetics))
    _check_destination_location(root, sources)
    if not _journal_path(root).exists():
        _refuse_unsafe_destination(root, sources)
    root = root.resolve()
    _relative_slot(project_code)
    if len(Path(project_code).parts) != 1:
        raise ValueError("project code must be a single filename component")
    for area in areas:
        _relative_slot(area.slug)
        if len(Path(area.slug).parts) != 1:
            raise ValueError("area slug must be a single folder component")
        for label, _source in area.supporting:
            _relative_slot(label)
    for label, _source in licence_interpretation:
        _relative_slot(label)
    previous: dict[str, str] = {}
    root.parent.mkdir(parents=True, exist_ok=True)
    entries: list[dict] = []
    staged = None
    install_attempted = False
    recovery_attempted = False
    publication_status = "not_published"
    temporary = TemporaryDirectory(dir=root.parent, prefix=".licence-stage-")
    staging = Path(temporary.name) / "products"
    try:
        try:
            recovery_attempted = True
            previous = _destination_inventory(root, sources)
            recovery_attempted = False
            staged = _build_staged(
                licence_name=licence_name,
                project_code=project_code,
                areas=areas,
                output_dir=staging,
                generated_at=generated_at,
                licence_magnetics=licence_magnetics,
                licence_interpretation=licence_interpretation,
                source_files=entries,
            )
            if staged.uncarried:
                raise ValueError(
                    f"{len(staged.uncarried)} source entry or entries could not be copied"
                )
            products = {
                name: identity
                for name, identity in _inventory(staging).items()
                if identity != "directory"
            }
            manifest = {
                "schema": "LicenceDelivery1.0",
                "status": "complete",
                "source_files": entries,
                "products": products,
                "report": staged.report.relative_to(staging).as_posix(),
            }
            (staging / "Delivery_Manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
            )

            def unchanged(destination):
                _refuse_unsafe_destination(destination, sources)
                if _inventory(destination) != previous:
                    raise ValueError("licence delivery changed while replacement was staged")

            install_attempted = True
            install_directory(
                staging,
                root,
                _verify_delivery,
                validate_destination=unchanged,
                validate_recovery=lambda destination: _validate_recovery_ownership(
                    destination, sources
                ),
            )
            publication_status = "published"
        except Exception as error:
            attempt = root.parent / f".{root.name}.failed-{uuid4().hex}"
            failure_manifest = Path(f"{attempt}.json")
            report_path = None
            failure = {
                "schema": "LicenceDeliveryAttempt1.0",
                **_publication_failure(
                    root, previous, install_attempted=install_attempted or recovery_attempted
                ),
                "destination": str(root),
                "source_files": entries,
                "error_type": type(error).__name__,
                "error_reason": str(error),
                "report": str(report_path) if report_path else None,
            }
            publication_status = failure["publication_status"]
            failure_manifest.write_text(
                json.dumps(failure, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            if staged is not None and staged.uncarried and staged.report.is_file():
                candidate = Path(f"{attempt}.docx")
                try:
                    candidate.write_bytes(staged.report.read_bytes())
                    report_path = candidate
                    failure["report"] = str(report_path)
                except OSError as report_error:
                    failure["report_error_type"] = type(report_error).__name__
                    failure["report_error_reason"] = str(report_error)
                failure_manifest.write_text(
                    json.dumps(failure, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            raise LicenceDeliveryError(
                "Licence delivery attempt failed", failure_manifest, report_path
            ) from error
    finally:
        cleanup_pending, cleanup_manifest = _cleanup_stage(temporary, root, publication_status)
    files = [path for path in root.rglob("*") if path.is_file()]
    assert staged is not None
    return LicenceView(
        root=root,
        report=root / staged.report.relative_to(staging),
        areas=staged.areas,
        files=len(files),
        bytes=sum(path.stat().st_size for path in files),
        qgis_projects=tuple(root / path.relative_to(staging) for path in staged.qgis_projects),
        scenes=tuple(root / path.relative_to(staging) for path in staged.scenes),
        delivery_manifest=root / "Delivery_Manifest.json",
        cleanup_pending=cleanup_pending,
        cleanup_manifest=cleanup_manifest,
    )


def _build_staged(
    *,
    licence_name: str,
    project_code: str,
    areas: Sequence[AreaContribution],
    output_dir: Path,
    generated_at: str,
    licence_magnetics: Path | None = None,
    licence_interpretation: Sequence[tuple[str, Path]] = (),
    source_files: list[dict],
) -> LicenceView:
    """Assemble one delivery folder for a licence and write its combined report.

    ``licence_interpretation`` carries licence-wide products derived from the sealed area work
    - a target-geometry table, a coincidence stack, the historical drilling in 3-D - into
    ``00_Licence``. The caller publishes this generation only after its source copies and
    report archive have passed verification.
    """

    root = Path(output_dir)
    sources = [
        Path(path)
        for area in areas
        for path in (area.magnetics, area.geochemistry, area.delivered, area.delivered_geophysics)
        if path is not None
    ]
    sources.extend(Path(path) for area in areas for _label, path in area.supporting)
    sources.extend(Path(path) for _label, path in licence_interpretation)
    if licence_magnetics is not None:
        sources.append(Path(licence_magnetics))
    _refuse_unsafe_destination(root, sources)
    root.mkdir(parents=True)
    (root / _MARKER).write_text(
        "Written by mining_pipeline.products.licence_view. Its presence is what allows "
        "a rebuild to replace this folder; without it the delivery refuses to delete "
        "anything.\n",
        encoding="utf-8",
    )

    manifests: dict[str, dict] = {}
    holdings: dict[str, dict[str, int]] = {}
    qgis: list[Path] = []
    scenes: list[Path] = []
    uncarried: list[str] = []
    licence_dir = root / _LICENCE_DIRECTORY
    licence_dir.mkdir()
    if licence_magnetics is not None:
        _, unreadable = _copy_tree(
            Path(licence_magnetics),
            licence_dir / "magnetics",
            package_root=root,
            entries=source_files,
        )
        uncarried.extend(unreadable)
    licence_manifest = _manifest(licence_dir / "magnetics")
    covered = _covered_slugs(licence_manifest)

    for index, area in enumerate(areas, start=1):
        folder = root / _AREA_DIRECTORY.format(index=index, slug=area.slug)
        folder.mkdir()
        counts: dict[str, int] = {}
        for label, source in (
            ("magnetics", area.magnetics),
            ("geochemistry", area.geochemistry),
            ("delivered_geochemistry", area.delivered),
            ("delivered_geophysics", area.delivered_geophysics),
            *area.supporting,
        ):
            if source is None:
                continue
            files, unreadable = _copy_tree(
                Path(source), folder / label, package_root=root, entries=source_files
            )
            if files:
                counts[label] = files
            uncarried.extend(unreadable)
        holdings[area.slug] = counts
        manifests[area.slug] = _manifest(folder / "magnetics")
        # An area whose work is all licence-wide owns an empty folder otherwise, which reads
        # as a packaging fault rather than as the fact it is.
        (folder / "README.txt").write_text(
            _area_readme(area, counts, covered_by_licence=area.slug.casefold() in covered),
            encoding="utf-8",
        )

    # The GIS projects and the 3-D scenes are indexed from one place so they need not be
    # hunted for - and that place is deliberately apart from the reports, because a viewer
    # needs software and an archive while a report needs neither.
    gis_dir = root / _GIS_DIRECTORY
    scene_dir = root / _SCENE_DIRECTORY
    gis_dir.mkdir(parents=True)
    scene_dir.mkdir(parents=True)
    # A QGIS project addresses its layers relative to itself, and a campaign project also
    # reaches out to the licence's imagery, geology and terrain. Copying one into an index
    # folder silently invalidates every layer outside the tree that moved with it - 21 of
    # 157 here - so the projects stay where their data is and this folder points at them.
    for index, area in enumerate(areas, start=1):
        folder = root / _AREA_DIRECTORY.format(index=index, slug=area.slug)
        qgis.extend(sorted(folder.rglob("*.qgz")))
        scenes.extend(sorted(folder.rglob("*_3D_Scene_*.html")))

    if licence_magnetics is not None:
        qgis.extend(sorted((licence_dir / "magnetics").rglob("*.qgz")))
        scenes.extend(sorted((licence_dir / "magnetics").rglob("*_3D_Scene_*.html")))
    interpretation: dict[str, int] = {}
    for label, source in licence_interpretation:
        carried, unreadable = _copy_tree(
            Path(source), licence_dir / label, package_root=root, entries=source_files
        )
        uncarried.extend(unreadable)
        interpretation[label] = carried
        qgis.extend(sorted((licence_dir / label).rglob("*.qgz")))
        scenes.extend(sorted((licence_dir / label).rglob("*_3D_Scene_*.html")))
    report = Report(
        title=f"{licence_name} - geochemistry and geophysics across {len(areas)} areas",
        subtitle=(
            f"Licence {project_code}",
            f"Assembled {generated_at}",
            "Each area is reported on its own ground; nothing is averaged across areas.",
        ),
        sections=(
            _licence_section(
                areas, manifests, uncarried, licence_manifest, covered, interpretation
            ),
            *(
                _area_section(
                    area,
                    manifests.get(area.slug, {}),
                    holdings.get(area.slug, {}),
                    covered_by_licence=area.slug.casefold() in covered,
                )
                for area in areas
            ),
        ),
    )
    if uncarried:
        report = Report(
            title=f"{licence_name} - unpublished delivery attempt",
            subtitle=(f"Licence {project_code}", f"Attempted {generated_at}"),
            sections=(
                Section(
                    heading="Source copy failures",
                    blocks=(
                        Paragraph(
                            "No new licence package was published. The source entries below "
                            "could not be copied and verified; no secondary delivery location "
                            "has been established."
                        ),
                        Bullets(
                            items=tuple(
                                f"{entry['source']}: {entry['error_type']}: {entry['error_reason']}"
                                for entry in source_files
                                if entry["status"] != "copied_verified"
                            )
                        ),
                    ),
                    level=1,
                ),
            ),
        )
    report_path = write_report(report, licence_dir / f"{project_code}_Licence_Report_v01.docx")

    (root / _VIEWER_DIRECTORY / "README.txt").write_text(_VIEWER_NOTE, encoding="utf-8")
    _write_index(
        gis_dir / "README.txt",
        "QGIS projects in this delivery",
        qgis,
        root,
        "Each project is left beside the data it addresses; opening a copy from elsewhere "
        "invalidates every layer it reaches by a relative path. A magnetic campaign "
        "project additionally drapes the licence's imagery, geology and terrain, which "
        "are Phase 02 and 03 products and are not carried in this delivery: those layers "
        "resolve only against the working archive the campaign was run from. The "
        "magnetic layers themselves are complete here.",
    )
    _write_index(
        scene_dir / "README.txt",
        "3-D scenes in this delivery",
        scenes,
        root,
        "A scene is a self-contained page; it is listed here and left with its campaign.",
    )
    files = [path for path in root.rglob("*") if path.is_file()]
    return LicenceView(
        root=root,
        report=report_path,
        areas=tuple(area.slug for area in areas),
        files=len(files),
        bytes=sum(path.stat().st_size for path in files),
        qgis_projects=tuple(qgis),
        scenes=tuple(scenes),
        uncarried=tuple(uncarried),
    )
