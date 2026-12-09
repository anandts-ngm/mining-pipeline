"""Folded layered units: the fold axis, form-line planes and the layered contacts that follow them."""

from __future__ import annotations

import json
import math

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import LineString

from mining_pipeline.core.geology import fold_model as fo
from mining_pipeline.core.geology import geological_model as gm
from mining_pipeline.core.geology import orientation_statistics as stats
from tests.test_geological_model import BLOCK, EPSG, _geology, _terrain, _three_units

AXIS = (328.0, 40.0)


def _cylindrical_bedding(axis, angles, seed: int = 0, noise_deg: float = 2.0):
    """Bedding planes of a cylindrical fold: each holds ``axis`` and is turned about it by one of
    ``angles`` (degrees), with a little noise; returned as (dip direction, dip) pairs."""

    a = stats.line_vectors(*axis)[0]
    start = np.cross(a, [0.0, 0.0, 1.0])
    start /= np.linalg.norm(start)
    rng = np.random.default_rng(seed)
    planes = []
    for angle in np.radians(angles):
        # Rodrigues: the pole turned about the axis stays normal to it.
        pole = start * math.cos(angle) + np.cross(a, start) * math.sin(angle)
        pole += rng.normal(0.0, math.radians(noise_deg), 3)
        planes.append(stats.plane_from_pole(pole / np.linalg.norm(pole)))
    return planes


def _measured(planes, xy):
    return pd.DataFrame(
        [
            {"measurement_id": f"M{n:04d}", "type": "bedding", "dip_direction_deg": d,
             "dip_deg": dip, "easting": x, "northing": y}
            for n, ((d, dip), (x, y)) in enumerate(zip(planes, xy, strict=True), start=1)
        ]
    )  # fmt: skip


def test_a_folds_bedding_orientations_reproduce_its_axis():
    planes = _cylindrical_bedding(AXIS, np.linspace(-70.0, 70.0, 15))
    poles = stats.pole_vectors(*zip(*planes, strict=True))
    fitted = stats.fold_axis(poles, samples=200, confidence=0.95, seed=0)
    truth = stats.line_vectors(*AXIS)[0]
    found = stats.line_vectors(fitted.trend, fitted.plunge)[0]
    assert math.degrees(math.acos(min(1.0, abs(float(found @ truth))))) < 3.0
    # A form line drawn along each bed (its strike line here, any chord in the bed would do)
    # gives back the bed's plane beside the axis, so its pole too lies on the girdle.
    rebuilt = []
    for direction, dip in planes:
        strike = stats.line_vectors((direction - 90.0) % 360.0, 0.0)[0]
        normal = fo.plane_with_axis(strike, found, 20.0)
        if normal is None:
            continue
        assert abs(float(normal @ found)) < 1e-9
        original = stats.pole_vectors([direction], [dip])[0]
        assert math.degrees(math.acos(min(1.0, abs(float(normal @ original))))) < 6.0
        rebuilt.append(normal)
    assert len(rebuilt) >= 10
    again = stats.fold_axis(np.vstack([poles, rebuilt]), samples=200, confidence=0.95, seed=0)
    back = stats.line_vectors(again.trend, again.plunge)[0]
    assert math.degrees(math.acos(min(1.0, abs(float(back @ truth))))) < 3.0


def test_a_chord_along_the_axis_gives_no_plane():
    axis = stats.line_vectors(*AXIS)[0]
    assert fo.plane_with_axis(axis + [0.01, 0.0, 0.0], axis, 20.0) is None
    normal = fo.plane_with_axis([0.0, 1.0, 0.0], axis, 20.0)
    assert normal is not None and normal[2] >= 0


def _fold(bedding, axis=AXIS, form_lines=None, settings=fo.FoldSettings()):
    vector = stats.line_vectors(*axis)[0]
    planes = fo.form_line_planes(form_lines or [], vector, _terrain, settings)
    model = fo.FoldModel(settings, vector, {"source": "test"}, bedding, planes, _terrain)
    return model


def _layered():
    units, polygons = gm.prepare_units(
        _three_units(["J₁", "P₂", "D₂"], ["Early Jurassic", "Late Permian", "Middle Devonian"]),
        (BLOCK[0] - 300, BLOCK[1] - 300, BLOCK[2] + 300, BLOCK[3] + 300),
    )
    contacts = gm.sample_contacts(units, polygons, _terrain)
    return units, polygons, contacts, gm.derive_orientations(units, polygons, contacts)


