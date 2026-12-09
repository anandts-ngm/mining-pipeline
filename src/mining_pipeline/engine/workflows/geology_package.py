"""``geology.package``: a licence's structures analysed and drawn as its geology package.

The workflow only orchestrates. Its native specification (``products.geology_package
.PackageSpec``) names the licence's structure declaration, the analysis parameters and what the
maps are drawn with. The declared measurements and traces are read by ``core.geology.structures``;
the lineament draft of a sealed ``terrain.process`` run (``terrain_run``) and the tilt-derivative
zero lines of a sealed ``magnetics.process`` run (``magnetics_run``) join them where given; the
analysis is ``core.geology.structural_analysis``'s and the package ``products.geology_package``'s.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.processing_standard import read_specification

__all__ = ["execute", "source_paths"]

TERRAIN_LINEAMENTS = ("lineaments.gpkg", "lineament_draft")


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The files the specification names, the structure declaration and every file it names."""

    from mining_pipeline.core.geology import structures
    from mining_pipeline.engine.workflows import package_layers

    found = package_layers.source_paths(spec, base)
    if spec.get("structures"):
        declaration = beside(spec["structures"], base)
        found.append(declaration)
        if declaration.is_file():
            found += structures.source_paths(structures.load(declaration), declaration.parent)
    return [path for path in dict.fromkeys(found) if path.exists()]


def _lineaments(epsg: int, frame, settings, *, terrain_run, magnetics_run):
    """The named lineament sets of the runs given, and where each came from. A terrain run's
    lines a geologist accepted (``core.lineaments.apply_review``) are ``accepted lineament``,
    those rejected are left out and the rest stay ``terrain lineament``, the draft."""

    import geopandas as gpd
    import pandas as pd

    from mining_pipeline.core import lineaments
    from mining_pipeline.core.drilling import structure_map
    from mining_pipeline.core.geology.structural_analysis import (
        ACCEPTED_LINEAMENT,
        MAGNETIC_EDGE,
        TERRAIN_LINEAMENT,
    )
    from mining_pipeline.core.spatial.vector_io import read_layer_in

    found, records = [], []
    if terrain_run is not None:
        name, layer = TERRAIN_LINEAMENTS
        paths = sorted(Path(terrain_run).rglob(name))
        if not paths:
            raise ValueError(f"{terrain_run} holds no {name}: run terrain.process with lineaments")
        for path in paths:
            drawn = read_layer_in(path, layer, epsg)
            # A draft written before reviews were declared has no review field: all draft.
            state = (
                drawn["review"].fillna("").astype(str)
                if "review" in drawn.columns
                else pd.Series("", index=drawn.index)
            )
            accepted = drawn[state == lineaments.ACCEPTED]
            draft = drawn[(state != lineaments.ACCEPTED) & (state != lineaments.REJECTED)]
            found += [(ACCEPTED_LINEAMENT, accepted), (TERRAIN_LINEAMENT, draft)]
            records.append({"title": f"{TERRAIN_LINEAMENT}: {path.name}", "kind": "lineaments",
                            "files": 1, "rows": len(drawn), "kept": len(accepted) + len(draft),
                            "accepted": len(accepted), "rejected": int((state == lineaments.REJECTED).sum()),
                            "unreviewed": len(draft),
                            "length_km": round(float(drawn.length.sum()) / 1000.0, 3)})  # fmt: skip
    if magnetics_run is not None:
        grid = structure_map.magnetic_tilt_grid(Path(magnetics_run))
        if grid is None:
            raise ValueError(f"{magnetics_run} holds no magnetic tilt-derivative grid")
        west, south, east, north = frame
        _, zero = structure_map.tilt_zero_lines(
            grid, (west, east, south, north), minimum_length_m=settings.magnetic_minimum_length_m
        )
        edges = gpd.GeoDataFrame(geometry=zero, crs=f"EPSG:{epsg}")  # ty: ignore[no-matching-overload]
        found.append((MAGNETIC_EDGE, edges))
        records.append({"title": f"{MAGNETIC_EDGE}: {grid.name}", "kind": "lineaments",
                        "files": 1, "rows": len(edges), "kept": len(edges),
                        "length_km": round(float(edges.length.sum()) / 1000.0, 3)})  # fmt: skip
    return found, records


def execute(
    spec_path: Path,
    output: Path,
    *,
    terrain_run: Path | None = None,
    magnetics_run: Path | None = None,
    satellite_run: Path | None = None,
) -> dict[str, Any]:
    """Read, analyse and draw the licence's structures into ``output/package``;
    ``satellite_run`` adds its natural colour as the maps' faded background."""

    from mining_pipeline.core.geology import structural_analysis, structures
    from mining_pipeline.engine.workflows.package_layers import (
        background,
        package_lineage,
        presentation_layers,
    )
    from mining_pipeline.products.geology_package import PackageSpec, write_package

    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    document = read_specification(spec_path, "geology.package")
    spec = PackageSpec.model_validate(document)
    drawn = presentation_layers(spec, base)
    boundary = drawn["boundary"]
    declaration_path = beside(spec.structures, base)
    declaration = structures.load(declaration_path)
    measurements = structures.read_measurements(declaration, declaration_path.parent, spec.epsg)
    traces = structures.read_traces(declaration, declaration_path.parent, spec.epsg)
    west, south, east, north = (float(value) for value in boundary.total_bounds)
    lineaments, lineament_sources = _lineaments(
        spec.epsg, (west, south, east, north), spec.analysis,
        terrain_run=terrain_run, magnetics_run=magnetics_run,
    )  # fmt: skip
    lines = structural_analysis.line_sets(traces.frame, lineaments, crs=f"EPSG:{spec.epsg}")
    analysis = structural_analysis.analyse(
        measurements.frame, lines, areas=drawn["areas"], frame=(west, south, east, north),
        settings=spec.analysis,
    )  # fmt: skip
    runs = [Path(run) for run in (terrain_run, magnetics_run, satellite_run) if run is not None]
    own = [spec_path, *source_paths({k: v for k, v in document.items() if k != "provenance"}, base)]
    facts = write_package(
        Path(output), spec, analysis, measurements, traces, lines,
        boundary=boundary, areas=drawn["areas"], terrain=drawn["terrain"],
        geology=drawn.get("geology", ()), lineament_sources=lineament_sources,
        provenance=package_lineage(spec, base, runs, own),
        background=background(satellite_run, boundary=boundary, terrain=drawn["terrain"]),
    )  # fmt: skip
    return {
        "package": f"package/{facts['pdf']}",
        "pdf_pages": facts["pdf_pages"],
        "measurements": facts["measurements"],
        "lines_km": facts["lines_km"],
        "crossings": facts["crossings"],
        "fault_bends": facts["fault_bends"],
        "runs": facts["runs"],
        "qualification": "Structural measurements and mapped traces as declared and delivered, "
        "with their orientation statistics; lineaments are machine drafts and magnetic edges, "
        "not mapped structure, and a fault bend is a candidate dilational site under one sense "
        "of slip, which no map records.",
    }
