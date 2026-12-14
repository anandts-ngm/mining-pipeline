"""Publish the 3-D views of sealed runs to a static web site over SSH, one view per licence.

A site is a folder on a server (``root`` in the site's entry). The web server serves only its
``public/`` folder, which holds these entries:

- ``public/<licence>``, a symbolic link to the release of that licence shown, so the view of
  Nudengiin Khar is at ``/nudengiin-khar/``;
- ``public/documents/<licence>``, a symbolic link to the licence's documents release shown (its
  QGIS project and package PDFs, published by ``site_documents``), so they are at
  ``/documents/nudengiin-khar/``;
- ``public/site.json``, the site's manifest: every licence shown, its names in each language, its
  path, the release and run it shows, its documents and which licence the site opens on. The
  viewer reads it to offer the other licences from the licence's name in its toolbar, and the
  licence's documents from its Documents button;
- ``public/index.html``, a page that sends a visitor of the site's root on to that licence.

``releases/<licence>/<release>/`` holds one published view, with its page as ``index.html``,
and ``releases/<licence>/<release>.json`` records the run it came from; ``documents/<licence>/``
holds the licence's documents releases the same way. A view and its documents are two shelves
(``VIEWS`` and ``DOCUMENTS``) handled alike: a publish copies the release's files into
``<release>.partial`` beside the others, checks every byte that arrived against the runs' seals,
and only then renames the folder, points the licence's link at it and replaces the manifest and
the front page, each in one rename, so a visitor sees the old release or the new one and never a
mixture. The releases before it stay for a rollback until more than ``keep_releases`` of the
licence on that shelf are held.

The manifest and the front page are written whole from what the site shows each time a publish,
a rollback or a refresh changes it, so they never drift from the links. Two publishes to one site
at the same moment are not guarded against: the later may write a manifest without the other's
change until the next publish, rollback or refresh.

Where the site is and how to log in to its server come from the local server inventory
(``config/servers/servers.json``), never from the code: its ``web_sites`` entry names the
server, the login and the folder, and the server's entry in ``servers`` gives the address,
the SSH port and the login's key.
"""

from __future__ import annotations

import contextlib
import html
import json
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import IO, Any, Protocol
from urllib.parse import quote, unquote, urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.run_records import validate_run_id
from mining_pipeline.core.datasets.scene_transport import (
    read_scene_payload,
    scene_asset_dependencies,
)
from mining_pipeline.engine.storage.run_manifest import load_run_manifest
from mining_pipeline.engine.storage.run_storage import RunLayout
from mining_pipeline.products.scene_browser import licence_names
from mining_pipeline.products.scene_update import scene_links
from mining_pipeline.products.site_page import RANKING, page_marks

PAGE = "index.html"
MANIFEST = "site.json"
MANIFEST_FORMAT = "mining-pipeline/site-1"
RELEASE_PATTERN = re.compile(r"^\d{8}T\d{6}Z_[A-Za-z0-9][A-Za-z0-9._-]*$")
#: A licence's name in the site's paths: lower-case letters and digits in words joined by hyphens,
#: which need no quoting in a shell or a URL and cannot be a release, a dot file or the manifest.
LICENCE_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
#: Room left on the server beyond the release itself, so a publish never fills its disk.
SPACE_MARGIN_BYTES = 256 * 1024 * 1024
_SCRIPT_TIMEOUT_S = 300


class SiteError(RuntimeError):
    """A site could not be read, published or switched."""


@dataclass(frozen=True)
class Shelf:
    """Where one kind of a licence's releases is kept on a site, and where the one shown is linked.

    The releases are ``<folder>/<licence>/<release>/`` under the site's root and the one shown is
    the link ``<links>/<licence>``, whose target is relative, so the site's folder can move.
    """

    folder: str
    links: str

    @property
    def back(self) -> str:
        """The way from the links' folder up to the site's root."""
        return "/".join(".." for _ in PurePosixPath(self.links).parts)

    def path(self, licence: str) -> str:
        """The licence's address on the site: its link's place under ``public/``."""
        return "/" + "".join(f"{part}/" for part in (*PurePosixPath(self.links).parts[1:], licence))


VIEWS = Shelf("releases", "public")
DOCUMENTS = Shelf("documents", "public/documents")
#: An area ranking's page (``interpretation.area-ranking``), served at ``/ranking/<name>/``: one
#: page across licences, beside their views and documents.
RANKINGS = Shelf("rankings", "public/ranking")
#: The shelf each mark a static page carries (``site_page.page_head``) puts it on.
PAGE_SHELVES = {RANKING: RANKINGS}


def licence_path(name: str) -> str:
    if not LICENCE_PATTERN.fullmatch(name):
        raise ValueError(
            f"not a licence name for the site's paths (lower-case words joined by hyphens): "
            f"{name!r}"
        )
    # The documents' and the rankings' links have folders of these names beside the licences'.
    if name == PurePosixPath(DOCUMENTS.links).name:
        raise ValueError(f"{name!r} is the site's folder of documents, not a licence name")
    if name == PurePosixPath(RANKINGS.links).name:
        raise ValueError(f"{name!r} is the site's folder of rankings, not a licence name")
    return name


def licence_slug(name: str) -> str:
    """The path of a licence's name on the site: ``Nudengiin Khar`` is ``nudengiin-khar``."""

    # Accents fall away; a letter of another script would, so it is refused instead.
    folded = "".join(
        character
        for character in unicodedata.normalize("NFKD", name)
        if not unicodedata.combining(character)
    )
    slug = re.sub(r"[^a-z0-9]+", "-", folded.lower()).strip("-")
    if not folded.isascii() or not slug:
        raise ValueError(f"the licence's name {name!r} gives no path; name one with --licence")
    return licence_path(slug)


