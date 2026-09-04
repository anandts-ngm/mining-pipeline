"""Validation and portable support products for delivered TMI and DDIP exports.

These exports are useful evidence, but they are not substitutes for the native acquisition,
correction, inversion-settings and uncertainty records required for production geophysics.  The
module therefore preserves and maps the delivered values while keeping them explicitly
``PROVISIONAL_SUPPORT`` and non-scoring.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

from mining_pipeline.core import vector_io
from mining_pipeline.core.fingerprints import sha256_file

if TYPE_CHECKING:
    import geopandas as gpd
    import pandas as pd


class ProcessedGeophysicsError(RuntimeError):
    """A delivered processed-geophysics export is unreadable or internally inconsistent."""


@dataclass(frozen=True)
class TmiSupportResult:
    source_files: tuple[Path, ...]
    geopackage: Path
    raster: Path
    cleaned_observations: Path
    qaqc_workbook: Path
    manifest: Path
    display_points: gpd.GeoDataFrame
    observation_count: int
    rejected_count: int
    numeric_rejected_count: int
    physical_rejected_count: int
    exact_duplicate_count: int
    inside_licence_count: int

    @property
    def outputs(self) -> tuple[Path, ...]:
        return (
            self.geopackage,
            self.raster,
            self.cleaned_observations,
            self.qaqc_workbook,
            self.manifest,
        )


@dataclass(frozen=True)
class DdipSupportResult:
    source_files: tuple[Path, ...]
    geopackage: Path
    qaqc_workbook: Path
    manifest: Path
    cells: gpd.GeoDataFrame
    high_chargeability_cells: gpd.GeoDataFrame
    cell_count: int
    inside_licence_count: int
    production_accepted: bool = False

    @property
    def outputs(self) -> tuple[Path, ...]:
        return self.geopackage, self.qaqc_workbook, self.manifest


def is_tmi_export(path: str | Path) -> bool:
    candidate = Path(path)
    if candidate.suffix.casefold() not in {".csv", ".txt"}:
        return False
    folded = candidate.stem.casefold()
    if "magnetic_tmi" in folded:
        return True
    # Contractor-delivered processed tables such as ``<Area>_Magnetic_Processed_Data.csv``. A
    # repeat-line QA table re-walks existing lines and would double-count coverage, so it is not one.
    return "magnetic_processed" in folded and "repeat" not in folded


def is_ddip_inversion(path: str | Path) -> bool:
    candidate = Path(path)
    return (
        candidate.suffix.casefold() == ".csv"
        and "ddip" in candidate.stem.casefold()
        and "inversion" in candidate.stem.casefold()
    )


def is_delivered_processing_table(path: str | Path) -> bool:
    """Any contractor-delivered processed or QA table: TMI export, DDIP inversion, repeat-line QA.

    Campaign discovery and the Phase 11 native-acquisition gate both need the same answer, so
    a processed table is never mistaken for a normalized acquisition file.
    """

    candidate = Path(path)
    if candidate.suffix.casefold() not in {".csv", ".txt"}:
        return False
    folded = candidate.stem.casefold()
    return (
        is_tmi_export(candidate)
        or is_ddip_inversion(candidate)
        or ("magnetic" in folded and "repeat" in folded)
    )


def is_ip_database(path: str | Path) -> bool:
    candidate = Path(path)
    return candidate.suffix.casefold() == ".gdb" and "ip" in candidate.stem.casefold()


def build_tmi_support(
    source_root: Path,
    output_dir: Path,
    *,
    data_prefix: str,
    register_prefix: str,
    target_epsg: int,
    boundary: gpd.GeoDataFrame,
) -> TmiSupportResult | None:
    """Validate redundant delivered TMI exports and derive non-scoring portable products."""

    import geopandas as gpd
    import pandas as pd
    from shapely import contains_xy
    from shapely.geometry import box

    sources = tuple(sorted(path for path in Path(source_root).rglob("*") if is_tmi_export(path)))
    if not sources:
        return None
    parsed = {path: _read_tmi(path) for path in sources}
    full = [path for path in sources if path.suffix.casefold() == ".txt"]
    parts = [path for path in sources if "part" in path.stem.casefold()]
    if len(full) > 1:
        raise ProcessedGeophysicsError("more than one full delivered TMI text export exists")
    if full:
        canonical_raw = parsed[full[0]].reset_index(drop=True)
        canonical = canonical_raw.dropna().reset_index(drop=True)
        if parts:
            joined = pd.concat([parsed[path].dropna() for path in parts], ignore_index=True)
            if canonical.shape != joined.shape or not np.allclose(
                canonical.to_numpy(dtype=float), joined.to_numpy(dtype=float), equal_nan=True
            ):
                raise ProcessedGeophysicsError(
                    "full TMI export and registered part exports disagree semantically"
                )
    else:
        canonical_raw = pd.concat([parsed[path] for path in sources], ignore_index=True)
        canonical = canonical_raw.dropna().reset_index(drop=True)

    physical_valid = (
        canonical["x"].between(100_000, 900_000)
        & canonical["y"].between(0, 10_000_000)
        & canonical["tmi_raw_nt"].between(20_000, 100_000)
        & canonical["tmi_diurnal_corrected_nt"].between(20_000, 100_000)
        & canonical["elevation_m"].between(500, 5_000)
    )
    numeric_rejected = canonical_raw[~canonical_raw.notna().all(axis=1)].copy()
    physical_rejected = canonical[~physical_valid].copy()
    rejected = pd.concat([numeric_rejected, physical_rejected], ignore_index=True)
    accepted = canonical[physical_valid].copy()
    exact_duplicates = int(accepted.duplicated().sum())
    accepted = accepted.drop_duplicates().reset_index(drop=True)
    if accepted.empty:
        raise ProcessedGeophysicsError("delivered TMI export has no physically valid observation")

    boundary_union = boundary.to_crs(epsg=target_epsg).geometry.union_all()
    inside = contains_xy(boundary_union, accepted["x"].to_numpy(), accepted["y"].to_numpy())
    accepted["inside_licence"] = inside
    accepted["product_state"] = "PROVISIONAL_SUPPORT"
    accepted["scoring_eligible"] = False

    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    parquet = output / f"{data_prefix}_Delivered_TMI_Cleaned_Observations_PROVISIONAL.parquet"
    spatial_observations = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        accepted,
        geometry=gpd.points_from_xy(accepted["x"], accepted["y"]),
        crs=f"EPSG:{target_epsg}",
    )
    spatial_observations.to_parquet(parquet, index=False)
    raster = output / f"{data_prefix}_Delivered_TMI_Diurnal_Corrected_10m_PROVISIONAL.tif"
    _write_tmi_grid(accepted, raster, target_epsg=target_epsg, cell_size=10.0)

    sample_index = np.linspace(0, len(accepted) - 1, min(50_000, len(accepted)), dtype=int)
    display = spatial_observations.iloc[np.unique(sample_index)].copy()
    package = output / f"{data_prefix}_Delivered_TMI_Support_EPSG{target_epsg}_v01.gpkg"
    package.unlink(missing_ok=True)
    vector_io.write_layer(display, package, "tmi_display_point", mode="w")
    extent = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [
            {
                "representation": "axis-aligned extent of accepted delivered points",
                "product_state": "PROVISIONAL_SUPPORT",
                "scoring_eligible": False,
                "geometry": box(
                    float(accepted["x"].min()),
                    float(accepted["y"].min()),
                    float(accepted["x"].max()),
                    float(accepted["y"].max()),
                ),
            }
        ],
        geometry="geometry",
        crs=f"EPSG:{target_epsg}",
    )
    vector_io.write_layer(extent, package, "tmi_display_extent", mode="a")

    source_rows = [
        {
            "source_file": path.name,
            "sha256": sha256_file(path),
            "size_bytes": path.stat().st_size,
            "parsed_rows": len(parsed[path]),
            "numeric_rows": int(parsed[path].notna().all(axis=1).sum()),
            "role": "canonical full export" if path in full else "registered part export",
        }
        for path in sources
    ]
    quality_rows = [
        {"metric": "canonical numeric rows", "value": len(canonical)},
        {"metric": "accepted unique observations", "value": len(accepted)},
        {"metric": "rejected non-numeric rows", "value": len(numeric_rejected)},
        {"metric": "rejected physically invalid rows", "value": len(physical_rejected)},
        {"metric": "total rejected rows", "value": len(rejected)},
        {"metric": "collapsed exact duplicate rows", "value": exact_duplicates},
        {"metric": "accepted observations inside licence", "value": int(inside.sum())},
        {"metric": "native acquisition files present", "value": 0},
        {"metric": "production scoring eligible", "value": 0},
    ]
    workbook = output / f"{register_prefix}_Delivered_TMI_QAQC.xlsx"
    with pd.ExcelWriter(workbook) as writer:
        pd.DataFrame(source_rows).to_excel(writer, sheet_name="source_reconciliation", index=False)
        pd.DataFrame(quality_rows).to_excel(writer, sheet_name="quality", index=False)
        rejected.to_excel(writer, sheet_name="rejected_rows", index=False)
        pd.DataFrame(
            [
                {
                    "product_state": "PROVISIONAL_SUPPORT",
                    "scoring_eligible": False,
                    "reason": (
                        "native magnetic acquisition, timestamps, base-station record, platform "
                        "compensation and processing lineage are not delivered"
                    ),
                }
            ]
        ).to_excel(writer, sheet_name="acceptance", index=False)

    manifest = output / f"{data_prefix}_Delivered_TMI_Support_Manifest.json"
    _write_manifest(
        manifest,
        {
            "product_state": "PROVISIONAL_SUPPORT",
            "scoring_eligible": False,
            "crs": f"EPSG:{target_epsg}",
            "source_files": source_rows,
            "accepted_observations": len(accepted),
            "rejected_rows": len(rejected),
            "non_numeric_rows_rejected": len(numeric_rejected),
            "physically_invalid_rows_rejected": len(physical_rejected),
            "exact_duplicates_collapsed": exact_duplicates,
            "inside_licence": int(inside.sum()),
            "grid_cell_size_m": 10.0,
            "limitation": (
                "Delivered diurnally-corrected TMI values are mapped as support only; native "
                "acquisition and correction lineage are unavailable."
            ),
        },
    )
    return TmiSupportResult(
        source_files=sources,
        geopackage=package,
        raster=raster,
        cleaned_observations=parquet,
        qaqc_workbook=workbook,
        manifest=manifest,
        display_points=display,
        observation_count=len(accepted),
        rejected_count=len(rejected),
        numeric_rejected_count=len(numeric_rejected),
        physical_rejected_count=len(physical_rejected),
        exact_duplicate_count=exact_duplicates,
        inside_licence_count=int(inside.sum()),
    )


def build_ddip_support(
    source_root: Path,
    output_dir: Path,
    *,
    data_prefix: str,
    register_prefix: str,
    target_epsg: int,
    boundary: gpd.GeoDataFrame,
) -> DdipSupportResult | None:
    """Validate delivered DDIP inversion cells while retaining production-readiness gaps."""

    import geopandas as gpd
    import pandas as pd
    from shapely import contains_xy
    from shapely.geometry import MultiPoint

    root = Path(source_root)
    csv_sources = tuple(sorted(path for path in root.rglob("*") if is_ddip_inversion(path)))
    database_sources = tuple(sorted(path for path in root.rglob("*") if is_ip_database(path)))
    if not csv_sources and not database_sources:
        return None
    if not csv_sources:
        raise ProcessedGeophysicsError(
            "an IP database is registered but no readable DDIP inversion export is present"
        )

    frames = []
    quality_rows = []
    for path in csv_sources:
        frame = _read_ddip(path)
        site = _ddip_site(path)
        frame["survey_area"] = site
        frame["source_file"] = path.name
        log_error = pd.Series(
            np.abs(
                np.log10(frame["resistivity_ohm_m"].to_numpy(dtype=float))
                - frame["log10_resistivity"].to_numpy(dtype=float)
            ),
            index=frame.index,
        )
        valid = (
            frame[
                [
                    "easting",
                    "northing",
                    "elevation_m",
                    "depth_m",
                    "resistivity_ohm_m",
                    "chargeability",
                ]
            ]
            .notna()
            .all(axis=1)
            & (frame["resistivity_ohm_m"] > 0)
            & (frame["chargeability"] >= 0)
            & (frame["depth_m"] <= 0)
            & (log_error <= 0.01)
        )
        rejected = int((~valid).sum())
        if rejected:
            raise ProcessedGeophysicsError(
                f"{path.name} has {rejected} invalid DDIP inversion cell row(s)"
            )
        threshold = float(frame["chargeability"].quantile(0.95))
        frame["high_chargeability"] = frame["chargeability"] >= threshold
        frame["chargeability_p95"] = threshold
        frame["product_state"] = "PROVISIONAL_SUPPORT"
        frame["scoring_eligible"] = False
        frames.append(frame)
        quality_rows.append(
            {
                "source_file": path.name,
                "survey_area": site,
                "cells": len(frame),
                "surface_locations": len(frame[["easting", "northing"]].drop_duplicates()),
                "max_log10_consistency_error": float(log_error.max()),
                "resistivity_min": float(frame["resistivity_ohm_m"].min()),
                "resistivity_max": float(frame["resistivity_ohm_m"].max()),
                "chargeability_min": float(frame["chargeability"].min()),
                "chargeability_max": float(frame["chargeability"].max()),
                "chargeability_p95": threshold,
                "sha256": sha256_file(path),
            }
        )
    combined = pd.concat(frames, ignore_index=True, sort=False)
    boundary_union = boundary.to_crs(epsg=target_epsg).geometry.union_all()
    inside = contains_xy(
        boundary_union,
        combined["easting"].to_numpy(),
        combined["northing"].to_numpy(),
    )
    combined["inside_licence"] = inside
    cells = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        combined,
        geometry=gpd.points_from_xy(combined["easting"], combined["northing"]),
        crs=f"EPSG:{target_epsg}",
    )
    high = cells[cells["high_chargeability"]].copy()
    footprints = []
    for site, group in cells.groupby("survey_area"):
        locations = group[["easting", "northing"]].drop_duplicates().to_numpy()
        geometry = MultiPoint(locations).convex_hull
        if geometry.geom_type != "Polygon":
            geometry = geometry.buffer(1.0)
        footprints.append(
            {
                "survey_area": site,
                "cell_count": len(group),
                "surface_location_count": len(locations),
                "footprint_method": "convex hull of inversion-cell XY locations",
                "product_state": "PROVISIONAL_SUPPORT",
                "scoring_eligible": False,
                "geometry": geometry,
            }
        )
    footprint_frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        footprints, geometry="geometry", crs=f"EPSG:{target_epsg}"
    )

    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    package = output / f"{data_prefix}_Delivered_DDIP_Inversion_Support_EPSG{target_epsg}_v01.gpkg"
    package.unlink(missing_ok=True)
    vector_io.write_layer(cells, package, "ddip_inversion_cell", mode="w")
    vector_io.write_layer(high, package, "ddip_high_chargeability_cell", mode="a")
    vector_io.write_layer(footprint_frame, package, "ddip_survey_footprint", mode="a")

    database_rows = [
        {
            "source_file": path.name,
            "size_bytes": path.stat().st_size,
            "sha256": sha256_file(path),
            "container": "directory" if path.is_dir() else "single file",
            "header_hex": path.read_bytes()[:8].hex() if path.is_file() else "",
            "installed_gdal_readable": False,
            "note": (
                "single-file geophysical database is not an ESRI FileGDB readable by installed "
                "GDAL; acquisition geometry and raw measurement QA remain unverifiable"
            ),
        }
        for path in database_sources
    ]
    readiness = [
        {
            "criterion": "processed inversion cells parse and are numerically coherent",
            "decision": "PASS",
            "note": f"{len(cells)} cells across {len(csv_sources)} delivered exports",
        },
        {
            "criterion": "raw electrode/current-potential observations and geometry readable",
            "decision": "PENDING",
            "note": "registered single-file .gdb is not readable by the installed GDAL stack",
        },
        {
            "criterion": "inversion settings, fit residuals and uncertainty supplied",
            "decision": "PENDING",
            "note": "not present in the delivered inversion CSV schema",
        },
        {
            "criterion": "production scoring acceptance",
            "decision": "PENDING",
            "note": "processed cells are support-only until the two preceding gaps close",
        },
    ]
    workbook = output / f"{register_prefix}_Delivered_DDIP_QAQC.xlsx"
    with pd.ExcelWriter(workbook) as writer:
        pd.DataFrame(quality_rows).to_excel(writer, sheet_name="inversion_exports", index=False)
        pd.DataFrame(database_rows).to_excel(writer, sheet_name="raw_database", index=False)
        pd.DataFrame(readiness).to_excel(writer, sheet_name="production_readiness", index=False)
    manifest = output / f"{data_prefix}_Delivered_DDIP_Support_Manifest.json"
    _write_manifest(
        manifest,
        {
            "product_state": "PROVISIONAL_SUPPORT",
            "scoring_eligible": False,
            "crs": f"EPSG:{target_epsg}",
            "inversion_exports": quality_rows,
            "raw_database": database_rows,
            "cells": len(cells),
            "inside_licence": int(inside.sum()),
            "high_chargeability_cells": len(high),
            "limitation": (
                "Delivered inversion values are inspectable, but production acceptance cannot "
                "be established without readable acquisition data, array geometry, inversion "
                "settings, fit residuals and uncertainty."
            ),
        },
    )
    return DdipSupportResult(
        source_files=(*csv_sources, *database_sources),
        geopackage=package,
        qaqc_workbook=workbook,
        manifest=manifest,
        cells=cells,
        high_chargeability_cells=high,
        cell_count=len(cells),
        inside_licence_count=int(inside.sum()),
    )


def _read_tmi(path: Path) -> pd.DataFrame:
    import pandas as pd

    # Exports arrive semicolon-, tab- or comma-separated depending on the contractor; sniff the
    # header instead of trusting the suffix.
    with path.open("r", encoding="utf-8-sig", errors="replace") as source:
        header = source.readline()
    separator = ";" if ";" in header else ("\t" if "\t" in header else ",")
    frame = pd.read_csv(path, sep=separator, dtype=str)
    aliases = {
        "x": "x",
        "easting": "x",
        "y": "y",
        "northing": "y",
        "tmi_raw": "tmi_raw_nt",
        "tmi_diurnal_corrected": "tmi_diurnal_corrected_nt",
        "tmi_diurnal_coreected": "tmi_diurnal_corrected_nt",
        "elevation": "elevation_m",
    }
    # Extra columns (line id, geographic coordinates, IGRF-removed field) are carried by some
    # deliveries and are simply not read; the five delivered-TMI columns must each appear once.
    renamed = {
        column: aliases[key]
        for column in frame.columns
        if (key := str(column).strip().casefold()) in aliases
    }
    required = {"x", "y", "tmi_raw_nt", "tmi_diurnal_corrected_nt", "elevation_m"}
    if set(renamed.values()) != required or len(set(renamed.values())) != len(renamed):
        raise ProcessedGeophysicsError(f"{path.name} does not carry the delivered TMI schema")
    frame = frame.rename(columns=renamed)[
        ["x", "y", "tmi_raw_nt", "tmi_diurnal_corrected_nt", "elevation_m"]
    ]
    return frame.apply(pd.to_numeric, errors="coerce")


def _read_ddip(path: Path) -> pd.DataFrame:
    import pandas as pd

    frame = pd.read_csv(path, sep=";")
    aliases = {
        "Easting": "easting",
        "Northing": "northing",
        "Elevation": "elevation_m",
        "Depth": "depth_m",
        "Station": "station",
        "Line": "line",
        "Res_Data": "resistivity_ohm_m",
        "log10(Res_Data)": "log10_resistivity",
        "IP_Data": "chargeability",
    }
    missing = set(aliases) - set(frame.columns)
    if missing:
        raise ProcessedGeophysicsError(f"{path.name} is missing DDIP field(s): {sorted(missing)}")
    frame = frame[list(aliases)].rename(columns=aliases)
    for column in (
        "easting",
        "northing",
        "elevation_m",
        "depth_m",
        "station",
        "resistivity_ohm_m",
        "log10_resistivity",
        "chargeability",
    ):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame


def _ddip_site(path: Path) -> str:
    match = re.search(r"_([^_]+)_DDIP_Inversion$", path.stem, re.IGNORECASE)
    return match.group(1) if match else path.stem


def _write_tmi_grid(frame: pd.DataFrame, path: Path, *, target_epsg: int, cell_size: float) -> None:
    import pandas as pd
    import rasterio
    from rasterio.transform import from_origin

    minimum_x = math.floor(float(frame["x"].min()) / cell_size) * cell_size
    maximum_y = math.ceil(float(frame["y"].max()) / cell_size) * cell_size
    maximum_x = math.ceil(float(frame["x"].max()) / cell_size) * cell_size
    minimum_y = math.floor(float(frame["y"].min()) / cell_size) * cell_size
    width = max(1, int(math.ceil((maximum_x - minimum_x) / cell_size)))
    height = max(1, int(math.ceil((maximum_y - minimum_y) / cell_size)))
    columns = np.floor((frame["x"].to_numpy() - minimum_x) / cell_size).astype(int)
    rows = np.floor((maximum_y - frame["y"].to_numpy()) / cell_size).astype(int)
    columns = np.clip(columns, 0, width - 1)
    rows = np.clip(rows, 0, height - 1)
    reduced = (
        pd.DataFrame(
            {
                "row": rows,
                "column": columns,
                "value": frame["tmi_diurnal_corrected_nt"].to_numpy(),
            }
        )
        .groupby(["row", "column"], sort=False)["value"]
        .median()
    )
    array = np.full((height, width), np.nan, dtype="float32")
    indices = np.asarray(reduced.index.tolist(), dtype=int)
    array[indices[:, 0], indices[:, 1]] = reduced.to_numpy(dtype="float32")
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=width,
        height=height,
        count=1,
        dtype="float32",
        crs=f"EPSG:{target_epsg}",
        transform=from_origin(minimum_x, maximum_y, cell_size, cell_size),
        nodata=np.nan,
        compress="deflate",
        predictor=3,
        tiled=True,
    ) as dataset:
        dataset.write(array, 1)
        dataset.set_band_description(1, "Delivered diurnally-corrected TMI (nT), provisional")
        dataset.update_tags(
            product_state="PROVISIONAL_SUPPORT",
            scoring_eligible="false",
            aggregation="median of accepted delivered observations per 10 m cell",
        )


def _write_manifest(path: Path, payload: dict[str, object]) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
