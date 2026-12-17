"""``interpretation.scene-clouds``: the drone point clouds a licence's 3-D view draws over its dug
trenches, each thinned once for the browser.

The clouds are the drone photogrammetry pipeline's (DPP) finished product, read as delivered
(``core/spatial/point_clouds``): a cloud is taken only once DPP's checks of it have all passed and
its bytes are those the manifest records. Each is thinned to one point a voxel of the display
spacing (the processing standard's ``display_spacing_m``) and written in the 3-D view's 16-bit
steps with its recorded colours, in its own frame and heights. ``interpretation.scene`` reads the
run (its ``cloud_run``), places each cloud over the dug trench its specification names and lifts
it to the view's heights there. Thinning 35 million points takes about 15 s, so a view drawn
again reads the run rather than thinning its clouds again.
"""

from __future__ import annotations

import io
import statistics
from collections import Counter
from pathlib import Path
from typing import Any, cast

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.fingerprints import sha256_bytes, sha256_file
from mining_pipeline.core.datasets.paths import portable_component
from mining_pipeline.core.datasets.run_folders import run_folder
from mining_pipeline.core.processing_standard import read_specification
from mining_pipeline.strict_json import load_json, write_json

OPERATION_ID = "interpretation.scene-clouds"
#: The run's record of its clouds, beside their display copies.
FACTS = "Scene_Clouds.json"


