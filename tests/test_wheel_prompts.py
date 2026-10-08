"""Non-editable wheel smoke test for packaged runtime resources."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest


@pytest.mark.parametrize("color", [False, True], ids=["plain", "ansi"])
def test_installed_wheel_loads_packaged_methodology(tmp_path: Path, color: bool) -> None:
    wheel_value = os.environ.get("MINING_PIPELINE_TEST_WHEEL")
    if wheel_value is None:
        pytest.skip("exact wheel smoke test is activated by the post-build CI step")
    wheel = Path(wheel_value).resolve()
    expected_sha256 = os.environ.get("MINING_PIPELINE_TEST_WHEEL_SHA256")
    assert wheel.is_file()
    if expected_sha256 is not None:
        assert hashlib.sha256(wheel.read_bytes()).hexdigest() == expected_sha256
    target = tmp_path / "installed"
    outside = tmp_path / "outside-checkout"
    outside.mkdir()
    env = os.environ.copy()
    env.update(
        {
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "PIP_NO_INDEX": "1",
            "PYTHONUTF8": "1",
        }
    )
    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
    expected_resources = {
        "mining_pipeline/core/remote_sensing/aster_readiness.py",
        "mining_pipeline/engine/workflows/boundary_validation.py",
        "mining_pipeline/engine/storage/evidence_manifest.py",
        "mining_pipeline/core/spatial/georeference.py",
        "mining_pipeline/core/magnetics/normalization.py",
        "mining_pipeline/core/magnetics/response_validation.py",
        "mining_pipeline/core/magnetics/solver_resources.py",
        "mining_pipeline/core/ip/sensitivities.py",
        "mining_pipeline/core/drilling/core_images/inventory.py",
        "mining_pipeline/products/core_photo_review.html",
        "mining_pipeline/products/core_photo_review.js",
        "mining_pipeline/core/spatial/model_surfaces.py",
        "mining_pipeline/core/output_profile.py",
        "mining_pipeline/products/qgis_profile.py",
        "mining_pipeline/core/interpretation/deposit_models.py",
        "mining_pipeline/core/datasets/fingerprints.py",
        "mining_pipeline/core/datasets/scientific_contract.py",
        "mining_pipeline/core/remote_sensing/satellite_catalog.py",
        "mining_pipeline/core/remote_sensing/landsat.py",
        "mining_pipeline/core/remote_sensing/aster_support.py",
        "mining_pipeline/products/scientific_scene.py",
        "mining_pipeline/products/scene_browser.py",
        "mining_pipeline/products/scene_native.py",
        "mining_pipeline/products/drill_style.py",
        "mining_pipeline/products/drill_log_native.py",
        "mining_pipeline/products/scene_viewer.py",
        "mining_pipeline/core/interpretation/prospect_scoring.py",
        "mining_pipeline/readiness_cli.py",
        "mining_pipeline/products/scene_inspection.js",
        "mining_pipeline/products/scene_drill_logs.js",
        "mining_pipeline/core/drilling/trajectories.py",
        "mining_pipeline/products/scene_camera.js",
        "mining_pipeline/products/scene_transparency.js",
        "mining_pipeline/methodology_data/execution_policy.json",
        "mining_pipeline/methodology_data/phase02_processing.json",
        "mining_pipeline/methodology_data/phase04_migration.json",
    }
    assert expected_resources <= names
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--no-deps",
            "--no-index",
            "--target",
            str(target),
            str(wheel),
        ],
        cwd=outside,
        env=env,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    smoke_env = env | {"PYTHONPATH": str(target)}
    target_repr = repr(str(target))
    expected_version = tomllib.loads(
        (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf8")
    )["project"]["version"]
    script = f"""
from pathlib import Path
from importlib import metadata, resources
import mining_pipeline
from mining_pipeline.engine.workflows.boundary_validation import (
    BOUNDARY_ACCEPTANCE_FORMAT_VERSION,
    BOUNDARY_REVIEW_FORMAT_VERSION,
    BOUNDARY_VALIDATION_FORMAT_VERSION,
)
from mining_pipeline.engine.storage.evidence_manifest import (
    EVIDENCE_CATALOG_FORMAT_VERSION,
    EVIDENCE_MANIFEST_FORMAT_VERSION,
)
from mining_pipeline.core.execution_policy import ExecutionMode, load_execution_policy
from mining_pipeline.core.spatial.georeference import GEOREFERENCE_ACCEPTANCE_FORMAT_VERSION
from mining_pipeline.core.interpretation.deposit_models import PHASE03_HANDOFF_FORMAT_VERSION
from mining_pipeline.core.interpretation.prospect_scoring import PHASE04_RESULT_FORMAT_VERSION
from mining_pipeline.core.datasets.publication_manifest import PUBLICATION_MANIFEST_FORMAT_VERSION
from mining_pipeline.engine.storage.run_storage import (
    RUN_MANIFEST_FORMAT_VERSION,
    SUPPORTED_RUN_MANIFEST_FORMAT_VERSIONS,
    SourcePhaseBinding,
)
from mining_pipeline.core.methodology import (
    load_phase02_processing_contract,
    load_phase04_migration_contract,
    methodology_resource_bytes,
)
from mining_pipeline.pipeline import _methodology_contract_identity

