"""Euler deconvolution depths and model sections: independent of the inversion, checked on synthetics."""

from __future__ import annotations

import json
import math
import re

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.magnetics import euler, sections

EPSG = 32649
FIELD = (59_188.0, 69.0, -8.8)
#: A reading's mark on a figure page: a rectangle on a content line of its own.
MARK = re.compile(r"^[-\d.]+ [-\d.]+ [-\d.]+ [-\d.]+ re$", re.MULTILINE)


def _marks(content: str) -> int:
    return len(MARK.findall(content))


def _dipole_grid(depth: float, spacing: float = 10.0, half: float = 400.0):
    """TMI of a dipole ``depth`` below a flat observation plane, with its upward derivative."""

    hm = pytest.importorskip("harmonica")
    eastings = np.arange(-half, half + spacing / 2, spacing)
    northings = np.arange(-half, half + spacing / 2, spacing)
    xx, yy = np.meshgrid(eastings, northings)
    inclination, declination = FIELD[1], FIELD[2]
    unit = np.array(
        [
            math.cos(math.radians(inclination)) * math.sin(math.radians(declination)),
            math.cos(math.radians(inclination)) * math.cos(math.radians(declination)),
            -math.sin(math.radians(inclination)),
        ]
    )
    moment = unit * 5.0e6  # A m^2, magnetised along the field

    def tmi(height: float) -> np.ndarray:
        coordinates = (xx.ravel(), yy.ravel(), np.full(xx.size, height))
        b_e, b_n, b_u = hm.dipole_magnetic(coordinates, (0.0, 0.0, -depth), moment, field="b")
        return (b_e * unit[0] + b_n * unit[1] + b_u * unit[2]).reshape(xx.shape)

    field = tmi(0.0)
    derivative_up = (tmi(1.0) - tmi(-1.0)) / 2.0
    return field, derivative_up, eastings, northings


def test_euler_recovers_a_dipole_depth_with_structural_index_three():
    depth = 60.0
    field, derivative_up, eastings, northings = _dipole_grid(depth)
    solutions = euler.euler_solutions(
        field,
        eastings,
        northings,
        vertical_derivative_up=derivative_up,
        structural_index=3.0,
        settings=euler.EulerSettings(window_cells=11, min_window_range_nt=2.0),
    )
    assert len(solutions) >= 5
    depths = np.array([s["depth_below_plane_m"] for s in solutions])
    offsets = np.hypot([s["easting"] for s in solutions], [s["northing"] for s in solutions])
    # The cloud clusters on the source: the median depth within 15 % and the position within a window.
    assert float(np.median(depths)) == pytest.approx(depth, rel=0.15)
    assert float(np.median(offsets)) < 110.0
    assert all(s["depth_error_m"] <= 0.2 * s["depth_below_plane_m"] for s in solutions)
    # A flat window has nothing to solve for.
    flat = euler.euler_solutions(
        np.zeros_like(field),
        eastings,
        northings,
        vertical_derivative_up=np.zeros_like(field),
        structural_index=3.0,
    )
    assert flat == []
    with pytest.raises(ValueError):
        euler.euler_solutions(
            field[:5],
            eastings,
            northings,
            vertical_derivative_up=derivative_up,
            structural_index=3.0,
        )


def test_euler_index_three_locates_a_sphere_centre_a_radius_below_its_top():
    """Outside a uniformly magnetised sphere the field is its centre dipole's, so N = 3 finds the
    centre: for a 30 m sphere 60 m down, 30 m deeper than the body's top."""

    centre, radius = 60.0, 30.0
    field, derivative_up, eastings, northings = _dipole_grid(centre)
    solutions = euler.euler_solutions(
        field,
        eastings,
        northings,
        vertical_derivative_up=derivative_up,
        structural_index=3.0,
        settings=euler.EulerSettings(window_cells=11, min_window_range_nt=2.0),
    )
    depth = float(np.median([s["depth_below_plane_m"] for s in solutions]))
    assert abs(depth - centre) < abs(depth - (centre - radius)) / 3
    assert euler.STRUCTURAL_INDEX_DEPTH_POINT[3.0] == "centre of the sphere or dipole"


