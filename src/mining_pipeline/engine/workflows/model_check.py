"""``drilling.model-check``: the geophysical models along the drilled holes, against their logs.

The workflow reads the runs and writes the tables and the package; the sampling and the verdicts
are ``core.drilling.model_check``'s, the package ``products.model_check_sheets``'. Nothing of the
models is recalculated.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.drilling.model_check import CheckSettings
from mining_pipeline.products.sheet_package import ProvenanceRegister

__all__ = ["CheckSpec", "execute"]

SCALAR_MODELS = "inversion/*/*_Scalar_Susceptibility_Model_v01.vtu"
MVI_MODELS = "inversion/*/*_MVI_*_Model_v01.vtu"
SECTION_MODELS = "inversion/IP_2D/*_Model_v01.parquet"
VOLUME_MODEL = "inversion/IP_3D/IP_3D_Chargeability_Model_v01.vtu"
VOLUME_METADATA = "IP_3D_Inversion_Metadata_v01.json"


class CheckSpec(CheckSettings):
    """The native specification: the project named on the sheets, its ``epsg``, the ``terrain``
    every hole is read below and the IP sections are hung from (the one the models were built
    under and the packages draw), the check's settings, and the ``archive_root`` and
    ``provenance`` registers the package's Sources are traced through
    (``sheet_package.PresentationSpec``)."""

    project: str
    epsg: int
    terrain: str
    archive_root: str | None = None
    provenance: tuple[ProvenanceRegister, ...] = ()


def execute(
    spec_path: Path,
    output: Path,
    *,
    database_run: Path,
    magnetics_runs=(),
    ip_runs=(),
    ip_volume_run: Path | None = None,
) -> dict[str, Any]:
    """Sample the models of the given runs along the holes of ``database_run`` and write the
    check into ``output``."""

    import pyogrio

    from mining_pipeline.core.drilling import model_check
    from mining_pipeline.core.interpretation.geophysical_members import ip_evidence
    from mining_pipeline.core.terrain.terrain_sampling import SceneRasterTerrain
    from mining_pipeline.engine.workflows.package_layers import package_lineage, source_paths
    from mining_pipeline.products.drill_database_package import read_run
    from mining_pipeline.products.model_check_sheets import write_package
    from mining_pipeline.products.sheet_package import run_folder
    from mining_pipeline.strict_json import dump_json, finite_or_none

    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = CheckSpec.model_validate(json.loads(spec_path.read_text(encoding="utf-8")))
    terrain_path = beside(spec.terrain, base)
    if not magnetics_runs and not ip_runs and ip_volume_run is None:
        raise ValueError("drilling.model-check needs at least one magnetics or IP run")
    terrain = SceneRasterTerrain(terrain_path, epsg=spec.epsg, fallback=np.nan)

    def ground(e, n):
        e, n = np.atleast_1d(np.asarray(e, float)), np.atleast_1d(np.asarray(n, float))
        return np.atleast_1d(terrain(e, n)).astype(float)

    database = read_run(Path(database_run))
    collars = model_check.collars_on_terrain(database.table("Collars"), ground)
    off_terrain = [str(hole) for hole in collars.hole_id[collars.off_terrain]]
    samples = model_check.hole_samples(collars, spec.step_m)
    points = samples[["easting", "northing", "elevation_m"]].to_numpy(float)
    wanted = {comparison.quantity for comparison in spec.comparisons}
    series: list[model_check.ModelSeries] = []
    inputs: dict[str, list[str]] = {"magnetics": [], "ip_sections": [], "ip_volume": []}
    section_reading: dict[str, Any] | None = None
    volume_reading: dict[str, Any] | None = None
    left_out: list[dict[str, Any]] = []
    ip_run_ids: set[str] = set()

    runs = [
        run_folder(Path(folder), "magnetics.process", "Operation_Facts.json")
        for folder in magnetics_runs
    ]
    for quantity, pattern in (
        ("susceptibility_si", SCALAR_MODELS),
        ("magnetization_amplitude_si", MVI_MODELS),
    ):
        if quantity not in wanted:
            continue
        paths, names = [], []
        for folder, _ in runs:
            for path in sorted(folder.glob(pattern)):
                paths.append(path)
                names.append(path.parent.name.removeprefix("block_"))
        if paths:
            series.append(
                model_check.magnetic_series(
                    paths, names, points, quantity, spec.magnetic_doi_threshold
                )
            )
            inputs["magnetics"] += [str(path) for path in paths]

    if ip_runs:

        def stations(path, layer):
            return pyogrio.read_dataframe(path, layer=layer)

        paths = []
        for folder in ip_runs:
            folder, run_id = run_folder(Path(folder), "ip.process", "Operation_Facts.json")
            ip_run_ids.add(run_id)
            paths += sorted(folder.glob(SECTION_MODELS))
        lines, left_out = model_check.read_ip_sections(paths, ground, spec, stations)
        inputs["ip_sections"] = [str(line.path) for line in lines]
        if lines:
            found, section_reading = model_check.ip_line_series(
                lines, points, spec.ip_lateral_support_m, spec.ip_doi_threshold
            )
            series += found

    if ip_volume_run is not None:
        folder, run_id = run_folder(Path(ip_volume_run), "ip.process", "Operation_Facts.json")
        ip_run_ids.add(run_id)
        path = folder / VOLUME_MODEL
        if not path.is_file():
            raise ValueError(f"{folder} holds no 3-D IP model ({VOLUME_MODEL})")
        metadata_path = path.with_name(VOLUME_METADATA)
        metadata = (
            json.loads(metadata_path.read_text(encoding="utf-8")) if metadata_path.is_file() else {}
        )
        evidence = ip_evidence(metadata, path, spec.ip_admit_diagnostic)
        if evidence.reason is not None:
            left_out.append(evidence.left_out)
        else:
            found, volume_reading = model_check.ip_volume_series(
                path, points, spec.ip_doi_threshold, metadata
            )
            series += found
            inputs["ip_volume"].append(str(path))
    if left_out and not series:
        named = ", ".join(
            f"{item.get('line_id') or item.get('volume_id')} ({item['reason']})"
            for item in left_out
        )
        raise ValueError(
            "drilling.model-check: no model given is left to check, the IP models being left out "
            f"as the drill calculation leaves them out ({named}); ip_admit_diagnostic admits a "
            "diagnostic model with a basis"
        )

    composites = database.table("pXRF_Composites")
    if len(composites) and database.reference:
        composites = composites[composites.series.astype(str) == database.reference]
    features = database.table("Log_Features")
    tables = model_check.check_holes(samples, series, features, composites, spec)
    tables["collars"] = collars[
        ["hole_id", "easting", "northing", "elevation_m", *model_check.COLLAR_COLUMNS]
    ]

    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    for name, file in (
        ("samples", "Model_Check_Samples.csv"),
        ("comparisons", "Model_Check_Comparisons.csv"),
        ("skill", "Model_Check_Skill.csv"),
        ("intersections", "Model_Check_Intersections.csv"),
        ("logged_zones", "Model_Check_Logged_Zones.csv"),
        ("collars", "Model_Check_Collars.csv"),
    ):
        tables[name].to_csv(output / file, index=False)
    run_ids = sorted({database.run_id, *(run_id for _, run_id in runs)} | ip_run_ids)
    levels = (database.summary.get("log_features") or {}).get("levels") or {}
    summary = {
        "runs": run_ids,
        "database_run": database.run_id,
        "models": inputs,
        "ip_left_out": left_out,
        "ip_section_reading": section_reading,
        "ip_volume_reading": volume_reading,
        "settings": spec.model_dump(
            mode="json", exclude={"project", "epsg", "terrain", "archive_root", "provenance"}
        ),
        "terrain": str(terrain_path),
        "holes": [str(hole) for hole in collars.hole_id],
        "collars_off_terrain": off_terrain,
        "auc": {
            "unit": "one hole's stretch through one model cell",
            "minimum_holes_with_both_classes": model_check.MINIMUM_HOLES_WITH_BOTH,
            **{f"bootstrap_{key}": value for key, value in model_check.AUC_BOOTSTRAP.items()},
        },
        "skill": [
            {str(key): value for key, value in row.items()}
            for row in tables["skill"].to_dict("records")
        ],
        "verdicts": {
            name: _counts(tables[name], ("comparison", "source", "verdict"))
            for name in ("intersections", "logged_zones")
        },
    }
    read = [Path(database_run), *map(Path, magnetics_runs), *map(Path, ip_runs)]
    read += [Path(ip_volume_run)] if ip_volume_run is not None else []
    own = [spec_path, *source_paths(spec.model_dump(exclude={"provenance"}), base)]
    facts = write_package(
        output,
        project=spec.project,
        epsg=spec.epsg,
        terrain=terrain_path,
        run_ids=run_ids,
        settings=spec,
        collars=collars,
        geology=database.table("Geology_Intervals"),
        features=features,
        composites=composites,
        log_top=max((int(level) for level in levels), default=3),
        tables=tables,
        facts=summary,
        provenance=package_lineage(spec, base, read, own),
    )
    (output / "Model_Check_Summary.json").write_text(
        dump_json(finite_or_none(facts)), encoding="utf-8"
    )
    return {
        "holes": len(collars),
        "models": {key: len(value) for key, value in inputs.items()},
        "intersections": len(tables["intersections"]),
        "logged_zones": len(tables["logged_zones"]),
        "collars_off_terrain": off_terrain,
        "package": facts["pdf"],
        "qualification": "The holes test models no hole entered: each hole is read by depth "
        "below the terrain at its collar, and each model is judged inside its own depth of "
        "investigation, at its own threshold, against the minerals each hole's log records.",
    }


def _counts(frame: pd.DataFrame, keys: tuple[str, ...]) -> list[dict[str, Any]]:
    if frame.empty:
        return []
    counted = frame.groupby(list(keys)).size().rename("count").reset_index()
    return [{str(key): value for key, value in row.items()} for row in counted.to_dict("records")]
