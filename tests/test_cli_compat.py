"""Behavioral compatibility checks for the unchanged Typer CLI."""

from __future__ import annotations

import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from click import unstyle
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.config import (
    OUTPUT_ROOT_ENV,
    RAW_ROOT_ENV,
    RESULTS_MIRROR_ROOT_ENV,
    RESULTS_UPLOAD_ROOT_ENV,
    AIPhase03SourceConfig,
    load_config,
)
from mining_pipeline.core.qaqc import Decision, new_report
from mining_pipeline.engine.code_identity import CodeIdentityError
from mining_pipeline.engine.input_snapshot import InputSnapshotError
from mining_pipeline.phases.phase00_archive import Phase00Archive
from mining_pipeline.pipeline import RunManifest

runner = CliRunner()


def _assert_mirrored_under_the_storage_slug(mirror_root: Path) -> None:
    """The mirror directory is the lowercase storage slug, checked case-exactly.

    ``(mirror_root / "Buduunkhad" / …).is_file()`` is not this assertion. Windows and macOS
    resolve that against the real ``buduunkhad`` directory, so two tests kept asserting the
    display name long after the code moved to the slug and only Linux CI could see it. Comparing
    the listing makes the check case-exact on every platform.
    """

    assert [path.name for path in mirror_root.iterdir() if path.is_dir()] == ["buduunkhad"]
    assert (mirror_root / "buduunkhad" / "run-summary.json").is_file()


def test_help_lists_stable_core_commands() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in (
        "run",
        "list",
        "info",
        "validate",
        "methodology-status",
        "phase00",
        "phase99",
    ):
        assert command in result.stdout


def test_ai_help_is_additive_and_keeps_execution_steps_separate() -> None:
    result = runner.invoke(app, ["ai", "--help"])
    assert result.exit_code == 0
    for command in (
        "snapshot-create",
        "snapshot-verify",
        "prepare",
        "approve-egress",
        "execute",
        "ingest-response",
        "process-response",
        "evaluate",
        "inspect-job",
    ):
        assert command in result.stdout

    phase03 = runner.invoke(app, ["ai", "phase03", "--help"])
    assert phase03.exit_code == 0
    assert "import-ai-draft" in phase03.stdout
    assert "import-snapshot-source" in phase03.stdout
    assert "promote-reviewed" in phase03.stdout
    assert "run-ai-first" in phase03.stdout


def test_list_and_info_preserve_legacy_contract(project) -> None:
    config, _register, work = project
    config_path = work / "config" / "areas" / "buduunkhad.yaml"
    listed = runner.invoke(app, ["list"])
    assert listed.exit_code == 0
    assert "Registered phases (00 -> 99)" in listed.stdout
    assert "00  [BUILD]" in listed.stdout
    info = runner.invoke(app, ["info", "--config", str(config_path)])
    assert info.exit_code == 0
    assert config.project.project_code in info.stdout
    assert config.crs.target_authority in info.stdout
    assert "79 inputs" in info.stdout


def test_validate_synthetic_configuration(raw_archive) -> None:
    _config, _register, _raw_root = raw_archive
    config_path = _raw_root.parent.parent / "config" / "areas" / "buduunkhad.yaml"
    result = runner.invoke(app, ["validate", "--config", str(config_path)])
    assert result.exit_code == 0
    assert "all 79 raw inputs present" in result.stdout


def test_run_dry_run_uses_legacy_defaults(project) -> None:
    _config, _register, work = project
    config_path = work / "config" / "areas" / "buduunkhad.yaml"
    result = runner.invoke(app, ["run", "--config", str(config_path), "--dry-run"])
    assert result.exit_code == 0
    assert "dry_run=True" in result.stdout
    assert "00  dry-run" in result.stdout
    assert "05  dry-run" in result.stdout


def test_run_automatically_loads_a_sibling_ai_profile(project, monkeypatch) -> None:
    _config, _register, work = project
    config_path = work / "config" / "areas" / "buduunkhad.yaml"
    shutil.copy(Path("config/ai.openai.yaml"), config_path.with_name("ai.openai.yaml"))
    captured = {}

    def fake_run(config, register, **kwargs):  # noqa: ARG001
        captured["ai"] = config.ai
        return RunManifest(
            run_id="synthetic-ai-sidecar",
            started_at="2026-08-03T00:00:00+00:00",
            dry_run=True,
            override=False,
            selected_phases=["00"],
        )

    monkeypatch.setattr("mining_pipeline.cli.run_pipeline", fake_run)
    result = runner.invoke(
        app,
        ["run", "--config", str(config_path), "--dry-run", "--only", "00"],
    )

    assert result.exit_code == 0, result.output
    assert captured["ai"].enabled is True
    assert captured["ai"].provider_model == "gpt-5.6-terra"
    assert captured["ai"].phase03_workflow is not None


