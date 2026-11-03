"""Scientific qualifications travel with the geological and integration results."""

from __future__ import annotations

import numpy as np
from PIL import Image

# --------------------------------------------------------------------------------------------- #
# Core photograph logging
# --------------------------------------------------------------------------------------------- #


def test_core_photo_manifest_states_independence_datum_and_recovery_rules(tmp_path):
    from mining_pipeline.engine.workflows.core_logging import execute

    photos = tmp_path / "photos"
    photos.mkdir()
    Image.fromarray(np.zeros((20, 40, 3), dtype=np.uint8)).save(photos / "tray.png")

    manifest = execute(photos, tmp_path / "review", hole_id="H1")

    text = " ".join(manifest["qualifications"])
    assert "not independent geological samples" in text
    assert "uniform depth spacing" in text
    assert "north reference" in text and "vertical datum" in text
    assert "proposed and measured positions" in text.casefold()
    assert "Recovery (%) = 100 x recovered length / (run end depth - run start depth)" in text
    assert manifest["north_reference"] == "not_supplied"
    assert manifest["vertical_datum"] == "not_supplied"
    assert any("USBR" in reference for reference in manifest["references"])
    assert any("British Geological Survey" in reference for reference in manifest["references"])


# --------------------------------------------------------------------------------------------- #
# Phase 06 pXRF control qualifications
# --------------------------------------------------------------------------------------------- #


# --------------------------------------------------------------------------------------------- #
# Phase 08 stream sediment
# --------------------------------------------------------------------------------------------- #
