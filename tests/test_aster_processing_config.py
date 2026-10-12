from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from pydantic import ValidationError

from mining_pipeline.config import AsterProcessingConfig, ProjectConfig, load_config
from mining_pipeline.core import toolchain
from mining_pipeline.core.remote_sensing import aster_support, gpu
from mining_pipeline.phases.base import RunContext
from mining_pipeline.phases.phase02_remote_sensing import Phase02RemoteSensing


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


@pytest.mark.parametrize("backend", ["cpu", "auto", "gpu"])
def test_phase02_passes_declared_backend_device_and_memory_budget_to_source_adapter(
    project, tmp_path, monkeypatch, backend
):
    config, _, _ = project
    config = config.model_copy(
        update={
            "aster_processing": AsterProcessingConfig(
                spectral_backend=backend,
                gpu_memory_budget_bytes=32 * 1024**2,
                gpu_device_ordinal=1,
            )
        }
    )
    context = SimpleNamespace(
        config=config,
        run_id="controlled-consumer",
        source_run_id_for=lambda _: "immutable-source",
    )
    captured = {}

    def receive(source, output, aoi, **kwargs):
        captured.update(kwargs)
        return aster_support.AsterSupportResult(
            raster_outputs=(),
            polygon_file=output / "source_support.gpkg",
            record_path=output / aster_support.RECORD,
            n_targets=0,
            stats_rows=(),
            metadata={"payloads": []},
            cache_reused=False,
        )

    monkeypatch.setattr(aster_support, "process_support_scene", receive)
    phase = Phase02RemoteSensing()
    phase._run_aster_chain(
        cast(RunContext, context), tmp_path / "source.hdf", tmp_path / "ASTER", None
    )
    assert captured["spectral_backend"] == backend
    assert captured["gpu_memory_budget_bytes"] == 32 * 1024**2
    assert captured["gpu_device_ordinal"] == 1
    assert captured["source_run_id"] == "immutable-source"
    assert captured["processing_run_id"] == "controlled-consumer"


def test_phase02_preserves_an_explicit_unavailable_gpu_failure(project, tmp_path, monkeypatch):
    config, _, _ = project
    config = config.model_copy(
        update={"aster_processing": AsterProcessingConfig(spectral_backend="gpu")}
    )
    context = SimpleNamespace(
        config=config,
        run_id="controlled-consumer",
        phase_dir=lambda phase: tmp_path / phase,
    )
    source = tmp_path / "00" / "remote_sensing" / "scene.hdf"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"immutable synthetic source identity")
    record = SimpleNamespace(no=1, filename=source.name, evidence_group="remote_sensing")
    phase = Phase02RemoteSensing()

    def unavailable(*args, **kwargs):
        raise gpu.GPUUnavailable("explicitly requested CUDA device is unavailable")

    monkeypatch.setattr(toolchain, "find_gdalwarp", lambda: tmp_path / "gdalwarp.exe")
    monkeypatch.setattr(phase, "_run_aster_chain", unavailable)
    monkeypatch.setattr(
        phase,
        "_write_aster_readiness",
        lambda *args, **kwargs: pytest.fail("Explicit GPU failure must remain visible"),
    )
    with pytest.raises(gpu.GPUUnavailable, match="explicitly requested"):
        phase._do_aster(cast(RunContext, context), record, tmp_path / "02", None)


def test_kheseg_and_licence_use_the_default_adaptive_accelerator():
    areas = Path(__file__).resolve().parents[1] / "config" / "areas"
    kheseg = load_config(areas / "nergui_undur-kheseg_uul.json")
    licence = load_config(areas / "nergui_undur.json")
    assert kheseg.aster_processing == AsterProcessingConfig(spectral_backend="auto")
    assert licence.aster_processing == AsterProcessingConfig()
