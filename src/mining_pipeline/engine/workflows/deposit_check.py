"""``drilling.deposit-check``: the drafted deposit-model likelihoods against what the holes of a
``drilling.database`` run went through.

The workflow only orchestrates. The licence's hypotheses are compiled from the catalogue
(``deposit_models.load_licence``); the holes' levels, the fences and the verdicts are
``core.drilling.deposit_check``'s; the outputs ``products.deposit_check``'s. It reads whatever
database run it is given, so a new run with new holes is checked without a change here. With a
finished ``interpretation.deposit-hypotheses`` run it also checks each hole against the area
holding its collar and every body its trace crosses, through the body's own cells where the run
wrote them and through the prism around a body that records none (``deposit_check.body_crossings``,
the stretches in ``tables/body_crossings.csv``); without one, against the licence's priors.
Every model is also set against a uniform reference and the null (the other holes' level
histograms) over the holes in the order they were finished (``deposit_check.reference_check``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
from pydantic import Field

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.drilling.deposit_check import CheckSettings
from mining_pipeline.products.sheet_package import ProvenanceRegister

__all__ = ["DepositCheckSpec", "execute", "reference_readings", "source_paths"]

#: The reference-scale readings ``drilling.database`` writes beside its other tables.
READINGS = "csv/pXRF_Reference_Scale.csv"
#: The step along each trace at which the bodies it crosses are looked for.
TRACE_STEP_M = 2.0


class DepositCheckSpec(CheckSettings):
    """The native specification: the licence's hypotheses (``deposit_models`` form), what the
    check reads and how it judges (``deposit_check.CheckSettings``), and the ``archive_root`` and
    ``provenance`` of the Sources (``sheet_package.PresentationSpec``)."""

    project: str = Field(min_length=1)
    epsg: int
    hypotheses: str = Field(min_length=1)
    archive_root: str | None = None
    provenance: tuple[ProvenanceRegister, ...] = ()


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The licence's hypotheses, the catalogue and mineral-systems library behind them, and the
    governance records."""

    from mining_pipeline.engine.workflows import deposit_hypotheses

    return deposit_hypotheses.source_paths({**spec, "detail_areas": []}, base)


def reference_readings(database, unusable) -> tuple[pd.DataFrame, str | None]:
    """The database run's core pXRF readings on its reference scale, without the ``unusable``
    elements, and the name of that scale (``None`` where the run holds none)."""

    path = database.folder / READINGS
    reference = database.reference
    if reference is None or not path.is_file():
        return pd.DataFrame(), None
    columns = ["hole_id", "depth_m", "element", "value_ppm", "censored", "detection_limit_ppm"]
    frame = pd.read_csv(path, usecols=[*columns, "scale"], low_memory=False)
    frame = frame[(frame["scale"].astype(str) == reference) & ~frame["element"].isin(unusable)]
    frame = frame.assign(
        hole_id=frame["hole_id"].astype(str),
        censored=frame["censored"].astype(str).str.lower().isin(("true", "1")),
    )
    return frame[columns].reset_index(drop=True), reference


def _predictions(
    collars: pd.DataFrame, run, epsg: int
) -> tuple[dict[str, list[tuple[str, str, Any]]], pd.DataFrame]:
    """Each hole's area and the bodies its trace crosses, and every stretch of a hole inside a
    body with how it was read (``deposit_check.body_crossings``): through the body's own cells
    where the run wrote them, else through the prism around it."""

    import shapely

    from mining_pipeline.core.drilling.deposit_check import body_crossings
    from mining_pipeline.core.drilling.model_check import hole_samples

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
    for hole, name in crossings[["hole_id", "target"]].drop_duplicates().itertuples(index=False):
        found[str(hole)].append(("body", str(name), str(name)))
    return found, crossings


