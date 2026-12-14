"""Measured attitudes in place of the geological model's assumed contact dips."""

from __future__ import annotations

import math

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import Point

from mining_pipeline.core.geology import geological_model as gm
from mining_pipeline.core.geology import measured_orientations as mo
from mining_pipeline.core.geology.structures import MEASUREMENT_COLUMNS
from tests.test_geological_model import BLOCK, EPSG, _geology, _terrain, _three_units


def _measured(rows: list[tuple[str, float, float, float, float]]):
    """(type, dip direction, dip, easting, northing) as ``structures.read_measurements`` gives."""

    frame = pd.DataFrame(
        [
            {"measurement_id": f"M{n:04d}", "type": kind, "dip_direction_deg": direction,
             "dip_deg": dip, "easting": x, "northing": y}
            for n, (kind, direction, dip, x, y) in enumerate(rows, start=1)
        ],
        columns=list(MEASUREMENT_COLUMNS),
    )  # fmt: skip
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        frame, geometry=[Point(x, y) for *_, x, y in rows], crs=f"EPSG:{EPSG}"
    )


def _layered():
    units, polygons = gm.prepare_units(
        _three_units(["J₁", "P₂", "D₂"], ["Early Jurassic", "Late Permian", "Middle Devonian"]),
        (BLOCK[0] - 300, BLOCK[1] - 300, BLOCK[2] + 300, BLOCK[3] + 300),
    )
    return units, polygons, gm.sample_contacts(units, polygons, _terrain)


def test_every_orientation_says_it_is_assumed_where_nothing_was_measured():
    units, polygons, contacts = _layered()

    orientations = gm.derive_orientations(units, polygons, contacts)

    assert len(orientations) and set(orientations["orientation_kind"]) == {"assumed"}
    assert set(orientations["source"]) == {"derived"}
    assert (orientations["measurements"] == "").all()


def test_bedding_near_a_contact_replaces_its_assumed_dip():
    units, polygons, contacts = _layered()
    assumed = gm.derive_orientations(units, polygons, contacts)
    target = assumed[assumed["unit"] == "P₂"].iloc[0]
    x, y = float(target["easting"]), float(target["northing"])
    measured = _measured(
        [
            ("bedding", 100.0, 45.0, x + 20.0, y),
            ("bedding", 110.0, 45.0, x - 20.0, y),
            # A fault beside the contact is not the contact.
            ("fault", 0.0, 80.0, x, y + 10.0),
            # Too far from any modelled contact to set one.
            ("bedding", 270.0, 30.0, BLOCK[0] + 10_000.0, BLOCK[1]),
        ]
    )

    orientations = gm.derive_orientations(
        units, polygons, contacts, gm.ModelSettings(measured_orientation_radius_m=100.0), measured
    )

    near = np.hypot(orientations["easting"] - x, orientations["northing"] - y) < 1.0
    row = orientations[near & (orientations["unit"] == "P₂")].iloc[0]
    assert row["orientation_kind"] == "measured" and row["source"] == "measured"
    assert row["measurements"] == "M0001, M0002"
    assert row["dip_deg"] == pytest.approx(45.0, abs=0.5)
    assert row["dip_azimuth_deg"] == pytest.approx(105.0, abs=0.5)
    # A layered unit's gradient points up, as its assumed one did.
    assert row["pole_z"] > 0
    assert math.hypot(row["pole_x"], row["pole_y"], row["pole_z"]) == pytest.approx(1.0)
    others = orientations[~near]
    assert set(others["orientation_kind"]) == {"assumed"}
    assert (
        "measured"
        in mo.orientation_record(orientations, measured, gm.ModelSettings())["orientation_basis"]
    )


def test_an_intrusion_takes_only_contact_attitudes_and_keeps_its_side():
    units, polygons = gm.prepare_units(
        _geology(), (BLOCK[0] - 300, BLOCK[1] - 300, BLOCK[2] + 300, BLOCK[3] + 300)
    )
    contacts = gm.sample_contacts(units, polygons, _terrain)
    assumed = gm.derive_orientations(units, polygons, contacts)
    points = assumed[assumed["unit"] == "γπJ"].iloc[:2]
    (x0, y0), (x1, y1) = points[["easting", "northing"]].to_numpy(float)
    outward = math.degrees(math.atan2(x0 - 600_600.0, y0 - 5_000_600.0)) % 360.0
    measured = _measured([("contact", outward, 60.0, x0, y0), ("bedding", outward, 20.0, x1, y1)])

    orientations = gm.derive_orientations(
        units, polygons, contacts, gm.ModelSettings(measured_orientation_radius_m=5.0), measured
    )

    first = orientations.iloc[points.index[0]]
    assert first["orientation_kind"] == "measured"
    assert first["dip_deg"] == pytest.approx(60.0, abs=0.5)
    assert first["dip_azimuth_deg"] == pytest.approx(outward, abs=0.5)
    # Still into the body and down, as GemPy needs for an intrusion widening with depth.
    to_centre = np.array([600_600.0 - x0, 5_000_600.0 - y0])
    assert np.dot(to_centre, [first["pole_x"], first["pole_y"]]) > 0 and first["pole_z"] < 0
    second = orientations.iloc[points.index[1]]
    assert second["orientation_kind"] == "assumed"
    assert second["dip_deg"] == pytest.approx(80.0, abs=1.0)