class WebSite(BaseModel):
    """One ``web_sites`` entry of the server inventory."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    url: str
    server: str
    user: str
    root: str
    keep_releases: int = Field(default=3, ge=2)
    default_licence: str | None = None
    about: str = ""

    @field_validator("root")
    @classmethod
    def _plain_absolute_folder(cls, value: str) -> str:
        path = PurePosixPath(value)
        # The folder is written into the server's shell commands, so it is held to characters
        # that need no quoting and may not climb out of itself.
        if (
            not re.fullmatch(r"/[A-Za-z0-9._/-]+", value)
            or ".." in path.parts
            or str(path) != value
            or value == "/"
        ):
            raise ValueError(f"site root must be a plain absolute POSIX folder: {value!r}")
        return value

    @field_validator("default_licence")
    @classmethod
    def _licence_path(cls, value: str | None) -> str | None:
        return None if value is None else licence_path(value)

    def licence_url(self, licence: str, shelf: Shelf = VIEWS) -> str:
        return f"{self.url.rstrip('/')}{shelf.path(licence)}"


class _Login(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    user: str
    identity_file: str | None = None


class _Ssh(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    port: int = Field(default=22, ge=1, le=65535)
    logins: list[_Login] = Field(default_factory=list)


class _Server(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    name: str
    addresses: list[str] = Field(min_length=1)
    ssh: _Ssh = Field(default_factory=_Ssh)


class _Inventory(BaseModel):
    """The parts of the server inventory a publish reads; the rest describes the servers."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    servers: list[_Server] = Field(default_factory=list)
    web_sites: list[WebSite] = Field(default_factory=list)


@dataclass(frozen=True)
class SiteTarget:
    """A site and the SSH login that writes it."""

    site: WebSite
    address: str
    port: int
    user: str
    identity_file: Path | None


def load_site(inventory: Path, name: str | None = None) -> SiteTarget:
    """The site ``name`` of the server inventory, or its only site when no name is given."""

    document = _Inventory.model_validate_json(Path(inventory).read_text(encoding="utf-8"))
    sites = [site for site in document.web_sites if name is None or site.name == name]
    if len(sites) != 1:
        known = ", ".join(site.name for site in document.web_sites) or "none"
        wanted = f"site {name!r}" if name else "one site"
        raise ValueError(f"{inventory} must list {wanted} under web_sites; it lists {known}")
    site = sites[0]
    server = next((item for item in document.servers if item.name == site.server), None)
    if server is None:
        raise ValueError(f"site {site.name} names server {site.server}, which {inventory} lacks")
    login = next((item for item in server.ssh.logins if item.user == site.user), None)
    if login is None:
        raise ValueError(f"server {server.name} lists no SSH login for {site.user}")
    identity = Path(login.identity_file).expanduser() if login.identity_file else None
    return SiteTarget(site, server.addresses[0], server.ssh.port, site.user, identity)


@dataclass(frozen=True)
class ViewFile:
    """One file of a published view: its path in the release, where it is and its seal."""

    name: str
    source: Path
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class SealedView:
    """A run's 3-D view page and every file it loads or links to, all sealed by the run."""

    run_id: str
    runs_root: Path
    phase_id: str
    workflow: str | None
    manifest_sha256: str
    page: str
    qaqc_pending: bool
    files: tuple[ViewFile, ...]
    #: The licence's name in each language the view offers: its project, and the project's own
    #: name in the scene's translations.
    names: Mapping[str, str] = field(default_factory=dict)

    @property
    def size_bytes(self) -> int:
        return sum(item.size_bytes for item in self.files)


def _holds_scene(path: Path) -> bool:
    return 'id="scene"' in path.read_text(encoding="utf-8", errors="replace")


def served_name(relative: str) -> str:
    # The names reach the server's tar and sha256sum, whose output escapes a backslash or a line
    # break; a name without them reads back exactly as it was sent.
    if any(character in relative for character in "\\\r\n") or not relative.isprintable():
        raise ValueError(f"the view's file name cannot be published as it is: {relative!r}")
    return relative


def _licence_names(scene: Mapping[str, Any]) -> dict[str, str]:
    names = licence_names(scene)
    for name in names.values():
        # The names are written into the site's manifest and front page.
        if not name.isprintable():
            raise ValueError(f"the licence's name cannot be published as it is: {name!r}")
    return names


def _sealed_run(run_folder: Path):
    """A finished run's layout, manifest and sealed files (by run-relative path, with their phase
    and seal), its seals verified."""

    folder = Path(run_folder).resolve()
    if not (folder / "run_manifest.json").is_file() or not (folder / "phases").is_dir():
        raise ValueError(f"not a run folder (run_manifest.json beside phases/): {folder}")
    layout = RunLayout(folder.parent, validate_run_id(folder.name))
    manifest = load_run_manifest(layout)
    if manifest.dry_run or not manifest.finished_at:
        raise ValueError(
            f"run {layout.run_id} is unfinished or a dry run; it has no view to publish"
        )
    completed = [item for item in manifest.phases if item.status == "ok" and item.qaqc_passed]
    sealed = {item.path: (phase, item) for phase in completed for item in phase.sealed_files}
    if not sealed:
        raise ValueError(f"run {layout.run_id} has no completed sealed phase")
    return layout, manifest, sealed


