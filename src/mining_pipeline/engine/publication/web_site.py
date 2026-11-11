"""Publish the 3-D view of a sealed run to a static web site over SSH.

A site is a folder on a server that a web server serves as it stands (``root`` in the site's
entry): ``releases/<release>/`` holds one published view, with its page as ``index.html``,
``releases/<release>.json`` records the run it came from, and ``current`` is a symbolic link
to the release the web server shows. A publish copies the view's files into
``releases/<release>.partial``, checks every byte that arrived against the run's seal, and only
then renames the folder and points ``current`` at it, in one rename, so a visitor sees the old
view or the new one and never a mixture. The releases before it stay for a rollback until more
than ``keep_releases`` are held.

Where the site is and how to log in to its server come from the local server inventory
(``config/servers/servers.json``), never from the code: its ``web_sites`` entry names the
server, the login and the folder, and the server's entry in ``servers`` gives the address,
the SSH port and the login's key.
"""

from __future__ import annotations

import contextlib
import json
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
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
RELEASE_PATTERN = re.compile(r"^\d{8}T\d{6}Z_[A-Za-z0-9][A-Za-z0-9._-]*$")
#: Room left on the server beyond the release itself, so a publish never fills its disk.
SPACE_MARGIN_BYTES = 256 * 1024 * 1024
_SCRIPT_TIMEOUT_S = 300


class SiteError(RuntimeError):
    """A site could not be read, published or switched."""


class WebSite(BaseModel):
    """One ``web_sites`` entry of the server inventory."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    url: str
    server: str
    user: str
    root: str
    keep_releases: int = Field(default=3, ge=2)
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
    )


@dataclass(frozen=True)
class SiteState:
    """What the site folder holds: its releases, the one shown, and the free space."""

    current: str | None
    releases: tuple[str, ...]
    entries: tuple[str, ...]
    free_bytes: int
    record: dict[str, Any] | None


class SiteServer(Protocol):
    def state(self) -> SiteState: ...

    def receive(self, release: str, files: Sequence[ViewFile]) -> dict[str, str]: ...

    def discard(self, release: str) -> None: ...

    def activate(self, release: str, record: dict[str, Any], remove: Sequence[str]) -> None: ...

    def switch(self, release: str) -> None: ...


def _is_release(name: str) -> bool:
    # A release's record and its unfinished upload carry its name with these endings.
    return RELEASE_PATTERN.fullmatch(name) is not None and not name.endswith((".json", ".partial"))


def _release(name: str) -> str:
    if not _is_release(name):
        raise SiteError(f"not a release name: {name!r}")
    return name


def _pruned(state: SiteState, release: str, keep: int) -> list[str]:
    """The entries of ``releases/`` to remove once ``release`` is shown.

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


