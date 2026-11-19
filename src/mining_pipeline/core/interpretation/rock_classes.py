"""Joint magnetic and IP rock classes on the IP sections.

The 3-D magnetic model is read at the centre of every cell of each 2.5-D IP section, beside the
cell's own chargeability and resistivity, and the cell is classed by three cuts:

* magnetic: susceptibility at or above the level the magnetic bodies are drawn at, the 90th
  percentile of the magnetic model's interpretable cells, so a magnetic cell lies in a magnetic
  body;
* chargeable: chargeability at or above the line's chargeable threshold, the larger of the
  declared floor and the line's own 90th percentile inside its IP depth of investigation, so a
  chargeable cell lies in a chargeable zone;
* conductive: resistivity below one split for every line classed together, the area-weighted
  median resistivity inside their resistivity DOI (or a declared value), the split the IP class
  section uses.

Thresholds from the data's own percentiles were chosen over a Gaussian mixture or k-means on
the standardised log properties. The cells inside every depth of investigation number a few
hundred per line (335 of ZN-L5's 3,846 inside both its IP and DC DOI), too few to fit the
covariance of five or six clusters in three dimensions; the cluster labels would then have to
be named after the fit and could change from line to line; and a cluster boundary cannot be
read back as a statement about the ground. A class here is a sentence anyone can check: this
cell is inside a magnetic body and inside a chargeable zone. The cost is that the cuts are hard
edges on smooth models; the class shares of a body are therefore reported as shares, never as
one label.

A cell needs the chargeability DOI and the magnetic model's own interpretable mask to be
classed at all; the resistivity DOI is needed only to tell sulphide-rich from silicified ground.
"""

from __future__ import annotations

from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any

import numpy as np

from mining_pipeline.core.interpretation.body_inventory import InventoryBody, ModelBodies
from mining_pipeline.core.interpretation.inventory_sections import SectionModel, section_doi

__all__ = ["ROCK_CLASSES", "class_shares", "classify", "line_classes", "resistivity_split"]

#: Class key, short label and plain-language meaning, in legend order.
ROCK_CLASSES = (
    (
        "magnetite_sulphide",
        "Magnetite with sulphide",
        "Magnetic and chargeable: magnetite-bearing rock that also carries sulphide, such as a "
        "magnetite-sulphide skarn or pyrrhotite-bearing rock.",
    ),
    (
        "magnetite_skarn",
        "Magnetite skarn or magnetite-bearing rock",
        "Magnetic but not chargeable: magnetite without a sulphide response, such as a "
        "magnetite skarn, or a magnetite-bearing intrusion or volcanic unit.",
    ),
    (
        "sulphide_rich",
        "Sulphide-rich",
        "Chargeable and conductive but not magnetic: abundant, connected sulphide (or "
        "graphite), such as semi-massive sulphide or a pyrite-rich halo.",
    ),
    (
        "silicified_disseminated",
        "Silicified with disseminated sulphide",
        "Chargeable and resistive but not magnetic: sulphide grains scattered through "
        "silicified or quartz-sericite-altered rock, as in a porphyry or greisen halo.",
    ),
    (
        "chargeable_unresolved",
        "Chargeable, conductivity unresolved",
        "Chargeable and not magnetic, where the resistivity lies outside its depth of "
        "investigation, so sulphide-rich and silicified ground cannot be told apart.",
    ),
    (
        "background",
        "Background",
        "Neither magnetic nor chargeable: host rock without a magnetite or a sulphide response.",
    ),
    (
        "unconstrained",
        "Unconstrained",
        "Outside the chargeability depth of investigation or the magnetic model's "
        "interpretable ground, or where no magnetic model reaches: not classed.",
    ),
)
CLASS_KEYS = tuple(key for key, _label, _meaning in ROCK_CLASSES)


def classify(
    chargeability,
    resistivity,
    susceptibility,
    *,
    ip_constrained,
    dc_constrained,
    magnetic_constrained,
    chargeable_mv_v: float,
    split_ohm_m: float | None,
    magnetic_level,
) -> np.ndarray:
    """The rock class of every cell from its three properties and their constraint masks."""

    charge = np.asarray(chargeability, dtype=float)
    rho = np.asarray(resistivity, dtype=float)
    kappa = np.asarray(susceptibility, dtype=float)
    level = np.broadcast_to(np.asarray(magnetic_level, dtype=float), kappa.shape)
    constrained = (
        np.asarray(ip_constrained, bool)
        & np.asarray(magnetic_constrained, bool)
        & np.isfinite(charge)
        & np.isfinite(kappa)
        & np.isfinite(level)
    )
    resolved = np.asarray(dc_constrained, bool) & np.isfinite(rho) & (split_ohm_m is not None)
    magnetic = kappa >= level
    chargeable = charge >= float(chargeable_mv_v)
    conductive = rho < (float(split_ohm_m) if split_ohm_m is not None else -np.inf)
    return np.select(
        [
            ~constrained,
            magnetic & chargeable,
            magnetic,
            chargeable & ~resolved,
            chargeable & conductive,
            chargeable,
        ],
        [
            "unconstrained",
            "magnetite_sulphide",
            "magnetite_skarn",
            "chargeable_unresolved",
            "sulphide_rich",
            "silicified_disseminated",
        ],
        default="background",
    )


