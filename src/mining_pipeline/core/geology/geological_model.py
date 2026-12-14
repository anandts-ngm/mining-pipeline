"""Implicit 3-D geological model of the survey block, built with GemPy from what is mapped and drilled.

The Leapfrog step of the chain: the mapped units and their contacts, the ground surface, and
the lithology logged in the historical holes become one implicit model whose units fill the
volume under the block. Contacts are sampled along the mapped unit boundaries at the ground
elevation; orientations are derived from the contact trend with an assumed dip (steep for
intrusive contacts, flat for cover and unconformities) because no structural measurement
is ingested by this model; qualified available logs constrain the cover base, and contacts
between mapped units logged in holes, when supplied, are points on the bedrock surfaces.

So little is measured that most of the volume is assumption, and the products have to say
which parts. Every unit records its age as the chart interval its legend names (or unknown),
why it sits where it does in the stack, its relation, its assumed orientation and its reach.
When enabled, an assumption ensemble varies dips, overlapping-age unit orders, contact
positions, reach, cover thickness and whether a candidate intrusion is a sheet. The share of
computed alternatives that retain each cell's unit is written beside the base model. Without
logged contacts the bedrock surfaces use no drill data, so the bedrock drill check is
independent; with them it is independent only at holes that supplied none. Qualified cover
predictions can be checked with each logged location withheld. The manifest records which
checks and alternatives were actually computed. The model is an interpretation aid, not a
geological fact.
"""

from __future__ import annotations

import dataclasses
import json
import math
import re
import unicodedata
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.geology import chronostratigraphy
from mining_pipeline.core.geology.gempy_solve import compute as _compute
from mining_pipeline.core.geology.gempy_solve import hex_colour as _hex
from mining_pipeline.core.geology.measured_orientations import (
    MEASURED,
    orientation_record,
    replace_assumed,
)
from mining_pipeline.core.geostatistics import wendland

GEOMODEL_SUFFIX = "_Phase11_Geological_Model_v01"
BEDROCK_SUFFIX = "_Phase11_Geological_Model_Bedrock_v01"
CONTACT_LAYER = "geomodel_contact_point"
ORIENTATION_LAYER = "geomodel_orientation"
UNIT_TABLE = "geomodel_unit"
DRILL_CHECK_TABLE = "geomodel_drill_check"
SURFACE_LAYER = "geomodel_surface"
#: Source of a contact point logged in a hole rather than mapped at the ground.
LOGGED_CONTACT_SOURCE = "drill log"
CAVEAT = (
    "GemPy implicit interpretation from supplied mapped geology and surface elevations. "
    "Contact trends define orientations with assumed dips; unit ages or declared kind "
    "assumptions define stacking. Bedrock units use erosional relations; eligible logged "
    "constraints, if supplied, affect cover, and logged unit contacts, if supplied, are points "
    "on the bedrock surfaces. Computed assumption-scenario agreement measures "
    "sensitivity, not probability. This model does not establish unique geology, mineralization "
    "or economic viability; provisional, not production-accepted."
)

#: Where a unit whose age the map does not give sits in the stack: an assumption by kind (cover
#: on top, then intrusions, volcanics, sediments), recorded as such on every unit it is used for.
KIND_STACK_AGE_MA = {"cover": 1.0, "intrusive": 200.0, "volcanic": 300.0, "sediment": 400.0}
COVER_TOKENS = ("дөрөвдөгч", "quaternary", "alluvi", "хурдас")
INTRUSIVE_TOKENS = (
    "интрузив",
    "боржин",
    "гранит",
    "гранодиорит",
    "granodiorite",
    "granite",
    "сиенит",
    "syenite",
    "диорит",
    "diorite",
    "интрузи",
    "лампрофир",
    "lamprophyr",
    "порфирит",
    "porphyrite",
)
VOLCANIC_TOKENS = ("туф", "лав", "tuff", "lava", "volcan", "вулкан", "липарит", "дацит", "андезит")
CODE_COLUMNS = ("Индекс", "utga_code", "code", "unit", "index", "Name")
AGE_COLUMNS = ("age_value", "age", "period")
DESCRIPTION_COLUMNS = ("utga_description", "lithology_description", "lithology", "description")

#: Log-description tokens (Russian, Mongolian) that classify a drilled interval.
LOG_COVER_TOKENS = (
    "отложен",
    "элюви",
    "делюви",
    "почв",
    "рыхл",
    "глинист",
    "щебнист",
    "латерит",
    "суглин",
    "тунамал",
    "хурдас",
    "элсэнцэр",
)
LOG_INTRUSIVE_TOKENS = (
    "гранодиорит",
    "диорит",
    "сиенит",
    "гранит",
    "порфир",
    "лампрофир",
    "боржин",
)
LOG_SEDIMENT_TOKENS = (
    "песчаник",
    "алевролит",
    "сланец",
    "сланц",
    "аргиллит",
    "известняк",
    "конгломерат",
    "занар",
    "элсэн чулуу",
)
LOG_VOLCANIC_TOKENS = ("лав", "туф", "липарит", "дацит", "андезит", "риодацит")
ICS_COLOUR_COLUMNS = ("ICS_color", "ICS_colour", "ics_color")
LEGEND_COLOUR_COLUMNS = ("legend_color", "legend_colour", "color", "colour")
UNIT_COLOURS = {
    "cover": (0.95, 0.90, 0.60),
    "intrusive": (0.85, 0.35, 0.35),
    "volcanic": (0.55, 0.75, 0.45),
    "sediment": (0.45, 0.60, 0.85),
}


@dataclass(frozen=True)
class ModelSettings:
    #: 50 m cells: a 5 km block solves in under a minute once the contacts are sampled at spacing.
    cell_m: float = 50.0
    #: GemPy engine backend. ``pytorch`` (float64) evaluates the same kernels across every core:
    #: on the Zuun block it gave an identical unit grid in 10.5 s against 47.0 s with ``numpy``.
    engine_backend: str = "pytorch"
    margin_m: float = 500.0
    #: Modelled depth below the lowest ground in the block.
    depth_m: float = 600.0
    contact_spacing_m: float = 100.0
    orientation_spacing_m: float = 400.0
    intrusive_dip_deg: float = 80.0
    unconformity_dip_deg: float = 10.0
    #: Dip direction of an unconformity, degrees clockwise from north (assumed: north).
    unconformity_dip_azimuth_deg: float = 0.0
    #: Nugget for a hard contact (units mapped side by side) and a soft one (a unit's edge that
    #: is only where the cover happens to end).
    hard_nugget: float = 1e-5
    soft_nugget: float = 1e-2
    min_contact_points: int = 4
    #: Point budget per unit: the kriging system is cubic in its size, so a few hundred
    #: well-spread points per unit solve in seconds where thousands take ten minutes.
    max_contacts_per_unit: int = 250
    max_orientations_per_unit: int = 30
    #: The cover is a layer under the ground, not an implicit surface: zero thick at its mapped
    #: edge, growing one metre per ``cover_taper`` metres inward up to the assumed thickness, and
    #: pulled to the logged thickness within ``log_influence_m`` of every hole with a log.
    cover_thickness_m: float = 15.0
    cover_taper: float = 5.0
    log_influence_m: float = 300.0
    #: Numerical qualification budgets, not observational uncertainty or physical cover bounds.
    log_condition_limit: float = 1e8
    log_amplification_limit: float = 10.0
    #: A bedrock unit is modelled only within this horizontal distance of its own outcrop (or
    #: half its outcrop diameter, whichever is larger); beyond it the field is extrapolation.
    reach_m: float = 500.0
    reach_factor: float = 1.0
    #: Alternative assumptions the model is rebuilt under, each one a choice a geologist would
    #: still accept for this map, so that the products can say which parts of the volume follow
    #: from the mapped data and which from one assumption. ``scenarios=False`` builds one model.
    scenarios: bool = True
    scenario_intrusive_dips_deg: tuple[float, ...] = (65.0, 90.0)
    #: (dip, dip direction) pairs for unconformities: flat, and the assumed dip reversed.
    scenario_unconformities: tuple[tuple[float, float], ...] = ((0.0, 0.0), (10.0, 180.0))
    scenario_reach_factors: tuple[float, ...] = (0.5, 2.0)
    scenario_cover_factors: tuple[float, ...] = (0.5, 2.0)
    #: Neighbouring units whose ages overlap or are unknown are tried the other way round, at
    #: most this many pairs, youngest first.
    max_order_scenarios: int = 3
    #: Positional uncertainty of a mapped contact: 0.5 mm at the 1:50 000 map scale.
    contact_position_sd_m: float = 25.0
    #: ``one_at_a_time`` names the effect of each assumption; ``joint`` samples all of them
    #: together (a Latin hypercube over the ranges below), which is what weighting the models
    #: against drill logs needs: a realisation has to be a complete set of assumptions.
    scenario_sampling: str = "one_at_a_time"
    scenario_samples: int = 64
    scenario_seed: int = 0
    scenario_intrusive_dip_range_deg: tuple[float, float] = (55.0, 90.0)
    #: Reach and cover factors are sampled log-uniformly: halving and doubling are equally likely.
    scenario_reach_factor_range: tuple[float, float] = (0.5, 2.0)
    scenario_cover_factor_range: tuple[float, float] = (0.5, 2.0)
    #: Chance that each pair of neighbouring units with overlapping ages is swapped.
    scenario_order_swap_probability: float = 0.5
    #: Intrusive units that may be a gently dipping sheet (a subvolcanic cap or a sill) rather
    #: than a steep-walled body: a competing explanation of the same outcrop, sampled jointly.
    sheet_candidates: tuple[str, ...] = ()
    #: The units this model builds as sheets: each one's mapped contacts are the base of a layer
    #: dipping ``sheet_dip_deg`` towards ``sheet_dip_azimuth_deg``, the unit lying above it.
    sheet_units: tuple[str, ...] = ()
    sheet_dip_deg: float = 15.0
    sheet_dip_azimuth_deg: float = 0.0
    scenario_sheet_probability: float = 0.5
    scenario_sheet_dip_range_deg: tuple[float, float] = (0.0, 30.0)
    #: Measured attitudes of these types within this distance of a contact's orientation point
    #: replace its assumed dip (``measured_orientations``); an intrusion takes only contacts.
    measured_orientation_radius_m: float = 250.0
    measured_orientation_types: tuple[str, ...] = ("bedding", "contact")
    measured_intrusive_types: tuple[str, ...] = ("contact",)

    def __post_init__(self):
        if not math.isfinite(self.log_influence_m) or self.log_influence_m <= 0:
            raise ValueError("cover influence radius must be positive and finite")
        if not math.isfinite(self.log_condition_limit) or self.log_condition_limit < 1:
            raise ValueError("cover covariance condition limit must be finite and at least one")
        if not math.isfinite(self.log_amplification_limit) or self.log_amplification_limit < 1:
            raise ValueError(
                "cover interpolation amplification limit must be finite and at least one"
            )
        if (
            self.cover_thickness_m < 0
            or not math.isfinite(self.cover_thickness_m)
            or not math.isfinite(self.cover_taper)
            or self.cover_taper <= 0
        ):
            raise ValueError(
                "mapped cover thickness must be finite/nonnegative and its taper positive"
            )


@dataclass(frozen=True)
class UnitSpec:
    code: str
    key: str
    name: str
    kind: str
    #: Midpoint of the unit's chart interval; NaN when the map gives no recognisable age.
    age_ma: float
    colour: tuple[float, float, float]
    description: str = ""
    colour_source: str = "kind default"
    #: The age text as the map gives it, the chart term(s) it was read as, and the chart
    #: interval (younger, older) in Ma; ``None`` when unknown.
    age_source: str = ""
    age_term: str = ""
    age_interval_ma: tuple[float, float] | None = None
    age_uncertainty_ma: float | None = None
    age_uncertainty_basis: str = ""
    #: Why the unit sits where it does in the stack: its interval, or an assumption by kind.
    stack_basis: str = ""
    #: Where the map's polygons of this code disagree on description or age, every variant
    #: (description, age text, kind, area in the block, the rows giving it); empty otherwise.
    variants: tuple[dict[str, Any], ...] = field(default=(), compare=False)

    @property
    def age_label(self) -> str:
        if self.age_uncertainty_ma is not None:
            return (
                f"{self.age_ma:g} +/- {self.age_uncertainty_ma:g} Ma ({self.age_uncertainty_basis})"
            )
        if self.age_interval_ma is not None:
            younger, older = self.age_interval_ma
            return f"{self.age_term}, {older:g}-{younger:g} Ma"
        if math.isfinite(self.age_ma):
            # A model written before ages became intervals carries one representative age.
            return f"{self.age_ma:g} Ma (representative)"
        return "age unknown"


@dataclass(frozen=True)
class GeologicalModel:
    units: tuple[UnitSpec, ...]
    contacts: Any
    orientations: Any
    drill_check: Any
    manifest: dict[str, Any]
    geopackage: Path | None = None
    voxels: Path | None = None
    bedrock: Path | None = None
    surfaces: tuple[tuple[str, Path], ...] = ()
    manifest_path: Path | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)
    fault_surfaces: tuple[tuple[str, Path], ...] = ()

    @property
    def outputs(self) -> tuple[Path, ...]:
        paths = [p for p in (self.geopackage, self.voxels, self.bedrock, self.manifest_path) if p]
        paths.extend(path for _key, path in (*self.surfaces, *self.fault_surfaces))
        return tuple(paths)


# --------------------------------------------------------------------------- classification


def _column(frame, candidates) -> str | None:
    lookup = {str(c).casefold(): c for c in frame.columns}
    for name in candidates:
        if name.casefold() in lookup:
            return lookup[name.casefold()]
    return None


def read_unit_age(text):
    """``(interval, term)`` for an age text: a chart term, an explicit ``N Ma``, or ``(None, "")``."""

    reading = chronostratigraphy.read_age(text)
    if reading is not None:
        return reading.interval_ma, reading.term
    numeric = chronostratigraphy.read_numeric_age(text)
    if numeric is not None:
        return numeric.interval_ma, numeric.term
    return None, ""


