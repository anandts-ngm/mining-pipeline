"""The three opt-in ways to invert a walked survey: readings continued upward first, separate
horizontal and vertical smoothing lengths, and ground cells split finer than the model cell."""

from __future__ import annotations

import contextlib
import io
import json
from dataclasses import replace
from typing import Any

import numpy as np
import pytest

from mining_pipeline.core.magnetics import ensemble
from mining_pipeline.core.magnetics import numerical_inversion as ni
from mining_pipeline.core.magnetics.continuation import continue_readings, continued_along_lines
from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from mining_pipeline.core.magnetics.inversion_mesh import levels_of, surface_levels
from mining_pipeline.core.magnetics.receiver_heights import inside_ground, stand_above_ground
from mining_pipeline.core.magnetics.smoothing import scaled, smoothing_lengths, smoothing_record
from tests.helpers.magnetics import walked_prism_survey, walked_tmi

EPSG = 32649
CELL = 25.0


def _settings(**extra) -> CampaignSettings:
    return CampaignSettings(
        target_epsg=EPSG,
        inversion_observation_selection="block",
        inversion_noise_floor_nt=2.0,
        inversion_irls_iterations=0,
        inversion_max_iterations=40,
        target_depth_m=150.0,
        inversion_min_lines_per_scope=4,
        **extra,
    )


def _sloping_bins(surface_cell=None):
    """Walked bins on a 25 m lattice over sloping terrain, the sensor 2 m above it, and their
    scope's mesh."""

    x, y = np.meshgrid(np.arange(0.0, 601.0, CELL) + 7.0, np.arange(0.0, 401.0, CELL) + 11.0)
    x, y = x.ravel(), y.ravel()
    terrain = 1200.0 + 0.08 * x + 0.03 * y
    topography = np.c_[x, y, terrain]
    locations = np.c_[x, y, terrain + 2.0]
    mesh, active = ni._mesh(locations, topography, CELL, 150.0, None, surface_cell)
    return mesh, active, locations, terrain


@pytest.fixture(scope="module")
def unsplit():
    return _sloping_bins()


@pytest.fixture(scope="module")
def split():
    return _sloping_bins(6.25)


# ---- smoothing lengths --------------------------------------------------------------------- #


def test_one_model_cell_is_simpeg_s_own_length_scale_on_an_unsplit_mesh(unsplit):
    mesh = unsplit[0]
    lengths = smoothing_lengths(_settings(), mesh, {"model_cell_m": CELL})
    assert lengths == {"length_scale_x": 1.0, "length_scale_y": 1.0, "length_scale_z": 1.0}
    record = smoothing_record(_settings(), mesh, {"model_cell_m": CELL})
    assert record["horizontal_m"] == record["vertical_m"] == CELL


def test_the_horizontal_and_vertical_lengths_are_set_apart(unsplit, split):
    mesh = unsplit[0]
    cells = _settings(
        inversion_regularization_scale_horizontal=3.0, inversion_regularization_scale_vertical=0.5
    )
    assert smoothing_lengths(cells, mesh, {"model_cell_m": CELL}) == {
        "length_scale_x": 3.0,
        "length_scale_y": 3.0,
        "length_scale_z": 0.5,
    }
    spacings = _settings(inversion_regularization_horizontal_line_spacings=1.0)
    prepared = {"model_cell_m": CELL, "line_spacing_m": 90.0}
    lengths = smoothing_lengths(spacings, mesh, prepared)
    assert lengths["length_scale_x"] == pytest.approx(90.0 / CELL)
    assert lengths["length_scale_z"] == 1.0
    record = smoothing_record(spacings, mesh, prepared)
    assert (
        record["horizontal_m"] == pytest.approx(90.0)
        and "line spacing" in record["horizontal_basis"]
    )
    with pytest.raises(MagneticCampaignError, match="line spacing"):
        smoothing_lengths(spacings, mesh, {"model_cell_m": CELL})
    # On split ground cells one cell is still one model cell in metres: SimPEG counts the
    # smallest edge, a quarter of the model cell.
    assert smoothing_lengths(_settings(), split[0], {"model_cell_m": CELL}) == {
        "length_scale_x": 4.0,
        "length_scale_y": 4.0,
        "length_scale_z": 4.0,
    }


