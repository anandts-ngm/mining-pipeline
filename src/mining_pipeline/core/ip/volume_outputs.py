"""What a joint 3-D DC/IP run writes beside its model file: the GeoPackage of its lines and
core cells, and its depth slices."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from .contracts import IP3D_SCOPE

__all__ = ["CAVEAT", "CELL_LAYER", "LINE_LAYER", "SLICES", "write_depth_slices", "write_geopackage"]

LINE_LAYER = "ip3d_line"
CELL_LAYER = "ip3d_model_cell"
CAVEAT = (
    "3-D DC conductivity followed by linearized IP chargeability with fixed conductivity. "
    "Separate DC/IP reference-model comparisons measure regularization sensitivity, not resolution. "
    "Conditional IP DOI does not propagate conductivity uncertainty or establish inter-line continuity."
)


def write_geopackage(package: Path, line_facts, frame, stations, mesh, *, cells, core, epsg):
    """The lines with their fit and the core cells with their values, in one GeoPackage.

    ``cells`` holds each model field on every mesh cell, chargeability already blank where the
    run leaves it so; ``core`` selects the cells written. A line inverted for resistivity only
    has no chargeability misfit."""

    import geopandas as gpd
    import pandas as pd
    from shapely.geometry import LineString

    from mining_pipeline.core.spatial import vector_io

    line_rows = []
    for facts in line_facts:
        subset = frame[frame["line_id"] == facts["line_id"]]
        located = stations[stations["line_id"] == facts["line_id"]].sort_values("station_m")
        line_rows.append(
            {
                **{k: v for k, v in facts.items() if k != "instrument"},
                "dc_normalised_rms": float(np.sqrt(np.mean(subset["dc_normalised_residual"] ** 2))),
                "ip_normalised_rms": (
                    float(np.sqrt(np.mean(subset["ip_normalised_residual"] ** 2)))
                    if facts.get("chargeability_inverted", True)
                    else None
                ),
                "geometry": LineString(
                    list(zip(located["easting"], located["northing"], strict=True))
                ),
            }
        )
    package.unlink(missing_ok=True)
    vector_io.write_layer(
        gpd.GeoDataFrame(pd.DataFrame(line_rows), geometry="geometry", crs=f"EPSG:{epsg}"),  # ty: ignore[no-matching-overload]
        package,
        LINE_LAYER,
    )
    centres = mesh.cell_centers[core]
    table = pd.DataFrame(
        {
            "easting": centres[:, 0],
            "northing": centres[:, 1],
            "elevation_m": centres[:, 2],
            "depth_m": cells["depth_m"][core],
            "cell_m": mesh.h_gridded[core, 0],
            "resistivity_ohm_m": cells["resistivity_ohm_m"][core],
            "chargeability_mv_v": cells["chargeability_mv_v"][core],
            "sensitivity_ip": cells["sensitivity"][core],
            "doi_index": cells["doi_index"][core],
            "doi_dc_index": cells["doi_dc_index"][core],
            "doi_ip_index": cells["doi_ip_index"][core],
            **{
                name: cells[name][core]
                for name in ("sensitivity_doi_ip_index", "sensitivity_doi_dc_index")
                if name in cells
            },
        }
    )
    if "chargeability_sparse_mv_v" in cells:
        table["chargeability_sparse_mv_v"] = cells["chargeability_sparse_mv_v"][core]
    vector_io.write_layer(
        gpd.GeoDataFrame(
            table,
            geometry=gpd.points_from_xy(table["easting"], table["northing"]),
            crs=f"EPSG:{epsg}",
        ),  # ty: ignore[no-matching-overload]
        package,
        CELL_LAYER,
    )


#: The depth slices a run writes: their label, the model field and the quantity (``dc`` or
#: ``ip``) whose footprint each keeps to.
SLICES = (
    ("Chargeability", "chargeability_mv_v", "ip"),
    ("Resistivity", "resistivity_ohm_m", "dc"),
    ("DOI_IP", "doi_ip_index", "ip"),
    ("DOI_DC", "doi_dc_index", "dc"),
    ("Chargeability_Sparse", "chargeability_sparse_mv_v", "ip"),
)


def write_depth_slices(
    mesh,
    models,
    resistivity,
    grounds,
    *,
    ground_of,
    output_dir: Path,
    cell: float,
    depths,
    epsg: int,
):
    """Chargeability and resistivity at fixed depths below ground, as GeoTIFFs on one grid over
    every footprint: the resistivity's quantities kept to its footprint (``resistivity``) and
    named for ``IP3D_SCOPE``, each chargeability fit's kept to its own ground and named for its
    own scope (``grounds``, ``(scope, outline)`` per fit), so no slice holds two fits' values."""

    import rasterio
    import rasterio.features
    from affine import Affine
    from shapely.geometry import mapping

    footprints = [
        (IP3D_SCOPE, "dc", resistivity),
        *((scope, "ip", ground) for scope, ground in grounds),
    ]
    bounds = np.array([footprint.bounds for _, _, footprint in footprints])
    xmin, ymin = bounds[:, 0].min(), bounds[:, 1].min()
    xmax, ymax = bounds[:, 2].max(), bounds[:, 3].max()
    xmin, ymin = np.floor(xmin / cell) * cell, np.floor(ymin / cell) * cell
    xmax, ymax = np.ceil(xmax / cell) * cell, np.ceil(ymax / cell) * cell
    width, height = (
        max(1, int(round((xmax - xmin) / cell))),
        max(1, int(round((ymax - ymin) / cell))),
    )
    transform = Affine(cell, 0.0, xmin, 0.0, -cell, ymax)
    xx, yy = np.meshgrid(
        xmin + (np.arange(width) + 0.5) * cell, ymax - (np.arange(height) + 0.5) * cell
    )
    flat_x, flat_y = xx.ravel(), yy.ravel()
    terrain = np.asarray(ground_of(flat_x, flat_y), dtype=float)
    masks = [
        (
            scope,
            quantity,
            rasterio.features.rasterize(
                [(mapping(footprint), 1)],
                out_shape=(height, width),
                transform=transform,
                fill=0,
                dtype="uint8",
            ).astype(bool),
        )
        for scope, quantity, footprint in footprints
    ]
    node_min, node_max = mesh.nodes.min(axis=0), mesh.nodes.max(axis=0)
    outputs: list[Path] = []
    for depth in depths:
        points = np.column_stack((flat_x, flat_y, terrain - depth))
        inside = np.isfinite(points).all(axis=1) & np.logical_and(
            points >= node_min, points <= node_max
        ).all(axis=1)
        indices = np.zeros(len(points), dtype=int)
        if inside.any():
            indices[inside] = np.asarray(mesh.get_containing_cells(points[inside])).reshape(-1)
        for (label, key, _quantity), (scope, _, mask) in (
            (item, held) for item in SLICES for held in masks if held[1] == item[2]
        ):
            if key not in models:
                continue
            values = np.full(len(points), np.nan)
            values[inside] = models[key][indices[inside]]
            array = values.reshape((height, width)).astype("float32")
            array[~mask | ~np.isfinite(array)] = -9999.0
            if not np.any(array != -9999.0):
                continue
            path = output_dir / f"{scope}_{label}_Depth_{int(depth):03d}m_v01.tif"
            with rasterio.open(
                path,
                "w",
                driver="GTiff",
                height=height,
                width=width,
                count=1,
                dtype="float32",
                crs=f"EPSG:{epsg}",
                transform=transform,
                nodata=-9999.0,
                compress="deflate",
                predictor=3,
                tiled=True,
            ) as writer:
                writer.write(array, 1)
                writer.update_tags(DEPTH_BELOW_GROUND_M=f"{depth:g}", QUANTITY=key, CAVEAT=CAVEAT)
            outputs.append(path)
    return tuple(outputs)
