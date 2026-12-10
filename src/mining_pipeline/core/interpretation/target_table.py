"""Interpreted inversion bodies: 3-D MVI/scalar bodies, 2.5-D IP zones, and where they meet.

Reads a campaign's own inversion outputs - it re-inverts nothing - and contours its bodies and
zones with their body-to-IP-zone overlaps (`interpret_campaign`). The run report draws each
body from exactly these cells.

Two decisions carry most of the weight, and both are recorded in each model's facts so a
reader can disagree with them:

**What counts as model worth interpreting.** The octree is masked before it is painted onto a
regular grid: sensitivity at or above the campaign's own 25th-percentile display cutoff, DOI
at or below the campaign's threshold so the cell is data and not regularisation, and depth
between the ground and the depth core. Without that mask the outer padding cells - up to
400 m across - paint over thousands of 25 m grid cells and a threshold returns one blob
covering the whole block.

**Where the body ends.** There is no contact in an inversion, so the level is the 90th
percentile of the masked population, bracketed by the 80th and 95th. Every geometric quantity
is reported as the span across those three, because that span is the estimate. No level is
below the model's physical floor (:class:`LevelFloor`: a magnetic run's lowest fixed body level,
a chargeability fit's definition floor), so a model without contrast draws no body; a
chargeability fit's body level is not below its recorded chargeable threshold either, while
its bracket is free of that threshold. A bracketing level the floor sets at the body level
tests nothing and is marked so (``bracket_levels``).
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.datasets.scientific_contract import SpatialDeclaration
from mining_pipeline.core.interpretation import section_coverage as sc
from mining_pipeline.core.interpretation import target_geometry as tg
from mining_pipeline.core.ip.contracts import IP3D_SCOPE, recorded_chargeable_floor
from mining_pipeline.core.magnetics.bodies import build_regular_grid
from mining_pipeline.core.magnetics.model_quality import (
    held_cells,
    magnetic_doi_basis,
    magnetic_model_support,
)
from mining_pipeline.core.sensitivity_doi import model_core, sensitivity_floor

__all__ = [
    "BodyCells",
    "CampaignTargets",
    "SECTION_BRACKET_FACTORS",
    "LevelFloor",
    "block_models",
    "chargeability_level_floor",
    "discover_blocks",
    "interpret_campaign",
    "magnetic_body_words",
    "magnetic_level_floor",
    "mesh_cells",
    "scope_words",
    "section_bracket",
    "target_row",
]

log = logging.getLogger(__name__)

#: The lattice the models are painted on. Judgement: 25 m is taken as the inversions' base
#: cell, so the table claims the models' own resolution and no finer; it is not read from each
#: run's mesh.
CELL_M = 25.0
#: The least sensitive quarter of a model's cells is left out before a body is drawn.
#: Judgement: the share is the magnetic campaigns' own display cutoff
#: (``voxel_min_sensitivity_percentile``), so the bodies lie in the ground the shells are drawn
#: in.
SENSITIVITY_PERCENTILE = 25.0
#: Where a body ends. Judgement: a smooth model has no contact, so a body is the highest tenth
#: of the interpretable ground, the looser of the two shells a campaign draws
#: (``bodies.BODY_LEVELS``). The level comes from each model's own values because their
#: scale depends on the survey and the regularisation; :class:`LevelFloor` keeps a model
#: without contrast from drawing bodies all the same.
LEVEL_PERCENTILE = 90.0
#: Judgement: the highest fifth and the highest twentieth, twice and half the body's share,
#: show how far each dimension moves with the choice of level.
BRACKET_PERCENTILES = (80.0, 95.0)
#: Fewer connected grid cells than this is a couple of voxels, not a body. Judgement: eight
#: 25 m cells are a block two cells on a side, the least that has an extent on every axis.
MIN_BODY_CELLS = 8
#: Below this area a zone in section is a couple of refined cells, not a target. Judgement:
#: 2,500 m2 is a 50 m square, two 25 m cells on a side as for a body.
MIN_SECTION_AREA_M2 = 2500.0
#: Section zones are cut at the line's chargeable threshold. Judgement: the bracket moves it by
#: a fifth either way, because the zone's edge is a choice.
SECTION_BRACKET_FACTORS = (0.8, 1.2)


def section_bracket(threshold: float, floor: float | None) -> tuple[float, ...]:
    """The levels a line's chargeable zones are bracketed at: its chargeable threshold times
    each of :data:`SECTION_BRACKET_FACTORS`, never below the line's chargeable floor ``floor``
    (``ip.contracts.recorded_chargeable_floor``), under which no cell is chargeable. Where the
    floor set the threshold the lower level is the threshold itself and tests nothing."""

    least = float(floor) if floor is not None and math.isfinite(float(floor)) else -math.inf
    return tuple(max(float(threshold) * factor, least) for factor in SECTION_BRACKET_FACTORS)


@dataclass(frozen=True)
class LevelFloor:
    """The floors a model's body levels are held to (``None``: none applies), and why.

    A percentile of a model's own values is met by a tenth of any model, so a model without
    contrast would draw bodies, and strong ones, like any other. ``value`` is the physical floor
    (T_physical): the least value of the quantity read as the rock a body stands for, below
    which no level is drawn, a cutoff variant's and an ensemble member's included. ``nominal``,
    where given, is a further floor of the body level and the strong level alone: a joint 3-D
    chargeability fit's recorded chargeable threshold, so that no body is drawn of ground its run
    does not call chargeable.

    The body level is T_nominal, the higher of the 90th percentile and both floors; a cutoff
    variant's level T_variant(q) is the higher of the q-th percentile and the physical floor
    alone (:meth:`bracket`), so the nominal level never becomes the variants' minimum. With the
    recorded threshold as every cutoff's floor, the 80th-percentile cutoff of a fit whose
    threshold lay above its 80th percentile coincided with its body level and tested nothing
    (the external review of 10 December 2026).
    """

    value: float | None
    basis: str
    nominal: float | None = None
    nominal_basis: str = ""

    def level(self, population: np.ndarray, percentile: float, *, nominal: bool = False) -> float:
        """The level drawn at one percentile of ``population``, never below the physical floor,
        nor, with ``nominal`` (the body level and the strong level), below the nominal floor."""

        found = float(np.percentile(population, percentile))
        floors = (self.value, self.nominal if nominal else None)
        return max([found, *(floor for floor in floors if floor is not None)])

    def _set_by(self, found: float) -> str:
        level = max([found, *(floor for floor in (self.value, self.nominal) if floor is not None)])
        if found >= level:
            return "percentile"
        return "floor" if self.value is not None and self.value >= level else "recorded threshold"

    def facts(self, population: np.ndarray) -> dict[str, Any]:
        """What set the body level: the percentile's value, the floors, and which of them."""

        found = float(np.percentile(population, LEVEL_PERCENTILE))
        return {
            "level_percentile_value": found,
            "level_floor": self.value,
            "level_floor_basis": self.basis,
            "level_nominal_floor": self.nominal,
            "level_nominal_floor_basis": self.nominal_basis or None,
            "level_set_by": self._set_by(found),
        }

    def bracket(self, population: np.ndarray, level: float) -> list[dict[str, Any]]:
        """The cutoff variants' levels around the body level ``level``, one per
        :data:`BRACKET_PERCENTILES`: each percentile's value, its level (never below the
        physical floor), whether the percentile or the floor set it, and the level it coincides
        with (``coincides_with``: ``base`` for the body level, else the earlier cutoff's name),
        where it tests nothing that level does not already."""

        found: list[dict[str, Any]] = []
        for percentile in BRACKET_PERCENTILES:
            value = float(np.percentile(population, percentile))
            drawn = self.level(population, percentile)
            same = (
                "base"
                if math.isclose(drawn, level, rel_tol=1e-9, abs_tol=0.0)
                else next(
                    (
                        item["name"]
                        for item in found
                        if math.isclose(drawn, item["level"], rel_tol=1e-9, abs_tol=0.0)
                    ),
                    None,
                )
            )
            found.append(
                {
                    "name": f"cutoff p{percentile:g}",
                    "percentile": percentile,
                    "percentile_value": value,
                    "level": drawn,
                    "set_by": "percentile"
                    if self.value is None or value >= self.value
                    else "floor",
                    "coincides_with": same,
                }
            )
        return found

    def lead(self, population: np.ndarray, unit: str) -> str:
        """How a level basis opens: the level, and the percentile and floors it comes from."""

        found = float(np.percentile(population, LEVEL_PERCENTILE))
        name = f"p{LEVEL_PERCENTILE:g}"
        floor = f"the floor of {self.value:.5g} {unit}" if self.value is not None else None
        recorded = (
            f"the recorded chargeable threshold of {self.nominal:.5g} {unit}"
            if self.nominal is not None
            else None
        )
        named = [text for text in (floor, recorded) if text]
        set_by = self._set_by(found)
        if set_by == "percentile":
            return f"{name} = {found:.5g} {unit}" + (
                f" (not below {' or '.join(named)})" if named else ""
            )
        lead, other = (floor, recorded) if set_by == "floor" else (recorded, floor)
        return f"{lead} (above the {name} = {found:.5g} {unit}" + (
            f" and {other})" if other else ")"
        )


