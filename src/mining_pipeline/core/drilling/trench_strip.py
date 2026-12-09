"""What a proposed trench crosses, sample by sample along its chainage, read for the trench
package's strip log, plan and sampling sheet (``products.trench_strip_log``,
``products.trench_field_pages``).

Nothing is recalculated. A trench is read on the drill calculation's own sampling of it: the
searched line cut into equal samples of about ``step_m`` (``trench_design._Scorer``), of which
the dug stretch runs from the first sample dug to the last, so each sample's grid column, the
ground it lies in and its channel samples fall where the run counted them. Along it, each value
a cell's own:

- the grounds' columns, from the layer the run stored with its trenches
  (``06_designs/Trench_Layer.npz``: its target volumes, near misses and deposit bodies), and the
  shared surface anomalies found again from that layer as the run found them
  (``trench_grounds.shared_grounds``), each checked against the run's own count of its columns;
- the calculation's persistence and mean belief in each column a trench reads (the layer's);
- the IP chargeability of the model cells within the trench's reach, read as the drill package
  quotes a hole's: from the 2.5-D section of a line whose lateral support reaches the point
  inside its electrode spread, else from a joint 3-D model beside a line whose chargeability it
  fitted (``package_volumes.joint_trace``), else none;
- the magnetic susceptibility of the cells holding the middle of the reach, inside the models'
  depth of investigation (``package_models.sample_magnetics``);
- the soil stations the run used within :data:`SOIL_BUFFER_M` of the trench, at their chainage;
- the geological map as the calculation reads it (``drill_ensemble.map_frame``), each unit in
  the class the calculation gives it (``Geology_Summary.json`` ``unit_classes``, else the
  specification's class rules);
- the mapped veins, faults and dykes of ``geology.structures`` it crosses.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
from shapely.geometry import LineString, Point, box

if TYPE_CHECKING:
    from mining_pipeline.core.drilling.package_scene import PackageScene

__all__ = [
    "CHAINAGE_STEP_M",
    "CROSSED_TYPES",
    "SOIL_BUFFER_M",
    "GroundColumns",
    "StripLog",
    "chainage_points",
    "declared_traces",
    "look_for",
    "read_grounds",
    "read_strip_logs",
    "surface_geology",
]

#: How far either side of a trench a soil station is read onto its strip log. Half the 50 m
#: station spacing of the licences' soil grids, so a line of stations along the trench is read
#: and the next line beside it is not (judgement).
SOIL_BUFFER_M = 25.0
#: The chainage the plan ticks and the sampling sheet gives coordinates at.
CHAINAGE_STEP_M = 25.0
#: The mapped trace types a trench's strip log marks where it crosses them: the structures a
#: channel sample can expose. Contacts show in the geology track, and bedding form lines are
#: drawn interpretations of bedding, not features on the ground.
CROSSED_TYPES = ("vein", "fault", "dyke")
#: How many deposit models the sampling sheet names for a deposit-body trench: the body's
#: leading model and the next ones its run ranks above the rest.
LOOK_FOR_MODELS = 3


def _number(value) -> float:
    try:
        number = float(value)
    except TypeError, ValueError:
        return math.nan
    return number if math.isfinite(number) else math.nan


# ---- the grounds a trench crosses -------------------------------------------------------------
@dataclass
class GroundColumns:
    """The layer the run's trenches were designed on and every ground's columns in it, ungrown
    (``columns``) and grown as the trench search counts a ground (``grown``, by the run's
    ``region_dilation_cells``), with the run's record of each ground (``records``); ``layer`` is
    None for a run that stored none."""

    layer: Any = None
    columns: dict[str, np.ndarray] = field(default_factory=dict)
    grown: dict[str, np.ndarray] = field(default_factory=dict)
    kinds: dict[str, str] = field(default_factory=dict)
    records: dict[str, dict[str, Any]] = field(default_factory=dict)
    dilation: int = 1
    notes: list[str] = field(default_factory=list)

    def positions(self, e, n) -> np.ndarray:
        """The layer's column at each plan point, -1 where it has none (``_Scorer._positions``)."""

        e, n = np.atleast_1d(np.asarray(e, float)), np.atleast_1d(np.asarray(n, float))
        if self.layer is None:
            return np.full(e.shape, -1)
        layer = self.layer
        nx, ny = layer.plan_shape
        i = np.floor((e - layer.origin[0]) / layer.cell).astype(int)
        j = np.floor((n - layer.origin[1]) / layer.cell).astype(int)
        on = (i >= 0) & (i < nx) & (j >= 0) & (j < ny)
        lookup = layer.lookup()
        return np.where(on, lookup[np.where(on, i * ny + j, 0)], -1)

    def squares(self, positions) -> list[Any]:
        """The plan squares of the layer's columns at ``positions``."""

        if self.layer is None or not len(positions):
            return []
        xs, ys = self.layer.centres()
        half = self.layer.cell / 2.0
        return [
            box(xs[p] - half, ys[p] - half, xs[p] + half, ys[p] + half)
            for p in np.asarray(positions, int)
        ]


