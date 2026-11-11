"""Publishing a sealed run's 3-D view to a web site, with the server faked."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.engine.publication import web_site
from mining_pipeline.engine.publication.web_site import (
    SealedView,
    SiteError,
    SiteState,
    SiteTarget,
    SshServer,
    ViewFile,
    load_site,
    publish,
    rollback,
    sealed_view,
)
from mining_pipeline.engine.run_context import PhaseResult
from mining_pipeline.pipeline import run_pipeline
from mining_pipeline.products.scene_assets import write_scene_document
from tests.helpers.runs import LITERAL_WORKFLOW, literal_operation

_PAGE = "view/Area_3D_View.html"
_DOCUMENT = "view/Logs/DDH-01 log.csv"


def _scene(document: str | None) -> dict:
    scene = {
        "epsg": 32649,
        "origin": [682000.0, 5454000.0, 926.0],
        "project": "Kheseg \u0443\u0443\u043b",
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


class FakeServer:
    """A site folder in memory with the same contract as SshServer."""

    def __init__(self, *, free_bytes: int = 10**12, corrupt: str | None = None) -> None:
        self.free_bytes, self.corrupt = free_bytes, corrupt
        self.releases: dict[str, dict[str, bytes]] = {}
        self.records: dict[str, dict] = {}
        self.partial: dict[str, dict[str, bytes]] = {}
        self.current: str | None = None
        self.calls: list[str] = []

    def state(self) -> SiteState:
        entries = [*self.releases, *(f"{name}.json" for name in self.records)]
        entries += [f"{name}.partial" for name in self.partial]
        return SiteState(
            current=self.current,
            releases=tuple(sorted(self.releases)),
            entries=tuple(sorted(entries)),
            free_bytes=self.free_bytes,
            record=self.records.get(self.current or ""),
        )

    def receive(self, release, files):
        self.calls.append(f"receive {release}")
        received = {item.name: item.source.read_bytes() for item in files}
        if self.corrupt:
            received[self.corrupt] = b"changed on the way"
        self.partial[release] = received
        return {name: hashlib.sha256(data).hexdigest() for name, data in received.items()}

    def discard(self, release):
        self.calls.append(f"discard {release}")
        del self.partial[release]

    def activate(self, release, record, remove):
        self.calls.append(f"activate {release}")
        self.releases[release] = self.partial.pop(release)
        self.records[release] = record
        self.current = release
        for entry in remove:
            name = entry.removesuffix(".json").removesuffix(".partial")
            if entry.endswith(".partial"):
                del self.partial[name]
            elif entry.endswith(".json"):
                del self.records[name]
            else:
                del self.releases[name]

    def switch(self, release):
        self.calls.append(f"switch {release}")
        assert release in self.releases
        self.current = release


def _target(keep: int = 3) -> SiteTarget:
    site = web_site.WebSite(
        name="mining.example",
        url="http://mining.example/",
        server="web01",
        user="publisher",
        root="/srv/mining-view",
        keep_releases=keep,
    )
    return SiteTarget(site, "192.0.2.8", 2222, "publisher", Path("C:/keys/site_ed25519"))


def _view(tmp_path: Path, run_id: str = "scene-r1") -> SealedView:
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
    )


def _at(hour: int) -> datetime:
    return datetime(2026, 11, 11, hour, 0, 0, tzinfo=UTC)


def test_each_publish_shows_a_checked_release_and_keeps_the_newest_for_rollback(tmp_path):
    server, target = FakeServer(), _target(keep=3)
    names = []
    for hour in range(1, 6):
        report = publish(_view(tmp_path, f"scene-r{hour}"), target, server, now=_at(hour))
        names.append(report["release"])
        assert server.current == report["release"]
        assert report["previous"] == (names[-2] if len(names) > 1 else None)
    assert names[0] == "20261111T010000Z_scene-r1"
    assert sorted(server.releases) == names[-3:]
    assert sorted(server.records) == names[-3:]
    record = server.records[names[-1]]
    assert record["run_id"] == "scene-r5"
    assert record["files"] == {
        "index.html": hashlib.sha256(b"<html>view</html>").hexdigest(),
        "Scene_Assets/a.js": hashlib.sha256(b"asset").hexdigest(),
    }

    assert rollback(target, server)["shown"] == names[-2]
    assert server.current == names[-2]
    # The release shown after a rollback is kept by the next publish even when it is older
    # than the newest three.
    assert rollback(target, server, names[-3])["shown"] == names[-3]
    publish(_view(tmp_path, "scene-r6"), target, server, now=_at(6))
    assert names[-3] in server.releases
    with pytest.raises(SiteError, match="already shown"):
        rollback(target, server, server.current)
    with pytest.raises(SiteError, match="no complete release"):
        rollback(target, server, "20261111T000000Z_gone")


def test_an_upload_that_differs_from_the_seal_is_discarded_and_nothing_switches(tmp_path):
    server, target = FakeServer(), _target()
    first = publish(_view(tmp_path, "scene-r1"), target, server, now=_at(1))["release"]
    server.corrupt = "Scene_Assets/a.js"
    with pytest.raises(SiteError, match=r"does not match the run's seal.*Scene_Assets/a\.js"):
        publish(_view(tmp_path, "scene-r2"), target, server, now=_at(2))
    assert server.current == first
    assert server.partial == {}
    assert server.calls[-1] == "discard 20261111T020000Z_scene-r2"


def test_a_publish_checks_space_and_a_dry_run_changes_nothing(tmp_path):
    server, target = FakeServer(free_bytes=1024), _target()
    with pytest.raises(SiteError, match="bytes free"):
        publish(_view(tmp_path), target, server, now=_at(1))
    server.free_bytes = 10**12
    report = publish(_view(tmp_path), target, server, now=_at(1), dry_run=True)
    assert report["dry_run"] is True and report["files"] == 2
    assert server.calls == [] and server.current is None


def test_unfinished_uploads_and_orphan_records_are_cleared_by_the_next_publish(tmp_path):
    server, target = FakeServer(), _target(keep=2)
    publish(_view(tmp_path, "scene-r1"), target, server, now=_at(1))
    server.partial["20261111T015000Z_scene-rx"] = {}
    server.records["20261111T005000Z_scene-gone"] = {}
    report = publish(_view(tmp_path, "scene-r2"), target, server, now=_at(2))
    assert report["removes"] == [
        "20261111T005000Z_scene-gone.json",
        "20261111T015000Z_scene-rx.partial",
    ]
    assert server.partial == {}


def _inventory(tmp_path: Path, root: str = "/srv/mining-view") -> Path:
    path = tmp_path / "servers.json"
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
                "web_sites": [
                    {
                        "name": "mining.example",
                        "url": "http://mining.example/",
                        "server": "web01",
                        "user": "publisher",
                        "root": root,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return path


def test_the_site_and_its_login_come_from_the_local_inventory(tmp_path):
    target = load_site(_inventory(tmp_path))
    assert (target.address, target.port, target.user) == ("192.0.2.8", 2222, "publisher")
    assert target.identity_file == Path("~/.ssh/site_ed25519").expanduser()
    assert target.site.keep_releases == 3
    with pytest.raises(ValueError, match="must list site 'other'"):
        load_site(_inventory(tmp_path), "other")
    for root in ("/srv/../etc", "srv/view", "/srv/view/", "/srv/my view", "/"):
        with pytest.raises(ValueError, match="plain absolute POSIX folder"):
            load_site(_inventory(tmp_path, root))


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
    record = {"release": "20261111T010000Z_scene-r1", "run_id": "scene-r1"}
    state = (
        "free_kib\t2048\ncurrent\treleases/20261111T010000Z_scene-r1\n"
        "entry\t20261111T010000Z_scene-r1\nentry\t20261111T010000Z_scene-r1.json\n"
        f"record\t{json.dumps(record)}\n"
    )
    view = _view(tmp_path, "scene-r2")
    sums = "".join(f"{item.sha256}  ./{item.name}\n" for item in view.files)
    server, started = _ssh([(0, state), (0, ""), (0, sums), (0, "")])

    observed = server.state()
    assert observed == SiteState(
        current="20261111T010000Z_scene-r1",
        releases=("20261111T010000Z_scene-r1",),
        entries=("20261111T010000Z_scene-r1", "20261111T010000Z_scene-r1.json"),
        free_bytes=2048 * 1024,
        record=record,
    )
    release = "20261111T020000Z_scene-r2"
    assert server.receive(release, view.files) == {item.name: item.sha256 for item in view.files}
    server.activate(release, {"run_id": "scene-r2"}, ["20261111T000000Z_scene-r0"])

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
    reading, upload, check, show = started
    assert reading.argv[-1] == "sh -s"
    assert "cd /srv/mining-view\n" in reading.stdin.getvalue().decode()
    partial = f"/srv/mining-view/releases/{release}.partial"
    assert upload.argv[-1] == f"umask 022 && mkdir -- {partial} && tar -xf - -C {partial}"
    sent = {}
    with tarfile.open(fileobj=io.BytesIO(upload.stdin.getvalue()), mode="r|") as archive:
        for member in archive:
            content = archive.extractfile(member)
            assert content is not None
            sent[member.name] = (member.mode, content.read())
    assert sent == {item.name: (0o644, item.source.read_bytes()) for item in view.files}
    assert f"cd {partial}\n" in check.stdin.getvalue().decode()
    script = show.stdin.getvalue().decode()
    assert f"mv -T -- releases/{release}.partial releases/{release}\n" in script
    assert '{"run_id":"scene-r2"}\n' in script
    assert script.index("mv -T -- .current.new current") < script.index(
        "rm -rf -- releases/20261111T000000Z_scene-r0\n"
    )


def test_a_failing_step_reports_the_servers_message(tmp_path):
    server, _ = _ssh([(3, "")])
    with pytest.raises(SiteError, match=r"reading the site on 192\.0\.2\.8 failed \(3\)"):
        server.state()
    with pytest.raises(SiteError, match="not a release name"):
        server.switch("20261111T010000Z_x; rm -rf /")


def test_the_site_commands_publish_show_and_roll_back(project, monkeypatch, tmp_path):
    folder, manifest = _sealed_run(project, monkeypatch)
    inventory = _inventory(tmp_path)
    server = FakeServer()
    monkeypatch.setattr(web_site, "SshServer", lambda target: server)
    runner = CliRunner()

    dry = runner.invoke(
        app, ["site", "publish", str(folder), "--servers", str(inventory), "--dry-run"]
    )
    assert dry.exit_code == 0, dry.output
    assert json.loads(dry.stdout)["dry_run"] is True and server.current is None

    earlier = "20261101T000000Z_scene-r0"
    server.releases[earlier] = {"index.html": b"earlier"}
    result = runner.invoke(app, ["site", "publish", str(folder), "--servers", str(inventory)])
    assert result.exit_code == 0, result.output
    shown = server.current
    assert shown is not None and shown.endswith(f"_{manifest.run_id}")
    assert set(server.releases[shown]) >= {"index.html", "Logs/DDH-01 log.csv"}

    status = runner.invoke(app, ["site", "status", "--servers", str(inventory)])
    assert json.loads(status.stdout)["shown_record"]["run_id"] == manifest.run_id

    back = runner.invoke(app, ["site", "rollback", "--servers", str(inventory)])
    assert back.exit_code == 0, back.output
    assert server.current == earlier

    refused = runner.invoke(app, ["site", "publish", str(tmp_path), "--servers", str(inventory)])
    assert refused.exit_code == 2
    assert "not a run folder" in refused.output