#: A model of a quantity no floor is declared for.
NO_FLOOR = LevelFloor(None, "no floor is declared for this quantity, so no floor applies")


def chargeability_level_floor(view: Mapping[str, Any]) -> LevelFloor:
    """The floors of a joint 3-D chargeability fit's levels (``view``, one of
    ``chargeability_views``): the floor of its chargeability definition as its run recorded it
    (``ip.contracts.recorded_chargeable_floor``), under every level, and the chargeable threshold
    its run recorded (``chargeable_threshold_mv_v``), under its body level and strong level.

    The run took that threshold as the higher of the definition's floor and the fit's 90th
    percentile by volume inside its IP depth of investigation, the rule a 2.5-D section's
    chargeable cells keep to. Under it no body is drawn of ground weaker than the run itself
    calls chargeable: a model without contrast reaches its own 90th percentile in a tenth of its
    ground. The cutoff variants and the members are held to the definition's floor alone, so a
    cutoff below the threshold still tests a lower level. A record without either gives no such
    floor.
    """

    threshold = view.get("chargeable_threshold_mv_v")
    recorded = isinstance(threshold, int | float) and math.isfinite(float(threshold))
    floor = recorded_chargeable_floor(view)
    of_floor = f"its definition's floor of {floor:g} mV/V" if floor is not None else "its floor"
    return LevelFloor(
        floor,
        f"{floor:g} mV/V, the floor of the fit's chargeability definition as its run recorded it "
        "(chargeable_floor_mv_v): the least chargeability the run calls chargeable, under which no "
        "level is drawn, a cutoff's or a member's included"
        if floor is not None
        else "the fit's record holds no floor of its chargeability definition, so no physical "
        "floor applies",
        float(threshold) if recorded else None,
        f"{float(threshold):.4g} mV/V, the fit's chargeable threshold: the higher of {of_floor} "
        "and its 90th percentile by volume inside its IP depth of investigation, as its run "
        "recorded it (chargeable_threshold_mv_v); the body level is never below it"
        if recorded
        else "",
    )


def magnetic_level_floor(metadata: Mapping[str, Any], unit: str = "SI") -> LevelFloor:
    """The floor of a magnetic model's body level in ``unit``, from its inversion record.

    It is the lowest of the fixed body levels the model's own run was given
    (``body_absolute_levels_si``, in SI effective susceptibility for the scalar and the MVI
    amplitude alike); the processing standard's are 0.01, 0.02 and 0.05 SI. Judgement: that
    lowest level, 0.01 SI in the standard, is read as rock that carries magnetite; no published
    susceptibility classification was checked for it. A record without the levels (a run from
    before they were recorded) gives no floor. An amplitude in A/m is the SI value times the
    inducing field's H, which the record holds beside the levels.
    """

    levels = [float(value) for value in metadata.get("body_absolute_levels_si") or ()]
    levels = [value for value in levels if math.isfinite(value) and value > 0]
    if not levels:
        return LevelFloor(
            None,
            "the model's inversion record holds no fixed body levels (a run from before they "
            "were recorded), so no floor applies",
        )
    basis = (
        f"{min(levels):g} SI, the lowest fixed body level the model's run was given "
        "(body_absolute_levels_si); judgement: read as magnetite-bearing rock, with no "
        "published classification checked"
    )
    if unit == "SI":
        return LevelFloor(min(levels), basis)
    strength = (metadata.get("inducing_field") or {}).get("h_a_per_m")
    if unit != "A/m" or not isinstance(strength, int | float) or not strength > 0:
        raise ValueError(
            f"a floor in {unit} needs the inducing field strength (inducing_field.h_a_per_m) "
            "of the model's record, and A/m as the unit"
        )
    return LevelFloor(
        min(levels) * float(strength),
        f"{basis}; in A/m it is that times the inducing field's {float(strength):.4g} A/m",
    )


#: (model file stem, cell array, quantity, unit, tag) for each inversion the table reads.
QUANTITIES = (
    ("Scalar_Susceptibility_Model", "susceptibility_si", "susceptibility", "SI", "SCALAR"),
    (
        "MVI_Sparse_Spherical_Model",
        "magnetization_amplitude_a_per_m",
        "magnetisation amplitude",
        "A/m",
        "MVI",
    ),
)


