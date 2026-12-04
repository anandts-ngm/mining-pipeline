"""Tests for the reusable tracked-artifact and secret policy."""

from __future__ import annotations

import codecs
import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path, PurePosixPath

import pytest

from tests.repository_policy import (
    APPROVED_SYNTHETIC_FIXTURES,
    artifact_violations,
    node_toolchain_violations,
    repository_policy_violations,
    secret_findings,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
LOCAL_ONLY_PATHS = (
    "AGENTS.md",
    "agents.md",
    "AgEnTs.Md",
    "AGENTS.override.md",
    "agents.override.md",
    "CLAUDE.md",
    "claude.md",
    "CLAUDE.local.md",
    "claude.local.md",
    "architecture.md",
    "Architecture.MD",
    ".agents/instructions.md",
    ".claude/settings.json",
    ".codex/config.toml",
    ".aws/config",
    ".azure/profile.json",
    ".ssh/config",
    ".gnupg/trustdb.gpg",
    "private/notes.md",
    "secrets/settings.json",
    "credentials/account.json",
    "settings.local.json",
    "oauth.json",
    "oauth-client.json",
    "client_secret.json",
    "client_secret_client.json",
    "report.pdf",
)
#: The npm project that compiles the 3-D viewer's TypeScript: tracked and permitted.
VIEWER_TOOLCHAIN_FILES = ("package.json", "package-lock.json", "tsconfig.json", ".npmrc")
#: Licence configurations, private only in the root's ``config/``; its ``methodology/`` is shared.
LOCAL_CONFIGURATION_PATHS = (
    "config/areas/nergui_undur.json",
    "config/nergui_undur_register.csv",
    "config/drilling/nudengiin_khar_tsagaan_del_targeting.json",
    "config/geophysics/nudengiin_khar_ip.json",
)


def test_reusable_policy_accepts_current_tracked_repository() -> None:
    violations = repository_policy_violations(REPOSITORY_ROOT)
    assert not violations, "repository policy violations:\n" + "\n".join(violations)


def test_gitignore_keeps_private_files_local_and_project_files_trackable(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / ".gitignore").write_bytes((REPOSITORY_ROOT / ".gitignore").read_bytes())
    ignored = {
        *(prefix + path for prefix in ("", "nested/") for path in LOCAL_ONLY_PATHS),
        *LOCAL_CONFIGURATION_PATHS,
        "node_modules/typescript/package.json",
        "nested/.npmrc",
    }
    allowed = {
        ".env.example",
        "nested/.env.example",
        "config/methodology/execution_policy.json",
        "config/methodology/mineral_systems.json",
        "nested/config/areas/fixture.json",
        "src/mining_pipeline/core/logins.py",
        *VIEWER_TOOLCHAIN_FILES,
        "src/mining_pipeline/products/viewer/scene_page.ts",
        "src/mining_pipeline/products/viewer/scene_page.js",
    }
    result = subprocess.run(
        [
            "git",
            "-c",
            "core.ignoreCase=false",
            "-c",
            "core.excludesFile=",
            "check-ignore",
            "--no-index",
            "--stdin",
            "-z",
        ],
        cwd=tmp_path,
        input=("\0".join(sorted(ignored | allowed)) + "\0").encode("utf-8"),
        capture_output=True,
        check=True,
    )
    assert set(result.stdout.decode("utf-8").rstrip("\0").split("\0")) == ignored


@pytest.mark.parametrize("prefix", ["", "nested/"])
@pytest.mark.parametrize("path", LOCAL_ONLY_PATHS)
def test_private_file_policy_covers_root_and_nested_paths(prefix: str, path: str) -> None:
    candidate = PurePosixPath(prefix + path)
    assert artifact_violations(REPOSITORY_ROOT, (candidate,)) == (str(candidate),)


def test_only_the_methodology_of_the_root_configuration_is_shared() -> None:
    private = tuple(PurePosixPath(path) for path in LOCAL_CONFIGURATION_PATHS)
    assert artifact_violations(REPOSITORY_ROOT, private) == tuple(map(str, private))
    shared = (
        PurePosixPath("config/methodology/execution_policy.json"),
        PurePosixPath("nested/config/areas/fixture.json"),
    )
    assert artifact_violations(REPOSITORY_ROOT, shared) == ()


#: The GitHub Actions workflow, kept in the GitHub repository only, and the GitLab pipeline.
GITHUB_WORKFLOW = REPOSITORY_ROOT / ".github/workflows/ci.yml"
GITLAB_PIPELINE = REPOSITORY_ROOT / ".gitlab-ci.yml"


@pytest.fixture
def github_workflow() -> str:
    if not GITHUB_WORKFLOW.is_file():
        pytest.skip("the GitHub workflow is kept in the GitHub repository only")
    return GITHUB_WORKFLOW.read_text(encoding="utf8")


def test_yaml_is_reserved_for_ci_pipeline_syntax() -> None:
    output = subprocess.check_output(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=REPOSITORY_ROOT,
    )
    paths = {
        PurePosixPath(value)
        for value in output.decode("utf-8").split("\0")
        if value
        and PurePosixPath(value).suffix.casefold() in {".yaml", ".yml"}
        and (REPOSITORY_ROOT / value).is_file()
    }

    assert PurePosixPath(".gitlab-ci.yml") in paths
    assert all(
        path == PurePosixPath(".gitlab-ci.yml") or path.parent == PurePosixPath(".github/workflows")
        for path in paths
    )


def test_ci_test_targets_still_exist() -> None:
    workflows = [GITLAB_PIPELINE]
    if GITHUB_WORKFLOW.parent.is_dir():
        workflows += [p for p in GITHUB_WORKFLOW.parent.iterdir() if p.suffix in {".yml", ".yaml"}]
    missing = []
    for workflow in workflows:
        for target in re.findall(r"(?<![\w/])tests/[\w./:-]+", workflow.read_text(encoding="utf8")):
            path = target.split("::", 1)[0]
            if not (REPOSITORY_ROOT / path).exists():
                missing.append(f"{workflow.name}: {target}")
    assert not missing, "CI references deleted test targets: " + ", ".join(missing)


def _gitlab_pipeline() -> dict:
    import yaml

    return yaml.load(GITLAB_PIPELINE.read_text(encoding="utf8"), Loader=yaml.BaseLoader)


def test_gitlab_jobs_run_on_the_workstation_on_the_one_declared_python() -> None:
    import tomllib

    pipeline = _gitlab_pipeline()
    jobs = {
        name: job for name, job in pipeline.items() if isinstance(job, dict) and "script" in job
    }
    assert set(jobs) == {"check", "test", "pydantic-floor"}
    assert pipeline[".workstation"]["tags"] == ["windows", "mining-engine"]
    assert all(
        ".workstation" in ([job["extends"]] if isinstance(job["extends"], str) else job["extends"])
        for job in jobs.values()
    )
    project = tomllib.loads((REPOSITORY_ROOT / "pyproject.toml").read_text(encoding="utf8"))
    supported = re.fullmatch(r">=3\.(\d+),<3\.\d+", project["project"]["requires-python"])
    assert supported is not None
    assert pipeline["variables"]["UV_PYTHON"] == f"3.{supported.group(1)}"
    # Pipelines run for the default branch only, pushed, scheduled or started by hand, never
    # for another branch or a merge request from a fork, which would run its code on the
    # workstation.
    sources = [rule["if"] for rule in pipeline["workflow"]["rules"]]
    assert sources == ["$CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH"]
    # The pinned uv is installed unmanaged, so it leaves the runner account's own uv receipt
    # and PATH alone.
    install = "\n".join(pipeline[".workstation"]["before_script"])
    assert "UV_UNMANAGED_INSTALL" in install and "UV_INSTALL_DIR" not in install


def test_gitlab_pipeline_preserves_capabilities_and_exact_wheel_validation() -> None:
    pipeline = GITLAB_PIPELINE.read_text(encoding="utf8")
    for required in (
        "uv lock --check",
        "uv sync --locked --all-extras",
        "pip-audit --no-deps --disable-pip",
        'MINING_PIPELINE_REQUIRE_BROWSER: "1"',
        'MINING_PIPELINE_REQUIRE_BASH: "1"',
        "python -m pytest -q -n 8",
        "--cov=mining_pipeline --cov-branch",
        "uv run --no-sync ruff check .",
        "uv run --no-sync ruff format --check .",
        "uv run --no-sync ty check",
        "python -m build --wheel --no-isolation",
        "tests/test_wheel_prompts.py",
        "tests/test_network_policy.py",
        "MINING_PIPELINE_TEST_WHEEL_SHA256",
        "git diff --check",
    ):
        assert required in pipeline, required
    jobs = _gitlab_pipeline()
    for name in ("test", "pydantic-floor"):
        script = "\n".join(jobs[name]["script"])
        assert "MINING_PIPELINE_TEST_WHEEL" in script and "tests/test_wheel_prompts.py" in script


def test_gitlab_quick_checks_run_on_every_pipeline_and_the_full_suite_on_schedule_or_by_hand() -> (
    None
):
    # A push to main occupies the workstation only for the quick checks; the suite, the wheel
    # and the dependency floor run nightly and when a pipeline is started by hand.
    pipeline = _gitlab_pipeline()
    check = pipeline["check"]
    assert "rules" not in check and check["extends"] == ".workstation"
    script = "\n".join(check["script"])
    for required in (
        "uv lock --check",
        "pip-audit --no-deps --disable-pip",
        "uv run --no-sync ruff check .",
        "uv run --no-sync ruff format --check .",
        "uv run --no-sync ty check",
        "git diff --check",
    ):
        assert required in script, required
    assert "pytest" not in script
    assert [rule["if"] for rule in pipeline[".full"]["rules"]] == [
        '$CI_PIPELINE_SOURCE == "schedule"',
        '$CI_PIPELINE_SOURCE == "web"',
    ]
    for name in ("test", "pydantic-floor"):
        assert pipeline[name]["extends"] == [".workstation", ".full"]


def test_gitlab_pipeline_creates_the_parent_of_the_pytest_base_directory() -> None:
    # With workers, pytest creates --basetemp without its parents and stops with an internal
    # error when the parent is missing.
    script = _gitlab_pipeline()["test"]["script"]
    base = next(
        i for i, line in enumerate(script) if "--basetemp=$env:CI_BUILDS_DIR\\.pytest\\" in line
    )
    assert 'New-Item -ItemType Directory -Force "$env:CI_BUILDS_DIR\\.pytest"' in script[base - 1]


def test_gitlab_pipeline_copies_licence_configurations_but_not_the_methodology() -> None:
    script = "\n".join(_gitlab_pipeline()["test"]["script"])
    assert "MINING_PIPELINE_LICENCE_CONFIG" in script
    assert 'Where-Object Name -ne "methodology"' in script
    assert script.index("MINING_PIPELINE_LICENCE_CONFIG") < script.index("python -m pytest -q -n 8")


#: The viewer's TypeScript checks, in the order CI runs them: the pinned compiler, its types, a
#: rebuild and a rebuild of the vendored three.js, then any change to the committed JavaScript or
#: a built file left uncommitted.
VIEWER_TYPESCRIPT_CHECKS = (
    "npm ci --ignore-scripts",
    "npm run typecheck",
    "npm run build",
    "npm run vendor",
    "git diff --exit-code -- src/mining_pipeline/products/viewer",
    "git ls-files --others --exclude-standard -- src/mining_pipeline/products/viewer",
)


def _in_order(script: str, steps: tuple[str, ...]) -> bool:
    positions = [script.find(step) for step in steps]
    return -1 not in positions and positions == sorted(positions)


def test_gitlab_quick_checks_compare_the_viewer_javascript_with_its_typescript() -> None:
    pipeline = _gitlab_pipeline()
    assert _in_order("\n".join(pipeline["check"]["script"]), VIEWER_TYPESCRIPT_CHECKS)
    # The suite's own up-to-date test compiles with the same pinned compiler.
    test = "\n".join(pipeline["test"]["script"])
    assert _in_order(test, ("npm ci --ignore-scripts", "python -m pytest -q -n 8"))


@pytest.mark.parametrize(
    ("files", "unpaired"),
    [
        (("scene_page.ts", "scene_page.js", "globals.d.ts"), None),
        (("scene_page.ts", "scene_page.js", "vendor_three.js"), None),
        (("scene_page.ts", "scene_page.js", "vendor_other.js"), "vendor_other.js"),
        (("scene_page.ts", "scene_page.js", "scene_old.js"), "scene_old.js"),
        (("scene_page.ts", "scene_page.js", "scene_new.ts"), "scene_new.ts"),
    ],
)
def test_gitlab_quick_checks_refuse_a_viewer_script_without_its_pair(
    tmp_path: Path, files: tuple[str, ...], unpaired: str | None
) -> None:
    # The quick checks run no tests, so the pair check is a step of its own; it is run here as the
    # runner runs it, in PowerShell, against a viewer folder of the files given.
    pwsh = shutil.which("pwsh")
    if pwsh is None:
        pytest.skip("PowerShell 7 (pwsh), which runs the GitLab steps, is not on PATH")
    script = _gitlab_pipeline()["check"]["script"]
    step = next(line for line in script if "viewer scripts without their .ts or .js" in line)
    assert script.index(step) < script.index("npm ci --ignore-scripts")
    viewer = tmp_path / "src" / "mining_pipeline" / "products" / "viewer"
    viewer.mkdir(parents=True)
    for name in files:
        (viewer / name).write_text("// script\n", encoding="utf-8")

    result = subprocess.run(
        [pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", step],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
    )

    if unpaired is None:
        assert result.returncode == 0, result.stdout + result.stderr
    else:
        assert result.returncode != 0
        assert f"viewer scripts without their .ts or .js: {unpaired}" in result.stdout + (
            result.stderr
        )


def test_github_ci_compares_the_viewer_javascript_with_its_typescript_before_the_suite(
    github_workflow: str,
) -> None:
    job = re.search(
        r"^  test:\n(.*?)(?=^  [\w-]+:\n|\Z)", github_workflow, re.MULTILINE | re.DOTALL
    )
    assert job is not None
    assert _in_order(job.group(1), (*VIEWER_TYPESCRIPT_CHECKS, "python -m pytest -q -n"))


def test_node_toolchain_is_the_pinned_packages_alone() -> None:
    assert node_toolchain_violations(REPOSITORY_ROOT) == ()
    assert all(
        artifact_violations(REPOSITORY_ROOT, (PurePosixPath(name),)) == ()
        for name in VIEWER_TOOLCHAIN_FILES
    )


NPM_CONFIGURATION_TEXT = (REPOSITORY_ROOT / ".npmrc").read_text(encoding="utf-8")


def _node_toolchain(
    tmp_path: Path,
    manifest: dict,
    lock: dict,
    *,
    track: bool = True,
    npmrc: str | None = NPM_CONFIGURATION_TEXT,
) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "package.json").write_text(json.dumps(manifest), encoding="utf-8")
    (tmp_path / "package-lock.json").write_text(json.dumps(lock), encoding="utf-8")
    if npmrc is not None:
        (tmp_path / ".npmrc").write_text(npmrc, encoding="utf-8")
        subprocess.run(["git", "add", ".npmrc"], cwd=tmp_path, check=True)
    if track:
        subprocess.run(["git", "add", "package-lock.json"], cwd=tmp_path, check=True)
    return tmp_path


def _toolchain_change(change: str, manifest: dict, lock: dict) -> None:
    packages = lock["packages"]
    compiler = packages["node_modules/typescript"]
    if change == "range":
        manifest["devDependencies"]["typescript"] = "^" + compiler["version"]
    elif change == "second dependency":
        manifest["dependencies"] = {"left-pad": "1.3.0"}
    elif change == "second development tool":
        manifest["devDependencies"]["prettier"] = "3.6.2"
    elif change == "install script":
        manifest["scripts"]["postinstall"] = "node fetch.js"
    elif change == "published":
        manifest.pop("private")
    elif change == "other package locked":
        packages["node_modules/left-pad"] = dict(compiler)
    elif change == "other registry":
        compiler["resolved"] = compiler["resolved"].replace("registry.npmjs.org", "example.org")
    elif change == "no integrity":
        compiler.pop("integrity")
    elif change == "stale lock":
        packages[""]["devDependencies"] = {"typescript": "6.0.3"}
    elif change == "range on three":
        manifest["devDependencies"]["three"] = "^0.187.0"
    elif change == "dependency nothing asks for":
        packages["node_modules/@types/three"]["dependencies"].pop("meshoptimizer")
    elif change == "platform binary everywhere":
        packages["node_modules/@esbuild/win32-x64"].pop("optional")
    elif change == "platform binary of another version":
        packages["node_modules/@esbuild/win32-x64"]["version"] = "0.28.1"
    elif change == "install script beyond esbuild":
        packages["node_modules/three"]["hasInstallScript"] = True


@pytest.mark.parametrize(
    "change",
    [
        "range",
        "second dependency",
        "second development tool",
        "install script",
        "published",
        "other package locked",
        "range on three",
        "dependency nothing asks for",
        "platform binary everywhere",
        "platform binary of another version",
        "install script beyond esbuild",
        "other registry",
        "no integrity",
        "stale lock",
    ],
)
def test_node_toolchain_policy_refuses_any_other_dependency_or_source(
    tmp_path: Path, change: str
) -> None:
    manifest = json.loads((REPOSITORY_ROOT / "package.json").read_text(encoding="utf-8"))
    lock = json.loads((REPOSITORY_ROOT / "package-lock.json").read_text(encoding="utf-8"))
    assert node_toolchain_violations(_node_toolchain(tmp_path / "valid", manifest, lock)) == ()
    _toolchain_change(change, manifest, lock)
    assert node_toolchain_violations(_node_toolchain(tmp_path / "changed", manifest, lock))


def _swap_compiler_tarball(lock: dict) -> None:
    # Another package's tarball, from the registry the policy trusts.
    lock["packages"]["node_modules/typescript"]["resolved"] = (
        "https://registry.npmjs.org/left-pad/-/left-pad-1.3.0.tgz"
    )


def _swap_platform_tarball(lock: dict) -> None:
    packages = lock["packages"]
    packages["node_modules/@typescript/typescript-win32-x64"]["resolved"] = packages[
        "node_modules/@typescript/typescript-linux-x64"
    ]["resolved"]


@pytest.mark.parametrize(
    ("change", "violation"),
    [
        (
            _swap_compiler_tarball,
            "resolves node_modules/typescript to "
            "'https://registry.npmjs.org/left-pad/-/left-pad-1.3.0.tgz', not "
            "https://registry.npmjs.org/typescript/-/typescript-7.0.2.tgz",
        ),
        (
            _swap_platform_tarball,
            "resolves node_modules/@typescript/typescript-win32-x64 to "
            "'https://registry.npmjs.org/@typescript/typescript-linux-x64/-/"
            "typescript-linux-x64-7.0.2.tgz'",
        ),
        (
            lambda lock: lock["packages"]["node_modules/typescript"].update(name="left-pad"),
            "installs left-pad as node_modules/typescript",
        ),
        (
            lambda lock: lock["packages"]["node_modules/typescript"].update(hasInstallScript=True),
            "records an install script for node_modules/typescript",
        ),
        (
            lambda lock: lock["packages"][""].update(hasInstallScript=True),
            "records an install script for the root",
        ),
    ],
    ids=[
        "compiler tarball swapped",
        "platform tarball swapped",
        "aliased package",
        "package install script",
        "root install script",
    ],
)
def test_node_toolchain_policy_holds_each_lock_entry_to_its_own_tarball_without_scripts(
    tmp_path: Path, change, violation: str
) -> None:
    manifest = json.loads((REPOSITORY_ROOT / "package.json").read_text(encoding="utf-8"))
    lock = json.loads((REPOSITORY_ROOT / "package-lock.json").read_text(encoding="utf-8"))
    assert lock["packages"]["node_modules/typescript"]["version"] == "7.0.2"
    change(lock)

    violations = node_toolchain_violations(_node_toolchain(tmp_path, manifest, lock))

    assert [found for found in violations if violation in found], violations


@pytest.mark.parametrize(
    ("npmrc", "violation"),
    [
        (None, ".npmrc is missing"),
        ("ignore-scripts=false\n", ".npmrc must set ignore-scripts=true alone"),
        (
            NPM_CONFIGURATION_TEXT + "registry=https://example.org/\n",
            ".npmrc must set ignore-scripts=true alone",
        ),
    ],
    ids=["missing", "scripts allowed", "registry named"],
)
def test_node_toolchain_policy_requires_npm_to_run_no_install_scripts(
    tmp_path: Path, npmrc: str | None, violation: str
) -> None:
    manifest = json.loads((REPOSITORY_ROOT / "package.json").read_text(encoding="utf-8"))
    lock = json.loads((REPOSITORY_ROOT / "package-lock.json").read_text(encoding="utf-8"))

    violations = node_toolchain_violations(_node_toolchain(tmp_path, manifest, lock, npmrc=npmrc))

    assert violations == (violation,)
    # Only the root's own configuration is trackable; elsewhere an .npmrc may hold a token.
    assert artifact_violations(REPOSITORY_ROOT, (PurePosixPath("tools/.npmrc"),)) == (
        "tools/.npmrc",
    )


def test_node_toolchain_policy_requires_a_tracked_lockfile(tmp_path: Path) -> None:
    manifest = json.loads((REPOSITORY_ROOT / "package.json").read_text(encoding="utf-8"))
    lock = json.loads((REPOSITORY_ROOT / "package-lock.json").read_text(encoding="utf-8"))
    untracked = _node_toolchain(tmp_path, manifest, lock, track=False)
    assert node_toolchain_violations(untracked) == ("package-lock.json is not tracked",)
    (untracked / "package-lock.json").unlink()
    assert node_toolchain_violations(untracked) == ("package-lock.json is missing",)


def test_ci_targets_windows_on_the_one_declared_python(github_workflow: str) -> None:
    import tomllib

    workflow = github_workflow
    runners = re.findall(r"^\s+runs-on: (.+)$", workflow, re.MULTILINE)
    # Every job runs on the workstation unless the repository variable names hosted runners.
    assert runners and set(runners) == {
        "${{ fromJSON(vars.CI_RUNS_ON || "
        '\'["self-hosted", "Windows", "X64", "mining-pipeline"]\') }}'
    }
    # On a self-hosted runner an explicit cache request uploads the machine's whole uv cache.
    assert "enable-cache" not in workflow
    project = tomllib.loads((REPOSITORY_ROOT / "pyproject.toml").read_text(encoding="utf8"))
    declared = project["project"]["requires-python"]
    supported = re.fullmatch(r">=3\.(\d+),<3\.(\d+)", declared)
    assert supported is not None, f"requires-python should pin one minor version: {declared}"
    assert int(supported.group(2)) == int(supported.group(1)) + 1, declared
    # Every CI job runs the interpreter the project declares, and only that one.
    assert set(re.findall(r'python-version: "([0-9.]+)"', workflow)) == {f"3.{supported.group(1)}"}
    assert "matrix" not in workflow
    assert "shell: pwsh" in workflow
    assert "unshare --net" not in workflow
    assert "MINING_PIPELINE_PROCESS_NETWORK_ISOLATED" not in workflow


def test_production_desktop_runner_accepts_only_main_branch_validation(
    github_workflow: str,
) -> None:
    import yaml

    workflow = yaml.load(github_workflow, Loader=yaml.BaseLoader)
    triggers = workflow["on"]
    assert not {"pull_request", "pull_request_target", "workflow_run"} & triggers.keys()
    assert triggers["push"]["branches"] == ["main"]
    assert {"workflow_dispatch", "schedule"} <= triggers.keys()
    for job in workflow["jobs"].values():
        assert "github.ref == 'refs/heads/main'" in job["if"]


def test_ci_actions_use_immutable_commit_references(github_workflow: str) -> None:
    workflow = github_workflow
    actions = re.findall(r"^\s+(?:- )?uses: (\S+)", workflow, re.MULTILINE)
    assert actions and all(re.fullmatch(r"[^@]+@[0-9a-f]{40}", action) for action in actions)


def test_windows_ci_preserves_capabilities_and_exact_wheel_validation(
    github_workflow: str,
) -> None:
    workflow = github_workflow
    for required in (
        "uv lock --check",
        "uv sync --locked --all-extras",
        "pip-audit --no-deps --disable-pip",
        'MINING_PIPELINE_REQUIRE_BROWSER: "1"',
        'MINING_PIPELINE_REQUIRE_BASH: "1"',
        "python -m pytest -q -n ${{ vars.CI_PYTEST_WORKERS || (vars.CI_RUNS_ON && 2) || 8 }}",
        # Hosted runners get the time two cores need; a stalled workstation run stops sooner.
        "timeout-minutes: ${{ vars.CI_RUNS_ON && 90 || 60 }}",
        "timeout-minutes: ${{ vars.CI_RUNS_ON && 45 || 20 }}",
        "python -m build --wheel --no-isolation",
        "tests/test_wheel_prompts.py",
        "tests/test_network_policy.py",
        "MINING_PIPELINE_TEST_WHEEL_SHA256",
        "needs: [test, pydantic-floor]",
    ):
        assert required in workflow, required
    for job_name in ("test", "pydantic-floor"):
        job = re.search(
            rf"^  {job_name}:\n(.*?)(?=^  [\w-]+:\n|\Z)",
            workflow,
            re.MULTILINE | re.DOTALL,
        )
        assert job is not None
        for required in (
            "assert len(wheels) == 1, wheels",
            "wheel = wheels[0].resolve()",
            "hashlib.sha256(wheel.read_bytes()).hexdigest()",
            "stream.write(f'MINING_PIPELINE_TEST_WHEEL={wheel}",
            "stream.write(f'MINING_PIPELINE_TEST_WHEEL_SHA256={digest}",
            "tests/test_wheel_prompts.py",
        ):
            assert required in job.group(1), (job_name, required)
    assert "export MINING_PIPELINE_TEST_WHEEL" not in workflow


@pytest.mark.parametrize(
    "path",
    [
        "raw/map.gpkg",
        "raw/image.tif",
        "raw/image.hdf",
        "raw/boundary.kmz",
        "raw/boundary.kml",
        "raw/raster.img",
        "raw/raster.aux.xml",
        "raw/raster.ovr",
        "raw/raster.tfw",
        "raw/raster.jgw",
        "raw/raster.rpc",
        "raw/raster.eph",
        "raw/ortho.avif",
        "raw/vector.prj",
        "raw/vector.shp.xml",
        "docs/project.docx",
        "docs/project.xlsx",
        "runtime/project.qgz",
        "runtime/project.qgs",
        "runtime/project.qml",
        "runtime/cloud.las",
        "runtime/cloud.laz",
        "runtime/cloud.copc.laz",
        "runtime/cloud.e57",
        "runtime/jobs.sqlite",
        "runtime/jobs.duckdb",
        "response-store.jsonl",
        "job-database.json",
        "credentials.json",
        "certificate.crt",
        "private.key",
        "private.ppk",
        "node_modules/typescript/package.json",
    ],
)
def test_complete_forbidden_artifact_set_is_centralized(path: str) -> None:
    candidate = PurePosixPath(path)
    assert artifact_violations(REPOSITORY_ROOT, (candidate,)) == (path,)


@pytest.mark.parametrize(
    "path",
    [
        "data/raw.bin",
        "outputs/result.txt",
        "control/state.json",
        "runs/run.json",
        "evidence-authority/evidence_manifest.json",
        "private_evaluations/case.json",
        "qgis_runtime/state.txt",
        "rendered_tiles/tile.txt",
        ".codex-local/audit.md",
    ],
)
def test_control_runtime_and_private_roots_are_forbidden(path: str) -> None:
    assert artifact_violations(REPOSITORY_ROOT, (PurePosixPath(path),)) == (path,)


def test_fixture_exceptions_are_exact_not_directory_wide() -> None:
    assert not APPROVED_SYNTHETIC_FIXTURES
    path = PurePosixPath("tests/fixtures/synthetic/arbitrary.gpkg")
    assert artifact_violations(REPOSITORY_ROOT, (path,)) == (str(path),)


def test_fixture_hash_exceptions_reject_changed_bytes_and_symlinks(tmp_path, monkeypatch):
    import hashlib

    from tests import repository_policy

    relative = PurePosixPath("tests/fixtures/example.csv")
    candidate = tmp_path / relative
    candidate.parent.mkdir(parents=True)
    original = b"x,y\n1,2\n"
    candidate.write_bytes(original)
    monkeypatch.setattr(
        repository_policy,
        "APPROVED_SYNTHETIC_FIXTURES",
        {relative: hashlib.sha256(original).hexdigest()},
    )
    assert artifact_violations(tmp_path, (relative,)) == ()
    candidate.write_bytes(b"changed")
    assert artifact_violations(tmp_path, (relative,)) == (str(relative),)
    candidate.unlink()
    outside = tmp_path / "outside.csv"
    outside.write_bytes(original)
    try:
        candidate.symlink_to(outside)
    except OSError:
        pytest.skip("this platform cannot create file symlinks")
    assert artifact_violations(tmp_path, (relative,)) == (str(relative),)


@pytest.mark.parametrize(
    "name",
    [
        "OPENAI_API_KEY",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "CLIENT_SECRET",
        "ACCESS_TOKEN",
        "AUTH_TOKEN",
        "PASSWORD",
        "vendor.CLIENT_SECRET",
    ],
)
def test_representative_namespaced_secret_assignments_are_detected(
    tmp_path: Path, name: str
) -> None:
    path = tmp_path / "unknown.extension"
    path.write_text(name + "=" + "sensitive_value_123456", encoding="utf-8")
    assert "suspicious secret assignment" in secret_findings(path)


def test_environment_key_lookup_is_not_mistaken_for_a_stored_secret(tmp_path: Path) -> None:
    path = tmp_path / "provider.py"
    path.write_text(
        'api_key = os.environ.get("OPENAI_API_KEY")\n',
        encoding="utf-8",
    )
    assert "suspicious secret assignment" not in secret_findings(path)


@pytest.mark.parametrize(
    "token",
    [
        "sk-" + "A" * 30,
        "ghp_" + "A" * 35,
        "glpat-" + "A" * 24,
        "hf_" + "A" * 24,
        "xoxb-" + "A" * 24,
        "AIza" + "A" * 35,
        "AKIA" + "A" * 16,
    ],
)
def test_common_provider_token_formats_are_detected(tmp_path: Path, token: str) -> None:
    path = tmp_path / "token.txt"
    path.write_text("value: " + token, encoding="utf-8")
    assert secret_findings(path)


@pytest.mark.parametrize(
    "header",
    [
        "PRIVATE KEY",
        "RSA PRIVATE KEY",
        "EC PRIVATE KEY",
        "DSA PRIVATE KEY",
        "OPENSSH PRIVATE KEY",
        "ENCRYPTED PRIVATE KEY",
        "PGP PRIVATE KEY BLOCK",
        "PuTTY-User-Key-File-3: ssh-rsa",
    ],
)
def test_private_key_forms_are_detected(tmp_path: Path, header: str) -> None:
    path = tmp_path / "key.unknown"
    text = header if header.startswith("PuTTY") else "-----BEGIN " + header + "-----"
    path.write_text(text + "\nsynthetic", encoding="utf-8")
    assert any("private key" in finding.casefold() for finding in secret_findings(path))


@pytest.mark.parametrize(
    ("encoding", "bom"),
    [
        ("utf-8", b""),
        ("utf-16-le", codecs.BOM_UTF16_LE),
        ("utf-16-be", codecs.BOM_UTF16_BE),
    ],
)
def test_utf8_and_bom_marked_utf16_are_scanned(tmp_path: Path, encoding: str, bom: bytes) -> None:
    path = tmp_path / "encoded.noextension"
    text = "CLIENT" + "_SECRET=" + "sensitive_value_123456"
    path.write_bytes(bom + text.encode(encoding))
    assert "suspicious secret assignment" in secret_findings(path)


def test_text_like_file_with_invalid_utf8_fails_closed(tmp_path: Path) -> None:
    path = tmp_path / "malformed.noextension"
    path.write_bytes(b"ordinary text followed by invalid UTF-8: \xff")
    assert secret_findings(path) == ("unscannable text encoding",)


def test_docx_text_members_are_secret_scanned(tmp_path: Path) -> None:
    path = tmp_path / "methodology.docx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "word/document.xml",
            "<w:document>CLIENT_SE" + "CRET=sensitive_value_123456</w:document>",
        )
    assert "suspicious secret assignment" in secret_findings(path)


