"""Publish the 3-D views of sealed runs to a static web site over SSH, one view per licence.

A site is a folder on a server (``root`` in the site's entry). The web server serves only its
``public/`` folder, which holds three kinds of entries:

- ``public/<licence>``, a symbolic link to the release of that licence shown, so the view of
  Nudengiin Khar is at ``/nudengiin-khar/``;
- ``public/site.json``, the site's manifest: every licence shown, its names in each language, its
  path, the release and run it shows and which licence the site opens on. The viewer reads it to
  offer the other licences from the licence's name in its toolbar;
- ``public/index.html``, a page that sends a visitor of the site's root on to that licence.

``releases/<licence>/<release>/`` holds one published view, with its page as ``index.html``,
and ``releases/<licence>/<release>.json`` records the run it came from. A publish copies the
view's files into ``releases/<licence>/<release>.partial``, checks every byte that arrived
against the run's seal, and only then renames the folder, points the licence's link at it and
replaces the manifest and the front page, each in one rename, so a visitor sees the old view or
the new one and never a mixture. The releases before it stay for a rollback until more than
``keep_releases`` of the licence are held.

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
from pathlib import Path, PurePosixPath
from typing import IO, Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.run_records import validate_run_id
from mining_pipeline.core.datasets.scene_transport import (
    read_scene_payload,
    scene_asset_dependencies,
)
from mining_pipeline.engine.storage.run_manifest import load_run_manifest
from mining_pipeline.engine.storage.run_storage import RunLayout
from mining_pipeline.products.scene_update import scene_links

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


def _licence(name: str) -> str:
    if not LICENCE_PATTERN.fullmatch(name):
        raise ValueError(
            f"not a licence name for the site's paths (lower-case words joined by hyphens): "
            f"{name!r}"
        )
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
    return _licence(slug)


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
        return None if value is None else _licence(value)

    def licence_url(self, licence: str) -> str:
        return f"{self.url.rstrip('/')}/{licence}/"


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


def _view_name(relative: str) -> str:
    # The names reach the server's tar and sha256sum, whose output escapes a backslash or a line
    # break; a name without them reads back exactly as it was sent.
    if any(character in relative for character in "\\\r\n") or not relative.isprintable():
        raise ValueError(f"the view's file name cannot be published as it is: {relative!r}")
    return relative


def _licence_names(scene: Mapping[str, Any]) -> dict[str, str]:
    project = scene.get("project")
    if not isinstance(project, str) or not project.strip():
        return {}
    names: dict[str, str] = {"en": project.strip()}
    for language, table in (scene.get("translations") or {}).items():
        own = table.get(project) if isinstance(table, dict) else None
        if isinstance(own, str) and own.strip():
            names.setdefault(str(language), own.strip())
    for name in names.values():
        # The names are written into the site's manifest and front page.
        if not name.isprintable():
            raise ValueError(f"the licence's name cannot be published as it is: {name!r}")
    return names


def sealed_view(run_folder: Path, artifact: str | None = None) -> SealedView:
    """The 3-D view of a finished run whose seals verify, with every file the page needs.

    ``artifact`` is the page's path in the run (``phases/<id>/...html``); without it the run
    must hold exactly one sealed page with an embedded scene. The page is published as
    ``index.html`` in a folder that mirrors the page's own folder, so its relative links keep
    working: the asset scripts it loads and the local files it links to are included, and each
    must be a sealed file of the run inside the page's folder.
    """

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
    if artifact is None:
        pages = [
            path
            for path in sorted(sealed)
            if path.lower().endswith(".html") and _holds_scene(layout.run_dir / path)
        ]
        if len(pages) != 1:
            raise ValueError(
                f"run {layout.run_id} holds {len(pages)} sealed 3-D view pages "
                f"({', '.join(pages) or 'none'}); name one with --artifact"
            )
        artifact = pages[0]
    elif artifact not in sealed or not artifact.lower().endswith(".html"):
        raise ValueError(f"{artifact} is not a sealed HTML page of run {layout.run_id}")
    phase = sealed[artifact][0]
    page = (layout.run_dir / artifact).resolve()
    base = page.parent
    scene = read_scene_payload(page, hydrate=False)
    needed: dict[Path, str] = {page: PAGE}

    def include(path: Path, link: str) -> None:
        path = path.resolve()
        if not path.is_relative_to(base):
            raise ValueError(
                f"the view links outside its own folder, which a site cannot serve: {link}"
            )
        name = _view_name(path.relative_to(base).as_posix())
        if path != page and name == PAGE:
            raise ValueError(f"the view's folder holds its own {PAGE}, which the page replaces")
        needed.setdefault(path, name)

    for path in scene_asset_dependencies(scene, base):
        include(path, path.name)
    for link, _kind in scene_links(scene):
        target = (base / link).resolve()
        if not target.exists():
            raise ValueError(f"the view links to a missing file: {link}")
        if target.is_dir():
            if target == base:
                raise ValueError(f"the view links to its whole folder ({link}); name the files")
            for path in sorted(item for item in target.rglob("*") if item.is_file()):
                include(path, link)
        else:
            include(target, link)
    files = []
    for path, name in sorted(needed.items(), key=lambda item: (item[1] != PAGE, item[1])):
        relative = path.relative_to(layout.run_dir.resolve()).as_posix()
        if relative not in sealed:
            raise ValueError(f"the view needs {relative}, which run {layout.run_id} did not seal")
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
        names=_licence_names(scene),
    )


@dataclass(frozen=True)
class LicenceState:
    """One licence's part of a site: its releases and the one shown."""

    current: str | None = None
    releases: tuple[str, ...] = ()
    entries: tuple[str, ...] = ()
    record: dict[str, Any] | None = None


