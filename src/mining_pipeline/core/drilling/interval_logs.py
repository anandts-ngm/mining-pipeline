"""Depth logs for rendering: exact intervals, separate channels and explicit gaps."""

import hashlib
import math
import re
from collections import defaultdict
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from mining_pipeline.core.drilling.trajectories import minimum_curvature


class LogInterval(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    from_m: float = Field(ge=0)
    to_m: float = Field(gt=0)
    value: float | str | None
    sample_id: str = ""
    source: str = ""
    method: str = ""
    qualifier: str = ""
    notes: str = ""
    photo: str = ""

    @model_validator(mode="after")
    def bounds(self):
        if self.to_m <= self.from_m:
            raise ValueError("interval end must follow its start")
        return self


class LogChannel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1)
    label: str = Field(min_length=1)
    unit: str = ""
    type: Literal["numeric", "categorical"] = "numeric"
    intervals: list[LogInterval]

    @model_validator(mode="after")
    def values(self):
        for row in self.intervals:
            if row.value is None or row.qualifier:
                continue
            if self.type == "numeric" and not isinstance(row.value, int | float):
                raise ValueError("numeric logs require numeric values or a qualifier")
            if self.type == "categorical" and not isinstance(row.value, str):
                raise ValueError("categorical logs require text labels")
        return self


class LogPoint(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    depth_m: float | None = Field(ge=0)
    value: float | str | None
    raw_value: str = ""
    qualifier: str = ""
    reported_error: float | str | None = None
    lod: float | str | None = None
    error_unit: str = ""
    lod_unit: str = ""
    reported_unit: str = ""
    sample_id: str = ""
    source: str = ""
    source_sha256: str = Field(default="", pattern=r"^(?:[a-fA-F0-9]{64})?$")
    source_locator: str = ""
    method: str = ""
    notes: str = ""
    photo: str = ""
    depth_basis: str = ""

    @field_validator("depth_m", "value", "reported_error", "lod", mode="before")
    @classmethod
    def quantities(cls, value):
        if isinstance(value, bool):
            raise ValueError("boolean is not a measured depth or quantity")
        return value


class PointChannel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1)
    label: str = Field(min_length=1)
    unit: str = ""
    unit_basis: str = ""
    type: Literal["numeric", "categorical"] = "numeric"
    instrument: str = ""
    points: list[LogPoint]

    @model_validator(mode="after")
    def values(self):
        for row in self.points:
            if row.value is None or row.qualifier:
                continue
            if self.type == "numeric" and not _finite(row.value):
                raise ValueError("numeric point logs require numeric values or a qualifier")
            if self.type == "categorical" and not isinstance(row.value, str):
                raise ValueError("categorical point logs require text labels")
        return self


class TrackReading(BaseModel):
    """One instrument's composite over a track interval, as that instrument read it."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    instrument: str = Field(min_length=1)
    value_ppm: float
    censored_share: float = Field(ge=0, le=1)
    censored_bound_ppm: float | None = None
    coverage: float = Field(ge=0, le=1)
    converted: bool
    reason: str = ""


class TrackInterval(BaseModel):
    """One composite of an element track (``products.drill_pxrf_tracks``).

    ``value``: on the reference scale, in the class ``class_index`` of the element's fixed scale.
    ``below_detection``: on the reference scale, but readings below detection leave its class
    open. ``not_converted``: only instruments whose conversion was refused read it; their
    ``readings`` are kept as read, and it has neither a value on the scale nor a class.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    from_m: float = Field(ge=0)
    to_m: float = Field(gt=0)
    status: Literal["value", "below_detection", "not_converted"]
    value_ppm: float | None
    class_index: int | None = Field(default=None, ge=0)
    instrument: str = Field(min_length=1)
    converted_from: list[str] = Field(default_factory=list)
    converted_share: float = Field(ge=0, le=1)
    coverage: float = Field(ge=0, le=1)
    censored_share: float = Field(ge=0, le=1)
    censored_bound_ppm: float | None = None
    readings: list[TrackReading] = Field(default_factory=list)

    @model_validator(mode="after")
    def scale(self):
        if self.to_m <= self.from_m:
            raise ValueError("interval end must follow its start")
        if (self.status == "value") != (self.class_index is not None):
            raise ValueError("an interval has a class exactly where its value is on the scale")
        if self.status == "not_converted":
            if self.value_ppm is not None or not self.readings:
                raise ValueError("an interval off the scale keeps only its instruments' readings")
            if any(reading.converted for reading in self.readings):
                raise ValueError("a converted reading is on the reference scale")
        elif self.value_ppm is None:
            raise ValueError("an interval on the reference scale needs its value")
        return self