def test_invalid_docx_fails_closed_for_secret_scanning(tmp_path: Path) -> None:
    path = tmp_path / "methodology.docx"
    path.write_bytes(b"not a valid package")
    assert secret_findings(path) == ("unscannable text encoding",)


@pytest.mark.parametrize("name", ["AGENTS.md", ".env.example", "notes.md", "file.weird"])
def test_every_text_filename_is_scanned(tmp_path: Path, name: str) -> None:
    path = tmp_path / name
    path.write_text("API" + "_KEY=" + "sensitive_value_123456", encoding="utf-8")
    assert "suspicious secret assignment" in secret_findings(path)


def test_large_text_and_chunk_boundary_secrets_are_streamed(tmp_path: Path) -> None:
    path = tmp_path / "large.noextension"
    prefix = "x" * (64 * 1024 - 3) + "\n"
    path.write_text(
        prefix + "OPENAI" + "_API_KEY=" + "sensitive_value_123456",
        encoding="utf-8",
    )
    assert "suspicious secret assignment" in secret_findings(path)


@pytest.mark.parametrize(
    "text",
    [
        '{"CLIENT_SE' + 'CRET": "value with spaces and !@#$%^&* punctuation"}',
        "'PASS" + "WORD': 'value with spaces and !@#$%^&* punctuation'",
        "export ACCESS_TO" + 'KEN="value with spaces and !@#$%^&* punctuation"',
        "$env:OPENAI_API" + "_KEY = 'value with spaces and !@#$%^&* punctuation'",
    ],
)
def test_quoted_structured_shell_and_powershell_assignments_are_detected(
    tmp_path: Path,
    text: str,
) -> None:
    path = tmp_path / "assignment.unknown"
    path.write_text(text, encoding="utf-8")
    assert "suspicious secret assignment" in secret_findings(path)


