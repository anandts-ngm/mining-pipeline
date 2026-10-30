"""What a drill design package says, assembled from a finished drill calculation.

``drilling.package`` draws one run: its target volumes, its programme holes and Pareto-optimal
options (or holes the specification declares), the drilled holes near them, and what each design
should cut. This module reads the run's outputs and the models its specification names into a
:class:`PackageScene` and states, for every design, its predicted intervals and the values the
run's models give along it. Nothing here is recalculated: entry, exit and hit fractions are the
run's, and every quoted value is a model's own cell value along the planned path.
"""

from __future__ import annotations

import glob
import hashlib
import json
import math
import re
import shutil
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field
from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union

from mining_pipeline.core.drilling.package_models import (
    CHI_EDGES,
    Grid3D,
    IPLine,
    admitted_cells,
    class_runs,
    ip_columns,
    ip_pinned,
    ip_sample,
    merged_spans,
    nice,
    num,
    read_ip_line,
    runs_of,
    sample_magnetics,
    straight_trace,
    vertical,
)

__all__ = ["PackageScene", "PackageSettings", "load_scene"]

# The sulphide (or oxide) that carries each metal the specifications read.
MINERAL_OF = {
    "Pb": "galena (Pb)",
    "Zn": "sphalerite (Zn)",
    "Cu": "chalcopyrite (Cu)",
    "Mo": "molybdenite (Mo)",
    "Ag": "silver in galena and sulphosalts (Ag)",
    "Au": "gold with pyrite and arsenopyrite (Au)",
    "W": "scheelite (W)",
    "Sn": "cassiterite (Sn)",
    "Bi": "bismuthinite (Bi)",
    "Fe": "pyrite (Fe)",
}
# Words of the 1980s Russian drill logs, each with its short column label and colour: the
# sulphides and oxides, then the iron oxides of the oxidised zone, crush zones and alteration.
LOG_WORDS = {
    "pyrite (Fe)": (r"(?<!халько)(?<!арсено)пирит", "py", "goldenrod"),
    "chalcopyrite (Cu)": (r"халькопирит", "cpy", "darkorange"),
    "molybdenite (Mo)": (r"молибденит", "mo", "royalblue"),
    "sphalerite (Zn)": (r"сфалерит", "sph", "saddlebrown"),
    "galena (Pb)": (r"галенит", "gn", "dimgray"),
    "magnetite (Fe oxide)": (r"магнетит", "mt", "black"),
    "hematite (Fe oxide)": (r"гематит", "hm", "firebrick"),
    "sulphide, type not named": (r"сульфид", "sulph", "khaki"),
    "limonite (Fe oxide)": (r"лимонит", "lim", "peru"),
    "iron staining": (r"ожелезн", "Fe-st", "sandybrown"),
    "crush zone": (r"зона дробления|дроблен", "crush", "dimgray"),
    "silicification": (r"окварц", "sil", "slateblue"),
    "chlorite": (r"хлорит", "chl", "darkseagreen"),
    "carbonate": (r"карбонат", "crb", "lightsteelblue"),
    "epidote": (r"эпидот", "epi", "olivedrab"),
    "sericite": (r"серицит", "ser", "plum"),
    "K-feldspar": (r"калишпат", "ksp", "salmon"),
}
OXIDE_WORDS = r"лимонит|гематит|окислен"
TRENCH_COLUMNS = {
    "name": ("нэр", "name", "trench", "id"),
    "start_e": ("эхлэл_e", "start_e", "start_easting"),
    "start_n": ("эхлэл_n", "start_n", "start_northing"),
    "end_e": ("төгсгөл_e", "end_e", "end_easting"),
    "end_n": ("төгсгөл_n", "end_n", "end_northing"),
    "length_m": ("урт_м", "length_m", "length"),
    "azimuth_deg": ("аз_grid", "azimuth_grid_deg", "azimuth_deg", "azimuth"),
}
# A zone a 1980s trench log names ("Зона каолинизации ..."), by the stem of its Russian word.
ZONE_WORDS = (
    ("каолин", "kaolinisation", "tan"),
    ("осветл", "bleaching", "lightgrey"),
    ("обесцвеч", "bleaching", "lightgrey"),
    ("окисл", "oxidation", "peru"),
    ("ожелезн", "iron staining", "sandybrown"),
    ("дробл", "crushing", "dimgray"),
    ("тектон", "tectonic", "dimgray"),
    ("разлом", "fault", "dimgray"),
    ("окварц", "silicification", "slateblue"),
    ("сульфид", "sulphide", "goldenrod"),
    ("пирит", "pyrite", "goldenrod"),
    ("хлорит", "chloritisation", "darkseagreen"),
    ("альбит", "albitisation", "lightsteelblue"),
    ("серицит", "sericitisation", "plum"),
    ("березит", "beresite", "thistle"),
)
HOUSE_ZONE_NAMES = {
    "CRUSH": ("crush zone", "dimgray"),
    "QV": ("quartz vein", "deepskyblue"),
    "VEIN": ("quartz vein", "deepskyblue"),
}
OVERRIDE_NAMES = {
    "belief_threshold": "belief cutoff",
    "persistence_threshold": "persistence threshold",
}
CHI_WORDS = ("non-magnetic", "weakly magnetic", "moderately magnetic", "strongly magnetic")


class PackageSettings(BaseModel):
    """How one package is drawn. Every value here is presentation: the run's results are read as
    they are."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    area: str = Field(min_length=1, description="area name for titles and file names")
    declination_date: date = Field(description="date of the IGRF-14 declination at the collars")
    variant: str | None = Field(
        default=None,
        description="sensitivity variant whose targets and designs are drawn; holes, geology, "
        "surface and geophysics stay the base run's",
    )
    declared: tuple[str, ...] = Field(
        default=(),
        description="declared hole ids (Declared_Designs.csv) drawn in this order instead of the "
        "programme; the first is the green one",
    )
    labels: dict[str, str] = Field(
        default_factory=dict, description="label of each drawn hole, keyed by its id in the run"
    )
    renumber_by: Literal["none", "hit"] = "none"
    hole_data: bool = Field(
        default=False, description="write the data each drawn hole was read from (Hole_Data/)"
    )
    trench_skip: tuple[str, ...] = ()
    dpi: int = Field(default=300, gt=0)
    section_window_m: float = Field(default=150.0, gt=0)
    long_window_m: float = Field(default=100.0, gt=0)
    log_radius_m: float = Field(default=1500.0, gt=0)
    doi_surface: Literal["deepest", "top-down"] = "deepest"
    doi_fade_floor: float = Field(default=1.0, ge=0, le=1)
    doi_fade_band: float = Field(default=0.2, ge=0)
    mag_smooth_m: float = Field(default=12.5, ge=0)
    structure_distance_m: float = Field(
        default=50.0,
        gt=0,
        description="how near another source's line must run to corroborate a structural line: "
        "a few cells of the 10 m magnetic grids and under two of the 30 m terrain",
    )
    structure_azimuth_tolerance_deg: float = Field(default=20.0, gt=0, le=90)
    structure_piece_m: float = Field(default=100.0, gt=0)
    structure_minimum_length_m: float = Field(
        default=250.0, gt=0, description="shortest magnetic tilt-derivative zero line drawn"
    )


class PackageScene:
    """A finished run read for drawing: its outputs, its specification and the models it names."""

    settings: PackageSettings
    run: Path
    spec: dict[str, Any]
    spec_path: Path
    run_id: str
    title: str
    stem: str
    epsg: int
    inputs: list[tuple[str, Path, bool]]
    notes: list[str]
    cache: Path
    terrain_path: Path
    vertical_datum: str
    ground: Any
    variant: str | None
    variant_label: str
    variant_overrides: dict[str, Any]
    design_root: Path
    at: str
    sets: str
    spread_label: str
    target: Any
    grid: Grid3D
    regions: pd.DataFrame
    region: np.ndarray
    union: np.ndarray
    grade: Any
    geometry: pd.DataFrame
    variants: dict[str, np.ndarray]
    geo_classes: np.ndarray
    geo_weights: np.ndarray
    class_names: list[str]
    unit_classes: dict[str, str]
    unit_of_class: dict[str, str]
    grade_elements: list[str]
    grade_cutoff: dict[str, float]
    surface_elements: list[str]
    elements: list[str]
    element_units: dict[str, str]
    follow_up: dict[str, float]
    lateral: float
    ip_doi_level: float
    ip_member_doi: str
    ip_doi_label: str
    ip_doi_words: str
    ip_lines: list[IPLine]
    mag_doi_level: float
    mag_paths: list[Path]
    mag_names: list[str]
    volumes: list[dict[str, Any]]
    volume_by_rank: dict[int, dict[str, Any]]
    volume_by_id: dict[str, dict[str, Any]]
    licence: Any
    areas: list[tuple[str, Any]]
    coverage: list[Any]
    extent: Any
    trenches: list[dict[str, Any]]
    structure: Any
    soil: pd.DataFrame | None
    soil_fences: dict[str, float]
    holes_table: pd.DataFrame
    composites: pd.DataFrame
    analyses: pd.DataFrame
    logged: pd.DataFrame
    holes: list[dict[str, Any]]
    hole_facts: dict[str, dict[str, Any]]
    composite_ranges: dict[str, tuple[float, float]]
    designs: list[dict[str, Any]]

    def resolve(self, value) -> Path:
        path = Path(value)
        return path if path.is_absolute() else (self.spec_path.parent / path).resolve()

    def read_vector(self, path, layer=None):
        """A vector layer in the run's EPSG; a GeoPackage is read from a private copy. A layer
        that declares no CRS is refused, as the calculation refuses it."""

        import geopandas as gpd
        import pyogrio

        from mining_pipeline.core.spatial.vector_io import to_target_crs

        path = Path(path)
        if path.suffix.lower() == ".gpkg":
            frame = pyogrio.read_dataframe(self.private_copy(path), layer=layer)
        else:
            frame = gpd.read_file(path)
        if frame.crs is None:
            raise ValueError(f"{path} ({layer or 'first layer'}) declares no CRS")
        return to_target_crs(frame, self.epsg)

    def private_copy(self, path: Path) -> Path:
        """A copy of a GeoPackage with its -wal and -shm files.

        Run and input folders are read-only, and opening a GeoPackage in place can create or
        change its -wal and -shm files, so every GeoPackage is read from a copy in the build's
        temporary folder.
        """

        path = Path(path)
        target = self.cache / hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:12] / path.name
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            for suffix in ("", "-wal", "-shm"):
                source = Path(str(path) + suffix)
                if source.is_file():
                    shutil.copy2(source, Path(str(target) + suffix))
        return target


# ---- words -------------------------------------------------------------------------------------
def compass(de: float, dn: float) -> str:
    return ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][
        int(((math.degrees(math.atan2(de, dn)) + 22.5) % 360) // 45)
    ]


def rng(a, b, spec, unit=""):
    """'a-b unit', or 'a unit' when both ends print the same."""

    left, right = format(a, spec), format(b, spec)
    return (left if left == right else f"{left}-{right}") + (f" {unit}" if unit else "")


def fmt_q(values, spec=".0f"):
    return "/".join("-" if not np.isfinite(v) else format(v, spec) for v in values)


def fval(v, kind):
    """A model value in the precision its quantity needs: SI to two significant figures, other
    quantities by magnitude."""

    if not np.isfinite(v):
        return "-"
    if kind == "chi":
        return np.format_float_positional(v, precision=2, unique=False, fractional=False, trim="-")
    a = abs(v)
    return f"{v:,.0f}" if a >= 100 else f"{v:.1f}" if a >= 1 else f"{v:.2g}"


def rngv(a, b, kind, unit=""):
    left, right = fval(a, kind), fval(b, kind)
    return (left if left == right else f"{left}-{right}") + (f" {unit}" if unit else "")


def log_text(text) -> str:
    """A log description, lower-cased, with 'pseudomorphs after pyrite' kept apart from pyrite.

    The 1980s logs write the oxidised zone as limonite or hematite "по пириту" (after pyrite): the
    pyrite is gone, so those words count as iron oxide, not as pyrite.
    """

    return re.sub(r"по\s+пирит\w*", "по [пс.]", str(text).lower())


def describe_overrides(overrides: dict) -> str:
    """A variant's overrides in words, e.g. {"targets.belief_threshold": 0.3} -> "belief cutoff 0.3"."""

    parts = []
    for key, value in overrides.items():
        name = key.split(".")[-1]
        if isinstance(value, int | float) and not isinstance(value, bool):
            parts.append(f"{OVERRIDE_NAMES.get(name, name.replace('_', ' '))} {value:g}")
    return ", ".join(parts)