@dataclass(frozen=True)
class SiteState:
    """What the site folder holds: each licence's releases, and the free space."""

    licences: Mapping[str, LicenceState]
    free_bytes: int

    def licence(self, name: str) -> LicenceState:
        return self.licences.get(name, LicenceState())


@dataclass(frozen=True)
class SiteFront:
    """The site's own files beside the licences: its manifest and the page its root opens."""

    manifest: dict[str, Any]
    page: str


class SiteServer(Protocol):
    def state(self) -> SiteState: ...

    def record(self, licence: str, release: str) -> dict[str, Any] | None: ...

    def receive(self, licence: str, release: str, files: Sequence[ViewFile]) -> dict[str, str]: ...

    def discard(self, licence: str, release: str) -> None: ...

    def activate(
        self,
        licence: str,
        release: str,
        record: dict[str, Any],
        remove: Sequence[str],
        front: SiteFront,
    ) -> None: ...

    def switch(self, licence: str, release: str, front: SiteFront) -> None: ...

    def refresh(self, front: SiteFront) -> None: ...


def _is_release(name: str) -> bool:
    # A release's record and its unfinished upload carry its name with these endings.
    return RELEASE_PATTERN.fullmatch(name) is not None and not name.endswith((".json", ".partial"))


def _release(name: str) -> str:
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


def site_front(site: WebSite, licences: Mapping[str, LicenceState]) -> SiteFront:
    """The manifest and front page of a site showing ``licences``.

    Each licence with a release shown is listed, in the order of its path, with the names, run
    and time its release's record holds. The site opens on the inventory's ``default_licence``
    when that licence is shown, else on the first listed.
    """

    listed: list[dict[str, Any]] = []
    for licence in sorted(name for name, state in licences.items() if state.current):
        state = licences[licence]
        record = state.record or {}
        names = {str(key): str(value) for key, value in (record.get("names") or {}).items()}
        names.setdefault("en", licence)
        listed.append(
            {
                "licence": licence,
                "path": f"/{licence}/",
                "names": names,
                "release": state.current,
                "run_id": record.get("run_id"),
                "published_at": record.get("published_at"),
            }
        )
    if not listed:
        raise SiteError(f"site {site.name} shows no licence yet")
    opening = next((item for item in listed if item["licence"] == site.default_licence), listed[0])
    manifest = {
        "format": MANIFEST_FORMAT,
        "site": site.name,
        "default": opening["licence"],
        "licences": listed,
    }
    path, name = opening["path"], html.escape(opening["names"]["en"])
    page = (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">\n'
        f'<meta http-equiv="refresh" content="0; url={path}">\n'
        f"<title>{name}</title></head>\n"
        f'<body><p><a href="{path}">{name}</a></p></body></html>\n'
    )
    return SiteFront(manifest, page)


def _with(
    state: SiteState, licence: str, release: str, record: dict[str, Any] | None
) -> dict[str, LicenceState]:
    return {**state.licences, licence: LicenceState(release, record=record)}


def _only_licence(state: SiteState, target: SiteTarget) -> str:
    held = sorted(name for name, item in state.licences.items() if item.releases)
    if len(held) != 1:
        raise SiteError(
            f"{target.site.root} holds releases of {len(held)} licences "
            f"({', '.join(held) or 'none'}); name one with --licence"
        )
    return held[0]