def _crossing_record(run, crossings: pd.DataFrame) -> dict[str, Any]:
    """How the run's bodies were read against the holes: the stretches crossed through cells and
    through prisms, and the bodies that record no cells, read as prisms."""

    from mining_pipeline.core.drilling.deposit_check import READ_BY_CELLS, READ_BY_PRISM

    held = set(run.body_cells["target"].astype(str)) if run.body_cells is not None else set()
    bodies = run.bodies["target"].astype(str)
    return {
        "basis": "a hole crosses a body where its straight trace passes through the body's own "
        "cells (the deposit-hypotheses run's body cells), each stretch from the top of its first "
        f"{TRACE_STEP_M:g} m sample inside to the base of its last; a body that records no cells "
        "is read as the prism of its plan footprint between its top and base below the collar",
        "read_by_cells": int((crossings["read_by"] == READ_BY_CELLS).sum()),
        "read_by_prism": int((crossings["read_by"] == READ_BY_PRISM).sum()),
        "bodies_without_cells": sorted(set(bodies) - held),
    }


def execute(
    spec_path: Path, output: Path, *, database_run: Path, hypotheses_run: Path | None = None
) -> dict[str, Any]:
    """Check the catalogue's likelihoods against every hole of ``database_run`` and write the
    outputs into ``output``."""

    from mining_pipeline.core.drilling import deposit_check as check
    from mining_pipeline.core.interpretation.deposit_models import load_licence
    from mining_pipeline.core.remote_sensing.mineral_systems import load_library
    from mining_pipeline.engine.workflows.package_layers import package_lineage
    from mining_pipeline.products import deposit_check as product
    from mining_pipeline.products.deposit_hypotheses import read_results
    from mining_pipeline.products.drill_database_package import read_run
    from mining_pipeline.strict_json import load_json

    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = DepositCheckSpec.model_validate(load_json(spec_path))
    compiled = load_licence(beside(spec.hypotheses, base))
    catalogue = Path(compiled.paths["catalogue"])
    library = load_library(beside(compiled.catalogue.mineral_systems, catalogue.parent))
    unknown = sorted(set(spec.alteration.groups) - set(library.groups))
    if unknown:
        raise ValueError(
            f"the alteration names groups the mineral-systems library lacks: {unknown}"
        )
    database = read_run(Path(database_run))
    collars = database.table("Collars")
    collars = collars.assign(hole_id=collars.hole_id.astype(str))
    holes = list(collars.hole_id)
    classes = database.table("pXRF_Rock_Classes")
    rocks = (
        check.classify_rocks(classes.assign(hole_id=classes.hole_id.astype(str)), spec.rock_units)
        if len(classes)
        else pd.DataFrame(columns=["hole_id", "from_m", "to_m", "host", "intrusive", "metres"])
    )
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
    intervals = check.system_intervals(features, spec.alteration, systems)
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
    evidence = {
        hole: check.hole_evidence(
            hole,
            rocks=rocks,
            features=features,
            intervals=intervals,
            judged=judged,
            settings=spec,
            compiled=compiled,
        )
        for hole in holes
    }
    sources = {
        hole: [("licence priors", "licence priors", dict(compiled.model.priors))] for hole in holes
    }
    run = read_results(Path(hypotheses_run)) if hypotheses_run is not None else None
    crossings = crossing = None
    if run is not None:
        run.check_licence(compiled)
        predictions, crossings = _predictions(collars, run, spec.epsg)
        crossing = _crossing_record(run, crossings)
        for hole, tested in predictions.items():
            sources[hole] += [(kind, name, run.posteriors(target)) for kind, name, target in tested]
    comparisons = []
    for hole in holes:
        for kind, name, prediction in sources[hole]:
            summary, rows = check.compare(evidence[hole], prediction, compiled, spec.verdicts)
            comparisons.append((hole, kind, name, summary, rows))
    order, order_basis = check.drilling_order(collars)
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
    )
    return {
        "holes": len(holes),
        "predictions": facts["predictions"],
        "verdicts": facts["verdicts"],
        "falsified": facts["falsified"],
        **({"body_crossings": crossing} if crossing is not None else {}),
        "outputs": facts["outputs"],
        "qualification": product.QUALIFICATION,
    }