def test_solutions_get_ground_depths_and_are_written_read_and_matched_to_picks(tmp_path):
    import geopandas as gpd
    from shapely.geometry import Point

    field, derivative_up, eastings, northings = _dipole_grid(60.0)
    frame = euler.solutions_for_grids(
        {"residual_tmi": field, "first_vertical_derivative": -derivative_up},
        eastings,
        northings,
        plane_elevation_m=1_080.0,
        terrain_of=lambda e, n: np.full(len(np.asarray(e)), 1_050.0),
        structural_indices=(2.0, 3.0),
        window_cells=11,
    )
    assert not frame.empty and set(frame["structural_index"]) == {2.0, 3.0}
    # Plane at 1080 m, ground at 1050 m: a source 60 m below the plane is 30 m below ground.
    sphere = frame[frame["structural_index"] == 3.0]
    assert float(sphere["depth_below_ground_m"].median()) == pytest.approx(30.0, abs=12.0)
    assert (
        frame["meaning"]
        == frame["structural_index"].map(
            {2.0: "pipe / horizontal cylinder", 3.0: "sphere / dipole"}
        )
    ).all()
    assert euler.solutions_for_grids(
        {}, eastings, northings, plane_elevation_m=0.0, terrain_of=None
    ).empty

    path = euler.write_euler_solutions(tmp_path, "XV_Test", EPSG, frame)
    assert path is not None and path.name == "XV_Test_Phase11_Magnetic_Euler_Solutions_v01.gpkg"
    loaded = euler.load_euler_solutions(tmp_path, "XV_Test")
    assert loaded is not None and len(loaded) == len(frame) and loaded.crs.to_epsg() == EPSG
    assert euler.load_euler_solutions(tmp_path, "nobody") is None
    assert euler.write_euler_solutions(tmp_path, "empty", EPSG, frame.iloc[:0]) is None

    picks = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"anomaly_id": ["AN-001", "AN-009"]},
        geometry=[Point(0.0, 0.0), Point(5_000.0, 5_000.0)],
        crs=f"EPSG:{EPSG}",
    )
    near = euler.depths_near_picks(loaded, picks, radius_m=200.0)
    assert set(near["anomaly_id"]) == {"AN-001"}  # nothing within reach of the far pick
    sphere_row = near[near["structural_index"] == 3.0].iloc[0]
    assert sphere_row["solutions"] >= 5 and sphere_row["depth_median_m"] == pytest.approx(
        30.0, abs=12.0
    )
    assert euler.depths_near_picks(None, picks).empty


def _parts():
    return pd.DataFrame(
        {
            "part_id": ["B-MVI-p97-1", "B-MVI-p97-2", "B-MVI-p90-1", "B-MVI-p97-3"],
            "body": ["b"] * 4,
            "part": [1, 2, 1, 3],
            "percentile": [97.0, 97.0, 90.0, 97.0],
            "strike_length_m": [2000.0, 700.0, 3000.0, 690.0],
            "across_strike_width_m": [800.0, 300.0, 1000.0, 300.0],
            "vertical_extent_m": [250.0, 170.0, 300.0, 170.0],
            "strike_azimuth_deg": [60.0, np.nan, 61.0, 70.0],
            "centroid_easting_m": [685_400.0, 683_950.0, 685_000.0, 684_000.0],
            "centroid_northing_m": [5_451_300.0, 5_450_450.0, 5_451_100.0, 5_450_500.0],
            "depth_to_top_m": [72.0, 111.0, 8.0, 115.0],
        }
    )


def test_sections_cut_across_the_largest_cores_and_along_the_ip_line():
    import geopandas as gpd
    from shapely.geometry import LineString

    ip_lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_id": ["ZN-L1"]},
        geometry=[LineString([(684_846.0, 5_454_004.0), (686_294.0, 5_454_044.0)])],
        crs=f"EPSG:{EPSG}",
    )
    planned = sections.plan_sections(_parts(), ip_lines, count=4)
    # Two distinct cores (the third core is 70 m from the second and merges), then the IP line.
    assert [s.kind for s in planned] == ["across_strike", "across_strike", "ip_line"]
    first = planned[0]
    assert (
        first.source_id == "B-MVI-p97-1" and first.azimuth_deg == 150.0
    )  # across the 60 deg strike
    assert first.length_m == 2.0 * 800.0 + 600.0
    mid_e = (first.start_easting + first.end_easting) / 2.0
    mid_n = (first.start_northing + first.end_northing) / 2.0
    assert (round(mid_e), round(mid_n)) == (685_400, 5_451_300)
    second = planned[1]
    assert second.azimuth_deg == 0.0 and second.length_m == 1500.0  # no strike: a north-south cut
    assert "top 111 m" in second.basis
    ip = planned[2]
    assert ip.source_id == "ZN-L1" and ip.length_m == pytest.approx(1448.6, abs=0.1)
    assert 80.0 < ip.azimuth_deg < 95.0 and ip.basis.startswith("along acquired IP line")
    distance, east, north = ip.coordinates(step_m=50.0)
    assert distance[0] == 0.0 and distance[-1] == pytest.approx(ip.length_m)
    assert east[0] == 684_846.0 and north[-1] == 5_454_044.0
    assert sections.plan_sections(None, None) == []