# ---- the run -----------------------------------------------------------------------------------
def load_scene(
    spec_path: Path,
    run: Path,
    settings: PackageSettings,
    cache: Path,
    *,
    trenches: Path | None = None,
    trench_tables: tuple[Path, ...] = (),
    magnetics_run: Path | None = None,
    terrain_run: Path | None = None,
    geology_run: Path | None = None,
) -> PackageScene:
    """Read a finished drill calculation for drawing.

    ``run`` is the run's scientific folder and ``spec_path`` the specification it was made with,
    whose content must equal the run's own record of it (``Operation_Native_Spec.json``); relative
    paths resolve beside it. The magnetics along each design are sampled here, so the
    expectations quote each model's own cells. ``magnetics_run``, ``terrain_run`` and
    ``geology_run``, sealed runs of the area, add a structure sheet (:func:`_read_structure`).
    """

    S = PackageScene()
    S.settings, S.run, S.spec_path, S.cache = settings, Path(run), Path(spec_path), Path(cache)
    S.inputs, S.notes = [], []
    S.spec = json.loads((S.run / "Operation_Native_Spec.json").read_text(encoding="utf-8"))
    given = json.loads(S.spec_path.read_text(encoding="utf-8"))
    if given != S.spec:
        raise ValueError(
            f"{S.spec_path} is not the specification run {S.run} was made with "
            "(Operation_Native_Spec.json)"
        )
    S.stem = re.sub(r"[^A-Za-z0-9-]+", "_", settings.area).strip("_")
    S.epsg = int(S.spec.get("epsg", 0))
    if not S.epsg:
        raise ValueError("the specification declares no epsg")
    S.title = str(S.spec.get("project", settings.area))
    parts = S.run.parts
    S.run_id = parts[parts.index("runs") + 1] if "runs" in parts else S.run.name

    from mining_pipeline.core.terrain.terrain_sampling import SceneRasterTerrain

    S.terrain_path = S.resolve(S.spec["terrain"])
    S.vertical_datum = str(S.spec.get("vertical_datum", f"of {S.terrain_path.name}"))
    terrain = SceneRasterTerrain(S.terrain_path, epsg=S.epsg, fallback=np.nan)
    S.ground = lambda e, n: np.atleast_1d(
        terrain(np.atleast_1d(np.asarray(e, float)), np.atleast_1d(np.asarray(n, float)))
    ).astype(float)
    S.inputs += [
        ("hole specification", S.spec_path, True),
        ("drill calculation run", S.run, False),
        (
            "run settings as read (Operation_Native_Spec.json)",
            S.run / "Operation_Native_Spec.json",
            True,
        ),
        ("terrain", S.terrain_path, True),
    ]
    _read_targets(S)
    _read_geology(S)
    _read_ip_lines(S)
    _read_magnetics(S)
    _build_volumes(S)
    _read_extent_layers(S)
    _read_trenches(S, trenches, trench_tables)
    _read_soil(S)
    _build_holes(S)
    _read_structure(
        S,
        magnetics_run=magnetics_run,
        terrain_run=terrain_run,
        geology_run=geology_run,
        trench_tables=trench_tables,
    )
    _build_designs(S)
    along = sample_magnetics(S.mag_paths, {d["name"]: d["mag_points"] for d in S.designs})
    for d in S.designs:
        d["values"]["chi"], d["values"]["mag_doi"] = (
            along[d["name"]]["chi"],
            along[d["name"]]["doi"],
        )
        design_expectations(S, d)
    return S


def region_ranks(spec: dict[str, Any], model, table, overrides=None) -> np.ndarray:
    """A run's target regions rebuilt from its persistence: rank r is region TV<r>, as the run
    numbers them.

    Regions are 26-connected cells whose persistence reaches the threshold, at least minimum_cells
    of them, ranked largest first; each rebuilt region is checked against the run's
    Target_Regions.csv.
    """

    from mining_pipeline.core.interpretation.volume_stack import target_components

    targets = dict(spec["targets"])
    for key, value in (overrides or {}).items():
        if key.startswith("targets.") and key.count(".") == 1:
            targets[key.split(".", 1)[1]] = value
    shape = tuple(int(v) for v in model["shape"])
    persistence = np.asarray(model["persistence"]).reshape(shape)
    labels, kept = target_components(
        persistence >= float(targets.get("persistence_threshold", 0.5)),
        minimum_cells=int(targets.get("minimum_cells", 8)),
    )
    rank = np.zeros(shape, np.int16)
    for r, value in enumerate(kept, start=1):
        cells = labels == value
        rank[cells] = r
        region_id = f"TV{r:02d}"
        if len(table) and (table.region_id == region_id).any():
            expected = int(table.loc[table.region_id == region_id, "cells"].iloc[0])
            if expected != int(cells.sum()):
                raise ValueError(
                    f"{region_id}: {int(cells.sum())} cells rebuilt, {expected} in Target_Regions.csv"
                )
    return rank.ravel()


