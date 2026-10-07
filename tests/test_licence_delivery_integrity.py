"""Public delivery failures must retain provenance and the previous generation."""

from __future__ import annotations

import hashlib
import json
from contextlib import suppress
from pathlib import Path

import pytest
from docx import Document

from mining_pipeline.products import licence_view


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _inventory(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def _build(source: Path, destination: Path):
    return licence_view.build_licence_view(
        licence_name="Observed Licence",
        project_code="EX-001",
        areas=(licence_view.AreaContribution("area", "Observed Area", delivered=source),),
        output_dir=destination,
        generated_at="2026-10-07",
    )


@pytest.fixture
def source(tmp_path):
    directory = tmp_path / "source"
    directory.mkdir()
    (directory / "kept.csv").write_bytes(b"sample_id,Cu_ppm\nS01,10\n")
    (directory / "restricted.txt").write_bytes(b"original observation, unmodified\n")
    return directory


def _deny_named_copy(monkeypatch):
    original = licence_view.shutil.copy2

    def copy(source, destination, *args, **kwargs):
        if Path(source).name == "restricted.txt":
            raise PermissionError(13, "fixture denies this source", str(source))
        return original(source, destination, *args, **kwargs)

    monkeypatch.setattr(licence_view.shutil, "copy2", copy)


def test_copy_failure_report_never_invents_secondary_delivery(source, tmp_path, monkeypatch):
    _deny_named_copy(monkeypatch)
    destination = tmp_path / "delivery"
    try:
        view = _build(source, destination)
    except (RuntimeError, ValueError) as failure:
        assert isinstance(failure, licence_view.LicenceDeliveryError)
        payload = json.loads(failure.failure_manifest.read_text(encoding="utf-8"))
        failed = next(row for row in payload["source_files"] if row["status"] == "copy_failed")
        assert failed["source"] == str((source / "restricted.txt").resolve())
        assert failed["error_type"] == "PermissionError"
        assert "fixture denies this source" in failed["error_reason"]
        assert failed["source_sha256"] == _digest(source / "restricted.txt")
        assert failed["copied_sha256"] is None
        assert payload["publication_status"] == "not_published"
        assert not destination.exists()
        assert failure.report is not None
        text = "\n".join(p.text for p in Document(str(failure.report)).paragraphs)
    else:
        text = "\n".join(p.text for p in Document(view.report).paragraphs)
    assert "placed separately" not in text
    assert "platform path limit" not in text
    assert "PermissionError" in text and "restricted.txt" in text


def test_copy_failure_preserves_literal_prior_package(source, tmp_path, monkeypatch):
    destination = tmp_path / "delivery"
    first = _build(source, destination)
    (first.root / "literal-prior.bin").write_bytes(b"prior validated bytes\x00\x01\xff")
    previous = _inventory(destination)
    original_sources = _inventory(source)
    _deny_named_copy(monkeypatch)
    with suppress(RuntimeError, OSError, ValueError):
        _build(source, destination)
    assert _inventory(destination) == previous
    assert _inventory(source) == original_sources


def test_report_failure_preserves_literal_prior_package(source, tmp_path, monkeypatch):
    destination = tmp_path / "delivery"
    first = _build(source, destination)
    (first.root / "literal-prior.bin").write_bytes(b"prior report generation\x00\xff")
    previous = _inventory(destination)

    def fail_report(*args, **kwargs):
        raise OSError(28, "fixture report disk full")

    monkeypatch.setattr(licence_view, "write_report", fail_report)
    with pytest.raises((RuntimeError, OSError, ValueError)):
        _build(source, destination)
    assert _inventory(destination) == previous


def test_traversal_failure_records_actual_error(source, tmp_path, monkeypatch):
    original_walk = licence_view.os.walk

    def walk(root, *, onerror=None, **kwargs):
        if Path(root) == source:
            assert onerror is not None
            onerror(PermissionError(13, "fixture traversal denied", str(source / "nested")))
        yield from original_walk(root, onerror=onerror, **kwargs)

    monkeypatch.setattr(licence_view.os, "walk", walk)
    destination = tmp_path / "delivery"
    with pytest.raises((RuntimeError, ValueError)) as caught:
        _build(source, destination)
    assert isinstance(caught.value, licence_view.LicenceDeliveryError)
    payload = json.loads(caught.value.failure_manifest.read_text(encoding="utf-8"))
    failed = next(row for row in payload["source_files"] if row["status"] == "traversal_failed")
    assert failed["source"] == str((source / "nested").resolve())
    assert failed["error_type"] == "PermissionError"
    assert "fixture traversal denied" in failed["error_reason"]
    assert failed["source_sha256"] is None and failed["copied_sha256"] is None
    assert not destination.exists()


@pytest.mark.parametrize("fault", ["source_changed", "corrupt_copy"])
def test_unverified_copy_is_never_published(source, tmp_path, monkeypatch, fault):
    original_copy = licence_view.shutil.copy2

    def copy(item, destination, *args, **kwargs):
        result = original_copy(item, destination, *args, **kwargs)
        if Path(item).name == "restricted.txt":
            if fault == "source_changed":
                Path(item).write_bytes(b"changed while copying\n")
            else:
                Path(destination).write_bytes(b"corrupt copy\n")
        return result

    monkeypatch.setattr(licence_view.shutil, "copy2", copy)
    destination = tmp_path / "delivery"
    with pytest.raises((RuntimeError, ValueError)):
        _build(source, destination)
    assert not destination.exists()


def test_successful_delivery_manifest_binds_actual_source_and_product_bytes(source, tmp_path):
    before = _inventory(source)
    view = _build(source, tmp_path / "delivery")
    payload = json.loads((view.root / "Delivery_Manifest.json").read_text(encoding="utf-8"))
    assert payload["status"] == "complete"
    assert view.uncarried == ()
    assert {Path(row["source"]).name for row in payload["source_files"]} == set(before)
    for row in payload["source_files"]:
        delivered = view.root / row["destination"]
        assert row["status"] == "copied_verified"
        assert row["source_sha256"] == row["copied_sha256"] == _digest(delivered)
        assert row["error_type"] is None and row["error_reason"] is None
        assert delivered.read_bytes() == before[Path(row["source"]).name]
    for relative, identity in payload["products"].items():
        assert _digest(view.root / relative) == identity
    assert _inventory(source) == before


def test_missing_declared_source_does_not_publish_complete_package(tmp_path):
    destination = tmp_path / "delivery"
    with pytest.raises((RuntimeError, ValueError)) as caught:
        _build(tmp_path / "absent-source", destination)
    assert isinstance(caught.value, licence_view.LicenceDeliveryError)
    payload = json.loads(caught.value.failure_manifest.read_text(encoding="utf-8"))
    assert payload["publication_status"] == "not_published"
    assert payload["source_files"][0]["status"] == "source_missing"
    assert not destination.exists()


def test_installed_generation_validation_failure_rolls_back_literal_prior_bytes(
    source, tmp_path, monkeypatch
):
    destination = tmp_path / "delivery"
    _build(source, destination)
    previous = _inventory(destination)
    (source / "kept.csv").write_bytes(b"sample_id,Cu_ppm\nS01,20\n")
    original_verify = licence_view._verify_delivery

    def verify(root):
        original_verify(root)
        if root == destination:
            raise ValueError("fixture rejects the installed generation")

    monkeypatch.setattr(licence_view, "_verify_delivery", verify)
    with pytest.raises(licence_view.LicenceDeliveryError) as caught:
        _build(source, destination)
    assert _inventory(destination) == previous
    payload = json.loads(caught.value.failure_manifest.read_text(encoding="utf-8"))
    assert payload["error_type"] == "ValueError"
    assert "rejects the installed generation" in payload["error_reason"]


def test_concurrent_destination_write_is_preserved_and_replacement_refused(
    source, tmp_path, monkeypatch
):
    destination = tmp_path / "delivery"
    _build(source, destination)
    previous = _inventory(destination)
    original_copy = licence_view.shutil.copy2

    def copy(item, target, *args, **kwargs):
        (destination / "another-writer.bin").write_bytes(b"concurrent observation\x00\xff")
        return original_copy(item, target, *args, **kwargs)

    monkeypatch.setattr(licence_view.shutil, "copy2", copy)
    with pytest.raises(licence_view.LicenceDeliveryError) as caught:
        _build(source, destination)
    assert _inventory(destination) == {
        **previous,
        "another-writer.bin": b"concurrent observation\x00\xff",
    }
    payload = json.loads(caught.value.failure_manifest.read_text(encoding="utf-8"))
    assert "changed while replacement was staged" in payload["error_reason"]


def test_missing_failure_report_does_not_discard_copy_failure_inventory(
    source, tmp_path, monkeypatch
):
    _deny_named_copy(monkeypatch)
    original_write = Path.write_bytes

    def write(path, data):
        if path.name.startswith(".delivery.failed-") and path.suffix == ".docx":
            raise PermissionError(13, "fixture denies failure report")
        return original_write(path, data)

    monkeypatch.setattr(Path, "write_bytes", write)
    destination = tmp_path / "delivery"
    with pytest.raises(licence_view.LicenceDeliveryError) as caught:
        _build(source, destination)
    payload = json.loads(caught.value.failure_manifest.read_text(encoding="utf-8"))
    assert payload["report"] is None
    assert payload["report_error_type"] == "PermissionError"
    assert "fixture denies failure report" in payload["report_error_reason"]
    assert any(row["error_type"] == "PermissionError" for row in payload["source_files"])
    assert not destination.exists()


def test_interrupted_recovery_records_unknown_publication_and_existing_journal(
    source, tmp_path, monkeypatch
):
    from mining_pipeline.core.datasets import directory_transaction

    destination = tmp_path / "delivery"
    _build(source, destination)
    previous = _inventory(destination)
    (source / "kept.csv").write_bytes(b"sample_id,Cu_ppm\nS01,30\n")
    original_verify = licence_view._verify_delivery

    def verify(root):
        original_verify(root)
        if root == destination:
            raise ValueError("fixture rejects installed generation")

    def recover(*args, **kwargs):
        raise PermissionError(13, "fixture blocks recovery of installed generation")

    monkeypatch.setattr(licence_view, "_verify_delivery", verify)
    monkeypatch.setattr(directory_transaction, "_recover", recover)
    with pytest.raises((RuntimeError, ValueError)) as caught:
        _build(source, destination)
    assert isinstance(caught.value, licence_view.LicenceDeliveryError)
    payload = json.loads(caught.value.failure_manifest.read_text(encoding="utf-8"))
    journal = next(tmp_path.glob(".tx-*.json"))
    transaction = json.loads(journal.read_text(encoding="utf-8"))
    assert _inventory(tmp_path / transaction["backup"]) == previous
    assert _inventory(destination) != previous
    assert payload["status"] == "recovery_required"
    assert payload["publication_status"] == "unknown"
    assert payload["transaction_journal"]["path"] == str(journal)
    assert payload["transaction_journal"]["sha256"] == _digest(journal)


@pytest.mark.parametrize("scope", ["area", "licence"])
def test_report_metrics_are_read_from_delivered_manifest_bytes(
    source, tmp_path, monkeypatch, scope
):
    name = "A" if scope == "area" else "zz"
    manifest = source / f"{name}_Magnetic_Campaign_Manifest_v01.json"
    manifest.write_text(json.dumps({"stage": "observed", "metrics": {"anomaly_picks": 7}}))
    original_copy = licence_view.shutil.copy2

    def copy(item, target, *args, **kwargs):
        result = original_copy(item, target, *args, **kwargs)
        if Path(item).name == "kept.csv":
            manifest.write_text(
                json.dumps({"stage": "observed", "metrics": {"anomaly_picks": 999}})
            )
        return result

    monkeypatch.setattr(licence_view.shutil, "copy2", copy)
    view = licence_view.build_licence_view(
        licence_name="Observed Licence",
        project_code="EX-001",
        areas=(
            licence_view.AreaContribution(
                "area", "Observed Area", magnetics=source if scope == "area" else None
            ),
        ),
        output_dir=tmp_path / "delivery",
        generated_at="2026-10-07",
        licence_magnetics=source if scope == "licence" else None,
    )
    delivered = next(view.root.rglob(manifest.name))
    expected = json.loads(delivered.read_text())["metrics"]["anomaly_picks"]
    text = "\n".join(p.text for p in Document(str(view.report)).paragraphs)
    assert f"{expected} anomaly pick(s)" in text
