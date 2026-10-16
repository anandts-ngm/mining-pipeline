"""Scientific qualifications travel with the geological and integration results."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import numpy as np
import pandas as pd
from PIL import Image


def _limitations(result) -> list[str]:
    return cast(list[str], result.facts["limitations"])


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


def test_phase06_states_unlabelled_reading_and_single_instrument_consequences(tmp_path):
    from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import (
        CampaignSpec,
        Population,
        Source,
    )
    from mining_pipeline.phases.phase06_recon_pxrf import Phase06ReconPXRF

    count = 5
    pd.DataFrame(
        {
            "Instrument Serial Num": [801119] * count,
            "Reading #": range(1, count + 1),
            "Date": ["2026-09-01"] * count,
            "Time": ["11:00:00"] * count,
            "Units": ["PPM"] * count,
            "Sample ID": ["A", "A", "B", "502d", "21f"],
            "Cu Concentration": [10, 30, 0, 200, 5],
            "Cu Error1s": [1.0] * count,
            "Easting_UTM49N": [600000.0] * count,
            "Northing_UTM49N": [5400000.0] * count,
        }
    ).to_excel(tmp_path / "vanta.xlsx", index=False)
    spec = CampaignSpec(
        name="Test campaign",
        epsg=32649,
        input_root=tmp_path,
        elements=("Cu",),
        populations=(
            Population(
                id="area",
                name="Area",
                sources=(Source(id="main", path=Path("vanta.xlsx")),),
                control_codes={"21f": "blank", "502d": "crm"},
            ),
        ),
    )
    campaign = tmp_path / "campaign.json"
    campaign.write_text(spec.model_dump_json(), encoding="utf8")
    config = SimpleNamespace(
        paths=SimpleNamespace(phase06_pxrf_campaign=campaign, phase06_pxrf_input_root=tmp_path),
        _resolve=lambda value: value,
        target_epsg=32649,
        phase06_capture_root=None,
        data_prefix="TEST",
        register_prefix="TEST",
        project=SimpleNamespace(name="Test", project_code="TEST", license_code="TEST"),
        crs=SimpleNamespace(target_authority="EPSG:32649"),
    )
    root = tmp_path / "phase06"
    ctx = SimpleNamespace(config=config, dry_run=False, phase_dir=lambda _: root, run_id="test")
    phase = Phase06ReconPXRF()

    result = phase.run(cast(Any, ctx))

    limitations = " ".join(_limitations(result))
    assert "Only one instrument serial" in limitations
    assert "does not apply" in limitations
    # The three readings of A and B carry no QA/QC code and are screened as ground.
    assert phase._unclassified == 3
    assert "3 reading(s) carry no QA/QC label" in limitations
    assert "would raise the background" in limitations


# --------------------------------------------------------------------------------------------- #
# Phase 08 stream sediment
# --------------------------------------------------------------------------------------------- #


def test_phase08_stream_samples_say_catchments_need_a_bound_drainage_product(tmp_path):
    from mining_pipeline.phases.phase08_orientation_geochem import Phase08OrientationGeochem

    journal = tmp_path / "journal.csv"
    pd.DataFrame(
        {
            "sample_id": ["SS-001", "SS-002", "SO-001"],
            "easting": [600000.0, 600200.0, 600400.0],
            "northing": [5400000.0, 5400100.0, 5400200.0],
            "sample_type": ["stream sediment", "stream sediment", "soil"],
        }
    ).to_csv(journal, index=False)
    root = tmp_path / "outputs"
    context: Any = SimpleNamespace(
        dry_run=False,
        run_id="stream-qualification",
        phase_dir=lambda _: root,
        data_name=lambda description, *, ext, **_kwargs: f"Observed_{description}.{ext}",
        config=SimpleNamespace(
            phase08_journal_root=journal,
            phase08_pxrf_root=None,
            phase08_geochem_root=None,
            register_prefix="Observed",
            data_prefix="Observed",
            target_epsg=32649,
            project=SimpleNamespace(project_code="EX", name="Observed", license_code="Test"),
        ),
    )

    result = Phase08OrientationGeochem().run(context)

    assert result.facts["stream_samples"] == 2
    assert any(
        "catchment" in line.casefold() and "drainage/DEM" in line for line in _limitations(result)
    )
