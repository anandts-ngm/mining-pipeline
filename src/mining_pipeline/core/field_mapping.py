"""QField capture databases, unioned into one field dataset.

A recon campaign does not arrive as one file. Each geologist syncs their own device, so the
record is a pile of dated per-person archives, and alongside them sits a periodically compiled
master. Neither is sufficient on its own: the master is a snapshot that stops at the day it was
compiled, and the per-device captures only hold what that person walked. Reading one and calling
it the campaign silently discards the rest.

The two shapes also disagree about their own column names - the master renamed ``observation_id``
to ``obs_id`` and quietly fixed a ``rock_discription`` typo that the field template still carries.
Aliasing them onto one vocabulary here is what lets everything downstream ask a single question
of the whole campaign.
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - import cost only matters at runtime
    import geopandas as gpd

__all__ = [
    "CANONICAL_COLUMNS",
    "FieldCapture",
    "FieldDataset",
    "FieldMappingError",
    "discover_captures",
    "layer_kind",
    "read_campaign",
]


class FieldMappingError(Exception):
    """The capture set cannot be read as QField output."""


#: Canonical column name -> the spellings found across template versions. Order is preference:
#: whichever alias a layer actually carries is renamed to the first entry.
CANONICAL_COLUMNS: dict[str, tuple[str, ...]] = {
    "observation_id": ("observation_id", "obs_id"),
    "planned_point_id": ("planned_point_id", "planned_obs_id"),
    "rock_description": ("rock_description", "rock_discription"),
}

#: The layer kinds a capture may contribute. Anything unrecognised is carried through untouched
#: under its own name rather than dropped, so a new template version degrades to "extra layer"
#: instead of to silent data loss.
_KINDS: tuple[str, ...] = (
    "observation",
    "sample",
    "structure",
    "track",
    "plan_route",
    "plan_point",
    "license_boundary",
)

#: Everything that is not a word: date stamps, ordinals, separators.
_NON_WORD = re.compile(r"[^a-z]+")


def _tokens(name: str) -> list[str]:
    """The words in a layer name, with dates, ordinals and separators discarded.

    Capture layers are named by whoever made them that morning, so the same thing arrives as
    ``route_0610``, ``route_20260608``, ``qfield_plan_route`` and ``Structure2_20260602``. What
    survives stripping the numbers is the part that carries meaning.
    """

    return [token for token in _NON_WORD.split(name.strip().casefold()) if token]


def layer_kind(name: str) -> str | None:
    """Map a layer name onto a canonical kind, or ``None`` if it is not one of ours."""

    tokens = _tokens(name)
    if not tokens:
        return None
    joined = "_".join(tokens)
    if joined in _KINDS:
        return joined
    words = set(tokens)
    if "license" in words and "boundary" in words:
        return "license_boundary"
    # A trench (shurf) point is not a planned traverse station; keep it out of both.
    if "shurf" in words:
        return None
    if "route" in words:
        return "plan_route"
    if words & {"point", "points"}:
        return "plan_point"
    for kind in ("observation", "sample", "structure", "track"):
        if kind in words:
            return kind
    return None


@dataclass(frozen=True)
class FieldCapture:
    """One capture database, and where it came from."""

    archive: Path
    inner_path: str
    #: Device owner, taken from the archive name (``20260610_11AZ`` -> ``AZ``).
    geologist: str
    is_master: bool

    @property
    def uri(self) -> str:
        """A GDAL path that reads the database in place, without expanding the archive."""

        return f"/vsizip/{self.archive.as_posix()}/{self.inner_path}"

    @property
    def label(self) -> str:
        return f"{self.archive.stem}:{Path(self.inner_path).name}"


@dataclass
class FieldDataset:
    """The merged campaign, one GeoDataFrame per kind."""

    layers: dict[str, gpd.GeoDataFrame] = field(default_factory=dict)
    captures: list[FieldCapture] = field(default_factory=list)
    #: Records dropped per kind because they genuinely repeated. QField resyncs do repeat a
    #: record; they are dropped but counted, because a rising count means a device is
    #: re-uploading rather than that the campaign grew.
    duplicates: dict[str, int] = field(default_factory=dict)
    #: Identifiers carried by records at more than one location. Both are kept - two places is
    #: two records - but a shared identifier is a field data-entry error that has to be visible,
    #: because every downstream join on that identifier will be ambiguous.
    identifier_conflicts: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: Layer names found in a capture that this module does not recognise, with how many features
    #: each held. Recording them is the difference between "the campaign has no vein data" and
    #: "the vein data is in a layer nobody mapped".
    unrecognised_layers: dict[str, int] = field(default_factory=dict)

    def count(self, kind: str) -> int:
        frame = self.layers.get(kind)
        return 0 if frame is None else len(frame)


#: ``20260610_11AZ`` -> ``AZ``; ``20260613_SH`` -> ``SH``.
_GEOLOGIST = re.compile(r"([A-Za-z]{2,4})$")


def _geologist_from(name: str) -> str:
    matched = _GEOLOGIST.search(Path(name).stem)
    return matched.group(1).upper() if matched else "UNKNOWN"


def discover_captures(root: str | Path) -> list[FieldCapture]:
    """Every GeoPackage inside every QField archive below ``root``."""

    root = Path(root)
    if not root.is_dir():
        raise FieldMappingError(f"QField capture root does not exist: {root}")
    found: list[FieldCapture] = []
    for archive in sorted(root.rglob("*.zip")):
        try:
            with zipfile.ZipFile(archive) as bundle:
                inner = [n for n in bundle.namelist() if n.casefold().endswith(".gpkg")]
        except zipfile.BadZipFile:
            continue  # a truncated sync is reported by the caller's inventory, not here
        for name in sorted(inner):
            found.append(
                FieldCapture(
                    archive=archive,
                    inner_path=name,
                    geologist=_geologist_from(archive.name),
                    is_master="master" in Path(name).name.casefold(),
                )
            )
    return found


def _canonicalise(frame: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    renames: dict[str, str] = {}
    for canonical, aliases in CANONICAL_COLUMNS.items():
        if canonical in frame.columns:
            continue
        for alias in aliases:
            if alias in frame.columns:
                renames[alias] = canonical
                break
    return frame.rename(columns=renames) if renames else frame


def read_campaign(root: str | Path, *, target_epsg: int | None = None) -> FieldDataset:
    """Read and union every capture below ``root``.

    The master and the per-device captures are unioned rather than reconciled: on this campaign
    their identifier ranges do not intersect at all, because the master stops where the later
    field days begin. Deduplication is by identifier and only removes a record that genuinely
    repeats, which is a device resync artefact rather than two observations.
    """

    import geopandas as gpd
    import pandas as pd

    captures = discover_captures(root)
    if not captures:
        raise FieldMappingError(f"no QField archives found below {root}")

    collected: dict[str, list[gpd.GeoDataFrame]] = {}
    duplicates: dict[str, int] = {}
    unrecognised: dict[str, int] = {}
    conflicts: dict[str, tuple[str, ...]] = {}
    for capture in captures:
        try:
            names = gpd.list_layers(capture.uri)["name"].tolist()
        except Exception:  # noqa: BLE001 - an unreadable capture must not lose the others
            continue
        for name in names:
            kind = layer_kind(name)
            if kind is None:
                try:
                    skipped = gpd.read_file(capture.uri, layer=name)
                except Exception:  # noqa: BLE001 - an unreadable extra layer is still a note
                    unrecognised[name] = unrecognised.get(name, 0)
                else:
                    unrecognised[name] = unrecognised.get(name, 0) + len(skipped)
                continue
            try:
                frame = gpd.read_file(capture.uri, layer=name)
            except Exception:  # noqa: BLE001 - same reason
                continue
            if frame.empty:
                continue
            frame = _canonicalise(frame)
            frame["source_capture"] = capture.label
            frame["source_geologist"] = capture.geologist
            frame["source_is_master"] = capture.is_master
            if target_epsg is not None and frame.crs is not None:
                frame = frame.to_crs(epsg=target_epsg)
            collected.setdefault(kind, []).append(frame)

    layers: dict[str, gpd.GeoDataFrame] = {}
    for kind, frames in collected.items():
        merged = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            pd.concat(frames, ignore_index=True), crs=frames[0].crs, geometry="geometry"
        )
        merged = _fold_case_variant_columns(merged)
        merged, dropped = _deduplicate(merged, kind)
        if dropped:
            duplicates[kind] = dropped
        shared = _shared_identifiers(merged, kind)
        if shared:
            conflicts[kind] = shared
        layers[kind] = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            merged, crs=frames[0].crs, geometry="geometry"
        )

    return FieldDataset(
        layers=layers,
        captures=captures,
        duplicates=duplicates,
        identifier_conflicts=conflicts,
        unrecognised_layers=unrecognised,
    )


def _fold_case_variant_columns(frame):
    """Coalesce columns whose names differ only in case into one.

    Captures made on different mornings spell the same field ``Route_ID``, ``Route_id`` and
    ``route_ID``. Concatenating them yields three sparse columns, and a GeoPackage cannot hold
    them: field names there are case-insensitive, so writing the second one fails with
    ``FieldError: Error adding field``. Folding has to happen before deduplication as well as
    before writing, because three spellings of one value look like three different payloads to a
    content comparison.

    Values are coalesced first-non-null in column order, which is safe precisely because these
    are the same field: a record populates whichever spelling its own capture used, and no record
    populates two.
    """

    groups: dict[str, list[str]] = {}
    for column in frame.columns:
        if column == "geometry":
            continue
        groups.setdefault(str(column).casefold(), []).append(column)
    duplicated = {key: names for key, names in groups.items() if len(names) > 1}
    if not duplicated:
        return frame
    for names in duplicated.values():
        keep, *rest = names
        combined = frame[keep]
        for other in rest:
            combined = combined.combine_first(frame[other])
        frame[keep] = combined
        frame = frame.drop(columns=rest)
    return frame


def _shared_identifiers(frame, kind: str) -> tuple[str, ...]:
    """Identifiers that survive dedup on more than one record, i.e. one id at two places."""

    key = f"{kind}_id"
    if key not in frame.columns:
        return ()
    counts = frame[key].value_counts(dropna=True)
    return tuple(str(value) for value in counts[counts > 1].index)


#: Columns this module adds. They differ between copies of the same record, so a content
#: comparison has to ignore them or nothing would ever match.
_PROVENANCE = ("source_capture", "source_geologist", "source_is_master")

#: Columns that carry a record's edit time, most authoritative first.
_RECENCY_COLUMNS = ("updated_at", "created_at", "work_date")


def _content_signature(frame, geometry_signature, *, ignore=()):
    """A bytes-safe, order-stable signature of everything a record says.

    ``repr`` rather than ``astype(str)``: QField layers can carry a BLOB column, and decoding
    those bytes as UTF-8 raises rather than yielding a comparable value.
    """

    payload = [
        column
        for column in frame.columns
        if column not in _PROVENANCE and column != "geometry" and column not in ignore
    ]
    if not payload:
        return geometry_signature
    return geometry_signature + "|" + frame[payload].map(repr).agg("|".join, axis=1)


def _order_by_recency(frame):
    """Most recently edited first, so that keeping the first copy keeps the current one.

    Concatenation order is archive filename order, which is not chronology. Keeping the first
    copy of an edited record therefore kept the *pre-edit* version: a correction made on the 13th
    lost to the original synced on the 10th, and was counted as a duplicate rather than an edit.
    """

    import pandas as pd

    available = [column for column in _RECENCY_COLUMNS if column in frame.columns]
    if not available:
        return frame
    ordering = frame[available].apply(lambda column: pd.to_datetime(column, errors="coerce"))
    ranked = frame.assign(**{f"_recency_{i}": ordering[c] for i, c in enumerate(available)})
    sort_columns = [f"_recency_{i}" for i in range(len(available))]
    ranked = ranked.sort_values(sort_columns, ascending=False, na_position="last", kind="stable")
    return ranked.drop(columns=sort_columns)


def _deduplicate(merged: gpd.GeoDataFrame, kind: str) -> tuple[gpd.GeoDataFrame, int]:
    """Collapse only records that genuinely repeat. Returns the frame and the number dropped.

    Three cases have to be told apart, and the previous rule conflated all of them.

    The master database is bundled verbatim into every archive synced after it was compiled, so
    whole layers arrive as exact copies - one per archive. Those must collapse, and the ones
    carrying no identifier at all (planned routes, the licence boundary) can only be collapsed on
    what they contain.

    A record edited on the device between syncs arrives twice under one identifier with different
    attributes. That is one record, and the copy to keep is the later one.

    But two records at *different places* under one identifier are two records, whatever the
    identifier says. On this campaign the observation and sample layers both carry the literal
    stub id ``BK26-`` and the structure layer ``BK26-S``, each shared by rows metres or kilometres
    apart. Collapsing on the identifier alone deleted real field measurements - a fault and a
    foliation reading among them - and reported the loss as a resync.
    """

    merged = _order_by_recency(merged)
    geometry_signature = merged.geometry.to_wkb().map(repr)
    key = f"{kind}_id"

    if key in merged.columns and merged[key].notna().any():
        identified = merged[key].notna()
        # Identity is the pair, not the id: same id at a different place is a different record.
        by_place = merged[key].astype(str) + "|" + geometry_signature
        content = _content_signature(merged, geometry_signature)
        repeated = (identified & by_place.duplicated()) | (~identified & content.duplicated())
    else:
        repeated = _content_signature(merged, geometry_signature).duplicated()

    kept = merged[~repeated].reset_index(drop=True)
    return kept, int(repeated.sum())