def mesh_cells(path: Path):
    """Cell centres, cubic cell widths and every cell array of a model written as VTU."""

    import pyvista as pv

    mesh = pv.read(path)
    centres = np.asarray(mesh.cell_centers().points, dtype=float)
    edge = np.cbrt(np.abs(np.asarray(mesh.compute_cell_sizes()["Volume"], dtype=float)))
    widths = np.column_stack((edge, edge, edge))
    arrays = {name: np.asarray(mesh.cell_data[name], dtype=float) for name in mesh.cell_data}
    return centres, widths, arrays


def block_prefix(block: str) -> str:
    """The target-id prefix of an inverted block.

    ``MAG_B02`` (flown) becomes ``B02`` and ``GROUND_B02`` (walked) becomes ``G02``, so a body's
    id says which platform found it: ``B02-MVI-01`` sits under the UAV, ``G02-MVI-01`` under the
    walking magnetometer over the same ground.
    """

    stem = block.removeprefix("block_")
    if stem.startswith("GROUND_"):
        return "G" + stem.removeprefix("GROUND_").removeprefix("B")
    return stem.replace("MAG_", "")


def scope_words(scope: str) -> str:
    """An inverted magnetic scope in words: a walked scope (``GROUND_Tsagaan_Del``) is "Tsagaan
    Del ground survey", a flown one (``MAG_B02``) "flown block B02"."""

    stem = scope.removeprefix("block_")
    if stem.startswith("GROUND_"):
        return f"{stem.removeprefix('GROUND_').replace('_', ' ')} ground survey"
    return f"flown block {stem.removeprefix('MAG_').replace('_', ' ')}"


def magnetic_body_words(body_id: str, scope: str, tag: str) -> str | None:
    """A magnetic body as a reader is told it: by its number in its model and the model's scope
    in words ("magnetic body 09 of the Altan Jim ground survey"), not by the id its inventory
    gives it (``GAltan_Jim-SCALAR-09``), which joins the two in one code (:func:`block_prefix`).
    None where ``body_id`` is no body of the model ``tag`` of ``scope``."""

    prefix = f"{block_prefix(scope)}-{tag}-"
    if not body_id.startswith(prefix):
        return None
    return f"magnetic body {body_id.removeprefix(prefix)} of the {scope_words(scope)}"


def discover_blocks(deliverables: Path) -> tuple[str, ...]:
    """Every inverted block in a campaign folder, from its ``inversion/block_*`` directories."""

    root = deliverables / "inversion"
    if not root.is_dir():
        return ()
    # Only the magnetic block scopes; the joint IP scope lives beside them and is read by
    # ``ip3d_targets``, so treating it as a block would look for block_IP_3D and fail.
    return tuple(
        sorted(
            path.name.removeprefix("block_")
            for path in root.iterdir()
            if path.is_dir() and path.name.startswith("block_")
        )
    )


#: The model file each kind of magnetic inversion of a block scope writes.
MODEL_FILES = {"scalar": "Scalar_Susceptibility_Model", "mvi": "MVI_Sparse_Spherical_Model"}


def block_models(deliverables: Path) -> list[tuple[str, dict[str, Path], dict[str, Any]]]:
    """Every inverted block scope of a campaign folder, as ``inventory_volumes.magnetic_models``
    reads it: the scope, the model files it wrote by kind (``scalar``, ``mvi``) and its
    inversion record."""

    found = []
    for block in discover_blocks(Path(deliverables)):
        scope = f"block_{block}"
        folder = Path(deliverables) / "inversion" / scope
        record = folder / f"{scope}_Inversion_Metadata_v01.json"
        paths = {
            kind: folder / f"{scope}_{stem}_v01.vtu"
            for kind, stem in MODEL_FILES.items()
            if (folder / f"{scope}_{stem}_v01.vtu").is_file()
        }
        found.append((scope, paths, json.loads(record.read_text(encoding="utf-8"))))
    return found


