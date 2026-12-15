"""The drill calculation's satellite source: how much of a mineral system's surface assemblage
shows above each column of the drill grid.

The input is the folder an ``interpretation.mineral-systems`` run wrote
(:mod:`~mining_pipeline.core.remote_sensing.mineral_systems`): ``systems/<system>.tif`` counts
the system's groups anomalous per cell, groups anomalous only through one acquisition's feature
counting once (255 where none is observed), and ``Mineral_Systems.json`` names each system's
groups. A column's support is the share of the system's groups so counted at the surface above
it, averaged over the mineral-systems cells it covers, and unknown where none of them observes
anything. The ``groups/<group>.tif`` rasters mark each group anomalous without the acquisitions
behind it, so they are never summed here: their sum would count one acquisition as several
groups.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
from pydantic import Field, model_validator

from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import Contract
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid
from mining_pipeline.core.remote_sensing.mineral_inputs import Grid, array_on_grid
from mining_pipeline.core.remote_sensing.mineral_systems import SUMMARY_FILE

__all__ = ["BELIEF_RULE", "SatelliteSource", "assemblage_columns", "read_assemblage"]

#: How the source turns a column's support into belief; every record it writes repeats it.
BELIEF_RULE = (
    "A column lends its support times the reliability to the target in its uppermost ground "
    "cell, carried down the column by each competing decay length. It never counts against the "
    "target: a group is anomalous only relative to its area (above a percentile of its own "
    "values there), so a group that is not anomalous is weaker than the area's strongest "
    "response, not absent; a group no sensor observed is unknown; and cover or weathering can "
    "hide an assemblage over mineralisation. Ground without an anomalous group, observed or "
    "not, is uncommitted."
)


class SatelliteSource(Contract):
    """The ``targets.sources.satellite`` block of a drill specification.

    ``folder`` is the output folder of an ``interpretation.mineral-systems`` run. The assemblage
    that stands for the drill hypothesis is a system the run mapped, named as ``system`` or
    listed by its ``groups`` in any order, and is read from that system's ``systems/`` raster.
    A cell's support is the share of its groups anomalous there, counted independently, or zero
    where fewer than ``minimum_groups`` are. The reliability is always fitted on the drilled holes
    (``fit_prior_count``), because nothing else measures whether a surface assemblage that is
    strong only relative to its area says anything about mineralisation below it.
    """

    folder: str
    system: str | None = None
    groups: list[str] | None = None
    minimum_groups: int = Field(default=1, ge=1)
    decay_lengths_m: list[float] = Field(min_length=1)
    reliability: float = Field(gt=0, le=1)
    fit_prior_count: float = Field(ge=0)
    basis: str = Field(min_length=1)

    @model_validator(mode="after")
    def one_assemblage(self):
        if (self.system is None) == (self.groups is None):
            raise ValueError("targets.sources.satellite names either a system or its groups")
        if self.groups is not None and (
            not self.groups or len(set(self.groups)) != len(self.groups)
        ):
            raise ValueError("targets.sources.satellite.groups must name distinct groups")
        if any(not math.isfinite(length) or length < 0 for length in self.decay_lengths_m):
            raise ValueError("satellite decay lengths must be finite and nonnegative")
        return self

    def rasters(self, folder: Path) -> list[Path]:
        system = self.system or _listed_system(self, _summary(folder), folder / SUMMARY_FILE)
        return [folder / "systems" / f"{system}.tif"]

    def files(self, folder: Path) -> list[Path]:
        """Every file the block reads in the mineral-systems folder: the record and its
        assemblage's raster. A block whose assemblage the record does not map (a system it does
        not map, groups that are the groups of no system it maps, a ``minimum_groups`` above the
        assemblage's groups) is refused here, so a specification binding it is refused before a
        run exists. A folder without the record gives the record alone, which the caller then
        reports missing."""

        record = Path(folder) / SUMMARY_FILE
        if not record.is_file():
            return [record]
        _declared_groups(self, _summary(folder), record)
        return [record, *self.rasters(folder)]


def _summary(folder: Path) -> dict[str, Any]:
    return json.loads((Path(folder) / SUMMARY_FILE).read_text(encoding="utf-8"))


def _listed_system(block: SatelliteSource, summary: dict[str, Any], record: Path) -> str:
    """The mapped system whose groups are exactly the block's listed groups."""

    listed = set(block.groups or [])
    mapped = summary.get("systems", {})
    matches = [name for name, item in mapped.items() if set(item.get("groups", [])) == listed]
    if len(matches) != 1:
        raise ValueError(
            f"targets.sources.satellite.groups {sorted(listed)} are the groups of no system "
            f"{record} maps; it maps "
            + "; ".join(
                f"{name}: {sorted(item.get('groups', []))}" for name, item in mapped.items()
            )
            + ". A group raster marks its group anomalous without the acquisitions behind it, "
            "so a sum of group rasters can count one acquisition as several groups: declare the "
            "assemblage as a system of the mineral-systems library, whose count holds only "
            "independent responses"
        )
    return matches[0]


