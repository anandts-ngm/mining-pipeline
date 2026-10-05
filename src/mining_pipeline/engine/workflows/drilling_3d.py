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

import hashlib
import json
import logging
import shutil
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.directory_transaction import install_directory
from mining_pipeline.core.datasets.files import dataset_sha256
from mining_pipeline.core.datasets.fingerprints import sha256_file, sha256_value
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

    import pyogrio

    from mining_pipeline.config import _portable_component

    _portable_component(data_prefix)
    deliverables, output_dir = Path(deliverables), Path(output_dir)
    workings = deliverables / f"{data_prefix}_Phase11_Historical_Workings_v01.gpkg"
    if not workings.is_file():
        raise FileNotFoundError(f"no historical workings package: {workings}")
    input_digest = dataset_sha256(workings)
    source_manifest = workings.with_suffix(".json")
    manifest_bytes = source_manifest.read_bytes() if source_manifest.is_file() else None
    manifest_digest = (
        hashlib.sha256(manifest_bytes).hexdigest() if manifest_bytes is not None else None
    )
    source_metadata = json.loads(manifest_bytes) if manifest_bytes is not None else {}
    output_dir.mkdir(parents=True, exist_ok=True)
    owned = {
        f"{data_prefix}_{name}"
        for name in (
            "Historical_Drilling_3D.gpkg",
            "Historical_Drilling.json",
            "Historical_Drill_Intercepts.csv",
            "Unplaced_Drill_Samples.csv",
            "Unplaced_Drill_Lithology.csv",
        )
    }

    def unrelated_files(root):
        files = {}
        for path in root.rglob("*"):
            if path.is_symlink() or path.is_junction():
                raise ValueError("drilling output contains a linked file or directory")
            if path.is_file() and path.relative_to(root).parts[0] not in owned | {".normalized"}:
                files[path.relative_to(root).as_posix()] = sha256_file(path)
        return files

    previous_unrelated = unrelated_files(output_dir)

    def verify_sources():
        if not workings.is_file() or dataset_sha256(workings) != input_digest:
            raise ValueError("historical workings source changed during drilling delivery")
        current_manifest = source_manifest.read_bytes() if source_manifest.is_file() else None
        if current_manifest != manifest_bytes:
            raise ValueError("historical workings manifest changed during drilling delivery")

    with TemporaryDirectory(dir=output_dir.parent, prefix=".drilling-stage-") as temporary:
        staging = Path(temporary) / "products"
        staging.mkdir()
        for existing in output_dir.iterdir():
            if existing.name in owned:
                continue
            if existing.is_dir():
                shutil.copytree(existing, staging / existing.name, symlinks=True)
            else:
                shutil.copy2(existing, staging / existing.name, follow_symlinks=False)
        result = _build_drilling_3d(
            deliverables,
            staging,
            data_prefix=data_prefix,
            epsg=epsg,
            halos=halos,
            source_register_note=source_register_note,
            cutoffs=cutoffs,
            input_digest=input_digest,
            source_metadata=source_metadata,
            manifest_digest=manifest_digest,
        )
        document = json.loads(result.document.read_bytes(), parse_constant=lambda _value: None)
        products = {
            name: {"sha256": sha256_file(staging / name)}
            for name in sorted(owned - {result.document.name})
            if (staging / name).is_file()
        }
        document["products"] = products
        document["generation_id"] = sha256_value(products)
        atomic_bytes(
            result.document, (json.dumps(document, indent=2, allow_nan=False) + "\n").encode("utf8")
        )
        document_digest = sha256_file(result.document)

        def verify(root):
            verify_sources()
            if sha256_file(root / result.document.name) != document_digest:
                raise ValueError("drilling manifest differs from its verified generation")
            for name, identity in products.items():
                if sha256_file(root / name) != identity["sha256"]:
                    raise ValueError("drilling product differs from its verified generation")
            for layer, count in (
                ("drill_collar", result.collars),
                ("drill_sample_interval_3d", result.placed_samples),
            ):
                if (
                    pyogrio.read_info(root / result.geopackage.name, layer=layer)["features"]
                    != count
                ):
                    raise ValueError("drilling layer count differs from its recorded generation")
            if unrelated_files(root) != previous_unrelated:
                raise ValueError("unrelated drilling-folder files changed during publication")

        def unchanged(root):
            verify_sources()
            if unrelated_files(root) != previous_unrelated:
                raise ValueError("unrelated drilling-folder files changed during publication")

        install_directory(staging, output_dir, verify, validate_destination=unchanged)
        return replace(
            result,
            output_dir=output_dir,
            geopackage=output_dir / result.geopackage.name,
            document=output_dir / result.document.name,
        )


def _build_drilling_3d(
    deliverables: Path,
    output_dir: Path,
    *,
    data_prefix: str,
    epsg: int,
    halos: Path | None,
    source_register_note: str,
    cutoffs: tuple[tuple[str, str, float], ...],
    input_digest: str,
    source_metadata: dict,
    manifest_digest: str | None,
) -> Drilling3DResult:

    import geopandas as gpd
    import pandas as pd
    import pyogrio

    from mining_pipeline.core.datasets.environment_identity import computation_identity
    from mining_pipeline.core.datasets.tabular_normalization import normalize_table, table_frame
    from mining_pipeline.core.spatial.vector_io import write_attribute_table

    deliverables = Path(deliverables)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    workings = deliverables / f"{data_prefix}_Phase11_Historical_Workings_v01.gpkg"
    if not workings.is_file():
        raise FileNotFoundError(f"no historical workings package: {workings}")
    source_manifest = workings.with_suffix(".json")
    source_layers = {name for name, _geometry in pyogrio.list_layers(workings)}
    source_gaps = []

    def read_layer(layer, family, *, allow_empty=False):
        if layer not in source_layers and allow_empty:
            source_gaps.append(
                f"No {layer} layer supplied; source observations retained without invented geometry"
            )
            columns = {"hole_id": pd.Series(dtype=str)}
            if layer == "historical_collar":
                columns.update(
                    {key: pd.Series(dtype=float) for key in ("easting", "northing", "elevation_m")}
                )
                columns.update(
                    {key: pd.Series(dtype=str) for key in ("position_basis", "elevation_basis")}
                )
            else:
                columns.update({key: pd.Series(dtype=float) for key in ("from_m", "to_m")})
            return gpd.GeoDataFrame(columns, geometry=[], crs=epsg)  # ty: ignore[no-matching-overload]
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

    collars = read_layer("historical_collar", "drilling_collars", allow_empty=True)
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
    if "historical_hole" in source_layers:
        holes = read_layer("historical_hole", "drilling_hole_register", allow_empty=True)
        write_attribute_table(holes, gpkg, "drill_hole_register")
    if "historical_trace" in source_layers:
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
    document.write_text(
        json.dumps(
            {
                "source_register": source_register_note or str(workings),
                "source_sha256": input_digest,
                "source_manifest": str(source_manifest) if manifest_digest is not None else None,
                "source_manifest_sha256": manifest_digest,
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
