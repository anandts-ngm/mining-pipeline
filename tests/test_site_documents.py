"""A licence's documents on its web site: its QGIS project zipped and its package PDFs, each
checked against its run's seal, published as a release beside its 3-D view, with the server
faked."""

from __future__ import annotations

import hashlib
import html
import json
import re
import zipfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.engine.chain import release_set
from mining_pipeline.engine.publication import web_site
from mining_pipeline.engine.publication.site_documents import (
    GROUPS,
    MONGOLIAN,
    OTHER,
    PDF,
    PROJECT,
    PROJECT_GROUP,
    ZIP_TIME,
    deliverables_file,
    documents_page,
    load_deliverables,
    publish_documents,
    sealed_documents,
    size_text,
)
from mining_pipeline.engine.publication.web_site import (
    DOCUMENTS,
    SiteError,
    publish,
    rollback,
    status,
)
from mining_pipeline.engine.run_context import PhaseResult
from mining_pipeline.pipeline import run_pipeline
from mining_pipeline.products.licence_project import CATEGORIES, PACKAGE_CATEGORIES, SUBJECTS
from tests.helpers.runs import LITERAL_WORKFLOW, literal_operation
from tests.test_web_site import FakeServer, _at, _front, _inventory, _target, _view

LICENCE = "test-area"
NAMES = {"en": "Test Area", "mn": "Туршилтын талбай"}
PACKAGE = "Test_Area_IP_Package"
MAIN, SOUTH = b"%PDF-1.7 the package\n", b"%PDF-1.7 the south area\n"
PROJECT_FILES = {
    "Test_Area_Licence.qgz": b"qgis project",
    "Test_Area_Licence_Index.json": b'{"outputs": []}',
    "data/base/Test_Area_Licence_Hillshade.tif": b"hillshade " * 400,
    "data/Test_Area_IP_Package/Test_Area_IP_Package.gpkg": b"layers " * 300,
}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _run(project, monkeypatch, files: dict[str, bytes]) -> Path:
    """A finished run whose one phase sealed ``files``, by their paths under the phase."""

    config, register, _work = project

    def run(operation, ctx):
        root = ctx.phase_dir(operation.id)
        for name, data in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        return PhaseResult(operation.id, outputs=sorted(p for p in root.rglob("*") if p.is_file()))

    spec = literal_operation(monkeypatch, config.base_dir, run)
    manifest = run_pipeline(config, register, workflow=LITERAL_WORKFLOW, spec=spec)
    assert not manifest.error, manifest.error
    return config.runs_root / manifest.run_id


def _package_files(stem: str, pdfs: dict[str, bytes], kind: str = "ip") -> dict[str, bytes]:
    """A package of ``kind`` as its operation writes it: PDFs and a GeoPackage its index lists by
    name."""

    written = {**pdfs, f"{stem}.gpkg": b"layers"}
    outputs = [
        {
            "file": name,
            "role": "layers" if name.endswith(".gpkg") else "report",
            "bytes": len(data),
            "sha256": _sha(data),
        }
        for name, data in sorted(written.items())
    ]
    index = {"project": "Test Area", "package": kind, "outputs": outputs}
    written[f"{stem}_Index.json"] = json.dumps(index).encode()
    return {f"scientific/package/{name}": data for name, data in written.items()}


def _deliverables(tmp_path: Path, runs: list[tuple[Path, str]]) -> Path:
    path = tmp_path / "deliverables" / "test_area.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    listed = [{"run_id": run.name, "what": what, "run": run.as_posix()} for run, what in runs]
    path.write_text(
        json.dumps({"licence": "Test Area", "updated": "2026-11-17", "deliverables": listed}),
        encoding="utf-8",
    )
    return path


