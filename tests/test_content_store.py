"""Sealed runs holding equal bytes share one stored copy, and each still checks as its own (PER-02).

A shared copy reused where its bytes no longer match is the worse failure: every run holding it
must then fail its seal check, and no new run may be linked to it.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import threading
from pathlib import Path

import numpy as np
import pytest

from mining_pipeline.core.datasets import paths
from mining_pipeline.core.datasets.directory_transaction import install_directory
from mining_pipeline.core.datasets.run_artifacts import is_publishable_relative, sha256_file
from mining_pipeline.engine.storage.content_store import (
    LEDGER_NAME,
    STORE_ENV,
    ContentStore,
)
from mining_pipeline.engine.storage.run_storage import (
    RunLayout,
    check_sealed_artifacts,
    seal_and_finalize_phase,
)

PHASE = "11"


def _arrays(seed: int = 0) -> bytes:
    return np.random.default_rng(seed).standard_normal(20_000).tobytes()


def _deliver(runs, run_id, files, store):
    """A run sealing one phase that holds ``files`` (name to bytes)."""

    layout = RunLayout(runs, run_id)
    layout.initialize()
    stage = layout.staging_phase(PHASE)
    stage.mkdir()
    for name, payload in files.items():
        (stage / name).write_bytes(payload)
    outputs = [stage / name for name in files if is_publishable_relative(Path(name))]
    _final, _artifacts, sealed = seal_and_finalize_phase(layout, PHASE, outputs, store=store)
    return layout, sealed


def _file(layout, name):
    return layout.sealed_phase(PHASE) / name


def _bytes_held(*folders) -> int:
    """Bytes of the distinct files under ``folders``: what they take on the volume."""

    seen = {}
    for folder in folders:
        for item in paths.iter_file_paths(folder):
            status = item.stat()
            seen[(status.st_dev, status.st_ino)] = status.st_size
    return sum(seen.values())


@pytest.fixture
def store(tmp_path):
    return ContentStore(tmp_path / "store", minimum_bytes=1024)


def test_the_store_is_off_unless_it_is_named(tmp_path, monkeypatch):
    monkeypatch.delenv(STORE_ENV, raising=False)
    assert ContentStore.configured() is None
    files = {"model.npy": _arrays(), "table.csv": b"a,b\n1,2\n"}
    first, _ = _deliver(tmp_path / "runs", "run-a", files, None)
    second, _ = _deliver(tmp_path / "runs", "run-b", files, None)
    assert not os.path.samefile(_file(first, "model.npy"), _file(second, "model.npy"))
    assert _file(second, "model.npy").stat().st_nlink == 1
    monkeypatch.setenv(STORE_ENV, str(tmp_path / "store"))
    assert ContentStore.configured() == ContentStore(tmp_path / "store")


def test_two_deliveries_of_equal_arrays_hold_one_copy_and_each_checks_as_sealed(store, tmp_path):
    files = {"model.npy": _arrays(), "small.json": b"{}", "table.csv": b"a,b\n1,2\n"}
    runs = tmp_path / "runs"
    first, first_sealed = _deliver(runs, "run-a", files, store)
    assert store.record()["stored"] == [f"phases/{PHASE}/model.npy"]
    second_store = ContentStore(store.root, minimum_bytes=store.minimum_bytes)
    second, second_sealed = _deliver(runs, "run-b", files, second_store)

    assert os.path.samefile(_file(first, "model.npy"), _file(second, "model.npy"))
    assert os.path.samefile(
        _file(first, "model.npy"), store.blob(sha256_file(_file(first, "model.npy")))
    )
    assert not os.path.samefile(_file(first, "small.json"), _file(second, "small.json"))
    # The run's record of a shared file is the record of the bytes it wrote, as for any other.
    assert first_sealed == second_sealed
    for layout, sealed in ((first, first_sealed), (second, second_sealed)):
        assert check_sealed_artifacts(layout, sealed).complete
    assert second_store.counts == {"linked": 1, "declined": 2}
    assert second_store.record() == {
        "store": str(store.root),
        "linked": [f"phases/{PHASE}/model.npy"],
        "stored": [],
    }
    ledger = [json.loads(line) for line in (store.root / LEDGER_NAME).read_text().splitlines()]
    assert [(entry["event"], entry["run"]) for entry in ledger] == [
        ("stored", "run-a"),
        ("linked", "run-b"),
    ]
    unshared = len(files["small.json"]) + len(files["table.csv"])
    assert _bytes_held(runs, store.root / "blobs") == _bytes_held(runs / "run-a") + unshared


def test_a_shared_copy_cannot_be_written_through_a_run(store, tmp_path):
    layout, _sealed = _deliver(tmp_path / "runs", "run-a", {"model.npy": _arrays()}, store)
    shared = _file(layout, "model.npy")
    with pytest.raises(PermissionError):
        shared.open("r+b")
    assert not shared.stat().st_mode & stat.S_IWRITE


def test_a_replaced_output_is_a_new_copy_and_the_older_runs_keep_their_bytes(store, tmp_path):
    runs = tmp_path / "runs"
    first, first_sealed = _deliver(runs, "run-a", {"model.npy": _arrays(0)}, store)
    second, second_sealed = _deliver(runs, "run-b", {"model.npy": _arrays(0)}, store)
    third, third_sealed = _deliver(runs, "run-c", {"model.npy": _arrays(1)}, store)
    assert not os.path.samefile(_file(first, "model.npy"), _file(third, "model.npy"))
    assert len(list((store.root / "blobs").glob("*/*"))) == 2
    for layout, sealed in ((first, first_sealed), (second, second_sealed), (third, third_sealed)):
        assert check_sealed_artifacts(layout, sealed).complete


def test_a_corrupted_copy_fails_every_run_holding_it_and_is_never_linked_again(store, tmp_path):
    runs = tmp_path / "runs"
    first, first_sealed = _deliver(runs, "run-a", {"model.npy": _arrays()}, store)
    second, second_sealed = _deliver(runs, "run-b", {"model.npy": _arrays()}, store)
    blob = store.blob(first_sealed[0].sha256)
    os.chmod(blob, stat.S_IWRITE)
    with blob.open("r+b") as stream:
        stream.write(b"\x00" * 8)

    for layout, sealed in ((first, first_sealed), (second, second_sealed)):
        check = check_sealed_artifacts(layout, sealed)
        assert check.changed == (f"phases/{PHASE}/model.npy",)
    third, third_sealed = _deliver(runs, "run-c", {"model.npy": _arrays()}, store)
    assert check_sealed_artifacts(third, third_sealed).complete
    assert not os.path.samefile(_file(third, "model.npy"), _file(first, "model.npy"))
    assert store.counts["corrupt"] == 1
    assert len(list((store.root / "corrupt").iterdir())) == 1
    assert store.verify() == []


def test_verify_moves_aside_a_copy_whose_bytes_no_longer_match(store, tmp_path):
    layout, sealed = _deliver(tmp_path / "runs", "run-a", {"model.npy": _arrays()}, store)
    blob = store.blob(sealed[0].sha256)
    os.chmod(blob, stat.S_IWRITE)
    with blob.open("r+b") as stream:
        stream.write(b"\x01")
    assert store.verify() == [blob.name]
    assert not blob.exists()


def test_deleting_one_run_leaves_the_others_copy_whole_and_read_only(store, tmp_path):
    runs = tmp_path / "runs"
    first, _ = _deliver(runs, "run-a", {"model.npy": _arrays()}, store)
    second, second_sealed = _deliver(runs, "run-b", {"model.npy": _arrays()}, store)
    assert _file(second, "model.npy").stat().st_nlink == 3
    paths.remove_tree(first.run_dir)
    kept = _file(second, "model.npy")
    assert kept.stat().st_nlink == 2
    assert not kept.stat().st_mode & stat.S_IWRITE
    assert check_sealed_artifacts(second, second_sealed).complete


def test_a_delivery_holding_a_shared_file_can_be_replaced(store, tmp_path):
    layout, _sealed = _deliver(tmp_path / "runs", "run-a", {"model.npy": _arrays()}, store)
    destination = tmp_path / "delivery"
    for generation in range(2):
        staging = tmp_path / f"staging-{generation}"
        staging.mkdir()
        os.link(_file(layout, "model.npy"), staging / "model.npy")
        install_directory(staging, destination, verify=lambda _folder: None)
    assert not _file(layout, "model.npy").stat().st_mode & stat.S_IWRITE
    assert [item.name for item in tmp_path.iterdir() if item.name.startswith(".tx-")] == []


def test_a_run_copied_elsewhere_takes_whole_files_and_checks_as_sealed(store, tmp_path):
    layout, sealed = _deliver(tmp_path / "runs", "run-a", {"model.npy": _arrays()}, store)
    copy = tmp_path / "elsewhere" / layout.run_id
    shutil.copytree(layout.run_dir, copy)
    assert check_sealed_artifacts(RunLayout(copy.parent, layout.run_id), sealed).complete
    copied = copy / "phases" / PHASE / "model.npy"
    assert copied.stat().st_nlink == 1
    assert not os.path.samefile(copied, _file(layout, "model.npy"))


def test_concurrent_runs_sealing_equal_bytes_store_one_copy(tmp_path):
    payload = _arrays()
    sources = []
    for number in range(4):
        source = tmp_path / f"stage-{number}" / "model.npy"
        source.parent.mkdir()
        source.write_bytes(payload)
        sources.append(source)
    digest = sha256_file(sources[0])
    stores = [ContentStore(tmp_path / "store", minimum_bytes=1024) for _ in sources]
    start = threading.Barrier(len(sources))
    outcomes: list[str] = []

    def place(store, source):
        start.wait()
        outcomes.append(store.place(source, digest, len(payload), run=source.parent.name))

    threads = [
        threading.Thread(target=place, args=pair) for pair in zip(stores, sources, strict=True)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == ["linked", "linked", "linked", "stored"]
    assert len(list((tmp_path / "store" / "blobs").glob("*/*"))) == 1
    assert all(os.path.samefile(source, sources[0]) for source in sources)
    assert stores[0].blob(digest).stat().st_nlink == 5


def test_a_writer_cut_off_mid_store_leaves_nothing_a_run_can_be_linked_to(store, tmp_path):
    source = tmp_path / "stage" / "model.npy"
    source.parent.mkdir()
    source.write_bytes(_arrays())
    digest = sha256_file(source)
    unfinished = store.root / "incoming" / f"{digest}.cutoff"
    unfinished.parent.mkdir(parents=True)
    os.link(source, unfinished)
    assert not store.blob(digest).exists()
    store.trim()
    assert not unfinished.exists()
    assert store.place(source, digest, source.stat().st_size) == "stored"


def test_files_too_small_or_writable_in_place_are_not_shared(store, tmp_path):
    for name, payload in {
        "small.npy": b"x" * 100,
        "layers.gpkg": _arrays(),
        "project.qgz": _arrays(),
    }.items():
        source = tmp_path / name
        source.write_bytes(payload)
        assert store.place(source, sha256_file(source), len(payload)) == "declined"
        assert source.stat().st_mode & stat.S_IWRITE
    assert not (store.root / "blobs").exists()


def test_past_its_limit_the_store_drops_only_copies_no_run_holds(tmp_path):
    store = ContentStore(tmp_path / "store", minimum_bytes=1024, limit_bytes=0)
    runs = tmp_path / "runs"
    held, held_sealed = _deliver(runs, "run-a", {"model.npy": _arrays(0)}, store)
    gone, _ = _deliver(runs, "run-b", {"model.npy": _arrays(1)}, store)
    assert store.held_bytes() == 0
    paths.remove_tree(gone.run_dir)
    assert store.held_bytes() == len(_arrays(1))
    assert len(store.trim()) == 1
    assert store.counts["dropped"] == 1
    assert len(list((store.root / "blobs").glob("*/*"))) == 1
    assert check_sealed_artifacts(held, held_sealed).complete


def test_removing_one_name_of_a_read_only_file_keeps_it_read_only_under_the_others(tmp_path):
    first = tmp_path / "first"
    first.write_bytes(b"sealed")
    os.link(first, tmp_path / "second")
    os.chmod(first, stat.S_IREAD)
    paths.unlink_one_name(tmp_path / "second")
    assert not (tmp_path / "second").exists()
    assert first.read_bytes() == b"sealed"
    assert first.stat().st_nlink == 1
    assert not first.stat().st_mode & stat.S_IWRITE


def test_a_run_sealed_with_the_store_records_what_it_shares_and_verifies(
    project, monkeypatch, tmp_path
):
    import mining_pipeline.pipeline as pipeline
    from mining_pipeline.engine.run_context import PhaseResult
    from mining_pipeline.engine.storage.run_manifest import load_run_manifest
    from tests.helpers.runs import LITERAL_WORKFLOW, literal_operation

    config, register, work = project
    table = "quantity,unit\n" + "1.5,m\n" * 200_000

    def run(operation, ctx):
        output = ctx.phase_dir(operation.id) / "large.csv"
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(table, encoding="utf-8")
        return PhaseResult(operation.id, outputs=[output])

    spec = literal_operation(monkeypatch, work, run)
    monkeypatch.setenv(STORE_ENV, str(config.runs_root.parent / "store"))
    first, second = (
        pipeline.run_pipeline(config, register, workflow=LITERAL_WORKFLOW, spec=spec)
        for _ in range(2)
    )
    files = {}
    for manifest, shared in ((first, "stored"), (second, "linked")):
        layout = RunLayout(config.runs_root, manifest.run_id)
        recorded = json.loads(layout.manifest_path.read_text(encoding="utf-8"))
        (phase,) = recorded["phases"]
        record = phase["facts"]["content_store"]
        large = f"phases/{phase['phase_id']}/large.csv"
        assert record[shared] == [large] and record["store"] == str(
            config.runs_root.parent / "store"
        )
        load_run_manifest(layout)
        files[shared] = layout.run_dir / large
    assert os.path.samefile(files["stored"], files["linked"])


def test_a_file_the_store_cannot_take_is_sealed_as_the_run_wrote_it(store, tmp_path, monkeypatch):
    # A store on another volume, say, where a hard link cannot be made.
    def refuse(*_args, **_kwargs):
        raise OSError("not the same device")

    monkeypatch.setattr(os, "link", refuse)
    layout, sealed = _deliver(tmp_path / "runs", "run-a", {"model.npy": _arrays()}, store)
    kept = _file(layout, "model.npy")
    assert kept.stat().st_nlink == 1 and kept.stat().st_mode & stat.S_IWRITE
    assert check_sealed_artifacts(layout, sealed).complete
    assert store.counts == {"declined": 1} and store.placed == {}
    assert not list((store.root / "blobs").glob("*/*"))


def test_a_copy_the_store_cannot_put_in_place_leaves_the_runs_file_writable(
    store, tmp_path, monkeypatch
):
    source = tmp_path / "stage" / "model.npy"
    source.parent.mkdir()
    source.write_bytes(_arrays())
    replace = os.replace

    def refuse(one, other):
        if store.root in Path(other).parents:
            raise OSError("the store's folder is not writable")
        return replace(one, other)

    monkeypatch.setattr(os, "replace", refuse)
    assert store.place(source, sha256_file(source), source.stat().st_size) == "declined"
    assert source.stat().st_nlink == 1 and source.stat().st_mode & stat.S_IWRITE
    assert not list((store.root / "incoming").iterdir())
