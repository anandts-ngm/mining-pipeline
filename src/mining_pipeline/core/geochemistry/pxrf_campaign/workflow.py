"""Sample-level screening and control assessment without mixing populations."""

import math
from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np
import pandas as pd

from mining_pipeline.core.geochemistry import geochem, pxrf_accuracy, qc_controls, verdicts
from mining_pipeline.core.geochemistry.elements import ELEMENT_SYMBOLS
from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import (
    CampaignSpec,
    instrument_models,
)
from mining_pipeline.core.geochemistry.pxrf_campaign.ingest import (
    PopulationReadings,
    certificates,
    read_population,
    source_record,
    table,
)
from mining_pipeline.core.geochemistry.pxrf_readers import CONTROL_KINDS


@dataclass
class CampaignData:
    spec: CampaignSpec
    populations: list[PopulationReadings]
    samples: pd.DataFrame
    readings: pd.DataFrame
    results: pd.DataFrame
    thresholds: pd.DataFrame
    controls: pd.DataFrame
    crm: pd.DataFrame
    blanks: pd.DataFrame
    duplicates: pd.DataFrame
    insertion: pd.DataFrame
    #: Each population's elements against the laboratory results of the same samples, one row
    #: per laboratory population, element and method (``pxrf_accuracy.judge_population``).
    laboratory_accuracy: pd.DataFrame
    #: Per population and element, whether those results support it (``passes``) and why; an
    #: element that does not pass is kept in every table but has no fence.
    element_gate: pd.DataFrame
    provenance: dict


def intake_elements(spec: CampaignSpec, populations) -> tuple[str, ...]:
    """The elements a campaign takes: its declared ``elements``, and with ``take_all_elements``
    every other element symbol its populations' readings report, alphabetically after them."""

    if not spec.take_all_elements:
        return tuple(spec.elements)
    reported = {
        str(element)
        for pop in populations
        for element in pop.primary.results.element.dropna().unique()
        if str(element) in ELEMENT_SYMBOLS
    }
    return (*spec.elements, *sorted(reported - set(spec.elements)))


def aggregate_samples(pop: PopulationReadings, elements: tuple[str, ...]):
    readings = pop.primary.screenable_readings
    readings = readings[readings.coordinate_source != "none"]
    rows = []
    for sample_id, group in readings.groupby("canonical_sample_id", sort=True):
        coordinates = group[["easting", "northing"]].to_numpy(dtype=float)
        if not np.isfinite(coordinates).all():
            raise ValueError(f"non-finite sample position: {sample_id}")
        if (
            np.linalg.norm(coordinates - coordinates[0], axis=1).max()
            > pop.spec.maximum_repeat_position_distance_m
        ):
            raise ValueError(f"conflicting repeat positions for {pop.spec.id}/{sample_id}")
        subset = pop.primary.results[pop.primary.results.reading_key.isin(group.reading_key)]
        row = {
            "population": pop.spec.id,
            "area": pop.spec.name,
            "sample_id": str(sample_id),
            "easting": float(coordinates[0, 0]),
            "northing": float(coordinates[0, 1]),
            "readings": len(group),
            "sample_id_recorded": bool(group.sample_id_recorded.all()),
            "instrument": "; ".join(sorted(group.instrument.astype(str).unique())),
            "reading_keys": ";".join(group.reading_key),
            "measured_at": "; ".join(sorted(group.measured_at.dropna().astype(str).unique())),
        }
        for element in elements:
            cell = subset[subset.element == element]
            detected = cell[~cell.censored & ~cell.missing & cell.concentration_ppm.notna()]
            value = float(detected.concentration_ppm.mean()) if len(detected) else None
            censored = bool(len(cell) and cell.censored.any() and detected.empty)
            limits = cell.detection_limit_ppm.dropna()
            row.update(
                {
                    f"{element}_ppm": value,
                    f"{element}_raw": "<LOD"
                    if censored
                    else None
                    if value is None
                    else f"{value:.8g}",
                    f"{element}_detection_limit_ppm": float(limits.mean()) if len(limits) else None,
                    f"{element}_detections": len(detected),
                    f"{element}_censored_readings": int(cell.censored.sum()),
                }
            )
        rows.append(row)
    return pd.DataFrame(
        rows,
        columns=list(rows[0])
        if rows
        else ["population", "area", "sample_id", "easting", "northing", "readings"],
    )