@pytest.fixture
def licence_runs(project, monkeypatch, tmp_path):
    """A licence's deliverables: a package with a per-area PDF listed before the package's own,
    a run with neither PDF nor project, and the licence project, listed last."""

    package = _run(
        project,
        monkeypatch,
        _package_files(PACKAGE, {"Test_Area_IP_South.pdf": SOUTH, f"{PACKAGE}.pdf": MAIN}),
    )
    plain = _run(project, monkeypatch, {"scientific/model.csv": b"x\n1\n"})
    licence = _run(
        project,
        monkeypatch,
        {f"scientific/project/{name}": data for name, data in PROJECT_FILES.items()},
    )
    path = _deliverables(
        tmp_path,
        [(package, "IP package <2.5-D>"), (plain, "A model"), (licence, "Unified licence project")],
    )
    return path, package, plain, licence


def test_a_licences_documents_are_its_project_zip_then_its_package_pdfs(licence_runs, tmp_path):
    path, package, plain, licence = licence_runs
    deliverables = load_deliverables(path)
    assert deliverables.licence == LICENCE and deliverables.updated == "2026-11-17"

    documents = sealed_documents(deliverables, tmp_path / "work")

    assert [(item.kind, item.group, item.file.name) for item in documents.documents] == [
        (PROJECT, PROJECT_GROUP, f"{licence.name}/Test_Area_Licence_QGIS_Project.zip"),
        (PDF, "IP", f"{package.name}/{PACKAGE}.pdf"),
        (PDF, "IP", f"{package.name}/Test_Area_IP_South.pdf"),
    ]
    assert documents.without == (plain.name,)
    project, main, south = documents.documents
    assert (main.title, main.what, main.run_id) == (
        "Test Area IP Package",
        "IP package <2.5-D>",
        package.name,
    )
    assert main.origin.endswith(f"/scientific/package/{PACKAGE}.pdf")
    assert (main.file.sha256, main.file.size_bytes) == (_sha(MAIN), len(MAIN))
    assert main.file.source.read_bytes() == MAIN and south.file.sha256 == _sha(SOUTH)
    assert project.title == "Test Area Licence QGIS project" and project.members == 4
    assert project.origin.endswith("/scientific/project")
    assert project.file.sha256 == _sha(project.file.source.read_bytes())

    # The zip holds the project's folder under one top folder, each file as sealed, in the
    # order of their paths with one fixed time, so the same run zips to the same bytes.
    with zipfile.ZipFile(project.file.source) as archive:
        entries = archive.infolist()
        assert [entry.filename for entry in entries] == [
            f"Test_Area_Licence/{name}" for name in sorted(PROJECT_FILES)
        ]
        assert {entry.date_time for entry in entries} == {ZIP_TIME}
        assert {entry.compress_type for entry in entries} == {zipfile.ZIP_DEFLATED}
        for name, data in PROJECT_FILES.items():
            assert archive.read(f"Test_Area_Licence/{name}") == data
    again = sealed_documents(deliverables, tmp_path / "again").documents[0]
    assert again.file.sha256 == project.file.sha256
    assert again.file.source.read_bytes() == project.file.source.read_bytes()


def test_a_deliverable_kept_only_as_an_input_offers_no_document(licence_runs, tmp_path):
    path, package, plain, licence = licence_runs
    document = json.loads(path.read_text(encoding="utf-8"))
    for entry in document["deliverables"]:
        if entry["run_id"] == package.name:
            entry["documents"] = False
    path.write_text(json.dumps(document), encoding="utf-8")

    documents = sealed_documents(load_deliverables(path), tmp_path / "work")

    # The package stays a deliverable (runs prune keeps it) but its PDFs are not offered.
    assert [item.kind for item in documents.documents] == [PROJECT]
    assert documents.without == (plain.name,)


