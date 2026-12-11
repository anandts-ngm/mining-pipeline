"""What the drilled holes went through in the geophysical models, set against their logs and core
pXRF.

No hole enters the inversions this reads, so the holes test the models. Each hole's trace is
sampled at the centre of every ``step_m`` of its length, by depth below the terrain at its
collar: the models hang from the terrain, and a collar sheet's elevation can lie a model cell
or more off it (:func:`collars_on_terrain`). At each sample every model that
reaches it gives its value: the 3-D magnetic models susceptibility or magnetisation amplitude
(where several reach a sample, the one with the smallest cell), the 2.5-D IP section whose lateral
support reaches the sample and a 3-D IP model chargeability and resistivity. Each value carries
its depth-of-investigation index and is marked inside the depth of investigation where that index
is at most the declared level. IP models are read as the drill calculation reads them: a section
or 3-D model it leaves out (diagnostic only and not admitted, or without a model that reached its
fit) is not read, and a section's cell outside the electrode span of its chargeability readings,
or an IP cell its inversion held at a bound, is unknown.

A comparison pairs a model quantity with the logged features that would cause it and the core
pXRF elements that measure them (magnetite and Fe for susceptibility, pyrite and S for
chargeability). Each model is judged at its own threshold: an IP model at the chargeable
threshold its run records, a magnetic model at the 90th percentile of its cells inside its depth
of investigation, unless the comparison declares one. Where the model reaches its threshold along
a hole inside its depth of investigation the log says, sample by sample, whether something
explains it: ``explained`` where a
comparison feature the hole's log writes reaches the declared level, ``not_explained`` where the
log writes every comparison feature and none does, ``not_logged`` otherwise, so a mineral the log
does not record never reads as absent. An intersection is a run of samples with one verdict. Where a comparison feature reaches its level in the log (a logged zone) the model says
whether it saw it: ``seen`` where it reaches its threshold there inside its depth of
investigation, ``beyond_doi`` where it reaches it only outside, ``missed`` where it does not reach
it, ``outside_model`` where no model reaches the zone. The rank correlation of the model with the
logged level and with each element, inside the depth of investigation, says whether the model
orders the ground as the core does.

The AUC asks the same of the logged zones without a threshold. Its unit is a hole's stretch
through one model cell, not a sample: the samples inside a cell share the cell's one value, so
counting each would count one comparison many times. Its interval resamples the holes, and it
is given only where enough holes hold both a cell the log explains and one it rules out
(:data:`MINIMUM_HOLES_WITH_BOTH`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from mining_pipeline.core.drilling.hole_database import trace_points
from mining_pipeline.core.drilling.package_models import (
    MAGNETIC_DOI_FIELDS,
    IPLine,
    IPModel,
    ip_columns,
    ip_sample,
    read_ip_line,
    runs_of,
    sample_cells,
)
from mining_pipeline.core.drilling.validation import grouped_auc_interval
from mining_pipeline.core.sensitivity_doi import ELECTRICAL_DOI_THRESHOLD, MAGNETIC_DOI_THRESHOLD

__all__ = [
    "AUC_BOOTSTRAP",
    "COLLAR_COLUMNS",
    "INTERSECTION_VERDICTS",
    "MINIMUM_HOLES_WITH_BOTH",
    "ZONE_VERDICTS",
    "CheckSettings",
    "Comparison",
    "ModelSeries",
    "collars_on_terrain",
    "ensemble_agreement",
    "check_holes",
    "hole_samples",
    "magnetic_series",
    "ip_line_series",
    "ip_volume_series",
    "read_ip_sections",
]

#: The sensitivity ensemble a magnetic model may carry (``core/magnetics/ensemble.py``).
ENSEMBLE = 9

#: Judgement: an AUC is given only where at least this many holes each hold both a model cell
#: the log explains and one it rules out. The holes are the independent observations (the
#: interval resamples them), and one such hole can be resampled in one way and two in three,
#: which is no interval at all. Three is the fewest that give one; it does not make the figure
#: reliable, which is what the interval beside it is for.
MINIMUM_HOLES_WITH_BOTH = 3
#: How the AUC's interval is drawn: holes resampled with replacement this many times from one
#: seed, as the hold-out's is (``validation.holdout_metrics``), and the central share kept.
AUC_BOOTSTRAP = {"draws": 2000, "seed": 0, "confidence": 0.95}
#: What :func:`collars_on_terrain` records of each collar beside the columns it was given.
COLLAR_COLUMNS = (
    "recorded_elevation_m",
    "recorded_minus_terrain_m",
    "elevation_sd_m",
    "off_terrain",
)

Quantity = Literal[
    "susceptibility_si", "magnetization_amplitude_si", "chargeability_mv_v", "resistivity_ohm_m"
]
INTERSECTION_VERDICTS = ("explained", "not_explained", "not_logged")
ZONE_VERDICTS = ("seen", "beyond_doi", "missed", "outside_model")


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Comparison(_Contract):
    """A model quantity, the logged ``features`` that would cause it (any one reaching ``level``
    explains it) and the core pXRF ``elements`` that measure them. ``threshold``, where given, is
    the value every model must reach for an intersection in place of each model's own; resistivity
    models record none, so a resistivity comparison without one reports its rank correlations
    alone."""

    name: str = Field(min_length=1)
    quantity: Quantity
    features: tuple[str, ...] = ()
    level: int = Field(2, ge=1)
    elements: tuple[str, ...] = ()
    threshold: float | None = Field(None, gt=0)


class CheckSettings(_Contract):
    """How the holes are sampled and read: ``step_m`` along each hole, the IP sections' lateral
    support, the DOI levels, the pairs a rank correlation needs, and the ``comparisons`` with the
    ``basis`` for them. ``ip_admit_diagnostic`` maps each IP section's line id or 3-D model's run
    id that is read although its run records it diagnostic only to the basis for reading it, as
    the drill calculation's ``geophysics.ip.admit_diagnostic`` does; none by default."""

    step_m: float = Field(2.0, gt=0)
    ip_lateral_support_m: float = Field(50.0, gt=0)
    ip_doi_threshold: float = Field(ELECTRICAL_DOI_THRESHOLD, gt=0)
    ip_admit_diagnostic: dict[str, Annotated[str, StringConstraints(pattern=r"\S")]] = Field(
        default_factory=dict
    )
    magnetic_doi_threshold: float = Field(MAGNETIC_DOI_THRESHOLD, gt=0)
    minimum_pairs: int = Field(10, ge=3)
    comparisons: tuple[Comparison, ...] = Field(min_length=1)
    basis: str = Field(min_length=1)

    @model_validator(mode="after")
    def distinct(self) -> CheckSettings:
        names = [comparison.name for comparison in self.comparisons]
        if len(set(names)) != len(names):
            raise ValueError(f"a comparison is declared more than once: {names}")
        return self


