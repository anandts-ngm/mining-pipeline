"""Shared synthetic fixtures for ip tests."""

from __future__ import annotations

import json
import struct
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.ip.contracts import IpInversionSupport, LineInversion

#: The decision state a run records (``model_support``) for a section or joint model whose fits
#: reached their target and whose DOI was computed: decision evidence to every reader of it.
ELIGIBLE_SUPPORT = {
    "fit_status": "DC FIT_TARGET_REACHED; IP FIT_TARGET_REACHED",
    "doi_state": "computed",
    "decision_use": "eligible",
    "decision_basis": "DC and IP fits reached their target; IP judged against its reference-model DOI.",
}


@pytest.fixture
def toy_problem():
    from discretize import TensorMesh
    from pymatsolver import SolverLU
    from simpeg import maps
    from simpeg.electromagnetics.static import induced_polarization as ip
    from simpeg.electromagnetics.static import resistivity as dc

    from mining_pipeline.core.ip.contracts import Settings3D
    from mining_pipeline.core.ip.geometry import ip_survey_from

    mesh = TensorMesh([[(10.0, 3)]] * 3, origin="CCN")
    receiver = dc.receivers.Pole(np.array([[-5.0, -5.0, 0.0], [5.0, -5.0, 0.0]]))
    survey = dc.Survey(
        [
            dc.sources.Pole([receiver], np.array([-10.0, 5.0, 0.0])),
            dc.sources.Pole(
                [dc.receivers.Pole(np.array([[-5.0, -5.0, 0.0], [5.0, -5.0, 0.0]]))],
                np.array([10.0, 5.0, 0.0]),
            ),
        ]
    )
    ip_survey = ip_survey_from(survey)
    sigma = np.full(mesh.n_cells, 0.01)
    sigma[13] *= 1.2
    simulator = dc.Simulation3DNodal(
        mesh, survey=survey, sigmaMap=maps.IdentityMap(mesh), solver=SolverLU
    )
    resistance = simulator.dpred(sigma)
    assert simulator.Ainv is not None
    simulator.Ainv.clean()
    ip_simulator = ip.Simulation3DNodal(
        mesh,
        survey=ip_survey,
        sigma=sigma,
        etaMap=maps.IdentityMap(mesh),
        solver=SolverLU,
    )
    eta = np.full(mesh.n_cells, 0.025)
    eta[13] *= 1.5
    chargeability = ip_simulator.dpred(eta)
    assert ip_simulator.Ainv is not None
    ip_simulator.Ainv.clean()
    frame = pd.DataFrame({"r_ohm": resistance, "m_mv_v": chargeability * 1000})
    settings = Settings3D(
        linear_solver="scipy",
        max_iterations=4,
        max_cg_iterations=5,
        data_loss="huber",
        doi=True,
    )
    return mesh, np.ones(mesh.n_cells, dtype=bool), survey, ip_survey, frame, settings


def mixed_readings():
    # One A/B source has both pole and dipole receivers; observation order is intentionally mixed.
    return pd.DataFrame(
        {
            "x_a": [0.0, 0.0, 0.0, 20.0],
            "x_b": [100.0, 100.0, 100.0, 99999.0],
            "x_m": [30.0, 40.0, 50.0, 60.0],
            "x_n": [60.0, 99999.0, 70.0, 99999.0],
            "remote_b": [False, False, False, True],
            "remote_n": [False, True, False, True],
            "r_ohm": [1.0, 2.0, 3.0, 4.0],
            "m_mv_v": [5.0, 6.0, 7.0, 8.0],
        }
    )


REMOTE = 99999.9921875