def page_files(
    page: Path, assets: Sequence[Path] = (), links: Sequence[str] = (), what: str = "view"
) -> dict[Path, str]:
    """Every file the page at ``page`` needs, each by its resolved path with the name the site
    serves it under: the page itself as ``index.html``, the ``assets`` (paths) it loads and the
    local ``links`` (relative to the page) it opens, a linked folder by each file in it. Each must
    be inside the page's folder, since the page is served from a copy of that folder."""

    page = Path(page).resolve()
    base = page.parent
    needed: dict[Path, str] = {page: PAGE}

    def include(path: Path, link: str) -> None:
        path = path.resolve()
        if not path.is_relative_to(base):
            raise ValueError(
                f"the {what} links outside its own folder, which a site cannot serve: {link}"
            )
        name = served_name(path.relative_to(base).as_posix())
        if path != page and name == PAGE:
            raise ValueError(f"the {what}'s folder holds its own {PAGE}, which the page replaces")
        needed.setdefault(path, name)

    for path in assets:
        include(path, path.name)
    for link in links:
        target = (base / link).resolve()
        if not target.exists():
            raise ValueError(f"the {what} links to a missing file: {link}")
        if target.is_dir():
            if target == base:
                raise ValueError(f"the {what} links to its whole folder ({link}); name the files")
            for path in sorted(item for item in target.rglob("*") if item.is_file()):
                include(path, link)
        else:
            include(target, link)
    return dict(sorted(needed.items(), key=lambda item: (item[1] != PAGE, item[1])))


def view_files(page: Path, scene: Mapping[str, Any] | None = None) -> dict[Path, str]:
    """Every file the 3-D view page ``page`` loads or links to (:func:`page_files`): the geometry
    and other assets its scene names and the local files the scene links to. ``scene`` is the
    page's scene as read without its assets, where the caller has read it already."""

    if scene is None:
        scene = read_scene_payload(page, hydrate=False)
    assets = scene_asset_dependencies(dict(scene), Path(page).resolve().parent)
    return page_files(page, assets, [link for link, _kind in scene_links(dict(scene))])


def _release(
    run, artifact: str, needed: Mapping[Path, str], names: Mapping[str, str], what: str = "view"
) -> SealedView:
    """The release of the page ``artifact`` of ``run`` (:func:`_sealed_run`) with the files it
    ``needed`` (:func:`page_files`), each a sealed file of the run."""

    layout, manifest, sealed = run
    phase = sealed[artifact][0]
    files = []
    for path, name in needed.items():
        relative = path.relative_to(layout.run_dir.resolve()).as_posix()
        if relative not in sealed:
            raise ValueError(f"the {what} needs {relative}, which run {layout.run_id} did not seal")
        record = sealed[relative][1]
        files.append(ViewFile(name, path, record.sha256, record.size_bytes))
    return SealedView(
        run_id=layout.run_id,
        runs_root=layout.runs_root,
        phase_id=phase.phase_id,
        workflow=str(workflow) if (workflow := (manifest.workflow or {}).get("id")) else None,
        manifest_sha256=sha256_file(layout.manifest_path),
        page=artifact,
        qaqc_pending=phase.qaqc_pending,
        files=tuple(files),
        names=names,
    )


def _scene_pages(run) -> list[str]:
    layout, _manifest, sealed = run
    return [
        path
        for path in sorted(sealed)
        if path.lower().endswith(".html") and _holds_scene(layout.run_dir / path)
    ]


def _view_of(run, artifact: str | None) -> SealedView:
    layout, _manifest, sealed = run
    if artifact is None:
        pages = _scene_pages(run)
        if len(pages) != 1:
            raise ValueError(
                f"run {layout.run_id} holds {len(pages)} sealed 3-D view pages "
                f"({', '.join(pages) or 'none'}); name one with --artifact"
            )
        artifact = pages[0]
    elif artifact not in sealed or not artifact.lower().endswith(".html"):
        raise ValueError(f"{artifact} is not a sealed HTML page of run {layout.run_id}")
    page = (layout.run_dir / artifact).resolve()
    scene = read_scene_payload(page, hydrate=False)
    return _release(run, artifact, view_files(page, scene), _licence_names(scene))


def sealed_view(run_folder: Path, artifact: str | None = None) -> SealedView:
    """The 3-D view of a finished run whose seals verify, with every file the page needs.

    ``artifact`` is the page's path in the run (``phases/<id>/...html``); without it the run
    must hold exactly one sealed page with an embedded scene. The page is published as
    ``index.html`` in a folder that mirrors the page's own folder, so its relative links keep
    working: the asset scripts it loads and the local files it links to are included, and each
    must be a sealed file of the run inside the page's folder.
    """

    return _view_of(_sealed_run(run_folder), artifact)


class _Links(HTMLParser):
    """The local relative targets of a page's ``href`` and ``src`` attributes, decoded: no
    address with a scheme or a host, none from the site's root and no anchor alone."""

    def __init__(self) -> None:
        super().__init__()
        self.found: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for key, value in attrs:
            if key not in ("href", "src") or not value:
                continue
            parts = urlsplit(value)
            if parts.scheme or parts.netloc or not parts.path or parts.path.startswith("/"):
                continue
            self.found.append(unquote(parts.path))


def _marked_pages(run) -> list[str]:
    layout, _manifest, sealed = run
    return [
        path
        for path in sorted(sealed)
        if path.lower().endswith(".html")
        and page_marks((layout.run_dir / path).read_text(encoding="utf-8", errors="replace"))[0]
        in PAGE_SHELVES
    ]


def _page_of(run, artifact: str | None) -> tuple[SealedView, Shelf]:
    layout, _manifest, sealed = run
    if artifact is None:
        pages = _marked_pages(run)
        if len(pages) != 1:
            raise ValueError(
                f"run {layout.run_id} holds {len(pages)} sealed pages marked for a shelf "
                f"({', '.join(pages) or 'none'}); name one with --artifact"
            )
        artifact = pages[0]
    elif artifact not in sealed or not artifact.lower().endswith(".html"):
        raise ValueError(f"{artifact} is not a sealed HTML page of run {layout.run_id}")
    text = (layout.run_dir / artifact).read_text(encoding="utf-8")
    mark, names = page_marks(text)
    if mark is None or mark not in PAGE_SHELVES:
        raise ValueError(f"{artifact} is marked for no shelf of the site")
    for name in names.values():
        # The names are written into the site's manifest.
        if not name.isprintable():
            raise ValueError(f"the page's name cannot be published as it is: {name!r}")
    links = _Links()
    links.feed(text)
    needed = page_files(layout.run_dir / artifact, links=links.found, what="page")
    return _release(run, artifact, needed, names, what="page"), PAGE_SHELVES[mark]


