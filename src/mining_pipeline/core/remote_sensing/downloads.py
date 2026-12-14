"""Verified, resumable downloads from NASA Earthdata and the Copernicus Data Space.

Each file is written to ``<name>.part`` and renamed only when its size and checksum equal what
the catalogue publishes (NASA CMR gives SHA-512 or MD5 per file, CDSE gives MD5 per product).
An interrupted download resumes from the bytes already received with an HTTP range request.

Logins go only where they are needed. NASA's data hosts redirect to the Earthdata login host
and back; the user name and secret are sent to that host alone, never to the data or storage
hosts, and the session cookie it sets carries the rest. A Copernicus access token is sent only
to hosts under ``dataspace.copernicus.eu``, and a fresh token is taken for every file because
one lasts ten minutes. Neither a login nor a token is written anywhere.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import http.cookiejar
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from mining_pipeline.core.logins import Login
from mining_pipeline.core.remote_sensing.catalogue import Transport, urllib_transport

EARTHDATA_LOGIN_HOST = "urs.earthdata.nasa.gov"
CDSE_TOKEN_URL = (
    "https://identity.dataspace.copernicus.eu/auth/realms/CDSE/protocol/openid-connect/token"
)
CDSE_HOST_SUFFIX = ".dataspace.copernicus.eu"
_USER_AGENT = "mining-pipeline-satellite-intake"
_TIMEOUT_S = 600.0
_CHUNK = 8 << 20
_RETRY_STATUS = {400, 408, 429, 500, 502, 503, 504}
_ALGORITHMS = {"MD5": "md5", "SHA-1": "sha1", "SHA-256": "sha256", "SHA-512": "sha512"}


class DownloadError(RuntimeError):
    """A file could not be downloaded as the catalogue describes it."""


class LoginRefused(DownloadError):
    """The archive refused the login or answered with a sign-in page instead of data."""


class Stream(Protocol):
    def read(self, size: int = -1, /) -> bytes: ...

    def close(self) -> None: ...


@dataclass(frozen=True)
class Answer:
    status: int
    #: Header names in lower case.
    headers: Mapping[str, str]
    body: Stream


Sender = Callable[[urllib.request.Request], Answer]


class Wanted(Protocol):
    """What a download needs to know about one file."""

    @property
    def url(self) -> str: ...
    @property
    def name(self) -> str: ...
    @property
    def granule(self) -> str: ...
    @property
    def login(self) -> str: ...
    @property
    def size(self) -> int | None: ...
    @property
    def checksum_algorithm(self) -> str | None: ...
    @property
    def checksum(self) -> str | None: ...


@dataclass(frozen=True)
class Fetched:
    path: Path
    size: int
    sha256: str
    verification: str
    #: downloaded, resumed (continued from an earlier partial download) or present.
    status: str


def _lower(headers: Any) -> dict[str, str]:
    return {str(name).lower(): str(value) for name, value in headers.items()}


class _AuthorisedRedirect(urllib.request.HTTPRedirectHandler):
    """On every redirect, drop the Authorization header and add it back only for trusted hosts."""

    def __init__(self, authorisation: Callable[[str], str | None]):
        self._authorisation = authorisation

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is None:
            return None
        new.headers.pop("Authorization", None)
        new.unredirected_hdrs.pop("Authorization", None)
        parts = urllib.parse.urlsplit(newurl)
        value = self._authorisation(parts.hostname or "") if parts.scheme == "https" else None
        if value:
            new.add_unredirected_header("Authorization", value)
        return new


def _sender(
    opener: urllib.request.OpenerDirector, first: Callable[[str], str | None] = lambda _: None
) -> Sender:
    def send(request: urllib.request.Request) -> Answer:
        parts = urllib.parse.urlsplit(request.full_url)
        value = first(parts.hostname or "") if parts.scheme == "https" else None
        if value:
            request.add_unredirected_header("Authorization", value)
        request.add_header("User-Agent", _USER_AGENT)
        try:
            response = opener.open(request, timeout=_TIMEOUT_S)
        except urllib.error.HTTPError as error:
            return Answer(error.code, _lower(error.headers), error)
        return Answer(response.status, _lower(response.headers), response)

    return send


def earthdata_authorisation(login: Login) -> Callable[[str], str | None]:
    """HTTP basic authorisation for the Earthdata login host and for no other host."""

    pair = f"{login.username}:{login.secret}".encode()
    value = "Basic " + base64.b64encode(pair).decode("ascii")
    return lambda host: value if host == EARTHDATA_LOGIN_HOST else None


def earthdata_sender(login: Login) -> Sender:
    """One session for every NASA file: the login host's cookie is kept between files."""

    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
        _AuthorisedRedirect(earthdata_authorisation(login)),
    )
    return _sender(opener)