def _targets_for_model(
    *,
    centres: np.ndarray,
    widths: np.ndarray,
    values: np.ndarray,
    depth: np.ndarray,
    sensitivity: np.ndarray | None,
    doi: np.ndarray | None,
    doi_threshold: float,
    core_depth: float,
    scope: str,
    tag: str,
    quantity: str,
    unit: str,
    source: str,
    prefix: str,
    depth_caveat: str,
    core_mask: np.ndarray | None = None,
    spatial: SpatialDeclaration | None = None,
    held: Mapping[str, np.ndarray] | None = None,
    level_floor: LevelFloor = NO_FLOOR,
) -> tuple[list, dict, tuple | None, dict | None]:
    """Mask one voxel model to its interpretable core, grid it, and contour its bodies.

    ``held`` marks, by rule, the cells the fit held at a bound, which the mask leaves out as the
    body inventory's does (``inventory_volumes._keep``); the facts count, by rule, the cells each
    set aside that the mask would otherwise keep (``cells_set_aside``). No level, the bracket's
    included, is drawn below ``level_floor``'s physical floor, and the body level not below its
    nominal floor, as in the inventory. Returns ``(targets, masks,
    lattice, facts)``; the lattice is ``None`` when nothing survives the mask, so the caller
    records the fact instead of contouring padding.
    """

    finite = np.isfinite(values)
    # The floor is a share of the model's own core by volume, so the padding cannot move it.
    core = finite & model_core(core_mask, depth, core_depth)
    floor = (
        sensitivity_floor(sensitivity, np.prod(widths, axis=1), SENSITIVITY_PERCENTILE, core)
        if sensitivity is not None
        else -np.inf
    )
    keep = finite
    if core_mask is not None:
        keep = keep & np.isfinite(core_mask) & (core_mask == 1)
    if sensitivity is not None:
        keep = keep & (sensitivity >= floor)
    if doi is not None:
        keep = keep & np.isfinite(doi) & (doi >= 0) & (doi <= doi_threshold)
    keep = keep & np.isfinite(depth) & (depth >= 0.0) & (depth <= core_depth)
    set_aside = None
    if held:
        set_aside = {rule: int((keep & mask).sum()) for rule, mask in held.items()}
        keep = keep & ~np.logical_or.reduce(list(held.values()))
    empty = {
        "octree_cells_finite": int(finite.sum()),
        "octree_cells_interpretable": int(keep.sum()),
        "cells_set_aside": set_aside,
        "sensitivity_floor": floor if np.isfinite(floor) else None,
        "doi_applied": doi is not None,
        "doi_threshold": doi_threshold,
        "depth_core_m": core_depth,
        "grid_cells": 0,
        "level": float("nan"),
        "bracket": [],
        "body_count": 0,
        "minimum_body_cells": MIN_BODY_CELLS,
    }
    if not keep.any():
        log.info("%s %s: nothing survives the interpretable-model mask", scope, tag)
        reason = "No finite cells meet the source core, depth, sensitivity and DOI masks."
        return [], {}, None, {**empty, "empty_reason": reason}

    grid, origin, cell = build_regular_grid(
        centres, widths, np.where(keep, values, np.nan), cell=CELL_M
    )
    # A cell finer than the grid is read only where it holds one of the grid's sample points, so
    # a few scattered interpretable cells can hold none.
    if not np.isfinite(grid).any():
        log.info("%s %s: no interpretable cell holds a grid sample", scope, tag)
        reason = (
            f"The interpretable cells, finer than the {CELL_M:g} m grid, hold none of its "
            "sample points."
        )
        facts = {**empty, "largest_rejected_component_cells": 0, "empty_reason": reason}
        return [], {}, (origin, cell, grid.shape), facts
    lattice = (origin, grid.shape)
    # A native centre depth changes when its voxel is painted at a different Z. The
    # source's local ground reference is invariant; refine that and derive each new depth.
    ground_cube = build_regular_grid(
        centres,
        widths,
        np.where(keep, centres[:, 2] + depth, np.nan),
        cell=CELL_M,
        lattice=lattice,
    )[0]
    z_centres = origin[2] + (np.arange(grid.shape[0]) + 0.5) * cell
    depth_cube = ground_cube - z_centres[:, None, None]
    doi_cube = (
        build_regular_grid(
            centres, widths, np.where(keep, doi, np.nan), cell=CELL_M, lattice=lattice
        )[0]
        if doi is not None
        else None
    )
    population = grid[np.isfinite(grid)]
    level = level_floor.level(population, LEVEL_PERCENTILE, nominal=True)
    cutoffs = level_floor.bracket(population, level)
    bracket = [item["level"] for item in cutoffs]
    doi_mask = f"DOI <= {doi_threshold}" if doi is not None else "no DOI mask"
    found = tg.volume_targets(
        grid,
        origin=origin,
        cell=cell,
        level=level,
        quantity=quantity,
        unit=unit,
        source=source,
        level_basis=(
            f"{level_floor.lead(population, unit)} of the interpretable model "
            f"(sensitivity >= p{SENSITIVITY_PERCENTILE:g}, {doi_mask}, "
            f"0-{core_depth:g} m depth core), {population.size:,} cells; bracketed at "
            f"p{BRACKET_PERCENTILES[0]:g}/p{BRACKET_PERCENTILES[1]:g}"
        ),
        doi=doi_cube,
        doi_threshold=doi_threshold,
        depth_below_surface=depth_cube,
        bracket=bracket,
        min_cells=MIN_BODY_CELLS,
        prefix=prefix,
        depth_caveat=depth_caveat,
        spatial=spatial,
    )
    found = [
        replace(
            target,
            geometry_basis=(
                f"common-grid approximation at {cell:g} m: summed painted voxel volumes and "
                "volume-weighted voxel centroid; original variable-cell mesh support retained in model facts"
            ),
        )
        for target in found
    ]
    # volume_targets returns one target per connected body, in the same order
    # connected_bodies produced them, so the masks pair up positionally.
    bodies = tg.connected_bodies(grid, level, min_cells=MIN_BODY_CELLS)
    if len(bodies) != len(found):
        raise ValueError(f"{scope} {tag}: {len(bodies)} bodies but {len(found)} targets")
    masks = {target.target_id: mask for target, mask in zip(found, bodies, strict=True)}
    facts = {
        "octree_cells_finite": int(finite.sum()),
        "octree_cells_interpretable": int(keep.sum()),
        "cells_set_aside": set_aside,
        "sensitivity_floor": floor if np.isfinite(floor) else None,
        "doi_applied": doi is not None,
        "doi_threshold": doi_threshold,
        "depth_core_m": core_depth,
        "grid_cells": int(population.size),
        "level": level,
        **level_floor.facts(population),
        "bracket": bracket,
        "bracket_levels": cutoffs,
        "body_count": len(found),
        "geometry_basis": "common-grid approximation; centre sampling of native cells",
        "native_cell_volume_above_level_m3": float(
            np.prod(widths[keep & (values >= level)], axis=1).sum()
        ),
        "painted_cell_volume_above_level_m3": float(np.count_nonzero(grid >= level) * cell**3),
        "ground_resampling_basis": "paint native centre elevation plus depth, then subtract each common-grid centre elevation",
        "minimum_body_cells": MIN_BODY_CELLS,
        "population_percentiles": {
            f"p{q:g}": float(np.percentile(population, q)) for q in (50, 80, 90, 95, 99)
        },
    }
    if not found:
        rejected = tg.connected_bodies(grid, level, min_cells=1)
        facts["largest_rejected_component_cells"] = max(
            (int(mask.sum()) for mask in rejected), default=0
        )
        facts["empty_reason"] = (
            "No threshold component meets the minimum body size inside the source core masks."
        )
    log.info(
        "%s %s: %s of %s octree cells interpretable; %d bodies at >= %.5g %s",
        scope,
        tag,
        f"{keep.sum():,}",
        f"{finite.sum():,}",
        len(found),
        level,
        unit,
    )
    return found, masks, (origin, cell, grid.shape), facts


