"""Where a proposed collar or trench may stand: ground a rig or an excavator can reach and stand on.

The hole search keeps a collar only inside the licence within the analysis extent, on ground the
terrain has an elevation for and no steeper than ``designs.search.maximum_terrain_slope_deg``
across the slope baseline (``planning.collar_slopes``), and keeps a path only where it stays below
the ground; a trench is laid on the same terrain. Two optional declarations in ``designs.search``
add what the terrain alone cannot tell (the owner's request of 2 December 2026). Neither is
declared by default, and a specification without them designs exactly as before.

``reachability`` (``site_reach``; the owner's request of 7 December 2026) keeps only collars and
trenches a vehicle can drive to from the open plain over ground the terrain and the declared
Sentinel-2 water masks say it can cross. The processing standard turns it on for every
specification read through it; a specification turns it off with ``reachability: null`` and its
reason under ``standard_exceptions``.

``access`` (:class:`SiteAccess`): no-go areas (polygon layers) inside which no collar may stand
and no trench may be dug, and a tracks layer (lines) with ``max_distance_m``, farther than which
from every track no collar may stand and no trench may lie. A declared hole is never moved: it is
scored as declared and its row says how it breaks the access.

``site_terrain`` (:func:`read_site_terrain`): a finer elevation raster (a drone DTM, for example)
that collars and trenches stand on wherever it covers, the extent's terrain elsewhere: the collar
elevation, the slope and the check that a path stays below the ground read it. The raster must
state its coordinate reference system and its elevation unit, and its vertical datum is declared
and must match the extent terrain's or be shifted onto it by a declared ``vertical_offset_m``.

The surface sites stand on (:func:`collar_surface`) is read as the calculation reads its terrain,
from the raster cell holding each point. ``designs.search.bilinear_terrain`` (the audit of 13
December 2026, TRN-02; a numerical-method alternative off by default in the processing standard)
reads it bilinearly between the cell centres instead, the extent's terrain and a declared site
terrain alike: read cell by cell, a steady slope reads as flat steps and risers a cell wide, so a
collar's slope across the 25 m baseline and a trench's ground length depend on where each point
falls in its cell. The model's grid and the drilled holes keep the extent's terrain as read.

What each rule removed is counted per searched ground (``Collar_Sites.csv``, :class:`Sites`).

A hole is kept where its evidence says even where no site meets the slope limit and the vehicle
reach (the owner's decision of 8 December 2026: "keep the drillhole regardless" and mark it). A
ground that the search gives no usable design, where either rule refused a site, is searched again
with those two rules set aside and every other rule held; the designs of that search carry
:data:`SITE_FLAG`, which says which of the two each breaks. A deposit-body hole is kept where no
design meets any limit but the licence boundary (the owner's decision of 8 December 2026, which
extends the rule to every limit of the hole search): its ground is searched once more with the
hole's limits set aside too (the maximum length, the rigs and the separation from other holes),
and its flag names each limit its design breaks (:func:`limit_flags`). A trench refused only by
the vehicle reach is kept the same way. Every id a flagged design or trench is shown by carries an
asterisk (:func:`marked`), and one footnote, worded from the run's own record of its limits
(:func:`site_footnote`), says what the asterisk means.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.contracts import TrajectorySearch
from mining_pipeline.core.drilling.site_reach import REACH_FIELDS, Reach

__all__ = [
    "BEYOND_LIMITS",
    "NO_ACCESSIBLE_SITE",
    "SITE_COLUMNS",
    "SITE_FLAG",
    "SITES_FILE",
    "SiteAccess",
    "Sites",
    "access_words",
    "beyond_limits",
    "beyond_reason",
    "broken_limits",
    "collar_surface",
    "declared_sites",
    "extent_terrain",
    "flagged",
    "licence_area",
    "limit_flags",
    "marked",
    "read_access",
    "read_site_terrain",
    "reads_bilinearly",
    "site_flag",
    "site_footnote",
    "site_paths",
]

#: The table of what each collar rule removed, per searched ground, in ``06_designs``.
SITES_FILE = "Collar_Sites.csv"
#: Its columns: the candidate collar sites within reach of a ground, then how many each rule
#: removed in the order the rules are applied, then how many remained; then whether the ground was
#: searched again with the slope limit and the vehicle reach set aside (``fallback``) and how
#: many designs that search found; then whether a deposit-body ground was searched once more with
#: every limit but the licence boundary set aside (``limits_fallback``) and how many designs that
#: search found.
SITE_COLUMNS = (
    "tier",
    "region_id",
    "sites",
    "outside_boundary",
    "off_terrain",
    "too_steep",
    "in_no_go",
    "beyond_track",
    "unreachable",
    "kept",
    "kept_on_site_terrain",
    "fallback",
    "fallback_designs",
    "limits_fallback",
    "limits_fallback_designs",
)
#: The access fields a design or trench row carries where access is declared.
ACCESS_FIELDS = ("access_status", "track_distance_m")
#: The fields a design row carries where a site terrain is declared: which surface gave its
#: collar elevation and which its slope.
TERRAIN_FIELDS = ("collar_terrain", "slope_terrain")
#: The field a design or trench row carries where no design met every limit and it was kept at
#: the best design found with them set aside: each limit it breaks, joined by ``; ``, what its
#: collar breaks first (:func:`site_flag`) and then what the hole breaks (:func:`limit_flags`).
#: Empty on every other row.
SITE_FLAG = "site_flag"
TOO_STEEP, UNREACHABLE = "too steep", "unreachable"
#: The words of a flag that a collar breaks; every other word is a limit of the hole.
SITE_WORDS = (TOO_STEEP, UNREACHABLE)
#: The words of the hole's limits a kept deposit-body hole breaks.
LONGER = "longer than the {0:g} m maximum"
NO_RIG = "no declared rig can drill it"
WITHIN = "within {0:g} m of {1}"
#: What a separation flag names where the hole near it is a drilled or declared context hole,
#: which the search reads as points with no id.
UNNAMED_HOLE = "a drilled or context hole"
#: A deposit-body row's status where its hole is kept on a site no rig can reach or stand on.
NO_ACCESSIBLE_SITE = "hole proposed, no accessible site"
#: A deposit-body row's status where its hole is kept though it breaks a limit of the hole.
BEYOND_LIMITS = "hole proposed, beyond the search's limits"
#: Every site field a design row may carry, as packages copy them.
SITE_FIELDS = (*ACCESS_FIELDS, *REACH_FIELDS, *TERRAIN_FIELDS, SITE_FLAG)
MEETS = "meets the declared access"

_ACCESS_KEYS = frozenset({"no_go", "tracks", "basis"})
_NO_GO_KEYS = frozenset({"path", "layer", "name"})
_TRACK_KEYS = frozenset({"path", "layer", "name", "max_distance_m"})
_TERRAIN_KEYS = frozenset({"path", "vertical_datum", "vertical_offset_m", "basis"})
_POLYGONS = frozenset({"Polygon", "MultiPolygon"})
_LINES = frozenset({"LineString", "MultiLineString"})


def _object(block, label: str, keys: frozenset[str]) -> dict[str, Any]:
    if not isinstance(block, dict):
        raise ValueError(f"{label} must be an object, not {type(block).__name__}")
    unknown = sorted(str(key) for key in block if key not in keys)
    if unknown:
        raise ValueError(f"{label} has unknown keys {unknown}; it takes {sorted(keys)}")
    return block


def _basis(block: dict[str, Any], label: str, what: str) -> str:
    basis = block.get("basis")
    if not isinstance(basis, str) or not basis.strip():
        raise ValueError(f"{label} needs a basis: {what}")
    return basis


def _number(value, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError(f"{label} must be a finite number, not {value!r}")
    return float(value)


def _layer(item, label: str, keys: frozenset[str], *, epsg: int, resolve, kinds: frozenset[str],
           kind: str):  # fmt: skip
    """One declared vector layer read in ``epsg``: its label, its features' geometries and its
    record."""

    import shapely

    from mining_pipeline.core.spatial.vector_io import read_layer_in

    item = _object(item, label, keys)
    if not isinstance(item.get("path"), str) or not item["path"].strip():
        raise ValueError(f"{label} needs a path to a vector layer")
    path = Path(resolve(item["path"]))
    if not path.exists():
        raise FileNotFoundError(f"{label}: {path} does not exist")
    layer = item.get("layer")
    if layer is not None and not isinstance(layer, str):
        raise ValueError(f"{label}.layer must be a layer name")
    where = f"{label} ({path.name}{f', layer {layer}' if layer else ''})"
    frame = read_layer_in(path, layer, epsg)
    geometries = np.array(
        [g for g in frame.geometry if g is not None and not g.is_empty], dtype=object
    )
    if not len(geometries):
        raise ValueError(f"{where} holds no feature")
    found = sorted({g.geom_type for g in geometries} - kinds)
    if found:
        raise ValueError(f"{where} holds {', '.join(found)} features; {kind} must be "
                         f"{' or '.join(sorted(kinds))}")  # fmt: skip
    if kinds == _POLYGONS:
        # A self-crossing ring drawn by hand is repaired rather than refused; what is left of a
        # polygon with no area (a sliver collapsing to a line) is not a place.
        parts = shapely.get_parts(shapely.make_valid(geometries))
        geometries = parts[shapely.get_type_id(parts) == 3]
        if not len(geometries):
            raise ValueError(f"{where} holds no polygon with an area")
    name = item.get("name") or f"{path.name}{f' ({layer})' if layer else ''}"
    record = {
        "name": str(name),
        "path": str(item["path"]),
        "layer": layer,
        "features": len(frame),
    }
    return str(name), geometries, record


class SiteAccess:
    """The declared access (``designs.search.access``): no-go areas no collar may stand in and
    no trench may cross, and tracks no collar or trench may lie farther than ``max_distance_m``
    from. Points on a no-go area's edge count as inside it."""

    def __init__(self, *, no_go, tracks, max_distance_m: float | None, basis: str,
                 record: dict[str, Any]):  # fmt: skip
        import shapely

        #: (name, the union of its polygons) per declared no-go layer.
        self.no_go = [(name, shapely.union_all(parts)) for name, parts in no_go]
        for _, area in self.no_go:
            shapely.prepare(area)
        self.tracks = None
        if tracks is not None:
            self.tracks = shapely.STRtree(shapely.get_parts(tracks))
        self.max_distance_m = max_distance_m
        self.basis = basis
        self._record = record

    def inside(self, eastings, northings) -> list[str]:
        """The name of the no-go area each point stands in, empty where none."""

        import shapely

        x, y = np.asarray(eastings, float).ravel(), np.asarray(northings, float).ravel()
        names = np.full(len(x), "", dtype=object)
        for name, area in self.no_go:
            hit = shapely.intersects_xy(area, x, y) & (names == "")
            names[hit] = name
        return list(names)

    def track_distance(self, geometries) -> np.ndarray:
        """Each geometry's distance to the nearest track in metres; NaN where no track is
        declared."""

        geometries = np.atleast_1d(np.asarray(geometries, dtype=object))
        out = np.full(len(geometries), np.nan)
        if self.tracks is None or not len(geometries):
            return out
        index, distance = self.tracks.query_nearest(
            geometries, return_distance=True, all_matches=False
        )
        out[index[0]] = distance
        return out

    def _points(self, eastings, northings):
        import shapely

        return shapely.points(np.asarray(eastings, float), np.asarray(northings, float))

    def screen(self, eastings, northings, keep: np.ndarray) -> tuple[np.ndarray, dict[str, int]]:
        """``keep`` with the sites the access refuses removed, in turn: inside a no-go area, then
        beyond the declared distance of every track; and how many each removed."""

        keep = np.asarray(keep, bool).copy()
        counts = {"in_no_go": 0, "beyond_track": 0}
        if self.no_go and keep.any():
            where = np.flatnonzero(keep)
            names = self.inside(np.asarray(eastings)[where], np.asarray(northings)[where])
            refused = where[np.asarray([bool(name) for name in names], bool)]
            keep[refused] = False
            counts["in_no_go"] = int(len(refused))
        if self.tracks is not None and keep.any():
            where = np.flatnonzero(keep)
            points = self._points(np.asarray(eastings)[where], np.asarray(northings)[where])
            assert self.max_distance_m is not None
            refused = where[self.track_distance(points) > self.max_distance_m]
            keep[refused] = False
            counts["beyond_track"] = int(len(refused))
        return keep, counts

    def _status(self, no_go: str, distance: float) -> str:
        broken = []
        if no_go:
            broken.append(f"inside no-go area {no_go}")
        if self.max_distance_m is not None and distance > self.max_distance_m:
            broken.append(
                f"{distance:,.0f} m from the nearest track, beyond the {self.max_distance_m:g} m "
                "declared"
            )
        return "; ".join(broken) or MEETS

    def fields(self, eastings, northings) -> list[dict[str, Any]]:
        """Each point's ``access_status`` (``MEETS``, or how it breaks the access) and, where
        tracks are declared, its ``track_distance_m``."""

        names = self.inside(eastings, northings)
        distance = self.track_distance(self._points(eastings, northings).ravel())
        rows = []
        for name, metres in zip(names, distance, strict=True):
            row: dict[str, Any] = {"access_status": self._status(name, float(metres))}
            if self.tracks is not None:
                row["track_distance_m"] = round(float(metres), 1)
            rows.append(row)
        return rows

    def line_refusal(self, line) -> str | None:
        """Why the access refuses a trench along ``line`` (``in_no_go`` where it touches a no-go
        area, ``beyond_track`` where no point of it lies within the distance of a track), else
        None."""

        import shapely

        if any(shapely.intersects(area, line) for _, area in self.no_go):
            return "in_no_go"
        if self.tracks is not None:
            assert self.max_distance_m is not None
            if float(self.track_distance([line])[0]) > self.max_distance_m:
                return "beyond_track"
        return None

    def line_fields(self, line) -> dict[str, Any]:
        """A trench's access fields, as :meth:`fields` gives a collar's; the distance is the
        nearest point of the trench to a track."""

        row: dict[str, Any] = {"access_status": MEETS}
        if self.tracks is not None:
            row["track_distance_m"] = round(float(self.track_distance([line])[0]), 1)
        return row

    def record(self) -> dict[str, Any]:
        return dict(self._record)

    def words(self) -> str:
        return access_words(self._record)


