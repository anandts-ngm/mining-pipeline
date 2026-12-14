"""Faults and folds of the geological model: surfaces, scenario draws and their records."""

from __future__ import annotations

import dataclasses

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import LineString, Point, Polygon, box

from mining_pipeline.core.geology import fault_model as fm
from mining_pipeline.core.geology import geological_model as gm
from mining_pipeline.core.geology.structural_model import (
    ModelStructure,
    fault_draws,
    model_structure,
)

EPSG = 32649
BLOCK = (600_000.0, 5_000_000.0, 601_200.0, 5_001_200.0)
FAULT_Y = 5_000_600.0


def _terrain(e, n):
    return np.full(len(np.asarray(e)), 900.0)


def _offset_granite():
    """Granite west of x = 600 400 north of an east-west fault and west of 600 800 south of it."""

    frame = box(BLOCK[0] - 600, BLOCK[1] - 600, BLOCK[2] + 600, BLOCK[3] + 600)
    granite = Polygon(
        [
            (BLOCK[0] - 600, BLOCK[1] - 600),
            (600_800, BLOCK[1] - 600),
            (600_800, FAULT_Y),
            (600_400, FAULT_Y),
            (600_400, BLOCK[3] + 600),
            (BLOCK[0] - 600, BLOCK[3] + 600),
        ]
    )
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "Индекс": ["γJ", "D₂"],
            "age_value": ["Jurassic", "Middle Devonian"],
            "utga_description": ["Боржин интрузив", "Занар, элсэн чулуу"],
        },
        geometry=[granite, frame.difference(granite)],
        crs=f"EPSG:{EPSG}",
    )


def _settings(**changes):
    base = gm.ModelSettings(
        cell_m=50.0,
        margin_m=200.0,
        depth_m=400.0,
        contact_spacing_m=40.0,
        orientation_spacing_m=80.0,
        intrusive_dip_deg=80.0,
        scenarios=False,
    )
    return dataclasses.replace(base, **changes)


def _fault_structure(settings=fm.FaultSettings(), seed: int = 0) -> ModelStructure:
    line = LineString([(599_700.0, FAULT_Y), (601_500.0, FAULT_Y)])
    return ModelStructure(tuple(fm.join_faults([("F", line)], settings)), settings, _terrain, seed)


