"""The inputs of the deposit-hypotheses evidence, put in the common form ``deposit_evidence`` reads.

Each finished run is read as it lies, and nothing is recalculated beyond what puts it in that
form:

* a 3-D magnetic or chargeability model is painted on the body inventory's 25 m lattice
  (:func:`~mining_pipeline.core.interpretation.body_inventory.volume_inventory`), so every cell
  counts the same ground whatever the octree cell it came from, and keeps the inventory's mask of
  interpretable ground and the size of the octree cell each was painted from; its bodies become
  targets of their own;
* a joint 3-D IP model's chargeability fits add the model's resistivity and the cells its
  resistivity DOI admits, by which chargeable ground is split; the model's resistivity is also a
  layer of its own (:func:`resistivity_cells`), painted wherever the model holds one and read
  with the levels of the conductor (and, where its run drew them, resistor) shells written
  beside it;
* a 2.5-D line keeps its own cells inside its own DOI that its readings determine (not past its
  end electrodes or held at an inversion bound, ``section_cells.set_aside``), judged by its own
  chargeable threshold;
* every model names the readings it was fitted to (``Cells.readings``: each IP line's source
  file by its hash, :func:`line_readings`; a magnetic scope's survey files,
  :func:`magnetic_readings`), by which ``evidence_ownership.one_per_place`` knows two models
  stand for the same readings;
* surface samples are judged against their population's fence (:func:`judged_samples`), each
  result carrying its element's reliability (a pXRF element's from its laboratory gate), a pXRF
  result of a sample a laboratory population also reports is left out for the laboratory's
  (:func:`prefer_laboratory`), and the levels each population is judged at are kept with why an
  element is judged nowhere (:func:`judged_levels`);
* a mineral-systems run's system rasters are read with the run's own minimum groups
  (:func:`system_rasters`);
* the declared maps' unit codes are classed by the licence's rock-unit table (:class:`RockUnits`).
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
from pydantic import Field, field_validator

from mining_pipeline.core.geochemistry.geochem import ABOVE_MAXIMUM, fence_status
from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import Contract
from mining_pipeline.core.interpretation.deposit_models import LEVELS
from mining_pipeline.core.interpretation.evidence_inputs import (
    BODY,
    NOT_OBSERVED,
    Cells,
    Geology,
    SystemRaster,
    Target,
    standard_setting,
)
from mining_pipeline.core.interpretation.inventory_volumes import SUPPORT_OF_RECORD, BodySupport

__all__ = [
    "SELECTED_BY",
    "RockUnit",
    "RockUnits",
    "body_target",
    "ip_volume_cells",
    "judged_levels",
    "judged_rocks",
    "judged_samples",
    "lattice_cells",
    "line_readings",
    "line_set_aside",
    "magnetic_readings",
    "prefer_laboratory",
    "resistivity_cells",
    "resistivity_layer",
    "resistivity_keep",
    "rock_units",
    "section_cells",
    "section_support",
    "shell_levels",
    "system_rasters",
    "unjudged",
]


def lattice_cells(
    model, result, source: str, *, readings: Sequence[str] = ()
) -> tuple[np.ndarray, Cells]:
    """The painted lattice cells of one inventory model as :class:`Cells` of its own quantity,
    with the model cell each lattice cell was painted from. Its cells are supported where the
    inventory's interpretable mask keeps them, which leaves out the cells a fit held at a bound,
    and, under a body support other than the method of record, where the lattice cell itself
    lies on the support (``ModelBodies.on_support``). Each carries the lattice's cell and the
    size of the model cell it was painted from (the edge of a cube of its volume), and the model
    the ``readings`` it was fitted to."""

    if result.lattice is None or result.owner is None or result.keep is None:
        raise ValueError(f"{source}: the inventory painted no lattice")
    painted = result.owner >= 0
    own = result.owner[painted]
    points = result.lattice.centres(painted)
    ground = model.centres[:, 2] + np.asarray(model.depth, dtype=float)
    inverted = np.cbrt(np.prod(np.asarray(model.widths, dtype=float), axis=1))
    supported = np.asarray(result.keep, dtype=bool)[own]
    if result.on_support is not None:
        supported = supported & result.on_support[painted]
    cells = Cells(
        source=source,
        method=model.method,
        x=points[:, 0],
        y=points[:, 1],
        depth=ground[own] - points[:, 2],
        value=np.asarray(model.arrays[model.field], dtype=float)[own],
        supported=supported,
        z=points[:, 2],
        cell_m=float(result.lattice.cell),
        model_cell_m=inverted[own],
        readings=tuple(readings),
    )
    return own, cells


def line_readings(lines: Sequence[Mapping[str, Any]]) -> tuple[str, ...]:
    """The readings of IP lines as a model names them: each line's source file by its hash where
    its run recorded one (``source_sha256``), so a joint 3-D model and the 2.5-D section of one
    of its lines are known to share it, else by its line id."""

    return tuple(
        f"sha256:{line['source_sha256']}"
        if line.get("source_sha256")
        else f"line:{line.get('line_id')}"
        for line in lines
    )


def magnetic_readings(manifest: Mapping[str, Any], scope: str) -> tuple[str, ...]:
    """The survey files a magnetic scope was inverted from, by their hashes, as its run's campaign
    manifest records them: the walked files a ground scope (``block_GROUND_*``) interprets
    (``RETAINED_FOR_GROUND_INTERPRETATION``), the flown files any other scope interprets
    (``RETAINED_FOR_INTERPRETATION``). Two scopes over overlapping ground that name a common
    file invert the same survey's readings there; a flown and a walked scope never do."""

    ground = scope.removeprefix("block_").startswith("GROUND_")
    wanted = "RETAINED_FOR_GROUND_INTERPRETATION" if ground else "RETAINED_FOR_INTERPRETATION"
    return tuple(
        sorted(
            f"sha256:{row['sha256']}"
            for row in manifest.get("sources") or ()
            if row.get("processing_disposition") == wanted and row.get("sha256")
        )
    )