assert str(Path(mining_pipeline.__file__).resolve()).startswith(str(Path({target_repr}).resolve()))
phase04_migration = load_phase04_migration_contract()
execution_policy = load_execution_policy()
phase02_processing = load_phase02_processing_contract()
assert len(methodology_resource_bytes("execution_policy.json")) > 100
methodology_identity = _methodology_contract_identity(["00"])
assert len(methodology_identity) == 64
assert mining_pipeline.__version__ == {expected_version!r}
distribution = metadata.distribution('mining-pipeline')
assert distribution.version == {expected_version!r}
assert 'visualization' in distribution.metadata.get_all('Provides-Extra')
asset = resources.files('mining_pipeline.products').joinpath('scene_inspection.js').read_text(encoding='utf8')
assert 'const SceneInspection' in asset
from mining_pipeline.core.magnetics.bodies import render_scene_html
assert 'const SceneCamera' in render_scene_html({{}})
assert 'const SceneDrillLogs' in render_scene_html({{}})
from typer.testing import CliRunner
from click import unstyle
import typer.rich_utils
typer.rich_utils.FORCE_TERMINAL = {color!r}
typer.rich_utils.COLOR_SYSTEM = {"standard" if color else None!r}
entry = next(e for e in distribution.entry_points if e.name == 'mining-pipeline')
help_result = CliRunner().invoke(entry.load(), ['--help'], color={color!r})
assert help_result.exit_code == 0, help_result.output
assert 'run' in unstyle(help_result.output), help_result.output
normalization_help = CliRunner().invoke(entry.load(), ['magnetics', 'normalize', '--help'], color={color!r})
assert normalization_help.exit_code == 0, normalization_help.output
if {color!r}:
    assert '\\x1b[' in normalization_help.output, normalization_help.output
core_photo_help = CliRunner().invoke(entry.load(), ['drilling', 'core-photos', '--help'], color={color!r})
assert core_photo_help.exit_code == 0, core_photo_help.output
native_help = CliRunner().invoke(entry.load(), ['interpret', 'view-3d', '--help'], color={color!r})
assert native_help.exit_code == 0, native_help.output
assert '--snapshot' in unstyle(native_help.output), native_help.output
from mining_pipeline.products.drill_style import drillhole_style
assert drillhole_style({{}})['radius_is_physical'] is False
import os
if os.environ.get('MINING_PIPELINE_REQUIRE_NATIVE') == '1':
    import json
    from mining_pipeline.products.scene_viewer import open_scene
    native_source = Path('native-scene.json')
    native_source.write_text(json.dumps({{'epsg': 32649, 'origin': [500000, 5100000, 1500],
        'drillholes': [{{'id': 'SYNTHETIC-PLAN', 'kind': 'proposed', 'e': 500000, 'n': 5100000,
            'z': 1500, 'e1': 500000, 'n1': 5100000, 'z1': 1400, 'depth_m': 100,
            'path_basis': 'Synthetic straight design'}}]}}), encoding='utf8')
    open_scene(native_source, snapshot=Path('native-scene.png'))
    assert Path('native-scene.png').is_file()
core_template = resources.files('mining_pipeline.products').joinpath('core_photo_review.html').read_text(encoding='utf8')
assert '__CORE_DATA__' in core_template
assert '--source' in unstyle(normalization_help.output), normalization_help.output
domain_help = CliRunner().invoke(entry.load(), ['normalize', '--help'], color={color!r})
assert domain_help.exit_code == 0, domain_help.output
assert 'ground-magnetics' in unstyle(domain_help.output), domain_help.output
ip_help = CliRunner().invoke(entry.load(), ['ip', 'process', '--help'], color={color!r})
mag_help = CliRunner().invoke(entry.load(), ['magnetics', 'process', '--help'], color={color!r})
assert ip_help.exit_code == mag_help.exit_code == 0
from typer.main import get_command
installed_cli = get_command(entry.load())
ip_options = {{option for parameter in installed_cli.commands['ip'].commands['process'].params for option in parameter.opts}}
mag_options = {{option for parameter in installed_cli.commands['magnetics'].commands['process'].params for option in parameter.opts}}
assert '--sensitivity-mode' in ip_options, ip_options
assert '--validate-original-response' in mag_options, mag_options
from dataclasses import asdict
import json
import numpy as np
from mining_pipeline.core.ip.contracts import Settings3D
from mining_pipeline.core.ip.sensitivities import DiskSensitivity
from mining_pipeline.core.magnetics.contracts import CampaignSettings
ip_settings = Settings3D(sensitivity_mode='bounded', sensitivity_directory=str(Path.cwd()))
assert json.loads(json.dumps(asdict(ip_settings)))['sensitivity_mode'] == 'bounded'
mag_settings = CampaignSettings(target_epsg=32649, inversion_sensitivity_storage='disk', inversion_sensitivity_directory=Path.cwd())
assert json.loads(json.dumps(mag_settings.to_dict()))['inversion_sensitivity_directory'] == str(Path.cwd())
matrix = DiskSensitivity((2, 2), 1, directory=Path.cwd())
try:
    matrix.append(np.array([[1., 2.]]))
    matrix.append(np.array([[3., 4.]]))
    matrix.finish()
    np.testing.assert_allclose(matrix @ np.array([1., -1.]), [-1., -1.])
    np.testing.assert_allclose(matrix.T @ np.array([2., 3.]), [11., 16.])
    np.testing.assert_allclose(matrix.weighted_diagonal(np.array([4., 9.])), [85., 160.])