def _read_targets(S: PackageScene) -> None:
    settings = S.settings
    # A variant's own targets and designs replace the base run's; holes, geology, surface and
    # geophysics are shared.
    overrides = {
        v["name"]: v.get("overrides", {}) for v in S.spec.get("sensitivity", {}).get("variants", [])
    }
    S.variant = settings.variant
    S.design_root = S.run / "08_sensitivity" / S.variant if S.variant else S.run
    if S.variant and not (S.design_root / "05_targets/Target_Model.npz").is_file():
        raise ValueError(f"no variant {S.variant!r} with targets under {S.run / '08_sensitivity'}")
    S.variant_overrides = overrides.get(S.variant, {}) if S.variant else {}
    S.variant_label = (describe_overrides(S.variant_overrides) or S.variant) if S.variant else ""
    targets = S.design_root / "05_targets"
    S.target = np.load(targets / "Target_Model.npz")
    S.grid = Grid3D(S.target)
    S.regions = pd.read_csv(targets / "Target_Regions.csv")
    S.region = region_ranks(S.spec, S.target, S.regions, S.variant_overrides)
    # The calculation writes grade grids only when its grade model built some.
    grade = targets / "Grade_Model.npz"
    S.grade = np.load(grade) if grade.is_file() else SimpleNamespace(files=[])
    geometry = S.design_root / "06_designs/Target_Geometry.csv"
    S.geometry = pd.read_csv(geometry) if geometry.is_file() else pd.DataFrame()
    S.inputs += [
        ("target model", targets / "Target_Model.npz", True),
        ("target regions", targets / "Target_Regions.csv", True),
    ]
    if grade.is_file():
        S.inputs.append(("grade model", grade, True))
    # The volumes are compared with every other target set of the run: the base run's (when a
    # variant is drawn) and each other sensitivity variant's.
    others = [] if not S.variant else [("base run", S.run / "05_targets/Target_Model.npz")]
    others += [
        (p.parent.parent.name, p)
        for p in sorted((S.run / "08_sensitivity").glob("*/05_targets/Target_Model.npz"))
        if p.parent.parent.name != S.variant
    ]
    S.variants = {}
    for name, path in others:
        model = np.load(path)
        same_grid = tuple(int(v) for v in model["shape"]) == S.grid.shape and np.allclose(
            model["origin"], S.grid.origin
        )
        if not same_grid:
            continue
        regions = path.parent / "Target_Regions.csv"
        table = pd.read_csv(regions) if regions.is_file() else pd.DataFrame()
        S.variants[name] = region_ranks(S.spec, model, table, overrides.get(name))
    S.spread_label = (
        "its extent across the base run and the other sensitivity variants"
        if S.variant
        else "its extent across the sensitivity variants"
    )
    S.at = f" at {S.variant_label}" if S.variant else ""
    S.sets = (
        "target sets (the base run and the other sensitivity variants)"
        if S.variant
        else "sensitivity variants"
    )
    S.grade_elements = list(S.spec.get("grade_model", {}).get("elements", {}))
    grade_spec = S.spec.get("grade_model", {}).get("elements", {})
    S.grade_cutoff = {
        el: float(
            S.variant_overrides.get(
                f"grade_model.elements.{el}.target_cutoff",
                grade_spec[el].get("target_cutoff", grade_spec[el]["cutoffs"][0]),
            )
        )
        for el in S.grade_elements
    }
    S.surface_elements = list(S.spec.get("surface", {}).get("elements", {}))
    S.elements = list(dict.fromkeys([*S.grade_elements, *S.surface_elements]))
    downhole = S.spec.get("targets", {}).get("sources", {}).get("downhole", {}).get("elements", {})
    S.follow_up = {el: float(v["threshold"]) for el, v in downhole.items() if "threshold" in v}


def _read_geology(S: PackageScene) -> None:
    geology = np.load(S.run / "02_geology/Geology_Classes.npz")
    S.geo_classes = geology["classes"]
    S.geo_weights = np.asarray(geology["weights"], float) / float(np.sum(geology["weights"]))
    summary = json.loads((S.run / "02_geology/Geology_Summary.json").read_text(encoding="utf-8"))
    S.class_names = list(summary["class_names"])
    S.unit_classes = summary.get("unit_classes", {})
    S.unit_of_class = {}
    for code, cls in S.unit_classes.items():
        S.unit_of_class.setdefault(cls, code)
    S.inputs.append(("geological model classes", S.run / "02_geology/Geology_Classes.npz", True))


def _read_ip_lines(S: PackageScene) -> None:
    import pyogrio

    ip = S.spec.get("geophysics", {}).get("ip", {})
    S.lateral = float(ip.get("lateral_support_m", 50.0))
    S.ip_doi_level = float(ip.get("doi_threshold", 0.4))
    S.ip_lines = []

    def read_stations(path, layer):
        S.inputs.append(("IP line support", Path(path), False))
        return pyogrio.read_dataframe(S.private_copy(Path(path)), layer=layer)

    for pattern in ip.get("section_models", []):
        for name in sorted(glob.glob(str(S.resolve(pattern)))):
            path = Path(name)
            line = read_ip_line(path, S.ground, S.lateral, S.ip_doi_level, read_stations)
            S.ip_lines.append(line)
            S.inputs += [
                (f"IP model ({line.line_id}, 2.5-D)", path, True),
                (
                    f"IP metadata ({line.line_id})",
                    path.with_name(path.name.replace("_Model_v01.parquet", "_Metadata_v01.json")),
                    False,
                ),
            ]
    S.ip_member_doi = str(ip.get("member_doi", "member_sensitivity"))
    S.ip_doi_label = {
        "base_judged_ip": "chargeability index",
        "base_judged": "both indices",
        "member_sensitivity": "sensitivity DOI",
    }.get(S.ip_member_doi, S.ip_member_doi)
    S.ip_doi_words = {
        "base_judged_ip": "chargeability-pair index is",
        "base_judged": "chargeability and DC indices are",
        "member_sensitivity": "sensitivity indices are",
    }.get(S.ip_member_doi, f"{S.ip_member_doi} index is")


def _read_magnetics(S: PackageScene) -> None:
    mag = S.spec.get("geophysics", {}).get("magnetics", {})
    S.mag_doi_level = float(mag.get("doi_threshold", 0.2))
    S.mag_paths = []
    for m in mag.get("models", []):
        if m.get("kind", "scalar") != "scalar":
            continue
        S.mag_paths += [Path(p) for p in sorted(glob.glob(str(S.resolve(m["pattern"]))))]
    S.mag_names = [re.sub(r"^block_", "", p.parent.name) for p in S.mag_paths]
    for name, path in zip(S.mag_names, S.mag_paths, strict=True):
        S.inputs.append((f"magnetic model ({name}, scalar susceptibility)", path, True))


def _read_extent_layers(S: PackageScene) -> None:
    boundary = S.spec.get("boundary")
    S.licence = S.read_vector(S.resolve(boundary)) if boundary else None
    if boundary:
        S.inputs.append(("licence boundary", S.resolve(boundary), True))
    S.areas, S.coverage = [], []
    for fp in S.spec["grid"]["extent"].get("footprints", []):
        if "vector" not in fp:
            continue
        path = S.resolve(fp["vector"])
        frame = S.read_vector(path, fp.get("layer"))
        if "coverage" in str(fp.get("layer", "")):
            S.coverage.append(frame)
            S.inputs.append(("magnetic survey coverage", path, False))
        elif frame.geom_type.isin(["Polygon", "MultiPolygon"]).all():
            S.areas.append((path.stem, frame))
            S.inputs.append(("area boundary", path, True))
    S.extent = S.read_vector(S.run / "00_extent/Analysis_Extent.gpkg")


def _read_soil(S: PackageScene) -> None:
    """The soil stations the run's surface stage used, on each element population's own scale.

    The surface stage lists them per element (Surface_<element>_Stations.csv), with any pXRF
    infill already converted to the laboratory's scale. A run that records no stations is drawn
    without soil.
    """

    S.soil, S.soil_fences = None, {}
    if "surface" not in S.spec:
        return
    summary_path = S.run / "04_surface/Surface_Summary.json"
    if summary_path.is_file():
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        S.soil_fences = {
            el: float(v["fence_ppm"])
            for el, v in summary.get("elements", {}).items()
            if v.get("fence_ppm") is not None
        }
    used = {el: S.run / f"04_surface/Surface_{el}_Stations.csv" for el in S.soil_fences}
    missing = [el for el, path in used.items() if not path.is_file()]
    if missing or not used:
        S.notes.append(
            "The run records no soil stations for "
            + (", ".join(missing) if missing else "its elements")
            + " (Surface_<element>_Stations.csv), so no soil is drawn or quoted."
        )
        return
    frames = [pd.read_csv(path).assign(element=el) for el, path in used.items()]
    soil = pd.concat(frames, ignore_index=True)
    soil["infill"] = soil.infill.astype(str).str.lower().eq("true")
    S.soil = soil[
        ["population", "sample_id", "element", "easting", "northing", "value_ppm", "infill"]
    ]
    S.inputs += [("soil stations used by the run", path, True) for path in used.values()]


# ---- trenches ----------------------------------------------------------------------------------
def trench_id(name) -> str:
    """A trench's id from its name: the first word, with a Cyrillic К written as Latin K."""

    first = str(name).strip().split()[0] if str(name).strip() else str(name)
    return re.sub(r"^[КкKk]", "K", first).upper()


def trench_zones(tables: tuple[Path, ...], tid: str):
    """Logged zones of a trench as (from, to, name, colour), from house-layout or staged interval
    tables, and the files they came from."""

    import io
    import zipfile

    zones, sources = [], []
    for root in tables:
        for path in Path(root).rglob(f"{tid}_ZONE.csv"):
            table = pd.read_csv(path, encoding="utf-8-sig")
            for r in table.to_dict("records"):
                if str(r["ZONE"]) in HOUSE_ZONE_NAMES:
                    name, colour = HOUSE_ZONE_NAMES[str(r["ZONE"])]
                    zones.append((num(r["FROM"]), num(r["TO"]), name, colour))
            sources.append(path)
        if zones:
            continue
        folders = [p for p in Path(root).rglob("*") if p.is_dir() and trench_id(p.name) == tid]
        for folder in folders:
            for path in sorted(folder.rglob("*")):
                found = []
                if path.suffix.lower() == ".zip":
                    with zipfile.ZipFile(path) as archive:
                        found = [
                            pd.read_csv(io.BytesIO(archive.read(n)), encoding="utf-8-sig")
                            for n in archive.namelist()
                            if Path(n).name.upper() == "DESCRIPTION_RU_MN.CSV"
                        ]
                elif path.name.upper() == "DESCRIPTION_RU_MN.CSV":
                    found = [pd.read_csv(path, encoding="utf-8-sig")]
                for table in found:
                    for r in table.to_dict("records"):
                        head = re.match(r"\s*зона\s+(\w+)", str(r["DESCRIPTION_RU"]).lower())
                        if head:
                            name, colour = next(
                                (
                                    (n, c)
                                    for stem, n, c in ZONE_WORDS
                                    if head.group(1).startswith(stem)
                                ),
                                (head.group(1), "khaki"),
                            )
                            zones.append((num(r["FROM_M"]), num(r["TO_M"]), name, colour))
                    sources.append(path)
                if zones:
                    break
            if zones:
                break
    return sorted(set(zones)), list(dict.fromkeys(sources))