def sealed_page(run_folder: Path, artifact: str | None = None) -> tuple[SealedView, Shelf]:
    """A finished run's static page marked for a shelf of its own (``site_page.page_head``: an
    area ranking's page), with every local file it links to, and the shelf it goes on.

    Without ``artifact`` the run must hold exactly one sealed page so marked. The page is
    published as ``index.html``, its links kept as they are: each must be a sealed file of the
    run inside the page's folder.
    """

    return _page_of(_sealed_run(run_folder), artifact)


def sealed_release(run_folder: Path, artifact: str | None = None) -> tuple[SealedView, Shelf]:
    """What ``site publish`` copies from a run and the shelf it goes on: the run's 3-D view, or,
    where the run holds no 3-D view, the one page it marks for a shelf of its own."""

    run = _sealed_run(run_folder)
    layout = run[0]
    if artifact is not None:
        page = layout.run_dir / artifact
        if page.is_file() and not _holds_scene(page) and page_marks(page.read_text("utf-8"))[0]:
            return _page_of(run, artifact)
        return _view_of(run, artifact), VIEWS
    if not _scene_pages(run) and _marked_pages(run):
        return _page_of(run, None)
    return _view_of(run, None), VIEWS


@dataclass(frozen=True)
class LicenceState:
    """One licence's part of a site: its releases and the one shown."""

    current: str | None = None
    releases: tuple[str, ...] = ()
    entries: tuple[str, ...] = ()
    record: dict[str, Any] | None = None


@dataclass(frozen=True)
class SiteState:
    """What the site folder holds: each licence's views and documents, each ranking page (by its
    name on the site), and the free space."""

    licences: Mapping[str, LicenceState]
    free_bytes: int
    documents: Mapping[str, LicenceState] = field(default_factory=dict)
    rankings: Mapping[str, LicenceState] = field(default_factory=dict)

    def shelf(self, shelf: Shelf = VIEWS) -> Mapping[str, LicenceState]:
        if shelf == RANKINGS:
            return self.rankings
        return self.documents if shelf == DOCUMENTS else self.licences

    def licence(self, name: str, shelf: Shelf = VIEWS) -> LicenceState:
        return self.shelf(shelf).get(name, LicenceState())


@dataclass(frozen=True)
class SiteFront:
    """The site's own files beside the licences: its manifest and the page its root opens."""

    manifest: dict[str, Any]
    page: str


class SiteServer(Protocol):
    def state(self) -> SiteState: ...

    def record(self, licence: str, release: str, shelf: Shelf = VIEWS) -> dict[str, Any] | None: ...

    def receive(
        self, licence: str, release: str, files: Sequence[ViewFile], shelf: Shelf = VIEWS
    ) -> dict[str, str]: ...

    def discard(self, licence: str, release: str, shelf: Shelf = VIEWS) -> None: ...

    def activate(
        self,
        licence: str,
        release: str,
        record: dict[str, Any],
        remove: Sequence[str],
        front: SiteFront,
        shelf: Shelf = VIEWS,
    ) -> None: ...

    def switch(
        self, licence: str, release: str, front: SiteFront, shelf: Shelf = VIEWS
    ) -> None: ...

    def refresh(self, front: SiteFront) -> None: ...


def _is_release(name: str) -> bool:
    # A release's record and its unfinished upload carry its name with these endings.
    return RELEASE_PATTERN.fullmatch(name) is not None and not name.endswith((".json", ".partial"))


def release_name(name: str) -> str:
    if not _is_release(name):
        raise SiteError(f"not a release name: {name!r}")
    return name


def _pruned(state: LicenceState, release: str, keep: int) -> list[str]:
    """The entries of the licence's ``releases/<licence>/`` to remove once ``release`` is shown.

    Kept are the newest ``keep`` releases, the new one and the one shown until now (a rollback
    may have chosen an older one); every other release, its record, an unfinished upload left
    by an earlier publish and a record without its release go.
    """

    releases = sorted({*state.releases, release})
    kept = {*releases[-keep:], release, *([state.current] if state.current else [])}
    remove = []
    for entry in state.entries:
        stem = entry.removesuffix(".json").removesuffix(".partial")
        if not _is_release(stem) or stem == release:
            continue
        if entry.endswith(".partial") or stem not in kept:
            remove.append(entry)
    return sorted(remove)


