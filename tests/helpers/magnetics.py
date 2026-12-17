"""Synthetic magnetic acquisitions, instrument files and inversion problems."""

from __future__ import annotations

import numpy as np


def synthetic_block():
    """A 0.03 SI box under nine stations 20 m above a 6 x 6 x 5 mesh of 20 m cells: the mesh,
    its active cells and the prepared readings of the box's noise-free response, uncertain by
    1 nT each. Small enough that a scalar or vector fit takes seconds."""

    from discretize import TensorMesh
    from simpeg import maps
    from simpeg.potential_fields import magnetics

    from mining_pipeline.core.magnetics.solvers import _survey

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
    box = (np.abs(centres[:, 0]) <= 20) & (np.abs(centres[:, 1]) <= 20) & (centres[:, 2] >= -60)
    prepared["observed"] = simulation.dpred(np.where(box, 0.03, 0.0))
    return mesh, active, prepared


#: The inducing field of the synthetic walking survey: amplitude (nT), inclination, declination.
WALKED_FIELD = (58_000.0, 65.0, 0.0)
WALKED_ORIGIN = (500_000.0, 5_500_000.0)


def walked_ground(east, north):
    """The synthetic walking survey's terrain: a plane rising 6 m in 100 m east, 2 m north."""

    x0, y0 = WALKED_ORIGIN
    return 1_000.0 + 0.06 * (np.asarray(east) - x0) + 0.02 * (np.asarray(north) - y0)


def walked_sources():
    """Prisms (west, east, south, north, bottom, top) and their susceptibilities: a 0.02 SI
    block 120 m across, 40 m below the terrain, and forty 8 m pods of 0.05 SI just below it,
    scattered without regard to the lines."""

    x0, y0 = WALKED_ORIGIN
    rng = np.random.default_rng(3)
    cx, cy = x0 + 260.0, y0 + 260.0
    top = float(walked_ground(cx, cy))
    prisms = [(cx - 60, cx + 60, cy - 60, cy + 60, top - 160, top - 40)]
    susceptibility = [0.02]
    for _ in range(40):
        px, py = x0 + rng.uniform(20, 500), y0 + rng.uniform(20, 500)
        surface = float(walked_ground(px, py))
        prisms.append((px - 4, px + 4, py - 4, py + 4, surface - 10, surface - 1))
        susceptibility.append(0.05)
    return np.array(prisms), np.array(susceptibility)


def walked_tmi(east, north, up):
    """The synthetic sources' total-field anomaly, in nT, at the given points."""

    import harmonica as hm

    prisms, susceptibility = walked_sources()
    amplitude, inclination, declination = WALKED_FIELD
    direction = np.array(hm.magnetic_angles_to_vec(1.0, inclination, declination))
    inducing = amplitude * 1e-9 / (4e-7 * np.pi)
    magnetization = tuple(susceptibility * inducing * component for component in direction)
    field = hm.prism_magnetic((east, north, up), prisms, magnetization, field="b")
    return sum(component * axis for component, axis in zip(field, direction, strict=True))


def invert_as_flown(frame, output, monkeypatch, settings, *, mode="scalar"):
    """``frame`` inverted as one flown scope (a walked scope stands its readings at the sensor
    height above the terrain, a flown one keeps the heights recorded), with no products drawn:
    the run's outputs and its scope record."""

    import contextlib
    import io
    import json

    from shapely.geometry import box

    from mining_pipeline.core.magnetics import numerical_inversion

    monkeypatch.setattr(
        "mining_pipeline.core.magnetics.inversion_scopes._regional_inversion_scopes",
        lambda *_a: ([("flown", frame, 150, True, box(*frame.total_bounds))], ()),
    )
    with contextlib.redirect_stdout(io.StringIO()):
        outputs, _metrics = numerical_inversion.run_inversions(
            frame, None, output, settings, mode=mode, render_products=lambda *_a, **_k: ()
        )
    record = json.loads(next(p for p in outputs if "Inversion_Metadata" in p.name).read_text())
    return outputs, record


def walked_prism_survey(spacing: float = 80.0):
    """A walked block over :func:`walked_sources`: north-south lines ``spacing`` apart, a reading
    every 2 m with the sensor 2 m above the terrain and 1 nT of noise, laid out as
    ``inversion_scopes.ground_inversion_frame`` lays out a walked scope's readings."""

    import geopandas as gpd

    x0, y0 = WALKED_ORIGIN
    east, north, lines = [], [], []
    for number, offset in enumerate(np.arange(0.0, 520.0 + 1e-6, spacing)):
        along = np.arange(0.0, 520.0, 2.0)
        east.append(np.full_like(along, offset) + x0 + 0.37)
        north.append(along + y0 + 0.21)
        lines.append(np.full(len(along), f"GROUND-L{number:02d}"))
    e, n, line = np.concatenate(east), np.concatenate(north), np.concatenate(lines)
    terrain = walked_ground(e, n)
    up = terrain + 2.0
    field = walked_tmi(e, n, up) + np.random.default_rng(5).normal(0.0, 1.0, len(e))
    amplitude, inclination, declination = WALKED_FIELD
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "block_id": "GROUND-B01",
            "line_id": line,
            "gps_altitude_m": up,
            "terrain_m": terrain,
            "agl_m": 2.0,
            "levelled_nt": field,
            "uncertainty_nt": 1.0,
            "igrf_total_nt": amplitude,
            "igrf_inclination_deg": inclination,
            "igrf_declination_deg": declination,
            "timestamp_utc": np.arange(len(e)) * 1.0,
        },
        geometry=gpd.points_from_xy(e, n),
        crs="EPSG:32649",
    )


GSM19W_V7_HEADER = (
    "\n\n/Gem Systems GSM-19W 1124847 v7.0 12 IX 2011 M ew3fl.v7o\n"
    "/ID 1 file 01survey.wm  02 XI 25\n"
    "/\n"
    "/X Y elevation nT sq cor-nT sat time picket-x picket-y \n"
    "line  000000\n"
)


GSM19W_V9_HEADER = (
    "\n\n/Gem Systems GSM-19W 5091715 v9.0 3 IV 2024 A ew3fl.v9o\n"
    "/ID 2 file 01survey.wm  02 XI 25\n"
    "/UTC\n"
    "/{zone}\n"
    "/00000000 0018\n"
    "/GPS version 2018/Aug/24\n"
    "/50Hz AC filter\n"
    "/12.5V\n"
    "/tune initialize N auto-tune Y 059.1uT\n"
    "/115200bps\n"
    "/Easting Northing elevation nT sq cor-nT sat position-type time picket-x picket-y \n"
    "/line  000004\n"
)


# Verbatim shapes seen in the field: a truncated final line, and two records fused by a serial
# glitch with control bytes between them.
GSM_MALFORMED_ROWS = (
    " 0567218.89  4938917.10  001781  58394.45 99  000000.0",
    " 0561699.80  4948536.64  001702  58403.27 99  000000.00`10`R\x02R\x02~C? 0561708.09  "
    "4947776.23  001706  58391.33 99  000000.0",
)


def placeable_original_support(members):
    """A stand-in for ``observation_tables.original_support`` over readings that all stand above
    the model's ground: it records them so in the scope's receiver heights, as the real one
    records every reading's placement, and gives ``members`` as the members table it wrote."""

    def support(frame, prepared, *args, **kwargs):
        prepared["receiver_heights"]["original_readings"] = {"status": "ALL_PLACEABLE"}
        return members

    return support
