"""Folded layered units: the measured bedding and the mapped bedding form lines as orientations.

Bedding folded about one axis is cylindrical: every bedding plane contains the fold axis, so its
pole lies on the great circle normal to the axis (the pi-girdle; Ramsay 1967, Folding and
Fracturing of Rocks, McGraw-Hill). The axis is the eigenvector of the smallest eigenvalue of
the poles' orientation tensor (Woodcock 1977), fitted to the bedding attitudes the structure
declaration measured inside the model block, with its uncertainty from resampling the poles. The
block is the fold's domain: bedding elsewhere in the licence may belong to other folds or none,
and a girdle drawn through the poles of separate areas can be the spread between differently
oriented beds rather than one fold (Ramsay and Huber 1987, The Techniques of Modern Structural
Geology, volume 2). The axis is refused where the geology package would call it undetermined
(``orientation_statistics.fold_axis_doubt``): the poles cluster more than they girdle, or the
axis's cone is wider than 45 degrees.

A form line is the trace of one bed on the ground, so the chord between two of its points
lies in that bed. Beside the fold axis, which also lies in it, the chord fixes the bed's plane,
unless the two run within ``parallel_tolerance_deg`` of each other. Where a layered unit (a
volcanic or sedimentary unit, never an intrusion, whose contacts are not bedding) has a contact
orientation that no measured attitude replaced, the folded bedding replaces its assumed dip:
the Fisher mean of the bedding attitudes and form-line planes within ``radius_m``, else the
plane holding the fold axis and the contact's own trend there, the contact taken conformable
to the bedding. The side is the assumed one: up, the unit above its base. In each jointly
sampled scenario the axis is one of the resampled axes, so the form-line and contact planes
carry the axis's uncertainty; measured attitudes are data and stay as measured.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.geology import orientation_statistics as stats

__all__ = ["FOLD_BASES", "FoldModel", "FoldSettings", "form_line_planes", "plane_with_axis"]

FORM_LINE = "form line"
FOLD_AXIS = "fold axis"
FORM_LINE_COLUMNS = (
    "label", "easting", "northing", "chord_east", "chord_north", "chord_up",
    "dip_direction_deg", "dip_deg", "reason",
)  # fmt: skip
#: How far along a layered unit's contact its neighbouring points set its trend: three 50 m
#: model cells, a judgement wide enough to hold two or three mapped points either side.
TREND_RADIUS_M = 150.0


@dataclass(frozen=True)
class FoldSettings:
    """How the folded bedding is read; every default's basis is in :data:`FOLD_BASES`."""

    bedding_types: tuple[str, ...] = ("bedding",)
    form_lines: tuple[str, ...] | None = None
    axis: tuple[float, float] | None = None
    bootstrap_samples: int = 1000
    confidence: float = 0.95
    bootstrap_seed: int = 0
    axis_minimum: int = 5
    axis_cone_limit_deg: float = stats.AXIS_CONE_LIMIT_DEG
    radius_m: float = 250.0
    parallel_tolerance_deg: float = 20.0
    form_line_minimum_m: float = 30.0
    basis: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        if self.radius_m <= 0 or self.form_line_minimum_m <= 0:
            raise ValueError("geology.folds radius and form-line length must be positive")
        if not 0.0 < self.parallel_tolerance_deg < 90.0:
            raise ValueError("geology.folds.parallel_tolerance_deg must lie within (0, 90)")
        if not 0.0 < self.confidence < 1.0 or self.bootstrap_samples < 1:
            raise ValueError("the fold axis needs resamples and a confidence within (0, 1)")
        if self.axis_minimum < 3 or not 0.0 < self.axis_cone_limit_deg <= 90.0:
            raise ValueError("the fold axis needs three poles or more and a cone within (0, 90]")

    @classmethod
    def from_spec(cls, spec: dict[str, Any]) -> FoldSettings:
        values = dict(spec)
        for key in ("bedding_types", "form_lines"):
            if values.get(key) is not None:
                values[key] = tuple(str(v) for v in values[key])
        if values.get("axis") is not None:
            values["axis"] = tuple(float(v) for v in values["axis"])
        return cls(**values)

    def record(self) -> dict[str, Any]:
        return {**dataclasses.asdict(self), "bases": dict(FOLD_BASES)}


