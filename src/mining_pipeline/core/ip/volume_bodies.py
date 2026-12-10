"""The body sets a joint 3-D DC/IP model is drawn as: each chargeability fit's shells, the
chargeable ground split by the resistivity around it, and the resistivity's conductors and
resistors, with the cells each fit held at a bound it was given left out of all of them."""

from __future__ import annotations

from pathlib import Path
from typing import Any, NamedTuple

import numpy as np

from mining_pipeline.core.sensitivity_doi import sensitivity_floor

from .chargeability_groups import (
    SPLIT_BASIS,
    ChargeabilityGroup,
    class_ratios,
    resistivity_split,
)
from .contracts import (
    CLASS_FIELDS,
    CLASS_UNIT,
    IP3D_CLASS_SCOPE,
    IP3D_CONDUCTOR_SCOPE,
    IP3D_RESISTOR_SCOPE,
    Settings3D,
)
from .inversion import ElectricalModels
from .model_support import BOUND_RELATIVE_TOLERANCE, at_bound, member_bounds

__all__ = [
    "CHARGEABILITY_AT_BOUND",
    "RESISTIVITY_AT_BOUND",
    "RESISTIVITY_CONTOUR_SCALE",
    "RESISTIVITY_SHELLS",
    "Charged",
    "Classes",
    "HeldCells",
    "ResistivityShells",
    "Shells",
    "held_at_bounds",
    "write_chargeability_bodies",
    "write_class_bodies",
    "write_resistivity_bodies",
]

#: The model fields marking the cells each fit held at a bound it was given
#: (``model_support.at_bound`` on the fit's recorded bounds): 1 where held, 0 elsewhere. Such a
#: cell is set by the limit, not by the readings, so the bodies leave it out, and a view
#: contouring the model again reads which cells to leave out here.
RESISTIVITY_AT_BOUND = "resistivity_at_bound"
CHARGEABILITY_AT_BOUND = "chargeability_at_bound"
#: The scale the conductor and resistor shells are contoured on
#: (``contour_levels.CONTOUR_SCALES``). The chargeability bodies keep to the linear scale.
RESISTIVITY_CONTOUR_SCALE = "log10"


class HeldCells(NamedTuple):
    """The active cells one fit held at the bounds it was given (``model_support.at_bound``)."""

    #: The model field marking them, 1 where held.
    field: str
    #: The bounds in the quantity's unit, under the name the run records them by.
    bounds: tuple[str, tuple[float, ...]]
    cells: np.ndarray

    def record(self, core: np.ndarray) -> dict:
        """What the run records of them: the field, the bounds and tolerance, and how many
        active cells and cells of the quantity's ``core`` were held."""

        name, bounds = self.bounds
        return {
            "field": self.field,
            name: list(bounds),
            "tolerance": BOUND_RELATIVE_TOLERANCE,
            "cells": int(self.cells.sum()),
            "core_cells": int((self.cells & core).sum()),
        }


def held_at_bounds(fitted, sigma: np.ndarray, eta: np.ndarray) -> tuple[HeldCells, HeldCells]:
    """The cells the DC fit held at a resistivity bound and the IP fit at its chargeability
    ceiling, judged on the bounds each fit recorded, as the model check judges the run's
    record."""

    bounds = member_bounds({"dc_fit": fitted.dc.metadata, "ip_fit": fitted.ip.metadata})
    rho = bounds.resistivity_ohm_m if bounds is not None else ()
    charge = bounds.chargeability_mv_v if bounds is not None else ()
    return (
        HeldCells(RESISTIVITY_AT_BOUND, ("bounds_ohm_m", rho), at_bound(1.0 / sigma, rho)),
        HeldCells(CHARGEABILITY_AT_BOUND, ("bounds_mv_v", charge), at_bound(eta * 1000.0, charge)),
    )


class Charged(NamedTuple):
    """One chargeability fit as the model draws it: its group, fit, ground (outline and
    basis), core (its ground to the depth core), cells held at its ceiling, judged DOI index
    and its basis, and its chargeable threshold."""

    group: ChargeabilityGroup
    fit: ElectricalModels
    ground: tuple[Any, str]
    core: np.ndarray
    held: HeldCells
    doi: np.ndarray
    doi_basis: str | None
    threshold: float


class Shells(NamedTuple):
    """What every body set of the model is contoured with."""

    centres: np.ndarray
    widths: np.ndarray
    output_dir: Path
    cell: float
    depth: float
    epsg: int
    terrain_of: Any
    settings: Settings3D


class Classes(NamedTuple):
    outputs: tuple[Path, ...]
    record: dict[str, Any]


