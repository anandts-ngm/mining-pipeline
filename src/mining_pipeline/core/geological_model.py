"""Implicit 3-D geological model of the survey block, built with GemPy from what is mapped and drilled.

The Leapfrog step of the chain: the mapped units and their contacts, the ground surface, and
the lithology logged in the historical holes become one implicit model whose units fill the
volume under the block. Contacts are sampled along the mapped unit boundaries at the ground
elevation; orientations are derived from the contact trend with an assumed dip (steep for
intrusive contacts, flat for cover and unconformities) because no structural measurement
exists on the block; the base of the Quaternary cover is pinned where the old holes logged it.

Everything the model is built from is written beside it, with its basis, and every hole with
a lithology log is checked against the model it helped build. The model is an interpretation
aid for placing holes, not a geological fact: the caveat says so on every product.
"""

from __future__ import annotations

import dataclasses
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

GEOMODEL_SUFFIX = "_Phase11_Geological_Model_v01"
BEDROCK_SUFFIX = "_Phase11_Geological_Model_Bedrock_v01"
CONTACT_LAYER = "geomodel_contact_point"
ORIENTATION_LAYER = "geomodel_orientation"
UNIT_TABLE = "geomodel_unit"
DRILL_CHECK_TABLE = "geomodel_drill_check"
SURFACE_LAYER = "geomodel_surface"
CAVEAT = (
    "GemPy implicit model from the digitised 1:50 000 geology, the DEM and the historical "
    "lithology logs: contacts sampled along mapped boundaries at the ground, orientations "
    "derived from the contact trend with assumed dips (no structural measurement on the block), "
    "cover base pinned where holes logged it. An interpretation aid for hole placement, not a "
    "geological fact; provisional, not production-accepted."
)

#: Period names (English and Mongolian) to a representative age in Ma, youngest first.
PERIOD_AGES_MA = (
    (("quaternary", "дөрөвдөгч", "holocene", "pleistocene"), 1.0),
    (("neogene", "неоген"), 12.0),
    (("paleogene", "палеоген"), 45.0),
    (("cretaceous", "цэрд"), 100.0),
    (("jurassic", "юра"), 170.0),
    (("triassic", "триас"), 230.0),
    (("early permian", "доод пермь", "cisuralian"), 290.0),
    (("permian", "пермь"), 275.0),
    (("carboniferous", "карбон"), 330.0),
    (("middle devonian", "дунд девон"), 385.0),
    (("devonian", "девон"), 395.0),
    (("silurian", "силур"), 430.0),
    (("ordovician", "ордовик"), 465.0),
    (("cambrian", "кембри"), 510.0),
    (("proterozoic", "протерозой", "precambrian"), 800.0),
)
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
#: ICS International Chronostratigraphic Chart colours (CGMW scheme) by period, youngest
#: first; the geology layer's own ``ICS_color`` column wins when it carries one.
ICS_PERIOD_COLOURS = (
    (("quaternary", "дөрөвдөгч", "holocene", "pleistocene"), "#F9F97F"),
    (("neogene", "неоген"), "#FFE619"),
    (("paleogene", "палеоген"), "#FD9A52"),
    (("early cretaceous", "доод цэрд"), "#8CCD57"),
    (("cretaceous", "цэрд"), "#7FC64E"),
    (("late jurassic", "дээд юра"), "#B3E3EE"),
    (("jurassic", "юра"), "#34B2C9"),
    (("triassic", "триас"), "#812B92"),
    (("early permian", "доод пермь", "cisuralian"), "#EF5845"),
    (("permian", "пермь"), "#F04028"),
    (("carboniferous", "карбон"), "#67A599"),
    (("middle devonian", "дунд девон"), "#F1C868"),
    (("devonian", "девон"), "#CB8C37"),
    (("silurian", "силур"), "#B3E1B6"),
    (("ordovician", "ордовик"), "#009270"),
    (("cambrian", "кембри"), "#7FA056"),
    (("proterozoic", "протерозой", "precambrian"), "#F73563"),
)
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
    margin_m: float = 500.0
    #: Modelled depth below the lowest ground in the block.
    depth_m: float = 600.0
    contact_spacing_m: float = 100.0
    orientation_spacing_m: float = 400.0
    intrusive_dip_deg: float = 80.0
    unconformity_dip_deg: float = 10.0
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
    #: A bedrock unit is modelled only within this horizontal distance of its own outcrop (or
    #: half its outcrop diameter, whichever is larger); beyond it the field is extrapolation.
    reach_m: float = 500.0