def _granite_edges(model, folder, prefix, depth_m):
    """The granite's eastern edge (easting) in each row of cells at ``depth_m``, by northing."""

    loaded = gm.load_geological_model(folder, prefix)
    assert loaded is not None
    voxels = gm.unit_grid_of(loaded)
    assert voxels is not None
    grid, origin, cell = voxels
    granite = next(i for i, unit in enumerate(model.units) if unit.kind == "intrusive")
    zs = origin[2] + (np.arange(grid.shape[0]) + 0.5) * cell
    iz = int(np.argmin(np.abs(zs - (900.0 - depth_m))))
    edges = {}
    for northing in (FAULT_Y - 75.0, FAULT_Y - 25.0, FAULT_Y + 25.0, FAULT_Y + 75.0):
        row = grid[iz, int((northing - origin[1]) // cell)]
        edges[northing] = origin[0] + (np.flatnonzero(row == granite).max() + 1) * cell
    return edges


def test_a_fault_offsets_a_units_contact_across_it(tmp_path):
    """The mapped contact steps 400 m east across the fault; with the fault the step stays sharp
    at depth, without it the contact bends smoothly across the fault instead."""

    pytest.importorskip("gempy")
    geology = _offset_granite()
    structure = _fault_structure(fm.FaultSettings(aspect_ratio=0.25, tip_extension=3.0))
    built = {}
    for name, given in (("plain", None), ("faulted", structure)):
        model = gm.build_geological_model(
            geology,
            tmp_path / name,
            data_prefix="Offset",
            target_epsg=EPSG,
            extent_xy=BLOCK,
            terrain_of=_terrain,
            settings=_settings(),
            structure=given,
        )
        assert model is not None
        built[name] = _granite_edges(model, tmp_path / name, "Offset", 150.0)
    faulted, plain = built["faulted"], built["plain"]
    south, north = faulted[FAULT_Y - 25.0], faulted[FAULT_Y + 25.0]
    # Each side keeps its own mapped contact (moved a little east by the 80-degree outward dip).
    assert 600_800.0 <= south <= 600_900.0
    assert 600_400.0 <= north <= 600_500.0
    assert faulted[FAULT_Y - 75.0] == south and faulted[FAULT_Y + 75.0] == north
    # Without the fault the contact is smeared across the fault: the two rows beside it differ
    # by far less than the mapped step.
    assert plain[FAULT_Y - 25.0] - plain[FAULT_Y + 25.0] <= 100.0
    assert south - north >= 350.0


def test_the_fault_surface_is_written_on_its_trace_and_recorded(tmp_path):
    pytest.importorskip("gempy")
    import pyvista as pv

    model = gm.build_geological_model(
        _offset_granite(),
        tmp_path,
        data_prefix="Offset",
        target_epsg=EPSG,
        extent_xy=BLOCK,
        terrain_of=_terrain,
        settings=_settings(),
        structure=_fault_structure(),
    )
    assert model is not None
    (fault_id, path), *_ = model.fault_surfaces
    assert fault_id == "F01" and path.is_file() and path in model.outputs
    points = np.asarray(pv.read(path).points)
    # A vertical fault on y = 5 000 600, below the 900 m ground and no deeper than its ellipse
    # (half its 1 800 m trace over the aspect ratio 2.15: 419 m).
    assert np.abs(points[:, 1] - FAULT_Y).max() < 5.0
    assert points[:, 2].max() < 900.0 and points[:, 2].min() > 900.0 - 419.0 - 50.0
    record = model.manifest["structure"]["faults"]
    assert record["count"] == 1 and record["assumed"] == 1 and record["measured"] == 0
    item = record["items"][0]
    assert item["kind"] == "assumed" and item["base_dip_deg"] == 90.0
    assert model.manifest["fault_surfaces"] == [{"fault": "F01", "file": path.name}]
    loaded = gm.load_geological_model(tmp_path, "Offset")
    assert loaded is not None and loaded.fault_surfaces == ((fault_id, path),)


def test_fault_dip_scenarios_span_the_declared_range():
    settings = fm.FaultSettings(dip_range_deg=(45.0, 90.0), aspect_ratio_range=(0.5, 3.5))
    faults = fm.join_faults(
        [
            ("A", LineString([(0.0, 0.0), (1_000.0, 0.0)])),
            ("B", LineString([(0.0, 500.0), (0.0, 1_200.0)])),
        ],
        settings,
    )
    base, drawn = fm.fault_attitudes(faults, settings, count=64, seed=3)
    assert [a.dip_deg for a in base] == [90.0, 90.0]
    assert all(a.kind == "assumed" for a in base)
    for index, fault in enumerate(faults):
        dips = np.array([draws[index].dip_deg for draws in drawn])
        assert dips.min() >= 45.0 and dips.max() <= 90.0
        # Stratified: every 1/64 of the range on each side holds a draw, so the draws reach
        # within a few degrees of both ends.
        assert dips.min() < 47.0 and dips.max() > 88.0
        sides = np.array(
            [(draws[index].dip_direction_deg - fault.strike_deg) % 360.0 for draws in drawn]
        )
        assert set(np.round(sides, 6)) == {90.0, 270.0}
        assert 24 <= int((np.round(sides) == 90.0).sum()) <= 40
        ratios = np.array([draws[index].aspect_ratio for draws in drawn])
        assert ratios.min() >= 0.5 and ratios.max() <= 3.5
        assert ratios.min() < 0.55 and ratios.max() > 3.2
    # The same seed draws the same scenarios.
    assert fm.fault_attitudes(faults, settings, count=64, seed=3)[1] == drawn


def test_pieces_of_one_fault_are_joined_and_a_crossing_fault_kept_apart():
    settings = fm.FaultSettings()
    faults = fm.join_faults(
        [
            ("west", LineString([(0.0, 0.0), (300.0, 10.0)])),
            # 20 m on, striking alike: the same fault, digitised in a second piece.
            ("east", LineString([(320.0, 10.0), (700.0, 30.0)])),
            # Meets it at its end but crosses at 80 degrees: another fault.
            ("cross", LineString([(310.0, 0.0), (330.0, 400.0)])),
        ],
        settings,
    )
    assert [fault.pieces for fault in faults] == [("west", "east"), ("cross",)]
    # 300 m, the 20 m gap bridged, then 380 m.
    assert faults[0].length_m == pytest.approx(700.7, abs=0.5)
    assert 85.0 < faults[0].strike_deg < 90.0


def test_a_fault_attitude_measured_on_its_trace_is_used_in_every_model():
    settings = fm.FaultSettings()
    faults = fm.join_faults([("F", LineString([(0.0, 0.0), (1_000.0, 0.0)]))], settings)
    measured = pd.DataFrame(
        [
            # On the trace, striking with it (dip direction 180: strike 090).
            {"measurement_id": "M1", "type": "fault", "dip_direction_deg": 182.0,
             "dip_deg": 62.0, "easting": 400.0, "northing": 30.0},
            # Near it but striking across it: another structure.
            {"measurement_id": "M2", "type": "fault", "dip_direction_deg": 90.0,
             "dip_deg": 50.0, "easting": 600.0, "northing": 10.0},
            # Striking with it but too far away.
            {"measurement_id": "M3", "type": "fault", "dip_direction_deg": 0.0,
             "dip_deg": 40.0, "easting": 500.0, "northing": 400.0},
            # A vein on the trace is not the fault.
            {"measurement_id": "M4", "type": "vein", "dip_direction_deg": 180.0,
             "dip_deg": 20.0, "easting": 500.0, "northing": 0.0},
        ]
    )  # fmt: skip
    (fault,) = fm.attach_measured(faults, measured, settings)
    assert fault.measurement_ids == ("M1",)
    assert fault.measured == pytest.approx((182.0, 62.0), abs=0.01)
    base, drawn = fm.fault_attitudes([fault], settings, count=8, seed=0)
    for attitude in [base[0], *(draws[0] for draws in drawn)]:
        assert attitude.kind == "measured"
        assert (attitude.dip_direction_deg, attitude.dip_deg) == pytest.approx((182.0, 62.0))


def test_joint_scenarios_carry_fault_draws_without_changing_the_other_assumptions(tmp_path):
    pytest.importorskip("gempy")
    settings = _settings(
        scenarios=True, scenario_sampling="joint", scenario_samples=3, scenario_seed=11
    )
    model = gm.build_geological_model(
        _offset_granite(),
        tmp_path,
        data_prefix="Joint",
        target_epsg=EPSG,
        extent_xy=BLOCK,
        terrain_of=_terrain,
        settings=settings,
        structure=_fault_structure(seed=11),
    )
    assert model is not None
    bedrock = tuple(unit for unit in model.units if unit.kind != "cover")
    plain = gm.joint_scenarios(bedrock, settings)
    recorded = model.manifest["scenarios"]
    assert [s["parameters"] for s in recorded] == [dict(s.parameters) for s in plain]
    table = fault_draws(model.manifest)
    assert list(table["field"]) == ["unit_index", *(s["field"] for s in recorded)]
    assert table.loc[0, "dip_deg"] == 90.0
    assert table["dip_deg"].iloc[1:].between(45.0, 90.0).all()
    assert set(table["fault_id"]) == {"F01"}


def test_one_at_a_time_sampling_adds_the_two_fault_sides(tmp_path):
    pytest.importorskip("gempy")
    model = gm.build_geological_model(
        _offset_granite(),
        tmp_path,
        data_prefix="Sides",
        target_epsg=EPSG,
        extent_xy=BLOCK,
        terrain_of=_terrain,
        settings=_settings(scenarios=True, scenario_reach_factors=(), scenario_cover_factors=()),
        structure=_fault_structure(),
    )
    assert model is not None
    ids = [s["id"] for s in model.manifest["scenarios"]]
    assert ids[-2:] == ["faults dip right", "faults dip left"]
    table = fault_draws(model.manifest)
    sides = table[table["scenario"].isin(ids[-2:])]
    assert list(sides["dip_deg"]) == [45.0, 45.0]
    assert sorted(sides["dip_direction_deg"].round(3)) == [0.0, 180.0]


def test_faults_are_off_unless_declared():
    settings = gm.ModelSettings()
    spec = {"map": [], "model_settings": {}, "structures": "declaration.json"}
    assert (
        model_structure(
            spec,
            measured=None,
            resolve=lambda value: value,
            epsg=EPSG,
            terrain=_terrain,
            extent=BLOCK,
            settings=settings,
        )
        is None
    )
    # A model saved without structure is reused while none is declared, and not once one is.
    from mining_pipeline.core.geology.model_provenance import (
        requested_input_differences,
        requested_inputs,
    )

    def requested(structure):
        return requested_inputs(
            geology=_offset_granite(),
            extent_xy=BLOCK,
            settings=settings,
            prefix="Offset",
            target_epsg=EPSG,
            vertical_datum="EGM2008",
            terrain=None,
            historical=None,
            blind_holes=(),
            logged_contacts=None,
            measured_orientations=None,
            structure=structure,
        )

    structure = _fault_structure()
    assert requested_input_differences(requested(None), requested(None)) == []
    assert requested_input_differences(requested(structure), requested(_fault_structure())) == []
    (difference,) = requested_input_differences(requested(None), requested(structure))
    assert difference.startswith("the modelled faults and folds: none now (sha256")
    with pytest.raises(ValueError, match="geology.structures"):
        model_structure(
            {"faults": {"basis": "x"}},
            measured=None,
            resolve=lambda value: value,
            epsg=EPSG,
            terrain=_terrain,
            extent=BLOCK,
            settings=settings,
        )


def test_a_fault_offsets_only_units_with_contacts_on_both_sides():
    from types import SimpleNamespace

    from mining_pipeline.core.geology.gempy_solve import offset_units

    structure = _fault_structure(fm.FaultSettings(aspect_ratio=0.25, tip_extension=3.0))
    (fault,) = structure.fault_inputs(None)
    # A second fault on the same trace splits every unit's points exactly as the first does.
    twin = dataclasses.replace(fault, key="F02")
    units = [SimpleNamespace(code=code) for code in ("both", "north", "basement")]
    contacts = pd.DataFrame(
        {
            "easting": [600_400.0, 600_800.0, 600_400.0, 600_500.0],
            "northing": [FAULT_Y + 200.0, FAULT_Y - 200.0, FAULT_Y + 100.0, FAULT_Y + 300.0],
            "elevation_m": [900.0] * 4,
            "unit": ["both", "both", "north", "north"],
        }
    )
    # Only the unit with points on both sides is offset, and only by the first of the twins.
    assert offset_units([fault, twin], units, contacts) == [[0], []]


def test_contacts_on_a_fault_trace_are_left_to_the_fault():
    structure = _fault_structure()
    contacts = pd.DataFrame(
        {
            "easting": [600_500.0, 600_500.0, 600_500.0],
            "northing": [FAULT_Y + 5.0, FAULT_Y + 100.0, FAULT_Y],
            "elevation_m": [900.0, 900.0, -100.0],
            "unit": ["γJ"] * 3,
            "source": ["geology map", "geology map", gm.LOGGED_CONTACT_SOURCE],
        }
    )
    kept = structure.contacts(contacts)
    # The mapped point on the trace goes; the one off it and the logged one at depth stay.
    assert list(kept.index) == [1, 2]
    assert Point(600_500.0, FAULT_Y).distance(structure.faults[0].line) == 0.0
    # A unit whose every mapped point lies on the fault keeps them: GemPy needs its surface.
    along = pd.DataFrame(
        {
            "easting": [600_100.0, 600_300.0, 600_500.0],
            "northing": [FAULT_Y] * 3,
            "elevation_m": [900.0] * 3,
            "unit": ["γJ"] * 3,
            "source": ["geology map"] * 3,
        }
    )
    assert len(structure.contacts(along)) == 3
    orientations = along.assign(
        pole_x=0.0, pole_y=1.0, pole_z=0.0, orientation_kind="assumed", unit=["γJ", "D₂", "D₂"]
    )
    assert len(structure.orient([], along, orientations, None)) == 3


def test_declared_faults_are_read_from_the_structure_declaration(tmp_path):
    import json

    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["north", "far", "short"]},
        geometry=[
            LineString([(599_700.0, FAULT_Y), (601_500.0, FAULT_Y)]),
            # Wholly outside the model block and its margin.
            LineString([(610_000.0, 5_010_000.0), (611_000.0, 5_010_000.0)]),
            # Inside, but shorter than the two model cells a fault needs.
            LineString([(600_100.0, 5_000_100.0), (600_160.0, 5_000_100.0)]),
        ],
        crs=f"EPSG:{EPSG}",
    ).to_file(tmp_path / "map.gpkg", layer="faults")
    declaration = tmp_path / "structures.json"
    declaration.write_text(
        json.dumps(
            {
                "project": "Test",
                "traces": [
                    {"title": "Map faults", "path": "map.gpkg", "layer": "faults",
                     "type": "fault", "basis": "test map"}
                ],
            }
        ),
        encoding="utf-8",
    )  # fmt: skip

    def read(faults):
        return model_structure(
            {"structures": declaration, "faults": faults},
            measured=None,
            resolve=lambda value: value,
            epsg=EPSG,
            terrain=_terrain,
            extent=BLOCK,
            settings=gm.ModelSettings(margin_m=200.0),
        )

    structure = read({"traces": ["Map faults"], "basis": "test"})
    assert structure is not None
    (fault,) = structure.faults
    assert fault.fault_id == "F01" and fault.pieces == ("Map faults#1",)
    # Clipped to the block and its 200 m margin.
    assert fault.line.bounds == pytest.approx((599_800.0, FAULT_Y, 601_400.0, FAULT_Y))
    assert structure.notes == [
        "1 mapped fault(s) shorter than 100 m inside the model block are not modelled"
    ]
    with pytest.raises(ValueError, match="names no fault trace layer"):
        read({"traces": ["Other"]})