def access_words(record: dict[str, Any]) -> str:
    """A declared access's rules in plain words from its record (:meth:`SiteAccess.record`, as
    ``Designs_Summary.json`` keeps it): 'outside the no-go areas of A and within 300 m of a
    track of B'."""

    parts = []
    if record.get("no_go"):
        parts.append("outside the no-go areas of " + ", ".join(n["name"] for n in record["no_go"]))
    tracks = record.get("tracks")
    if tracks:
        parts.append(f"within {tracks['max_distance_m']:g} m of a track of {tracks['name']}")
    return " and ".join(parts)


def read_access(block, *, epsg: int, resolve) -> SiteAccess | None:
    """The declared access (``designs.search.access``) read in ``epsg``, or None where the
    specification declares none. Refuses, naming the problem, a declaration without a basis or
    without either rule, an unknown key, a layer that is missing, empty, declares no CRS or
    holds the wrong kind of feature, and a distance that is not positive."""

    if block is None:
        return None
    label = "designs.search.access"
    block = _object(block, label, _ACCESS_KEYS)
    basis = _basis(block, label, "who drew the layers, from what, and why the distance")
    if block.get("no_go") is None and block.get("tracks") is None:
        raise ValueError(f"{label} declares neither no_go areas nor tracks")
    declared = block.get("no_go") or []
    items = [declared] if isinstance(declared, dict) else declared
    if not isinstance(items, list):
        raise ValueError(f"{label}.no_go must be a layer or a list of layers")
    no_go, layers = [], []
    for index, item in enumerate(items):
        name, parts, record = _layer(
            item, f"{label}.no_go[{index}]", _NO_GO_KEYS, epsg=epsg, resolve=resolve,
            kinds=_POLYGONS, kind="a no-go area",
        )  # fmt: skip
        no_go.append((name, parts))
        layers.append(record)
    tracks = distance = None
    track_record = None
    if block.get("tracks") is not None:
        where = f"{label}.tracks"
        item = _object(block["tracks"], where, _TRACK_KEYS)
        if "max_distance_m" not in item:
            raise ValueError(f"{where} needs max_distance_m, the farthest a collar may stand from "
                             "a track")  # fmt: skip
        distance = _number(item["max_distance_m"], f"{where}.max_distance_m")
        if distance <= 0:
            raise ValueError(f"{where}.max_distance_m must be positive, not {distance:g}")
        _, tracks, track_record = _layer(
            item, where, _TRACK_KEYS, epsg=epsg, resolve=resolve, kinds=_LINES, kind="a track"
        )
        track_record = {**track_record, "max_distance_m": distance}
    record = {"no_go": layers, "tracks": track_record, "basis": basis}
    return SiteAccess(no_go=no_go, tracks=tracks, max_distance_m=distance, basis=basis,
                      record=record)  # fmt: skip