def _read_trenches(S: PackageScene, path: Path | None, tables: tuple[Path, ...]) -> None:
    """Trenches from an end-point table, with their logged zones; only those near the analysis
    extent are kept."""

    S.trenches = []
    if path is None:
        return
    table = pd.read_csv(path, encoding="utf-8-sig")
    headers = {str(c).strip().lower(): c for c in table.columns}
    columns = {}
    for position, (key, names) in enumerate(TRENCH_COLUMNS.items()):
        found = next((headers[n] for n in names if n in headers), None)
        columns[key] = found if found is not None else table.columns[position]
    skip = {trench_id(s) for s in S.settings.trench_skip if s.strip()}
    near = S.extent.geometry.union_all().buffer(500.0)
    S.inputs.append(("trench end points", path, True))
    for r in table.to_dict("records"):
        tid = trench_id(r[columns["name"]])
        start = (float(r[columns["start_e"]]), float(r[columns["start_n"]]))
        end = (float(r[columns["end_e"]]), float(r[columns["end_n"]]))
        geometry = LineString([start, end])
        if tid in skip or not geometry.intersects(near):
            continue
        length = num(r.get(columns["length_m"]))
        azimuth = num(r.get(columns["azimuth_deg"]))
        zones, sources = trench_zones(tables, tid)
        S.inputs += [(f"trench {tid} logged zones", source, True) for source in sources]
        names = dict.fromkeys(n for _, _, n, _ in zones)
        S.trenches.append(
            {
                "id": tid,
                "name": str(r[columns["name"]]),
                "geometry": geometry,
                "length": length if np.isfinite(length) else geometry.length,
                "azimuth": azimuth
                if np.isfinite(azimuth)
                else math.degrees(math.atan2(end[0] - start[0], end[1] - start[1])) % 360,
                "zones": zones,
                "zone_text": "; ".join(
                    f"{name} "
                    + ", ".join(f"{a:g}-{b:g}" for a, b, n, _ in zones if n == name)
                    + " m"
                    for name in names
                ),
            }
        )


# ---- structure ---------------------------------------------------------------------------------
#: What each source of the structure sheet draws, by the name the sheet gives it.
STRUCTURE_SOURCES = {
    "mapped fault": "fault traces of the geological map (STD_CLASS FAULT)",
    "mapped quartz vein": "quartz veins and stockworks of the geological map (STD_CLASS ORE_VEIN)",
    "magnetic edge": "zero line of the magnetic tilt derivative: the edge of a magnetised body",
    "terrain lineament": "machine-drafted straight break in the terrain relief, not reviewed",
    "ASTER edge": "ASTER spectral edge: a contact, fracture, drainage or cultural edge",
}


def _read_structure(S: PackageScene, *, magnetics_run, terrain_run, geology_run, trench_tables):
    """The structural evidence around the area from sealed runs, for the structure sheet.

    Each source is read as its run wrote it, within 300 m of the analysis extent: the
    geological map's fault and quartz-vein traces and the ASTER spectral edges of a geology run,
    the terrain run's lineament draft, and the magnetic run's tilt derivative (its zero lines)
    and Euler solutions of structural index 0 (contacts) and 1 (dykes and sill edges). The
    trenches' measured attitudes and the holes' logged crushed or faulted intervals come with
    them. Lines are corroborated piece by piece (:func:`structure_map.corroborate`).
    """

    import geopandas as gpd
    import pyogrio
    from shapely.geometry import box

    from mining_pipeline.core.drilling import structure_map as sm

    S.structure = None
    if magnetics_run is None and terrain_run is None and geology_run is None:
        return
    settings = S.settings
    west, south, east, north = S.extent.total_bounds
    frame = (west - 300.0, east + 300.0, south - 300.0, north + 300.0)
    window = box(frame[0], frame[2], frame[1], frame[3])
    found = sm.StructureMap()
    lines: list[pd.DataFrame] = []

    def take(path: Path, layer: str, source: str, kind: str | None = None) -> None:
        table = gpd.read_file(path, layer=layer).to_crs(S.epsg)
        if kind is not None:
            table = table[table["STD_CLASS"].astype(str).eq(kind)]
        table = table[table.intersects(window)]
        if len(table):
            clipped = [geometry.intersection(window) for geometry in table.geometry]
            lines.append(pd.DataFrame({"source": source, "geometry": clipped}))

    if geology_run is not None:
        mapped = False
        for path in sorted(Path(geology_run).rglob("Geological_Mapping.gpkg")):
            names = {name for name, _ in pyogrio.list_layers(path)}
            # Every scene's mapping carries the same map traces; they are read once.
            if "mapped_geological_trace" in names and not mapped:
                take(path, "mapped_geological_trace", "mapped fault", "FAULT")
                take(path, "mapped_geological_trace", "mapped quartz vein", "ORE_VEIN")
                mapped = True
            if "aster_structure" in names:
                take(path, "aster_structure", "ASTER edge")
            S.inputs.append(("structure: ASTER geological mapping", path, True))
    if terrain_run is not None:
        for path in sorted(Path(terrain_run).rglob("lineaments.gpkg")):
            take(path, "lineament_draft", "terrain lineament")
            S.inputs.append(("structure: terrain lineament draft", path, True))
    if magnetics_run is not None:
        folder = Path(magnetics_run)
        grids = sorted(folder.glob("*Magnetic_Merged_tilt_derivative_v01.tif")) or sorted(
            folder.glob("*Ground_Magnetic_tilt_derivative_v01.tif")
        )
        if grids:
            found.tilt, zero = sm.tilt_zero_lines(
                grids[0], frame, minimum_length_m=settings.structure_minimum_length_m
            )
            if zero:
                lines.append(pd.DataFrame({"source": "magnetic edge", "geometry": zero}))
            S.inputs.append(("structure: magnetic tilt derivative", grids[0], True))
        for path in sorted(folder.glob("*Magnetic_Euler_Solutions_v01.gpkg")):
            euler = gpd.read_file(path).to_crs(S.epsg)
            euler = euler[euler.within(window) & euler.structural_index.isin([0.0, 1.0])]
            euler = euler.assign(easting=euler.geometry.x, northing=euler.geometry.y)
            found.euler = pd.DataFrame(euler.drop(columns="geometry")).reset_index(drop=True)
            S.inputs.append(("structure: magnetic Euler solutions", path, True))
    if lines:
        found.lines = pd.concat(lines, ignore_index=True)
        found.pieces = sm.corroborate(
            sm.pieces(found.lines, settings.structure_piece_m),
            distance_m=settings.structure_distance_m,
            azimuth_tolerance_deg=settings.structure_azimuth_tolerance_deg,
        )
    rows = []
    for T in S.trenches:
        attitudes, sources = sm.trench_attitudes(trench_tables, T["id"])
        scale = T["geometry"].length / T["length"] if T["length"] else 1.0
        for row in attitudes.to_dict("records"):
            point = T["geometry"].interpolate(float(row["at_m"]) * scale)
            rows.append({"trench": T["id"], "easting": point.x, "northing": point.y, **row})
        S.inputs += [(f"structure: trench {T['id']} attitudes", path, True) for path in sources]
    found.attitudes = pd.DataFrame(
        rows,
        columns=["trench", "easting", "northing", "at_m", "dip_direction_deg", "dip_deg"],
    )
    found.logged = sm.logged_structure(S.logged, S.holes)
    S.structure = found


# ---- sampling ----------------------------------------------------------------------------------
def geology_at(S: PackageScene, flat):
    ok = flat >= 0
    probs = np.zeros((len(flat), len(S.class_names)))
    if ok.any():
        classes = S.geo_classes[:, flat[ok]]
        for k in range(len(S.class_names)):
            probs[ok, k] = S.geo_weights @ (classes == k)
    share = probs.max(axis=1)
    return np.where(share > 0, probs.argmax(axis=1), -1), share, probs


def grid_fields(S: PackageScene, e, n, z) -> dict[str, np.ndarray]:
    """Target, grade and geology values at points (1-D arrays)."""

    flat = S.grid.index(e, n, z)
    ok = flat >= 0
    safe = np.maximum(flat, 0)

    def take(values):
        out = np.asarray(values, float)[safe]
        out[~ok] = np.nan
        return out

    out = {
        "persistence": take(S.target["persistence"]),
        "belief": take(S.target["belief"]),
        "region": np.where(ok, S.region[safe], 0).astype(float),
        "union": np.where(ok, S.union[safe], 0).astype(float),
    }
    for el in S.grade_elements:
        if f"{el}_informed" not in S.grade.files:
            continue
        informed = np.nan_to_num(take(S.grade[f"{el}_informed"])) >= 0.5
        for key in ("mean", "p50"):
            if f"{el}_{key}" in S.grade.files:
                out[f"grade:{el}_{key}"] = np.where(informed, take(S.grade[f"{el}_{key}"]), np.nan)
        name = f"{el}_p_above_{S.grade_cutoff[el]:g}"
        if name in S.grade.files:
            out[f"grade:{el}_p"] = np.where(informed, take(S.grade[name]), np.nan)
    cls, share, probs = geology_at(S, flat)
    out["geo_class"], out["geo_share"] = cls.astype(float), share
    out["geo_probs"] = probs
    return out