def _write_bin(path, readings, *, gps=(49.2, 113.5), delay_ms=240.0):
    """An IRIS binary with the layout the reader expects (version 2, moretmeasure 3).

    ``gps`` is the latitude and longitude every reading stores; Altan Jim's files store 0, 0.
    ``delay_ms`` is where its twenty 80 ms windows start, which sets the decay window its
    chargeability covers.
    """

    header = struct.pack(
        "<I c 1024s", 2147483650, b"\x08", b" Elrec Pro \x00at 9/6/2026 8:49:51 PM\x00"
    )
    body = bytearray()
    for r in readings:
        body += struct.pack(
            "<h h f f h h 4f 4f 4f f f f f f f 20f 20f",
            1,
            3,
            2000.0,
            float(delay_ms),
            1,
            0,
            r["x_a"],
            r["x_b"],
            r["x_m"],
            r["x_n"],
            *([r.get("y", 0.0)] * 4),
            r["z_a"],
            0.0,
            r["z_m"],
            0.0,
            5.0,
            r["vp_mv"],
            r["iab_ma"],
            r["rho"],
            r["m"],
            r.get("q", 0.1),
            *([80.0] * 20),
            *r.get("windows", [r["m"] / 4.0] * 20),
        )
        body += struct.pack(
            "<B B H 12s f f f f",
            1,
            r.get("flags", 0),
            7,
            b"ZN-L1.bin\x00\x00\x00",
            *gps,
            4.0,
            0.0,
        )
        body += struct.pack("<f f f f", 400.0, 12.6, 12.4, 21.0)
        body += struct.pack("<2f", 0.0, 0.0)
    path.write_bytes(header + bytes(body))


#: Electrode chainages of the synthetic repeat-acquisition lines.
REPEAT_CHAINAGES = np.arange(0.0, 301.0, 50.0)


def pole_pole_readings(chainages=REPEAT_CHAINAGES, *, reach=3):
    """Pole-pole readings of a short line, as an Elrec Pro export stores them."""

    rows = []
    for index, xa in enumerate(chainages):
        for xm in chainages[index + 1 : index + 1 + reach]:
            volts = 100.0 / (xm - xa)
            rows.append(
                {
                    "x_a": xa,
                    "x_b": REMOTE,
                    "x_m": xm,
                    "x_n": REMOTE,
                    "z_a": 1000.0,
                    "z_m": 1000.0,
                    "vp_mv": volts,
                    "iab_ma": 1000.0,
                    "rho": 2 * np.pi * (xm - xa) * volts / 1000.0,
                    "m": 6.0 + xa / 100.0,
                    "y": 1.0,
                }
            )
    return rows


def remeasured(row, *, factor=1.04, shift=0.1):
    """The same quadripole measured again; the crew relabelled the profile and dropped the topography."""

    return {
        **row,
        "vp_mv": row["vp_mv"] * factor,
        "m": row["m"] + shift,
        "q": 0.3,
        "y": 11.0,
        "z_a": 0.0,
        "z_m": 0.0,
    }


def station_folder(root, line_id, chainages=REPEAT_CHAINAGES):
    """A line folder holding only its station workbook."""

    folder = root / line_id
    folder.mkdir(parents=True)
    pd.DataFrame(
        {
            "Station": chainages,
            "X": 600_000.0 + chainages,
            "Y": 5_000_000.0 + 0.0 * chainages,
            "Z": 1000.0 + 0.0 * chainages,
        }
    ).to_excel(folder / f"{line_id}_point.xlsx", index=False)
    return folder


def _write_line(folder: Path, line_id: str = "ZN-T1", *, with_image: bool = True) -> Path:
    """A delivery in the contractor's shape: readings, stations, topography, receiver file, image."""

    folder.mkdir(parents=True, exist_ok=True)
    stations = pd.DataFrame(
        {
            "Station": np.arange(-100.0, 401.0, 50.0),
            "X": 600_000.0 + np.arange(-100.0, 401.0, 50.0),  # the line runs due east
            "Y": 5_000_000.0 + np.zeros(11),
            "Z": 1000.0 + np.arange(11) * 2.0,  # ground rises 2 m per station eastward
        }
    )
    stations.to_excel(folder / f"{line_id}_point.xlsx", index=False)
    rows = []
    for level, depth in enumerate((12.5, 25.0, 37.5, 50.0), start=1):
        for x in np.arange(-75.0 + 25.0 * level, 376.0 - 25.0 * level, 50.0):
            ground = 1000.0 + (x + 100.0) / 50.0 * 2.0
            rows.append(
                {
                    "X": x,
                    "Y": round(ground - depth, 2),
                    "Resistivity": 100.0 + 10.0 * level + x / 10.0,
                    "Conductivity": 1.0 / (100.0 + 10.0 * level + x / 10.0),
                    "I.P.": 2.0 + 0.5 * level,
                }
            )
    pd.DataFrame(rows).to_excel(folder / f"{line_id}_data.xlsx", index=False)
    (folder / f"{line_id}_topo.txt").write_text("#,X,Y,Z\n1,-100.00,1.00,1000\n", encoding="utf-8")
    (folder / f"{line_id}.bin").write_bytes(
        b"\x02\x00\x00\x80\x08 Elrec Pro \x00at 9/6/2026 8:49:51 PM\x00" + bytes(64)
    )
    if with_image:
        from PIL import Image

        Image.new("RGB", (40, 20), (200, 30, 30)).save(folder / f"{line_id}_res2d.jpg")
    return folder