@dataclass(frozen=True)
class ModelSeries:
    """One model quantity along every sample: its value, DOI index, whether inside the depth of
    investigation, the threshold that applies there, the model part that gave it (a block or
    a line) and its ensemble members' values (one row per member, NaN where a member does not
    reach a sample), NaN or empty where no model reaches a sample. ``members`` is ``None`` for a
    model without an ensemble."""

    quantity: str
    source: str
    value: np.ndarray
    doi: np.ndarray
    inside: np.ndarray
    threshold: np.ndarray
    part: np.ndarray
    members: np.ndarray | None = None


def ensemble_agreement(members: np.ndarray | None, threshold: np.ndarray) -> np.ndarray:
    """Per sample, the share of the ensemble members holding a value there that reach
    ``threshold``; NaN where none does or there is no ensemble."""

    if members is None:
        return np.full(len(threshold), np.nan)
    counted = np.isfinite(members).sum(axis=0)
    above = (np.nan_to_num(members, nan=-np.inf) >= threshold).sum(axis=0)
    return np.where(counted > 0, above / np.maximum(counted, 1), np.nan)


def collars_on_terrain(collars: pd.DataFrame, terrain) -> pd.DataFrame:
    """``collars`` with every hole standing on ``terrain``, for sampling by depth below it.

    The models are built below the terrain and the drill calculation stands every collar on it
    (``positions.position_draws``), while a drillhole database keeps the collar sheet's Z where
    the sheet gives one, and a planned set-out's Z can lie tens of metres off the ground. Read
    from that Z, a hole would be compared with cells above or below the ones it went through.

    ``terrain(eastings, northings)`` gives the ground. ``elevation_m`` becomes the terrain at
    the collar; the elevation the database recorded is kept as ``recorded_elevation_m``, with
    ``recorded_minus_terrain_m`` and ``off_terrain``, true where the two differ by more than the
    hole's recorded ``elevation_sd_m``. A database that records no uncertainty states its
    elevations exactly, so any difference is flagged. A collar the terrain has no elevation at
    is refused by name.
    """

    ground = np.asarray(
        terrain(collars.easting.to_numpy(float), collars.northing.to_numpy(float)), dtype=float
    )
    if not np.isfinite(ground).all():
        missing = ", ".join(collars.hole_id.astype(str)[~np.isfinite(ground)])
        raise ValueError(f"{missing}: the terrain has no elevation at the collar")
    recorded = collars.elevation_m.to_numpy(float)
    known = (
        pd.to_numeric(collars.elevation_sd_m, errors="coerce").to_numpy(float)
        if "elevation_sd_m" in collars
        else np.full(len(collars), np.nan)
    )
    difference = recorded - ground
    return collars.assign(
        elevation_m=ground,
        recorded_elevation_m=recorded,
        recorded_minus_terrain_m=difference,
        elevation_sd_m=known,
        off_terrain=np.abs(difference) > np.nan_to_num(known, nan=0.0),
    )