def _volume_targets_for(deliverables: Path, block: str) -> tuple[list, dict, dict, dict]:
    directory = deliverables / "inversion" / f"block_{block}"
    meta = json.loads(
        (directory / f"block_{block}_Inversion_Metadata_v01.json").read_text(encoding="utf-8")
    )
    core_depth = float(meta["mesh"].get("depth_core_m", 250.0))

    # Older runs wrote per-cell depth below surface into the scalar model only. Both models
    # are the same TreeMesh, so an MVI without it borrows the scalar's rather than re-deriving
    # depth from a DEM that would not agree with the mesh the inversion was built on.
    scalar_path = directory / f"block_{block}_Scalar_Susceptibility_Model_v01.vtu"
    scalar = mesh_cells(scalar_path)
    scalar_centres, _widths, scalar_arrays = scalar

    targets: list[tg.VolumeTarget] = []
    masks: dict[str, np.ndarray] = {}
    lattices: dict[str, tuple] = {}
    facts: dict[str, dict] = {}
    for stem, array_name, quantity, unit, tag in QUANTITIES:
        path = directory / f"block_{block}_{stem}_v01.vtu"
        if not path.is_file():
            log.info("%s %s: no %s, skipped", block, tag, path.name)
            continue
        centres, widths, arrays = scalar if path == scalar_path else mesh_cells(path)
        if array_name not in arrays:
            log.info("%s %s: no %s array, skipped", block, tag, array_name)
            continue
        depth = arrays.get("depth_below_surface_m")
        if depth is None:
            if centres.shape != scalar_centres.shape or not np.allclose(centres, scalar_centres):
                raise ValueError(
                    f"{block} {tag}: no depth array and its mesh is not the scalar model's, "
                    "so depth below ground cannot be established"
                )
            depth = scalar_arrays["depth_below_surface_m"]
        # Each model is masked by the DOI it was judged against; older MVI records have none.
        kind = tag.casefold()
        doi_basis = magnetic_doi_basis(meta, kind)
        doi_record = meta.get(
            "depth_of_investigation" if kind == "scalar" else "mvi_depth_of_investigation"
        )
        held = held_cells(arrays, array_name)
        found, found_masks, lattice, found_facts = _targets_for_model(
            held=None if held is None else {"at_bound": held},
            level_floor=magnetic_level_floor(meta, unit),
            centres=centres,
            widths=widths,
            values=arrays[array_name],
            depth=depth,
            sensitivity=arrays.get("sensitivity"),
            doi=arrays.get("doi_index") if doi_basis is not None else None,
            doi_threshold=float((doi_record or {}).get("threshold", 0.2)),
            core_depth=core_depth,
            # Models written before 12 November 2026 carry no core and are read whole.
            core_mask=arrays.get("in_core"),
            scope=block,
            tag=tag,
            quantity=quantity,
            unit=unit,
            source=f"{block} {tag} inversion",
            prefix=f"{block_prefix(block)}-{tag}-",
            depth_caveat=tg.MAGNETIC_DEPTH_CAVEAT,
        )
        if found_facts is not None:
            found_facts["doi_basis"] = doi_basis if found_facts["doi_applied"] else None
        if lattice is None or found_facts is None:
            if found_facts is not None:
                facts[f"{block}:{tag}"] = found_facts
            continue
        support = magnetic_model_support(meta, kind).fields()
        qualification: tuple[str, ...] = ()
        if tag == "SCALAR":
            assumption = meta.get("scalar_assumption") or (
                "induced magnetisation along the inducing field (not recorded in the metadata)"
            )
            qualification = (
                f"The scalar model assumes {assumption}: induced magnetisation only; where "
                "remanence matters trust the MVI body.",
            )
        targets.extend(
            replace(
                target,
                acquisition_ids=(f"MAG:{block}",),
                qualification=(*target.qualification, *qualification),
                **support,
            )
            for target in found
        )
        masks.update(found_masks)
        lattices[f"{block}:{tag}"] = lattice
        facts[f"{block}:{tag}"] = found_facts
    return targets, masks, lattices, facts


#: The tag of the joint 3-D DC/IP scope (``IP3D_SCOPE``), when the campaign folder holds one. Its
#: chargeability bodies are targets in their own right - electrical, so they carry the electrical
#: depth caveat and never the magnetic one - and its overlaps with the 2.5-D zones say where the
#: two inversions agree. A model of several chargeability fits tags each further fit's bodies
#: with the fit's number (``IP3D2``), as the body inventory does.
IP3D_TAG = "IP3D"


def ip3d_tag(number: int) -> str:
    """The tag of the bodies of a joint model's chargeability fit ``number``."""

    return IP3D_TAG if number == 1 else f"{IP3D_TAG}{number}"


def is_ip3d_target(target_id: str) -> bool:
    """Whether ``target_id`` names a body of a joint 3-D model's chargeability (``IP3D-01``,
    ``IP3D2-01``)."""

    head = str(target_id).split("-", 1)[0]
    number = head.removeprefix(IP3D_TAG)
    return head.startswith(IP3D_TAG) and (number == "" or number.isdigit())


def ip3d_targets(deliverables: Path) -> tuple[list, dict, dict, dict]:
    """Chargeability bodies from the joint 3-D inversion, one set per chargeability fit, or
    nothing when it was not run.

    Each fit is read as a model of its own (``ip.contracts.chargeability_views``): its own
    ground (``CHARGEABILITY_GROUP_FIELD``), DOI threshold, chargeable threshold and decision
    state, so a model of several decay windows is read whole and no fit's percentiles are taken
    over another's values. A cell a fit held at a resistivity bound or the chargeability ceiling
    carries the limit's value, not the readings', so it is left out by the marks the run wrote,
    as the drill calculation leaves it out (``section_cells.volume_set_aside``), and each fit's
    facts count the cells each rule set aside. A model that missed its fit or lost its DOI still
    yields bodies, because they are how the failure is inspected, but each one carries the
    model's decision state with it.
    """

    from mining_pipeline.core.interpretation.section_cells import volume_set_aside
    from mining_pipeline.core.ip.contracts import CHARGEABILITY_GROUP_FIELD, chargeability_views

    directory = deliverables / "inversion" / IP3D_SCOPE
    model = directory / f"{IP3D_SCOPE}_Chargeability_Model_v01.vtu"
    meta_path = directory / f"{IP3D_SCOPE}_Inversion_Metadata_v01.json"
    if not model.is_file() or not meta_path.is_file():
        return [], {}, {}, {}
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    centres, widths, arrays = mesh_cells(model)
    if arrays.get("depth_below_surface_m") is None or "chargeability_mv_v" not in arrays:
        return [], {}, {}, {}
    aside = volume_set_aside(arrays, len(centres))
    fits = arrays.get(CHARGEABILITY_GROUP_FIELD)
    targets: list = []
    masks: dict[str, np.ndarray] = {}
    lattices: dict[str, tuple] = {}
    facts: dict[str, dict] = {}
    for view in chargeability_views(meta):
        number = int(view["chargeability_group"])
        values = arrays["chargeability_mv_v"]
        if fits is not None:
            values = np.where(fits == number, values, np.nan)
        found = _fit_targets(
            view, centres, widths, arrays, values, aside.by_rule if aside.bounded else None, number
        )
        if found is not None:
            targets.extend(found[0])
            masks.update(found[1])
            lattices.update(found[2])
            facts.update(found[3])
    return targets, masks, lattices, facts