FOLD_BASES = {
    "bedding_types": "The measured types read as bedding; foliation is left out because it "
    "need not be parallel to bedding.",
    "form_lines": "The declaration's trace layers whose lines are bedding form lines; left out, "
    "every trace typed bedding.",
    "axis": "Left out, the axis is fitted to the poles of the measured bedding attitudes inside "
    "the model block, the fold's domain (the pi-axis; Ramsay 1967, Woodcock 1977; Ramsay and "
    "Huber 1987); declared, it is (trend, plunge) in degrees.",
    "bootstrap_samples": "1,000 resamplings of the poles for the axis's uncertainty, as the "
    "geology package fits it (structural_analysis.AnalysisSettings).",
    "confidence": "The cone holding 95 % of the resampled axes, as the geology package.",
    "bootstrap_seed": "Seed 0, as the geology package, so both report one axis.",
    "axis_minimum": "Five poles, as the geology package fits a fold axis "
    "(structural_analysis.AnalysisSettings.fold_axis_minimum).",
    "axis_cone_limit_deg": "As the geology package (orientation_statistics.AXIS_CONE_LIMIT_DEG): "
    "a cone wider than 45 degrees holds axes at right angles to each other.",
    "radius_m": "As measured_orientation_radius_m (250 m): bedding farther than that from a "
    "contact does not set it.",
    "parallel_tolerance_deg": "Judgement: a chord within 20 degrees of the axis fixes the plane "
    "about it poorly (a 20-degree error in the chord turns the plane by up to about 60 "
    "degrees), so it gives no plane.",
    "form_line_minimum_m": "Judgement: over a shorter chord the 30 m terrain grid's elevations "
    "do not fix its plunge.",
}


def _unit(vector) -> np.ndarray:
    v = np.asarray(vector, dtype=float)
    return v / np.linalg.norm(v)


def plane_with_axis(chord, axis, tolerance_deg: float) -> np.ndarray | None:
    """The upward unit normal of the plane holding ``chord`` and ``axis`` (east, north, up),
    or None where they run within ``tolerance_deg`` of each other."""

    chord, axis = _unit(chord), _unit(axis)
    if abs(float(chord @ axis)) > math.cos(math.radians(tolerance_deg)):
        return None
    normal = _unit(np.cross(chord, axis))
    return normal if normal[2] >= 0 else -normal


def form_line_planes(lines, axis, terrain_of, settings: FoldSettings) -> pd.DataFrame:
    """Each form line's bedding plane: its chord from end to end on the ground beside the axis.

    ``lines`` are ``(label, LineString)``; the plane is placed at the line's middle. Lines too
    short, or running too near the axis, are kept with the reason they give no plane.
    """

    rows = []
    for label, line in lines:
        coords = np.asarray(line.coords, dtype=float)[[0, -1], :2]
        ground = np.asarray(terrain_of(coords[:, 0], coords[:, 1]), dtype=float)
        middle = line.interpolate(0.5, normalized=True)
        chord = np.r_[coords[1] - coords[0], ground[1] - ground[0]]
        row = {
            "label": label,
            "easting": float(middle.x),
            "northing": float(middle.y),
            "chord_east": float(chord[0]),
            "chord_north": float(chord[1]),
            "chord_up": float(chord[2]),
        }
        if not np.isfinite(ground).all() or np.linalg.norm(chord) < settings.form_line_minimum_m:
            rows.append({**row, "reason": "shorter than the form-line minimum or off the terrain"})
            continue
        normal = plane_with_axis(chord, axis, settings.parallel_tolerance_deg)
        if normal is None:
            rows.append({**row, "reason": "runs within the parallel tolerance of the fold axis"})
            continue
        direction, dip = stats.plane_from_pole(normal)
        rows.append({**row, "dip_direction_deg": direction, "dip_deg": dip, "reason": ""})
    return pd.DataFrame(rows, columns=list(FORM_LINE_COLUMNS))


def resampled_axes(poles, *, samples: int, seed: int) -> np.ndarray:
    """The pi-axes of ``samples`` resamplings of ``poles`` with replacement, as unit vectors."""

    v = np.asarray(poles, dtype=float).reshape(-1, 3)
    rng = np.random.default_rng(seed)
    out = np.empty((samples, 3))
    for k in range(samples):
        _, columns = stats.orientation_tensor(v[rng.integers(0, len(v), len(v))])
        axis = columns[:, 2]
        out[k] = axis if axis[2] <= 0 else -axis
    return out