def declared_traces(S: PackageScene):
    """The mapped traces the specification's ``geology.structures`` declares, every type, as
    the calculation reads them (``structures.read_traces``), or None where it declares none;
    the declaration and its files are added to the package's inputs."""

    declaration = (S.spec.get("geology") or {}).get("structures")
    if not declaration:
        return None
    from mining_pipeline.core.geology import structures

    path = S.resolve(declaration)
    spec = structures.load(path)
    S.inputs.append(("structure declaration (geology.structures)", path, True))
    S.inputs += [
        (f"mapped traces: {item.title}", file, True)
        for item in spec.traces
        for file in structures._files(item, path.parent)
    ]
    return structures.read_traces(spec, path.parent, int(S.epsg)).frame


def read_grounds(S: PackageScene, traces=None) -> GroundColumns:
    """Every ground the run's trench search was aimed at, with its columns in the layer it
    stored (``06_designs/Trench_Layer.npz``); the shared surface anomalies, which the layer
    does not store, found again from it by the run's own rule and settings with the
    specification's mapped ``traces``. A ground whose columns do not number what the run
    recorded (``footprint_columns``) is left out with a note."""

    from mining_pipeline.core.drilling.trench_grounds import (
        DEPOSIT_BODY_GROUND,
        grown_columns,
        load_trench_inputs,
        shared_grounds,
    )
    from mining_pipeline.core.drilling.trench_settings import TrenchSearch

    records = {str(r.get("region_id")): r for r in S.trench_record.get("regions") or []}
    found = GroundColumns(records=records)
    path = S.design_root / "06_designs" / "Trench_Layer.npz"
    if not path.is_file():
        found.notes.append(
            "The run stored no trench layer (06_designs/Trench_Layer.npz): its trenches' "
            "grounds, persistence and belief are read from its target model instead."
        )
        return found
    S.inputs.append(("designs: Trench_Layer.npz", path, True))
    layer, grounds, _channel = load_trench_inputs(path)
    found.layer = layer
    declared = TrenchSearch.declared((S.spec.get("designs") or {}).get("trenches"))
    settings = S.trench_record.get("settings") or {}
    taken = np.concatenate(
        [g.columns for g in grounds if g.kind != DEPOSIT_BODY_GROUND] + [np.zeros(0, np.int64)]
    )
    shared, _record = shared_grounds(
        layer,
        settings.get("shared_evidence", declared.shared_evidence),
        minimum=int(settings.get("shared_minimum", declared.shared_minimum)),
        maximum=int(settings.get("shared_grounds", declared.shared_grounds)),
        traces=traces,
        taken=taken,
    )
    found.dilation = int(S.trench_record.get("region_dilation_cells", 1))
    for ground in [*grounds, *shared]:
        recorded = _number(records.get(ground.ground_id, {}).get("footprint_columns"))
        if math.isfinite(recorded) and int(recorded) != len(ground.columns):
            found.notes.append(
                f"{ground.ground_id}: {len(ground.columns)} columns read again from the stored "
                f"layer, {int(recorded)} recorded by the run, so its columns are not drawn."
            )
            continue
        found.columns[ground.ground_id] = np.asarray(ground.columns, int)
        found.grown[ground.ground_id] = grown_columns(layer, ground.columns, found.dilation)
        found.kinds[ground.ground_id] = ground.kind
    return found