def sample_values(samples: pd.DataFrame) -> pd.DataFrame:
    """The wide sample table (:func:`aggregate_samples`, screened) as one row per sample and
    element it reports: ``population``, ``sample_id``, ``easting``, ``northing``, ``element``,
    ``value_ppm`` (empty below detection), ``censored``, ``limit_ppm``, ``over_range`` (no
    pXRF reading is over range) and ``anomalous``, the
    verdict :func:`screen_samples` wrote: true, false, or missing where the fence could not
    judge the sample.

    An element the sample has no reading of is left out, not written as below detection.
    """

    elements = [
        column[: -len("_ppm")]
        for column in samples.columns
        if column.endswith("_ppm") and f"{column[: -len('_ppm')]}_raw" in samples
    ]
    frames = []
    for element in elements:
        censored = samples[f"{element}_raw"].astype("string").eq("<LOD").fillna(False).astype(bool)
        value = pd.to_numeric(samples[f"{element}_ppm"], errors="coerce")
        limit = pd.to_numeric(
            samples.get(f"{element}_detection_limit_ppm", pd.Series(np.nan, samples.index)),
            errors="coerce",
        )
        anomalous = verdicts.written_verdicts(
            samples.get(f"{element}_anomalous", pd.Series(pd.NA, samples.index))
        )
        reported = (value.notna() | censored).to_numpy()
        frames.append(
            pd.DataFrame(
                {
                    "population": samples.population.astype(str),
                    "sample_id": samples.sample_id.astype(str),
                    "easting": samples.easting.astype(float),
                    "northing": samples.northing.astype(float),
                    "element": element,
                    "value_ppm": value.where(~censored),
                    "censored": censored,
                    "limit_ppm": limit,
                    "over_range": False,
                    "anomalous": anomalous,
                }
            )[reported]
        )
    columns = [
        "population", "sample_id", "easting", "northing", "element", "value_ppm", "censored",
        "limit_ppm", "over_range", "anomalous",
    ]  # fmt: skip
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=columns)


#: What stands in for a detection limit the instrument did not record (:func:`smallest_detected`).
STAND_IN_LIMIT = "smallest detected value of the population's samples"


def smallest_detected(values) -> float:
    """The limit taken for a pXRF result the instrument wrote only as ``<LOD``: the smallest
    value detected among the population's samples, the lowest level the instrument is seen to
    resolve in that medium; NaN where none is detected."""

    values = pd.to_numeric(pd.Series(values, dtype=float), errors="coerce")
    positive = values[values > 0]
    return float(positive.min()) if len(positive) else math.nan


