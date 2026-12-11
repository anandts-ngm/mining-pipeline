"""Run independent IP acquisitions with the configured survey CRS and terrain."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np

from .contracts import InversionSettings, Ip3DResult, IpInversionSupport, Settings3D
from .inversion_3d import invert_lines_3d
from .survey import IpLineSupport, build_ip_line_support
from .workflow import invert_delivered_lines, load_ip_inversion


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
    deliveries=None,
):
    import json

    from mining_pipeline.core.magnetics.processing import resolve_registered_support
    from mining_pipeline.core.terrain.terrain_sampling import terrain_sampler

    if section_settings is None and volume_settings is None:
        raise ValueError("Select sections, 3-D, or both")
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    boundary, dem_path = resolve_registered_support(cfg, register)
    support = build_ip_line_support(
        roots,
        output,
        data_prefix=cfg.data_prefix,
        target_epsg=cfg.target_epsg,
        boundary=boundary,
        station_source_crs=cfg.ip_survey.source_crs,
        station_elevation_unit=cfg.ip_survey.elevation_unit,
        station_vertical_datum=cfg.ip_survey.vertical_datum,
        deliveries=deliveries,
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

    # The heights come from the DEM, as its source declares them, or from the station table.
    if dem_path is not None:
        from mining_pipeline.core.terrain.global_dem import declared_vertical_datum

        vertical_datum = declared_vertical_datum(dem_path)
    else:
        declared = cfg.ip_survey.vertical_datum
        vertical_datum = declared if declared and declared != "unknown" else None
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
            vertical_datum=vertical_datum,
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
            terrain_source=str(dem_path)
            if dem_path
            else "surveyed station elevations, interpolated; extrapolation uses nearest station",
            vertical_datum=vertical_datum,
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
        status["3D"] = {quantity: meta[quantity]["status"] for quantity in ("dc", "ip")}
    return CampaignResult(support, sections, volume, dem_path, status)


def write_run_inventory(output, prefix, *, roots=None, dem_path=None):
    from .storage import read_collection

    with read_collection(Path(output), prefix, "3D"):
        return _write_run_inventory(output, prefix, roots=roots, dem_path=dem_path)


def _write_run_inventory(output, prefix, *, roots=None, dem_path=None):
    """Inventory saved IP products, including results made by separate section and volume runs."""
    import json

    output = Path(output)
    path = output / f"{prefix}_IP_Run.json"
    previous = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    status = {}
    from mining_pipeline.core.datasets.atomic import atomic_bytes

    from .storage import MANIFEST, collection_files, collection_scope

    sections = load_ip_inversion(output, prefix)
    for item in sections.lines if sections else ():
        metadata = item.metadata
        status[metadata["line_id"]] = {q: metadata[q]["status"] for q in ("dc", "ip")}
    volume_dir = collection_scope(output, prefix, "3D")
    volume_metadata = volume_dir / "IP_3D_Inversion_Metadata_v01.json"
    if volume_metadata.is_file():
        metadata = json.loads(volume_metadata.read_text(encoding="utf-8"))
        status["3D"] = {q: metadata[q]["status"] for q in ("dc", "ip")}
        if metadata.get("ip_sparse"):
            status["3D"]["ip_sparse"] = metadata["ip_sparse"]["status"]
    section_members = set(sections.outputs if sections else ())
    volume_members = set(collection_files(output, prefix, "3D"))
    if volume_metadata.is_file() and not (volume_dir / MANIFEST).is_file():
        volume_members.update(output.glob(f"{prefix}_Phase11_IP_Inversion_3D*"))
    products = {
        p.relative_to(output).as_posix()
        for p in (
            *output.glob(f"{prefix}*IP*"),
            *section_members,
            *volume_members,
            *((volume_dir / MANIFEST,) if (volume_dir / MANIFEST).is_file() else ()),
            *(volume_dir.rglob("*") if not (volume_dir / MANIFEST).is_file() else ()),
        )
        if p.is_file()
        and p != path
        and (
            p.parent != output
            or "_Phase11_IP_Inversion_" not in p.name
            or p in section_members
            or p in volume_members
        )
    }
    payload = {
        "source_roots": [str(p) for p in roots]
        if roots is not None
        else previous.get("source_roots", []),
        "products": sorted(products),
        "dem": str(dem_path) if dem_path is not None else previous.get("dem"),
        "fit_status": status,
    }
    atomic_bytes(path, (json.dumps(payload, indent=2) + "\n").encode())
    return path