def hole_samples(collars: pd.DataFrame, step_m: float) -> pd.DataFrame:
    """The centre of every ``step_m`` of each hole's straight trace from its collar's
    ``elevation_m``, with the span it stands for, hole after hole and down each hole."""

    frames = []
    columns = ("easting", "northing", "elevation_m", "azimuth_deg", "dip_deg", "length_m")
    values = collars[list(columns)].to_numpy(float)
    for hole, (e, n, z, azimuth, dip, length) in zip(
        collars.hole_id.astype(str), values, strict=True
    ):
        tops = np.arange(0.0, length, step_m)
        bottoms = np.minimum(tops + step_m, length)
        depths = (tops + bottoms) / 2
        xyz = trace_points((e, n, z), azimuth, dip, depths)
        frames.append(
            pd.DataFrame(
                {
                    "hole_id": hole,
                    "from_m": tops,
                    "to_m": bottoms,
                    "depth_m": depths,
                    "easting": xyz[:, 0],
                    "northing": xyz[:, 1],
                    "elevation_m": xyz[:, 2],
                }
            )
        )
    return pd.concat(frames, ignore_index=True)


def magnetic_series(
    paths, names, points: np.ndarray, quantity: str, doi_level: float
) -> ModelSeries:
    """``quantity`` of the magnetic models at ``paths`` (named ``names``) at ``points``. A magnetic
    model records no threshold, so each is judged at the 90th percentile of its own cells inside
    its depth of investigation (of all its cells where it has no DOI index), the lower of the
    shells the magnetic bodies are drawn at. Where a model holds its sensitivity ensemble
    (``<quantity>_member_NN``) the members' values are read too."""

    def own_threshold(fields: dict[str, np.ndarray]) -> float:
        value, doi = fields["value"], fields["doi"]
        kept = np.isfinite(value)
        if np.isfinite(doi).any():
            kept &= np.isfinite(doi) & (doi <= doi_level)
        return float(np.percentile(value[kept], 90)) if kept.any() else np.nan

    members = {f"member_{k:02d}": (f"{quantity}_member_{k:02d}",) for k in range(1, ENSEMBLE + 1)}
    sampled = sample_cells(
        list(paths),
        {"all": points},
        {"value": (quantity,), "doi": MAGNETIC_DOI_FIELDS, **members},
        per_model=own_threshold,
    )["all"]
    doi, model = sampled["doi"], sampled["model"]
    reached = model >= 0
    threshold = np.full(len(points), np.nan)
    threshold[reached] = sampled["per_model"][model[reached]]
    held = np.array([sampled[name] for name in members])
    return ModelSeries(
        quantity=quantity,
        source="magnetics 3-D",
        value=sampled["value"],
        doi=doi,
        inside=np.isfinite(doi) & (doi <= doi_level),
        threshold=threshold,
        part=np.array([names[i] if i >= 0 else "" for i in model], dtype=object),
        members=held if np.isfinite(held).any() else None,
    )


