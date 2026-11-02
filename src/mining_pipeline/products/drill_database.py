"""Write a drillhole database: one GeoPackage, its tables as CSV, a summary and a log scene.

Every interval and reading is placed on its hole's straight trace, so the GeoPackage draws
the database in plan and in 3-D (``PointZ`` collars and readings, ``LineStringZ`` traces and
intervals). Collars also carry their WGS84 latitude and longitude for a field GPS. The tables
are written as read; nothing here converts or composites.

The drill-log specification is the form ``drilling.log-scene`` takes: each hole with its
straight survey, its logged lithology, its core pXRF as point channels per instrument and its
reference-scale composites as interval channels, and, where the database classifies them, the
rock class read from core chemistry as an interval channel of its own, never in place of the
logged lithology. The base scene beside it holds the holes' coordinate frame only, so the log
scene can be drawn without any model.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any, cast

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.values import optional_finite
from mining_pipeline.strict_json import finite_or_none

__all__ = ["DATABASE_SUMMARY", "LOG_SPECIFICATION", "BASE_SCENE", "write_database"]

DATABASE_SUMMARY = "Drillhole_Database.json"
LOG_SPECIFICATION = "Drill_Log_Specification.json"
BASE_SCENE = "Drillhole_Scene.json"
GEOPACKAGE = "{prefix}_Drillhole_Database.gpkg"


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(text).casefold()).strip("_")


def _collars(collars: pd.DataFrame) -> dict[str, Any]:
    return {str(row["hole_id"]): row for row in collars.to_dict("records")}


def _trace(collar, depths) -> np.ndarray:
    from mining_pipeline.core.drilling.hole_database import trace_points

    return trace_points(
        (float(collar["easting"]), float(collar["northing"]), float(collar["elevation_m"])),
        float(collar["azimuth_deg"]),
        float(collar["dip_deg"]),
        depths,
    )


def _segments(table: pd.DataFrame, collars: pd.DataFrame):
    """A 3-D line per interval along its hole's trace; none where the interval has no depths."""

    from shapely.geometry import LineString

    by_hole = _collars(collars)
    lines = []
    for row in table.to_dict("records"):
        start, end = float(row["from_m"]), float(row["to_m"])
        collar = by_hole.get(str(row["hole_id"]))
        if collar is None or not (math.isfinite(start) and math.isfinite(end)):
            lines.append(None)
            continue
        lines.append(LineString([tuple(point) for point in _trace(collar, [start, end])]))
    return lines


def _points(table: pd.DataFrame, collars: pd.DataFrame):
    from shapely.geometry import Point

    by_hole = _collars(collars)
    points = []
    for row in table.to_dict("records"):
        collar = by_hole.get(str(row["hole_id"]))
        points.append(
            None if collar is None else Point(*_trace(collar, [float(row["depth_m"])])[0])
        )
    return points


def _text_frame(table: pd.DataFrame) -> pd.DataFrame:
    """Columns a GeoPackage can hold: object columns as text, names without separators."""

    frame = table.copy()
    for column in frame.columns:
        if frame[column].dtype == object:
            frame[column] = frame[column].map(lambda v: "" if v is None or v is pd.NA else str(v))
            frame[column] = frame[column].replace({"nan": "", "NaT": ""})
    frame.columns = [
        _slug(column) or f"column_{index}" for index, column in enumerate(frame.columns)
    ]
    return frame.loc[:, ~pd.Index(frame.columns).duplicated()]


