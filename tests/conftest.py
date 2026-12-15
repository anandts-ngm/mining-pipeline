"""Shared pytest fixtures.

The whole pipeline is exercised against tiny synthetic fixtures so no real data is
ever required: a temp project (copied config + register) and a synthetic raw
archive with valid mini-GeoTIFFs for raster inputs, a real KMZ for the boundary,
and small placeholder bytes for everything else.
"""

from __future__ import annotations

import _socket
import http.client
import json
import os
import re
import shutil
import socket
import stat
import tempfile
import urllib.request
import zipfile
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path
from typing import Any, cast

import pytest

# Imported before any test module, several of which import matplotlib ahead of the package, so that
# the package's non-interactive drawing backend holds for every test.
import mining_pipeline  # noqa: F401

REPO_ROOT = Path(__file__).resolve().parents[1]
#: The Buduunkhad area is the synthetic suite's reference project. Its config and register are
#: test data, laid out as a repository's ``config/`` directory so relative paths resolve the same.
BUDUUNKHAD_CONFIG_DIR = REPO_ROOT / "tests" / "fixtures" / "buduunkhad" / "config"


class UnexpectedNetworkAccess(RuntimeError):
    """Raised when ordinary tests attempt any DNS or network socket operation."""


def _deny_network(*args: object, **kwargs: object) -> None:
    raise UnexpectedNetworkAccess(f"network access is disabled during tests: {args}, {kwargs}")


_SYSTEM_SOCKET = socket.socket
_NETWORK_TARGETS = (
    (socket, "socket"),
    (socket, "SocketType"),
    (socket, "create_connection"),
    (socket, "create_server"),
    (socket, "socketpair"),
    (socket, "getaddrinfo"),
    (socket, "gethostbyname"),
    (socket, "gethostbyname_ex"),
    (socket, "gethostbyaddr"),
    (socket, "getnameinfo"),
    (socket, "getfqdn"),
    (urllib.request, "urlopen"),
    (http.client.HTTPConnection, "connect"),
    (http.client.HTTPConnection, "request"),
    (http.client.HTTPSConnection, "connect"),
) + tuple(
    (_socket, name)
    for name in (
        "socket",
        "SocketType",
        "socketpair",
        "getaddrinfo",
        "gethostbyname",
        "gethostbyname_ex",
        "gethostbyaddr",
        "getnameinfo",
    )
    if hasattr(_socket, name)
)
_NETWORK_ORIGINALS: tuple[tuple[object, str, object], ...] = tuple(
    (owner, name, getattr(owner, name)) for owner, name in _NETWORK_TARGETS
)
_CONFIGURE_DEPTH = 0


class _DeniedSocket(_SYSTEM_SOCKET):
    """Remain subclassable by ``ssl`` while denying every socket instance."""

    def __new__(cls, *args: object, **kwargs: object) -> _DeniedSocket:
        _deny_network(*args, **kwargs)
        raise AssertionError("unreachable")


def _install_network_denial() -> None:
    # These modules intentionally receive test doubles with broader signatures than
    # their stubs permit. Keep the dynamic boundary in one explicit cast per module.
    raw_socket = cast(Any, _socket)
    public_socket = cast(Any, socket)
    url_request = cast(Any, urllib.request)
    raw_socket.socket = _DeniedSocket
    if hasattr(_socket, "SocketType"):
        raw_socket.SocketType = _DeniedSocket
    if hasattr(_socket, "socketpair"):
        raw_socket.socketpair = _deny_network
    for name in (
        "getaddrinfo",
        "gethostbyname",
        "gethostbyname_ex",
        "gethostbyaddr",
        "getnameinfo",
    ):
        if hasattr(_socket, name):
            setattr(_socket, name, _deny_network)
    public_socket.socket = _DeniedSocket
    public_socket.SocketType = _DeniedSocket
    public_socket.create_connection = _deny_network
    public_socket.create_server = _deny_network
    public_socket.socketpair = _deny_network
    public_socket.getaddrinfo = _deny_network
    public_socket.gethostbyname = _deny_network
    public_socket.gethostbyname_ex = _deny_network
    public_socket.gethostbyaddr = _deny_network
    public_socket.getnameinfo = _deny_network
    public_socket.getfqdn = _deny_network
    url_request.urlopen = _deny_network
    http.client.HTTPConnection.connect = _deny_network
    http.client.HTTPConnection.request = _deny_network
    http.client.HTTPSConnection.connect = _deny_network