def read_ip_sections(
    paths, ground, settings: CheckSettings, read_stations
) -> tuple[list[IPLine], list[dict[str, Any]]]:
    """The 2.5-D sections at ``paths`` the drill calculation reads as evidence, each read as it
    reads them (``package_models.read_ip_line``, hung from ``ground``), and the record of each
    one it leaves out, with why (``geophysical_members.ip_evidence``): its run records it
    diagnostic only and ``settings.ip_admit_diagnostic`` does not admit it by its line id, or its
    sensitivity ensemble kept no member."""

    from mining_pipeline.core.interpretation.geophysical_members import ip_evidence

    lines, left_out = [], []
    for path in map(Path, paths):
        record = path.with_name(path.name.replace("_Model_v01.parquet", "_Metadata_v01.json"))
        meta = json.loads(record.read_text(encoding="utf-8")) if record.is_file() else {}
        line_id = str(pd.read_parquet(path, columns=["line_id"]).line_id.iloc[0])
        evidence = ip_evidence(meta, path, settings.ip_admit_diagnostic, line_id=line_id)
        if evidence.reason is not None:
            left_out.append(evidence.left_out)
            continue
        lines.append(
            read_ip_line(
                path,
                ground,
                settings.ip_lateral_support_m,
                settings.ip_doi_threshold,
                read_stations,
            )
        )
    return lines, left_out


def ip_line_series(
    lines: list[IPLine], points: np.ndarray, lateral_m: float, doi_level: float
) -> tuple[list[ModelSeries], dict[str, Any]]:
    """Chargeability and resistivity of the 2.5-D sections at ``points``, and what the reading
    set aside: each point reads the nearest section whose lateral support reaches it,
    chargeability on that section's own chargeable threshold.

    A cell the drill calculation sets aside is unknown: outside the electrode span of the
    readings its chargeability fit used, or held at a resistivity bound or the chargeability
    ceiling, by the rules every reader of section cells applies (``section_cells``, which
    ``read_ip_line`` paints into each section as ``IPModel.SET_ASIDE``). The record counts, of
    the samples a section gives a value, those each rule set aside, and gives each section's
    electrode span."""

    pick, station, offset = ip_columns(lines, lateral_m, points[:, 0], points[:, 1])
    fields = ip_sample(lines, pick, station, offset, points[:, 2])
    charge = fields["chargeability_mv_v"]
    rho = fields["resistivity_ohm_m"]
    aside = {name: np.nan_to_num(fields[name]) > 0.5 for name in IPModel.SET_ASIDE}
    unknown = np.logical_or.reduce(list(aside.values()))
    part = np.array([lines[k].line_id if k >= 0 else "" for k in pick], dtype=object)
    own = np.array([lines[k].chargeable if k >= 0 else np.nan for k in pick], float)
    out = []
    for quantity, value, doi, limit in (
        ("chargeability_mv_v", charge, fields["doi_ip_index"], own),
        ("resistivity_ohm_m", rho, fields["doi_dc_index"], np.full(len(points), np.nan)),
    ):
        out.append(
            ModelSeries(
                quantity=quantity,
                source="IP 2.5-D",
                value=np.where(unknown, np.nan, value),
                doi=doi,
                inside=np.isfinite(doi) & (doi <= doi_level),
                threshold=limit,
                part=part,
            )
        )
    record = {
        "samples_reached": int(np.isfinite(charge).sum()),
        "set_aside_samples": {name: int(mask.sum()) for name, mask in aside.items()},
        "electrode_span_m": {
            line.line_id: [line.electrode_from, line.electrode_to] for line in lines
        },
    }
    return out, record


