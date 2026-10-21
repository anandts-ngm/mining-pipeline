"""Trenches logged as QField wall panels: a trench interval table and a fitted centre-line.

A 2026 trench is logged panel by panel on a phone. Each panel is a point (the phone's GPS) with
the chainage it covers along the trench and the wall described in free text. The same panel
arrives in several dated returns, some of them edited after the first sync. This adapter merges
the returns into one record per panel, turns the panels whose description names a declared
token into the zone rows of a trench interval table (the form the historical trench tables
take, :class:`~mining_pipeline.core.drilling.trench_tables.TrenchLog`), and fits the centre-line
the chainage is measured along to the panel points, so a structural source places the zones
exactly as it places the zones of the historical trenches.
"""

from __future__ import annotations

import math
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.trench_tables import TrenchLog

__all__ = [
    "CentrelineFit",
    "PanelTrench",
    "fit_centreline",
    "panel_source_files",
    "panel_trenches",
    "panel_zones",
    "read_wall_panels",
]


@dataclass(frozen=True)
class CentrelineFit:
    """A straight centre-line along which chainage is metres from ``origin``.

    ``used`` marks the panels the line was fitted to; the others lie farther from where their
    chainage puts them than the fit allows. ``rms_m`` is the scatter of the used panel points
    about the line at their chainage.
    """

    origin: np.ndarray
    direction: np.ndarray
    used: np.ndarray
    rms_m: float

    def at(self, chainage) -> np.ndarray:
        return self.origin + np.asarray(chainage, dtype=float)[..., None] * self.direction

    @property
    def azimuth_deg(self) -> float:
        return math.degrees(math.atan2(self.direction[0], self.direction[1])) % 360.0


@dataclass(frozen=True)
class PanelTrench:
    """One wall-panel trench placed for the structural source.

    ``log`` holds its zone rows (no measured attitudes: the panel layer carries none), ``line``
    runs from chainage 0 to the end of the last panel, and ``sd_m`` is its position uncertainty.
    """

    trench_id: str
    log: TrenchLog
    line: Any
    sd_m: float
    fit: CentrelineFit
    panels: int


def panel_source_files(spec: dict[str, Any], resolve: Callable[[Any], Path]) -> list[Path]:
    """Every file the declared wall panels are read from, write-ahead logs included.

    ``glob`` is one pattern or a list of them under ``path``, so a specification binds only the
    returns of its own trenches. A QField GeoPackage keeps its latest edits in the ``-wal`` file
    beside it until the database is checkpointed, so that file is part of the record.
    """

    root = resolve(spec["path"])
    patterns = spec.get("glob")
    if isinstance(patterns, str):
        patterns = [patterns]
    databases = (
        sorted({path for pattern in patterns for path in root.glob(pattern)})
        if patterns
        else [root]
    )
    if not databases or not all(path.is_file() for path in databases):
        raise FileNotFoundError(f"no wall-panel GeoPackage found at {root}")
    files = []
    for database in databases:
        files.append(database)
        sidecar = database.with_name(database.name + "-wal")
        if sidecar.is_file():
            files.append(sidecar)
    return files


def read_wall_panels(
    databases, *, layer: str, epsg: int | None = None, trench_ids=None, root: Path | None = None
):
    """Every panel of the given trenches across the QField returns, one record per panel.

    Each GeoPackage is read from a copy with its write-ahead log, because opening the original
    could checkpoint the log into it and change the source bytes. Copies of one panel in several
    returns are merged by the QField deduplication rules (the most recent edit wins; versions no
    edit time orders are all kept and flagged ``edit_conflict``). Returns the panels and a
    record of what the merge decided.
    """

    import geopandas as gpd

    from mining_pipeline.core.geology.field_mapping import _deduplicate
    from mining_pipeline.core.spatial.vector_io import to_target_crs

    wanted = None if trench_ids is None else {str(item) for item in trench_ids}
    frames = []
    with tempfile.TemporaryDirectory(prefix="wall_panels_") as scratch:
        for index, database in enumerate(databases):
            database = Path(database)
            copy = Path(scratch) / str(index)
            copy.mkdir()
            shutil.copyfile(database, copy / database.name)
            sidecar = database.with_name(database.name + "-wal")
            if sidecar.is_file():
                shutil.copyfile(sidecar, copy / sidecar.name)
            frame = gpd.read_file(copy / database.name, layer=layer)
            if wanted is not None:
                frame = frame[frame.trench_id.astype(str).isin(wanted)]
            if frame.empty:
                continue
            if epsg is not None:
                frame = to_target_crs(frame, int(epsg))
            label = database.relative_to(root) if root is not None else Path(database.name)
            frames.append(frame.assign(source_capture=label.as_posix()))
    if not frames:
        return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            pd.DataFrame({"geometry": []}), geometry="geometry"
        ), {"records": 0, "panels": 0, "replaced": 0, "edit_conflicts": []}
    merged = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        pd.concat(frames, ignore_index=True), geometry="geometry", crs=frames[0].crs
    )
    result = _deduplicate(merged, "panel")
    record = {
        "records": len(merged),
        "panels": len(result.frame),
        "replaced": len(result.superseded),
        "edit_conflicts": list(result.conflicts),
    }
    return result.frame, record