def test_the_gempy_model_is_built_on_measured_orientations(tmp_path):
    pytest.importorskip("gempy")
    geology = _three_units(
        ["J₁", "P₂", "D₂"], ["Early Jurassic", "Late Permian", "Middle Devonian"]
    )
    units, polygons, contacts = _layered()
    assumed = gm.derive_orientations(units, polygons, contacts)
    target = assumed[assumed["unit"] == "P₂"].iloc[0]
    measured = _measured(
        [("bedding", 90.0, 60.0, float(target["easting"]), float(target["northing"]))]
    )

    model = gm.build_geological_model(
        geology,
        tmp_path,
        data_prefix="Measured",
        target_epsg=EPSG,
        extent_xy=BLOCK,
        terrain_of=_terrain,
        settings=gm.ModelSettings(cell_m=100.0, margin_m=0.0, depth_m=300.0, scenarios=False),
        measured_orientations=measured,
    )

    assert model is not None
    kinds = model.orientations["orientation_kind"]
    assert (kinds == "measured").sum() == 1 and (kinds == "assumed").sum() >= 1
    record = model.manifest["measured_orientations"]
    assert record["supplied"] == 1 and record["orientations_measured"] == 1
    assert model.manifest["orientation_basis"].startswith("1 of ")
    units = {row["code"]: row for row in model.manifest["units"]}
    assert "measured attitudes" in units["P₂"]["orientation_basis"]
    assert "measured attitudes" not in units["J₁"]["orientation_basis"]
    assert model.geopackage is not None
    layer = gpd.read_file(model.geopackage, layer=gm.ORIENTATION_LAYER)
    assert set(layer["orientation_kind"]) == {"measured", "assumed"}


def _requested(measured, settings):
    from mining_pipeline.core.geology.model_provenance import requested_inputs

    return requested_inputs(
        geology=_three_units(
            ["J₁", "P₂", "D₂"], ["Early Jurassic", "Late Permian", "Middle Devonian"]
        ),
        extent_xy=BLOCK,
        settings=settings,
        prefix="Measured",
        target_epsg=EPSG,
        vertical_datum="EGM2008",
        terrain=None,
        historical=None,
        blind_holes=(),
        logged_contacts=None,
        measured_orientations=measured,
        structure=None,
    )


def test_a_saved_model_is_reused_only_for_the_attitudes_and_settings_it_was_built_on():
    from mining_pipeline.core.geology.model_provenance import requested_input_differences

    settings = gm.ModelSettings()
    measured = _measured([("bedding", 90.0, 60.0, 600_100.0, 5_000_100.0)])
    built = _requested(measured, settings)

    assert requested_input_differences(built, _requested(measured, settings)) == []
    corrected = _measured([("bedding", 90.0, 55.0, 600_100.0, 5_000_100.0)])
    (difference,) = requested_input_differences(built, _requested(corrected, settings))
    assert difference.startswith("the measured attitudes (geology.structures): (1 rows, sha256")
    wider = gm.ModelSettings(measured_orientation_radius_m=500.0)
    assert requested_input_differences(built, _requested(measured, wider)) == [
        "geology.model_settings: measured_orientation_radius_m 250.0 now 500.0"
    ]
    (dropped,) = requested_input_differences(built, _requested(None, settings))
    assert dropped.endswith("now none")


def test_a_saved_model_records_the_backend_that_computed_it(monkeypatch):
    """GemPy is asked for pytorch; the installed torch, build tag and all, is what computes the
    model, so a model built under another torch is not reused (REP-11)."""

    from mining_pipeline.core.datasets import environment_identity
    from mining_pipeline.core.geology import model_provenance

    settings = gm.ModelSettings()
    built = _requested(None, settings)
    assert built["version"] == "1.1.0"
    assert "package:torch" in built["parts"]["environment"]
    assert "torch" in model_provenance.software_identity()
    recorded = environment_identity._distribution_version
    monkeypatch.setattr(
        environment_identity,
        "_distribution_version",
        lambda name: "9.9.9+other" if name == "torch" else recorded(name),
    )

    (difference,) = model_provenance.requested_input_differences(built, _requested(None, settings))

    assert "torch" in difference