def trace_values(S: PackageScene, e, n, z) -> dict[str, np.ndarray]:
    values = grid_fields(S, e, n, z)
    pick, station, offset = ip_columns(S.ip_lines, S.lateral, e, n)
    values.update(ip_sample(S.ip_lines, pick, station, offset, z))
    values["ip_pick"], values["ip_offset"] = pick, offset
    # The values quoted along a hole leave out the IP cells the drill calculation treats as
    # unknown: outside the line's electrode span, or held at an inversion bound. The model's own
    # value stays in the table beside them.
    in_span = np.zeros(len(pick), bool)
    for k, line in enumerate(S.ip_lines):
        sel = pick == k
        in_span[sel] = (station[sel] >= line.electrode_from) & (station[sel] <= line.electrode_to)
    pinned = ip_pinned(S.ip_lines, pick, values["chargeability_mv_v"], values["resistivity_ohm_m"])
    values["ip_at_bound"] = (pick >= 0) & pinned
    values["ip_unknown"] = (pick >= 0) & (pinned | ~in_span)
    for name, key in (("chargeability_mv_v", "charge_q"), ("resistivity_ohm_m", "rho_q")):
        values[key] = np.where(values["ip_unknown"], np.nan, values[name])
    return values


def ip_admitted(S: PackageScene, cells: pd.DataFrame, level: float) -> np.ndarray:
    return admitted_cells(S.ip_member_doi, cells, level)


# ---- volumes, holes, designs -------------------------------------------------------------------
def _build_volumes(S: PackageScene) -> None:
    """The run's target volumes with location-based names and their extent across the
    sensitivity variants.

    The run numbers its regions TV01, TV02, ... by size, so a volume's number can change between
    runs and variants; its name here comes from where it lies: the nearest IP line and station
    when a line passes within twice its lateral support, else its centroid coordinates.
    """

    S.volumes, S.volume_by_rank = [], {}
    S.union = np.zeros_like(S.region)
    for r in S.regions.to_dict("records"):
        rank = int(str(r["region_id"])[2:])
        cells = np.flatnonzero(S.region == rank)
        carried, union = {}, cells.copy()
        for name, ranks in S.variants.items():
            shared = sorted({int(v) for v in ranks[cells] if v > 0})
            if shared:
                carried[name] = [f"TV{v:02d}" for v in shared]
                union = np.union1d(union, np.flatnonzero(np.isin(ranks, shared)))
        S.union[union[S.union[union] == 0]] = rank
        e, n = num(r["centroid_easting"]), num(r["centroid_northing"])
        best = None
        for line in S.ip_lines:
            s, o = line.line.project(e, n)
            if abs(o[0]) <= 2 * S.lateral and (best is None or abs(o[0]) < best[1]):
                best = (line, abs(o[0]), float(s[0]), float(o[0]))
        name = (
            f"{best[0].line_id}@{10 * round(best[2] / 10):.0f}"
            if best
            else f"E{10 * round(e / 10):.0f} N{10 * round(n / 10):.0f}"
        )
        ground = float(S.ground(e, n)[0])
        geometry = (
            S.geometry[S.geometry.region_id == r["region_id"]].iloc[0].to_dict()
            if len(S.geometry) and (S.geometry.region_id == r["region_id"]).any()
            else {}
        )
        sources = [
            k.replace("evidence_", "").replace("_", " ")
            for k in S.regions.columns
            if k.startswith("evidence_") and r[k] == "supports"
        ]
        volume = {
            "rank": rank,
            "region_id": r["region_id"],
            "name": name,
            "cells": cells,
            "union": union,
            "carried": carried,
            "row": r,
            "line": best[0] if best else None,
            "station": best[2] if best else None,
            "offset": best[3] if best else None,
            "ground": ground,
            "depth": ground - num(r["centroid_elevation_m"]),
            "geometry": geometry,
            "sources": ["IP" if s == "ip" else s for s in sources],
        }
        S.volumes.append(volume)
        S.volume_by_rank[rank] = volume
    S.volume_by_id = {v["region_id"]: v for v in S.volumes}


def _build_holes(S: PackageScene) -> None:
    holes = pd.read_csv(S.run / "01_holes/Holes.csv")
    S.holes_table = holes
    S.composites = pd.read_csv(S.run / "01_holes/Composites.csv")
    S.analyses = pd.read_csv(S.run / "01_holes/Analyses.csv")
    # Composites keep the unit of the analyses they average, which each element declares.
    S.element_units = (
        {
            str(el): " or ".join(sorted({str(u) for u in units.dropna()}))
            for el, units in S.analyses.groupby("element")["unit"]
        }
        if {"element", "unit"} <= set(S.analyses.columns)
        else {}
    )
    logged = S.run / "01_holes/Logged_Classes.csv"
    S.logged = (
        pd.read_csv(logged)
        if logged.is_file()
        else pd.DataFrame(columns=["hole_id", "from_m", "to_m", "class_name", "text"])
    )
    S.inputs += [
        ("holes", S.run / "01_holes/Holes.csv", True),
        ("composites", S.run / "01_holes/Composites.csv", True),
        ("analyses", S.run / "01_holes/Analyses.csv", True),
        ("logged classes", logged, True),
    ]
    recent = {r["hole_id"]: r for r in S.spec.get("holes", {}).get("recent", [])}
    S.holes = []
    for r in holes.to_dict("records"):
        e, n = num(r["easting"]), num(r["northing"])
        z0 = float(S.ground(e, n)[0])
        spec = recent.get(r["hole_id"], {})
        azimuth, dip = num(spec.get("azimuth_deg", 0.0)), num(spec.get("dip_deg", -90.0))
        if not (np.isfinite(azimuth) and np.isfinite(dip)):
            azimuth, dip = 0.0, -90.0
        md, te, tn, tz = straight_trace(e, n, z0, azimuth, -abs(dip), num(r["length_m"]))
        S.holes.append(
            {
                "hole_id": r["hole_id"],
                "role": r["role"],
                "e": e,
                "n": n,
                "z": z0,
                "azimuth": azimuth,
                "dip": -abs(dip),
                "length": num(r["length_m"]),
                "md": md,
                "te": te,
                "tn": tn,
                "tz": tz,
                "basis": r["position_basis"],
            }
        )
    S.composite_ranges = {}
    for el in S.elements:
        values = S.composites.loc[(S.composites.element == el) & (S.composites.value > 0), "value"]
        if len(values):
            S.composite_ranges[el] = (
                nice(float(np.percentile(values, 5)), False),
                nice(float(values.max()), True),
            )
    S.hole_facts = {h["hole_id"]: hole_facts(S, h) for h in S.holes}


def hole_facts(S: PackageScene, h: dict) -> dict[str, Any]:
    """What a drilled hole's log and composites say: mineral and alteration spans, oxidised depth,
    best composites."""

    rows = S.logged[S.logged.hole_id == h["hole_id"]]
    texts = rows.text.map(log_text)
    spans = {}
    for label, (pattern, _, _) in LOG_WORDS.items():
        hit = rows[texts.str.contains(pattern, regex=True)]
        if len(hit):
            spans[label] = (float(hit.from_m.min()), float(hit.to_m.max()))
    oxide = rows[texts.str.contains(OXIDE_WORDS, regex=True)]
    best = {}
    for el in S.elements:
        comp = S.composites[(S.composites.hole_id == h["hole_id"]) & (S.composites.element == el)]
        if len(comp):
            top = comp.loc[comp.value.idxmax()]
            weights = (comp.to_m - comp.from_m).clip(lower=0.01)
            best[el] = {
                "value": num(top["value"]),
                "from_m": num(top["from_m"]),
                "to_m": num(top["to_m"]),
                "mean": float(np.average(comp.value, weights=weights)),
            }
    return {
        "spans": spans,
        "oxidised_to_m": float(oxide.to_m.max()) if len(oxide) else math.nan,
        "best": best,
    }


def collar_azimuths(S: PackageScene, e, n, z, azimuth_grid: float) -> dict[str, float]:
    """Grid convergence and IGRF-14 declination at a collar, and the azimuth in all three
    references.

    The collar's RL is above the geoid; geomaglib's geoid supplies the separation to the ellipsoid
    IGRF is defined on (``corrections.ellipsoidal_heights``).
    """

    from pyproj import Geod, Transformer

    from mining_pipeline.core.magnetics.corrections import igrf14

    to_lonlat = Transformer.from_crs(S.epsg, 4326, always_xy=True)
    lon, lat = to_lonlat.transform(e, n)
    lon_n, lat_n = to_lonlat.transform(e, n + 1000.0)
    convergence = Geod(ellps="WGS84").inv(lon, lat, lon_n, lat_n)[0]
    field = igrf14(
        pd.DataFrame(
            {
                "timestamp_utc": [f"{S.settings.declination_date.isoformat()}T00:00:00Z"],
                "latitude": [lat],
                "longitude": [lon],
                "gps_altitude_m": [z],
            }
        )
    )
    declination = float(field["igrf_declination_deg"].iloc[0])
    true = (azimuth_grid + convergence) % 360
    return {
        "convergence": convergence,
        "declination": declination,
        "azimuth_grid": azimuth_grid % 360,
        "azimuth_true": true,
        "azimuth_magnetic": (true - declination) % 360,
        "lon": lon,
        "lat": lat,
    }