def cdse_authorisation(access: str) -> Callable[[str], str | None]:
    """A bearer token for Copernicus Data Space hosts and for no other host."""

    value = f"Bearer {access}"
    return lambda host: value if host.endswith(CDSE_HOST_SUFFIX) else None


def cdse_access(login: Login, transport: Transport | None = None) -> str:
    """A ten-minute access token for the login; the answer's body is never reported."""

    form = urllib.parse.urlencode(
        [
            ("client_id", "cdse-public"),
            ("grant_type", "password"),
            ("username", login.username),
            ("password", login.secret),
        ]
    ).encode()
    request = urllib.request.Request(
        CDSE_TOKEN_URL,
        data=form,
        headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": _USER_AGENT},
        method="POST",
    )
    try:
        answer = (transport or urllib_transport)(request)
    except (OSError, http.client.HTTPException) as error:
        raise DownloadError(f"the Copernicus login service did not answer: {error}") from error
    if answer.status != 200:
        raise LoginRefused(
            f"Copernicus Data Space refused the login (HTTP {answer.status}); check the stored "
            "or typed user name and password"
        )
    try:
        value = json.loads(answer.body)["access_token"]
    except (ValueError, KeyError, TypeError) as error:
        raise DownloadError("the Copernicus login service gave no access token") from error
    return str(value)


def cdse_senders(login: Login, transport: Transport | None = None) -> Callable[[], Sender]:
    """A fresh sender, with a fresh access token, for each Copernicus file."""

    def fresh() -> Sender:
        authorisation = cdse_authorisation(cdse_access(login, transport))
        opener = urllib.request.build_opener(_AuthorisedRedirect(authorisation))
        return _sender(opener, authorisation)

    return fresh


def verify_file(path: Path, wanted: Wanted) -> tuple[bool, str, str]:
    """Whether the file matches the catalogue, its SHA-256, and what was compared."""

    size = path.stat().st_size
    if wanted.size is not None and size != wanted.size:
        return False, "", f"size {size} differs from the catalogue's {wanted.size}"
    algorithm = _ALGORITHMS.get((wanted.checksum_algorithm or "").upper())
    sha256 = hashlib.sha256()
    other = hashlib.new(algorithm) if algorithm and wanted.checksum else None
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(_CHUNK), b""):
            sha256.update(chunk)
            if other is not None:
                other.update(chunk)
    checks = []
    if wanted.size is not None:
        checks.append("size")
    if other is not None:
        assert wanted.checksum is not None
        if other.hexdigest().lower() != wanted.checksum.strip().lower():
            return False, "", f"{wanted.checksum_algorithm} differs from the catalogue's"
        checks.append(str(wanted.checksum_algorithm))
    if not checks:
        if size == 0:
            return False, "", "empty file"
        if path.name.casefold().endswith(".zip"):
            with zipfile.ZipFile(path) as archive:
                if archive.testzip() is not None:
                    return False, "", "a zip member fails its CRC check"
            return True, sha256.hexdigest(), "no size or checksum published; zip CRCs checked"
        return True, sha256.hexdigest(), "no size or checksum published; not verified"
    return True, sha256.hexdigest(), f"{' and '.join(checks)} equal the catalogue's"