def test_a_changed_pdf_or_project_file_is_refused(licence_runs, tmp_path):
    path, package, _plain, licence = licence_runs
    pdf = next((package / "phases").glob(f"*/scientific/package/{PACKAGE}.pdf"))
    pdf.write_bytes(b"%PDF-1.7 edited after the run\n")
    with pytest.raises(RuntimeError, match="changed"):
        sealed_documents(load_deliverables(path), tmp_path / "work")
    pdf.write_bytes(MAIN)

    hillshade = next((licence / "phases").glob("*/scientific/project/data/base/*.tif"))
    hillshade.write_bytes(b"another hillshade")
    with pytest.raises(RuntimeError, match="changed"):
        sealed_documents(load_deliverables(path), tmp_path / "work")
    # A file added beside the project is refused too: it is no longer the folder the run sealed.
    hillshade.write_bytes(PROJECT_FILES["data/base/Test_Area_Licence_Hillshade.tif"])
    (hillshade.parent / "stray.txt").write_text("not sealed", encoding="utf-8")
    with pytest.raises(RuntimeError, match="inventory changed"):
        sealed_documents(load_deliverables(path), tmp_path / "work")


def test_a_project_file_changed_while_zipping_is_refused(licence_runs, tmp_path):
    from mining_pipeline.engine.publication.site_documents import write_project_zip
    from mining_pipeline.engine.storage.run_manifest import load_run_manifest
    from mining_pipeline.engine.storage.run_storage import RunLayout

    _path, _package, _plain, licence = licence_runs
    manifest = load_run_manifest(RunLayout(licence.parent, licence.name))
    members = [
        item
        for phase in manifest.phases
        for item in phase.sealed_files
        if "/scientific/project/" in item.path
    ]
    folder = members[0].path.split("/scientific/")[0] + "/scientific/project"
    (licence / members[0].path).write_bytes(b"changed after the check")
    with pytest.raises(ValueError, match="differs from its run's seal"):
        write_project_zip(licence, folder, "Test_Area_Licence", members, tmp_path / "p.zip")


def test_a_deliverables_file_is_named_by_its_licence_or_given(tmp_path):
    folder = tmp_path / "deliverables"
    folder.mkdir()
    (folder / "nudengiin_khar.json").write_text('{"deliverables": []}', encoding="utf-8")
    assert deliverables_file("nudengiin-khar", folder) == folder / "nudengiin_khar.json"
    assert deliverables_file(str(folder / "nudengiin_khar.json")) == folder / "nudengiin_khar.json"
    with pytest.raises(ValueError, match="no deliverables file"):
        deliverables_file("nergui-undur", folder)
    with pytest.raises(ValueError, match="neither a deliverables file"):
        deliverables_file("Not A Path", folder)
    odd = folder / "Artsat (paused).json"
    odd.write_text('{"deliverables": []}', encoding="utf-8")
    with pytest.raises(ValueError, match="name one with --licence"):
        load_deliverables(odd)
    assert load_deliverables(odd, "artsat").licence == "artsat"
    twice = folder / "twice.json"
    entry = {"run_id": "r1", "run": (tmp_path / "r1").as_posix()}
    twice.write_text(json.dumps({"deliverables": [entry, entry]}), encoding="utf-8")
    with pytest.raises(ValueError, match="lists run r1 twice"):
        load_deliverables(twice, "artsat")
    missing = folder / "missing.json"
    missing.write_text(json.dumps({"deliverables": [entry]}), encoding="utf-8")
    with pytest.raises(ValueError, match="deliverable r1: no run at"):
        sealed_documents(load_deliverables(missing), tmp_path / "work")


def _shown_view(tmp_path: Path, server: FakeServer, target) -> str:
    view = _view(tmp_path, "scene-r1", names=NAMES)
    return publish(view, target, server, licence=LICENCE, now=_at(1))["release"]


