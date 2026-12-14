"""Run acquired IP lines and write reusable numerical products."""

from __future__ import annotations

import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from mining_pipeline.core.datasets.json_values import numpy_values
from mining_pipeline.core.parallel_fits import solve_side_by_side

from .contracts import InversionSettings, IpInversionSupport, LineInversion
from .electrode_heights import electrode_heights, station_datum
from .geometry import chainage_mapper, place_remote_electrodes
from .inversion_2d import (
    CELL_LAYER,
    IP_INVERSION_SUFFIX,
    LINE_LAYER,
    STRIP_LAYER,
    ZONE_LAYER,
    invert_line,
)
from .model_support import electrical_model_support, ip_doi_basis
from .readers import read_line, remote_electrodes
from .section_products import classify, depth_strips, resistivity_split, strip_geometries
from .storage import MANIFEST, publish_collection, verify_collection
from .survey import station_geometry


def invert_delivered_lines(
    ip_support,
    output_dir: Path,
    *,
    data_prefix: str,
    target_epsg: int,
    settings: InversionSettings = InversionSettings(),
    terrain_of=None,
    terrain_source: str | None = None,
    vertical_datum: str | None = None,
) -> IpInversionSupport | None:
    """Publish a complete section collection, preserving the previous results on failure."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".ip-stage-", dir=output_dir) as temporary:
        stage = Path(temporary) / "sections"
        result = _invert_delivered_lines(
            ip_support,
            stage,
            data_prefix=data_prefix,
            target_epsg=target_epsg,
            settings=settings,
            terrain_of=terrain_of,
            terrain_source=terrain_source,
            vertical_datum=vertical_datum,
            checkpoint_root=output_dir / ".ip_cache",
        )
        if result is None:
            return None
        if result.geopackage is None:
            raise ValueError("IP inversion produced no GeoPackage")
        destination = publish_collection(
            stage, output_dir, data_prefix, "2D", (line.line_id for line in result.lines)
        )
        return IpInversionSupport(
            result.lines,
            destination / result.geopackage.name,
            tuple(destination / path.relative_to(stage) for path in result.outputs)
            + (destination / MANIFEST,),
        )


def _invert_delivered_lines(
    ip_support,
    output_dir: Path,
    *,
    data_prefix: str,
    target_epsg: int,
    settings: InversionSettings,
    terrain_of,
    terrain_source: str | None,
    checkpoint_root: Path,
    vertical_datum: str | None = None,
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
    strip_frames = []
    inverted = []
    tokens = [_token(str(value)) for value in ip_support.lines["line_id"]]
    if any(not token for token in tokens) or len(set(tokens)) != len(tokens):
        raise ValueError("IP line identifiers collide in output filenames")
    prepared = []
    for line in ip_support.lines.to_dict("records"):
        line_id = str(line["line_id"])
        acquisition = read_line(line)
        if acquisition is None:
            continue
        stations = ip_support.stations[ip_support.stations["line_id"] == line_id]
        if len(stations) < 2:
            raise ValueError(
                f"{line_id}: raw acquisition exists but needs at least two located stations"
            )
        readings = acquisition.readings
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
        heights = electrode_heights(
            readings,
            lambda x, mapper=mapper: mapper(x)[2],
            lambda x, topo=topo: np.interp(x, topo[:, 0], topo[:, 1]),
            station_datum=station_datum(stations),
            used_datum=vertical_datum,
        )
        declared = remote_electrodes(line)
        placed = (
            place_remote_electrodes(
                readings,
                declared,
                _mapped_electrodes(readings, mapper, chain, ground),
                line_id=line_id,
                terrain_of=terrain_of,
            ).record
            if declared is not None
            else None
        )
        job = (
            readings,
            topo,
            {
                "line_id": line_id,
                "settings": settings,
                "station_spacing_m": float(line.get("electrode_spacing_m") or 0) or None,
                "checkpoint_dir": checkpoint_root / _token(line_id),
                "remote_electrodes": placed,
                "chargeability": acquisition.chargeability_label,
            },
        )
        prepared.append((line, acquisition, stations, mapper, chain, topo, heights, job))
    # Each line is a fit of its own, with its own checkpoints: inverted side by side
    # (``line_workers``) or one after another, the sections are the same and keep this order.
    solved = solve_side_by_side(
        _invert_job, [job for *_line, job in prepared], settings.line_workers
    )
    for (line, acquisition, stations, mapper, chain, topo, heights, _job), result in zip(
        prepared, solved, strict=True
    ):
        result.metadata["instrument"] = acquisition.instrument
        from mining_pipeline.core.datasets.run_artifacts import sha256_file

        raw_file = acquisition.sources[0]
        result.metadata["source_file"] = str(raw_file.resolve())
        result.metadata["source_sha256"] = sha256_file(raw_file)
        if len(acquisition.sources) > 1:
            result.metadata["source_files"] = [
                {"path": str(path.resolve()), "sha256": sha256_file(path)}
                for path in acquisition.sources
            ]
            result.metadata["receiver_merge"] = acquisition.merge
        result.metadata["chargeability_definition"] = acquisition.chargeability_record()
        result.metadata["station_crs"] = stations.crs.to_wkt() if stations.crs else None
        result.metadata["stations"] = stations.drop(columns="geometry").to_dict("records")
        result.metadata["station_geometry"] = station_geometry(stations)
        # The surveyed station heights against the ground profile the section stands on.
        result.metadata["electrode_heights"] = heights
        state = electrical_model_support(result.metadata)
        result.metadata["model_support"] = state.fields()
        if len(result.zones):
            result.zones["decision_use"] = state.decision_use
            result.zones["decision_basis"] = state.decision_basis
        if result.metadata["station_geometry"]["status"] == "ambiguous":
            result.metadata.setdefault("notes", []).append(state.decision_basis)
        if terrain_source is not None:
            result.metadata["terrain_source"] = terrain_source
        # The heights of the section's ground, as the terrain declares them.
        result.metadata["vertical_datum"] = vertical_datum
        results.append(result)
        inverted.append((line, result, mapper, chain, topo))
    # The class section's resistivity split belongs to the lines inverted together, so every
    # line is inverted before any is classified.
    split = resistivity_split(((r.line_id, r.cells) for r in results), settings)
    for line, result, mapper, chain, topo in inverted:
        line_id = result.line_id
        result.metadata["class_section"] = {
            **classify(
                result.cells,
                threshold_mv_v=result.metadata["chargeable_zones"]["threshold_mv_v"],
                split_ohm_m=split["resistivity_split_ohm_m"],
                settings=settings,
            ),
            "resistivity_split_basis": split["basis"],
            "resistivity_split_lines": split["lines"],
        }
        strips = depth_strips(
            result.cells,
            lambda x, topo=topo: np.interp(x, topo[:, 0], topo[:, 1]),
            chainage_range=(float(chain[0]), float(chain[-1])),
            depths_m=settings.strip_depths_m,
        )
        result.metadata["depth_strips"] = {
            "layer": STRIP_LAYER,
            "depths_m": list(settings.strip_depths_m),
            "strips": int(len(strips)),
            "method": (
                "The section cut at each depth below its own ground and followed along the "
                "surveyed line; each strip carries one model cell's values, with no "
                "interpolation between cells or between lines."
            ),
        }
        if len(strips):
            strips.insert(0, "line_id", line_id)
            strip_frames.append(
                gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                    strips,
                    geometry=strip_geometries(strips, mapper, chain),
                    crs=f"EPSG:{target_epsg}",
                )
            )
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
            json.dumps(result.metadata, indent=2, ensure_ascii=False, default=numpy_values) + "\n",
            encoding="utf-8",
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
                "doi_basis": ip_doi_basis(result.metadata),
                "chargeable_zones": int(len(result.zones)),
                "chargeable_threshold_mv_v": result.metadata["chargeable_zones"]["threshold_mv_v"],
                "resistivity_split_ohm_m": split["resistivity_split_ohm_m"],
                **{
                    key: value
                    for key, value in electrical_model_support(result.metadata).fields().items()
                    if key != "decision_basis"
                },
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
    if strip_frames:
        vector_io.write_layer(
            gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                pd.concat(strip_frames, ignore_index=True),
                geometry="geometry",
                crs=f"EPSG:{target_epsg}",
            ),
            package,
            STRIP_LAYER,
        )
    outputs.append(package)
    return IpInversionSupport(lines=tuple(results), geopackage=package, outputs=tuple(outputs))


def _invert_job(job) -> LineInversion:
    """One line's section from its readings, topography and ``invert_line``'s options; a
    function of the module so that a worker process can be handed it."""

    readings, topography, options = job
    return invert_line(readings, topography, **options)


def _mapped_electrodes(readings, mapper, chain, ground) -> dict[str, np.ndarray]:
    """Each electrode of every reading as easting, northing and the section's ground elevation
    at its chainage, which is held level beyond the end stations as the section's ground is."""

    positions = {}
    for end in "abmn":
        along = readings[f"x_{end}"].to_numpy(float)
        easting, northing, _elevation = mapper(along)
        positions[end] = np.c_[easting, northing, np.interp(along, chain, ground)]
    return positions


