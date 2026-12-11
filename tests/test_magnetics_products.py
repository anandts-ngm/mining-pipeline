"""Vector-model products, units, petrophysical constraints and the shells and cutoffs of bodies."""

from __future__ import annotations

import json
import math

import numpy as np
import pytest

from mining_pipeline.core.magnetics import bodies, constraints, units
from mining_pipeline.products import scene_compose
from tests.helpers.scenes import with_cells

EPSG = 32649
CELL = 20.0
GROUND = 1_200.0
BODY_CENTRE = (683_300.0, 5_452_300.0, GROUND - 120.0)
FIELD = (59_188.0, 69.0, -8.8)


def test_units_convert_effective_susceptibility_to_a_per_m_and_place_the_field():
    assert units.field_h_a_per_m(59_188.0) == pytest.approx(47.10, abs=0.01)
    assert float(units.magnetisation_a_per_m(0.013, 59_188.0)) == pytest.approx(0.612, abs=0.002)
    assert units.si_and_a_per_m(0.0133, 59_188.0) == "0.0133 SI (0.626 A/m)"
    assert units.si_and_a_per_m(0.0133, None) == "0.0133 SI"
    down = units.field_unit_vector(90.0, 0.0)
    assert down.tolist() == pytest.approx([0.0, 0.0, -1.0])
    north = units.field_unit_vector(0.0, 0.0)
    assert north.tolist() == pytest.approx([0.0, 1.0, 0.0])
    east = units.field_unit_vector(0.0, 90.0)
    assert east.tolist() == pytest.approx([1.0, 0.0, 0.0])


def test_vector_products_resolve_parallel_and_perpendicular_components():
    unit = units.field_unit_vector(*FIELD[1:])
    along = 0.02 * unit
    against = -0.02 * unit
    across = 0.02 * np.cross(unit, [0.0, 0.0, 1.0])
    across /= np.linalg.norm(across) / 0.02
    products = units.vector_products(np.vstack([along, against, across]), *FIELD)
    assert products["amplitude_si"].tolist() == pytest.approx([0.02, 0.02, 0.02])
    assert products["parallel_si"].tolist() == pytest.approx([0.02, -0.02, 0.0], abs=1e-9)
    assert products["perpendicular_si"].tolist() == pytest.approx([0.0, 0.0, 0.02], abs=1e-9)
    assert products["angle_to_field_deg"].tolist() == pytest.approx([0.0, 180.0, 90.0], abs=1e-6)
    assert products["inclination_deg"][0] == pytest.approx(69.0)
    assert products["declination_deg"][0] == pytest.approx(360.0 - 8.8)
    assert products["transverse_ratio"][0] == pytest.approx(0.0, abs=1e-9)
    assert products["transverse_ratio"][2] == 99.0  # nothing along the field: capped
    assert products["amplitude_a_per_m"][0] == pytest.approx(0.02 * 47.10, rel=1e-3)
    direction = units.mean_direction(np.vstack([along, along * 2.0]))
    assert direction is not None and direction[0] == pytest.approx(69.0)
    assert units.mean_direction(np.zeros((2, 3))) is None


def _tensor_mesh():
    from discretize import TensorMesh

    mesh = TensorMesh(
        [[(CELL, 12)], [(CELL, 12)], [(CELL, 8)]], x0=(683_180.0, 5_452_180.0, GROUND - 160.0)
    )
    active = mesh.cell_centers[:, 2] < GROUND
    return mesh, active


def _terrain(eastings, northings):
    return np.full(len(np.asarray(eastings)), GROUND)


