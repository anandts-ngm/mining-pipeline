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
        for name in (
            "geological_model.py",
            "model_scenarios.py",
            "chronostratigraphy.py",
            "model_provenance.py",
            "gempy_solve.py",
            "structural_model.py",
            "fault_model.py",
            "fold_model.py",
        )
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


#: The installed distributions that compute a GemPy model (its ``pytorch`` backend): their
#: version, build tag included (``2.14.0+cpu``), is part of what a reused model must match.
MODEL_BACKENDS = ("torch",)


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
        "pyogrio",
        *MODEL_BACKENDS,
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
        inputs["historical_frames"] = {
            name: frame_identity(value)
            for name, value in vars(historical).items()
            if not name.startswith("_") and hasattr(value, "columns")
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


#: The code that builds a geological model from its requested inputs: the builder, the
#: structure it is handed (whose methods place the faults and folds during the build) and the
#: reader of the terrain raster. Their static import closure is part of the requested inputs.
MODEL_CODE_SEEDS = (
    "mining_pipeline.core.geology.geological_model",
    "mining_pipeline.core.geology.structural_model",
    "mining_pipeline.core.terrain.terrain_sampling",
)
#: 1.1.0 records the numerical backend GemPy computes with (:data:`MODEL_BACKENDS`); a model
#: recorded in 1.0.0 named the backend it asked for but not the installed one, so it is built
#: again rather than reused under a backend nobody recorded.
REQUESTED_INPUTS_VERSION = "1.1.0"

#: What each part of the requested inputs is, in the words a refusal uses.
REQUESTED_INPUT_PARTS = {
    "map": "the geological map as the model reads it",
    "extent_m": "the modelled extent",
    "settings": "geology.model_settings",
    "model_prefix": "geology.model_prefix",
    "crs": "the coordinate reference system",
    "vertical_datum": "the vertical datum",
    "terrain": "the terrain raster",
    "drill_logs": "the collars and logs that pin the cover (blind holes left out)",
    "blind_holes": "the blind holes",
    "logged_contacts": "the logged contacts (geology.logged_contacts)",
    "measured_orientations": "the measured attitudes (geology.structures)",
    "structure": "the modelled faults and folds",
    "code": "the code that builds the model",
    "environment": "the software environment",
}


def terrain_identity(path: Path) -> dict:
    """The bytes of the terrain raster a model's ground is sampled from, and of its sidecars."""

    from mining_pipeline.core.spatial.sidecars import find_sidecars

    return {
        "sha256": sha256_file(Path(path)),
        "sidecar_sha256": sorted(sha256_file(item) for item in find_sidecars(Path(path))),
    }


def requested_inputs(
    *,
    geology,
    extent_xy,
    settings,
    prefix: str,
    target_epsg: int,
    vertical_datum: str,
    terrain: dict | None,
    historical,
    blind_holes,
    logged_contacts,
    measured_orientations,
    structure,
) -> dict:
    """Everything ``build_geological_model`` reads, part by part, and its fingerprint.

    It is known before the build, unlike the model's ``provenance``, which records the terrain
    values the build happened to query, so a saved model can be checked against today's inputs
    without building it (:func:`requested_input_differences`). ``terrain`` is
    :func:`terrain_identity` of the raster the terrain is read from, or None where it is read
    from no file. Tables are identified by their content (:func:`frame_identity`), and the code
    by the static import closure of :data:`MODEL_CODE_SEEDS`.
    """

    from mining_pipeline.core.datasets.code_identity import static_dependency_records
    from mining_pipeline.core.datasets.environment_identity import execution_environment

    def table(frame):
        return None if frame is None else frame_identity(frame)

    parts = {
        "map": frame_identity(geology),
        "extent_m": [float(value) for value in extent_xy],
        "settings": _value(dataclasses.asdict(settings)),
        "model_prefix": str(prefix),
        "crs": f"EPSG:{int(target_epsg)}",
        "vertical_datum": str(vertical_datum or "unknown"),
        "terrain": terrain,
        "drill_logs": None
        if historical is None
        else {
            name: frame_identity(value)
            for name, value in vars(historical).items()
            if not name.startswith("_") and hasattr(value, "columns")
        },
        "blind_holes": sorted(str(hole) for hole in blind_holes),
        "logged_contacts": table(logged_contacts),
        "measured_orientations": table(measured_orientations),
        "structure": None if structure is None else structure.identity(),
        "code": {
            record.path: record.sha256 for record in static_dependency_records(MODEL_CODE_SEEDS)
        },
        "environment": execution_environment(MODEL_BACKENDS),
    }
    return {
        "version": REQUESTED_INPUTS_VERSION,
        "parts": parts,
        "fingerprint": sha256_value(parts),
    }


def requested_input_differences(recorded, current: dict) -> list[str]:
    """How the requested inputs a saved model records differ from ``current``, in words; empty
    only where every part is the same, so the model is the one ``current`` would build."""

    if not isinstance(recorded, dict) or not isinstance(recorded.get("parts"), dict):
        return [
            "the model records no requested inputs: it was built before they were recorded, so "
            "what it was built from cannot be compared with this run"
        ]
    if recorded.get("version") != current["version"]:
        return [
            f"the model records its requested inputs in version {recorded.get('version')} and "
            f"this code in {current['version']}"
        ]
    if sha256_value(recorded["parts"]) != recorded.get("fingerprint"):
        return ["the model's record of its requested inputs does not match its own fingerprint"]
    old, new = recorded["parts"], current["parts"]
    return [
        _part_difference(name, old.get(name), new.get(name))
        for name in sorted(set(old) | set(new))
        if sha256_value(old.get(name)) != sha256_value(new.get(name))
    ]


def _part_difference(name: str, old, new) -> str:
    label = REQUESTED_INPUT_PARTS.get(name, name)
    if name == "blind_holes":
        added = sorted(set(new or []) - set(old or []))
        removed = sorted(set(old or []) - set(new or []))
        said = []
        if added:
            said.append(f"{', '.join(added)} added")
        if removed:
            said.append(f"{', '.join(removed)} removed")
        return f"{label}: {'; '.join(said)}"
    # A table's identity is compared whole; any other record is compared key by key, so the
    # refusal names the setting, module or package that changed.
    if isinstance(old, dict) and isinstance(new, dict) and "rows" not in new:
        keys = sorted(set(old) | set(new), key=str)
        changed = [key for key in keys if sha256_value(old.get(key)) != sha256_value(new.get(key))]
        shown = []
        for key in changed[:8]:
            if key not in old:
                shown.append(f"{key} added")
            elif key not in new:
                shown.append(f"{key} removed")
            elif name == "code":
                shown.append(f"{key} changed")
            else:
                shown.append(f"{key} {_brief(old[key])} now {_brief(new[key])}")
        more = f"; and {len(changed) - 8} more" if len(changed) > 8 else ""
        return f"{label}: {'; '.join(shown)}{more}"
    return f"{label}: {_brief(old)} now {_brief(new)}"


def _brief(value) -> str:
    if value is None:
        return "none"
    if isinstance(value, dict) and "sha256" in value:
        rows = f"{value['rows']} rows, " if "rows" in value else ""
        return f"({rows}sha256 {str(value['sha256'])[:12]})"
    text = str(value)
    return text if len(text) <= 80 else f"{text[:77]}..."


def bundle_files(manifest: dict) -> list[str]:
    """The files of a model's bundle its manifest binds by their hashes (``output_integrity``)."""

    return [str(identity["file"]) for identity in manifest.get("output_integrity", [])]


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
    from mining_pipeline.core.datasets.paths import portable_component as _portable_component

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
    from mining_pipeline.core.datasets.paths import portable_component as _portable_component

    selected = [package_filename]
    selected.extend(str(manifest[key]) for key in ("voxels", "bedrock_raster") if manifest.get(key))
    selected.extend(str(surface["file"]) for surface in manifest.get("surfaces", []))
    selected.extend(str(surface["file"]) for surface in manifest.get("fault_surfaces", []))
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