def test_section_sampling_reads_the_grid_in_the_vertical_plane_and_projects_holes(tmp_path):
    grid = np.full((6, 20, 30), np.nan)  # z, y, x
    origin = (1000.0, 2000.0, 700.0)
    cell = 10.0
    grid[:, 5:10, 10:20] = 0.02  # a box 100 m wide (x 1100-1200) and 50 m long (y 2050-2100)
    grid[2, :, :] = np.where(np.isnan(grid[2]), np.nan, 0.05)
    line = sections.SectionLine(
        "S01", "across_strike", 1050.0, 2075.0, 1250.0, 2075.0, 90.0, 200.0, "test"
    )
    distance, elevations, values = sections.sample_section(grid, origin, cell, line, step_m=10.0)
    assert values.shape == (6, 21) and elevations.tolist() == [
        705.0,
        715.0,
        725.0,
        735.0,
        745.0,
        755.0,
    ]
    assert np.isnan(values[0, 0]) and values[0, 10] == 0.02 and values[2, 10] == 0.05
    assert np.isnan(values[0, 20])  # x = 1250 is outside the box

    written = sections.write_sections(tmp_path, "XV_Test", EPSG, [line])
    assert (
        written is not None and written.name == "XV_Test_Phase11_Magnetic_Model_Sections_v01.gpkg"
    )
    assert (tmp_path / "XV_Test_Phase11_Magnetic_Model_Sections_v01.json").is_file()
    assert sections.write_sections(tmp_path, "none", EPSG, []) is None


def _scope_with_model(inversion_dir, scope: str = "regional"):
    """A voxel scalar model with sensitivity and DOI arrays, its residual table and metadata."""

    import json

    import pyvista as pv

    scope_dir = inversion_dir / scope
    scope_dir.mkdir(parents=True)
    cell = 20.0
    origin = (684_000.0, 5_450_000.0, 700.0)
    image = pv.ImageData(dimensions=(41, 31, 16), spacing=(cell, cell, cell), origin=origin)
    centres = np.asarray(image.cell_centers().points)
    chi = np.full(len(centres), 0.001)
    inside = (
        (abs(centres[:, 0] - 684_400.0) < 120.0)
        & (abs(centres[:, 1] - 5_450_300.0) < 60.0)
        & (centres[:, 2] < 940.0)
        & (centres[:, 2] > 800.0)
    )
    chi[inside] = 0.05
    grid = image.cast_to_unstructured_grid()
    grid.cell_data["susceptibility_si"] = chi
    grid.cell_data["sensitivity"] = (
        np.linspace(1.0, 0.0, len(centres))[::-1] + centres[:, 2] / 1000.0
    )
    grid.cell_data["doi_index"] = np.where(centres[:, 2] < 760.0, 0.9, 0.1)
    grid.save(scope_dir / f"{scope}_Scalar_Susceptibility_Model_v01.vtu")
    rng = np.random.default_rng(3)
    n = 400
    east = rng.uniform(684_000.0, 684_800.0, n)
    north = rng.uniform(5_450_000.0, 5_450_600.0, n)
    observed = 80.0 * np.exp(
        -(((east - 684_400.0) / 150.0) ** 2 + ((north - 5_450_300.0) / 90.0) ** 2)
    )
    predicted = observed * 0.95
    pd.DataFrame(
        {
            "easting_m": east,
            "northing_m": north,
            "observed_nt": observed,
            "predicted_nt": predicted,
            "residual_nt": observed - predicted,
            "uncertainty_nt": np.full(n, 2.0),
        }
    ).to_parquet(scope_dir / f"{scope}_Scalar_Data_Residuals_v01.parquet", index=False)
    (scope_dir / f"{scope}_Inversion_Metadata_v01.json").write_text(
        json.dumps(
            {
                "scope": scope,
                "observations": n,
                "active_cells": int(len(centres)),
                "base_cell_m": cell,
                "depth_core_m": 250.0,
                "uncertainty_min_nt": 2.0,
                "uncertainty_max_nt": 2.0,
                "uncertainty": "explicit inversion noise floor",
                "inducing_field": {
                    "amplitude_nt": FIELD[0],
                    "inclination_deg": FIELD[1],
                    "declination_deg": FIELD[2],
                    "h_a_per_m": 47.1,
                },
                "fit": {"scalar_rmse_nt": 2.1, "scalar_normalized_rmse": 1.05},
                "convergence": {
                    "scalar": {
                        "iterations": 6,
                        "phi_d": 420.0,
                        "history": {
                            "beta": [1000.0, 500.0, 250.0, 125.0, 62.0, 31.0],
                            "phi_d": [9000.0, 4000.0, 1800.0, 900.0, 520.0, 420.0],
                            "phi_m": [0.0, 10.0, 40.0, 90.0, 140.0, 170.0],
                        },
                    }
                },
                "depth_of_investigation": {
                    "status": "ESTIMATED",
                    "threshold": 0.4,
                    "doi_depth_m": 190.0,
                },
                "constraints": {"status": "NONE", "constrained_cells": 0},
                "display_cutoff": {"min_sensitivity_percentile": 25.0},
            }
        ),
        encoding="utf-8",
    )
    return scope_dir


