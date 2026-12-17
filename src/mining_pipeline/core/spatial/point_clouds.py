"""Drone point clouds as the drone photogrammetry pipeline (DPP) delivers them, and their thinned
display copy for the 3-D view.

The pipeline processes no drone data: DPP flies, processes and checks each cloud and delivers it
with a manifest (kind ``dpp.clouds``) that names each cloud by its block id and records its file's
bytes and SHA-256, its coordinate frame, the step from its heights to EGM2008, its PPK coverage,
the tracker's control points inside it and DPP's own checks. This module reads such a delivery as
it is (``read_manifest``, ``cloud_entry``, ``cloud_file``, ``cloud_frame``), refusing a cloud DPP
did not pass or whose bytes differ from the manifest's, and thins a cloud for the browser
(``thin_cloud``, ``display_copy``). The thinned copy is a picture of the cloud, not data: nothing
reads it as measurements.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import numpy as np

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.run_artifacts import require_regular_file_under
from mining_pipeline.core.datasets.scientific_scene import (
    MAX_QUANTIZATION_STEP_M,
    quantization_frame,
    quantized_steps,
)
from mining_pipeline.strict_json import load_json

#: The manifest's kind and the versions of its schema read.
MANIFEST_KIND = "dpp.clouds"
MANIFEST_SCHEMA_VERSIONS = (1,)
#: The one status of a DPP check that lets a cloud be drawn.
PASS = "pass"
#: The LAS classes of noise (ASPRS LAS 1.4 R15, table 17): low point (7) and high noise (18). They
#: are left out of the display copy with the withheld points, which LAS 1.4 says to treat as
#: deleted, and counted.
NOISE_CLASSES = (7, 18)
#: The points read at a time. An execution setting: the thinned copy is the same whatever its size
#: (tests/test_point_clouds.py); about 0.7 GB of memory is held while 35 million points are
#: thinned at this size.
CHUNK_POINTS = 2_000_000


def read_manifest(path: Path) -> dict[str, Any]:
    """The manifest at ``path``, checked to be a DPP cloud manifest of a schema read here."""

    manifest = load_json(Path(path), label="DPP cloud manifest")
    if not isinstance(manifest, dict) or manifest.get("kind") != MANIFEST_KIND:
        raise ValueError(f"{path} is no DPP cloud manifest (kind {MANIFEST_KIND!r})")
    if manifest.get("schema_version") not in MANIFEST_SCHEMA_VERSIONS:
        raise ValueError(
            f"{path} is a DPP cloud manifest of schema {manifest.get('schema_version')!r}; "
            f"schemas {list(MANIFEST_SCHEMA_VERSIONS)} are read"
        )
    for key in ("clouds", "failed", "checks"):
        if not isinstance(manifest.get(key), list):
            raise ValueError(f"{path} holds no list of {key}")
    return cast(dict[str, Any], manifest)


def _failed_ids(manifest: dict[str, Any]) -> set[str]:
    """The block ids DPP lists as failed, each named by itself or by its entry's ``block_id``."""

    ids = set()
    for item in manifest["failed"]:
        name = item.get("block_id") if isinstance(item, dict) else item
        if not isinstance(name, str):
            raise ValueError(f"a failed entry of the manifest names no block: {item!r}")
        ids.add(name)
    return ids


def cloud_entry(manifest: dict[str, Any], block_id: str) -> dict[str, Any]:
    """The manifest's cloud of ``block_id``, found by its id wherever it is listed, once DPP's
    checks of it have all passed: its own and those of the manifest that name it or no cloud.
    A block DPP lists as failed, a block listed twice or not at all, and a check that did not pass
    are refused."""

    if block_id in _failed_ids(manifest):
        raise ValueError(f"DPP lists block {block_id} as failed; it is not drawn")
    found = [
        cloud
        for cloud in manifest["clouds"]
        if isinstance(cloud, dict) and cloud.get("block_id") == block_id
    ]
    if len(found) != 1:
        raise ValueError(
            f"the manifest lists block {block_id} {len(found)} times; a cloud is drawn from "
            "the one entry of its block"
        )
    entry = found[0]
    blocks = {cloud.get("block_id") for cloud in manifest["clouds"] if isinstance(cloud, dict)}
    checks = list(entry.get("checks") or [])
    if not checks:
        raise ValueError(f"the manifest records no checks of block {block_id}")
    for check in manifest["checks"]:
        name = str(check.get("name", "")) if isinstance(check, dict) else ""
        owner = name.split(": ", 1)[0] if ": " in name else None
        if owner == block_id or owner not in blocks:
            checks.append(check)
    failing = [
        check.get("name") if isinstance(check, dict) else check
        for check in checks
        if not isinstance(check, dict) or check.get("status") != PASS
    ]
    if failing:
        raise ValueError(
            f"DPP's checks {failing} of block {block_id} did not pass; a cloud is drawn only "
            "once every check of it has"
        )
    return entry


