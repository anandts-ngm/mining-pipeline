"""Whitebox discovery must not provision software or launch a browser."""

from __future__ import annotations

import hashlib
import io
import os
import urllib.error
import urllib.request
import webbrowser
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mining_pipeline.core.terrain import hydrology


def _wrapper(monkeypatch, package: Path):
    calls = []

    class WhiteboxTools:
        def __init__(self):
            calls.append("constructor")
            self.exe_path = str(package)
            self.verbose = True
            if "WBT_PATH" not in os.environ:
                if not (package / "WBT").is_dir():
                    calls.extend(("network download", "browser open"))
                if not (package / "testdata").is_dir():
                    calls.append("example data download")

        def set_whitebox_dir(self, directory):
            self.exe_path = directory

    monkeypatch.setattr(
        hydrology,
        "import_module",
        lambda _name: SimpleNamespace(
            __file__=str(package / "__init__.py"), WhiteboxTools=WhiteboxTools
        ),
    )
    return calls


@pytest.mark.parametrize("missing", ["binary", "WBT", "testdata", "all"])
def test_discovery_leaves_incomplete_installation_unavailable_and_untouched(
    tmp_path, monkeypatch, missing
):
    package = tmp_path / "package"
    package.mkdir()
    if missing not in ("binary", "all"):
        (package / "whitebox_tools.exe").write_bytes(b"existing test executable")
    for directory in ("WBT", "testdata"):
        if missing not in (directory, "all"):
            (package / directory).mkdir()
    monkeypatch.delenv("WBT_PATH", raising=False)
    calls = _wrapper(monkeypatch, package)
    before = sorted(path.relative_to(package) for path in package.rglob("*"))

    assert hydrology.find_whitebox() is None
    assert calls == []
    assert sorted(path.relative_to(package) for path in package.rglob("*")) == before
    assert "WBT_PATH" not in os.environ


def test_discovery_keeps_complete_existing_installation_functional(tmp_path, monkeypatch):
    package = tmp_path / "package"
    package.mkdir()
    (package / "whitebox_tools.exe").write_bytes(b"existing test executable")
    (package / "WBT").mkdir()
    (package / "testdata").mkdir()
    monkeypatch.delenv("WBT_PATH", raising=False)
    calls = _wrapper(monkeypatch, package)

    tool = hydrology.find_whitebox()

    assert tool is not None
    assert Path(tool.exe_path) == package
    assert not tool.verbose
    assert calls == ["constructor"]
    assert "WBT_PATH" not in os.environ


@pytest.mark.parametrize("padded", [False, True])
def test_explicit_tool_directory_is_selected_without_first_use_side_effects(
    tmp_path, monkeypatch, padded
):
    package = tmp_path / "package"
    package.mkdir()
    configured = tmp_path / "configured"
    configured.mkdir()
    (configured / "whitebox_tools.exe").write_bytes(b"configured test executable")
    declaration = f"  {configured}  " if padded else str(configured)
    monkeypatch.setenv("WBT_PATH", declaration)
    calls = _wrapper(monkeypatch, package)

    tool = hydrology.find_whitebox()

    assert tool is not None
    assert Path(tool.exe_path) == configured
    assert not tool.verbose
    assert calls == ["constructor"]
    assert os.environ["WBT_PATH"] == declaration
    assert not list(package.iterdir())


@pytest.mark.parametrize("override", ["", "missing", "file"])
def test_invalid_explicit_override_does_not_fall_back_or_construct(tmp_path, monkeypatch, override):
    package = tmp_path / "package"
    package.mkdir()
    (package / "whitebox_tools.exe").write_bytes(b"existing test executable")
    (package / "WBT").mkdir()
    (package / "testdata").mkdir()
    configured = ""
    if override == "missing":
        configured = str(tmp_path / "missing")
    elif override == "file":
        configured = str(package / "whitebox_tools.exe")
    monkeypatch.setenv("WBT_PATH", configured)
    calls = _wrapper(monkeypatch, package)

    assert hydrology.find_whitebox() is None
    assert calls == []
    assert os.environ["WBT_PATH"] == configured


def _archive(members):
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w") as archive:
        for name, payload in members:
            archive.writestr(name, payload)
    return content.getvalue()


def test_explicit_bootstrap_uses_cached_verified_executable_offline(tmp_path, monkeypatch):
    directory = tmp_path / "tools"
    directory.mkdir()
    executable = directory / "whitebox_tools.exe"
    executable.write_bytes(b"verified executable")
    original = executable.read_bytes(), executable.stat().st_mtime_ns
    network = Mock(side_effect=AssertionError("cached tools must not download"))
    browser = Mock(side_effect=AssertionError("bootstrap must not open a browser"))
    monkeypatch.setattr(urllib.request, "urlopen", network)
    monkeypatch.setattr(webbrowser, "open", browser)

    result = hydrology.provision_whitebox(
        directory, expected_sha256=hashlib.sha256(original[0]).hexdigest()
    )

    assert result == executable
    assert (executable.read_bytes(), executable.stat().st_mtime_ns) == original
    network.assert_not_called()
    browser.assert_not_called()


