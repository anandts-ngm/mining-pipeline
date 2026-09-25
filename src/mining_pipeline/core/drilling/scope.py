"""Resolve planning limits from explicit boundaries and measured campaign footprints."""

import geopandas as gpd


def planning_area(licence, *, boundary=None, footprints=None, blocks=None, column="block_id"):
    area = licence.geometry.union_all()
    if boundary is not None:
        area = area.intersection(boundary.geometry.union_all())
    if blocks is not None:
        if (
            not isinstance(blocks, list)
            or not blocks
            or not all(isinstance(b, str) for b in blocks)
        ):
            raise ValueError("planning_magnetic_blocks must be a nonempty list of block IDs")
        if footprints is None or column not in footprints:
            raise ValueError("magnetic planning scope requires identified acquisition footprints")
        missing = set(blocks) - set(footprints[column])
        if missing:
            raise ValueError(f"unknown planning magnetic blocks: {sorted(map(str, missing))}")
        area = area.intersection(
            footprints.loc[footprints[column].isin(blocks)].geometry.union_all()
        )
    if area.is_empty or area.area <= 0:
        raise ValueError("planning scope has no area inside the licence")
    return gpd.GeoDataFrame(geometry=[area], crs=licence.crs)  # ty: ignore[no-matching-overload]