@dataclass(frozen=True)
class UnitSpec:
    code: str
    key: str
    name: str
    kind: str
    age_ma: float
    colour: tuple[float, float, float]
    description: str = ""
    colour_source: str = "kind default"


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

    @property
    def outputs(self) -> tuple[Path, ...]:
        paths = [p for p in (self.geopackage, self.voxels, self.bedrock, self.manifest_path) if p]
        paths.extend(path for _key, path in self.surfaces)
        return tuple(paths)

    def unit_by_key(self, key: str) -> UnitSpec | None:
        return next((u for u in self.units if u.key == key), None)


# --------------------------------------------------------------------------- classification


def _column(frame, candidates) -> str | None:
    lookup = {str(c).casefold(): c for c in frame.columns}
    for name in candidates:
        if name.casefold() in lookup:
            return lookup[name.casefold()]
    return None


def period_age_ma(text) -> float:
    lowered = str(text or "").casefold()
    for tokens, age in PERIOD_AGES_MA:
        if any(token in lowered for token in tokens):
            return age
    match = re.search(r"(\d+(?:\.\d+)?)\s*ma", lowered)
    return float(match.group(1)) if match else float("nan")


def classify_unit(code: str, description: str, age_text: str = "") -> str:
    """cover, intrusive, volcanic or sediment, from the description first, then the code."""

    text = f"{description} {age_text}".casefold()
    code_text = str(code)
    if code_text.startswith(("Q", "q")) or any(t in text for t in COVER_TOKENS[:2]):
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
    """The ICS chart colour of the period named in ``age_text``, or None."""

    lowered = str(age_text or "").casefold()
    for tokens, colour in ICS_PERIOD_COLOURS:
        if any(token in lowered for token in tokens):
            return _hex_colour(colour)
    return None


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


def unit_key(code: str) -> str:
    replacements = {"γ": "g", "π": "p", "δ": "d", "₁": "1", "₂": "2", "₃": "3", "₄": "4"}
    text = "".join(replacements.get(ch, ch) for ch in str(code))
    text = re.sub(r"[^A-Za-z0-9]+", "", text)
    return text or "unit"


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


def hole_summary(intervals) -> dict[str, Any]:
    """Cover thickness and first bedrock class of one hole's log, top down."""

    rows = intervals.sort_values("from_m").to_dict("records")
    cover_to = 0.0
    bedrock = "unknown"
    bedrock_from = float("nan")
    seen_rock = False
    for row in rows:
        kind = classify_log(row.get("description"))
        if kind == "cover" and not seen_rock:
            cover_to = float(row.get("to_m") or cover_to)
            continue
        if kind == "unknown":
            continue
        seen_rock = True
        bedrock = kind
        bedrock_from = float(row.get("from_m") or cover_to)
        break
    return {"cover_thickness_m": cover_to, "bedrock_class": bedrock, "bedrock_from_m": bedrock_from}


# --------------------------------------------------------------------------- inputs


