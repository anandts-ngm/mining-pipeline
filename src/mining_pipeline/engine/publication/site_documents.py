"""Publish a licence's documents beside its 3-D view: its QGIS project and its package PDFs.

The documents are those of the licence's final deliverables, which the local file
``config/deliverables/<licence>.json`` lists (``runs prune`` keeps the same runs). Of each run
listed:

- a licence project (``interpretation.licence-project``) gives its ``project/`` folder as one zip,
  ``<project>_Licence_QGIS_Project.zip``, holding the folder under one top folder with every
  layer path relative to the project, so it opens once unzipped;
- a package gives every PDF its ``package/*_Index.json`` lists: the package's own PDF first, then
  its per-area PDFs.

Each document is filed under a group, the tab the view lists it in and the heading the documents
page lists it under: the licence project under ``QGIS project``, a PDF under the subject of its
package's kind, the ``package`` its index names (``licence_project.SUBJECTS``), or under
``Other`` where no subject has that kind.

The run must be finished with its seals intact, as for a view, and every file is checked against
the run's seal: a PDF before it is copied, and each file of a project as it goes into the zip.
The zip is built the same way every time (files in the order of their paths, a fixed time, fixed
permissions, deflated at level 6), so one run gives the same bytes with the same zlib.

The documents go to the site as one release of the licence on the ``DOCUMENTS`` shelf, each file
as ``<run id>/<file>`` with a page (``index.html``) listing them in English and Mongolian, and are
served at ``/documents/<licence>/``. A release is published, checked, shown and kept for rollback
as a view's is (``web_site``), and the site's manifest lists the documents under the licence, so
the view's Documents button offers them. The licence's view must be shown first.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.paths import accessible_path
from mining_pipeline.core.datasets.run_artifacts import RunOutputArtifact
from mining_pipeline.core.datasets.run_records import validate_run_id
from mining_pipeline.engine.chain import release_set
from mining_pipeline.engine.publication.web_site import (
    DOCUMENTS,
    LICENCE_PATTERN,
    PAGE,
    VIEWS,
    SiteError,
    SiteServer,
    SiteTarget,
    ViewFile,
    front_with,
    licence_path,
    plan_release,
    release_name,
    served_name,
    upload_release,
)
from mining_pipeline.engine.storage.run_manifest import load_run_manifest
from mining_pipeline.engine.storage.run_storage import RunLayout
from mining_pipeline.products.licence_project import FOLDER as PROJECT_FOLDER
from mining_pipeline.products.licence_project import PACKAGE_SUBJECTS, SUBJECTS
from mining_pipeline.products.site_page import PAGE_STYLE, both

PROJECT, PDF = "qgis-project", "pdf"
PACKAGE_INDEX = re.compile(r"^phases/[^/]+/scientific/package/(?P<stem>[^/]+)_Index\.json$")
LICENCE_PROJECT = re.compile(
    rf"^(?P<folder>phases/[^/]+/scientific/{PROJECT_FOLDER})/(?P<stem>[^/]+_Licence)\.qgz$"
)
PROJECT_GROUP, OTHER = "QGIS project", "Other"
#: The groups in the order the view's tabs and the documents page list them.
GROUPS = (PROJECT_GROUP, *(subject.name for subject in SUBJECTS), OTHER)
#: Each group's name in Mongolian, for the documents page. The view's dictionary
#: (``products/viewer/scene_i18n.ts``) must give each the same, which a test holds.
MONGOLIAN = {
    PROJECT_GROUP: "QGIS төсөл",
    "Magnetics": "Соронзон хайгуул",
    "IP": "Өдөөгдсөн туйлшрал (ӨТ)",
    "Geology": "Геологи",
    "Geochemistry": "Геохими",
    "Remote sensing": "Зайнаас тандан судлал",
    "Targeting": "Хайгуулын зорилт",
    "Drilling": "Өрөмдлөг",
    "Trenching": "Суваг",
    OTHER: "Бусад",
}
#: The earliest time a zip can hold, given to every file of a project's zip.
ZIP_TIME = (1980, 1, 1, 0, 0, 0)
ZIP_LEVEL = 6


class _Deliverable(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    run_id: str
    run: str
    what: str = ""
    #: False for a deliverable kept only because others read it (a processing run whose own
    #: sheets a rebuilt package replaces): it stays a deliverable but offers no document.
    documents: bool = True
    #: Why a deliverable is kept beside the current set on purpose (``release_set``): it stays a
    #: deliverable but offers no document, so no superseded design is handed out as current.
    historical: str | None = None
    #: The run ``what`` was written for, where an update moved the entry to a later run and its
    #: words were not written again (``update_record.repoint``).
    what_written_for: str | None = None

    @property
    def described(self) -> str:
        """``what`` as the site shows it: said to be written for an earlier run where it was."""

        if not self.what or self.what_written_for in (None, self.run_id):
            return self.what
        return f"Written for run {self.what_written_for}, not yet for this run: {self.what}"


class _DeliverablesFile(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    licence: str = ""
    updated: str | None = None
    deliverables: list[_Deliverable] = Field(default_factory=list)


@dataclass(frozen=True)
class Deliverables:
    """A licence's list of final deliverables and the licence's path on the site."""

    path: Path
    licence: str
    sha256: str
    updated: str | None
    entries: tuple[_Deliverable, ...]


def deliverables_file(token: str, folder: Path | None = None) -> Path:
    """The deliverables file ``token`` names: the file itself, or a licence's path on the site,
    whose register is in ``folder`` (``release_set.DELIVERABLES`` by default)."""

    folder = release_set.DELIVERABLES if folder is None else folder
    path = Path(token)
    if path.is_file():
        return path
    if LICENCE_PATTERN.fullmatch(token):
        candidate = Path(folder) / f"{token.replace('-', '_')}.json"
        if candidate.is_file():
            return candidate
        raise ValueError(f"no deliverables file {candidate} for {token}; name the file itself")
    raise ValueError(f"{token} is neither a deliverables file nor a licence's path on the site")


def load_deliverables(path: Path, licence: str | None = None) -> Deliverables:
    """The deliverables ``path`` lists, for ``licence`` or the licence its file's name gives."""

    path = Path(path)
    document = _DeliverablesFile.model_validate_json(path.read_text(encoding="utf-8"))
    if licence is None:
        try:
            licence = licence_path(path.stem.replace("_", "-"))
        except ValueError as exc:
            raise ValueError(f"{path.name} gives no licence path; name one with --licence") from exc
    seen: set[str] = set()
    for entry in document.deliverables:
        if validate_run_id(entry.run_id) in seen:
            raise ValueError(f"{path} lists run {entry.run_id} twice")
        seen.add(entry.run_id)
    return Deliverables(
        path=path,
        licence=licence_path(licence),
        sha256=sha256_file(path),
        updated=document.updated,
        entries=tuple(document.deliverables),
    )