def test_constraint_files_bind_the_cells_they_touch(tmp_path):
    import geopandas as gpd
    import pandas as pd
    from shapely.geometry import box

    source = tmp_path / "source"
    source.mkdir()
    petrophysics = source / "petrophysics"
    petrophysics.mkdir()
    # KT-10 style readings in x10^-3 SI at the surface and one down a trench, plus a mapped body.
    pd.DataFrame(
        {
            "Easting": [683_300.0, 683_300.0, 690_000.0],
            "Northing": [5_452_300.0, 5_452_300.0, 5_452_300.0],
            "Depth": [np.nan, 30.0, np.nan],
            "Susceptibility_x1e-3_SI": [30.0, 40.0, 5.0],
        }
    ).to_csv(source / "trench_susceptibility_readings.csv", index=False)
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"susceptibility_si": [0.005], "depth_from_m": [60.0], "depth_to_m": [100.0]},
        geometry=[box(683_180.0, 5_452_180.0, 683_260.0, 5_452_260.0)],
        crs=f"EPSG:{EPSG}",
    ).to_file(petrophysics / "mapped_body_constraints.gpkg", layer="bodies", driver="GPKG")
    (source / "SRVY0-ACQU1.magdata").write_bytes(b"not a constraint")
    # "Constraint" on its own names other disciplines' deliveries too, and a licence-wide run
    # sweeps the lot: an excavator access register and an IP depth table are not petrophysics.
    access = source / "08_Constraints" / "01_HX300_Excavator_Access_Hard_NoGo"
    access.mkdir(parents=True)
    (access / "HX300_ACCESS_CONSTRAINT_REGISTER.csv").write_text(
        "id,zone\n1,hard\n", encoding="utf-8"
    )
    depth = source / "Geophysic" / "02_IP" / "05_Borehole_Constrained_Interpretation"
    depth.mkdir(parents=True)
    (depth / "profile_2_30_depth_constraints.csv").write_text(
        "x,depth_m\n30,42\n", encoding="utf-8"
    )

    found = constraints.discover_constraints(source)
    assert [p.name for p in found] == [
        "mapped_body_constraints.gpkg",
        "trench_susceptibility_readings.csv",
    ]
    assert constraints.discover_constraints(None) == ()

    points = constraints.read_constraint_points(found[1], epsg=EPSG)
    assert points["susceptibility_si"].tolist() == [0.03, 0.04, 0.005]
    assert points.attrs["scaled_from_1e_minus_3"] is True

    mesh, active = _tensor_mesh()
    model = constraints.build_for_scope(
        mesh, active, found, epsg=EPSG, terrain_of=_terrain, cell=CELL, core_depth_m=250.0
    )
    assert model is not None and model.applied
    centres = mesh.cell_centers[active]
    depth = GROUND - centres[:, 2]
    near = np.hypot(centres[:, 0] - 683_300.0, centres[:, 1] - 5_452_300.0) <= 1.5 * CELL
    surface_cells = near & (depth <= CELL / 2)
    trench_cells = near & (np.abs(depth - 30.0) <= CELL / 2)
    assert surface_cells.any() and (model.reference[surface_cells] == 0.03).all()
    assert np.allclose(model.lower[surface_cells], 0.015)
    assert np.allclose(model.upper[surface_cells], 0.045)
    assert trench_cells.any() and (model.reference[trench_cells] == 0.04).all()
    body_cells = (
        (centres[:, 0] < 683_260.0)
        & (centres[:, 1] < 5_452_260.0)
        & (depth >= 60.0)
        & (depth <= 100.0)
    )
    assert body_cells.any() and (model.reference[body_cells] == 0.005).all()
    untouched = ~(surface_cells | trench_cells | body_cells)
    assert (model.reference[untouched] == 0.0).all() and (model.upper[untouched] == 1.0).all()
    assert model.constrained_cells == int((surface_cells | trench_cells | body_cells).sum())
    meta = model.metadata()
    assert meta["status"] == "APPLIED" and {s["kind"] for s in meta["sources"]} == {
        "susceptibility readings",
        "mapped bodies with susceptibility",
    }
    # A reading far outside the scope binds nothing and the model says so.
    far_only = tmp_path / "far"
    far_only.mkdir()
    pd.DataFrame({"x": [700_000.0], "y": [5_452_300.0], "susc": [0.02]}).to_csv(
        far_only / "susceptibility.csv", index=False
    )
    empty = constraints.build_for_scope(
        mesh,
        active,
        constraints.discover_constraints(far_only),
        epsg=EPSG,
        terrain_of=_terrain,
        cell=CELL,
        core_depth_m=250.0,
    )
    assert empty is not None and not empty.applied and empty.metadata()["status"] == "NONE"
    assert (
        constraints.build_for_scope(
            mesh, active, (), epsg=EPSG, terrain_of=_terrain, cell=CELL, core_depth_m=250.0
        )
        is None
    )


def _voxel_model():
    eastings = np.arange(683_000.0 + CELL / 2, 683_600.0, CELL)
    northings = np.arange(5_452_000.0 + CELL / 2, 5_452_600.0, CELL)
    elevations = np.arange(GROUND - 300.0 + CELL / 2, GROUND, CELL)
    ee, nn, zz = np.meshgrid(eastings, northings, elevations, indexing="ij")
    centres = np.column_stack((ee.ravel(), nn.ravel(), zz.ravel()))
    widths = np.full_like(centres, CELL)
    radius = np.sqrt(
        ((centres[:, 0] - BODY_CENTRE[0]) / 90.0) ** 2
        + ((centres[:, 1] - BODY_CENTRE[1]) / 60.0) ** 2
        + ((centres[:, 2] - BODY_CENTRE[2]) / 50.0) ** 2
    )
    amplitude = 0.08 * np.exp(-(radius**2)) + 0.0005
    return centres, widths, amplitude