def screen_samples(
    samples,
    elements,
    population,
    held_out: Mapping[str, str] | None = None,
    rule: geochem.FenceRule = geochem.FenceRule(),
    below_limit_judged: bool = False,
):
    """Each element's fence (``rule``) over the population's sample values, and each sample's
    flag against it (``verdicts.screen``). An element in ``held_out`` (element: why) gets no
    fence and that reason, so no sample is anomalous in it.

    A sample read without detecting the element is flagged unknown, whatever its limit: the
    pXRF rule since the flags were first written. The laboratory rule would judge one whose
    recorded limit lies at or below the fence not above it (``below_limit_judged``); taking it
    for pXRF changes the populations' verdicts and awaits the owner's decision.

    A sample read without detecting the element (its ``<El>_raw`` is ``<LOD``) is part of the
    background the fence describes. It is counted under its recorded limit by the reverse
    Kaplan-Meier rule the laboratory populations are fenced by (``geochem.background_fence``
    with limits), so the fence is refused where the lower quartile lies below detection. A
    sample the element was never read in (no value and no ``<LOD``) is not counted.
    """

    held_out = held_out or {}
    rows = []
    for element in elements:
        values = pd.to_numeric(
            samples.get(f"{element}_ppm", pd.Series(dtype=float)), errors="coerce"
        )
        detected = values.dropna()
        raw = samples.get(f"{element}_raw", pd.Series(pd.NA, samples.index))
        below = raw.astype("string").eq("<LOD").fillna(False).astype(bool) & values.isna()
        limits = pd.to_numeric(
            samples.get(f"{element}_detection_limit_ppm", pd.Series(np.nan, samples.index)),
            errors="coerce",
        )[below]
        recorded = limits.notna() & (limits > 0)
        recorded_limits = limits.where(recorded).reindex(samples.index)
        # Leaving a sample with no recorded limit out would draw the quartiles from the upper
        # part of the background alone and set the fence low.
        limits = limits.where(recorded, smallest_detected(detected))
        if element in held_out:
            fence, reason = None, f"held out by the laboratory gate: {held_out[element]}"
        else:
            fence, reason = geochem.background_fence(
                detected, detection_limits=limits.dropna().to_numpy(float), rule=rule
            )
        samples[f"{element}_anomalous"] = verdicts.screen(
            values,
            fence,
            censored=below,
            limits=recorded_limits,
            below_limit_judged=below_limit_judged,
        ).array
        rows.append(
            {
                "population": population,
                "element": element,
                "samples": len(samples),
                "detections": len(detected),
                "below_detection": int(below.sum()),
                "limits_assumed": int((~recorded).sum()),
                "screenable": fence is not None,
                "threshold_ppm": fence,
                "max_ppm": float(detected.max()) if len(detected) else None,
                "reason": reason,
                "anomalies": int((values > fence).sum()) if fence is not None else 0,
            }
        )
    samples["anomalous_elements"] = (
        pd.Series(dtype=str)
        if samples.empty
        else samples.apply(
            lambda row: ";".join(
                e
                for e in elements
                if pd.notna(row[f"{e}_anomalous"]) and bool(row[f"{e}_anomalous"])
            ),
            axis=1,
        )
    )
    return pd.DataFrame(rows)


#: What a failed pXRF control does, as every sheet and table counting the controls says it.
#: :func:`process_campaign` judges the controls (:func:`quality_tables`) apart from the sample
#: means, the laboratory gate and the fences, and nothing reads the verdicts back into them;
#: tests/test_pxrf_campaign.py holds that a failing reference changes no sample, gate or fence.
CONTROL_EFFECT = (
    "A failed pXRF control excludes and down-weights no reading: the laboratory gate alone "
    "decides which pXRF elements are fenced, mapped and read as evidence, and the correlation "
    "it measured with the laboratory results sets how much a pXRF result counts as deposit "
    "evidence."
)