def classify_unit(code: str, description: str, age_text: str = "") -> str:
    """cover, intrusive, volcanic or sediment, from the description first, then the code."""

    text = f"{description} {age_text}".casefold()
    code_text = str(code)
    # Only a capital Q is the Quaternary index; a lower-case q prefixes quartz-bearing rocks
    # (qπ quartz porphyry, qδπ quartz diorite porphyrite) in the same legends.
    if code_text.startswith("Q") or any(t in text for t in COVER_TOKENS[:2]):
        return "cover"
    volcanic_at = min((text.find(t) for t in VOLCANIC_TOKENS if t in text), default=-1)
    sediment_at = min((text.find(t) for t in LOG_SEDIMENT_TOKENS if t in text), default=-1)
    if volcanic_at >= 0 and not any(t in text for t in ("интрузив", "intrusi")):
        # A description that names its sediments first is a sedimentary unit with volcanics.
        if sediment_at < 0 or volcanic_at < sediment_at:
            return "volcanic"
        return "sediment"
    if any(t in text for t in INTRUSIVE_TOKENS) or "γ" in code_text:
        return "intrusive"
    return "sediment"


def _hex_colour(text) -> tuple[float, float, float] | None:
    match = re.fullmatch(r"#?([0-9A-Fa-f]{6})", str(text or "").strip())
    if not match:
        return None
    digits = match.group(1)
    return tuple(int(digits[i : i + 2], 16) / 255.0 for i in (0, 2, 4))  # ty: ignore[invalid-return-type]


def ics_period_colour(age_text) -> tuple[float, float, float] | None:
    """The ICS chart colour of the youngest term named in ``age_text``, or None."""

    reading = chronostratigraphy.read_age(age_text)
    return _hex_colour(reading.colour) if reading is not None and reading.colour else None


def unit_colour(group, geology, kind: str, age_text: str):
    """``(colour, source)``: the layer's ICS colour, else its legend colour, else the ICS period."""

    for columns, source in (
        (ICS_COLOUR_COLUMNS, "ICS_color column (ICS chart, CGMW)"),
        (LEGEND_COLOUR_COLUMNS, "legend_color column (report legend)"),
    ):
        column = _column(geology, columns)
        if column is None:
            continue
        for value in group[column]:
            colour = _hex_colour(value)
            if colour is not None:
                return colour, source
    colour = ics_period_colour(age_text)
    if colour is not None:
        return colour, "ICS chart colour of the period (CGMW)"
    return UNIT_COLOURS[kind], "kind default"


def _key_slug(code: str) -> str:
    replacements = {"γ": "g", "π": "p", "δ": "d", "₁": "1", "₂": "2", "₃": "3", "₄": "4"}
    text = "".join(replacements.get(ch, ch) for ch in str(code))
    return re.sub(r"[^A-Za-z0-9]+", "", text)


def unit_keys(codes) -> dict[str, str]:
    """A file-name-safe key per unit code, readable where it can be and never shared.

    The key names the unit's surface file and its entry in the voxel block, so it must be ASCII
    and distinct even on a case-insensitive file system: ``J₂-₃``, ``J2-3`` and ``J23`` all slug
    to ``J23``, and ``D2`` and ``d2`` name one file on Windows. A code keeps its readable slug
    when no other code in the set shares it (ignoring case); colliding codes, and codes with
    nothing ASCII to keep, take a suffix from a hash of the full code. The map therefore depends
    on the codes alone, never on the order the polygons arrive in.
    """

    import hashlib
    from collections import Counter

    slugs = {str(code): _key_slug(code) for code in codes}
    taken = Counter(slug.casefold() for slug in slugs.values())
    keys = {}
    for code, slug in slugs.items():
        if slug and taken[slug.casefold()] == 1:
            keys[code] = slug
        else:
            keys[code] = f"{slug or 'unit'}_{hashlib.sha1(code.encode('utf-8')).hexdigest()[:6]}"
    if len({key.casefold() for key in keys.values()}) != len(keys):
        raise ValueError(
            f"geological unit codes do not map to distinct keys: {sorted(keys.items())}"
        )
    return keys


def classify_log(description) -> str:
    """cover, intrusive, sediment, volcanic or unknown for one logged interval."""

    text = str(description or "").casefold()
    if not text.strip() or text.startswith("гүний хил") or text.startswith("nan"):
        return "unknown"
    if any(t in text for t in LOG_COVER_TOKENS) and not any(
        t in text for t in LOG_INTRUSIVE_TOKENS
    ):
        return "cover"
    if any(t in text for t in LOG_INTRUSIVE_TOKENS):
        return "intrusive"
    if any(t in text for t in LOG_VOLCANIC_TOKENS):
        return "volcanic"
    if any(t in text for t in LOG_SEDIMENT_TOKENS):
        return "sediment"
    return "unknown"


#: Two logged intervals adjoin where one ends within this distance of the next one's start: one
#: centimetre, finer than any depth a log records (judgement), so only adjoining intervals do.
LOG_ADJOINING_M = 0.01


def hole_summary(intervals) -> dict[str, Any]:
    """Cover along the hole and first bedrock class of one hole's log, top down.

    The cover's base is ``logged`` only where the log runs without a break from the collar
    through classified cover (or none) to its first classified rock: rock logged from the collar
    is confirmed exposure. Where the log starts below the collar, skips a stretch, or reaches its
    first rock through an interval it cannot classify, the base lies somewhere between the last
    cover reached without a break and the first rock (``bracketed``, ``cover_min_m`` to
    ``cover_max_m``), which pins nothing.
    """

    rows = intervals.sort_values("from_m").to_dict("records")
    cover_to = 0.0
    reached = 0.0
    continuous = True
    bedrock = "unknown"
    bedrock_from = float("nan")
    for row in rows:
        start = float(row.get("from_m") or 0.0)
        end = float(row.get("to_m") or start)
        if abs(start - reached) > LOG_ADJOINING_M:
            continuous = False
        reached = max(reached, end)
        kind = classify_log(row.get("description"))
        if kind == "cover":
            if continuous:
                cover_to = end
            continue
        if kind == "unknown":
            continuous = False
            continue
        bedrock = kind
        bedrock_from = start
        break
    logged = bedrock != "unknown" and continuous
    return {
        "cover_thickness_m": cover_to if logged else float("nan"),
        "bedrock_class": bedrock,
        "bedrock_from_m": bedrock_from,
        "cover_contact": "logged" if logged else "bracketed",
        "cover_min_m": cover_to,
        "cover_max_m": bedrock_from,
    }


# --------------------------------------------------------------------------- inputs


def _unit_variants(code: str, rows, description_columns, age_column):
    """One code's polygons ordered by what they say, and the variants of what they say.

    A map can give one code different descriptions or ages in different polygons. The order
    of the rows in the file carries no geological information, so it must not choose which
    one describes the unit: the variant covering the largest mapped area inside the block
    does (ties by its text), and its rows come first, largest first, so every first-row
    reading (name, colour) follows it too. Every variant is returned with the rows giving it,
    so a conflict is reported, not hidden. The largest-area rule is a judgement standing in
    for a reviewed code-to-unit legend, which the map does not supply."""

    def text(row, column) -> str:
        value = row[column]
        return "" if value is None or value != value else str(value)

    area = rows.geometry.area
    variant_of = {
        label: (
            " ".join(text(row, column) for column in description_columns),
            text(row, age_column) if age_column else "",
        )
        for label, row in rows.iterrows()
    }
    totals: dict[tuple[str, str], float] = {}
    for label, variant in variant_of.items():
        totals[variant] = totals.get(variant, 0.0) + float(area[label])
    ranked = sorted(totals, key=lambda variant: (-totals[variant], variant))
    rank = {variant: i for i, variant in enumerate(ranked)}
    order = sorted(
        rows.index, key=lambda label: (rank[variant_of[label]], -float(area[label]), str(label))
    )
    variants = [
        {
            "description": description,
            "age": age,
            "kind": classify_unit(code, description, age),
            "area_ha": round(totals[(description, age)] / 1e4, 4),
            # The map's own row labels, as plain numbers or text for the manifest.
            "rows": sorted(
                (
                    label.item() if hasattr(label, "item") else label
                    for label, v in variant_of.items()
                    if v == (description, age)
                ),
                key=str,
            ),
        }
        for description, age in ranked
    ]
    return rows.loc[order], variants


def prepare_units(geology, extent):
    """Dissolve the mapped polygons inside the extent into one record per unit, youngest first."""

    import geopandas as gpd
    from shapely.geometry import box

    code_column = _column(geology, CODE_COLUMNS)
    if code_column is None:
        raise ValueError("geology needs a unit code column (Индекс, utga_code, code or unit)")
    age_column = _column(geology, AGE_COLUMNS)
    description_columns = [c for c in DESCRIPTION_COLUMNS if _column(geology, (c,))]
    window = box(*extent[:4])
    frame = geology[geology.intersects(window)].copy()
    frame["geometry"] = frame.geometry.intersection(window)
    frame = frame[~frame.geometry.is_empty]
    # One code typed composed in one polygon and decomposed in the next is one unit.
    frame[code_column] = frame[code_column].map(
        lambda value: unicodedata.normalize("NFC", value) if isinstance(value, str) else value
    )
    groups = list(frame.groupby(code_column))
    keys = unit_keys(str(code) for code, _group in groups)
    units: list[UnitSpec] = []
    dissolved = []
    stack_ages: list[float] = []
    for code, rows in groups:
        group, variants = _unit_variants(str(code), rows, description_columns, age_column)
        geometry = group.geometry.union_all()
        description, age_text = variants[0]["description"], variants[0]["age"]
        kind = variants[0]["kind"]
        colour, colour_source = unit_colour(group, geology, kind, age_text)
        interval, term = read_unit_age(age_text)
        numeric = chronostratigraphy.read_numeric_age(age_text)
        if interval is not None:
            age = 0.5 * (interval[0] + interval[1])
            stack_age = age
            stack_basis = (
                f"{term}; explicit numerical age stated by the source"
                if numeric is not None
                else f"age {term} ({interval[1]:g}-{interval[0]:g} Ma, {chronostratigraphy.CHART})"
            )
        elif numeric is not None:
            age = numeric.central_ma
            stack_age = age
            stack_basis = "representative stated central age; stated uncertainty is retained, not interpreted as hard bounds"
        else:
            age = float("nan")
            stack_age = KIND_STACK_AGE_MA[kind]
            stack_basis = (
                f"age unknown (map age text: {age_text!r}); stacked as if {stack_age:g} Ma by "
                "kind (assumed: cover above intrusive above volcanic above sediment)"
            )
        stack_ages.append(stack_age)
        units.append(
            UnitSpec(
                code=str(code),
                key=keys[str(code)],
                name=str(group[_column(geology, ("utga_description", "Name", "name"))].iloc[0])
                if _column(geology, ("utga_description", "Name", "name"))
                else str(code),
                kind=kind,
                age_ma=float(age),
                colour=colour,
                description=description[:300],
                colour_source=colour_source,
                age_source=age_text,
                age_term=term,
                age_interval_ma=interval,
                age_uncertainty_ma=numeric.uncertainty_ma if numeric else None,
                age_uncertainty_basis=numeric.uncertainty_basis if numeric else "",
                stack_basis=stack_basis,
                variants=tuple(variants) if len(variants) > 1 else (),
            )
        )
        dissolved.append({"code": str(code), "geometry": geometry})
    order = sorted(range(len(units)), key=lambda i: (stack_ages[i], units[i].kind != "cover"))
    units = [units[i] for i in order]
    polygons = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [dissolved[i] for i in order], geometry="geometry", crs=geology.crs
    )
    # Two units of one period share an ICS colour; the later one is shaded so both read.
    seen: dict[tuple[float, float, float], int] = {}
    coloured = []
    for unit in units:
        n = seen.get(unit.colour, 0)
        seen[unit.colour] = n + 1
        base = np.array(unit.colour)
        colour = tuple(float(v) for v in np.clip(base * (1.0 - 0.18 * n), 0.05, 0.98))
        coloured.append(dataclasses.replace(unit, colour=colour))
    return tuple(coloured), polygons