def test_absolute_shells_sensitivity_cutoff_and_vector_direction_reach_the_bodies(tmp_path):
    centres, widths, amplitude = _voxel_model()
    unit = units.field_unit_vector(*FIELD[1:])
    vector = np.outer(amplitude, unit)  # an induced-only model: every cell along the field
    # Sensitivity falls away from the body; the cutoff must blank the far cells before contouring.
    distance = np.linalg.norm(centres - np.asarray(BODY_CENTRE), axis=1)
    sensitivity = np.exp(-distance / 150.0)

    outputs = bodies.write_scope_bodies(
        centres=centres,
        widths=widths,
        quantities={"mvi_amplitude": amplitude, "susceptibility": amplitude * 0.5},
        output_dir=tmp_path / "block_T",
        scope="block_T",
        cell=CELL,
        epsg=EPSG,
        terrain_of=_terrain,
        sensitivity={"mvi_amplitude": sensitivity, "susceptibility": sensitivity},
        min_sensitivity_percentile=25.0,
        absolute_levels_si=(0.02, 0.5),  # 0.5 SI is above the model maximum: no shell
        vector_components=vector,
        inducing_field=FIELD,
        doi_index={"susceptibility": np.full(len(centres), 0.05)},
    )
    names = [p.name for p in outputs]
    assert "block_T_mvi_amplitude_si0p020_Body_v01.ply" in names
    assert "block_T_susceptibility_si0p020_Body_v01.ply" in names
    assert not any("si0p500" in name for name in names)
    manifest = json.loads(
        (tmp_path / "block_T" / "block_T_Inversion_Bodies_v01.json").read_text("utf-8")
    )
    assert manifest["levels_absolute_si"] == [0.02, 0.5]
    assert manifest["display_cutoff"]["min_sensitivity_percentile"] == 25.0
    assert manifest["display_cutoff"]["cells_blanked"]["mvi_amplitude"] > 0
    assert manifest["inducing_field"]["amplitude_nt"] == FIELD[0]
    kinds = {
        (b["quantity"], b["level_kind"], b["percentile"], round(b["level"], 4))
        for b in manifest["bodies"]
    }
    assert ("mvi_amplitude", "absolute", None, 0.02) in kinds
    assert (
        "mvi_amplitude",
        "percentile",
        97.0,
        round(
            next(
                b["level"]
                for b in manifest["bodies"]
                if b["percentile"] == 97.0 and b["quantity"] == "mvi_amplitude"
            ),
            4,
        ),
    ) in kinds
    shell = next(
        b
        for b in manifest["bodies"]
        if b["level_kind"] == "absolute" and b["quantity"] == "mvi_amplitude"
    )
    assert shell["level_tag"] == "0.02 SI shell" and "A/m" in shell["label"]
    core = next(
        b
        for b in manifest["bodies"]
        if b["percentile"] == 97.0 and b["quantity"] == "mvi_amplitude"
    )
    part = core["parts"][0]
    assert core["doi_constrained_fraction"] is None
    # An induced-only model points along the field: inclination 69 down, no remanent component.
    assert part["mean_inclination_deg"] == pytest.approx(69.0, abs=1.0)
    assert part["angle_to_field_deg"] == pytest.approx(0.0, abs=1.0)
    assert part["transverse_ratio"] == pytest.approx(0.0, abs=0.02)
    assert part["amplitude_a_per_m_mean"] > 0.0
    scalar_core = next(
        b
        for b in manifest["bodies"]
        if b["percentile"] == 97.0 and b["quantity"] == "susceptibility"
    )
    assert scalar_core["parts"][0]["mean_inclination_deg"] is None
    assert scalar_core["doi_constrained_fraction"] == pytest.approx(1.0)

    records = with_cells(
        bodies.load_bodies(tmp_path),
        centres,
        {"mvi_amplitude": amplitude, "susceptibility": amplitude * 0.5},
        CELL,
    )
    assert {r["level_kind"] for r in records} == {"percentile", "absolute"}
    assert all(r["field_nt"] == FIELD[0] for r in records)
    assert bodies.level_tag({"percentile": 90.0}) == "p90"
    assert (
        bodies.level_tag({"percentile": None, "level": 0.02, "level_kind": "absolute"})
        == "0.02 SI shell"
    )

    scene = scene_compose.write_scene_html(
        tmp_path,
        "XV_Test",
        project_name="Test",
        run_id="shells",
        epsg=EPSG,
        bodies=records,
        surface_elevation_m=GROUND,
        boundary=None,
        status="PROVISIONAL_NON_SCORING",
    )
    html = scene.read_text(encoding="utf-8")
    assert "0.02 SI shell" in html and "A/m" in html
    # Every shell opens shown, the diagnostic ones too (the owner's decision of 9 December 2026).
    assert '"visible_default": true' in html and '"visible_default": false' not in html
    # The run's parts keep their magnetisation direction; the page, which carries no part its
    # run measured on a contoured surface, draws no arrow along it.
    assert "arrowVerts" not in html and '"mean_inclination_deg"' not in html