def write_chargeability_bodies(shells: Shells, c: Charged, support) -> tuple[Path, ...]:
    """One fit's chargeability shells at its percentiles and its chargeable threshold, within
    its own ground, under its own scope."""

    from mining_pipeline.core.magnetics import bodies as iso_bodies

    settings = shells.settings
    return iso_bodies.write_scope_bodies(
        centres=shells.centres,
        widths=shells.widths,
        quantities={"chargeability": c.fit.ip.model * 1000.0},
        output_dir=shells.output_dir,
        scope=c.group.scope,
        cell=shells.cell,
        epsg=shells.epsg,
        terrain_of=shells.terrain_of,
        levels=settings.body_levels,
        max_depth_m=shells.depth,
        footprint_geometry=c.ground[0],
        footprint_basis=c.ground[1],
        sensitivity={"chargeability": c.fit.ip.sensitivity},
        min_sensitivity_percentile=settings.body_min_sensitivity_percentile,
        absolute_levels_si=(c.threshold,),
        doi_index=c.doi if np.isfinite(c.doi).any() else None,
        doi_threshold=settings.doi_threshold,
        doi_basis={"chargeability": c.doi_basis},
        level_unit="mV/V",
        model_support={"chargeability": support},
        held_at_bound={"chargeability": (c.held.field, c.held.cells)},
    )


def write_class_bodies(
    shells: Shells, models, active, charged, owner, rho_held, volumes, in_core_active, support
) -> Classes:
    """The chargeable ground split by the resistivity around it (``IP3D_CLASS_SCOPE``), and the
    record the run keeps of it; the class fields are added to ``models``.

    The split is the median resistivity of the model's resolved core
    (``chargeability_groups.SPLIT_BASIS``), the rule the deposit evidence divides chargeable
    ground by. A cell is classed only where both its values are known: inside a fit's ground,
    the resistivity's depth of investigation and the fit's sensitivity cutoff, and held at no
    bound by either fit; every other cell is blank, so a class shell ends where its kind of
    ground is no longer known. Each class is contoured at 1, its fit's chargeable threshold."""

    from shapely.ops import unary_union

    from mining_pipeline.core.magnetics import bodies as iso_bodies

    settings = shells.settings
    fitted = charged[0].fit
    dc_doi, dc_basis = fitted.judged_doi("dc")
    resolved = (
        np.isfinite(dc_doi) & (dc_doi <= settings.doi_threshold)
        if np.isfinite(dc_doi).any()
        else np.ones(len(dc_doi), dtype=bool)
    )
    resistivity = models["resistivity_ohm_m"][active]
    split = resistivity_split(resistivity, in_core_active & resolved & ~rho_held.cells, volumes)
    if split is None:
        return Classes((), {})
    keep = resolved & ~rho_held.cells
    thresholds = np.full(len(owner), np.nan)
    inside = np.zeros(len(owner), dtype=bool)
    for number, c in enumerate(charged, 1):
        own = owner == number
        thresholds[own] = c.threshold
        sensitivity = np.asarray(c.fit.ip.sensitivity, float)
        # The cut the fit's own chargeability shells take (``bodies.write_scope_bodies``): a
        # share of its core's volume.
        seen = sensitivity >= sensitivity_floor(
            sensitivity, volumes, settings.body_min_sensitivity_percentile, c.core
        )
        inside |= own & c.core & ~c.held.cells & seen
    ratios = class_ratios(
        models["chargeability_mv_v"][active], thresholds, resistivity, split, keep & inside
    )
    for quantity, values in ratios.items():
        out = np.full(len(models["resistivity_ohm_m"]), np.nan)
        out[active] = values
        models[CLASS_FIELDS[quantity]] = out
    footprint = unary_union([c.ground[0] for c in charged])
    basis = (
        charged[0].ground[1]
        if len(charged) == 1
        else "the grounds of the model's chargeability fits, joined"
    )
    doi = models["doi_ip_index"][active]
    bases = {c.doi_basis for c in charged}
    outputs = iso_bodies.write_scope_bodies(
        centres=shells.centres,
        widths=shells.widths,
        quantities=ratios,
        output_dir=shells.output_dir,
        scope=IP3D_CLASS_SCOPE,
        cell=shells.cell,
        epsg=shells.epsg,
        terrain_of=shells.terrain_of,
        levels=(),
        max_depth_m=shells.depth,
        footprint_geometry=footprint,
        footprint_basis=basis,
        absolute_levels_si=(1.0,),
        doi_index=doi if np.isfinite(doi).any() else None,
        doi_threshold=settings.doi_threshold,
        doi_basis={
            quantity: next(iter(bases)) if len(bases) == 1 else "each fit's own"
            for quantity in ratios
        },
        level_unit=CLASS_UNIT,
        model_support=dict.fromkeys(ratios, support),
        # A class holds only the cells of its own kind of ground, so its shell is that
        # ground's chargeable part even where most of the kind is chargeable.
        wrap_most=True,
    )
    return Classes(
        tuple(outputs),
        {
            "chargeable_classes": {
                "scope": IP3D_CLASS_SCOPE,
                "fields": dict(CLASS_FIELDS),
                "level": 1.0,
                "unit": CLASS_UNIT,
                "resistivity_split_ohm_m": split,
                "resistivity_split_basis": SPLIT_BASIS,
                "dc_doi_basis": dc_basis,
                "footprint_wkt": footprint.wkt,
                "footprint_basis": basis,
            }
        },
    )