def test_a_runs_fault_surfaces_reach_the_3d_views_geology_surfaces(tmp_path):
    pytest.importorskip("gempy")
    from mining_pipeline.core.datasets import scene_transport
    from mining_pipeline.engine.workflows.interpretation_scene import modelled_faults
    from mining_pipeline.products import scene_compose

    run = tmp_path / "run"
    (run / "02_geology").mkdir(parents=True)
    (run / "Operation_Native_Spec.json").write_text("{}", encoding="utf-8")
    gm.build_geological_model(
        _offset_granite(),
        run / "02_geology",
        data_prefix="Offset",
        target_epsg=EPSG,
        extent_xy=BLOCK,
        terrain_of=_terrain,
        settings=_settings(),
        structure=_fault_structure(),
    )

    records = modelled_faults([run])

    (record,) = records
    assert record["name"] == "Modelled fault F01" and record["node_id"] == "geology:fault:F01:run"
    path = scene_compose.write_scene_html(
        tmp_path, "Test", project_name="Faults", run_id="r", epsg=EPSG, bodies=[], extent=BLOCK,
        surface_elevation_m=900.0, boundary=None, status="test", geology=records,
    )  # fmt: skip
    (drawn,) = scene_transport.read_scene_payload(path)["geology"]
    # Hidden when the page opens, with the rest of the view's geology (the owner's decision of
    # 10 December 2026).
    assert drawn["name"] == "Modelled fault F01" and drawn["visible_default"] is False
    # A run whose model has no faults adds nothing to the view.
    plain = tmp_path / "plain"
    (plain / "02_geology").mkdir(parents=True)
    (plain / "Operation_Native_Spec.json").write_text("{}", encoding="utf-8")
    assert modelled_faults([plain]) == []


