import inspect
import os

import pytest

from mining_pipeline.core.resource_budget import memory_limited_workers


def test_workers_reserve_memory_for_writer_and_other_processes():
    assert memory_limited_workers(16, 1024, available=10 * 1024) == 6
    assert memory_limited_workers(2, 1024, available=10 * 1024) == 2
    with pytest.raises(MemoryError, match="one task needs"):
        memory_limited_workers(16, 8 * 1024, available=10 * 1024)


@pytest.mark.parametrize(
    ("physical", "commit", "admitted"),
    [(10, 4, 4), (4, 10, 4), (10, None, 10), (10, 0, 0)],
)
def test_new_work_is_admitted_within_both_free_memory_and_remaining_commit(
    monkeypatch, physical, commit, admitted
):
    """A system whose commit is nearly spent refuses allocations while physical memory is free,
    so new work is admitted only within the smaller of the two."""

    from mining_pipeline.core import resource_budget
    from mining_pipeline.engine.chain import runner

    gib = 1024**3
    remaining = None if commit is None else commit * gib
    monkeypatch.setattr(resource_budget, "_memory", lambda: (64 * gib, physical * gib, remaining))

    assert resource_budget.available_memory_bytes() == physical * gib
    assert resource_budget.admissible_memory_bytes() == admitted * gib
    if admitted:
        assert memory_limited_workers(16, gib) == max(1, int(admitted * gib * 0.6) // gib)
    else:
        with pytest.raises(MemoryError, match="one task needs"):
            memory_limited_workers(16, gib)
    chain_admission = inspect.signature(runner.run_chain).parameters["available"].default
    assert chain_admission is resource_budget.admissible_memory_bytes


def test_this_machine_reports_its_remaining_commit():
    from mining_pipeline.core import resource_budget

    total, available, commit = resource_budget._memory()
    assert 0 < available <= total
    if os.name == "nt":
        assert commit is not None and commit > 0