def test_run_and_single_phase_help_expose_policy_and_exact_bindings() -> None:
    run_help = runner.invoke(app, ["run", "--help"])
    phase_help = runner.invoke(app, ["phase04", "--help"])
    run_help_text = unstyle(run_help.stdout)
    phase_help_text = unstyle(phase_help.stdout)

    assert run_help.exit_code == phase_help.exit_code == 0
    assert "--input-run" in run_help_text
    assert "--input-run" in phase_help_text
    assert "--phase-mode" in run_help_text
    assert "--execution-mode" in phase_help_text
    assert "--ai-config" in run_help_text
    assert "--ai" in run_help_text
    assert "--ai-source" in run_help_text
    assert "--authorization" in run_help_text
    assert "--authorization" in phase_help_text
    assert "Retired" in run_help_text
    assert "--upload-results" in run_help_text


def test_multi_source_live_ai_requires_explicit_source_before_pipeline(
    project,
    monkeypatch,
) -> None:
    config, register, work = project
    configured_ai = load_config(
        Path("config/areas/buduunkhad.yaml"), ai_config_path=Path("config/ai.openai.yaml")
    ).ai
    workflow = configured_ai.phase03_workflow
    assert workflow is not None
    multi = workflow.model_copy(
        update={
            "legend_source": None,
            "feature_source": None,
            "sources": (
                AIPhase03SourceConfig(
                    source_id="regional-200k",
                    legend_source="phase03/regional-legend.jpg",
                    feature_source="phase03/regional-map.tif",
                ),
                AIPhase03SourceConfig(
                    source_id="local-50k",
                    legend_source="phase03/local-legend.jpg",
                    feature_source="phase03/local-map.tif",
                ),
            ),
        }
    )
    configured_ai = configured_ai.model_copy(update={"phase03_workflow": multi})
    configured = config.model_copy(update={"ai": configured_ai})
    called = False

    def fake_load_project(_path, *, ai_config_path=None):  # noqa: ARG001
        return configured, register

    def fake_run_pipeline(*args, **kwargs):  # noqa: ARG001
        nonlocal called
        called = True
        raise AssertionError("pipeline must not start before explicit source selection")

    monkeypatch.setattr("mining_pipeline.cli.load_project", fake_load_project)
    monkeypatch.setattr("mining_pipeline.cli.run_pipeline", fake_run_pipeline)
    result = runner.invoke(
        app,
        [
            "run",
            "--config",
            str(work / "config" / "areas" / "buduunkhad.yaml"),
            "--only",
            "03",
            "--ai",
            "--ai-approved-by",
            "Synthetic Approver",
        ],
    )

    assert result.exit_code == 2
    assert "select each intended source with --ai-source" in result.output
    assert called is False


def test_cli_generic_override_fails_closed_without_creating_run(project) -> None:
    config, _register, work = project
    config_path = work / "config" / "areas" / "buduunkhad.yaml"
    result = runner.invoke(
        app,
        ["run", "--config", str(config_path), "--dry-run", "--override"],
    )

    assert result.exit_code == 2
    assert "--override is retired" in result.stdout
    assert not config.runs_root.exists()


@pytest.mark.parametrize(
    "run_error",
    [
        pytest.param(
            InputSnapshotError("synthetic snapshot failure"),
            id="input-snapshot",
        ),
        pytest.param(
            CodeIdentityError("synthetic identity failure"),
            id="code-identity",
        ),
    ],
)
def test_run_renders_provenance_startup_errors_without_traceback(
    project, monkeypatch, run_error
) -> None:
    _config, _register, work = project
    config_path = work / "config" / "areas" / "buduunkhad.yaml"

    def fail_run(*args, **kwargs):  # noqa: ARG001
        raise run_error

    monkeypatch.setattr("mining_pipeline.cli.run_pipeline", fail_run)
    result = runner.invoke(
        app,
        ["run", "--config", str(config_path), "--dry-run", "--only", "00"],
    )

    assert result.exit_code == 2
    assert str(run_error) in result.output
    assert "Traceback" not in result.output


def test_manual_evidence_registration_requires_actor_and_reason() -> None:
    help_result = runner.invoke(app, ["evidence", "register-run-layer", "--help"])
    help_text = unstyle(help_result.stdout)

    assert help_result.exit_code == 0
    assert "--actor" in help_text
    assert "--reason" in help_text