def test_documents_publish_as_a_checked_release_the_manifest_lists(licence_runs, tmp_path):
    path, package, plain, licence = licence_runs
    workspace = tmp_path / "work"
    documents = sealed_documents(load_deliverables(path), workspace)
    server, target = FakeServer(), _target()
    view = _shown_view(tmp_path, server, target)

    report = publish_documents(documents, target, server, workspace, now=_at(2))

    release = "20261111T020000Z_documents"
    assert report["release"] == release and report["previous"] is None
    assert report["url"] == f"http://mining.example/documents/{LICENCE}/"
    assert report["runs_without_documents"] == [plain.name]
    assert server.documents.current == {LICENCE: release}
    held = server.documents.releases[LICENCE][release]
    project, main, south = documents.documents
    assert set(held) == {"index.html", project.file.name, main.file.name, south.file.name}
    assert held[main.file.name] == MAIN
    assert held[project.file.name] == project.file.source.read_bytes()
    record = server.documents.records[LICENCE][release]
    assert record["files"] == {name: _sha(data) for name, data in held.items()}
    assert record["deliverables_sha256"] == _sha(path.read_bytes())
    assert [item["file"] for item in record["documents"]] == [
        project.file.name,
        main.file.name,
        south.file.name,
    ]
    assert record["documents"][0]["members"] == 4
    assert record["documents"][1]["manifest_sha256"] == _sha(
        (package / "run_manifest.json").read_bytes()
    )
    # The view is left as it was; the manifest lists the documents under the licence.
    assert server.current == {LICENCE: view}
    listed = _front(server).manifest["licences"][0]
    assert listed["release"] == view and listed["names"] == NAMES
    assert listed["documents"] == {
        "path": f"/documents/{LICENCE}/",
        "release": release,
        "published_at": "2026-11-11T02:00:00+00:00",
        "files": [
            {
                "kind": item.kind,
                "group": item.group,
                "title": item.title,
                "what": item.what,
                "run_id": item.run_id,
                "file": item.file.name,
                "url": f"/documents/{LICENCE}/{item.file.name}",
                "bytes": item.file.size_bytes,
                "sha256": item.file.sha256,
            }
            for item in documents.documents
        ],
    }
    # A later view keeps the documents in the manifest, which is written whole each time.
    publish(_view(tmp_path, "scene-r2", names=NAMES), target, server, licence=LICENCE, now=_at(3))
    assert _front(server).manifest["licences"][0]["documents"]["release"] == release
    report = status(target, server, LICENCE)["licences"][LICENCE]["documents"]
    assert report == {
        "url": f"http://mining.example/documents/{LICENCE}/",
        "shown": release,
        "published_at": "2026-11-11T02:00:00+00:00",
        "files": 3,
        "bytes": documents.size_bytes,
        "runs": [licence.name, package.name],
        "releases": [release],
    }


def test_a_documents_upload_that_differs_from_the_seal_switches_nothing(licence_runs, tmp_path):
    path, package, _plain, _licence = licence_runs
    workspace = tmp_path / "work"
    documents = sealed_documents(load_deliverables(path), workspace)
    server, target = FakeServer(), _target()
    _shown_view(tmp_path, server, target)
    first = publish_documents(documents, target, server, workspace, now=_at(2))["release"]
    shown = _front(server)
    server.corrupt = f"{package.name}/{PACKAGE}.pdf"
    with pytest.raises(SiteError, match=rf"does not match the run's seal.*{PACKAGE}\.pdf"):
        publish_documents(documents, target, server, workspace, now=_at(3))
    assert server.documents.current[LICENCE] == first and server.front is shown
    assert server.documents.partial[LICENCE] == {}
    assert server.calls[-1] == f"discard documents {LICENCE} 20261111T030000Z_documents"


def test_documents_releases_are_kept_and_rolled_back_apart_from_the_view(licence_runs, tmp_path):
    path, _package, _plain, _licence = licence_runs
    workspace = tmp_path / "work"
    documents = sealed_documents(load_deliverables(path), workspace)
    server, target = FakeServer(), _target(keep=2)
    view = _shown_view(tmp_path, server, target)
    names = [
        publish_documents(documents, target, server, workspace, now=_at(hour))["release"]
        for hour in (2, 3, 4)
    ]
    assert sorted(server.documents.releases[LICENCE]) == names[-2:]
    assert sorted(server.documents.records[LICENCE]) == names[-2:]

    back = rollback(target, server, shelf=DOCUMENTS)
    assert (back["shown"], back["previous"]) == (names[-2], names[-1])
    assert back["url"] == f"http://mining.example/documents/{LICENCE}/"
    assert server.documents.current[LICENCE] == names[-2] and server.current[LICENCE] == view
    assert _front(server).manifest["licences"][0]["documents"]["release"] == names[-2]
    with pytest.raises(SiteError, match="older than the one shown"):
        rollback(target, server, LICENCE, shelf=DOCUMENTS)
    # The view's own shelf holds one release, so it has nothing to roll back to.
    with pytest.raises(SiteError, match="older than the one shown"):
        rollback(target, server, LICENCE)