# ---- the geological map -----------------------------------------------------------------------
def surface_geology(S: PackageScene, frame: tuple[float, float, float, float]):
    """The geological map as the calculation reads it over ``frame`` (west, south, east, north):
    each unit's ``code``, ``description`` and ``rock_class``, the class the calculation gives the
    unit (``Geology_Summary.json`` ``unit_classes``), else the class the specification's rules
    give its code, else none. None where the specification declares no map; the map files are
    added to the package's inputs, each read from a private copy."""

    geology = S.spec.get("geology") or {}
    if not geology.get("map"):
        return None
    from mining_pipeline.core.drilling.hole_evidence import class_rules
    from mining_pipeline.core.drilling.logged_holes import classify_map_code
    from mining_pipeline.core.geology.drill_ensemble import map_frame, map_sources

    def resolve(value) -> Path:
        path = S.resolve(value)
        return S.private_copy(path) if path.suffix.lower() == ".gpkg" else path

    for source in map_sources(geology["map"], required={"path"}):
        S.inputs.append(("geological map (geology.map)", S.resolve(source["path"]), True))
    notes: list[str] = []
    mapped = map_frame(geology["map"], frame, epsg=int(S.epsg), resolve=resolve, notes=notes)
    rules = class_rules(geology.get("classes") or [])

    def rock(code: str) -> str:
        if code in S.unit_classes:
            return str(S.unit_classes[code])
        index = classify_map_code(code, rules)
        return rules[index].name if index >= 0 else ""

    mapped = mapped.rename(columns={"lithology_description": "description"})
    mapped["rock_class"] = [rock(str(code)) for code in mapped["code"]]
    return mapped[["code", "description", "rock_class", "geometry"]].reset_index(drop=True)


# ---- the strip log ----------------------------------------------------------------------------
@dataclass
class StripLog:
    """A programme trench read sample by sample along its chainage from its start (the first
    metre dug): each sample's ``edges`` and centre (``chainage``, ``e``, ``n``), the package's
    ground at each edge (``ground_edges``) and centre (``ground``), the layer column it lies in
    (``positions``), whether it is dug and lies in the ground the trench tests as its search
    counted it (``dug``, ``in_ground``), and each track's values (see the module)."""

    name: str
    ground_id: str
    kind: str
    #: The trench's start (east, north) and its unit direction along the ground.
    start: np.ndarray
    along: np.ndarray
    length: float
    spacing: float
    reach: float
    edges: np.ndarray
    chainage: np.ndarray
    e: np.ndarray
    n: np.ndarray
    ground_edges: np.ndarray
    ground: np.ndarray
    positions: np.ndarray
    dug: np.ndarray
    pieces: list[tuple[float, float, str]]
    pits: list[float]
    in_ground: np.ndarray
    persistence: np.ndarray
    belief: np.ndarray
    bodies: list[dict[str, Any]] = field(default_factory=list)
    ip: np.ndarray = field(default_factory=lambda: np.zeros(0))
    ip_source: np.ndarray = field(default_factory=lambda: np.zeros(0, object))
    ip_unresolved: np.ndarray = field(default_factory=lambda: np.zeros(0, bool))
    #: Each IP model read along the trench, by name: its weakly chargeable and chargeable
    #: thresholds (mV/V).
    ip_thresholds: dict[str, tuple[float, float]] = field(default_factory=dict)
    chi: np.ndarray = field(default_factory=lambda: np.zeros(0))
    soil: pd.DataFrame = field(default_factory=pd.DataFrame)
    geology: list[dict[str, Any]] = field(default_factory=list)
    crossings: list[dict[str, Any]] = field(default_factory=list)
    samples: pd.DataFrame = field(default_factory=pd.DataFrame)
    #: The run's own count of the trench's channel samples (``trench_samples``, ``pit_samples``),
    #: -1 where it recorded none.
    run_samples: tuple[int, int] = (-1, -1)
    #: Whether the ground the trench tests is known along it (the run stored its layer).
    ground_known: bool = True

    def at(self, chainage) -> tuple[np.ndarray, np.ndarray]:
        """Plan coordinates at ``chainage`` along the trench."""

        chainage = np.asarray(chainage, float)
        return (
            self.start[0] + chainage * self.along[0],
            self.start[1] + chainage * self.along[1],
        )

    @property
    def line(self) -> LineString:
        """The trench from its start to its last sample's far edge."""

        end = self.at(float(self.edges[-1]))
        return LineString([tuple(self.start), (float(end[0]), float(end[1]))])

    def runs(self, mask) -> list[tuple[float, float]]:
        """The chainage stretches, edge to edge, of the samples where ``mask`` holds."""

        mask = np.asarray(mask, bool)
        if not mask.any():
            return []
        padded = np.concatenate([[False], mask, [False]]).astype(int)
        cut = np.flatnonzero(np.diff(padded))
        return [
            (float(self.edges[a]), float(self.edges[b]))
            for a, b in zip(cut[::2], cut[1::2], strict=True)
        ]


