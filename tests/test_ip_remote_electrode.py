"""A remote electrode stands at a declared, finite place.

A pole-dipole line keeps its current electrode B off the line. Taken at infinity, its 1/BM and
1/BN terms are missing from the geometric factor and from the modelled response, which biases
the longest separations most. These tests forward-model uniform ground with B at a finite place
(the half-space solution is analytic) and check that both inversions read it back at its own
resistivity once the line declares where B stood, and are biased by what the formula predicts
when it does not.
"""

from __future__ import annotations

import json
import math

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.ip import inversion_3d
from mining_pipeline.core.ip.contracts import (
    InversionSettings,
    RemoteElectrode,
    RemoteElectrodes,
    Settings3D,
)
from mining_pipeline.core.ip.declared_lines import LineSpec, declared_deliveries
from mining_pipeline.core.ip.forward_mesh import solved_on
from mining_pipeline.core.ip.geometry import (
    REMOTE_RATIO_COLUMN,
    drape_readings,
    geometric_factor,
    place_remote_electrodes,
)
from mining_pipeline.core.ip.readers import remote_electrodes
from mining_pipeline.core.ip.results import REMOTE_AT_INFINITY, REMOTE_CORRECTED, REMOTE_MODELLED
from tests.helpers.ip import REMOTE, _write_bin

EPSG = 32647
RHO = 200.0
GROUND = 800.0
BASIS = "surveyed with the line's stations"


def _pole_dipole(stations: np.ndarray, separations=range(1, 7)) -> pd.DataFrame:
    """Pole-dipole readings along ``stations``: A, then the dipole M-N ``n`` stations on."""

    rows = [
        {"x_a": stations[a], "x_m": stations[a + n], "x_n": stations[a + n + 1]}
        for a in range(len(stations))
        for n in separations
        if a + n + 1 < len(stations)
    ]
    frame = pd.DataFrame(rows)
    frame["x_b"] = REMOTE
    frame["remote_b"], frame["remote_n"] = True, False
    return frame


def _half_space_resistance(frame, positions, remote: np.ndarray) -> np.ndarray:
    """V/I over uniform flat ground of ``RHO`` with the remote B standing at ``remote``."""

    def distance(first, second):
        return np.linalg.norm(first - second, axis=1)

    a, m, n = positions["a"], positions["m"], positions["n"]
    b = np.broadcast_to(remote, a.shape)
    terms = 1 / distance(a, m) - 1 / distance(a, n) - 1 / distance(b, m) + 1 / distance(b, n)
    return RHO / (2 * math.pi) * terms


def _line(remote: np.ndarray):
    """A 550 m line along x with its readings over uniform ground, B at ``remote``."""

    frame = _pole_dipole(np.arange(0.0, 551.0, 50.0))
    positions = {
        end: np.c_[frame[f"x_{end}"], np.zeros(len(frame)), np.zeros(len(frame))] for end in "abmn"
    }
    frame["r_ohm"] = _half_space_resistance(frame, positions, remote)
    frame["m_mv_v"], frame["q"] = 10.0, 0.0
    frame["vp_mv"], frame["iab_ma"] = 1000.0 * frame["r_ohm"], 1000.0
    for end in "abmn":
        frame[f"z_{end}"] = 0.0
    frame["reading"] = np.arange(1, len(frame) + 1)
    return frame, positions


#: Behind the line's first station and to its side, 540 to 1,000 m from the receivers.
SECTION_REMOTE = np.array([-400.0, -300.0, 0.0])


def _declared(remote: np.ndarray) -> RemoteElectrodes:
    easting, northing, elevation = (float(value) for value in remote)
    return RemoteElectrodes(b=RemoteElectrode(easting, northing, elevation, BASIS))


