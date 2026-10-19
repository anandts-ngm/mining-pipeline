"""Delivered dipole-dipole IP / resistivity lines: discovery, georeferencing, portable support.

A contractor delivers an IP line as the receiver's raw file, a table of the inverted model
(position along the line, block-centre elevation, resistivity, conductivity, chargeability),
the station coordinates, the topography, and the inverted sections as pictures. The table is
the contractor's model, not measured data: its rows sit at the block depths of a Res2DInv
layering, so the pipeline places each block on the map along the surveyed line at its depth
below ground and carries it, with the images, as delivered support. The measurable record is
the raw receiver file, which :mod:`mining_pipeline.core.ip.workflow` reads and inverts.
Nothing here is production-accepted geophysics.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from mining_pipeline.core.datasets.files import dataset_files, dataset_sha256
from mining_pipeline.core.datasets.run_artifacts import sha256_file
from mining_pipeline.core.spatial import vector_io

if TYPE_CHECKING:  # pragma: no cover - typing only
    import geopandas as gpd
    import pandas as pd

IP_SUPPORT_SUFFIX = "_Phase11_IP_Line_Support_v01"
LINE_LAYER = "ip_line"
STATION_LAYER = "ip_station"
READING_LAYER = "ip_delivered_model_block"
#: Header the delivered model table must carry (case-insensitive; other columns ignored).
READING_HEADER = ("x", "y", "resistivity", "i.p.")
STATION_HEADER = ("station", "x", "y", "z")
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png"}
TABLE_SUFFIXES = {".xls", ".xlsx"}
CAVEAT = (
    "Resistivity and chargeability of the contractor's inverted model blocks (delivered as a "
    "table and as pictures), placed at the block-centre depth below ground along the surveyed "
    "line. Not measured data: the raw receiver file is the record, and the pipeline's own "
    "inversion reads it. Provisional support, not production-accepted geophysics."
)


@dataclass(frozen=True)
class IpLineDelivery:
    """One delivered line: the files that describe it, found beside each other."""

    line_id: str
    folder: Path
    readings: Path | None
    stations: Path
    topography: Path | None = None
    raw_binary: Path | None = None
    section_images: tuple[Path, ...] = ()
    #: Further receiver files re-measuring quadripoles of ``raw_binary``; compared, not inverted.
    repeat_binaries: tuple[Path, ...] = ()

    @property
    def source_files(self) -> tuple[Path, ...]:
        return tuple(
            member
            for path in (
                self.readings,
                self.stations,
                self.topography,
                self.raw_binary,
                *self.repeat_binaries,
                *self.section_images,
            )
            if path is not None
            for member in dataset_files(path)
        )


@dataclass(frozen=True)
class IpLineSupport:
    """Georeferenced lines, stations and readings, plus the files that carry them when written."""

    lines: Any
    stations: Any
    readings: Any
    geopackage: Path | None = None
    manifest: Path | None = None
    images: tuple[Path, ...] = ()
    source_files: tuple[Path, ...] = ()
    notes: tuple[str, ...] = field(default_factory=tuple)
    #: One record per repeat acquisition: its line, file and :func:`repeats.repeat_statistics`.
    repeats: tuple[dict[str, Any], ...] = ()

    @property
    def line_count(self) -> int:
        return int(len(self.lines))

    @property
    def block_count(self) -> int:
        return int(len(self.readings))

    @property
    def outputs(self) -> tuple[Path, ...]:
        return tuple(
            path for path in (self.geopackage, self.manifest, *self.images) if path is not None
        )


# --------------------------------------------------------------------------- scene

#: One colour per line in the 3-D scene, cycled; purples, so IP reads apart from the magnetics.
_LINE_COLOURS = ((0.86, 0.45, 0.95), (0.62, 0.25, 0.85), (0.98, 0.62, 0.86), (0.45, 0.15, 0.65))


def inversion_coverage(directory: Path, prefix: str) -> tuple[frozenset[str], frozenset[str]]:
    """Which lines a campaign folder holds a 2.5-D inversion for, and which the joint 3-D used.

    Read from the products themselves - the per-line metadata files and the 3-D scope's - so
    the scene says what was done, not what was asked for.
    """

    directory = Path(directory)
    from .storage import read_collection
    from .workflow import load_ip_inversion

    current = load_ip_inversion(directory, prefix)
    two_d = {item.line_id for item in current.lines} if current else set()
    three_d: set[str] = set()
    with read_collection(directory, prefix, "3D") as scope:
        metadata = scope / "IP_3D_Inversion_Metadata_v01.json"
        if metadata.is_file():
            for item in json.loads(metadata.read_text(encoding="utf-8")).get("lines", ()):
                three_d.add(str(item.get("line_id", item) if isinstance(item, dict) else item))
    return frozenset(two_d), frozenset(three_d)


def scene_overlays(
    support: IpLineSupport | None,
    inverted_2d=(),
    inverted_3d=(),
    *,
    bounds=None,
    margin_m: float = 500.0,
) -> list[dict[str, Any]]:
    """The IP lines as one outline set for the 3-D scene, a class per line, each labelled on the
    ground with its id and how it was inverted.

    The scene draws the joint 3-D chargeability bodies, but a body between two lines does not
    say which lines it came from. The traces do, and the label on each carries the line id and
    whether it was inverted alone (2.5-D), jointly (3-D) or both.
    """

    if support is None or support.lines is None or not len(support.lines):
        return []
    from shapely.geometry import box

    lines = support.lines
    if bounds is not None:
        xmin, ymin, xmax, ymax = (float(v) for v in bounds)
        window = box(xmin - margin_m, ymin - margin_m, xmax + margin_m, ymax + margin_m)
        lines = lines[lines.intersects(window)]
    two_d, three_d = set(inverted_2d), set(inverted_3d)
    classes: list[dict[str, Any]] = []
    rings: list[dict[str, Any]] = []
    for index, record in enumerate(lines.sort_values("line_id").to_dict("records")):
        line_id = str(record["line_id"])
        methods = [
            m for m, held in (("2.5-D", line_id in two_d), ("3-D", line_id in three_d)) if held
        ]
        how = "inverted " + " + ".join(methods) if methods else "not inverted by the pipeline"
        readings = record.get("raw_readings")
        array = record.get("array")
        facts = ", ".join(
            part
            for part in (
                f"{int(readings)} readings"
                if readings is not None and readings == readings
                else "",
                str(array) if array else "",
            )
            if part
        )
        label = f"{line_id} - {how}" + (f" ({facts})" if facts else "")
        geometry = record["geometry"]
        count = 0
        for ring in vector_io.line_rings(geometry):
            if len(ring) < 2:
                continue
            rings.append(
                {
                    "cls": line_id,
                    "pts": [[float(x), float(y)] for x, y in ring],
                    "label": f"{line_id} ({how})",
                    "title": label,
                }
            )
            count += 1
        if count:
            classes.append(
                {
                    "key": line_id,
                    "label": label,
                    "colour": list(_LINE_COLOURS[index % len(_LINE_COLOURS)]),
                    "count": count,
                }
            )
    if not rings:
        return []
    return [
        {
            "name": "Induced-polarisation lines",
            "title": "Acquired IP lines and completed inversion methods",
            "classes": classes,
            "rings": rings,
        }
    ]


# --------------------------------------------------------------------------- discovery


def discover_ip_lines(root) -> tuple[IpLineDelivery, ...]:
    """Discover station-located raw acquisitions, with optional contractor model tables.

    Filename spelling is not acquisition identity. Exact names take precedence; a sole
    receiver file beside a single station table is unambiguous. Further receiver files in the
    line's folder are repeats when they re-measure only the line's quadripoles
    (:func:`repeats.assign_receivers`). Different acquisitions sharing a line identifier require
    explicit disambiguation, never silent deduplication.
    """
    from mining_pipeline.core.magnetics.acquisition import as_roots

    from .repeats import assign_receivers

    roots = [r for r in as_roots(root) if r.is_dir()]
    files = {p for root in roots for p in root.rglob("*") if p.is_file()}
    station_files = sorted(
        (
            p
            for p in files
            if p.suffix.casefold() in TABLE_SUFFIXES and p.stem.casefold().endswith("_point")
        ),
        key=str,
    )
    # Shapefile station coordinates remain supported when no workbook was supplied.
    station_files += sorted(
        (
            p
            for p in files
            if p.suffix.casefold() == ".shp" and p.stem.casefold().endswith("_point")
        ),
        key=str,
    )
    deliveries = []
    seen = {}
    used_raw = set()
    used_stations = set()
    for stations in station_files:
        line_id = re.sub(r"_point$", "", stations.stem, flags=re.IGNORECASE)
        folder = stations.parent
        if folder.name.casefold().endswith("_shape"):
            folder = folder.parent
        station_key = (folder, line_id.casefold())
        if station_key in used_stations:
            continue
        used_stations.add(station_key)
        tables = sorted(
            (
                p
                for p in files
                if p.parent == folder
                and p.suffix.casefold() in TABLE_SUFFIXES
                and p.stem.casefold() in (line_id.casefold(), line_id.casefold() + "_data")
            ),
            key=lambda p: (not p.stem.casefold().endswith("_data"), str(p)),
        )
        table = next((p for p in tables if _is_reading_table(p)), None)
        receivers = sorted(
            (p for p in folder.iterdir() if p.is_file() and p.suffix.casefold() == ".bin"),
            key=str,
        )
        raw, repeats = assign_receivers(line_id, receivers) if receivers else (None, ())
        if table is None and raw is None:
            continue
        if raw is not None and raw in used_raw:
            raise ValueError(f"Ambiguous station assignment for receiver file {raw}")
        identity = (
            sha256_file(raw) if raw is not None else None,
            dataset_sha256(stations),
            sha256_file(table) if table is not None else None,
            tuple(sha256_file(path) for path in repeats),
        )
        previous = seen.get(line_id.casefold())
        if previous is not None:
            if previous == identity:
                if raw is not None:
                    used_raw.update((raw, *repeats))
                continue
            raise ValueError(
                f"Different acquisitions share line id {line_id}; give each acquisition a unique line id"
            )
        seen[line_id.casefold()] = identity
        if raw is not None:
            used_raw.update((raw, *repeats))
        siblings = sorted((p for p in files if p.parent == folder), key=str)
        topo = next(
            (p for p in siblings if p.stem.casefold() == line_id.casefold() + "_topo"), None
        )
        images = tuple(
            p
            for p in siblings
            if p.suffix.casefold() in IMAGE_SUFFIXES
            and p.stem.casefold().startswith(line_id.casefold() + "_")
        )
        deliveries.append(
            IpLineDelivery(line_id, folder, table, stations, topo, raw, images, repeats)
        )
    # Report raw acquisitions whose locations are genuinely missing; do not call them absent.
    for raw in sorted(
        (p for p in files if p.suffix.casefold() == ".bin" and p not in used_raw), key=str
    ):
        if read_raw_header(raw).get("instrument") or any(
            d.folder == raw.parent for d in deliveries
        ):
            raise ValueError(
                f"Unassigned IP acquisition {raw}: missing or ambiguous station coordinates"
            )
    return tuple(deliveries)


def _is_reading_table(path: Path) -> bool:
    try:
        header = _table_header(path)
    except Exception:  # noqa: BLE001 - an unreadable workbook is simply not an IP table
        return False
    return set(READING_HEADER) <= set(header)


def _table_header(path: Path) -> tuple[str, ...]:
    import pandas as pd

    first = pd.read_excel(path, header=None, nrows=1)
    return tuple(str(value).strip().casefold() for value in first.iloc[0].tolist())


# --------------------------------------------------------------------------- readers


def station_geometry(stations) -> dict[str, Any]:
    """Locate conflicting horizontal positions within one line without correcting the survey."""
    records = stations.to_dict("records") if hasattr(stations, "to_dict") else list(stations)
    values = np.asarray(
        [[float(row[key]) for key in ("station_m", "easting", "northing")] for row in records],
        dtype=float,
    )
    if values.ndim != 2 or values.shape[1] != 3 or len(values) < 2 or not np.isfinite(values).all():
        raise ValueError("At least two finite, located stations are required")
    values = values[np.argsort(values[:, 0], kind="stable")]
    chain = values[:, 0]
    if (np.diff(chain) <= 0).any():
        raise ValueError("Station chainages must be unique and strictly increasing")
    _positions, inverse, counts = np.unique(
        values[:, 1:], axis=0, return_inverse=True, return_counts=True
    )
    ambiguous = counts[inverse] > 1
    return {
        "status": "ambiguous" if ambiguous.any() else "consistent",
        "basis": "Distinct station chainages share supplied horizontal coordinates."
        if ambiguous.any()
        else "No coincident horizontal coordinates across distinct station chainages detected; this check does not validate the survey.",
        "ambiguous_chainages_m": chain[ambiguous].tolist(),
        "ambiguous_brackets_m": [
            [float(chain[i]), float(chain[i + 1])]
            for i in range(len(chain) - 1)
            if ambiguous[i] or ambiguous[i + 1]
        ],
        "ambiguous_low_extrapolation": bool(ambiguous[:2].any()),
        "ambiguous_high_extrapolation": bool(ambiguous[-2:].any()),
        "chainage_extent_m": [float(chain[0]), float(chain[-1])],
    }


def ambiguous_station_positions(chainages, record: dict) -> np.ndarray:
    """Positions that use a disputed station, including interpolation and endpoint bearing."""
    values = np.asarray(chainages, dtype=float)
    affected = np.isin(values, record["ambiguous_chainages_m"])
    for start, end in record["ambiguous_brackets_m"]:
        # A valid neighbour at a bracket boundary has zero weight from the disputed station.
        affected |= (values > start) & (values < end)
    if record["ambiguous_low_extrapolation"]:
        affected |= values < record["chainage_extent_m"][0]
    if record["ambiguous_high_extrapolation"]:
        affected |= values > record["chainage_extent_m"][1]
    return affected


def read_stations(
    delivery: IpLineDelivery,
    *,
    epsg: int,
    source_crs=None,
    elevation_unit: str = "m",
    vertical_datum: str = "unknown",
) -> gpd.GeoDataFrame:
    """Stations as points: ``station_m`` along the line, ``elevation_m``, in the target CRS."""

    import geopandas as gpd
    import pandas as pd
    from pyproj import CRS
    from shapely.geometry import Point

    from mining_pipeline.core.spatial.vector_io import to_target_crs

    target = CRS.from_epsg(epsg)
    if not target.is_projected or any(
        abs(axis.unit_conversion_factor - 1) > 1e-9 for axis in target.axis_info[:2]
    ):
        raise ValueError("IP target CRS must be projected in metres")
    if elevation_unit not in {"m", "ft"}:
        raise ValueError("IP elevation_unit must be m or ft")

    path = delivery.stations
    file_declared = False
    if path.suffix.casefold() == ".shp":
        frame = gpd.read_file(path)
        file_declared = frame.crs is not None
        declared_crs = frame.crs or source_crs
        frame = to_target_crs(frame, epsg, source_crs=source_crs)
        columns = {str(c).casefold(): c for c in frame.columns}
        station = pd.to_numeric(frame[columns["station"]], errors="coerce")
        elevation = pd.to_numeric(frame[columns["z"]], errors="coerce") if "z" in columns else None
        points = frame.geometry
        eastings = points.x.to_numpy(dtype=float)
        northings = points.y.to_numpy(dtype=float)
    else:
        table = pd.read_excel(path, header=0)
        columns = {str(c).strip().casefold(): c for c in table.columns}
        missing = set(STATION_HEADER) - set(columns)
        if missing:
            raise ValueError(f"{path.name} is missing station column(s): {sorted(missing)}")
        station = pd.to_numeric(table[columns["station"]], errors="coerce")
        eastings = pd.to_numeric(table[columns["x"]], errors="coerce").to_numpy(dtype=float)
        northings = pd.to_numeric(table[columns["y"]], errors="coerce").to_numpy(dtype=float)
        elevation = pd.to_numeric(table[columns["z"]], errors="coerce")
        points = [Point(x, y) for x, y in zip(eastings, northings, strict=True)]
        if source_crs is None:
            raise ValueError(f"{path}: station coordinates have no declared source CRS")
        declared_crs = CRS.from_user_input(source_crs)
        located = to_target_crs(gpd.GeoDataFrame(geometry=points, crs=declared_crs), epsg)  # ty: ignore[no-matching-overload]
        points = located.geometry
        eastings, northings = points.x.to_numpy(), points.y.to_numpy()
    stations = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "line_id": delivery.line_id,
            "station_m": station.to_numpy(dtype=float),
            "easting": eastings,
            "northing": northings,
            "elevation_m": (
                elevation.to_numpy(dtype=float) * (0.3048 if elevation_unit == "ft" else 1.0)
                if elevation is not None
                else np.nan
            ),
            "source_crs": CRS.from_user_input(declared_crs).to_wkt(),
            "crs_evidence": "file declaration" if file_declared else "configured declaration",
            "source_elevation_unit": elevation_unit,
            "vertical_datum": vertical_datum,
        },
        geometry=list(points),
        crs=f"EPSG:{epsg}",
    )
    if not np.isfinite(stations[["station_m", "easting", "northing"]].to_numpy(float)).all():
        raise ValueError(f"{path}: nonfinite station or horizontal coordinate")
    if stations["station_m"].duplicated().any():
        raise ValueError(f"{path}: duplicate station chainage requires reconciliation")
    return stations.sort_values("station_m").reset_index(drop=True)


def read_readings(delivery: IpLineDelivery) -> pd.DataFrame:
    """The delivered model table with pipeline column names; rows without a position are dropped."""

    import pandas as pd

    if delivery.readings is None:
        return pd.DataFrame(
            {
                "line_id": pd.Series(dtype="object"),
                "x_m": pd.Series(dtype="float64"),
                "plot_elevation_m": pd.Series(dtype="float64"),
                "resistivity_ohm_m": pd.Series(dtype="float64"),
                "conductivity_s_m": pd.Series(dtype="float64"),
                "chargeability_mv_v": pd.Series(dtype="float64"),
            }
        )
    table = pd.read_excel(delivery.readings, header=0)
    columns = {str(c).strip().casefold(): c for c in table.columns}
    frame = pd.DataFrame(
        {
            "x_m": pd.to_numeric(table[columns["x"]], errors="coerce"),
            "plot_elevation_m": pd.to_numeric(table[columns["y"]], errors="coerce"),
            "resistivity_ohm_m": pd.to_numeric(table[columns["resistivity"]], errors="coerce"),
            "conductivity_s_m": (
                pd.to_numeric(table[columns["conductivity"]], errors="coerce")
                if "conductivity" in columns
                else np.nan
            ),
            "chargeability_mv_v": pd.to_numeric(table[columns["i.p."]], errors="coerce"),
        }
    )
    frame = frame[np.isfinite(frame["x_m"]) & np.isfinite(frame["plot_elevation_m"])]
    frame.insert(0, "line_id", delivery.line_id)
    return frame.reset_index(drop=True)


def read_raw_header(path: Path | None) -> dict[str, str]:
    """Instrument and acquisition time from the receiver file's text header, when readable."""

    if path is None or not path.is_file():
        return {}
    head = path.read_bytes()[:512]
    text = bytes(c if 32 <= c < 127 else 32 for c in head).decode("ascii")
    text = re.sub(r"\s+", " ", text).strip()
    result: dict[str, str] = {}
    instrument = re.search(r"(Elrec\s*\w*|Syscal\s*\w*|Zonge\s*\w*|GDD\s*\w*)", text, re.IGNORECASE)
    if instrument:
        result["instrument"] = instrument.group(1).strip()
    acquired = re.search(r"at\s+(\d{1,2}/\d{1,2}/\d{4}\s+\d{1,2}:\d{2}:\d{2}\s*[AP]?M?)", text)
    if acquired:
        result["acquired_local"] = acquired.group(1).strip()
    return result


