"""The ASTER SWIR saturation advisory (May 2007 - January 2008) qualifies affected products."""

from __future__ import annotations

import json
import subprocess
from datetime import date
from pathlib import Path

import pytest

from mining_pipeline.core.datasets.scientific_contract import ScientificDatasetContract
from mining_pipeline.core.remote_sensing import aster_spectral
from tests.helpers.aster import spectral_scene as _spectral_scene_fixture

spectral_scene = _spectral_scene_fixture


@pytest.mark.parametrize(
    ("acquired", "advisory"),
    [
        (date(2007, 4, 30), False),
        (date(2007, 5, 1), True),
        (date(2008, 1, 31), True),
        (date(2008, 2, 1), False),
    ],
)
def test_saturation_advisory_window_is_inclusive(acquired, advisory):
    assert aster_spectral.swir_saturation_advisory(acquired) is advisory


def _contracts(products):
    return {
        Path(product["path"]).name: ScientificDatasetContract.model_validate_json(
            json.dumps(product["scientific_contract"])
        )
        for product in products
    }


def _acquired_on(monkeypatch, calendar_date):
    original_run = aster_spectral.subprocess.run

    def dated(command, **kwargs):
        result = original_run(command, **kwargs)
        if command[1] == "-json":
            metadata = json.loads(result.stdout)
            metadata["metadata"][""]["CALENDARDATE"] = calendar_date
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(metadata))
        return result

    monkeypatch.setattr(aster_spectral.subprocess, "run", dated)


def test_advisory_scene_keeps_swir_but_qualifies_every_swir_product(
    spectral_scene, tmp_path, monkeypatch
):
    source, geometry = spectral_scene
    _acquired_on(monkeypatch, "2007-09-15")
    products, _, scene = aster_spectral.process_scene(
        source, tmp_path / "products", geometry, epsg=32649
    )

    assert scene["swir_available"]
    assert scene["swir_saturation_advisory"]
    assert scene["data_gaps"] == [aster_spectral.SWIR_SATURATION_QUALIFICATION]
    contracts = _contracts(products)
    swir = contracts["ASTER_B6_Radiance.tif"]
    assert any(
        aster_spectral.SWIR_SATURATION_QUALIFICATION in item for item in swir.quality.limitations
    )
    assert (
        aster_spectral.SWIR_SATURATION_QUALIFICATION
        in swir.provenance.parameters["product_metadata"]["limitation"]
    )
    # VNIR and TIR products do not read the SWIR detectors, so the advisory does not apply.
    for name in ("ASTER_B2_Radiance.tif", "TIR_Quartz_Index.tif"):
        assert not any(
            aster_spectral.SWIR_SATURATION_QUALIFICATION in item
            for item in contracts[name].quality.limitations
        )


def test_scene_outside_the_advisory_carries_no_saturation_qualification(spectral_scene, tmp_path):
    source, geometry = spectral_scene
    products, _, scene = aster_spectral.process_scene(
        source, tmp_path / "products", geometry, epsg=32649
    )

    assert scene["swir_available"]
    assert not scene["swir_saturation_advisory"]
    assert scene["data_gaps"] == []
    swir = _contracts(products)["ASTER_B6_Radiance.tif"]
    assert not any(
        aster_spectral.SWIR_SATURATION_QUALIFICATION in item for item in swir.quality.limitations
    )