class ElementTrack(BaseModel):
    """One element's core pXRF down one hole on its fixed scale."""

    model_config = ConfigDict(extra="forbid")

    element: str = Field(min_length=1)
    unit: Literal["ppm"]
    reference: str = Field(min_length=1)
    intervals: list[TrackInterval]


def _finite(value):
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _identity(field, label, unit):
    return f"{field}:{hashlib.sha256((label + '|' + unit).encode()).hexdigest()[:12]}"


def historical_logs(history):
    """Adapt the existing register without converting units or compositing assays."""
    logs = []
    for channel in history.get("assay_channels", []):
        field, label, unit = (channel[k] for k in ("field", "label", "unit"))
        intervals = []
        for row in history.get("samples", []):
            if field not in row:
                continue
            if field == "w_pct":
                oxide = bool(
                    re.search(
                        r"\bWO[3₃]\b",
                        str(row.get("column_order", "")) + " " + str(row.get("ocr_raw", "")),
                        re.I,
                    )
                )
                if oxide != label.startswith("WO3"):
                    continue
            intervals.append(
                {
                    "from_m": row.get("from_m"),
                    "to_m": row.get("to_m"),
                    "value": row[field],
                    "sample_id": str(row.get("sample_id", "")),
                    "source": str(
                        row.get("source_file")
                        or history.get("register", {}).get("register_source")
                        or "Historical sample register"
                    ),
                    "method": str(row.get("method", "")),
                    "notes": str(row.get("qa_note", "")),
                    "qualifier": str(row.get(field + "_qualifier", ""))
                    or (
                        str(row[field + "_raw"])
                        if str(row.get(field + "_raw", "")).startswith(("<", ">"))
                        else ""
                    ),
                }
            )
        logs.append(
            {
                "key": _identity(field, label, unit),
                "label": label,
                "unit": unit,
                "type": "numeric",
                "intervals": intervals,
            }
        )
    geology = [
        {
            "from_m": r.get("from_m"),
            "to_m": r.get("to_m"),
            "value": str(r["description"]),
            "source": "Historical geological log",
            "notes": str(r.get("qa_note", "")),
        }
        for r in history.get("lithology", [])
        if r.get("description")
    ]
    if geology:
        logs.append(
            {
                "key": "historical_geology",
                "label": "Geological log — recorded descriptions",
                "unit": "",
                "type": "categorical",
                "intervals": geology,
            }
        )
    return logs


def hole_positions(hole, depths):
    """Use supplied surveys, or the scene's existing explicitly labelled straight path."""
    collar = [hole.get(k) for k in ("e", "n", "z")]
    depth = hole.get("depth_m")
    if not all(_finite(v) for v in collar) or not _finite(depth) or depth <= 0:
        return None
    if hole.get("surveys"):
        if hole.get("azimuth_reference") != "grid":
            raise ValueError(
                "survey azimuths must be converted to scene grid north before rendering"
            )
        return minimum_curvature(collar, hole["surveys"], depths).tolist()
    if not hole.get("path_basis"):
        return None
    toe = [hole.get(key) for key in ("e1", "n1", "z1")]
    if not all(_finite(v) for v in toe):
        return None
    return [[a + (b - a) * d / depth for a, b in zip(collar, toe, strict=True)] for d in depths]