def test_explicit_bootstrap_reuses_matching_local_binary_without_mutating_it(tmp_path, monkeypatch):
    existing = tmp_path / "installed.exe"
    existing.write_bytes(b"verified local executable")
    original = existing.read_bytes(), existing.stat().st_mtime_ns
    network = Mock(side_effect=AssertionError("verified local tools must not download"))
    monkeypatch.setattr(urllib.request, "urlopen", network)

    result = hydrology.provision_whitebox(
        tmp_path / "tools",
        expected_sha256=hashlib.sha256(original[0]).hexdigest(),
        existing_binary=existing,
    )

    assert result.read_bytes() == original[0]
    assert (existing.read_bytes(), existing.stat().st_mtime_ns) == original
    network.assert_not_called()


def test_clean_bootstrap_verifies_and_publishes_only_the_executable(tmp_path, monkeypatch):
    payload = b"verified downloaded executable"
    response = io.BytesIO(
        _archive([("../../whitebox_tools.exe", payload), ("untrusted.txt", b"ignored")])
    )
    network = Mock(return_value=response)
    browser = Mock(side_effect=AssertionError("bootstrap must not open a browser"))
    monkeypatch.setattr(urllib.request, "urlopen", network)
    monkeypatch.setattr(webbrowser, "open", browser)
    environment = os.environ.copy()

    result = hydrology.provision_whitebox(
        tmp_path / "tools",
        expected_sha256=hashlib.sha256(payload).hexdigest(),
        urls=("https://distribution.invalid/whitebox.zip",),
    )

    assert result.read_bytes() == payload
    assert set(tmp_path.rglob("*")) == {tmp_path / "tools", result}
    assert response.closed
    assert os.environ == environment
    network.assert_called_once_with("https://distribution.invalid/whitebox.zip", timeout=120)
    browser.assert_not_called()


def test_bootstrap_transport_fallback_is_still_bound_to_the_same_hash(tmp_path, monkeypatch):
    payload = b"same verified executable"
    network = Mock(
        side_effect=[
            urllib.error.URLError("primary unavailable"),
            io.BytesIO(_archive([("WBT/whitebox_tools.exe", payload)])),
        ]
    )
    monkeypatch.setattr(urllib.request, "urlopen", network)

    result = hydrology.provision_whitebox(
        tmp_path / "tools",
        expected_sha256=hashlib.sha256(payload).hexdigest(),
        urls=("https://primary.invalid/tool.zip", "https://fallback.invalid/tool.zip"),
    )

    assert result.read_bytes() == payload
    assert network.call_count == 2


def test_bootstrap_rejects_changed_distribution_without_publication_or_fallback(
    tmp_path, monkeypatch
):
    network = Mock(return_value=io.BytesIO(_archive([("whitebox_tools.exe", b"changed")])))
    monkeypatch.setattr(urllib.request, "urlopen", network)

    with pytest.raises(hydrology.HydrologyError, match="SHA-256 pin"):
        hydrology.provision_whitebox(
            tmp_path / "tools",
            expected_sha256=hashlib.sha256(b"approved").hexdigest(),
            urls=("https://primary.invalid/tool.zip", "https://fallback.invalid/tool.zip"),
        )

    network.assert_called_once()
    assert not (tmp_path / "tools").exists()


def test_corrupt_cache_is_reported_and_preserved(tmp_path, monkeypatch):
    directory = tmp_path / "tools"
    directory.mkdir()
    executable = directory / "whitebox_tools.exe"
    executable.write_bytes(b"changed cache")
    network = Mock(side_effect=AssertionError("corrupt cache must be reviewed"))
    monkeypatch.setattr(urllib.request, "urlopen", network)

    with pytest.raises(hydrology.HydrologyError, match="Cached.*SHA-256 pin"):
        hydrology.provision_whitebox(directory)

    assert executable.read_bytes() == b"changed cache"
    network.assert_not_called()


@pytest.mark.parametrize(
    "content",
    [
        b"not a zip",
        _archive([("other.exe", b"missing")]),
        _archive([("a/whitebox_tools.exe", b"one"), ("b/whitebox_tools.exe", b"two")]),
    ],
    ids=["invalid_zip", "missing_executable", "ambiguous_executable"],
)
def test_invalid_distribution_never_publishes_a_partial_tool(tmp_path, monkeypatch, content):
    response = io.BytesIO(content)
    monkeypatch.setattr(urllib.request, "urlopen", Mock(return_value=response))

    with pytest.raises(hydrology.HydrologyError):
        hydrology.provision_whitebox(tmp_path / "tools")

    assert response.closed
    assert not (tmp_path / "tools").exists()


@pytest.mark.parametrize("pin", ["", "not a hash", "F" * 64])
def test_bootstrap_requires_an_explicit_valid_pin(tmp_path, pin):
    with pytest.raises(ValueError, match="SHA-256 pin"):
        hydrology.provision_whitebox(tmp_path / "tools", expected_sha256=pin)
    assert not (tmp_path / "tools").exists()


def test_bootstrap_rejects_non_https_distribution(tmp_path):
    with pytest.raises(ValueError, match="HTTPS"):
        hydrology.provision_whitebox(tmp_path / "tools", urls=("http://fixture.invalid/tool.zip",))
    assert not (tmp_path / "tools").exists()
