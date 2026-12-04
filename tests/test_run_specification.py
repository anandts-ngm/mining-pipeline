"""A specification is a run's own by its values and the bytes of the files it names, not by how
it spells their paths."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mining_pipeline.core.datasets.fingerprints import sha256_bytes
from mining_pipeline.core.datasets.run_specification import run_specification

PRIORS = b'{"porphyry_mo": 0.2, "barren_lithology": 0.8}\n'


def _run(tmp_path: Path, spec: dict, read: dict[Path, bytes], base: Path) -> Path:
    """A sealed run's scientific folder made elsewhere: its native specification as it read it,
    the folder it resolved relative paths in, and the files it read with their SHA-256. None of
    the run's own paths exists on this machine."""

    run = tmp_path / "runs" / "drill-r1" / "phases" / "11" / "scientific"
    run.mkdir(parents=True)
    (run / "Operation_Native_Spec.json").write_text(json.dumps(spec), encoding="utf-8")
    (run / "Operation_Spec.json").write_text(
        json.dumps(
            {
                "native_source": {
                    "path": str(base / "targeting.json"),
                    "resolved_input_base": str(base),
                }
            }
        ),
        encoding="utf-8",
    )
    entries = [
        {
            "source_keys": ["native_source"],
            "configured_path": str(path),
            "status": "consumed",
            "sha256": sha256_bytes(content),
            "size_bytes": len(content),
        }
        for path, content in read.items()
    ]
    (run.parents[2] / "run_manifest.json").write_text(
        json.dumps({"input_snapshots": [{"phase_id": "11", "entries": entries}]}),
        encoding="utf-8",
    )
    return run


def _spec(priors: str, *, seed: int = 7) -> dict:
    return {
        "epsg": 32647,
        "seed": seed,
        "targets": {"deposit_types": {"hypotheses": priors, "hypotheses_run": "C:/runs/dh-r1"}},
    }


def _given(tmp_path: Path, spec: dict, priors: bytes = PRIORS) -> Path:
    laptop = tmp_path / "laptop" / "config"
    (laptop / "interpretation").mkdir(parents=True, exist_ok=True)
    (laptop / "interpretation" / "priors.json").write_bytes(priors)
    path = laptop / "drilling" / "targeting.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


def test_a_file_named_at_another_path_with_the_bytes_the_run_read_is_the_same_setting(tmp_path):
    workstation = tmp_path / "workstation" / "config"
    recorded = workstation / "interpretation" / "priors.json"
    run = _run(tmp_path, _spec(str(recorded)), {recorded: PRIORS}, workstation / "drilling")
    laptop = tmp_path / "laptop" / "config" / "interpretation" / "priors.json"
    given = _given(tmp_path, _spec(str(laptop)))

    spec = run_specification(given, run)

    # The specification is returned as given, so the file is opened where it lies here.
    assert spec["targets"]["deposit_types"]["hypotheses"] == str(laptop)


def test_a_relative_path_is_compared_as_the_run_resolved_it(tmp_path):
    workstation = tmp_path / "workstation" / "config"
    recorded = workstation / "interpretation" / "priors.json"
    run = _run(
        tmp_path,
        _spec("../interpretation/priors.json"),
        {recorded: PRIORS},
        workstation / "drilling",
    )
    laptop = tmp_path / "laptop" / "config" / "interpretation" / "priors.json"

    assert run_specification(_given(tmp_path, _spec(str(laptop))), run)


def test_a_different_value_is_refused_by_its_field_with_both_values(tmp_path):
    recorded = tmp_path / "workstation" / "priors.json"
    run = _run(tmp_path, _spec(str(recorded)), {recorded: PRIORS}, recorded.parent)
    laptop = tmp_path / "laptop" / "config" / "interpretation" / "priors.json"
    given = _given(tmp_path, _spec(str(laptop), seed=8))

    with pytest.raises(ValueError) as refused:
        run_specification(given, run)
    message = str(refused.value)
    assert "is not the specification run" in message
    assert "seed: 7 in the run's specification, 8 in this one" in message
    # The file it names elsewhere holds the run's bytes, so only the seed is told.
    assert "hypotheses" not in message


def test_a_file_with_other_bytes_is_refused_by_its_field_with_both_paths(tmp_path):
    recorded = tmp_path / "workstation" / "priors.json"
    run = _run(tmp_path, _spec(str(recorded)), {recorded: PRIORS}, recorded.parent)
    laptop = tmp_path / "laptop" / "config" / "interpretation" / "priors.json"
    given = _given(tmp_path, _spec(str(laptop)), priors=b'{"porphyry_mo": 0.3}\n')

    with pytest.raises(ValueError) as refused:
        run_specification(given, run)
    message = str(refused.value)
    assert f"targets.deposit_types.hypotheses: the run read {recorded}" in message
    assert f"and {laptop}, which this specification names instead, holds other bytes" in message


def test_a_file_that_is_not_on_this_machine_cannot_be_the_run_s(tmp_path):
    recorded = tmp_path / "workstation" / "priors.json"
    run = _run(tmp_path, _spec(str(recorded)), {recorded: PRIORS}, recorded.parent)
    absent = tmp_path / "elsewhere" / "priors.json"
    given = _given(tmp_path, _spec(str(absent)))

    with pytest.raises(ValueError, match="is not a file on this machine"):
        run_specification(given, run)


def test_a_path_the_run_read_no_file_at_must_be_named_as_the_run_named_it(tmp_path):
    recorded = tmp_path / "workstation" / "priors.json"
    spec = _spec(str(recorded))
    run = _run(tmp_path, spec, {recorded: PRIORS}, recorded.parent)
    moved = json.loads(json.dumps(spec))
    moved["targets"]["deposit_types"]["hypotheses_run"] = "C:/runs/dh-r2"
    moved["extra"] = 1

    with pytest.raises(ValueError) as refused:
        run_specification(_given(tmp_path, moved), run)
    message = str(refused.value)
    assert (
        'targets.deposit_types.hypotheses_run: "C:/runs/dh-r1" in the run\'s specification, '
        '"C:/runs/dh-r2" in this one'
    ) in message
    assert "extra: not set in the run's specification, 1 in this one" in message


def test_without_a_record_of_what_the_run_read_only_the_same_text_is_the_same(tmp_path):
    run = tmp_path / "copied" / "scientific"
    run.mkdir(parents=True)
    spec = {"seed": 7, "terrain": "C:/elsewhere/terrain.tif"}
    (run / "Operation_Native_Spec.json").write_text(json.dumps(spec), encoding="utf-8")
    given = tmp_path / "spec.json"
    given.write_text(json.dumps(spec), encoding="utf-8")
    assert run_specification(given, run) == spec

    terrain = tmp_path / "terrain.tif"
    terrain.write_bytes(b"terrain")
    given.write_text(json.dumps({**spec, "terrain": str(terrain)}), encoding="utf-8")
    with pytest.raises(ValueError, match="terrain: "):
        run_specification(given, run)
