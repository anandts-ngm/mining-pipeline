"""How a body of the inventory holds over its variants (:mod:`body_inventory`).

The same body in a variant is the region holding the base body's peak cell, or failing that the
region overlapping most of it (:func:`matched_region`), and each variant records how that region
compares with the body (:func:`compared_region`, :func:`topology`, :func:`attitude_change`). Over the
variants that test something (:func:`tested_variants`), a body's persistence is the share it is
present in (:func:`persistence`), its stability how far its geometry holds
(:func:`stability`), and each geometric quantity is given as its base value with the lowest and
highest over the variants (:func:`quantity_ranges`). None of them is a threshold: they describe how the
geometry moves and decide nothing.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

import numpy as np

from mining_pipeline.core.interpretation.target_geometry import ELONGATED

if TYPE_CHECKING:
    from mining_pipeline.core.interpretation.body_inventory import InventoryBody

__all__ = [
    "PRESENCE_BASIS",
    "STABILITY_BASIS",
    "attitude_change",
    "axial_change",
    "compared_region",
    "marked_absent",
    "matched_region",
    "persistence",
    "plane_spread",
    "quantity_change",
    "quantity_ranges",
    "stability",
    "tested_variants",
    "topology",
]

#: Why a body counts as present in a variant, recorded with every model's variants.
PRESENCE_BASIS = (
    "a body is present in a variant where the variant's region holds its peak cell or, failing "
    "that, shares at least one cell with it; base_cells_kept_share is the share of the base "
    "body's cells that region holds, so a body can be present with little of it left. "
    "Persistence counts detections over the variants that test something; a cutoff whose level "
    "coincides with the base level or another cutoff's (coincides_with) is not counted. The "
    "geometry's stability is given apart (stability: kept share, intersection over union, size "
    "ratio, centroid shift, turn of the long axis and plane, splits and merges)"
)


#: What the stability summary of a body is, recorded with it.
STABILITY_BASIS = (
    "over the variants that test something (a cutoff coinciding with the base level or another "
    "cutoff's tests nothing and is left out), an absent variant keeping none of the body: the "
    "smallest share of the body's cells a variant's region keeps; the smallest and median "
    "intersection over union of the body's cells and the region's (Jaccard); the smallest and "
    "largest ratio of the region's size to the body's (volume for a 3-D body, section area for "
    "a 2.5-D zone); the farthest the region's centroid lies from the body's; the most its long "
    "axis turned and its plunge changed where both are elongated (longest span at least 1.5 "
    "times the next), and its dip and strike where both keep a plane; how many variants split "
    "the body's cells between regions or merged it with other bodies, and which. No threshold "
    "is applied to any of them: they describe how the geometry moves and decide nothing"
)


def matched_region(labels: np.ndarray, peak: tuple[int, ...], base_mask: np.ndarray) -> int:
    """The variant region that is the same body: the one at its peak, else the largest overlap.
    One shared cell is enough, so :func:`compared_region` says how much of the body the
    region holds."""

    at_peak = int(labels[peak])
    if at_peak:
        return at_peak
    shared = labels[base_mask]
    shared = shared[shared > 0]
    if not shared.size:
        return 0
    return int(np.argmax(np.bincount(shared)))


def compared_region(
    labels: np.ndarray,
    sizes: np.ndarray,
    region: int,
    mask: np.ndarray,
    min_cells: int,
    centroid,
) -> dict[str, Any]:
    """How the variant region numbered ``region`` (of ``labels``, whose regions hold ``sizes``
    cells) compares with the base body ``mask``: the share of the body's cells it keeps, their
    intersection over their union, the ratio of its size to the body's, how far its centroid
    lies from the body's (``centroid`` gives a mask's) and into how many regions at least
    ``min_cells`` in size, the least a body is drawn of, the body's cells fall."""

    within = labels == region
    shared = int(np.count_nonzero(within & mask))
    base = int(np.count_nonzero(mask))
    size = int(sizes[region])
    held = np.unique(labels[mask])
    held = held[held > 0]
    return {
        "base_cells_kept_share": shared / base,
        "jaccard": shared / (base + size - shared),
        "size_ratio": size / base,
        "centroid_shift_m": float(np.linalg.norm(centroid(within) - centroid(mask))),
        "split_into": int(np.count_nonzero(sizes[held] >= min_cells)),
    }