def sample_contacts(units, polygons, terrain_of, settings: ModelSettings = ModelSettings()):
    """Contact points along every shared bedrock boundary, assigned to the younger unit's surface.

    The cover is not an implicit surface (it is a thickness layer, see
    :class:`CoverModel`), so a boundary with the cover gives the bedrock unit a soft
    point only: under the cover that unit may well continue.
    """

    import pandas as pd
    import shapely

    by_code = {unit.code: unit for unit in units}
    rank = {unit.code: index for index, unit in enumerate(units)}
    rows: list[dict[str, Any]] = []
    soft_rows: list[dict[str, Any]] = []
    codes = list(polygons["code"])
    for i, code_a in enumerate(codes):
        for j, code_b in enumerate(codes):
            if j <= i:
                continue
            shared = polygons.geometry.iloc[i].boundary.intersection(
                polygons.geometry.iloc[j].boundary
            )
            if shared.is_empty or shared.length <= 0:
                continue
            younger, older = (code_a, code_b) if rank[code_a] < rank[code_b] else (code_b, code_a)
            # Merge the shared boundary first: two points per micro-segment of a digitised
            # line would pile hundreds of near-duplicates onto a short contact.
            for line in _lines(shapely.line_merge(shared)):
                if line.length < 20.0:
                    continue
                count = max(1, int(round(line.length / settings.contact_spacing_m)))
                for chainage in (np.arange(count) + 0.5) * (line.length / count):
                    point = line.interpolate(chainage)
                    entry = {
                        "easting": float(point.x),
                        "northing": float(point.y),
                        "younger": younger,
                        "older": older,
                    }
                    if by_code[younger].kind == "cover":
                        if rank[older] < len(units) - 1:
                            soft_rows.append(
                                {
                                    **entry,
                                    "unit": older,
                                    "nugget": settings.soft_nugget,
                                    "basis": f"mapped edge of {older} where the {younger} cover starts (soft; the contact continues under the cover)",
                                }
                            )
                    else:
                        rows.append(
                            {
                                **entry,
                                "unit": younger,
                                "nugget": settings.hard_nugget,
                                "basis": f"mapped contact of {younger} against {older}",
                            }
                        )
    # An outcrop edge against the cover is not a contact: an intrusion continues underneath, so
    # only an intrusion without any mapped bedrock contact falls back to its outcrop edge. A
    # stratified unit keeps its edge softly: its base under the cover is unknown either way.
    hard_counts: dict[str, int] = {}
    for row in rows:
        hard_counts[row["unit"]] = hard_counts.get(row["unit"], 0) + 1
    # A sheet's base under the cover is as unknown as a stratified unit's, so it keeps its edge.
    rows.extend(
        row
        for row in soft_rows
        if by_code[row["unit"]].kind != "intrusive"
        or row["unit"] in settings.sheet_units
        or hard_counts.get(row["unit"], 0) < settings.min_contact_points
    )
    if not rows:
        return pd.DataFrame(
            columns=["easting", "northing", "elevation_m", "unit", "nugget", "basis", "source"]
        )
    frame = pd.DataFrame(rows)
    frame["elevation_m"] = np.asarray(
        terrain_of(frame["easting"].to_numpy(float), frame["northing"].to_numpy(float)), dtype=float
    )
    frame = frame[np.isfinite(frame["elevation_m"])]
    frame["source"] = "geology map"
    # The oldest unit is the basement: it has no surface of its own.
    basement = units[-1].code
    frame = frame[frame["unit"] != basement]
    return frame.drop_duplicates(subset=["easting", "northing", "unit"]).reset_index(drop=True)


def _lines(geometry):
    if geometry.geom_type == "LineString":
        return [geometry]
    if geometry.geom_type in {"MultiLineString", "GeometryCollection"}:
        out = []
        for part in geometry.geoms:
            out.extend(_lines(part))
        return out
    return []


@dataclass(frozen=True)
class CoverModel:
    """Cover thickness: an assumed taper under the mapped cover, corrected towards the logs.

    Cover is a layer under the ground rather than its own implicit surface. A thin surficial
    unit modelled as a surface, pinned at zero on high and low edges alike, comes out as a
    smoothed terrain that puts cover on the hills and none in the valleys.

    The baseline is zero at the mapped cover edge and grows one metre per ``cover_taper`` metres
    inward up to ``cover_thickness_m``. Each logged hole contributes its residual (logged minus
    baseline at the hole); the residuals are simple-kriged with a compact Wendland kernel of
    radius ``log_influence_m``. A qualified solve honours each accepted location, blends holes
    and fades continuously to the baseline at the radius. Contradictory colocated records are
    retained but withheld from constraints. Independent neighbouring observations are preserved;
    excessive covariance conditioning or interpolation-weight amplification makes their estimate
    unqualified. This is a numerical assessment, not a measured log uncertainty. Solver-only
    fallback to the mapped baseline remains explicitly unsupported within the affected influence.
    """

    bodies: tuple
    pins: np.ndarray  # (n, 3): easting, northing, residual in metres
    settings: ModelSettings
    observations: tuple[dict, ...] = ()
    withheld_pins: np.ndarray = field(default_factory=lambda: np.zeros((0, 3)))
    issues: tuple[dict, ...] = ()

    def baseline_at(self, eastings, northings) -> np.ndarray:
        import shapely

        x = np.asarray(eastings, dtype=float).ravel()
        y = np.asarray(northings, dtype=float).ravel()
        thickness = np.zeros(x.shape)
        for body in self.bodies:
            inside = shapely.contains_xy(body, x, y)
            if not inside.any():
                continue
            edge = shapely.distance(body.boundary, shapely.points(x[inside], y[inside]))
            thickness[inside] = np.maximum(
                thickness[inside],
                np.minimum(self.settings.cover_thickness_m, edge / self.settings.cover_taper),
            )
        return thickness

    def _kernel(self, x, y, pins) -> np.ndarray:
        distance = np.hypot(x[:, None] - pins[None, :, 0], y[:, None] - pins[None, :, 1])
        return wendland(distance, self.settings.log_influence_m)

    def _system(self, pins) -> np.ndarray:
        return self._kernel(pins[:, 0], pins[:, 1], pins)

    @cached_property
    def condition_number(self) -> float:
        return float(np.linalg.cond(self._system(self.pins))) if len(self.pins) else 1.0

    @cached_property
    def _inverse(self) -> np.ndarray | None:
        if (
            not math.isfinite(self.condition_number)
            or self.condition_number > self.settings.log_condition_limit
        ):
            return None
        return (
            np.linalg.solve(self._system(self.pins), np.eye(len(self.pins)))
            if len(self.pins)
            else np.zeros((0, 0))
        )

    def _correction(self, x, y, pins) -> np.ndarray:
        if not len(pins):
            return np.zeros(x.shape)
        if pins is self.pins:
            if self._inverse is None:
                return np.zeros(x.shape)
            weights = self._inverse @ pins[:, 2]
        else:
            system = self._system(pins)
            condition = float(np.linalg.cond(system))
            if not math.isfinite(condition) or condition > self.settings.log_condition_limit:
                return np.zeros(x.shape)
            weights = np.linalg.solve(system, pins[:, 2])
        return self._kernel(x, y, pins) @ weights

    def thickness_at(self, eastings, northings) -> np.ndarray:
        x = np.asarray(eastings, dtype=float).ravel()
        y = np.asarray(northings, dtype=float).ravel()
        return np.maximum(self.baseline_at(x, y) + self._correction(x, y, self.pins), 0.0)

    def support_at(self, eastings, northings) -> np.ndarray:
        """Qualified normalized covariance support, not physical measurement confidence."""

        x = np.asarray(eastings, dtype=float).ravel()
        y = np.asarray(northings, dtype=float).ravel()
        if not len(self.pins) or self._inverse is None:
            return np.zeros(x.shape)
        k = self._kernel(x, y, self.pins)
        solved = self._inverse @ k.T
        return np.clip(np.sum(k.T * solved, axis=0), 0.0, 1.0) * self.qualified_at(x, y)

    def qualified_at(self, eastings, northings) -> np.ndarray:
        """No decision support where a constraint conflict or unstable interpolation reaches."""

        x = np.asarray(eastings, dtype=float).ravel()
        y = np.asarray(northings, dtype=float).ravel()
        qualified = np.isfinite(x) & np.isfinite(y)
        if len(self.withheld_pins):
            qualified &= ~np.any(self._kernel(x, y, self.withheld_pins) > 0, axis=1)
        if len(self.pins):
            k = self._kernel(x, y, self.pins)
            if self._inverse is None:
                qualified &= ~np.any(k > 0, axis=1)
            else:
                # L1 interpolation weights bound amplification of an error in any input log.
                # This limit withholds support; it never clips a predicted physical thickness.
                weights = k @ self._inverse
                qualified &= (
                    np.sum(np.abs(weights), axis=1) <= self.settings.log_amplification_limit
                )
                raw = self.baseline_at(x, y) + weights @ self.pins[:, 2]
                qualified &= raw >= -1e-7
        return qualified

    def held_out_at_pins(self) -> np.ndarray:
        """Each hole's cover predicted from the baseline and every other hole, never itself."""

        out = np.zeros(len(self.pins))
        for index in range(len(self.pins)):
            others = np.delete(self.pins, index, axis=0)
            x, y = self.pins[index : index + 1, 0], self.pins[index : index + 1, 1]
            without = dataclasses.replace(self, pins=others)
            out[index] = (
                float(without.thickness_at(x, y)[0])
                if without.qualified_at(x, y)[0]
                else float("nan")
            )
        return out

    def held_out_by_hole(self) -> dict[str, float]:
        held_out = self.held_out_at_pins()
        lookup = {
            (float(pin[0]), float(pin[1])): value
            for pin, value in zip(self.pins, held_out, strict=True)
        }
        return {
            str(row["hole_id"]): float(lookup.get((row["easting"], row["northing"]), float("nan")))
            for row in self.observations
        }


def _pinning(drill_summary):
    """The holes whose logs constrain the cover: a ground elevation and a recognised bedrock."""

    if drill_summary is None or not len(drill_summary):
        return drill_summary.iloc[0:0] if drill_summary is not None else None
    return drill_summary[
        np.isfinite(drill_summary["ground_m"].astype(float))
        & (drill_summary["bedrock_class"] != "unknown")
    ]


def cover_model(cover_units, polygons, drill_summary, settings: ModelSettings = ModelSettings()):
    """The :class:`CoverModel` of the mapped cover units and the holes that log them."""

    bodies = tuple(
        polygons.loc[polygons["code"] == unit.code, "geometry"].iloc[0]
        for unit in cover_units
        if (polygons["code"] == unit.code).any()
    )
    model = CoverModel(bodies=bodies, pins=np.zeros((0, 3)), settings=settings)
    pinned = _pinning(drill_summary)
    if pinned is None or not len(pinned):
        return model
    groups: dict[tuple[float, float], list[dict]] = {}
    observations = []
    issues = []
    invalid_positions = []
    for index, row in enumerate(pinned.to_dict("records")):
        x, y, depth = float(row["easting"]), float(row["northing"]), float(row["cover_thickness_m"])
        record = {
            "hole_id": str(row.get("hole_id", index)),
            "easting": x if math.isfinite(x) else None,
            "northing": y if math.isfinite(y) else None,
            "logged_cover_m": depth if math.isfinite(depth) else None,
            "state": "accepted",
        }
        observations.append(record)
        if row.get("cover_contact", "logged") != "logged":
            # The log brackets the cover's base without placing it: a censored constraint, which
            # this model cannot honour, so it pins nothing (and forces no thickness at all).
            record["state"] = "withheld_bracketed_contact"
            record["logged_cover_m"] = None
            record["cover_bracket_along_hole_m"] = [
                float(row["cover_min_m"]),
                float(row["cover_max_m"]),
            ]
            continue
        if not all(math.isfinite(v) for v in (x, y, depth)) or depth < 0:
            record["state"] = "withheld_invalid_values"
            issues.append({"kind": "invalid_log_values", "hole_ids": [record["hole_id"]]})
            if math.isfinite(x) and math.isfinite(y):
                invalid_positions.append((x, y, 0.0))
            continue
        groups.setdefault((x, y), []).append(record)
    accepted, withheld = [], list(invalid_positions)
    for (x, y), records in groups.items():
        values = [record["logged_cover_m"] for record in records]
        tolerance = np.finfo(float).eps * max(1.0, *map(abs, values)) * 8
        residual = values[0] - float(model.baseline_at([x], [y])[0])
        if max(values) - min(values) > tolerance:
            withheld.append((x, y, residual))
            for record in records:
                record["state"] = "withheld_conflict"
            issues.append(
                {
                    "kind": "conflicting_colocated_logs",
                    "easting": x,
                    "northing": y,
                    "hole_ids": [record["hole_id"] for record in records],
                    "logged_cover_m": values,
                }
            )
        else:
            accepted.append((x, y, residual))
    result = dataclasses.replace(
        model,
        pins=np.asarray(accepted, dtype=float).reshape(-1, 3),
        withheld_pins=np.asarray(withheld, dtype=float).reshape(-1, 3),
        observations=tuple(observations),
        issues=tuple(issues),
    )
    if result._inverse is None:
        for record in observations:
            if record["state"] == "accepted":
                record["state"] = "withheld_unstable_covariance"
        issue = {
            "kind": "ill_conditioned_covariance",
            "condition_number": result.condition_number
            if math.isfinite(result.condition_number)
            else None,
            "limit": settings.log_condition_limit,
            "basis": "mapped baseline used for numerical processing; correction influence is unqualified",
        }
        result = dataclasses.replace(result, issues=(*result.issues, issue))
    return result


def thin_points(
    frame, per_unit: int, keep_sources=("historical log", LOGGED_CONTACT_SOURCE, MEASURED)
):
    """At most ``per_unit`` rows per unit, spread evenly along the input order; logs and measured
    orientations always kept."""

    import pandas as pd

    if not len(frame):
        return frame
    parts = []
    for _code, group in frame.groupby("unit", sort=False):
        source = group["source"] if "source" in group.columns else pd.Series("", index=group.index)
        pinned = group[source.isin(keep_sources)]
        free = group[~source.isin(keep_sources)]
        if len(free) > per_unit:
            free = free.iloc[np.linspace(0, len(free) - 1, per_unit).round().astype(int)]
        parts.extend((pinned, free))
    return pd.concat(parts).sort_index().reset_index(drop=True)


def _dip_and_azimuth(pole) -> tuple[float, float]:
    """Dip and dip direction (degrees) of the plane whose GemPy gradient is ``pole``.

    GemPy writes a gradient as (sin d sin a, sin d cos a, cos d) times the polarity, so the
    plane's dip direction is where its upward normal leans: the gradient itself when it points
    up, its reverse when it points down.
    """

    x, y, z = pole
    if z < 0:
        x, y, z = -x, -y, -z
    return math.degrees(math.acos(max(-1.0, min(1.0, z)))), math.degrees(math.atan2(x, y)) % 360.0