def test_simpeg_reads_a_length_scale_in_the_mesh_s_smallest_edges(split):
    from simpeg import regularization

    mesh, active = split[0], split[1]
    lengths = smoothing_lengths(
        _settings(inversion_regularization_scale_vertical=2.0), mesh, {"model_cell_m": CELL}
    )
    weighted = regularization.WeightedLeastSquares(mesh, active_cells=active, **lengths)
    # alpha_s is one, so the smoothing length in metres is sqrt(alpha): a model cell across,
    # two down, whatever the size of the cells it acts on.
    assert weighted.alpha_s == 1.0
    assert np.sqrt(weighted.alpha_x) == pytest.approx(CELL)
    assert np.sqrt(weighted.alpha_z) == pytest.approx(2 * CELL)


def test_the_ensemble_scales_every_length_it_is_given(monkeypatch):
    seen = []

    def solver(mesh, active, prepared, *, settings, diagnostics, **kwargs):
        seen.append(settings)
        return np.ones(2), np.zeros(3), np.ones(2)

    monkeypatch.setattr(ensemble, "_scalar_inversion", solver)
    settings = CampaignSettings(
        target_epsg=EPSG,
        inversion_regularization_scale_vertical=0.5,
        inversion_regularization_horizontal_line_spacings=1.0,
    )
    ensemble.run(
        None,
        np.ones(2, bool),
        {"observed": np.zeros(3), "uncertainty": np.ones(3)},
        settings,
        scalar=np.ones(2),
        vector=None,
        baseline_quality={"scalar": {"status": "FIT_TARGET_REACHED"}},
        scalar_options={},
    )
    factors = sorted({member.inversion_regularization_scale for member in seen})
    assert factors == [0.5, 1.0, 2.0]
    for member in seen:
        factor = member.inversion_regularization_scale
        assert member.inversion_regularization_scale_vertical == pytest.approx(0.5 * factor)
        assert member.inversion_regularization_horizontal_line_spacings == pytest.approx(factor)
        assert member.inversion_regularization_scale_horizontal is None
    assert scaled(settings, 2.0).inversion_regularization_scale_vertical == 1.0


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (
            {
                "inversion_regularization_scale_horizontal": 2.0,
                "inversion_regularization_horizontal_line_spacings": 1.0,
            },
            "not both",
        ),
        (
            {"inversion_continuation_height_m": 45.0, "inversion_continuation_line_spacings": 0.5},
            "not both",
        ),
        ({"inversion_regularization_scale_vertical": 0.0}, "positive"),
        ({"inversion_surface_cell_m": -6.25}, "positive"),
        (
            {"inversion_continuation_height_m": 45.0, "inversion_observation_selection": "index"},
            "block",
        ),
        (
            {"inversion_continuation_height_m": 45.0, "inversion_validate_original_response": True},
            "fitted to none",
        ),
    ],
)
def test_options_that_cannot_run_are_refused_when_the_settings_are_made(extra, message):
    base: dict[str, Any] = {"inversion_observation_selection": "block", **extra}
    with pytest.raises(MagneticCampaignError, match=message):
        CampaignSettings(target_epsg=EPSG, **base)


# ---- split ground cells -------------------------------------------------------------------- #


def test_split_ground_cells_stand_the_ground_closer_to_the_terrain(unsplit, split):
    assert surface_levels(CELL, None) == 0 and surface_levels(CELL, 6.25) == 2
    with pytest.raises(MagneticCampaignError, match="halved"):
        surface_levels(CELL, 10.0)
    mesh, active, locations, terrain = split
    sizes = mesh.h_gridded[active][:, 0]
    assert sizes.min() == 6.25 and levels_of(mesh, CELL) == 2
    centres = mesh.cell_centers[active]
    depth = 1200.0 + 0.08 * centres[:, 0] + 0.03 * centres[:, 1] - centres[:, 2]
    # Split cells lie within about one model cell of the terrain; below the split layer the
    # mesh keeps model cells for the unsplit mesh's own depth.
    assert np.percentile(depth[sizes == 6.25], 90) < 1.5 * CELL
    deep = (depth > 2 * CELL) & (depth < 75.0)
    assert (sizes[deep] >= CELL).all()

    before, raised = {}, {}
    for name, (grid, ground, points, height) in (("unsplit", unsplit), ("split", split)):
        before[name] = inside_ground(grid, ground, points).mean()
        _placed, raised[name] = stand_above_ground(points, height, grid, ground)
    assert before["split"] < before["unsplit"]
    assert raised["split"]["lift_maximum_m"] < raised["unsplit"]["lift_maximum_m"] / 2
    # On a gentle slope a raised receiver stands at most half a split cell, plus the terrain's
    # rise across that cell, above its recorded height.
    assert raised["split"]["lift_maximum_m"] <= 6.25 / 2 + 0.5


