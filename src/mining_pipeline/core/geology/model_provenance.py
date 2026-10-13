"""Bindings for an isolated model, including the actual terrain queries it consumed."""

from __future__ import annotations

import dataclasses
import importlib.metadata
import math
import platform
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd
from shapely.geometry.base import BaseGeometry

from mining_pipeline.core.datasets.fingerprints import sha256_file, sha256_value

VERIFIED_REQUESTED_INPUTS = "verified requested inputs and producing dependencies"
VERIFIED_PRODUCER = (
    "verified producing dependencies; current inputs require an expected fingerprint"
)
VERIFIED_MANIFEST_STATUSES = frozenset((VERIFIED_REQUESTED_INPUTS, VERIFIED_PRODUCER))
DIAGNOSTIC_DEPENDENCY_DRIFT = "producing implementation or software differs; diagnostic reuse only"
DIAGNOSTIC_LEGACY = "legacy inputs and implementation unbound; diagnostic reuse only"
DIAGNOSTIC_UNBOUND_MANIFEST = "model metadata unbound; diagnostic reuse only"


def _value(value):
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, BaseGeometry):
        return {"geometry_wkb": value.wkb_hex}
    if isinstance(value, np.generic):
        return _value(value.item())
    if isinstance(value, float) and not math.isfinite(value):
        return {"nonfinite": "nan" if math.isnan(value) else ("+inf" if value > 0 else "-inf")}
    if isinstance(value, (datetime, date, pd.Timestamp)):
        return {"source_datetime": value.isoformat()}
    if isinstance(value, Path):
        return value.as_posix()
    if isinstance(value, dict):
        return {str(key): _value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list, np.ndarray)):
        return [_value(item) for item in value]
    if isinstance(value, (bool, int, float, str)):
        return value
    raise TypeError(f"model source identity cannot represent {type(value).__name__}")


def frame_identity(frame) -> dict:
    crs = getattr(frame, "crs", None)
    material = {
        "columns": [[str(name), str(dtype)] for name, dtype in frame.dtypes.items()],
        "index_names": _value(list(frame.index.names)),
        "index": _value(frame.index.tolist()),
        "rows": _value(list(frame.itertuples(index=False, name=None))),
        "crs": crs.to_wkt() if crs is not None else None,
        "attributes": _value(frame.attrs),
    }
    return {"sha256": sha256_value(material), "rows": len(frame), "crs": material["crs"]}


def implementation_identity() -> dict:
    directory = Path(__file__).parent
    identities = {
        name: sha256_file(directory / name)
        for name in ("geological_model.py", "chronostratigraphy.py", "model_provenance.py")
    }
    package = directory.parents[1]
    for name in (
        "core/geostatistics.py",
        "core/spatial/vector_io.py",
        "core/spatial/model_surfaces.py",
        "core/datasets/fingerprints.py",
    ):
        identities[name] = sha256_file(package / name)
    return identities


def software_identity() -> dict:
    versions = {"python": platform.python_version()}
    for name in (
        "gempy",
        "gempy-engine",
        "numpy",
        "scipy",
        "pandas",
        "geopandas",
        "shapely",
        "rasterio",
        "pyvista",
        "vtk",
        "pyproj",
        "fiona",
        "pyogrio",
    ):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = "not installed"
    return versions


def model_identity(
    *,
    geology,
    terrain_samples,
    target_epsg: int,
    settings,
    historical=None,
    vertical_datum: str = "unknown",
    source_hashes: dict[str, str] | None = None,
    dem_path: Path | None = None,
) -> dict:
    """Bind supplied values; an unprovided raw raster or datum cannot be reconstructed."""

    samples = np.asarray(terrain_samples, dtype="<f8")
    if samples.ndim != 2 or samples.shape[1] != 3:
        raise ValueError(
            "terrain identity requires easting, northing and supplied elevation samples"
        )
    sources = dict(source_hashes or {})
    if dem_path is not None:
        path = Path(dem_path)
        if not path.is_file():
            raise ValueError(f"supplied DEM identity path does not exist: {path}")
        sources["supplied_dem"] = sha256_file(path)
    inputs = {
        "geology": frame_identity(geology),
        "terrain_samples": {
            "sha256": sha256_value(_value(samples)),
            "samples": len(samples),
            "columns": ["easting_m", "northing_m", "supplied_elevation_m"],
            "basis": "actual callback values at all queried coordinates, including missing support; not an inferred raw-raster identity",
        },
    }
    if historical is not None:
        names = (
            [field.name for field in dataclasses.fields(historical)]
            if dataclasses.is_dataclass(historical)
            else list(vars(historical))
        )
        frames = {
            name: frame_identity(getattr(historical, name))
            for name in names
            if not name.startswith("_") and hasattr(getattr(historical, name), "columns")
        }
        inputs["historical_frames"] = frames
        if getattr(historical, "sources", None):
            inputs["historical_source_records"] = {
                "sha256": sha256_value(_value(historical.sources))
            }
    material = {
        "contract_version": "1.0",
        "inputs": inputs,
        "settings": _value(dataclasses.asdict(settings)),
        "code": implementation_identity(),
        "software": software_identity(),
        "crs": f"EPSG:{target_epsg}",
        "vertical_datum": str(vertical_datum or "unknown"),
        "supplied_source_hashes": sources,
    }
    return {**material, "fingerprint": sha256_value(material)}