def marked_absent(entry: Mapping[str, Any]) -> dict[str, Any]:
    return {**entry, "present": False, "base_cells_kept_share": 0.0, "jaccard": 0.0}


def topology(compared: Mapping[str, Any], merged_with: Sequence[str]) -> dict[str, Any]:
    """Whether the body stayed one region of its own in a variant, split between regions of a
    drawable size, merged into the region of other bodies (``merged_with``: their ids), or both."""

    split = compared["split_into"] > 1
    merged = bool(merged_with)
    return {
        "merged_with": list(merged_with),
        "topology": "split and merged"
        if split and merged
        else "split"
        if split
        else "merged"
        if merged
        else "separate",
    }


def _axis(trend: Any, plunge: Any) -> np.ndarray | None:
    if not isinstance(plunge, int | float) or not math.isfinite(float(plunge)):
        return None
    dip = math.radians(float(plunge))
    if not isinstance(trend, int | float) or not math.isfinite(float(trend)):
        return np.array((0.0, 0.0, -1.0))
    bearing = math.radians(float(trend))
    return np.array(
        (math.sin(bearing) * math.cos(dip), math.cos(bearing) * math.cos(dip), -math.sin(dip))
    )


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float | np.floating):
        return None
    return float(value) if math.isfinite(float(value)) else None


def attitude_change(base: Mapping[str, Any], variant: Mapping[str, Any]) -> dict[str, float | None]:
    """How a 3-D body's attitude moved in a variant (both ``_attitude`` records): the angle
    between their long axes and the change in plunge where both are elongated, and the change
    in dip and in strike (as a line, so 10 and 190 degrees are the same) where both keep a
    plane. Each is ``None`` where it is not defined for both."""

    found: dict[str, float | None] = dict.fromkeys(
        ("long_axis_turn_deg", "plunge_change_deg", "dip_change_deg", "strike_change_deg")
    )
    elongated = all(
        (_finite(item.get("length_to_width")) or 0.0) >= ELONGATED for item in (base, variant)
    )
    first = _axis(base.get("long_axis_azimuth_deg"), base.get("long_axis_plunge_deg"))
    second = _axis(variant.get("long_axis_azimuth_deg"), variant.get("long_axis_plunge_deg"))
    if elongated and first is not None and second is not None:
        cosine = float(np.clip(abs(first @ second), 0.0, 1.0))
        found["long_axis_turn_deg"] = math.degrees(math.acos(cosine))
        found["plunge_change_deg"] = abs(
            float(variant["long_axis_plunge_deg"]) - float(base["long_axis_plunge_deg"])
        )
    found["dip_change_deg"] = quantity_change(base.get("dip_deg"), variant.get("dip_deg"))
    turn = axial_change(base.get("strike_deg"), variant.get("strike_deg"))
    if found["dip_change_deg"] is not None and turn is not None:
        found["strike_change_deg"] = turn
    else:
        found["dip_change_deg"] = None
    return found


def quantity_change(before: Any, after: Any) -> float | None:
    """How far a quantity moved, ``None`` where either value is missing."""

    first, second = _finite(before), _finite(after)
    return abs(second - first) if first is not None and second is not None else None


def axial_change(before: Any, after: Any) -> float | None:
    """How far a bearing taken as a line turned, 0 to 90 degrees (10 and 190 degrees are the
    same line, and 170 lies 20 from 10), ``None`` where either bearing is missing."""

    turn = quantity_change(before, after)
    return None if turn is None else min(turn % 180.0, 180.0 - turn % 180.0)