def test_layered_contacts_follow_the_folded_bedding_not_an_assumed_dip():
    units, _polygons, contacts, assumed = _layered()
    p2 = assumed[assumed["unit"] == "P₂"]
    x0, y0 = float(p2["easting"].iloc[0]), float(p2["northing"].iloc[0])
    (plane,) = _cylindrical_bedding(AXIS, [30.0], noise_deg=0.0)
    fold = _fold(
        _measured([plane], [(x0 + 30.0, y0)]),
        form_lines=[("bed", LineString([(x0 - 20.0, y0 - 400.0), (x0 + 60.0, y0 - 300.0)]))],
        settings=fo.FoldSettings(radius_m=60.0),
    )

    oriented = fold.orient(units, contacts, assumed, None)

    axis = stats.line_vectors(*AXIS)[0]
    kinds = oriented["orientation_kind"]
    near = np.hypot(oriented["easting"] - x0, oriented["northing"] - y0) < 1.0
    first = oriented[near & (oriented["unit"] == "P₂")].iloc[0]
    assert first["orientation_kind"] == "measured"
    assert (first["dip_azimuth_deg"], first["dip_deg"]) == pytest.approx(plane, abs=0.5)
    assert {"measured", "fold axis"} <= set(kinds)
    assert "assumed" not in set(
        oriented.loc[oriented["unit"].isin(["J₁", "P₂"]), "orientation_kind"]
    )
    for row in oriented[kinds == "fold axis"].to_dict("records"):
        pole = np.array([row["pole_x"], row["pole_y"], row["pole_z"]])
        # The bed holds the fold axis, and the unit lies above its base: the gradient is up.
        assert abs(float(pole @ axis)) < 1e-6 and pole[2] > 0
        assert "fold axis" in row["basis"]


def test_an_intrusion_keeps_its_contact_attitudes():
    units, polygons = gm.prepare_units(
        _geology(), (BLOCK[0] - 300, BLOCK[1] - 300, BLOCK[2] + 300, BLOCK[3] + 300)
    )
    contacts = gm.sample_contacts(units, polygons, _terrain)
    assumed = gm.derive_orientations(units, polygons, contacts)
    near = [(float(x), float(y)) for x, y in assumed[["easting", "northing"]].to_numpy()]
    (plane,) = _cylindrical_bedding(AXIS, [10.0], noise_deg=0.0)
    fold = _fold(_measured([plane] * len(near), near))

    oriented = fold.orient(units, contacts, assumed, None)

    intrusive = oriented["unit"] == "γπJ"
    assert intrusive.any()
    pd.testing.assert_frame_equal(oriented[intrusive], assumed[intrusive])


def test_each_joint_scenario_takes_a_resampled_axis_and_measured_bedding_stays():
    from types import SimpleNamespace

    planes = _cylindrical_bedding(AXIS, np.linspace(-60.0, 60.0, 9), noise_deg=6.0)
    xy = [(BLOCK[0] + 100.0 * n, BLOCK[1]) for n in range(len(planes))]
    fold = _fold(
        _measured(planes, xy),
        form_lines=[
            ("bed", LineString([(BLOCK[0], BLOCK[1] + 500.0), (BLOCK[0] + 90.0, BLOCK[1] + 560.0)]))
        ],
    )
    poles = stats.pole_vectors(*zip(*planes, strict=True))
    fold.draws = fo.resampled_axes(poles, samples=50, seed=0)
    scenarios = [SimpleNamespace(id=f"joint {n:03d}", parameters=(("x", 1),)) for n in range(3)]
    fold.attach(scenarios)

    base = fold.orientations(None)
    drawn = [fold.orientations(s) for s in scenarios]

    for frame in drawn:
        measured = frame[frame["kind"] == "measured"].reset_index(drop=True)
        pd.testing.assert_frame_equal(
            measured, base[base["kind"] == "measured"].reset_index(drop=True)
        )
    # A level form line is a strike line: the axis drawn changes the bed's dip, not its strike.
    form = [f.loc[f["kind"] == "form line", "dip_deg"].iloc[0] for f in (base, *drawn)]
    assert len(set(np.round(form, 6))) > 1
    cone = [
        math.degrees(math.acos(min(1.0, abs(float(fold.axis_of(s) @ fold.axis)))))
        for s in scenarios
    ]
    assert max(cone) < 45.0


def test_the_fold_is_read_from_the_declaration_and_checked(tmp_path):
    planes = _cylindrical_bedding(AXIS, np.linspace(-60.0, 60.0, 7), noise_deg=3.0)
    xy = [(BLOCK[0] + 100.0 + 150.0 * n, BLOCK[1] + 600.0) for n in range(len(planes))]
    measured = _measured(planes, xy)
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["bed a", "bed b"]},
        geometry=[
            LineString([(BLOCK[0] + 90.0, BLOCK[1] + 650.0), (BLOCK[0] + 180.0, BLOCK[1] + 600.0)]),
            # Too short for the terrain grid to fix its plunge.
            LineString([(BLOCK[0] + 500.0, BLOCK[1] + 300.0), (BLOCK[0] + 520.0, BLOCK[1] + 300.0)]),
        ],
        crs=f"EPSG:{EPSG}",
    ).to_file(tmp_path / "map.gpkg", layer="bedding")  # fmt: skip
    declaration = tmp_path / "structures.json"
    declaration.write_text(
        json.dumps(
            {
                "project": "Test",
                "traces": [
                    {"title": "Form lines", "path": "map.gpkg", "layer": "bedding",
                     "type": "bedding", "basis": "test"}
                ],
            }
        ),
        encoding="utf-8",
    )  # fmt: skip

    fold = fo.FoldModel.read(
        declaration,
        fo.FoldSettings(bootstrap_samples=100),
        epsg=EPSG,
        extent=(BLOCK[0] - 200, BLOCK[1] - 200, BLOCK[2] + 200, BLOCK[3] + 200),
        measured=measured,
        terrain_of=_terrain,
    )

    record = fold.axis_record
    truth = stats.line_vectors(*AXIS)[0]
    assert math.degrees(math.acos(min(1.0, abs(float(fold.axis @ truth))))) < 6.0
    assert record["poles"] == 7 and record["cone_deg"] > 0
    assert record["measured_in_block"] == 7
    assert record["pole_off_girdle_median_deg"] < 6.0
    assert record["form_lines"] == 2 and record["form_line_planes"] == 1
    assert record["form_line_vs_measured_pairs"] >= 1
    reasons = list(fold.form_lines["reason"])
    assert reasons[0] == "" and "shorter" in reasons[1]


