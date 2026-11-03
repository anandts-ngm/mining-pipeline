"""Delivered raster metadata retains physical CRS identities."""

from pathlib import Path

import pytest

from mining_pipeline.engine.publication import deliverables


@pytest.mark.parametrize("suffix", [".csv", ".xlsx", ".tif", ".vrt", ".pdf"])
def test_readability_rejects_empty_and_corrupt_structured_payloads(tmp_path: Path, suffix):
    path = tmp_path / ("broken" + suffix)
    path.write_bytes(b"")
    item = deliverables.CollectedFile("data/06", path)
    assert deliverables.readability_findings([item])
    path.write_bytes(b"not a structured binary format")
    if suffix != ".csv":
        assert deliverables.readability_findings([item])