def ip_volume_series(
    path, points: np.ndarray, doi_level: float, metadata: dict
) -> tuple[list[ModelSeries], dict]:
    """Chargeability and resistivity of a 3-D IP model at ``points``, read as the 2.5-D sections
    are, fit by fit, and what the reading set aside.

    A cell its inversion held at a resistivity bound or the chargeability ceiling is unknown. It
    is read from the cells the run marked, each chargeability fit by its own bounds, by the rule
    the drill calculation reads them by (``section_cells.volume_set_aside``); a model written
    before the runs marked them (9 November 2026) is read by its record's bounds. A value without
    a DOI index is not inside the depth of investigation. Each sample's chargeability is judged at
    the threshold the run recorded for the chargeability fit whose ground holds it
    (``ip.contracts.chargeability_views``: ``chargeable_threshold_mv_v``), so a model of several
    decay windows is read whole; a run that recorded none is judged, as a section is, at the 90th
    percentile of its in-core cells inside the DOI (of all of them where the model holds no DOI
    index). The record counts, of the samples the model reaches, those each rule set aside, and
    gives each fit's threshold."""

    from mining_pipeline.core.interpretation.section_cells import (
        CHARGEABILITY_AT_BOUND,
        RESISTIVITY_AT_BOUND,
        volume_set_aside,
    )
    from mining_pipeline.core.ip.contracts import CHARGEABILITY_GROUP_FIELD, chargeability_views
    from mining_pipeline.core.ip.model_support import at_bound, member_bounds
    from mining_pipeline.core.ip.package import VOLUME_FIELDS

    def own_threshold(fields: dict[str, np.ndarray]) -> float:
        charge, doi, core = fields["charge"], fields["doi_ip"], fields["core"]
        kept = np.isfinite(charge) & (~np.isfinite(core) | (core > 0))
        if np.isfinite(doi).any():
            kept &= np.isfinite(doi) & (doi <= doi_level)
        return float(np.percentile(charge[kept], 90)) if kept.any() else np.nan

    sampled = sample_cells(
        [path],
        {"all": points},
        {
            "charge": VOLUME_FIELDS["chargeability"],
            "rho": VOLUME_FIELDS["resistivity"],
            "doi_ip": VOLUME_FIELDS["doi_ip"],
            "doi_dc": VOLUME_FIELDS["doi_dc"],
            "core": ("in_core",),
            "fit": (CHARGEABILITY_GROUP_FIELD,),
            RESISTIVITY_AT_BOUND: (RESISTIVITY_AT_BOUND,),
            CHARGEABILITY_AT_BOUND: (CHARGEABILITY_AT_BOUND,),
        },
        per_model=own_threshold,
    )["all"]
    charge, rho = sampled["charge"], sampled["rho"]
    reached = sampled["model"] >= 0
    fit = np.where(np.isfinite(sampled["fit"]), sampled["fit"], 1.0)
    chargeable = np.full(len(points), np.nan)
    part = np.full(len(points), "", dtype=object)
    thresholds = {}
    for view in chargeability_views(metadata):
        own = reached & (fit == int(view["chargeability_group"]))
        recorded = view.get("chargeable_threshold_mv_v")
        level = float(recorded) if recorded is not None else float(sampled["per_model"][0])
        thresholds[str(view["chargeability_scope"])] = level
        chargeable[own] = level
        part[own] = str(view["chargeability_scope"])
    # The runs mark the held cells beside their record of the cells held at the ceiling.
    if "chargeability_held_at_bound" in metadata:
        aside = volume_set_aside(sampled, len(points))
        unknown, basis = aside.cells, "cells the run marked held at a bound"
        counts = aside.counts(reached)
    else:
        bounds = member_bounds({"dc_fit": metadata.get("dc", {}), "ip_fit": metadata.get("ip", {})})
        held = {
            "at_resistivity_bound": np.zeros(len(points), bool),
            "at_chargeability_bound": np.zeros(len(points), bool),
        }
        if bounds is not None:
            held = {
                "at_resistivity_bound": np.asarray(at_bound(rho, bounds.resistivity_ohm_m), bool),
                "at_chargeability_bound": np.asarray(
                    at_bound(charge, bounds.chargeability_mv_v), bool
                ),
            }
        unknown = np.logical_or.reduce(list(held.values()))
        basis = "the record's bounds" if bounds is not None else "no bounds recorded"
        counts = {rule: int((reached & mask).sum()) for rule, mask in held.items()}
    out = []
    for quantity, value, doi, limit in (
        ("chargeability_mv_v", charge, sampled["doi_ip"], chargeable),
        ("resistivity_ohm_m", rho, sampled["doi_dc"], np.full(len(points), np.nan)),
    ):
        out.append(
            ModelSeries(
                quantity=quantity,
                source="IP 3-D",
                value=np.where(unknown, np.nan, value),
                doi=doi,
                inside=np.isfinite(doi) & (doi <= doi_level),
                threshold=limit,
                part=part,
            )
        )
    record = {
        "samples_reached": int(reached.sum()),
        "held_at_bound_read_from": basis,
        "set_aside_samples": counts,
        "chargeable_threshold_mv_v": thresholds,
    }
    return out, record