def _sampling(row: dict[str, Any], step: float) -> tuple[float, int]:
    """The run's sampling of a trench: the spacing of the samples its search scored (the
    searched line, ``line_length_m``, cut into ``ceil(length / step)`` equal samples) and the
    number of them the dug stretch holds."""

    length = _number(row.get("length_m"))
    line = _number(row.get("line_length_m"))
    if not math.isfinite(line):
        line = length
    count = max(1, int(math.ceil(line / step)))
    spacing = line / count
    return spacing, max(1, int(round(length / spacing)))


def _count(value, otherwise: int) -> int:
    number = _number(value)
    return int(number) if math.isfinite(number) else otherwise


def _strip(S: PackageScene, t: dict, grounds: GroundColumns) -> StripLog:
    """A trench's sampling and what the run's own records give along it."""

    from mining_pipeline.core.drilling.trench_grounds import DEPOSIT_BODY_GROUND

    row = t["row"]
    settings = S.trench_record.get("settings") or {}
    step = float(settings.get("step_m", 1.0))
    spacing, count = _sampling(row, step)
    edges = np.arange(count + 1) * spacing
    chainage = (np.arange(count) + 0.5) * spacing
    start = np.array([float(row["start_easting"]), float(row["start_northing"])])
    end = np.array([float(row["end_easting"]), float(row["end_northing"])])
    along = (end - start) / float(np.hypot(*(end - start)))
    e, n = start[0] + chainage * along[0], start[1] + chainage * along[1]
    ground_edges = S.ground(start[0] + edges * along[0], start[1] + edges * along[1])
    ground = S.ground(e, n)
    positions = grounds.positions(e, n)
    pieces = [(float(a), float(b), str(kind)) for a, b, kind in t["pieces"] or []]
    if t["pieces"] is None:
        pieces = [(0.0, float(edges[-1]), "trench")]
    dug = np.zeros(count, bool)
    for a, b, _kind in pieces:
        dug |= (chainage >= a) & (chainage <= b)
    pits = [float(at) for at in t["pits"] or []]
    own = grounds.grown.get(t["region_id"])
    # Where the run stored no layer the ground's columns are not known, and every dug metre is
    # sampled as the ground tested is, the closer spacing.
    in_ground = (
        (positions >= 0) & np.isin(positions, own) if own is not None else np.ones(count, bool)
    )
    layer = grounds.layer
    if layer is not None:
        safe = np.maximum(positions, 0)
        persistence = np.where(positions >= 0, layer.persistence[safe], np.nan)
        belief = np.where(positions >= 0, layer.belief[safe], np.nan)
    else:
        from mining_pipeline.core.drilling.package_scene import grid_fields

        reach = float(row.get("reach_m") or settings.get("reach_m", 3.0))
        fields = grid_fields(S, e, n, ground - reach / 2.0)
        persistence, belief = fields["persistence"], fields["belief"]
    log = StripLog(
        name=t["name"],
        ground_id=t["region_id"],
        kind=t["kind"],
        start=start,
        along=along,
        length=float(row["length_m"]),
        spacing=spacing,
        reach=_number(row.get("reach_m")) if math.isfinite(_number(row.get("reach_m"))) else 3.0,
        edges=edges,
        chainage=chainage,
        e=e,
        n=n,
        ground_edges=ground_edges,
        ground=ground,
        positions=positions,
        dug=dug,
        pieces=pieces,
        pits=pits,
        in_ground=in_ground,
        persistence=persistence,
        belief=belief,
        run_samples=(_count(row.get("trench_samples"), -1), _count(row.get("pit_samples"), -1)),
        ground_known=own is not None,
    )
    for ground_id, columns in grounds.columns.items():
        if grounds.kinds.get(ground_id) != DEPOSIT_BODY_GROUND:
            continue
        record = grounds.records.get(ground_id, {})
        for a, b in log.runs(np.isin(positions, columns) & (positions >= 0)):
            log.bodies.append(
                {
                    "from_m": a,
                    "to_m": b,
                    "ground_id": ground_id,
                    "own": ground_id == t["region_id"],
                    **{
                        key: record.get(f"body_{key}")
                        for key in ("target", "id", "model", "model_label", "bayes_factor", "band")
                    },
                }
            )
    log.samples = channel_samples(log, settings)
    return log


