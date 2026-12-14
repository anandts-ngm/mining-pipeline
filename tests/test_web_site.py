"""Publishing sealed runs' 3-D views to a web site, one per licence, with the server faked."""

from __future__ import annotations

import hashlib
import io
import json
import shlex
import shutil
import subprocess
import tarfile
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.engine.chain import release_set
from mining_pipeline.engine.publication import view_check, web_site
from mining_pipeline.engine.publication.web_site import (
    DOCUMENTS,
    RANKINGS,
    VIEWS,
    LicenceState,
    SealedView,
    SiteError,
    SiteFront,
    SiteState,
    SiteTarget,
    SshServer,
    ViewFile,
    licence_path,
    licence_slug,
    load_site,
    publish,
    refresh,
    rollback,
    sealed_release,
    sealed_view,
    site_front,
)
from mining_pipeline.engine.run_context import PhaseResult
from mining_pipeline.pipeline import run_pipeline
from mining_pipeline.products.scene_assets import write_scene_document
from tests.helpers.runs import LITERAL_WORKFLOW, literal_operation

_PAGE = "view/Area_3D_View.html"
_DOCUMENT = "view/Logs/DDH-01 log.csv"
_PROJECT = "Kheseg уул"
_PROJECT_MN = "Хэсэг уул"


def _scene(document: str | None) -> dict:
    scene = {
        "epsg": 32649,
        "origin": [682000.0, 5454000.0, 926.0],
        "project": _PROJECT,
        "translations": {"mn": {_PROJECT: _PROJECT_MN}},
        "bodies": [],
        "geology": [],
        "drillholes": [],
        "boundary": [],
        "surfaces": [
            {
                "name": "Satellite",
                "extent": [681000, 5453000, 683000, 5455000],
                "image": "data:image/png;base64,aGVsbG8=",
                "visible_default": False,
            }
        ],
        "overlays": [
            {
                "name": "Samples",
                "visible_default": False,
                "rings": [{"cls": "x", "pts": [[682000.0, 5454000.0], [682001.0, 5454001.0]]}],
            }
        ],
    }
    if document:
        scene["drill_documents"] = [{"url": document}]
    return scene


def _sealed_run(project, monkeypatch, *, pages=1, document="Logs/DDH-01%20log.csv", dry=False):
    config, register, _work = project

    def run(operation, ctx):
        root = ctx.phase_dir(operation.id)
        view = root / "view"
        (view / "Logs").mkdir(parents=True)
        (view / "Logs" / "DDH-01 log.csv").write_text("from_m,to_m\n0,1\n", encoding="utf-8")
        (view / "Operation_Notes.json").write_text("{}", encoding="utf-8")
        (root / "elsewhere.csv").write_text("a\n1\n", encoding="utf-8")
        write_scene_document(view / "Area_3D_View.html", _scene(document), asset_threshold_bytes=0)
        if pages == 2:
            write_scene_document(view / "Other_View.html", _scene(None), asset_threshold_bytes=0)
        return PhaseResult(operation.id, outputs=sorted(p for p in root.rglob("*") if p.is_file()))

    spec = literal_operation(monkeypatch, config.base_dir, run)
    manifest = run_pipeline(config, register, workflow=LITERAL_WORKFLOW, spec=spec, dry_run=dry)
    assert not manifest.error, manifest.error
    return config.runs_root / manifest.run_id, manifest


def _phase(run_folder: Path) -> Path:
    return next((run_folder / "phases").iterdir())


def test_a_view_is_its_page_and_the_sealed_files_it_loads_or_links_to(project, monkeypatch):
    folder, manifest = _sealed_run(project, monkeypatch)
    phase = _phase(folder)

    view = sealed_view(folder)

    assert view.run_id == manifest.run_id
    assert view.page == f"phases/{phase.name}/{_PAGE}"
    names = [item.name for item in view.files]
    assert names[0] == "index.html"
    assets = sorted(path.name for path in (phase / "view" / "Scene_Assets").glob("*.js"))
    assert len(assets) == 2
    assert names[1:] == ["Logs/DDH-01 log.csv", *(f"Scene_Assets/{name}" for name in assets)]
    for item in view.files:
        assert item.sha256 == hashlib.sha256(item.source.read_bytes()).hexdigest()
    assert view.files[0].source == (phase / _PAGE).resolve()
    assert view.size_bytes == sum(item.source.stat().st_size for item in view.files)
    # The licence's names are the scene's project and the project's own translations.
    assert view.names == {"en": _PROJECT, "mn": _PROJECT_MN}


def test_a_licence_path_is_made_from_its_latin_name_or_given():
    assert licence_slug("Nudengiin Khar") == "nudengiin-khar"
    assert licence_slug(" Nergui  Undur ") == "nergui-undur"
    assert licence_slug("Tsagaan Jalgá (East)") == "tsagaan-jalga-east"
    for name in ("", "Хэсэг уул", "Kheseg уул", "--"):
        with pytest.raises(ValueError, match="name one with --licence"):
            licence_slug(name)
    # public/documents/ holds the licences' documents, so no licence may take its name.
    with pytest.raises(ValueError, match="folder of documents"):
        licence_slug("Documents")


