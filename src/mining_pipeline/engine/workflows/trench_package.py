"""``drilling.trench-package``: the trench package of a finished ``drilling.calculate`` run.

The workflow only orchestrates, as the drill package's does (``drill_package.draw``): the run is
read by ``core.drilling.package_scene`` and its trenches drawn by ``products.trench_package``,
apart from its holes, which the drill package draws. Nothing of the run's results is
recalculated.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

__all__ = ["execute"]


def execute(
    spec_path: Path,
    drill_run: Path,
    output: Path,
    *,
    trenches: Path | None = None,
    trench_tables: list[Path] | tuple[Path, ...] = (),
    magnetics_run: Path | None = None,
    terrain_run: Path | None = None,
    geology_run: Path | None = None,
    satellite_run: Path | None = None,
    value_run: Path | None = None,
    settings_base: Path | None = None,
    **parameters: Any,
) -> dict[str, Any]:
    """Draw the trench package of the run in ``drill_run`` (its scientific folder) into
    ``output/package``.

    ``spec_path`` is the specification the run was made with; ``parameters`` are the drill
    package's (``PackageSettings``, with ``archive_root`` and ``provenance``), so one invocation
    serves both packages. ``trenches`` and ``trench_tables`` draw the trenches already dug;
    ``magnetics_run``, ``terrain_run`` and ``geology_run``, sealed runs of the area, add a
    structure sheet around the trenches; ``satellite_run``, a ``remote-sensing.process`` run, lies
    faded under the plan; ``value_run``, a ``drilling.hole-value`` run of this run, gives each
    deposit-body trench its value and class.
    """

    from mining_pipeline.engine.workflows.drill_package import draw
    from mining_pipeline.products.trench_package import write_trench_package

    def write(scene, out, provenance, backdrop):
        return write_trench_package(scene, out, provenance=provenance, background=backdrop)

    facts = draw(
        write,
        spec_path,
        drill_run,
        output,
        trenches=trenches,
        trench_tables=trench_tables,
        magnetics_run=magnetics_run,
        terrain_run=terrain_run,
        geology_run=geology_run,
        satellite_run=satellite_run,
        value_run=value_run,
        settings_base=settings_base,
        parameters=parameters,
    )
    return {
        "run": facts["run_id"],
        "trenches": [trench["name"] for trench in facts["trenches"] if trench["programme"]],
        "no_trench": facts["no_trench"],
        "package": f"package/{facts['pdf']}",
        "pdf_pages": facts["pdf_pages"],
        "notes": facts["notes"],
        "qualification": "Presentation of a finished drill calculation's trench designs: every "
        "length, azimuth, end and expected target metres is the run's, and every persistence "
        "drawn along a trench is a cell's.",
    }