def test_the_geometric_factor_takes_a_placed_remote_at_its_true_distances():
    frame, positions = _line(SECTION_REMOTE)
    at_infinity = geometric_factor(frame)
    spread = (1 / (frame.x_m - frame.x_a) - 1 / (frame.x_n - frame.x_a)).to_numpy(float)
    assert at_infinity == pytest.approx(2 * math.pi / spread)
    placed = place_remote_electrodes(frame, _declared(SECTION_REMOTE), positions, line_id="L")
    assert frame["remote_b_located"].all() and not frame["remote_n_located"].any()
    # With B placed the factor is the full four-electrode one: uniform ground reads itself.
    assert geometric_factor(frame) * frame["r_ohm"].to_numpy(float) == pytest.approx(RHO, rel=1e-12)
    assert geometric_factor(frame, remotes_at_infinity=True) == pytest.approx(at_infinity)
    ratio = geometric_factor(frame) / at_infinity
    # The bias of leaving B out grows with the separation, here to more than a sixth.
    assert ratio.min() == pytest.approx(1.0, abs=0.02) and ratio.max() > 1.17
    record = placed.record["b"]
    assert record["placed"] and record["readings"] == len(frame)
    assert (record["easting"], record["northing"], record["basis"]) == (-400.0, -300.0, BASIS)
    assert record["modelled_elevation_source"] == "declared elevation"
    low, high = record["distance_to_electrodes_m"]
    assert low == pytest.approx(math.hypot(450.0, 300.0)) and high == pytest.approx(
        math.hypot(950.0, 300.0)
    )


def test_a_placed_remote_stands_on_the_terrain_where_it_is_known():
    frame, positions = _line(SECTION_REMOTE)
    placed = place_remote_electrodes(
        frame,
        _declared(SECTION_REMOTE),
        positions,
        line_id="L",
        terrain_of=lambda e, n: np.full(len(e), 12.0),
    )
    assert placed.positions["b"].tolist() == [-400.0, -300.0, 12.0]
    assert placed.record["b"]["modelled_elevation_m"] == 12.0
    assert placed.record["b"]["modelled_elevation_source"] == "terrain"
    assert placed.record["b"]["elevation_m"] == 0.0
    beyond = place_remote_electrodes(
        _line(SECTION_REMOTE)[0],
        _declared(SECTION_REMOTE),
        positions,
        line_id="L",
        terrain_of=lambda e, n: np.full(len(e), np.nan),
    )
    assert beyond.record["b"]["modelled_elevation_source"] == "declared elevation"


def test_a_remote_without_a_position_is_recorded_as_at_infinity():
    frame, positions = _line(SECTION_REMOTE)
    placed = place_remote_electrodes(frame, None, positions, line_id="L")
    assert placed.positions == {}
    assert placed.record == {"b": {"readings": len(frame), "placed": False}}
    assert "remote_b_located" not in frame


def test_a_declared_remote_no_reading_uses_is_refused():
    frame, positions = _line(SECTION_REMOTE)
    declared = RemoteElectrodes(n=RemoteElectrode(0.0, -500.0, 0.0, BASIS))
    with pytest.raises(ValueError, match="no reading of the line has its N off the line"):
        place_remote_electrodes(frame, declared, positions, line_id="L")


def _settings(**changes) -> InversionSettings:
    return InversionSettings(
        min_depth_m=100, padding_m=400, doi=False, linear_solver="scipy", **changes
    )


@pytest.fixture(scope="module")
def sections():
    """The line inverted as a section twice: with B declared where it stood, and without."""

    from mining_pipeline.core.ip.inversion_2d import invert_line

    topography = np.column_stack((np.arange(-600.0, 1151.0, 50.0), np.zeros(36)))
    declared, positions = _line(SECTION_REMOTE)
    placed = place_remote_electrodes(declared, _declared(SECTION_REMOTE), positions, line_id="PD")
    with_remote = invert_line(
        declared,
        topography,
        line_id="PD",
        settings=_settings(),
        remote_electrodes=placed.record,
    )
    without = invert_line(_line(SECTION_REMOTE)[0], topography, line_id="PD", settings=_settings())
    return with_remote, without