def test_a_view_is_refused_unless_its_run_and_every_file_it_needs_are_sealed(
    project, monkeypatch, tmp_path
):
    with pytest.raises(ValueError, match="not a run folder"):
        sealed_view(tmp_path)
    folder, _ = _sealed_run(project, monkeypatch, pages=2)
    with pytest.raises(ValueError, match="2 sealed 3-D view pages"):
        sealed_view(folder)
    phase = _phase(folder)
    chosen = sealed_view(folder, f"phases/{phase.name}/view/Other_View.html")
    assert [item.name for item in chosen.files][0] == "index.html"
    with pytest.raises(ValueError, match="not a sealed HTML page"):
        sealed_view(folder, f"phases/{phase.name}/elsewhere.csv")
    (phase / "view" / "Logs" / "DDH-01 log.csv").write_text("changed\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="changed"):
        sealed_view(folder)


def test_a_view_that_links_outside_its_folder_or_a_dry_run_is_refused(project, monkeypatch):
    folder, _ = _sealed_run(project, monkeypatch, document="../elsewhere.csv")
    with pytest.raises(ValueError, match="outside its own folder"):
        sealed_view(folder)
    dry, _ = _sealed_run(project, monkeypatch, dry=True)
    with pytest.raises(ValueError, match="unfinished or a dry run"):
        sealed_view(dry)


NKH, NKH_MN = (
    "nudengiin-khar",
    "\u041d\u04af\u0434\u044d\u043d\u0433\u0438\u0439\u043d \u0445\u0430\u0440",
)
NU, NU_MN = "nergui-undur", "\u041d\u044d\u0440\u0433\u04af\u0439 \u04e9\u043d\u0434\u04e9\u0440"


class FakeShelf:
    """One shelf of a site folder in memory: each licence's releases, records and the one shown."""

    def __init__(self) -> None:
        self.releases: dict[str, dict[str, dict[str, bytes]]] = {}
        self.records: dict[str, dict[str, dict]] = {}
        self.partial: dict[str, dict[str, dict[str, bytes]]] = {}
        self.current: dict[str, str] = {}

    def state(self) -> dict[str, LicenceState]:
        licences = {}
        for licence in sorted({*self.releases, *self.records, *self.partial}):
            releases, records = self.releases.get(licence, {}), self.records.get(licence, {})
            entries = [*releases, *(f"{name}.json" for name in records)]
            entries += [f"{name}.partial" for name in self.partial.get(licence, {})]
            current = self.current.get(licence)
            licences[licence] = LicenceState(
                current=current,
                releases=tuple(sorted(releases)),
                entries=tuple(sorted(entries)),
                record=records.get(current or ""),
            )
        return licences


class FakeServer:
    """A site folder in memory with the same contract as SshServer.

    ``releases``, ``records``, ``partial`` and ``current`` are the views' shelf; ``documents``
    is the documents' shelf and ``rankings`` the ranking pages'.
    """

    def __init__(self, *, free_bytes: int = 10**12, corrupt: str | None = None) -> None:
        self.free_bytes, self.corrupt = free_bytes, corrupt
        self.shelves = {VIEWS: FakeShelf(), DOCUMENTS: FakeShelf(), RANKINGS: FakeShelf()}
        views = self.shelves[VIEWS]
        self.releases, self.records = views.releases, views.records
        self.partial, self.current = views.partial, views.current
        self.documents = self.shelves[DOCUMENTS]
        self.rankings = self.shelves[RANKINGS]
        self.front: SiteFront | None = None
        self.calls: list[str] = []

    def state(self) -> SiteState:
        return SiteState(
            licences=self.shelves[VIEWS].state(),
            free_bytes=self.free_bytes,
            documents=self.shelves[DOCUMENTS].state(),
            rankings=self.shelves[RANKINGS].state(),
        )

    def record(self, licence, release, shelf=VIEWS):
        return self.shelves[shelf].records.get(licence, {}).get(release)

    def receive(self, licence, release, files, shelf=VIEWS):
        self.calls.append(f"receive {shelf.folder} {licence} {release}")
        received = {item.name: item.source.read_bytes() for item in files}
        if self.corrupt:
            received[self.corrupt] = b"changed on the way"
        self.shelves[shelf].partial.setdefault(licence, {})[release] = received
        return {name: hashlib.sha256(data).hexdigest() for name, data in received.items()}

    def discard(self, licence, release, shelf=VIEWS):
        self.calls.append(f"discard {shelf.folder} {licence} {release}")
        del self.shelves[shelf].partial[licence][release]

    def activate(self, licence, release, record, remove, front, shelf=VIEWS):
        self.calls.append(f"activate {shelf.folder} {licence} {release}")
        held = self.shelves[shelf]
        held.releases.setdefault(licence, {})[release] = held.partial[licence].pop(release)
        held.records.setdefault(licence, {})[release] = record
        held.current[licence] = release
        self.front = front
        for entry in remove:
            name = entry.removesuffix(".json").removesuffix(".partial")
            if entry.endswith(".partial"):
                del held.partial[licence][name]
            elif entry.endswith(".json"):
                del held.records[licence][name]
            else:
                del held.releases[licence][name]

    def switch(self, licence, release, front, shelf=VIEWS):
        self.calls.append(f"switch {shelf.folder} {licence} {release}")
        assert release in self.shelves[shelf].releases[licence]
        self.shelves[shelf].current[licence] = release
        self.front = front

    def refresh(self, front):
        self.calls.append("refresh")
        self.front = front


def _target(keep: int = 3, default: str | None = None) -> SiteTarget:
    site = web_site.WebSite(
        name="mining.example",
        url="http://mining.example/",
        server="web01",
        user="publisher",
        root="/srv/mining-view",
        keep_releases=keep,
        default_licence=default,
    )
    return SiteTarget(site, "192.0.2.8", 2222, "publisher", Path("C:/keys/site_ed25519"))


def _view(tmp_path: Path, run_id: str = "scene-r1", names: dict | None = None) -> SealedView:
    files = []
    for name, text in (("index.html", "<html>view</html>"), ("Scene_Assets/a.js", "asset")):
        path = tmp_path / run_id / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        files.append(ViewFile(name, path, digest, path.stat().st_size))
    return SealedView(
        run_id=run_id,
        runs_root=tmp_path,
        phase_id="11",
        workflow="interpretation.scene",
        manifest_sha256="0" * 64,
        page="phases/11/scientific/View.html",
        qaqc_pending=False,
        files=tuple(files),
        names=names or {"en": "Nudengiin Khar", "mn": NKH_MN},
    )


def _at(hour: int) -> datetime:
    return datetime(2026, 11, 11, hour, 0, 0, tzinfo=UTC)


def _front(server: FakeServer) -> SiteFront:
    assert server.front is not None
    return server.front


def test_each_publish_shows_a_checked_release_and_keeps_the_newest_for_rollback(tmp_path):
    server, target = FakeServer(), _target(keep=3)
    names = []
    for hour in range(1, 6):
        report = publish(_view(tmp_path, f"scene-r{hour}"), target, server, now=_at(hour))
        names.append(report["release"])
        assert (report["licence"], report["url"]) == (NKH, "http://mining.example/nudengiin-khar/")
        assert server.current[NKH] == report["release"]
        assert report["previous"] == (names[-2] if len(names) > 1 else None)
    assert names[0] == "20261111T010000Z_scene-r1"
    assert sorted(server.releases[NKH]) == names[-3:]
    assert sorted(server.records[NKH]) == names[-3:]
    record = server.records[NKH][names[-1]]
    assert (record["run_id"], record["licence"]) == ("scene-r5", NKH)
    assert record["names"] == {"en": "Nudengiin Khar", "mn": NKH_MN}
    assert record["files"] == {
        "index.html": hashlib.sha256(b"<html>view</html>").hexdigest(),
        "Scene_Assets/a.js": hashlib.sha256(b"asset").hexdigest(),
    }

    assert rollback(target, server)["shown"] == names[-2]
    assert server.current[NKH] == names[-2]
    assert _front(server).manifest["licences"][0]["run_id"] == "scene-r4"
    # The release shown after a rollback is kept by the next publish even when it is older
    # than the newest three.
    assert rollback(target, server, NKH, names[-3])["shown"] == names[-3]
    publish(_view(tmp_path, "scene-r6"), target, server, now=_at(6))
    assert names[-3] in server.releases[NKH]
    with pytest.raises(SiteError, match="already shown"):
        rollback(target, server, NKH, server.current[NKH])
    with pytest.raises(SiteError, match="no complete release"):
        rollback(target, server, NKH, "20261111T000000Z_gone")


def test_each_licence_keeps_its_own_releases_and_one_manifest_lists_them_all(tmp_path):
    server, target = FakeServer(), _target(keep=2, default=NU)
    first = publish(_view(tmp_path, "nkh-r1"), target, server, now=_at(1))["release"]
    nkh = publish(_view(tmp_path, "nkh-r2"), target, server, now=_at(2))["release"]
    # The inventory's default is not shown yet, so the site opens on the licence it has.
    assert _front(server).manifest["default"] == NKH
    nu = publish(
        _view(tmp_path, "nu-r1", names={"en": "Nergui Undur", "mn": NU_MN}),
        target,
        server,
        now=_at(3),
    )
    assert (nu["licence"], nu["previous"], nu["removes"]) == (NU, None, [])
    assert server.current == {NKH: nkh, NU: nu["release"]}
    assert sorted(server.releases[NKH]) == [first, nkh]
    front = _front(server)
    assert front.manifest == {
        "format": "mining-pipeline/site-1",
        "site": "mining.example",
        "default": NU,
        "licences": [
            {
                "licence": NU,
                "path": "/nergui-undur/",
                "names": {"en": "Nergui Undur", "mn": NU_MN},
                "release": nu["release"],
                "run_id": "nu-r1",
                "published_at": "2026-11-11T03:00:00+00:00",
            },
            {
                "licence": NKH,
                "path": "/nudengiin-khar/",
                "names": {"en": "Nudengiin Khar", "mn": NKH_MN},
                "release": nkh,
                "run_id": "nkh-r2",
                "published_at": "2026-11-11T02:00:00+00:00",
            },
        ],
    }
    assert '<meta http-equiv="refresh" content="0; url=/nergui-undur/">' in front.page

    with pytest.raises(SiteError, match=r"releases of 2 licences .*name one with --licence"):
        rollback(target, server)
    back = rollback(target, server, NKH)
    assert (back["shown"], back["previous"]) == (first, nkh)
    assert server.current[NU] == nu["release"]
    listed = {item["licence"]: item for item in _front(server).manifest["licences"]}
    assert (listed[NKH]["release"], listed[NKH]["run_id"]) == (first, "nkh-r1")
    assert listed[NU]["run_id"] == "nu-r1"

    given = publish(_view(tmp_path, "nkh-r3"), target, server, licence="nkh-test", now=_at(4))
    assert given["url"] == "http://mining.example/nkh-test/" and NKH in server.current
    with pytest.raises(ValueError, match="not a licence name"):
        publish(_view(tmp_path, "nkh-r4"), target, server, licence="Nudengiin Khar")


def test_the_front_page_opens_the_default_licence_and_a_refresh_follows_the_inventory(tmp_path):
    server = FakeServer()
    publish(_view(tmp_path, "nkh-r1"), _target(), server, now=_at(1))
    publish(_view(tmp_path, "nu-r1", names={"en": "Nergui Undur"}), _target(), server, now=_at(2))
    # Without a default in the inventory the site opens on the first licence by path.
    assert _front(server).manifest["default"] == NU

    report = refresh(_target(default=NKH), server)
    assert report == {
        "site": "mining.example",
        "url": "http://mining.example/",
        "default": NKH,
        "licences": [NU, NKH],
    }
    assert server.calls[-1] == "refresh"
    assert 'url=/nudengiin-khar/"' in _front(server).page

    site = _target().site
    shown = LicenceState("20261111T020000Z_nu-r1", record={"names": {"en": "Nergui <Undur>"}})
    page = site_front(site, {NU: shown, NKH: LicenceState()}).page
    assert "<title>Nergui &lt;Undur&gt;</title>" in page and "nudengiin" not in page
    with pytest.raises(SiteError, match="shows no licence"):
        site_front(site, {NKH: LicenceState()})


def test_an_upload_that_differs_from_the_seal_is_discarded_and_nothing_switches(tmp_path):
    server, target = FakeServer(), _target()
    first = publish(_view(tmp_path, "scene-r1"), target, server, now=_at(1))["release"]
    shown = _front(server)
    server.corrupt = "Scene_Assets/a.js"
    with pytest.raises(SiteError, match=r"does not match the run's seal.*Scene_Assets/a\.js"):
        publish(_view(tmp_path, "scene-r2"), target, server, now=_at(2))
    assert server.current[NKH] == first and server.front is shown
    assert server.partial[NKH] == {}
    assert server.calls[-1] == f"discard releases {NKH} 20261111T020000Z_scene-r2"


def test_a_publish_checks_space_and_a_dry_run_changes_nothing(tmp_path):
    server, target = FakeServer(free_bytes=1024), _target()
    with pytest.raises(SiteError, match="bytes free"):
        publish(_view(tmp_path), target, server, now=_at(1))
    server.free_bytes = 10**12
    report = publish(_view(tmp_path), target, server, now=_at(1), dry_run=True)
    assert report["dry_run"] is True and report["files"] == 2 and report["licence"] == NKH
    assert server.calls == [] and server.current == {} and server.front is None


def test_unfinished_uploads_and_orphan_records_are_cleared_by_the_next_publish(tmp_path):
    server, target = FakeServer(), _target(keep=2)
    publish(_view(tmp_path, "scene-r1"), target, server, now=_at(1))
    server.partial[NKH]["20261111T015000Z_scene-rx"] = {}
    server.records[NKH]["20261111T005000Z_scene-gone"] = {}
    report = publish(_view(tmp_path, "scene-r2"), target, server, now=_at(2))
    assert report["removes"] == [
        "20261111T005000Z_scene-gone.json",
        "20261111T015000Z_scene-rx.partial",
    ]
    assert server.partial[NKH] == {}


def _inventory(tmp_path: Path, root: str = "/srv/mining-view", default: str | None = None) -> Path:
    path = tmp_path / "servers.json"
    site = {
        "name": "mining.example",
        "url": "http://mining.example/",
        "server": "web01",
        "user": "publisher",
        "root": root,
    }
    if default is not None:
        site["default_licence"] = default
    path.write_text(
        json.dumps(
            {
                "about": "Inventory text the publisher ignores.",
                "servers": [
                    {
                        "name": "web01",
                        "addresses": ["192.0.2.8"],
                        "role": "web",
                        "ssh": {
                            "port": 2222,
                            "logins": [
                                {"user": "publisher", "identity_file": "~/.ssh/site_ed25519"}
                            ],
                        },
                    }
                ],
                "web_sites": [site],
            }
        ),
        encoding="utf-8",
    )
    return path


def test_the_site_and_its_login_come_from_the_local_inventory(tmp_path):
    target = load_site(_inventory(tmp_path))
    assert (target.address, target.port, target.user) == ("192.0.2.8", 2222, "publisher")
    assert target.identity_file == Path("~/.ssh/site_ed25519").expanduser()
    assert target.site.keep_releases == 3 and target.site.default_licence is None
    assert load_site(_inventory(tmp_path, default=NKH)).site.default_licence == NKH
    with pytest.raises(ValueError, match="must list site 'other'"):
        load_site(_inventory(tmp_path), "other")
    for root in ("/srv/../etc", "srv/view", "/srv/view/", "/srv/my view", "/"):
        with pytest.raises(ValueError, match="plain absolute POSIX folder"):
            load_site(_inventory(tmp_path, root))
    with pytest.raises(ValueError, match="not a licence name"):
        load_site(_inventory(tmp_path, default="Nudengiin Khar"))


class _Sent(io.BytesIO):
    """What ssh was given on its input, kept after the sender closes it."""

    def close(self) -> None:
        pass


class FakeProcess:
    """ssh, as Popen starts it: records what it was given and answers from the script."""

    def __init__(self, argv, *, stdin, stdout, stderr, answers):
        assert stdin is not None
        self.argv, self.stdout = argv, stdout
        self.stdin = _Sent()
        self.answer = answers.pop(0)
        self.returncode = None

    def wait(self, timeout=None):
        code, output = self.answer
        self.stdout.write(output.encode("utf-8"))
        self.returncode = code
        return code

    def kill(self):
        raise AssertionError("ssh was killed")


def _ssh(answers):
    started: list[FakeProcess] = []

    def popen(argv, **kwargs):
        process = FakeProcess(argv, answers=answers, **kwargs)
        started.append(process)
        return process

    return SshServer(_target(), ssh="ssh", popen=popen), started


def test_ssh_sends_each_step_as_a_script_and_the_release_as_a_tar_stream(tmp_path):
    shown = "20261111T010000Z_scene-r1"
    record = {"release": shown, "run_id": "scene-r1", "names": {"en": "Nudengiin Khar"}}
    papers = "20261111T013000Z_documents"
    papers_record = {"release": papers, "documents": [{"file": "r/a.pdf"}]}
    state = (
        f"free_kib\t2048\nreleases\tlicence\t{NKH}\nreleases\tentry\t{NKH}\t{shown}\n"
        f"releases\tentry\t{NKH}\t{shown}.json\n"
        # A release left at the top of releases/ by the earlier one-view layout is no licence.
        "releases\tlicence\t20261101T000000Z_old\n"
        "releases\tentry\t20261101T000000Z_old\tindex.html\n"
        f"releases\tcurrent\t{NKH}\t../releases/{NKH}/{shown}\n"
        f"releases\trecord\t{NKH}\t{json.dumps(record)}\n"
        # A link the site command did not make shows no release of the site's.
        "releases\tcurrent\tstray\t/srv/elsewhere\n"
        f"documents\tlicence\t{NKH}\ndocuments\tentry\t{NKH}\t{papers}\n"
        f"documents\tcurrent\t{NKH}\t../../documents/{NKH}/{papers}\n"
        f"documents\trecord\t{NKH}\t{json.dumps(papers_record)}\n"
    )
    view = _view(tmp_path, "scene-r2")
    sums = "".join(f"{item.sha256}  ./{item.name}\n" for item in view.files)
    answers = [(0, state), (0, ""), (0, sums), (0, ""), (0, json.dumps(record)), (0, ""), (0, "")]
    answers += [(0, ""), (0, "")]
    server, started = _ssh(answers)

    observed = server.state()
    assert observed == SiteState(
        licences={
            NKH: LicenceState(
                current=shown, releases=(shown,), entries=(shown, f"{shown}.json"), record=record
            ),
            "stray": LicenceState(),
        },
        free_bytes=2048 * 1024,
        documents={
            NKH: LicenceState(
                current=papers, releases=(papers,), entries=(papers,), record=papers_record
            )
        },
    )
    # Every shelf is listed, each line under its folder's name.
    listing = started[0].stdin.getvalue().decode()
    assert listing.endswith(
        "list_shelf releases public\nlist_shelf documents public/documents\n"
        "list_shelf rankings public/ranking\n"
    )
    release = "20261111T020000Z_scene-r2"
    assert server.receive(NKH, release, view.files) == {
        item.name: item.sha256 for item in view.files
    }
    front = site_front(
        _target().site, {NKH: LicenceState(release, record={"names": {"en": "Nudengiin Khar"}})}
    )
    server.activate(NKH, release, {"run_id": "scene-r2"}, ["20261111T000000Z_scene-r0"], front)
    assert server.record(NKH, shown) == record
    server.switch(NKH, shown, front)
    server.refresh(front)
    later = "20261111T020000Z_documents"
    server.activate(NKH, later, {"release": later}, [f"{papers}.partial"], front, DOCUMENTS)
    server.switch(NKH, papers, front, DOCUMENTS)

    for process in started:
        assert process.argv[:-2] == [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=20",
            "-p",
            "2222",
            "-i",
            str(Path("C:/keys/site_ed25519")),
            "-o",
            "IdentitiesOnly=yes",
        ]
        assert process.argv[-2] == "publisher@192.0.2.8"
    reading, upload, check, show, reread, switch, rewrite, papers_shown, papers_back = started
    assert reading.argv[-1] == "sh -s"
    assert "cd /srv/mining-view\n" in reading.stdin.getvalue().decode()
    partial = f"/srv/mining-view/releases/{NKH}/{release}.partial"
    assert upload.argv[-1] == (
        f"umask 022 && mkdir -p -- /srv/mining-view/releases/{NKH} && mkdir -- {partial} "
        f"&& tar -xf - -C {partial}"
    )
    sent = {}
    with tarfile.open(fileobj=io.BytesIO(upload.stdin.getvalue()), mode="r|") as archive:
        for member in archive:
            content = archive.extractfile(member)
            assert content is not None
            sent[member.name] = (member.mode, content.read())
    assert sent == {item.name: (0o644, item.source.read_bytes()) for item in view.files}
    assert f"cd {partial}\n" in check.stdin.getvalue().decode()
    script = show.stdin.getvalue().decode()
    assert script.startswith("set -eu\numask 022\ncd /srv/mining-view\n")
    assert f"mv -T -- releases/{NKH}/{release}.partial releases/{NKH}/{release}\n" in script
    assert '{"run_id":"scene-r2"}\n' in script
    manifest = json.dumps(front.manifest, ensure_ascii=True, separators=(",", ":"))
    # The licence is linked before the manifest lists it, and old releases go last.
    order = [
        f"ln -sfn -- ../releases/{NKH}/{release} public/.{NKH}.new\n",
        f"mv -T -- public/.{NKH}.new public/{NKH}\n",
        f"{manifest}\n",
        "mv -T -- public/.site.json.new public/site.json\n",
        "mv -T -- public/.index.html.new public/index.html\n",
        f"rm -rf -- releases/{NKH}/20261111T000000Z_scene-r0\n",
    ]
    assert [script.index(line) for line in order] == sorted(script.index(line) for line in order)
    assert f"cat {f'releases/{NKH}/{shown}.json'}" in reread.stdin.getvalue().decode()
    assert f"mv -T -- public/.{NKH}.new public/{NKH}\n" in switch.stdin.getvalue().decode()
    rewritten = rewrite.stdin.getvalue().decode()
    assert f"{manifest}\n" in rewritten and "public/.nudengiin" not in rewritten
    # The documents' shelf: its own folder, links under public/documents/ that climb two levels.
    script = papers_shown.stdin.getvalue().decode()
    order = [
        f"mv -T -- documents/{NKH}/{later}.partial documents/{NKH}/{later}\n",
        f"ln -sfn -- ../../documents/{NKH}/{later} public/documents/.{NKH}.new\n",
        f"mv -T -- public/documents/.{NKH}.new public/documents/{NKH}\n",
        "mv -T -- public/.site.json.new public/site.json\n",
        f"rm -rf -- documents/{NKH}/{papers}.partial\n",
    ]
    assert [script.index(line) for line in order] == sorted(script.index(line) for line in order)
    assert "mkdir -p public/documents\n" in script
    back = papers_back.stdin.getvalue().decode()
    assert f"ln -sfn -- ../../documents/{NKH}/{papers} public/documents/.{NKH}.new\n" in back


def test_the_front_files_reach_the_disk_exactly_through_a_posix_shell(tmp_path):
    shell = shutil.which("sh")
    if shell is None:
        pytest.skip("a POSIX sh is needed to run the site's scripts")
    names = {"en": "Nudengiin Khar 'quoted' $HOME `date`", "mn": NKH_MN}
    shown = LicenceState("20261111T010000Z_nkh-r1", record={"names": names, "run_id": "nkh-r1"})
    front = site_front(_target().site, {NKH: shown})
    script = web_site._front_script(front)
    folder = tmp_path / "site"
    folder.mkdir()
    subprocess.run(
        [shell, "-s"],
        input=f"set -eu\ncd {shlex.quote(folder.as_posix())}\n{script}",
        text=True,
        check=True,
        capture_output=True,
    )
    assert json.loads((folder / "public" / "site.json").read_text(encoding="ascii")) == (
        front.manifest
    )
    assert (folder / "public" / "index.html").read_text(encoding="ascii") == front.page
    assert sorted(path.name for path in (folder / "public").iterdir()) == [
        "index.html",
        "site.json",
    ]


def test_the_state_script_lists_each_shelf_through_a_posix_shell(tmp_path):
    shell = shutil.which("sh")
    if shell is None:
        pytest.skip("a POSIX sh is needed to run the site's scripts")
    root = tmp_path / "site"
    view, papers = "20261111T010000Z_scene-r1", "20261111T020000Z_documents"
    for folder, release in (("releases", view), ("documents", papers)):
        (root / folder / NKH / release).mkdir(parents=True)
        (root / folder / NKH / release / "index.html").write_text("page", encoding="utf-8")
        (root / folder / NKH / f"{release}.json").write_text("{}", encoding="utf-8")
    (root / "documents" / NKH / "20261111T030000Z_documents.partial").mkdir()
    page = "20261111T040000Z_ranking-r1"
    (root / "rankings" / "licence-ranking" / page).mkdir(parents=True)
    (root / "rankings" / "licence-ranking" / f"{page}.json").write_text("{}", encoding="utf-8")
    (root / "public" / "documents").mkdir(parents=True)
    # The links are left out: making one needs a privilege Windows rarely grants. The root is
    # the test's folder, which the inventory's rule for a server's folder would refuse.
    site = web_site.WebSite.model_construct(**{**_target().site.__dict__, "root": root.as_posix()})
    target = SiteTarget(site, "localhost", 22, "publisher", None)

    def popen(argv, **kwargs):
        assert argv[-1] == "sh -s"
        return subprocess.Popen([shell, "-s"], **kwargs)

    observed = SshServer(target, ssh="ssh", popen=popen).state()
    assert observed.licences == {
        NKH: LicenceState(releases=(view,), entries=(view, f"{view}.json"))
    }
    assert observed.documents == {
        NKH: LicenceState(
            releases=(papers,),
            entries=(papers, f"{papers}.json", "20261111T030000Z_documents.partial"),
        )
    }
    assert observed.rankings == {
        "licence-ranking": LicenceState(releases=(page,), entries=(page, f"{page}.json"))
    }
    assert observed.free_bytes > 0


def test_a_failing_step_reports_the_servers_message(tmp_path):
    server, _ = _ssh([(3, "")])
    with pytest.raises(SiteError, match=r"reading the site on 192\.0\.2\.8 failed \(3\)"):
        server.state()
    front = SiteFront({}, "<html></html>\n")
    with pytest.raises(SiteError, match="not a release name"):
        server.switch(NKH, "20261111T010000Z_x; rm -rf /", front)
    with pytest.raises(ValueError, match="not a licence name"):
        server.switch("x; rm -rf /", "20261111T010000Z_x", front)


def test_the_site_commands_publish_show_roll_back_and_refresh(project, monkeypatch, tmp_path):
    folder, manifest = _sealed_run(project, monkeypatch)
    inventory = _inventory(tmp_path)
    server = FakeServer()
    monkeypatch.setattr(web_site, "SshServer", lambda target: server)
    checked = []

    def passing(view, licence, **_):
        checked.append(licence)
        return {"checked": True, "ok": True, "errors": [], "webgl": True, "canvas": [1, 1]}

    monkeypatch.setattr(view_check, "check_view", passing)
    runner = CliRunner()
    site = ["--servers", str(inventory)]

    # The fixture's licence name is half Cyrillic, so its path has to be given.
    unnamed = runner.invoke(app, ["site", "publish", str(folder), *site, "--dry-run"])
    assert unnamed.exit_code == 2 and "name one with --licence" in unnamed.output
    licence = ["--licence", "kheseg-uul"]
    dry = runner.invoke(app, ["site", "publish", str(folder), *licence, *site, "--dry-run"])
    assert dry.exit_code == 0, dry.output
    assert json.loads(dry.stdout)["dry_run"] is True and server.current == {}

    earlier = "20261101T000000Z_scene-r0"
    server.releases["kheseg-uul"] = {earlier: {"index.html": b"earlier"}}
    result = runner.invoke(app, ["site", "publish", str(folder), *licence, *site])
    assert result.exit_code == 0, result.output
    shown = server.current["kheseg-uul"]
    assert shown.endswith(f"_{manifest.run_id}")
    assert set(server.releases["kheseg-uul"][shown]) >= {"index.html", "Logs/DDH-01 log.csv"}
    assert _front(server).manifest["licences"][0]["names"] == {"en": _PROJECT, "mn": _PROJECT_MN}

    status = runner.invoke(app, ["site", "status", *site])
    listed = json.loads(status.stdout)
    assert listed["default"] == "kheseg-uul"
    assert listed["licences"]["kheseg-uul"]["shown_record"]["run_id"] == manifest.run_id

    back = runner.invoke(app, ["site", "rollback", *site])
    assert back.exit_code == 0, back.output
    assert server.current["kheseg-uul"] == earlier

    again = runner.invoke(app, ["site", "refresh", *site])
    assert again.exit_code == 0, again.output
    assert json.loads(again.stdout)["licences"] == ["kheseg-uul"]

    refused = runner.invoke(app, ["site", "publish", str(tmp_path), *site])
    assert refused.exit_code == 2
    assert "not a run folder" in refused.output
    # Every publish opened the view first, at the licence's path on the site.
    assert checked and set(checked) == {"kheseg-uul"}


def test_a_view_that_fails_in_a_browser_is_not_published(project, monkeypatch, tmp_path):
    folder, _ = _sealed_run(project, monkeypatch)
    server = FakeServer()
    monkeypatch.setattr(web_site, "SshServer", lambda target: server)
    failing = {"checked": True, "ok": False, "errors": ["error: boom"], "webgl": True}
    monkeypatch.setattr(view_check, "check_view", lambda view, licence, **_: failing)
    runner = CliRunner()
    site = ["--servers", str(_inventory(tmp_path)), "--licence", "kheseg-uul"]

    result = runner.invoke(app, ["site", "publish", str(folder), *site])
    assert result.exit_code == 2 and "fails in a browser: error: boom" in result.output
    assert server.current == {}
    # Without a browser the view is not published unchecked unless asked.
    monkeypatch.setattr(
        view_check, "check_view", lambda view, licence, **_: {"checked": False, "ok": None,
                                                              "reason": "no Chrome or Edge"}
    )  # fmt: skip
    result = runner.invoke(app, ["site", "publish", str(folder), *site])
    assert result.exit_code == 2 and "--skip-check" in result.output
    skipped = runner.invoke(app, ["site", "publish", str(folder), *site, "--skip-check"])
    assert skipped.exit_code == 0, skipped.output
    assert server.current["kheseg-uul"]
    assert "check" not in json.loads(skipped.stdout)


def test_a_view_beside_another_run_of_its_step_in_the_registers_is_not_published(
    project, monkeypatch, tmp_path
):
    """REL-07: the current set the registers hold may not gain a view made by another run of a
    step it already stands on; a historical comparison is published only when named so, and its
    release records why."""

    monkeypatch.setattr(release_set, "RELEASE_OPERATIONS", frozenset({LITERAL_WORKFLOW}))
    earlier, _ = _sealed_run(project, monkeypatch)
    folder, manifest = _sealed_run(project, monkeypatch)
    registers = tmp_path / "deliverables"
    registers.mkdir()
    entry = {"run_id": earlier.name, "what": "The view", "run": earlier.as_posix()}
    (registers / "kheseg_uul.json").write_text(json.dumps({"deliverables": [entry]}))
    monkeypatch.setattr(release_set, "DELIVERABLES", registers)
    server = FakeServer()
    monkeypatch.setattr(web_site, "SshServer", lambda target: server)
    passing = {"checked": True, "ok": True, "errors": [], "webgl": True, "canvas": [1, 1]}
    monkeypatch.setattr(view_check, "check_view", lambda view, licence, **_: passing)
    runner = CliRunner()
    site = ["--servers", str(_inventory(tmp_path)), "--licence", "kheseg-uul"]

    refused = runner.invoke(app, ["site", "publish", str(folder), *site])

    assert refused.exit_code == 2
    assert "different runs of one design step" in refused.output
    assert f"{earlier.name} (bound by {earlier.name} in kheseg_uul.json)" in refused.output
    assert server.current == {}
    why = "the view of the earlier round, kept to compare"
    compared = runner.invoke(
        app, ["site", "publish", str(folder), *site, "--historical-comparison", why]
    )
    assert compared.exit_code == 0, compared.output
    assert json.loads(compared.stdout)["historical_comparison"] == why
    shown = server.current["kheseg-uul"]
    assert server.records["kheseg-uul"][shown]["historical_comparison"] == why
    assert shown.endswith(manifest.run_id)
    registered = runner.invoke(app, ["site", "publish", str(earlier), *site])
    assert registered.exit_code == 0, registered.output
    assert "historical_comparison" not in server.records["kheseg-uul"][server.current["kheseg-uul"]]


RANKING_NAMES = {"en": "Licence and area ranking", "mn": "Тусгай зөвшөөрөл ба талбайн эрэмбэ"}
RANKING_PATH = "licence-and-area-ranking"


def _shown_view(server: FakeServer) -> None:
    """A view of Nudengiin Khar already shown, which a site lists before anything else."""

    release = "20261101T000000Z_scene-r0"
    server.releases[NKH] = {release: {"index.html": b"view"}}
    server.records[NKH] = {release: {"names": {"en": "Nudengiin Khar"}, "run_id": "scene-r0"}}
    server.current[NKH] = release


def test_a_ranking_page_has_a_shelf_of_its_own_beside_the_views(tmp_path):
    server, target = FakeServer(), _target()
    _shown_view(server)
    page = _view(tmp_path, "ranking-r1", names=RANKING_NAMES)

    report = publish(page, target, server, now=_at(1), shelf=RANKINGS)

    assert report["licence"] == RANKING_PATH and report["shelf"] == "rankings"
    assert report["url"] == f"http://mining.example/ranking/{RANKING_PATH}/"
    assert server.rankings.current == {RANKING_PATH: "20261111T010000Z_ranking-r1"}
    assert server.current == {NKH: "20261101T000000Z_scene-r0"}
    manifest = _front(server).manifest
    assert [item["licence"] for item in manifest["licences"]] == [NKH]
    assert manifest["rankings"] == [
        {
            "name": RANKING_PATH,
            "path": f"/ranking/{RANKING_PATH}/",
            "names": RANKING_NAMES,
            "release": "20261111T010000Z_ranking-r1",
            "run_id": "ranking-r1",
            "published_at": _at(1).isoformat(),
        }
    ]
    # A later page replaces it, and a rollback of the rankings' shelf shows the earlier again.
    publish(
        _view(tmp_path, "ranking-r2", RANKING_NAMES), target, server, now=_at(2), shelf=RANKINGS
    )
    assert server.rankings.current[RANKING_PATH].endswith("_ranking-r2")
    rollback(target, server, shelf=RANKINGS)
    assert server.rankings.current[RANKING_PATH] == "20261111T010000Z_ranking-r1"
    assert _front(server).manifest["rankings"][0]["run_id"] == "ranking-r1"
    # The rankings' folder beside the licences' links can be no licence's path.
    with pytest.raises(ValueError, match="folder of rankings"):
        licence_path("ranking")


def _ranking_run(project, monkeypatch, *, link="tables/area_ranking.csv"):
    """A sealed run of one static page marked for the rankings' shelf, linking its map, a table,
    an address on another site and an anchor of its own."""

    from mining_pipeline.products.site_page import RANKING, page_head

    config, register, _work = project

    def run(operation, ctx):
        package = ctx.phase_dir(operation.id) / "package"
        (package / "tables").mkdir(parents=True)
        (package / "tables" / "area_ranking.csv").write_text("rank\n1\n", encoding="utf-8")
        (package / "Ranking_Map.png").write_bytes(b"png")
        (package.parent / "elsewhere.csv").write_text("a\n", encoding="utf-8")
        (package / "Ranking.html").write_text(
            "<!DOCTYPE html><html><head>" + page_head(RANKING, RANKING_NAMES) + "</head><body>"
            f'<a href="{link}">table</a><img src="Ranking_Map.png">'
            '<a href="https://example.org/">elsewhere</a><a href="#top">top</a></body></html>',
            encoding="utf-8",
        )
        root = ctx.phase_dir(operation.id)
        return PhaseResult(operation.id, outputs=sorted(p for p in root.rglob("*") if p.is_file()))

    spec = literal_operation(monkeypatch, config.base_dir, run)
    manifest = run_pipeline(config, register, workflow=LITERAL_WORKFLOW, spec=spec)
    assert not manifest.error, manifest.error
    return config.runs_root / manifest.run_id, manifest


def test_a_marked_page_is_released_with_the_local_files_it_links_to(project, monkeypatch):
    folder, manifest = _ranking_run(project, monkeypatch)

    page, shelf = sealed_release(folder)

    assert shelf == RANKINGS and page.run_id == manifest.run_id
    assert page.names == RANKING_NAMES
    assert [item.name for item in page.files] == [
        "index.html",
        "Ranking_Map.png",
        "tables/area_ranking.csv",
    ]
    for item in page.files:
        assert item.sha256 == hashlib.sha256(item.source.read_bytes()).hexdigest()


def test_a_marked_page_linking_outside_its_folder_is_refused(project, monkeypatch):
    folder, _ = _ranking_run(project, monkeypatch, link="../elsewhere.csv")
    with pytest.raises(ValueError, match="page links outside its own folder"):
        sealed_release(folder)


def test_site_publish_puts_a_ranking_run_on_its_shelf(project, monkeypatch, tmp_path):
    folder, manifest = _ranking_run(project, monkeypatch)
    server = FakeServer()
    _shown_view(server)
    monkeypatch.setattr(web_site, "SshServer", lambda target: server)
    checked = []

    def passing(view, licence, **kwargs):
        checked.append((licence, kwargs.get("scene")))
        return {"checked": True, "ok": True, "errors": [], "text": 10}

    monkeypatch.setattr(view_check, "check_view", passing)
    site = ["--servers", str(_inventory(tmp_path))]
    result = CliRunner().invoke(app, ["site", "publish", str(folder), *site])

    assert result.exit_code == 0, result.output
    assert server.rankings.current[RANKING_PATH].endswith(f"_{manifest.run_id}")
    # The page was opened first at its path under /ranking/, as a page and not a 3-D view.
    assert checked == [(f"ranking/{RANKING_PATH}", False)]
    back = CliRunner().invoke(app, ["site", "rollback", "--ranking", "--documents", *site])
    assert back.exit_code == 2 and "different shelves" in back.output
