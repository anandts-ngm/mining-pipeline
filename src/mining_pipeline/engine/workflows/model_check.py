"""``drilling.model-check``: the geophysical models along the drilled holes, against their logs.

The workflow reads the runs and writes the tables and sheets; the sampling and the verdicts are
``core.drilling.model_check``'s. Nothing of the models is recalculated.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.drilling.model_check import CheckSettings

__all__ = ["CheckSpec", "execute"]

SCALAR_MODELS = "inversion/*/*_Scalar_Susceptibility_Model_v01.vtu"
MVI_MODELS = "inversion/*/*_MVI_*_Model_v01.vtu"
SECTION_MODELS = "inversion/IP_2D/*_Model_v01.parquet"
VOLUME_MODEL = "inversion/IP_3D/IP_3D_Chargeability_Model_v01.vtu"


class CheckSpec(CheckSettings):
    """The native specification: the project named on the sheets, its ``epsg``, the ``terrain``
    the IP sections are hung from (the one the packages draw), and the check's settings."""

    project: str
    epsg: int
    terrain: str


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
    from mining_pipeline.core.drilling.package_models import read_ip_line
    from mining_pipeline.core.terrain.terrain_sampling import SceneRasterTerrain
    from mining_pipeline.products.drill_database_package import read_run
    from mining_pipeline.products.model_check_sheets import write_sheets
    from mining_pipeline.products.sheet_package import run_folder
    from mining_pipeline.strict_json import dump_json, finite_or_none

    spec_path = Path(spec_path).resolve()
    spec = CheckSpec.model_validate(json.loads(spec_path.read_text(encoding="utf-8")))
    terrain_path = beside(spec.terrain, spec_path.parent)
    if not magnetics_runs and not ip_runs and ip_volume_run is None:
        raise ValueError("drilling.model-check needs at least one magnetics or IP run")
    database = read_run(Path(database_run))
    collars = database.table("Collars")
    samples = model_check.hole_samples(collars, spec.step_m)
    points = samples[["easting", "northing", "elevation_m"]].to_numpy(float)
    wanted = {comparison.quantity for comparison in spec.comparisons}
    series: list[model_check.ModelSeries] = []
    inputs: dict[str, list[str]] = {"magnetics": [], "ip_sections": [], "ip_volume": []}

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
        terrain = SceneRasterTerrain(terrain_path, epsg=spec.epsg, fallback=np.nan)

        def ground(e, n):
            e, n = np.atleast_1d(np.asarray(e, float)), np.atleast_1d(np.asarray(n, float))
            return np.atleast_1d(terrain(e, n)).astype(float)

        def stations(path, layer):
            return pyogrio.read_dataframe(path, layer=layer)

        lines = []
        for folder in ip_runs:
            folder, _ = run_folder(Path(folder), "ip.process", "Operation_Facts.json")
            for path in sorted(folder.glob(SECTION_MODELS)):
                lines.append(
                    read_ip_line(
                        path, ground, spec.ip_lateral_support_m, spec.ip_doi_threshold, stations
                    )
                )
                inputs["ip_sections"].append(str(path))
        if lines:
            series += model_check.ip_line_series(
                lines, points, spec.ip_lateral_support_m, spec.ip_doi_threshold
            )

    if ip_volume_run is not None:
        folder, _ = run_folder(Path(ip_volume_run), "ip.process", "Operation_Facts.json")
        path = folder / VOLUME_MODEL
        if not path.is_file():
            raise ValueError(f"{folder} holds no 3-D IP model ({VOLUME_MODEL})")
        series += model_check.ip_volume_series(
            path, points, spec.ip_doi_threshold, _volume_threshold(path, spec.ip_doi_threshold)
        )
        inputs["ip_volume"].append(str(path))

    composites = database.table("pXRF_Composites")
    if len(composites) and database.reference:
        composites = composites[composites.series.astype(str) == database.reference]
    features = database.table("Log_Features")
    tables = model_check.check_holes(samples, series, features, composites, spec)

    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    for name, file in (
        ("samples", "Model_Check_Samples.csv"),
        ("comparisons", "Model_Check_Comparisons.csv"),
        ("skill", "Model_Check_Skill.csv"),
        ("intersections", "Model_Check_Intersections.csv"),
        ("logged_zones", "Model_Check_Logged_Zones.csv"),
    ):
        tables[name].to_csv(output / file, index=False)
    run_ids = sorted(
        {database.run_id, *(run_id for _, run_id in runs)} | _run_ids(ip_runs, ip_volume_run)
    )
    levels = (database.summary.get("log_features") or {}).get("levels") or {}
    sheets = write_sheets(
        output,
        project=spec.project,
        run_ids=run_ids,
        settings=spec,
        collars=collars,
        geology=database.table("Geology_Intervals"),
        features=features,
        composites=composites,
        log_top=max((int(level) for level in levels), default=3),
        tables=tables,
    )
    summary = {
        "runs": run_ids,
        "database_run": database.run_id,
        "models": inputs,
        "settings": spec.model_dump(mode="json", exclude={"project", "epsg", "terrain"}),
        "terrain": str(terrain_path),
        "holes": [str(hole) for hole in collars.hole_id],
        "skill": [
            {str(key): value for key, value in row.items()}
            for row in tables["skill"].to_dict("records")
        ],
        "verdicts": {
            name: _counts(tables[name], ("comparison", "source", "verdict"))
            for name in ("intersections", "logged_zones")
        },
        "pdf": sheets["pdf"],
        "pages": sheets["pages"],
    }
    (output / "Model_Check_Summary.json").write_text(
        dump_json(finite_or_none(summary)), encoding="utf-8"
    )
    return {
        "holes": len(collars),
        "models": {key: len(value) for key, value in inputs.items()},
        "intersections": len(tables["intersections"]),
        "logged_zones": len(tables["logged_zones"]),
        "package": sheets["pdf"],
        "qualification": "The holes test models no hole entered; a value beyond a model's depth of "
        "investigation is shown but not judged, and a mineral a log does not record is never read "
        "as absent.",
    }