def derive_orientations(
    units, polygons, contacts, settings: ModelSettings = ModelSettings(), measured=None
):
    """One orientation per stretch of contact: the trend of the boundary with an assumed dip, or
    the mean of the ``measured`` attitudes near it (``measured_orientations.replace_assumed``).

    GemPy's gradient points into the younger side of a surface. An intrusion is the younger
    side of its contact, so its gradient points into the body; for that contact to dip steeply
    outward - the body widening with depth - the gradient must also point down. Pointing it up
    instead tilts every contact inward and closes each intrusion into a shallow bowl a few
    hundred metres down. Stratified units lie above a near-flat base, so their gradient points
    up. A sheet is the younger side of its base, so its gradient points up too. Every row
    records that basis and the dip and dip direction it amounts to.

    Only mapped contacts set orientations: a contact logged in a hole is a single point at
    depth, with no trend of its own.
    """

    import pandas as pd
    from shapely.geometry import Point

    rows: list[dict[str, Any]] = []
    by_code = {unit.code: unit for unit in units}
    if "source" in contacts.columns:
        contacts = contacts[contacts["source"] != LOGGED_CONTACT_SOURCE]
    for code, group in contacts.groupby("unit"):
        unit = by_code[code]
        polygon = polygons.loc[polygons["code"] == code, "geometry"]
        body = polygon.iloc[0] if len(polygon) else None
        hard = group[group["nugget"] <= settings.hard_nugget * 1.01]
        pool = hard if len(hard) >= 2 else group
        step = max(1, int(round(settings.orientation_spacing_m / settings.contact_spacing_m)))
        selected = pool.iloc[::step]
        for _, row in selected.iterrows():
            x, y, z = float(row["easting"]), float(row["northing"]), float(row["elevation_m"])
            if code in settings.sheet_units:
                dip = math.radians(settings.sheet_dip_deg)
                azimuth = math.radians(settings.sheet_dip_azimuth_deg)
                pole = (
                    math.sin(dip) * math.sin(azimuth),
                    math.sin(dip) * math.cos(azimuth),
                    math.cos(dip),
                )
                basis = (
                    f"sheet base, {settings.sheet_dip_deg:g} deg dip towards "
                    f"{settings.sheet_dip_azimuth_deg:g} deg (sampled)"
                )
            elif unit.kind == "intrusive" and body is not None:
                # Outward normal: from the point towards the body's exterior, from the local trend.
                near = pool[
                    (
                        np.hypot(pool["easting"] - x, pool["northing"] - y)
                        < 1.5 * settings.contact_spacing_m + 1.0
                    )
                ]
                if len(near) >= 2:
                    # Trend from the spread of neighbours; fall back to east-west.
                    coords = near[["easting", "northing"]].to_numpy(float)
                    centred = coords - coords.mean(axis=0)
                    _u, _s, vt = np.linalg.svd(centred, full_matrices=False)
                    tx, ty = vt[0]
                else:
                    tx, ty = 1.0, 0.0
                nx, ny = -ty, tx
                probe = Point(x + nx * 15.0, y + ny * 15.0)
                inward = body.contains(probe)
                if not inward:
                    nx, ny = -nx, -ny  # now points into the body
                dip = math.radians(settings.intrusive_dip_deg)
                pole = (nx * math.sin(dip), ny * math.sin(dip), -math.cos(dip))
                basis = f"contact trend, {settings.intrusive_dip_deg:g} deg dip outward (assumed)"
            else:
                dip = math.radians(settings.unconformity_dip_deg if unit.kind != "cover" else 0.0)
                azimuth = math.radians(settings.unconformity_dip_azimuth_deg)
                pole = (
                    (0.0, 0.0, 1.0)
                    if dip == 0
                    else (
                        math.sin(dip) * math.sin(azimuth),
                        math.sin(dip) * math.cos(azimuth),
                        math.cos(dip),
                    )
                )
                basis = (
                    "cover base, horizontal (assumed)"
                    if unit.kind == "cover"
                    else f"unconformity, {settings.unconformity_dip_deg:g} deg dip towards "
                    f"{settings.unconformity_dip_azimuth_deg:g} deg (assumed)"
                )
            norm = math.sqrt(sum(v * v for v in pole)) or 1.0
            pole = tuple(v / norm for v in pole)
            dip_deg, dip_azimuth_deg = _dip_and_azimuth(pole)
            rows.append(
                {
                    "easting": x,
                    "northing": y,
                    "elevation_m": z,
                    "unit": code,
                    "pole_x": pole[0],
                    "pole_y": pole[1],
                    "pole_z": pole[2],
                    "dip_deg": dip_deg,
                    "dip_azimuth_deg": dip_azimuth_deg,
                    "basis": basis,
                    "source": "derived",
                }
            )
    return replace_assumed(pd.DataFrame(rows), measured, by_code, settings)


def drill_constraints(units, historical, terrain_of, extent_xy=None):
    """Cover pins from the logs and the per-hole summary for the model check, inside the extent."""

    import pandas as pd

    cover_units = [u for u in units if u.kind == "cover"]
    rows: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    if (
        historical is None
        or historical.collars is None
        or not len(historical.collars)
        or not len(historical.lithology)
    ):
        return pd.DataFrame(rows), pd.DataFrame(summaries)
    lithology = historical.lithology
    for collar in historical.collars.to_dict("records"):
        if extent_xy is not None and not (
            extent_xy[0] <= float(collar["easting"]) <= extent_xy[2]
            and extent_xy[1] <= float(collar["northing"]) <= extent_xy[3]
        ):
            continue
        intervals = lithology[lithology["hole_id"] == collar["hole_id"]]
        if not len(intervals):
            continue
        summary = hole_summary(intervals)
        x, y = float(collar["easting"]), float(collar["northing"])
        ground = float(np.asarray(terrain_of([x], [y]), dtype=float)[0])
        if not math.isfinite(ground):
            elevation = collar.get("elevation_m")
            ground = (
                float(elevation)
                if elevation is not None and math.isfinite(float(elevation))
                else float("nan")
            )
        along = summary["cover_thickness_m"]
        contact = _cover_contact(collar, ground, summary, terrain_of)
        summaries.append(
            {
                "hole_id": collar["hole_id"],
                "label": collar.get("label", ""),
                "collar_easting": x,
                "collar_northing": y,
                "collar_ground_m": ground,
                **summary,
                "logged_cover_along_hole_m": along,
                **contact,
            }
        )
        if (
            cover_units
            and math.isfinite(contact["ground_m"])
            and summary["bedrock_class"] != "unknown"
            and summary["cover_contact"] == "logged"
        ):
            thickness = float(contact["cover_thickness_m"])
            rows.append(
                {
                    "easting": contact["easting"],
                    "northing": contact["northing"],
                    "elevation_m": contact["ground_m"] - thickness,
                    "unit": cover_units[0].code,
                    "nugget": ModelSettings().hard_nugget,
                    "basis": f"hole {collar.get('label', collar['hole_id'])}: cover {thickness:.0f} m, then {summary['bedrock_class']} (pins the cover thickness; {contact['trajectory_basis']})",
                    "source": "historical log",
                    "hole_id": str(collar["hole_id"]),
                }
            )
    return pd.DataFrame(rows), pd.DataFrame(summaries)


def _direction(collar) -> tuple[float, float, str]:
    """A collar's azimuth and dip (positive down), with how they were known."""

    values = [collar.get(name) for name in ("azimuth_deg", "dip_deg")]
    if all(v is not None and math.isfinite(float(v)) for v in values):
        azimuth, dip = (float(v) for v in values)
        return azimuth, dip, f"along the hole's nominal path, azimuth {azimuth:g}, dip {dip:g}"
    return 0.0, 90.0, "hole direction not supplied: vertical assumed"


def _cover_contact(collar, collar_ground: float, summary: dict, terrain_of) -> dict[str, Any]:
    """Where a hole meets its first rock, and the cover's vertical thickness there.

    A logged depth is measured along the hole, so an inclined hole meets the contact beside its
    collar and above the logged depth: the contact lies on the hole's straight nominal path
    (``trajectories.trace_points``), and the cover there is the ground at that point less the
    contact's elevation. A hole whose direction is not supplied is read as vertical, and the
    record says so. The cover's thickness is given only where the log places its base
    (``cover_contact`` logged) and the ground at the contact is known.
    """

    from mining_pipeline.core.drilling import trajectories

    x, y = float(collar["easting"]), float(collar["northing"])
    azimuth, dip, basis = _direction(collar)
    depth = float(summary["bedrock_from_m"])
    located = {"easting": x, "northing": y, "ground_m": collar_ground}
    elevation = float("nan")
    if math.isfinite(depth) and math.isfinite(collar_ground):
        point = trajectories.trace_points((x, y, collar_ground), azimuth, dip, [depth])[0]
        elevation = float(point[2])
        if dip != 90.0:
            located = {
                "easting": float(point[0]),
                "northing": float(point[1]),
                "ground_m": float(np.asarray(terrain_of([point[0]], [point[1]]), dtype=float)[0]),
            }
    logged = summary["cover_contact"] == "logged" and math.isfinite(located["ground_m"])
    return {
        **located,
        "cover_thickness_m": located["ground_m"] - elevation if logged else float("nan"),
        "trajectory_basis": basis,
    }


# --------------------------------------------------------------------------- assumption scenarios


@dataclass(frozen=True)
class Scenario:
    """One alternative to the base assumptions, varied alone so its effect can be named."""

    id: str
    assumption: str
    settings: ModelSettings
    #: Bedrock unit codes, youngest first, when the stack order is the assumption varied.
    order: tuple[str, ...] | None = None
    #: Every mapped contact moved within its positional uncertainty.
    jitter: bool = False
    #: Only the reach or the cover changes, so GemPy's fields from the base run are reused.
    reuse_fields: bool = False
    #: Seed of this scenario's contact jitter; jointly sampled scenarios each get their own.
    jitter_seed: int | None = None
    #: The sampled value of every assumption, recorded with the model.
    parameters: tuple[tuple[str, float | str], ...] = ()


def joint_scenarios(bedrock_units, settings: ModelSettings) -> tuple[Scenario, ...]:
    """A Latin-hypercube sample of complete assumption sets.

    Each scenario draws, together: the intrusive contact dip (uniform over its range), the
    unconformity attitude (one of the base and alternative attitudes, equally likely), the
    reach and cover factors (log-uniform), the order of each neighbouring pair of units whose
    ages overlap (swapped with the stated probability), whether the sheet candidates are sheets
    (with the stated probability; dip uniform over its range, dip direction uniform), and an
    independent jitter of every mapped contact. These are the priors; drill logs reweight the
    sample afterwards.
    """

    count = int(settings.scenario_samples)
    if count < 1:
        raise ValueError("joint scenario sampling needs at least one sample")
    rng = np.random.default_rng(settings.scenario_seed)

    def stratified(low: float, high: float, log: bool = False) -> np.ndarray:
        u = (rng.permutation(count) + rng.random(count)) / count
        if log:
            return np.exp(np.log(low) + u * (np.log(high) - np.log(low)))
        return low + u * (high - low)

    dips = stratified(*settings.scenario_intrusive_dip_range_deg)
    reach = stratified(*settings.scenario_reach_factor_range, log=True)
    cover = stratified(*settings.scenario_cover_factor_range, log=True)
    attitudes = [
        (settings.unconformity_dip_deg, settings.unconformity_dip_azimuth_deg),
        *settings.scenario_unconformities,
    ]
    attitude_index = rng.permutation(np.arange(count) % len(attitudes))
    sheets = tuple(
        unit.code for unit in bedrock_units[:-1] if unit.code in settings.sheet_candidates
    )
    as_sheet = np.zeros(count, dtype=bool)
    sheet_dips = np.full(count, settings.sheet_dip_deg)
    sheet_azimuths = np.full(count, settings.sheet_dip_azimuth_deg)
    # Drawn only when there is a candidate, so a stack without one samples as it always did.
    if sheets:
        as_sheet = rng.permutation(
            np.arange(count) < round(settings.scenario_sheet_probability * count)
        )
        sheet_dips = stratified(*settings.scenario_sheet_dip_range_deg)
        sheet_azimuths = stratified(0.0, 360.0)
    codes = [unit.code for unit in bedrock_units]
    swappable = [
        index
        for index in range(len(bedrock_units) - 1)
        if chronostratigraphy.intervals_overlap(
            bedrock_units[index].age_interval_ma, bedrock_units[index + 1].age_interval_ma
        )
    ][: settings.max_order_scenarios]
    out = []
    for number in range(count):
        order = codes.copy()
        swapped = []
        previous = -2
        for index in swappable:
            # Pairs sharing a unit are not both swapped: that would carry one unit two places,
            # an order no single overlapping-age pair justifies.
            if index == previous + 1:
                continue
            if rng.random() < settings.scenario_order_swap_probability:
                order[index], order[index + 1] = order[index + 1], order[index]
                swapped.append(f"{codes[index + 1]}>{codes[index]}")
                previous = index
        dip_u, azimuth_u = attitudes[int(attitude_index[number])]
        sheet_units = sheets if sheets and as_sheet[number] else ()
        scenario_settings = dataclasses.replace(
            settings,
            intrusive_dip_deg=float(dips[number]),
            unconformity_dip_deg=float(dip_u),
            unconformity_dip_azimuth_deg=float(azimuth_u),
            reach_factor=settings.reach_factor * float(reach[number]),
            cover_thickness_m=settings.cover_thickness_m * float(cover[number]),
            sheet_units=sheet_units,
            sheet_dip_deg=float(sheet_dips[number]),
            sheet_dip_azimuth_deg=float(sheet_azimuths[number]),
        )
        parameters = (
            ("intrusive_dip_deg", round(float(dips[number]), 3)),
            ("unconformity_dip_deg", float(dip_u)),
            ("unconformity_dip_azimuth_deg", float(azimuth_u)),
            ("reach_factor", round(float(reach[number]), 4)),
            ("cover_factor", round(float(cover[number]), 4)),
            ("order_swaps", ",".join(swapped) or "none"),
        )
        if sheets:
            parameters += (
                ("sheet_units", ",".join(sheet_units) or "none"),
                ("sheet_dip_deg", round(float(sheet_dips[number]), 3) if sheet_units else 0.0),
                (
                    "sheet_dip_azimuth_deg",
                    round(float(sheet_azimuths[number]), 3) if sheet_units else 0.0,
                ),
            )
        out.append(
            Scenario(
                f"joint {number + 1:03d}",
                "; ".join(f"{name} {value}" for name, value in parameters),
                scenario_settings,
                order=tuple(order) if swapped else None,
                jitter=settings.contact_position_sd_m > 0,
                jitter_seed=int(rng.integers(0, 2**31 - 1)),
                parameters=parameters,
            )
        )
    return tuple(out)