def site_front(
    site: WebSite,
    licences: Mapping[str, LicenceState],
    documents: Mapping[str, LicenceState] | None = None,
    rankings: Mapping[str, LicenceState] | None = None,
) -> SiteFront:
    """The manifest and front page of a site showing ``licences``, their ``documents`` and its
    ``rankings``.

    Each licence with a release shown is listed, in the order of its path, with the names, run
    and time its release's record holds, and the documents its documents release lists when one
    is shown; each ranking page shown is listed under ``rankings`` the same way. The site opens
    on the inventory's ``default_licence`` when that licence is shown, else on the first listed.
    """

    listed: list[dict[str, Any]] = []
    for licence in sorted(name for name, state in licences.items() if state.current):
        state = licences[licence]
        record = state.record or {}
        names = {str(key): str(value) for key, value in (record.get("names") or {}).items()}
        names.setdefault("en", licence)
        entry = {
            "licence": licence,
            "path": VIEWS.path(licence),
            "names": names,
            "release": state.current,
            "run_id": record.get("run_id"),
            "published_at": record.get("published_at"),
        }
        shown = (documents or {}).get(licence)
        if shown is not None and shown.current:
            entry["documents"] = _documents_entry(licence, shown)
        listed.append(entry)
    if not listed:
        raise SiteError(f"site {site.name} shows no licence yet")
    opening = next((item for item in listed if item["licence"] == site.default_licence), listed[0])
    manifest = {
        "format": MANIFEST_FORMAT,
        "site": site.name,
        "default": opening["licence"],
        "licences": listed,
    }
    pages = _rankings_entries(rankings or {})
    if pages:
        manifest["rankings"] = pages
    path, name = opening["path"], html.escape(opening["names"]["en"])
    page = (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">\n'
        f'<meta http-equiv="refresh" content="0; url={path}">\n'
        f"<title>{name}</title></head>\n"
        f'<body><p><a href="{path}">{name}</a></p></body></html>\n'
    )
    return SiteFront(manifest, page)


def _rankings_entries(rankings: Mapping[str, LicenceState]) -> list[dict[str, Any]]:
    """Each ranking page shown, in the order of its name: its path, names, release and run."""

    listed = []
    for name in sorted(item for item, state in rankings.items() if state.current):
        record = rankings[name].record or {}
        names = {str(key): str(value) for key, value in (record.get("names") or {}).items()}
        names.setdefault("en", name)
        listed.append(
            {
                "name": name,
                "path": RANKINGS.path(name),
                "names": names,
                "release": rankings[name].current,
                "run_id": record.get("run_id"),
                "published_at": record.get("published_at"),
            }
        )
    return listed


def _documents_entry(licence: str, state: LicenceState) -> dict[str, Any]:
    """A licence's documents as the manifest lists them, from its documents release's record.

    The record lists each document with its ``file`` in the release, ``kind``, ``group``,
    ``title``, ``what``, ``run_id``, ``bytes`` and ``sha256``; each gets the address it is served
    at. A record written before documents had groups gives none, and the view then lists its
    documents as one list.
    """

    record = state.record or {}
    path = DOCUMENTS.path(licence)
    return {
        "path": path,
        "release": state.current,
        "published_at": record.get("published_at"),
        "files": [
            {
                "kind": item.get("kind"),
                "group": item.get("group"),
                "title": item.get("title"),
                "what": item.get("what"),
                "run_id": item.get("run_id"),
                "file": item["file"],
                "url": path + quote(item["file"]),
                "bytes": item.get("bytes"),
                "sha256": item.get("sha256"),
            }
            for item in record.get("documents") or []
        ],
    }


def front_with(
    target: SiteTarget,
    state: SiteState,
    licence: str,
    release: str,
    record: dict[str, Any] | None,
    shelf: Shelf = VIEWS,
) -> SiteFront:
    """The site's front once ``release`` of ``licence`` is shown on ``shelf``."""

    shelves = {
        VIEWS: dict(state.licences),
        DOCUMENTS: dict(state.documents),
        RANKINGS: dict(state.rankings),
    }
    shelves[shelf][licence] = LicenceState(release, record=record)
    return site_front(target.site, shelves[VIEWS], shelves[DOCUMENTS], shelves[RANKINGS])


def _only_licence(state: SiteState, target: SiteTarget, shelf: Shelf = VIEWS) -> str:
    held = sorted(name for name, item in state.shelf(shelf).items() if item.releases)
    if len(held) != 1:
        raise SiteError(
            f"{target.site.root}/{shelf.folder} holds releases of {len(held)} licences "
            f"({', '.join(held) or 'none'}); name one with --licence"
        )
    return held[0]


def plan_release(
    target: SiteTarget,
    state: SiteState,
    licence: str,
    release: str,
    size_bytes: int,
    shelf: Shelf = VIEWS,
) -> list[str]:
    """The entries showing ``release`` removes, once the site is known to have room for it."""

    held = state.licence(licence, shelf)
    if release in held.entries or f"{release}.partial" in held.entries:
        raise SiteError(f"release {release} of {licence} already exists on {target.address}")
    needed = size_bytes + SPACE_MARGIN_BYTES
    if state.free_bytes < needed:
        raise SiteError(
            f"{target.address} has {state.free_bytes:,} bytes free for {target.site.root}; "
            f"the release needs {needed:,} with its margin"
        )
    return _pruned(held, release, target.site.keep_releases)


def upload_release(
    target: SiteTarget,
    server: SiteServer,
    licence: str,
    release: str,
    files: Sequence[ViewFile],
    shelf: Shelf = VIEWS,
) -> dict[str, str]:
    """Copy ``files`` into the release's unfinished folder and check every byte that arrived.

    An upload that differs from the seals in any file, or holds a file more or less, is removed
    again and nothing is switched.
    """

    received = server.receive(licence, release, files, shelf)
    expected = {item.name: item.sha256 for item in files}
    if received != expected:
        server.discard(licence, release, shelf)
        changed = sorted(name for name in expected if received.get(name) != expected[name])
        extra = sorted(set(received) - set(expected))
        raise SiteError(
            f"the upload to {target.address} does not match the run's seal "
            f"(differing or missing: {changed}, unexpected: {extra}); nothing was switched"
        )
    return expected