def extent_vertical_datum(spec: dict[str, Any], resolve) -> str | None:
    """The vertical datum of the extent's terrain: its source declaration's
    (``.terrain-source.json``), else the specification's ``vertical_datum`` label up to any
    bracket ('EGM2008 (GEDTM30 v1.1)' is EGM2008), else None."""

    from mining_pipeline.core.terrain.global_dem import (
        canonical_vertical_datum,
        declared_vertical_datum,
    )

    if "terrain" in spec:
        declared = declared_vertical_datum(Path(resolve(spec["terrain"])))
        if declared:
            return declared
    label = str(spec.get("vertical_datum") or "").split("(")[0].strip()
    return canonical_vertical_datum(label) if label else None


def read_site_terrain(block, *, epsg: int, resolve, base, extent_datum: str | None):
    """The declared finer terrain (``designs.search.site_terrain``) laid over ``base``, the
    extent's terrain, as an ``InsetTerrain``, with its record; None where none is declared.

    Refuses, naming the problem, a declaration without a basis, a path or a vertical datum, an
    unknown key, a raster that is missing, declares no CRS or whose elevation unit cannot be
    read, a raster whose own source declaration names another datum, and a datum that is not
    the extent terrain's (``extent_datum``) unless ``vertical_offset_m``, the metres added to its
    elevations to put them on the extent terrain's datum, is declared.
    """

    if block is None:
        return None
    import rasterio
    from pyproj import CRS

    from mining_pipeline.core.spatial.raster_writers import elevation_unit_factor
    from mining_pipeline.core.terrain.global_dem import (
        canonical_vertical_datum,
        declared_vertical_datum,
        validate_terrain_source,
    )
    from mining_pipeline.core.terrain.terrain_sampling import InsetTerrain, RasterTerrain

    label = "designs.search.site_terrain"
    block = _object(block, label, _TERRAIN_KEYS)
    basis = _basis(block, label, "who made the raster, from what survey, and when")
    if not isinstance(block.get("path"), str) or not block["path"].strip():
        raise ValueError(f"{label} needs a path to an elevation raster")
    datum = block.get("vertical_datum")
    if not isinstance(datum, str) or not datum.strip():
        raise ValueError(f"{label} needs vertical_datum, the datum its elevations are heights on")
    datum = canonical_vertical_datum(datum)
    path = Path(resolve(block["path"]))
    if not path.is_file():
        raise FileNotFoundError(f"{label}: {path} does not exist")
    with rasterio.open(path) as dataset:
        if dataset.crs is None:
            raise ValueError(f"{label} {path.name} declares no coordinate reference system, so "
                             "its cells cannot be placed")  # fmt: skip
        vertical = any(c.is_vertical for c in CRS(dataset.crs).sub_crs_list)
        if not dataset.units[0] and not vertical:
            raise ValueError(
                f"{label} {path.name}: its elevation unit cannot be read (the band declares no "
                "unit and its CRS has no vertical axis); set the band's unit, metre for example, "
                "before declaring it"
            )
        try:
            factor = elevation_unit_factor(dataset)
        except ValueError as error:
            raise ValueError(f"{label} {path.name}: {error}") from error
        validate_terrain_source(dataset)
        resolution = (abs(dataset.transform.a), abs(dataset.transform.e))
        crs = dataset.crs.to_string()
    own = declared_vertical_datum(path)
    if own and own != datum:
        raise ValueError(f"{label} {path.name}: its own source declaration says {own}, the "
                         f"specification {datum}")  # fmt: skip
    offset = block.get("vertical_offset_m")
    if offset is None:
        if extent_datum is None:
            raise ValueError(
                f"{label} is on {datum} and the extent's terrain states no vertical datum (no "
                ".terrain-source.json beside it and no vertical_datum in the specification), so "
                "the two cannot be matched: declare vertical_offset_m, the metres added to its "
                "elevations to put them on the extent terrain's datum"
            )
        if extent_datum != datum:
            raise ValueError(
                f"{label} is on {datum} and the extent's terrain on {extent_datum}: declare "
                f"vertical_offset_m, the metres added to its elevations to put them on "
                f"{extent_datum}"
            )
        offset = 0.0
    offset = _number(offset, f"{label}.vertical_offset_m")
    inset = RasterTerrain(path, epsg=epsg, fallback=float("nan"), offset=offset)
    record = {
        "path": str(block["path"]),
        "crs": crs,
        "cell": [float(v) for v in resolution],
        "resolution_m": float(inset.resolution_m),
        "elevation_unit_factor": float(factor),
        "vertical_datum": datum,
        "extent_vertical_datum": extent_datum,
        "vertical_offset_m": offset,
        "basis": basis,
    }
    return InsetTerrain(inset, base), record