def publish(
    view: SealedView,
    target: SiteTarget,
    server: SiteServer,
    *,
    now: datetime | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Copy ``view`` into a new release, check it against the seal and show it."""

    moment = (now or datetime.now(UTC)).astimezone(UTC)
    release = _release(f"{moment:%Y%m%dT%H%M%SZ}_{view.run_id}")
    state = server.state()
    if release in state.entries or f"{release}.partial" in state.entries:
        raise SiteError(f"release {release} already exists on {target.address}")
    needed = view.size_bytes + SPACE_MARGIN_BYTES
    if state.free_bytes < needed:
        raise SiteError(
            f"{target.address} has {state.free_bytes:,} bytes free for {target.site.root}; "
            f"the release needs {needed:,} with its margin"
        )
    remove = _pruned(state, release, target.site.keep_releases)
    report: dict[str, Any] = {
        "site": target.site.name,
        "url": target.site.url,
        "server": f"{target.user}@{target.address}:{target.site.root}",
        "release": release,
        "run_id": view.run_id,
        "page": view.page,
        "qaqc_pending": view.qaqc_pending,
        "files": len(view.files),
        "bytes": view.size_bytes,
        "previous": state.current,
        "removes": remove,
        "dry_run": dry_run,
    }
    if dry_run:
        return report
    received = server.receive(release, view.files)
    expected = {item.name: item.sha256 for item in view.files}
    if received != expected:
        server.discard(release)
        changed = sorted(name for name in expected if received.get(name) != expected[name])
        extra = sorted(set(received) - set(expected))
        raise SiteError(
            f"the upload to {target.address} does not match the run's seal "
            f"(differing or missing: {changed}, unexpected: {extra}); nothing was switched"
        )
    record = {
        "release": release,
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
    server.activate(release, record, remove)
    return report


def rollback(target: SiteTarget, server: SiteServer, to: str | None = None) -> dict[str, Any]:
    """Show release ``to``, or the newest release older than the one shown."""

    state = server.state()
    if to is not None:
        release = _release(to)
        if release not in state.releases:
            raise SiteError(f"{target.site.root} holds no complete release {release}")
    else:
        older = [name for name in state.releases if state.current and name < state.current]
        if not older:
            raise SiteError(f"{target.site.root} holds no release older than the one shown")
        release = older[-1]
    if release == state.current:
        raise SiteError(f"release {release} is already shown")
    server.switch(release)
    return {
        "site": target.site.name,
        "url": target.site.url,
        "shown": release,
        "previous": state.current,
    }


def status(target: SiteTarget, server: SiteServer) -> dict[str, Any]:
    state = server.state()
    return {
        "site": target.site.name,
        "url": target.site.url,
        "server": f"{target.user}@{target.address}:{target.site.root}",
        "shown": state.current,
        "shown_record": state.record,
        "releases": list(state.releases),
        "free_bytes": state.free_bytes,
    }


_STATE_SCRIPT = """\
set -eu
cd {root}
if ! test -d releases || ! test -w releases; then
    echo "{root}/releases is missing or not writable by $(id -un)" >&2
    exit 3
fi
printf 'free_kib\\t%s\\n' "$(df -Pk releases | awk 'NR == 2 {{print $4}}')"
target=$(readlink current 2>/dev/null || true)
printf 'current\\t%s\\n' "$target"
for entry in releases/*; do
    if test -e "$entry"; then printf 'entry\\t%s\\n' "${{entry#releases/}}"; fi
done
if test -n "$target" && test -f "$target.json"; then
    printf 'record\\t'
    tr -d '\\n' < "$target.json"
    printf '\\n'
fi
"""

_ACTIVATE_SCRIPT = """\
set -eu
cd {root}
mv -T -- releases/{release}.partial releases/{release}
cat > releases/{release}.json <<'MINING_PIPELINE_RELEASE_RECORD'
{record}
MINING_PIPELINE_RELEASE_RECORD
ln -sfn -- releases/{release} .current.new
mv -T -- .current.new current
"""

_SWITCH_SCRIPT = """\
set -eu
cd {root}
test -d releases/{release}
ln -sfn -- releases/{release} .current.new
mv -T -- .current.new current
"""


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

    def state(self) -> SiteState:
        output = self._script(_STATE_SCRIPT.format(root=self.root), "reading the site")
        values: dict[str, list[str]] = {}
        for line in output.splitlines():
            key, _, value = line.partition("\t")
            values.setdefault(key, []).append(value)
        current = (values.get("current") or [""])[0]
        entries = tuple(sorted(values.get("entry", [])))
        record = (values.get("record") or [""])[0]
        return SiteState(
            current=current.removeprefix("releases/") or None,
            releases=tuple(name for name in entries if _is_release(name)),
            entries=entries,
            free_bytes=int((values.get("free_kib") or ["0"])[0] or 0) * 1024,
            record=json.loads(record) if record else None,
        )

    def receive(self, release: str, files: Sequence[ViewFile]) -> dict[str, str]:
        folder = shlex.quote(f"{self.target.site.root}/releases/{_release(release)}.partial")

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
            f"umask 022 && mkdir -- {folder} && tar -xf - -C {folder}",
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

    def discard(self, release: str) -> None:
        folder = shlex.quote(f"{self.target.site.root}/releases/{_release(release)}.partial")
        self._script(f"rm -rf -- {folder}\n", "removing the rejected upload")

    def activate(self, release: str, record: dict[str, Any], remove: Sequence[str]) -> None:
        script = _ACTIVATE_SCRIPT.format(
            root=self.root,
            release=_release(release),
            record=json.dumps(record, ensure_ascii=True, separators=(",", ":")),
        )
        for entry in remove:
            stem = entry.removesuffix(".json").removesuffix(".partial")
            _release(stem)
            script += f"rm -rf -- releases/{shlex.quote(entry)}\n"
        self._script(script, "showing the release")

    def switch(self, release: str) -> None:
        script = _SWITCH_SCRIPT.format(root=self.root, release=_release(release))
        self._script(script, "switching the release")
