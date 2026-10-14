"""The body figures: the drawn body is the measured body, and its dimensions are on the page."""

from __future__ import annotations

import json
from itertools import product

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.interpretation import target_table
from mining_pipeline.products import body_figures, color_ramps, scientific_report

pytest.importorskip("matplotlib")
pytest.importorskip("skimage")


def test_magnetic_plan_colours_share_signed_endpoints_and_neutral_zero():
    fig = body_figures._figure(4, 3)
    ax = fig.subplots()
    values = np.array([-10.0, 0.0, 10.0])
    body_figures._plan_scatter(
        ax,
        [0, 1, 2],
        [0, 1, 0],
        values,
        title="Residual",
        vmin=-10,
        vmax=10,
        unit="nT",
    )
    body_figures.figure_to_image(fig)
    scale = color_ramps.resolve_scale(
        color_ramps.quantity_style("magnetic_residual", unit="nT"), values, limits=(-10, 10)
    )
    np.testing.assert_allclose(
        ax.collections[0].get_facecolors(), color_ramps.colourize(values, scale) / 255
    )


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


def test_the_body_archive_stores_the_cells_the_table_measured(tmp_path):
    """The archive holds the cell set the row was measured on, not a re-contour."""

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
    with np.load(archive) as saved:
        assert np.array_equal(saved["B02-MVI-01/ijk"], np.argwhere(mask))
        assert tuple(saved["B02-MVI-01/origin"]) == origin
        assert saved["B02-MVI-01/cell"].tolist() == [25.0]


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


def _cube_vertices(cells: target_table.BodyCells) -> np.ndarray:
    offsets = np.asarray(list(product((-cells.cell / 2, cells.cell / 2), repeat=3)))
    return (cells.points[:, None, :] + offsets[None, :, :]).reshape(-1, 3)


def test_rotated_dimension_spans_match_all_eight_corners_of_every_cube():
    points = np.asarray(
        [(10.0 * step, 10.0 * north, -10.0 * step) for step in range(12) for north in range(20)]
    )
    cells = target_table.BodyCells("test", points, 10.0)
    frame = body_figures._frame(cells)
    projected_vertices = _cube_vertices(cells) @ frame.axes.T

    for index in range(3):
        assert frame.span(index) == pytest.approx(
            np.ptp(projected_vertices[:, index]), rel=0, abs=1e-10
        )


def test_asymmetric_dimension_endpoints_reach_the_actual_projected_support_planes():
    cells = target_table.BodyCells(
        "test",
        np.asarray([[0, 0, 0], [10, 0, 0], [20, 0, 0], [20, 10, 0], [20, 20, 0]], dtype=float),
        10.0,
    )
    frame = body_figures._frame(cells)
    assert frame.centroid == pytest.approx(cells.points.mean(axis=0))
    projected_vertices = _cube_vertices(cells) @ frame.axes.T

    for index in range(3):
        endpoints = np.asarray(frame.segment(index)) @ frame.axes[index]
        assert endpoints == pytest.approx(
            [projected_vertices[:, index].min(), projected_vertices[:, index].max()],
            rel=0,
            abs=1e-10,
        )


def _capture_figure(monkeypatch):
    rendered = []
    render = body_figures.figure_to_image

    def capture(fig):
        rendered.append(fig)
        return render(fig)

    monkeypatch.setattr(body_figures, "figure_to_image", capture)
    return rendered


def _figure_text(fig) -> str:
    labels = [text.get_text() for text in fig.texts]
    for ax in fig.axes:
        labels.extend(text.get_text() for text in ax.texts)
        labels.extend((ax.get_title(), ax.get_xlabel(), ax.get_ylabel()))
        legend = ax.get_legend()
        if legend is not None:
            labels.extend(text.get_text() for text in legend.get_texts())
    return "\n".join(labels)


