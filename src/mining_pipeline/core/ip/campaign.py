"""Run independent IP acquisitions with the configured survey CRS and terrain."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np

from .contracts import InversionSettings, Ip3DResult, IpInversionSupport, Settings3D
from .inversion_3d import invert_lines_3d
from .survey import IpLineSupport, build_ip_line_support
from .workflow import invert_delivered_lines


@dataclass(frozen=True)
class CampaignResult:
    support: IpLineSupport
    sections: IpInversionSupport | None
    volume: Ip3DResult | None
    dem_path: Path | None
    fit_status: dict[str, Any]

    @property
    def outputs(self):
        return (
            *self.support.outputs,
            *(self.sections.outputs if self.sections else ()),
            *(self.volume.outputs if self.volume else ()),
        )


def process(
    roots,
    output,
    *,
    cfg,
    register,
    section_settings: InversionSettings | None,
    volume_settings: Settings3D | None,
    line_ids=None,
):
    import json

    from mining_pipeline.core.magnetics.bodies import terrain_sampler
    from mining_pipeline.core.magnetics.processing import resolve_registered_support

    if section_settings is None and volume_settings is None:
        raise ValueError("Select sections, 3-D, or both")
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    boundary, dem_path = resolve_registered_support(cfg, register)
    support = build_ip_line_support(
        roots, output, data_prefix=cfg.data_prefix, target_epsg=cfg.target_epsg, boundary=boundary
    )
    if support is None:
        raise ValueError("No located IP acquisitions found")
    if line_ids:
        missing = set(line_ids) - set(support.lines["line_id"])
        if missing:
            raise ValueError(f"Unknown lines: {sorted(missing)}")
        support = replace(
            support,
            lines=support.lines[support.lines["line_id"].isin(line_ids)],
            stations=support.stations[support.stations["line_id"].isin(line_ids)],
        )
    if dem_path is not None:
        terrain = terrain_sampler(dem_path, epsg=cfg.target_epsg, fallback_elevation=float("nan"))
    else:
        # Surveyed station heights supply a real surface where a DEM is unavailable.
        from scipy.interpolate import LinearNDInterpolator, NearestNDInterpolator
        from scipy.spatial import QhullError

        stations = support.stations
        points = stations[["easting", "northing"]].to_numpy(float)
        heights = stations["elevation_m"].to_numpy(float)
        valid = np.isfinite(heights) & np.isfinite(points).all(axis=1)
        if valid.sum() < 2:
            raise ValueError("No DEM and fewer than two station elevations")
        nearest = NearestNDInterpolator(points[valid], heights[valid])
        try:
            interpolator = LinearNDInterpolator(points[valid], heights[valid])
        except QhullError:
            interpolator = nearest

        def terrain(e, n):
            z = np.asarray(interpolator(e, n), dtype=float)
            return np.where(np.isfinite(z), z, nearest(e, n))

    sections = (
        invert_delivered_lines(
            support,
            output,
            data_prefix=cfg.data_prefix,
            target_epsg=cfg.target_epsg,
            settings=section_settings,
            terrain_of=terrain,
            terrain_source=str(dem_path)
            if dem_path
            else "surveyed station elevations, interpolated",
        )
        if section_settings is not None
        else None
    )
    volume = (
        invert_lines_3d(
            support,
            output,
            data_prefix=cfg.data_prefix,
            target_epsg=cfg.target_epsg,
            terrain_of=terrain,
            settings=volume_settings,
        )
        if volume_settings is not None
        else None
    )
    if (section_settings is not None and sections is None) or (
        volume_settings is not None and volume is None
    ):
        raise ValueError("Located support exists but no raw observations were inverted")
    status = {}
    for item in sections.lines if sections else ():
        item.metadata["terrain_source"] = (
            str(dem_path) if dem_path else "surveyed station elevations, interpolated"
        )
        status[item.line_id] = {
            quantity: item.metadata[quantity]["status"] for quantity in ("dc", "ip")
        }
    if volume is not None:
        meta = json.loads(volume.metadata.read_text(encoding="utf-8"))
        meta["terrain_source"] = (
            str(dem_path)
            if dem_path
            else "surveyed station elevations, interpolated; extrapolation uses nearest station"
        )
        volume.metadata.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        status["3D"] = {quantity: meta[quantity]["status"] for quantity in ("dc", "ip")}
    return CampaignResult(support, sections, volume, dem_path, status)


def write_run_inventory(output, prefix, *, roots=None, dem_path=None):
    """Inventory saved IP products, including results made by separate section and volume runs."""
    import json

    output = Path(output)
    path = output / f"{prefix}_IP_Run.json"
    previous = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    status = {}
    for meta_path in sorted(output.glob(f"{prefix}_Phase11_IP_Inversion_*_Metadata_v01.json")):
        metadata = json.loads(meta_path.read_text(encoding="utf-8"))
        status[metadata["line_id"]] = {q: metadata[q]["status"] for q in ("dc", "ip")}
    volume_dir = output / "inversion" / "IP_3D"
    volume_metadata = volume_dir / "IP_3D_Inversion_Metadata_v01.json"
    if volume_metadata.is_file():
        metadata = json.loads(volume_metadata.read_text(encoding="utf-8"))
        status["3D"] = {q: metadata[q]["status"] for q in ("dc", "ip")}
        if metadata.get("ip_sparse"):
            status["3D"]["ip_sparse"] = metadata["ip_sparse"]["status"]
    products = {
        p.relative_to(output).as_posix()
        for p in (*output.glob(f"{prefix}*IP*"), *volume_dir.rglob("*"))
        if p.is_file() and p != path
    }
    payload = {
        "source_roots": [str(p) for p in roots]
        if roots is not None
        else previous.get("source_roots", []),
        "products": sorted(products),
        "dem": str(dem_path) if dem_path is not None else previous.get("dem"),
        "fit_status": status,
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path