def _logged(features: pd.DataFrame, samples: pd.DataFrame, names) -> tuple[np.ndarray, np.ndarray]:
    """The highest level any of ``names`` reaches over each sample's span, and whether the hole's
    log writes every one of them; NaN where the log writes none of them or the sample lies beyond
    what the log covers. A blank cell of a written column does not reach any level."""

    level = np.full(len(samples), np.nan)
    complete = np.zeros(len(samples), bool)
    if features.empty or "hole_id" not in features or not names:
        return level, complete
    for hole, rows in samples.groupby("hole_id", sort=False):
        logged = features[features.hole_id.astype(str) == hole]
        if logged.empty:
            continue
        written = set(logged.feature) & set(names)
        if not written:
            continue
        top, bottom = float(logged.from_m.min()), float(logged.to_m.max())
        wanted = logged[logged.feature.isin(written)]
        f, t = wanted.from_m.to_numpy(float), wanted.to_m.to_numpy(float)
        value = wanted.intensity.to_numpy(float)
        for i, a, b in zip(rows.index, rows.from_m, rows.to_m, strict=True):
            if b <= top or a >= bottom:
                continue
            overlap = (f < b) & (t > a)
            level[i] = float(value[overlap].max()) if overlap.any() else 0.0
            complete[i] = written == set(names)
    return level, complete


def _element(composites: pd.DataFrame, samples: pd.DataFrame, element: str) -> np.ndarray:
    """The reference-scale composite of ``element`` holding each sample's centre, NaN where none
    does or it lies below detection."""

    out = np.full(len(samples), np.nan)
    if composites.empty or "element" not in composites:
        return out
    rows = composites[composites.element.astype(str) == element]
    if rows.empty:
        return out
    rows = rows[~rows.censored.astype(bool)]
    for hole, chosen in samples.groupby("hole_id", sort=False):
        mine = rows[rows.hole_id.astype(str) == hole].sort_values("from_m")
        if mine.empty:
            continue
        f, t = mine.from_m.to_numpy(float), mine.to_m.to_numpy(float)
        value = mine.value_ppm.to_numpy(float)
        depth = chosen.depth_m.to_numpy(float)
        k = np.searchsorted(f, depth, side="right") - 1
        ok = (k >= 0) & (depth < t[np.clip(k, 0, len(t) - 1)])
        out[chosen.index[ok]] = value[k[ok]]
    return out


def _rank(a: np.ndarray, b: np.ndarray, minimum: int) -> tuple[int, float]:
    ok = np.isfinite(a) & np.isfinite(b)
    n = int(ok.sum())
    if n < minimum or np.ptp(a[ok]) == 0 or np.ptp(b[ok]) == 0:
        return n, np.nan
    return n, float(pd.Series(a[ok]).rank().corr(pd.Series(b[ok]).rank()))


def _cell_units(samples: pd.DataFrame, one: ModelSeries, state: np.ndarray) -> pd.DataFrame:
    """The units the AUC counts: one row per hole and model cell the log judges inside the
    depth of investigation, with the cell's ``value``, its model ``part`` and whether the log
    explains the model there (``positive``, where any of its samples is explained).

    A model gives every sample inside one of its cells that cell's value, so a 25 m cell
    crossed by 2 m samples would otherwise enter a dozen times as if each sample were a new
    observation. A cell is a run of a hole's consecutive samples that one model part gives one
    value; two neighbouring cells holding exactly the same value merge, which loses nothing,
    since they would tie. ``samples`` run hole after hole and down each hole
    (:func:`hole_samples`).
    """

    hole = samples.hole_id.astype(str).to_numpy()
    part, value = one.part.astype(str), np.asarray(one.value, dtype=float)
    first = np.ones(len(value), dtype=bool)
    first[1:] = (hole[1:] != hole[:-1]) | (part[1:] != part[:-1]) | (value[1:] != value[:-1])
    judged = one.inside & np.isfinite(value) & (state < 2)
    rows = pd.DataFrame(
        {
            "cell": np.cumsum(first)[judged],
            "hole_id": hole[judged],
            "part": part[judged],
            "value": value[judged],
            "positive": state[judged] == 0,
        }
    )
    return (
        rows.groupby("cell", sort=True)
        .agg(
            hole_id=("hole_id", "first"),
            part=("part", "first"),
            value=("value", "first"),
            positive=("positive", "any"),
        )
        .reset_index(drop=True)
    )


