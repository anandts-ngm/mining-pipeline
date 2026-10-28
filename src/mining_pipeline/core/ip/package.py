"""The 2.5-D DC/IP sections of finished ``ip.process`` runs, read for the IP package.

The package draws what each run wrote and recalculates nothing: the model cells, the fitted
readings, the run's DOI indices and threshold, its chargeable threshold, its inversion bounds and
its records of the line, the fits and the readings set aside. Every file is read as it lies in
the run; GeoPackages in a run are not opened, because opening one in place can create files
beside it, and the stations the package needs are in each section's metadata.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

__all__ = ["DetailArea", "PackageLine", "PackageSpec", "read_runs"]


class DetailArea(BaseModel):
    """An area drawn closer, with the lines it holds: those named, or else those crossing it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1)
    path: str = Field(min_length=1)
    layer: str | None = None
    lines: tuple[str, ...] = ()


class PackageSpec(BaseModel):
    """How the package is drawn. Every value is presentation; the runs are read as they are."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    project: str = Field(min_length=1)
    epsg: int
    boundary: str = Field(min_length=1, description="the licence boundary drawn on the plans")
    terrain: str | None = Field(default=None, description="elevation raster for the hillshade")
    detail_areas: tuple[DetailArea, ...] = ()


@dataclass
class PackageLine:
    """One inverted line of one run, with what the run recorded about it.

    ``cells`` are the model's core cells; ``stations`` the line's located stations in the
    package's CRS (``station_m``, ``easting``, ``northing``, ``elevation_m``), sorted along the
    line; ``electrode_from`` and ``electrode_to`` the first and last electrode of the readings
    the chargeability fit used; ``bounds`` the inversion bounds the fits recorded
    (``model_support.member_bounds``), or ``None``.
    """

    line_id: str
    run_id: str
    run: Path
    metadata: dict[str, Any]
    cells: pd.DataFrame
    readings: pd.DataFrame
    stations: pd.DataFrame
    electrode_from: float
    electrode_to: float
    bounds: Any
    doi_threshold: float
    chargeable_mv_v: float
    support: dict[str, Any]
    repeats: list[dict[str, Any]]
    reciprocity: dict[str, Any]
    files: list[Path] = field(default_factory=list)

    @property
    def trace(self):
        from shapely.geometry import LineString

        return LineString(np.c_[self.stations.easting, self.stations.northing])

    @property
    def length_m(self) -> float:
        return float(self.trace.length)

    def admitted(self, quantity: str) -> np.ndarray:
        """Cells inside the run's own DOI for ``quantity`` (``ip`` or ``dc``): its judged index at
        or below the run's threshold, the rule the run's class section applies."""

        from mining_pipeline.core.ip.section_products import doi_constrained

        return doi_constrained(self.cells, self.doi_threshold, quantities=(quantity,))


def read_runs(runs, epsg: int) -> list[PackageLine]:
    """Every inverted line of the sealed ``ip.process`` runs in ``runs`` (their scientific
    folders), in the order given. A line inverted by two of the runs is refused: the package
    would not know which model to draw."""

    lines: list[PackageLine] = []
    for run in runs:
        lines += read_run(Path(run), epsg)
    seen: dict[str, str] = {}
    for line in lines:
        if line.line_id in seen:
            raise ValueError(
                f"line {line.line_id} is inverted by both {seen[line.line_id]} and {line.run_id}"
            )
        seen[line.line_id] = line.run_id
    return lines


def read_run(run: Path, epsg: int) -> list[PackageLine]:
    """The inverted lines of one run, read from its verified 2.5-D collection."""

    from mining_pipeline.core.ip.model_support import (
        chargeability_electrode_span,
        member_bounds,
        recorded_doi_threshold,
    )
    from mining_pipeline.core.ip.storage import MANIFEST, verify_collection

    scope = run / "inversion" / "IP_2D"
    if not (scope / MANIFEST).is_file():
        raise ValueError(f"{run} holds no 2.5-D IP sections ({MANIFEST})")
    collection = verify_collection(scope)
    prefix = str(collection["prefix"])
    wanted = {str(line_id) for line_id in collection["line_ids"]}
    support_path = run / f"{prefix}_Phase11_IP_Line_Support_v01.json"
    support = _json(support_path) if support_path.is_file() else {}
    records = {str(item["line_id"]): item for item in support.get("lines", [])}
    reciprocity_path = run / f"{prefix}_IP_Reciprocity.json"
    reciprocity = _json(reciprocity_path) if reciprocity_path.is_file() else {}
    parts = run.parts
    run_id = parts[parts.index("runs") + 1] if "runs" in parts[:-1] else run.name
    lines = []
    for name in sorted(collection["files"]):
        if not name.endswith("_Metadata_v01.json"):
            continue
        metadata_path = scope / name
        metadata = _json(metadata_path)
        line_id = str(metadata.get("line_id", ""))
        if line_id not in wanted:
            continue
        stem = str(metadata_path).removesuffix("_Metadata_v01.json")
        model_path, data_path = Path(f"{stem}_Model_v01.parquet"), Path(f"{stem}_Data_v01.parquet")
        cells = pd.read_parquet(model_path)
        cells = cells[cells.in_core.astype(bool)].reset_index(drop=True)
        readings = pd.read_parquet(data_path)
        threshold = recorded_doi_threshold(metadata)
        if threshold is None:
            raise ValueError(f"{line_id} in {run_id} records no DOI threshold")
        classes = metadata.get("class_section") or {}
        chargeable = classes.get("chargeable_threshold_mv_v")
        if chargeable is None:
            chargeable = (metadata.get("chargeable_zones") or {}).get("threshold_mv_v")
        span = chargeability_electrode_span(readings)
        lines.append(
            PackageLine(
                line_id=line_id,
                run_id=run_id,
                run=run,
                metadata=metadata,
                cells=cells,
                readings=readings,
                stations=_stations(metadata, epsg, run_id),
                electrode_from=span[0],
                electrode_to=span[1],
                bounds=member_bounds({"dc_fit": metadata.get("dc"), "ip_fit": metadata.get("ip")}),
                doi_threshold=threshold,
                chargeable_mv_v=float(chargeable) if chargeable is not None else float("nan"),
                support=records.get(line_id, {}),
                repeats=[r for r in support.get("repeats", []) if str(r.get("line_id")) == line_id],
                reciprocity=reciprocity,
                files=[
                    path
                    for path in (
                        scope / MANIFEST,
                        metadata_path,
                        model_path,
                        data_path,
                        support_path,
                        reciprocity_path,
                    )
                    if path.is_file()
                ],
            )
        )
    found = {line.line_id for line in lines}
    if found != wanted:
        raise ValueError(f"{run_id}: no section metadata for {sorted(wanted - found)}")
    return lines


def _stations(metadata: dict[str, Any], epsg: int, run_id: str) -> pd.DataFrame:
    """The line's located stations in ``epsg``; stations in a CRS the section does not declare
    are refused rather than placed by assumption."""

    from pyproj import CRS, Transformer

    frame = pd.DataFrame(metadata.get("stations") or [])
    if not len(frame):
        raise ValueError(f"{metadata.get('line_id')} in {run_id} records no located stations")
    crs = metadata.get("station_crs")
    if not crs:
        raise ValueError(f"{metadata.get('line_id')} in {run_id} declares no station CRS")
    easting, northing = frame.easting.to_numpy(float), frame.northing.to_numpy(float)
    source, target = CRS.from_user_input(crs), CRS.from_epsg(epsg)
    if source != target:
        easting, northing = Transformer.from_crs(source, target, always_xy=True).transform(
            easting, northing
        )
    return (
        pd.DataFrame(
            {
                "station_m": frame.station_m.to_numpy(float),
                "easting": np.asarray(easting, float),
                "northing": np.asarray(northing, float),
                "elevation_m": frame.elevation_m.to_numpy(float),
            }
        )
        .sort_values("station_m")
        .reset_index(drop=True)
    )


def _json(path: Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))