def extent_terrain(spec: dict[str, Any], resolve):
    """The extent's terrain of a drilling specification (its ``terrain``), as the drill
    calculation reads it: each point from the raster cell holding it, NaN beyond the raster."""

    from mining_pipeline.core.terrain.terrain_sampling import terrain_sampler

    return terrain_sampler(
        resolve(spec["terrain"]), epsg=int(spec["epsg"]), fallback_elevation=float("nan")
    )


def reads_bilinearly(spec: dict[str, Any]) -> bool:
    """Whether the specification reads the surface its collars and trenches stand on bilinearly
    between the rasters' cell centres (``designs.search.bilinear_terrain``)."""

    search = (spec.get("designs") or {}).get("search") or {}
    return TrajectorySearch.declared(search).bilinear_terrain


def collar_surface(spec: dict[str, Any], *, resolve, base):
    """The surface a drill calculation's collars and trenches stand on, and the record of its
    declared site terrain: ``base`` (the extent's terrain) where ``designs.search.site_terrain``
    is not declared (record None), else that finer terrain laid over ``base``
    (:func:`read_site_terrain`). The hole search reads each collar's elevation and slope on it
    and checks that a path stays below it; a trench is laid on it.

    Each raster is read as ``base`` reads it, from the cell holding each point, unless
    ``designs.search.bilinear_terrain`` is on (:func:`reads_bilinearly`), when every raster of the
    surface is read bilinearly between its cell centres (``terrain_sampling.read_bilinear``). The
    model's grid and the drilled holes keep the extent's terrain as the calculation reads it."""

    block = ((spec.get("designs") or {}).get("search") or {}).get("site_terrain")
    terrain, record = (base, None) if block is None else read_site_terrain(
        block, epsg=int(spec["epsg"]), resolve=resolve, base=base,
        extent_datum=extent_vertical_datum(spec, resolve),
    )  # fmt: skip
    if reads_bilinearly(spec):
        from mining_pipeline.core.terrain.terrain_sampling import read_bilinear

        terrain = read_bilinear(terrain)
    return terrain, record


