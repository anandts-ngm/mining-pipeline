"""Logins for the satellite data archives, held in memory for one command and never stored.

A login is never written to a file, a specification, a log, a manifest or the repository. The
stored logins are the owner's Copernicus Data Space and NASA Earthdata accounts, which the owner
put in Windows Credential Manager (generic credentials encrypted for their Windows account) under
``COPERNICUS_TARGET`` and ``EARTHDATA_TARGET``; each is read from there, and asked for only when
it is absent.

The questions are written to the console itself, not to standard output: a command whose
output was piped once hid its login prompt and appeared to hang. Without a console there is no
one to ask, and the command says so instead of reading a login from a pipe.
"""

from __future__ import annotations

import getpass
import os
import sys
import warnings
from dataclasses import dataclass, field
from typing import Protocol

COPERNICUS_TARGET = "mining-pipeline/copernicus-dataspace"
EARTHDATA_TARGET = "mining-pipeline/nasa-earthdata"


class CredentialError(RuntimeError):
    """No login could be obtained."""


@dataclass(frozen=True)
class Login:
    """A user name and its secret; the secret never appears in a repr, a str or a log."""

    username: str
    secret: str = field(repr=False)

    def __str__(self) -> str:
        return self.username


class Console(Protocol):
    def ask(self, prompt: str) -> str: ...

    def ask_hidden(self, prompt: str) -> str: ...


def _windows_read(prompt: str, *, echo: bool) -> str:
    """Read a line from the console window, whatever standard input and output are."""

    import ctypes
    import msvcrt

    if not ctypes.windll.kernel32.GetConsoleWindow():
        raise CredentialError("no console window to ask for the login in")
    for character in prompt:
        msvcrt.putwch(character)
    typed: list[str] = []
    while True:
        character = msvcrt.getwch()
        if character in "\r\n":
            break
        if character == "\x03":
            raise KeyboardInterrupt
        if character == "\b":
            if typed:
                typed.pop()
                if echo:
                    for erase in "\b \b":
                        msvcrt.putwch(erase)
            continue
        typed.append(character)
        if echo:
            msvcrt.putwch(character)
    msvcrt.putwch("\r")
    msvcrt.putwch("\n")
    return "".join(typed)


class TerminalConsole:
    """Questions on the console window (Windows) or the controlling terminal (elsewhere)."""

    def ask(self, prompt: str) -> str:
        sys.stdout.flush()
        sys.stderr.flush()
        if os.name == "nt":
            return _windows_read(prompt, echo=True)
        try:
            with open("/dev/tty", "r+", encoding="utf-8") as terminal:
                terminal.write(prompt)
                terminal.flush()
                return terminal.readline().rstrip("\r\n")
        except OSError as error:
            raise CredentialError("no terminal to ask for the login on") from error

    def ask_hidden(self, prompt: str) -> str:
        sys.stdout.flush()
        sys.stderr.flush()
        if os.name == "nt":
            return _windows_read(prompt, echo=False)
        # getpass reads the controlling terminal; without one it would read standard input
        # with the typing shown, which this refuses.
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                return getpass.getpass(prompt)
            except getpass.GetPassWarning as error:
                raise CredentialError("no terminal to ask for the login on") from error


def stored_login(target: str) -> Login | None:
    """A generic credential from Windows Credential Manager; None when absent or not Windows."""

    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    class Credential(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_char)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    generic = 1
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.CredReadW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.POINTER(Credential)),
    ]
    advapi32.CredFree.argtypes = [ctypes.c_void_p]
    pointer = ctypes.POINTER(Credential)()
    if not advapi32.CredReadW(target, generic, 0, ctypes.byref(pointer)):
        return None
    try:
        entry = pointer.contents
        blob = ctypes.string_at(entry.CredentialBlob, entry.CredentialBlobSize)
        return Login(entry.UserName or "", blob.decode("utf-16-le"))
    finally:
        advapi32.CredFree(pointer)


def prompt_login(service: str, console: Console | None = None) -> Login:
    """Ask for a login on the console; the secret is not shown as it is typed."""

    console = console or TerminalConsole()
    username = console.ask(f"{service} username: ").strip()
    typed = console.ask_hidden(f"{service} password (not shown): ")
    if not username or not typed:
        raise CredentialError(f"no {service} login was given")
    return Login(username, typed)


def copernicus_login(console: Console | None = None) -> Login:
    """The stored Copernicus Data Space login, or one asked for when none is stored."""

    return stored_login(COPERNICUS_TARGET) or prompt_login("Copernicus Data Space", console)


def earthdata_login(console: Console | None = None) -> Login:
    """The stored NASA Earthdata login, or one asked for when none is stored."""

    return stored_login(EARTHDATA_TARGET) or prompt_login("NASA Earthdata", console)
