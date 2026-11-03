"""The strict record base that run records are built from refuses unvalidated content."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from mining_pipeline.core.datasets.run_records import RunStorageError, SourcePhaseBinding

_DIGEST = "a" * 64


def _binding(**changes: object) -> SourcePhaseBinding:
    values: dict[str, object] = {
        "phase_id": "00",
        "source_run_id": "run-1",
        "source_manifest_sha256": _DIGEST,
        "source_phase_sha256": _DIGEST,
    }
    return SourcePhaseBinding.model_validate(values | changes)


def test_strict_records_refuse_unvalidated_construction() -> None:
    with pytest.raises(TypeError, match="unsupported"):
        SourcePhaseBinding.model_construct()
    with pytest.raises(TypeError, match="unsupported"):
        SourcePhaseBinding.construct()


def test_strict_records_reject_unknown_fields_bad_hashes_and_mutation() -> None:
    binding = _binding()
    with pytest.raises(ValidationError):
        _binding(extra="field")
    with pytest.raises(ValidationError):
        _binding(source_manifest_sha256="not-a-digest")
    with pytest.raises(ValidationError):
        binding.phase_id = "05"  # ty: ignore[invalid-assignment]


@pytest.mark.parametrize("phase_id", ["01", "03", "04", "08", "10", "99"])
def test_a_binding_may_name_a_phase_that_is_no_longer_registered(phase_id: str) -> None:
    assert _binding(phase_id=phase_id).phase_id == phase_id


def test_a_binding_refuses_a_phase_id_no_run_could_record() -> None:
    with pytest.raises(RunStorageError, match="invalid phase ID"):
        _binding(phase_id="12")
