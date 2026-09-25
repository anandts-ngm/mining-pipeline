from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import numpy as np

from mining_pipeline.core.ip.checkpoints import cached_fit
from mining_pipeline.core.ip.solvers import FitResult


def _fit():
    return FitResult(np.arange(3.0), np.array([1.1, 1.9]), np.ones(3), {"status": "OK"})


def test_concurrent_checkpoint_writers_both_finish_with_one_readable_result(tmp_path):
    barrier = Barrier(2)

    def compute():
        barrier.wait(timeout=10)
        return _fit()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(cached_fit, tmp_path, "key", "dc", compute) for _ in range(2)]
        results = [f.result(timeout=20) for f in futures]
    resumed = cached_fit(tmp_path, "key", "dc", lambda: (_ for _ in ()).throw(AssertionError()))
    for result in results:
        np.testing.assert_array_equal(result.model, resumed.model)


def test_corrupt_checkpoint_is_recomputed(tmp_path):
    cached_fit(tmp_path, "key", "dc", _fit)
    (tmp_path / "key" / "dc.npz").write_bytes(b"interrupted download")
    result = cached_fit(tmp_path, "key", "dc", _fit)
    np.testing.assert_array_equal(result.model, _fit().model)