def resistivity_split(
    sections: Sequence[SectionModel], declared: float | None = None
) -> dict[str, Any]:
    """One conductive-resistive split for every line classed together, with its basis."""

    from mining_pipeline.core.ip.section_products import resistivity_split as split

    if not sections:
        return {"resistivity_split_ohm_m": declared, "basis": "no section", "lines": []}
    threshold = max(section.doi_threshold for section in sections)
    frames = []
    for section in sections:
        cells = section.cells
        dc = "doi_dc_index" if "doi_dc_index" in cells else None
        if dc is None:
            continue
        frames.append((section.line_id, cells))
    return split(frames, SimpleNamespace(doi_threshold=threshold, resistivity_split_ohm_m=declared))


def _magnetic_sample(points: np.ndarray, models: Sequence[ModelBodies]):
    """Susceptibility, interpretable flag, level and model of each point, first model first."""

    count = len(points)
    value = np.full(count, np.nan)
    constrained = np.zeros(count, dtype=bool)
    level = np.full(count, np.nan)
    source = np.full(count, "", dtype=object)
    for model in models:
        if model.lattice is None or model.owner is None or model.keep is None:
            continue
        if model.values is None or model.level is None:
            continue
        flat = model.lattice.locate(points)
        open_points = ~constrained & (flat >= 0)
        owner = np.full(count, -1, dtype=np.int64)
        owner[open_points] = model.owner.reshape(-1)[flat[open_points]]
        hit = open_points & (owner >= 0)
        hit[hit] = model.keep[owner[hit]]
        value[hit] = model.values[owner[hit]]
        level[hit] = model.level
        source[hit] = model.key
        constrained |= hit
    return value, constrained, level, source


def line_classes(
    section: SectionModel, magnetic: Sequence[ModelBodies], *, split_ohm_m: float | None
):
    """Every cell of one line with its three properties and its rock class.

    ``magnetic`` are the magnetic models to read, in order of preference: where several
    constrain a cell, the first listed supplies it.
    """

    import pandas as pd

    cells = section.cells
    points = cells[["easting", "northing", "elevation_m"]].to_numpy(float)
    susceptibility, magnetic_ok, level, source = _magnetic_sample(points, magnetic)
    dc = cells["doi_dc_index"].to_numpy(float) if "doi_dc_index" in cells else None
    dc_ok = (
        np.isfinite(dc) & (dc >= 0) & (dc <= section.doi_threshold)
        if dc is not None
        else np.zeros(len(cells), dtype=bool)
    )
    classes = classify(
        cells["chargeability_mv_v"].to_numpy(float),
        cells["resistivity_ohm_m"].to_numpy(float),
        susceptibility,
        ip_constrained=section_doi(section, section.judged) & ~section.set_aside.base.cells,
        dc_constrained=dc_ok,
        magnetic_constrained=magnetic_ok,
        chargeable_mv_v=section.threshold_mv_v,
        split_ohm_m=split_ohm_m,
        magnetic_level=level,
    )
    return pd.DataFrame(
        {
            "line_id": section.line_id,
            "row": np.arange(len(cells)),
            "along_m": cells["along_m"].to_numpy(float),
            "easting": points[:, 0],
            "northing": points[:, 1],
            "elevation_m": points[:, 2],
            "depth_m": cells["depth_m"].to_numpy(float) if "depth_m" in cells else np.nan,
            "cell_m": cells["cell_m"].to_numpy(float),
            "chargeability_mv_v": cells["chargeability_mv_v"].to_numpy(float),
            "resistivity_ohm_m": cells["resistivity_ohm_m"].to_numpy(float),
            "susceptibility_si": susceptibility,
            "magnetic_level_si": level,
            "magnetic_model": source,
            "chargeable_threshold_mv_v": section.threshold_mv_v,
            "resistivity_split_ohm_m": split_ohm_m,
            "rock_class": classes,
        }
    )


def class_shares(body: InventoryBody, classes, model: ModelBodies | None = None) -> dict[str, Any]:
    """The share of each rock class among the IP section cells a body holds, by area.

    A section zone holds the cells of its own line it was painted from; a 3-D body holds every
    section cell whose centre lies in its cells. Unconstrained cells are counted apart, so the
    shares describe the classed ground only.
    """

    if classes is None or not len(classes):
        return {"classed_cells": 0, "unconstrained_cells": 0, "shares": {}}
    if body.rows is not None:
        rows = classes[classes["line_id"] == body.model]
        picked = rows.set_index("row").loc[body.rows]
        weights = np.ones(len(picked))
    else:
        lattice = model.lattice if model is not None else None
        if lattice is None:
            return {"classed_cells": 0, "unconstrained_cells": 0, "shares": {}}
        cells = np.unique(lattice.locate(body.points))
        flat = lattice.locate(classes[["easting", "northing", "elevation_m"]].to_numpy(float))
        picked = classes[np.isin(flat, cells) & (flat >= 0)]
        weights = picked["cell_m"].to_numpy(float) ** 2
    labels = picked["rock_class"].to_numpy(str)
    classed = labels != "unconstrained"
    total = float(weights[classed].sum())
    shares = {
        key: float(weights[classed & (labels == key)].sum() / total)
        for key in CLASS_KEYS
        if key != "unconstrained" and total > 0
    }
    dominant = max(shares, key=shares.__getitem__) if shares and total > 0 else None
    return {
        "classed_cells": int(classed.sum()),
        "unconstrained_cells": int((~classed).sum()),
        "lines": sorted({str(line) for line in picked["line_id"]}),
        "shares": shares,
        "dominant": dominant,
    }