finally:
    matrix.close()
from mining_pipeline.core.geochemistry.normalization import normalize_sampling, sampling_scientific_contract
from mining_pipeline.core.datasets.scientific_contract import ScientificPrerequisiteError
sample_source = Path('sampling.csv')
sample_source.write_text('sample_id,easting,northing\\n001,500000,5100000\\n', encoding='utf8')
normalized = normalize_sampling(sample_source, cache_root=Path('normalized'))
assert normalized.tables['samples'].iloc[0].sample_id == '001'
assert normalize_sampling(sample_source, cache_root=Path('normalized')).cache_reused
scientific_contract = sampling_scientific_contract(normalized)
assert scientific_contract.evidence_kind == 'observation'
assert scientific_contract.spatial.processing_crs is None
assert scientific_contract.original_record_locators[0].fields == ('source_sheet', 'source_record')
try:
    scientific_contract.require_spatial(horizontal=True)
except ScientificPrerequisiteError:
    pass
else:
    raise AssertionError('Undeclared sample coordinates acquired an authoritative CRS')
from mining_pipeline.core.remote_sensing.satellite_catalog import get_product
assert get_product('SENTINEL_2', 'L2A').measured_regions == ('VNIR', 'SWIR')
assert get_product('LANDSAT_8', 'C2_L2SP') is not None
profile_help = CliRunner().invoke(entry.load(), ['interpret', 'qgis-profile', '--help'], color={color!r})
assert profile_help.exit_code == 0, profile_help.output
assert '--spec' in unstyle(profile_help.output), profile_help.output
from reportlab.pdfgen.canvas import Canvas
from pypdf import PdfReader
canvas = Canvas('smoke.pdf')
canvas.drawString(72, 720, 'Packaged reporting works')
canvas.save()
assert 'Packaged reporting works' in PdfReader('smoke.pdf').pages[0].extract_text()
import matplotlib
matplotlib.use('Agg')
from matplotlib.figure import Figure
figure = Figure()
figure.subplots().plot([0, 1], [0, 1])
figure.savefig('smoke.png')
assert Path('smoke.png').stat().st_size > 100
assert BOUNDARY_VALIDATION_FORMAT_VERSION == "1.0.0"
assert BOUNDARY_REVIEW_FORMAT_VERSION == "1.0.0"
assert BOUNDARY_ACCEPTANCE_FORMAT_VERSION == "1.0.0"
assert GEOREFERENCE_ACCEPTANCE_FORMAT_VERSION == "1.0.0"
assert PHASE03_HANDOFF_FORMAT_VERSION == "1.0.0"
assert PHASE04_RESULT_FORMAT_VERSION == "1.0.0"
assert EVIDENCE_MANIFEST_FORMAT_VERSION == "1.0.0"
assert EVIDENCE_CATALOG_FORMAT_VERSION == "1.0.0"
assert RUN_MANIFEST_FORMAT_VERSION == "3.0.0"
assert SUPPORTED_RUN_MANIFEST_FORMAT_VERSIONS == {{"2.0.0", "2.1.0", "2.2.0", "2.3.0", "3.0.0"}}
assert PUBLICATION_MANIFEST_FORMAT_VERSION == "1.2.0"
# Phase 04's default is the automated candidate generator; the legacy comparator remains
# available for regression but is no longer what a real run selects. Changed together with the
# 03 -> 04 pending-source gate in "allow provisional phase 04 comparator runs".
assert execution_policy.phase_policies[4].phase_id == "04"
assert execution_policy.phase_policies[4].default_real_mode is ExecutionMode.AUTOMATED
assert len(execution_policy.pending_source_gate_rules) == 0
binding = SourcePhaseBinding(
    phase_id="00",
    source_run_id="source-run",
    source_manifest_sha256="a" * 64,
    source_phase_sha256="b" * 64,
)
assert binding.phase_id == "00"
assert phase02_processing.scientific_use == "support-evidence-only"
assert sum(item.maximum_points for item in phase04_migration.criteria) == 100
print(methodology_identity)
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=outside,
        env=smoke_env,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    # Not check=True. This test only runs in CI, so its failure output is all anyone gets; a bare
    # CalledProcessError reports the whole 90-line script and hides the one assertion that broke.
    assert result.returncode == 0, (
        f"packaged-wheel smoke script failed (rc={result.returncode}):\n{result.stderr.strip()}"
    )
    assert len(result.stdout.strip()) == 64
