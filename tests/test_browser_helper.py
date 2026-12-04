from __future__ import annotations

import subprocess

import pytest

from tests.helpers import browser as helper

PAGE_OUTPUT = b'<html><body><pre id="out">{"passed": true}</pre></body></html>'


def _profiles(calls):
    return [next(arg for arg in call if arg.startswith("--user-data-dir=")) for call in calls]


def test_a_browser_that_overruns_its_timeout_once_is_run_again_in_a_new_profile(
    tmp_path, monkeypatch
):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        return subprocess.CompletedProcess(command, 0, PAGE_OUTPUT, b"")

    monkeypatch.setattr(helper.subprocess, "run", run)
    result = helper.browser_result("chrome", tmp_path, "<html></html>", "out", timeout=1)
    assert result == {"passed": True}
    first, second = _profiles(calls)
    assert first != second


def test_a_browser_that_overruns_its_timeout_twice_fails_the_test(tmp_path, monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(helper.subprocess, "run", run)
    with pytest.raises(subprocess.TimeoutExpired):
        helper.browser_result("chrome", tmp_path, "<html></html>", "out", timeout=1)
    assert len(calls) == 2