def test_tiles_split_their_ground_as_the_global_mesh_does():
    from simpeg import maps
    from simpeg.potential_fields import magnetics

    from mining_pipeline.core.magnetics.solvers import _restore_order
    from mining_pipeline.core.magnetics.tiling import plan_tiles, tiled_simulation

    x, y = np.meshgrid(np.arange(0.0, 400.0, 20.0), np.arange(0.0, 400.0, 20.0))
    x, y = x.ravel() + 3.0, y.ravel() + 3.0
    ground = 1000.0 + 0.02 * x
    prepared = {
        "locations": np.column_stack((x, y, ground + 2.0)),
        "topography": np.column_stack((x, y, ground)),
        "amplitude": 58000.0,
        "inclination": 68.0,
        "declination": -4.0,
        "observed": np.zeros(len(x)),
        "uncertainty": np.full(len(x), 2.0),
    }
    mesh, active = ni._mesh(prepared["locations"], prepared["topography"], 20.0, 120.0, None, 5.0)
    prepared["locations"], _record = stand_above_ground(prepared["locations"], ground, mesh, active)
    prepared["locations"] += np.array([0.013, 0.017, 0.011])
    centres = mesh.cell_centers[active]
    body = np.where(
        (np.hypot(centres[:, 0] - 200.0, centres[:, 1] - 200.0) < 60.0) & (centres[:, 2] > 960.0),
        0.05,
        0.0,
    )
    receiver = magnetics.receivers.Point(prepared["locations"], components=["tmi"])
    source = magnetics.sources.UniformBackgroundField(
        receiver_list=[receiver], amplitude=58000.0, inclination=68.0, declination=-4.0
    )
    whole = magnetics.simulation.Simulation3DIntegral(
        survey=magnetics.survey.Survey(source),
        mesh=mesh,
        chiMap=maps.IdentityMap(nP=int(active.sum())),
        active_cells=active,
        engine="choclo",
        store_sensitivities="ram",
    ).dpred(body)
    tiles = plan_tiles(
        mesh,
        active,
        prepared["locations"],
        prepared["topography"],
        size_m=200.0,
        buffer_m=60.0,
        surface_levels=levels_of(mesh, 20.0),
    )
    simulation, _observed, order = tiled_simulation(
        tiles,
        prepared,
        kind="scalar",
        parameters={"store_sensitivities": "ram"},
        global_map=maps.IdentityMap(nP=int(active.sum())),
    )
    tiled = _restore_order(simulation.dpred(body), order)
    # Under each tile its mesh is the global one, split ground included; beyond, the coarser
    # far cells move the field by a small part of it.
    assert np.sqrt(np.mean((tiled - whole) ** 2)) < 0.02 * np.abs(whole).max()


# ---- continued readings -------------------------------------------------------------------- #


def test_a_line_s_values_are_continued_by_the_upward_continuation_filter():
    import geopandas as gpd

    along = np.arange(0.0, 2000.0, 2.0)
    wavelength, height = 200.0, 40.0
    values = np.cos(2 * np.pi * along / wavelength)
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_id": "L1", "timestamp_utc": np.arange(len(along)) * 1.0},
        geometry=gpd.points_from_xy(np.full_like(along, 500_000.0), along + 5_500_000.0),
        crs=f"EPSG:{EPSG}",
    )
    continued = continued_along_lines(frame, values, height)
    middle = slice(300, 700)
    assert np.abs(continued[middle]).max() == pytest.approx(
        np.exp(-2 * np.pi * height / wavelength), rel=0.02
    )