def _build_designs(S: PackageScene) -> None:
    folder = S.design_root / "06_designs"
    settings = S.settings

    def read(name):
        path = folder / name
        if path.is_file():
            S.inputs.append((f"designs: {name}", path, True))
            return pd.read_csv(path)
        return pd.DataFrame()

    if settings.declared:
        # Declared holes are drawn as the programme would be, in the order given, and nothing else.
        declared = read("Declared_Designs.csv")
        evaluated = (
            declared[declared.status.astype(str) == "evaluated"].set_index("design_id")
            if len(declared)
            else declared
        )
        missing = [h for h in settings.declared if h not in evaluated.index]
        if missing:
            raise ValueError(f"declared holes not evaluated in the run: {missing}")
        programme = evaluated.loc[list(settings.declared)].reset_index()
        programme["drill_hole_id"] = programme.design_id
        programme["programme_rank"] = range(1, len(programme) + 1)
        programme["stage"] = "COMPARED"
        logs = read("Declared_Predicted_Logs.csv")
        grade_intervals = read("Declared_Predicted_Grade_Intervals.csv")
        grade_bins = read("Declared_Predicted_Grades.csv")
        options = pareto = pd.DataFrame()
    else:
        programme = read("Drill_Programme.csv")
        options = read("Design_Options.csv")
        logs = read("Predicted_Logs.csv")
        grade_intervals = pd.concat(
            [read("Predicted_Grade_Intervals.csv"), read("Design_Option_Grade_Intervals.csv")],
            ignore_index=True,
        )
        grade_bins = pd.concat(
            [read("Predicted_Grades.csv"), read("Design_Option_Grades.csv")], ignore_index=True
        )
        pareto = (
            options[options.pareto_optimal.astype(str).str.lower() == "true"]
            if len(options)
            else options
        )
    programme = renumbered(S, programme)
    rows = [(r, True) for r in programme.to_dict("records")]
    taken = set(programme.design_id) if len(programme) else set()
    if len(pareto) and "utility_median" in pareto:
        pareto = pareto.sort_values("utility_median", ascending=False)
    rows += [(r, False) for r in pareto.to_dict("records") if r["design_id"] not in taken]
    S.designs = []
    pareto_ids = set(pareto.design_id) if len(pareto) else set()
    for i, (row, in_programme) in enumerate(rows):
        e, n = float(row["easting"]), float(row["northing"])
        z = num(row.get("rl_m"))
        z = z if np.isfinite(z) else float(S.ground(e, n)[0])
        name = str(row["drill_hole_id"]) if in_programme else str(row["design_id"])
        run_id = str(row.get("run_hole_id", name)) if in_programme else ""
        d: dict[str, Any] = {
            "name": name,
            "run_hole_id": run_id,
            "design_id": str(row["design_id"]),
            "region_id": str(row.get("region_id", "")),
            "row": row,
            "programme": in_programme,
            "index": i,
            "pareto": row["design_id"] in pareto_ids,
            "collar": [e, n, z],
            "dip": -abs(float(row["dip_deg"])),
            "length": float(row["planned_depth_m"]),
            # The first programme hole (the best, once renumbered, or the first declared) is the
            # one every drawing shows on top.
            "best": in_programme and i == 0,
        }
        renamed = in_programme and run_id != name
        d["label"] = (
            f"{name} (programme hole {int(num(row.get('programme_rank', i + 1)))}"
            + (f", the run's {run_id}" if renamed else "")
            + f", design {d['design_id']})"
            if in_programme
            else f"{name} (Pareto-optimal option)"
        )
        d["label"] = settings.labels.get(run_id or name, d["label"])
        d.update(collar_azimuths(S, e, n, z, float(row["azimuth_deg"])))
        d["md"], d["e"], d["n"], d["z"] = straight_trace(
            e, n, z, d["azimuth_grid"], d["dip"], d["length"]
        )
        d["values"] = trace_values(S, d["e"], d["n"], d["z"])
        d["mag_points"] = np.c_[d["e"], d["n"], d["z"]]
        # The run's own tables name a programme hole by the run's id, whatever this package calls it.
        own = (
            logs[logs.drill_hole_id.astype(str) == run_id]
            if in_programme and len(logs) and "drill_hole_id" in logs
            else pd.DataFrame()
        )
        d["logs"] = own.sort_values("from_m") if len(own) else own
        key = "drill_hole_id" if in_programme else "design_id"
        wanted = run_id if in_programme else d["design_id"]
        d["grade_intervals"] = _rows_of(grade_intervals, key, wanted)
        d["grade_bins"] = _rows_of(grade_bins, key, wanted)
        d["volume"] = S.volume_by_id.get(d["region_id"])
        # Seeded by the design, so a hole's envelope does not change when holes are renumbered.
        seed = int(S.spec.get("seed", 0)) + int(
            hashlib.sha1(d["design_id"].encode("utf-8")).hexdigest()[:6], 16
        )
        d["paths"], d["path_depths"] = deviation_paths(S, d, seed=seed)
        S.designs.append(d)
    # Labels are keyed by the run's own hole id, which renumbering does not change; a key that
    # names no drawn hole would otherwise be dropped without notice.
    unlabelled = sorted(set(settings.labels) - {d["run_hole_id"] or d["name"] for d in S.designs})
    if unlabelled:
        raise ValueError(f"labels name no drawn hole: {unlabelled}")


def _rows_of(table: pd.DataFrame, key: str, value: str) -> pd.DataFrame:
    return table[table[key].astype(str) == value] if len(table) and key in table else pd.DataFrame()


def renumbered(S: PackageScene, programme: pd.DataFrame) -> pd.DataFrame:
    """The programme in drilling order, renamed by quality when ``renumber_by`` is 'hit'.

    With 'hit' the holes are ordered INITIAL before RESERVE and, within a stage, by the deviated
    hit fraction (the planned hit fraction where the run gives none), then the planned hit
    fraction, then the run's rank; they take the run's prefix and numbering width in that order.
    The run's own id stays in run_hole_id.
    """

    if not len(programme):
        return programme
    programme = programme.copy()
    programme["run_hole_id"] = programme.drill_hole_id.astype(str)
    rank = (
        programme.programme_rank
        if "programme_rank" in programme
        else pd.Series(range(1, len(programme) + 1), index=programme.index)
    )
    programme["run_programme_rank"] = rank
    if S.settings.renumber_by != "hit":
        return programme.sort_values("run_programme_rank")
    planned = pd.to_numeric(programme.hit_fraction, errors="coerce")
    deviated = pd.to_numeric(
        programme.get("deviated_hit_fraction", planned), errors="coerce"
    ).fillna(planned)
    stage = (
        programme.get("stage", pd.Series("INITIAL", index=programme.index))
        .astype(str)
        .str.upper()
        .ne("INITIAL")
        .astype(int)
    )
    order = (
        programme.assign(_stage=stage, _deviated=deviated, _planned=planned)
        .sort_values(
            ["_stage", "_deviated", "_planned", "run_programme_rank"],
            ascending=[True, False, False, True],
        )
        .index
    )
    programme = programme.loc[order]
    first = re.match(r"^(.*?)(\d+)$", str(programme.run_hole_id.iloc[0]))
    prefix, width = (
        (first.group(1), len(first.group(2)))
        if first
        else (S.spec["designs"]["search"].get("hole_id_prefix", "") + "-", 2)
    )
    programme["drill_hole_id"] = [f"{prefix}{k:0{width}d}" for k in range(1, len(programme) + 1)]
    programme["programme_rank"] = range(1, len(programme) + 1)
    return programme


def deviation_paths(S: PackageScene, d: dict, seed: int):
    """Plausible drilled paths of a planned hole: the run's random-walk deviation and set-out
    error."""

    from mining_pipeline.core.drilling.trajectories import DeviationModel, desurvey, deviation_draws

    search = S.spec["designs"]["search"]
    generator = np.random.default_rng(seed)
    draws = int(search.get("deviation_draws", 64))
    md, azimuth, dip = deviation_draws(
        d["azimuth_grid"],
        abs(d["dip"]),
        d["length"],
        DeviationModel(
            float(search.get("sd_azimuth_deg_per_100m", 2.0)),
            float(search.get("sd_dip_deg_per_100m", 1.0)),
        ),
        draws=draws,
        rng=generator,
    )
    collars = np.tile(np.asarray(d["collar"], float), (draws, 1))
    collars[:, :2] += generator.normal(0.0, float(search.get("setout_sd_m", 2.0)), (draws, 2))
    depths = np.r_[np.arange(0.0, d["length"], 5.0), d["length"]]
    paths = desurvey(collars, md, azimuth, dip, depths)
    toe = paths[:, -1, :2]
    d["toe_spread_p90"] = float(np.percentile(np.linalg.norm(toe - toe.mean(axis=0), axis=1), 90))
    return paths, depths


# ---- what each design should cut ---------------------------------------------------------------
def quantiles(row, name):
    return [num(row.get(f"{name}_p{q}")) for q in (10, 50, 90)]


def soil_near(S: PackageScene, geometry, buffer_m: float = 75.0) -> dict[str, dict]:
    if S.soil is None or geometry is None:
        return {}
    area = geometry.buffer(buffer_m)
    inside = S.soil[
        [area.contains(Point(e, n)) for e, n in zip(S.soil.easting, S.soil.northing, strict=True)]
    ]
    out = {}
    for el in S.elements:
        part = inside[(inside.element == el) & inside.value_ppm.notna()]
        if len(part):
            fence = S.soil_fences.get(el, math.nan)
            out[el] = {
                "min": float(part.value_ppm.min()),
                "max": float(part.value_ppm.max()),
                "median": float(part.value_ppm.median()),
                "stations": int(part.sample_id.nunique()),
                "above_fence": int((part.value_ppm > fence).sum()) if np.isfinite(fence) else None,
                "fence": fence,
                "converted": int(part.infill.sum()),
            }
    return out


