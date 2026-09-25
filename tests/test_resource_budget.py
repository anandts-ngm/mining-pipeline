import pytest

from mining_pipeline.core.resource_budget import memory_limited_workers


def test_workers_reserve_memory_for_writer_and_other_processes():
    assert memory_limited_workers(16, 1024, available=10 * 1024) == 6
    assert memory_limited_workers(2, 1024, available=10 * 1024) == 2
    with pytest.raises(MemoryError, match="one task needs"):
        memory_limited_workers(16, 8 * 1024, available=10 * 1024)
