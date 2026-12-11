"""Secret-free runtime identities used to bind resumable scientific outputs."""

from __future__ import annotations

import platform
import sys
from importlib.metadata import PackageNotFoundError, version

from mining_pipeline import __version__

_DISTRIBUTIONS = (
    "affine",
    "choclo",
    "contourpy",
    "discretize",
    "gempy",
    "gempy-engine",
    "geomaglib",
    "geopandas",
    "h5py",
    "harmonica",
    "matplotlib",
    "mkl",
    "numba",
    "numpy",
    "pandas",
    "Pillow",
    "pyarrow",
    "pydantic",
    "pydiso",
    "pymatsolver",
    "pyogrio",
    "pypardiso",
    "pyproj",
    "pyvista",
    "rasterio",
    "scikit-image",
    "scikit-learn",
    "scipy",
    "shapely",
    "simpeg",
    "verde",
    "vtk",
    "xarray",
    "xrft",
)


def execution_environment(extra_distributions: tuple[str, ...] = ()) -> dict[str, str]:
    """Return stable software identities without paths, host names, users, or credentials.

    ``extra_distributions`` names further installed distributions one computation depends on
    beyond those every run records.
    """

    values = {
        "architecture": platform.machine() or "unknown",
        "mining_pipeline": __version__,
        "gdal": _module_attribute("rasterio", "__gdal_version__"),
        "geos": _module_attribute("shapely", "geos_version_string"),
        "operating_system": platform.system() or "unknown",
        "operating_system_release": platform.release() or "unknown",
        "proj": _module_attribute("pyproj", "proj_version_str"),
        "python_implementation": sys.implementation.name,
        "python_version": platform.python_version(),
    }
    for distribution in (*_DISTRIBUTIONS, *extra_distributions):
        values[f"package:{distribution}"] = _distribution_version(distribution)
    return dict(sorted(values.items()))


def _distribution_version(distribution: str) -> str:
    try:
        return version(distribution)
    except PackageNotFoundError:
        return "not-installed"


def computation_identity(
    seed_modules: tuple[str, ...], *, extra_distributions: tuple[str, ...] = ()
) -> dict:
    """Bind numerical reuse to the transitive source and installed numerical libraries."""
    from mining_pipeline.core.datasets.code_identity import scoped_code_digest

    return {
        "code_sha256": scoped_code_digest(seed_modules),
        "environment": execution_environment(extra_distributions),
    }


def _module_attribute(module_name: str, attribute: str) -> str:
    try:
        module = __import__(module_name)
    except ImportError:
        return "not-installed"
    value = getattr(module, attribute, None)
    return str(value) if value else "unknown"