def quality_tables(pop: PopulationReadings, spec: CampaignSpec, certified, samples):
    """A population's controls judged: its reference materials against ±20 % of their certified
    values (``qc_controls.PXRF_BIAS_LIMIT``, never the certificates' laboratory windows), its
    blanks reading by reading for contamination (``qc_controls.blank_contamination``, above
    ``spec.blank_detection_multiple`` times the detection limit, or, where the instrument
    recorded none, times the element's :func:`smallest_detected` value among ``samples``, the
    population's sample table of :func:`aggregate_samples`), its duplicate pairs and its
    insertion rates."""

    readings, results = pop.qa.readings, pop.qa.results
    tidy = results.merge(
        readings[["reading_key", "code", "control_kind", "canonical_sample_id", "duplicate_of"]],
        on="reading_key",
    )
    tidy = tidy[tidy.element.isin(spec.elements)]
    controls = pop.qa.control_summary()
    measured = tidy[~tidy.censored & ~tidy.missing & tidy.concentration_ppm.notna()]
    crms = measured[measured.control_kind == "crm"].rename(
        columns={"concentration_ppm": "value_ppm"}
    )
    crm = (
        qc_controls.crm_assessment(
            crms, certified, bias_limit=qc_controls.PXRF_BIAS_LIMIT, certificate_windows=False
        )
        if len(crms)
        else pd.DataFrame(columns=["code", "element", "verdict"])
    )
    blank = tidy[tidy.control_kind == "blank"]
    recorded = pd.to_numeric(blank.detection_limit_ppm, errors="coerce")
    recorded = recorded.where(recorded > 0)
    stand_in = blank.element.map(
        {e: smallest_detected(samples.get(f"{e}_ppm", ())) for e in spec.elements}
    ).astype(float)
    limit = recorded.fillna(stand_in)
    censored, missing = blank.censored.astype(bool), blank.missing.astype(bool)
    detected = ~censored & ~missing & blank.concentration_ppm.notna()
    blank_frame = pd.DataFrame(
        {
            "reading_key": blank.reading_key,
            "sample_id": blank.canonical_sample_id,
            "code": blank.code,
            "element": blank.element,
            # A reading below detection carries its limit, as a laboratory result does.
            "value_ppm": blank.concentration_ppm.where(detected, limit.where(censored)),
            "censored": censored,
            "missing": missing,
            "lower_detection_ppm": limit,
            "detection_limit_basis": np.where(
                recorded.notna(), "recorded", np.where(stand_in.notna(), STAND_IN_LIMIT, "unknown")
            ),
        }
    )
    blanks = (
        qc_controls.blank_contamination(
            blank_frame, certified, detection_multiple=spec.blank_detection_multiple
        )
        if len(blank_frame)
        else pd.DataFrame(columns=[*blank_frame.columns, "verdict", "criterion"])
    )
    pairs = []
    for row in readings[readings.control_kind == "field_duplicate"].itertuples():
        parent = readings[
            (readings.canonical_sample_id == row.duplicate_of)
            & ~readings.control_kind.isin(CONTROL_KINDS)
        ]
        for element in spec.elements:
            a = measured[
                (measured.reading_key == row.reading_key) & (measured.element == element)
            ].concentration_ppm
            b = measured[
                measured.reading_key.isin(parent.reading_key) & (measured.element == element)
            ].concentration_ppm
            pairs.append(
                {
                    "original_id": row.duplicate_of,
                    "duplicate_id": row.canonical_sample_id,
                    "element": element,
                    "original_ppm": b.mean(),
                    "duplicate_ppm": a.mean(),
                }
            )
    duplicate_frame = pd.DataFrame(
        pairs, columns=["original_id", "duplicate_id", "element", "original_ppm", "duplicate_ppm"]
    )
    duplicates = qc_controls.duplicate_rpd(
        duplicate_frame,
        good_pct=spec.duplicate_good_pct,
        investigate_pct=spec.duplicate_investigate_pct,
    )
    counts = {
        str(kind): int(count)
        for kind, count in readings[readings.control_kind.isin(CONTROL_KINDS)]
        .control_kind.value_counts()
        .items()
    }
    for kind in ["crm", "blank", "field_duplicate"]:
        counts.setdefault(kind, 0)
    primaries = pop.qa.screenable_readings.canonical_sample_id.nunique()
    insertion = qc_controls.insertion_rate(primaries, counts, one_in=spec.controls_one_in)
    return controls, crm, blanks, duplicates, insertion


def recorded_serials(pop: PopulationReadings) -> set[str]:
    """The instrument serial numbers a population's readings record, routine and control."""

    serials: set[str] = set()
    for frame in (pop.primary.readings, pop.qa.readings):
        if "instrument_serial" in frame:
            serials |= {str(value).strip() for value in frame.instrument_serial.dropna()}
    return {serial for serial in serials if serial}