def _build_point_tracks(hole, hole_index, channels, issues):
    tracks = []
    for raw in hole.get("point_logs", []):
        declaration = PointChannel.model_validate(raw | {"points": []})
        metadata = declaration.model_dump(exclude={"points"}) | {"support": "point"}
        key = declaration.key
        if key in channels and channels[key] != metadata:
            raise ValueError(f"incompatible log definitions: {key}")
        channels[key] = metadata
        grouped = defaultdict(list)
        for index, raw_row in enumerate(raw["points"]):
            try:
                row = LogPoint.model_validate(raw_row)
                PointChannel.model_validate(declaration.model_dump() | {"points": [row]})
            except ValueError as error:
                issues.append(
                    {
                        "hole_id": hole["id"],
                        "channel": key,
                        "reason": "invalid_point",
                        "record": raw_row,
                        "detail": str(error),
                    }
                )
                continue
            if (
                row.depth_m is not None
                and _finite(hole.get("depth_m"))
                and row.depth_m > hole["depth_m"]
            ):
                issues.append(
                    {
                        "hole_id": hole["id"],
                        "channel": key,
                        "reason": "outside_recorded_depth",
                        "record": raw_row,
                    }
                )
                continue
            group = row.depth_m if row.depth_m is not None else ("unknown", index)
            grouped[group].append(row.model_dump())
        points = []
        for rows in grouped.values():
            depth = rows[0]["depth_m"]
            positions = hole_positions(hole, [depth]) if depth is not None else None
            if positions is None:
                issues.append(
                    {
                        "hole_id": hole["id"],
                        "channel": key,
                        "reason": "unknown_point_depth" if depth is None else "unlocated_point",
                        "depth_m": depth,
                        "records": rows,
                    }
                )
            value = rows[0]["value"]
            status = (
                "repeat"
                if len(rows) > 1
                else "qualified"
                if rows[0]["qualifier"]
                else "missing"
                if value is None or value == ""
                else "value"
            )
            points.append(
                {
                    "depth_m": depth,
                    "point": positions[0] if positions is not None else None,
                    "status": status,
                    "value": value if status == "value" else None,
                    "records": rows,
                }
            )
        if points:
            tracks.append({"hole_index": hole_index, "channel": key, "points": points})
    return tracks


def _span_depths(hole, start, end):
    """The depths a span is drawn through: its ends, and on a surveyed hole every 2 m and every
    survey station between, so the drawn span follows the hole's curve."""

    if not hole.get("surveys"):
        return [start, end]
    count = max(1, math.ceil((end - start) / 2))
    return sorted(
        {start + (end - start) * i / count for i in range(count + 1)}
        | {r["depth_m"] for r in hole["surveys"] if start < r["depth_m"] < end}
    )


def _build_element_tracks(hole, hole_index, issues):
    """The hole's core pXRF element tracks, each interval placed on the hole's display path."""

    tracks = []
    for raw in hole.get("element_tracks", []):
        track = ElementTrack.model_validate(raw)
        spans = []
        for interval in track.intervals:
            if not _finite(hole.get("depth_m")) or interval.to_m > hole["depth_m"]:
                issues.append(
                    {
                        "hole_id": hole["id"],
                        "channel": f"pxrf_track_{track.element}",
                        "reason": "outside_recorded_depth",
                        "record": interval.model_dump(),
                    }
                )
                continue
            points = hole_positions(hole, _span_depths(hole, interval.from_m, interval.to_m))
            if points is None:
                issues.append(
                    {
                        "hole_id": hole["id"],
                        "channel": f"pxrf_track_{track.element}",
                        "reason": "unlocated_interval",
                        "from_m": interval.from_m,
                        "to_m": interval.to_m,
                    }
                )
                continue
            spans.append(interval.model_dump() | {"points": points})
        if spans:
            tracks.append(
                {
                    "hole_index": hole_index,
                    "element": track.element,
                    "unit": track.unit,
                    "reference": track.reference,
                    "spans": spans,
                }
            )
    return tracks


