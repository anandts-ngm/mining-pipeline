"""Sections, footprints and adaptive zones agree with independent cell-edge geometry."""

import re

import numpy as np
import pandas as pd
import pytest
from shapely.geometry import Point, box
from shapely.ops import unary_union

from mining_pipeline.core.ip.inversion_2d import chargeable_zones
from mining_pipeline.core.magnetics import bodies, sections


@pytest.mark.parametrize(
    "x,index", [(-0.01, None), (0, 0), (9, 0), (10, 1), (19.99, 1), (20, None)]
)
def test_section_samples_half_open_cells_and_returns_elevation_centres(x, index):
    grid = np.arange(8.0).reshape(2, 2, 2)
    line = sections.SectionLine("S", "test", x, 5, x, 5, 0, 0, "analytical cell edges")
    _, elevations, values = sections.sample_section(grid, (0, 0, 100), 10, line)
    np.testing.assert_array_equal(elevations, [105, 115])
    if index is None:
        assert np.isnan(values).all()
    else:
        np.testing.assert_array_equal(values[:, 0], grid[:, 0, index])


def test_section_samples_agree_with_native_vtu_containment(tmp_path):
    import pyvista as pv

    native = pv.ImageData(dimensions=(4, 3, 3), spacing=(10, 10, 10), origin=(500000, 5500000, 900))
    native.cell_data["label"] = np.arange(native.n_cells, dtype=float)
    path = tmp_path / "labelled.vtu"
    native.cast_to_unstructured_grid().save(path)
    native = pv.read(path)
    grid = np.arange(12.0).reshape(2, 2, 3)
    line = sections.SectionLine("S", "test", 500009, 5500009, 500029, 5500019, 0, 25, "native")
    _, east, north = line.coordinates(step_m=5)
    _, elevations, values = sections.sample_section(
        grid, (500000, 5500000, 900), 10, line, step_m=5
    )
    for row, elevation in enumerate((905, 915)):
        points = np.column_stack((east, north, np.full_like(east, elevation)))
        cells = native.find_containing_cell(points)
        np.testing.assert_array_equal(values[row], native.cell_data["label"][cells])
    np.testing.assert_array_equal(elevations, [905, 915])


@pytest.mark.parametrize(
    "point,expected",
    [((9, 5, 5), 1), ((10, 5, 5), 2), ((-1, 5, 5), None), ((20, 5, 5), None), ((5, 5, 20), None)],
)
def test_body_region_lookup_uses_bounded_cell_support(point, expected):
    labels = np.array([[[1, 2]], [[3, 4]]])
    regions = bodies._Regions(labels, (0, 0, 0), 10, 1, 0, labels.shape)
    assert bodies._region_of(np.array([point], dtype=float), regions) == expected


@pytest.mark.parametrize("cell", [0.1, 0.3, 24.562969165007418])
def test_section_uses_representable_cell_edges_at_large_coordinates(cell):
    origin = (500000.1234, 5500000.5432, 900.1234)
    grid = np.array([[[10.0, 20.0, 30.0]]])
    face = origin[0] + cell
    for x, expected in (
        (np.nextafter(face, -np.inf), 10),
        (face, 20),
        (np.nextafter(face, np.inf), 20),
        (origin[0] + 3 * cell, None),
    ):
        y = origin[1] + cell / 2
        line = sections.SectionLine("S", "test", x, y, x, y, 0, 0, "representable edges")
        _, _, values = sections.sample_section(grid, origin, cell, line)
        if expected is None:
            assert np.isnan(values).all()
        else:
            assert (values == expected).all()


@pytest.mark.parametrize(
    "mask",
    [
        np.pad(np.zeros((4, 4), dtype=bool), 2, constant_values=True),
        np.array([[1, 0, 0], [0, 0, 1]], dtype=bool),
        np.array([[1, 0], [0, 1]], dtype=bool),
    ],
)
def test_footprints_equal_exact_occupied_cell_union(mask):
    origin, cell = (500000, 5500000, 900), 10
    rows, columns = np.nonzero(mask)
    expected = unary_union(
        [
            box(
                origin[0] + col * cell,
                origin[1] + row * cell,
                origin[0] + (col + 1) * cell,
                origin[1] + (row + 1) * cell,
            )
            for row, col in zip(rows, columns, strict=True)
        ]
    )
    result = bodies.footprints(
        mask[None].astype(float),
        origin,
        cell,
        0.5,
        lambda x, y: np.full_like(x, 1000.0),
        epsg=32649,
    )
    actual = result.geometry.union_all()
    assert actual.symmetric_difference(expected).area == pytest.approx(0, abs=1e-8)
    assert actual.area == len(rows) * cell**2
    assert result.area_m2.sum() == actual.area
    assert result.crs.to_epsg() == 32649
    assert (result.elevation_top_m == 910).all()
    assert (result.depth_to_top_m == 90).all()
    if mask.shape == (8, 8):
        assert not actual.covers(Point(origin[0] + 40, origin[1] + 40))
        assert len(actual.interiors) == 1