def _skill(units: pd.DataFrame) -> dict[str, object]:
    """The counts behind a comparison's AUC and, where enough holes hold both classes, the AUC
    of every hole together and within holes, each with its interval.

    The AUC is how often the model is higher in a cell the log explains than in one it rules
    out (Mann-Whitney, ties counting half): 0.5 is no skill, 1 a perfect ordering. A cell is
    set only against cells of its own model part. Separate inversions (two magnetic blocks, two
    IP lines) each have their own scale, so a value from one says nothing about a value from
    another: across them the score would measure which model a hole lies in. Within holes a
    cell is set only against cells of its own hole as well.
    """

    positive = units.positive.to_numpy(dtype=bool)
    hole = units.hole_id.to_numpy(dtype=object)
    part = units.part.to_numpy(dtype=object)
    in_hole = np.array([f"{p}|{h}" for p, h in zip(part, hole, strict=True)], dtype=object)
    # A hole holds both classes where one model part gives it a cell of each.
    mixed = {
        h
        for h, group in zip(hole, in_hole, strict=True)
        if positive[in_hole == group].any() and not positive[in_hole == group].all()
    }
    row: dict[str, object] = {
        "holes": len(set(hole)),
        "holes_with_both_classes": len(mixed),
        "positive_units": int(positive.sum()),
        "negative_units": int((~positive).sum()),
    }
    for name, groups in (("auc", part), ("within_hole_auc", in_hole)):
        found = (
            grouped_auc_interval(
                units.value.to_numpy(dtype=float),
                positive,
                groups,
                hole,
                draws=int(AUC_BOOTSTRAP["draws"]),
                seed=int(AUC_BOOTSTRAP["seed"]),
                confidence=AUC_BOOTSTRAP["confidence"],
            )
            if len(mixed) >= MINIMUM_HOLES_WITH_BOTH
            else {"auc": None, "interval": None}
        )
        low, high = found["interval"] or (np.nan, np.nan)
        row[name] = np.nan if found["auc"] is None else found["auc"]
        row[f"{name}_low"], row[f"{name}_high"] = low, high
    return row


def _logged_text(features: pd.DataFrame, hole: str, top: float, bottom: float) -> str:
    if features.empty or "hole_id" not in features:
        return ""
    rows = features[
        (features.hole_id.astype(str) == hole)
        & (features.from_m.astype(float) < bottom)
        & (features.to_m.astype(float) > top)
        & (features.intensity.astype(float) >= 1)
    ]
    if rows.empty:
        return ""
    peak = rows.groupby("feature").intensity.max().sort_values(ascending=False)
    return ", ".join(f"{name} {int(level)}" for name, level in peak.head(6).items())


