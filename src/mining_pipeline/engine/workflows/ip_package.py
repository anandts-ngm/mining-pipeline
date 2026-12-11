"""``ip.package`` and ``ip.volume-package``: A4 sheets of the 2.5-D DC/IP sections of finished
``ip.process`` runs, and of the joint 3-D models of some of their lines.

The workflow only orchestrates. The runs are read by ``core.ip.package`` and drawn by
``products.ip_package``; nothing of the runs' results is recalculated.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.spatial.vector_io import read_boundary_in, read_layer_in

__all__ = ["execute", "source_paths"]


def execute(
    spec_path: Path, output: Path, *, ip_runs, ip_volume_runs=(), satellite_run=None
) -> dict[str, Any]:
    """The IP package: the 2.5-D sections of the lines of the runs in ``ip_runs`` (their
    scientific folders) drawn into ``output``; ``spec_path`` holds the presentation settings
    (``products.ip_package.PackageSpec``). Joint 3-D models (``ip_volume_runs``) go into the IP
    3-D package (``execute_volumes``) and are refused here. ``satellite_run`` adds its natural
    colour as the plans' faded background."""

    from mining_pipeline.products.ip_package import SECTIONS

    if ip_volume_runs:
        raise ValueError(
            "ip.package draws the 2.5-D sections; joint 3-D models go into ip.volume-package"
        )
    return _execute(
        spec_path, output, ip_runs=ip_runs, ip_volume_runs=(), kind=SECTIONS,
        satellite_run=satellite_run,
    )  # fmt: skip


def execute_volumes(
    spec_path: Path, output: Path, *, ip_runs, ip_volume_runs, satellite_run=None
) -> dict[str, Any]:
    """The IP 3-D package: the joint 3-D models of the runs in ``ip_volume_runs`` drawn into
    ``output``, each line beside its 2.5-D sections from ``ip_runs``; ``satellite_run`` as for
    the IP package."""

    from mining_pipeline.products.ip_package import VOLUMES

    if not ip_volume_runs:
        raise ValueError("ip.volume-package needs at least one joint 3-D run in ip_volume_runs")
    return _execute(
        spec_path, output, ip_runs=ip_runs, ip_volume_runs=ip_volume_runs, kind=VOLUMES,
        satellite_run=satellite_run,
    )  # fmt: skip


def _execute(spec_path: Path, output: Path, *, ip_runs, ip_volume_runs, kind: str, satellite_run):
    from mining_pipeline.core.ip.package import read_runs, read_volumes
    from mining_pipeline.engine.workflows.package_layers import background, package_lineage
    from mining_pipeline.products import geology_map
    from mining_pipeline.products.ip_package import PackageSpec, write_package

    if not ip_runs:
        raise ValueError("an IP package needs at least one ip.process run in ip_runs")
    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = PackageSpec.model_validate(json.loads(spec_path.read_text(encoding="utf-8")))
    lines = read_runs([Path(run) for run in ip_runs], spec.epsg)
    boundary = read_boundary_in(beside(spec.boundary, base), spec.epsg)
    details = [
        (
            area.name,
            read_layer_in(
                beside(area.path, base), area.layer, spec.epsg, feature=area.feature
            ).geometry.union_all(),
            area.lines,
        )
        for area in spec.detail_areas
    ]
    runs = [Path(run) for run in (*ip_runs, *ip_volume_runs)]
    runs += [Path(satellite_run)] if satellite_run is not None else []
    own = [spec_path, *source_paths(spec.model_dump(exclude={"provenance"}), base)]
    terrain = beside(spec.terrain, base) if spec.terrain else None
    facts = write_package(
        lines,
        Path(output),
        project=spec.project,
        epsg=spec.epsg,
        boundary=[geometry for geometry in boundary.geometry if geometry is not None],
        terrain=terrain,
        background=background(satellite_run, boundary=boundary, terrain=terrain),
        details=details,
        volumes=[volume for run in ip_volume_runs for volume in read_volumes(Path(run))],
        provenance=package_lineage(spec, base, runs, own),
        geology=geology_map.read_all(spec.geology, base, spec.epsg),
        kind=kind,
    )
    return {
        "runs": [run["run_id"] for run in facts["runs"]],
        "lines": [line["line_id"] for line in facts["lines"]],
        "detail_areas": {item["name"]: item["lines"] for item in facts["detail_areas"]},
        "package": f"package/{facts['pdf']}",
        "area_packages": {name: f"package/{pdf}" for name, pdf in facts["area_pdfs"].items()},
        "sheets": len(facts["pages"]),
        "volumes": [volume["fit"] for volume in facts["volumes"]],
        "qualification": facts["qualification"],
    }


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The files the specification names: the licence boundary, the terrain, the detail areas
    and the governance records its Sources read."""

    from mining_pipeline.engine.workflows import package_layers

    found = package_layers.source_paths(spec, base)
    found += [
        beside(item["path"], base) for item in spec.get("detail_areas", []) if item.get("path")
    ]
    return [path for path in dict.fromkeys(found) if path.exists()]