def fit_centreline(chainage, points, *, maximum_residual_m: float) -> CentrelineFit:
    """The straight line along which chainage best places the panel points.

    Chainage is metres along the trench, so the line is fitted with unit speed: a point at
    chainage ``c`` is expected at ``origin + c * direction``. Its least-squares direction is the
    direction of the chainage-weighted spread of the points, and its origin the mean point less
    the mean chainage along it. Panels farther than ``maximum_residual_m`` from where the fit
    puts them (a panel saved without its chainage, a GPS fix taken elsewhere) are left out one
    at a time, the worst first, and the line refitted.
    """

    c = np.asarray(chainage, dtype=float)
    p = np.asarray(points, dtype=float)
    used = np.isfinite(c) & np.isfinite(p).all(axis=1)
    while True:
        if len(np.unique(c[used])) < 2:
            raise ValueError("a centre-line needs panels at two or more chainages")
        offset = c[used] - c[used].mean()
        spread = (offset[:, None] * (p[used] - p[used].mean(axis=0))).sum(axis=0)
        norm = float(np.hypot(*spread))
        if norm == 0:
            raise ValueError("the panel points do not move with chainage")
        direction = spread / norm
        origin = p[used].mean(axis=0) - c[used].mean() * direction
        residual = np.linalg.norm(p - (origin + c[:, None] * direction), axis=1)
        worst = int(np.argmax(np.where(used, residual, -np.inf)))
        if residual[worst] <= maximum_residual_m:
            break
        used[worst] = False
    rms = float(np.sqrt(np.mean(residual[used] ** 2)))
    return CentrelineFit(origin, direction, used, rms)


def panel_zones(panels, zones: dict[str, list[str]], *, text_columns, maximum_gap_m: float):
    """Zone rows ``HOLE_ID, FROM, TO, ZONE`` from the panels whose text names a zone's tokens.

    Neighbouring panels closer than ``maximum_gap_m`` merge into one zone, as logged hole
    intervals do.
    """

    from mining_pipeline.core.drilling.logged_holes import token_intervals

    text = panels[list(text_columns)].astype("string").fillna("").agg(" ".join, axis=1)
    spans = list(zip(panels.ch_from.astype(float), panels.ch_to.astype(float), text, strict=True))
    rows = [
        {"FROM": start, "TO": end, "ZONE": code}
        for code, tokens in zones.items()
        for start, end in token_intervals(spans, tokens, maximum_gap_m=maximum_gap_m)
    ]
    return pd.DataFrame(rows, columns=["FROM", "TO", "ZONE"])


def panel_trenches(
    spec: dict[str, Any],
    *,
    resolve: Callable[[Any], Path],
    maximum_gap_m: float,
    epsg: int | None = None,
) -> tuple[list[PanelTrench], list[dict[str, Any]]]:
    """Every declared wall-panel trench with its zone rows and fitted centre-line.

    ``spec`` is the ``structure.trench_panels`` block. Returns the placed trenches and one
    record per trench of how it was read and placed (or why it was not).
    """

    from shapely.geometry import LineString

    root = resolve(spec["path"])
    databases = [path for path in panel_source_files(spec, resolve) if path.suffix == ".gpkg"]
    panels, merge = read_wall_panels(
        databases,
        layer=spec["layer"],
        epsg=epsg,
        trench_ids=spec.get("trench_ids"),
        root=root if root.is_dir() else None,
    )
    placed, records = [], []
    if panels.empty:
        return placed, records
    chainage = panels[["ch_from", "ch_to"]].apply(pd.to_numeric, errors="coerce")
    panels = panels.assign(ch_from=chainage.ch_from, ch_to=chainage.ch_to)
    valid = (
        panels.trench_id.notna()
        & chainage.notna().all(axis=1)
        & (chainage.ch_to > chainage.ch_from)
        & panels.geometry.notna()
    )
    for trench_id, block in panels[valid].groupby("trench_id", sort=True):
        record: dict[str, Any] = {
            "trench_id": str(trench_id),
            "panels": len(block),
            "returns": int(block.source_capture.nunique()),
            "panel_versions_read": merge["records"],
            "panel_versions_replaced": merge["replaced"],
            "panels_in_edit_conflict": int(block.get("edit_conflict", pd.Series(False)).sum()),
        }
        middle = 0.5 * (block.ch_from + block.ch_to).to_numpy(float)
        points = np.column_stack((block.geometry.x, block.geometry.y))
        try:
            fit = fit_centreline(
                middle, points, maximum_residual_m=float(spec["maximum_residual_m"])
            )
        except ValueError as exc:
            records.append(record | {"placed": False, "reason": str(exc)})
            continue
        kept = block[fit.used]
        zones = panel_zones(
            kept,
            spec["zones"],
            text_columns=spec["text_columns"],
            maximum_gap_m=float(maximum_gap_m),
        ).assign(HOLE_ID=str(trench_id))
        length = float(kept.ch_to.max())
        sd = math.hypot(float(spec["position_sd_m"]), fit.rms_m / math.sqrt(int(fit.used.sum())))
        log = TrenchLog(
            trench_id=str(trench_id),
            length_m=length,
            azimuth_deg=fit.azimuth_deg,
            zones=zones[["HOLE_ID", "FROM", "TO", "ZONE"]],
            structures=pd.DataFrame(),
        )
        line = LineString([tuple(fit.at(0.0)), tuple(fit.at(length))])
        placed.append(PanelTrench(str(trench_id), log, line, sd, fit, int(fit.used.sum())))
        records.append(
            record
            | {
                "placed": True,
                "panels_fitted": int(fit.used.sum()),
                "panels_off_line": int((~fit.used).sum()),
                "centreline_rms_m": fit.rms_m,
                "azimuth_deg": fit.azimuth_deg,
                "length_m": length,
                "position_sd_m": sd,
                "zones": len(zones),
            }
        )
    return placed, records