@dataclass(frozen=True)
class SiteDocument:
    """One document of a licence: the file the site serves, and the run and deliverable it is of.

    ``origin`` is what it was made from in its run: the PDF, or the project's folder. ``group``
    is one of ``GROUPS``.
    """

    kind: str
    group: str
    title: str
    what: str
    run_id: str
    run: Path
    manifest_sha256: str
    origin: str
    file: ViewFile
    members: int | None = None


@dataclass(frozen=True)
class SealedDocuments:
    """A licence's documents, each checked against its run's seal and ready to publish."""

    deliverables: Deliverables
    documents: tuple[SiteDocument, ...]
    #: The deliverables' runs that hold neither a package PDF nor a licence project.
    without: tuple[str, ...] = ()
    #: The deliverables' runs kept beside the current set on purpose, which offer no document.
    historical: tuple[str, ...] = ()

    @property
    def licence(self) -> str:
        return self.deliverables.licence

    @property
    def size_bytes(self) -> int:
        return sum(item.file.size_bytes for item in self.documents)


def _readable(stem: str) -> str:
    return stem.replace("_", " ").strip()


def _package_pdfs(run_dir: Path, sealed: Mapping[str, RunOutputArtifact]) -> list[tuple[str, str]]:
    """The path in the run of each PDF the run's package indexes list, with its package's kind.

    A package's own PDF (``<stem>.pdf`` beside ``<stem>_Index.json``) comes first, then the others
    in the index's order. Each must be sealed, with the SHA-256 the index records.
    """

    found: list[tuple[str, str]] = []
    for index, match in sorted((path, PACKAGE_INDEX.match(path)) for path in sealed):
        if match is None:
            continue
        stem = match["stem"]
        document = json.loads(accessible_path(run_dir / index).read_text(encoding="utf-8"))
        outputs = document.get("outputs") if isinstance(document, dict) else None
        if not isinstance(outputs, list):
            raise ValueError(f"{index} lists no outputs")
        listed = [
            (str(item["file"]), str(item.get("sha256") or ""))
            for item in outputs
            if isinstance(item, dict) and str(item.get("file", "")).lower().endswith(".pdf")
        ]
        listed.sort(key=lambda item: item[0] != f"{stem}.pdf")
        kind = str(document.get("package") or "")
        for name, digest in listed:
            relative = (PurePosixPath(index).parent / name).as_posix()
            if ".." in PurePosixPath(name).parts or relative not in sealed:
                raise ValueError(f"{index} lists {name}, which its run did not seal")
            if digest and digest != sealed[relative].sha256:
                raise ValueError(f"{index} records another SHA-256 for {name} than the run sealed")
            found.append((relative, kind))
    return found