def test_section_prefers_its_source_model_when_ground_and_airborne_grids_overlap():
    from mining_pipeline.products import inversion_figures as qc

    parts = pd.DataFrame(
        {
            "scope": ["block_MAG_B03"],
            "part_id": ["MAG-B03-MVI-p97-1"],
            "percentile": [97.0],
            "strike_length_m": [200.0],
            "across_strike_width_m": [100.0],
            "vertical_extent_m": [100.0],
            "centroid_easting_m": [100.0],
            "centroid_northing_m": [100.0],
        }
    )
    line = sections.plan_sections(parts)[0]
    assert line.source_scope == "block_MAG_B03"
    grid = {
        "susceptibility": {"origin": (0.0, 0.0, 0.0), "cell": 100.0, "grid": np.ones((3, 3, 3))}
    }
    assert qc._scope_for(line, {"block_GROUND_B01": grid, "block_MAG_B03": grid}) == "block_MAG_B03"


def test_vector_grid_does_not_reuse_a_legacy_scalar_doi(tmp_path):
    import pyvista as pv

    scope_dir = _scope_with_model(tmp_path)
    scalar_path = scope_dir / f"{scope_dir.name}_Scalar_Susceptibility_Model_v01.vtu"
    grid = pv.read(scalar_path)
    grid.cell_data["magnetization_amplitude_si"] = grid.cell_data["susceptibility_si"]
    grid.save(scope_dir / f"{scope_dir.name}_MVI_Sparse_Spherical_Model_v01.vtu")
    scalar_path.unlink()
    loaded = sections.load_scope_grids(
        scope_dir,
        epsg=EPSG,
        terrain_of=lambda x, y: np.full(len(x), 1000.0),
        cutoff_percentile=None,
    )
    assert "mvi_amplitude" in loaded and "doi_index" not in loaded


