"""``drilling.database-package``: A4 sheets and one PDF of a finished ``drilling.database`` run.

The workflow only orchestrates. Its native specification names the terrain under the plan, the
outlines drawn on it, the elements of the strip logs and where the package's Sources take each
file's Drive origin from; the run is drawn by ``products.drill_database_package`` and nothing of
it is recalculated.

With a ``drilling.deposit-check`` run made on the same database run, the package also draws each
hole's core pXRF against the deposit models (``products.drill_model_agreement``). The check is
read with the deposit-hypotheses run it was made with, reached through the check's own record of
its inputs, and with the licence file it was scored with; the readings are the database run's
reference-scale readings the check judged (``deposit_check.reference_readings``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

__all__ = ["execute"]


def execute(
    spec_path: Path,
    database_run: Path,
    output: Path,
    *,
    satellite_run: Path | None = None,
    deposit_check_run: Path | None = None,
) -> dict[str, Any]:
    """Draw the run in ``database_run`` (its scientific folder) into ``output/package``;
    ``satellite_run`` adds its natural colour as the plan's faded background, and
    ``deposit_check_run`` (a check of ``database_run``) the core pXRF pages against the deposit
    models."""

    from mining_pipeline.engine.workflows.package_layers import (
        background,
        package_lineage,
        presentation_layers,
        source_paths,
    )
    from mining_pipeline.products.drill_database_package import PackageSpec, write_package

    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = PackageSpec.model_validate(json.loads(spec_path.read_text(encoding="utf-8")))
    database_run = Path(database_run).resolve()
    runs = [database_run, *([Path(satellite_run)] if satellite_run is not None else [])]
    own = [spec_path, *source_paths(spec.model_dump(exclude={"provenance"}), base)]
    models = None
    if deposit_check_run is not None:
        models, licence_files = _deposit_models(Path(deposit_check_run).resolve(), database_run)
        runs.append(Path(deposit_check_run))
        own += licence_files
    layers = presentation_layers(spec, base)
    facts = write_package(
        database_run,
        Path(output),
        spec,
        **layers,
        provenance=package_lineage(spec, base, runs, own),
        background=background(
            satellite_run, boundary=layers["boundary"], terrain=layers["terrain"]
        ),
        deposit_models=models,
    )
    result = {
        "run": facts["run_id"],
        "package": f"package/{facts['pdf']}",
        "pdf_pages": facts["pdf_pages"],
        "strip_logs": facts["strip_logs"],
        "qualification": "Presentation of a finished drillhole database: every interval, "
        "composite and rock class drawn is the run's own; the sheets colour them with the "
        "current shared colour standard and compute nothing.",
    }
    if "deposit_models" in facts:
        record = facts["deposit_models"]
        result["deposit_models"] = {
            key: record[key] for key in ("check_run", "hypotheses_run", "agreement")
        }
        result["qualification"] += (
            " The core pXRF pages draw a deposit check of the same database run as it read the "
            "holes; core pXRF is screening grade and reads no gold."
        )
    return result


def _deposit_models(check_folder: Path, database_run: Path):
    """The deposit check in ``check_folder`` read for the package's pages, with the files it
    reads beside the runs (the licence file and its catalogue). Refused: a check of another
    database run, a hypotheses run other than the one the check names, and a licence file that
    no longer holds the check's catalogue version and priors."""

    from mining_pipeline.core.interpretation.deposit_models import load_licence
    from mining_pipeline.engine.workflows.deposit_check import reference_readings
    from mining_pipeline.products import deposit_check, deposit_hypotheses
    from mining_pipeline.products.drill_database_package import read_run
    from mining_pipeline.products.drill_model_agreement import read_deposit_models

    check = deposit_check.read_results(check_folder)
    database = read_run(database_run)
    if check.database_run != database.run_id:
        raise ValueError(
            f"deposit check {check.run_id} was made on database run {check.database_run}, not "
            f"on {database.run_id}: give the package a check of its own database run"
        )
    hypotheses = None
    if check.hypotheses_run is not None:
        hypotheses = deposit_hypotheses.read_results(_bound_input(check.folder, "hypotheses_run"))
        if hypotheses.run_id != check.hypotheses_run:
            raise ValueError(
                f"deposit check {check.run_id} names deposit-hypotheses run "
                f"{check.hypotheses_run}, but its record of its inputs leads to {hypotheses.run_id}"
            )
    licence = (check.facts.get("licence") or {}).get("path")
    if not licence:
        raise ValueError(f"deposit check {check.run_id} records no licence file")
    compiled = load_licence(Path(licence))
    check.check_licence(compiled)
    if hypotheses is not None:
        hypotheses.check_licence(compiled)
    unusable = set(
        ((check.facts.get("settings") or {}).get("geochemistry") or {}).get("unusable") or {}
    )
    readings, reference = reference_readings(database, unusable)
    models = read_deposit_models(
        check,
        hypotheses,
        compiled,
        readings,
        reference,
        list(database.table("Collars").hole_id.astype(str)),
    )
    files = [Path(compiled.paths[key]) for key in ("licence", "catalogue") if key in compiled.paths]
    return models, files


def _bound_input(folder: Path, key: str) -> Path:
    """The folder the run in ``folder`` read as its input ``key``, as its operation recorded it
    (``Operation_Spec.json``). Where that input was a sealed run, its manifest must still be the
    one the run bound, so a rewritten or removed run is never read in its place."""

    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.engine.storage.run_storage import RunLayout

    record_path = folder / "Operation_Spec.json"
    if not record_path.is_file():
        raise ValueError(f"{folder} holds no record of its inputs (Operation_Spec.json)")
    record = json.loads(record_path.read_text(encoding="utf-8"))
    path = (record.get("resolved_inputs") or {}).get(key)
    if not path:
        raise ValueError(f"{folder} records no input {key}")
    sealed = (record.get("sealed_run_inputs") or {}).get(key)
    if isinstance(sealed, dict):
        manifest = RunLayout(Path(str(sealed["runs_root"])), str(sealed["run_id"])).manifest_path
        if not manifest.is_file() or sha256_file(manifest) != sealed["manifest_sha256"]:
            raise ValueError(
                f"run {sealed['run_id']}, which {folder} read as its {key}, has changed or gone "
                "since"
            )
    return Path(str(path))