def write_project_zip(
    run_dir: Path, folder: str, top: str, members: Sequence[RunOutputArtifact], target: Path
) -> None:
    """Zip the sealed ``members`` of the project's ``folder`` under ``top/``, checking each.

    Each file is hashed as it goes into the zip and must give the SHA-256 its seal records. The
    zip is the same bytes for the same files: they go in the order of their paths, each with
    ``ZIP_TIME``, read-write permissions for the owner and read for the others, deflated at
    ``ZIP_LEVEL``.
    """

    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w") as archive:
        for record in sorted(members, key=lambda item: item.path):
            relative = PurePosixPath(record.path).relative_to(folder).as_posix()
            info = zipfile.ZipInfo(f"{top}/{served_name(relative)}", date_time=ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.compress_level = ZIP_LEVEL
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            # Known before writing, so zipfile decides alike every time whether a file needs the
            # ZIP64 extension.
            info.file_size = record.size_bytes
            digest = hashlib.sha256()
            source_path = accessible_path(run_dir / record.path)
            with source_path.open("rb") as source, archive.open(info, "w") as sink:
                while chunk := source.read(1 << 20):
                    digest.update(chunk)
                    sink.write(chunk)
            if digest.hexdigest() != record.sha256:
                raise ValueError(
                    f"{record.path} differs from its run's seal; its project is refused"
                )


def _run_documents(entry: _Deliverable, workspace: Path) -> list[SiteDocument]:
    folder = Path(entry.run)
    if not (folder / "run_manifest.json").is_file():
        raise ValueError(f"deliverable {entry.run_id}: no run at {folder}")
    if folder.name != entry.run_id:
        raise ValueError(f"deliverable {entry.run_id} names the run folder of {folder.name}")
    layout = RunLayout(folder.parent, validate_run_id(folder.name))
    manifest = load_run_manifest(layout, verify=False)
    sealed = {
        item.path: item
        for phase in manifest.phases
        if phase.status == "ok" and phase.qaqc_passed
        for item in phase.sealed_files
    }
    pdfs = _package_pdfs(layout.run_dir, sealed)
    projects = [match for path in sorted(sealed) if (match := LICENCE_PROJECT.match(path))]
    if not pdfs and not projects:
        return []
    if manifest.dry_run or not manifest.finished_at:
        raise ValueError(f"run {layout.run_id} is unfinished or a dry run; it has no documents")
    # Every seal of the run is checked, as before a view of it is published. That also refuses
    # a file added to a sealed phase, so a project's folder holds exactly its sealed files.
    load_run_manifest(layout)
    manifest_sha256 = sha256_file(layout.manifest_path)
    found = []
    for match in projects:
        stem, origin = match["stem"], match["folder"]
        members = [item for path, item in sealed.items() if path.startswith(f"{origin}/")]
        name = served_name(f"{entry.run_id}/{stem}_QGIS_Project.zip")
        target = workspace / name
        write_project_zip(layout.run_dir, origin, stem, members, target)
        found.append(
            SiteDocument(
                kind=PROJECT,
                group=PROJECT_GROUP,
                title=f"{_readable(stem)} QGIS project",
                what=entry.described,
                run_id=layout.run_id,
                run=layout.run_dir,
                manifest_sha256=manifest_sha256,
                origin=origin,
                file=ViewFile(name, target, sha256_file(target), target.stat().st_size),
                members=len(members),
            )
        )
    for relative, package in pdfs:
        record = sealed[relative]
        name = served_name(f"{entry.run_id}/{PurePosixPath(relative).name}")
        source = accessible_path(layout.run_dir / relative)
        found.append(
            SiteDocument(
                kind=PDF,
                group=PACKAGE_SUBJECTS.get(package, OTHER),
                title=_readable(PurePosixPath(relative).stem),
                what=entry.described,
                run_id=layout.run_id,
                run=layout.run_dir,
                manifest_sha256=manifest_sha256,
                origin=relative,
                file=ViewFile(name, source, record.sha256, record.size_bytes),
            )
        )
    return found


def sealed_documents(deliverables: Deliverables, workspace: Path) -> SealedDocuments:
    """The documents of the deliverables' runs, each checked against its run's seal.

    Projects are zipped into ``workspace``, which must outlive the publish. The documents are in
    the order of their groups (``GROUPS``), so the licence's projects come first, and within a
    group in the order the deliverables list their runs. A deliverable marked historical offers
    none.
    """

    documents: list[SiteDocument] = []
    without: list[str] = []
    historical: list[str] = []
    for entry in deliverables.entries:
        if entry.historical is not None:
            historical.append(entry.run_id)
            continue
        if not entry.documents:
            continue
        found = _run_documents(entry, Path(workspace))
        documents += found
        if not found:
            without.append(entry.run_id)
    documents.sort(key=lambda item: GROUPS.index(item.group))
    return SealedDocuments(deliverables, tuple(documents), tuple(without), tuple(historical))


def size_text(size: int) -> str:
    """A file's size as people read it: 96.4 MB, or 512 kB below a megabyte."""

    return f"{size / 1e6:.1f} MB" if size >= 1_000_000 else f"{max(1, round(size / 1e3))} kB"


def documents_page(
    licence: str,
    names: Mapping[str, str],
    documents: Sequence[SiteDocument],
    published_at: datetime,
) -> str:
    """The documents release's own page: every file with its title, size, run and SHA-256, under
    a heading of its group, the groups in the order of ``GROUPS``.

    The page's words are in English and Mongolian; the titles, file names and the deliverables'
    descriptions stay as recorded.
    """

    english = names.get("en") or licence
    mongolian = names.get("mn") or english
    rows: dict[str, list[str]] = {}
    for item in sorted(documents, key=lambda item: GROUPS.index(item.group)):
        if item.kind == PROJECT:
            title = both("QGIS project", "QGIS төсөл")
            note = both(
                f"{item.members} files; unzip and open the .qgz",
                f"{item.members} файл; задлаад .qgz файлыг нээнэ",
            )
        else:
            title, note = html.escape(item.title), ""
        name = PurePosixPath(item.file.name).name
        # A PDF opens in the browser to be read; the project, a zip, can only be saved.
        opens = "download" if item.kind == PROJECT else 'target="_blank" rel="noopener"'
        rows.setdefault(item.group, []).append(
            f'<tr><td><a href="{html.escape(quote(item.file.name))}" {opens}>{title}</a>'
            f"<small>{html.escape(name)}</small>"
            + (f"<small>{note}</small>" if note else "")
            + (f"<small>{html.escape(item.what)}</small>" if item.what else "")
            + f'</td><td class="size" title="{item.file.size_bytes:,} B">'
            f"{size_text(item.file.size_bytes)}</td>"
            f"<td>{html.escape(item.run_id)}</td><td><code>{item.file.sha256}</code></td></tr>"
        )
    groups = "".join(
        f'<tbody>\n<tr><th colspan="4" scope="rowgroup">{both(group, MONGOLIAN[group])}</th></tr>\n'
        + "\n".join(listed)
        + "\n</tbody>\n"
        for group, listed in rows.items()
    )
    day = f"{published_at:%Y-%m-%d %H:%M} UTC"
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{html.escape(english)}: documents</title>\n<style>{PAGE_STYLE}</style></head>\n"
        f"<body><h1>{html.escape(english)}: documents</h1>\n"
        f'<p class="mn" lang="mn">{html.escape(mongolian)}: баримт бичиг</p>\n'
        f"<p>{both(f'Published {day}', f'Нийтэлсэн {day}')}<br>"
        f'<a href="{VIEWS.path(licence)}">{both("3-D view", "3D харагдац")}</a></p>\n'
        "<p>"
        + both(
            "Each PDF is its sealed run's file byte for byte, and the QGIS project zips its run's "
            "sealed project folder; each SHA-256 checks a downloaded copy.",
            "PDF бүр битүүмжилсэн ажиллагааны файлтай байт бүрээрээ ижил, QGIS төслийн zip нь "
            "ажиллагааны битүүмжилсэн төслийн хавтсыг агуулна; татаж авсан хуулбарыг "
            "SHA-256-аар нь шалгана.",
        )
        + "</p>\n<table><thead><tr>"
        f"<th>{both('Document', 'Баримт бичиг')}</th><th>{both('Size', 'Хэмжээ')}</th>"
        f"<th>{both('Run', 'Ажиллагаа')}</th><th>SHA-256</th></tr></thead>\n"
        + groups
        + "</table></body></html>\n"
    )


