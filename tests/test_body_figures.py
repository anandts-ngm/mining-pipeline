"""The body figures: the drawn body is the measured body, and its dimensions are on the page."""

from __future__ import annotations

import json
import re

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.interpretation import target_table
from mining_pipeline.products import body_figures, dimension_sheet

pytest.importorskip("matplotlib")
pytest.importorskip("skimage")


def _ellipsoid_cells(cell: float = 25.0) -> target_table.BodyCells:
    """A tilted ellipsoid of 25 m cells: long axis E-W, 600 x 300 x 150 m."""

    xs = np.arange(-300.0, 301.0, cell)
    ys = np.arange(-150.0, 151.0, cell)
    zs = np.arange(-75.0, 76.0, cell)
    gx, gy, gz = np.meshgrid(xs, ys, zs, indexing="ij")
    inside = (gx / 300.0) ** 2 + (gy / 150.0) ** 2 + (gz / 75.0) ** 2 <= 1.0
    points = np.column_stack((gx[inside] + 500_000.0, gy[inside] + 5_450_000.0, gz[inside] + 800.0))
    return target_table.BodyCells(target_id="B01-MVI-01", points=points, cell=cell)


def _row(target_id: str = "B01-MVI-01") -> dict:
    return {
        "target_id": target_id,
        "volume_m3": 1.2e7,
        "volume_m3_low": 8.0e6,
        "volume_m3_high": 1.9e7,
        "depth_to_top_m": 150.0,
        "depth_to_top_m_low": 140.0,
        "depth_to_top_m_high": 170.0,
        "depth_to_bottom_m": 300.0,
        "true_thickness_m": 175.0,
        "length_m": 625.0,
        "width_m": 325.0,
        "vertical_extent_m": 150.0,
        "ground_elevation_m": 1_025.0,
        "elevation_top_m": 875.0,
        "elevation_bottom_m": 725.0,
        "value_max": 1.2,
        "doi_constrained_fraction": 1.0,
    }


def test_the_body_archive_round_trips_the_cells_the_table_measured(tmp_path):
    """What the figure draws must be the cell set the row was measured on, not a re-contour."""

    from mining_pipeline.core.interpretation import target_geometry as tg

    mask = np.zeros((4, 5, 6), dtype=bool)
    mask[1:3, 1:4, 2:5] = True
    origin = (500_000.0, 5_450_000.0, 700.0)
    target = tg.VolumeTarget(
        target_id="B02-MVI-01", source="test", quantity="q", unit="u", cell_count=int(mask.sum())
    )
    archive = target_table.write_body_archive(
        tmp_path / "bodies.npz",
        [target],
        masks={"B02-MVI-01": mask},
        lattices={"MAG_B02:MVI": (origin, 25.0, mask.shape)},
    )
    cells = target_table.read_body_archive(archive)["B02-MVI-01"]
    assert cells.cell == 25.0 and len(cells.points) == int(mask.sum())
    xs, ys, zs = tg._axis_centres(origin, 25.0, mask.shape)
    iz, iy, ix = np.nonzero(mask)
    expected = np.column_stack((xs[ix], ys[iy], zs[iz]))
    assert np.allclose(np.sort(cells.points, axis=0), np.sort(expected, axis=0))


def test_scopes_are_read_from_the_target_id():
    assert body_figures.scope_of("B02-MVI-01") == ("block_MAG_B02", "MVI")
    assert body_figures.scope_of("G01-SCALAR-03") == ("block_GROUND_B01", "SCALAR")
    assert body_figures.scope_of("IP3D-02") == ("IP_3D", "IP3D")
    assert body_figures.scope_of("regional-MVI-01") == ("regional", "MVI")
    assert body_figures.scope_of("ZN-L6-IP01") is None


def test_the_body_figure_draws_the_ellipsoid_at_its_measured_dimensions():
    cells = _ellipsoid_cells()
    axes, extents, _centroid = body_figures.tg.principal_frame(cells.points)
    # The long axis is E-W, the short one vertical: length ~600 m, thickness ~150 m (+ a cell).
    assert abs(abs(axes[0][0]) - 1.0) < 0.05 and abs(abs(axes[2][2]) - 1.0) < 0.05
    assert 600.0 <= extents[0] + 25.0 <= 650.0 and 150.0 <= extents[2] + 25.0 <= 200.0
    image = body_figures.body_figure(_row(), cells, method="MVI")
    assert image.width == 1000 and image.height == 380
    rgb = np.frombuffer(image.rgb, dtype=np.uint8).reshape(image.height, image.width, 3)
    # The body colour (a red) and each dimension colour appear on the page.
    assert (rgb.astype(int).sum(axis=2) < 700).mean() > 0.02  # something is drawn
    reds = (rgb[..., 0] > 140) & (rgb[..., 1] < 110) & (rgb[..., 2] < 110)
    assert reds.any()


