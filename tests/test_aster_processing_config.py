from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from mining_pipeline.config import AsterProcessingConfig, ProjectConfig, load_config


@pytest.mark.parametrize(
    "declaration",
    [
        {"spectral_backend": "cuda"},
        {"spectral_backend": True},
        {"gpu_memory_budget_bytes": 0},
        {"gpu_memory_budget_bytes": True},
        {"gpu_memory_budget_bytes": "67108864"},
        {"gpu_device_ordinal": -1},
        {"gpu_device_ordinal": False},
        {"gpu_device_ordinal": "0"},
        {"unexpected": "ignored"},
    ],
)
def test_aster_accelerator_declaration_rejects_unknown_or_invalid_resource_choices(declaration):
    with pytest.raises(ValidationError):
        AsterProcessingConfig.model_validate(declaration)


def test_config_serialization_retains_auto_and_configured_gpu_choices(project):
    config, _, _ = project
    assert config.aster_processing.spectral_backend == "auto"
    assert config.model_dump()["aster_processing"]["spectral_backend"] == "auto"
    configured = config.model_copy(
        update={
            "aster_processing": AsterProcessingConfig(
                spectral_backend="gpu",
                gpu_memory_budget_bytes=32 * 1024**2,
                gpu_device_ordinal=1,
            )
        }
    )
    for context in ({}, {"config_serialization_version": "v2"}):
        declaration = configured.model_dump(context=context)
        assert declaration["aster_processing"]["spectral_backend"] == "gpu"
        assert (
            ProjectConfig.model_validate(declaration).aster_processing
            == configured.aster_processing
        )


def test_kheseg_and_licence_use_the_default_adaptive_accelerator():
    areas = Path(__file__).resolve().parents[1] / "config" / "areas"
    kheseg = load_config(areas / "nergui_undur-kheseg_uul.json")
    licence = load_config(areas / "nergui_undur.json")
    assert kheseg.aster_processing == AsterProcessingConfig(spectral_backend="auto")
    assert licence.aster_processing == AsterProcessingConfig()
