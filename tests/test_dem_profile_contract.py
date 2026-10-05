from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from mining_pipeline.config import load_register
from mining_pipeline.core.methodology import DemProcessingProfile


def test_generic_dem_profile_preserves_unknown_native_support_and_datum() -> None:
    profile = DemProcessingProfile(
        profile_id="generic-dem-support-v1",
        input_number=None,
        nominal_resolution_m=None,
        native_resolution_m=None,
        vertical_datum="unknown",
        source_qualification="Native support and vertical datum unverified",
        clip_buffer_m=5000,
        raster_derivatives=True,
        vector_hydrology=False,
        sink_treatment="not-applied",
        rationale="Source independent terrain context",
    )
    assert profile.input_number is None
    assert profile.native_resolution_m is None
    assert profile.vertical_datum == "unknown"
    assert profile.nominal_resolution_m is None


@pytest.mark.parametrize("value", [0, -1, float("nan"), float("inf")])
def test_dem_profile_rejects_invalid_native_resolution(value: float) -> None:
    with pytest.raises(ValidationError):
        DemProcessingProfile(
            profile_id="declared",
            input_number=None,
            nominal_resolution_m=30,
            native_resolution_m=value,
            clip_buffer_m=5000,
            raster_derivatives=True,
            vector_hydrology=False,
            sink_treatment="not-applied",
            rationale="Declared sensor support",
        )


def test_input_register_retains_explicit_dem_processing_profile(tmp_path: Path) -> None:
    register = tmp_path / "register.csv"
    register.write_text(
        "no,evidence_group,filename,file_type,primary_phase,processing_role,processing_profile_id\n"
        "1,terrain,received.tif,raster,02,dem,generic-dem-support-v1\n",
        encoding="utf-8",
    )
    records = load_register(register)
    assert records[0].processing_profile_id == "generic-dem-support-v1"