def _cells(along, widths, *, depths=None):
    return pd.DataFrame(
        {
            "line_id": "L",
            "along_m": along,
            "cell_m": widths,
            "depth_m": depths if depths is not None else np.full(len(along), 100.0),
            "chargeability_mv_v": 10.0,
            "resistivity_ohm_m": 100.0,
            "doi_index": 0.1,
        }
    )


def test_adaptive_ip_column_zones_use_actual_interval_support():
    cells = _cells([0, 40, 80], [10, 40, 40])
    cells.loc[0, "chargeability_mv_v"] = 0
    zones, _ = chargeable_zones(cells)
    assert len(zones) == 1
    assert zones[["along_from_m", "along_to_m"]].values.tolist() == [[20, 100]]


def test_ip_column_zone_does_not_bridge_a_cold_cell_gap():
    zones, _ = chargeable_zones(_cells([0, 20], [10, 10]))
    assert zones[["along_from_m", "along_to_m"]].values.tolist() == [[-5, 5], [15, 25]]


def test_ip_zone_bounds_use_each_cell_width():
    zones, _ = chargeable_zones(_cells([5, 30], [10, 40], depths=[5, 30]))
    assert len(zones) == 1
    assert zones[["along_from_m", "along_to_m", "depth_from_m", "depth_to_m"]].values.tolist() == [
        [0, 50, 0, 50]
    ]


def test_ip_column_zone_support_is_invariant_to_unrelated_mesh_refinement():
    coarse = _cells([40, 80], [40, 40])
    refined = _cells([30, 50, 80], [20, 20, 40])
    for cells in (coarse, refined):
        zones, _ = chargeable_zones(cells)
        assert len(zones) == 1
        assert zones[["along_from_m", "along_to_m"]].values.tolist() == [[20, 100]]


def test_ip_column_zones_preserve_projected_semantics_across_depths():
    zones, _ = chargeable_zones(_cells([5, 15], [10, 10], depths=[10, 100]))
    assert len(zones) == 1
    assert zones[["along_from_m", "along_to_m"]].values.tolist() == [[0, 20]]


def test_geological_section_preserves_native_unit_colours_and_vertical_extent(tmp_path):
    import pyvista as pv

    from mining_pipeline.core.geology.geological_model import GeologicalModel, UnitSpec
    from mining_pipeline.products.inversion_figures import _geomodel_section_page

    native = pv.ImageData(dimensions=(4, 3, 3), spacing=(10, 10, 10), origin=(500000, 5500000, 900))
    native.cell_data["unit_index"] = np.tile([0, 1, 2], 4)
    path = tmp_path / "units.vtu"
    native.cast_to_unstructured_grid().save(path)
    colours = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    model = GeologicalModel(
        tuple(
            UnitSpec(str(i), str(i), str(i), "bedrock", 100.0, colour)
            for i, colour in enumerate(colours)
        ),
        None,
        None,
        None,
        {
            "extent": {"xmin": 500000, "ymin": 5500000, "zmin": 900},
            "resolution": {"cell_m": 10, "nx": 3, "ny": 2, "nz": 2},
        },
        voxels=path,
    )
    page = _geomodel_section_page(
        model,
        "labelled native cells",
        1,
        extent=(500000, 5500000, 500030, 5500020),
        terrain_of=lambda x, y: np.full_like(x, 920.0),
    )
    image = page.images["Geo0"]
    rgb = np.frombuffer(image.rgb, dtype="uint8").reshape(image.height, image.width, 3)
    alpha = np.frombuffer(image.alpha, dtype="uint8").reshape(image.height, image.width)
    expected = np.array([[255, 0, 0], [0, 255, 0], [0, 0, 255]], dtype="uint8")
    np.testing.assert_array_equal(rgb[:, :3], np.broadcast_to(expected, (2, 3, 3)))
    assert not alpha[:, -1].any()
    # The 900--920 m cells occupy half the 900--940 m vertical plot.
    placement = re.search(r"([-\d. ]+) cm\n/Geo0 Do", page.content)
    assert placement is not None
    # A 30 m by 20 m section at true scale: 156 by 104 page units, 5.2 a metre either way.
    np.testing.assert_allclose([float(v) for v in placement[1].split()], [156, 0, 0, 104, 60, 312])
