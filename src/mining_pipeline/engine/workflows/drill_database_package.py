"""``drilling.database-package``: A4 sheets and one PDF of a finished ``drilling.database`` run.

The workflow only orchestrates. Its native specification names the terrain under the plan, the
outlines drawn on it, the elements of the strip logs and where the package's Sources take each
file's Drive origin from; the run is drawn by ``products.drill_database_package`` and nothing of
it is recalculated.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

__all__ = ["execute"]


def execute(
    spec_path: Path, database_run: Path, output: Path, *, satellite_run: Path | None = None
) -> dict[str, Any]:
    """Draw the run in ``database_run`` (its scientific folder) into ``output/package``;
    ``satellite_run`` adds its natural colour as the plan's faded background."""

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
    )
    return {
        "run": facts["run_id"],
        "package": f"package/{facts['pdf']}",
        "pdf_pages": facts["pdf_pages"],
        "strip_logs": facts["strip_logs"],
        "qualification": "Presentation of a finished drillhole database: every interval, "
        "composite and rock class drawn is the run's own; the sheets colour them with the "
        "current shared colour standard and compute nothing.",
    }
