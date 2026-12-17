"""Small drone point clouds and DPP manifests for tests, written as the drone photogrammetry
pipeline (DPP) delivers them: LAS 1.4 compressed as LAZ, point format 7 (RGB), in UTM 49N with
Baltic 1977 heights declared in the header, beside a ``dpp.clouds`` manifest."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import numpy as np

FRAME = "EPSG:32649+5705"
#: The step DPP measured from the Nergui Undur cloud's heights to EGM2008 (17 December 2026).
ADD_FOR_EGM2008_M = 0.6559


def write_cloud(
    path: Path,
    points: np.ndarray,
    colours: np.ndarray | None,
    *,
    frame: str = FRAME,
    classes: np.ndarray | None = None,
    withheld: np.ndarray | None = None,
    point_format: int = 7,
) -> Path:
    """``points`` (east, north, height) and their 16-bit ``colours`` as a LAZ file at ``path``,
    in millimetres, its header declaring ``frame``."""

    import laspy
    import pyproj

    points = np.asarray(points, dtype=float)
    header = laspy.LasHeader(point_format=point_format, version="1.4")
    header.offsets = np.floor(points.min(axis=0))
    header.scales = np.array([0.001, 0.001, 0.001])
    header.add_crs(pyproj.CRS(frame))
    cloud = laspy.LasData(header)
    cloud.x, cloud.y, cloud.z = points[:, 0], points[:, 1], points[:, 2]
    if colours is not None:
        colours = np.asarray(colours, dtype=np.uint16)
        cloud.red, cloud.green, cloud.blue = colours[:, 0], colours[:, 1], colours[:, 2]
    cloud.classification = np.asarray(
        classes if classes is not None else np.ones(len(points)), dtype=np.uint8
    )
    if withheld is not None:
        cloud.withheld = np.asarray(withheld, dtype=bool)
    path.parent.mkdir(parents=True, exist_ok=True)
    cloud.write(str(path))
    return path


def grid_points(west: float, south: float, east: float, north: float, spacing: float, height):
    """Points on a grid of ``spacing`` over the box, at ``height(e, n)``."""

    e, n = np.meshgrid(np.arange(west, east, spacing), np.arange(south, north, spacing))
    e, n = e.ravel(), n.ravel()
    return np.column_stack((e, n, height(e, n)))


def entry(
    folder: Path,
    block: str,
    cloud: Path,
    *,
    footprint: str,
    add_for_egm2008_m: float = ADD_FOR_EGM2008_M,
    differences: tuple[float, ...] = (-0.0317, -0.0781, -0.0598, -0.0343, -0.0846, -0.0617),
    checks: tuple[str, ...] = ("points", "height_datum", "egm2008", "control_points", "ppk"),
    failing: tuple[str, ...] = (),
    horizontal_epsg: int = 32649,
) -> dict[str, Any]:
    """A manifest's entry for the cloud file ``cloud`` beside it in ``folder``, as DPP writes one
    (the fields the pipeline reads), its checks passed except ``failing``."""

    data = cloud.read_bytes()
    return {
        "block_id": block,
        "flown_utc": "2026-10-26T04:50:27Z",
        "cloud": {
            "path": cloud.relative_to(folder).as_posix(),
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        },
        "frame": {
            "horizontal_name": "WGS 84 / UTM zone 49N",
            "horizontal_epsg": horizontal_epsg,
            "vertical_name": "Baltic 1977 height",
            "vertical_epsg": 5705,
        },
        "footprint_wkt": footprint,
        "area_ha": 0.01,
        "ppk": {
            "points_timed": 100,
            "points_in_recordings": 100,
            "points_with_base": 100,
            "sessions": [
                {"warnings": ["PPK found slave file can NOT open, please check slave file!!!"]},
                {"warnings": []},
            ],
        },
        "egm2008": {
            "definition": "normal height - (ellipsoidal height + EGM2008 separation)",
            "add_for_egm2008_m": add_for_egm2008_m,
            "nmad_m": 0.0011,
            "pairs": 280,
            "radius_m": 3000.0,
        },
        "markers": [{"difference_m": value} for value in differences],
        "checks": [
            {"name": name, "status": "fail" if name in failing else "pass"} for name in checks
        ],
    }


def write_manifest(
    folder: Path,
    clouds: list[dict[str, Any]],
    *,
    failed: list[Any] | None = None,
    checks: list[dict[str, Any]] | None = None,
) -> Path:
    """The manifest of ``clouds`` in ``folder``, as DPP writes it."""

    path = folder / "cloud_manifest.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "kind": "dpp.clouds",
                "pipeline_version": "1.72.0",
                "created_utc": "2026-12-17T08:56:17.188+00:00",
                "parameters": {"max_marker_difference_m": 0.1, "marker_radius_m": 0.25},
                "clouds": clouds,
                "failed": failed or [],
                "checks": checks
                or [{"name": f"{cloud['block_id']}: points", "status": "pass"} for cloud in clouds],
            }
        ),
        encoding="utf-8",
    )
    return path


def cloud_spec(folder: Path, manifest: Path, blocks: list[str], **declared: Any) -> Path:
    """An ``interpretation.scene-clouds`` specification in ``folder`` of ``blocks`` of
    ``manifest``, with any further keys ``declared``."""

    path = folder / "clouds.json"
    path.write_text(
        json.dumps({"manifest": str(manifest), "blocks": blocks, **declared}), encoding="utf-8"
    )
    return path