def cloud_file(manifest_path: Path, entry: dict[str, Any]) -> tuple[Path, str]:
    """The cloud file of ``entry`` beside the manifest at ``manifest_path`` and its SHA-256, once
    its size and SHA-256 are those the manifest records."""

    record = entry.get("cloud")
    if not isinstance(record, dict) or not isinstance(record.get("path"), str):
        raise ValueError(f"the manifest names no cloud file for block {entry.get('block_id')}")
    folder = Path(manifest_path).parent
    relative = Path(record["path"])
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"the cloud file {record['path']} does not lie beside its manifest")
    path = require_regular_file_under(folder, folder / relative, description="DPP cloud file")
    size = path.stat().st_size
    if size != record.get("bytes"):
        raise ValueError(
            f"{path} holds {size:,} bytes, the manifest {record.get('bytes')}; it is not the "
            "cloud DPP checked"
        )
    digest = sha256_file(path)
    if digest != record.get("sha256"):
        raise ValueError(
            f"{path} has SHA-256 {digest}, the manifest {record.get('sha256')}; it is not the "
            "cloud DPP checked"
        )
    return path, digest


def cloud_frame(path: Path, entry: dict[str, Any]) -> dict[str, Any]:
    """The coordinate frame the cloud at ``path`` declares in its header, checked to be the one
    the manifest records: the EPSG codes of its horizontal and vertical systems."""

    import laspy

    with laspy.open(path) as reader:
        crs = reader.header.parse_crs()
    if crs is None:
        raise ValueError(f"{path} declares no coordinate system in its header")
    parts = crs.sub_crs_list if crs.is_compound else [crs]
    horizontal = next((part.to_epsg() for part in parts if not part.is_vertical), None)
    vertical = next((part.to_epsg() for part in parts if part.is_vertical), None)
    frame = declared if isinstance(declared := entry.get("frame"), dict) else {}
    recorded = (frame.get("horizontal_epsg"), frame.get("vertical_epsg"))
    if (horizontal, vertical) != recorded:
        raise ValueError(
            f"{path} declares EPSG {horizontal} and {vertical} in its header, the manifest "
            f"{recorded[0]} and {recorded[1]}"
        )
    return {
        "horizontal_epsg": horizontal,
        "vertical_epsg": vertical,
        "horizontal_name": frame.get("horizontal_name"),
        "vertical_name": frame.get("vertical_name"),
    }


@dataclass(frozen=True)
class ThinnedCloud:
    """A cloud thinned to one point a voxel: each kept point in the cloud's own frame and its
    recorded colour in 8 bits, in voxel order; how many points the cloud records, and how many of
    them were left out as withheld or noise before thinning."""

    points: np.ndarray
    colours: np.ndarray
    recorded: int
    withheld: int
    noise: int
    colour_bits: int


def _nearest_each(key: np.ndarray, distance: np.ndarray) -> np.ndarray:
    """The rows, one for each key in key order, of the least distance in that key, the first row
    among equals: ``lexsort`` is stable."""

    order = np.lexsort((distance, key))
    ordered = key[order]
    first = np.ones(len(order), dtype=bool)
    first[1:] = ordered[1:] != ordered[:-1]
    return order[first]