def test_qc_section_and_euler_sheets_render_from_a_campaign_folder(tmp_path):
    import geopandas as gpd
    from affine import Affine
    from shapely.geometry import Point

    from mining_pipeline.products import inversion_figures as qc
    from mining_pipeline.products import pdf_map

    inversion_dir = tmp_path / "inversion"
    _scope_with_model(inversion_dir)
    subtitle = "test | run | PROVISIONAL / INVERSION_READY | EPSG:32649"

    qc_pages = qc.inversion_qc_pages(inversion_dir, subtitle, first_page=3)
    assert len(qc_pages) == 1  # scalar residuals only; no MVI table was written
    assert "Inversion QC: regional, scalar susceptibility" in qc_pages[0].content
    assert "target phi_d = N = 400" in qc_pages[0].content
    assert "6 iterations" in qc_pages[0].content
    # Every observation is a mark of its own on each of the three maps, not a pixel of a coarser
    # image another observation could paint over.
    residuals = inversion_dir / "regional" / "regional_Scalar_Data_Residuals_v01.parquet"
    observations = len(pd.read_parquet(residuals))
    assert not qc_pages[0].images and _marks(qc_pages[0].content) == 3 * observations
    assert qc.inversion_qc_pages(tmp_path / "nowhere", subtitle, 1) == []

    parts = pd.DataFrame(
        {
            "part_id": ["regional-SUS-p97-1"],
            "scope": ["regional"],
            "quantity": ["susceptibility"],
            "body": ["regional_susceptibility_p97_Body_v01"],
            "part": [1],
            "percentile": [97.0],
            "strike_length_m": [240.0],
            "across_strike_width_m": [120.0],
            "vertical_extent_m": [140.0],
            "strike_azimuth_deg": [90.0],
            "centroid_easting_m": [684_400.0],
            "centroid_northing_m": [5_450_300.0],
            "depth_to_top_m": [60.0],
        }
    )
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[Point(684_400.0, 5_450_300.0).buffer(600.0)], crs=f"EPSG:{EPSG}"
    )
    residual = np.zeros((60, 80))
    transform = Affine(10.0, 0.0, 684_000.0, 0.0, -10.0, 5_450_600.0)
    from mining_pipeline.core.magnetics import sections

    def terrain(e, n):
        return np.full(len(np.asarray(e)), 1_000.0)

    planned = sections.plan_sections(parts, count=4)
    written = sections.write_sections(tmp_path, "XV_Test", EPSG, planned)
    loaded = sections.load_scope_grids(
        inversion_dir / "regional", epsg=EPSG, terrain_of=terrain, cutoff_percentile=25.0
    )
    residuals = pd.read_parquet(
        inversion_dir / "regional/regional_Scalar_Data_Residuals_v01.parquet"
    )
    pages = [
        qc._section_page(
            line,
            planned,
            loaded,
            "regional",
            residual_grid=residual,
            transform=transform,
            residuals=residuals,
            terrain_of=terrain,
            boundary=boundary,
            field_nt=FIELD[0],
            cutoff_percentile=25.0,
            core_depth_m=250.0,
            subtitle=subtitle,
            page_number=4 + index,
        )
        for index, line in enumerate(planned)
    ]
    assert len(pages) == 1 and written is not None and written.is_file()
    section = pages[0]
    assert "Model section S01: across the strike of regional-SUS-p97-1" in section.content
    assert "proposed" not in section.content
    assert {"Sec0", "Doi0", "Loc"} <= set(section.images)
    assert "No second model for this scope." in section.content
    text = " ".join(re.findall(r"\(([^()]*)\) Tj", section.content))
    assert "DOI above 0.4" in text
    assert "Vector DOI is not estimated" in text
    assert (tmp_path / "XV_Test_Phase11_Magnetic_Model_Sections_v01.json").is_file()
    assert sections.plan_sections(None, None) == []
    assert sections.write_sections(tmp_path / "empty", "x", EPSG, []) is None

    field, derivative_up, eastings, northings = _dipole_grid(60.0)
    solutions = euler.solutions_for_grids(
        {"residual_tmi": field, "first_vertical_derivative": -derivative_up},
        eastings + 684_400.0,
        northings + 5_450_300.0,
        plane_elevation_m=1_040.0,
        terrain_of=lambda e, n: np.full(len(np.asarray(e)), 1_000.0),
        structural_indices=(1.0, 2.0, 3.0),
    )
    solutions = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        solutions,
        geometry=gpd.points_from_xy(solutions["easting"], solutions["northing"]),
        crs=f"EPSG:{EPSG}",
    )
    picks = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"anomaly_id": ["AN-001"]}, geometry=[Point(684_400.0, 5_450_300.0)], crs=f"EPSG:{EPSG}"
    )
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[boundary.geometry.iloc[0].exterior], crs=f"EPSG:{EPSG}"
    )
    frame = pdf_map.map_frame(tuple(boundary.total_bounds))
    page = qc.euler_page(
        frame,
        np.flipud(field),
        (684_000.0, 5_449_900.0, 684_800.0, 5_450_700.0),
        solutions,
        picks,
        parts,
        boundary,
        lines,
        picks,
        subtitle=subtitle,
        page_number=9,
        window_m=110.0,
    )
    assert "Euler deconvolution depths" in page.content and "110 m windows" in page.content
    assert "AN-001" in page.content and "sphere / dipole" in page.content
    # An Euler depth and a core top are different features of a body, computed from one dataset.
    wording = " ".join(re.findall(r"\(([^()]*)\) Tj", page.content))
    assert "centre of the sphere or dipole" in wording
    assert "consistency check" in wording
    assert "model is wrong" not in wording
    assert qc.core_tops_near_picks(parts, picks) == {"AN-001": 60.0}
    assert qc.core_tops_near_picks(parts.iloc[:0], picks) == {}

    figures = qc.write_campaign_figures(
        tmp_path,
        "XV_Test",
        epsg=EPSG,
        grids={"residual_tmi": residual},
        transform=transform,
        section_lines=planned,
        terrain_of=terrain,
        boundary=boundary,
        lines=lines,
        anomalies=picks,
        euler_solutions=solutions,
        cutoff_percentile=25.0,
    )
    bundle = json.loads(figures[0].read_text(encoding="utf8"))
    rendered = [record["content"] for record in bundle["pages"]]
    qualifications = bundle["qualifications"]
    assert len(rendered) == 3
    assert "DOI above 0.4" in " ".join(re.findall(r"\(([^()]*)\) Tj", rendered[1]))
    assert "Euler deconvolution depths" in rendered[2]
    assert qualifications and "do not establish unique geology" in qualifications[0]


