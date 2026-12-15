"""``interpretation.hypothesis-evidence``: the evidence package of every anomaly body a sealed
deposit-hypotheses run scored.

The workflow only orchestrates. It reads the run (``products.deposit_hypotheses.read_results``)
and the licence file it was scored with, refused where the priors or the catalogue version are
not the run's; paints the models of the inversion runs the run read again for each body's
variants, finding them through the run's record of its inputs; and draws the packages
(``products.hypothesis_evidence``), which score nothing the run did not score.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mining_pipeline.core.datasets.paths import beside

__all__ = ["execute", "licence_as_scored", "source_paths"]


def licence_as_scored(run, path: Path):
    """The licence file at ``path`` compiled as the run ``run`` scored it
    (``HypothesesRun.scored_as``), refused where its priors or its catalogue's version are not
    the run's."""

    from mining_pipeline.core.interpretation.deposit_models import load_licence

    compiled = load_licence(path)
    run.check_licence(compiled)
    version = str(run.facts["catalogue"]["version"])
    if compiled.catalogue.version != version:
        raise ValueError(
            f"{path} compiles against catalogue {compiled.catalogue.version}, while "
            f"{run.run_id} was scored with {version}"
        )
    return run.scored_as(compiled)


def execute(spec_path: Path, hypotheses_run: Path, output: Path) -> dict[str, Any]:
    """Draw the packages of the deposit-hypotheses run in ``hypotheses_run`` (its scientific
    folder) into ``output/package``."""

    from mining_pipeline.core.datasets.package_lineage import run_root
    from mining_pipeline.core.spatial.vector_io import read_layer_in
    from mining_pipeline.engine.workflows.package_layers import bound_inputs, package_lineage
    from mining_pipeline.products.deposit_hypotheses import read_results
    from mining_pipeline.products.hypothesis_evidence import EvidenceSpec, chosen, write_package
    from mining_pipeline.products.scene_deposits import scored_bodies
    from mining_pipeline.products.sheet_package import FrameShade

    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = EvidenceSpec.model_validate(json.loads(spec_path.read_text(encoding="utf-8")))
    run = read_results(Path(hypotheses_run))
    compiled = licence_as_scored(run, beside(spec.hypotheses, base))
    targets = chosen(run, spec)
    named = {
        key: [
            ((run_root(folder) or folder).name, folder) for folder in bound_inputs(run.folder, key)
        ]
        for key in ("magnetic_runs", "ip_volume_runs")
    }
    inventory = None
    if spec.variants:
        frame = run.bodies[run.bodies["target"].isin(targets)]
        inventory = scored_bodies(
            frame, named["magnetic_runs"], named["ip_volume_runs"], support=run.body_support
        )
    boundary = (
        list(read_layer_in(beside(spec.boundary, base), spec.boundary_layer, spec.epsg).geometry)
        if spec.boundary
        else []
    )
    terrain = beside(spec.terrain, base) if spec.terrain else None
    own = [spec_path, *source_paths(spec.model_dump(exclude={"provenance"}), base)]
    facts = write_package(
        run,
        Path(output),
        spec,
        compiled=compiled,
        boundary=boundary,
        shade=FrameShade(terrain, spec.epsg) if terrain else None,
        inventory=inventory,
        sources=[folder for pairs in named.values() for _, folder in pairs],
        provenance=package_lineage(spec, base, [run.folder], own),
    )
    return {
        "run": run.run_id,
        "bodies": len(facts["bodies"]),
        "packages": [f"package/{item['pdf']}" for item in facts["bodies"]],
        "qualification": "Presentation of a finished deposit-hypotheses run: every factor, "
        "weight and contribution is the run's own, read back and checked by scoring it again; "
        "the sensitivities score the run's observations again without a family of evidence or "
        "under equal priors. Bodies are anomaly bodies and their rankings exploration results.",
    }


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The files the specification names: the licence's priors file, the boundary, the terrain
    and the governance records its Sources read (``package_layers.source_paths``)."""

    from mining_pipeline.engine.workflows import package_layers

    found = package_layers.source_paths(spec, base)
    if spec.get("hypotheses"):
        found.append(beside(spec["hypotheses"], base))
    return [path for path in dict.fromkeys(found) if path.exists()]