def channel_samples(log: StripLog, settings: dict[str, Any]) -> pd.DataFrame:
    """A trench's channel samples laid out along it, numbered from its start: each dug stretch
    sampled in lengths of ``sample_in_ground_m`` where it lies in the ground it tests (its
    footprint grown as the trench search grows it) and ``sample_background_m`` outside it, each
    run of one kind from its first metre, its last sample shorter where the run does not divide
    evenly, as the trench search counts them; and one sample from each pit."""

    inside = float(settings.get("sample_in_ground_m", 1.0))
    outside = float(settings.get("sample_background_m", 2.0))

    def where(ground: bool) -> str:
        if not log.ground_known:
            return "ground not recorded by the run"
        return "in the ground tested" if ground else "background"

    rows = []
    for a, b in log.runs(log.dug):
        kind = next(
            (piece for start, stop, piece in log.pieces if start - 0.1 <= a and b <= stop + 0.1),
            "trench",
        )
        first = int(np.searchsorted(log.edges, a + 1e-6)) - 1
        last = int(np.searchsorted(log.edges, b - 1e-6))
        k = first
        while k < last:
            ground = bool(log.in_ground[k])
            stop = k
            while stop < last and bool(log.in_ground[stop]) == ground:
                stop += 1
            size = inside if ground else outside
            low, high = float(log.edges[k]), float(log.edges[stop])
            count = max(1, int(math.ceil((high - low) / size - 1e-9)))
            for at in range(count):
                rows.append(
                    {
                        "from_m": low + at * size,
                        "to_m": min(high, low + (at + 1) * size),
                        "dug_as": kind,
                        "ground": where(ground),
                    }
                )
            k = stop
    for at in log.pits:
        sample = min(len(log.chainage) - 1, max(0, int(math.floor(at / log.spacing))))
        rows.append(
            {
                "from_m": float(log.edges[sample]),
                "to_m": float(log.edges[sample + 1]),
                "dug_as": "pit",
                "ground": where(bool(log.in_ground[sample])),
            }
        )
    table = pd.DataFrame(rows, columns=["from_m", "to_m", "dug_as", "ground"])
    table = table.sort_values(["from_m", "dug_as"], kind="stable").reset_index(drop=True)
    table.insert(0, "sample_id", [f"{log.name}-{k + 1:03d}" for k in range(len(table))])
    table["from_m"], table["to_m"] = table["from_m"].round(2), table["to_m"].round(2)
    table["length_m"] = (table["to_m"] - table["from_m"]).round(2)
    middle = (table["from_m"] + table["to_m"]) / 2.0
    e, n = log.at(middle.to_numpy(float))
    table["easting"], table["northing"] = np.round(e, 2), np.round(n, 2)
    return table