def test_a_section_reads_uniform_ground_at_its_own_resistivity_with_its_remote_declared(sections):
    with_remote, _without = sections
    readings = with_remote.readings
    ratio = readings[REMOTE_RATIO_COLUMN].to_numpy(float)
    assert ratio.max() > 1.17
    # The apparent resistivity is the ground's, and the written V/I is still the measured one.
    assert readings["rho_a_ohm_m"].to_numpy(float) == pytest.approx(RHO, rel=1e-9)
    assert (readings["k_geometric"] * readings["r_ohm"]).to_numpy(float) == pytest.approx(
        RHO, rel=1e-9
    )
    # The section models a pole, so its prediction for uniform ground, brought back to the
    # measured V/I, lies within the line mesh's 5 % of it: the approximation holds here.
    assert with_remote.metadata["dc"]["status"] == "FIT_TARGET_REACHED"
    fitted = (readings["r_predicted_ohm"] / readings["r_ohm"]).to_numpy(float)
    assert fitted == pytest.approx(1.0, abs=0.05)
    assert readings["rho_a_predicted_ohm_m"].to_numpy(float) / RHO == pytest.approx(1.0, abs=0.05)
    core = with_remote.cells
    assert core["resistivity_ohm_m"].median() == pytest.approx(RHO, rel=0.02)
    assert core["resistivity_ohm_m"].between(0.9 * RHO, 1.1 * RHO).all()

    record = with_remote.metadata["remote_electrodes"]["b"]
    assert record["placed"] and record["treatment"] == REMOTE_CORRECTED
    assert (record["easting"], record["northing"], record["basis"]) == (-400.0, -300.0, BASIS)
    effect = record["geometric_factor_ratio"]
    assert effect["readings"] == len(readings)
    assert (effect["min"], effect["max"]) == (
        pytest.approx(ratio.min()),
        pytest.approx(ratio.max()),
    )


def test_a_section_without_the_declaration_is_biased_by_what_the_formula_predicts(sections):
    with_remote, without = sections
    ratio = with_remote.readings.set_index("reading")[REMOTE_RATIO_COLUMN]
    readings = without.readings.set_index("reading")
    assert REMOTE_RATIO_COLUMN not in readings
    # The same V/I read with B at infinity: low by the missing 1/BM - 1/BN terms.
    biased = (readings["rho_a_ohm_m"] / RHO).to_numpy(float)
    assert biased == pytest.approx((1.0 / ratio.reindex(readings.index)).to_numpy(float))
    assert biased.min() < 0.86
    # The model starts from their median and stays there, below the ground's value by more
    # than the section with the declaration misses it; the error floor keeps the weakest,
    # longest readings, which are the most biased, from pulling it further.
    assert without.cells["resistivity_ohm_m"].median() < 0.97 * RHO
    record = without.metadata["remote_electrodes"]["b"]
    assert record == {"readings": len(readings), "placed": False, "treatment": REMOTE_AT_INFINITY}
    assert "assumption" in REMOTE_AT_INFINITY and "no position was delivered" in REMOTE_AT_INFINITY


def test_a_remote_that_reverses_a_reading_is_refused():
    from mining_pipeline.core.ip.inversion_2d import invert_line

    # Beside the first receiver electrode and nearer it than A is, B's own potential difference
    # across that dipole exceeds A's.
    beside = np.array([40.0, -5.0, 0.0])
    frame, positions = _line(beside)
    place_remote_electrodes(frame, _declared(beside), positions, line_id="PD")
    topography = np.column_stack((np.arange(-600.0, 1151.0, 50.0), np.zeros(36)))
    with pytest.raises(ValueError, match="reverses the geometric factor"):
        invert_line(frame, topography, line_id="PD", settings=_settings())


# ----------------------------------------------------------------------------- joint 3-D