def test_body_figure_labels_minor_extent_geometric_without_inventing_true_thickness(monkeypatch):
    rendered = _capture_figure(monkeypatch)
    row = _row()
    row["true_thickness_m"] = None
    row["geometric_minor_axis_extent_m"] = 175.0
    body_figures.body_figure(row, _ellipsoid_cells(), method="MVI")

    text = _figure_text(rendered[0])
    assert "geometric minor axis" in text
    assert "true thickness" not in text.lower()
    assert "across dip" not in text.lower()
    assert row["true_thickness_m"] is None


def test_a_single_cube_renders_with_explicitly_unresolved_body_axes(monkeypatch):
    rendered = _capture_figure(monkeypatch)
    cells = target_table.BodyCells("test", np.asarray([[0.0, 0.0, 0.0]]), 10.0)
    image = body_figures.body_figure({"true_thickness_m": None}, cells, method="IP3D")

    assert image.width == 1000 and image.height == 380
    assert "geometric axes unresolved" in _figure_text(rendered[0])
    assert [body_figures._frame(cells).span(index) for index in range(3)] == pytest.approx(
        [10.0, 10.0, 10.0]
    )


def test_depth_line_uses_its_local_surface_and_paired_face_position(monkeypatch):
    segments = []
    draw = body_figures._dimension_3d

    def capture(ax, p0, p1, label, colour):
        if colour == body_figures.DIMENSION_COLOURS["depth"]:
            segments.append((p0, p1))
        draw(ax, p0, p1, label, colour)

    monkeypatch.setattr(body_figures, "_dimension_3d", capture)
    row = _row()
    row.update(
        ground_elevation_m=1025.0,
        ground_elevation_basis="volume-weighted mean of local ground at cell XY",
        depth_to_top_m=100.0,
        depth_to_top_easting_m=500_050.0,
        depth_to_top_northing_m=5_450_020.0,
        depth_to_top_elevation_m=860.0,
    )
    body_figures.body_figure(row, _ellipsoid_cells(), method="MVI")

    assert len(segments) == 1
    assert np.asarray(segments[0]) == pytest.approx(
        np.asarray([[500_050.0, 5_450_020.0, 960.0], [500_050.0, 5_450_020.0, 860.0]]),
        rel=0,
        abs=1e-9,
    )


def test_surface_reaching_top_depth_uses_the_recorded_ground_below_the_raw_voxel_face():
    row = {
        "depth_to_top_m": 0.0,
        "depth_to_top_easting_m": 10.0,
        "depth_to_top_northing_m": 20.0,
        "depth_to_top_elevation_m": 90.0,
        "depth_to_top_ground_elevation_m": 87.0,
    }
    segment = body_figures._depth_segment(row, "top")
    assert segment is not None
    assert np.asarray(segment) == pytest.approx(
        np.asarray([[10.0, 20.0, 87.0], [10.0, 20.0, 87.0]])
    )
    assert row["depth_to_top_elevation_m"] == 90.0


def test_mean_ground_reference_does_not_create_a_depth_line_without_local_face_position(
    monkeypatch,
):
    segments = []
    draw = body_figures._dimension_3d

    def capture(ax, p0, p1, label, colour):
        if colour == body_figures.DIMENSION_COLOURS["depth"]:
            segments.append((p0, p1))
        draw(ax, p0, p1, label, colour)

    monkeypatch.setattr(body_figures, "_dimension_3d", capture)
    row = _row()
    row["ground_elevation_basis"] = "volume-weighted mean of local ground at cell XY"
    body_figures.body_figure(row, _ellipsoid_cells(), method="MVI")
    assert segments == []