def publish(
    view: SealedView,
    target: SiteTarget,
    server: SiteServer,
    *,
    licence: str | None = None,
    now: datetime | None = None,
    dry_run: bool = False,
    shelf: Shelf = VIEWS,
    historical: str | None = None,
) -> dict[str, Any]:
    """Copy ``view`` into a new release of ``licence`` on ``shelf``, check it against the seal
    and show it.

    The licence's path (a ranking page's name on the site, on ``RANKINGS``) is given, or else
    made from the view's own name in English. ``historical`` says why a view made from other
    runs than the current set is published as a comparison; the report and the release's record
    carry it as ``historical_comparison``.
    """

    moment = (now or datetime.now(UTC)).astimezone(UTC)
    licence = licence_path(licence) if licence else licence_slug(view.names.get("en", ""))
    release = release_name(f"{moment:%Y%m%dT%H%M%SZ}_{view.run_id}")
    state = server.state()
    remove = plan_release(target, state, licence, release, view.size_bytes, shelf)
    report: dict[str, Any] = {
        "site": target.site.name,
        "shelf": shelf.folder,
        "licence": licence,
        "url": target.site.licence_url(licence, shelf),
        "server": f"{target.user}@{target.address}:{target.site.root}",
        "release": release,
        "run_id": view.run_id,
        "names": dict(view.names),
        "page": view.page,
        "qaqc_pending": view.qaqc_pending,
        "files": len(view.files),
        "bytes": view.size_bytes,
        "previous": state.licence(licence, shelf).current,
        "removes": remove,
        "dry_run": dry_run,
    }
    compared = {} if historical is None else {"historical_comparison": historical}
    report |= compared
    if dry_run:
        return report
    expected = upload_release(target, server, licence, release, view.files, shelf)
    record = {
        "release": release,
        "licence": licence,
        "names": dict(view.names),
        "published_at": moment.isoformat(),
        "run_id": view.run_id,
        "runs_root": view.runs_root.as_posix(),
        "phase_id": view.phase_id,
        "workflow": view.workflow,
        "manifest_sha256": view.manifest_sha256,
        "page": view.page,
        "qaqc_pending": view.qaqc_pending,
        "files": expected,
        **compared,
    }
    front = front_with(target, state, licence, release, record, shelf)
    server.activate(licence, release, record, remove, front, shelf)
    return report


def rollback(
    target: SiteTarget,
    server: SiteServer,
    licence: str | None = None,
    to: str | None = None,
    *,
    shelf: Shelf = VIEWS,
) -> dict[str, Any]:
    """Show release ``to`` of ``licence`` on ``shelf``, or the newest older than the one shown.

    ``licence`` may be left out while the shelf holds releases of one licence only.
    """

    state = server.state()
    licence = licence_path(licence) if licence else _only_licence(state, target, shelf)
    held = state.licence(licence, shelf)
    if to is not None:
        release = release_name(to)
        if release not in held.releases:
            raise SiteError(f"{target.site.root} holds no complete release {release} of {licence}")
    else:
        older = [name for name in held.releases if held.current and name < held.current]
        if not older:
            raise SiteError(
                f"{target.site.root} holds no release of {licence} older than the one shown"
            )
        release = older[-1]
    if release == held.current:
        raise SiteError(f"release {release} of {licence} is already shown")
    record = server.record(licence, release, shelf)
    front = front_with(target, state, licence, release, record, shelf)
    server.switch(licence, release, front, shelf)
    return {
        "site": target.site.name,
        "licence": licence,
        "url": target.site.licence_url(licence, shelf),
        "shown": release,
        "previous": held.current,
    }


def refresh(target: SiteTarget, server: SiteServer) -> dict[str, Any]:
    """Write the site's manifest and front page again from the releases shown.

    A publish and a rollback write them too; this is for a change of the inventory's
    ``default_licence``.
    """

    state = server.state()
    front = site_front(target.site, state.licences, state.documents, state.rankings)
    server.refresh(front)
    return {
        "site": target.site.name,
        "url": target.site.url,
        "default": front.manifest["default"],
        "licences": [item["licence"] for item in front.manifest["licences"]],
    }


def _documents_status(target: SiteTarget, licence: str, held: LicenceState) -> dict[str, Any]:
    record = held.record or {}
    files = record.get("documents") or []
    return {
        "url": target.site.licence_url(licence, DOCUMENTS),
        "shown": held.current,
        "published_at": record.get("published_at"),
        "files": len(files),
        "bytes": sum(int(item.get("bytes") or 0) for item in files),
        "runs": list(dict.fromkeys(item.get("run_id") for item in files)),
        "releases": list(held.releases),
    }


def status(target: SiteTarget, server: SiteServer, licence: str | None = None) -> dict[str, Any]:
    state = server.state()
    if licence is not None:
        licence_path(licence)
    shown = {name: item for name, item in state.licences.items() if item.current}
    licences: dict[str, Any] = {}
    for name in sorted({*state.licences, *state.documents}):
        if licence not in (None, name):
            continue
        view = state.licence(name)
        licences[name] = {
            "url": target.site.licence_url(name),
            "shown": view.current,
            "shown_record": view.record,
            "releases": list(view.releases),
        }
        if state.licence(name, DOCUMENTS).entries:
            documents = _documents_status(target, name, state.licence(name, DOCUMENTS))
            licences[name]["documents"] = documents
    rankings = {
        name: {
            "url": target.site.licence_url(name, RANKINGS),
            "shown": held.current,
            "shown_record": held.record,
            "releases": list(held.releases),
        }
        for name, held in sorted(state.rankings.items())
    }
    return {
        "site": target.site.name,
        "url": target.site.url,
        "server": f"{target.user}@{target.address}:{target.site.root}",
        "default": site_front(target.site, shown).manifest["default"] if shown else None,
        "licences": licences,
        "rankings": rankings,
        "free_bytes": state.free_bytes,
    }