SPACING = 25.0
#: South-west of two short lines, 340 to 540 m from their receivers.
VOLUME_REMOTE = np.array([600_000.0 - 250.0, 5_000_000.0 - 200.0, GROUND])
VOLUME_SETTINGS = Settings3D(padding_m=250.0, min_depth_m=80.0, linear_solver="auto")


def _mapped_lines(remote: np.ndarray | None):
    """Two parallel pole-dipole lines placed as ``inversion_3d._line_readings`` leaves them, over
    uniform flat ground with B at ``VOLUME_REMOTE``; placed there when ``remote`` is given."""

    frames = []
    for line_id, offset in (("T1", 0.0), ("T2", 50.0)):
        frame = _pole_dipole(np.arange(0.0, 226.0, SPACING))
        for end in "amn":
            frame[f"e_{end}"] = 600_000.0 + frame[f"x_{end}"]
            frame[f"n_{end}"] = 5_000_000.0 + offset
        # A remote without a position keeps the chainage the receiver stored, mapped along the
        # line: a place no electrode stands at.
        frame["e_b"], frame["n_b"] = 600_000.0 + REMOTE, 5_000_000.0 + offset
        for end in "abmn":
            frame[f"z_{end}_terrain"] = GROUND
        positions = inversion_3d._locations(frame)
        frame["r_ohm"] = _half_space_resistance(frame, positions, VOLUME_REMOTE)
        if remote is not None:
            place_remote_electrodes(frame, _declared(remote), positions, line_id=line_id)
            frame["e_b"], frame["n_b"], frame["z_b_terrain"] = remote
        frame["m_mv_v"], frame["use_ip"] = 10.0, True
        frame.insert(0, "line_id", line_id)
        frames.append(frame)
    return pd.concat(frames, ignore_index=True)


def _terrain(e, n):
    return np.full(np.shape(np.atleast_1d(e)), GROUND)


FACTS = [{"line_id": line, "electrode_spacing_m": SPACING} for line in ("T1", "T2")]


def _mesh(frame):
    return inversion_3d._build_mesh(
        frame,
        inversion_3d._electrodes(frame),
        _terrain,
        VOLUME_SETTINGS,
        FACTS,
        inversion_3d._placed_remotes(frame),
    )


def _near(mesh, active, electrodes, margin=60.0) -> set:
    """The cells within ``margin`` of the lines' electrodes, as centre, width and activity."""

    centres, widths = mesh.cell_centers, mesh.h_gridded[:, 0]
    low, high = electrodes.min(axis=0) - margin, electrodes.max(axis=0) + margin
    near = ((centres >= low) & (centres <= high)).all(axis=1)
    rows = np.round(np.c_[centres[near], widths[near], active[near]], 3)
    return {tuple(row) for row in rows.tolist()}


def test_the_mesh_reaches_a_placed_remote_and_leaves_the_lines_ground_as_it_was():
    alone, placed = _mapped_lines(None), _mapped_lines(VOLUME_REMOTE)
    electrodes = inversion_3d._electrodes(placed)
    # The remote is no electrode of the survey: the footprint, the core and the spacings are
    # drawn from the lines' own electrodes, as without it.
    assert np.array_equal(electrodes, inversion_3d._electrodes(alone))
    assert inversion_3d._placed_remotes(placed).tolist() == [VOLUME_REMOTE.tolist()]
    assert len(inversion_3d._placed_remotes(alone)) == 0

    own_mesh, own_active, _topo, own_cell, own_depth, own_forward = _mesh(alone)
    mesh, active, _topo, cell, depth, forward = _mesh(placed)
    assert (cell, depth) == (own_cell, own_depth)
    assert forward is not None and own_forward is not None
    low, high = mesh.nodes.min(axis=0), mesh.nodes.max(axis=0)
    # The padding beyond the remote, less the one core cell the alignment may take.
    pad = VOLUME_SETTINGS.padding_m - cell
    assert (VOLUME_REMOTE[:2] - low[:2] >= pad).all() and (
        high[:2] - VOLUME_REMOTE[:2] >= pad
    ).all()
    # It stands in core cells on the model's mesh and on the one its potential is solved on
    # (the finer cells are the lines' electrodes' alone), and the ground around the lines keeps
    # its own cells on both.
    below = VOLUME_REMOTE - np.r_[0.0, 0.0, cell / 2.0]
    for octree in (mesh, forward.mesh):
        assert octree.h_gridded[octree.point2index(below), 0] == pytest.approx(cell)
    assert _near(mesh, active, electrodes) == _near(own_mesh, own_active, electrodes)
    assert _near(forward.mesh, forward.active, electrodes) == _near(
        own_forward.mesh, own_forward.active, electrodes
    )
    # Reaching it costs coarse cells only: far fewer than the lines' mesh over again.
    assert own_mesh.nC < mesh.nC < 1.4 * own_mesh.nC
    assert int(active.sum()) < 1.4 * int(own_active.sum())


