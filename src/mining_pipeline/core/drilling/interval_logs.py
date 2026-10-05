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
    toe = [hole.get("e1", collar[0]), hole.get("n1", collar[1]), hole.get("z1", collar[2] - depth)]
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


def build_scene_logs(scene):
    channels, tracks, point_tracks, issues, paths = {}, [], [], [], {}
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
                depths = [start, end]
                if hole.get("surveys"):
                    count = max(1, math.ceil((end - start) / 2))
                    depths = sorted(
                        {start + (end - start) * i / count for i in range(count + 1)}
                        | {r["depth_m"] for r in hole["surveys"] if start < r["depth_m"] < end}
                    )
                points = hole_positions(hole, depths)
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
        "issues": issues,
        "paths": paths,
    }