def assumption_scenarios(bedrock_units, settings: ModelSettings) -> tuple[Scenario, ...]:
    """The geologist-bounded alternatives for this stack: dips, order, contact position, reach,
    cover. A choice the stack does not make (no intrusion, no stratified surface, no pair of units
    whose order the ages leave open) produces no scenario."""

    replace = dataclasses.replace
    surfaced = bedrock_units[:-1]
    out: list[Scenario] = []
    if any(unit.kind == "intrusive" for unit in surfaced):
        for dip in settings.scenario_intrusive_dips_deg:
            if dip != settings.intrusive_dip_deg:
                out.append(
                    Scenario(
                        f"intrusive dip {dip:g}",
                        f"intrusive contacts dip {dip:g} deg outward, not {settings.intrusive_dip_deg:g}",
                        replace(settings, intrusive_dip_deg=dip),
                    )
                )
    if any(unit.kind != "intrusive" for unit in surfaced):
        for dip, azimuth in settings.scenario_unconformities:
            if (dip, azimuth) != (
                settings.unconformity_dip_deg,
                settings.unconformity_dip_azimuth_deg,
            ):
                out.append(
                    Scenario(
                        f"unconformity {dip:g} to {azimuth:g}",
                        f"unconformities dip {dip:g} deg towards {azimuth:g} deg, not "
                        f"{settings.unconformity_dip_deg:g} towards {settings.unconformity_dip_azimuth_deg:g}",
                        replace(
                            settings, unconformity_dip_deg=dip, unconformity_dip_azimuth_deg=azimuth
                        ),
                    )
                )
    codes = [unit.code for unit in bedrock_units]
    swaps = 0
    for index in range(len(bedrock_units) - 1):
        younger, older = bedrock_units[index], bedrock_units[index + 1]
        if swaps >= settings.max_order_scenarios:
            break
        if chronostratigraphy.intervals_overlap(younger.age_interval_ma, older.age_interval_ma):
            order = codes.copy()
            order[index], order[index + 1] = order[index + 1], order[index]
            out.append(
                Scenario(
                    f"{older.key} above {younger.key}",
                    f"{older.code} younger than {younger.code}: their ages overlap or one is unknown",
                    settings,
                    order=tuple(order),
                )
            )
            swaps += 1
    if settings.contact_position_sd_m > 0:
        out.append(
            Scenario(
                "contacts moved",
                f"every mapped contact moved by its positional uncertainty "
                f"(standard deviation {settings.contact_position_sd_m:g} m)",
                settings,
                jitter=True,
            )
        )
    for factor in settings.scenario_reach_factors:
        if factor != 1.0:
            out.append(
                Scenario(
                    f"reach x{factor:g}",
                    f"each unit modelled to {factor:g} times its reach from its own outcrop",
                    replace(settings, reach_factor=settings.reach_factor * factor),
                    reuse_fields=True,
                )
            )
    for factor in settings.scenario_cover_factors:
        if factor != 1.0:
            out.append(
                Scenario(
                    f"cover x{factor:g}",
                    f"assumed cover thickness {settings.cover_thickness_m * factor:g} m, not "
                    f"{settings.cover_thickness_m:g}",
                    replace(settings, cover_thickness_m=settings.cover_thickness_m * factor),
                    reuse_fields=True,
                )
            )
    return tuple(out)


def grow_by_one_cell(mask: np.ndarray) -> np.ndarray:
    """``mask`` dilated by one cell along every axis (face neighbours)."""

    grown = mask.copy()
    for axis in range(mask.ndim):
        lower = [slice(None)] * mask.ndim
        upper = [slice(None)] * mask.ndim
        lower[axis] = slice(None, -1)
        upper[axis] = slice(1, None)
        grown[tuple(lower)] |= mask[tuple(upper)]
        grown[tuple(upper)] |= mask[tuple(lower)]
    return grown


def contact_cells(unit_indices, below_ground, intrusive_indices) -> np.ndarray:
    """Cells on an intrusive contact: below ground, an intrusive cell beside a non-intrusive one
    or the reverse. Axis order does not matter; the grid only has to be regular."""

    units = np.nan_to_num(np.asarray(unit_indices, dtype=float), nan=-1.0).astype(int)
    below = np.asarray(below_ground, dtype=bool)
    intrusive = np.isin(units, sorted(intrusive_indices)) & below
    other = below & ~intrusive
    return grow_by_one_cell(intrusive) & grow_by_one_cell(other) & below


def assign_logged_contacts(logged, kept):
    """Each logged contact on the surface of the younger of its two units, in this stack order.

    ``logged`` rows name the unit logged above and below the contact (``upper``, ``lower``). A
    contact with a unit the stack does not model (too little mapped contact to keep a surface)
    is dropped: that unit is a body the model cannot represent, and handing its contacts to a
    neighbour would invent a boundary the log does not show.
    """

    import pandas as pd

    columns = ["easting", "northing", "elevation_m", "unit", "nugget", "basis", "source", "hole_id"]
    if logged is None or not len(logged) or len(kept) < 2:
        return pd.DataFrame(columns=columns)
    rank = {unit.code: index for index, unit in enumerate(kept)}
    rows = []
    for row in logged.to_dict("records"):
        upper = rank.get(str(row["upper"]))
        lower = rank.get(str(row["lower"]))
        if upper is None or lower is None or upper == lower:
            continue
        younger = kept[min(upper, lower)]
        rows.append(
            {
                "easting": float(row["easting"]),
                "northing": float(row["northing"]),
                "elevation_m": float(row["elevation_m"]),
                "unit": younger.code,
                "nugget": float(row["nugget"]),
                "basis": str(row["basis"]),
                "source": LOGGED_CONTACT_SOURCE,
                "hole_id": str(row["hole_id"]),
            }
        )
    return pd.DataFrame(rows, columns=columns)


def _bedrock_inputs(
    units, polygons, terrain_of, settings: ModelSettings, logged=None, measured=None
):
    """Contacts, orientations and the bedrock units that keep a surface, for one stack order.

    Which units keep a surface is decided by the map alone; logged contacts then condition the
    surfaces those units have.
    """

    import pandas as pd

    contacts = sample_contacts(units, polygons, terrain_of, settings)
    bedrock = tuple(unit for unit in units if unit.kind != "cover")
    counts = contacts.groupby("unit").size() if len(contacts) else pd.Series(dtype=int)
    kept = tuple(
        unit
        for unit in bedrock
        if unit == bedrock[-1] or int(counts.get(unit.code, 0)) >= settings.min_contact_points
    )
    contacts = contacts[contacts["unit"].isin([unit.code for unit in kept[:-1]])]
    if len(contacts):
        contacts = thin_points(contacts.reset_index(drop=True), settings.max_contacts_per_unit)
        orientations = thin_points(
            derive_orientations(kept, polygons, contacts, settings, measured),
            settings.max_orientations_per_unit,
        )
        drilled = assign_logged_contacts(logged, kept)
        if len(drilled):
            contacts = pd.concat([contacts, drilled], ignore_index=True)
    else:
        orientations = pd.DataFrame()
    return kept, contacts, orientations, counts


def _jittered(contacts, rng, sd_m: float, terrain_of):
    """Mapped contacts moved by their positional uncertainty and draped back onto the ground.

    A logged contact is a point at depth in a hole: it is neither moved with the map nor draped.
    """

    import pandas as pd

    logged = (
        contacts["source"] == LOGGED_CONTACT_SOURCE
        if "source" in contacts.columns
        else np.zeros(len(contacts), dtype=bool)
    )
    moved = contacts[~logged].copy()
    moved["easting"] += rng.normal(0.0, sd_m, len(moved))
    moved["northing"] += rng.normal(0.0, sd_m, len(moved))
    moved["elevation_m"] = np.asarray(
        terrain_of(moved["easting"].to_numpy(float), moved["northing"].to_numpy(float)),
        dtype=float,
    )
    moved = moved[np.isfinite(moved["elevation_m"])]
    if not logged.any():
        return moved
    return pd.concat([moved, contacts[logged]], ignore_index=True)


def _layered(bedrock_grid, thickness, ground, zc, has_cover: bool):
    """The cover laid from the ground down to its thickness; the bedrock map under it."""

    unit_grid = bedrock_grid.copy()
    cover_base = ground - thickness
    if has_cover:
        in_cover = (zc[:, None, None] <= ground[None, :, :]) & (
            zc[:, None, None] > cover_base[None, :, :]
        )
        unit_grid[in_cover] = 0
    bedrock = np.full(ground.shape, -1, dtype=int)
    top_layer = np.where(
        zc[:, None, None] <= cover_base[None, :, :], np.arange(len(zc))[:, None, None], -1
    ).max(axis=0)
    iy, ix = np.nonzero(top_layer >= 0)
    bedrock[iy, ix] = unit_grid[top_layer[iy, ix], iy, ix]
    return unit_grid, bedrock


# --------------------------------------------------------------------------- build


