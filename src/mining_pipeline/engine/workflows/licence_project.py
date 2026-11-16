"""``interpretation.licence-project``: one QGIS project of a licence from its finished packages.

The workflow only orchestrates. Its native specification names the licence, the areas and the
terrain the packages draw on; each package is read through its index and drawn by
``products.licence_project`` as its own project draws it, and nothing is recalculated.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

__all__ = ["execute"]


def execute(
    spec_path: Path,
    output: Path,
    *,
    package_runs: Sequence[Path],
    satellite_run: Path | None = None,
) -> dict[str, Any]:
    """Draw the packages of ``package_runs`` (each a package run's scientific folder or its
    ``package/`` folder) into ``output/project``; at least one is needed. ``satellite_run``, a
    ``remote-sensing.process`` run, adds its natural colour as the faded background in Base."""

    from mining_pipeline.core.datasets.package_lineage import run_root
    from mining_pipeline.engine.workflows.package_layers import (
        background,
        package_lineage,
        presentation_layers,
        source_paths,
    )
    from mining_pipeline.products.licence_project import (
        FOLDER,
        LicenceProjectSpec,
        read_package,
        write_licence_project,
    )

    if not package_runs:
        raise ValueError("a licence project draws at least one package run")
    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = LicenceProjectSpec.model_validate(json.loads(spec_path.read_text(encoding="utf-8")))
    folders = [Path(run).resolve() for run in package_runs]
    packages = [read_package(folder) for folder in folders]
    run_ids = [(run_root(folder) or folder).name for folder in folders]
    own = [spec_path, *source_paths(spec.model_dump(exclude={"provenance"}), base)]
    layers = presentation_layers(spec, base)
    runs = [*folders, *([Path(satellite_run).resolve()] if satellite_run is not None else [])]
    facts = write_licence_project(
        Path(output),
        spec,
        packages,
        run_ids=run_ids,
        boundary=layers["boundary"],
        areas=layers["areas"],
        terrain=layers["terrain"],
        provenance=package_lineage(spec, base, runs, own),
        geology=layers.get("geology", ()),
        background=background(
            satellite_run, boundary=layers["boundary"], terrain=layers["terrain"]
        ),
    )
    return {
        "project": f"{FOLDER}/{facts['qgis_project']}",
        "packages": [
            {key: item[key] for key in ("run_id", "package", "code_version", "layers")}
            for item in facts["packages"]
        ],
        "layers": facts["layers"],
        "layers_shown_on_opening": facts["layers_shown_on_opening"],
        "qualification": "Presentation of finished packages: every layer is drawn from a copy "
        "of its package's own file, checked against the package's index, in the style its "
        "package's project gives it; nothing is recalculated.",
    }
