"""What the drilled holes went through in the geophysical models, set against their logs and core
pXRF.

No hole enters the inversions this reads, so the holes test the models. Each hole's trace is
sampled at the centre of every ``step_m`` of its length, and at each sample every model that
reaches it gives its value: the 3-D magnetic models susceptibility or magnetisation amplitude
(where several reach a sample, the one with the smallest cell), the 2.5-D IP section whose lateral
support reaches the sample and a 3-D IP model chargeability and resistivity. Each value carries
its depth-of-investigation index and is marked inside the depth of investigation where that index
is at most the declared level. An IP cell its inversion held at a bound is unknown, as in the
drill calculation.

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
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.drilling.hole_database import trace_points
from mining_pipeline.core.drilling.package_models import (
    MAGNETIC_DOI_FIELDS,
    IPLine,
    ip_columns,
    ip_pinned,
    ip_sample,
    runs_of,
    sample_cells,
)
from mining_pipeline.core.drilling.validation import within_group_auc

__all__ = [
    "INTERSECTION_VERDICTS",
    "ZONE_VERDICTS",
    "CheckSettings",
    "Comparison",
    "ModelSeries",
    "ensemble_agreement",
    "check_holes",
    "hole_samples",
    "magnetic_series",
    "ip_line_series",
    "ip_volume_series",
]

#: The sensitivity ensemble a magnetic model may carry (``core/magnetics/ensemble.py``).
ENSEMBLE = 9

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
    ``basis`` for them."""

    step_m: float = Field(2.0, gt=0)
    ip_lateral_support_m: float = Field(50.0, gt=0)
    ip_doi_threshold: float = Field(0.4, gt=0)
    magnetic_doi_threshold: float = Field(0.2, gt=0)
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


def hole_samples(collars: pd.DataFrame, step_m: float) -> pd.DataFrame:
    """The centre of every ``step_m`` of each hole's straight trace, with the span it stands
    for."""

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


def ip_line_series(
    lines: list[IPLine], points: np.ndarray, lateral_m: float, doi_level: float
) -> list[ModelSeries]:
    """Chargeability and resistivity of the 2.5-D sections at ``points``: each point reads the
    nearest section whose lateral support reaches it, chargeability on that section's own
    chargeable threshold."""

    pick, station, offset = ip_columns(lines, lateral_m, points[:, 0], points[:, 1])
    fields = ip_sample(lines, pick, station, offset, points[:, 2])
    charge = fields["chargeability_mv_v"]
    rho = fields["resistivity_ohm_m"]
    unknown = ip_pinned(lines, pick, charge, rho)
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
    return out


def ip_volume_series(
    path, points: np.ndarray, doi_level: float, metadata: dict
) -> list[ModelSeries]:
    """Chargeability and resistivity of a 3-D IP model at ``points``, read as the 2.5-D sections
    are: a cell its inversion held at a bound (``metadata``'s fit bounds) is unknown, and a value
    without a DOI index is not inside the depth of investigation. Chargeability is judged at the
    threshold the run recorded (``chargeable_threshold_mv_v``); a run that recorded none is
    judged, as a section is, at the 90th percentile of its in-core cells inside the DOI (of all of
    them where the model holds no DOI index)."""

    from mining_pipeline.core.ip.model_support import at_bound, member_bounds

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
            "charge": ("chargeability_mv_v",),
            "rho": ("resistivity_ohm_m",),
            "doi_ip": ("sensitivity_doi_ip_index", "doi_ip_index"),
            "doi_dc": ("sensitivity_doi_dc_index", "doi_dc_index"),
            "core": ("in_core",),
        },
        per_model=own_threshold,
    )["all"]
    recorded = metadata.get("chargeable_threshold_mv_v")
    chargeable = float(recorded) if recorded is not None else float(sampled["per_model"][0])
    charge, rho = sampled["charge"], sampled["rho"]
    bounds = member_bounds({"dc_fit": metadata.get("dc", {}), "ip_fit": metadata.get("ip", {})})
    unknown = np.zeros(len(points), bool)
    if bounds is not None:
        unknown = np.asarray(at_bound(rho, bounds.resistivity_ohm_m), bool) | np.asarray(
            at_bound(charge, bounds.chargeability_mv_v), bool
        )
    part = np.where(sampled["model"] >= 0, "IP_3D", "").astype(object)
    out = []
    for quantity, value, doi, limit in (
        ("chargeability_mv_v", charge, sampled["doi_ip"], chargeable),
        ("resistivity_ohm_m", rho, sampled["doi_dc"], np.nan),
    ):
        out.append(
            ModelSeries(
                quantity=quantity,
                source="IP 3-D",
                value=np.where(unknown, np.nan, value),
                doi=doi,
                inside=np.isfinite(doi) & (doi <= doi_level),
                threshold=np.full(len(points), limit, float),
                part=part,
            )
        )
    return out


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


def _auc(
    model: np.ndarray, state: np.ndarray, kept: np.ndarray, groups: np.ndarray
) -> tuple[int, int, float]:
    """How often the model is higher at a sample the log explains than at one it rules out
    (Mann-Whitney, ties counting half): 0.5 is no skill, 1 a perfect ordering. Counts positives
    and negatives among ``kept`` samples with a value.

    A sample is set only against samples of its own group. Separate inversions (two magnetic
    blocks, two IP lines) each have their own scale, so a value from one says nothing about a
    value from another: across them the score would measure which model a hole lies in.
    """

    ok = kept & np.isfinite(model) & (state < 2)
    labels = state[ok] == 0
    auc, _ = within_group_auc(model[ok], labels, groups[ok])
    return int(labels.sum()), int((~labels).sum()), np.nan if auc is None else auc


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
    hole, comparison and model source: the pairs, rank correlations and AUC inside the depth of
    investigation), ``skill`` (per comparison and model source, the AUC of every hole's samples
    together, each set only against samples of its own model, and the AUC within each hole, which
    asks whether the model finds the logged depths of a hole rather than which holes are logged),
    ``intersections`` and ``logged_zones``."""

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
            part = one.part.astype(str)
            positives, negatives, auc = _auc(one.value, state, one.inside, part)
            pooled.append(
                {
                    "comparison": comparison.name,
                    "quantity": comparison.quantity,
                    "source": one.source,
                    "positives": positives,
                    "negatives": negatives,
                    "auc": auc,
                    "within_hole_auc": _auc(
                        one.value,
                        state,
                        one.inside,
                        part + "|" + samples.hole_id.astype(str).to_numpy(),
                    )[2],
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
                row["positives"], row["negatives"], row["auc"] = _auc(
                    value, state[i], inside, part[i]
                )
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