def _token(text: str) -> str:
    return "".join(c if c.isalnum() else "_" for c in text).strip("_")


def load_ip_inversion(directory: Path, prefix: str) -> IpInversionSupport | None:
    from .storage import read_collection

    if not Path(directory).is_dir():
        return None

    current_manifest = Path(directory) / "inversion" / "IP_2D" / MANIFEST
    if (
        current_manifest.is_file()
        and json.loads(current_manifest.read_text(encoding="utf8")).get("prefix") != prefix
    ):
        return None

    with read_collection(Path(directory), prefix, "2D") as scope:
        return _load_ip_inversion(scope, prefix)


def _load_ip_inversion(directory: Path, prefix: str) -> IpInversionSupport | None:
    """The inverted lines written beside a campaign, or None."""

    import geopandas as gpd
    import pandas as pd

    directory = Path(directory)
    package = directory / f"{prefix}{IP_INVERSION_SUFFIX}_v01.gpkg"
    if not package.is_file():
        return None
    manifest = directory / MANIFEST
    document = verify_collection(directory) if manifest.is_file() else None
    membership = set(gpd.read_file(package, layer=LINE_LAYER)["line_id"].astype(str))
    if document is not None and membership != set(document["line_ids"]):
        raise ValueError("IP collection and GeoPackage membership disagree")
    from mining_pipeline.core.spatial import vector_io

    # Packages written before the chargeable zones were drawn hold no zone layer; a package that
    # holds one and cannot be read is a defect, not a line without zones.
    all_zones = (
        gpd.read_file(package, layer=ZONE_LAYER)
        if ZONE_LAYER in vector_io.layer_names(package)
        else None
    )
    lines = []
    outputs = [package]
    for metadata_path in sorted(
        directory.glob(f"{prefix}{IP_INVERSION_SUFFIX}_*_Metadata_v01.json")
    ):
        stem = str(metadata_path).removesuffix("_Metadata_v01.json")
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        if str(metadata.get("line_id")) not in membership:
            continue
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
        zones = (
            pd.DataFrame()
            if all_zones is None
            else all_zones[all_zones["line_id"] == metadata.get("line_id")]
        )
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
    if {line.line_id for line in lines} != membership:
        raise ValueError("IP GeoPackage has lines without complete numerical products")
    if document is not None:
        outputs.append(manifest)
    return IpInversionSupport(lines=tuple(lines), geopackage=package, outputs=tuple(outputs))
