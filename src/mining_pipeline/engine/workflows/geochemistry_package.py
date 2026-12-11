"""``geochemistry.package``: A4 sheets and one PDF of finished surface geochemistry runs.

The workflow only orchestrates. Its native specification names the terrain under the maps, the
outlines drawn on them and the elements mapped; the populations of a ``pxrf.process`` run and an
``assays.process`` run are drawn by ``products.geochemistry_package``, and a sealed
``interpretation.geochemical-zonation`` run, where one is given, as the package's zonation
section (``products.geochemistry_zonation``). A deposit-hypotheses or deposit-maps run, where one
is given, supplies the levels each population's elements are drawn against, those it scored
them at. Nothing of them is recalculated.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mining_pipeline.core.processing_standard import read_specification

__all__ = ["execute"]


def execute(
    spec_path: Path,
    output: Path,
    *,
    pxrf_run: Path | None = None,
    assay_run: Path | None = None,
    zonation_run: Path | None = None,
    satellite_run: Path | None = None,
    levels_run: Path | None = None,
) -> dict[str, Any]:
    """Draw the populations of ``pxrf_run`` and ``assay_run`` (scientific folders) into
    ``output/package``; at least one is needed. ``zonation_run`` adds its zonation section,
    ``satellite_run`` its natural colour as the maps' faded background, and ``levels_run`` (a
    deposit-hypotheses or deposit-maps run) the levels its scoring judged each population at."""

    from mining_pipeline.core.geochemistry.runs import read_assay_run, read_pxrf_run
    from mining_pipeline.engine.workflows.package_layers import (
        background,
        package_lineage,
        presentation_layers,
        source_paths,
    )
    from mining_pipeline.products.geochemistry_package import (
        PackageSpec,
        read_levels,
        write_package,
    )
    from mining_pipeline.products.geochemistry_zonation import read_zonation_run

    if pxrf_run is None and assay_run is None:
        raise ValueError("a geochemistry package draws a pxrf_run, an assay_run or both")
    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = PackageSpec.model_validate(read_specification(spec_path, "geochemistry.package"))
    populations = []
    if pxrf_run is not None:
        populations += read_pxrf_run(Path(pxrf_run).resolve())
    if assay_run is not None:
        populations += read_assay_run(Path(assay_run).resolve())
    zonation = None if zonation_run is None else read_zonation_run(Path(zonation_run).resolve())
    levels = None if levels_run is None else read_levels(Path(levels_run).resolve())
    runs = [
        Path(run)
        for run in (pxrf_run, assay_run, zonation_run, satellite_run, levels_run)
        if run is not None
    ]
    own = [spec_path, *source_paths(spec.model_dump(exclude={"provenance"}), base)]
    layers = presentation_layers(spec, base)
    facts = write_package(
        Path(output),
        spec,
        populations,
        **layers,
        provenance=package_lineage(spec, base, runs, own),
        zonation=zonation,
        background=background(
            satellite_run, boundary=layers["boundary"], terrain=layers["terrain"]
        ),
        levels=levels,
    )
    result: dict[str, Any] = {
        "runs": facts["runs"],
        "package": f"package/{facts['pdf']}",
        "pdf_pages": facts["pdf_pages"],
        "populations": list(facts["populations"]),
        "levels_drawn": facts["levels_drawn"],
        "qualification": "Presentation of finished surface geochemistry runs: every value, "
        "censoring, fence, verdict and pair drawn is the runs' own; the sheets colour them with "
        "the current shared colour standard and compute nothing.",
    }
    if zonation is not None:
        result["zonation"] = zonation.run_id
        result["qualification"] = (
            "Presentation of finished surface geochemistry and zonation runs: every value, "
            "censoring, fence, verdict, pair, surface, index and affinity class drawn is the "
            "runs' own; the sheets colour them with the current shared colour standard."
        )
    return result
