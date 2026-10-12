"""Shared native body products describe the physical quantity they actually contain."""

import json

import geopandas as gpd
import numpy as np
import pytest

from mining_pipeline.core.magnetics.bodies import write_scope_bodies


@pytest.mark.parametrize(
    "quantity,unit,description",
    [
        ("chargeability_mv_v", "mV/V", "chargeability contrast"),
        ("resistivity_ohm_m", "ohm m", "resistivity contrast"),
        ("mvi_amplitude", "SI", "magnetisation contrast"),
    ],
)
def test_public_mesh_manifest_and_gis_caveats_follow_the_source_quantity(
    tmp_path, quantity, unit, description
):
    x, y, z = np.meshgrid(np.arange(5, 60, 10), np.arange(5, 60, 10), np.arange(-55, 0, 10))
    centres = np.column_stack((x.ravel(), y.ravel(), z.ravel()))
    values = np.exp(-np.sum((centres - [30, 30, -30]) ** 2, axis=1) / 300)
    write_scope_bodies(
        centres=centres,
        widths=np.full_like(centres, 10),
        quantities={quantity: values},
        output_dir=tmp_path,
        scope="CHECK",
        cell=10,
        epsg=32649,
        terrain_of=lambda e, n: np.zeros_like(e),
        levels=(80,),
        smoothing_cells=0,
        level_unit=unit,
    )
    manifest = json.loads(
        (tmp_path / "CHECK_Inversion_Bodies_v01.json").read_text(encoding="utf-8")
    )
    rows = gpd.read_file(tmp_path / "CHECK_Inversion_Bodies_v01.gpkg", layer="inversion_bodies")
    assert description in manifest["caveat"]
    assert rows.caveat.str.contains(description).all()
    assert all(description in body["caveat"] for body in manifest["bodies"])
    if quantity.startswith(("chargeability", "resistivity")):
        assert "magnetisation" not in manifest["caveat"]
    assert "not mineralisation or ore" in manifest["caveat"]