def soil_words(soil: dict[str, dict]) -> str:
    parts = []
    for el, s in soil.items():
        text = f"{el} {rngv(s['min'], s['max'], 'rho', 'ppm')} (median {fval(s['median'], 'rho')}"
        if s["above_fence"]:
            text += (
                f"; {s['above_fence']} of {s['stations']} stations above the "
                f"{fval(s['fence'], 'rho')} ppm fence"
            )
        elif np.isfinite(s["fence"]):
            text += f"; fence {fval(s['fence'], 'rho')} ppm"
        if s.get("converted"):
            text += f"; {s['converted']} of the stations pXRF converted to the laboratory scale"
        parts.append(text + ")")
    return "; ".join(parts)


def region_footprint(S: PackageScene, cells):
    if not len(cells):
        return None
    e, n, _ = S.grid.centres()
    i, j, _ = np.unravel_index(cells, S.grid.shape)
    half = S.grid.cell / 2
    columns = sorted(set(zip(i.tolist(), j.tolist(), strict=True)))
    return unary_union(
        [box(e[a] - half, n[b] - half, e[a] + half, n[b] + half) for a, b in columns]
    )


def nearest_holes(S: PackageScene, e: float, n: float, count: int = 3) -> list[dict]:
    ranked = sorted(S.holes, key=lambda h: math.hypot(h["e"] - e, h["n"] - n))
    out = []
    for h in ranked[:count]:
        facts = S.hole_facts[h["hole_id"]]
        best = "; ".join(
            f"{el} up to {b['value']:.3g} {S.element_units.get(el, '')} at "
            f"{b['from_m']:.0f}-{b['to_m']:.0f} m"
            for el, b in facts["best"].items()
        )
        out.append(
            {
                "hole": h,
                "distance": math.hypot(h["e"] - e, h["n"] - n),
                "direction": compass(h["e"] - e, h["n"] - n),
                "best": best,
            }
        )
    return out