def publish_documents(
    documents: SealedDocuments,
    target: SiteTarget,
    server: SiteServer,
    workspace: Path,
    *,
    now: datetime | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Copy the licence's documents into a new documents release, check them and show them.

    The release's page is written into ``workspace`` beside the zipped projects.
    """

    moment = (now or datetime.now(UTC)).astimezone(UTC)
    licence = documents.licence
    if not documents.documents:
        raise SiteError(
            f"none of the runs {documents.deliverables.path} lists holds a package PDF or a "
            "licence project; there is nothing to publish"
        )
    release = release_name(f"{moment:%Y%m%dT%H%M%SZ}_documents")
    state = server.state()
    view = state.licence(licence)
    if not view.current:
        raise SiteError(
            f"{target.site.root} shows no 3-D view of {licence}; publish its view first, since "
            "its documents are offered beside it"
        )
    names = {
        str(key): str(value) for key, value in ((view.record or {}).get("names") or {}).items()
    }
    page = Path(workspace) / PAGE
    page.write_text(
        documents_page(licence, names, documents.documents, moment), encoding="utf-8", newline="\n"
    )
    files = (
        ViewFile(PAGE, page, sha256_file(page), page.stat().st_size),
        *(item.file for item in documents.documents),
    )
    remove = plan_release(
        target, state, licence, release, sum(item.size_bytes for item in files), DOCUMENTS
    )
    report: dict[str, Any] = {
        "site": target.site.name,
        "licence": licence,
        "url": target.site.licence_url(licence, DOCUMENTS),
        "server": f"{target.user}@{target.address}:{target.site.root}",
        "release": release,
        "deliverables": str(documents.deliverables.path),
        "documents": [
            {
                "file": item.file.name,
                "kind": item.kind,
                "group": item.group,
                "bytes": item.file.size_bytes,
                "sha256": item.file.sha256,
            }
            for item in documents.documents
        ],
        "bytes": documents.size_bytes,
        "runs_without_documents": list(documents.without),
        "runs_historical": list(documents.historical),
        "previous": state.licence(licence, DOCUMENTS).current,
        "removes": remove,
        "dry_run": dry_run,
    }
    if dry_run:
        return report
    expected = upload_release(target, server, licence, release, files, DOCUMENTS)
    record = {
        "release": release,
        "licence": licence,
        "published_at": moment.isoformat(),
        "deliverables": documents.deliverables.path.as_posix(),
        "deliverables_sha256": documents.deliverables.sha256,
        "deliverables_updated": documents.deliverables.updated,
        "documents": [
            {
                "file": item.file.name,
                "kind": item.kind,
                "group": item.group,
                "title": item.title,
                "what": item.what,
                "run_id": item.run_id,
                "run": item.run.as_posix(),
                "manifest_sha256": item.manifest_sha256,
                "origin": item.origin,
                "bytes": item.file.size_bytes,
                "sha256": item.file.sha256,
                **({"members": item.members} if item.members is not None else {}),
            }
            for item in documents.documents
        ],
        "files": expected,
    }
    front = front_with(target, state, licence, release, record, DOCUMENTS)
    server.activate(licence, release, record, remove, front, DOCUMENTS)
    return report