def build_geological_model(
    geology,
    output_dir: Path,
    *,
    data_prefix: str,
    target_epsg: int,
    extent_xy,
    terrain_of,
    dem_path: Path | None = None,
    historical=None,
    settings: ModelSettings = ModelSettings(),
    vertical_datum: str = "unknown",
    source_hashes: dict[str, str] | None = None,
    logged_contacts=None,
    measured_orientations=None,
    structure=None,
    requested_inputs: dict | None = None,
) -> GeologicalModel | None:
    """Build the model over ``extent_xy`` (xmin, ymin, xmax, ymax) and write every product.

    ``logged_contacts`` are contacts between two mapped units seen in holes: rows of easting,
    northing, elevation_m, upper and lower unit code, nugget, basis and hole_id. Each one is a
    point on the younger unit's surface in every stack order, so the bedrock honours the logs
    where they were drilled; the drill check is then no longer independent at those holes.
    ``measured_orientations`` (``structures.read_measurements``) replace assumed contact dips
    near them in every model, base and alternative alike, since they are data, not assumptions.
    ``structure`` (``structural_model.ModelStructure``) adds faults and folded bedding.
    ``requested_inputs`` (``model_provenance.requested_inputs``) is sealed into the manifest.
    """

    import geopandas as gpd
    import pandas as pd
    import pyvista as pv

    from mining_pipeline.core.geology.model_provenance import (
        model_identity,
        output_identity,
        seal_model_manifest,
    )

    supplied_terrain = terrain_of
    terrain_samples = []

    def terrain_of(eastings, northings):
        x, y = np.broadcast_arrays(
            np.asarray(eastings, dtype=float), np.asarray(northings, dtype=float)
        )
        values = np.asarray(supplied_terrain(eastings, northings), dtype=float)
        if values.size != x.size:
            raise ValueError(
                "terrain callback must return one supplied elevation per queried coordinate"
            )
        terrain_samples.append(np.column_stack((x.ravel(), y.ravel(), values.ravel())))
        return values

    from mining_pipeline.core.spatial import vector_io

    output_dir = Path(output_dir)
    xmin, ymin, xmax, ymax = (float(v) for v in extent_xy)
    inner_xy = (xmin, ymin, xmax, ymax)
    m = settings.margin_m
    extent_xy = (xmin - m, ymin - m, xmax + m, ymax + m)
    notes: list[str] = []
    try:
        units, polygons = prepare_units(geology, extent_xy)
    except ValueError as exc:
        notes.append(str(exc))
        return None
    if len(units) < 2:
        return None
    drill_points, drill_summary = drill_constraints(units, historical, terrain_of, extent_xy)
    cover_units = tuple(u for u in units if u.kind == "cover")
    all_bedrock = tuple(u for u in units if u.kind != "cover")
    bedrock_units, contacts, orientations, counts = _bedrock_inputs(
        units, polygons, terrain_of, settings, logged_contacts, measured_orientations
    )
    dropped = [u.code for u in all_bedrock if u not in bedrock_units]
    if dropped:
        notes.append(
            f"unit(s) without enough contact points inside the block, folded into the basement: {', '.join(dropped)}"
        )
    if len(bedrock_units) < 2 or not len(contacts):
        return None
    # Every mapped cover unit is written as one undifferentiated cover layer (index 0, named by
    # the youngest cover code), but each one's footprint feeds the cover thickness, so a cover
    # unit that sorts second is never modelled as exposed bedrock.
    units = (*cover_units[:1], *bedrock_units)  # model order, youngest first
    index_of = {unit.code: index for index, unit in enumerate(units)}

    # Ground and vertical extent.
    cell = settings.cell_m
    nx = int(math.ceil((extent_xy[2] - extent_xy[0]) / cell))
    ny = int(math.ceil((extent_xy[3] - extent_xy[1]) / cell))
    gx = extent_xy[0] + (np.arange(nx) + 0.5) * cell
    gy = extent_xy[1] + (np.arange(ny) + 0.5) * cell
    xx, yy = np.meshgrid(gx, gy)
    ground = np.asarray(terrain_of(xx.ravel(), yy.ravel()), dtype=float).reshape(yy.shape)
    terrain_support = np.isfinite(ground)
    estimated_ground = int((~terrain_support).sum())
    fill_basis = "median finite supplied grid ground"
    if not np.isfinite(ground).any():
        ground = np.full(yy.shape, float(np.nanmedian(contacts["elevation_m"])))
        fill_basis = "median finite mapped-contact terrain elevation"
    ground = np.where(np.isfinite(ground), ground, np.nanmedian(ground))
    if estimated_ground:
        notes.append(
            f"{estimated_ground} grid cells use {fill_basis} for numerical processing only; supplied terrain support remains absent"
        )
    z_top = float(np.nanmax(ground)) + 2 * cell
    z_bottom = float(np.nanmin(ground)) - settings.depth_m
    nz = int(math.ceil((z_top - z_bottom) / cell))
    extent = [
        extent_xy[0],
        extent_xy[0] + nx * cell,
        extent_xy[1],
        extent_xy[1] + ny * cell,
        z_bottom,
        z_bottom + nz * cell,
    ]

    topography = np.c_[xx.ravel(), yy.ravel(), ground.ravel()]
    zc = z_bottom + (np.arange(nz) + 0.5) * cell
    above = zc[:, None, None] > ground[None, :, :]

    def solve(order, scenario_contacts, scenario_orientations, scenario_settings, scenario=None):
        faults = ()
        if structure is not None:
            faults = structure.fault_inputs(scenario)
            scenario_contacts = structure.contacts(scenario_contacts)
            if scenario is not None:
                scenario_orientations = structure.orient(
                    order, scenario_contacts, scenario_orientations, scenario
                )
        fields, ids = _compute(
            order,
            scenario_contacts,
            scenario_orientations,
            extent,
            (nx, ny, nz),
            topography,
            backend=settings.engine_backend,
            faults=faults,
        )
        series = _assign_units(fields, order, polygons, extent, cell, scenario_settings)
        return np.array([index_of[u.code] for u in order])[series], fields, ids

    def covered(bedrock_grid, scenario_settings):
        # The cover: a layer from the ground down to the thickness field; the bedrock beneath it.
        cover = cover_model(cover_units, polygons, drill_summary, scenario_settings)
        thickness = (
            cover.thickness_at(xx.ravel(), yy.ravel()).reshape(xx.shape)
            if cover_units
            else np.zeros((ny, nx))
        )
        unit_grid, bedrock = _layered(bedrock_grid, thickness, ground, zc, bool(cover_units))
        return unit_grid, bedrock, thickness, cover

    if structure is not None:
        orientations = structure.orient(bedrock_units, contacts, orientations, None)
    base_bedrock_grid, fields, element_ids = solve(bedrock_units, contacts, orientations, settings)
    unit_grid, bedrock, thickness, cover = covered(base_bedrock_grid, settings)
    cover_qualified = cover.qualified_at(xx.ravel(), yy.ravel()).reshape(xx.shape)
    support = (
        cover.support_at(xx.ravel(), yy.ravel()).reshape(xx.shape)
        if cover_units
        else np.zeros((ny, nx))
    )

    # The same block rebuilt under each alternative assumption, every grid in base unit indices.
    scenario_runs: list[tuple[Scenario, np.ndarray, np.ndarray]] = []
    if settings.scenario_sampling not in ("one_at_a_time", "joint"):
        raise ValueError("scenario_sampling must be one_at_a_time or joint")
    if settings.scenarios:
        base_codes = {unit.code for unit in bedrock_units}
        by_code = {unit.code: unit for unit in all_bedrock}
        rng = np.random.default_rng(0)

        def orient(kept, points, scenario_settings):
            found = derive_orientations(
                kept, polygons, points, scenario_settings, measured_orientations
            )
            return thin_points(found, scenario_settings.max_orientations_per_unit)

        def reordered_inputs(order, scenario_settings):
            """Contacts and orientations for a scenario's stack order.

            Every mapped unit is passed, because each one still has polygons whose contacts
            must be ranked; the scenario order only permutes the units the base model kept,
            in the slots they hold. A unit the base folded into the basement stays folded:
            it has no index in the base model.
            """

            full = list(all_bedrock)
            slots = [i for i, unit in enumerate(full) if unit.code in base_codes]
            for slot, code in zip(slots, order, strict=True):
                full[slot] = by_code[code]
            kept_s, contacts_s, orientations_s, _ = _bedrock_inputs(
                (*cover_units, *full),
                polygons,
                terrain_of,
                scenario_settings,
                logged_contacts,
                measured_orientations,
            )
            kept_s = tuple(unit for unit in kept_s if unit.code in base_codes)
            surfaced = [unit.code for unit in kept_s[:-1]]
            contacts_s = contacts_s[contacts_s["unit"].isin(surfaced)]
            if len(orientations_s):
                orientations_s = orientations_s[orientations_s["unit"].isin(surfaced)]
            return kept_s, contacts_s, orientations_s

        def joint_grid(scenario: Scenario):
            codes = scenario.order or tuple(unit.code for unit in bedrock_units)
            kept_s, contacts_s, orientations_s = reordered_inputs(codes, scenario.settings)
            if len(kept_s) < 2 or not len(contacts_s):
                return None
            if scenario.jitter:
                contacts_s = _jittered(
                    contacts_s,
                    np.random.default_rng(scenario.jitter_seed),
                    scenario.settings.contact_position_sd_m,
                    terrain_of,
                )
                # Orientations follow the moved contacts, so trend and position stay consistent.
                orientations_s = orient(kept_s, contacts_s, scenario.settings)
            grid_s, _, _ = solve(kept_s, contacts_s, orientations_s, scenario.settings, scenario)
            return grid_s

        scenarios = (
            joint_scenarios(bedrock_units, settings)
            if settings.scenario_sampling == "joint"
            else assumption_scenarios(bedrock_units, settings)
        )
        if structure is not None:
            scenarios = structure.scenarios(scenarios, settings)
        for scenario in scenarios:
            if scenario.parameters:
                joint = joint_grid(scenario)
                if joint is None:
                    continue
                grid_s = joint
            elif scenario.reuse_fields:
                series = _assign_units(
                    {**fields, "agreement": {}},
                    bedrock_units,
                    polygons,
                    extent,
                    cell,
                    scenario.settings,
                )
                grid_s = np.array([index_of[u.code] for u in bedrock_units])[series]
            elif scenario.order is not None:
                kept_s, contacts_s, orientations_s = reordered_inputs(
                    scenario.order, scenario.settings
                )
                if len(kept_s) < 2 or not len(contacts_s):
                    continue
                grid_s, _, _ = solve(
                    kept_s, contacts_s, orientations_s, scenario.settings, scenario
                )
            elif scenario.jitter:
                moved = _jittered(contacts, rng, settings.contact_position_sd_m, terrain_of)
                grid_s, _, _ = solve(
                    bedrock_units, moved, orientations, scenario.settings, scenario
                )
            else:
                orientations_s = orient(bedrock_units, contacts, scenario.settings)
                grid_s, _, _ = solve(
                    bedrock_units, contacts, orientations_s, scenario.settings, scenario
                )
            unit_grid_s, bedrock_s, _, cover_s = covered(grid_s, scenario.settings)
            cover_qualified &= cover_s.qualified_at(xx.ravel(), yy.ravel()).reshape(xx.shape)
            scenario_runs.append((scenario, unit_grid_s, bedrock_s))
    # Drill check. The bedrock comparison is independent only at holes that supplied no logged
    # contact (``bedrock_conditioned`` says which); the cover is pinned to each hole's own log, so
    # the cover is also compared with what the model predicts there from every other hole.
    held_out = cover.held_out_by_hole() if cover_units else {}
    conditioned_holes = (
        {str(h) for h in logged_contacts["hole_id"]}
        if logged_contacts is not None and len(logged_contacts)
        else set()
    )

    def bedrock_under(ix, iy, depth_m):
        layers = np.nonzero(zc <= ground[iy, ix] - depth_m)[0]
        return units[int(base_bedrock_grid[layers[-1], iy, ix])] if len(layers) else None

    def agreement(modelled, logged):
        if modelled and modelled.kind == logged:
            return "AGREES"
        return ("MODEL SAYS " + (modelled.kind if modelled else "nothing")).upper()

    check_rows = []
    hole_cells: list[tuple[int, int, str]] = []
    for row in drill_summary.to_dict("records"):
        if row["bedrock_class"] == "unknown" or not math.isfinite(row["ground_m"]):
            continue
        ix = int((row["easting"] - extent[0]) // cell)
        iy = int((row["northing"] - extent[2]) // cell)
        if not (0 <= ix < nx and 0 <= iy < ny):
            continue
        hole_cells.append((ix, iy, row["bedrock_class"]))
        unit_index = int(bedrock[iy, ix])
        modelled = units[unit_index] if unit_index >= 0 else None
        cover_without = (
            float(held_out.get(str(row["hole_id"]), float("nan"))) if cover_units else 0.0
        )
        unit_without = (
            bedrock_under(ix, iy, cover_without) if math.isfinite(cover_without) else None
        )
        scenario_agree = sum(
            1
            for _scenario, _grid, bedrock_s in scenario_runs
            if int(bedrock_s[iy, ix]) >= 0
            and units[int(bedrock_s[iy, ix])].kind == row["bedrock_class"]
        )
        check_rows.append(
            {
                "hole_id": row["hole_id"],
                "label": row["label"],
                "easting": row["easting"],
                "northing": row["northing"],
                "logged_cover_m": row["cover_thickness_m"],
                "modelled_cover_m": float(thickness[iy, ix]),
                "held_out_cover_m": cover_without,
                "logged_bedrock": row["bedrock_class"],
                "modelled_unit": modelled.code if modelled else "",
                "modelled_kind": modelled.kind if modelled else "",
                "agreement": agreement(modelled, row["bedrock_class"]),
                "held_out_unit": unit_without.code if unit_without else "",
                "held_out_agreement": agreement(unit_without, row["bedrock_class"])
                if math.isfinite(cover_without)
                else "NOT ASSESSED",
                "terrain_supported": bool(terrain_support[iy, ix]),
                "cover_qualified": bool(cover_qualified[iy, ix]),
                "scenarios_agreeing": scenario_agree,
                "scenarios": len(scenario_runs),
                "bedrock_conditioned": str(row["hole_id"]) in conditioned_holes,
            }
        )
    drill_check = pd.DataFrame(check_rows)
    stability = _scenario_stability(
        units, unit_grid, bedrock, scenario_runs, above, xx, yy, inner_xy, hole_cells
    )

    # Write products.
    output_dir.mkdir(parents=True, exist_ok=True)
    crs = f"EPSG:{target_epsg}"
    package = output_dir / f"{data_prefix}{GEOMODEL_SUFFIX}.gpkg"
    package.unlink(missing_ok=True)
    contact_table = (
        pd.concat([contacts, drill_points], ignore_index=True) if len(drill_points) else contacts
    )
    contact_table = contact_table.copy()
    contact_table["constraint_status"] = "mapped bedrock contact"
    if len(drill_points):
        states = {str(row["hole_id"]): row["state"] for row in cover.observations}
        contact_table.loc[len(contacts) :, "constraint_status"] = [
            states.get(str(hole), "not accepted as a cover constraint")
            for hole in drill_points["hole_id"]
        ]
    vector_io.write_layer(
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            contact_table,
            geometry=gpd.points_from_xy(contact_table["easting"], contact_table["northing"]),
            crs=crs,
        ),
        package,
        CONTACT_LAYER,
    )
    if len(orientations):
        vector_io.write_layer(
            gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                orientations,
                geometry=gpd.points_from_xy(orientations["easting"], orientations["northing"]),
                crs=crs,
            ),
            package,
            ORIENTATION_LAYER,
        )
    unit_rows = _unit_rows(units, polygons, orientations, counts, stability, settings)
    vector_io.write_attribute_table(pd.DataFrame(unit_rows), package, UNIT_TABLE)
    if len(drill_check):
        vector_io.write_layer(
            gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                drill_check,
                geometry=gpd.points_from_xy(drill_check["easting"], drill_check["northing"]),
                crs=crs,
            ),
            package,
            DRILL_CHECK_TABLE,
        )
    # Voxel block.
    grid = pv.ImageData(
        dimensions=(nx + 1, ny + 1, nz + 1),
        spacing=(cell, cell, cell),
        origin=(extent[0], extent[2], extent[4]),
    )
    grid.cell_data["unit_index"] = np.transpose(unit_grid, (0, 1, 2)).ravel(
        order="C"
    )  # (nz, ny, nx) -> x fastest
    grid.cell_data["above_ground"] = above.ravel(order="C").astype(np.uint8)
    geological_support = terrain_support & cover_qualified
    for name, valid in (
        ("terrain_support", terrain_support),
        ("cover_qualified", cover_qualified),
        ("geological_support", geological_support),
    ):
        grid.cell_data[name] = (
            np.broadcast_to(valid, unit_grid.shape).ravel(order="C").astype(np.uint8)
        )
    grid.field_data["geological_support_contract"] = np.array(["1.0"])
    # Each alternative-assumption model beside the base one, in the same unit indices, and the
    # share of them that give every cell the base unit.
    for number, (_scenario, grid_s, _bedrock_s) in enumerate(scenario_runs, start=1):
        grid.cell_data[_scenario_field(number)] = grid_s.ravel(order="C").astype(np.int16)
    if scenario_runs:
        grid.cell_data["scenario_agreement"] = (
            np.mean([grid_s == unit_grid for _s, grid_s, _b in scenario_runs], axis=0)
            .ravel(order="C")
            .astype(np.float32)
        )
    grid.field_data["unit_keys"] = np.array([u.key for u in units])  # ASCII only: VTK
    grid.field_data["crs_epsg"] = np.array([target_epsg], dtype=np.int32)
    voxels = output_dir / f"{data_prefix}{GEOMODEL_SUFFIX}.vtu"
    grid.cast_to_unstructured_grid().save(voxels)
    # Unit surfaces below ground, one PLY each; stale surfaces of an earlier build go first.
    for stale in output_dir.glob(f"{data_prefix}_Phase11_Geological_Model_*_Surface_v01.ply"):
        stale.unlink()
    surfaces = []
    surface_rows: list[dict[str, Any]] = []
    for index, unit in enumerate(units):
        if unit.kind == "cover":
            continue  # a few metres thick: the bedrock raster carries it, a voxel surface cannot
        indicator = ((unit_grid == index) & ~above & geological_support[None, :, :]).astype(float)
        if indicator.sum() < 8:
            continue
        cell_grid = pv.ImageData(
            dimensions=(nx + 1, ny + 1, nz + 1),
            spacing=(cell, cell, cell),
            origin=(extent[0], extent[2], extent[4]),
        )
        cell_grid.cell_data["ind"] = indicator.ravel(order="C")
        point_grid = cell_grid.cell_data_to_point_data()
        try:
            surface = point_grid.contour(isosurfaces=[0.5], scalars="ind").triangulate()
        except Exception:  # noqa: BLE001 - a unit that fills the whole block has no surface
            continue
        if surface.n_points == 0:
            continue
        surface = surface.smooth(n_iter=15)
        target = output_dir / f"{data_prefix}_Phase11_Geological_Model_{unit.key}_Surface_v01.ply"
        surface.save(target)
        surfaces.append((unit.key, target))
        from mining_pipeline.core.spatial.model_surfaces import read_surface, surface_geometry

        points, faces = read_surface(target)
        surface_rows.append(
            {
                "unit_key": unit.key,
                "code": unit.code,
                "kind": unit.kind,
                "colour_hex": _hex(unit.colour),
                "geometry": surface_geometry(points, faces),
            }
        )
    if surface_rows:
        vector_io.write_layer(
            gpd.GeoDataFrame(surface_rows, geometry="geometry", crs=crs),  # ty: ignore[no-matching-overload]
            package,
            SURFACE_LAYER,
        )
    fault_surfaces = (
        structure.write(fields, extent, (nx, ny, nz), ground, output_dir, data_prefix)
        if structure is not None
        else []
    )
    # Bedrock raster: unit index under the cover and cover thickness.
    bedrock_path = _write_bedrock(
        output_dir / f"{data_prefix}{BEDROCK_SUFFIX}.tif",
        bedrock,
        thickness,
        ground,
        extent,
        cell,
        target_epsg,
        support,
        terrain_support,
    )
    agree = int((drill_check["agreement"] == "AGREES").sum()) if len(drill_check) else 0
    held_out_agree = (
        int((drill_check["held_out_agreement"] == "AGREES").sum()) if len(drill_check) else 0
    )
    cover_errors = (
        (drill_check["held_out_cover_m"] - drill_check["logged_cover_m"]).to_numpy(float)
        if len(drill_check) and cover_units
        else np.zeros(0)
    )
    cover_errors = cover_errors[np.isfinite(cover_errors)]
    provenance = model_identity(
        geology=geology,
        terrain_samples=np.concatenate(terrain_samples),
        target_epsg=target_epsg,
        settings=settings,
        historical=historical,
        vertical_datum=vertical_datum,
        source_hashes=source_hashes,
        dem_path=dem_path,
    )
    manifest = {
        "format_version": "1.3.0",
        "engine": "GemPy",
        "provenance": provenance,
        **({} if requested_inputs is None else {"requested_inputs": requested_inputs}),
        "output_integrity": output_identity(
            [package, voxels, bedrock_path, *(path for _key, path in (*surfaces, *fault_surfaces))]
        ),
        "ground_support": {
            "contract_version": "1.0",
            "field": "terrain_support",
            "basis": "finite original supplied callback value before solver filling; raw observation validity is not independently established",
            "supplied_cells": int(terrain_support.sum()),
            "estimated_cells": estimated_ground,
            "fill_method": fill_basis if estimated_ground else None,
            "filled_ground_is_decision_support": False,
            "vertical_datum": str(vertical_datum or "unknown"),
        },
        "geological_support": {
            "contract_version": "1.0",
            "field": "geological_support",
            "basis": "terrain_support AND cover_qualified under every computed assumption scenario; still requires scenario agreement, not geological validation",
            "eligible_columns": int(geological_support.sum()),
        },
        "extent": {
            "xmin": extent[0],
            "xmax": extent[1],
            "ymin": extent[2],
            "ymax": extent[3],
            "zmin": extent[4],
            "zmax": extent[5],
        },
        "resolution": {"cell_m": cell, "nx": nx, "ny": ny, "nz": nz},
        "units": unit_rows,
        "unit_variants": {
            "basis": "where one code's polygons disagree on description or age, the variant "
            "covering the largest mapped area in the block describes the unit (a judgement "
            "standing in for a reviewed legend); row order in the map is not used",
            "units": [{"code": u.code, "variants": list(u.variants)} for u in units if u.variants],
            "kinds_disagree": [u.code for u in units if len({v["kind"] for v in u.variants}) > 1],
        },
        "stack": [
            {"group": u.key, "relation": _relation(u, i, len(units))} for i, u in enumerate(units)
        ],
        "contact_points": int(len(contact_table)),
        "contact_points_from_logs": int(len(drill_points)),
        "logged_bedrock_contacts": {
            "supplied": 0 if logged_contacts is None else int(len(logged_contacts)),
            "points": int((contacts["source"] == LOGGED_CONTACT_SOURCE).sum())
            if "source" in contacts.columns
            else 0,
            "holes": sorted(conditioned_holes),
            "basis": "a change of mapped unit logged in a hole is a point on the younger unit's "
            "surface in every stack order; logged contacts set no orientation",
        },
        "orientations": int(len(orientations)),
        "cover_model": {
            "method": "thickness layer under the ground: zero at the mapped edge, one metre per "
            f"{settings.cover_taper:g} m inward up to the assumed thickness; each logged hole's "
            "residual simple-kriged with a compact Wendland C2 kernel of radius "
            f"{settings.log_influence_m:g} m. Qualified accepted locations are honoured; "
            "contradictions and unstable predictions are explicitly unqualified. "
            "The correction returns continuously to the baseline at the radius",
            "assumed_thickness_m": settings.cover_thickness_m,
            "mapped_cover_units": [unit.code for unit in cover_units],
            "written_as_unit": cover_units[0].code if cover_units else None,
            "internal_edges": "each mapped cover unit tapers from its own mapped edge, also where "
            "it meets another cover unit (assumed; whether cover thins at a boundary between two "
            "cover units is not established by the map)",
            "influence_radius_m": settings.log_influence_m,
            "holes_pinning": int(len(cover.pins)) if cover._inverse is not None else 0,
            "distinct_candidate_locations": int(len(cover.pins)),
            "observations": cover.observations,
            "qualification_issues": cover.issues,
            "covariance_condition_number": cover.condition_number
            if math.isfinite(cover.condition_number)
            else None,
            "condition_limit": settings.log_condition_limit,
            "interpolation_weight_amplification_limit": settings.log_amplification_limit,
            "qualified_columns": int(cover_qualified.sum()),
            "qualification_field": "cover_qualified",
            "log_uncertainty": "unknown: no measured error model supplied; accepted distinct constraints are exact only conditional on the chosen covariance",
            "support_basis": "normalized assumed-covariance geometry, not physical measurement uncertainty or probability",
            "held_out": {
                "holes": int(len(cover_errors)),
                "mean_abs_error_m": float(np.mean(np.abs(cover_errors)))
                if len(cover_errors)
                else None,
                "bias_m": float(np.mean(cover_errors)) if len(cover_errors) else None,
                "basis": "each accepted location held out, including all colocated repeat descriptions; unqualified predictions excluded",
            },
        },
        "reach": {u.key: round(_reach_m(polygons, u, settings), 1) for u in bedrock_units[:-1]},
        "point_budget": {
            "max_contacts_per_unit": settings.max_contacts_per_unit,
            "max_orientations_per_unit": settings.max_orientations_per_unit,
        },
        **orientation_record(orientations, measured_orientations, settings),
        "assumptions": {
            "intrusive_contacts": f"dip {settings.intrusive_dip_deg:g} deg outward from the body",
            "unconformities": f"dip {settings.unconformity_dip_deg:g} deg towards "
            f"{settings.unconformity_dip_azimuth_deg:g} deg",
            "relations": "every bedrock unit erodes the older ones; no onlap or conformable "
            "relation is mapped",
            "unknown_ages": "stacked by kind: cover above intrusive above volcanic above sediment",
            "contact_position_sd_m": settings.contact_position_sd_m,
        },
        "scenario_design": {
            "sampling": settings.scenario_sampling,
            "samples_requested": settings.scenario_samples
            if settings.scenario_sampling == "joint"
            else None,
            "seed": settings.scenario_seed,
            "intrusive_dip_range_deg": list(settings.scenario_intrusive_dip_range_deg),
            "reach_factor_range_log_uniform": list(settings.scenario_reach_factor_range),
            "cover_factor_range_log_uniform": list(settings.scenario_cover_factor_range),
            "order_swap_probability": settings.scenario_order_swap_probability,
            "sheet_candidates": list(settings.sheet_candidates),
            "sheet_probability": settings.scenario_sheet_probability,
            "sheet_dip_range_deg": list(settings.scenario_sheet_dip_range_deg),
            "basis": "joint: Latin-hypercube prior sample of complete assumption sets, equally "
            "weighted before any drill-log weighting; one_at_a_time: each assumption varied alone",
        },
        "scenarios": [
            {
                "field": _scenario_field(number),
                "id": scenario.id,
                "assumption": scenario.assumption,
                "gempy_run": not scenario.reuse_fields,
                "parameters": dict(scenario.parameters),
                **stability["scenarios"][number - 1],
            }
            for number, (scenario, _grid, _bedrock) in enumerate(scenario_runs, start=1)
        ],
        "stability": {key: value for key, value in stability.items() if key != "scenarios"},
        "drill_check": {
            "holes": int(len(drill_check)),
            "agree": agree,
            "disagree": int(len(drill_check)) - agree,
            "held_out_agree": held_out_agree,
            "basis": "bedrock agreement is independent only where bedrock_conditioned is false; "
            "the cover is compared held out",
        },
        "bedrock_raster": bedrock_path.name if bedrock_path else None,
        "bedrock_raster_bands": [
            "bedrock unit index",
            "cover thickness m",
            "ground elevation m used by the model",
            "qualified normalized cover covariance support; not physical confidence",
            "terrain support (1 finite supplied ground; 0 estimated ground)",
        ],
        "voxels": voxels.name,
        "surfaces": [{"unit": key, "file": path.name} for key, path in surfaces],
        **(
            {
                "fault_surfaces": [{"fault": key, "file": p.name} for key, p in fault_surfaces],
                "structure": structure.record(
                    {s.id: _scenario_field(n) for n, (s, _g, _b) in enumerate(scenario_runs, 1)}
                ),
            }
            if structure is not None
            else {}
        ),
        "element_ids": element_ids,
        "lith_agreement": fields.get("agreement", {}),
        "notes": notes,
        "caveat": CAVEAT
        + " "
        + (
            f"{len(scenario_runs)} alternative-assumption models were computed."
            if scenario_runs
            else "No alternative-assumption models were computed; stability is not assessed."
        )
        + " "
        + (
            f"{len(drill_check)} logged holes were compared with modelled bedrock; "
            f"{len(cover_errors)} qualified held-out cover predictions were evaluated."
            if len(drill_check)
            else "No logged holes were available for validation."
        ),
    }
    manifest = seal_model_manifest(manifest)
    manifest_path = output_dir / f"{data_prefix}{GEOMODEL_SUFFIX}.json"
    manifest_path.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return GeologicalModel(
        units=units,
        contacts=contacts,
        orientations=orientations,
        drill_check=drill_check,
        manifest=manifest,
        geopackage=package,
        voxels=voxels,
        bedrock=bedrock_path,
        surfaces=tuple(surfaces),
        manifest_path=manifest_path,
        notes=tuple(notes),
        fault_surfaces=tuple(fault_surfaces),
    )