def _wide(readings: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
    """One row per reading with ``<El>_ppm`` and, where it was below detection, ``<El>_lod``."""

    if readings.empty:
        return pd.DataFrame(columns=keys)
    meta = readings.drop_duplicates("reading_id").set_index("reading_id")[keys]
    values = readings.pivot_table(
        index="reading_id", columns="element", values="value_ppm", aggfunc="first"
    )
    limits = readings[readings.censored.astype(bool)].pivot_table(
        index="reading_id", columns="element", values="detection_limit_ppm", aggfunc="first"
    )
    below = readings[readings.censored.astype(bool)].pivot_table(
        index="reading_id", columns="element", values="censored", aggfunc="size"
    )
    frame = meta.join(values.add_suffix("_ppm"))
    frame = frame.join(below.notna().astype(int).add_suffix("_below_detection"))
    frame = frame.join(limits.add_suffix("_lod_ppm"))
    return frame.reset_index()


def _layer(frame: pd.DataFrame, geometry, path: Path, layer: str, epsg: int, mode: str) -> str:
    import geopandas as gpd

    from mining_pipeline.core.spatial import vector_io

    data = _text_frame(frame)
    gdf = gpd.GeoDataFrame(data, geometry=list(geometry), crs=f"EPSG:{epsg}")  # ty: ignore[no-matching-overload]
    vector_io.write_layer(gdf, path, layer, mode=mode)
    return "a"


def _table(frame: pd.DataFrame, path: Path, layer: str) -> None:
    from mining_pipeline.core.spatial import vector_io

    vector_io.write_attribute_table(_text_frame(frame), path, layer, mode="a")


def write_database(
    database, output: Path, *, prefix: str, project: str, scene_elements: list[str]
) -> dict[str, Any]:
    """Write ``database`` (a :class:`~mining_pipeline.core.drilling.hole_database.HoleDatabase`)
    into ``output`` and return its summary."""

    from shapely.geometry import LineString, Point

    output = Path(output)
    csv = output / "csv"
    csv.mkdir(parents=True, exist_ok=True)
    core = database.core_pxrf
    collars = database.collars
    composites = pd.concat(
        [table.assign(series=name) for name, table in database.composites.items() if len(table)]
        or [pd.DataFrame()],
        ignore_index=True,
    )
    tables = {
        "Collars": collars,
        "Geology_Intervals": database.geology,
        "Log_Features": database.log_features,
        "Log_Structures": database.log_structures,
        "Log_Assemblages": database.log_assemblages,
        "Geotechnical_Intervals": database.geotechnical,
        "Sampling_Intervals": database.sampling,
        "Shift_Reports": database.shift_reports,
        "Unlocated_Holes": database.unlocated,
        "pXRF_Readings": core.readings,
        "pXRF_Duplicates": core.duplicates,
        "pXRF_Partial_Shots": core.partial_shots,
        "pXRF_Sources": pd.DataFrame(core.sources),
        "pXRF_Instrument_Pairs": core.pairs,
        "pXRF_Instrument_Relation": core.relation,
        "pXRF_Reference_Scale": core.series,
        "pXRF_Composites": composites,
        "Sources": database.sources,
    }
    rock = database.rock_classes
    if rock is not None:
        tables["pXRF_Rock_Classes"] = rock.composites
        tables["pXRF_Rock_Class_Test"] = rock.validation
        tables["pXRF_Rock_Class_Untrained_Codes"] = rock.untrained
    for name, frame in tables.items():
        frame.to_csv(csv / f"{name}.csv", index=False)
    surveys = pd.DataFrame(
        [
            {
                "hole_id": row["hole_id"],
                "depth_m": depth,
                "azimuth_deg": row["azimuth_deg"],
                "dip_deg": row["dip_deg"],
                "basis": "collar direction only; no downhole survey",
            }
            for row in collars.to_dict("records")
            for depth in (0.0, float(row["length_m"]))
        ]
    )
    surveys.to_csv(csv / "Surveys.csv", index=False)

    package = output / GEOPACKAGE.format(prefix=prefix)
    package.unlink(missing_ok=True)
    epsg = database.epsg
    mode = _layer(
        collars,
        [Point(r["easting"], r["northing"], r["elevation_m"]) for r in collars.to_dict("records")],
        package,
        "collars",
        epsg,
        "w",
    )
    _layer(
        collars[["hole_id", "length_m", "azimuth_deg", "dip_deg", "trace_basis"]],
        [
            LineString(
                [
                    (r["easting"], r["northing"], r["elevation_m"]),
                    (r["toe_easting"], r["toe_northing"], r["toe_elevation_m"]),
                ]
            )
            for r in collars.to_dict("records")
        ],
        package,
        "traces",
        epsg,
        mode,
    )
    for layer, frame in (
        ("geology_intervals", database.geology),
        ("log_features", database.log_features),
        ("log_structures", database.log_structures),
        ("log_assemblages", database.log_assemblages),
        ("geotechnical_intervals", database.geotechnical),
        ("sampling_intervals", database.sampling),
        ("shift_report_intervals", database.shift_reports),
    ):
        if len(frame):
            _layer(frame, _segments(frame, collars), package, layer, epsg, mode)
    keys = ["hole_id", "instrument", "mode", "serial", "sample_id", "depth_m", "source_file"]
    readings = _wide(core.readings, keys)
    if len(readings):
        _layer(readings, _points(readings, collars), package, "pxrf_readings", epsg, mode)
    if len(core.series):
        series = _wide(core.series, [*keys, "converted"])
        _layer(series, _points(series, collars), package, "pxrf_reference_scale", epsg, mode)
    if len(composites):
        wide = composites.pivot_table(
            index=["series", "hole_id", "from_m", "to_m"],
            columns="element",
            values="value_ppm",
            aggfunc="first",
        ).add_suffix("_ppm")
        wide = wide.reset_index()
        _layer(wide, _segments(wide, collars), package, "pxrf_composites", epsg, mode)
    if rock is not None and len(rock.composites):
        classes = rock.composites
        _layer(classes, _segments(classes, collars), package, "pxrf_rock_classes", epsg, mode)
    for name in ("pXRF_Instrument_Relation", "pXRF_Sources", "Sources", "Unlocated_Holes"):
        if len(tables[name]):
            _table(tables[name], package, name.casefold())

    summary = cast(dict[str, Any], finite_or_none(_summary(database, project=project)))
    (output / DATABASE_SUMMARY).write_text(
        json.dumps(summary, indent=2, ensure_ascii=False, allow_nan=False, default=str) + "\n",
        encoding="utf-8",
    )
    log_spec = log_specification(database, scene_elements=scene_elements)
    (output / LOG_SPECIFICATION).write_text(
        json.dumps(log_spec, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    (output / BASE_SCENE).write_text(
        json.dumps(base_scene(collars, project=project, epsg=epsg), indent=2, ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )
    return summary


def base_scene(collars: pd.DataFrame, *, project: str, epsg: int) -> dict[str, Any]:
    """A projected scene holding only the frame of the holes: their extent, a world origin at
    its centre and the mean collar elevation as the ground plane. ``drilling.log-scene`` adds
    the holes and their logs to it."""

    points = np.vstack(
        [
            collars[["easting", "northing", "elevation_m"]].to_numpy(float),
            collars[["toe_easting", "toe_northing", "toe_elevation_m"]].to_numpy(float),
        ]
    )
    low, high = points.min(axis=0), points.max(axis=0)
    span = float(max(high[0] - low[0], high[1] - low[1], 200.0))
    return {
        "project": project,
        "title": f"{project} drill holes",
        "epsg": int(epsg),
        "coordinate_mode": "projected",
        "coordinate_basis": f"EPSG:{epsg}; {collars.crs_basis.iloc[0]}",
        "origin": [float(value) for value in (low + high) / 2],
        "bounds": {
            "emin": float(low[0]),
            "emax": float(high[0]),
            "nmin": float(low[1]),
            "nmax": float(high[1]),
            "zmin": float(low[2]),
            "zmax": float(high[2]),
        },
        "view_span_m": span * 1.2,
        "surface_elevation_m": float(collars.elevation_m.mean()),
        "drillholes": [],
        "bodies": [],
    }


def _supports(frame: pd.DataFrame, spacing: float, length: float) -> np.ndarray:
    """The length of core each point reading stands for, within the hole."""

    from mining_pipeline.core.drilling.drillholes import point_supports

    if frame.empty:
        return np.zeros(0)
    starts, ends = point_supports(frame.depth_m.to_numpy(float), maximum_spacing_m=spacing)
    return np.clip(ends, 0.0, length) - np.clip(starts, 0.0, length)


def _metres_read(frame: pd.DataFrame, spacing: float, length: float) -> float:
    """The core a set of point readings stands for, at the hole's widest reading spacing."""

    return float(_supports(frame.drop_duplicates("depth_m"), spacing, length).sum())


def _summary(database, *, project: str) -> dict[str, Any]:
    core = database.core_pxrf
    holes = []
    series = core.series
    for collar in database.collars.to_dict("records"):
        hole = collar["hole_id"]
        readings = core.readings[core.readings.hole_id == hole]
        spacing = database.spacing.get(hole, 1.0)
        instruments = {}
        length = float(collar["length_m"])
        for instrument, block in readings.groupby("instrument"):
            instruments[instrument] = {
                "readings": int(block.reading_id.nunique()),
                "from_m": optional_finite(block.depth_m.min()),
                "to_m": optional_finite(block.depth_m.max()),
                "metres_read": round(_metres_read(block, spacing, length), 1),
                "modes": sorted(block["mode"].dropna().unique()),
            }
        own = series[series.hole_id == hole]
        # The core a converted reading stands for is shared out with the readings beside it
        # in the series, whichever instrument took them.
        converted: dict[str, dict[str, float]] = {}
        for element, block in own.groupby("element"):
            supports = _supports(block, spacing, length)
            flags = block.converted.to_numpy(bool)
            for instrument in sorted(set(block.instrument[flags])):
                chosen = flags & (block.instrument == instrument).to_numpy(bool)
                converted.setdefault(str(instrument), {})[str(element)] = round(
                    float(supports[chosen].sum()), 1
                )
        holes.append(
            {
                "hole_id": hole,
                "collar": {
                    "easting": collar["easting"],
                    "northing": collar["northing"],
                    "elevation_m": collar["elevation_m"],
                    "latitude": collar["latitude"],
                    "longitude": collar["longitude"],
                    "position_basis": collar["position_basis"],
                    "elevation_basis": collar["elevation_basis"],
                    "whole_metre_coordinates": bool(collar["whole_metre_coordinates"]),
                    "sheet_minus_terrain_m": optional_finite(collar["sheet_minus_terrain_m"]),
                },
                "length_m": collar["length_m"],
                "length_basis": collar["length_basis"],
                "drilled_depth_in_collar_sheet_m": optional_finite(collar["drilled_depth_m"]),
                "trace": collar["trace_basis"],
                "geology_intervals": _count(database.geology, hole),
                "geology_log": database.log_sources.get(hole),
                "geotechnical_intervals": _count(database.geotechnical, hole),
                "sampling_intervals": _count(database.sampling, hole),
                "shift_report_intervals": _count(database.shift_reports, hole),
                "pxrf": instruments,
                "converted_metres": converted,
            }
        )
    relation = core.relation
    return {
        "project": project,
        "holes": holes,
        "unlocated_holes": database.unlocated.to_dict("records"),
        "core_pxrf": core.summary(),
        "instrument_relation": (
            json.loads(relation.to_json(orient="records")) if len(relation) else []
        ),
        "duplicates": {
            "copies": len(core.duplicates),
            "copies_differing": (
                int((core.duplicates.elements_differing > 0).sum()) if len(core.duplicates) else 0
            ),
            "copies_relabelled": (
                int((core.duplicates.sample_id != core.duplicates.kept_sample_id).sum())
                if len(core.duplicates)
                else 0
            ),
        },
        "notes": database.notes,
        "rock_classes": None if database.rock_classes is None else database.rock_classes.summary,
        "log_features": {
            "levels": {str(level): name for level, name in sorted(database.log_levels.items())},
            "basis": database.log_levels_basis,
            "assemblages": database.log_assemblage_rules,
            "assemblage_basis": database.log_assemblage_basis,
        }
        if database.log_levels
        else None,
    }


def _count(table: pd.DataFrame, hole: str) -> int:
    return int((table.hole_id == hole).sum()) if len(table) else 0


def log_specification(database, *, scene_elements: list[str]) -> dict[str, Any]:
    """The holes and their logs in the form ``drilling.log-scene`` reads."""

    core = database.core_pxrf
    holes, logs = [], []
    for collar in database.collars.to_dict("records"):
        hole = collar["hole_id"]
        holes.append(
            {
                "id": hole,
                "kind": "current",
                "e": float(collar["easting"]),
                "n": float(collar["northing"]),
                "z": float(collar["elevation_m"]),
                "depth_m": float(collar["length_m"]),
                "position_basis": collar["position_basis"],
                "elevation_basis": collar["elevation_basis"],
                "survey_record": "No downhole survey: the collar's azimuth and dip only.",
                "path_basis": collar["trace_basis"],
                "azimuth_reference": "grid",
                "surveys": [
                    {
                        "depth_m": 0.0,
                        "azimuth_deg": float(collar["azimuth_deg"]) % 360.0,
                        "dip_deg_below_horizontal": float(collar["dip_deg"]),
                    }
                ],
            }
        )
        channels = _geology_channel(database.geology, hole)
        channels += _rock_class_channel(database.rock_classes, hole)
        channels += _composite_channels(
            database.composites,
            core.reference,
            hole,
            scene_elements,
            length_m=float(collar["length_m"]),
        )
        logs.append(
            {
                "hole_id": hole,
                "channels": channels,
                "point_channels": _point_channels(core.readings, hole, scene_elements),
            }
        )
    return {
        "version": 1,
        "coordinate_mode": "projected",
        "epsg": int(database.epsg),
        "holes": holes,
        "logs": logs,
    }


def _geology_channel(geology: pd.DataFrame, hole: str) -> list[dict[str, Any]]:
    if geology.empty:
        return []
    rows = geology[geology.hole_id == hole]
    if rows.empty:
        return []
    return [
        {
            "key": "logged_lithology",
            "label": "Logged lithology (2026 log)",
            "type": "categorical",
            "intervals": [
                {
                    "from_m": float(row["from_m"]),
                    "to_m": float(row["to_m"]),
                    "value": str(row["label"]) if str(row["label"]).strip() else "unrecorded",
                    "source": str(row["source_file"]),
                    "notes": str(row["text"]),
                }
                for row in rows.assign(label=rows.get("label", rows.text)).to_dict("records")
                if float(row["to_m"]) > float(row["from_m"])
            ],
        }
    ]


def _rock_class_channel(rock, hole: str) -> list[dict[str, Any]]:
    if rock is None:
        return []
    rows = rock.composites[rock.composites.hole_id == hole]
    if rows.empty:
        return []
    classes = list(rock.summary["classes"])
    intervals = []
    for row in rows.to_dict("records"):
        chances = ", ".join(f"{name} {row[f'p_{name}']:.2f}" for name in classes)
        test = (
            "held out: learnt from the other logged holes only"
            if row["held_out"]
            else "learnt from every logged hole"
        )
        intervals.append(
            {
                "from_m": float(row["from_m"]),
                "to_m": float(row["to_m"]),
                "value": str(row["rock_class"]),
                "source": "core pXRF chemistry",
                "notes": f"probability {chances}; {test} ({row['learnt_from']}); "
                f"logged {row['logged_code'] or 'not logged'}",
            }
        )
    return [
        {
            "key": "pxrf_rock_class",
            "label": "Rock class read from core pXRF chemistry (not a log)",
            "type": "categorical",
            "intervals": intervals,
        }
    ]


def _composite_channels(
    composites, reference, hole: str, elements, *, length_m: float
) -> list[dict[str, Any]]:
    """Each element's reference-scale composites as an interval channel.

    The last composite of a hole is a fixed-length bin that can reach past the bottom of the
    hole, so it is drawn only down to the hole's length. A composite whose every reading was
    below detection is drawn as below detection, not as zero.
    """

    if reference is None:
        return []
    table = composites.get(f"{reference} scale", pd.DataFrame())
    if table.empty:
        return []
    rows = table[table.hole_id == hole]
    channels = []
    for element in elements:
        block = rows[(rows.element == element) & (rows.from_m < length_m)]
        if block.empty:
            continue
        intervals = []
        for row in block.to_dict("records"):
            below = float(row["censored"]) >= 1.0
            intervals.append(
                {
                    "from_m": float(row["from_m"]),
                    "to_m": min(float(row["to_m"]), length_m),
                    "value": None if below else float(row["value_ppm"]),
                    "qualifier": "<LOD" if below else "",
                    "method": f"core pXRF composite on the {reference} scale",
                    "notes": (
                        f"read over {row['value_coverage']:.0%} of the composite; "
                        f"{row['censored']:.0%} below detection; "
                        f"{row['converted_share']:.0%} converted from another instrument"
                    ),
                }
            )
        channels.append(
            {
                "key": f"pxrf_reference_{_slug(element)}",
                "label": f"{element}, core pXRF on the {reference} scale (composites)",
                "unit": "ppm",
                "type": "numeric",
                "intervals": intervals,
            }
        )
    return channels


def _point_channels(readings: pd.DataFrame, hole: str, elements) -> list[dict[str, Any]]:
    rows = readings[(readings.hole_id == hole) & readings.element.isin(elements)]
    channels = []
    for (instrument, element), block in rows.groupby(["instrument", "element"], sort=True):
        points = []
        for row in block.to_dict("records"):
            censored = bool(row["censored"])
            points.append(
                {
                    "depth_m": float(row["depth_m"]),
                    "value": None if censored else float(row["value_ppm"]),
                    "raw_value": str(row["raw_value"]),
                    "qualifier": "<LOD" if censored else "",
                    "reported_error": optional_finite(row["error_ppm"]),
                    "lod": optional_finite(row["detection_limit_ppm"]) if censored else None,
                    "error_unit": "ppm",
                    "lod_unit": "ppm",
                    "reported_unit": str(row["reported_unit"]),
                    "sample_id": str(row["sample_id"]),
                    "source": str(row["source_file"]),
                    "source_locator": f"{row['source_sheet']} row {row['source_record']}",
                    "method": str(row["mode"]),
                    "depth_basis": "depth written at the end of the sample id",
                }
            )
        channels.append(
            {
                "key": f"pxrf_{_slug(str(instrument))}_{_slug(str(element))}",
                "label": f"{element}, {instrument} core pXRF (as read)",
                "unit": "ppm",
                "unit_basis": "the instrument's own unit, converted to ppm",
                "instrument": instrument,
                "points": points,
            }
        )
    return channels
