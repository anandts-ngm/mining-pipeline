"""``geochemistry.package``: A4 sheets and one PDF of finished surface geochemistry runs.

The workflow only orchestrates. Its native specification names the terrain under the maps, the
outlines drawn on them and the elements mapped; the populations of a ``pxrf.process`` run and an
``assays.process`` run are drawn by ``products.geochemistry_package`` and nothing of them is
recalculated.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

__all__ = ["execute"]


def execute(
    spec_path: Path, output: Path, *, pxrf_run: Path | None = None, assay_run: Path | None = None
) -> dict[str, Any]:
    """Draw the populations of ``pxrf_run`` and ``assay_run`` (scientific folders) into
    ``output/package``; at least one is needed."""

    from mining_pipeline.engine.workflows.package_layers import (
        package_lineage,
        presentation_layers,
        source_paths,
    )
    from mining_pipeline.products.geochemistry_package import (
        PackageSpec,
        read_assay_run,
        read_pxrf_run,
        write_package,
    )

    if pxrf_run is None and assay_run is None:
        raise ValueError("a geochemistry package draws a pxrf_run, an assay_run or both")
    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = PackageSpec.model_validate(json.loads(spec_path.read_text(encoding="utf-8")))
    populations = []
    if pxrf_run is not None:
        populations += read_pxrf_run(Path(pxrf_run).resolve())
    if assay_run is not None:
        populations += read_assay_run(Path(assay_run).resolve())
    runs = [Path(run) for run in (pxrf_run, assay_run) if run is not None]
    own = [spec_path, *source_paths(spec.model_dump(exclude={"provenance"}), base)]
    facts = write_package(
        Path(output),
        spec,
        populations,
        **presentation_layers(spec, base),
        provenance=package_lineage(spec, base, runs, own),
    )
    return {
        "runs": facts["runs"],
        "package": f"package/{facts['pdf']}",
        "pdf_pages": facts["pdf_pages"],
        "populations": list(facts["populations"]),
        "qualification": "Presentation of finished surface geochemistry runs: every value, "
        "censoring, fence, verdict and pair drawn is the runs' own; the sheets colour them with "
        "the current shared colour standard and compute nothing.",
    }