def publish(
    view: SealedView,
    target: SiteTarget,
    server: SiteServer,
    *,
    licence: str | None = None,
    now: datetime | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Copy ``view`` into a new release of ``licence``, check it against the seal and show it.

    The licence's path is given, or else made from the view's own licence name.
    """

    moment = (now or datetime.now(UTC)).astimezone(UTC)
    licence = _licence(licence) if licence else licence_slug(view.names.get("en", ""))
    release = _release(f"{moment:%Y%m%dT%H%M%SZ}_{view.run_id}")
    state = server.state()
    held = state.licence(licence)
    if release in held.entries or f"{release}.partial" in held.entries:
        raise SiteError(f"release {release} of {licence} already exists on {target.address}")
    needed = view.size_bytes + SPACE_MARGIN_BYTES
    if state.free_bytes < needed:
        raise SiteError(
            f"{target.address} has {state.free_bytes:,} bytes free for {target.site.root}; "
            f"the release needs {needed:,} with its margin"
        )
    remove = _pruned(held, release, target.site.keep_releases)
    report: dict[str, Any] = {
        "site": target.site.name,
        "licence": licence,
        "url": target.site.licence_url(licence),
        "server": f"{target.user}@{target.address}:{target.site.root}",
        "release": release,
        "run_id": view.run_id,
        "names": dict(view.names),
        "page": view.page,
        "qaqc_pending": view.qaqc_pending,
        "files": len(view.files),
        "bytes": view.size_bytes,
        "previous": held.current,
        "removes": remove,
        "dry_run": dry_run,
    }
    if dry_run:
        return report
    received = server.receive(licence, release, view.files)
    expected = {item.name: item.sha256 for item in view.files}
    if received != expected:
        server.discard(licence, release)
        changed = sorted(name for name in expected if received.get(name) != expected[name])
        extra = sorted(set(received) - set(expected))
        raise SiteError(
            f"the upload to {target.address} does not match the run's seal "
            f"(differing or missing: {changed}, unexpected: {extra}); nothing was switched"
        )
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
    }
    front = site_front(target.site, _with(state, licence, release, record))
    server.activate(licence, release, record, remove, front)
    return report


def rollback(
    target: SiteTarget, server: SiteServer, licence: str | None = None, to: str | None = None
) -> dict[str, Any]:
    """Show release ``to`` of ``licence``, or the newest release older than the one shown.

    ``licence`` may be left out while the site holds releases of one licence only.
    """

    state = server.state()
    licence = _licence(licence) if licence else _only_licence(state, target)
    held = state.licence(licence)
    if to is not None:
        release = _release(to)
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
    record = server.record(licence, release)
    server.switch(licence, release, site_front(target.site, _with(state, licence, release, record)))
    return {
        "site": target.site.name,
        "licence": licence,
        "url": target.site.licence_url(licence),
        "shown": release,
        "previous": held.current,
    }


def refresh(target: SiteTarget, server: SiteServer) -> dict[str, Any]:
    """Write the site's manifest and front page again from the releases shown.

    A publish and a rollback write them too; this is for a change of the inventory's
    ``default_licence``.
    """

    front = site_front(target.site, server.state().licences)
    server.refresh(front)
    return {
        "site": target.site.name,
        "url": target.site.url,
        "default": front.manifest["default"],
        "licences": [item["licence"] for item in front.manifest["licences"]],
    }


def status(target: SiteTarget, server: SiteServer, licence: str | None = None) -> dict[str, Any]:
    state = server.state()
    if licence is not None:
        _licence(licence)
    shown = {name: item for name, item in state.licences.items() if item.current}
    return {
        "site": target.site.name,
        "url": target.site.url,
        "server": f"{target.user}@{target.address}:{target.site.root}",
        "default": site_front(target.site, shown).manifest["default"] if shown else None,
        "licences": {
            name: {
                "url": target.site.licence_url(name),
                "shown": item.current,
                "shown_record": item.record,
                "releases": list(item.releases),
            }
            for name, item in sorted(state.licences.items())
            if licence in (None, name)
        },
        "free_bytes": state.free_bytes,
    }


# The site's root holds releases/<licence>/ and public/; anything else in releases/ (a release
# left at its top by an earlier layout) is listed but not read as a licence.
_STATE_SCRIPT = """\
set -eu
cd {root}
if ! test -w .; then
    echo "{root} is not writable by $(id -un)" >&2
    exit 3
fi
printf 'free_kib\\t%s\\n' "$(df -Pk . | awk 'NR == 2 {{print $4}}')"
for folder in releases/*; do
    test -d "$folder" || continue
    licence=${{folder#releases/}}
    printf 'licence\\t%s\\n' "$licence"
    for entry in "$folder"/*; do
        if test -e "$entry"; then printf 'entry\\t%s\\t%s\\n' "$licence" "${{entry#"$folder"/}}"; fi
    done
done
for link in public/*; do
    test -L "$link" || continue
    licence=${{link#public/}}
    target=$(readlink "$link")
    printf 'current\\t%s\\t%s\\n' "$licence" "$target"
    record="releases/$licence/${{target##*/}}.json"
    if test -f "$record"; then
        printf 'record\\t%s\\t' "$licence"
        tr -d '\\n' < "$record"
        printf '\\n'
    fi