def _unit_rows(units, polygons, orientations, counts, stability, settings: ModelSettings):
    """The unit table: each unit's age, place in the stack and why, colour, relation,
    orientation basis, reach, scenario stability and contact points."""

    return [
        {
            "unit_index": i,
            "code": u.code,
            "key": u.key,
            "name": u.name,
            "kind": u.kind,
            "age_ma": u.age_ma if math.isfinite(u.age_ma) else None,
            "age_source": u.age_source,
            "age_term": u.age_term,
            "age_younger_ma": u.age_interval_ma[0] if u.age_interval_ma else None,
            "age_older_ma": u.age_interval_ma[1] if u.age_interval_ma else None,
            "age_uncertainty_ma": u.age_uncertainty_ma,
            "age_uncertainty_basis": u.age_uncertainty_basis,
            "stack_basis": u.stack_basis,
            "colour_hex": _hex(u.colour),
            "colour_source": u.colour_source,
            "relation": _relation(u, i, len(units)),
            "relation_basis": _relation_basis(u, i, len(units)),
            "orientation_basis": _orientation_basis(u, i, len(units), settings, orientations),
            "reach_m": round(_reach_m(polygons, u, settings), 1)
            if u.kind != "cover" and i < len(units) - 1
            else None,
            "scenario_stable_fraction": stability["per_unit_stable_fraction"].get(u.key),
            "description": u.description,
            "contact_points": int(counts.get(u.code, 0)),
        }
        for i, u in enumerate(units)
    ]


def _reach_m(polygons, unit, settings: ModelSettings) -> float:
    body = polygons.loc[polygons["code"] == unit.code, "geometry"]
    area = float(body.iloc[0].area) if len(body) else 0.0
    return settings.reach_factor * max(settings.reach_m, 0.5 * math.sqrt(area))


def _scenario_field(number: int) -> str:
    return f"scenario_{number:02d}_unit_index"


def _relation_basis(unit, index: int, count: int) -> str:
    if unit.kind == "cover":
        return "thickness layer under the ground (see cover_model)"
    if index == count - 1:
        return "basement: fills the volume below every younger surface"
    return "erodes every older unit (assumed for every bedrock unit: no onlap or conformable relation is mapped)"