def _volume_threshold(path: Path, doi_level: float) -> float:
    """The 3-D IP model's chargeable threshold: the run's recorded one, else, as for a 2.5-D
    section, the 90th percentile of its in-core cells inside the DOI."""

    import pyvista as pv

    for metadata in sorted(path.parent.glob("*Metadata*.json")):
        recorded = (
            json.loads(metadata.read_text(encoding="utf-8")).get("class_section") or {}
        ).get("chargeable_threshold_mv_v")
        if recorded is not None:
            return float(recorded)
    mesh = pv.read(path)
    charge = np.asarray(mesh.cell_data["chargeability_mv_v"], float)
    doi = next(
        (
            np.asarray(mesh.cell_data[name], float)
            for name in ("sensitivity_doi_ip_index", "doi_ip_index")
            if name in mesh.cell_data
        ),
        np.zeros(len(charge)),
    )
    core = (
        np.asarray(mesh.cell_data["in_core"], float) > 0
        if "in_core" in mesh.cell_data
        else np.ones(len(charge), bool)
    )
    kept = charge[core & np.isfinite(charge) & (doi <= doi_level)]
    return float(np.percentile(kept, 90)) if kept.size else float("nan")


def _run_ids(ip_runs, ip_volume_run) -> set[str]:
    from mining_pipeline.products.sheet_package import run_folder

    folders = [*ip_runs, *([ip_volume_run] if ip_volume_run is not None else [])]
    return {run_folder(Path(folder), "ip.process", "Operation_Facts.json")[1] for folder in folders}


def _counts(frame: pd.DataFrame, keys: tuple[str, ...]) -> list[dict[str, Any]]:
    if frame.empty:
        return []
    counted = frame.groupby(list(keys)).size().rename("count").reset_index()
    return [{str(key): value for key, value in row.items()} for row in counted.to_dict("records")]