def test_info_honors_existing_environment_path_overrides(project, monkeypatch) -> None:
    _config, _register, work = project
    config_path = work / "config" / "areas" / "buduunkhad.yaml"
    raw_override = Path(work) / "env-raw"
    output_override = Path(work) / "env-output"
    monkeypatch.setenv(RAW_ROOT_ENV, str(raw_override))
    monkeypatch.setenv(OUTPUT_ROOT_ENV, str(output_override))
    result = runner.invoke(app, ["info", "--config", str(config_path)])
    assert result.exit_code == 0
    assert str(raw_override) in result.stdout
    assert str(output_override) in result.stdout


def test_real_run_automatically_uploads_curated_results(raw_archive, monkeypatch) -> None:
    _config, _register, raw_root = raw_archive
    config_path = raw_root.parent.parent / "config" / "areas" / "buduunkhad.yaml"
    upload_root = raw_root.parent.parent / "drive-results"
    mirror_root = raw_root.parent.parent / "local-results"
    monkeypatch.setenv(RESULTS_MIRROR_ROOT_ENV, str(mirror_root))
    monkeypatch.setenv(RESULTS_UPLOAD_ROOT_ENV, str(upload_root))

    result = runner.invoke(
        app,
        ["run", "--config", str(config_path), "--only", "00"],
    )

    assert result.exit_code == 0, result.stdout
    assert "local results mirror:" in result.stdout
    assert "Google Drive results:" in result.stdout
    # The storage slug, not the display name. Work directories were already slugged while
    # deliverables used the display name, so one area appeared under two spellings — and a
    # two-word area put a space in every delivered path.
    assert [path.name for path in mirror_root.iterdir() if path.is_dir()] == ["buduunkhad"]
    assert [path.name for path in upload_root.iterdir() if path.is_dir()] == ["buduunkhad"]
    assert (mirror_root / "buduunkhad" / "run-summary.json").read_bytes() == (
        upload_root / "buduunkhad" / "run-summary.json"
    ).read_bytes()


def test_no_upload_still_refreshes_the_local_results_mirror(raw_archive, monkeypatch) -> None:
    _config, _register, raw_root = raw_archive
    config_path = raw_root.parent.parent / "config" / "areas" / "buduunkhad.yaml"
    mirror_root = raw_root.parent.parent / "local-results"
    drive_root = raw_root.parent.parent / "drive-results"
    monkeypatch.setenv(RESULTS_MIRROR_ROOT_ENV, str(mirror_root))
    monkeypatch.setenv(RESULTS_UPLOAD_ROOT_ENV, str(drive_root))

    result = runner.invoke(
        app,
        ["run", "--config", str(config_path), "--only", "00", "--no-upload-results"],
    )

    assert result.exit_code == 0, result.stdout
    _assert_mirrored_under_the_storage_slug(mirror_root)
    assert not drive_root.exists()


def test_drive_failure_preserves_the_verified_local_mirror(
    raw_archive,
    monkeypatch,
) -> None:
    from mining_pipeline.core import results_upload as results_upload_module
    from mining_pipeline.core.results_upload import ResultsUploadError

    _config, _register, raw_root = raw_archive
    config_path = raw_root.parent.parent / "config" / "areas" / "buduunkhad.yaml"
    mirror_root = raw_root.parent.parent / "local-results"
    drive_root = raw_root.parent.parent / "drive-results"
    monkeypatch.setenv(RESULTS_MIRROR_ROOT_ENV, str(mirror_root))
    monkeypatch.setenv(RESULTS_UPLOAD_ROOT_ENV, str(drive_root))
    real_upload = results_upload_module.upload_results_view

    def fail_drive(source, destination, **kwargs):
        if Path(destination) == drive_root:
            raise ResultsUploadError("synthetic Drive outage")
        return real_upload(source, destination, **kwargs)

    monkeypatch.setattr(results_upload_module, "upload_results_view", fail_drive)
    result = runner.invoke(
        app,
        ["run", "--config", str(config_path), "--only", "00"],
    )

    assert result.exit_code == 2
    assert "local mirror remains verified" in result.output
    assert "synthetic Drive outage" in result.output
    _assert_mirrored_under_the_storage_slug(mirror_root)