def _declared_groups(block: SatelliteSource, summary: dict[str, Any], record: Path) -> list[str]:
    mapped = summary.get("systems", {})
    if block.system is not None:
        if block.system not in mapped:
            raise ValueError(
                f"targets.sources.satellite.system {block.system!r} is not a system {record} "
                f"maps; it maps {sorted(mapped)}"
            )
        groups = list(mapped[block.system]["groups"])
    else:
        unknown = sorted(set(block.groups or []) - set(summary.get("groups", {})))
        if unknown:
            raise ValueError(
                f"targets.sources.satellite.groups names {unknown}, which {record} does not map"
            )
        groups = list(mapped[_listed_system(block, summary, record)]["groups"])
    if block.minimum_groups > len(groups):
        raise ValueError(
            f"targets.sources.satellite.minimum_groups {block.minimum_groups} exceeds the "
            f"{len(groups)} groups of its assemblage"
        )
    return groups


def read_assemblage(block: SatelliteSource, folder: Path) -> tuple[list[str], dict[str, Any]]:
    """The groups of ``block``'s assemblage and the record of the mineral-systems run in
    ``folder`` that maps them.

    Everything that can be known of the block without reading a raster is checked here, so a
    calculation can refuse it before it starts: a folder without the record or the assemblage's
    rasters, a system or group the run did not map, and a ``minimum_groups`` above the number of
    groups the assemblage has.
    """

    folder = Path(folder)
    record_path = folder / SUMMARY_FILE
    if not record_path.is_file():
        raise FileNotFoundError(f"the mineral-systems folder {folder} has no {SUMMARY_FILE}")
    summary = json.loads(record_path.read_text(encoding="utf-8"))
    groups = _declared_groups(block, summary, record_path)
    missing = [str(path) for path in block.rasters(folder) if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"the mineral-systems folder {folder} lacks {missing}")
    return groups, summary


def _anomalous_groups(block: SatelliteSource, folder: Path, groups: list[str]):
    """Per mineral-systems cell, how many of the system's groups are anomalous, counted
    independently, and whether any is observed, with the cells' transform and CRS."""

    import rasterio

    from mining_pipeline.core.spatial.raster_writers import UINT8_NODATA

    (path,) = block.rasters(folder)
    with rasterio.open(path) as source:
        raw, transform, crs = source.read(1), source.transform, source.crs
    observed = raw != UINT8_NODATA
    count = np.where(observed, raw, 0).astype(np.int16)
    if (count > len(groups)).any():
        raise ValueError(
            f"the {path.stem} raster of {folder} counts more groups than the "
            f"{len(groups)} its record names"
        )
    return count, observed, transform, crs


def assemblage_columns(
    block: SatelliteSource,
    folder: Path,
    grid: VoxelGrid,
    *,
    epsg: int,
    active: np.ndarray | None = None,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Per drill-grid column (nx, ny): the share of the assemblage's groups anomalous at the
    surface, NaN where none of them is observed or the column lies outside the analysis extent.

    ``active`` marks the grid's cells inside the analysis extent (all of them where omitted).
    A folder without the record or the assemblage's rasters, an assemblage the run did not map,
    and rasters whose grid reaches no column of the extent are refused. Returns the support and
    the record of what was read.
    """

    from pyproj import CRS
    from rasterio.transform import from_origin

    folder = Path(folder)
    groups, summary = read_assemblage(block, folder)
    count, observed, transform, crs = _anomalous_groups(block, folder, groups)
    cell_support = np.where(count >= block.minimum_groups, count / len(groups), 0.0)
    cell_support[~observed] = np.nan
    nx, ny, _ = grid.shape
    inside = (
        np.ones((nx, ny), bool)
        if active is None
        else np.asarray(active, bool).reshape(grid.shape).any(axis=2)
    )
    # Raster rows run north to south, the grid's second axis south to north.
    columns = Grid(
        CRS.from_epsg(epsg),
        from_origin(grid.origin[0], grid.origin[1] + ny * grid.cell, grid.cell, grid.cell),
        nx,
        ny,
        inside.T[::-1],
    )
    footprint = array_on_grid(np.ones(cell_support.shape), transform, crs, columns)
    if not np.isfinite(footprint).any():
        raise ValueError(
            f"the rasters of {folder} ({', '.join(p.name for p in block.rasters(folder))}) do "
            "not overlap the analysis extent"
        )
    support = np.ascontiguousarray(array_on_grid(cell_support, transform, crs, columns)[::-1].T)
    finite = np.isfinite(support)
    record = {
        "folder": str(folder),
        "files": [str(path) for path in block.files(folder)],
        "system": block.rasters(folder)[0].stem,
        "declared_groups": block.groups,
        "groups": groups,
        "groups_not_observed": [
            group
            for group in groups
            if not summary.get("groups", {}).get(group, {}).get("observed_fraction", 0.0)
        ],
        "minimum_groups": block.minimum_groups,
        "percentile": summary.get("percentile"),
        "resolution_m": summary.get("grid", {}).get("resolution_m"),
        "columns_in_extent": int(inside.sum()),
        "columns_observed": int(finite.sum()),
        "columns_with_support": int((np.where(finite, support, 0.0) > 0).sum()),
        "largest_support": float(support[finite].max()) if finite.any() else None,
        "belief_rule": BELIEF_RULE,
        "mineral_systems_qualification": summary.get("qualification"),
        "basis": block.basis,
    }
    return support, record
