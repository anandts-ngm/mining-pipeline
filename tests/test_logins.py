"""Logins: read from Windows Credential Manager or asked for on the console, never stored."""

from __future__ import annotations

import os
import uuid

import pytest

from mining_pipeline.core import logins
from mining_pipeline.core.logins import CredentialError, Login


class ScriptedConsole:
    """Answers the questions a login asks, and records them."""

    def __init__(self, *answers: str):
        self.answers = list(answers)
        self.asked: list[tuple[str, bool]] = []

    def ask(self, prompt: str) -> str:
        self.asked.append((prompt, False))
        return self.answers.pop(0)

    def ask_hidden(self, prompt: str) -> str:
        self.asked.append((prompt, True))
        return self.answers.pop(0)


class SilentConsole:
    def ask(self, prompt: str) -> str:
        raise AssertionError(f"asked {prompt!r} although a stored login exists")

    ask_hidden = ask


def test_a_login_never_shows_its_secret():
    login = Login("owner@example.org", "typed-secret-value")
    assert "typed-secret-value" not in repr(login)
    assert str(login) == "owner@example.org"


def test_the_stored_copernicus_login_is_used_without_asking(monkeypatch):
    stored = Login("owner@example.org", "from-the-vault")
    looked_up: list[str] = []

    def lookup(target):
        looked_up.append(target)
        return stored

    monkeypatch.setattr(logins, "stored_login", lookup)
    assert logins.copernicus_login(SilentConsole()) == stored
    assert looked_up == ["mining-pipeline/copernicus-dataspace"]


def test_a_missing_copernicus_login_is_asked_for_with_the_secret_hidden(monkeypatch):
    monkeypatch.setattr(logins, "stored_login", lambda target: None)
    console = ScriptedConsole(" owner@example.org ", "typed")
    login = logins.copernicus_login(console)
    assert (login.username, login.secret) == ("owner@example.org", "typed")
    assert console.asked == [
        ("Copernicus Data Space username: ", False),
        ("Copernicus Data Space password (not shown): ", True),
    ]


def test_a_stored_earthdata_login_is_read_without_asking(monkeypatch):
    stored = {logins.EARTHDATA_TARGET: Login("nasa-user", "kept")}
    monkeypatch.setattr(logins, "stored_login", stored.get)
    console = ScriptedConsole()
    assert logins.earthdata_login(console) == Login("nasa-user", "kept")
    assert console.asked == []


def test_a_missing_earthdata_login_is_asked_for_even_when_another_login_is_stored(monkeypatch):
    stored = {logins.COPERNICUS_TARGET: Login("x", "y")}
    monkeypatch.setattr(logins, "stored_login", stored.get)
    console = ScriptedConsole("nasa-user", "typed")
    assert logins.earthdata_login(console).username == "nasa-user"
    assert [hidden for _, hidden in console.asked] == [False, True]


def test_an_empty_answer_is_no_login(monkeypatch):
    monkeypatch.setattr(logins, "stored_login", lambda target: None)
    with pytest.raises(CredentialError, match="no NASA Earthdata login"):
        logins.earthdata_login(ScriptedConsole("user", ""))


@pytest.mark.skipif(os.name != "nt", reason="Windows Credential Manager")
def test_an_absent_credential_manager_entry_reads_as_none():
    assert logins.stored_login(f"mining-pipeline/test-absent-{uuid.uuid4()}") is None


def test_credential_manager_is_not_read_off_windows(monkeypatch):
    monkeypatch.setattr(logins.os, "name", "posix")
    assert logins.stored_login(logins.COPERNICUS_TARGET) is None


@pytest.mark.skipif(os.name != "nt", reason="the Windows console")
def test_questions_are_written_to_the_console_not_to_standard_output(monkeypatch, capsys):
    import ctypes
    import msvcrt

    shown: list[str] = []
    typed = iter("ab\bc\r")
    monkeypatch.setattr(msvcrt, "putwch", shown.append)
    monkeypatch.setattr(msvcrt, "getwch", lambda: next(typed))
    monkeypatch.setattr(ctypes.windll.kernel32, "GetConsoleWindow", lambda: 1)
    console = logins.TerminalConsole()
    assert console.ask_hidden("Secret: ") == "ac"
    assert "".join(shown) == "Secret: \r\n"
    assert capsys.readouterr() == ("", "")

    shown.clear()
    typed = iter("me\n")
    assert console.ask("Name: ") == "me"
    assert "".join(shown) == "Name: me\r\n"


@pytest.mark.skipif(os.name != "nt", reason="the Windows console")
def test_without_a_console_no_login_is_read(monkeypatch):
    import ctypes

    monkeypatch.setattr(ctypes.windll.kernel32, "GetConsoleWindow", lambda: 0)
    with pytest.raises(CredentialError, match="no console"):
        logins.TerminalConsole().ask("Name: ")


@pytest.mark.skipif(os.name == "nt", reason="the controlling terminal off Windows")
def test_without_a_terminal_no_login_is_read(monkeypatch):
    def no_terminal(*args, **kwargs):
        raise OSError("no tty")

    monkeypatch.setattr("builtins.open", no_terminal)
    with pytest.raises(CredentialError, match="no terminal"):
        logins.TerminalConsole().ask("Name: ")