def test_failed_run_exit_and_message_do_not_depend_on_upload_root(
    raw_archive,
    monkeypatch,
) -> None:
    _config, _register, raw_root = raw_archive
    config_path = raw_root.parent.parent / "config" / "areas" / "buduunkhad.yaml"
    upload_root = raw_root.parent.parent / "drive-results"

    def failed_qaqc(self, ctx):  # noqa: ARG001
        report = new_report("00", "Raw Files Archive")
        report.add("Archive acceptance", "Synthetic failure", decision=Decision.FAIL)
        return report

    monkeypatch.setattr(Phase00Archive, "qaqc", failed_qaqc)
    without_upload = runner.invoke(
        app,
        ["run", "--config", str(config_path), "--only", "00"],
    )
    monkeypatch.setenv(RESULTS_UPLOAD_ROOT_ENV, str(upload_root))
    with_upload = runner.invoke(
        app,
        ["run", "--config", str(config_path), "--only", "00"],
    )

    for result in (without_upload, with_upload):
        assert result.exit_code == 2
        assert "Run failed: Phase 00 QA/QC failed before artifact sealing" in result.output
        assert "Pipeline succeeded" not in result.output
        assert "automatic results upload failed" not in result.output.casefold()
    assert not upload_root.exists()


def test_controlled_gate_stop_still_curates_results(project, monkeypatch) -> None:
    _config, _register, work = project
    config_path = work / "config" / "areas" / "buduunkhad.yaml"
    upload_root = work / "drive-results"
    monkeypatch.setenv(RESULTS_UPLOAD_ROOT_ENV, str(upload_root))
    manifest = RunManifest(
        run_id="controlled-gate-stop",
        started_at="2026-07-31T00:00:00+00:00",
        dry_run=False,
        override=False,
        selected_phases=["03"],
        stopped_at="03",
    )
    calls: list[tuple[str, bool]] = []

    def fake_curate(cfg, *, run_id, upload, **kwargs):  # noqa: ARG001
        calls.append((run_id, upload))
        return SimpleNamespace(root=work / "results" / "latest"), None, None

    monkeypatch.setattr("mining_pipeline.cli.run_pipeline", lambda *args, **kwargs: manifest)
    monkeypatch.setattr("mining_pipeline.cli._curate_and_upload_results", fake_curate)

    result = runner.invoke(
        app,
        ["run", "--config", str(config_path), "--only", "03", "--offline-ai"],
    )

    assert result.exit_code == 0, result.output
    assert "Stopped at phase 03" in result.output
    assert "Curated results:" in result.output
    assert calls == [(manifest.run_id, True)]


def test_phase03_live_ai_requires_explicit_run_flag(project, monkeypatch) -> None:
    _config, _register, work = project
    config_path = work / "config" / "areas" / "buduunkhad.yaml"
    shutil.copy(Path("config/ai.openai.yaml"), config_path.with_name("ai.openai.yaml"))
    manifest = RunManifest(
        run_id="offline-by-default",
        started_at="2026-08-03T00:00:00+00:00",
        dry_run=False,
        override=False,
        selected_phases=["03"],
        stopped_at="03",
    )

    monkeypatch.setattr("mining_pipeline.cli.run_pipeline", lambda *args, **kwargs: manifest)

    result = runner.invoke(app, ["run", "--config", str(config_path), "--only", "03"])

    assert result.exit_code == 0, result.output
    assert "AI-first Phase 03 not executed; use --ai" in result.output


def test_phase03_live_ai_rejects_standing_environment_approver(project, monkeypatch) -> None:
    _config, _register, work = project
    config_path = work / "config" / "areas" / "buduunkhad.yaml"
    shutil.copy(Path("config/ai.openai.yaml"), config_path.with_name("ai.openai.yaml"))
    monkeypatch.setenv("MINING_PIPELINE_AI_EGRESS_APPROVER", "standing-approval-is-not-run-scoped")

    result = runner.invoke(
        app,
        ["run", "--config", str(config_path), "--only", "03", "--ai"],
    )

    assert result.exit_code == 2
    assert "requires --ai-approved-by for this exact run" in result.output


def test_console_is_utf8_so_non_ascii_filenames_do_not_mask_the_real_error():
    """A codepage must not decide whether a run reports its outcome.

    A Windows console defaults to cp1252 and Python raises rather than substituting, so printing a
    summary that named ``NU26_XRF_нэгдсэн_үр_дүн20260804.xlsx`` replaced a Phase 03 traceability
    error with a codec traceback. Exploration filenames are not ASCII and the console is not
    something the pipeline gets to choose.
    """

    import sys

    from mining_pipeline import cli

    for stream in (sys.stdout, sys.stderr):
        encoding = getattr(stream, "encoding", "")
        if encoding:
            assert encoding.lower().replace("-", "") == "utf8", (
                f"{stream} is {encoding}; a non-UTF-8 console drops run output"
            )

    # The reconfiguration must also be safe on a stream that cannot be reconfigured.
    cli._use_utf8_console()
