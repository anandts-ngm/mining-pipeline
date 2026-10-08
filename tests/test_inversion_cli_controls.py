"""Public inversion controls reach their domain without changing observation errors."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from mining_pipeline.cli import app

runner = CliRunner()


@pytest.fixture
def configured_commands(tmp_path, monkeypatch):
    from mining_pipeline import cli, pipeline

    config = tmp_path / "config.json"
    config.write_text("{}", encoding="utf-8")
    cfg = SimpleNamespace(
        phase11_ip_roots=(tmp_path,),
        phase11_magnetic_roots=(tmp_path,),
        phase10_magnetic_root=None,
        project_root=tmp_path,
        output_root=tmp_path,
        data_prefix="Test",
        target_epsg=32649,
        project=SimpleNamespace(name="Test", storage_slug="test"),
        ip_survey=SimpleNamespace(station_options=lambda: {}),
    )
    monkeypatch.setattr(cli, "load_project", lambda _: (cfg, []))
    monkeypatch.setattr(pipeline, "load_project", lambda _: (cfg, []))
    return config, tmp_path


@pytest.mark.parametrize("route", [("ip", "process"), ("magnetics", "ip")])
def test_ip_bounded_controls_only_apply_to_volume(configured_commands, monkeypatch, route):
    from mining_pipeline.core.ip import campaign
    from mining_pipeline.products import ip

    config, output = configured_commands
    received = {}

    def process(*args, **kwargs):
        received.update(kwargs)
        return SimpleNamespace(
            support=None, sections=None, volume=None, dem_path=None, fit_status={}, outputs=()
        )

    monkeypatch.setattr(campaign, "process", process)
    monkeypatch.setattr(campaign, "write_run_inventory", lambda *a, **kw: None)
    monkeypatch.setattr(ip, "write_delivery", lambda *a, **kw: ())
    destination_flag = "--output" if route[0] == "ip" else "--deliverables"
    result = runner.invoke(
        app,
        [
            *route,
            "--config",
            str(config),
            destination_flag,
            str(output),
            "--sensitivity-mode",
            "bounded",
            "--sensitivity-batch-rows",
            "17",
            "--sensitivity-directory",
            str(output),
        ],
    )
    assert result.exit_code == 0, result.output
    volume = received["volume_settings"]
    section = received["section_settings"]
    assert volume.sensitivity_mode == "bounded"
    assert volume.sensitivity_batch_rows == 17
    assert Path(volume.sensitivity_directory) == output
    assert not hasattr(section, "sensitivity_mode")
    assert volume.doi and section.doi
    assert volume.dc_relative_error == section.dc_relative_error == 0.05
    assert volume.ip_relative_error == section.ip_relative_error == 0.03
    assert volume.ip_noise_floor_mv_v == section.ip_noise_floor_mv_v == 0.2


def test_magnetic_controls_preserve_physical_settings(configured_commands, monkeypatch):
    from mining_pipeline import cli
    from mining_pipeline.core import magnetics
    from mining_pipeline.core.magnetics import processing
    from mining_pipeline.products import magnetic_atlas

    config, output = configured_commands
    received = {}

    def process(**kwargs):
        received.update(kwargs)
        return SimpleNamespace(
            output_dir=output,
            status=SimpleNamespace(value="PROVISIONAL_NON_SCORING"),
            stage=SimpleNamespace(value="INVERSION_READY"),
            production_line_count=4,
            observation_count_10hz=100,
            qgis_project=None,
        )

    monkeypatch.setattr(magnetics, "process_campaign", process)
    monkeypatch.setattr(processing, "resolve_registered_support", lambda *a: (None, None))
    monkeypatch.setattr(magnetic_atlas, "resolve_atlas_context_for_config", lambda *a: None)
    monkeypatch.setattr(cli, "_historical_sources", lambda *a: None)
    result = runner.invoke(
        app,
        [
            "magnetics",
            "process",
            "--config",
            str(config),
            "--inversion",
            "both",
            "--inversion-storage",
            "disk",
            "--inversion-disk-directory",
            str(output),
            "--scalar-cg-iterations",
            "24",
            "--vector-cg-iterations",
            "35",
            "--cg-relative-tolerance",
            "0.0001",
            "--inversion-numba-threads",
            "4",
            "--validate-original-response",
            "--validation-batch-size",
            "128",
        ],
    )
    assert result.exit_code == 0, result.output
    settings = received["settings"]
    assert settings.inversion_sensitivity_storage == "disk"
    assert Path(settings.inversion_sensitivity_directory) == output
    assert settings.inversion_scalar_cg_max_iterations == 24
    assert settings.inversion_vector_cg_max_iterations == 35
    assert settings.inversion_cg_relative_tolerance == 1e-4
    assert settings.inversion_numba_threads == 4
    assert settings.inversion_validate_original_response
    assert settings.inversion_validation_batch_size == 128
    assert settings.inversion_noise_floor_nt is None
    assert settings.max_inversion_observations == 12_000
    assert settings.target_depth_m == 250
    assert not settings.vertical_reference_validated
    assert not settings.sensor_qaqc_validated


@pytest.mark.parametrize(
    "route,options",
    [
        (("ip", "process"), ["--sensitivity-mode", "approximate"]),
        (("ip", "process"), ["--sensitivity-batch-rows", "0"]),
        (("magnetics", "process"), ["--inversion-storage", "approximate"]),
        (("magnetics", "process"), ["--cg-relative-tolerance", "0"]),
    ],
)
def test_invalid_inversion_controls_do_not_start_processing(
    configured_commands, monkeypatch, route, options
):
    from mining_pipeline.core import magnetics
    from mining_pipeline.core.ip import campaign

    config, output = configured_commands

    def unexpected(*args, **kwargs):
        pytest.fail("Invalid controls must be rejected before processing")

    monkeypatch.setattr(campaign, "process", unexpected)
    monkeypatch.setattr(magnetics, "process_campaign", unexpected)
    result = runner.invoke(
        app, [*route, "--config", str(config), "--output", str(output), *options]
    )
    assert result.exit_code == 2


@pytest.mark.parametrize(
    "key,old,new",
    [
        ("removed_median_nt", 100.0, 200.0),
        ("original_observation_sha256", "original", "different"),
        ("source_row_to_observation", [0, 1, 1], [0, 0, 1]),
        ("source_weights", [1.0, 0.5, 0.5], [1.0, 0.4, 0.6]),
        ("field_metadata", {"north_reference": "grid"}, {"north_reference": "true"}),
    ],
)
def test_magnetic_refresh_rejects_changed_original_response_identity(key, old, new):
    import numpy as np

    from mining_pipeline.engine.workflows.magnetic_refresh import equivalent_prepared

    original = {
        name: np.ones((3, 3)) if name in {"locations", "topography"} else np.ones(3)
        for name in (
            "locations",
            "topography",
            "observed",
            "uncertainty",
            "amplitude",
            "inclination",
            "declination",
        )
    }
    original[key] = old
    changed = {**original, key: new}
    assert not equivalent_prepared(original, changed)