def tested_variants(variants: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The variants that test something: every one but a cutoff whose level coincides with the
    base level or with another cutoff's (``coincides_with``), which draws nothing new."""

    return [item for item in variants if not item.get("coincides_with")]


def persistence(body: InventoryBody) -> float | None:
    """The share of the variants that test something (:func:`tested_variants`) a body is
    present in, a share of detections that says nothing of how much of it is kept
    (:func:`stability`); ``None`` where no variant tests anything."""

    tested = tested_variants(body.variants)
    if not tested:
        return None
    return sum(1 for variant in tested if variant.get("present")) / len(tested)


def stability(body: InventoryBody) -> dict[str, Any]:
    """How a body's geometry holds over the variants that test something
    (:data:`STABILITY_BASIS`): the least of each overlap and the most of each move, ``None``
    where no variant gives one. An absent variant keeps none of the body."""

    tested = tested_variants(body.variants)
    present = [item for item in tested if item.get("present")]

    def values(name: str, items) -> list[float]:
        return [value for item in items if (value := _finite(item.get(name))) is not None]

    kept = values("base_cells_kept_share", tested)
    jaccard = values("jaccard", tested)
    ratio = values("size_ratio", present)

    def most(name: str) -> float | None:
        found = values(name, present)
        return max(found) if found else None

    return {
        "variants_tested": len(tested),
        "variants_coinciding": len(body.variants) - len(tested),
        "kept_share_min": min(kept) if kept else None,
        "jaccard_min": min(jaccard) if jaccard else None,
        "jaccard_median": float(np.median(jaccard)) if jaccard else None,
        "size_ratio_low": min(ratio) if ratio else None,
        "size_ratio_high": max(ratio) if ratio else None,
        "centroid_shift_max_m": most("centroid_shift_m"),
        "long_axis_turn_max_deg": most("long_axis_turn_deg"),
        "plunge_change_max_deg": most("plunge_change_deg"),
        "dip_change_max_deg": most("dip_change_deg"),
        "strike_change_max_deg": most("strike_change_deg"),
        "variants_split": sum(1 for item in present if item.get("split_into", 0) > 1),
        "variants_merged": sum(1 for item in present if item.get("merged_with")),
        "merged_with": sorted({other for item in present for other in item.get("merged_with", ())}),
    }


def quantity_ranges(base: Mapping[str, Any], variants: Sequence[Mapping[str, Any]], names) -> dict:
    """Base, low and high of each quantity over ``variants`` (those that test something) the
    body is present in."""

    found: dict[str, dict[str, Any]] = {}
    present = [item for item in variants if item.get("present")]
    for name in names:
        values = [
            (item["family"], float(item[name]))
            for item in present
            if isinstance(item.get(name), int | float) and math.isfinite(float(item[name]))
        ]
        base_value = base.get(name)
        base_value = (
            float(base_value)
            if isinstance(base_value, int | float) and math.isfinite(float(base_value))
            else None
        )
        if base_value is not None:
            values.append(("base", base_value))
        if not values:
            found[name] = {"base": None, "low": None, "high": None, "families": {}}
            continue
        families: dict[str, list[float]] = {}
        for family, value in values:
            families.setdefault(family, []).append(value)
        found[name] = {
            "base": base_value,
            "low": min(value for _family, value in values),
            "high": max(value for _family, value in values),
            "families": {
                family: [min(items), max(items)]
                for family, items in families.items()
                if family != "base"
            },
        }
    return found


def plane_spread(base_normal, variants: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    normals = [
        np.asarray(item["normal"], dtype=float)
        for item in variants
        if item.get("present") and item.get("normal") is not None
    ]
    if base_normal is None or not normals:
        return {
            "plane_spread_deg_p50": None,
            "plane_spread_deg_p90": None,
            "planar_variants": len(normals),
        }
    angles = np.degrees(
        np.arccos(np.clip(np.abs(np.asarray(normals) @ np.asarray(base_normal)), 0.0, 1.0))
    )
    return {
        "plane_spread_deg_p50": float(np.percentile(angles, 50)),
        "plane_spread_deg_p90": float(np.percentile(angles, 90)),
        "planar_variants": len(normals),
    }