def _restore_network_originals() -> None:
    for owner, name, original in _NETWORK_ORIGINALS:
        setattr(owner, name, original)


#: Short root for every temporary tree the suite creates, pytest's own included.
_TEST_BASE_ROOT = Path.home() / ".bkt_tests"
#: A session's roots under _TEST_BASE_ROOT: its basetemp ``pt<pid>`` and its short-path root
#: ``s<pid>``, keyed by the hexadecimal id of the process that made them.
_SESSION_ROOT_NAME = re.compile(r"(?:pt|s)([0-9a-f]+)")


def _process_running(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            # Access denied means the process exists but belongs to someone else.
            return ctypes.get_last_error() == 5
        try:
            code = wintypes.DWORD()
            kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _remove_tree(path: Path) -> None:
    """Remove a temporary tree as far as it can be removed.

    The tests seal runs, and a sealed run's files are read-only. On Windows ``shutil.rmtree``
    cannot delete a read-only file, so each one is made writable and deleted again; otherwise
    every sealed tree would stay behind, and each new session would spend its start retrying
    them all. A file another process still holds open (GDAL keeps a raster locked until its
    process ends) is left for a later session to remove.
    """

    def writable_again(function: Any, name: str, _error: BaseException) -> None:
        with suppress(OSError):
            os.chmod(name, stat.S_IWRITE)
            function(name)

    shutil.rmtree(path, onexc=writable_again)


def _prune_finished_sessions(root: Path) -> list[Path]:
    """Remove the temporary roots of pytest sessions whose process has ended.

    pytest rotates its default temp root, but not an explicitly given basetemp, and each
    session's basetemp here is its own ``pt<pid>`` so concurrent sessions cannot clear each
    other's. Nothing else removes them, and they reached about 100 GB of the system drive.
    A root is removed only once the process that made it is gone, so a session still running
    beside this one keeps its trees; a reused process id only delays a removal.
    """

    removed = []
    if not root.is_dir():
        return removed
    for path in root.iterdir():
        match = _SESSION_ROOT_NAME.fullmatch(path.name)
        if match is None or not path.is_dir():
            continue
        pid = int(match.group(1), 16)
        if pid == os.getpid() or _process_running(pid):
            continue
        _remove_tree(path)
        removed.append(path)
    return removed


# Activate while conftest itself is importing, before application or test modules load.
_install_network_denial()


def pytest_configure(config) -> None:
    """Activate before test-module collection while leaving subprocess pipes untouched.

    Also shortens pytest's own temp root. The default sits at
    ``.../AppData/Local/Temp/pytest-of-<user>/pytest-<n>/<test-name-N>``, which is 109 characters
    before a test writes anything, and running distributed inserts another ``popen-gwN`` segment
    on top. Real input filenames here are long enough that the total crosses the Windows 260-char
    limit and GDAL fails to create a raster - the same MAX_PATH edge ``_short_workdir`` exists to
    avoid, reached instead by tests that use the stock ``tmp_path``. Rooting it near home costs 46
    characters and lets the suite run across workers.
    """
    global _CONFIGURE_DEPTH
    _CONFIGURE_DEPTH += 1
    _install_network_denial()
    if not hasattr(config, "workerinput"):
        _prune_finished_sessions(_TEST_BASE_ROOT)
    if config.option.basetemp is None:
        # Keyed by process, exactly as _SESSION_BASE is. pytest clears an explicitly given
        # basetemp when a session starts, so a fixed shared path lets two concurrent sessions
        # delete each other's temporary trees - which is the failure
        # test_two_concurrent_pytest_sessions_keep_owned_temporary_roots exists to catch, and did.
        base = _TEST_BASE_ROOT / f"pt{os.getpid():x}"
        base.mkdir(parents=True, exist_ok=True)
        config.option.basetemp = str(base)


#: Licence configurations (areas, registers, drill, geophysics, satellite and scene
#: specifications) are kept on the workstation and never enter the repository, so a clone has
#: none until they are copied in; config/areas stands for all of them.
LICENCE_CONFIGURATIONS = Path(__file__).resolve().parents[1] / "config" / "areas"


def pytest_collection_modifyitems(config, items) -> None:
    """Skip the tests that read licence configurations where the checkout has none."""

    if LICENCE_CONFIGURATIONS.is_dir():
        return
    skip = pytest.mark.skip(
        reason="licence configurations are kept on the workstation; this checkout has no "
        "config/areas"
    )
    for item in items:
        if item.get_closest_marker("licence_config"):
            item.add_marker(skip)


def pytest_unconfigure() -> None:
    """Restore process globals after the outermost pytest session."""
    global _CONFIGURE_DEPTH
    _CONFIGURE_DEPTH = max(0, _CONFIGURE_DEPTH - 1)
    if _CONFIGURE_DEPTH:
        _install_network_denial()
    else:
        _restore_network_originals()


@pytest.fixture(autouse=True)
def _reassert_network_denial() -> Iterator[None]:
    """Prevent one test's mutation from weakening the next test's guard."""
    _install_network_denial()
    yield
    _install_network_denial()


@pytest.fixture(autouse=True)
def _isolate_external_storage_roots(monkeypatch: pytest.MonkeyPatch) -> None:
    """Synthetic tests must never inherit paths to a real project workspace."""

    for name in (
        "MINING_PIPELINE_CONFIG",
        "MINING_PIPELINE_PROJECT_ROOT",
        "MINING_PIPELINE_RAW_ROOT",
        "MINING_PIPELINE_OUTPUT_ROOT",
        "MINING_PIPELINE_EXACT_WORK_ROOT",
        "MINING_PIPELINE_SNAPSHOT_ROOT",
        "MINING_PIPELINE_EVAL_ROOT",
        "MINING_PIPELINE_PUBLISH_ROOT",
        "MINING_PIPELINE_WORKFLOW_DOCS_ROOT",
        "MINING_PIPELINE_WORK_ROOT",
        "MINING_PIPELINE_OUTPUTS_ROOT",
        "MINING_PIPELINE_DRIVE_ROOT",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MINING_PIPELINE_NORMALIZED_CACHE", str(_SESSION_BASE / "normalized"))
    # The licences' deliverables registers are local files of the checkout the tests run in,
    # which publishing and recording now read; a test that works in its own folder points
    # them there itself.
    from mining_pipeline.engine.chain import release_set

    monkeypatch.setattr(release_set, "DELIVERABLES", _SESSION_BASE / "no-deliverables")


_SESSION_BASE = _TEST_BASE_ROOT / f"s{os.getpid():x}"


def _short_workdir() -> Path:
    """A short-path temp dir.

    Some real input filenames are very long; combined with a deep default pytest
    temp path they can exceed the Windows 260-char MAX_PATH limit, which breaks
    GDAL raster creation. Rooting fixtures near the home directory keeps paths short.
    """
    _SESSION_BASE.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(dir=_SESSION_BASE))


@pytest.fixture(scope="session", autouse=True)
def _cleanup_test_base() -> Iterator[None]:
    """Clean only this pytest session's short-path temporary root.

    Per-test cleanup can leave a dir behind when GDAL still holds a file lock on
    Windows (released only at process exit). Other concurrent sessions own sibling
    directories and are never removed here.
    """
    _SESSION_BASE.mkdir(parents=True, exist_ok=True)
    yield
    import gc

    gc.collect()
    _remove_tree(_SESSION_BASE)
    with suppress(OSError):
        _TEST_BASE_ROOT.rmdir()


# --------------------------------------------------------------------------- #
# synthetic file builders
# --------------------------------------------------------------------------- #


def make_boundary_kmz(path: Path) -> Path:
    """Write a KMZ containing a single WGS84 polygon (a small square)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    coords = [
        (96.40, 45.40),
        (96.60, 45.40),
        (96.60, 45.60),
        (96.40, 45.60),
        (96.40, 45.40),
    ]
    coord_str = " ".join(f"{lon},{lat},0" for lon, lat in coords)
    kml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>\n'
        "<Placemark><name>L23222</name><Polygon><outerBoundaryIs><LinearRing>\n"
        f"<coordinates>{coord_str}</coordinates>\n"
        "</LinearRing></outerBoundaryIs></Polygon></Placemark>\n"
        "</Document></kml>\n"
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("doc.kml", kml)
    return path


# --------------------------------------------------------------------------- #
# fixtures
# --------------------------------------------------------------------------- #


#: Config keys naming an absolute location on the machine the area is operated from — the real
#: raw archive, the acquired geophysics. They are removed from the copied config for the same
#: reason ``_isolate_external_storage_roots`` clears the environment roots: a synthetic test that
#: silently reads a real archive is not testing the pipeline, it is testing this laptop.
_MACHINE_SPECIFIC_PATH_KEYS = (
    "raw_archive",
    "phase11_magnetic_source",
    "phase11_ip_source",
)


#: Roots the synthetic fixtures create files under. Every one must land inside the per-test temp
#: directory - the ``raw_archive`` fixture in particular materialises 79 placeholder files at
#: ``config.raw_root``, and on 2026-08-12 a pinned ``paths.raw_archive`` sent exactly that write
#: into the real Buduunkhad archive. Stripping the two path keys above closes the door that was
#: actually used; this closes the doorway. A blocklist only defends against the keys someone
#: remembered to add to it, so assert the property that matters instead: a synthetic test writes
#: nowhere but its own temp directory.
_CONTAINED_ROOTS = ("raw_root", "output_root", "runs_root")


def _assert_writes_stay_inside(config: object, work: Path) -> None:
    work = work.resolve()
    escaped = []
    for attr in _CONTAINED_ROOTS:
        root = Path(getattr(config, attr)).resolve()
        if root != work and work not in root.parents:
            escaped.append(f"{attr}={root}")
    if escaped:
        raise AssertionError(
            "Test config resolves a write root outside the temp workdir; a synthetic fixture "
            f"would overwrite real data at: {', '.join(escaped)}. Add the offending key to "
            "_MACHINE_SPECIFIC_PATH_KEYS so the fixture copy drops it."
        )


def _copy_area_config_without_machine_paths(source: Path, destination: Path) -> None:
    document = json.loads(source.read_text(encoding="utf-8"))
    paths = document.get("paths")
    if isinstance(paths, dict):
        for key in _MACHINE_SPECIFIC_PATH_KEYS:
            paths.pop(key, None)
    destination.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")


@pytest.fixture
def project():
    """A temp project: the Buduunkhad fixture config + register copied in, rooted at a short dir."""
    from mining_pipeline.config import load_config, load_register

    work = _short_workdir()
    cfg_dir = work / "config"
    area_dir = cfg_dir / "areas"
    area_dir.mkdir(parents=True, exist_ok=True)
    # Mirrors the repository layout: area configs live under config/areas/, and paths inside them
    # resolve against the directory holding config/, not against a fixed number of parents.
    _copy_area_config_without_machine_paths(
        BUDUUNKHAD_CONFIG_DIR / "areas" / "buduunkhad.json", area_dir / "buduunkhad.json"
    )
    shutil.copy(BUDUUNKHAD_CONFIG_DIR / "input_register.csv", cfg_dir / "input_register.csv")
    shutil.copy(BUDUUNKHAD_CONFIG_DIR / "raw_manifest.csv", cfg_dir / "raw_manifest.csv")

    config = load_config(area_dir / "buduunkhad.json")
    _assert_writes_stay_inside(config, work)
    register = load_register(config.register_path)
    try:
        yield config, register, work
    finally:
        shutil.rmtree(work, ignore_errors=True)


@pytest.fixture
def raw_archive(project):
    """Populate raw_root with synthetic files for all 79 register entries."""
    import numpy as np
    from rasterio.transform import from_origin

    from tests.helpers.rasters import write_raster

    config, register, _tmp = project
    raw_root = config.raw_root
    for rec in register:
        dest = raw_root / rec.evidence_group / rec.filename
        dest.parent.mkdir(parents=True, exist_ok=True)
        if rec.no == config.boundary.input_no:
            make_boundary_kmz(dest)
        elif rec.file_type == "raster":
            # alternate native CRS so the audit sees both reproject/no-reproject; the origin sits
            # roughly over the Buduunkhad area (~96.5E, 45.5N) in EPSG:4326
            write_raster(
                dest,
                np.arange(100, dtype="uint8").reshape(10, 10),
                crs=config.target_epsg if rec.no % 2 == 0 else 4326,
                transform=from_origin(96.5, 45.6, 0.01, 0.01),
                nodata=0,
            )
        else:
            dest.write_bytes(f"synthetic placeholder for #{rec.no} {rec.filename}".encode())
    return config, register, raw_root