def shell_levels(scope: Path) -> dict[str, float]:
    """The 90th-percentile levels of the conductor and resistor shells a joint 3-D run wrote
    beside its model, read from each body set's record by the quantity it was contoured on:
    ``conductor_ms_m`` (conductivity in mS/m) and ``resistor_ohm_m`` (resistivity in ohm m).
    A run written before resistor shells were drawn has no resistor level."""

    found: dict[str, float] = {}
    for path in sorted(Path(scope).glob("*_Inversion_Bodies_v01.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        for body in record.get("bodies") or ():
            if body.get("level_kind", "percentile") != "percentile":
                continue
            if body.get("percentile") is None or float(body["percentile"]) != 90.0:
                continue
            quantity = body.get("quantity")
            if quantity == "conductivity":
                found["conductor_ms_m"] = float(body["level"])
            elif quantity == "resistivity":
                found["resistor_ohm_m"] = float(body["level"])
    return found


def resistivity_keep(
    model,
    metadata: Mapping[str, Any],
    *,
    sensitivity_floor: bool | None = None,
    support: BodySupport = SUPPORT_OF_RECORD,
) -> np.ndarray:
    """The model cells a joint 3-D run's resistivity is interpreted in: a finite resistivity not
    held at a bound, inside the run's judged resistivity DOI, its core and its depth core, and,
    with ``sensitivity_floor``, where the DC fit's own sensitivity (``sensitivity_dc``) reaches
    the floor the inventory reads every model above (``inventory_volumes.sensitivity_admits``).
    ``metadata`` is the model's own record: the resistivity is the model's, one for all its
    chargeability fits, and so are its DOI and its sensitivity.

    ``sensitivity_floor`` is the deposit specifications' ``resistivity_sensitivity_floor``
    (fix 5's condition), the processing standard's value where it is not given
    (``evidence_inputs.standard_setting``), so a reader that names no specification, as the 3-D
    view's body characteristics do, reads as a deposit run under the standard does. ``support``
    is the body support the model's lattice is painted under (``inventory_volumes.depth_support``),
    whose lattice cells then judge their own place on the depth core (:func:`lattice_cells`)."""

    if sensitivity_floor is None:
        sensitivity_floor = bool(standard_setting("resistivity_sensitivity_floor"))

    from mining_pipeline.core.interpretation.inventory_volumes import (
        depth_support,
        sensitivity_admits,
    )
    from mining_pipeline.core.ip.model_support import recorded_doi_threshold

    arrays = model.arrays
    rho = np.asarray(arrays.get("resistivity_ohm_m", np.full(len(model.centres), np.nan)), float)
    keep = np.isfinite(rho) & (rho > 0)
    bases = (metadata.get("depth_of_investigation") or {}).get("basis") or {}
    judged = "doi_dc_index" if bases.get("dc") != "sensitivity" else "sensitivity_doi_dc_index"
    field = judged if judged in arrays else "sensitivity_doi_dc_index"
    threshold = recorded_doi_threshold(metadata)
    if field not in arrays or threshold is None:
        return np.zeros(len(rho), dtype=bool)
    index = np.asarray(arrays[field], dtype=float)
    keep &= np.isfinite(index) & (index >= 0) & (index <= threshold)
    keep &= depth_support(model, support)
    if model.in_core is not None:
        keep &= np.isfinite(model.in_core) & (model.in_core == 1)
    if "resistivity_at_bound" in arrays:
        keep &= np.asarray(arrays["resistivity_at_bound"], dtype=float) != 1
    if sensitivity_floor and (sensitivity := arrays.get("sensitivity_dc")) is not None:
        keep &= sensitivity_admits(model, sensitivity, np.isfinite(rho) & (rho > 0))
    return keep


def ip_volume_cells(
    model,
    result,
    metadata: Mapping[str, Any],
    source: str,
    *,
    record: Mapping[str, Any] | None = None,
    sensitivity_floor: bool | None = None,
    support: BodySupport = SUPPORT_OF_RECORD,
) -> Cells:
    """A joint 3-D model's lattice cells of one chargeability fit with chargeability and
    resistivity, the fit's chargeable threshold, and the resistivity dividing conductive from
    resistive chargeable ground: the split the run recorded with its chargeable classes
    (``chargeable_classes``, the median resistivity of its resolved core, by which it drew its
    class shells), else the median resistivity of the cells its resistivity DOI admits.
    ``metadata`` is the record of the fit (``ip.contracts.chargeability_views``) and ``record``
    the model's own, whose resistivity DOI admits the resistivity (``metadata`` where omitted, a
    model of one fit), with the DC fit's sensitivity floor where ``sensitivity_floor``
    (:func:`resistivity_keep`). The cells name as their readings the lines whose chargeability
    the fit inverted. The model's resistivity is read as evidence by :func:`resistivity_cells`.
    ``support`` is the body support ``result`` was painted under."""

    lines = [
        line
        for line in metadata.get("lines") or ()
        if line.get("chargeability_inverted") is not False
    ]
    own, cells = lattice_cells(model, result, source, readings=line_readings(lines))
    rho = np.asarray(
        model.arrays.get("resistivity_ohm_m", np.full(len(model.centres), np.nan)), float
    )[own]
    dc = resistivity_keep(
        model,
        metadata if record is None else record,
        sensitivity_floor=sensitivity_floor,
        support=support,
    )[own]
    if result.on_support is not None:
        dc = dc & result.on_support[result.owner >= 0]
    usable = dc & np.isfinite(rho) & (rho > 0)
    threshold = metadata.get("chargeable_threshold_mv_v")
    recorded = (metadata.get("chargeable_classes") or {}).get("resistivity_split_ohm_m")
    split = (
        float(recorded)
        if recorded is not None
        else float(np.median(rho[usable]))
        if usable.any()
        else None
    )
    return replace(
        cells,
        method="ip_3d",
        resistivity=rho,
        dc_supported=dc,
        chargeable_mv_v=float(threshold) if threshold is not None else None,
        resistivity_split_ohm_m=split,
    )


def resistivity_layer(
    model,
    metadata: Mapping[str, Any],
    *,
    sensitivity_floor: bool | None = None,
    support: BodySupport = SUPPORT_OF_RECORD,
):
    """A joint 3-D model's resistivity as a model of its own, painted as the body inventory
    paints a model, with the model cells it is interpreted in: ``model`` (any of the model's
    chargeability fits, ``inventory_volumes.ip_volume_models``; they share the one resistivity) on
    the field ``resistivity_ohm_m``, painted over every cell the model holds a resistivity in,
    whichever fit's ground it lies in (``body_inventory.painted``), and :func:`resistivity_keep`
    on ``metadata``, the model's own record, never a fit's, with the DC fit's sensitivity floor
    where ``sensitivity_floor``. The deposit evidence (:func:`resistivity_cells`) and the 3-D
    view's body characteristics (``products.scene_characteristics``) both read the resistivity
    so, under the body support ``support``. ``None`` where the model holds no resistivity."""

    from mining_pipeline.core.interpretation.body_inventory import painted

    field = "resistivity_ohm_m"
    rho = np.asarray(model.arrays.get(field, np.full(len(model.centres), np.nan)), float)
    if not (np.isfinite(rho) & (rho > 0)).any():
        return None
    layer = replace(model, field=field, quantity="resistivity", unit="ohm m")
    return (
        layer,
        painted(layer, support=support),
        resistivity_keep(model, metadata, sensitivity_floor=sensitivity_floor, support=support),
    )


def resistivity_cells(
    model,
    metadata: Mapping[str, Any],
    shells: Mapping[str, float],
    source: str,
    *,
    sensitivity_floor: bool | None = None,
    support: BodySupport = SUPPORT_OF_RECORD,
) -> Cells | None:
    """A joint 3-D model's resistivity as a layer of evidence of its own, one per model.

    The model holds one resistivity, fitted to every line's DC readings, those whose
    chargeability it also inverted and the resistivity-only lines alike; its chargeability fits
    each hold their own ground. The resistivity is therefore read as a layer of its own
    (:func:`resistivity_layer`), painted over every cell the model holds a resistivity in and
    interpreted where its own DC fit sees the ground (above its sensitivity floor where
    ``sensitivity_floor``), and read with the levels of the conductor and resistor shells its
    run drew (:func:`shell_levels`). It names every line as its readings. Which fit is read
    first or how many there are changes nothing here. ``None`` where the model holds no
    resistivity. ``support`` is the body support the layer is painted under."""

    found = resistivity_layer(model, metadata, sensitivity_floor=sensitivity_floor, support=support)
    if found is None:
        return None
    layer, painting, keep = found
    own, cells = lattice_cells(
        layer, painting, source, readings=line_readings(metadata.get("lines") or ())
    )
    supported = keep[own]
    if painting.on_support is not None:
        supported = supported & painting.on_support[painting.owner >= 0]
    return replace(
        cells,
        method="resistivity_3d",
        supported=supported,
        conductor_ms_m=shells.get("conductor_ms_m"),
        resistor_ohm_m=shells.get("resistor_ohm_m"),
    )


def line_set_aside(line):
    """The cells of a 2.5-D line (``ip.package.PackageLine``) the rules every reader of section
    cells applies set aside (``section_cells.set_aside``): past the end electrodes of the
    readings, or held at a bound its fits recorded."""

    from mining_pipeline.core.interpretation.section_cells import set_aside

    return set_aside(line.cells, (line.electrode_from, line.electrode_to), line.bounds)


def section_support(line, quantity: str) -> np.ndarray:
    """The cells of a 2.5-D line its readings determine for ``quantity`` (``ip`` or ``dc``):
    inside the run's own DOI for it (``PackageLine.admitted``) and not set aside
    (:func:`line_set_aside`)."""

    return np.asarray(line.admitted(quantity), dtype=bool) & ~line_set_aside(line).cells


def section_cells(line, source: str) -> Cells:
    """A 2.5-D line's cells its readings determine inside its own chargeability DOI
    (:func:`section_support`), judged by its own chargeable threshold, with the area-weighted
    median resistivity of its cells inside its resistivity DOI as its conductive-resistive split
    (``section_products.resistivity_split``, the population the run's class section reads).
    Each cell stands for its area in the line's plane (``cell_m`` square) and names the line's
    source file as its readings (:func:`line_readings`). A line draws no shells, so it says
    nothing of the resistivity evidence."""

    from mining_pipeline.core.ip.section_products import resistivity_split

    frame = line.cells
    split = resistivity_split(
        [(line.line_id, frame)],
        SimpleNamespace(doi_threshold=line.doi_threshold, resistivity_split_ohm_m=None),
    )["resistivity_split_ohm_m"]
    for column, what in (("depth_m", "depth below ground"), ("elevation_m", "elevation")):
        if column not in frame:
            raise ValueError(f"{source}: the section records no {what} of its cells")
    edge = frame["cell_m"].to_numpy(float)
    return Cells(
        source=source,
        method="ip_2d",
        x=frame["easting"].to_numpy(float),
        y=frame["northing"].to_numpy(float),
        depth=frame["depth_m"].to_numpy(float),
        value=frame["chargeability_mv_v"].to_numpy(float),
        supported=section_support(line, "ip"),
        resistivity=frame["resistivity_ohm_m"].to_numpy(float),
        dc_supported=section_support(line, "dc"),
        chargeable_mv_v=float(line.chargeable_mv_v)
        if math.isfinite(float(line.chargeable_mv_v))
        else None,
        resistivity_split_ohm_m=float(split) if split is not None else None,
        z=frame["elevation_m"].to_numpy(float),
        cell_m=edge,
        model_cell_m=edge,
        readings=line_readings([{**line.metadata, "line_id": line.line_id}]),
    )


#: The kind of evidence an inventory body of each method was drawn for, and the levels drawing it
#: implies. The inventory cuts a magnetic body at the 90th percentile of its model's interpretable
#: cells, so it is high ground through and through and its magnetic level is ``direct``. It cuts a
#: chargeable body at its run's chargeable threshold, the higher of its chargeability
#: definition's floor and the 90th percentile by volume inside the IP DOI, so its cells are
#: chargeable, and whether they are conductive or resistive is not part of its selection.
SELECTED_BY: dict[str, tuple[str, tuple[str, ...]]] = {
    "magnetic": ("magnetic", ("direct",)),
    "electrical": ("ip", ("chargeable_conductive", "chargeable_resistive")),
}


def body_target(body, key: str, area: str | None) -> Target:
    """An inventory body as a target: the plan outline of its columns, the depths between its top
    and base, its own cell centres with their depths below ground, the shape, dip, longest
    principal span in 3-D (``length_m``, not its length in plan) and depth to top of its base
    variant, the level it was cut at and its peak value in its model's
    unit, and the kind of evidence it was drawn for (:data:`SELECTED_BY`)."""

    from mining_pipeline.core.interpretation.body_inventory import plan_footprint

    if body.method not in SELECTED_BY:
        raise ValueError(f"{body.body_id}: no selection is known for a {body.method} body")
    kind, levels = SELECTED_BY[body.method]
    ranges = body.ranges
    attitude = body.attitude
    top = float(ranges["depth_to_top_m"]["base"])
    bottom = float(ranges["depth_to_bottom_m"]["base"])
    return Target(
        key=key,
        kind=BODY,
        name=body.body_id,
        area=area,
        footprint=plan_footprint(body.points, body.cell),
        depth_from_m=max(0.0, top),
        depth_to_m=max(top, bottom),
        geometry={
            "method": body.method,
            "model": body.model_key,
            "shape": attitude.get("shape"),
            "shape_class": attitude.get("shape_class"),
            "dip_deg": attitude.get("dip_deg"),
            "length_m": float(ranges["length_m"]["base"]) if "length_m" in ranges else None,
            "depth_to_top_m": top,
            "strong": bool(body.record.get("strong")),
            "level": body.record.get("level"),
            "peak": body.record.get("value_max"),
            "unit": body.record.get("unit"),
        },
        points=np.asarray(body.points, dtype=float),
        cell_m=float(body.cell),
        selected={kind: levels},
        depths=None if body.depths is None else np.asarray(body.depths, dtype=float),
    )


# --------------------------------------------------------------------------- surface samples


def _fence_rule(fences, element: str, values, cuts: Mapping[str, float]) -> tuple[str, float]:
    """How a population's results of one element are judged: ``run`` against the run's fence,
    ``run_per_method`` by the run's own verdicts where it analysed the element by more than one
    method and fenced any of them (each method's results against that method's fence, unjudged
    where it has none: the results are not told apart by method here, so one method's fence
    never judges another's), ``above_maximum`` where the run found every method's fence at or
    above all its detections (``geochem.fence_status``; see :func:`_under_maximum`),
    ``percentile`` against the fallback percentile, or ``none`` (nothing can be judged)."""

    rows = fences[fences["element"] == element]
    thresholds = rows["threshold_ppm"].astype(float)
    finite = thresholds[np.isfinite(thresholds)]
    if len(finite) and len(rows) > 1:
        return "run_per_method", float(finite.min())
    if len(finite) == 1:
        return "run", float(finite.iloc[0])
    statuses = [fence_status(reason) for reason in rows["reason"]]
    if statuses and all(status == ABOVE_MAXIMUM for status in statuses):
        return "above_maximum", math.inf
    measured = np.where(
        values["censored"].to_numpy(bool),
        values["limit_ppm"].to_numpy(float),
        values["value_ppm"].to_numpy(float),
    )
    measured = measured[np.isfinite(measured)]
    if measured.size < cuts["fallback_minimum_results"]:
        return "none", math.nan
    fence = float(np.percentile(measured, cuts["fallback_percentile"]))
    limits = values["limit_ppm"][values["censored"].to_numpy(bool)].to_numpy(float)
    limits = limits[np.isfinite(limits)]
    # A censored result is below the percentile only where its limit is; if any limit reaches it,
    # the percentile is not a fence the population's results can all be judged against.
    if limits.size and limits.max() >= fence:
        return "none", math.nan
    return "percentile", fence


def _under_maximum(value, censored, limit, over, *, methods: int):
    """The verdicts a fence lying at or above every detection settles: none above it, and not
    above it each detection, and a result below a limit no higher than the detections.

    The fence is not recorded, only that it is at least the largest detection, so a result
    below a higher limit, over a ceiling, or never read may lie on either side of it and stays
    unknown: a fence that could not fire is no evidence that the ground is quiet there. Where
    the element was analysed by several ``methods``, each detection lies under its own method's
    fence, but which method a result below a limit belongs to is not told here, so none of
    those is settled."""

    import pandas as pd

    detected = ~censored & ~over & np.isfinite(value)
    judged = pd.array([pd.NA] * len(value), dtype="boolean")
    if not detected.any():
        return judged
    judged[detected] = False
    if methods == 1:
        highest = float(value[detected].max())
        judged[censored & np.isfinite(limit) & (limit <= highest)] = False
    return judged


def _reliability(reliability, key: str, element: str) -> float:
    return float(((reliability or {}).get(key) or {}).get(element, 1.0))


def judged_samples(
    populations: Sequence[tuple[str, Any, Any]],
    cuts: Mapping[str, float],
    reliability: Mapping[str, Mapping[str, float]] | None = None,
):
    """Every result of every population judged against its fence.

    ``populations`` holds ``(key, values, fences)``: ``values`` one row per sample and element
    (``sample_id``, ``easting``, ``northing``, ``element``, ``value_ppm``, ``censored``,
    ``limit_ppm``, ``over_range`` where a result may be over range, ``anomalous``: the run's
    flag) and ``fences`` the run's ``element``, ``threshold_ppm`` and ``reason``. Returns the
    results with ``population``, ``fence_ppm``, ``fence_rule``, ``anomalous`` (true above the
    fence, false at or below it, and missing where the result cannot be judged: no fence, below
    a detection limit above the fence, or over range at a ceiling not above it;
    ``verdicts.screen``) and
    ``reliability``: the fraction of a laboratory result each counts as, per population and
    element in ``reliability`` (1 where it names none), and ``accepted_failure``, whether the
    result rests on a batch whose failed control was accepted (``runs.Population``).
    """

    import pandas as pd

    from mining_pipeline.core.geochemistry.verdicts import screen

    frames = []
    for key, values, fences in populations:
        for element, group in values.groupby("element", sort=True):
            rule, fence = _fence_rule(fences, str(element), group, cuts)
            censored = group["censored"].to_numpy(bool)
            value = group["value_ppm"].to_numpy(float)
            limit = group["limit_ppm"].to_numpy(float)
            judged = pd.array([pd.NA] * len(group), dtype="boolean")
            if rule == "above_maximum":
                over = (
                    group["over_range"].to_numpy(bool)
                    if "over_range" in group
                    else np.zeros(len(group), bool)
                )
                methods = int((fences["element"] == str(element)).sum())
                judged = _under_maximum(value, censored, limit, over, methods=methods)
            elif rule == "run_per_method":
                judged = group["anomalous"].astype("boolean").array.copy()
            elif rule in ("run", "percentile"):
                over = group["over_range"].to_numpy(bool) if "over_range" in group else None
                judged = screen(
                    value, fence, censored=censored, limits=limit, over_range=over
                ).array
            frames.append(
                pd.DataFrame(
                    {
                        "population": key,
                        "sample_id": group["sample_id"].astype(str).to_numpy(),
                        "easting": group["easting"].to_numpy(float),
                        "northing": group["northing"].to_numpy(float),
                        "element": str(element),
                        "value_ppm": value,
                        "censored": censored,
                        "limit_ppm": limit,
                        "fence_ppm": fence,
                        "fence_rule": rule,
                        "anomalous": judged,
                        "reliability": _reliability(reliability, key, str(element)),
                        "accepted_failure": _accepted_failure(group),
                    }
                )
            )
    if not frames:
        return pd.DataFrame(
            columns=[
                "population", "sample_id", "easting", "northing", "element", "value_ppm",
                "censored", "limit_ppm", "fence_ppm", "fence_rule", "anomalous", "reliability",
                "accepted_failure",
            ]
        )  # fmt: skip
    return pd.concat(frames, ignore_index=True)


def prefer_laboratory(judged, laboratory: Sequence[str], units: Mapping[str, str] | None = None):
    """``judged`` (:func:`judged_samples` or :func:`judged_rocks`) without the pXRF results of
    samples that a laboratory population (``laboratory``: their keys) also reports for the
    element, and one row per population and element with how many were left out.

    A laboratory and a pXRF result of one sample are two measurements of the same material, so
    they are one result, not two, and the laboratory's is the better measurement of it. Samples
    are matched by ``sample_ids.normalise``, the key the pXRF laboratory gate pairs them by. A
    laboratory population of intervals reports its units' composites, so a pXRF result of one
    of its intervals (``units``: interval sample id to unit id) is matched as that unit and gives
    way to the composite. Only a pXRF result gives way: two laboratory populations sharing an id
    are two campaigns that may have numbered alike."""

    import pandas as pd

    from mining_pipeline.core.geochemistry.sample_ids import normalise

    columns = ["population", "element", "left_for_laboratory"]
    if judged is None or not len(judged):
        return judged, pd.DataFrame(columns=columns)
    along = {normalise(str(k)): normalise(str(v)) for k, v in (units or {}).items()}
    key = judged["sample_id"].astype(str).map(normalise)
    lab = judged["population"].astype(str).isin(set(laboratory)).to_numpy()
    key = key.where(lab, key.map(lambda sample: along.get(sample, sample)))
    measured = set(zip(key[lab], judged["element"][lab].astype(str), strict=True))
    pairs = zip(key, judged["element"].astype(str), strict=True)
    drop = ~lab & np.fromiter((pair in measured for pair in pairs), dtype=bool, count=len(key))
    counts = (
        judged[drop]
        .groupby(["population", "element"])
        .size()
        .rename("left_for_laboratory")
        .reset_index()
    )
    return judged[~drop].reset_index(drop=True), counts.reindex(columns=columns)


def judged_levels(
    soils,
    rocks,
    *,
    left: Mapping[tuple[str, str, str], int] | None = None,
    held_out: Mapping[tuple[str, str, str], str] | None = None,
    set_aside: Mapping[tuple[str, str, str], int] | None = None,
):
    """The levels each population's results of each element were judged at, as the evidence
    reads them: one row per role (``soil``, ``rock chip``), population and element with the
    rule and fence (soils: ``fence_ppm``, ``fence_rule``; rock chips: ``moderate_ppm`` and
    ``strong_ppm``, their percentiles, and ``percentile_note`` where one was not identified),
    the results, how many could be judged and how many lay below detection, the element's
    ``reliability``, how many of the results rest on a batch whose failed control was accepted
    (``on_accepted_failure``) and how many such results the evidence set aside
    (``set_aside_on_accepted_failure``; ``set_aside``: their number per role, population and
    element), the pXRF results ``left_for_laboratory`` (``left``: their number per role,
    population and element, :func:`prefer_laboratory`), and ``reason`` where none can be
    judged. An element the pXRF gate holds out of a population (``held_out``: its reason per
    role, population and element), or whose every result gave way to the laboratory's, is a
    row of its own, so the table names every element a population measured."""

    import pandas as pd

    rows = []
    for role, frame, flag in (("soil", soils, "anomalous"), ("rock chip", rocks, "strong")):
        if frame is None or not len(frame):
            continue
        for (population, element), group in frame.groupby(["population", "element"], sort=True):
            judged = int(group[flag].notna().sum())
            if role == "rock chip" and "strong_tail" in group:
                # Read per level (judged_rocks' tails), a chip known at either level is judged.
                judged = int((group["moderate"].notna() | group["strong"].notna()).sum())
            below = int(group["censored"].astype(bool).sum())
            row: dict[str, Any] = {
                "role": role,
                "population": str(population),
                "element": str(element),
                "results": len(group),
                "judged": judged,
                "below_detection": below,
                "reliability": float(group["reliability"].iloc[0])
                if "reliability" in group
                else 1.0,
                "on_accepted_failure": int(_accepted_failure(group).sum()),
            }
            if role == "soil":
                rule = str(group["fence_rule"].iloc[0])
                row.update(fence_rule=rule, fence_ppm=float(group["fence_ppm"].iloc[0]))
                row["anomalous"] = int(group["anomalous"].fillna(False).astype(bool).sum())
                why = {
                    "none": "no fence: the run drew none and the population gives no usable "
                    "percentile",
                    "above_maximum": None,
                }.get(rule)
            else:
                row.update(
                    fence_rule="percentiles",
                    moderate_ppm=float(group["moderate_ppm"].iloc[0]),
                    strong_ppm=float(group["strong_ppm"].iloc[0]),
                )
                row["anomalous"] = int(group["strong"].fillna(False).astype(bool).sum())
                note = group["percentile_note"].iloc[0] if "percentile_note" in group else None
                if isinstance(note, str) and note:
                    row["percentile_note"] = note
                why = None
                if not (np.isfinite(row["strong_ppm"]) or np.isfinite(row["moderate_ppm"])):
                    why = row.get("percentile_note") or "too few results to draw its percentiles"
            if not judged:
                why = why or "every result lies below a detection limit above its level"
                row["reason"] = f"{why} ({below} of {len(group)} results below detection)"
            rows.append(row)
    present = {(row["role"], row["population"], row["element"]) for row in rows}
    for (role, population, element), count in (left or {}).items():
        if (role, population, element) not in present:
            rows.append(
                {
                    "role": role,
                    "population": population,
                    "element": element,
                    "results": 0,
                    "judged": 0,
                    "fence_rule": "left for laboratory",
                    "reason": f"each of its {count} results gave way to the laboratory result "
                    "of the same sample",
                }
            )
    present = {(row["role"], row["population"], row["element"]) for row in rows}
    for (role, population, element), count in (set_aside or {}).items():
        if count and (role, population, element) not in present:
            rows.append(
                {
                    "role": role,
                    "population": population,
                    "element": element,
                    "results": 0,
                    "judged": 0,
                    "fence_rule": "set aside",
                    "reason": f"each of its {count} results rests on a batch whose failed "
                    "control was accepted, and the evidence set them aside",
                }
            )
    for (role, population, element), why in (held_out or {}).items():
        rows.append(
            {
                "role": role,
                "population": population,
                "element": element,
                "results": 0,
                "judged": 0,
                "fence_rule": "held out",
                "reason": f"held out by the pXRF laboratory gate: {why}",
            }
        )
    columns = [
        "role", "population", "element", "fence_rule", "fence_ppm", "moderate_ppm",
        "strong_ppm", "percentile_note", "results", "judged", "anomalous", "below_detection",
        "reliability", "on_accepted_failure", "set_aside_on_accepted_failure",
        "left_for_laboratory", "reason",
    ]  # fmt: skip
    table = pd.DataFrame(rows).reindex(columns=columns)
    keys = list(zip(table["role"], table["population"], table["element"], strict=True))
    table["on_accepted_failure"] = table["on_accepted_failure"].fillna(0).astype(int)
    table["set_aside_on_accepted_failure"] = [(set_aside or {}).get(key, 0) for key in keys]
    table["left_for_laboratory"] = [(left or {}).get(key, 0) for key in keys]
    return table


def unjudged(levels, role: str) -> dict[str, str]:
    """Per element judged in none of a role's populations (``levels``, :func:`judged_levels`;
    ``role`` ``soil`` or ``rock chip``), why, population by population."""

    found: dict[str, str] = {}
    if levels is None or not len(levels):
        return found
    mine = levels[levels["role"] == role]
    for element, rows in mine.groupby("element", sort=True):
        if (rows["judged"].fillna(0) > 0).any():
            continue
        found[str(element)] = "; ".join(
            f"{row.population}: {row.reason}" for row in rows.itertuples() if row.reason
        )
    return found


def judged_rocks(
    populations: Sequence[tuple[str, Any, Any]],
    cuts: Mapping[str, float],
    reliability: Mapping[str, Mapping[str, float]] | None = None,
    *,
    tails: bool,
):
    """Every rock-chip result judged against its own population's moderate and strong
    percentiles (``rock_moderate_percentile``, ``rock_strong_percentile``).

    ``populations`` holds ``(key, values, fences)`` as for :func:`judged_samples`; the fences are
    not read, because chips taken from mineralised outcrop stand above any background fence. A
    population with fewer than ``rock_minimum_results`` results of an element judges none of
    them; a result below detection is below a percentile its limit lies under, and unknown
    otherwise. An over-range result (``over_range``) exceeds its ceiling, so it reaches a
    percentile its ceiling is at or above, and is unknown under one, where its true value may
    lie on either side. Returns the results with ``population``, ``moderate_ppm``, ``strong_ppm``, the
    flags ``moderate`` and ``strong`` (missing where unknown), ``reliability`` as for
    :func:`judged_samples` and ``accepted_failure``, whether the result rests on a batch whose
    failed control was accepted (``runs.Population``; false where the values do not say).

    ``tails`` (CHEM-02, ``EvidenceSettings.rock_identified_tails``, whose default is the
    processing standard's, on since 15 December 2026; the caller always says which) draws a
    percentile only where its population's results identify it
    (:func:`_identified_percentile`), so a percentile that lies among results below detection
    or over range is not drawn and judges no chip, which ``percentile_note`` says; a result
    below a detection limit at or under a drawn percentile is below it; and ``moderate_tail``
    and ``strong_tail`` give the share of the population's results known at the level that
    reach it, ties included, the background a target's chips are measured against
    (``deposit_evidence.rock_suite_levels``).
    """

    import pandas as pd

    frames = []
    for key, values, _fences in populations:
        for element, group in values.groupby("element", sort=True):
            censored = group["censored"].to_numpy(bool)
            value = group["value_ppm"].to_numpy(float)
            limit = group["limit_ppm"].to_numpy(float)
            over = (
                group["over_range"].to_numpy(bool)
                if "over_range" in group
                else np.zeros(len(group), bool)
            )
            measured = np.where(censored, limit, value)
            measured = measured[np.isfinite(measured)]
            frame = pd.DataFrame(
                {
                    "population": key,
                    "sample_id": group["sample_id"].astype(str).to_numpy(),
                    "easting": group["easting"].to_numpy(float),
                    "northing": group["northing"].to_numpy(float),
                    "element": str(element),
                    "value_ppm": value,
                    "censored": censored,
                    "limit_ppm": limit,
                }
            )
            notes = []
            for level in ("moderate", "strong"):
                flags = pd.array([pd.NA] * len(group), dtype="boolean")
                level_ppm = math.nan
                percentile = cuts[f"rock_{level}_percentile"]
                if measured.size >= cuts["rock_minimum_results"]:
                    level_ppm = float(np.percentile(measured, percentile))
                    if tails:
                        level_ppm, note = _identified_percentile(
                            value, censored, limit, over, percentile
                        )
                        if note:
                            notes.append(f"{level} ({percentile:g}th) percentile {note}")
                if math.isfinite(level_ppm):
                    detected = ~censored & ~over & np.isfinite(value)
                    flags[detected] = value[detected] >= level_ppm
                    flags[over & np.isfinite(value) & (value >= level_ppm)] = True
                    below = (limit <= level_ppm) if tails else (limit < level_ppm)
                    flags[censored & np.isfinite(limit) & below] = False
                frame[f"{level}_ppm"] = level_ppm
                frame[level] = flags
                if tails:
                    known = ~np.asarray(flags.isna())
                    frame[f"{level}_tail"] = (
                        float(np.asarray(flags[known], dtype=bool).mean())
                        if known.any()
                        else math.nan
                    )
            if tails:
                frame["percentile_note"] = "; ".join(notes) or None
            frame["reliability"] = _reliability(reliability, key, str(element))
            frame["accepted_failure"] = _accepted_failure(group)
            frames.append(frame)
    if not frames:
        return pd.DataFrame(
            columns=[
                "population", "sample_id", "easting", "northing", "element", "value_ppm",
                "censored", "limit_ppm", "moderate_ppm", "moderate", "strong_ppm", "strong",
                "reliability", "accepted_failure",
            ]
        )  # fmt: skip
    return pd.concat(frames, ignore_index=True)


def _identified_percentile(value, censored, limit, over, percentile: float):
    """The ``percentile`` of one population's results where they identify it, with ``None``;
    otherwise ``nan`` and why not.

    A result below detection lies somewhere from zero to its limit, and one over range somewhere
    above its ceiling. The percentile is computed twice: with every result below detection at
    zero and every one over range at its ceiling, and with every result below detection at its
    limit and every one over range above every value of the population. A percentile is
    non-decreasing in each result, so the two bound it whatever the true values; where they
    agree it does not depend on where any of those results truly lies, and is identified. A
    result below detection without a recorded limit could lie anywhere, so it is bounded by
    zero and that same top."""

    finite = np.concatenate([value[np.isfinite(value)], limit[np.isfinite(limit)]])
    top = 2.0 * float(np.max(np.abs(finite))) + 1.0 if finite.size else 1.0
    present = censored | np.isfinite(value)
    low = np.where(censored, 0.0, value)[present]
    high = np.where(censored, np.where(np.isfinite(limit), limit, top), value)
    high = np.where(over & ~censored, top, high)[present]
    lower = float(np.percentile(low, percentile))
    upper = float(np.percentile(high, percentile))
    if math.isclose(lower, upper, rel_tol=1e-12, abs_tol=0.0):
        return lower, None
    if upper >= top:
        return math.nan, (
            f"not identified: it lies among results over range, at or above {lower:g} ppm"
        )
    return math.nan, (
        f"not identified: it lies among results below detection, between {lower:g} and "
        f"{upper:g} ppm"
    )


def _accepted_failure(group) -> np.ndarray:
    """Whether each result rests on a batch whose failed control was accepted; false where the
    values do not record it (a pXRF population, a hand-built table)."""

    if "accepted_failure" not in group:
        return np.zeros(len(group), dtype=bool)
    return group["accepted_failure"].fillna(False).to_numpy(bool)


# --------------------------------------------------------------------------- mineral systems


def system_rasters(folder: Path, epsg: int, systems: Sequence[str]) -> dict[str, SystemRaster]:
    """The rasters of ``systems`` in an ``interpretation.mineral-systems`` run's folder, with the
    run's own minimum groups for each; a system the run did not map is left out. A raster in
    another CRS than the licence's is refused rather than read in the wrong place."""

    import rasterio
    from pyproj import CRS

    folder = Path(folder)
    summary = json.loads((folder / "Mineral_Systems.json").read_text(encoding="utf-8"))
    mapped = summary.get("systems") or {}
    testable = (summary.get("method_alternatives") or {}).get("system_coverage") == "testable"
    found: dict[str, SystemRaster] = {}
    for system in systems:
        path = folder / "systems" / f"{system}.tif"
        if system not in mapped or not path.is_file():
            continue
        with rasterio.open(path) as source:
            counts = source.read(1)
            if CRS.from_user_input(source.crs) != CRS.from_epsg(epsg):
                raise ValueError(f"{path} is not in EPSG:{epsg}")
            transform = source.transform
        minimum = int(mapped[system]["minimum_groups"])
        observed = counts != NOT_OBSERVED
        run_share = float(np.mean(counts[observed] >= minimum)) if observed.any() else 0.0
        found[system] = SystemRaster(
            system=system,
            counts=counts,
            transform=transform,
            minimum_groups=minimum,
            run_share=run_share,
            source=str(path),
            coverage="testable" if testable else "observed",
        )
    return found


# --------------------------------------------------------------------------- rock units


class RockUnit(Contract):
    """One family of map unit codes: every code containing one of ``tokens`` takes this unit's
    catalogue ``host`` class (``None`` for cover, which hosts nothing), and is an intrusion for
    the proximity evidence where ``intrusive``."""

    name: str = Field(min_length=1)
    tokens: tuple[str, ...] = Field(min_length=1)
    host: str | None
    intrusive: bool = False

    @field_validator("host")
    @classmethod
    def _known(cls, value: str | None) -> str | None:
        if value is not None and value not in LEVELS["host_rock"]:
            raise ValueError(f"host {value!r} is not one of {LEVELS['host_rock']}")
        return value


class RockUnits(Contract):
    """The licence's rock-unit table, matched in order: a code takes the first unit any of whose
    tokens it contains, so a unit whose token another code also holds (a bare age letter, say)
    must come after the units that should take that code first."""

    units: tuple[RockUnit, ...] = Field(min_length=1)
    basis: str = Field(min_length=1)

    def classify(self, code: str) -> RockUnit | None:
        return next(
            (unit for unit in self.units if any(token in code for token in unit.tokens)), None
        )


def rock_units(layers: Sequence[tuple[str, str | None, Any]], table: RockUnits):
    """The polygons of every map classed by ``table``: ``layers`` holds each map's title, its
    detail area (``None`` for a licence map) and its polygons with their ``unit`` code. A code
    no unit matches is refused, so no ground drops out of the evidence unnoticed."""

    import geopandas as gpd
    import pandas as pd
    import shapely

    frames, unmatched = [], set()
    for title, area, units in layers:
        codes = units["unit"].astype(str)
        # Digitised maps hold self-touching rings and slivers; areas are measured on their
        # repaired outlines, in plan, so an intersection never fails on a map's own drawing.
        geometry = shapely.force_2d(shapely.make_valid(units.geometry.to_numpy()))
        classes = [table.classify(code) for code in codes]
        unmatched |= {code for code, unit in zip(codes, classes, strict=True) if unit is None}
        frames.append(
            gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                {
                    "map": [title] * len(codes),
                    "area": pd.Series([area] * len(codes), dtype=object),
                    "unit": codes.to_numpy(),
                    "rock_unit": [unit.name if unit else None for unit in classes],
                    "host": [unit.host if unit else None for unit in classes],
                    "intrusive": [bool(unit and unit.intrusive) for unit in classes],
                },
                geometry=geometry,
                crs=units.crs,
            )
        )
    if unmatched:
        raise ValueError(f"no rock unit of the table matches the map codes {sorted(unmatched)}")
    frame = pd.concat(frames, ignore_index=True)
    return Geology.of(gpd.GeoDataFrame(frame, geometry="geometry", crs=frames[0].crs))  # ty: ignore[no-matching-overload]