def test_genuine_multi_megabyte_unknown_text_is_streamed(tmp_path: Path) -> None:
    path = tmp_path / "large.unknown"
    path.write_text(
        "x" * (1024 * 1024 + 127) + "\nCLIENT_SE" + "CRET=sensitive_value_123456",
        encoding="utf-8",
    )
    assert path.stat().st_size > 1024 * 1024
    assert "suspicious secret assignment" in secret_findings(path)


@pytest.mark.parametrize(
    ("encoding", "bom"),
    [("utf-16-le", codecs.BOM_UTF16_LE), ("utf-16-be", codecs.BOM_UTF16_BE)],
)
def test_utf16_secret_crossing_raw_stream_boundary_is_detected(
    tmp_path: Path,
    encoding: str,
    bom: bytes,
) -> None:
    path = tmp_path / "boundary.unknown"
    prefix = "x" * 32762 + "\n"
    payload_text = "OPENAI_API" + "_KEY=sensitive_value_123456"
    payload = bom + (prefix + payload_text).encode(encoding)
    path.write_bytes(payload)
    boundary = 64 * 1024
    secret_start = len(bom) + len(prefix.encode(encoding))
    assert secret_start < boundary < secret_start + len(payload_text.encode(encoding))
    assert "suspicious secret assignment" in secret_findings(path)


