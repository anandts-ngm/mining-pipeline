"""Run acquired IP lines and write reusable numerical products."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

from .contracts import InversionSettings, IpInversionSupport, LineInversion
from .geometry import chainage_mapper
from .inversion_2d import CELL_LAYER, IP_INVERSION_SUFFIX, LINE_LAYER, ZONE_LAYER, invert_line
from .readers import read_elrec_bin, receiver_file


def invert_delivered_lines(
    ip_support,
    output_dir: Path,
    *,
    data_prefix: str,
    target_epsg: int,
    settings: InversionSettings = InversionSettings(),
    terrain_of=None,
    terrain_source: str | None = None,
) -> IpInversionSupport | None:
    """Invert every delivered line whose receiver file is readable; write the products."""

    import geopandas as gpd
    import pandas as pd
    from shapely.geometry import LineString, Polygon

    from mining_pipeline.core.spatial import vector_io

    if ip_support is None or not len(ip_support.lines):
        return None
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    results: list[LineInversion] = []
    outputs: list[Path] = []
    line_rows = []
    zone_frames = []
    cell_frames = []
    for line in ip_support.lines.to_dict("records"):
        line_id = str(line["line_id"])
        raw_file = receiver_file(line)
        if raw_file is None:
            continue
        stations = ip_support.stations[ip_support.stations["line_id"] == line_id]
        if len(stations) < 2:
            raise ValueError(
                f"{line_id}: raw acquisition exists but needs at least two located stations"
            )
        metadata, readings = read_elrec_bin(raw_file)
        mapper = chainage_mapper(stations)
        chain = stations.sort_values("station_m")["station_m"].to_numpy(float)
        ground = stations.sort_values("station_m")["elevation_m"].to_numpy(float)
        if not np.isfinite(ground).all():
            electrode_z = readings.groupby("x_a")["z_a"].first()
            ground = np.interp(
                chain, electrode_z.index.to_numpy(float), electrode_z.to_numpy(float)
            )
        if terrain_of is not None:
            e, n, _z = mapper(chain)
            sampled = np.asarray(terrain_of(e, n), dtype=float)
            ground = np.where(np.isfinite(sampled), sampled, ground)
        pad = np.arange(
            chain[0] - settings.padding_m - 200.0, chain[-1] + settings.padding_m + 200.0, 25.0
        )
        topo = np.c_[pad, np.interp(pad, chain, ground)]
        result = invert_line(
            readings,
            topo,
            line_id=line_id,
            settings=settings,
            station_spacing_m=float(line.get("electrode_spacing_m") or 0) or None,
            checkpoint_dir=output_dir / ".ip_cache" / _token(line_id),
        )
        result.metadata["instrument"] = metadata
        result.metadata["source_file"] = raw_file.name
        if terrain_source is not None:
            result.metadata["terrain_source"] = terrain_source
        results.append(result)
        stem = output_dir / f"{data_prefix}{IP_INVERSION_SUFFIX}_{_token(line_id)}"
        e, n, _z = mapper(result.cells["along_m"].to_numpy(float))
        result.cells["easting"], result.cells["northing"] = e, n
        cells = result.cells
        cells.to_parquet(f"{stem}_Model_v01.parquet", index=False)
        e, n, _z = mapper(result.readings["pseudo_x_m"].to_numpy(float))
        result.readings["pseudo_easting"], result.readings["pseudo_northing"] = e, n
        readings_out = result.readings
        readings_out.to_parquet(f"{stem}_Data_v01.parquet", index=False)
        result.qc_readings.to_parquet(f"{stem}_QC_v01.parquet", index=False)
        Path(f"{stem}_Metadata_v01.json").write_text(
            json.dumps(result.metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        outputs.extend(
            Path(p)
            for p in (
                f"{stem}_Model_v01.parquet",
                f"{stem}_Data_v01.parquet",
                f"{stem}_QC_v01.parquet",
                f"{stem}_Metadata_v01.json",
            )
        )
        cell_frames.append(
            gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                cells,
                geometry=gpd.points_from_xy(cells["easting"], cells["northing"]),
                crs=f"EPSG:{target_epsg}",
            )
        )
        if len(result.zones):
            half = float(line.get("electrode_spacing_m") or 50.0) / 2.0
            geometries = []
            for zone in result.zones.to_dict("records"):
                xs = np.array([zone["along_from_m"], zone["along_to_m"]])
                ze, zn, _ = mapper(xs)
                dx, dy = ze[1] - ze[0], zn[1] - zn[0]
                length = math.hypot(dx, dy) or 1.0
                ox, oy = -dy / length * half, dx / length * half
                geometries.append(
                    Polygon(
                        [
                            (ze[0] + ox, zn[0] + oy),
                            (ze[1] + ox, zn[1] + oy),
                            (ze[1] - ox, zn[1] - oy),
                            (ze[0] - ox, zn[0] - oy),
                        ]
                    )
                )
            zones = result.zones
            centre_e, centre_n, _ = mapper((zones["along_from_m"] + zones["along_to_m"]) / 2.0)
            zones["easting"], zones["northing"] = centre_e, centre_n
            zone_frames.append(
                gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                    zones, geometry=geometries, crs=f"EPSG:{target_epsg}"
                )
            )
        line_rows.append(
            {
                "line_id": line_id,
                "array": result.array,
                "readings": result.metadata["readings"],
                "dc_normalised_rms": result.metadata["dc"]["normalised_rms"],
                "ip_normalised_rms": result.metadata["ip"]["normalised_rms"],
                "depth_m": result.metadata["mesh"]["depth_m"],
                "doi_constrained_fraction": result.metadata["depth_of_investigation"][
                    "constrained_fraction_of_core"
                ],
                "chargeable_zones": int(len(result.zones)),
                "chargeable_threshold_mv_v": result.metadata["chargeable_zones"]["threshold_mv_v"],
                "geometry": LineString(list(zip(*mapper(chain)[:2], strict=True))),
            }
        )
    if not results:
        return None
    package = output_dir / f"{data_prefix}{IP_INVERSION_SUFFIX}_v01.gpkg"
    package.unlink(missing_ok=True)
    vector_io.write_layer(
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            pd.DataFrame(line_rows), geometry="geometry", crs=f"EPSG:{target_epsg}"
        ),
        package,
        LINE_LAYER,
    )
    if zone_frames:
        vector_io.write_layer(
            gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                pd.concat(zone_frames, ignore_index=True),
                geometry="geometry",
                crs=f"EPSG:{target_epsg}",
            ),
            package,
            ZONE_LAYER,
        )
    vector_io.write_layer(
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            pd.concat(cell_frames, ignore_index=True),
            geometry="geometry",
            crs=f"EPSG:{target_epsg}",
        ),
        package,
        CELL_LAYER,
    )
    outputs.append(package)
    return IpInversionSupport(lines=tuple(results), geopackage=package, outputs=tuple(outputs))


def _token(text: str) -> str:
    return "".join(c if c.isalnum() else "_" for c in text).strip("_")


def load_ip_inversion(directory: Path, prefix: str) -> IpInversionSupport | None:
    """The inverted lines written beside a campaign, or None."""

    import geopandas as gpd
    import pandas as pd

    directory = Path(directory)
    package = directory / f"{prefix}{IP_INVERSION_SUFFIX}_v01.gpkg"
    if not package.is_file():
        return None
    lines = []
    outputs = [package]
    for metadata_path in sorted(
        directory.glob(f"{prefix}{IP_INVERSION_SUFFIX}_*_Metadata_v01.json")
    ):
        stem = str(metadata_path).removesuffix("_Metadata_v01.json")
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        readings_path, cells_path = (
            Path(f"{stem}_Data_v01.parquet"),
            Path(f"{stem}_Model_v01.parquet"),
        )
        readings = pd.read_parquet(readings_path)
        cells = pd.read_parquet(cells_path)
        outputs.extend((metadata_path, readings_path, cells_path))
        qc_path = Path(f"{stem}_QC_v01.parquet")
        qc = pd.read_parquet(qc_path) if qc_path.is_file() else None
        if qc is not None:
            outputs.append(qc_path)
        zones = pd.DataFrame()
        try:
            import fiona

            if ZONE_LAYER in fiona.listlayers(package):
                all_zones = gpd.read_file(package, layer=ZONE_LAYER)
                zones = all_zones[all_zones["line_id"] == metadata.get("line_id")]
        except Exception:  # noqa: BLE001
            zones = pd.DataFrame()
        lines.append(
            LineInversion(
                line_id=str(metadata.get("line_id", "")),
                array=str(metadata.get("array", "")),
                readings=readings,
                cells=cells,
                zones=zones,
                metadata=metadata,
                notes=tuple(metadata.get("notes", [])),
                qc_readings=qc,
            )
        )
    if not lines:
        return None
    return IpInversionSupport(lines=tuple(lines), geopackage=package, outputs=tuple(outputs))