@dataclass
class FoldModel:
    """The fold axis, the bedding orientations (measured and form-line) and their checks."""

    settings: FoldSettings
    axis: np.ndarray
    axis_record: dict[str, Any]
    bedding: pd.DataFrame
    form_lines: pd.DataFrame
    terrain_of: Any
    draws: np.ndarray = field(default_factory=lambda: np.zeros((0, 3)))
    index: dict[str, int] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @classmethod
    def read(cls, declaration: Path, settings: FoldSettings, *, epsg, extent, measured, terrain_of):
        """The fold of ``declaration`` within ``extent`` (xmin, ymin, xmax, ymax); ``measured``
        is every attitude the declaration measured."""

        from shapely.geometry import box

        from mining_pipeline.core.geology import structures

        declaration = Path(declaration)
        bedding_all = (
            measured[measured["type"].astype(str).isin(settings.bedding_types)]
            if measured is not None and len(measured)
            else pd.DataFrame(columns=["easting", "northing", "dip_direction_deg", "dip_deg"])
        )
        inside = bedding_all[
            bedding_all["easting"].between(extent[0], extent[2])
            & bedding_all["northing"].between(extent[1], extent[3])
        ]
        poles = stats.pole_vectors(inside["dip_direction_deg"], inside["dip_deg"])
        if settings.axis is not None:
            axis = stats.line_vectors(*settings.axis)[0]
            record = {
                "source": "declared",
                "trend_deg": settings.axis[0],
                "plunge_deg": settings.axis[1],
            }
            draws = np.zeros((0, 3))
        else:
            if len(poles) < settings.axis_minimum:
                raise ValueError(
                    f"geology.folds: {len(poles)} measured bedding attitudes inside the model "
                    f"block, fewer than the {settings.axis_minimum} a fold axis is fitted to; "
                    "declare geology.folds.axis or leave the folds out"
                )
            fitted = stats.fold_axis(
                poles,
                samples=settings.bootstrap_samples,
                confidence=settings.confidence,
                seed=settings.bootstrap_seed,
            )
            doubt = stats.fold_axis_doubt(fitted, cone_limit_deg=settings.axis_cone_limit_deg)
            if doubt:
                raise ValueError(
                    f"geology.folds: the axis of the {len(poles)} bedding poles inside the model "
                    f"block is undetermined: {doubt}; declare geology.folds.axis or leave the "
                    "folds out"
                )
            axis = stats.line_vectors(fitted.trend, fitted.plunge)[0]
            record = {
                "source": "fitted to the poles of the measured bedding attitudes inside the "
                "model block",
                "trend_deg": round(fitted.trend, 2),
                "plunge_deg": round(fitted.plunge, 2),
                "cone_deg": round(fitted.cone, 2),
                "trend_range_deg": [round(v, 2) for v in fitted.trend_range],
                "plunge_range_deg": [round(v, 2) for v in fitted.plunge_range],
                "poles": fitted.count,
                "woodcock_k": round(fitted.shape_k, 3),
            }
            draws = resampled_axes(
                poles, samples=settings.bootstrap_samples, seed=settings.bootstrap_seed
            )
        window = box(*extent)
        traces = structures.read_traces(structures.load(declaration), declaration.parent, epsg)
        lines = traces.frame[traces.frame["type"].astype(str) == "bedding"]
        if settings.form_lines is not None:
            lines = lines[lines["source_title"].isin(settings.form_lines)]
        clipped = [
            (f"{row.source_title}#{row.source_row}", row.geometry.intersection(window))
            for row in lines.itertuples(index=False)
        ]
        clipped = [
            (label, part)
            for label, geometry in clipped
            for part in getattr(geometry, "geoms", [geometry])
            if part.geom_type == "LineString" and part.length > 0
        ]
        planes = form_line_planes(clipped, axis, terrain_of, settings)
        model = cls(settings, axis, record, inside.copy(), planes, terrain_of, draws)
        model.axis_record = {**record, **model.consistency()}
        return model

    # ------------------------------------------------------------------ checks

    def consistency(self) -> dict[str, Any]:
        """How well the axis fits the bedding inside the model block: each measured attitude's
        pole should lie at 90 degrees to it, and each form-line plane should match the measured
        bedding within the radius of it."""

        out: dict[str, Any] = {}
        if len(self.bedding):
            poles = stats.pole_vectors(self.bedding["dip_direction_deg"], self.bedding["dip_deg"])
            off = 90.0 - np.degrees(np.arccos(np.clip(np.abs(poles @ self.axis), 0.0, 1.0)))
            out["measured_in_block"] = int(len(poles))
            out["pole_off_girdle_deg"] = {
                str(i): round(float(v), 2)
                for i, v in zip(self.bedding["measurement_id"], off, strict=True)
            }
            out["pole_off_girdle_median_deg"] = round(float(np.median(off)), 2)
            if len(poles) >= 3:
                _, columns = stats.orientation_tensor(poles)
                local = columns[:, 2]
                out["block_axis"] = dict(
                    zip(
                        ("trend_deg", "plunge_deg"),
                        (round(v, 2) for v in stats.line_from_vector(local)),
                        strict=True,
                    )
                )
                out["block_axis_to_axis_deg"] = round(
                    math.degrees(math.acos(min(1.0, abs(float(local @ self.axis))))), 2
                )
        usable = self.form_lines[self.form_lines["reason"] == ""]
        out["form_lines"] = int(len(self.form_lines))
        out["form_line_planes"] = int(len(usable))
        angles = []
        measured_xy = self.bedding[["easting", "northing"]].to_numpy(float).reshape(-1, 2)
        for row in usable.to_dict("records"):
            near = self.bedding[
                np.hypot(
                    measured_xy[:, 0] - float(row["easting"]),
                    measured_xy[:, 1] - float(row["northing"]),
                )
                <= self.settings.radius_m
            ]
            if not len(near):
                continue
            plane = stats.pole_vectors([row["dip_direction_deg"]], [row["dip_deg"]])[0]
            poles = stats.pole_vectors(near["dip_direction_deg"], near["dip_deg"])
            angles.extend(np.degrees(np.arccos(np.clip(np.abs(poles @ plane), 0.0, 1.0))))
        out["form_line_vs_measured_pairs"] = len(angles)
        out["form_line_vs_measured_median_deg"] = (
            round(float(np.median(angles)), 2) if angles else None
        )
        return out

    # ------------------------------------------------------------------ orientations

    def axis_of(self, scenario) -> np.ndarray:
        if scenario is None or not len(self.draws) or scenario.id not in self.index:
            return self.axis
        return self.draws[self.index[scenario.id] % len(self.draws)]

    def attach(self, scenarios) -> None:
        """Number the jointly sampled scenarios, each taking a resampled axis in turn."""

        self.index = {s.id: n for n, s in enumerate(s for s in scenarios if s.parameters)}

    def orientations(self, scenario) -> pd.DataFrame:
        """The bedding orientations of one model: the measured attitudes inside the block and
        the form-line planes about that model's axis."""

        axis = self.axis_of(scenario)
        lines = self.form_lines if axis is self.axis else self._planes_about(axis)
        measured = self.bedding.assign(kind="measured", label=self.bedding["measurement_id"])
        drawn = lines[lines["reason"] == ""].assign(kind=FORM_LINE)
        columns = ["label", "kind", "easting", "northing", "dip_direction_deg", "dip_deg"]
        return pd.concat([measured[columns], drawn[columns]], ignore_index=True)

    def _planes_about(self, axis) -> pd.DataFrame:
        """The form lines' planes about another axis, from the same chords."""

        frame = self.form_lines.copy()
        for index, row in frame.iterrows():
            if row["reason"] and "parallel" not in str(row["reason"]):
                continue
            chord = row[["chord_east", "chord_north", "chord_up"]].to_numpy(float)
            normal = plane_with_axis(chord, axis, self.settings.parallel_tolerance_deg)
            if normal is None:
                frame.loc[index, ["dip_direction_deg", "dip_deg"]] = (np.nan, np.nan)
                frame.loc[index, "reason"] = "runs within the parallel tolerance of the fold axis"
                continue
            direction, dip = stats.plane_from_pole(normal)
            frame.loc[index, ["dip_direction_deg", "dip_deg", "reason"]] = (direction, dip, "")
        return frame

    def orient(self, units, contacts, orientations, scenario):
        """``orientations`` with each layered unit's assumed contact orientation set to the
        folded bedding (the module's rule), recorded as ``measured``, ``form line`` or
        ``fold axis``."""

        if not len(orientations):
            return orientations
        by_code = {unit.code: unit for unit in units}
        axis = self.axis_of(scenario)
        bedding = self.orientations(scenario)
        xy = bedding[["easting", "northing"]].to_numpy(float)
        out = orientations.copy()
        kinds = out["orientation_kind"].astype(str).to_numpy()
        for position, (index, row) in enumerate(out.iterrows()):
            unit = by_code.get(row["unit"])
            if unit is None or unit.kind in ("intrusive", "cover") or kinds[position] != "assumed":
                continue
            near = np.hypot(xy[:, 0] - row["easting"], xy[:, 1] - row["northing"]) <= (
                self.settings.radius_m
            )
            if near.any():
                chosen = bedding[near]
                mean = stats.fisher_mean(
                    stats.pole_vectors(chosen["dip_direction_deg"], chosen["dip_deg"])
                )
                normal = stats.line_vectors(mean.trend, mean.plunge)[0]
                kind = "measured" if set(chosen["kind"]) == {"measured"} else FORM_LINE
                what = f"mean of {len(chosen)} bedding attitude(s) and form-line plane(s) within {self.settings.radius_m:g} m ({', '.join(chosen['label'].astype(str))})"
            else:
                trend = _contact_trend(contacts, row)
                normal = (
                    None
                    if trend is None
                    else plane_with_axis(trend, axis, self.settings.parallel_tolerance_deg)
                )
                if normal is None:
                    continue
                kind = FOLD_AXIS
                what = "the plane holding the fold axis and the contact's trend"
            normal = normal if normal[2] >= 0 else -normal
            direction, dip = stats.plane_from_pole(normal)
            out.loc[index, ["pole_x", "pole_y", "pole_z"]] = normal
            out.loc[index, ["dip_deg", "dip_azimuth_deg"]] = (dip, direction)
            out.loc[index, "basis"] = (
                f"folded bedding: {what}, {dip:.0f} deg dip towards {direction:03.0f}"
            )
            out.loc[index, ["source", "orientation_kind"]] = (kind, kind)
        return out

    # ------------------------------------------------------------------ records

    def identity(self) -> dict[str, Any]:
        material = {
            "settings": {
                k: v for k, v in dataclasses.asdict(self.settings).items() if k != "basis"
            },
            "axis": [round(float(v), 9) for v in self.axis],
            "bedding": self.bedding[
                ["measurement_id", "easting", "northing", "dip_direction_deg", "dip_deg"]
            ].to_csv(index=False),
            "form_lines": self.form_lines.to_csv(index=False),
        }
        text = json.dumps(material, sort_keys=True, default=str)
        return {"sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}

    def record(self, scenario_fields: dict[str, str] | None = None) -> dict[str, Any]:
        fields = scenario_fields or {}
        axes = []
        for scenario_id, number in self.index.items():
            if scenario_id in fields and len(self.draws):
                trend, plunge = stats.line_from_vector(self.draws[number % len(self.draws)])
                axes.append(
                    {
                        "field": fields[scenario_id],
                        "trend_deg": round(trend, 2),
                        "plunge_deg": round(plunge, 2),
                    }
                )
        return {
            "settings": self.settings.record(),
            "axis": self.axis_record,
            "scenario_axes": axes,
            "scenario_axis_basis": "each jointly sampled model takes one resampled pi-axis of "
            "the measured bedding poles inside the block in turn; measured attitudes stay as "
            "measured",
            "bedding_in_block": int(len(self.bedding)),
            "form_lines": self.form_lines.to_dict("records"),
        }


def _contact_trend(contacts, row) -> np.ndarray | None:
    """The 3-D trend of a unit's mapped contact around an orientation point, from its
    neighbouring contact points; None where too few lie near it."""

    if contacts is None or not len(contacts):
        return None
    own = contacts[contacts["unit"] == row["unit"]]
    if "source" in own.columns:
        own = own[own["source"] == "geology map"]
    distance = np.hypot(own["easting"] - row["easting"], own["northing"] - row["northing"])
    near = own[distance <= TREND_RADIUS_M]
    if len(near) < 2:
        return None
    points = near[["easting", "northing", "elevation_m"]].to_numpy(float)
    _u, _s, vt = np.linalg.svd(points - points.mean(axis=0), full_matrices=False)
    return vt[0]
