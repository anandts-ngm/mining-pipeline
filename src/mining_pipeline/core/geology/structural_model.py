"""The structure a geological model is built with: its faults and its folded layered units.

``geological_model.build_geological_model`` takes a :class:`ModelStructure` (or none, and is then
built as before) and asks it, at four points, for what the structure changes:

- which scenarios carry which fault attitudes (:meth:`ModelStructure.scenarios`): jointly
  sampled scenarios each draw every unmeasured fault's dip, side and extent from a generator of
  their own, so the other assumptions draw exactly as they would without faults; one-at-a-time
  sampling adds two scenarios, every unmeasured fault at the low end of its dip range on one
  side of its trace and then on the other;
- the faults GemPy solves with in each model (:meth:`ModelStructure.faults`);
- the orientations, where the structure replaces an assumed one (:meth:`ModelStructure.orient`):
  a contact running along a fault trace takes the fault's plane, and a layered unit's contact
  takes the folded bedding (``fold_model``);
- the base model's fault surfaces, written as PLY like the unit surfaces, and the record of
  every structural input, measured or assumed, with its scenario range (:meth:`write`,
  :meth:`record`).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.geology import fault_model as fm
from mining_pipeline.core.geology.gempy_solve import FaultSurface

__all__ = ["FAULT_SOURCE", "ModelStructure", "fault_surface_records"]

#: The ``source`` and ``orientation_kind`` of a contact orientation taken from a fault.
FAULT_SOURCE = "fault"
#: The scenarios one-at-a-time sampling adds: every unmeasured fault dipping to one side.
SIDES = (("faults dip right", 90.0), ("faults dip left", -90.0))
#: Salt of the fault draws' generator, so they never share a stream with the other draws.
FAULT_STREAM = 7301


@dataclass
class ModelStructure:
    """Faults (and, with ``folds``, the folded bedding) of one geological model and its
    scenarios. ``seed`` is the model's scenario seed."""

    faults: tuple[fm.Fault, ...]
    fault_settings: fm.FaultSettings
    terrain_of: Callable
    seed: int
    folds: Any = None
    notes: list[str] = field(default_factory=list)
    base: list[fm.FaultAttitude] = field(default_factory=list)
    drawn: dict[str, list[fm.FaultAttitude]] = field(default_factory=dict)
    #: The units each fault offsets in the base model (``gempy_solve.offset_units``).
    base_offsets: dict[str, list[str]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.base:
            self.base, _ = fm.fault_attitudes(
                self.faults, self.fault_settings, count=0, seed=self.seed
            )

    # ------------------------------------------------------------------ scenarios

    def scenarios(self, scenarios: Sequence, settings) -> tuple:
        """The model's scenarios (``settings`` its ``ModelSettings``), the faults' attitudes each
        takes attached by id."""

        from mining_pipeline.core.geology.geological_model import Scenario

        scenarios = tuple(scenarios)
        if self.folds is not None:
            self.folds.attach(scenarios)
        if not self.faults:
            return scenarios
        if settings.scenario_sampling == "joint":
            _, drawn = fm.fault_attitudes(
                self.faults,
                self.fault_settings,
                count=len(scenarios),
                seed=int(np.random.default_rng((self.seed, FAULT_STREAM)).integers(2**31 - 1)),
            )
            self.drawn = {s.id: attitudes for s, attitudes in zip(scenarios, drawn, strict=True)}
            return scenarios
        low = self.fault_settings.dip_range_deg[0]
        extra = []
        for name, side in SIDES:
            self.drawn[name] = [
                attitude
                if attitude.kind == fm.MEASURED
                else dataclasses.replace(
                    attitude,
                    dip_deg=low,
                    dip_direction_deg=(fault.strike_deg + side) % 360.0,
                )
                for fault, attitude in zip(self.faults, self.base, strict=True)
            ]
            extra.append(
                Scenario(
                    name,
                    f"every unmeasured fault dips {low:g} deg to the "
                    f"{'right' if side > 0 else 'left'} of its trace, not vertical",
                    settings,
                )
            )
        return (*scenarios, *extra)

    def attitudes(self, scenario) -> list[fm.FaultAttitude]:
        if scenario is None:
            return self.base
        return self.drawn.get(scenario.id, self.base)

    def fault_inputs(self, scenario) -> tuple[FaultSurface, ...]:
        return tuple(
            fm.fault_surface(fault, attitude, self.fault_settings, self.terrain_of)
            for fault, attitude in zip(self.faults, self.attitudes(scenario), strict=True)
        )

    # ------------------------------------------------------------------ orientations

    def on_faults(self, frame) -> np.ndarray:
        """Which rows of ``frame`` (easting, northing) lie within the fault settings'
        ``contact_distance_m`` of a fault trace."""

        import shapely

        reach = self.fault_settings.contact_distance_m
        if not self.faults or not len(frame) or reach <= 0:
            return np.zeros(len(frame), dtype=bool)
        traces = shapely.union_all([fault.line for fault in self.faults])
        points = shapely.points(frame["easting"].to_numpy(float), frame["northing"].to_numpy(float))
        return np.asarray(shapely.distance(points, traces) <= reach)

    def contacts(self, contacts):
        """The mapped contact points GemPy takes: those on a fault trace are left out, because
        there the unit boundary is the fault, whose jump the units' points on either side set;
        a point on the fault itself would ask the field for one value on both sides of it."""

        from mining_pipeline.core.geology.geological_model import LOGGED_CONTACT_SOURCE

        logged = (
            contacts["source"].eq(LOGGED_CONTACT_SOURCE).to_numpy()
            if "source" in contacts.columns
            else np.zeros(len(contacts), dtype=bool)
        )
        return contacts[_keep_each_unit(contacts, logged | ~self.on_faults(contacts), 2)]

    def orient(self, units, contacts, orientations, scenario):
        """``orientations`` without the assumed ones on a fault trace (as :meth:`contacts`), with
        the folded bedding on the layered units' contacts where folds are modelled."""

        out = orientations
        if self.faults and len(out):
            kinds = (
                out["orientation_kind"].astype(str).to_numpy()
                if "orientation_kind" in out
                else np.full(len(out), "assumed")
            )
            out = out[_keep_each_unit(out, (kinds == "measured") | ~self.on_faults(out), 1)]
        if self.folds is not None:
            out = self.folds.orient(units, contacts, out, scenario)
        return out

    # ------------------------------------------------------------------ outputs

    def write(self, fields, extent, resolution, ground, output_dir: Path, prefix: str):
        """The base model's fault surfaces, one PLY each: GemPy's fault field contoured at the
        value it takes on the trace, kept below ground and inside the fault's ellipse."""

        output_dir = Path(output_dir)
        for stale in output_dir.glob(f"{prefix}_Phase11_Geological_Model_Fault_*_v01.ply"):
            stale.unlink()
        written: list[tuple[str, Path]] = []
        if not self.faults or "fault_fields" not in fields:
            return written
        self.base_offsets = dict(fields.get("fault_offsets", {}))
        for number, surface in enumerate(self.fault_inputs(None)):
            mesh = _fault_mesh(fields, number, surface, extent, resolution, ground)
            if mesh is None:
                continue
            target = output_dir / f"{prefix}_Phase11_Geological_Model_Fault_{surface.key}_v01.ply"
            mesh.save(target)
            written.append((surface.key, target))
        return written

    def identity(self) -> dict[str, Any]:
        """What the model's structure depends on, for deciding whether a saved model is current."""

        material = {
            "faults": [
                [fault.fault_id, fault.line.wkt, fault.measured, list(fault.measurement_ids)]
                for fault in self.faults
            ],
            "fault_settings": {
                key: value
                for key, value in dataclasses.asdict(self.fault_settings).items()
                if key != "basis"
            },
            "folds": None if self.folds is None else self.folds.identity(),
            "seed": self.seed,
        }
        text = json.dumps(material, sort_keys=True, default=str)
        return {"sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}

    def record(self, scenario_fields: dict[str, str] | None = None) -> dict[str, Any]:
        """Every structural input of the model, measured or assumed, with its scenario range."""

        fields = scenario_fields or {}
        draws = [
            {
                "field": "unit_index",
                "scenario": "base",
                **dataclasses.asdict(attitude),
            }
            for attitude in self.base
        ]
        for scenario_id, attitudes in self.drawn.items():
            if scenario_id not in fields:
                continue
            draws += [
                {"field": fields[scenario_id], "scenario": scenario_id, **dataclasses.asdict(a)}
                for a in attitudes
            ]
        faults = []
        for fault, attitude in zip(self.faults, self.base, strict=True):
            centre, half = fault.extent_along_strike()
            mine = [d for d in draws if d["fault_id"] == fault.fault_id and d["scenario"] != "base"]
            faults.append(
                {
                    "fault_id": fault.fault_id,
                    "kind": attitude.kind,
                    "length_m": round(fault.length_m, 1),
                    "strike_deg": round(fault.strike_deg, 2),
                    "centre": [round(float(v), 2) for v in centre],
                    "half_extent_m": round(half, 1),
                    "pieces": list(fault.pieces),
                    "measurements": list(fault.measurement_ids),
                    "offsets_in_base_model": self.base_offsets.get(fault.fault_id, []),
                    "base_dip_deg": attitude.dip_deg,
                    "base_dip_direction_deg": round(attitude.dip_direction_deg, 2),
                    "scenario_dip_range_deg": _range([d["dip_deg"] for d in mine]),
                    "scenario_aspect_ratio_range": _range([d["aspect_ratio"] for d in mine]),
                    "scenarios_dipping_right": sum(
                        1
                        for d in mine
                        if _right_of(float(d["dip_direction_deg"]), fault.strike_deg)
                    ),
                    "trace_wkt": fault.line.wkt,
                }
            )
        return {
            "identity": self.identity(),
            "faults": {
                "settings": self.fault_settings.record(),
                "count": len(self.faults),
                "measured": sum(1 for a in self.base if a.kind == fm.MEASURED),
                "assumed": sum(1 for a in self.base if a.kind == fm.ASSUMED),
                "items": faults,
                "draws": draws,
                "offset": "not prescribed: GemPy enters each fault's block as a drift in the "
                "cokriging of every unit it offsets and solves the jump from the units' contacts "
                "on both sides (de la Varga, Schaaf and Wellmann 2019, GMD 12, 1-32; GemPy "
                "2026.0.3); a fault offsets the units with contact points on both sides of it "
                "inside its ellipse, unless an earlier fault splits them alike, and no other fault",
                "base": "unmeasured faults vertical, the side being unknown; measured faults at "
                "their measured attitude in every model",
            },
            "folds": None if self.folds is None else self.folds.record(fields),
            "notes": list(self.notes),
        }


def _keep_each_unit(frame, keep: np.ndarray, minimum: int) -> np.ndarray:
    """``keep``, except that a unit left with fewer than ``minimum`` rows keeps all of its own:
    GemPy needs two points and one orientation per surface, and a unit whose every mapped
    contact runs along a fault would otherwise lose its surface."""

    keep = np.asarray(keep, dtype=bool).copy()
    if not len(frame):
        return keep
    units = frame["unit"].to_numpy()
    for unit in np.unique(units):
        mine = units == unit
        if keep[mine].sum() < minimum:
            keep[mine] = True
    return keep


def _right_of(dip_direction: float, strike: float) -> bool:
    """Whether a plane dipping towards ``dip_direction`` dips to the right of ``strike``."""

    return abs((dip_direction - strike - 90.0 + 180.0) % 360.0 - 180.0) < 90.0


def _range(values) -> list[float] | None:
    return [float(min(values)), float(max(values))] if values else None


def _fault_mesh(fields, number: int, surface: FaultSurface, extent, resolution, ground):
    """The fault's surface from its GemPy field, or None where it has none below ground."""

    import pyvista as pv
    from gempy_engine.modules.faults.finite_faults import FiniteFault
    from scipy.interpolate import RegularGridInterpolator

    nx, ny, nz = resolution
    cell = (extent[1] - extent[0]) / nx
    grid = np.full((nz, ny, nx), np.nan)
    grid[fields["iz"], fields["iy"], fields["ix"]] = fields["fault_fields"][number]
    # The field's value on the trace, read between cell centres so the surface passes through
    # the trace rather than through the centres of the cells the trace crosses.
    centres = [
        extent[2 * axis] + (np.arange(n) + 0.5) * cell for axis, n in enumerate((nx, ny, nz))
    ]
    trace = np.asarray(surface.orientation_points, dtype=float)
    inside = np.column_stack(
        [np.clip(trace[:, axis], centres[axis][0], centres[axis][-1]) for axis in (2, 1, 0)]
    )
    value = float(
        np.nanmedian(RegularGridInterpolator((centres[2], centres[1], centres[0]), grid)(inside))
    )
    if not math.isfinite(value) or not np.isfinite(grid).all():
        return None
    image = pv.ImageData(
        dimensions=(nx, ny, nz),
        spacing=(cell, cell, cell),
        origin=(extent[0] + cell / 2, extent[2] + cell / 2, extent[4] + cell / 2),
    )
    image.point_data["fault"] = grid.ravel(order="C")
    try:
        mesh = image.contour(isosurfaces=[value], scalars="fault").triangulate()
    except Exception:  # noqa: BLE001 - a field that never crosses the value has no surface
        return None
    if mesh.n_points == 0:
        return None
    points = np.asarray(mesh.points, dtype=float)
    ix = np.clip(((points[:, 0] - extent[0]) // cell).astype(int), 0, nx - 1)
    iy = np.clip(((points[:, 1] - extent[2]) // cell).astype(int), 0, ny - 1)
    ellipse = FiniteFault(
        center=surface.centre,
        strike_radius=surface.strike_radius_m,
        dip_radius=surface.dip_radius_m,
    )
    inside = ellipse.calculate_slip(points, surface.normal) > 0
    keep = inside & (points[:, 2] <= np.asarray(ground)[iy, ix])
    if not keep.any():
        return None
    mesh, _ = mesh.remove_points(~keep)
    return mesh if mesh.n_points else None


def fault_surface_records(directory: Path, manifest: dict[str, Any]) -> list[dict[str, Any]]:
    """The model's fault surfaces as the 3-D view's geology surfaces take them: a name, a colour,
    the vertices and triangles, hidden when the page opens."""

    from mining_pipeline.core.spatial.model_surfaces import read_surface

    records = []
    for item in manifest.get("fault_surfaces", []):
        path = Path(directory) / str(item["file"])
        if not path.is_file():
            continue
        points, faces = read_surface(path)
        records.append(
            {
                "node_id": f"geology:fault:{item['fault']}",
                "name": f"Modelled fault {item['fault']}",
                "colour": [0.32, 0.46, 0.51],
                "visible_default": False,
                "vertices": points,
                "faces": faces,
            }
        )
    return records


def model_structure(spec, *, measured, resolve, epsg: int, terrain, extent, settings):
    """The structure a drill specification's ``geology`` block declares, or None.

    ``faults`` (``fault_model.FaultSettings``) and ``folds`` (``fold_model.FoldSettings``) both
    read the declaration ``geology.structures`` names; ``measured`` is what it measured
    (``drill_ensemble.measured_structures``). Both are read over ``extent`` (xmin, ymin, xmax,
    ymax) and the model's margin around it. Neither declared, the model is built as before.
    """

    faults_spec, folds_spec = spec.get("faults"), spec.get("folds")
    if not faults_spec and not folds_spec:
        return None
    if not spec.get("structures"):
        raise ValueError(
            "geology.faults and geology.folds read the structure declaration "
            "geology.structures names; declare it"
        )
    declaration = resolve(spec["structures"])
    margin = settings.margin_m
    window = (extent[0] - margin, extent[1] - margin, extent[2] + margin, extent[3] + margin)
    fault_settings = fm.FaultSettings.from_spec(faults_spec or {})
    faults, notes = [], []
    if faults_spec:
        faults, notes = fm.read_faults(
            declaration, epsg=epsg, extent=window, measured=measured, settings=fault_settings
        )
    folds = None
    if folds_spec:
        from mining_pipeline.core.geology.fold_model import FoldModel, FoldSettings

        folds = FoldModel.read(
            declaration,
            FoldSettings.from_spec(folds_spec),
            epsg=epsg,
            extent=window,
            measured=measured,
            terrain_of=terrain,
        )
        notes += folds.notes
    return ModelStructure(
        tuple(faults),
        fault_settings,
        terrain,
        int(settings.scenario_seed),
        folds=folds,
        notes=notes,
    )


def structure_unchanged(manifest: dict[str, Any], structure) -> bool:
    """Whether a saved model was built with this structure; one built without any is current
    while none is declared."""

    recorded = manifest.get("structure")
    if structure is None:
        return recorded is None
    return recorded is not None and recorded.get("identity") == structure.identity()


def structure_summary(manifest: dict[str, Any]) -> dict[str, Any] | None:
    """The model's structure in brief for the geology summary: how many faults were modelled,
    measured and assumed, and the fold axis; None for a model built without structure."""

    recorded = manifest.get("structure")
    if recorded is None:
        return None
    faults = recorded.get("faults") or {}
    folds = recorded.get("folds") or {}
    return {
        "faults_modelled": faults.get("count", 0),
        "faults_measured": faults.get("measured", 0),
        "faults_assumed": faults.get("assumed", 0),
        "fault_surfaces": [item["file"] for item in manifest.get("fault_surfaces", [])],
        "fold_axis": folds.get("axis"),
        "notes": recorded.get("notes", []),
    }


#: The columns of :func:`fault_draws`, so a model without faults writes them too.
FAULT_DRAW_COLUMNS = (
    "field", "scenario", "fault_id", "kind", "dip_deg", "dip_direction_deg", "aspect_ratio",
    "strike_deg", "length_m", "centre_easting", "centre_northing", "half_extent_m",
    "strike_radius_m", "dip_radius_m", "trace_wkt",
)  # fmt: skip


def fault_draws(manifest: dict[str, Any]):
    """One row per model and fault: the attitude and extent each took, with the fault's trace
    and the radii of the ellipse its offset is confined to."""

    import pandas as pd

    faults = (manifest.get("structure") or {}).get("faults") or {}
    items = {item["fault_id"]: item for item in faults.get("items", [])}
    tip = float((faults.get("settings") or {}).get("tip_extension", 1.0))
    rows = []
    for draw in faults.get("draws", []):
        item = items[draw["fault_id"]]
        strike_radius = float(item["half_extent_m"]) * tip
        rows.append(
            {
                **{key: draw[key] for key in FAULT_DRAW_COLUMNS[:7]},
                "strike_deg": item["strike_deg"],
                "length_m": item["length_m"],
                "centre_easting": item["centre"][0],
                "centre_northing": item["centre"][1],
                "half_extent_m": item["half_extent_m"],
                "strike_radius_m": round(strike_radius, 2),
                "dip_radius_m": round(strike_radius / float(draw["aspect_ratio"]), 2),
                "trace_wkt": item["trace_wkt"],
            }
        )
    return pd.DataFrame(rows, columns=list(FAULT_DRAW_COLUMNS))