# The site's root holds a folder per shelf (releases/<licence>/, documents/<licence>/,
# rankings/<name>/) and public/; anything else in a shelf's folder (a release left at the top of releases/ by an earlier
# layout) is listed but not read as a licence. Each line of a shelf starts with its folder's name.
_STATE_SCRIPT = """\
set -eu
cd {root}
if ! test -w .; then
    echo "{root} is not writable by $(id -un)" >&2
    exit 3
fi
printf 'free_kib\\t%s\\n' "$(df -Pk . | awk 'NR == 2 {{print $4}}')"
list_shelf() {{
    for folder in "$1"/*; do
        test -d "$folder" || continue
        licence=${{folder#"$1"/}}
        printf '%s\\tlicence\\t%s\\n' "$1" "$licence"
        for entry in "$folder"/*; do
            if test -e "$entry"; then
                printf '%s\\tentry\\t%s\\t%s\\n' "$1" "$licence" "${{entry#"$folder"/}}"
            fi
        done
    done
    for link in "$2"/*; do
        test -L "$link" || continue
        licence=${{link#"$2"/}}
        target=$(readlink "$link")
        printf '%s\\tcurrent\\t%s\\t%s\\n' "$1" "$licence" "$target"
        record="$1/$licence/${{target##*/}}.json"
        if test -f "$record"; then
            printf '%s\\trecord\\t%s\\t' "$1" "$licence"
            tr -d '\\n' < "$record"
            printf '\\n'
        fi
    done
}}
{shelves}"""

_ACTIVATE_SCRIPT = """\
mv -T -- {folder}/{licence}/{release}.partial {folder}/{licence}/{release}
cat > {folder}/{licence}/{release}.json <<'MINING_PIPELINE_RELEASE_RECORD'
{record}
MINING_PIPELINE_RELEASE_RECORD
"""

# The licence's link is replaced before the manifest that lists it, so the manifest never sends a
# visitor to a licence not yet linked. Names starting with a dot are never served.
_SWITCH_SCRIPT = """\
test -d {folder}/{licence}/{release}
mkdir -p {links}
ln -sfn -- {back}/{folder}/{licence}/{release} {links}/.{licence}.new
mv -T -- {links}/.{licence}.new {links}/{licence}
"""

SHELVES = (VIEWS, DOCUMENTS, RANKINGS)


def _state_script(root: str) -> str:
    shelves = "".join(f"list_shelf {shelf.folder} {shelf.links}\n" for shelf in SHELVES)
    return _STATE_SCRIPT.format(root=root, shelves=shelves)


def _shelf_names(shelf: Shelf, licence: str, release: str) -> dict[str, str]:
    return {
        "folder": shelf.folder,
        "links": shelf.links,
        "back": shelf.back,
        "licence": licence_path(licence),
        "release": release_name(release),
    }


def _shelf_state(shelf: Shelf, lines: Sequence[tuple[str, str, str]]) -> dict[str, LicenceState]:
    """The licences of one shelf from its lines of the state script: (key, licence, value)."""

    folders: set[str] = set()
    entries: dict[str, list[str]] = {}
    links: dict[str, str] = {}
    records: dict[str, dict[str, Any]] = {}
    for key, licence, value in lines:
        if key == "licence":
            folders.add(licence)
        elif key == "entry":
            entries.setdefault(licence, []).append(value)
        elif key == "current":
            links[licence] = value
        elif key == "record":
            records[licence] = json.loads(value)
    licences = {}
    for licence in sorted(folders | set(links)):
        if not LICENCE_PATTERN.fullmatch(licence):
            continue
        found = tuple(sorted(entries.get(licence, [])))
        shown = links.get(licence, "").removeprefix(f"{shelf.back}/{shelf.folder}/{licence}/")
        current = shown if _is_release(shown) else None
        licences[licence] = LicenceState(
            current=current,
            releases=tuple(name for name in found if _is_release(name)),
            entries=found,
            record=records.get(licence) if current else None,
        )
    return licences


_FRONT_SCRIPT = """\
mkdir -p public
cat > public/.site.json.new <<'MINING_PIPELINE_SITE_MANIFEST'
{manifest}
MINING_PIPELINE_SITE_MANIFEST
cat > public/.index.html.new <<'MINING_PIPELINE_SITE_PAGE'
{page}MINING_PIPELINE_SITE_PAGE
mv -T -- public/.site.json.new public/{manifest_name}
mv -T -- public/.index.html.new public/{page_name}
"""


def _front_script(front: SiteFront) -> str:
    # One line of ASCII JSON, and a page whose every line starts with '<', so neither can hold a
    # line that ends its here-document.
    manifest = json.dumps(front.manifest, ensure_ascii=True, separators=(",", ":"))
    page = front.page.encode("ascii", "xmlcharrefreplace").decode("ascii").rstrip("\n") + "\n"
    if any(not line.startswith("<") for line in page.splitlines()):
        raise SiteError("the site's front page has a line that does not start with '<'")
    return _FRONT_SCRIPT.format(
        manifest=manifest, page=page, manifest_name=MANIFEST, page_name=PAGE
    )