class CloudSpec(BaseModel):
    """The clouds a run prepares: the DPP manifest (a path relative to the specification) and the
    blocks of it to draw, by their ids, at the display spacing."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    manifest: str
    blocks: tuple[str, ...] = Field(min_length=1)
    display_spacing_m: float = Field(gt=0)
    standard_exceptions: dict[str, str] = Field(default_factory=dict)

    @field_validator("blocks")
    @classmethod
    def _distinct(cls, blocks: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(blocks)) != len(blocks):
            raise ValueError("each block is named once")
        for block in blocks:
            portable_component(block)
        return blocks


def manifest_path(spec: dict[str, Any], base: Path) -> Path:
    """The manifest a specification names, relative to the specification's folder ``base``."""

    path = Path(str(spec.get("manifest", "")))
    return (path if path.is_absolute() else Path(base) / path).resolve()


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The files a run reads: the manifest and the cloud file of each block it names, each
    block's entry checked as the run checks it, so a cloud DPP did not pass is refused before the
    run starts."""

    from mining_pipeline.core.spatial import point_clouds

    path = manifest_path(spec, base)
    manifest = point_clouds.read_manifest(path)
    paths = [path]
    for block in spec.get("blocks") or ():
        entry = point_clouds.cloud_entry(manifest, str(block))
        folder = path.parent
        paths.append((folder / str(entry["cloud"]["path"])).resolve())
    return paths


def _npy(array: np.ndarray) -> bytes:
    buffer = io.BytesIO()
    np.lib.format.write_array(buffer, np.ascontiguousarray(array), allow_pickle=False)
    return buffer.getvalue()


def _ppk(entry: dict[str, Any]) -> dict[str, Any]:
    """The PPK coverage DPP measured and the warnings its logs carry, each with how many of the
    recordings carry it."""

    ppk = recorded if isinstance(recorded := entry.get("ppk"), dict) else {}
    sessions = [item for item in ppk.get("sessions") or [] if isinstance(item, dict)]
    warnings = Counter(str(text) for item in sessions for text in item.get("warnings") or [])
    return {
        "points_timed": ppk.get("points_timed"),
        "points_in_recordings": ppk.get("points_in_recordings"),
        "points_with_base": ppk.get("points_with_base"),
        "recordings": len(sessions),
        "warnings": [
            {"text": text, "recordings": count} for text, count in sorted(warnings.items())
        ],
    }


def _markers(entry: dict[str, Any], manifest: dict[str, Any]) -> dict[str, Any]:
    """The control points DPP compared the cloud with: each difference (the cloud's median height
    near the point less the point's own, so below nought where the cloud lies below it), their
    least, greatest and median, and DPP's limit on them. Shown as DPP measured them; nothing is
    corrected by them."""

    markers = [item for item in entry.get("markers") or [] if isinstance(item, dict)]
    differences = [float(item["difference_m"]) for item in markers]
    parameters = given if isinstance(given := manifest.get("parameters"), dict) else {}
    return {
        "count": len(differences),
        "difference_m": differences,
        "least_m": min(differences) if differences else None,
        "greatest_m": max(differences) if differences else None,
        "median_m": statistics.median(differences) if differences else None,
        "limit_m": parameters.get("max_marker_difference_m"),
        "radius_m": parameters.get("marker_radius_m"),
    }


def _egm2008(entry: dict[str, Any], block: str) -> dict[str, Any]:
    """The step DPP measured from the cloud's heights to EGM2008, which a view in EGM2008 adds."""

    step = entry.get("egm2008")
    if not isinstance(step, dict) or not isinstance(step.get("add_for_egm2008_m"), (int, float)):
        raise ValueError(f"the manifest records no step to EGM2008 for block {block}")
    return {
        key: step.get(key)
        for key in ("add_for_egm2008_m", "definition", "nmad_m", "pairs", "radius_m")
    }


def execute(spec_path: Path, output: Path) -> dict[str, Any]:
    """Thin each block the specification at ``spec_path`` names into ``output``; return the run's
    facts."""

    import time

    from mining_pipeline.core.spatial import point_clouds

    spec = CloudSpec.model_validate(read_specification(Path(spec_path), OPERATION_ID))
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    source = manifest_path(spec.model_dump(), Path(spec_path).parent)
    manifest = point_clouds.read_manifest(source)
    clouds, summary = [], []
    for block in spec.blocks:
        started = time.perf_counter()
        entry = point_clouds.cloud_entry(manifest, block)
        path, digest = point_clouds.cloud_file(source, entry)
        frame = point_clouds.cloud_frame(path, entry)
        thinned = point_clouds.thin_cloud(path, spec.display_spacing_m)
        copy = point_clouds.display_copy(thinned.points, spec.display_spacing_m)
        files = {}
        for name, array in (("positions", copy.steps), ("colours", thinned.colours)):
            data = _npy(array)
            file = f"{block}.{name}.npy"
            atomic_bytes(output / file, data)
            files[name] = {"file": file, "sha256": sha256_bytes(data)}
        clouds.append(
            {
                "block_id": block,
                "flown_utc": entry.get("flown_utc"),
                "cloud": {key: entry["cloud"].get(key) for key in ("path", "bytes")}
                | {"sha256": digest},
                "frame": frame,
                "footprint_wkt": entry.get("footprint_wkt"),
                "area_ha": entry.get("area_ha"),
                "points_recorded": thinned.recorded,
                "points_withheld": thinned.withheld,
                "points_noise": thinned.noise,
                "points_drawn": len(thinned.points),
                "colour_bits": thinned.colour_bits,
                "egm2008": _egm2008(entry, block),
                "ppk": _ppk(entry),
                "markers": _markers(entry, manifest),
                "checks": entry.get("checks"),
                "display": {
                    "spacing_m": spec.display_spacing_m,
                    **files,
                    "quantization_origin_m": copy.corner.tolist(),
                    "quantization_step_m": copy.step.tolist(),
                    "quantization_error_m": copy.error.tolist(),
                },
            }
        )
        summary.append(
            {
                "block_id": block,
                "cloud_sha256": digest,
                "points_recorded": thinned.recorded,
                "points_drawn": len(thinned.points),
                "seconds": round(time.perf_counter() - started, 1),
            }
        )
    record = {
        "manifest": {
            "path": str(source),
            "sha256": sha256_file(source),
            "kind": manifest["kind"],
            "schema_version": manifest["schema_version"],
            "pipeline_version": manifest.get("pipeline_version"),
            "created_utc": manifest.get("created_utc"),
        },
        "display_spacing_m": spec.display_spacing_m,
        "clouds": clouds,
    }
    write_json(output / FACTS, record)
    return {
        "manifest_sha256": record["manifest"]["sha256"],
        "display_spacing_m": spec.display_spacing_m,
        "clouds": summary,
    }


def read_run(folder: Path) -> dict[str, Any]:
    """The clouds a sealed ``interpretation.scene-clouds`` run in ``folder`` prepared, each with
    its display copy read back and checked against the SHA-256 the run recorded: ``positions``
    and ``colours`` beside its record, and the run's id (``run_id``)."""

    folder, run_id = run_folder(Path(folder), OPERATION_ID, FACTS)
    record = load_json(folder / FACTS, label="scene clouds")
    if not isinstance(record, dict) or not isinstance(record.get("clouds"), list):
        raise ValueError(f"{folder / FACTS} lists no clouds")
    record = cast(dict[str, Any], {**record, "run_id": run_id})
    for cloud in record["clouds"]:
        display = cloud["display"]
        for name in ("positions", "colours"):
            data = (folder / portable_component(display[name]["file"])).read_bytes()
            if sha256_bytes(data) != display[name]["sha256"]:
                raise ValueError(f"{display[name]['file']} differs from the run's record of it")
            cloud[name] = np.load(io.BytesIO(data), allow_pickle=False)
    return record