def test_documents_need_the_licences_view_and_a_document(licence_runs, tmp_path):
    path, _package, plain, _licence = licence_runs
    workspace = tmp_path / "work"
    documents = sealed_documents(load_deliverables(path), workspace)
    server, target = FakeServer(), _target()
    with pytest.raises(SiteError, match="publish its view first"):
        publish_documents(documents, target, server, workspace, now=_at(2))

    _shown_view(tmp_path, server, target)
    calls = list(server.calls)
    report = publish_documents(documents, target, server, workspace, now=_at(2), dry_run=True)
    assert report["dry_run"] is True and len(report["documents"]) == 3
    assert server.calls == calls and server.documents.current == {}

    # A licence whose deliverables hold no PDF and no project has nothing to publish.
    bare = _deliverables(tmp_path / "bare", [(plain, "A model")])
    nothing = sealed_documents(load_deliverables(bare), workspace)
    assert nothing.documents == () and nothing.without == (plain.name,)
    with pytest.raises(SiteError, match="nothing to publish"):
        publish_documents(nothing, target, server, workspace, now=_at(2), dry_run=True)
    assert server.calls == calls


def _headings(page: str) -> list[str]:
    """The heading of each group of the documents page's table, in order."""

    return re.findall(r'<tbody>\n<tr><th colspan="4" scope="rowgroup">(.*?)</th></tr>', page)


def test_the_tabs_and_the_licence_projects_groups_come_from_one_table():
    assert GROUPS == (
        PROJECT_GROUP,
        "Magnetics",
        "IP",
        "Geology",
        "Geochemistry",
        "Remote sensing",
        "Targeting",
        "Drilling",
        "Trenching",
        OTHER,
    )
    assert set(MONGOLIAN) == set(GROUPS)
    assert MONGOLIAN["Trenching"] == "Суваг"
    # Trench packages have their own tab; the licence project files them with the drilling.
    assert PACKAGE_CATEGORIES["trench design"] == PACKAGE_CATEGORIES["drill design"] == "Drilling"
    kinds = [kind for subject in SUBJECTS for kind in subject.kinds]
    assert len(kinds) == len(set(kinds)) == len(PACKAGE_CATEGORIES)
    assert {subject.category for subject in SUBJECTS} <= set(CATEGORIES)
    # The site keeps magnetics and IP apart; the licence project files both under Geophysics.
    assert {PACKAGE_CATEGORIES[kind] for kind in ("magnetics", "ip", "ip-3d")} == {"Geophysics"}


