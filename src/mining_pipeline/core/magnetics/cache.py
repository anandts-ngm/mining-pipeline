"""Content-verified reuse of completed magnetic inversion scopes."""

import hashlib
import json
from pathlib import Path

import numpy as np

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.environment_identity import computation_identity
from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.run_artifacts import (
    ArtifactSealError,
    RunOutputArtifact,
    require_regular_file_under,
)
from mining_pipeline.core.spatial.sidecars import find_sidecars

_MANIFEST = "Numerical_Reuse.json"


def solver_identity(dem: Path | None, *, constraint_paths=(), settings=None):
    # Overlapping constraints are applied in order; sorting or deduplicating changes precedence.
    constraints = [
        {
            "source_sha256": sha256_file(Path(path)),
            "sidecar_sha256": [sha256_file(p) for p in find_sidecars(Path(path))],
        }
        for path in constraint_paths
    ]
    identity = {
        **computation_identity(("mining_pipeline.core.magnetics.numerical_inversion",)),
        "terrain_sha256": sha256_file(dem) if dem is not None and dem.is_file() else None,
        "constraint_sha256": constraints,
    }
    if settings is not None:
        identity["solver_settings"] = {
            key: str(value) if isinstance(value, Path) else value
            for key, value in settings.to_dict().items()
            if key.startswith("inversion_")
            or key
            in {
                "depth_of_investigation",
                "doi_reference_susceptibility_si",
                "doi_threshold",
                "max_inversion_observations",
                "target_epsg",
                "target_depth_m",
                "dem_vertical_offset_m",
                "ground_sensor_height_m",
            }
        }
    return identity


def _validate_models(directory):
    import pyvista as pv

    for pattern, quantities in (
        ("*Scalar*Model*.vtu", ("susceptibility_si", "sensitivity")),
        (
            "*MVI*Model*.vtu",
            (
                "magnetization_x_si",
                "magnetization_y_si",
                "magnetization_z_si",
                "magnetization_amplitude_si",
                "sensitivity",
            ),
        ),
    ):
        paths = list(directory.glob(pattern))
        if len(paths) != 1:
            raise ValueError(f"expected one model for {pattern}")
        model = pv.read(paths[0])
        if not model.n_cells or not np.isfinite(model.points).all():
            raise ValueError("empty or nonfinite model geometry")
        for quantity in quantities:
            if quantity not in model.cell_data or not np.isfinite(model.cell_data[quantity]).any():
                raise ValueError(f"model lacks finite {quantity}")
    metadata = list(directory.glob("*Inversion_Metadata*.json"))
    if len(metadata) != 1 or not json.loads(metadata[0].read_text(encoding="utf8")):
        raise ValueError("missing inversion metadata")


def seal_scope(directory: Path, *, prepared_sha256: str, identity: dict) -> Path:
    _validate_models(directory)
    records = [
        RunOutputArtifact(
            path=p.relative_to(directory).as_posix(),
            size_bytes=p.stat().st_size,
            sha256=sha256_file(p),
        ).model_dump()
        for p in sorted(directory.rglob("*"))
        if p.is_file()
        and (
            p.suffix == ".vtu"
            and "Model" in p.name
            or p.suffix == ".parquet"
            and "Residuals" in p.name
            or "Inversion_Metadata" in p.name
            and p.suffix == ".json"
            or "Response_Validation" in p.name
            and p.suffix in {".json", ".parquet"}
        )
    ]
    document = {
        "version": 2,
        "prepared_sha256": prepared_sha256,
        "identity": identity,
        "files": records,
    }
    path = directory / _MANIFEST
    atomic_bytes(path, (json.dumps(document, sort_keys=True, indent=2) + "\n").encode())
    return path


def verified_scope(directory: Path, *, prepared_sha256: str, identity: dict) -> bool:
    try:
        document = json.loads((directory / _MANIFEST).read_text(encoding="utf8"))
        if (
            document["version"] != 2
            or document["identity"] != identity
            or document["prepared_sha256"] != prepared_sha256
            or not document["files"]
        ):
            return False
        for item in document["files"]:
            record = RunOutputArtifact.model_validate(item)
            path = require_regular_file_under(
                directory, directory / record.path, description="cached inversion"
            )
            if path.stat().st_size != record.size_bytes or sha256_file(path) != record.sha256:
                return False
        _validate_models(directory)
        return True
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, ArtifactSealError):
        return False


def prepared_digest(prepared, resolution, depth, geometry):
    digest = hashlib.sha256()
    for name in (
        "locations",
        "topography",
        "observed",
        "uncertainty",
        "amplitude",
        "inclination",
        "declination",
    ):
        values = np.ascontiguousarray(prepared[name], dtype="<f8")
        digest.update(name.encode())
        digest.update(str(values.shape).encode())
        digest.update(values.tobytes())
    digest.update(np.asarray([*resolution, depth], dtype="<f8").tobytes())
    digest.update(json.dumps(prepared.get("field_metadata", {}), sort_keys=True).encode())
    if "removed_median_nt" in prepared:
        digest.update(np.asarray(prepared["removed_median_nt"], dtype="<f8").tobytes())
    for name in ("source_row_to_observation", "source_weights"):
        if name in prepared:
            values = np.ascontiguousarray(prepared[name], dtype="<f8")
            digest.update(name.encode())
            digest.update(str(values.shape).encode())
            digest.update(values.tobytes())
    digest.update(prepared.get("original_observation_sha256", "").encode())
    if geometry is not None:
        digest.update(geometry.normalize().wkb)
    return digest.hexdigest()