def _fit_targets(view, centres, widths, arrays, values, held, number: int):
    """The chargeability bodies of a joint 3-D model's chargeability fit ``number``, read from
    the view of its own record (``chargeability_views``), or ``None`` where nothing is drawn."""

    from mining_pipeline.core.ip.model_support import (
        electrical_model_support,
        ip_doi_basis,
        recorded_doi_threshold,
    )

    tag = ip3d_tag(number)
    support = electrical_model_support(view)
    held_threshold = recorded_doi_threshold(view)
    doi_threshold = held_threshold if held_threshold is not None else float("nan")
    core_depth = float(
        view.get("depth_core_m") or (view.get("mesh") or {}).get("depth_core_m", 300.0)
    )
    core_mask = arrays.get("in_core")
    if core_mask is None and view.get("footprint_wkt"):
        from shapely import contains_xy, from_wkt

        footprint = from_wkt(view["footprint_wkt"])
        core_mask = contains_xy(footprint, centres[:, 0], centres[:, 1]).astype(float)
    if core_mask is None and support.eligible:
        support = replace(
            support,
            decision_use="diagnostic_only",
            decision_basis=support.decision_basis
            + " The model records no horizontal core footprint.",
        )
    doi = arrays.get("doi_ip_index", arrays.get("doi_index"))
    if support.doi_state != "computed" or held_threshold is None:
        doi = None
    elif doi is None or not np.isfinite(doi).any():
        doi = None
        support = replace(
            support,
            decision_use="diagnostic_only",
            decision_basis=support.decision_basis
            + " Computed IP DOI cells are missing or non-finite; diagnostic extraction has no DOI mask.",
        )
    found, masks, lattice, facts = _targets_for_model(
        centres=centres,
        widths=widths,
        values=values,
        depth=arrays["depth_below_surface_m"],
        sensitivity=arrays.get("sensitivity"),
        doi=doi,
        doi_threshold=doi_threshold,
        core_depth=core_depth,
        scope=IP3D_SCOPE,
        tag=tag,
        quantity="chargeability",
        unit="mV/V",
        source="joint 3-D DC/IP inversion",
        prefix=f"{tag}-",
        depth_caveat=tg.ELECTRICAL_DEPTH_CAVEAT,
        core_mask=core_mask,
        held=held,
        level_floor=chargeability_level_floor(view),
    )
    if facts is None:
        return None
    facts["chargeability_scope"] = view.get("chargeability_scope", IP3D_SCOPE)
    facts["chargeable_threshold_mv_v"] = view.get("chargeable_threshold_mv_v")
    # The chargeability bodies come from the lines whose chargeability this fit inverted.
    facts["lines"] = [
        line.get("line_id")
        for line in view.get("lines", [])
        if line.get("chargeability_inverted") is not False
    ]
    facts["model_support"] = support.fields()
    facts["doi_basis"] = ip_doi_basis(view) if facts["doi_applied"] else None
    facts["horizontal_core_applied"] = core_mask is not None
    key = f"{IP3D_SCOPE}:{tag}"
    return (
        [
            replace(
                target,
                acquisition_ids=tuple(f"IP:{line_id}" for line_id in facts["lines"] if line_id),
                **support.fields(),
            )
            for target in found
        ],
        masks,
        {key: lattice} if lattice is not None else {},
        {key: facts},
    )


def ip3d_line_geometry(deliverables: Path, data_prefix: str) -> tuple[dict, float, str]:
    """The measured lines of the joint 3-D IP inversion and how far each one senses sideways.

    Lines come from the stations the inversion itself recorded; a model written without them
    falls back to the campaign's IP line support. A line inverted for resistivity only gave the
    model no chargeability, so no chargeability body rests on it. Returns
    ``(lines, reach_m, reach_basis)``.
    """

    from shapely.geometry import LineString

    meta_path = (
        deliverables / "inversion" / IP3D_SCOPE / f"{IP3D_SCOPE}_Inversion_Metadata_v01.json"
    )
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
    lines: dict[str, object] = {}
    for record in meta.get("lines", ()):
        if record.get("chargeability_inverted") is False:
            continue
        stations = sorted(
            (
                (float(item["station_m"]), float(item["easting"]), float(item["northing"]))
                for item in (record.get("stations") or ())
                if all(key in item for key in ("station_m", "easting", "northing"))
            ),
        )
        points = [(east, north) for _station, east, north in stations]
        if record.get("line_id") and len(points) >= 2:
            lines[str(record["line_id"])] = LineString(points)
    if not lines:
        from mining_pipeline.core.ip.survey import load_ip_support

        support = load_ip_support(deliverables, data_prefix)
        if support is not None and len(support.lines):
            lines = {
                str(row["line_id"]): row["geometry"]
                for row in support.lines.to_dict("records")
                if row.get("geometry") is not None
            }
    spacing = meta.get("electrode_spacing_m")
    if isinstance(spacing, int | float) and np.isfinite(spacing) and spacing > 0:
        reach = tg.IP_LINE_REACH_SPACINGS * float(spacing)
        basis = (
            f"{tg.IP_LINE_REACH_SPACINGS:g} x the recorded {float(spacing):g} m electrode spacing"
        )
    else:
        reach = tg.IP_LINE_REACH_FALLBACK_M
        basis = "no electrode spacing recorded; three spacings of a 50 m array assumed"
    return lines, reach, basis


def with_ip_line_relations(volume, overlaps, *, lines: dict, reach_m: float, reach_basis: str):
    """Joint 3-D IP bodies with the measured line each rests on, or the gap to the nearest one."""

    agreeing: dict[str, set[str]] = {}
    for item in overlaps:
        if item.volume_target_id and item.line_id:
            agreeing.setdefault(item.volume_target_id, set()).add(item.line_id)
    placed = []
    for target in volume:
        if not is_ip3d_target(target.target_id):
            placed.append(target)
            continue
        relation, distance, note = tg.ip_line_relation(
            (target.centroid_easting_m, target.centroid_northing_m),
            agreeing_lines=agreeing.get(target.target_id, ()),
            lines=lines,
            reach_m=reach_m,
        )
        qualification = target.qualification
        if relation == "between_lines":
            qualification = (
                *qualification,
                f"Between IP lines the joint inversion is regularisation: {note} ({reach_basis}).",
            )
        elif not relation:
            qualification = (*qualification, f"Line support unassessed: {note}.")
        placed.append(
            replace(
                target,
                ip_line_relation=relation,
                ip_line_distance_m=distance,
                ip_line_relation_note=note,
                qualification=qualification,
            )
        )
    return placed


@dataclass(frozen=True)
class _SectionProcessing:
    targets: list[tg.SectionTarget]
    cells: dict
    geometry: dict
    models: dict
    document: dict


