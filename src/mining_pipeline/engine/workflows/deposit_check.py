"""``drilling.deposit-check``: the drafted deposit-model likelihoods against what the holes of a
``drilling.database`` run went through.

The workflow only orchestrates. The licence's hypotheses are compiled from the catalogue
(``deposit_models.load_licence``); the holes' levels, the fences and the verdicts are
``core.drilling.deposit_check``'s; the outputs ``products.deposit_check``'s. It reads whatever
database run it is given, so a new run with new holes is checked without a change here. With a
finished ``interpretation.deposit-hypotheses`` run it also checks each hole against the area
holding its collar and every body its trace crosses, through the body's own cells where the run
wrote them and through the prism around a body that records none (``crossings.body_crossings``,
the stretches in ``tables/body_crossings.csv``); without one, against the licence's priors.
Every model is also set against a uniform reference and the null (the other holes' level
histograms) over the holes in the order they were finished (``deposit_check.reference_check``).
Barren ground scores the host rock and the intrusion bands as the deposit-hypotheses run scored
them (``HypothesesRun.barren_rows``: the licence's own mapped shares where the run took them).

Where the specification declares ``historical``, the licence's historical holes are read beside
the database run's (``historical_check``: placed as the named drill specifications place them,
their rock descriptions classed and their assays judged by method) and tested alike; each keeps
``campaign`` historical, and a hole that could not be tested is reported with the reason.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
from pydantic import Field

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.drilling.crossings import TRACE_STEP_M
from mining_pipeline.core.drilling.deposit_check import CheckSettings
from mining_pipeline.core.drilling.historical_check import HistoricalHoles
from mining_pipeline.products.sheet_package import ProvenanceRegister

__all__ = ["OPERATION", "DepositCheckSpec", "execute", "reference_readings", "source_paths"]

OPERATION = "drilling.deposit-check"


class DepositCheckSpec(CheckSettings):
    """The native specification: the licence's hypotheses (``deposit_models`` form), what the
    check reads and how it judges (``deposit_check.CheckSettings``), the licence's historical
    holes where it has any (``historical_check.HistoricalHoles``), and the ``archive_root`` and
    ``provenance`` of the Sources (``sheet_package.PresentationSpec``)."""

    project: str = Field(min_length=1)
    epsg: int
    hypotheses: str = Field(min_length=1)
    historical: HistoricalHoles | None = None
    archive_root: str | None = None
    provenance: tuple[ProvenanceRegister, ...] = ()
    # The processing standard's values this licence changes, each with its reason
    # (``processing_standard.lay_standard``).
    standard_exceptions: dict[str, str] = Field(default_factory=dict)


def _drilled(collars: pd.DataFrame) -> dict[str, float]:
    """Each hole's drilled length where its collar records one."""

    return {
        str(hole): float(length)
        for hole, length in zip(collars.hole_id, collars.length_m, strict=True)
        if pd.notna(length)
    }