class SshServer:
    """A site folder reached with the system's ``ssh`` client, non-interactively.

    Every step but the upload sends its script on standard input to ``sh -s``, so no script
    passes through the command line, whose quoting differs between Windows and the server. The
    upload streams a tar archive into ``tar -x`` on the server.
    """

    def __init__(
        self,
        target: SiteTarget,
        *,
        ssh: str | None = None,
        popen: Callable[..., subprocess.Popen[bytes]] = subprocess.Popen,
    ) -> None:
        self.target = target
        self.ssh = ssh or shutil.which("ssh")
        if not self.ssh:
            raise SiteError("no ssh client was found on PATH")
        self.popen = popen
        self.root = shlex.quote(target.site.root)

    def _argv(self, command: str) -> list[str]:
        argv = [str(self.ssh), "-o", "BatchMode=yes", "-o", "ConnectTimeout=20"]
        argv += ["-p", str(self.target.port)]
        if self.target.identity_file is not None:
            argv += ["-i", str(self.target.identity_file), "-o", "IdentitiesOnly=yes"]
        return [*argv, f"{self.target.user}@{self.target.address}", command]

    def _run(
        self, command: str, step: str, send: Callable[[IO[bytes]], object], timeout: float | None
    ) -> str:
        # Output goes to files rather than pipes: a server that writes much while the upload is
        # still being sent would otherwise fill a pipe nobody reads and stall both ends.
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            process = self.popen(self._argv(command), stdin=subprocess.PIPE, stdout=out, stderr=err)
            stdin = process.stdin
            if stdin is None:
                raise SiteError(f"{step}: ssh started without its input")
            failure: OSError | None = None
            try:
                send(stdin)
            except OSError as exc:
                failure = exc  # A server that stopped reading says why in its exit and message.
            finally:
                with contextlib.suppress(OSError):
                    stdin.close()
            try:
                code = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                process.kill()
                process.wait()
                raise SiteError(f"{step} on {self.target.address} timed out") from exc
            out.seek(0)
            err.seek(0)
            output = out.read().decode("utf-8", errors="replace")
            message = err.read().decode("utf-8", errors="replace").strip()
        if code != 0:
            raise SiteError(
                f"{step} on {self.target.address} failed ({code}): {message}"
            ) from failure
        if failure is not None:
            raise SiteError(f"{step} on {self.target.address} failed: {failure}") from failure
        return output

    def _script(self, script: str, step: str) -> str:
        encoded = script.encode("utf-8")
        return self._run("sh -s", step, lambda stream: stream.write(encoded), _SCRIPT_TIMEOUT_S)

    def _in_root(self, script: str, step: str) -> str:
        return self._script(f"set -eu\numask 022\ncd {self.root}\n{script}", step)

    def state(self) -> SiteState:
        output = self._script(_state_script(self.root), "reading the site")
        free_bytes = 0
        lines: dict[str, list[tuple[str, str, str]]] = {shelf.folder: [] for shelf in SHELVES}
        for line in output.splitlines():
            fields = line.split("\t", 3)
            if fields[0] == "free_kib":
                free_bytes = int(fields[1] or 0) * 1024
            elif fields[0] in lines and len(fields) >= 3:
                lines[fields[0]].append(
                    (fields[1], fields[2], fields[3] if len(fields) > 3 else "")
                )
        return SiteState(
            licences=_shelf_state(VIEWS, lines[VIEWS.folder]),
            free_bytes=free_bytes,
            documents=_shelf_state(DOCUMENTS, lines[DOCUMENTS.folder]),
            rankings=_shelf_state(RANKINGS, lines[RANKINGS.folder]),
        )

    def record(self, licence: str, release: str, shelf: Shelf = VIEWS) -> dict[str, Any] | None:
        path = f"{shelf.folder}/{licence_path(licence)}/{release_name(release)}.json"
        output = self._in_root(
            f"if test -f {path}; then cat {path}; fi\n", "reading the release's record"
        )
        return json.loads(output) if output.strip() else None

    def _partial(self, licence: str, release: str, shelf: Shelf) -> str:
        names = _shelf_names(shelf, licence, release)
        return (
            f"{self.target.site.root}/{shelf.folder}/{names['licence']}/{names['release']}.partial"
        )

    def receive(
        self, licence: str, release: str, files: Sequence[ViewFile], shelf: Shelf = VIEWS
    ) -> dict[str, str]:
        folder = shlex.quote(self._partial(licence, release, shelf))
        parent = shlex.quote(f"{self.target.site.root}/{shelf.folder}/{licence}")

        def send(stream: IO[bytes]) -> None:
            with tarfile.open(fileobj=stream, mode="w|", format=tarfile.PAX_FORMAT) as archive:
                for item in files:
                    info = tarfile.TarInfo(item.name)
                    info.size = item.source.stat().st_size
                    info.mtime = int(item.source.stat().st_mtime)
                    info.mode = 0o644
                    with item.source.open("rb") as source:
                        archive.addfile(info, source)

        self._run(
            f"umask 022 && mkdir -p -- {parent} && mkdir -- {folder} && tar -xf - -C {folder}",
            "uploading the release",
            send,
            None,
        )
        output = self._script(
            f"set -eu\ncd {folder}\nfind . -type f -print0 | xargs -0 -r sha256sum\n",
            "checking the upload",
        )
        received = {}
        for line in output.splitlines():
            digest, _, name = line.partition("  ")
            received[name.removeprefix("./")] = digest
        return received

    def discard(self, licence: str, release: str, shelf: Shelf = VIEWS) -> None:
        folder = shlex.quote(self._partial(licence, release, shelf))
        self._script(f"rm -rf -- {folder}\n", "removing the rejected upload")

    def activate(
        self,
        licence: str,
        release: str,
        record: dict[str, Any],
        remove: Sequence[str],
        front: SiteFront,
        shelf: Shelf = VIEWS,
    ) -> None:
        names = _shelf_names(shelf, licence, release)
        script = _ACTIVATE_SCRIPT.format(
            **names, record=json.dumps(record, ensure_ascii=True, separators=(",", ":"))
        )
        script += _SWITCH_SCRIPT.format(**names) + _front_script(front)
        for entry in remove:
            release_name(entry.removesuffix(".json").removesuffix(".partial"))
            script += f"rm -rf -- {shelf.folder}/{licence}/{shlex.quote(entry)}\n"
        self._in_root(script, "showing the release")

    def switch(self, licence: str, release: str, front: SiteFront, shelf: Shelf = VIEWS) -> None:
        script = _SWITCH_SCRIPT.format(**_shelf_names(shelf, licence, release))
        self._in_root(script + _front_script(front), "switching the release")

    def refresh(self, front: SiteFront) -> None:
        self._in_root(_front_script(front), "writing the site's manifest")