class ResistivityShells(NamedTuple):
    """A body set the joint model's resistivity is drawn as, beside its chargeability bodies."""

    scope: str
    #: The quantity its shells are contoured from, and the model field holding it.
    quantity: str
    field: str
    #: The unit its levels are stated in.
    unit: str
    #: The key the run's metadata records the set under.
    record_key: str


#: The joint model's resistivity drawn twice, each set at the upper percentiles of its own
#: quantity: the conductors in conductivity and the resistors in resistivity.
RESISTIVITY_SHELLS = (
    ResistivityShells(
        IP3D_CONDUCTOR_SCOPE, "conductivity", "conductivity_ms_m", "mS/m", "conductor_bodies"
    ),
    ResistivityShells(
        IP3D_RESISTOR_SCOPE, "resistivity", "resistivity_ohm_m", "ohm m", "resistor_bodies"
    ),
)


def write_resistivity_bodies(
    scope_dir: Path,
    settings: Settings3D,
    *,
    centres: np.ndarray,
    widths: np.ndarray,
    values: dict[str, np.ndarray],
    held: HeldCells,
    core: np.ndarray,
    cell: float,
    depth: float,
    epsg: int,
    terrain_of,
    footprint,
    sensitivity: np.ndarray,
    doi: tuple[np.ndarray, str | None],
    support,
) -> tuple[tuple[Path, ...], dict[str, dict]]:
    """The joint model's resistivity as body sets of their own (``RESISTIVITY_SHELLS``), and the
    record the run keeps of each under the set's key.

    Each set is drawn at or above the 90th and 97th percentiles (``settings.body_levels``) of its
    own quantity, read from the model field ``values`` holds it under: a conductor in
    conductivity, which is the resistivity at or below its 10th and 3rd percentiles, a resistor
    in resistivity. Both are the resistivity's own anomalies, so both keep to the ground every
    line speaks for, a line inverted for resistivity only included (``footprint``, the
    resistivity's outline and its basis), are cut by the DC sensitivity and judged against the
    DC depth of investigation (``doi``, the index and the basis it is judged by), and ``support``
    is the decision state of the resistivity alone.

    The cells the DC fit held at a bound it was given (``held``, marked in the model file by
    ``RESISTIVITY_AT_BOUND``) are unknown, so they are neither in the percentile population nor
    inside a shell: a cell held at the floor is no conductor, nor one held at the ceiling a
    resistor. Both sets are contoured on a logarithmic scale, since the resistivity spans as many
    decades as the bounds allow and interpolating it between cell centres on its own scale lets
    one extreme cell lift the samples around it past the level; the levels are still stated in each set's unit. Each record counts
    the held cells among the active cells and those of the resistivity's ``core``.
    """

    from mining_pipeline.core.magnetics import bodies as iso_bodies

    outline, basis = footprint
    doi_index, doi_basis = doi
    outputs: tuple[Path, ...] = ()
    records: dict[str, dict] = {}
    for shells in RESISTIVITY_SHELLS:
        quantity = shells.quantity
        outputs += iso_bodies.write_scope_bodies(
            centres=centres,
            widths=widths,
            quantities={quantity: values[shells.field]},
            output_dir=scope_dir,
            scope=shells.scope,
            cell=cell,
            epsg=epsg,
            terrain_of=terrain_of,
            levels=settings.body_levels,
            max_depth_m=depth,
            footprint_geometry=outline,
            footprint_basis=basis,
            sensitivity={quantity: sensitivity},
            min_sensitivity_percentile=settings.body_min_sensitivity_percentile,
            doi_index=doi_index if np.isfinite(doi_index).any() else None,
            doi_threshold=settings.doi_threshold,
            doi_basis={quantity: doi_basis},
            level_unit=shells.unit,
            model_support={quantity: support},
            contour_scale={quantity: RESISTIVITY_CONTOUR_SCALE},
            held_at_bound={quantity: (held.field, held.cells)},
        )
        records[shells.record_key] = {
            "scope": shells.scope,
            "quantity": quantity,
            "field": shells.field,
            "unit": shells.unit,
            "contour_scale": RESISTIVITY_CONTOUR_SCALE,
            "levels_percentile": list(settings.body_levels),
            "footprint_wkt": outline.wkt,
            "footprint_basis": basis,
            "doi_basis": doi_basis,
            "held_at_bound": held.record(core),
        }
    return outputs, records
