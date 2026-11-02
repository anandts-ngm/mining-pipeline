from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from mining_pipeline.config import load_register
from mining_pipeline.core.methodology import DemProcessingProfile

GEDTM30 = {
    "profile_id": "declared",
    "product_id": "GEDTM30",
    "surface_type": "estimated_DTM",
    "vertical_datum": "EGM2008",
    "nominal_resolution_m": 30.0,
    "native_resolution_m": 30.0,
    "clip_buffer_m": 5000,
    "raster_derivatives": True,
    "rationale": "Declared global product",
}


def test_declared_global_product_profile_validates() -> None:
    profile = DemProcessingProfile.model_validate(GEDTM30)
    assert (profile.product_id, profile.vertical_datum) == ("GEDTM30", "EGM2008")


@pytest.mark.parametrize("product", ["ASTER_GDEM", "unknown"])
def test_retired_or_undeclared_elevation_products_are_refused(product: str) -> None:
    with pytest.raises(ValidationError):
        DemProcessingProfile.model_validate({**GEDTM30, "product_id": product})


def test_dem_profile_declares_no_vector_hydrology() -> None:
    with pytest.raises(ValidationError, match="vector_hydrology"):
        DemProcessingProfile.model_validate({**GEDTM30, "vector_hydrology": True})


@pytest.mark.parametrize("value", [0, -1, float("nan"), float("inf"), 12.5])
def test_dem_profile_rejects_invalid_native_resolution(value: float) -> None:
    with pytest.raises(ValidationError):
        DemProcessingProfile.model_validate({**GEDTM30, "native_resolution_m": value})


def test_input_register_retains_explicit_dem_processing_profile(tmp_path: Path) -> None:
    register = tmp_path / "register.csv"
    register.write_text(
        "no,evidence_group,filename,file_type,primary_phase,processing_role,processing_profile_id\n"
        "1,terrain,received.tif,raster,02,dem,gedtm30-support-v1\n",
        encoding="utf-8",
    )
    records = load_register(register)
    assert records[0].processing_profile_id == "gedtm30-support-v1"