def test_the_joint_model_reads_uniform_ground_at_its_own_resistivity_with_its_remote_placed():
    from simpeg import maps
    from simpeg.electromagnetics.static import resistivity as dc

    from mining_pipeline.core.ip.linear_solver import select_solver

    frame = _mapped_lines(VOLUME_REMOTE)
    joint = _mesh(frame)
    mesh, active = solved_on(joint.mesh, joint.active, joint.forward)
    draped = drape_readings(
        frame,
        inversion_3d._locations,
        mesh,
        active,
        factors_of=inversion_3d._physical_factors,
        place_remotes=True,
    )
    readings = draped.readings
    # The source is the dipole A-B with B at its declared place.
    assert draped.survey.locations_b[:, :2] == pytest.approx(
        np.broadcast_to(VOLUME_REMOTE[:2], (len(readings), 2))
    )
    assert draped.geometric_factors * readings["r_ohm"].to_numpy(float) == pytest.approx(
        RHO, rel=1e-9
    )
    volts = dc.Simulation3DNodal(
        mesh,
        survey=draped.survey,
        sigmaMap=maps.IdentityMap(mesh),
        solver=select_solver("auto", dimension=3),
    ).dpred(np.where(active, 1.0 / RHO, 1e-8))
    apparent = draped.geometric_factors * volts / RHO
    at_infinity = inversion_3d._physical_factors(readings, remotes_at_infinity=True)
    ratio = draped.geometric_factors / at_infinity
    # Solved on finer cells at the lines' electrodes, every separation, the nearest too, reads
    # the half-space's to within the mesh's discretisation.
    assert apparent == pytest.approx(1.0, abs=0.03)
    # Read with the factor that leaves B out, the same response is biased as the formula says.
    assert ratio.max() > 1.12
    assert at_infinity * volts / RHO == pytest.approx(1.0 / ratio, abs=0.03)


# ------------------------------------------------------------------------- the declaration