@pytest.fixture(scope="module")
def survey():
    return walked_prism_survey()


def test_continued_readings_carry_an_error_that_covers_the_field_at_that_height(survey):
    settings = _settings(inversion_continuation_height_m=40.0)
    prepared = ni._prepare(survey, settings)
    cell, spacing, _agl = ni._mesh_resolution(survey, regional=True)
    continued = continue_readings(
        survey,
        prepared,
        settings,
        line_spacing_m=spacing,
        reference=lambda field: ni._data_reference(field, None),
    )
    bins = prepared["topography"]
    target = continued["locations"]
    assert target[:, :2] == pytest.approx(bins[:, :2])
    assert target[:, 2] == pytest.approx(bins[:, 2] + 40.0)
    truth = walked_tmi(target[:, 0], target[:, 1], target[:, 2])
    error = continued["observed"] + continued["removed_median_nt"] - truth
    error -= np.median(error)
    sigma = continued["uncertainty"]
    # Honest: the continued field lies within two of its stated errors nearly everywhere.
    assert np.mean(np.abs(error) <= 2 * sigma) > 0.95
    assert np.sqrt(np.mean(error**2)) < np.median(sigma)
    for term in ("position_uncertainty", "representation_uncertainty", "bin_gradient_nt_m"):
        assert term not in continued
    record = continued["continuation"]
    assert record["height_m"] == 40.0 and record["leave_one_line_out"]["lines"] >= 3
    assert record["leave_one_line_out"]["continued_rmse_nt"] > 0
    parts = np.sqrt(
        continued["reading_uncertainty"] ** 2
        + continued["continuation_misfit_uncertainty"] ** 2
        + continued["continuation_lolo_uncertainty"] ** 2
    )
    assert sigma == pytest.approx(parts)
    with pytest.raises(MagneticCampaignError, match="not upward"):
        continue_readings(
            survey,
            prepared,
            replace(settings, inversion_continuation_height_m=1.0),
            line_spacing_m=spacing,
            reference=lambda field: ni._data_reference(field, None),
        )


def _footprint(path, frame) -> float:
    """Mean susceptibility of the model's core cells 0-25 m below the terrain within 12.5 m of
    a walked line over that of the cells farthest from one."""

    import pyvista as pv

    model = pv.read(path)
    centres = model.cell_centers().points
    values = np.asarray(model.cell_data["susceptibility_si"], float)
    depth = np.asarray(model.cell_data["depth_below_surface_m"], float)
    top = (
        np.asarray(model.cell_data["in_core"], bool)
        & np.isfinite(values)
        & (depth > 0)
        & (depth <= 25)
    )
    lines = np.unique(frame.geometry.x.to_numpy())
    distance = np.min(np.abs(centres[top, 0][:, None] - lines[None, :]), axis=1)
    inside = (centres[top, 1] > 5_500_020.0) & (centres[top, 1] < 5_500_500.0)
    near = values[top][(distance < 12.5) & inside].mean()
    far = values[top][(distance >= 27.5) & inside].mean()
    return float(near / far)


def _invert(frame, tmp_path, **extra):
    with contextlib.redirect_stdout(io.StringIO()):
        outputs, _metrics = ni.run_inversions(
            None,
            None,
            tmp_path,
            _settings(**extra),
            mode="scalar",
            render_products=lambda *_a, **_k: (),
            ground_observations=frame,
        )
    model = next(p for p in outputs if p.name.endswith("Scalar_Susceptibility_Model_v01.vtu"))
    record = json.loads(next(p for p in outputs if "Inversion_Metadata" in p.name).read_text())
    return model, record