def test_vertical_projection_keeps_a_single_cube_centred_on_its_physical_support():
    cells = target_table.BodyCells("test", np.asarray([[0.0, 0.0, 0.0]]), 10.0)
    fig = body_figures._figure(4, 4)
    ax = fig.add_subplot()
    body_figures._section_panel(ax, {}, cells, body_figures._frame(cells), "#6c3483")

    if ax.images:
        image = ax.images[0]
        rows, columns = np.nonzero(np.isfinite(image.get_array()))
        left, right, bottom, top = image.get_extent()
        dy, dx = np.asarray(image.get_array()).shape
        vertices = np.asarray(
            [
                [
                    left + columns.min() * (right - left) / dx,
                    bottom + rows.min() * (top - bottom) / dy,
                ],
                [
                    left + (columns.max() + 1) * (right - left) / dx,
                    bottom + (rows.max() + 1) * (top - bottom) / dy,
                ],
            ]
        )
    else:
        vertices = np.vstack(
            [path.vertices for collection in ax.collections for path in collection.get_paths()]
        )
    assert vertices.min(axis=0) == pytest.approx([-5.0, -5.0])
    assert vertices.max(axis=0) == pytest.approx([5.0, 5.0])


def _deep_cube():
    points = np.asarray(
        list(product((500_005.0, 500_015.0), (5_450_005.0, 5_450_015.0), (705.0, 715.0)))
    )
    row = {
        "ground_elevation_m": 1000.0,
        "ground_elevation_basis": "volume-weighted mean of local ground at cell XY",
        "elevation_top_m": 720.0,
        "elevation_bottom_m": 700.0,
        "vertical_extent_m": 20.0,
        "true_thickness_m": None,
    }
    for face, elevation in (("top", 720.0), ("bottom", 700.0)):
        row.update(
            {
                f"depth_to_{face}_m": 1000.0 - elevation,
                f"depth_to_{face}_easting_m": 500_005.0,
                f"depth_to_{face}_northing_m": 5_450_005.0,
                f"depth_to_{face}_elevation_m": elevation,
                f"depth_to_{face}_ground_elevation_m": 1000.0,
            }
        )
    return row, target_table.BodyCells("IP3D-01", points, 10.0)


def test_deep_small_body_projection_dimension_labels_do_not_overlap(monkeypatch):
    rendered = _capture_figure(monkeypatch)
    row, cells = _deep_cube()
    body_figures.body_figure(row, cells, method="IP3D")
    fig = rendered[0]
    ax = fig.axes[2]
    labels = [text for text in ax.texts if text.get_text()]
    legend = ax.get_legend()
    if legend is not None:
        labels.extend(legend.get_texts())
    boxes = [text.get_window_extent(fig.canvas.get_renderer()) for text in labels]
    assert len(boxes) >= 4
    assert all(not left.overlaps(right) for i, left in enumerate(boxes) for right in boxes[i + 1 :])


def test_deep_small_body_oblique_aspect_is_legible_and_explicitly_schematic(monkeypatch):
    rendered = _capture_figure(monkeypatch)
    row, cells = _deep_cube()
    body_figures.body_figure(row, cells, method="IP3D")
    ax = rendered[0].axes[0]
    aspect = ax.get_box_aspect()
    assert aspect[2] / max(aspect[:2]) <= 2.0 + 1e-12
    assert "schematic" in ax.get_title()
    assert ax.get_zlim()[0] <= 700 and ax.get_zlim()[1] >= 1000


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
    image = body_figures.body_figure(_row("B01-MVI-01"), cells, method="MVI")
    graphs = body_figures.FigureSources(deliverables, "X").graphs_for("B01-MVI-01")
    assert graphs is not None
    path = scientific_report.write_report(
        scientific_report.Report(
            "T",
            sections=(
                scientific_report.Section(
                    "Body dimensions",
                    (
                        scientific_report.Figure(
                            image,
                            "B01-MVI-01: depth to top 150 m; thickness 175 m; length 625 m; width 325 m",
                        ),
                        scientific_report.Figure(
                            graphs, "Observed, predicted and residual data; nT"
                        ),
                    ),
                ),
            ),
        ),
        tmp_path / "report.pdf",
    )
    raw = path.read_bytes()
    assert raw.count(b"/Subtype /Image") == 2
    text = raw.decode("latin-1")
    assert "depth to top 150 m" in text and "thickness 175 m" in text


def test_missing_archive_does_not_invent_data_figures(tmp_path):
    assert body_figures.FigureSources(tmp_path, "X").graphs_for("B01-MVI-01") is None