def _orientation_basis(unit, index: int, count: int, settings: ModelSettings, orientations) -> str:
    if unit.kind == "cover":
        return "none: the cover is a thickness layer, not a surface"
    if index == count - 1:
        return "none: the basement has no surface of its own"
    own = orientations[orientations["unit"] == unit.code] if len(orientations) else orientations
    counts = (
        {
            str(k): int(v)
            for k, v in own["orientation_kind"].astype(str).value_counts().items()
            if k != "assumed"
        }
        if "orientation_kind" in own
        else {}
    )
    measured = counts.pop(MEASURED, 0)
    # Orientations the model's structure set (the folded bedding: form line, fold axis).
    parts = [f"{measured} of {len(own)} orientations from measured attitudes"] if measured else []
    parts += [f"{n} of {len(own)} from the {kind}" for kind, n in sorted(counts.items())]
    if parts and measured + sum(counts.values()) == len(own):
        return ", ".join(parts)
    lead = ", ".join(parts) + ", the rest " if parts else ""
    note = "assumed" if parts else "assumed; no structural measurement near the contact"
    if unit.kind == "intrusive":
        return f"{lead}contact trend, {settings.intrusive_dip_deg:g} deg dip outward ({note})"
    return (
        f"{lead}unconformity, {settings.unconformity_dip_deg:g} deg dip towards "
        f"{settings.unconformity_dip_azimuth_deg:g} deg ({note})"
    )


def _scenario_stability(units, unit_grid, bedrock, runs, above, xx, yy, inner_xy, hole_cells):
    """How much of the base model each alternative assumption leaves in place.

    Counted inside the requested block, not its margin, and below ground: the share of cells
    that change unit, the share of the bedrock map that changes, how much the intrusive contact
    overlaps the base one, the drill check, and the share of each unit's cells that keep that
    unit in every scenario. It measures sensitivity to the assumptions, not a probability: the
    scenarios are bounds a geologist would accept, not a sample from a justified prior.
    """

    inner = (xx >= inner_xy[0]) & (xx <= inner_xy[2]) & (yy >= inner_xy[1]) & (yy <= inner_xy[3])
    below = ~above
    cells = below & inner[None, :, :]
    total = int(cells.sum())
    intrusive = [index for index, unit in enumerate(units) if unit.kind == "intrusive"]
    base_contact = contact_cells(unit_grid, below, intrusive) & cells
    stable_contact = base_contact.copy()
    mapped = (bedrock >= 0) & inner
    same_everywhere = np.ones(unit_grid.shape, dtype=bool)
    rows = []
    for _scenario, grid_s, bedrock_s in runs:
        same = grid_s == unit_grid
        same_everywhere &= same
        contact_s = contact_cells(grid_s, below, intrusive) & cells
        stable_contact &= contact_s
        union = int((base_contact | contact_s).sum())
        rows.append(
            {
                "changed_cell_fraction": round(float((~same & cells).sum()) / max(total, 1), 4),
                "bedrock_map_changed_fraction": round(
                    float(((bedrock_s != bedrock) & mapped).sum()) / max(int(mapped.sum()), 1), 4
                ),
                "intrusive_contact_overlap": round(int((base_contact & contact_s).sum()) / union, 4)
                if union
                else None,
                "drill_agree": sum(
                    1
                    for ix, iy, kind in hole_cells
                    if bedrock_s[iy, ix] >= 0 and units[int(bedrock_s[iy, ix])].kind == kind
                ),
                "unit_cells": {
                    unit.key: int(((grid_s == index) & cells).sum())
                    for index, unit in enumerate(units)
                },
            }
        )
    per_unit = {}
    for index, unit in enumerate(units):
        mine = (unit_grid == index) & cells
        count = int(mine.sum())
        per_unit[unit.key] = (
            round(float((mine & same_everywhere).sum()) / count, 4) if count and runs else None
        )
    return {
        "scenarios": rows,
        "count": len(runs),
        "inner_below_ground_cells": total,
        "base_unit_cells": {
            unit.key: int(((unit_grid == index) & cells).sum()) for index, unit in enumerate(units)
        },
        "cells_same_in_every_scenario_fraction": round(
            float((same_everywhere & cells).sum()) / max(total, 1), 4
        )
        if runs
        else None,
        "intrusive_contact_cells": int(base_contact.sum()),
        "intrusive_contact_cells_in_every_scenario": int(stable_contact.sum()) if runs else None,
        "per_unit_stable_fraction": per_unit,
        "basis": "share of alternative-assumption models that leave a cell's unit unchanged, inside "
        "the requested block and below ground; a sensitivity to the assumptions, not a probability",
    }


def _assign_units(fields, units, polygons, extent, cell, settings: ModelSettings):
    """Units on the (nz, ny, nx) grid from the series fields, youngest first, within each reach.

    A unit claims a cell where its field says inside and no younger unit has claimed it, but
    only within its reach of its own outcrop: a universal-kriging field far from its data is
    drift, and a hectare of outcrop must not become a third of the block. Whether "inside" is
    above or below the surface value is read off GemPy's own lithology block per series; if the
    two disagree badly the block is used as it stands.
    """

    import shapely

    nz_count = int(fields["iz"].max()) + 1 if len(fields["iz"]) else 1
    ny_count = int(fields["iy"].max()) + 1 if len(fields["iy"]) else 1
    nx_count = int(fields["ix"].max()) + 1 if len(fields["ix"]) else 1
    nx_count = max(nx_count, int(round((extent[1] - extent[0]) / cell)))
    ny_count = max(ny_count, int(round((extent[3] - extent[2]) / cell)))
    nz_count = max(nz_count, int(round((extent[5] - extent[4]) / cell)))
    grid = np.full((nz_count, ny_count, nx_count), len(units) - 1, dtype=int)
    ix, iy, iz = fields["ix"], fields["iy"], fields["iz"]
    xs = extent[0] + (np.arange(nx_count) + 0.5) * cell
    ys = extent[2] + (np.arange(ny_count) + 0.5) * cell
    xx, yy = np.meshgrid(xs, ys)
    points = shapely.points(xx.ravel(), yy.ravel())
    claimed = np.zeros(len(ix), dtype=bool)
    for series, unit in enumerate(units[:-1]):
        inside = fields["scalar_fields"][series] >= fields["surface_values"][series]
        lith_inside = fields["lith_ids"] == series + 1
        free = ~claimed & (fields["lith_ids"] >= series + 1)
        agree = float((inside[free] == lith_inside[free]).mean()) if free.any() else 1.0
        if agree < 0.5:
            inside = ~inside
            agree = 1.0 - agree
        if agree < 0.9:
            inside = lith_inside
        fields["agreement"][unit.key] = round(agree, 3)
        body = polygons.loc[polygons["code"] == unit.code, "geometry"]
        if len(body):
            near = (
                shapely.distance(body.iloc[0], points) <= _reach_m(polygons, unit, settings)
            ).reshape(ny_count, nx_count)
            inside = inside & near[iy, ix]
        take = inside & ~claimed
        grid[iz[take], iy[take], ix[take]] = series
        claimed |= take
    return grid


def _relation(unit, index: int, count: int) -> str:
    if unit.kind == "cover":
        return "thickness layer"
    return "basement" if index == count - 1 else "erode"


def _write_bedrock(
    path: Path,
    bedrock,
    thickness,
    ground,
    extent,
    cell,
    epsg: int,
    support=None,
    terrain_support=None,
):
    import rasterio
    from rasterio.transform import from_origin

    ny, nx = bedrock.shape
    transform = from_origin(extent[0], extent[3], cell, cell)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=nx,
        height=ny,
        count=5 if terrain_support is not None else (3 if support is None else 4),
        dtype="float32",
        crs=f"EPSG:{epsg}",
        transform=transform,
        nodata=float("nan"),
        compress="deflate",
    ) as dataset:
        dataset.write(np.flipud(np.where(bedrock >= 0, bedrock, np.nan).astype("float32")), 1)
        dataset.write(
            np.flipud(np.where(np.isfinite(thickness), thickness, np.nan).astype("float32")), 2
        )
        dataset.write(np.flipud(np.asarray(ground, dtype="float32")), 3)
        dataset.set_band_description(1, "bedrock unit index (see manifest units)")
        dataset.set_band_description(2, "cover thickness m")
        dataset.set_band_description(3, "ground elevation m used by the model")
        if support is not None:
            dataset.write(np.flipud(np.asarray(support, dtype="float32")), 4)
            dataset.set_band_description(
                4, "cover hole support (qualified covariance geometry; not physical confidence)"
            )
        if terrain_support is not None:
            dataset.write(np.flipud(np.asarray(terrain_support, dtype="float32")), 5)
            dataset.set_band_description(
                5, "terrain support (1 finite supplied ground; 0 estimated ground)"
            )
    return path


# --------------------------------------------------------------------------- read back


def load_geological_model(
    directory: Path, prefix: str, *, expected_fingerprint: str | None = None
) -> GeologicalModel | None:
    import geopandas as gpd
    import pandas as pd

    from mining_pipeline.core.spatial import vector_io

    directory = Path(directory)
    manifest_path = directory / f"{prefix}{GEOMODEL_SUFFIX}.json"
    package = directory / f"{prefix}{GEOMODEL_SUFFIX}.gpkg"
    if not manifest_path.is_file() or not package.is_file():
        return None
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    from mining_pipeline.core.geology.model_provenance import verify_model_manifest

    manifest["reuse_verification"] = verify_model_manifest(
        directory,
        manifest,
        package_filename=package.name,
        expected_fingerprint=expected_fingerprint,
    )

    def interval(unit):
        younger, older = unit.get("age_younger_ma"), unit.get("age_older_ma")
        return None if younger is None or older is None else (float(younger), float(older))

    units = tuple(
        UnitSpec(
            code=u["code"],
            key=u["key"],
            name=u["name"],
            kind=u["kind"],
            age_ma=float(u["age_ma"]) if u.get("age_ma") is not None else float("nan"),
            colour=_from_hex(u["colour_hex"]),
            description=u.get("description", ""),
            colour_source=u.get("colour_source", ""),
            age_source=u.get("age_source", ""),
            age_term=u.get("age_term", ""),
            age_interval_ma=interval(u),
            age_uncertainty_ma=u.get("age_uncertainty_ma"),
            age_uncertainty_basis=u.get("age_uncertainty_basis", ""),
            stack_basis=u.get("stack_basis", ""),
        )
        for u in manifest.get("units", [])
    )
    layers = set(vector_io.layer_names(package))

    def read(layer):
        return gpd.read_file(package, layer=layer) if layer in layers else pd.DataFrame()

    surfaces = tuple(
        (s["unit"], directory / s["file"])
        for s in manifest.get("surfaces", [])
        if (directory / s["file"]).is_file()
    )
    fault_surfaces = tuple(
        (s["fault"], directory / s["file"])
        for s in manifest.get("fault_surfaces", [])
        if (directory / s["file"]).is_file()
    )
    voxels = directory / str(manifest.get("voxels", ""))
    bedrock = directory / str(manifest.get("bedrock_raster") or "")
    return GeologicalModel(
        units=units,
        contacts=read(CONTACT_LAYER),
        orientations=read(ORIENTATION_LAYER),
        drill_check=read(DRILL_CHECK_TABLE),
        manifest=manifest,
        geopackage=package,
        voxels=voxels if voxels.is_file() else None,
        bedrock=bedrock if bedrock.is_file() else None,
        surfaces=surfaces,
        manifest_path=manifest_path,
        notes=tuple(manifest.get("notes", [])),
        fault_surfaces=fault_surfaces,
    )


def _from_hex(text: str) -> tuple[float, float, float]:
    text = text.lstrip("#")
    return tuple(int(text[i : i + 2], 16) / 255.0 for i in (0, 2, 4))  # ty: ignore[invalid-return-type]


def bedrock_rasters(model: GeologicalModel):
    """``(unit_index, cover_thickness_m, ground_m, transform)`` from the bedrock raster, or None."""

    import rasterio

    if model.bedrock is None or not Path(model.bedrock).is_file():
        return None
    with rasterio.open(model.bedrock) as dataset:
        unit_index = dataset.read(1)
        thickness = dataset.read(2)
        ground = dataset.read(3) if dataset.count >= 3 else np.full(unit_index.shape, np.nan)
        transform = dataset.transform
    thickness = np.where(thickness < 0, np.nan, thickness)
    return unit_index, thickness, ground, transform


def _voxel_fields(model: GeologicalModel, names):
    """``({name: grid (nz, ny, nx)}, origin (x, y, z), cell)`` for unit-index cell arrays."""

    import pyvista as pv

    if model.voxels is None or not Path(model.voxels).is_file():
        return None
    grid = pv.read(model.voxels)
    centres = np.asarray(grid.cell_centers().points, dtype=float)
    extent = model.manifest["extent"]
    cell = float(model.manifest["resolution"]["cell_m"])
    nx, ny, nz = (int(model.manifest["resolution"][k]) for k in ("nx", "ny", "nz"))
    ix = np.clip(((centres[:, 0] - extent["xmin"]) // cell).astype(int), 0, nx - 1)
    iy = np.clip(((centres[:, 1] - extent["ymin"]) // cell).astype(int), 0, ny - 1)
    iz = np.clip(((centres[:, 2] - extent["zmin"]) // cell).astype(int), 0, nz - 1)
    out = {}
    for name in names:
        if name not in grid.cell_data:
            continue
        unit_grid = np.full((nz, ny, nx), len(model.units) - 1, dtype=int)
        unit_grid[iz, iy, ix] = np.asarray(grid.cell_data[name], dtype=int)
        out[name] = unit_grid
    return out, (float(extent["xmin"]), float(extent["ymin"]), float(extent["zmin"])), cell


def unit_grid_of(model: GeologicalModel):
    """``(grid (nz, ny, nx) of unit indices, origin (x, y, z), cell)`` from the voxel block."""

    loaded = _voxel_fields(model, ["unit_index"])
    if loaded is None or "unit_index" not in loaded[0]:
        return None
    return loaded[0]["unit_index"], loaded[1], loaded[2]