def laboratory_gates(
    spec: CampaignSpec,
    samples: Mapping[str, pd.DataFrame],
    serials: Mapping[str, set[str]],
    laboratory: pxrf_accuracy.Laboratory | None,
    elements: tuple[str, ...],
    *,
    rule: pxrf_accuracy.GateRule,
) -> dict[str, tuple[pd.DataFrame, pd.DataFrame, dict]]:
    """Each population of ``samples`` (its aggregated sample table) judged against the
    laboratory: its comparison, its gate and what the gate rests on.

    A population declaring ``laboratory_gate_from`` takes its source's verdicts, which
    ``samples`` must then hold too. Its readings and its source's must record the same
    instrument serial numbers where both record any; where either records none, both must
    declare the same instrument model, and the declaration's basis is the reason they are one
    instrument. The sample medium was checked when the campaign was loaded. A passing verdict
    is taken element by element only where the population's own detected values lie within
    the range of the source's paired pXRF values (``pxrf_accuracy.borrowed_gate``).
    """

    out: dict[str, tuple[pd.DataFrame, pd.DataFrame, dict]] = {}
    for population in spec.populations:
        if population.id not in samples or population.laboratory_gate_from is not None:
            continue
        compared, gate = pxrf_accuracy.judge_population(
            sample_values(samples[population.id]),
            laboratory,
            population.laboratory_populations,
            elements,
            rule=rule,
            pxrf_population=population.id,
        )
        out[population.id] = (compared, gate, {"laboratory_populations": list(
            population.laboratory_populations
        )})  # fmt: skip
    for population in spec.populations:
        declared = population.laboratory_gate_from
        if population.id not in samples or declared is None:
            continue
        source = spec.population(declared.population)
        if source.id not in out:
            raise ValueError(
                f"{population.id} borrows the laboratory gate of {source.id}, whose samples "
                "were not read"
            )
        mine, theirs = serials.get(population.id, set()), serials.get(source.id, set())
        if mine and theirs:
            if not mine <= theirs:
                raise ValueError(
                    f"{population.id} borrows the laboratory gate of {source.id}, but its "
                    f"readings record instrument serials {sorted(mine)} and those of "
                    f"{source.id} {sorted(theirs)}"
                )
            instrument = f"serial {', '.join(sorted(mine))}"
        else:
            models = instrument_models(population), instrument_models(source)
            if not all(models) or models[0] != models[1]:
                raise ValueError(
                    f"{population.id} borrows the laboratory gate of {source.id}, but no "
                    "serial number shows one instrument and their sources do not declare the "
                    "same instrument model"
                )
            instrument = f"model {', '.join(sorted(models[0]))}, no serial recorded on both"
        theirs_gate = out[source.id][1]
        gate = pxrf_accuracy.borrowed_gate(
            theirs_gate,
            sample_values(samples[population.id]),
            source_population=source.id,
            basis=declared.basis,
        ).assign(pxrf_population=population.id)
        compared = out[source.id][0].iloc[0:0]
        passing_there = set(theirs_gate.element[theirs_gate.passes.astype(bool)])
        out[population.id] = (compared, gate, {
            "laboratory_gate_from": source.id, "basis": declared.basis,
            "instrument": instrument, "medium": population.medium,
            "refused_beyond_the_source_range": sorted(
                str(e) for e in gate.element[~gate.passes.astype(bool)] if e in passing_there
            ),
        })  # fmt: skip
    return out


