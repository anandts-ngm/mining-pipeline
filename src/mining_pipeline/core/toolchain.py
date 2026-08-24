"""Discovery and subprocess setup for the installed geospatial toolchain."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    executable: Path
    version: str


@dataclass(frozen=True, slots=True)
class Capability:
    name: str
    role: str
    importance: str
    status: str
    version: str = ""
    location: str = ""


_EXECUTABLES = {
    "gdalwarp": ("gdalwarp.exe", "gdalwarp"),
    "gdalinfo": ("gdalinfo.exe", "gdalinfo"),
    "pdal": ("pdal.exe", "pdal"),
    "qgis_process": (
        "qgis_process.exe",
        "qgis_process-qgis.bat",
        "qgis_process.bat",
        "qgis_process",
    ),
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


def find_pdal() -> Path | None:
    return find_executable("pdal", env_var="MINING_PIPELINE_PDAL_BIN")


def find_qgis_process() -> Path | None:
    return find_executable("qgis_process", env_var="MINING_PIPELINE_QGIS_BIN")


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


def sibling(executable: Path, name: str) -> Path | None:
    for candidate_name in _EXECUTABLES[name]:
        candidate = Path(executable).parent / candidate_name
        if candidate.is_file():
            return candidate.resolve()
    return None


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


def command(executable: Path, arguments: Iterable[str]) -> list[str]:
    return [str(executable), *arguments]


def inspect_tool(name: str, executable: Path | None = None) -> Tool | None:
    executable = executable or find_executable(name)
    if executable is None:
        return None
    arguments = ("--version",)
    completed = subprocess.run(
        command(executable, arguments),
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
        env=subprocess_environment(executable),
    )
    output = (completed.stdout or completed.stderr).strip()
    first_line = next(
        (
            line.strip()
            for line in output.splitlines()
            if line.strip() and set(line.strip()) != {"-"}
        ),
        "unknown",
    )
    return Tool(name=name, executable=executable, version=first_line)


def inventory() -> tuple[Tool, ...]:
    tools = []
    for name, finder in (
        ("qgis_process", find_qgis_process),
        ("gdalinfo", find_gdalinfo),
        ("pdal", find_pdal),
    ):
        executable = finder()
        if executable is not None:
            tools.append(inspect_tool(name, executable))
    return tuple(tool for tool in tools if tool is not None)


def capabilities() -> tuple[Capability, ...]:
    """Report the methodology tool matrix without installing optional or future software."""

    executable_tools = {tool.name: tool for tool in inventory()}
    qgis = executable_tools.get("qgis_process")
    gdal = executable_tools.get("gdalinfo")
    pdal = executable_tools.get("pdal")
    raster_packages = _distribution_versions(("rasterio", "rioxarray", "xarray"))
    vector_packages = _distribution_versions(("geopandas", "shapely"))
    cloudcompare = _find_named_executable(
        ("CloudCompare.exe", "CloudCompare"),
        ("C:/Program Files/CloudCompare*/CloudCompare.exe",),
    )
    odm_version, odm_location = _nodeodm_status()
    gpkg = _geopackage_status()
    rows = [
        _executable_capability("QGIS", "GIS environment throughout 01-11", "Core", qgis),
        _executable_capability("GDAL", "raster/vector transformation", "Core", gdal),
        Capability("GeoPackage", "portable geological data", "Core", *gpkg),
        Capability(
            "PostGIS",
            "centralized project database when required",
            "High",
            "configured" if _postgis_configured() else "not configured",
        ),
        Capability(
            "Rasterio/Rioxarray/Xarray",
            "raster automation",
            "Core",
            "available" if len(raster_packages) == 3 else "partial",
            "; ".join(raster_packages),
        ),
        Capability(
            "GeoPandas/Shapely",
            "vector automation",
            "Core",
            "available" if len(vector_packages) == 2 else "partial",
            "; ".join(vector_packages),
        ),
        _executable_capability("PDAL", "LiDAR pipeline in Phase 05", "Core", pdal),
        Capability(
            "CloudCompare",
            "point-cloud/3D QA",
            "High",
            "available" if cloudcompare else "not installed",
            location=str(cloudcompare or ""),
        ),
        Capability(
            "OpenDroneMap",
            "photogrammetry processing when raw photographs exist",
            "High",
            "available" if odm_version else "service unavailable",
            odm_version,
            odm_location,
        ),
        Capability(
            "QField",
            "Phase 06+ field acquisition",
            "Core",
            "integrated",
            location="QField/QGIS capture readers and QField package outputs",
        ),
        _module_capability(
            "PyVista/VTK", "3D geological visualization", "High", ("pyvista", "vtk")
        ),
        _module_capability(
            "LoopStructural", "conceptual structural modelling", "Optional", ("LoopStructural",)
        ),
        _module_capability("GemPy", "conceptual 3D geology", "Optional", ("gempy",)),
        _module_capability("PyGMI", "Phase 11 geophysics", "High once acquired", ("pygmi",)),
        _module_capability(
            "Harmonica", "magnetics/gravity", "High where applicable", ("harmonica",)
        ),
        _module_capability(
            "SimPEG", "IP/resistivity/magnetic inversion", "High where applicable", ("simpeg",)
        ),
        _module_capability("PyGSLIB", "resource geostatistics", "Future", ("pygslib",)),
        _module_capability("GeostatsPy", "resource geostatistics", "Future", ("geostatspy",)),
        _module_capability("MiningPy", "mine planning", "Future", ("miningpy",)),
        Capability("Pit optimization", "outside Phases 01-11", "Future", "out of scope"),
        Capability("Resource block modelling", "outside Phases 01-11", "Future", "out of scope"),
    ]
    return tuple(rows)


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


def _executable_capability(name: str, role: str, importance: str, tool: Tool | None) -> Capability:
    return Capability(
        name,
        role,
        importance,
        "available" if tool else "not installed",
        tool.version if tool else "",
        str(tool.executable) if tool else "",
    )


def _module_capability(
    name: str, role: str, importance: str, distributions: tuple[str, ...]
) -> Capability:
    packages = _distribution_versions(distributions)
    return Capability(
        name,
        role,
        importance,
        "available" if len(packages) == len(distributions) else "not installed",
        "; ".join(packages),
    )


def _distribution_versions(distributions: tuple[str, ...]) -> tuple[str, ...]:
    found: list[str] = []
    for distribution in distributions:
        try:
            found.append(f"{distribution} {metadata.version(distribution)}")
        except metadata.PackageNotFoundError:
            continue
    return tuple(found)


def _geopackage_status() -> tuple[str, str, str]:
    try:
        import fiona

        available = "GPKG" in fiona.supported_drivers
        return (
            "available" if available else "driver unavailable",
            f"Fiona {metadata.version('fiona')}",
            "GDAL GPKG driver",
        )
    except (ImportError, metadata.PackageNotFoundError):
        return "not installed", "", ""


def _postgis_configured() -> bool:
    return any(
        os.environ.get(name)
        for name in ("MINING_PIPELINE_POSTGIS_DSN", "POSTGIS_DSN", "DATABASE_URL")
    )


def _find_named_executable(names: tuple[str, ...], patterns: tuple[str, ...]) -> Path | None:
    for name in names:
        found = shutil.which(name)
        if found:
            return Path(found).resolve()
    candidates: list[Path] = []
    for pattern in patterns:
        value = Path(pattern)
        root = Path(value.anchor) if value.anchor else Path.cwd()
        relative = str(value.relative_to(root)) if value.anchor else pattern
        candidates.extend(path for path in root.glob(relative) if path.is_file())
    return max(candidates, key=_natural_path_key).resolve() if candidates else None


def _nodeodm_status() -> tuple[str, str]:
    import json
    import urllib.error
    import urllib.request

    endpoint = os.environ.get("MINING_PIPELINE_NODEODM_URL", "http://127.0.0.1:3000/info")
    try:
        with urllib.request.urlopen(endpoint, timeout=1.0) as response:  # noqa: S310 - local status probe
            payload = json.load(response)
        version = str(payload.get("version") or payload.get("engineVersion") or "available")
        return version, endpoint
    except (OSError, RuntimeError, ValueError, urllib.error.URLError):
        return "", endpoint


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
