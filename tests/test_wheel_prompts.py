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

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


def _expected_wheel_members() -> set[str]:
    package = REPOSITORY_ROOT / "src"
    members = {
        path.relative_to(package).as_posix()
        for path in (package / "mining_pipeline").rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }
    methodology = REPOSITORY_ROOT / "config" / "methodology"
    members.update(
        f"mining_pipeline/methodology_data/{path.name}"
        for path in methodology.iterdir()
        if path.is_file()
    )
    return members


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
        missing = _expected_wheel_members() - set(archive.namelist())
    assert not missing, f"the wheel omits package files: {sorted(missing)}"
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
        (REPOSITORY_ROOT / "pyproject.toml").read_text(encoding="utf8")
    )["project"]["version"]
    script = f"""
from pathlib import Path
from importlib import metadata, resources
import json
import os
import mining_pipeline
from mining_pipeline.core.execution_policy import load_execution_policy
from mining_pipeline.core.methodology import (
    load_phase02_processing_contract,
    load_phase04_migration_contract,
)
from mining_pipeline.pipeline import _methodology_contract_identity

assert str(Path(mining_pipeline.__file__).resolve()).startswith(str(Path({target_repr}).resolve()))
load_execution_policy()
load_phase02_processing_contract()
load_phase04_migration_contract()
methodology_identity = _methodology_contract_identity(["00"])
assert mining_pipeline.__version__ == {expected_version!r}
distribution = metadata.distribution('mining-pipeline')
assert distribution.version == {expected_version!r}
assert 'visualization' in distribution.metadata.get_all('Provides-Extra')
products = resources.files('mining_pipeline.products')
assert 'const SceneInspection' in products.joinpath('scene_inspection.js').read_text(encoding='utf8')
assert '__CORE_DATA__' in products.joinpath('core_photo_review.html').read_text(encoding='utf8')
from mining_pipeline.products.scene_browser import render_scene_html
scene_html = render_scene_html({{}})
assert 'const SceneCamera' in scene_html and 'const SceneDrillLogs' in scene_html
from typer.testing import CliRunner
from click import unstyle
import typer.rich_utils
typer.rich_utils.FORCE_TERMINAL = {color!r}
typer.rich_utils.COLOR_SYSTEM = {"standard" if color else None!r}
entry = next(e for e in distribution.entry_points if e.name == 'mining-pipeline')
help_result = CliRunner().invoke(entry.load(), ['--help'], color={color!r})
assert help_result.exit_code == 0, help_result.output
assert 'run' in unstyle(help_result.output), help_result.output
normalization_help = CliRunner().invoke(entry.load(), ['normalize', '--help'], color={color!r})
assert normalization_help.exit_code == 0, normalization_help.output
if {color!r}:
    assert '\\x1b[' in normalization_help.output, normalization_help.output
from typer.main import get_command
normalize_command = get_command(entry.load()).commands['normalize']
domains = next(parameter for parameter in normalize_command.params if parameter.name == 'domain')
assert {{'ground-magnetics', 'magnetic-base'}} <= set(domains.type.choices)
sample_source = Path('sampling.csv')
sample_source.write_text('sample_id,easting,northing\\n001,500000,5100000\\n', encoding='utf8')
normalization_args = ['normalize', 'sampling', str(sample_source), '--cache-root', 'normalized-cli']
cli_normalized = CliRunner().invoke(entry.load(), normalization_args, color={color!r})
assert cli_normalized.exit_code == 0, cli_normalized.output
assert json.loads(cli_normalized.output)['tables']['samples'] == 1
if os.environ.get('MINING_PIPELINE_REQUIRE_NATIVE') == '1':
    from mining_pipeline.products.scene_viewer import open_scene
    native_source = Path('native-scene.json')
    native_source.write_text(json.dumps({{'epsg': 32649, 'origin': [500000, 5100000, 1500],
        'drillholes': [{{'id': 'SYNTHETIC-PLAN', 'kind': 'proposed', 'e': 500000, 'n': 5100000,
            'z': 1500, 'e1': 500000, 'n1': 5100000, 'z1': 1400, 'depth_m': 100,
            'path_basis': 'Synthetic straight design'}}]}}), encoding='utf8')
    open_scene(native_source, snapshot=Path('native-scene.png'))
    assert Path('native-scene.png').is_file()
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
    # CalledProcessError reports the whole script and hides the one assertion that broke.
    assert result.returncode == 0, (
        f"packaged-wheel smoke script failed (rc={result.returncode}):\n{result.stderr.strip()}"
    )
    assert len(result.stdout.strip()) == 64