def _write_ip3d_scope(root: Path, metadata: dict, *, doi_value: float) -> Path:
    import pyvista as pv

    scope = root / "inversion" / "IP_3D"
    scope.mkdir(parents=True)
    grid = pv.ImageData(
        dimensions=(9, 9, 5), spacing=(25.0, 25.0, 25.0), origin=(600_000.0, 5_000_000.0, 600.0)
    )
    centres = np.asarray(grid.cell_centers().points, dtype=float)
    i, j, k = (np.floor((centres[:, a] - grid.origin[a]) / 25.0).astype(int) for a in range(3))
    # One chargeable block of 32 cells, an eighth of the model, so the 90th-percentile level
    # falls inside it and the table contours one body.
    hot = (i >= 2) & (i < 6) & (j >= 2) & (j < 6) & (k >= 1) & (k < 3)
    values = 1.0 + 0.01 * np.arange(len(centres))
    values[hot] = 10.0 + 0.01 * np.arange(int(hot.sum()))
    grid.cell_data["chargeability_mv_v"] = values
    grid.cell_data["depth_below_surface_m"] = 700.0 - centres[:, 2]
    grid.cell_data["sensitivity"] = np.ones(len(centres))
    grid.cell_data["doi_index"] = np.full(len(centres), doi_value)
    grid.cell_data["in_core"] = np.ones(len(centres))
    grid.cast_to_unstructured_grid().save(str(scope / "IP_3D_Chargeability_Model_v01.vtu"))
    (scope / "IP_3D_Inversion_Metadata_v01.json").write_text(
        json.dumps(
            {
                **metadata,
                "depth_core_m": 300.0,
                "lines": [{"line_id": "T1"}],
                "chargeable_threshold_mv_v": 5.0,
            }
        ),
        encoding="utf-8",
    )
    return root


def _section(*, slope: float = 0.0, recorded_depth: bool = True):
    cells = pd.DataFrame(
        {
            "along_m": [0.0, 0.0, 100.0, 100.0],
            "elevation_m": [95.0, 75.0, 95.0 + slope, 75.0 + slope],
            "depth_m": [5.0, 25.0, 5.0, 25.0],
            "cell_m": [10.0] * 4,
            "resistivity_ohm_m": [100.0, 200.0, 100.0, 200.0],
            "chargeability_mv_v": [1.0, 10.0, 1.0, 10.0],
        }
    )
    if not recorded_depth:
        cells = cells.drop(columns="depth_m")
    readings = pd.DataFrame(
        {
            "pseudo_x_m": [25.0, 75.0],
            "pseudo_depth_m": [10.0, 10.0],
            "rho_a_ohm_m": [100.0, 200.0],
            "rho_a_predicted_ohm_m": [100.0, 200.0],
            "dc_normalised_residual": [0.0, 0.0],
            "m_mv_v": [1.0, 10.0],
            "m_predicted_mv_v": [1.0, 10.0],
            "ip_normalised_residual": [0.0, 0.0],
        }
    )
    zones = pd.DataFrame(
        {
            "along_from_m": [0.0],
            "along_to_m": [100.0],
            "depth_from_m": [10.0],
            "depth_to_m": [20.0],
        }
    )
    line = LineInversion("L1", "pole-pole", readings, cells, zones, {})
    stations = pd.DataFrame(
        {
            "line_id": ["L1", "L1"],
            "station_m": [0.0, 100.0],
            "easting": [500_000.0, 500_100.0],
            "northing": [5_000_000.0, 5_000_000.0],
            "elevation_m": [120.0, 120.0 + slope],
        }
    )
    return IpInversionSupport((line,)), stations