def check_holes(
    samples: pd.DataFrame,
    series: list[ModelSeries],
    features: pd.DataFrame,
    composites: pd.DataFrame,
    settings: CheckSettings,
) -> dict[str, pd.DataFrame]:
    """The check's tables: ``samples`` (every model value along every hole), ``comparisons`` (per
    hole, comparison and model source: the pairs and rank correlations inside the depth of
    investigation and the model cells the log explains and rules out there), ``skill`` (per
    comparison and model source, those cells counted over every hole, the holes holding both
    kinds and, where they are enough, the AUC of every hole's cells together, each set only
    against cells of its own model, and the AUC within each hole, which asks whether the model
    finds the logged depths of a hole rather than which holes are logged, each with its
    interval over resampled holes; :func:`_skill`), ``intersections`` and ``logged_zones``.
    ``samples`` are :func:`hole_samples`' and keep its order."""

    long, rows, crossings, zones, pooled = [], [], [], [], []
    for one in series:
        long.append(
            samples[["hole_id", "depth_m", "easting", "northing", "elevation_m"]].assign(
                quantity=one.quantity,
                source=one.source,
                part=one.part,
                value=one.value,
                doi_index=one.doi,
                inside_doi=one.inside,
                threshold=one.threshold,
            )[np.isfinite(one.value)]
        )
    for comparison in settings.comparisons:
        level, complete = _logged(features, samples, comparison.features)
        elements = {name: _element(composites, samples, name) for name in comparison.elements}
        # What the log says at each sample: 0 explained, 1 not explained, 2 not logged.
        state = np.full(len(samples), 2)
        if comparison.features:
            state[complete & np.isfinite(level)] = 1
            state[np.isfinite(level) & (level >= comparison.level)] = 0
        for one in (s for s in series if s.quantity == comparison.quantity):
            limit = (
                np.full(len(samples), comparison.threshold)
                if comparison.threshold is not None
                else one.threshold
            )
            units = _cell_units(samples, one, state)
            pooled.append(
                {
                    "comparison": comparison.name,
                    "quantity": comparison.quantity,
                    "source": one.source,
                    **_skill(units),
                }
            )
            for hole, picked in samples.groupby("hole_id", sort=False):
                hole = str(hole)
                i = picked.index.to_numpy()
                value, inside = one.value[i], one.inside[i]
                if not np.isfinite(value).any():
                    continue
                kept = np.where(inside, value, np.nan)
                row: dict[str, object] = {
                    "hole_id": hole,
                    "comparison": comparison.name,
                    "quantity": comparison.quantity,
                    "source": one.source,
                    "parts": ", ".join(sorted({str(p) for p in one.part[i] if p})),
                    "samples": int(np.isfinite(value).sum()),
                    "inside_doi": int((np.isfinite(value) & inside).sum()),
                }
                row["logged_pairs"], row["rank_vs_logged"] = _rank(
                    kept, level[i], settings.minimum_pairs
                )
                for name, measured in elements.items():
                    row[f"{name}_pairs"], row[f"rank_vs_{name}"] = _rank(
                        kept, measured[i], settings.minimum_pairs
                    )
                explained = units.positive[units.hole_id == hole]
                row["positive_units"] = int(explained.sum())
                row["negative_units"] = int((~explained).sum())
                rows.append(row)
                half = settings.step_m / 2
                depth = picked.depth_m.to_numpy(float)
                length = float(picked.to_m.max())
                # Below its depth of investigation a model's value is mostly its smoothing, so
                # only samples inside it can be judged against the log.
                above = inside & np.isfinite(value) & np.isfinite(limit[i]) & (value >= limit[i])
                known = level[i]
                agreement = ensemble_agreement(
                    None if one.members is None else one.members[:, i], limit[i]
                )
                for code, verdict in enumerate(INTERSECTION_VERDICTS):
                    for top, bottom in runs_of(above & (state[i] == code), depth):
                        span = (depth >= top) & (depth <= bottom)
                        a, b = max(0.0, top - half), min(length, bottom + half)
                        logged_here = known[span]
                        crossings.append(
                            {
                                "hole_id": hole,
                                "comparison": comparison.name,
                                "quantity": comparison.quantity,
                                "source": one.source,
                                "part": ", ".join(sorted({str(p) for p in one.part[i][span] if p})),
                                "from_m": a,
                                "to_m": b,
                                "peak": float(np.nanmax(value[span])),
                                "threshold": float(np.nanmin(limit[i][span])),
                                "inside_doi": float(inside[span].mean()),
                                "logged_level": float(np.nanmax(logged_here))
                                if np.isfinite(logged_here).any()
                                else np.nan,
                                "logged": _logged_text(features, hole, a, b),
                                **{
                                    f"{name}_mean_ppm": float(np.nanmean(measured[i][span]))
                                    if np.isfinite(measured[i][span]).any()
                                    else np.nan
                                    for name, measured in elements.items()
                                },
                                "ensemble_agreement": float(np.nanmean(agreement[span]))
                                if np.isfinite(agreement[span]).any()
                                else np.nan,
                                "verdict": verdict,
                            }
                        )
                if not comparison.features or not np.isfinite(limit[i]).any():
                    continue
                strong = np.isfinite(level[i]) & (level[i] >= comparison.level)
                for top, bottom in runs_of(strong, depth):
                    span = (depth >= top) & (depth <= bottom)
                    v, ins, lim = value[span], inside[span], limit[i][span]
                    hit = np.isfinite(v) & np.isfinite(lim) & (v >= lim)
                    if not np.isfinite(v).any():
                        verdict = "outside_model"
                    elif (hit & ins).any():
                        verdict = "seen"
                    elif not (np.isfinite(v) & ins).any() or hit.any():
                        verdict = "beyond_doi"
                    else:
                        verdict = "missed"
                    zones.append(
                        {
                            "hole_id": hole,
                            "comparison": comparison.name,
                            "quantity": comparison.quantity,
                            "source": one.source,
                            "from_m": max(0.0, top - half),
                            "to_m": min(length, bottom + half),
                            "logged_level": float(np.nanmax(level[i][span])),
                            "model_peak": float(np.nanmax(v)) if np.isfinite(v).any() else np.nan,
                            "threshold": float(np.nanmin(lim))
                            if np.isfinite(lim).any()
                            else np.nan,
                            "inside_doi": float(ins[np.isfinite(v)].mean())
                            if np.isfinite(v).any()
                            else 0.0,
                            "verdict": verdict,
                        }
                    )
    return {
        "samples": pd.concat(long, ignore_index=True) if long else pd.DataFrame(),
        "comparisons": pd.DataFrame(rows),
        "skill": pd.DataFrame(pooled),
        "intersections": pd.DataFrame(crossings),
        "logged_zones": pd.DataFrame(zones),
    }