done
"""

_ACTIVATE_SCRIPT = """\
mv -T -- releases/{licence}/{release}.partial releases/{licence}/{release}
cat > releases/{licence}/{release}.json <<'MINING_PIPELINE_RELEASE_RECORD'
{record}
MINING_PIPELINE_RELEASE_RECORD
"""

# The licence's link is replaced before the manifest that lists it, so the manifest never sends a
# visitor to a licence not yet linked. Names starting with a dot are never served.
_SWITCH_SCRIPT = """\
test -d releases/{licence}/{release}
mkdir -p public
ln -sfn -- ../releases/{licence}/{release} public/.{licence}.new
mv -T -- public/.{licence}.new public/{licence}
"""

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
        output = self._script(_STATE_SCRIPT.format(root=self.root), "reading the site")
        free_bytes = 0
        folders: set[str] = set()
        entries: dict[str, list[str]] = {}
        links: dict[str, str] = {}
        records: dict[str, dict[str, Any]] = {}
        for line in output.splitlines():
            key, _, rest = line.partition("\t")
            licence, _, value = rest.partition("\t")
            if key == "free_kib":
                free_bytes = int(rest or 0) * 1024
            elif key == "licence":
                folders.add(rest)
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
            shown = links.get(licence, "").removeprefix(f"../releases/{licence}/")
            current = shown if _is_release(shown) else None
            licences[licence] = LicenceState(
                current=current,
                releases=tuple(name for name in found if _is_release(name)),
                entries=found,
                record=records.get(licence) if current else None,
            )
        return SiteState(licences=licences, free_bytes=free_bytes)

    def record(self, licence: str, release: str) -> dict[str, Any] | None:
        path = f"releases/{_licence(licence)}/{_release(release)}.json"
        output = self._in_root(
            f"if test -f {path}; then cat {path}; fi\n", "reading the release's record"
        )
        return json.loads(output) if output.strip() else None

    def _partial(self, licence: str, release: str) -> str:
        return f"{self.target.site.root}/releases/{_licence(licence)}/{_release(release)}.partial"

    def receive(self, licence: str, release: str, files: Sequence[ViewFile]) -> dict[str, str]:
        folder = shlex.quote(self._partial(licence, release))
        parent = shlex.quote(f"{self.target.site.root}/releases/{licence}")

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

    def discard(self, licence: str, release: str) -> None:
        folder = shlex.quote(self._partial(licence, release))
        self._script(f"rm -rf -- {folder}\n", "removing the rejected upload")

    def activate(
        self,
        licence: str,
        release: str,
        record: dict[str, Any],
        remove: Sequence[str],
        front: SiteFront,
    ) -> None:
        names = {"licence": _licence(licence), "release": _release(release)}
        script = _ACTIVATE_SCRIPT.format(
            **names, record=json.dumps(record, ensure_ascii=True, separators=(",", ":"))
        )
        script += _SWITCH_SCRIPT.format(**names) + _front_script(front)
        for entry in remove:
            _release(entry.removesuffix(".json").removesuffix(".partial"))
            script += f"rm -rf -- releases/{licence}/{shlex.quote(entry)}\n"
        self._in_root(script, "showing the release")

    def switch(self, licence: str, release: str, front: SiteFront) -> None:
        script = _SWITCH_SCRIPT.format(licence=_licence(licence), release=_release(release))
        self._in_root(script + _front_script(front), "switching the release")

    def refresh(self, front: SiteFront) -> None:
        self._in_root(_front_script(front), "writing the site's manifest")