def licence_area(spec: dict[str, Any], resolve):
    """The licence the specification's ``boundary`` outlines, in its EPSG, as one geometry."""

    from mining_pipeline.core.spatial.vector_io import read_boundary_in

    return read_boundary_in(resolve(spec["boundary"]), int(spec["epsg"])).geometry.union_all()


def site_paths(spec: dict[str, Any], resolve) -> list[Path]:
    """The files the site declarations read, each checked as the run will read it, so a
    declaration that cannot be read is refused before a run exists."""

    from mining_pipeline.core.drilling.site_reach import reachability_paths

    search = (spec.get("designs") or {}).get("search") or {}
    found: list[Path] = reachability_paths(search.get("reachability"), resolve)
    access, terrain = search.get("access"), search.get("site_terrain")
    if access is None and terrain is None:
        return found
    epsg = int(spec["epsg"])
    if access is not None:
        read_access(access, epsg=epsg, resolve=resolve)
        items = access.get("no_go") or []
        for item in [items] if isinstance(items, dict) else items:
            found.append(Path(resolve(item["path"])))
        if access.get("tracks") is not None:
            found.append(Path(resolve(access["tracks"]["path"])))
    if terrain is not None:

        def flat(x, y):
            return np.zeros(np.broadcast_shapes(np.shape(x), np.shape(y)))

        read_site_terrain(
            terrain, epsg=epsg, resolve=resolve, base=flat,
            extent_datum=extent_vertical_datum(spec, resolve),
        )  # fmt: skip
        found.append(Path(resolve(terrain["path"])))
    return found