def process_campaign(
    spec: CampaignSpec,
    laboratory: pxrf_accuracy.Laboratory | None = None,
    *,
    rule: pxrf_accuracy.GateRule | None = None,
) -> CampaignData:
    """Every population read, averaged per sample, judged against the laboratory results of the
    same samples and fenced in the elements those results support.

    ``laboratory`` holds the results of the ``assays.process`` run that each population's
    ``laboratory_populations`` name; ``rule`` defaults to the processing standard's
    (``pxrf_accuracy.standard_rule``). A population naming laboratory populations is refused
    without them; one naming none has no element that passes, so none is fenced.
    """

    rule = rule or pxrf_accuracy.standard_rule()
    populations = [read_population(spec, pop) for pop in spec.populations]
    spec = spec.model_copy(update={"elements": intake_elements(spec, populations)})
    certified = certificates(spec)
    tables = {
        k: []
        for k in [
            "samples",
            "readings",
            "results",
            "thresholds",
            "controls",
            "crm",
            "blanks",
            "duplicates",
            "insertion",
            "laboratory_accuracy",
            "element_gate",
        ]
    }
    provenance = {
        "name": spec.name,
        "epsg": spec.epsg,
        "sources": [],
        "populations": {},
        "screening_basis": "one sample mean per population; detected repeat values only; "
        "an element is fenced only where the laboratory results of the same samples support it; "
        "a sample below detection is counted in the fence under its limit, or under the "
        "population's smallest detected value where no limit was recorded",
        "laboratory_gate": {
            "assay_run": laboratory.run_id if laboratory is not None else None,
            "rule": rule.model_dump(mode="json"),
            "r_interval_confidence": pxrf_accuracy.CONFIDENCE,
            "borrow_coverage": pxrf_accuracy.BORROW_COVERAGE,
        },
        "live_ai_provider_used": False,
    }
    aggregated = {pop.spec.id: aggregate_samples(pop, spec.elements) for pop in populations}
    gates = laboratory_gates(
        spec,
        aggregated,
        {pop.spec.id: recorded_serials(pop) for pop in populations},
        laboratory,
        spec.elements,
        rule=rule,
    )
    for pop in populations:
        samples = aggregated[pop.spec.id]
        compared, gate, gate_record = gates[pop.spec.id]
        held_out = {str(row.element): str(row.reason) for row in gate[~gate.passes].itertuples()}
        thresholds = screen_samples(
            samples, spec.elements, pop.spec.id, held_out, rule=spec.fence_rule
        )
        tables["laboratory_accuracy"].append(compared)
        tables["element_gate"].append(gate)
        tables["samples"].append(samples)
        tables["thresholds"].append(thresholds)
        tables["readings"].append(pop.primary.readings)
        tables["results"].append(pop.primary.results.assign(population=pop.spec.id))
        for name, frame in zip(
            ["controls", "crm", "blanks", "duplicates", "insertion"],
            quality_tables(pop, spec, certified, samples),
            strict=True,
        ):
            frame.insert(0, "population", pop.spec.id)
            tables[name].append(frame)
        provenance["sources"].extend(pop.sources)
        if pop.spec.reference_samples:
            reference = table(spec, pop.spec.reference_samples)
            fields = [c for c in pop.spec.reference_samples.columns if c.endswith("_ppm")]
            if not fields:
                raise ValueError("reference samples need at least one element_ppm column")
            joined = samples.merge(
                reference[["sample_id", *fields]],
                on="sample_id",
                suffixes=("", "_reference"),
                validate="one_to_one",
            )
            if joined.empty:
                raise ValueError(f"no reference samples matched {pop.spec.id}")
            for field in fields:
                if not np.allclose(
                    pd.to_numeric(joined[field]),
                    pd.to_numeric(joined[field + "_reference"], errors="raise"),
                    equal_nan=True,
                    rtol=1e-6,
                    atol=1e-6,
                ):
                    raise ValueError(f"reference concentrations disagree: {pop.spec.id}/{field}")
            provenance["sources"].append(
                source_record(
                    spec.resolve(pop.spec.reference_samples.path),
                    role="unit_reference",
                    matched_samples=len(joined),
                    fields=fields,
                )
            )
        field = pop.primary.screenable_readings
        provenance["populations"][pop.spec.id] = {
            "name": pop.spec.name,
            "readings": len(pop.primary.readings),
            "located_readings": pop.primary.georeferenced,
            "samples": len(samples),
            "unlocated_field_readings": int((field.coordinate_source == "none").sum()),
            "qa_readings": len(pop.qa.readings),
            "unclassified_readings": pop.primary.unclassified_readings,
            "control_basis": dict(pop.spec.control_basis),
            "missing_certificates": sorted(
                set(
                    pop.qa.readings.loc[pop.qa.readings.control_kind.isin(["crm", "blank"]), "code"]
                )
                - {r.code for r in certified}
            ),
            "anomalous_samples": int(samples.anomalous_elements.ne("").sum()),
            "gate_rests_on": gate_record,
            "elements_held_out": held_out,
            "unknown_scale_results": int(
                pop.primary.results.get("reported_unit", pd.Series(dtype=str))
                .astype(str)
                .str.contains("unverified|undeclared", regex=True)
                .sum()
            ),
        }
    if spec.certificates:
        provenance["sources"].append(
            source_record(spec.resolve(spec.certificates.path), role="certificates")
        )
    combined = {name: pd.concat(frames, ignore_index=True) for name, frames in tables.items()}
    return CampaignData(spec=spec, populations=populations, provenance=provenance, **combined)
