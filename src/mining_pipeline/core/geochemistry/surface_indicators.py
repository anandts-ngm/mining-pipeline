"""Indicator kriging of surface geochemistry onto the columns of a voxel grid.

Each element is read from one declared population, a pXRF campaign population or a laboratory
assay population (``assay_populations``), named per element with the basis for choosing it. A
soil sample assayed by the laboratory and also read by pXRF is one observation of an element,
not two, and the two methods share no calibration, so one population speaks for each element
and methods are never mixed within one.

Each element's anomaly fence comes from its own population's values, readings below detection
entering as left-censored where their limits are known; the indicator interpolation then gives
each column the chance its soil exceeds that fence. Repeat readings and duplicates set the
measurement precision, and its misclassification variance at the fence is the floor of the
indicator nugget, so the interpolation never claims the data are more repeatable than their own
repeats. Columns the variogram says the data do not reach stay unsupported.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.geostatistics import Kind
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

__all__ = ["SurfaceSpec", "surface_indicators", "surface_source_paths"]

_KEY = r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$"


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SurfacePopulation(_Contract):
    """One population the surface stage reads: a pXRF campaign's or a laboratory assay one."""

    pxrf_spec: str | None = None
    assay_spec: str | None = None
    input_root: str
    population: str

    @model_validator(mode="after")
    def one_method(self) -> Self:
        if (self.pxrf_spec is None) == (self.assay_spec is None):
            raise ValueError("a surface population names one of pxrf_spec and assay_spec")
        return self


class SurfaceElement(_Contract):
    population: str
    basis: str = Field(min_length=1)


class SurfaceSpec(_Contract):
    """The ``surface`` block: its populations, and the one population each element is read from."""

    populations: dict[str, SurfacePopulation]
    elements: dict[str, SurfaceElement]
    minimum_detections: int = Field(gt=0)
    pairs_per_bin: int = Field(gt=0)
    lag_m: float = Field(gt=0)
    max_distance_m: float = Field(gt=0)
    variogram: Kind
    support_relative_variance: float = Field(gt=0)
    basis: str | None = None

    @model_validator(mode="before")
    @classmethod
    def declared_per_element(cls, data: Any) -> Any:
        if isinstance(data, dict) and "pxrf_spec" in data:
            raise ValueError(
                "the surface block declares its populations under 'populations' and the one "
                "population each element is read from, with its basis, under 'elements'"
            )
        return data

    @model_validator(mode="after")
    def one_population_per_element(self) -> Self:
        import re

        if not self.elements:
            raise ValueError("the surface block declares no element")
        badly_named = sorted(key for key in self.populations if not re.match(_KEY, key))
        if badly_named:
            raise ValueError(f"surface population keys {badly_named} are not plain names")
        named = {item.population for item in self.elements.values()}
        undeclared = sorted(named - set(self.populations))
        if undeclared:
            raise ValueError(f"surface elements name undeclared population(s) {undeclared}")
        unused = sorted(set(self.populations) - named)
        if unused:
            raise ValueError(f"surface population(s) {unused} speak for no element")
        return self

    def elements_of(self, key: str) -> list[str]:
        return [element for element, item in self.elements.items() if item.population == key]


@dataclass
class _Population:
    """One population's stations of the elements it speaks for, in one shape for every method.

    ``observations`` has a row per station and element: ``value_ppm`` (none when censored),
    ``censored``, ``detection_limit_ppm`` and ``over_limit`` (the value is then a ceiling).
    ``pairs`` holds each element's repeat measurements of one sample as ``first`` and ``second``.
    """

    method: str
    observations: pd.DataFrame
    pairs: pd.DataFrame
    samples: pd.DataFrame
    tables: dict[str, pd.DataFrame]
    facts: dict[str, Any]


def surface_source_paths(spec: dict[str, Any], resolve: Callable[[Any], Path]) -> list[Path]:
    """Every file the ``surface`` block reads, its population specifications included."""

    from mining_pipeline.core.geochemistry.assay_populations import (
        assay_source_paths,
        load_assay_spec,
    )
    from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import load_spec
    from mining_pipeline.core.geochemistry.pxrf_campaign.ingest import campaign_source_paths

    plan = SurfaceSpec.model_validate(spec)
    found: list[Path] = []
    for declared in plan.populations.values():
        root = resolve(declared.input_root)
        if declared.pxrf_spec is not None:
            path = resolve(declared.pxrf_spec)
            campaign = load_spec(path, input_root=root)
            found.extend([path, *campaign_source_paths(campaign, {declared.population})])
        else:
            path = resolve(declared.assay_spec)
            assays = load_assay_spec(path, input_root=root)
            found.extend([path, *assay_source_paths(assays, [declared.population])])
    return found