@dataclass
class Sites:
    """What proposed collars and trenches stand on (``terrain``: the extent's terrain, or the
    declared finer terrain laid over it), the declared ``access`` and the vehicle ``reach``, with
    what each collar rule removed per searched ground (``tally``, rows of :data:`SITE_COLUMNS`)."""

    terrain: Any
    access: SiteAccess | None = None
    #: The declared finer terrain's record, with its coverage of the analysis grid.
    site_terrain: dict[str, Any] | None = None
    tally: list[dict[str, Any]] = field(default_factory=list)
    reach: Reach | None = None
    #: Whether ``terrain`` is read bilinearly between its rasters' cell centres
    #: (``designs.search.bilinear_terrain``) rather than from the cell holding each point.
    bilinear: bool = False

    @property
    def declared(self) -> bool:
        """Whether any rule beyond the boundary, the terrain and the slope applies, so the run
        notes what the rules removed."""

        return self.access is not None or self.site_terrain is not None or self.reach is not None

    def count(self, tier: str, region: dict[str, Any]) -> None:
        """Add a searched ground's counts (``planning.search_region`` leaves them on it)."""

        self.tally.append({"tier": tier, "region_id": region["region_id"],
                           **region.get("collar_sites", {})})  # fmt: skip

    def table(self) -> pd.DataFrame:
        flags = ("fallback", "limits_fallback")
        rows = [
            {key: row.get(key, False if key in flags else 0) for key in SITE_COLUMNS}
            for row in self.tally
        ]
        return pd.DataFrame(rows, columns=list(SITE_COLUMNS))

    def totals(self) -> dict[str, int]:
        """Each count summed over the grounds searched; ``fallback`` is the number of grounds
        searched again with the slope limit and the vehicle reach set aside, ``limits_fallback``
        those searched once more with every limit but the licence boundary set aside."""

        table = self.table()
        return {key: int(table[key].sum()) for key in SITE_COLUMNS[2:]}

    def rules(self, search) -> str:
        """The collar rules in the order they are applied, in plain words."""

        from mining_pipeline.core.drilling.planning import SLOPE_BASELINE_M

        surface = (
            "the declared site terrain where it covers and the extent's terrain elsewhere"
            if self.site_terrain is not None
            else "the extent's terrain"
        )
        if self.bilinear:
            surface += (
                ", read bilinearly between the cell centres (designs.search.bilinear_terrain),"
            )
        rules = [
            "inside the licence within the analysis extent",
            f"where {surface} has an elevation",
            f"no steeper than {search.maximum_terrain_slope_deg:g} degrees across "
            f"{SLOPE_BASELINE_M:g} m (designs.search.maximum_terrain_slope_deg)",
        ]
        if self.access is not None:
            if self.access.no_go:
                rules.append("outside the declared no-go areas")
            if self.access.tracks is not None:
                rules.append(f"within {self.access.max_distance_m:g} m of a declared track")
        if self.reach is not None:
            rules.append(f"{self.reach.words()} (designs.search.reachability)")
        return "; ".join(rules)

    def record(self, search) -> dict[str, Any]:
        """``Designs_Summary.json``'s ``collar_sites``: the rules, the totals and what was
        declared."""

        from mining_pipeline.core.drilling.planning import SLOPE_BASELINE_M

        # Only a run that turns the bilinear read on says so, so a run of the method of record
        # writes the record it wrote before the setting existed.
        bilinear = {"bilinear_terrain": True} if self.bilinear else {}
        return {
            "file": SITES_FILE,
            "rules": self.rules(search),
            **bilinear,
            "slope_baseline_m": SLOPE_BASELINE_M,
            "maximum_terrain_slope_deg": float(search.maximum_terrain_slope_deg),
            # The hole's limits a deposit-body hole kept beyond them is flagged against, which
            # its footnote names.
            "maximum_length_m": float(search.maximum_length_m),
            "minimum_separation_m": float(search.minimum_separation_m),
            "grounds_searched": len(self.tally),
            "totals": self.totals(),
            "access": None if self.access is None else self.access.record(),
            "site_terrain": self.site_terrain,
            "reachability": None if self.reach is None else self.reach.record(),
        }

    def note(self, search) -> str | None:
        """The run's note on its collar sites, where an access or a site terrain is declared, the
        vehicle reach applies or a ground was searched again with the slope limit set aside."""

        if not self.declared:
            fallback = self.fallback_words(search)
            return f"Collar sites ({SITES_FILE}):{fallback}" if fallback else None
        t = self.totals()
        parts = [
            f"{t['outside_boundary']} lay outside the licence or the analysis extent",
            f"{t['off_terrain']} where the terrain has no elevation",
            f"{t['too_steep']} on ground steeper than {search.maximum_terrain_slope_deg:g} degrees",
        ]
        if self.access is not None:
            if self.access.no_go:
                parts.append(f"{t['in_no_go']} inside the declared no-go areas")
            if self.access.tracks is not None:
                parts.append(f"{t['beyond_track']} farther than {self.access.max_distance_m:g} m "
                             "from a declared track")  # fmt: skip
        if self.reach is not None:
            parts.append(f"{t['unreachable']} where no vehicle can drive from the open plain")
        kept = f"{t['kept']} remained"
        if self.site_terrain is not None:
            kept += f", {t['kept_on_site_terrain']} of them on the site terrain"
        return (
            f"Collar sites ({SITES_FILE}): of {t['sites']} candidate collar sites within reach of "
            f"the {len(self.tally)} grounds searched, "
            + ", ".join(parts)
            + f"; {kept}."
            + self.fallback_words(search)
        )

    def fallback_words(self, search) -> str:
        """What the run's note adds where a ground was searched again with the slope limit and
        the vehicle reach set aside; nothing where none was."""

        searched = [row for row in self.tally if row.get("fallback")]
        beyond = [row for row in self.tally if row.get("limits_fallback")]
        words = ""
        if searched:
            grounds = ", ".join(
                f"{row['region_id']} ({row.get('fallback_designs', 0)} designs)" for row in searched
            )
            rules = f"the {search.maximum_terrain_slope_deg:g} degree slope limit"
            if self.reach is not None:
                rules += " and the vehicle reach"
            words += (
                f" At {len(searched)} ground(s) no design could stand on a site that met {rules}, "
                f"so each was searched again with {rules} set aside and every other rule held "
                f"(the owner's decision of 8 December 2026): {grounds}; a hole proposed from that "
                f"search carries {SITE_FLAG} and an asterisk after its id."
            )
        if beyond:
            grounds = ", ".join(
                f"{row['region_id']} ({row.get('limits_fallback_designs', 0)} designs)"
                for row in beyond
            )
            words += (
                f" At {len(beyond)} deposit-body ground(s) no design met every limit even so, so "
                "each was searched once more with every limit but the licence boundary set aside "
                f"(the slope, the vehicle reach, the {search.maximum_length_m:g} m maximum "
                f"length, the rigs and the {search.minimum_separation_m:g} m separation; the "
                f"owner's decision of 8 December 2026): {grounds}; a hole proposed from that "
                f"search carries {SITE_FLAG}, naming each limit it breaks, and an asterisk after "
                "its id."
            )
        return words

    def declared_notes(self, rows: list[dict[str, Any]]) -> list[str]:
        """The run's notes on declared holes (``rows``, their design rows) that break the access
        or that no vehicle reaches: each is scored where it is declared and never moved."""

        notes = []
        broken = [
            f"{row['design_id']} ({row['access_status']})"
            for row in rows
            if row.get("access_status", MEETS) != MEETS
        ]
        if broken:
            notes.append(
                "Declared holes that break the declared access (designs.search.access), scored "
                "where they are declared and not moved: " + "; ".join(broken) + "."
            )
        unreachable = [str(row["design_id"]) for row in rows if row.get("reachable") is False]
        if unreachable:
            notes.append(
                "Declared holes no vehicle can drive to from the open plain "
                "(designs.search.reachability), scored where they are declared and not moved: "
                + ", ".join(unreachable)
                + "."
            )
        return notes

    def no_collar_reason(self) -> str:
        access = "access, " if self.access is not None else ""
        reach = "vehicle reach, " if self.reach is not None else ""
        return (
            f"no collar and path satisfies the boundary, slope, {access}{reach}rig and separation "
            "limits"
        )