def prepare_units(geology, extent, settings: ModelSettings = ModelSettings()):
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
    units: list[UnitSpec] = []
    dissolved = []
    for code, group in frame.groupby(code_column):
        geometry = group.geometry.union_all()
        description = " ".join(
            str(group[_column(geology, (c,))].iloc[0]) for c in description_columns
        )
        age_text = str(group[age_column].iloc[0]) if age_column else ""
        kind = classify_unit(str(code), description, age_text)
        colour, colour_source = unit_colour(group, geology, kind, age_text)
        age = period_age_ma(age_text)
        if not math.isfinite(age):
            age = {"cover": 1.0, "intrusive": 200.0, "volcanic": 300.0, "sediment": 400.0}[kind]
        units.append(
            UnitSpec(
                code=str(code),
                key=unit_key(str(code)),
                name=str(group[_column(geology, ("utga_description", "Name", "name"))].iloc[0])
                if _column(geology, ("utga_description", "Name", "name"))
                else str(code),
                kind=kind,
                age_ma=float(age),
                colour=colour,
                description=description[:300],
                colour_source=colour_source,
            )
        )
        dissolved.append({"code": str(code), "geometry": geometry})
    order = sorted(range(len(units)), key=lambda i: (units[i].age_ma, units[i].kind != "cover"))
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
    :func:`cover_thickness_field`), so a boundary with the cover gives the bedrock unit a soft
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
    rows.extend(
        row
        for row in soft_rows
        if by_code[row["unit"]].kind != "intrusive"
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


def cover_thickness_field(
    cover_units, polygons, drill_summary, xx, yy, settings: ModelSettings = ModelSettings()
):
    """Cover thickness (m) on the model grid: a layer under the ground rather than a surface.

    Zero at the mapped cover edge, one metre thicker per ``cover_taper`` metres inward up to the
    assumed thickness, and pulled to the logged thickness around every hole with a log (a
    weighted correction that fades out at ``log_influence_m``). A thin surficial unit modelled
    as its own implicit surface, pinned at zero on high and low edges alike, comes out as a
    smoothed terrain that puts cover on the hills and none in the valleys; this does not.
    """

    import shapely

    flat_x, flat_y = xx.ravel(), yy.ravel()
    thickness = np.zeros(flat_x.shape)
    for unit in cover_units:
        body = polygons.loc[polygons["code"] == unit.code, "geometry"]
        if not len(body):
            continue
        body = body.iloc[0]
        inside = shapely.contains_xy(body, flat_x, flat_y)
        if not inside.any():
            continue
        edge_distance = shapely.distance(
            body.boundary, shapely.points(flat_x[inside], flat_y[inside])
        )
        thickness[inside] = np.maximum(
            thickness[inside],
            np.minimum(settings.cover_thickness_m, edge_distance / settings.cover_taper),
        )
    if drill_summary is not None and len(drill_summary):
        pinned = drill_summary[
            np.isfinite(drill_summary["ground_m"]) & (drill_summary["bedrock_class"] != "unknown")
        ]
        if len(pinned):
            weights = np.zeros(flat_x.shape)
            corrections = np.zeros(flat_x.shape)
            for row in pinned.to_dict("records"):
                distance = np.hypot(flat_x - row["easting"], flat_y - row["northing"])
                weight = np.clip(1.0 - distance / settings.log_influence_m, 0.0, None) ** 2
                if not weight.any():
                    continue
                at_hole = thickness[np.argmin(distance)]
                corrections += weight * (float(row["cover_thickness_m"]) - at_hole)
                weights += weight
            has = weights > 0
            thickness[has] += corrections[has] / weights[has]
    return np.maximum(thickness, 0.0).reshape(xx.shape)


def thin_points(frame, per_unit: int, keep_sources=("historical log",)):
    """At most ``per_unit`` rows per unit, spread evenly along the input order; logs always kept."""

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


def derive_orientations(units, polygons, contacts, settings: ModelSettings = ModelSettings()):
    """One orientation per stretch of contact: the trend of the boundary with an assumed dip.

    Intrusive contacts dip steeply outward, so their pole points into the body; cover base and
    unconformities are near flat, so their pole points up. Every row records that basis.
    """

    import pandas as pd
    from shapely.geometry import Point

    rows: list[dict[str, Any]] = []
    by_code = {unit.code: unit for unit in units}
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
            if unit.kind == "intrusive" and body is not None:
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
                pole = (nx * math.sin(dip), ny * math.sin(dip), math.cos(dip))
                basis = f"contact trend, {settings.intrusive_dip_deg:g} deg dip outward (assumed)"
            else:
                dip = math.radians(settings.unconformity_dip_deg if unit.kind != "cover" else 0.0)
                pole = (0.0, 0.0, 1.0) if dip == 0 else (0.0, math.sin(dip), math.cos(dip))
                basis = (
                    "cover base, horizontal (assumed)"
                    if unit.kind == "cover"
                    else f"unconformity, {settings.unconformity_dip_deg:g} deg dip north (assumed)"
                )
            norm = math.sqrt(sum(v * v for v in pole)) or 1.0
            pole = tuple(v / norm for v in pole)
            rows.append(
                {
                    "easting": x,
                    "northing": y,
                    "elevation_m": z,
                    "unit": code,
                    "pole_x": pole[0],
                    "pole_y": pole[1],
                    "pole_z": pole[2],
                    "dip_deg": math.degrees(math.acos(max(-1.0, min(1.0, pole[2])))),
                    "dip_azimuth_deg": (math.degrees(math.atan2(pole[0], pole[1])) + 180.0) % 360.0,
                    "basis": basis,
                    "source": "derived",
                }
            )
    return pd.DataFrame(rows)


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
        summaries.append(
            {
                "hole_id": collar["hole_id"],
                "label": collar.get("label", ""),
                "easting": x,
                "northing": y,
                "ground_m": ground,
                **summary,
            }
        )
        if cover_units and math.isfinite(ground) and summary["bedrock_class"] != "unknown":
            thickness = max(float(summary["cover_thickness_m"]), 0.5)
            rows.append(
                {
                    "easting": x,
                    "northing": y,
                    "elevation_m": ground - thickness,
                    "unit": cover_units[0].code,
                    "nugget": ModelSettings().hard_nugget,
                    "basis": f"hole {collar.get('label', collar['hole_id'])}: cover {thickness:.0f} m, then {summary['bedrock_class']} (pins the cover thickness)",
                    "source": "historical log",
                }
            )
    return pd.DataFrame(rows), pd.DataFrame(summaries)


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
) -> GeologicalModel | None:
    """Build the model over ``extent_xy`` (xmin, ymin, xmax, ymax) and write every product."""

    import geopandas as gpd
    import pandas as pd
    import pyvista as pv

    from mining_pipeline.core import vector_io

    output_dir = Path(output_dir)
    xmin, ymin, xmax, ymax = (float(v) for v in extent_xy)
    m = settings.margin_m
    extent_xy = (xmin - m, ymin - m, xmax + m, ymax + m)
    notes: list[str] = []
    try:
        units, polygons = prepare_units(geology, extent_xy, settings)
    except ValueError as exc:
        notes.append(str(exc))
        return None
    if len(units) < 2:
        return None
    contacts = sample_contacts(units, polygons, terrain_of, settings)
    drill_points, drill_summary = drill_constraints(units, historical, terrain_of, extent_xy)
    cover_units = tuple(u for u in units if u.kind == "cover")
    bedrock_units = tuple(u for u in units if u.kind != "cover")
    counts = contacts.groupby("unit").size() if len(contacts) else pd.Series(dtype=int)
    kept_units = [
        u
        for u in bedrock_units
        if u == bedrock_units[-1] or int(counts.get(u.code, 0)) >= settings.min_contact_points
    ]
    dropped = [u.code for u in bedrock_units if u not in kept_units]
    if dropped:
        notes.append(
            f"unit(s) without enough contact points inside the block, folded into the basement: {', '.join(dropped)}"
        )
    bedrock_units = tuple(kept_units)
    contacts = contacts[contacts["unit"].isin([u.code for u in bedrock_units[:-1]])]
    if len(bedrock_units) < 2 or not len(contacts):
        return None
    contacts = thin_points(contacts.reset_index(drop=True), settings.max_contacts_per_unit)
    orientations = thin_points(
        derive_orientations(bedrock_units, polygons, contacts, settings),
        settings.max_orientations_per_unit,
    )
    units = (*cover_units[:1], *bedrock_units)  # model order, youngest first

    # Ground and vertical extent.
    cell = settings.cell_m
    nx = int(math.ceil((extent_xy[2] - extent_xy[0]) / cell))
    ny = int(math.ceil((extent_xy[3] - extent_xy[1]) / cell))
    gx = extent_xy[0] + (np.arange(nx) + 0.5) * cell
    gy = extent_xy[1] + (np.arange(ny) + 0.5) * cell
    xx, yy = np.meshgrid(gx, gy)
    ground = np.asarray(terrain_of(xx.ravel(), yy.ravel()), dtype=float).reshape(yy.shape)
    if not np.isfinite(ground).any():
        ground = np.full(yy.shape, float(np.nanmedian(contacts["elevation_m"])))
    ground = np.where(np.isfinite(ground), ground, np.nanmedian(ground))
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

    fields, element_ids = _compute(
        bedrock_units,
        contacts,
        orientations,
        extent,
        (nx, ny, nz),
        np.c_[xx.ravel(), yy.ravel(), ground.ravel()],
    )
    offset = len(units) - len(bedrock_units)
    unit_grid = offset + _assign_units(fields, bedrock_units, polygons, extent, cell, settings)
    # The cover: a layer from the ground down to the thickness field; the bedrock beneath it.
    thickness = (
        cover_thickness_field(cover_units[:1], polygons, drill_summary, xx, yy, settings)
        if cover_units
        else np.zeros((ny, nx))
    )
    zc = z_bottom + (np.arange(nz) + 0.5) * cell
    cover_base = ground - thickness
    if cover_units:
        in_cover = (zc[:, None, None] <= ground[None, :, :]) & (
            zc[:, None, None] > cover_base[None, :, :]
        )
        unit_grid[in_cover] = 0
    bedrock = np.full((ny, nx), -1, dtype=int)
    top_layer = np.where(
        zc[:, None, None] <= cover_base[None, :, :], np.arange(nz)[:, None, None], -1
    ).max(axis=0)
    iy_rock, ix_rock = np.nonzero(top_layer >= 0)
    bedrock[iy_rock, ix_rock] = unit_grid[top_layer[iy_rock, ix_rock], iy_rock, ix_rock]
    thickness = np.where(thickness > 0, thickness, 0.0)
    # Drill check.
    check_rows = []
    for row in drill_summary.to_dict("records"):
        if row["bedrock_class"] == "unknown" or not math.isfinite(row["ground_m"]):
            continue
        ix = int((row["easting"] - extent[0]) // cell)
        iy = int((row["northing"] - extent[2]) // cell)
        if not (0 <= ix < nx and 0 <= iy < ny):
            continue
        unit_index = int(bedrock[iy, ix])
        modelled = units[unit_index] if unit_index >= 0 else None
        modelled_cover = float(thickness[iy, ix])
        check_rows.append(
            {
                "hole_id": row["hole_id"],
                "label": row["label"],
                "easting": row["easting"],
                "northing": row["northing"],
                "logged_cover_m": row["cover_thickness_m"],
                "modelled_cover_m": modelled_cover,
                "logged_bedrock": row["bedrock_class"],
                "modelled_unit": modelled.code if modelled else "",
                "modelled_kind": modelled.kind if modelled else "",
                "agreement": (
                    "AGREES"
                    if modelled and modelled.kind == row["bedrock_class"]
                    else ("MODEL SAYS " + (modelled.kind if modelled else "nothing")).upper()
                ),
            }
        )
    drill_check = pd.DataFrame(check_rows)

    # Write products.
    output_dir.mkdir(parents=True, exist_ok=True)
    crs = f"EPSG:{target_epsg}"
    package = output_dir / f"{data_prefix}{GEOMODEL_SUFFIX}.gpkg"
    package.unlink(missing_ok=True)
    contact_table = (
        pd.concat([contacts, drill_points], ignore_index=True) if len(drill_points) else contacts
    )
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
    unit_rows = [
        {
            "unit_index": i,
            "code": u.code,
            "key": u.key,
            "name": u.name,
            "kind": u.kind,
            "age_ma": u.age_ma,
            "colour_hex": _hex(u.colour),
            "colour_source": u.colour_source,
            "relation": _relation(u, i, len(units)),
            "description": u.description,
            "contact_points": int(counts.get(u.code, 0)),
        }
        for i, u in enumerate(units)
    ]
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
    above = np.zeros((nz, ny, nx), dtype=bool)
    for iz in range(nz):
        above[iz] = zc[iz] > ground
    grid.cell_data["above_ground"] = above.ravel(order="C").astype(np.uint8)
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
        indicator = ((unit_grid == index) & ~above).astype(float)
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
        # A decimated copy as MultiPolygon Z, so the QGIS 3-D view draws the unit without plugins.
        from mining_pipeline.core.magnetics.bodies import body_surface_geometry

        light = surface.decimate(0.6) if surface.n_cells > 4000 else surface
        light = light.triangulate()
        light_faces = np.asarray(light.faces).reshape(-1, 4)[:, 1:]
        surface_rows.append(
            {
                "unit_key": unit.key,
                "code": unit.code,
                "kind": unit.kind,
                "colour_hex": _hex(unit.colour),
                "geometry": body_surface_geometry(np.asarray(light.points), light_faces),
            }
        )
    if surface_rows:
        vector_io.write_layer(
            gpd.GeoDataFrame(surface_rows, geometry="geometry", crs=crs),  # ty: ignore[no-matching-overload]
            package,
            SURFACE_LAYER,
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
    )
    agree = int((drill_check["agreement"] == "AGREES").sum()) if len(drill_check) else 0
    manifest = {
        "format_version": "1.0.0",
        "engine": "GemPy",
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
        "stack": [
            {"group": u.key, "relation": _relation(u, i, len(units))} for i, u in enumerate(units)
        ],
        "contact_points": int(len(contact_table)),
        "contact_points_from_logs": int(len(drill_points)),
        "orientations": int(len(orientations)),
        "cover_model": {
            "method": "thickness layer under the ground: zero at the mapped edge, one metre per "
            f"{settings.cover_taper:g} m inward up to the assumed thickness, pulled to the logged "
            f"thickness within {settings.log_influence_m:g} m of a hole",
            "assumed_thickness_m": settings.cover_thickness_m,
            "holes_pinning": int(len(drill_points)),
        },
        "reach": {u.key: round(_reach_m(polygons, u, settings), 1) for u in bedrock_units[:-1]},
        "point_budget": {
            "max_contacts_per_unit": settings.max_contacts_per_unit,
            "max_orientations_per_unit": settings.max_orientations_per_unit,
        },
        "orientation_basis": "derived from contact trends with assumed dips; no structural measurement on the block",
        "drill_check": {
            "holes": int(len(drill_check)),
            "agree": agree,
            "disagree": int(len(drill_check)) - agree,
        },
        "bedrock_raster": bedrock_path.name if bedrock_path else None,
        "bedrock_raster_bands": [
            "bedrock unit index",
            "cover thickness m",
            "ground elevation m used by the model",
        ],
        "voxels": voxels.name,
        "surfaces": [{"unit": key, "file": path.name} for key, path in surfaces],
        "element_ids": element_ids,
        "lith_agreement": fields.get("agreement", {}),
        "notes": notes,
        "caveat": CAVEAT,
    }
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
    )


def _hex(colour) -> str:
    return "#" + "".join(f"{int(round(v * 255)):02x}" for v in colour)


def _compute(units, contacts, orientations, extent, resolution, topography_xyz):
    """Run GemPy on the bedrock units: one ERODE group per unit, youngest first, oldest as basement.

    Returns the per-series scalar fields on the regular grid with the value each surface takes,
    GemPy's own lithology ids, and the cell indices; :func:`_assign_units` turns them into units.
    """

    import gempy as gp

    nx, ny, nz = resolution
    elements = []
    for unit in units[:-1]:
        points = contacts[contacts["unit"] == unit.code]
        poles = orientations[orientations["unit"] == unit.code]
        sp = gp.data.SurfacePointsTable.from_arrays(
            x=points["easting"].to_numpy(float),
            y=points["northing"].to_numpy(float),
            z=points["elevation_m"].to_numpy(float),
            names=[unit.key] * len(points),
            nugget=points["nugget"].to_numpy(float),
        )
        ori = gp.data.OrientationsTable.from_arrays(
            x=poles["easting"].to_numpy(float),
            y=poles["northing"].to_numpy(float),
            z=poles["elevation_m"].to_numpy(float),
            G_x=poles["pole_x"].to_numpy(float),
            G_y=poles["pole_y"].to_numpy(float),
            G_z=poles["pole_z"].to_numpy(float),
            names=[unit.key] * len(poles),
        )
        elements.append(
            gp.data.StructuralElement(
                name=unit.key, color=_hex(unit.colour), surface_points=sp, orientations=ori
            )
        )
    # One group per unit with a surface, youngest first; GemPy appends the basement (the oldest
    # unit) itself, so it gets no element of its own.
    groups = [
        gp.data.StructuralGroup(
            name=f"{element.name}_group",
            elements=[element],
            structural_relation=gp.data.StackRelationType.ERODE,
        )
        for element in elements
    ]
    frame = gp.data.StructuralFrame(structural_groups=groups, color_gen=gp.data.ColorsGenerator())
    if hasattr(frame, "basement_color"):
        frame.basement_color = _hex(units[-1].colour)
    model = gp.create_geomodel(
        project_name="block",
        extent=list(extent),
        resolution=[nx, ny, nz],
        refinement=1,
        structural_frame=frame,
    )
    gp.set_topography_from_arrays(model.grid, xyz_vertices=np.asarray(topography_xyz, dtype=float))
    model.update_transform()
    solution = gp.compute_model(model)
    values = model.grid.regular_grid.values  # (n, 3) cell centres
    n_cells = len(values)
    lith = np.asarray(solution.raw_arrays.lith_block, dtype=float)[:n_cells]
    scalar = np.asarray(solution.raw_arrays.scalar_field_matrix, dtype=float)[:, :n_cells]
    at_surface = np.asarray(solution.raw_arrays.scalar_field_at_surface_points, dtype=float)
    surface_values = []
    for series in range(len(elements)):
        row = (
            np.atleast_1d(at_surface[series]) if at_surface.ndim > 1 else np.atleast_1d(at_surface)
        )
        nonzero = np.flatnonzero(row != 0)
        surface_values.append(
            float(row[nonzero[0]] if len(nonzero) == 1 else row[min(series, len(row) - 1)])
        )
    cell = (extent[1] - extent[0]) / nx
    element_ids = {
        element.name: int(element.id) for element in model.structural_frame.structural_elements
    }
    return {
        "scalar_fields": scalar,
        "surface_values": np.asarray(surface_values),
        "lith_ids": np.rint(lith).astype(int),
        "ix": np.clip(((values[:, 0] - extent[0]) // cell).astype(int), 0, nx - 1),
        "iy": np.clip(((values[:, 1] - extent[2]) // cell).astype(int), 0, ny - 1),
        "iz": np.clip(((values[:, 2] - extent[4]) // cell).astype(int), 0, nz - 1),
        "agreement": {"lith_ids_seen": [int(v) for v in np.unique(np.rint(lith))]},
    }, element_ids


def _reach_m(polygons, unit, settings: ModelSettings) -> float:
    body = polygons.loc[polygons["code"] == unit.code, "geometry"]
    area = float(body.iloc[0].area) if len(body) else 0.0
    return max(settings.reach_m, 0.5 * math.sqrt(area))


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


def _unit_at(unit_grid, extent, cell, x, y, z):
    nz, ny, nx = unit_grid.shape
    ix = int((x - extent[0]) // cell)
    iy = int((y - extent[2]) // cell)
    iz = int((z - extent[4]) // cell)
    if not (0 <= ix < nx and 0 <= iy < ny and 0 <= iz < nz):
        return None
    return int(unit_grid[iz, iy, ix])


def _write_bedrock(path: Path, bedrock, thickness, ground, extent, cell, epsg: int):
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
        count=3,
        dtype="float32",
        crs=f"EPSG:{epsg}",
        transform=transform,
        nodata=-1.0,
        compress="deflate",
    ) as dataset:
        dataset.write(np.flipud(bedrock.astype("float32")), 1)
        dataset.write(
            np.flipud(np.where(np.isfinite(thickness), thickness, -1.0).astype("float32")), 2
        )
        dataset.write(np.flipud(np.asarray(ground, dtype="float32")), 3)
        dataset.set_band_description(1, "bedrock unit index (see manifest units)")
        dataset.set_band_description(2, "cover thickness m")
        dataset.set_band_description(3, "ground elevation m used by the model")
    return path


# --------------------------------------------------------------------------- read back


def load_geological_model(directory: Path, prefix: str) -> GeologicalModel | None:
    import fiona
    import geopandas as gpd
    import pandas as pd

    directory = Path(directory)
    manifest_path = directory / f"{prefix}{GEOMODEL_SUFFIX}.json"
    package = directory / f"{prefix}{GEOMODEL_SUFFIX}.gpkg"
    if not manifest_path.is_file() or not package.is_file():
        return None
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    units = tuple(
        UnitSpec(
            code=u["code"],
            key=u["key"],
            name=u["name"],
            kind=u["kind"],
            age_ma=float(u["age_ma"]),
            colour=_from_hex(u["colour_hex"]),
            description=u.get("description", ""),
            colour_source=u.get("colour_source", ""),
        )
        for u in manifest.get("units", [])
    )
    layers = set(fiona.listlayers(package))

    def read(layer):
        return gpd.read_file(package, layer=layer) if layer in layers else pd.DataFrame()

    surfaces = tuple(
        (s["unit"], directory / s["file"])
        for s in manifest.get("surfaces", [])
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


def unit_grid_of(model: GeologicalModel):
    """``(grid (nz, ny, nx) of unit indices, origin (x, y, z), cell)`` from the voxel block."""

    import pyvista as pv

    if model.voxels is None or not Path(model.voxels).is_file():
        return None
    grid = pv.read(model.voxels)
    centres = np.asarray(grid.cell_centers().points, dtype=float)
    unit_index = np.asarray(grid.cell_data["unit_index"], dtype=int)
    extent = model.manifest["extent"]
    cell = float(model.manifest["resolution"]["cell_m"])
    nx, ny, nz = (int(model.manifest["resolution"][k]) for k in ("nx", "ny", "nz"))
    unit_grid = np.full((nz, ny, nx), len(model.units) - 1, dtype=int)
    ix = np.clip(((centres[:, 0] - extent["xmin"]) // cell).astype(int), 0, nx - 1)
    iy = np.clip(((centres[:, 1] - extent["ymin"]) // cell).astype(int), 0, ny - 1)
    iz = np.clip(((centres[:, 2] - extent["zmin"]) // cell).astype(int), 0, nz - 1)
    unit_grid[iz, iy, ix] = unit_index
    return unit_grid, (float(extent["xmin"]), float(extent["ymin"]), float(extent["zmin"])), cell


def unit_lookup(model: GeologicalModel):
    """``lookup(eastings, northings, elevations) -> list[UnitSpec | None]`` from the voxel block."""

    loaded = unit_grid_of(model)
    if loaded is None:
        return lambda e, n, z: [None for _ in np.atleast_1d(e)]
    unit_grid, origin, cell = loaded

    def lookup(eastings, northings, elevations):
        out = []
        for x, y, z in zip(
            np.atleast_1d(eastings),
            np.atleast_1d(northings),
            np.atleast_1d(elevations),
            strict=True,
        ):
            index = _unit_at(
                unit_grid,
                (origin[0], None, origin[1], None, origin[2]),
                cell,
                float(x),
                float(y),
                float(z),
            )
            out.append(
                model.units[index] if index is not None and index < len(model.units) else None
            )
        return out

    return lookup


def scene_meshes(model: GeologicalModel | None) -> list[dict[str, Any]]:
    """Unit surfaces as scene meshes: name, colour, vertices, faces."""

    import pyvista as pv

    if model is None:
        return []
    meshes = []
    for key, path in model.surfaces:
        unit = model.unit_by_key(key)
        if unit is None or not Path(path).is_file():
            continue
        surface = pv.read(path).triangulate()
        faces = np.asarray(surface.faces).reshape(-1, 4)[:, 1:]
        meshes.append(
            {
                "name": f"{unit.code} {unit.name[:40]} ({unit.kind}, GemPy)",
                "colour": list(unit.colour),
                "vertices": np.asarray(surface.points, dtype=float),
                "faces": faces.astype(np.int64),
                "visible_default": False,
            }
        )
    return meshes