# --------------------------------------------------------------------------- georeferencing


def georeference_readings(readings: pd.DataFrame, stations: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Place each model block on the line at its position and read its depth below ground.

    Station numbers are chainage along the line, so easting, northing and ground elevation are
    interpolated between the two stations that bracket each block. The delivered elevation is
    the block centre of the contractor's layering; subtracting it from the interpolated ground
    gives a depth below ground that a reader can compare with drill depths.
    """

    import geopandas as gpd
    from shapely.geometry import Point

    chain = stations["station_m"].to_numpy(dtype=float)
    order = np.argsort(chain)
    chain = chain[order]
    east = stations["easting"].to_numpy(dtype=float)[order]
    north = stations["northing"].to_numpy(dtype=float)[order]
    ground = stations["elevation_m"].to_numpy(dtype=float)[order]
    x = readings["x_m"].to_numpy(dtype=float)
    frame = readings.copy()
    frame["easting"] = _interpolate(x, chain, east)
    frame["northing"] = _interpolate(x, chain, north)
    if np.isfinite(ground).any():
        frame["ground_elevation_m"] = _interpolate(x, chain, ground)
        frame["block_depth_m"] = np.clip(
            frame["ground_elevation_m"] - frame["plot_elevation_m"], 0.0, None
        )
    else:
        frame["ground_elevation_m"] = np.nan
        frame["block_depth_m"] = np.nan
    resistivity = frame["resistivity_ohm_m"].to_numpy(dtype=float)
    frame["log10_resistivity"] = np.where(resistivity > 0, np.log10(np.abs(resistivity)), np.nan)
    frame["inside_line"] = (x >= chain.min()) & (x <= chain.max())
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        frame,
        geometry=[Point(e, n) for e, n in zip(frame["easting"], frame["northing"], strict=True)],
        crs=stations.crs,
    )


def _interpolate(x: np.ndarray, chain: np.ndarray, values: np.ndarray) -> np.ndarray:
    """Linear along the line, extended linearly past the end stations rather than clamped."""

    finite = np.isfinite(values)
    if finite.sum() < 2:
        return np.full(len(x), values[finite][0] if finite.any() else np.nan)
    chain, values = chain[finite], values[finite]
    inside = np.interp(x, chain, values)
    left_slope = (values[1] - values[0]) / (chain[1] - chain[0]) if chain[1] != chain[0] else 0.0
    right_slope = (
        (values[-1] - values[-2]) / (chain[-1] - chain[-2]) if chain[-1] != chain[-2] else 0.0
    )
    result = np.where(x < chain[0], values[0] + (x - chain[0]) * left_slope, inside)
    return np.where(x > chain[-1], values[-1] + (x - chain[-1]) * right_slope, result)


def line_record(
    delivery: IpLineDelivery, stations, readings, *, boundary=None, repeats=()
) -> dict[str, Any]:
    """One row describing the line: extent, spacing, counts, instrument, what the inversion is."""

    from shapely.geometry import LineString

    chain = stations["station_m"].to_numpy(dtype=float)
    spacing = float(np.median(np.diff(np.sort(chain)))) if len(chain) > 1 else float("nan")
    geometry = LineString([(p.x, p.y) for p in stations.geometry]) if len(stations) > 1 else None
    header = read_raw_header(delivery.raw_binary)
    inside = None
    if boundary is not None and geometry is not None:
        try:
            inside = bool(geometry.intersects(boundary))
        except Exception:  # noqa: BLE001 - a broken boundary must not sink the record
            inside = None
    depth = readings.get("block_depth_m")
    raw = _raw_facts(delivery)
    return {
        "line_id": delivery.line_id,
        "station_from_m": float(chain.min()) if len(chain) else float("nan"),
        "station_to_m": float(chain.max()) if len(chain) else float("nan"),
        "station_count": int(len(stations)),
        "length_m": round(float(geometry.length), 1) if geometry is not None else float("nan"),
        "electrode_spacing_m": spacing,
        "model_block_count": int(len(readings)),
        "raw_readings": raw.get("raw_readings", 0),
        "max_block_depth_m": (
            round(float(np.nanmax(depth)), 1) if depth is not None and len(depth) else float("nan")
        ),
        "instrument": header.get("instrument", ""),
        "acquired_local": header.get("acquired_local", ""),
        "array": raw.get("array", "unknown (delivered model table only)"),
        "inversion_delivered_as": ("image only" if delivery.section_images else "not delivered"),
        "intersects_licence": inside,
        "source_folder": str(delivery.folder),
        "source_file": delivery.raw_binary.name if delivery.raw_binary is not None else "",
        "repeat_files": ", ".join(path.name for path in delivery.repeat_binaries),
        "repeat_pairs": int(sum(item["pairs"] for item in repeats)),
        "geometry": geometry,
    }


# --------------------------------------------------------------------------- products


def build_ip_line_support(
    source_root,
    output_dir: Path,
    *,
    data_prefix: str,
    target_epsg: int,
    boundary=None,
    station_source_crs=None,
    station_elevation_unit: str = "m",
    station_vertical_datum: str = "unknown",
) -> IpLineSupport | None:
    """Write ``<prefix>_Phase11_IP_Line_Support_v01.{gpkg,json}`` and the delivered section images.

    Returns ``None`` when the source holds no IP line, so callers add nothing.
    """

    import shutil

    import geopandas as gpd
    import pandas as pd

    deliveries = discover_ip_lines(source_root)
    if not deliveries:
        return None
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    boundary_geom = None
    if boundary is not None and len(boundary):
        licence = boundary.to_crs(epsg=target_epsg) if boundary.crs is not None else boundary
        boundary_geom = licence.union_all()
    line_rows: list[dict[str, Any]] = []
    station_frames = []
    reading_frames = []
    images: list[Path] = []
    notes: list[str] = []
    sources: list[dict[str, Any]] = []
    repeat_records: list[dict[str, Any]] = []
    for delivery in deliveries:
        stations = read_stations(
            delivery,
            epsg=target_epsg,
            source_crs=station_source_crs,
            elevation_unit=station_elevation_unit,
            vertical_datum=station_vertical_datum,
        )
        readings = georeference_readings(read_readings(delivery), stations)
        repeats = _repeat_records(delivery)
        repeat_records.extend(repeats)
        line_rows.append(
            line_record(delivery, stations, readings, boundary=boundary_geom, repeats=repeats)
        )
        station_frames.append(stations)
        reading_frames.append(readings)
        for image in delivery.section_images:
            target = output_dir / f"{data_prefix}_IP_{image.name}"
            shutil.copyfile(image, target)
            images.append(target)
        record = line_rows[-1]
        notes.append(
            f"IP line {delivery.line_id}: {record['station_count']} stations over "
            f"{record['length_m']:.0f} m at {record['electrode_spacing_m']:.0f} m spacing, "
            f"{record['model_block_count']} delivered model blocks to "
            f"{record['max_block_depth_m']:.0f} m depth; raw file {record['raw_readings']} "
            f"readings ({record['array']}); inversion {record['inversion_delivered_as']}."
        )
        notes.extend(_repeat_note(item) for item in repeats)
        for path in delivery.source_files:
            sources.append(
                {
                    "file": path.name,
                    "path": str(path),
                    "role": _source_role(path, delivery),
                    "bytes": path.stat().st_size,
                    "sha256": sha256_file(path),
                }
            )
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        pd.DataFrame(line_rows), geometry="geometry", crs=f"EPSG:{target_epsg}"
    )
    stations_all = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        pd.concat(station_frames, ignore_index=True), geometry="geometry", crs=f"EPSG:{target_epsg}"
    )
    readings_all = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        pd.concat(reading_frames, ignore_index=True), geometry="geometry", crs=f"EPSG:{target_epsg}"
    )
    package = output_dir / f"{data_prefix}{IP_SUPPORT_SUFFIX}.gpkg"
    package.unlink(missing_ok=True)
    vector_io.write_layer(lines, package, layer=LINE_LAYER, mode="w")
    vector_io.write_layer(stations_all, package, layer=STATION_LAYER, mode="a")
    if len(readings_all):
        vector_io.write_layer(readings_all, package, layer=READING_LAYER, mode="a")
    manifest = output_dir / f"{data_prefix}{IP_SUPPORT_SUFFIX}.json"
    manifest.write_text(
        json.dumps(
            {
                "format_version": "1.0.0",
                "geopackage": package.name,
                "layers": [
                    LINE_LAYER,
                    STATION_LAYER,
                    *([READING_LAYER] if len(readings_all) else []),
                ],
                "lines": [
                    {k: _json_safe(v) for k, v in row.items() if k != "geometry"}
                    for row in line_rows
                ],
                "images": [path.name for path in images],
                "sources": sources,
                "repeats": repeat_records,
                "quality": _quality(readings_all),
                "station_coordinates": {
                    "source_crs": sorted(set(stations_all["source_crs"])),
                    "crs_evidence": sorted(set(stations_all["crs_evidence"])),
                    "source_elevation_unit": station_elevation_unit,
                    "vertical_datum": station_vertical_datum,
                    "vertical_transformation": "none; datum not inferred from horizontal CRS",
                },
                "notes": notes,
                "caveat": CAVEAT,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    return IpLineSupport(
        lines=lines,
        stations=stations_all,
        readings=readings_all,
        geopackage=package,
        manifest=manifest,
        images=tuple(images),
        source_files=tuple(path for d in deliveries for path in d.source_files),
        notes=tuple(notes),
        repeats=tuple(repeat_records),
    )


def load_ip_support(directory: Path, prefix: str) -> IpLineSupport | None:
    """The support written beside a campaign, for the atlas and the QGIS project; None if absent."""

    import geopandas as gpd

    package = Path(directory) / f"{prefix}{IP_SUPPORT_SUFFIX}.gpkg"
    if not package.is_file():
        return None
    layers = set(vector_io.layer_names(package))
    if not {LINE_LAYER, STATION_LAYER} <= layers:
        return None
    manifest = Path(directory) / f"{prefix}{IP_SUPPORT_SUFFIX}.json"
    notes: tuple[str, ...] = ()
    images: tuple[Path, ...] = ()
    repeats: tuple[dict[str, Any], ...] = ()
    if manifest.is_file():
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
            notes = tuple(payload.get("notes", ()))
            repeats = tuple(payload.get("repeats", ()))
            images = tuple(
                Path(directory) / name
                for name in payload.get("images", ())
                if (Path(directory) / name).is_file()
            )
        except OSError, ValueError:
            pass
    return IpLineSupport(
        lines=gpd.read_file(package, layer=LINE_LAYER),
        stations=gpd.read_file(package, layer=STATION_LAYER),
        readings=gpd.read_file(package, layer=READING_LAYER)
        if READING_LAYER in layers
        else gpd.GeoDataFrame(),
        geopackage=package,
        manifest=manifest if manifest.is_file() else None,
        images=images,
        notes=notes,
        repeats=repeats,
    )


def _repeat_records(delivery: IpLineDelivery) -> list[dict[str, Any]]:
    """Each repeat acquisition of the line compared with the line's own receiver file."""

    if delivery.raw_binary is None or not delivery.repeat_binaries:
        return []
    from .readers import read_elrec_bin
    from .repeats import repeat_statistics

    _metadata, line_readings = read_elrec_bin(delivery.raw_binary)
    records = []
    for path in delivery.repeat_binaries:
        _metadata, repeat_readings = read_elrec_bin(path)
        records.append(
            {
                "line_id": delivery.line_id,
                "line_file": delivery.raw_binary.name,
                "repeat_file": path.name,
                "repeat_sha256": sha256_file(path),
                **repeat_statistics(line_readings, repeat_readings),
            }
        )
    return records


def _repeat_note(record: dict[str, Any]) -> str:
    resistance = record["resistance_relative_difference"]
    chargeability = record["chargeability_difference_mv_v"]
    measured = (
        f"median resistance difference {resistance['median']:.1%} (P90 {resistance['p90']:.1%}), "
        f"median chargeability difference {chargeability['median']:.2f} mV/V "
        f"(P90 {chargeability['p90']:.2f} mV/V)"
        if record["pairs"]
        else "no independent re-measurement"
    )
    copies = record["copies_of_line_readings"]
    return (
        f"IP line {record['line_id']}: repeat acquisition {record['repeat_file']} re-measured "
        f"{record['quadripoles']} quadripoles ({record['pairs']} readings"
        + (f"; {copies} stored copies of the line's readings set aside" if copies else "")
        + f"); {measured}. Compared with the line, not inverted."
    )


def _raw_facts(delivery: IpLineDelivery) -> dict[str, Any]:
    """Reading count and array type from the receiver file, when it parses."""

    if delivery.raw_binary is None or not delivery.raw_binary.is_file():
        return {}
    from .geometry import classify_array
    from .readers import read_elrec_bin

    try:
        _metadata, readings = read_elrec_bin(delivery.raw_binary)
    except Exception:  # noqa: BLE001 - an unreadable raw file leaves the facts blank
        return {}
    return {
        "raw_readings": int(len(readings)),
        "array": f"{classify_array(readings)} (receiver file)",
    }


def _source_role(path: Path, delivery: IpLineDelivery) -> str:
    """The role of a source file, sidecars included: a .dbf carries the station's chainage."""

    for source, role in (
        (delivery.readings, "delivered inverted model table (block centres)"),
        (delivery.stations, "station coordinates"),
        (delivery.topography, "topography along the line"),
        (delivery.raw_binary, "receiver raw file"),
        *(
            (repeat, "receiver repeat acquisition (compared, not inverted)")
            for repeat in delivery.repeat_binaries
        ),
    ):
        if source is not None and path in dataset_files(source):
            return role
    return "delivered inverted section (image)"


def _quality(readings) -> dict[str, Any]:
    resistivity = readings["resistivity_ohm_m"].to_numpy(dtype=float)
    chargeability = readings["chargeability_mv_v"].to_numpy(dtype=float)
    finite_r = resistivity[np.isfinite(resistivity)]
    finite_c = chargeability[np.isfinite(chargeability)]
    return {
        "model_blocks": int(len(readings)),
        "non_positive_resistivity": int((resistivity <= 0).sum()),
        "missing_chargeability": int((~np.isfinite(chargeability)).sum()),
        "resistivity_ohm_m_min": _json_safe(float(finite_r.min())) if finite_r.size else None,
        "resistivity_ohm_m_max": _json_safe(float(finite_r.max())) if finite_r.size else None,
        "chargeability_mv_v_min": _json_safe(float(finite_c.min())) if finite_c.size else None,
        "chargeability_mv_v_max": _json_safe(float(finite_c.max())) if finite_c.size else None,
        "readings_outside_station_range": int((~readings["inside_line"].astype(bool)).sum()),
    }


def _json_safe(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, np.generic):
        return _json_safe(value.item())
    return value