def test_the_axis_is_fitted_to_the_bedding_in_the_block_and_refused_where_undetermined(tmp_path):
    """Nudengiin Khar's licence-wide bedding girdles about 328/40 only by joining areas whose own
    bedding does not girdle; the Altan Jim block's five poles girdle on their own. Bedding
    outside the block is another domain and leaves the axis alone, and a block whose poles
    cluster gives no axis."""

    declaration = tmp_path / "structures.json"
    declaration.write_text(json.dumps({"project": "Test"}), encoding="utf-8")
    extent = (BLOCK[0] - 200, BLOCK[1] - 200, BLOCK[2] + 200, BLOCK[3] + 200)
    folded = _cylindrical_bedding(AXIS, np.linspace(-60.0, 60.0, 6), noise_deg=2.0)
    across = _cylindrical_bedding((150.0, 10.0), np.linspace(-80.0, 80.0, 12), noise_deg=2.0)
    inside = [(BLOCK[0] + 100.0 * n, BLOCK[1] + 100.0) for n in range(len(folded))]
    outside = [(BLOCK[2] + 5000.0, BLOCK[1] + 100.0 * n) for n in range(len(across))]
    measured = _measured([*folded, *across], [*inside, *outside])

    fold = fo.FoldModel.read(
        declaration, fo.FoldSettings(bootstrap_samples=200), epsg=EPSG, extent=extent,
        measured=measured, terrain_of=_terrain,
    )  # fmt: skip

    assert fold.axis_record["poles"] == len(folded)
    assert "inside the model block" in fold.axis_record["source"]
    truth = stats.line_vectors(*AXIS)[0]
    assert math.degrees(math.acos(min(1.0, abs(float(fold.axis @ truth))))) < 6.0
    clustered = _measured([(40.0, 60.0), (42.0, 61.0), (41.0, 59.0), (39.0, 60.0), (40.0, 62.0)],
                          inside[:5])  # fmt: skip
    with pytest.raises(ValueError, match="undetermined: the poles cluster"):
        fo.FoldModel.read(
            declaration, fo.FoldSettings(bootstrap_samples=50), epsg=EPSG, extent=extent,
            measured=clustered, terrain_of=_terrain,
        )  # fmt: skip
    with pytest.raises(ValueError, match="4 measured bedding attitudes inside the model block"):
        fo.FoldModel.read(
            declaration, fo.FoldSettings(bootstrap_samples=50), epsg=EPSG, extent=extent,
            measured=measured.iloc[:4], terrain_of=_terrain,
        )  # fmt: skip


def test_the_gempy_model_is_built_on_the_folded_bedding_and_records_it(tmp_path):
    pytest.importorskip("gempy")
    from mining_pipeline.core.geology import fault_model as fm
    from mining_pipeline.core.geology.structural_model import ModelStructure

    planes = _cylindrical_bedding(AXIS, np.linspace(-60.0, 60.0, 5), noise_deg=0.0)
    xy = [(BLOCK[0] + 2_000.0 + 50.0 * n, BLOCK[1]) for n in range(len(planes))]
    fold = _fold(_measured(planes, xy))
    structure = ModelStructure((), fm.FaultSettings(), _terrain, 0, folds=fold)

    model = gm.build_geological_model(
        _three_units(["J₁", "P₂", "D₂"], ["Early Jurassic", "Late Permian", "Middle Devonian"]),
        tmp_path,
        data_prefix="Folded",
        target_epsg=EPSG,
        extent_xy=BLOCK,
        terrain_of=_terrain,
        settings=gm.ModelSettings(cell_m=100.0, margin_m=0.0, depth_m=300.0, scenarios=False),
        structure=structure,
    )

    assert model is not None
    assert set(model.orientations["orientation_kind"]) == {"fold axis"}
    record = model.manifest["structure"]
    assert record["folds"]["axis"] == {"source": "test"}
    assert record["faults"]["count"] == 0 and model.manifest["fault_surfaces"] == []
    layer = gpd.read_file(model.geopackage, layer=gm.ORIENTATION_LAYER)
    assert set(layer["orientation_kind"]) == {"fold axis"}