def thin_cloud(path: Path, spacing_m: float, *, chunk_points: int = CHUNK_POINTS) -> ThinnedCloud:
    """The cloud at ``path`` thinned to at most one point in each cube of ``spacing_m`` a side
    (the voxels of the grid at whole multiples of ``spacing_m`` in the cloud's frame): the point
    nearest the voxel's centre, the first in the file among equals, so the same cloud always gives
    the same points, read in chunks of ``chunk_points``. Withheld points (LAS 1.4: to be treated
    as deleted) and noise (``NOISE_CLASSES``) are left out before thinning and counted. Colours
    recorded in 16 bits are taken to their upper 8 bits, exact for both of LAS's conventions
    (times 256 or 257); a cloud whose colours never exceed 255 records them in 8."""

    import laspy

    if not spacing_m > 0:
        raise ValueError("a cloud is thinned at a spacing above nought")
    with laspy.open(path) as reader:
        header = reader.header
        if not {"red", "green", "blue"} <= set(header.point_format.dimension_names):
            raise ValueError(
                f"{path} records no colours (point format {header.point_format.id}); the view "
                "draws a cloud in its recorded colours"
            )
        low = np.floor(np.asarray(header.mins) / spacing_m).astype(np.int64)
        span = np.floor(np.asarray(header.maxs) / spacing_m).astype(np.int64) - low + 1
        if float(np.prod(span.astype(float))) >= 2.0**62:
            raise ValueError(f"{path} spans too many voxels of {spacing_m} m to number them")
        kept: list[np.ndarray] | None = None
        pending: list[list[np.ndarray]] = []
        held = withheld = noise = 0
        brightest = 0

        def merged(parts: list[list[np.ndarray]]) -> list[np.ndarray]:
            columns = [np.concatenate(column) for column in zip(*parts, strict=True)]
            chosen = _nearest_each(columns[0], columns[1])
            return [column[chosen] for column in columns]

        for chunk in reader.chunk_iterator(chunk_points):
            dropped = np.asarray(chunk.withheld, dtype=bool)
            noisy = np.isin(np.asarray(chunk.classification), NOISE_CLASSES) & ~dropped
            withheld += int(dropped.sum())
            noise += int(noisy.sum())
            used = ~(dropped | noisy)
            xyz = np.column_stack((chunk.x, chunk.y, chunk.z))[used]
            index = np.floor(xyz / spacing_m).astype(np.int64)
            offset = index - low
            if len(offset) and ((offset < 0).any() or (offset >= span).any()):
                raise ValueError(f"{path} holds points outside the bounds its header records")
            key = (offset[:, 0] * span[1] + offset[:, 1]) * span[2] + offset[:, 2]
            distance = (((index + 0.5) * spacing_m - xyz) ** 2).sum(axis=1)
            colours = [np.asarray(getattr(chunk, name))[used] for name in ("red", "green", "blue")]
            if len(xyz):
                brightest = max(brightest, *(int(channel.max()) for channel in colours))
            chosen = _nearest_each(key, distance)
            pending.append(
                [key[chosen], distance[chosen], xyz[chosen], *(c[chosen] for c in colours)]
            )
            held += len(chosen)
            # Merging every chunk into the points kept would sort them again each time; merging
            # once the chunks waiting outnumber them keeps the work near one sort of each point.
            if held > max(4 * chunk_points, 2 * (len(kept[0]) if kept else 0)):
                kept = merged(([kept] if kept else []) + pending)
                pending, held = [], 0
        if pending:
            kept = merged(([kept] if kept else []) + pending)
        recorded = int(header.point_count)
    if kept is None or not len(kept[0]):
        raise ValueError(f"{path} holds no point to draw")
    bits = 16 if brightest > 255 else 8
    rgb = np.column_stack(kept[3:6]).astype(np.uint16)
    colours = (rgb >> 8 if bits == 16 else rgb).astype(np.uint8)
    return ThinnedCloud(
        points=kept[2],
        colours=colours,
        recorded=recorded,
        withheld=withheld,
        noise=noise,
        colour_bits=bits,
    )


@dataclass(frozen=True)
class DisplayCopy:
    """A thinned cloud's points as 16-bit steps of ``step`` from ``corner``, in its own frame,
    and the most any point moved in each axis by being so written."""

    steps: np.ndarray
    corner: np.ndarray
    step: np.ndarray
    error: np.ndarray


def display_copy(points: np.ndarray, spacing_m: float) -> DisplayCopy:
    """``points`` written as the 3-D view writes positions (``scientific_scene.quantization_frame``),
    refused where a step would exceed the view's bound on quantised geometry or half the display
    spacing: a point then moves by at most a quarter of the spacing, so the copy keeps its
    voxels."""

    points = np.asarray(points, dtype=float)
    corner, step = quantization_frame(points.min(axis=0), points.max(axis=0))
    bound = min(MAX_QUANTIZATION_STEP_M, spacing_m / 2)
    if (step > bound).any():
        raise ValueError(
            f"the cloud spans {np.ptp(points, axis=0).round(1).tolist()} m, which 16-bit steps "
            f"of at most {bound} m cannot hold"
        )
    steps = quantized_steps(points, corner, step)
    error = np.abs(corner + steps * step - points).max(axis=0)
    return DisplayCopy(steps=steps, corner=corner, step=step, error=error)