def design_expectations(S: PackageScene, d: dict) -> None:
    """The predicted intervals of a design and what it should cut, from the run's tables and the
    values along it."""

    row, dip, length, v, md = d["row"], d["dip"], d["length"], d["values"], d["md"]
    half = (md[1] - md[0]) / 2

    def span(a, b):
        return (
            f"{a:.0f}-{b:.0f} m along the hole ({vertical(a, dip):.0f}-{vertical(b, dip):.0f} m "
            "vertical)"
        )

    intervals = []

    def add(a, b, kind, values, statement):
        intervals.append(
            {
                "design": d["name"],
                "run_hole_id": d["run_hole_id"],
                "from_m": round(float(a), 1),
                "to_m": round(float(b), 1),
                "vertical_from_m": round(float(vertical(a, dip)), 1),
                "vertical_to_m": round(float(vertical(b, dip)), 1),
                "kind": kind,
                "values": values,
                "statement": statement,
            }
        )

    d["entry"], d["exit"] = quantiles(row, "entry_m"), quantiles(row, "exit_m")
    d["target_m"] = quantiles(row, "target_m")
    entry, exit_ = d["entry"][1], d["exit"][1]
    zone = (
        (md >= entry) & (md <= exit_)
        if np.isfinite(entry) and np.isfinite(exit_) and exit_ > entry
        else np.zeros(len(md), bool)
    )
    # Quoted IP values are the model's cells the run counts (charge_q, rho_q); a stretch the
    # section reaches whose every cell the run treats as unknown is quoted as not resolved.
    charge, rho, ip_doi = v["charge_q"], v["rho_q"], v["doi_ip_index"]
    reached = np.isfinite(v["chargeability_mv_v"])
    mag_doi = np.nan_to_num(v.get("mag_doi", np.full(len(md), np.nan)), nan=9.0)
    chi = np.where(mag_doi <= S.mag_doi_level, v.get("chi", np.nan), np.nan)
    d["chi_in_doi"] = chi
    volume = d["volume"]
    vname = f"{volume['name']} ({d['region_id']})" if volume else d["region_id"]

    zone_values = []
    if zone.any():
        if np.isfinite(charge[zone]).any():
            zone_values.append(
                f"chargeability {rng(np.nanmin(charge[zone]), np.nanmax(charge[zone]), '.1f', 'mV/V')}"
            )
        elif reached[zone].any():
            zone_values.append("chargeability not resolved")
        if np.isfinite(rho[zone]).any():
            zone_values.append(
                f"resistivity {rngv(np.nanmin(rho[zone]), np.nanmax(rho[zone]), 'rho', 'ohm m')}"
            )
        elif reached[zone].any():
            zone_values.append("resistivity not resolved")
        if np.isfinite(chi[zone]).any():
            zone_values.append(
                f"susceptibility {rngv(np.nanmin(chi[zone]), np.nanmax(chi[zone]), 'chi', 'SI')}"
            )
        zone_values.append(f"persistence up to {np.nanmax(v['persistence'][zone]):.2f}")
        add(
            entry,
            exit_,
            "target zone",
            "; ".join(zone_values),
            f"target volume {vname}, p50 entry to p50 exit; hit fraction "
            f"{num(row.get('hit_fraction')):.2f}, expected {num(row.get('expected_target_m')):.0f} m inside",
        )
    d["zone"] = zone
    d["zone_values"] = zone_values

    # Predicted rock: the run's predicted log for a programme hole, else the geological models
    # along the hole.
    if len(d["logs"]):
        logs = d["logs"]
        class_columns = [
            c for c in logs.columns if c.startswith("class_") and c != "class_outside model"
        ]
        dominant = logs[class_columns].idxmax(axis=1).str.replace("class_", "")
        share = logs[class_columns].max(axis=1)
        rock_source = "the run's predicted log"
        # A bin the geological models do not reach (above their top) carries no class and is left out.
        rock_rows = [
            (float(a), float(b), c, float(s))
            for a, b, c, s in zip(logs.from_m, logs.to_m, dominant, share, strict=True)
            if s > 0
        ]
        target_bins = [(r.from_m, r.to_m) for r in logs.itertuples() if r.target_fraction >= 0.5]
        for a, b in merged_spans(target_bins):
            part = logs[(logs.from_m >= a) & (logs.to_m <= b)]
            add(
                a,
                b,
                "target ground",
                f"target in {rng(part.target_fraction.min(), part.target_fraction.max(), '.0%')} of realisations",
                "the run's predicted log",
            )
    else:
        bins = np.arange(0.0, length, 10.0)
        probs = v["geo_probs"]
        rock_rows = []
        for a in bins:
            sel = (md >= a) & (md < min(a + 10.0, length))
            if sel.any():
                mean = probs[sel].mean(axis=0)
                if mean.max() > 0:
                    rock_rows.append(
                        (
                            float(a),
                            float(min(a + 10.0, length)),
                            S.class_names[int(mean.argmax())],
                            float(mean.max()),
                        )
                    )
        rock_source = "the run's geological models along the hole"
    rocks: list[tuple[float, float, str, float, float]] = []
    for a, b, cls, share in rock_rows:
        if rocks and rocks[-1][2] == cls:
            rocks[-1] = (rocks[-1][0], b, cls, min(rocks[-1][3], share), max(rocks[-1][4], share))
        else:
            rocks.append((a, b, cls, share, share))
    for a, b, cls, lo, hi in rocks:
        unit = S.unit_of_class.get(cls)
        add(
            a,
            b,
            "rock",
            f"{cls.replace('_', ' ')}{f' ({unit})' if unit else ''} in {rng(lo, hi, '.0%')} of geological models",
            rock_source,
        )
    d["rocks"] = rocks

    # Chargeability along the hole in the line's classes; susceptibility in its classes.
    picks = v["ip_pick"][np.isfinite(charge)]
    line = S.ip_lines[int(np.bincount(picks).argmax())] if len(picks) else None
    charge_runs = class_runs(md, charge, [line.weak, line.chargeable], half, length) if line else []
    for a, b, lo, hi, cls in charge_runs:
        assert line is not None
        sel = (md >= a) & (md <= b)
        inside = (
            "; inside the IP depth of investigation"
            if np.all(np.nan_to_num(ip_doi[sel], nan=9.0) <= S.ip_doi_level)
            else ""
        )
        words = ["low", "weakly chargeable", "chargeable"][cls]
        rho_words = (
            rngv(np.nanmin(rho[sel]), np.nanmax(rho[sel]), "rho", "ohm m")
            if np.isfinite(rho[sel]).any()
            else "resistivity not resolved"
        )
        add(
            a,
            b,
            "chargeability",
            f"{rng(lo, hi, '.1f', 'mV/V')}, {rho_words}{inside}",
            f"{line.line_id} 2.5-D IP model, {words}",
        )
    if line is not None:
        for a, b in runs_of(reached & ~np.isfinite(charge), md):
            add(
                max(0.0, a - half),
                min(length, b + half),
                "chargeability",
                "not resolved",
                f"{line.line_id} 2.5-D IP model, cells held at an inversion bound or outside the "
                "electrode spread",
            )
    chi_runs = class_runs(md, chi, CHI_EDGES, half, length)
    for a, b, lo, hi, cls in chi_runs:
        add(
            a,
            b,
            "susceptibility",
            rngv(lo, hi, "chi", "SI"),
            f"3-D magnetic model, {CHI_WORDS[cls]}",
        )
    for r in d["grade_intervals"].itertuples() if len(d["grade_intervals"]) else []:
        add(
            r.from_m,
            r.to_m,
            "grade",
            f"P({r.element} > {r.cutoff:g} {r.unit}) {r.probability_mean:.2f}; expected "
            f"{r.expected_grade:.3g} {r.unit}",
            str(r.statement),
        )
    for el in S.grade_elements:
        p50 = v.get(f"grade:{el}_p50")
        if p50 is None:
            continue
        for a, b in runs_of(np.isfinite(p50), md):
            sel = (md >= a) & (md <= b)
            chance = v[f"grade:{el}_p"][sel]
            add(
                max(0.0, a - half),
                min(length, b + half),
                "grade",
                f"{el} p50 {rng(np.nanmin(p50[sel]), np.nanmax(p50[sel]), '.3f', '%')}; "
                f"P({el} > {S.grade_cutoff[el]:g} %) {rng(np.nanmin(chance), np.nanmax(chance), '.2f')}",
                "grade model (informed cells)",
            )

    # Soil over the target zone and the drilled holes nearest it.
    if zone.any():
        trace = (
            LineString(np.c_[d["e"][zone], d["n"][zone]])
            if zone.sum() > 1
            else Point(d["e"][zone][0], d["n"][zone][0])
        )
        middle = (float(np.mean(d["e"][zone])), float(np.mean(d["n"][zone])))
    else:
        trace = LineString(np.c_[d["e"], d["n"]])
        middle = (float(np.mean(d["e"])), float(np.mean(d["n"])))
    footprint = region_footprint(S, volume["cells"]) if volume else None
    d["soil"] = soil_near(S, unary_union([g for g in (trace, footprint) if g is not None]))
    d["nearest"] = nearest_holes(S, *middle)

    lines, minerals, values_short = [], [], []
    sulphides = [MINERAL_OF[el] for el in S.elements if el in MINERAL_OF]
    if sulphides and zone.any():
        named = (
            ", ".join(sulphides[:-1]) + " and " + sulphides[-1]
            if len(sulphides) > 1
            else sulphides[0]
        )
        text = (
            f"{named} in target volume {vname}: {span(entry, exit_)} (p50 entry to p50 exit; "
            f"p10-p90 entry {d['entry'][0]:.0f}-{d['entry'][2]:.0f} m, exit "
            f"{d['exit'][0]:.0f}-{d['exit'][2]:.0f} m)."
        )
        if zone_values:
            text += f" Along it: {'; '.join(zone_values)}."
        if d["soil"]:
            text += f" Soil over it: {soil_words(d['soil'])}."
        drilled = []
        for el in S.elements:
            best = max(
                (
                    (h["hole_id"], S.hole_facts[h["hole_id"]]["best"][el])
                    for h in S.holes
                    if el in S.hole_facts[h["hole_id"]]["best"]
                ),
                key=lambda item: item[1]["value"],
                default=None,
            )
            if best:
                drilled.append(
                    f"{el} {best[1]['value']:.3g} {S.element_units.get(el, '')} ({best[0]}, "
                    f"{best[1]['from_m']:.0f}-"
                    f"{best[1]['to_m']:.0f} m)"
                )
        if drilled:
            text += f" The area's drilled composites reach {', '.join(drilled)}."
        lines.append(text)
        minerals.append(", ".join(sulphides))
        values_short.append("; ".join(zone_values[:3]))
        if d["soil"]:
            values_short.append(
                "soil "
                + ", ".join(
                    f"{el} {rngv(s['min'], s['max'], 'rho', 'ppm')}" for el, s in d["soil"].items()
                )
            )
    chargeable = [(a, b, lo, hi) for a, b, lo, hi, cls in charge_runs if cls >= 1]
    # Log statements quote the drilled holes nearest the target zone, as the section text lists them.
    nearby = [item["hole"] for item in d["nearest"]]
    pyrite_holes = []
    for h in nearby:
        spans = S.hole_facts[h["hole_id"]]["spans"]
        if "pyrite (Fe)" in spans:
            a, b = spans["pyrite (Fe)"]
            pyrite_holes.append(f"{h['hole_id']} ({a:.0f}-{b:.0f} m)")
    if chargeable and line is not None:
        text = (
            "Pyrite (Fe) with the base-metal sulphides where the hole is chargeable: "
            + "; ".join(
                f"{rng(lo, hi, '.1f', 'mV/V')} at {span(a, b)}" for a, b, lo, hi in chargeable
            )
            + f" ({line.line_id}; chargeable from {line.chargeable:.1f} mV/V, weakly chargeable from "
            f"{line.weak:.1f} mV/V)."
        )
        if pyrite_holes:
            text += f" Pyrite is logged in {', '.join(pyrite_holes)}."
        lines.append(text)
        minerals.append("pyrite (Fe)")
    elif pyrite_holes:
        lines.append(f"Pyrite (Fe), as logged in {', '.join(pyrite_holes)}.")
        minerals.append("pyrite (Fe)")
    oxidised = [
        (h["hole_id"], S.hole_facts[h["hole_id"]]["oxidised_to_m"])
        for h in nearby
        if np.isfinite(S.hole_facts[h["hole_id"]]["oxidised_to_m"])
    ]
    if oxidised:
        deepest = max(oxidised, key=lambda item: item[1])
        md_oxide = min(length, deepest[1] / math.sin(math.radians(abs(dip))))
        text = (
            "Iron oxides (limonite and hematite after pyrite) in the oxidised upper part, to about "
            f"{deepest[1]:.0f} m vertical ({md_oxide:.0f} m along this hole), the depth {deepest[0]} "
            "logs them to"
        )
        others = [f"{h} (to {m:.0f} m)" for h, m in oxidised if h != deepest[0]]
        lines.append(
            text + ("; also logged in " + ", ".join(others) + "." if len(oxidised) > 1 else ".")
        )
        minerals.append(f"limonite-hematite (Fe oxide) to {deepest[1]:.0f} m vertical")
    magnetic = [(a, b, lo, hi) for a, b, lo, hi, cls in chi_runs if cls >= 3]
    if magnetic:
        lines.append(
            "Magnetite (Fe oxide) where the hole is strongly magnetic: "
            + "; ".join(f"{rngv(lo, hi, 'chi', 'SI')} at {span(a, b)}" for a, b, lo, hi in magnetic)
            + "."
        )
        minerals.append("magnetite (Fe oxide)")
    if np.isfinite(chi).any():
        reach = md[np.isfinite(chi)]
        cls = int(np.digitize(np.nanmax(chi), CHI_EDGES))
        lines.append(
            f"Susceptibility {rngv(np.nanmin(chi), np.nanmax(chi), 'chi', 'SI')} ({CHI_WORDS[cls]}) over "
            f"{span(float(reach.min()), float(reach.max()))}, within the magnetic model's depth of "
            "investigation."
        )
    if rocks:
        lines.append(
            "Rock: "
            + "; ".join(
                f"{cls.replace('_', ' ')}{f' ({S.unit_of_class[cls]})' if cls in S.unit_of_class else ''} "
                f"{span(a, b)} ({rng(lo, hi, '.0%')} of models)"
                for a, b, cls, lo, hi in rocks
            )
            + "."
        )
    d["intervals"] = intervals
    d["expect"] = lines
    d["minerals_short"] = "; ".join(minerals)
    d["values_short"] = "; ".join(x for x in values_short if x)
    d["line"] = line
    if volume:
        r = volume["row"]
        sources = ", ".join(volume["sources"]) or "-"
        # A declared hole is scored against the region its specification names, which need not be
        # the ground it was sited for.
        verb = "Scored against" if S.settings.declared else "Test"
        d["purpose"] = (
            f"{verb} target volume {vname}: centred E {r['centroid_easting']:.0f} N "
            f"{r['centroid_northing']:.0f} RL {r['centroid_elevation_m']:.0f} ({volume['depth']:.0f} m "
            f"below ground), {len(volume['cells'])} cells of {S.grid.cell:.0f} m ({r['volume_m3']:,.0f} "
            f"m3), mean persistence {r['persistence_mean']:.2f} (up to {r['persistence_max']:.2f}); "
            f"sources supporting it: {sources}; outlined in {len(volume['carried'])} of the run's "
            f"{len(S.variants)} other {S.sets}."
        )
    else:
        d["purpose"] = "Test the ground along the hole."


def logged_near(S: PackageScene) -> list[tuple[dict, str]]:
    """The drilled holes that get log pages, nearest the targets first, with where each lies.

    With no target, every drilled hole of the run's extent gets its log, west to east.
    """

    near = []
    for h in S.holes:
        if not S.volumes:
            near.append((h, "", h["e"]))
            continue

        def distance(v, h=h):
            return math.hypot(
                h["e"] - v["row"]["centroid_easting"], h["n"] - v["row"]["centroid_northing"]
            )

        closest = min(S.volumes, key=distance)
        if distance(closest) <= S.settings.log_radius_m:
            de = h["e"] - closest["row"]["centroid_easting"]
            dn = h["n"] - closest["row"]["centroid_northing"]
            where = f"{distance(closest):.0f} m {compass(de, dn)} of {closest['name']}"
            near.append((h, where, distance(closest)))
    if not near and S.holes:
        near = [(h, "", 0.0) for h in S.holes[:3]]
    return [(h, where) for h, where, _ in sorted(near, key=lambda item: item[2])]
