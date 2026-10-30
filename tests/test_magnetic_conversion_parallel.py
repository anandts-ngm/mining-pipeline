import threading
import time
from pathlib import Path

from mining_pipeline.core.magnetics import acquisition
from mining_pipeline.core.magnetics.contracts import CampaignInputs


def test_flights_convert_side_by_side_and_keep_their_order(monkeypatch, tmp_path):
    flights = [tmp_path / f"flight_{index:02d}.magdata" for index in range(8)]
    live = []
    peak = []
    lock = threading.Lock()

    def fake_cache(path, cache_root, converter, converter_hash, *, refresh):
        with lock:
            live.append(path)
            peak.append(len(live))
        time.sleep(0.05)
        with lock:
            live.remove(path)
        return path.name

    monkeypatch.setattr(acquisition, "discover_magarrow_converter", lambda path: Path("conv.exe"))
    monkeypatch.setattr(acquisition, "sha256_file", lambda path: "hash")
    monkeypatch.setattr(acquisition, "_cache_native_file", fake_cache)

    result = acquisition.build_export_cache(
        CampaignInputs(root=tmp_path, survey=tuple(flights)), tmp_path / "cache"
    )

    assert list(result) == [flight.name for flight in flights]
    assert 1 < max(peak) <= acquisition.CONVERTER_WORKERS
