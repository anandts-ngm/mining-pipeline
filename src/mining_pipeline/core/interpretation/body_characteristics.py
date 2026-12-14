"""What a body of model cells is like: where it lies, how it lies, its shape, what the models read
in it and how far it can be trusted, read from its own cells.

The owner asked on 8 December 2026 for the characteristics a reference on orebodies lists before
drilling to be given for every body the 3-D view draws. Each is read here from the body's cells
by the rules the body inventory reads its bodies by, so the view and the inventory agree:

- its centroid is the mean of its cells' centres, the cells being all of one size;
- its principal axes are those of its cells (``target_geometry.principal_frame``), each span
  widened by a cell's projection on the axis (``target_geometry.cell_spans``);
- its shape (:func:`shape_of`) is tabular where its intermediate span is at least three times its
  shortest and pipe-like where its longest is at least three times its intermediate (the
  inventory's classes, ``Orientation.shape_class``, a judgement), lenticular where it is
  flattened in Zingg's (1935) sense, its shortest span at most two thirds of its intermediate,
  but less than a sheet, and irregular otherwise; equant where neither ratio reaches 1.5
  (Zingg's spheroid). A body of fewer than ``MIN_BODY_CELLS`` cells, the least the inventory
  draws a body from, has too few cells to have a shape;
- its plane (strike, dip and dip direction) has its shortest principal axis as its pole, and its
  true thickness is its mean thickness along that axis (``body_inventory.plane_of``, as the
  inventory gives its sheets theirs). It is defined where the body is a sheet, its intermediate
  span at least three times its shortest (the inventory's tabular class), and weakly defined
  where it is flattened in Zingg's sense, its intermediate at least 1.5 times its shortest; a
  less flattened body has no pole to give one. Either is withheld, as the inventory withholds a
  sheet's, where the body is open at depth and dips under 45 degrees, its plane being the depth
  of investigation's (``body_inventory.plane_stands``);
- its strike length and down-dip extent are its spans along its strike and down its dip, where it
  has a plane;
- the plunge and trend of its long axis are given where that axis is at least 1.5 times its
  intermediate (Zingg's elongated): the plunge down from horizontal and the trend towards the
  end that goes down, a level axis by its bearing between 0 and 180 degrees and a vertical one
  with no trend (``target_geometry.line_attitude``);
- its pieces are the face-connected sets its cells make (``target_geometry.label_regions``).

Each is of a geophysical anomaly on a model's cells (``body_dimensions.ANOMALY_STATEMENT``), not
of an orebody: no tonnage, grade, density, contained metal, recovery, stripping ratio or resource
class is ever given for a body (:data:`NOT_GIVEN`), which the company reports under the JORC Code
as exploration information.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from mining_pipeline.core.interpretation import target_geometry as tg
from mining_pipeline.core.interpretation.target_geometry import ELONGATED, SHEET
from mining_pipeline.core.interpretation.target_table import MIN_BODY_CELLS

__all__ = [
    "ANOMALY_BODY",
    "DIP_CLASSES",
    "INTERPRETED_BODY",
    "NOT_GIVEN",
    "SHELL_PIECE",
    "dip_class",
    "of_cells",
    "of_inventory_body",
    "piece_count",
    "property_summary",
    "shape_of",
]

#: The kinds of body the view draws. A body a deposit-hypotheses run scored against the deposit
#: models is an interpreted geological body, and a coincidence volume, the ground a magnetic and
#: a chargeable body share, a geophysical anomaly body, two of the four classes of the owner's
#: reference of 8 December 2026. A piece of a model shell is neither: a shell is the model drawn
#: at one of its levels, not an anomaly body, and carries no deposit hypothesis (the owner's
#: decision of 14 December 2026, where the reference classed it a geophysical anomaly body). A
#: mineralized body, which drilled and assayed intervals define, and a mineral resource body are
#: neither drawn nor ever assigned.
ANOMALY_BODY = "geophysical anomaly body"
INTERPRETED_BODY = "interpreted geological body"
SHELL_PIECE = "model shell piece"
#: The reference's characteristics never given for a body, and why.
NOT_GIVEN = (
    "Tonnage, grade, density, contained metal, recovery, stripping ratio and resource class are "
    "not given: they are never taken from geophysics, and the company reports under the JORC "
    "Code, under which these bodies are exploration information, not a mineral resource."
)
#: The words for a plane's dip, each up to the dip it names (degrees): horizontal, shallow
#: dipping and moderately inclined to 3, 25 and 45 degrees as the mining classes of orebodies
#: by dip have them (Agoshkov, Borisov and Boyarsky 1988, Mining of ores and non-metallic
#: minerals); steeply inclined, very steep and vertical split the steep class at 75 and 85
#: degrees by judgement, about what the principal axes of 25 m cells resolve.
DIP_CLASSES = (
    (3.0, "horizontal"),
    (25.0, "shallow dipping"),
    (45.0, "moderately inclined"),
    (75.0, "steeply inclined"),
    (85.0, "very steep"),
    (90.0, "vertical"),
)
#: The percentiles of a body's cells a model's value is given at: the 10th, the median and the
#: 90th.
PROPERTY_PERCENTILES = (10.0, 50.0, 90.0)


def _rounded(value, digits: int = 1) -> float | None:
    try:
        number = float(value)
    except TypeError, ValueError:
        return None
    return round(number, digits) if math.isfinite(number) else None


def dip_class(dip_deg: float) -> str:
    """The word :data:`DIP_CLASSES` gives a plane dipping ``dip_deg`` degrees."""

    return next((name for top, name in DIP_CLASSES if dip_deg < top), DIP_CLASSES[-1][1])


def shape_of(spans) -> tuple[str, bool]:
    """A body's shape from its spans along its principal axes, longest first, and whether it is
    equant (no span 1.5 times the next): ``tabular``, ``pipe-like``, ``lenticular`` or
    ``irregular`` (:data:`SHEET`, :data:`ELONGATED`)."""

    long, middle, short = (float(value) for value in spans)
    elongation, flatness = long / middle, middle / short
    equant = elongation < ELONGATED and flatness < ELONGATED
    if flatness >= SHEET:
        return "tabular", False
    if elongation >= SHEET:
        return "pipe-like", False
    if flatness >= ELONGATED:
        return "lenticular", False
    return "irregular", equant


def piece_count(points, cell: float) -> int:
    """How many face-connected pieces the cubic cells of side ``cell`` centred at ``points``
    make, as the inventory separates its bodies (``target_geometry.label_regions``)."""

    centres = np.asarray(points, dtype=float).reshape(-1, 3)
    if not len(centres):
        return 0
    index = np.rint((centres - centres.min(axis=0)) / float(cell)).astype(np.int64)
    nx, ny, nz = (int(size) for size in index.max(axis=0) + 1)
    grid = np.full((nz, ny, nx), np.nan)
    grid[index[:, 2], index[:, 1], index[:, 0]] = 1.0
    return int(tg.label_regions(grid, 1.0)[1])


def _span_along(points: np.ndarray, direction, cell: float) -> float:
    unit = np.asarray(direction, dtype=float)
    return float(tg.cell_spans([np.ptp(points @ unit)], unit, cell)[0])


def of_cells(points, cell: float, *, open_fraction: float | None = None) -> dict[str, Any]:
    """The geometry of a body of cubic cells of side ``cell`` centred at ``points`` (easting,
    northing, elevation), a share ``open_fraction`` of whose columns end on ground its model does
    not interpret (``body_inventory.open_base_fraction``; none where it is not known, read as
    closed): its centroid, principal spans, shape, plane, extents along strike and down dip, true
    thickness, plunge and trend and pieces, lengths to the decimetre and angles to a tenth of a
    degree. A quantity a body's shape does not support is ``None`` (:func:`shape_of`), and
    ``plane`` says whether its plane is ``defined``, ``weakly defined`` or why it has none
    (``not flattened``, ``open at depth``, ``too few cells``), ``shortest_to_middle`` being its
    shortest span over its intermediate."""

    from mining_pipeline.core.interpretation.body_inventory import plane_of, plane_stands

    centres = np.asarray(points, dtype=float).reshape(-1, 3)
    if not len(centres):
        raise ValueError("a body's characteristics need at least one cell")
    cell = float(cell)
    axes, extents, centroid = tg.principal_frame(centres)
    spans = tg.cell_spans(extents, axes, cell)
    record: dict[str, Any] = {
        "cells": len(centres),
        "cell_m": cell,
        "centroid_m": [_rounded(value) for value in centroid],
        "axes_m": [_rounded(value) for value in spans],
        "shortest_to_middle": _rounded(spans[2] / spans[1], 2) if spans[1] > 0 else None,
        "shape": None,
        "equant": False,
        "plane": "too few cells",
        "strike_deg": None,
        "dip_deg": None,
        "dip_direction_deg": None,
        "dip_class": None,
        "strike_length_m": None,
        "down_dip_extent_m": None,
        "true_thickness_m": None,
        "plunge_deg": None,
        "trend_deg": None,
        "pieces": piece_count(centres, cell),
        "open_base_share": _rounded(open_fraction, 3),
    }
    if len(centres) < MIN_BODY_CELLS:
        return record
    record["shape"], record["equant"] = shape_of(spans)
    orientation = tg.orientation_of(axes, extents, cell=cell)
    if orientation.width_to_thickness < ELONGATED:
        record["plane"] = "not flattened"
    elif not plane_stands(orientation, 0.0 if open_fraction is None else open_fraction):
        record["plane"] = "open at depth"
    else:
        record["plane"] = (
            "defined" if orientation.shape_class.startswith("tabular") else "weakly defined"
        )
    if record["plane"] in ("defined", "weakly defined"):
        found = plane_of(orientation, centres, cell)
        strike, dip, towards = found["strike_deg"], found["dip_deg"], found["dip_azimuth_deg"]
        record.update(
            strike_deg=_rounded(strike),
            dip_deg=_rounded(dip),
            dip_direction_deg=_rounded(towards),
            dip_class=dip_class(dip),
            true_thickness_m=_rounded(found["true_thickness_m"]),
        )
        # A level plane has no strike to measure along and no direction down it; a vertical
        # one goes straight down whichever side is taken as its dip direction.
        if strike is not None:
            along = np.radians(strike)
            down = np.radians(strike + 90.0 if towards is None else towards)
            steep = np.radians(dip)
            record.update(
                strike_length_m=_rounded(
                    _span_along(centres, (math.sin(along), math.cos(along), 0.0), cell)
                ),
                down_dip_extent_m=_rounded(
                    _span_along(
                        centres,
                        (
                            math.cos(steep) * math.sin(down),
                            math.cos(steep) * math.cos(down),
                            -math.sin(steep),
                        ),
                        cell,
                    )
                ),
            )
    if spans[0] / spans[1] >= ELONGATED:
        record["plunge_deg"] = _rounded(orientation.long_axis_plunge_deg)
        record["trend_deg"] = _rounded(orientation.long_axis_azimuth_deg)
    return record


def property_summary(
    values, *, quantity: str, unit: str, model: str, run: str
) -> dict[str, Any] | None:
    """What a model reads in a body's cells (``values``, one per cell, NaN where the model does
    not interpret the cell): the median and the 10th and 90th percentiles of the cells it reads,
    each cell's own value as inverted, how many cells it reads and their share; ``None`` where
    it reads none. ``model`` and ``run`` name the model and the run it is of."""

    found = np.asarray(values, dtype=float).reshape(-1)
    read = found[np.isfinite(found)]
    if not len(read):
        return None
    low, middle, high = (float(value) for value in np.percentile(read, PROPERTY_PERCENTILES))
    return {
        "quantity": quantity,
        "unit": unit,
        "model": model,
        "run": run,
        "cells": len(read),
        "share": round(len(read) / len(found), 3),
        "p10": _significant(low),
        "median": _significant(middle),
        "p90": _significant(high),
    }


def _significant(value: float, digits: int = 4) -> float:
    """``value`` to ``digits`` significant figures: a susceptibility of 0.0123 SI keeps its
    figures where a resistivity of 3,416 ohm m needs no decimals."""

    if value == 0 or not math.isfinite(value):
        return value
    return round(value, digits - 1 - int(math.floor(math.log10(abs(value)))))


#: What each variant of an inventory body keeps for the view, by the name a shell piece's levels
#: give it and the inventory's: how the body moves when its level or its depth of investigation
#: changes.
VARIANT_FIELDS = (
    ("depth_to_top_m", "depth_to_top_m"),
    ("depth_to_base_m", "depth_to_bottom_m"),
    ("volume_m3", "volume_m3"),
)


def of_inventory_body(body, judged: str | None) -> dict[str, Any]:
    """The characteristics of one of the body inventory's 3-D bodies (an
    ``body_inventory.InventoryBody`` of a model judged by the depth-of-investigation measure
    ``judged``): its geometry (:func:`of_cells`, with the share of its columns open at depth the
    inventory measured), the share of its cells inside the depth of investigation its model is
    judged by (``inside_doi_share``, by ``doi_basis``) and inside each other one it records,
    the spread of its plane over the variants with one (``plane_spread_deg``: P50 and P90), each
    depth-of-investigation variant's and each cutoff's that tests something (one coinciding with
    the body's level draws it again) depths and volume, the share of the body's cells it keeps
    and its intersection over their union (``jaccard``, ``body_stability``), where the inventory
    drew variants, its ensemble members (how many there are and draw it, and the median share of
    its cells they keep) and whether it is separable at its level (``target_geometry``'s threshold
    extent)."""

    attitude = body.attitude or {}
    found = of_cells(body.points, body.cell, open_fraction=attitude.get("base_open_fraction"))
    record = body.record or {}
    dois = {
        key.removeprefix("doi_constrained_fraction_"): _rounded(value, 3)
        for key, value in record.items()
        if key.startswith("doi_constrained_fraction_") and _rounded(value, 3) is not None
    }
    spread = [_rounded(attitude.get(f"plane_spread_deg_p{q}")) for q in (50, 90)]
    variants = [
        {
            "family": item["family"],
            "name": item["name"],
            "level": _significant(float(item["level"])),
            "present": bool(item.get("present")),
            "kept_share": _rounded(item.get("base_cells_kept_share"), 3),
            "jaccard": _rounded(item.get("jaccard"), 3),
            **{
                shown: _rounded(item.get(name))
                for shown, name in VARIANT_FIELDS
                if item.get("present")
            },
        }
        # A cutoff whose level coincides with the body's own draws the body again and tests
        # nothing (``body_stability.tested_variants``), so the view does not show it as one.
        for item in body.variants or ()
        if item.get("family") in ("cutoff", "doi") and not item.get("coincides_with")
    ]
    members = [item for item in body.variants or () if item.get("family") == "member"]
    present = [item for item in members if item.get("present")]
    found.update(
        inside_doi_share=dois.get(judged) if judged else None,
        doi_basis=judged,
        other_doi_shares={basis: share for basis, share in dois.items() if basis != judged},
        plane_spread_deg=(spread if found["plane"] == "defined" and None not in spread else None),
        variants=variants,
        members=(
            {
                "count": len(members),
                "present": len(present),
                "kept_share": _rounded(
                    float(np.median([item["base_cells_kept_share"] for item in present])), 3
                )
                if present
                else None,
            }
            if members
            else None
        ),
        threshold_volume_ratio=_rounded(record.get("threshold_volume_ratio"), 2),
        threshold_extent_status=record.get("threshold_extent_status"),
    )
    return found