def test_data_graphs_render_from_a_residual_file_and_a_convergence_history(tmp_path):
    rng = np.random.default_rng(3)
    n = 400
    frame = pd.DataFrame(
        {
            "easting_m": 500_000.0 + rng.uniform(0, 1000, n),
            "northing_m": 5_450_000.0 + rng.uniform(0, 1000, n),
            "observed_nt": rng.normal(0, 40, n),
        }
    )
    frame["predicted_nt"] = frame["observed_nt"] + rng.normal(0, 2, n)
    image = body_figures.magnetic_data_graphs(
        frame,
        {"spherical": {"phi_d": [5000.0, 2000.0, 800.0, 420.0], "phi_m": [1, 2, 3, 4]}},
        heading="test block",
    )
    assert image.width == 1000 and image.height == 240

    readings = pd.DataFrame(
        {
            "r_ohm": rng.uniform(1, 100, n),
            "m_mv_v": rng.uniform(1, 30, n),
            "dc_normalised_residual": rng.normal(0, 1, n),
            "ip_normalised_residual": rng.normal(0, 1, n),
        }
    )
    readings["r_predicted_ohm"] = readings["r_ohm"] * rng.uniform(0.9, 1.1, n)
    readings["m_predicted_mv_v"] = readings["m_mv_v"] + rng.normal(0, 0.5, n)
    ip = body_figures.ip_data_graphs(
        readings,
        {
            "dc": {"normalised_rms": 1.1, "target_phi_d": 400, "history": {"phi_d": [900, 500]}},
            "ip": {"normalised_rms": 0.9, "target_phi_d": 400, "history": {"phi_d": [700, 380]}},
        },
        heading="ip test",
    )
    assert ip.width == 1000 and ip.height == 240


def test_the_sheet_gains_one_figure_page_per_body_with_its_numbers_as_text(tmp_path):
    cells = _ellipsoid_cells()
    deliverables = tmp_path / "deliverables"
    scope = deliverables / "inversion" / "block_MAG_B01"
    scope.mkdir(parents=True)
    n = 50
    pd.DataFrame(
        {
            "easting_m": np.linspace(0, 1, n),
            "northing_m": np.linspace(0, 1, n),
            "observed_nt": np.linspace(-5, 5, n),
            "predicted_nt": np.linspace(-5, 5, n),
        }
    ).to_parquet(scope / "block_MAG_B01_MVI_Data_Residuals_v01.parquet")
    (scope / "block_MAG_B01_Inversion_Metadata_v01.json").write_text(
        json.dumps(
            {
                "observations": n,
                "platform": "UAV (MagArrow)",
                "fit": {"mvi_normalized_rmse": 1.2},
                "convergence": {"mvi": {"spherical": {"history": {"phi_d": [100.0, 60.0]}}}},
            }
        ),
        encoding="utf-8",
    )
    rows = [_row("B01-MVI-01"), _row("B01-MVI-02")]  # the second has no cells: no figure page
    result = dimension_sheet.write_dimension_sheet(
        tmp_path / "dims.pdf",
        title="T",
        subtitle="S",
        bodies=rows,
        methods=("MVI",),
        body_cells={"B01-MVI-01": cells},
        sources=body_figures.FigureSources(deliverables, "X"),
    )
    assert result.pages == 2 and result.figure_pages == 1
    raw = result.path.read_bytes()
    assert len(re.findall(rb"/Type\s*/Page[^s]", raw)) == 2
    # Two images on the figure page: the body drawing and the data graphs.
    assert raw.count(b"/Subtype /Image") == 2
    text = raw.decode("latin-1")
    assert "B01-MVI-01 - 3-D magnetic vector inversion" in text
    assert "Depth to top 150" in text and "thickness 175" in text
    assert "length 625" in text and "width 325" in text


def test_the_sheet_without_an_archive_is_the_tables_alone(tmp_path):
    result = dimension_sheet.write_dimension_sheet(
        tmp_path / "dims.pdf", title="T", subtitle="S", bodies=[_row()], methods=("MVI",)
    )
    assert result.pages == 1 and result.figure_pages == 0
