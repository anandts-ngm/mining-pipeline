"""A run's lines inverted side by side give the sections the serial run gives."""

from __future__ import annotations

import logging

import numpy as np
import pytest

from mining_pipeline.core.ip import workflow
from mining_pipeline.core.ip.checkpoints import fingerprint
from mining_pipeline.core.ip.contracts import InversionSettings
from tests.test_ip_remote_electrode import EPSG, _delivered, _settings, _support, _terrain


def _sections(support, output, **settings):
    result = workflow.invert_delivered_lines(
        support,
        output,
        data_prefix="XV_Test",
        target_epsg=EPSG,
        settings=_settings(**settings),
        terrain_of=_terrain,
    )
    assert result is not None
    return result.lines


def _numbers(frame) -> dict[str, np.ndarray]:
    return {
        name: frame[name].to_numpy(float) for name in frame.select_dtypes(include="number").columns
    }


def test_lines_inverted_side_by_side_reproduce_the_serial_sections(tmp_path, caplog):
    support = _support(_delivered(tmp_path), tmp_path)
    serial = _sections(support, tmp_path / "serial")
    pooled = _sections(support, tmp_path / "pooled", line_workers=2)
    # The same lines in the same order, each with the section the serial run made of it. A
    # worker runs on one thread and the serial run on all of them, which may reorder a sum.
    assert [line.line_id for line in pooled] == [line.line_id for line in serial] == ["T1", "T2"]
    for one, other in zip(serial, pooled, strict=True):
        for table in ("cells", "readings"):
            first, second = _numbers(getattr(one, table)), _numbers(getattr(other, table))
            assert list(first) == list(second) and len(first) > 5
            for name, values in first.items():
                assert np.allclose(values, second[name], rtol=1e-10, equal_nan=True), (table, name)
        for quantity in ("dc", "ip"):
            assert other.metadata[quantity]["status"] == one.metadata[quantity]["status"]
            assert other.metadata[quantity]["iterations"] == one.metadata[quantity]["iterations"]
        # What a worker returns of a line is the whole record, its remote electrode included.
        assert other.metadata["remote_electrodes"] == one.metadata["remote_electrodes"]
        assert (
            one.metadata["settings"]["line_workers"],
            other.metadata["settings"]["line_workers"],
        ) == (1, 2)

    # A run taken up again with another count finds the fits the workers checkpointed.
    # Only the resumed run's records are judged: where INFO is already captured (a log level set
    # by the command line or an earlier test in the same process), the serial run above has
    # logged its own "computing" stages.
    caplog.set_level(logging.INFO, logger="mining_pipeline.core.ip.checkpoints")
    caplog.clear()
    resumed = _sections(support, tmp_path / "pooled")
    stages = [record.getMessage() for record in caplog.records if "IP stage" in record.getMessage()]
    assert stages and all("loaded completed checkpoint" in message for message in stages)
    for one, other in zip(pooled, resumed, strict=True):
        for name, values in _numbers(one.cells).items():
            assert np.array_equal(values, _numbers(other.cells)[name], equal_nan=True), name


def test_the_worker_count_is_no_part_of_a_fits_identity():
    arrays = [np.arange(3.0)]
    assert fingerprint(InversionSettings(line_workers=4), arrays) == fingerprint(
        InversionSettings(), arrays
    )
    assert fingerprint(InversionSettings(max_iterations=7), arrays) != fingerprint(
        InversionSettings(), arrays
    )
    for count in (0, 1.5, True):
        with pytest.raises(ValueError, match="line_workers must be a positive integer"):
            InversionSettings(line_workers=count)  # ty: ignore[invalid-argument-type]


def test_a_worker_solves_its_own_side_work_one_after_another(monkeypatch):
    """A line inverted beside others must not start a pool of its own for its ensemble."""

    import multiprocessing

    from mining_pipeline.core.parallel_fits import solve_side_by_side

    monkeypatch.setattr(multiprocessing, "parent_process", lambda: object())
    assert solve_side_by_side(abs, [-1, -2, -3], workers=3) == [1, 2, 3]