def _rocks(database, depths: dict[str, float], spec: DepositCheckSpec) -> pd.DataFrame:
    """Each hole's rock (``deposit_check.classify_rocks``): its log first where the database run
    wrote one (``Logged_Rock_Intervals``), the classes of its chemistry composites elsewhere,
    every stretch clipped to its hole's drilled depth."""

    from mining_pipeline.core.drilling import deposit_check as check
    from mining_pipeline.core.drilling.database_run import LOGGED_ROCK

    classes = database.table("pXRF_Rock_Classes")
    written = (database.folder / "csv" / f"{LOGGED_ROCK}.csv").is_file()
    logged = database.table(LOGGED_ROCK) if written else None
    if not len(classes) and (logged is None or not len(logged)):
        return pd.DataFrame(columns=list(check.ROCK_COLUMNS))
    if logged is not None and not len(logged):
        logged = pd.DataFrame(columns=["hole_id", "from_m", "to_m", "code", "conflict"])
    return check.classify_rocks(
        classes.assign(hole_id=classes.hole_id.astype(str)) if len(classes) else classes,
        spec.rock_units,
        logged=logged,
        depths=depths,
        inferred=not spec.logged_rock_only,
    )


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The licence's hypotheses, the catalogue and mineral-systems library behind them, the
    historical holes' drill specifications and the files they read, and the governance
    records."""

    from mining_pipeline.core.drilling.historical_check import historical_sources
    from mining_pipeline.engine.workflows import deposit_hypotheses

    found = deposit_hypotheses.source_paths(
        {key: value for key, value in spec.items() if key != "historical"} | {"detail_areas": []},
        base,
    )
    if spec.get("historical"):
        declared = HistoricalHoles.model_validate(spec["historical"])
        found += [path for path in historical_sources(declared, base) if path.exists()]
    return list(dict.fromkeys(found))


def reference_readings(database, unusable) -> tuple[pd.DataFrame, str | None]:
    """The database run's core pXRF readings on its reference scale, without the ``unusable``
    elements, and the name of that scale (``None`` where the run holds none)."""

    columns = ["hole_id", "depth_m", "element", "value_ppm", "censored", "detection_limit_ppm"]
    frame = database.reference_series(columns)
    if frame is None:
        return pd.DataFrame(), None
    frame = frame[~frame["element"].isin(unusable)]
    return frame[columns].reset_index(drop=True), database.reference


def _predictions(
    collars: pd.DataFrame, run, epsg: int
) -> tuple[dict[str, list[tuple[str, str, Any]]], pd.DataFrame]:
    """Each hole's area and the bodies its trace crosses, and every stretch of a hole inside a
    body with how it was read (``crossings.body_crossings``): through the body's own cells
    where the run wrote them, else through the prism around it."""

    import shapely

    from mining_pipeline.core.drilling.crossings import bodies_crossed, body_crossings, hole_samples

    for name, layer in (("areas", run.areas), ("bodies", run.bodies)):
        if len(layer) and layer.crs is not None and layer.crs.to_epsg() != epsg:
            raise ValueError(f"{run.run_id}'s {name} are in {layer.crs}, not EPSG:{epsg}")
    found: dict[str, list[tuple[str, str, Any]]] = {str(hole): [] for hole in collars.hole_id}
    for hole, east, north in zip(
        collars.hole_id.astype(str),
        collars.easting.to_numpy(float),
        collars.northing.to_numpy(float),
        strict=True,
    ):
        point = shapely.Point(east, north)
        for name, shape in zip(run.areas["target"].astype(str), run.areas.geometry, strict=True):
            if shape.contains(point):
                found[hole].append(("area", name, name))
    samples = hole_samples(collars, TRACE_STEP_M)
    ground = dict(zip(collars.hole_id.astype(str), collars.elevation_m.astype(float), strict=True))
    crossings = body_crossings(samples, ground, run.bodies, run.body_cells)
    for hole, names in bodies_crossed(crossings).items():
        found[hole] += [("body", name, name) for name in names]
    return found, crossings


def _crossing_record(run, crossings: pd.DataFrame) -> dict[str, Any]:
    """How the run's bodies were read against the holes: the stretches crossed through cells and
    through prisms, and the bodies that record no cells, read as prisms."""

    from mining_pipeline.core.drilling.crossings import crossing_counts

    return {
        "basis": "a hole crosses a body where its straight trace passes through the body's own "
        "cells (the deposit-hypotheses run's body cells), each stretch from the top of its first "
        f"{TRACE_STEP_M:g} m sample inside to the base of its last; a body that records no cells "
        "is read as the prism of its plan footprint between its top and base below the collar",
        **crossing_counts(run.bodies, run.body_cells, crossings),
    }


def execute(
    spec_path: Path, output: Path, *, database_run: Path, hypotheses_run: Path | None = None
) -> dict[str, Any]:
    """Check the catalogue's likelihoods against every hole of ``database_run`` and write the
    outputs into ``output``."""

    from mining_pipeline.core.drilling import deposit_check as check
    from mining_pipeline.core.drilling.database_run import read_run
    from mining_pipeline.core.drilling.historical_check import (
        CAMPAIGN,
        judged_assays,
        read_historical,
    )
    from mining_pipeline.core.drilling.log_review import REVIEW_TABLE, statuses
    from mining_pipeline.core.interpretation.deposit_models import load_licence
    from mining_pipeline.core.processing_standard import read_specification
    from mining_pipeline.core.remote_sensing.mineral_systems import load_library
    from mining_pipeline.engine.workflows.package_layers import package_lineage
    from mining_pipeline.products import deposit_check as product
    from mining_pipeline.products.deposit_hypotheses import read_results

    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = DepositCheckSpec.model_validate(read_specification(spec_path, OPERATION))
    compiled = load_licence(beside(spec.hypotheses, base))
    catalogue = Path(compiled.paths["catalogue"])
    library = load_library(beside(compiled.catalogue.mineral_systems, catalogue.parent))
    unknown = sorted(set(spec.alteration.groups) - set(library.groups))
    if unknown:
        raise ValueError(
            f"the alteration names groups the mineral-systems library lacks: {unknown}"
        )
    run = read_results(Path(hypotheses_run)) if hypotheses_run is not None else None
    if run is not None:
        run.check_licence(compiled)
        compiled = run.scored_as(compiled)
    database = read_run(Path(database_run))
    collars = database.table("Collars")
    collars = collars.assign(hole_id=collars.hole_id.astype(str), campaign=CAMPAIGN["recent"])
    order, order_basis = check.drilling_order(collars)
    historical = record = None
    if spec.historical is not None:
        historical = read_historical(spec.historical, base=base, epsg=spec.epsg)
        record = historical.record(spec.historical)
    if historical is not None and len(historical.collars):
        clash = sorted(set(historical.collars.hole_id) & set(collars.hole_id))
        if clash:
            raise ValueError(f"historical holes share the database run's hole ids {clash}")
        collars = pd.concat([collars, historical.collars], ignore_index=True)
        # The register records no finish date, and every historical hole was drilled before
        # the database run's, so they come first, in the order of their numbers.
        order = [*historical.collars.hole_id.astype(str), *order]
        order_basis = (
            "the historical register's holes first, by their numbers (the register records no "
            f"finish date and they predate the database run's holes); then {order_basis}"
        )
    holes = list(collars.hole_id)
    depths = _drilled(collars)
    rocks = _rocks(database, depths, spec)
    features = database.table("Log_Features")
    features = (
        features.assign(hole_id=features.hole_id.astype(str))
        if len(features)
        else pd.DataFrame(columns=["hole_id", "from_m", "to_m", "feature", "intensity"])
    )
    systems = {
        key: (tuple(library.systems[key].groups), library.systems[key].minimum_groups)
        for key in compiled.systems
    }
    intervals = check.system_intervals(
        features, spec.alteration, systems, per_interval=spec.interval_availability
    )
    suites = {element for elements in compiled.suites.values() for element in elements}
    readings, reference = reference_readings(database, set(spec.geochemistry.unusable))
    readings = readings[readings["element"].isin(suites)] if len(readings) else readings
    fences = check.fences(readings, spec.geochemistry.unusable) if len(readings) else pd.DataFrame()
    population = f"core pXRF on the {reference} scale"
    judged = (
        check.judge_readings(readings, fences, population)
        if len(readings)
        else pd.DataFrame(columns=["hole_id", "element", "population", "anomalous"])
    )
    fences = fences.assign(population=population) if len(fences) else fences
    old: set[str] = set()
    if historical is not None and spec.historical is not None:
        old = set(historical.collars.hole_id.astype(str))
        rocks = pd.concat([rocks, historical.rocks], ignore_index=True)
        assays = historical.readings[historical.readings["element"].isin(suites)]
        old_fences, old_judged = judged_assays(assays, spec.historical.fences)
        fences = pd.concat([fences, old_fences], ignore_index=True)
        judged = pd.concat([judged, old_judged], ignore_index=True)
    # A run written before the review table existed holds none: every log it read is unknown.
    reviews = statuses(database.table(REVIEW_TABLE), holes)
    evidence = {
        hole: check.hole_evidence(
            hole,
            rocks=rocks,
            features=features,
            intervals=intervals,
            judged=judged,
            settings=spec,
            compiled=compiled,
            unusable=() if hole in old else None,
            drilled_m=depths.get(hole),
            log_review=None if hole in old else reviews[hole],
        )
        for hole in holes
    }
    sources = {
        hole: [("licence priors", "licence priors", dict(compiled.model.priors))] for hole in holes
    }
    crossings = crossing = None
    if run is not None:
        predictions, crossings = _predictions(collars, run, spec.epsg)
        crossing = _crossing_record(run, crossings)
        for hole, tested in predictions.items():
            sources[hole] += [(kind, name, run.posteriors(target)) for kind, name, target in tested]
    comparisons = []
    for hole in holes:
        for kind, name, prediction in sources[hole]:
            summary, rows = check.compare(evidence[hole], prediction, compiled, spec.verdicts)
            comparisons.append((hole, kind, name, summary, rows))
    references = check.reference_check([evidence[hole] for hole in order], compiled)
    read = [Path(database_run)] + ([Path(hypotheses_run)] if hypotheses_run is not None else [])
    own = [spec_path, *source_paths(spec.model_dump(exclude={"provenance"}), base)]
    facts = product.write_check(
        Path(output),
        project=spec.project,
        epsg=spec.epsg,
        collars=collars,
        compiled=compiled,
        settings=spec,
        evidence=evidence,
        comparisons=comparisons,
        references=references,
        order_basis=order_basis,
        fences=fences,
        judged=judged,
        runs={"database_run": database.run_id, "hypotheses_run": run.run_id if run else None},
        provenance=package_lineage(spec, base, read, own),
        crossings=crossings,
        crossing=crossing,
        historical=(record, historical.holes) if historical is not None and record else None,
    )
    return {
        "holes": len(holes),
        **({"historical": record["holes"]} if record else {}),
        "predictions": facts["predictions"],
        "verdicts": facts["verdicts"],
        "falsified": facts["falsified"],
        **({"body_crossings": crossing} if crossing is not None else {}),
        "outputs": facts["outputs"],
        "qualification": product.QUALIFICATION,
    }