def test_each_option_keeps_the_fit_and_split_cells_and_anisotropy_lower_the_line_footprint(
    survey, tmp_path
):
    """A buried block and shallow pods under lines 80 m apart, a 2 m sensor: the default fit
    holds more susceptibility in the top cells under the lines than between them."""

    runs = {
        name: _invert(survey, tmp_path / name, **extra)
        for name, extra in (
            ("default", {}),
            ("continued", {"inversion_continuation_line_spacings": 0.5}),
            ("anisotropic", {"inversion_regularization_horizontal_line_spacings": 1.0}),
            ("split", {"inversion_surface_cell_m": 12.5}),
        )
    }
    footprint = {name: _footprint(model, survey) for name, (model, _record) in runs.items()}
    assert footprint["default"] > 1.3
    assert footprint["anisotropic"] < footprint["default"] - 0.1
    assert footprint["split"] < footprint["default"] - 0.3
    for name, (_model, record) in runs.items():
        # Every option still fits its readings to its target.
        assert 0.9 <= record["fit"]["scalar_normalized_rmse"] <= 1.1, name

    default = runs["default"][1]
    assert default["observation_continuation"]["status"] == "NOT_APPLIED"
    assert default["smoothing_lengths"]["simpeg_length_scales"] == {"x": 1.0, "y": 1.0, "z": 1.0}
    assert default["mesh"]["ground_cells"]["surface_cell_m"] is None
    # Every reading behind the bins was placed by the rule the bins were (MAG-02).
    originals = default["receiver_heights"]["original_readings"]
    assert originals["readings"] == len(survey) and originals["status"] == "ALL_PLACEABLE"
    # Each scope lists the readings behind its observations (MAG-06).
    import pandas as pd

    (members,) = (tmp_path / "default").rglob("*_Observation_Members_v01.parquet")
    assert len(pd.read_parquet(members)) == len(survey)
    # A scalar-only fit made no MVI model, so the record names no stage of one (MAG-08).
    assert default["mvi_model_stage"] is None
    continued = runs["continued"][1]
    assert continued["observation_continuation"]["height_m"] == pytest.approx(40.0, abs=1.0)
    assert continued["receiver_heights"]["raised"] == 0
    assert "continued" in continued["observation_selection"]
    assert "continuation_leave_one_line_out_median" in continued["observation_uncertainty_nt"]
    anisotropic = runs["anisotropic"][1]["smoothing_lengths"]
    assert anisotropic["horizontal_m"] == pytest.approx(80.0, rel=0.05)
    assert anisotropic["vertical_m"] == CELL
    split = runs["split"][1]
    assert split["mesh"]["ground_cells"]["smallest_cell_m"] == 12.5
    assert split["smoothing_lengths"]["simpeg_length_scales"]["x"] == 2.0
    assert (
        split["receiver_heights"]["lift_maximum_m"] < default["receiver_heights"]["lift_maximum_m"]
    )
    # The record keeps the settings the scope was inverted under.
    assert split["settings"]["inversion_surface_cell_m"] == 12.5


def _sunk_bin(survey):
    """``survey`` with every reading of one fitted bin recorded 20 m below the terrain, deeper
    than half a model cell, so the bin's own mean lies in a ground cell wherever the mesh falls;
    and that bin's readings."""

    prepared = ni._prepare(survey, _settings())
    membership = np.asarray(prepared["source_row_to_observation"])
    sunk = survey.copy()
    rows = membership == len(prepared["observed"]) // 2
    sunk.loc[rows, "gps_altitude_m"] = sunk.loc[rows, "terrain_m"] - 20.0
    return sunk, rows