def _delivered(tmp_path, *, declare: bool = True) -> dict:
    """The two lines as a delivery: receiver files, station tables and their declarations."""

    lines = []
    for line_id, offset in (("T1", 0.0), ("T2", 50.0)):
        folder = tmp_path / line_id
        folder.mkdir()
        frame = _pole_dipole(np.arange(0.0, 226.0, SPACING))
        positions = {
            end: np.c_[
                600_000.0 + frame[f"x_{end}"],
                np.full(len(frame), 5_000_000.0 + offset),
                np.full(len(frame), GROUND),
            ]
            for end in "amn"
        }
        resistance = _half_space_resistance(frame, positions, VOLUME_REMOTE)
        _write_bin(
            folder / f"{line_id}.bin",
            [
                {
                    "x_a": row.x_a,
                    "x_b": REMOTE,
                    "x_m": row.x_m,
                    "x_n": row.x_n,
                    # The receiver's own heights are a typed-in label; the line's are its stations'.
                    "z_a": 0.0,
                    "z_m": 0.0,
                    "vp_mv": 1000.0 * r,
                    "iab_ma": 1000.0,
                    "rho": RHO,
                    "m": 10.0,
                }
                for row, r in zip(frame.itertuples(), resistance, strict=True)
            ],
        )
        (folder / f"{line_id}.csv").write_text(
            "".join(
                f"{x:g},{600_000.0 + x:.1f},{5_000_000.0 + offset:.1f},{GROUND:.1f}\n"
                for x in np.arange(0.0, 226.0, SPACING)
            ),
            encoding="utf-8",
        )
        declaration: dict = {
            "line_id": line_id,
            "receiver_files": [f"{line_id}/{line_id}.bin"],
            "stations": f"{line_id}/{line_id}.csv",
        }
        if declare:
            declaration["remote_electrodes"] = {
                "b": {
                    "easting": float(VOLUME_REMOTE[0]),
                    "northing": float(VOLUME_REMOTE[1]),
                    "elevation_m": GROUND - 3.0,
                    "basis": BASIS,
                }
            }
        lines.append(declaration)
    return {"root": str(tmp_path), "lines": lines}


def _support(spec, tmp_path, name="support"):
    from mining_pipeline.core.ip.survey import build_ip_line_support

    support = build_ip_line_support(
        (),
        tmp_path / name,
        data_prefix="XV_Test",
        target_epsg=EPSG,
        station_source_crs=EPSG,
        deliveries=declared_deliveries(spec, tmp_path),
    )
    assert support is not None
    return support


def test_a_line_declares_where_its_remote_electrode_stood(tmp_path):
    spec = _delivered(tmp_path)
    first, _second = declared_deliveries(spec, tmp_path)
    placed = RemoteElectrode(float(VOLUME_REMOTE[0]), float(VOLUME_REMOTE[1]), GROUND - 3.0, BASIS)
    assert first.remote_electrodes == RemoteElectrodes(b=placed)
    # The line support carries it to every reader of the line, in the project's CRS.
    support = _support(spec, tmp_path)
    record = support.lines.iloc[0].to_dict()
    assert remote_electrodes(record) == RemoteElectrodes(b=placed)
    assert support.manifest is not None
    manifest = json.loads(support.manifest.read_text(encoding="utf-8"))
    assert json.loads(manifest["lines"][0]["remote_electrodes"])["b"]["basis"] == BASIS
    # A line that declares none carries none, as a record read back from a GeoPackage does.
    assert remote_electrodes({"remote_electrodes": ""}) is None
    assert remote_electrodes({"remote_electrodes": None}) is None
    assert remote_electrodes({}) is None


def test_a_declared_remote_is_transformed_with_its_stations(tmp_path):
    from pyproj import Transformer

    from mining_pipeline.core.ip.survey import IpLineDelivery, remote_electrodes_placed

    declared = RemoteElectrodes(b=RemoteElectrode(104.1, 45.2, 1714.0, BASIS))
    delivery = IpLineDelivery("L", tmp_path, None, tmp_path / "L.csv", remote_electrodes=declared)
    placed = remote_electrodes_placed(delivery, epsg=EPSG, source_crs=4326)
    easting, northing = Transformer.from_crs(4326, EPSG, always_xy=True).transform(104.1, 45.2)
    assert placed is not None and placed.b is not None
    assert (placed.b.easting, placed.b.northing) == (
        pytest.approx(easting),
        pytest.approx(northing),
    )
    assert (placed.b.elevation_m, placed.b.basis) == (1714.0, BASIS)
    with pytest.raises(ValueError, match="no declared source CRS"):
        remote_electrodes_placed(delivery, epsg=EPSG)
    plain = IpLineDelivery("L", tmp_path, None, tmp_path / "L.csv")
    assert remote_electrodes_placed(plain, epsg=EPSG) is None


