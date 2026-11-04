from __future__ import annotations

from mining_pipeline.core import toolchain


def test_gdal_override_accepts_a_directory_and_can_be_disabled(tmp_path, monkeypatch):
    executable = tmp_path / "gdalwarp.exe"
    executable.write_bytes(b"stub")
    monkeypatch.setenv("MINING_PIPELINE_GDAL_BIN", str(tmp_path))
    assert toolchain.find_gdalwarp() == executable.resolve()

    monkeypatch.setenv("MINING_PIPELINE_GDAL_BIN", "")
    assert toolchain.find_gdalwarp() is None