@pytest.mark.parametrize(
    "forced_path",
    [
        "raw/forced.geojson",
        "runtime/forced.txt",
        "logs/forced.txt",
        "build/forced.txt",
        "dist/forced.txt",
        "cache/forced.txt",
        "photos/forced.jpg",
        "imagery/forced.avif",
        "gis/forced.prj",
        "qgis/forced.qgs",
        "response-store.jsonl",
        "job-store.duckdb",
        "AGENTS.md",
        "nested/agents.override.md",
        "nested/CLAUDE.local.md",
        ".claude/settings.json",
        "nested/.aws/config",
        "private/notes.md",
        "nested/settings.local.json",
        "oauth-client.json",
        "nested/client_secret_client.json",
        "reports/project.pdf",
        "node_modules/typescript/package.json",
    ],
)
def test_force_added_artifacts_are_found_end_to_end_in_temporary_git_repository(
    tmp_path: Path,
    forced_path: str,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repository, check=True)
    (repository / ".gitignore").write_text("*\n", encoding="utf-8")
    candidate = repository / forced_path
    candidate.parent.mkdir(parents=True, exist_ok=True)
    candidate.write_text("synthetic policy probe", encoding="utf-8")
    subprocess.run(
        ["git", "add", "-f", ".gitignore", forced_path],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    )
    violations = repository_policy_violations(repository)
    assert forced_path in violations


def test_binary_file_is_not_misdecoded_as_text(tmp_path: Path) -> None:
    path = tmp_path / "binary.bin"
    path.write_bytes(b"\0API" + b"_KEY=" + b"sensitive_value_123456")
    assert secret_findings(path) == ()