@pytest.mark.parametrize(
    ("declaration", "message"),
    [
        ({"b": {"easting": 1.0, "northing": 2.0, "elevation_m": 3.0}}, "basis"),
        ({"b": {"easting": 1.0, "northing": 2.0, "elevation_m": 3.0, "basis": " "}}, "basis"),
        ({"b": {"easting": 1.0, "northing": 2.0, "basis": BASIS}}, "elevation_m"),
        ({"b": {"easting": 1.0, "northing": 2.0, "elevation": 3.0, "basis": BASIS}}, "elevation"),
        (
            {"b": {"easting": float("nan"), "northing": 2.0, "elevation_m": 3.0, "basis": BASIS}},
            "easting",
        ),
        ({"a": {"easting": 1.0, "northing": 2.0, "elevation_m": 3.0, "basis": BASIS}}, "a"),
        ({}, "places electrode b, n or both"),
    ],
)
def test_a_remote_declaration_states_a_finite_position_and_its_basis(declaration, message):
    line = {"line_id": "L", "receiver_files": ["L.bin"], "stations": "L.csv"}
    with pytest.raises(ValueError, match=message):
        LineSpec.model_validate({"lines": [{**line, "remote_electrodes": declaration}]})
    whole = {"b": {"easting": 1.0, "northing": 2.0, "elevation_m": 3.0, "basis": BASIS}}
    LineSpec.model_validate({"lines": [{**line, "remote_electrodes": whole}]})
    # The position is each line's own: a specification holds several areas' lines, each with
    # its own remote, so one given for every line is refused.
    with pytest.raises(ValueError, match="remote_electrodes"):
        LineSpec.model_validate({"remote_electrodes": whole, "lines": [line]})
    with pytest.raises(ValueError, match="finite"):
        RemoteElectrode(1.0, float("inf"), 3.0, BASIS)
    with pytest.raises(ValueError, match="b, n or both"):
        RemoteElectrodes()


# --------------------------------------------------------------------- the runs' records


@pytest.fixture(scope="module")
def delivered(tmp_path_factory):
    """The two declared lines inverted as sections and as one joint model."""

    from mining_pipeline.core.ip import workflow

    tmp_path = tmp_path_factory.mktemp("remote")
    support = _support(_delivered(tmp_path), tmp_path)
    sections = workflow.invert_delivered_lines(
        support,
        tmp_path / "sections",
        data_prefix="XV_Test",
        target_epsg=EPSG,
        settings=_settings(),
        terrain_of=_terrain,
    )
    volume = inversion_3d.invert_lines_3d(
        support,
        tmp_path / "volume",
        data_prefix="XV_Test",
        target_epsg=EPSG,
        terrain_of=_terrain,
        settings=Settings3D(padding_m=250.0, min_depth_m=80.0, max_iterations=3, doi=False),
    )
    return support, sections, volume


def test_each_section_records_its_remote_electrode_and_the_size_of_its_effect(delivered):
    _support_, sections, _volume = delivered
    assert sections is not None and [line.line_id for line in sections.lines] == ["T1", "T2"]
    for line in sections.lines:
        record = line.metadata["remote_electrodes"]["b"]
        assert record["placed"] and record["treatment"] == REMOTE_CORRECTED
        assert (record["easting"], record["northing"]) == tuple(VOLUME_REMOTE[:2])
        assert (record["elevation_m"], record["basis"]) == (GROUND - 3.0, BASIS)
        # It stands on the section's terrain, as the line's own electrodes do.
        assert record["modelled_elevation_m"] == GROUND
        assert record["modelled_elevation_source"] == "terrain"
        ratio = line.readings[REMOTE_RATIO_COLUMN].to_numpy(float)
        effect = record["geometric_factor_ratio"]
        assert effect["max"] == pytest.approx(ratio.max()) and effect["max"] > 1.1
        # The file stores V/I in single precision.
        assert line.readings["rho_a_ohm_m"].to_numpy(float) == pytest.approx(RHO, rel=1e-5)
        assert line.cells["resistivity_ohm_m"].median() == pytest.approx(RHO, rel=0.03)


