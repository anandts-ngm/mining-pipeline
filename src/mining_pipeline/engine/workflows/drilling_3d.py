"""Historical drill holes in 3-D with grades at depth, plus any digitised geochemical halos.

Reads what the campaign folder already holds - the ``Historical_Workings`` GeoPackage carries
the register's located collars, lithology intervals and sample intervals - and adds the two
things it did not have:

* **3-D sample intervals.** One ``LineString Z`` per assayed interval, from its own top to
  its own bottom down the hole, carrying every assayed metal. Lithology intervals get the
  same treatment so a grade can be read against the rock it came from.
* **Downhole intercepts.** Contiguous runs above a cut-off with length-weighted grades, which
  is the unit a geologist quotes. A single peak sample is not an intersection.

A delivered geochemistry GeoPackage (digitised halos and anomaly points) is carried through
as-is when one is given: it is already a finished layer in the project CRS, and re-deriving
it would only lose the source's own Clarke ratios and anomaly ranks.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from pathlib import Path

from mining_pipeline.core.drilling import drillholes

__all__ = ["CUTOFFS", "Drilling3DResult", "write_drilling_3d"]

log = logging.getLogger(__name__)

#: Cut-offs for the intercept tables. Low-grade by production standards and deliberately so:
#: these registers are decades-old spectral-analysis datasets over ground never drilled to a
#: resource, and the question they answer is "where is there anything", not "what is it worth".
CUTOFFS: tuple[tuple[str, str, float], ...] = (
    ("cu_pct", "%", 0.10),
    ("mo_pct", "%", 0.01),
    ("pb_pct", "%", 0.10),
    ("zn_pct", "%", 0.10),
    ("w_pct", "%", 0.01),
    ("au_gpt", "g/t", 0.10),
    ("ag_gpt", "g/t", 1.00),
)
MIN_LENGTH_M = 2.0
MAX_INTERNAL_WASTE_M = 6.0


@dataclass(frozen=True)
class Drilling3DResult:
    output_dir: Path
    geopackage: Path
    document: Path
    collars: int
    placed_samples: int
    unplaced_samples: int
    intercepts: int
    halo_layers: int


def write_drilling_3d(
    deliverables: Path,
    output_dir: Path,
    *,
    data_prefix: str,
    epsg: int,
    halos: Path | None = None,
    source_register_note: str = "",
    cutoffs: tuple[tuple[str, str, float], ...] = CUTOFFS,
) -> Drilling3DResult:
    """Write the 3-D drilling GeoPackage, the intercept table and their provenance document."""

    import geopandas as gpd
    import pandas as pd
    import pyogrio

    from mining_pipeline.core.datasets.environment_identity import computation_identity
    from mining_pipeline.core.datasets.files import dataset_sha256
    from mining_pipeline.core.datasets.tabular_normalization import normalize_table, table_frame

    deliverables = Path(deliverables)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    workings = deliverables / f"{data_prefix}_Phase11_Historical_Workings_v01.gpkg"
    if not workings.is_file():
        raise FileNotFoundError(f"no historical workings package: {workings}")
    input_digest = dataset_sha256(workings)
    source_manifest = workings.with_suffix(".json")
    source_metadata = (
        json.loads(source_manifest.read_text(encoding="utf8")) if source_manifest.is_file() else {}
    )

    def read_layer(layer, family, *, allow_empty=False):
        return table_frame(
            normalize_table(
                workings,
                family=family,
                declaration={"layer": layer, "depth_unit": "m"},
                required_columns={"hole_id"},
                cache_root=output_dir / ".normalized",
                allow_empty=allow_empty,
            )
        )

    collars = read_layer("historical_collar", "drilling_collars")
    samples = read_layer("historical_sample", "drilling_intervals", allow_empty=True)
    lithology = read_layer("historical_lithology", "drilling_lithology", allow_empty=True)
    log.info(
        "register: %d located collars, %d sample intervals, %d lithology intervals",
        len(collars),
        len(samples),
        len(lithology),
    )

    basis_note = "; ".join(sorted(set(collars["elevation_basis"].dropna().astype(str))))
    sample_traces, unplaced_samples, sample_basis = drillholes.interval_traces(
        collars, samples, epsg=epsg, collar_elevation_basis=f"collar elevation from: {basis_note}"
    )
    lith_traces, unplaced_lith, lith_basis = drillholes.interval_traces(
        collars,
        lithology,
        epsg=epsg,
        collar_elevation_basis=f"collar elevation from: {basis_note}",
    )
    for note in (*sample_basis.notes, *lith_basis.notes):
        log.info("note: %s", note)

    summaries = []
    all_intercepts = []
    for element, unit, cutoff in cutoffs:
        if element not in samples.columns:
            log.info("%s: not assayed in this register, skipped", element)
            continue
        summary = drillholes.metal_summary(
            samples,
            element=element,
            unit=unit,
            cutoff=cutoff,
            min_length_m=MIN_LENGTH_M,
            max_internal_waste_m=MAX_INTERNAL_WASTE_M,
        )
        summaries.append(summary)
        all_intercepts.extend(summary.detail)

    gpkg = output_dir / f"{data_prefix}_Historical_Drilling_3D.gpkg"
    if gpkg.exists():
        gpkg.unlink()
    sample_traces.to_file(gpkg, layer="drill_sample_interval_3d", driver="GPKG")
    lith_traces.to_file(gpkg, layer="drill_lithology_interval_3d", driver="GPKG")
    collars.to_file(gpkg, layer="drill_collar", driver="GPKG")
    source_gaps = []
    if "historical_trace" in {name for name, _geometry in pyogrio.list_layers(workings)}:
        historical_traces = gpd.read_file(workings, layer="historical_trace")
    else:
        historical_traces = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"hole_id": pd.Series(dtype="str")}, geometry=[], crs=f"EPSG:{epsg}"
        )
        source_gaps.append(
            "No historical trace layer supplied; source collars and intervals retained"
        )
    historical_traces.to_file(gpkg, layer="drill_trace_3d", driver="GPKG")
    intercept_table = pd.DataFrame([asdict(item) for item in all_intercepts])
    if len(intercept_table):
        intercept_table["grade_thickness"] = [item.grade_thickness for item in all_intercepts]
        # An intercept is a downhole run, so its map position is the collar it came from.
        placed = intercept_table.merge(
            drillholes.unambiguous_collars(collars)[
                ["hole_id", "easting", "northing", "elevation_m"]
            ],
            on="hole_id",
            how="inner",
        )
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            placed,
            geometry=gpd.points_from_xy(placed["easting"], placed["northing"]),
            crs=f"EPSG:{epsg}",
        ).to_file(gpkg, layer="drill_intercept", driver="GPKG")
        intercept_table.to_csv(
            output_dir / f"{data_prefix}_Historical_Drill_Intercepts.csv", index=False
        )
    else:
        (output_dir / f"{data_prefix}_Historical_Drill_Intercepts.csv").unlink(missing_ok=True)

    carried = []
    if halos is not None and Path(halos).is_file():
        for name, _geometry in pyogrio.list_layers(halos):
            if name == "layer_styles":
                continue
            layer = gpd.read_file(halos, layer=name)
            layer.to_file(gpkg, layer=f"geochem_{name}", driver="GPKG")
            carried.append({"layer": f"geochem_{name}", "features": int(len(layer))})

    if len(unplaced_samples):
        unplaced_samples.to_csv(
            output_dir / f"{data_prefix}_Unplaced_Drill_Samples.csv", index=False
        )
    else:
        (output_dir / f"{data_prefix}_Unplaced_Drill_Samples.csv").unlink(missing_ok=True)
    if len(unplaced_lith):
        unplaced_lith.to_csv(
            output_dir / f"{data_prefix}_Unplaced_Drill_Lithology.csv", index=False
        )
    else:
        (output_dir / f"{data_prefix}_Unplaced_Drill_Lithology.csv").unlink(missing_ok=True)

    document = output_dir / f"{data_prefix}_Historical_Drilling.json"
    if dataset_sha256(workings) != input_digest:
        raise ValueError("historical workings source changed during drilling delivery")
    document.write_text(
        json.dumps(
            {
                "source_register": source_register_note or str(workings),
                "source_sha256": input_digest,
                "source_manifest": str(source_manifest) if source_manifest.is_file() else None,
                "source_manifest_sha256": dataset_sha256(source_manifest)
                if source_manifest.is_file()
                else None,
                "source_scientific_contracts": [
                    record["scientific_contract"]
                    for record in source_metadata.get("sources", [])
                    if record.get("scientific_contract")
                ],
                "inherited_source_gaps": source_metadata.get("notes", []),
                "scientific_roles": {
                    "collars_and_logs": "historical observations; source qualification retained",
                    "interval_placements": "derived display geometry using the recorded orientation assumption",
                    "intercepts": "derived length-weighted summaries at declared heuristic cutoffs; no grade or economic qualification",
                },
                "computation_identity": computation_identity(
                    (
                        "mining_pipeline.core.drilling.drillholes",
                        "mining_pipeline.engine.workflows.drilling_3d",
                    )
                ),
                "source_gaps": source_gaps,
                "collar_positions": sorted(set(collars["position_basis"].dropna().astype(str))),
                "collar_elevations": sorted(set(collars["elevation_basis"].dropna().astype(str))),
                "hole_path": sample_basis.path_basis,
                "sample_geometry": asdict(sample_basis),
                "lithology_geometry": asdict(lith_basis),
                "intercept_rules": {
                    "min_length_m": MIN_LENGTH_M,
                    "max_internal_waste_m": MAX_INTERNAL_WASTE_M,
                    "cutoffs": {element: cutoff for element, _unit, cutoff in cutoffs},
                    "why_these_cutoffs": (
                        "low by production standards and deliberately so: a decades-old "
                        "spectral dataset over ground never drilled to a resource, answering "
                        "'where is there anything' rather than 'what is it worth'"
                    ),
                    "grade_basis": "length-weighted mean over the run",
                },
                "metals": [
                    {
                        **{
                            key: value
                            for key, value in asdict(summary).items()
                            if key not in ("detail", "best_intercept")
                        },
                        "best_intercept": (
                            asdict(summary.best_intercept)
                            if summary.best_intercept is not None
                            else None
                        ),
                    }
                    for summary in summaries
                ],
                "halo_layers_carried": carried,
                "halo_source": str(halos) if halos is not None else None,
            },
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )
    return Drilling3DResult(
        output_dir=output_dir,
        geopackage=gpkg,
        document=document,
        collars=int(len(collars)),
        placed_samples=int(sample_basis.placed_intervals),
        unplaced_samples=int(sample_basis.unplaced_intervals),
        intercepts=len(all_intercepts),
        halo_layers=len(carried),
    )