def test_each_pdf_is_filed_under_its_packages_subject(project, monkeypatch, tmp_path):
    """Whatever order the deliverables list their runs in, the documents come in the order of
    their groups: the licence project, then each package's subject, and a package of a kind no
    subject holds under Other, last. The page heads each group in both languages."""

    def package(stem: str, kind: str) -> Path:
        pdf = {f"{stem}.pdf": f"%PDF-1.7 {stem}\n".encode()}
        return _run(project, monkeypatch, _package_files(stem, pdf, kind))

    odd = package("Test_Area_Radiometrics", "radiometrics")
    trench = package("Test_Area_Trench_Package", "trench design")
    drill = package("Test_Area_Drill_Design", "drill design")
    ip_3d = package("Test_Area_IP_3D", "ip-3d")
    magnetics = package("Test_Area_Magnetics", "magnetics")
    satellite = package("Test_Area_Satellite", "satellite")
    licence = _run(
        project,
        monkeypatch,
        {f"scientific/project/{name}": data for name, data in PROJECT_FILES.items()},
    )
    listed = [odd, trench, drill, ip_3d, magnetics, satellite, licence]
    path = _deliverables(tmp_path, [(run, run.name) for run in listed])

    documents = sealed_documents(load_deliverables(path), tmp_path / "work").documents

    # A trench package has a tab of its own after the drill packages'.
    expected = [
        (licence, PROJECT_GROUP),
        (magnetics, "Magnetics"),
        (ip_3d, "IP"),
        (satellite, "Remote sensing"),
        (drill, "Drilling"),
        (trench, "Trenching"),
        (odd, OTHER),
    ]
    assert [(item.run_id, item.group) for item in documents] == [
        (run.name, group) for run, group in expected
    ]
    page = documents_page(LICENCE, NAMES, documents, _at(2))
    assert _headings(page) == [
        f'{html.escape(group)} <span lang="mn">· {html.escape(MONGOLIAN[group])}</span>'
        for _run_folder, group in expected
    ]
    assert 'Other <span lang="mn">· Бусад</span>' in page


def test_the_documents_page_lists_every_file_in_english_and_mongolian(licence_runs, tmp_path):
    path, package, _plain, licence = licence_runs
    documents = sealed_documents(load_deliverables(path), tmp_path / "work").documents
    page = documents_page(LICENCE, NAMES, documents, _at(2))

    assert "<title>Test Area: documents</title>" in page
    assert '<p class="mn" lang="mn">Туршилтын талбай: баримт бичиг</p>' in page
    assert 'Published 2026-11-11 02:00 UTC <span lang="mn">· Нийтэлсэн 2026-11-11' in page
    assert f'<a href="/{LICENCE}/">3-D view <span lang="mn">· 3D харагдац</span></a>' in page
    for english, mongolian in (("Document", "Баримт бичиг"), ("Size", "Хэмжээ")):
        assert f'<th>{english} <span lang="mn">· {mongolian}</span></th>' in page
    # The project first, named in both languages, then the package's PDFs, each group with a
    # heading row of its own.
    assert page.count("<tbody>") == 2
    rows = [row for group in page.split("<tbody>")[1:] for row in group.split("</tr>")[1:-1]]
    assert len(rows) == 3
    assert _headings(page) == [
        'QGIS project <span lang="mn">· QGIS төсөл</span>',
        'IP <span lang="mn">· Өдөөгдсөн туйлшрал (ӨТ)</span>',
    ]
    project, main, south = documents
    assert f'<a href="{project.file.name}" download>QGIS project' in rows[0]
    assert "QGIS төсөл" in rows[0] and "4 files; unzip and open the .qgz" in rows[0]
    # A PDF opens in the browser to be read; only the project is a download.
    opens = 'target="_blank" rel="noopener"'
    assert f'<a href="{main.file.name}" {opens}>Test Area IP Package</a>' in rows[1]
    assert "IP package &lt;2.5-D&gt;" in rows[1]
    assert f"<td>{package.name}</td><td><code>{_sha(MAIN)}</code></td>" in rows[1]
    assert f'title="{len(SOUTH):,} B">1 kB</td>' in rows[2]
    assert licence.name in rows[0]
    assert (size_text(96_412_345), size_text(2_430_075), size_text(512_300)) == (
        "96.4 MB",
        "2.4 MB",
        "512 kB",
    )