@pytest.mark.parametrize("contact_constant_nt", [0.0, 20.0])
def test_euler_index_zero_locates_a_contact_like_source(contact_constant_nt):
    """With N = 0 there is no background term; a contact's constant takes its place.

    The field a (x - x0) / R + b ln R, with R the distance to the source, satisfies Euler's
    equation for N = 0 with the constant b on the right-hand side, the form Reid et al. (1990)
    give for a magnetic contact; b = 0 is a field homogeneous of degree zero.
    """

    x0, y0, depth = -1.0, -2.0, 60.0
    eastings = northings = np.arange(-300.0, 300.1, 10.0)
    xx, yy = np.meshgrid(eastings, northings)
    dx, dy, dz = xx - x0, yy - y0, -depth
    distance = np.sqrt(dx**2 + dy**2 + dz**2)
    field = 100.0 * dx / distance + contact_constant_nt * np.log(distance)
    downward = -100.0 * dx * dz / distance**3 + contact_constant_nt * dz / distance**2

    solutions = euler.euler_solutions(
        field,
        eastings,
        northings,
        vertical_derivative_up=-downward,
        structural_index=0.0,
        settings=euler.EulerSettings(window_cells=11, min_window_range_nt=2.0),
    )

    assert len(solutions) >= 3
    located = np.median(
        [[s["easting"], s["northing"], s["depth_below_plane_m"]] for s in solutions], axis=0
    )
    np.testing.assert_allclose(located, [x0, y0, depth], atol=3.0)
    assert all(math.isnan(s["background_nt"]) for s in solutions)


def test_a_solution_without_ground_beneath_it_is_counted_not_kept():
    """MAG-07: the one-cell rule is judged against the ground, so a solution where the terrain is
    missing cannot pass it; it is left out and counted, and the rest keep their depths."""

    field, derivative_up, eastings, northings = _dipole_grid(60.0)
    grids = {"residual_tmi": field, "first_vertical_derivative": -derivative_up}

    def solve(terrain_of):
        return euler.solutions_for_grids(
            grids,
            eastings,
            northings,
            plane_elevation_m=1_080.0,
            terrain_of=terrain_of,
            structural_indices=(2.0, 3.0),
            window_cells=11,
        )

    everywhere = solve(lambda e, n: np.full(len(np.asarray(e)), 1_050.0))
    assert len(everywhere) and everywhere.attrs["solutions_without_ground"] == 0

    nowhere = solve(lambda e, n: np.full(len(np.asarray(e)), np.nan))
    assert nowhere.empty
    assert nowhere.attrs["solutions_without_ground"] >= len(everywhere)

    east = solve(lambda e, n: np.where(np.asarray(e) >= 0.0, 1_050.0, np.nan))
    assert np.isfinite(east["depth_below_ground_m"]).all() and (east["easting"] >= 0.0).all()
    assert east.attrs["solutions_without_ground"] > 0
    kept = everywhere[everywhere["easting"] >= 0.0]
    assert len(east) == len(kept)
    assert east["depth_below_ground_m"].to_numpy() == pytest.approx(
        kept["depth_below_ground_m"].to_numpy()
    )