def surface_indicators(
    spec: dict[str, Any], grid: VoxelGrid, *, resolve: Callable[[Any], Path]
) -> dict[str, Any]:
    """Per element: exceedance probability and support per grid column, plus every QC table.

    ``spec`` is the specification's ``surface`` block (:class:`SurfaceSpec`). Returns
    ``elements`` (every declared element, estimated or not), ``results`` (element -> probability
    and supported arrays shaped like the grid's columns, for the elements estimated),
    ``summary`` (``elements``: element -> report; ``populations``: population -> its facts),
    ``tables`` (name -> DataFrame, prefixed ``Surface_<population key>_`` for a population's
    own tables) and ``samples`` (population key -> its stations).
    """

    plan = SurfaceSpec.model_validate(spec)
    populations = {
        key: _population(declared, plan.elements_of(key), resolve)
        for key, declared in plan.populations.items()
    }
    tables = {
        f"Surface_{key}_{name}": table
        for key, population in populations.items()
        for name, table in population.tables.items()
    }
    xs, ys, _ = grid.centres()
    columns = np.column_stack([a.ravel() for a in np.meshgrid(xs, ys, indexing="ij")])
    results = {}
    reports = {}
    for element, declared in plan.elements.items():
        population = populations[declared.population]
        stations = population.observations[population.observations.element == element]
        pairs = population.pairs[population.pairs.element == element]
        result, report, element_tables = _indicator(element, stations, pairs, columns, plan)
        reports[element] = {
            "population": declared.population,
            "method": population.method,
            "basis": declared.basis,
            **report,
        }
        tables.update(element_tables)
        if result is not None:
            results[element] = {
                "probability": result["probability"].reshape(grid.shape[:2]),
                "supported": result["supported"].reshape(grid.shape[:2]),
            }
    return {
        "elements": list(plan.elements),
        "results": results,
        "summary": {
            "elements": reports,
            "populations": {key: population.facts for key, population in populations.items()},
        },
        "tables": tables,
        "samples": {key: population.samples for key, population in populations.items()},
    }


def _population(declared: SurfacePopulation, elements: list[str], resolve) -> _Population:
    if declared.pxrf_spec is not None:
        return _pxrf_population(declared, elements, resolve)
    return _assay_population(declared, elements, resolve)


def _pxrf_population(declared: SurfacePopulation, elements: list[str], resolve) -> _Population:
    from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import load_spec
    from mining_pipeline.core.geochemistry.pxrf_campaign.ingest import (
        certificates,
        read_population,
    )
    from mining_pipeline.core.geochemistry.pxrf_campaign.workflow import (
        aggregate_samples,
        quality_tables,
    )

    path = resolve(declared.pxrf_spec)
    campaign = load_spec(path, input_root=resolve(declared.input_root))
    population = next((p for p in campaign.populations if p.id == declared.population), None)
    if population is None:
        raise ValueError(f"the pXRF campaign has no population {declared.population!r}")
    unread = sorted(set(elements) - set(campaign.elements))
    if unread:
        raise ValueError(f"the pXRF campaign does not read {unread}")
    readings = read_population(campaign, population)
    samples = aggregate_samples(readings, campaign.elements)
    _, crm_table, blank_table, duplicate_table, insertion_table = quality_tables(
        readings, campaign, certificates(campaign)
    )
    observations = pd.concat(
        [
            pd.DataFrame(
                {
                    "sample_id": samples.sample_id,
                    "easting": samples.easting.astype(float),
                    "northing": samples.northing.astype(float),
                    "element": element,
                    "value_ppm": pd.to_numeric(samples[f"{element}_ppm"], errors="coerce"),
                    "censored": samples[f"{element}_raw"].astype(str).eq("<LOD"),
                    "detection_limit_ppm": pd.to_numeric(
                        samples[f"{element}_detection_limit_ppm"], errors="coerce"
                    ),
                    "over_limit": False,
                }
            )
            for element in elements
        ],
        ignore_index=True,
    )
    # Precision from field duplicates (resampled beside the original, so they carry the sampling
    # scatter too) and from stations read twice: the first two readings of each.
    keyed = readings.primary.readings[["reading_key", "canonical_sample_id"]]
    frames = []
    for element in elements:
        tidy = readings.primary.results[readings.primary.results.element == element]
        tidy = tidy.merge(keyed, on="reading_key")
        tidy = tidy[~tidy.censored & ~tidy.missing & tidy.concentration_ppm.notna()]
        repeats = (
            tidy.groupby("canonical_sample_id")["concentration_ppm"]
            .apply(lambda s: s.to_numpy()[:2] if len(s) >= 2 else None)
            .dropna()
        )
        duplicates = duplicate_table[duplicate_table.element == element][
            ["original_ppm", "duplicate_ppm"]
        ].dropna()
        frames.append(
            pd.DataFrame(
                {
                    "element": element,
                    "first": [p[0] for p in repeats] + duplicates.original_ppm.tolist(),
                    "second": [p[1] for p in repeats] + duplicates.duplicate_ppm.tolist(),
                }
            )
        )
    facts = {
        "kind": "pXRF",
        "campaign": str(path),
        "population": population.id,
        "name": population.name,
        "samples": len(samples),
        "instruments": sorted(set(readings.primary.readings.instrument.astype(str))),
    }
    return _Population(
        method="pXRF",
        observations=observations,
        pairs=pd.concat(frames, ignore_index=True),
        samples=samples,
        tables={
            "QC_CRM": crm_table,
            "QC_Blanks": blank_table,
            "QC_Duplicates": duplicate_table,
            "QC_Insertion": insertion_table,
            "Samples": samples,
        },
        facts=facts,
    )