def site_words(row: dict[str, Any]) -> str | None:
    """A design row's site fields in plain words ('access: meets the declared access; 120 m from
    the nearest track; reachable by vehicle, 1,240 m over the ground from outside the licence or a
    declared track; collar and slope on the site terrain'), None where it carries none."""

    parts = []
    status = row.get("access_status")
    if isinstance(status, str) and status:
        parts.append(f"access: {status}")
    distance = row.get("track_distance_m")
    if isinstance(distance, int | float) and math.isfinite(distance):
        parts.append(f"{distance:,.0f} m from the nearest track")
    reachable = row.get("reachable")
    if isinstance(reachable, str):
        # A table read back from its CSV can hold the flag as a word.
        reachable = {"True": True, "False": False}.get(reachable)
    if isinstance(reachable, bool | np.bool_):
        route = row.get("route_length_m")
        parts.append(
            f"reachable by vehicle, {route:,.0f} m over the ground from outside the licence "
            "or a declared track"
            if reachable and isinstance(route, int | float) and math.isfinite(route)
            else "no vehicle route from the open plain"
        )
    collar, slope = row.get("collar_terrain"), row.get("slope_terrain")
    if isinstance(collar, str) and collar:
        parts.append(
            f"collar and slope on the {collar} terrain"
            if slope == collar
            else f"collar on the {collar} terrain, slope on the {slope} terrain"
        )
    sited, limits = _flag_parts(row)
    if sited:
        parts.append(f"no accessible site ({'; '.join(sited)})")
    if limits:
        parts.append(f"beyond the search's limits ({'; '.join(limits)})")
    return "; ".join(parts) or None


def site_flag(slope_deg: float, reachable, maximum_slope_deg: float) -> str:
    """Which of the collar slope limit and the vehicle reach a site breaks: ``too steep``,
    ``unreachable``, both joined by ``; ``, or empty where it breaks neither. ``reachable`` is
    None where the vehicle reach does not apply."""

    broken = []
    if math.isfinite(slope_deg) and slope_deg > maximum_slope_deg:
        broken.append(TOO_STEEP)
    if reachable is False or reachable is np.False_:
        broken.append(UNREACHABLE)
    return "; ".join(broken)


def limit_flags(design: dict[str, Any], search, rigs, existing, named=()) -> list[str]:
    """Each limit of the hole a design breaks (``design``: a design row with its collar,
    azimuth, dip and length): longer than ``search.maximum_length_m``; no declared rig of
    ``rigs`` takes its core size, inclination and length; within ``search.minimum_separation_m``
    of a hole it keeps clear of (``existing``: their paths, each a polyline, measured exactly by
    ``planning.clearance``), named where it is one of ``named`` (the holes proposed before it,
    each a row with ``drill_hole_id`` and its design), else a drilled or context hole."""

    from mining_pipeline.core.drilling.planning import (
        clearance,
        design_path,
        paths_apart,
        segments_of,
    )

    broken = []
    length = float(design["planned_depth_m"])
    if length > float(search.maximum_length_m) + 1e-6:
        broken.append(LONGER.format(float(search.maximum_length_m)))
    inclination = round(abs(float(design["dip_deg"])), 6)
    if not any(rig.accepts(search.core_size, inclination, length) for rig in rigs):
        broken.append(NO_RIG)
    if existing is not None and len(existing):
        separation = float(search.minimum_separation_m)
        path = design_path(design, search)
        if clearance(path, segments_of(existing)) < separation:
            names = [
                str(hole["drill_hole_id"])
                for hole in named
                if not paths_apart(path, design_path(hole, search), separation)
            ]
            broken.append(WITHIN.format(separation, ", ".join(names) or UNNAMED_HOLE))
    return broken


def _flag_parts(row) -> tuple[list[str], list[str]]:
    """A row's flag split into what its collar breaks and what the hole breaks."""

    if not flagged(row):
        return [], []
    words = [word for word in str(row[SITE_FLAG]).split("; ") if word]
    return [w for w in words if w in SITE_WORDS], [w for w in words if w not in SITE_WORDS]


def broken_limits(row) -> list[str]:
    """The limits of the hole (its length, the rigs or the separation) a row's flag names, beside
    what its collar breaks; none on a row of the ordinary search or kept only for its site."""

    return _flag_parts(row)[1]


def beyond_limits(row) -> bool:
    """Whether a row's flag names a limit of the hole: a deposit-body hole kept though no design
    met every limit but the licence boundary."""

    return bool(broken_limits(row))


def beyond_reason(counts: dict[str, Any], minimum_m: float) -> str:
    """Why a deposit-body ground searched with every limit but the licence boundary set aside
    still gave no hole, from that search's counts (``counts``: ``planning.search_region``'s, with
    the ``designs`` it found): what is never set aside (the licence boundary, the terrain and a
    declared access) leaves no collar site, or no path from the sites it leaves reaches the body,
    or none runs ``minimum_m`` through it."""

    held = "the licence boundary, which is never set aside"
    if not counts.get("kept"):
        return (
            f"no collar site within reach lies inside {held}, on the terrain and within any "
            f"declared access ({int(counts.get('outside_boundary', 0))} of the "
            f"{int(counts.get('sites', 0))} sites within reach lie outside the licence), even "
            "with every other limit set aside (the owner's decision of 8 December 2026)"
        )
    designs = int(counts.get("designs", 0))
    if not designs:
        return (
            f"no path from the {int(counts['kept'])} collar sites inside the licence reaches the "
            f"body and stays inside {held} and below the ground, even with every other limit "
            "set aside (the owner's decision of 8 December 2026)"
        )
    return (
        f"none of the {designs} designs inside {held}, found with every other limit set aside "
        f"(the owner's decision of 8 December 2026), runs {minimum_m:g} m through the body's "
        "own cells"
    )


def flagged(row) -> bool:
    """Whether a design's or trench's row (a dict, a table row or a record read back from a CSV)
    carries a site flag: it was kept though no site met the slope limit and the vehicle reach."""

    value = row.get(SITE_FLAG) if hasattr(row, "get") else None
    return isinstance(value, str) and bool(value.strip())