def _section_processing_for(deliverables: Path, data_prefix: str) -> _SectionProcessing:
    """Chargeable zones from every inverted line, each carrying its own line's decision state.

    Lines are read through the IP package's own loader, which finds each line's products from
    its recorded metadata rather than rebuilding file names here, so a line id the writer
    tokenised differently still resolves.
    """

    import geopandas as gpd
    import pandas as pd

    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.core.interpretation.section_cells import section_set_aside
    from mining_pipeline.core.ip.inversion_2d import LINE_LAYER
    from mining_pipeline.core.ip.model_support import (
        chargeability_electrode_span,
        electrical_cell_support,
        electrical_model_support,
        ip_doi_basis,
        recorded_doi_threshold,
    )
    from mining_pipeline.core.ip.storage import read_collection
    from mining_pipeline.core.ip.workflow import load_ip_inversion

    targets: list[tg.SectionTarget] = []
    cells: dict[str, pd.DataFrame] = {}
    geometry: dict[str, object] = {}
    models: dict[str, pd.DataFrame] = {}
    document: dict = {
        "schema": "mining-pipeline.ip-model-coverage.v1",
        "status": "unavailable",
        "lines": [],
        "body_coverage": [],
        "producer": {
            "target_table_sha256": sha256_file(Path(__file__)),
            "target_geometry_sha256": sha256_file(Path(tg.__file__)),
            "versions": {
                "numpy": np.__version__,
                "pandas": pd.__version__,
                "geopandas": gpd.__version__,
            },
        },
        "basis": (
            "Coverage is the finite recovered model-cell domain and separately recorded local "
            "IP DOI support. Positive zones and intersections are separate results. It does not "
            "establish field-survey absence, geological uniqueness or surveyed vertical datum."
        ),
    }
    with read_collection(deliverables, data_prefix, "2D"):
        support = load_ip_inversion(deliverables, data_prefix)
        if support is None or support.geopackage is None:
            log.info("no IP inversion package under %s; no section targets", deliverables)
            return _SectionProcessing(targets, cells, geometry, models, document)
        lines = gpd.read_file(support.geopackage, layer=LINE_LAYER)
        lines["line_id"] = lines["line_id"].astype(str)
        lines = lines.set_index("line_id")
        identities = {
            str(path): {
                "path": str(path),
                "sha256": sha256_file(path),
                "bytes": path.stat().st_size,
            }
            for path in support.outputs
        }
        metadata_paths = [
            path for path in support.outputs if path.name.endswith("_Metadata_v01.json")
        ]
        exports = {}
        for line, path in zip(support.lines, metadata_paths, strict=True):
            stem = str(path).removesuffix("_Metadata_v01.json")
            source_files = [
                identities[str(support.geopackage)],
                identities[str(path)],
                identities[f"{stem}_Data_v01.parquet"],
                identities[f"{stem}_Model_v01.parquet"],
            ]
            qc = identities.get(f"{stem}_QC_v01.parquet")
            if qc is not None:
                source_files.append(qc)
            exports.setdefault(line.line_id, []).append(
                {
                    "metadata_path": str(path),
                    "line_id": line.line_id,
                    "array": line.array,
                    "source_files": source_files,
                }
            )
        ambiguous = {
            line_id
            for line_id, group in exports.items()
            if len(group) != 1 or int((lines.index == line_id).sum()) != 1
        }
        for line_id in sorted(ambiguous):
            document["lines"].append(
                {
                    "line_id": line_id,
                    "processing_status": "ambiguous",
                    "source_exports": exports[line_id],
                    "source_files": [
                        item for export in exports[line_id] for item in export["source_files"]
                    ],
                    "dimensionality": "2.5-D model plane",
                    "decision_use": "not_assessed",
                    "decision_basis": "Ambiguous line identity: numerical and spatial assessments are withheld; every source export is retained.",
                    "finite_model_cells": None,
                    "supported_model_cells": None,
                    "above_threshold_cells": None,
                    "supported_above_threshold_cells": None,
                    "threshold_mv_v": None,
                    "threshold_bracket_mv_v": None,
                    "threshold_status": "unassessed",
                    "positive_zone_count": None,
                    "positive_status": "unassessed",
                    "model_geometry_status": "unassessed",
                    "model_domain": None,
                    "acquisition_ids": [],
                }
            )
        document["status"] = "loaded"
    for line in support.lines:
        line_id = line.line_id
        if line_id in ambiguous:
            continue
        model = line.cells
        threshold = sc.finite_section_threshold(lines.loc[line_id].get("chargeable_threshold_mv_v"))
        state = electrical_model_support(line.metadata)
        held_threshold = recorded_doi_threshold(line.metadata)
        doi_threshold = (
            held_threshold
            if state.doi_state == "computed" and held_threshold is not None
            else float("nan")
        )
        bracket = (
            section_bracket(threshold, recorded_chargeable_floor(line.metadata))
            if threshold is not None
            else None
        )
        found = (
            []
            if threshold is None or bracket is None
            else tg.section_targets(
                model,
                line_id=line_id,
                level=threshold,
                quantity="chargeability_mv_v",
                unit="mV/V",
                source=f"{line_id} 2.5-D DC/IP inversion",
                level_basis=(
                    f"{threshold:.2f} mV/V, the line's own chargeable threshold from the "
                    "inversion; bracketed at 0.8 and 1.2 times, never below the line's "
                    "chargeable floor, because the zone boundary is a choice"
                ),
                bracket=bracket,
                min_area_m2=MIN_SECTION_AREA_M2,
                doi_threshold=doi_threshold,
                prefix=f"{line_id}-IP",
            )
        )
        # A cell past the end electrodes or held at a bound the inversion was given supports no
        # decision, whatever its DOI says (``section_cells``).
        admitted = electrical_cell_support(model, line.metadata)
        aside = section_set_aside(model, line.metadata, chargeability_electrode_span(line.readings))
        held_model = model.copy()
        held_model["decision_supported"] = admitted & ~aside.base.cells
        models[line_id] = held_model
        finite = sc.finite_section_model_cells(model)
        supported = np.asarray(held_model["decision_supported"], dtype=bool) & finite
        positive = (
            finite & (np.asarray(model["chargeability_mv_v"], dtype=float) >= threshold)
            if threshold is not None
            else None
        )
        domain = {}
        for name in ("easting", "northing", "elevation_m", "along_m", "cell_m"):
            values = model.loc[finite, name].to_numpy(float) if name in model else np.array([])
            values = values[np.isfinite(values)]
            domain[name] = [float(values.min()), float(values.max())] if values.size else None
        document["lines"].append(
            {
                "line_id": line_id,
                "array": line.array,
                "dimensionality": "2.5-D model plane",
                "processing_status": "loaded",
                "source_files": exports[line_id][0]["source_files"],
                "crs": lines.crs.to_string() if lines.crs is not None else None,
                "vertical_datum": line.metadata.get("vertical_datum", "unrecorded"),
                "quantity": "chargeability_mv_v",
                "unit": "mV/V",
                "threshold_mv_v": threshold,
                "threshold_bracket_mv_v": list(bracket) if bracket is not None else None,
                "threshold_status": "recorded" if threshold is not None else "unassessed",
                "doi_threshold": held_threshold,
                "doi_basis": ip_doi_basis(line.metadata) if state.doi_state == "computed" else None,
                "finite_model_cells": int(finite.sum()),
                "finite_model_basis": "Finite along_m, elevation_m and chargeability values in the section plane.",
                "model_geometry_status": "complete"
                if sc.section_model_geometry_complete(model, finite)
                else "incomplete",
                "model_domain": domain,
                **aside.record(admitted),
                "supported_model_cells": int(supported.sum()),
                "above_threshold_cells": int(positive.sum()) if positive is not None else None,
                "supported_above_threshold_cells": int((positive & supported).sum())
                if positive is not None
                else None,
                "positive_zone_count": len(found) if threshold is not None else None,
                "positive_status": (
                    "unassessed"
                    if positive is None
                    else (
                        "no_finite_values"
                        if not finite.any()
                        else (
                            "below_threshold"
                            if not positive.any()
                            else ("zones_extracted" if found else "no_qualifying_zone")
                        )
                    )
                ),
                "acquisition_ids": [f"IP:{line_id}"],
                **state.fields(),
            }
        )
        for target in found:
            inside = (
                (model["chargeability_mv_v"] >= target.level)
                & model["along_m"].between(target.along_from_m, target.along_to_m)
                & model["elevation_m"].between(target.elevation_bottom_m, target.elevation_top_m)
            )
            cells[target.target_id] = held_model[inside].copy()
        geometry[line_id] = lines.loc[line_id, "geometry"]
        targets.extend(
            replace(target, acquisition_ids=(f"IP:{line_id}",), **state.fields())
            for target in found
        )
        if threshold is None:
            log.info(
                "%s: positive threshold is unrecorded or invalid; model coverage retained", line_id
            )
        else:
            log.info(
                "%s: %d chargeable zones at >= %.2f mV/V (%s)",
                line_id,
                len(found),
                threshold,
                state.decision_use,
            )
    return _SectionProcessing(targets, cells, geometry, models, document)


