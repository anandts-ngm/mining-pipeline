"""Windows extended-length path spelling."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(sys.platform != "win32", reason="Windows UNC path spelling")
def test_windows_long_path_preserves_unc_share():
    from mining_pipeline.core.datasets.paths import windows_long_path

    assert windows_long_path(Path(r"\\server\share\folder\file.tif"), resolve=False) == (
        r"\\?\UNC\server\share\folder\file.tif"
    )