def _ip(S: PackageScene, logs: list[StripLog]) -> None:
    """Each log's chargeability: the largest of the model cells within the trench's reach at
    each sample, read where the drill package reads a hole's IP, with the model it is read from.
    A column whose uppermost cell lies below the reach is read in that cell, as the sections
    draw each column's uppermost cell up to the ground. A sample a model reaches whose every
    cell the run sets aside is not resolved."""

    from mining_pipeline.core.drilling.package_models import (
        IPModel,
        ip_columns,
        ip_sample,
        within_spread,
    )
    from mining_pipeline.core.drilling.package_volumes import joint_trace

    if not logs:
        return
    sizes = [len(log.chainage) for log in logs]
    e = np.concatenate([log.e for log in logs])
    n = np.concatenate([log.n for log in logs])
    ground = np.concatenate([log.ground for log in logs])
    # The middle of each metre of the reach.
    reach = np.concatenate([np.full(len(log.chainage), max(log.reach, 1.0)) for log in logs])
    layers = int(math.ceil(float(reach.max())))
    value = np.full(len(e), np.nan)
    source = np.full(len(e), "", object)
    unresolved = np.zeros(len(e), bool)
    thresholds: dict[str, tuple[float, float]] = {}
    pick, station, offset = ip_columns(S.ip_lines, S.lateral, e, n)
    spread = within_spread(S.ip_lines, pick, station)
    reached = np.zeros(len(e), bool)
    for k in range(layers if S.ip_lines else 0):
        used = spread & (reach > k + 0.5)
        read = ip_sample(S.ip_lines, pick, station, offset, ground - (0.5 + k), up_to_ground=True)
        outside, held = (np.nan_to_num(read[name]) > 0.5 for name in IPModel.SET_ASIDE)
        raw = read["chargeability_mv_v"]
        value = np.fmax(value, np.where(used & ~(outside | held), raw, np.nan))
        reached |= used & np.isfinite(raw)
    for k, line in enumerate(S.ip_lines):
        own = spread & (pick == k)
        if own.any():
            source[own] = f"{line.line_id} 2.5-D"
            thresholds[f"{line.line_id} 2.5-D"] = (float(line.weak), float(line.chargeable))
    unresolved |= reached & ~np.isfinite(value)
    if S.joint_models:
        # Within the reach first, then down from it to the model's uppermost cell where the reach
        # holds none.
        depths = [0.5 + k for k in range(layers)] + [layers + 2.5 * k for k in range(1, 21)]
        size = len(e)
        read, found = joint_trace(
            S.joint_models,
            S.lateral,
            np.tile(e, len(depths)),
            np.tile(n, len(depths)),
            np.concatenate([ground - depth for depth in depths]),
        )
        joint = (read["pick"][:size] >= 0) & ~spread
        celled = np.zeros(size, bool)
        for k, depth in enumerate(depths):
            part = slice(k * size, (k + 1) * size)
            here = joint & ((depth < reach) | ~celled)
            raw = read["chargeability_mv_v"][part]
            cell = here & np.isfinite(raw)
            held = cell & read["held"][part]
            value = np.where(cell & ~held, np.fmax(value, raw), value)
            unresolved |= held
            celled |= cell
        for index in sorted(set(read["pick"][:size][joint].tolist())):
            model_index, _line, volume = found[index]
            model = S.joint_models[model_index]
            name = f"joint 3-D {model.run_id}" + (
                f" {volume.scope}" if getattr(volume, "fits", 1) > 1 else ""
            )
            source[joint & (read["pick"][:size] == index)] = name
            weak = _number(getattr(volume, "weak_mv_v", math.nan))
            chargeable = float(volume.chargeable_mv_v)
            thresholds[name] = (weak if math.isfinite(weak) else chargeable / 2, chargeable)
    unresolved &= ~np.isfinite(value)
    start = 0
    for log, size in zip(logs, sizes, strict=True):
        part = slice(start, start + size)
        log.ip, log.ip_source, log.ip_unresolved = value[part], source[part], unresolved[part]
        log.ip_thresholds = {
            name: thresholds[name] for name in dict.fromkeys(source[part].tolist()) if name
        }
        start += size