def test_documents_of_a_set_on_two_runs_of_one_step_are_not_published(
    licence_runs, monkeypatch, tmp_path
):
    """REL-07: the documents of a current set standing on two runs of one design step are
    refused; an entry marked historical leaves the set and offers no document."""

    path, package, plain, licence = licence_runs
    monkeypatch.setattr(release_set, "RELEASE_OPERATIONS", frozenset({LITERAL_WORKFLOW}))
    server = FakeServer()
    monkeypatch.setattr(web_site, "SshServer", lambda target: server)
    runner = CliRunner()
    site = ["--servers", str(_inventory(tmp_path))]
    _shown_view(tmp_path, server, _target())

    refused = runner.invoke(app, ["site", "documents", str(path), *site, "--dry-run"])

    assert refused.exit_code == 2
    assert "different runs of one design step" in refused.output
    assert f"{package.name} (bound by {package.name})" in refused.output
    document = json.loads(path.read_text(encoding="utf-8"))
    for entry in document["deliverables"][:2]:
        entry["historical"] = "kept to compare"
    path.write_text(json.dumps(document), encoding="utf-8")
    result = runner.invoke(app, ["site", "documents", str(path), *site])
    assert result.exit_code == 0, result.output
    published = json.loads(result.stdout)
    assert {item["file"].split("/")[0] for item in published["documents"]} == {licence.name}
    assert published["runs_historical"] == [package.name, plain.name]
    assert published["runs_without_documents"] == []


def test_the_site_command_publishes_rolls_back_and_reports_documents(
    licence_runs, monkeypatch, tmp_path
):
    path, _package, _plain, _licence = licence_runs
    server = FakeServer()
    monkeypatch.setattr(web_site, "SshServer", lambda target: server)
    runner = CliRunner()
    site = ["--servers", str(_inventory(tmp_path))]

    refused = runner.invoke(app, ["site", "documents", str(path), *site])
    assert refused.exit_code == 2 and "publish its view first" in refused.output
    _shown_view(tmp_path, server, _target())
    dry = runner.invoke(app, ["site", "documents", str(path), *site, "--dry-run"])
    assert dry.exit_code == 0, dry.output
    assert json.loads(dry.stdout)["dry_run"] is True and server.documents.current == {}

    earlier = "20261101T000000Z_documents"
    server.documents.releases[LICENCE] = {earlier: {"index.html": b"earlier"}}
    server.documents.records[LICENCE] = {earlier: {"release": earlier, "documents": []}}
    server.documents.current[LICENCE] = earlier
    result = runner.invoke(app, ["site", "documents", str(path), *site])
    assert result.exit_code == 0, result.output
    published = json.loads(result.stdout)
    assert published["previous"] == earlier
    shown = json.loads(runner.invoke(app, ["site", "status", *site]).stdout)
    documents = shown["licences"][LICENCE]["documents"]
    assert documents["shown"] == published["release"] and documents["files"] == 3
    assert documents["releases"] == [earlier, published["release"]]

    back = runner.invoke(app, ["site", "rollback", "--documents", *site])
    assert back.exit_code == 0, back.output
    assert server.documents.current[LICENCE] == earlier


def test_a_description_written_for_an_earlier_run_says_so_on_the_site(tmp_path):
    """REL-03: an entry an update moved to a later run keeps words written for the earlier one;
    the documents page and manifest say which run they were written for, until the words are
    written again for the run the entry names."""

    path = tmp_path / "test_licence.json"
    entries = [
        {"run_id": "hyp-72-r1", "what": "Catalogue 1.4.0: 21 bodies", "run": "a",
         "what_written_for": "hyp-21-r1"},
        {"run_id": "hyp-80-r1", "what": "Catalogue 1.6.0: 80 bodies", "run": "b",
         "what_written_for": "hyp-80-r1"},
        {"run_id": "hyp-90-r1", "what": "Catalogue 1.6.0: 90 bodies", "run": "c"},
    ]  # fmt: skip
    path.write_text(json.dumps({"licence": "Test", "deliverables": entries}), encoding="utf-8")
    moved, current, plain = load_deliverables(path, "test-licence").entries
    assert moved.described == (
        "Written for run hyp-21-r1, not yet for this run: Catalogue 1.4.0: 21 bodies"
    )
    assert current.described == "Catalogue 1.6.0: 80 bodies"
    assert plain.described == "Catalogue 1.6.0: 90 bodies"