def test_the_structure_sheet_draws_each_models_fault_where_it_lies_at_depth():
    from mining_pipeline.core.interpretation.modelled_structure import fault_lines_at_depth

    def row(field, dip, direction, dip_radius=400.0):
        return {
            "field": field, "fault_id": "F01", "dip_deg": dip, "dip_direction_deg": direction,
            "strike_radius_m": 500.0, "dip_radius_m": dip_radius, "centre_easting": 0.0,
            "centre_northing": 0.0, "trace_wkt": LineString([(-500, 0), (500, 0)]).wkt,
        }  # fmt: skip

    table = pd.DataFrame(
        [
            row("a", 45.0, 180.0),
            row("b", 90.0, 0.0),
            # Its ellipse ends 80 m down the dip, short of 100 m below ground.
            row("c", 60.0, 0.0, dip_radius=80.0),
        ]
    )
    found = fault_lines_at_depth(table, 100.0)
    assert list(found["field"]) == ["a", "b"]
    south, vertical = found["geometry"]
    # 100 m below ground on a 45-degree fault is 100 m towards its dip, south; down the dip
    # that is 141 m of a 400 m radius, so the line reaches 0.935 of the 500 m along strike.
    assert south.bounds == pytest.approx((-467.7, -100.0, 467.7, -100.0), abs=0.5)
    assert vertical.bounds == pytest.approx((-484.1, 0.0, 484.1, 0.0), abs=0.5)


def test_a_fault_whose_strikes_cancel_is_not_modelled():
    """STR-04: a trace of two equal arms at right angles has no strike; it is left out with a
    note rather than given the strike rounding would make. A longer arm keeps its strike."""

    settings = fm.FaultSettings(join_distance_m=50.0, join_angle_deg=30.0, minimum_length_m=100.0)
    corner = LineString([(0.0, 0.0), (0.0, 1_000.0), (1_000.0, 1_000.0)])
    longer = LineString([(5_000.0, 0.0), (5_000.0, 1_500.0), (6_000.0, 1_500.0)])
    joined = fm.join_faults([("L", corner), ("N", longer)], settings)
    kept, notes = fm.modelled_faults(joined, settings)
    assert [fault.pieces for fault in kept] == [("N",)] and kept[0].fault_id == "F01"
    assert kept[0].strike_deg == pytest.approx(0.0, abs=1e-6)
    assert any("strikes cancel" in note and "L" in note for note in notes)