def _magnetics(S: PackageScene, logs: list[StripLog]) -> None:
    """Each log's susceptibility in the cell holding the middle of the reach at each sample,
    where it lies inside the model's depth of investigation."""

    from mining_pipeline.core.drilling.package_models import sample_magnetics

    if not S.mag_paths or not logs:
        for log in logs:
            log.chi = np.full(len(log.chainage), np.nan)
        return
    requests = {log.name: np.c_[log.e, log.n, log.ground - log.reach / 2.0] for log in logs}
    read = sample_magnetics(S.mag_paths, requests)
    for log in logs:
        found = read[log.name]
        doi = np.nan_to_num(np.asarray(found["doi"], float), nan=9.0)
        log.chi = np.where(doi <= S.mag_doi_level, np.asarray(found["chi"], float), np.nan)


def _soil(S: PackageScene, log: StripLog, buffer_m: float) -> pd.DataFrame:
    """The soil stations the run used within ``buffer_m`` of the trench and along it, each with
    its chainage, distance off the line and value over its element's fence."""

    columns = ["element", "sample_id", "population", "chainage_m", "offset_m", "value_ppm",
               "fence_ppm", "fence_ratio", "infill"]  # fmt: skip
    if S.soil is None or not len(S.soil):
        return pd.DataFrame(columns=columns)
    soil = S.soil[S.soil.element.isin(S.soil_fences)].copy()
    start, along = log.start, log.along
    de, dn = soil.easting.to_numpy(float) - start[0], soil.northing.to_numpy(float) - start[1]
    soil["chainage_m"] = de * along[0] + dn * along[1]
    soil["offset_m"] = de * along[1] - dn * along[0]
    near = (soil.offset_m.abs() <= buffer_m) & soil.chainage_m.between(0.0, float(log.edges[-1]))
    soil = soil[near & soil.value_ppm.notna()].copy()
    soil["fence_ppm"] = soil.element.map(S.soil_fences)
    soil["fence_ratio"] = soil.value_ppm / soil.fence_ppm
    return soil[columns].sort_values(["element", "chainage_m"]).reset_index(drop=True)


def _geology(log: StripLog, mapped) -> list[dict[str, Any]]:
    """The map units the trench crosses, each stretch with its code, class and description."""

    if mapped is None:
        return []
    line = log.line
    stretches = []
    for row in mapped[mapped.intersects(line)].itertuples():
        part = row.geometry.intersection(line)
        for piece in getattr(part, "geoms", [part]):
            if piece.is_empty or piece.length <= 0:
                continue
            a, b = sorted(line.project(Point(xy)) for xy in (piece.coords[0], piece.coords[-1]))
            stretches.append(
                {"from_m": a, "to_m": b, "code": row.code, "rock_class": row.rock_class,
                 "description": row.description}
            )  # fmt: skip
    stretches.sort(key=lambda item: item["from_m"])
    merged: list[dict[str, Any]] = []
    for item in stretches:
        if (
            merged
            and merged[-1]["code"] == item["code"]
            and item["from_m"] - merged[-1]["to_m"] < 0.5
        ):
            merged[-1]["to_m"] = max(merged[-1]["to_m"], item["to_m"])
        else:
            merged.append(dict(item))
    return merged


def _crossings(log: StripLog, traces) -> list[dict[str, Any]]:
    """Where the trench crosses a mapped trace of :data:`CROSSED_TYPES`."""

    if traces is None or not len(traces):
        return []
    line = log.line
    chosen = traces[traces["type"].astype(str).isin(CROSSED_TYPES)]
    found = []
    for row in chosen[chosen.intersects(line)].itertuples():
        hit = row.geometry.intersection(line)
        points = [
            piece.interpolate(0.5, normalized=True) if piece.geom_type == "LineString" else piece
            for piece in getattr(hit, "geoms", [hit])
            if not piece.is_empty
        ]
        for point in points:
            found.append(
                {
                    "at_m": round(float(line.project(point)), 1),
                    "type": str(row.type),
                    "source": str(row.source_title),
                }
            )
    return sorted(found, key=lambda item: item["at_m"])


