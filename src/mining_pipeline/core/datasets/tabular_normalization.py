"""Declared table adapters for configured geochemistry and drilling inputs."""

from pathlib import Path

import pandas as pd

from mining_pipeline.core.datasets.fields import spreadsheet_fields
from mining_pipeline.core.datasets.normalized_data import NormalizedData, normalize, require_columns


def normalize_table(
    source: Path,
    *,
    family: str,
    declaration: dict,
    required_columns: set[str],
    cache_root: Path | None = None,
    allow_empty: bool = False,
) -> NormalizedData:
    """Preserve declared columns; only explicitly optional tables may contain no rows."""

    def read():
        suffix = source.suffix.casefold()
        crs = None
        geometry_column = None
        if suffix == ".csv":
            frame = pd.read_csv(source)
        elif suffix in {".xlsx", ".xls"}:
            frame = pd.read_excel(source, sheet_name=declaration.get("sheet", 0))
        elif suffix in {".gpkg", ".shp"}:
            import geopandas as gpd

            frame = gpd.read_file(source, layer=declaration.get("layer"))
            if isinstance(frame, gpd.GeoDataFrame):
                crs = frame.crs.to_wkt() if frame.crs is not None else None
                geometry_column = frame.geometry.name
                geometry = frame.geometry.to_wkb()
                frame = pd.DataFrame(frame.drop(columns=[geometry_column]))
                frame[geometry_column] = geometry
        else:
            raise ValueError(f"unsupported declared table format: {suffix}")
        identifiers = [declaration[key] for key in ("sample_id", "hole_id") if key in declaration]
        spreadsheet_fields(frame, identifiers)
        return {"records": frame}, {
            "declaration": declaration,
            "source_crs_wkt": crs,
            "geometry_column": geometry_column,
            "geometry_encoding": "WKB" if geometry_column else None,
            "vertical_reference": declaration.get("vertical_reference", "unspecified"),
        }

    def validate(data):
        require_columns(data.tables["records"], required_columns, family)
        if data.metadata.get("declaration") != declaration:
            raise ValueError(f"{family}: source declaration changed")

    return normalize(
        source,
        family=family,
        reader=read,
        validator=validate,
        code_paths=[Path(__file__), Path(__file__).with_name("fields.py")],
        parameters=declaration,
        cache_root=cache_root,
        allow_empty=allow_empty,
    )


def table_frame(data: NormalizedData):
    frame = data.frame("records")
    geometry_column = data.metadata.get("geometry_column")
    if geometry_column:
        import geopandas as gpd

        geometry = gpd.GeoSeries.from_wkb(
            frame.pop(geometry_column), crs=data.metadata["source_crs_wkt"]
        )
        frame = gpd.GeoDataFrame(frame, geometry=geometry, crs=geometry.crs)  # ty: ignore[no-matching-overload]
        if geometry_column != "geometry":
            frame.rename_geometry(geometry_column, inplace=True)
    frame.attrs["normalized_dataset"] = str(data.directory)
    return frame