def test_the_joint_model_records_its_remote_electrode_and_keeps_it_out_of_the_footprint(delivered):
    import pyvista as pv
    from shapely import wkt

    _support_, _sections, volume = delivered
    assert volume is not None
    metadata = json.loads(volume.metadata.read_text(encoding="utf-8"))
    for line in metadata["lines"]:
        record = line["remote_electrodes"]["b"]
        assert record["placed"] and record["treatment"] == REMOTE_MODELLED
        assert (record["easting"], record["northing"]) == tuple(VOLUME_REMOTE[:2])
        assert (record["elevation_m"], record["modelled_elevation_m"]) == (GROUND - 3.0, GROUND)
        assert record["basis"] == BASIS
        assert 1.1 < record["geometric_factor_ratio"]["max"] < 1.2
    assert metadata["mesh"]["remote_electrodes"] == [
        {"easting": VOLUME_REMOTE[0], "northing": VOLUME_REMOTE[1], "elevation_m": GROUND}
    ]
    assert any("remote electrode B modelled at 599750 E, 4999800 N" in n for n in metadata["notes"])
    # The footprint is the lines' own, half their 50 m spacing beside them: it does not reach
    # for the remote, 250 m west and 200 m south.
    west, south, east, north = wkt.loads(metadata["footprint_wkt"]).bounds
    assert (west, south) == (pytest.approx(600_000.0 - 25.0), pytest.approx(5_000_000.0 - 25.0))
    assert (east, north) == (pytest.approx(600_225.0 + 25.0), pytest.approx(5_000_050.0 + 25.0))
    assert metadata["electrodes"] == 20 and metadata["array"] == "pole-dipole"

    readings = pd.read_parquet(volume.data)
    recorded = [
        line["remote_electrodes"]["b"]["geometric_factor_ratio"] for line in metadata["lines"]
    ]
    assert readings[REMOTE_RATIO_COLUMN].max() == pytest.approx(max(r["max"] for r in recorded))
    assert readings["rho_a_ohm_m"].to_numpy(float) == pytest.approx(RHO, rel=1e-5)
    # Uniform ground read with its remote placed is recovered as uniform ground.
    model = pv.read(volume.model)
    core = np.asarray(model.cell_data["in_core"]) > 0.5
    resistivity = np.asarray(model.cell_data["resistivity_ohm_m"])[core]
    assert np.median(resistivity) == pytest.approx(RHO, rel=0.05)


def test_lines_without_a_declaration_are_recorded_as_assuming_a_remote_at_infinity():
    frame = _mapped_lines(None)
    facts: list[dict] = [
        {**item, "remote_electrodes": {"b": {"readings": 33, "placed": False}}} for item in FACTS
    ]
    notes = inversion_3d._record_remotes(frame, facts, inversion_3d._physical_factors(frame))
    assert REMOTE_RATIO_COLUMN not in frame
    assert [item["remote_electrodes"]["b"]["treatment"] for item in facts] == [
        REMOTE_AT_INFINITY
    ] * 2
    assert notes == [f"T1, T2: remote electrode B {REMOTE_AT_INFINITY}."]


def test_the_delivery_says_how_each_remote_electrode_was_treated(delivered, tmp_path):
    from mining_pipeline.products.ip import write_delivery

    support, sections, _volume = delivered
    write_delivery(
        tmp_path,
        prefix="XV_Test",
        project_name="Remote",
        epsg=EPSG,
        support=support,
        sections=sections,
    )
    facts = json.loads((tmp_path / "XV_Test_IP_Interpretation_Facts.json").read_text("utf-8"))
    placed = [fact for fact in facts["facts"] if "position its line declares" in fact]
    count = sum(len(line.qc_readings) for line in sections.lines)
    assert len(placed) == 1 and placed[0].startswith(f"{count} observations")
    assert not any("modelled at infinity" in fact for fact in facts["facts"])