def _assay_population(declared: SurfacePopulation, elements: list[str], resolve) -> _Population:
    from mining_pipeline.core.geochemistry.assay_populations import (
        load_assay_spec,
        read_assay_population,
    )

    spec = load_assay_spec(resolve(declared.assay_spec), input_root=resolve(declared.input_root))
    data = read_assay_population(spec, spec.population(declared.population))
    unread = sorted(set(elements) - set(data.facts["elements"]))
    if unread:
        raise ValueError(f"assay population {declared.population!r} reports no {unread}")
    pairs = data.pairs.dropna(subset=["original_ppm", "duplicate_ppm"])
    return _Population(
        method="laboratory assay",
        observations=data.observations[data.observations.element.isin(elements)],
        pairs=pd.DataFrame(
            {
                "element": pairs.element,
                "first": pairs.original_ppm.astype(float),
                "second": pairs.duplicate_ppm.astype(float),
            }
        ),
        samples=data.tables["Samples"],
        tables=data.tables,
        facts=data.facts,
    )


def _indicator(element: str, stations: pd.DataFrame, pairs: pd.DataFrame, columns, plan):
    """One element's indicator surface, its report and its tables, or why it has none."""

    from mining_pipeline.core.geochemistry import geochem
    from mining_pipeline.core.geochemistry.qc_controls import repeat_precision
    from mining_pipeline.core.geostatistics import (
        censored_indicator,
        cross_validate,
        experimental_variogram,
        fit_variogram,
        krige,
    )

    values = stations.value_ppm.to_numpy(float)
    censored = stations.censored.to_numpy(bool)
    limits = stations.detection_limit_ppm.to_numpy(float)
    over = stations.over_limit.to_numpy(bool)
    detected = ~censored & ~over & np.isfinite(values)
    # An over-range result is at least its ceiling. It ranks among the quartiles at that
    # ceiling, which leaves a quartile below the ceiling exact and one above it a lower bound,
    # but it is not a detection.
    ranked = values[(detected | over) & np.isfinite(values)]
    censored_limits = limits[censored]
    known_limits = bool(
        censored.any() and np.isfinite(censored_limits).all() and (censored_limits > 0).all()
    )
    fence, reason = geochem.background_fence(
        ranked, detection_limits=censored_limits if known_limits else ()
    )
    counts = {
        "stations": len(stations),
        "detected": int(detected.sum()),
        "below_detection": int(censored.sum()),
        "over_range": int(over.sum()),
    }
    if fence is None or detected.sum() < plan.minimum_detections:
        return (
            None,
            {"status": "unsupported", "reason": reason or "too few detections", **counts},
            {},
        )
    frame = pairs[["first", "second"]].reset_index(drop=True)
    frame.attrs["element"] = element
    precision = repeat_precision(frame, pairs_per_bin=plan.pairs_per_bin)
    indicator = censored_indicator(values, fence, detection_limits=limits, censored=censored)
    # An over-range result is only known to exceed its ceiling.
    indicator[over & ~(values > fence)] = np.nan
    keep = np.isfinite(indicator)
    xy = stations.loc[keep, ["easting", "northing"]].to_numpy(float)
    z = indicator[keep]
    noise = 0.0
    if precision is not None:
        flips = precision.misclassification(np.nan_to_num(values[keep], nan=0.0), fence)
        noise = float(np.mean(flips * (1.0 - flips)))
    experimental = experimental_variogram(
        xy, z, lag_m=plan.lag_m, max_distance_m=plan.max_distance_m
    )
    model = fit_variogram(experimental, kind=plan.variogram, nugget_floor=noise)
    estimate = krige(xy, z, columns, model)
    probability = np.clip(estimate.estimate, 0.0, 1.0)
    supported = estimate.relative_variance < plan.support_relative_variance
    cv = cross_validate(xy, z, model)
    basis = "Tukey upper fence of the log detected values"
    if known_limits:
        basis += (
            f", with {int(censored.sum())} results below detection left-censored at their limits"
        )
    report = {
        "status": "estimated",
        "fence_ppm": fence,
        "fence_basis": basis,
        **counts,
        "samples": int(keep.sum()),
        "above_fence": int(z.sum()),
        "variogram": {
            "kind": model.kind,
            "nugget": model.nugget,
            "sill": model.sill,
            "range_m": model.range_m,
            "nugget_floor_from_precision": noise,
        },
        "precision": {"pairs_available": len(frame), "status": "too few pairs"}
        if precision is None
        else {"s0_ppm": precision.s0_ppm, "k": precision.k, "pairs": precision.pairs},
        "loo_brier": float(np.mean((np.clip(cv.predicted, 0, 1) - cv.observed) ** 2)),
        "loo_brier_climatology": float(np.mean((z.mean() - z) ** 2)),
        "supported_columns_fraction": float(supported.mean()),
    }
    tables = {
        f"Surface_{element}_Indicator_CV": cv,
        f"Surface_{element}_Variogram": experimental,
    }
    return {"probability": probability, "supported": supported}, report, tables