def verify_identity(identity: dict, *, expected_fingerprint: str | None = None) -> str:
    material = {key: value for key, value in identity.items() if key != "fingerprint"}
    if sha256_value(material) != identity.get("fingerprint"):
        raise ValueError("geological model source fingerprint is invalid")
    if expected_fingerprint is not None and identity["fingerprint"] != expected_fingerprint:
        raise ValueError("geological model source fingerprint does not match the requested inputs")
    if (
        identity.get("code") != implementation_identity()
        or identity.get("software") != software_identity()
    ):
        return DIAGNOSTIC_DEPENDENCY_DRIFT
    if expected_fingerprint is not None:
        return VERIFIED_REQUESTED_INPUTS
    return VERIFIED_PRODUCER


def output_identity(paths) -> list[dict]:
    return [
        {"file": path.name, "bytes": path.stat().st_size, "sha256": sha256_file(path)}
        for path in paths
        if path is not None
    ]


def verify_outputs(directory: Path, identities: list[dict]) -> None:
    from mining_pipeline.config import _portable_component

    for identity in identities:
        name = str(identity["file"])
        _portable_component(name)
        path = directory / name
        if path.is_symlink():
            raise ValueError(
                f"geological model output integrity cannot follow a symbolic link: {name}"
            )
        if (
            not path.is_file()
            or path.stat().st_size != identity["bytes"]
            or sha256_file(path) != identity["sha256"]
        ):
            raise ValueError(f"geological model output integrity failed: {name}")


def seal_model_manifest(manifest: dict) -> dict:
    material = {
        key: value
        for key, value in manifest.items()
        if key not in {"manifest_sha256", "reuse_verification"}
    }
    return {**material, "manifest_sha256": sha256_value(_value(material))}


def verify_model_manifest(
    directory: Path,
    manifest: dict,
    *,
    package_filename: str,
    expected_fingerprint: str | None = None,
) -> str:
    """Return a stable VERIFIED_MANIFEST_STATUSES member only for a fully bound producing bundle.

    An expected source fingerprint additionally establishes the requested inputs. Hashes detect
    altered local products and selections, rather than authenticating an external publisher.
    """
    from mining_pipeline.config import _portable_component

    selected = [package_filename]
    selected.extend(str(manifest[key]) for key in ("voxels", "bedrock_raster") if manifest.get(key))
    selected.extend(str(surface["file"]) for surface in manifest.get("surfaces", []))
    for name in selected:
        _portable_component(name)
        if (directory / name).is_symlink():
            raise ValueError(f"geological model selected artifact is a symbolic link: {name}")
    if "provenance" not in manifest:
        if expected_fingerprint is not None:
            raise ValueError("legacy geological model cannot verify the requested inputs")
        return DIAGNOSTIC_LEGACY
    status = verify_identity(manifest["provenance"], expected_fingerprint=expected_fingerprint)
    identities = manifest.get("output_integrity")
    if not isinstance(identities, list) or not identities:
        raise ValueError("geological model output integrity is missing")
    names = [str(identity["file"]) for identity in identities]
    if len(names) != len({name.casefold() for name in names}):
        raise ValueError("geological model output integrity repeats a filename")
    if not set(selected) <= set(names) or not manifest.get("voxels"):
        raise ValueError("geological model selected artifacts are unbound from output integrity")
    verify_outputs(directory, identities)
    if "manifest_sha256" not in manifest:
        return DIAGNOSTIC_UNBOUND_MANIFEST
    material = {
        key: value
        for key, value in manifest.items()
        if key not in {"manifest_sha256", "reuse_verification"}
    }
    if sha256_value(_value(material)) != manifest["manifest_sha256"]:
        raise ValueError("geological model manifest integrity failed")
    return status