def marked(name, row) -> str:
    """``name`` as every page, table and view shows a flagged hole or trench: with an asterisk
    after it, which :func:`site_footnote` explains; unchanged where ``row`` carries no flag."""

    return f"{name}*" if flagged(row) else str(name)


def site_footnote(
    record: dict[str, Any] | None, *, trench: bool = False, beyond: bool = False
) -> str:
    """The one footnote an asterisk after a hole's or trench's id refers to, worded from the
    run's record of its limits: ``Designs_Summary.json``'s ``collar_sites`` for a hole (its
    ``maximum_terrain_slope_deg`` and ``reachability``, and where a hole it explains breaks a
    limit of the hole, ``beyond``, its ``maximum_length_m`` and ``minimum_separation_m``), its
    ``trenches`` for a trench (its ``reachability``; a trench is dug as the slope allows, so only
    the reach can leave it without a line). The 3-D view's dictionary holds its Mongolian
    (``scene_i18n.ts``)."""

    record = record or {}
    if beyond and not trench:
        return (
            "* No design for this hole meets every limit of the hole search (the collar slope "
            f"and vehicle access, the {float(record['maximum_length_m']):g} m maximum hole "
            f"length, the declared rigs and the {float(record['minimum_separation_m']):g} m "
            "separation from other holes): it is the best design found with them set aside, the "
            "licence boundary held, and its flag names each limit it breaks. Access must be "
            "built or the site checked in the field, and the hole's length, rig and separation "
            "checked, before it is drilled."
        )
    reach = record.get("reachability") or {}
    access = ""
    if reach:
        access = (
            f" ({float(reach['travel_grade_deg']):g}° along a vehicle's way, "
            f"{float(reach['side_slope_deg']):g}° across it)"
        )
    if trench:
        return (
            f"* No line for this trench meets the vehicle-access limits{access}: no vehicle "
            "reaches any point of it from open ground or a declared track (a hilltop or a ridge "
            "ringed by steep slopes). Access must be built, or the site checked in the field, "
            "before it is dug."
        )
    slope = float(record["maximum_terrain_slope_deg"])
    if not reach:
        return (
            f"* No site for this hole meets the {slope:g}° collar slope limit: its collar stands "
            "on steep ground. Access must be built, or the site checked in the field, before it "
            "is drilled."
        )
    return (
        f"* No site for this hole meets the {slope:g}° collar slope and vehicle-access "
        f"limits{access}: its collar stands on steep ground, or on ground no vehicle reaches "
        "from open ground or a declared track (a hilltop or a ridge ringed by steep slopes). "
        "Access must be built, or the site checked in the field, before it is drilled."
    )


def declared_sites(spec: dict[str, Any], *, resolve, base, extent=None, grid=None) -> Sites:
    """The sites a drill calculation's specification declares, on ``base`` (the extent's
    terrain). With ``extent`` and ``grid`` (the analysis extent and its voxel grid) the declared
    site terrain's coverage of the grid's columns inside the extent is recorded, with how far it
    lies above the extent's terrain there; one that covers none of them is refused. With
    ``extent`` the vehicle reach is built over the licence on the terrain the sites stand on
    (``site_reach.build_reach``), where ``designs.search.reachability`` sets it."""

    from mining_pipeline.core.drilling.site_reach import build_reach, read_reachability

    search = (spec.get("designs") or {}).get("search") or {}
    rule = read_reachability(search.get("reachability"), resolve=resolve)
    bilinear = reads_bilinearly(spec)
    if search.get("access") is None and search.get("site_terrain") is None and rule is None:
        return Sites(terrain=collar_surface(spec, resolve=resolve, base=base)[0], bilinear=bilinear)
    epsg = int(spec["epsg"])
    access = read_access(search.get("access"), epsg=epsg, resolve=resolve)
    terrain, record = collar_surface(spec, resolve=resolve, base=base)
    if record is not None and extent is not None and grid is not None:
        record["coverage"] = _coverage(terrain, extent, grid)
    reach = None
    if rule is not None and extent is not None:
        reach = build_reach(
            terrain, rule=rule, licence=licence_area(spec, resolve), access=access, epsg=epsg
        )
    return Sites(
        terrain=terrain, access=access, site_terrain=record, reach=reach, bilinear=bilinear
    )


def _coverage(terrain, extent, grid) -> dict[str, Any]:
    """How many of the grid's column centres inside the extent the site terrain covers, and
    the site terrain less the extent's terrain at them (a datum mismatch shows as a large
    steady difference; a surface model against a ground model as a positive one)."""

    import shapely

    x0, y0, _ = grid.origin
    nx, ny = grid.shape[:2]
    xs = x0 + (np.arange(nx) + 0.5) * grid.cell
    ys = y0 + (np.arange(ny) + 0.5) * grid.cell
    gx, gy = (a.ravel() for a in np.meshgrid(xs, ys, indexing="ij"))
    inside = shapely.contains_xy(extent, gx, gy)
    gx, gy = gx[inside], gy[inside]
    fine = np.asarray(terrain.inset(gx, gy), float)
    covered = np.isfinite(fine)
    if not covered.any():
        raise ValueError(
            "designs.search.site_terrain covers none of the analysis grid's column centres inside "
            "the analysis extent"
        )
    difference = fine[covered] - np.asarray(terrain.base(gx[covered], gy[covered]), float)
    difference = difference[np.isfinite(difference)]
    record: dict[str, Any] = {
        "grid_columns_in_extent": int(len(gx)),
        "grid_columns_covered": int(covered.sum()),
        "share_covered": float(covered.mean()),
    }
    if len(difference):
        p5, p50, p95 = np.percentile(difference, (5, 50, 95))
        record["minus_extent_terrain_m"] = {
            "p05": round(float(p5), 2),
            "median": round(float(p50), 2),
            "p95": round(float(p95), 2),
        }
    return record