def test_an_omission_takes_out_whole_observations_and_keeps_their_readings_as_left_out(survey):
    from mining_pipeline.core.magnetics.receiver_heights import without_observations

    prepared = ni._prepare(survey, _settings())
    count = len(prepared["observed"])
    omit = np.zeros(count, bool)
    omit[[3, count - 1]] = True
    membership = np.asarray(prepared["source_row_to_observation"])
    reduced, record = without_observations(
        prepared, omit, lines=survey["line_id"].to_numpy(), basis="the owner's decision"
    )

    for key, value in prepared.items():
        if isinstance(value, np.ndarray) and key not in (
            "source_row_to_observation",
            "source_weights",
        ):
            assert len(reduced[key]) == count - 2, key
            assert reduced[key] == pytest.approx(value[~omit]), key
    kept = reduced["source_row_to_observation"]
    assert len(kept) == len(survey) and len(reduced["source_weights"]) == len(survey)
    # The omitted bins' readings are left out, weight 0; the others keep their bin, renumbered.
    held = np.isin(membership, [3, count - 1])
    assert (kept[held] == -1).all() and (reduced["source_weights"][held] == 0).all()
    assert (np.flatnonzero(~omit)[kept[~held]] == membership[~held]).all()
    sums = np.bincount(kept[~held], weights=reduced["source_weights"][~held])
    assert sums == pytest.approx(np.ones(count - 2))
    assert record["observations_before"] == count and record["observations_omitted"] == 2
    assert record["readings_omitted"] == int(held.sum())
    assert [item["observation"] for item in record["omitted"]] == [3, count - 1]
    assert record["omitted"][0]["lines"] == sorted(
        {str(line) for line in survey["line_id"].to_numpy()[membership == 3]}
    )
    assert record["basis"] == "the owner's decision"
    with pytest.raises(MagneticCampaignError, match="basis"):
        without_observations(prepared, omit, lines=survey["line_id"].to_numpy(), basis=" ")
    with pytest.raises(MagneticCampaignError, match="each fitted observation"):
        without_observations(prepared, omit[1:], lines=survey["line_id"].to_numpy(), basis="b")


def _invert_as_flown(frame, tmp_path, monkeypatch, **extra):
    """:func:`_invert` with ``frame`` as one flown scope: a walked scope stands its readings at
    the sensor height above the terrain, a flown one keeps the heights recorded."""

    from shapely.geometry import box

    monkeypatch.setattr(
        "mining_pipeline.core.magnetics.inversion_scopes._regional_inversion_scopes",
        lambda *_a: ([("flown", frame, 150, True, box(*frame.total_bounds))], ()),
    )
    with contextlib.redirect_stdout(io.StringIO()):
        outputs, _metrics = ni.run_inversions(
            frame,
            None,
            tmp_path,
            _settings(**extra),
            mode="scalar",
            render_products=lambda *_a, **_k: (),
        )
    return json.loads(next(p for p in outputs if "Inversion_Metadata" in p.name).read_text())


def test_a_bin_below_the_ground_stops_the_fit_unless_its_omission_is_declared(
    survey, tmp_path, monkeypatch
):
    """AJ-06 (Buduunkhad, 17 December 2026): three of 307 bins of a drone survey lay inside the
    model's ground below the terrain, which no placement can stand above it. The fit stops by
    default; under a declared omission it fits the other bins and records the one it left out,
    the readings it held and their lines."""

    sunk, rows = _sunk_bin(survey)
    with pytest.raises(MagneticCampaignError, match="inversion_unplaceable_observations"):
        _invert_as_flown(sunk, tmp_path / "refused", monkeypatch)
    for wrong in (
        {"inversion_unplaceable_observations": "dropped"},
        {"inversion_unplaceable_observations": "omitted"},
        {
            "inversion_unplaceable_observations": "omitted",
            "inversion_unplaceable_observations_basis": " ",
        },
    ):
        with pytest.raises(MagneticCampaignError, match="unplaceable_observations"):
            _settings(**wrong)

    record = _invert_as_flown(
        sunk,
        tmp_path / "omitted",
        monkeypatch,
        inversion_unplaceable_observations="omitted",
        inversion_unplaceable_observations_basis="the owner's decision of 17 December 2026",
    )
    clean = _invert_as_flown(survey, tmp_path / "clean", monkeypatch)
    omission = record["receiver_heights"]["unplaceable_observations"]
    assert omission["decision"] == "omitted" and omission["observations_omitted"] == 1
    assert omission["readings_omitted"] == int(rows.sum())
    assert omission["omitted"][0]["height_above_terrain_m"] == pytest.approx(-20.0)
    assert record["observations"] == clean["observations"] - 1
    assert clean["receiver_heights"]["unplaceable_observations"] == {"decision": "none needed"}
    # The omitted bin's readings are left out of every fitted observation, so none of the
    # readings behind the fit is unplaceable.
    originals = record["receiver_heights"]["original_readings"]
    assert originals["readings"] == len(survey) - int(rows.sum())
    assert originals["status"] == "ALL_PLACEABLE"
    assert 0.9 <= record["fit"]["scalar_normalized_rmse"] <= 1.1
