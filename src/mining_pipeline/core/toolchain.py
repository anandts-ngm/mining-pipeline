"""Discovery and subprocess setup for the installed GDAL command-line tools."""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Sequence
from pathlib import Path

_EXECUTABLES = {
    "gdalwarp": ("gdalwarp.exe", "gdalwarp"),
    "gdalinfo": ("gdalinfo.exe", "gdalinfo"),
}


def find_gdalwarp() -> Path | None:
    return find_executable("gdalwarp", env_var="MINING_PIPELINE_GDAL_BIN")


def find_gdalinfo() -> Path | None:
    configured = os.environ.get("MINING_PIPELINE_GDAL_BIN")
    if configured is not None:
        if not configured.strip():
            return None
        value = Path(configured).expanduser()
        if value.is_file():
            value = value.with_name("gdalinfo.exe" if value.suffix else "gdalinfo")
        else:
            value = value / ("gdalinfo.exe" if os.name == "nt" else "gdalinfo")
        return value.resolve() if value.is_file() else None
    return find_executable("gdalinfo")


def find_executable(name: str, *, env_var: str | None = None) -> Path | None:
    """Find a named tool from an override, PATH, or an installed QGIS/OSGeo4W tree."""

    names = _EXECUTABLES[name]
    if env_var is not None and env_var in os.environ:
        configured = os.environ[env_var].strip()
        if not configured:
            return None
        return _from_configured_path(Path(configured).expanduser(), names)

    for candidate_name in names:
        candidate = shutil.which(candidate_name)
        if candidate:
            return Path(candidate).resolve()

    candidates = [
        directory / candidate_name
        for directory in _installed_bin_directories()
        for candidate_name in names
        if (directory / candidate_name).is_file()
    ]
    return max(candidates, key=_natural_path_key).resolve() if candidates else None


def subprocess_environment(executable: Path) -> dict[str, str]:
    """Return an environment that exposes the executable's sibling libraries and CRS data."""

    executable = Path(executable).resolve()
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join((str(executable.parent), env.get("PATH", "")))
    share = executable.parent.parent / "share"
    if (share / "proj").is_dir():
        env["PROJ_LIB"] = str(share / "proj")
    if (share / "gdal").is_dir():
        env["GDAL_DATA"] = str(share / "gdal")
    return env


def _from_configured_path(value: Path, names: Sequence[str]) -> Path | None:
    if value.is_file():
        if value.name.casefold() in {name.casefold() for name in names}:
            return value.resolve()
        for name in names:
            sibling_path = value.with_name(name)
            if sibling_path.is_file():
                return sibling_path.resolve()
        return None
    for name in names:
        candidate = value / name
        if candidate.is_file():
            return candidate.resolve()
    return None


def _installed_bin_directories() -> tuple[Path, ...]:
    roots = (Path("C:/Program Files"), Path("C:/OSGeo4W"), Path("C:/OSGeo4W64"))
    directories: set[Path] = set()
    for root in roots:
        if not root.is_dir():
            continue
        if root.name.casefold().startswith("osgeo4w"):
            directories.add(root / "bin")
        directories.update(path / "bin" for path in root.glob("QGIS*") if path.is_dir())
        directories.update(path / "bin" for path in root.glob("OSGeo4W*") if path.is_dir())
    return tuple(sorted(directories, key=_natural_path_key))


def _natural_path_key(path: Path) -> tuple[object, ...]:
    return tuple(
        int(part) if part.isdigit() else part.casefold()
        for part in re.split(r"(\d+)", path.as_posix())
    )