def read_strip_logs(
    S: PackageScene, grounds: GroundColumns, *, geology=None, traces=None
) -> dict[str, StripLog]:
    """Every programme trench's strip log, by its name; the magnetic and joint IP models are
    read once for them all."""

    logs = [_strip(S, t, grounds) for t in S.trench_designs if t["programme"]]
    _ip(S, logs)
    _magnetics(S, logs)
    for log in logs:
        log.soil = _soil(S, log, SOIL_BUFFER_M)
        log.geology = _geology(log, geology)
        log.crossings = _crossings(log, traces)
    return {log.name: log for log in logs}


def chainage_points(S: PackageScene, log: StripLog, every: float = CHAINAGE_STEP_M) -> pd.DataFrame:
    """The trench's start, a point every ``every`` metres along it and its end: chainage, grid
    coordinates, ground elevation and WGS 84 longitude and latitude."""

    from pyproj import Transformer

    end = float(log.edges[-1])
    chainage = np.unique(np.r_[np.arange(0.0, end, every), end])
    e, n = log.at(chainage)
    lon, lat = Transformer.from_crs(int(S.epsg), 4326, always_xy=True).transform(e, n)
    return pd.DataFrame(
        {
            "trench": log.name,
            "chainage_m": np.round(chainage, 1),
            "easting": np.round(e, 2),
            "northing": np.round(n, 2),
            "rl_m": np.round(S.ground(e, n), 1),
            "longitude": np.round(np.asarray(lon, float), 7),
            "latitude": np.round(np.asarray(lat, float), 7),
        }
    )


# ---- what to look for ------------------------------------------------------------------------
def look_for(S: PackageScene, t: dict) -> list[dict[str, Any]]:
    """What a trench's logging should look for. For a deposit-body trench, its body's leading
    deposit model and the next ones its run ranks (up to :data:`LOOK_FOR_MODELS`, barren ground
    left out), each with the minerals that carry its pathfinder elements
    (``design_records.sulphides``, the drill package's own), the alteration groups and the
    elements and setting the deposit catalogue (``config/methodology/deposit_models.json``)
    gives it. For another trench, the minerals carrying the elements the run reads. Empty where
    the package holds neither."""

    from mining_pipeline.core.drilling.design_records import sulphides

    if t["kind"] != "deposit body":
        minerals = sulphides(S.elements)
        return (
            [{"model": "", "label": "", "minerals": minerals, "alteration": [], "elements": "",
              "setting": "", "rank": None, "bayes_factor": math.nan}]
            if minerals
            else []
        )  # fmt: skip
    from mining_pipeline.core.interpretation.deposit_models import load_catalogue
    from mining_pipeline.core.methodology import methodology_resource_path

    path = methodology_resource_path("deposit_models.json")
    catalogue, library = load_catalogue(path)
    S.inputs.append(("deposit catalogue", path, True))
    target = str(t["row"].get("body_target"))
    ranked = (getattr(S, "deposit_rankings", None) or {}).get(target)
    if ranked is None:
        ranked = [
            {"model": t["row"].get("body_model"), "label": t["row"].get("body_model_label"),
             "barren": False, "bayes_factor_vs_barren": _number(t["row"].get("body_bayes_factor")),
             "rank": None}
        ]  # fmt: skip
    found = []
    for item in [m for m in ranked if not m.get("barren")][:LOOK_FOR_MODELS]:
        model = catalogue.models.get(str(item["model"]))
        if model is None:
            continue
        found.append(
            {
                "model": str(item["model"]),
                "label": model.label,
                "rank": item.get("rank"),
                "bayes_factor": _number(item.get("bayes_factor_vs_barren")),
                "minerals": sulphides(model.suite.elements),
                "alteration": [
                    library.groups[group].label.split(" (")[0]
                    for group in model.alteration_groups
                    if group in library.groups
                ],
                "elements": model.expected.get("elements", ""),
                "setting": model.expected.get("geology", ""),
                "magnetic": model.expected.get("magnetic", ""),
                "ip": model.expected.get("ip", ""),
            }
        )
    return found