def test_smooth_pair_history_and_constraints_on_the_synthetic_block(tmp_path):
    pytest.importorskip("simpeg")
    from discretize import TensorMesh
    from simpeg import maps
    from simpeg.potential_fields import magnetics

    from mining_pipeline.core.magnetics.solvers import (
        _scalar_inversion,
        _survey,
        _vector_inversion,
    )

    mesh = TensorMesh([[(20.0, 6)], [(20.0, 6)], [(20.0, 5)]], x0=(-60, -60, -100))
    active = mesh.cell_centers[:, 2] < 0
    east, north = np.meshgrid((-40.0, 0.0, 40.0), (-40.0, 0.0, 40.0))
    prepared = {
        "locations": np.column_stack((east.ravel(), north.ravel(), np.full(9, 20.0))),
        "observed": np.zeros(9),
        "uncertainty": np.ones(9),
        "amplitude": 59_200.0,
        "inclination": 69.0,
        "declination": -8.8,
    }
    survey, _data = _survey(prepared)
    simulation = magnetics.simulation.Simulation3DIntegral(
        survey=survey,
        mesh=mesh,
        chiMap=maps.IdentityMap(nP=int(active.sum())),
        active_cells=active,
        engine="choclo",
    )
    centres = mesh.cell_centers[active]
    block = (np.abs(centres[:, 0]) <= 20) & (np.abs(centres[:, 1]) <= 20) & (centres[:, 2] >= -60)
    true_model = np.where(block, 0.03, 0.0)
    prepared["observed"] = simulation.dpred(true_model)

    # Smooth pair for the depth of investigation, each with its iteration history.
    smooth = []
    for reference in (0.0, 0.02):
        diagnostics: dict = {}
        model, _predicted, _sensitivity = _scalar_inversion(
            mesh,
            active,
            prepared,
            diagnostics=diagnostics,
            reference_model=np.full(int(active.sum()), reference),
            initial_model=np.full(int(active.sum()), max(reference, 1e-4)),
            norms=(2.0, 2.0, 2.0, 2.0),
            irls_iterations=0,
            max_iterations=6,
        )
        assert diagnostics["norms"] == [2.0, 2.0, 2.0, 2.0]
        assert len(diagnostics["history"]["phi_d"]) >= 1
        assert len(diagnostics["history"]["beta"]) == len(diagnostics["history"]["phi_d"])
        smooth.append(model)
    # The Oldenburg & Li (1999) index: the recovered difference over the reference difference.
    doi = np.clip(np.abs(smooth[0] - smooth[1]) / 0.02, 0.0, 1.0)
    assert doi.shape == smooth[0].shape and float(doi.min()) >= 0.0 and float(doi.max()) <= 1.0
    # Nine stations 20 m above a 120 m box constrain this tiny mesh almost everywhere, so the
    # index stays well below one; the depth-dependence is exercised on the real campaign.
    assert float(np.nanmax(doi)) < 0.6

    # Per-cell bounds from a measured susceptibility are honoured by the focused model.
    lower = np.zeros(int(active.sum()))
    upper = np.ones(int(active.sum()))
    lower[block] = 0.02
    upper[block] = 0.04
    diagnostics = {}
    bounded, _predicted, _sensitivity = _scalar_inversion(
        mesh,
        active,
        prepared,
        diagnostics=diagnostics,
        reference_model=np.where(block, 0.03, 0.0),
        initial_model=np.where(block, 0.03, 1e-4),
        lower=lower,
        upper=upper,
        max_iterations=6,
        irls_iterations=1,
    )
    assert (bounded[block] >= 0.02 - 1e-9).all() and (bounded[block] <= 0.04 + 1e-9).all()
    assert diagnostics["history"]["phi_d"]

    # The vector model of an induced synthetic body points along the field where it is strong.
    vector, _vp, _vs = _vector_inversion(
        mesh, active, prepared, amplitude_upper=np.where(block, 0.05, 10.0)
    )
    products = units.vector_products(vector, *FIELD)
    strong = products["amplitude_si"] >= np.percentile(products["amplitude_si"], 90.0)
    # Nine stations resolve direction loosely; the discriminating check is the sense: along the
    # field (< 90 deg), not against it, which is what a flipped field convention would give.
    assert float(np.median(products["angle_to_field_deg"][strong])) < 90.0
    assert float(np.median(products["parallel_si"][strong])) > 0.0
    assert (products["amplitude_si"][block] <= 0.05 + 1e-6).all()
    assert math.isfinite(float(np.nanmedian(products["transverse_ratio"][strong])))