@dataclass(frozen=True)
class BodyCells:
    """The cells of one contoured body: centre coordinates (easting, northing, elevation) and
    the lattice cell size, so a figure can draw exactly the body a table row measures."""

    target_id: str
    points: np.ndarray
    cell: float


def target_row(target) -> dict:
    """One target flattened for a table: orientation and bands become columns."""

    record = asdict(target)
    orientation = record.pop("orientation", None)
    if orientation:
        for key, value in orientation.items():
            record[f"orientation_{key}" if key == "basis" else key] = value
        record["shape_class"] = target.orientation.shape_class
    for name, (low, high) in record.pop("bands", {}).items():
        record[f"{name}_low"] = low
        record[f"{name}_high"] = high
    record.pop("not_estimable", None)
    return {
        key: None if isinstance(value, (float, np.floating)) and not np.isfinite(value) else value
        for key, value in record.items()
    }


@dataclass(frozen=True)
class CampaignTargets:
    """Every interpreted body and zone of one campaign folder."""

    blocks: tuple[str, ...]
    volume: list
    masks: dict
    lattices: dict
    facts: dict
    section_processing: _SectionProcessing
    overlaps: list
    ip_line_reach_m: float
    ip_line_reach_basis: str

    def body_cells(self) -> dict[str, BodyCells]:
        """Each body's cells as centre coordinates, exactly as its row measured them."""

        cells: dict[str, BodyCells] = {}
        for key, (origin, cell, _shape) in self.lattices.items():
            scope, tag = key.split(":")
            prefix = f"{tag}-" if scope == IP3D_SCOPE else f"{block_prefix(scope)}-{tag}-"
            for target in self.volume:
                mask = self.masks.get(target.target_id)
                if not target.target_id.startswith(prefix) or mask is None:
                    continue
                ijk = np.argwhere(mask)
                points = np.column_stack(
                    (
                        origin[0] + (ijk[:, 2] + 0.5) * cell,
                        origin[1] + (ijk[:, 1] + 0.5) * cell,
                        origin[2] + (ijk[:, 0] + 0.5) * cell,
                    )
                )
                cells[target.target_id] = BodyCells(target.target_id, points, float(cell))
        return cells


def interpret_campaign(
    deliverables: Path,
    *,
    data_prefix: str,
    epsg: int,
    blocks: tuple[str, ...] | None = None,
) -> CampaignTargets:
    """Contour every inverted block and the joint IP model, and relate them to the IP lines."""

    deliverables = Path(deliverables)
    chosen = tuple(blocks) if blocks else discover_blocks(deliverables)
    if not chosen:
        raise ValueError(f"no inverted blocks under {deliverables / 'inversion'}")

    volume: list[tg.VolumeTarget] = []
    masks: dict[str, np.ndarray] = {}
    lattices: dict[str, tuple] = {}
    facts: dict[str, dict] = {}
    for block in chosen:
        found, block_masks, block_lattices, block_facts = _volume_targets_for(deliverables, block)
        volume.extend(found)
        masks.update(block_masks)
        lattices.update(block_lattices)
        facts.update(block_facts)

    ip3d, ip3d_masks, ip3d_lattices, ip3d_facts = ip3d_targets(deliverables)
    volume.extend(ip3d)
    masks.update(ip3d_masks)
    lattices.update(ip3d_lattices)
    facts.update(ip3d_facts)

    section_processing = _section_processing_for(deliverables, data_prefix)
    sections, section_cells, line_geometry = (
        section_processing.targets,
        section_processing.cells,
        section_processing.geometry,
    )

    found_overlaps: list[tg.TargetOverlap] = []
    body_coverage: list[dict] = []
    for key, (origin, cell, shape) in lattices.items():
        scope, tag = key.split(":")
        prefix = f"{tag}-" if scope == IP3D_SCOPE else f"{block_prefix(scope)}-{tag}-"
        subset = [target for target in volume if target.target_id.startswith(prefix)]
        found_overlaps.extend(
            tg.overlaps_with_sections(
                subset,
                sections,
                masks=masks,
                origin=origin,
                cell=cell,
                shape=shape,
                section_cells=section_cells,
                line_geometry=line_geometry,
            )
        )
        body_coverage.extend(
            sc.section_model_coverage(
                subset,
                masks=masks,
                origin=origin,
                cell=cell,
                shape=shape,
                line_models=section_processing.models,
                line_facts=section_processing.document["lines"],
                comparison_crs=f"EPSG:{epsg}",
            )
        )
    for record in body_coverage:
        record["qualifying_overlap_count"] = (
            None
            if record.get("positive_status") == "unassessed"
            else sum(
                item.volume_target_id == record["volume_target_id"]
                and item.line_id == record["line_id"]
                and item.decision_use == "eligible"
                for item in found_overlaps
            )
        )
    section_processing.document["body_coverage"] = body_coverage

    lines, reach, reach_basis = ip3d_line_geometry(deliverables, data_prefix)
    volume = with_ip_line_relations(
        volume, found_overlaps, lines=lines, reach_m=reach, reach_basis=reach_basis
    )
    return CampaignTargets(
        blocks=chosen,
        volume=volume,
        masks=masks,
        lattices=lattices,
        facts=facts,
        section_processing=section_processing,
        overlaps=found_overlaps,
        ip_line_reach_m=reach,
        ip_line_reach_basis=reach_basis,
    )