def _receive(answer: Answer, part: Path, start: int) -> bool:
    """Write the body to the partial file; False when the server ignored the range."""

    resume = answer.status == 206 and start > 0
    if resume and not answer.headers.get("content-range", "").startswith(f"bytes {start}-"):
        return False
    received = 0
    with part.open("ab" if resume else "wb") as sink:
        for chunk in iter(lambda: answer.body.read(_CHUNK), b""):
            sink.write(chunk)
            received += len(chunk)
    expected = answer.headers.get("content-length", "")
    if expected.isdigit() and received != int(expected):
        raise OSError(f"connection ended after {received} of {expected} bytes")
    return True


def fetch(
    wanted: Wanted,
    folder: Path,
    send: Sender,
    *,
    attempts: int = 4,
    wait_s: float = 60.0,
    sleep: Callable[[float], None] | None = None,
) -> Fetched:
    """Download one file into ``folder``, resuming a partial download left there."""

    sleep = sleep or time.sleep
    folder.mkdir(parents=True, exist_ok=True)
    final = folder / wanted.name
    part = final.with_name(final.name + ".part")
    if final.exists():
        ok, sha256, how = verify_file(final, wanted)
        if ok:
            return Fetched(final, final.stat().st_size, sha256, how, "present")
        # A staged file that does not verify is downloaded again; staging is a work folder.
        final.unlink()
    resumed = False
    for attempt in range(1, attempts + 1):
        start = part.stat().st_size if part.exists() else 0
        if wanted.size is not None and start > wanted.size:
            part.unlink()
            start = 0
        if wanted.size is None or start < wanted.size:
            request = urllib.request.Request(wanted.url)
            if start:
                request.add_header("Range", f"bytes={start}-")
            try:
                answer = send(request)
                with closing(answer.body):
                    if answer.status in (401, 403):
                        raise LoginRefused(
                            f"{wanted.name}: the archive refused the login (HTTP {answer.status})"
                        )
                    if answer.status in _RETRY_STATUS:
                        raise OSError(f"HTTP {answer.status}")
                    if answer.status == 416 and start:
                        pass
                    elif answer.status not in (200, 206):
                        raise DownloadError(f"{wanted.name}: HTTP {answer.status}")
                    elif "text/html" in answer.headers.get("content-type", ""):
                        raise LoginRefused(
                            f"{wanted.name}: the archive answered with a web page, not data: "
                            "sign in, or accept the data licence in the archive's own web page"
                        )
                    elif not _receive(answer, part, start):
                        part.unlink()
                        continue
                    resumed = resumed or (answer.status == 206 and start > 0)
            except OSError, http.client.HTTPException:
                sleep(wait_s * attempt)
                continue
        ok, sha256, how = verify_file(part, wanted)
        if ok:
            os.replace(part, final)
            return Fetched(
                final, final.stat().st_size, sha256, how, "resumed" if resumed else "downloaded"
            )
        part.unlink()
        sleep(wait_s * attempt)
    raise DownloadError(f"{wanted.name}: not downloaded and verified after {attempts} attempts")


def fetch_all(
    files: Sequence[Wanted],
    staging: Path,
    senders: Mapping[str, Callable[[], Sender]],
    *,
    pause_s: float = 6.0,
    sleep: Callable[[float], None] | None = None,
    report: Callable[[str], None] = lambda _: None,
) -> dict[str, Fetched]:
    """Download every file into ``staging/<granule>/``, pausing between files.

    NASA's data host answers HTTP 400 to every request for hours after a rapid burst, so files
    are fetched one at a time with a pause after each one actually downloaded.
    """

    sleep = sleep or time.sleep
    fetched: dict[str, Fetched] = {}
    for position, wanted in enumerate(files, start=1):
        result = fetch(wanted, staging / wanted.granule, senders[wanted.login](), sleep=sleep)
        fetched[wanted.name] = result
        report(f"[{position}/{len(files)}] {result.status}: {wanted.name}")
        if result.status != "present":
            sleep(pause_s)
    return fetched