def build_scene_logs(scene):
    channels, tracks, point_tracks, issues, paths = {}, [], [], [], {}
    element_tracks = []
    for hi, hole in enumerate(scene.get("drillholes", [])):
        if hole.get("surveys") and _finite(hole.get("depth_m")) and hole["depth_m"] > 0:
            count = max(1, math.ceil(hole["depth_m"] / 2))
            paths[str(hi)] = hole_positions(
                hole, [hole["depth_m"] * i / count for i in range(count + 1)]
            )
        raw_logs = historical_logs(hole.get("historical") or {}) + hole.get("logs", [])
        grouped = defaultdict(list)
        for raw in raw_logs:
            metadata = {k: raw[k] for k in ("key", "label", "unit", "type")}
            key = metadata["key"]
            if key in channels and channels[key] != metadata:
                raise ValueError(f"incompatible log definitions: {key}")
            channels[key] = metadata
            for raw_row in raw["intervals"]:
                try:
                    row = LogInterval.model_validate(raw_row)
                    LogChannel.model_validate(metadata | {"intervals": [row]})
                except ValueError as error:
                    issues.append(
                        {
                            "hole_id": hole["id"],
                            "channel": key,
                            "reason": "invalid_interval",
                            "record": raw_row,
                            "detail": str(error),
                        }
                    )
                    continue
                if not _finite(hole.get("depth_m")) or row.to_m > hole["depth_m"]:
                    issues.append(
                        {
                            "hole_id": hole["id"],
                            "channel": key,
                            "reason": "outside_recorded_depth",
                            "record": raw_row,
                        }
                    )
                    continue
                grouped[key].append(row.model_dump())
        for key, records in grouped.items():
            # Splitting at every original boundary preserves gaps and flags overlapping
            # evidence rather than letting draw order choose a preferred assay.
            bounds = sorted({r[k] for r in records for k in ("from_m", "to_m")})
            spans = []
            for start, end in zip(bounds[:-1], bounds[1:], strict=True):
                rows = [r for r in records if r["from_m"] < end and r["to_m"] > start]
                if not rows:
                    continue
                values = {(r["value"], r["qualifier"]) for r in rows}
                ambiguous = len(values) != 1
                qualified = any(r["qualifier"] for r in rows)
                value = rows[0]["value"]
                points = hole_positions(hole, _span_depths(hole, start, end))
                if points is None:
                    issues.append(
                        {
                            "hole_id": hole["id"],
                            "channel": key,
                            "reason": "unlocated_interval",
                            "from_m": start,
                            "to_m": end,
                        }
                    )
                    continue
                status = (
                    "conflict"
                    if ambiguous
                    else "qualified"
                    if qualified
                    else "missing"
                    if value is None or value == ""
                    else "value"
                )
                spans.append(
                    {
                        "from_m": start,
                        "to_m": end,
                        "points": points,
                        "status": status,
                        "value": value if status == "value" else None,
                        "records": rows,
                    }
                )
            if spans:
                tracks.append({"hole_index": hi, "channel": key, "spans": spans})
        point_tracks.extend(_build_point_tracks(hole, hi, channels, issues))
        element_tracks.extend(_build_element_tracks(hole, hi, issues))
    for key, channel in channels.items():
        values = [
            s["value"]
            for t in tracks
            if t["channel"] == key
            for s in t["spans"]
            if s["status"] == "value"
        ]
        values.extend(
            row["value"]
            for track in point_tracks
            if track["channel"] == key
            for point in track["points"]
            for row in point["records"]
            if not row["qualifier"] and row["value"] is not None and row["value"] != ""
        )
        if channel["type"] == "numeric":
            channel["minimum"] = min(values) if values else None
            channel["maximum"] = max(values) if values else None
        else:
            channel["categories"] = sorted(set(values))
    return {
        "version": 1,
        "channels": list(channels.values()),
        "tracks": tracks,
        "point_tracks": point_tracks,
        "element_tracks": element_tracks,
        # The fixed element scales the tracks are classed on, as the view recorded them.
        "element_scales": scene.get("element_scales"),
        "issues": issues,
        "paths": paths,
    }
