"""DC/IP inversion of an acquired line: the receiver file, the 2.5-D inversion, the products."""

from __future__ import annotations

import json
import math
import struct

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core import ip_inversion

EPSG = 32649
REMOTE = 99999.9921875


def _write_bin(path, readings):
    """An IRIS binary with the layout the reader expects (version 2, moretmeasure 3)."""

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
            240.0,
            1,
            0,
            r["x_a"],
            r["x_b"],
            r["x_m"],
            r["x_n"],
            0.0,
            0.0,
            0.0,
            0.0,
            r["z_a"],
            0.0,
            r["z_m"],
            0.0,
            5.0,
            r["vp_mv"],
            r["iab_ma"],
            r["rho"],
            r["m"],
            0.1,
            *([80.0] * 20),
            *([r["m"] / 4.0] * 20),
        )
        body += struct.pack(
            "<B B H 12s f f f f", 1, 0, 7, b"ZN-L1.bin\x00\x00\x00", 49.2, 113.5, 4.0, 0.0
        )
        body += struct.pack("<f f f f", 400.0, 12.6, 12.4, 21.0)
        body += struct.pack("<2f", 0.0, 0.0)
    path.write_bytes(header + bytes(body))


def test_receiver_file_is_read_as_the_instrument_stored_it(tmp_path):
    readings = [
        {
            "x_a": -50.0,
            "x_b": REMOTE,
            "x_m": 0.0,
            "x_n": REMOTE,
            "z_a": 850.0,
            "z_m": 851.0,
            "vp_mv": 1200.0,
            "iab_ma": 3000.0,
            "rho": 125.66,
            "m": 4.5,
        },
        {
            "x_a": -50.0,
            "x_b": REMOTE,
            "x_m": 50.0,
            "x_n": REMOTE,
            "z_a": 850.0,
            "z_m": 852.0,
            "vp_mv": 600.0,
            "iab_ma": 3000.0,
            "rho": 125.66,
            "m": 5.5,
        },
        {
            "x_a": 0.0,
            "x_b": REMOTE,
            "x_m": 50.0,
            "x_n": REMOTE,
            "z_a": 851.0,
            "z_m": 852.0,
            "vp_mv": 900.0,
            "iab_ma": 2000.0,
            "rho": 141.4,
            "m": 6.0,
        },
    ]
    path = tmp_path / "ZN-L1.bin"
    _write_bin(path, readings)
    metadata, frame = ip_inversion.read_elrec_bin(path)
    assert metadata["instrument"] == "Elrec Pro" and metadata["acquired"] == "9/6/2026 8:49:51 PM"
    assert len(frame) == 3 and frame["remote_b"].all() and frame["remote_n"].all()
    assert frame["r_ohm"].tolist() == pytest.approx([0.4, 0.2, 0.45])
    assert frame["m_mv_v"].tolist() == [4.5, 5.5, 6.0] and frame["stacks"].tolist() == [4.0] * 3
    assert json.loads(frame["window_m_mv_v"].iloc[0]) == [1.125] * 20
    assert frame["vab_v"].tolist() == [400.0] * 3 and frame["measurement_num"].tolist() == [7] * 3
    assert ip_inversion.classify_array(frame) == "pole-pole"
    # Pole-pole geometric factor is 2 pi a (a slight elevation difference makes it a little larger).
    k = ip_inversion.geometric_factor(frame)
    assert k[0] == pytest.approx(2 * math.pi * math.hypot(50.0, 1.0), rel=1e-6)
    x, depth = ip_inversion.pseudo_positions(frame)
    assert x.tolist() == [-25.0, 0.0, 25.0] and depth.tolist() == pytest.approx([17.5, 35.0, 17.5])
    with pytest.raises(ValueError):
        ip_inversion.read_elrec_bin(tmp_path / "short.bin") if (tmp_path / "short.bin").write_bytes(
            b"xx"
        ) else None


def _synthetic_line(tmp_path):
    """Forward-modelled pole-pole readings over a chargeable, conductive block, as a receiver file."""

    from discretize import TreeMesh
    from discretize.utils import active_from_xyz, refine_tree_xyz
    from simpeg import maps
    from simpeg.electromagnetics.static import induced_polarization as ip
    from simpeg.electromagnetics.static import resistivity as dc

    xe = np.arange(0.0, 400.1, 25.0)
    topo_x = np.arange(-800.0, 1200.1, 25.0)
    topo_z = 800.0 + 3.0 * np.sin(topo_x / 120.0)
    topo = np.c_[topo_x, topo_z]
    ze = np.interp(xe, topo_x, topo_z)
    sources = []
    pairs = []
    for i, xa in enumerate(xe):
        locs = [(j, np.r_[xe[j], ze[j]]) for j in range(i + 1, len(xe)) if xe[j] - xa <= 150.0]
        if not locs:
            continue
        rx = dc.receivers.Pole(np.array([loc for _j, loc in locs]), data_type="volt")
        sources.append(dc.sources.Pole([rx], np.r_[xa, ze[i]]))
        pairs.extend((i, j) for j, _loc in locs)
    survey = dc.Survey(sources)
    mesh = TreeMesh(
        [[(6.25, 256)], [(6.25, 128)]], origin=[-600.0, 800.0 - 700.0], diagonal_balance=True
    )
    mesh = refine_tree_xyz(mesh, topo, octree_levels=[2, 2, 2], method="surface", finalize=False)
    mesh = refine_tree_xyz(
        mesh, np.c_[xe, ze], octree_levels=[4, 4], method="radial", finalize=False
    )
    mesh.finalize()
    active = active_from_xyz(mesh, topo)
    survey.drape_electrodes_on_topography(mesh, active, option="top")
    cc = mesh.cell_centers
    sigma = np.full(mesh.nC, 1.0 / 200.0)
    block = (cc[:, 0] > 150) & (cc[:, 0] < 250) & (cc[:, 1] > 740) & (cc[:, 1] < 780)
    sigma[block] = 1.0 / 40.0
    sigma[~active] = 1e-8
    eta = np.zeros(mesh.nC)
    eta[block] = 0.08
    volts = dc.Simulation2DNodal(mesh, survey=survey, sigmaMap=maps.IdentityMap(mesh)).dpred(sigma)
    ip_sources = [
        ip.sources.Pole(
            [
                ip.receivers.Pole(rx.locations, data_type="apparent_chargeability")
                for rx in src.receiver_list
            ],
            src.location,
        )
        for src in survey.source_list
    ]
    eta_a = ip.Simulation2DNodal(
        mesh, survey=ip.Survey(ip_sources), sigma=sigma, etaMap=maps.IdentityMap(mesh)
    ).dpred(eta)
    rng = np.random.default_rng(4)
    volts = volts * (1 + 0.02 * rng.standard_normal(volts.size))
    eta_a = eta_a + 0.0005 * rng.standard_normal(eta_a.size)
    readings = []
    for (i, j), v, m in zip(pairs, volts, eta_a, strict=True):
        readings.append(
            {
                "x_a": xe[i],
                "x_b": REMOTE,
                "x_m": xe[j],
                "x_n": REMOTE,
                "z_a": ze[i],
                "z_m": ze[j],
                "vp_mv": float(v * 1000.0),
                "iab_ma": 1000.0,
                "rho": float(2 * math.pi * (xe[j] - xe[i]) * v),
                "m": float(m * 1000.0),
            }
        )
    folder = tmp_path / "IP"
    folder.mkdir()
    _write_bin(folder / "T1.bin", readings)
    return folder, xe, ze, topo


@pytest.fixture(scope="module")
def inverted(tmp_path_factory):
    import geopandas as gpd
    from shapely.geometry import LineString, Point

    tmp_path = tmp_path_factory.mktemp("ipinv")
    folder, xe, ze, _topo = _synthetic_line(tmp_path)
    stations = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "line_id": "T1",
            "station_m": xe,
            "easting": 600_000.0 + xe,
            "northing": 5_000_000.0 + 0.0 * xe,
            "elevation_m": ze,
        },
        geometry=[Point(600_000.0 + x, 5_000_000.0) for x in xe],
        crs=f"EPSG:{EPSG}",
    )
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_id": ["T1"], "electrode_spacing_m": [25.0], "source_folder": [str(folder)]},
        geometry=[LineString([(600_000.0, 5_000_000.0), (600_400.0, 5_000_000.0)])],
        crs=f"EPSG:{EPSG}",
    )
    support = type("Support", (), {"lines": lines, "stations": stations})()
    out = tmp_path / "deliverables"
    out.mkdir()
    settings = ip_inversion.InversionSettings(padding_m=400.0, max_iterations=10, min_depth_m=120.0)
    result = ip_inversion.invert_delivered_lines(
        support, out, data_prefix="XV_Test", target_epsg=EPSG, settings=settings
    )
    return result, out, stations


def test_inversion_recovers_the_chargeable_block_and_writes_its_products(inverted):
    import fiona
    import geopandas as gpd

    from mining_pipeline.core.ip.model_support import electrical_model_support

    result, out, _stations = inverted
    assert result is not None and len(result.lines) == 1
    line = result.lines[0]
    assert line.array == "pole-pole" and line.metadata["readings"] == len(line.readings)
    assert (
        line.metadata["dc"]["normalised_rms"] < 1.6 and line.metadata["ip"]["normalised_rms"] < 2.5
    )
    cells = line.cells
    assert {
        "along_m",
        "elevation_m",
        "resistivity_ohm_m",
        "chargeability_mv_v",
        "doi_index",
        "easting",
        "northing",
    } <= set(cells.columns)
    for quantity in ("dc", "ip"):
        index = cells[f"doi_{quantity}_index"]
        if line.metadata["depth_of_investigation"][quantity]["usable"]:
            assert index.between(0, 1).all()
        else:
            assert index.isna().all()
    # The conductive, chargeable block sits under chainage 150-250 m: that is where the model is
    # most conductive and most chargeable within the depth of investigation.
    constrained = cells[cells["depth_m"] > 15.0]
    hottest = constrained.sort_values("chargeability_mv_v", ascending=False).head(10)
    assert 120.0 <= hottest["along_m"].median() <= 280.0
    most_conductive = constrained.sort_values("resistivity_ohm_m").head(10)
    assert 120.0 <= most_conductive["along_m"].median() <= 280.0
    assert float(constrained["resistivity_ohm_m"].median()) > float(
        most_conductive["resistivity_ohm_m"].median()
    )
    assert len(line.zones) >= 1 and line.zones.iloc[0]["zone_id"].startswith("T1-IP")
    support = electrical_model_support(line.metadata)
    assert line.metadata["model_support"] == support.fields()
    assert set(line.zones["decision_use"]) == {support.decision_use}
    line_layer = gpd.read_file(result.geopackage, layer="ip_inversion_line")
    assert line_layer.loc[0, "decision_use"] == support.decision_use
    assert line_layer.loc[0, "fit_status"] == support.fit_status
    assert {p.name for p in result.outputs} == {
        "XV_Test_Phase11_IP_Inversion_T1_Model_v01.parquet",
        "XV_Test_Phase11_IP_Inversion_T1_Data_v01.parquet",
        "XV_Test_Phase11_IP_Inversion_T1_QC_v01.parquet",
        "XV_Test_Phase11_IP_Inversion_T1_Metadata_v01.json",
        "IP_Collection.json",
        "XV_Test_Phase11_IP_Inversion_v01.gpkg",
    }
    assert set(fiona.listlayers(result.geopackage)) == {
        "ip_inversion_line",
        "ip_chargeable_zone",
        "ip_model_cell",
    }
    loaded = ip_inversion.load_ip_inversion(out, "XV_Test")
    assert (
        loaded is not None
        and loaded.lines[0].line_id == "T1"
        and len(loaded.lines[0].cells) == len(cells)
    )
    assert len(loaded.lines[0].zones) == len(line.zones)
    assert set(loaded.outputs) == set(result.outputs)
    assert len(loaded.lines[0].qc_readings) == len(line.qc_readings)
    assert ip_inversion.load_ip_inversion(out, "nobody") is None
    history = line.metadata["dc"]["history"]
    assert len(history["phi_d"]) == line.metadata["dc"]["iterations"] >= 1


def test_sheets_project_layers_and_proposal_columns_read_the_inversion(inverted):
    import geopandas as gpd
    from shapely.geometry import Point

    from mining_pipeline.core.ip.model_support import electrical_model_support
    from mining_pipeline.products import magnetic_atlas_qc as qc
    from mining_pipeline.products import magnetic_followup, pdf_map
    from mining_pipeline.products import magnetics as magnetic_products

    result, out, stations = inverted
    pages = qc.ip_inversion_pages(result, "test | run", 5, stations=stations)
    assert len(pages) == 2
    assert r"IP inversion QC: line T1 \(pole-pole" in pages[0].content  # PDF escapes parentheses
    assert "IP inversion models: line T1" in pages[1].content
    assert {"Sec0", "Sec1"} <= set(pages[1].images) and len(pages[0].images) == 6
    pdf = pdf_map.write_pdf_document(out / "ip.pdf", pages, page_width=842.0, page_height=595.0)
    assert b"/Count 2" in pdf.read_bytes()
    assert qc.ip_inversion_pages(None, "s", 1) == []

    layers = magnetic_products._ip_inversion_qgis_layers(out / "p.qgz", out, "XV_Test")
    # Named per line, so the layer panel says which line a section belongs to.
    assert [layer.name for layer in layers] == [
        "T1 - inverted IP line (fit)",
        "T1 - chargeable zone (inverted; inspect DOI support)",
        "T1 - IP model cell (resistivity, chargeability, DOI)",
    ]
    assert all(layer.subset_string == "\"line_id\" = 'T1'" for layer in layers)
    assert all(layer.group == magnetic_products.IP_INVERSION_GROUP for layer in layers)
    assert magnetic_products._ip_inversion_qgis_layers(out / "p.qgz", out / "none", "x") == ()

    zone = result.lines[0].zones.iloc[0]
    collars = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"drill_hole_id": ["MSC-01", "MSC-02"], "priority": [1, 2]},
        geometry=[Point(zone["easting"] + 40.0, zone["northing"]), Point(650_000.0, 5_000_000.0)],
        crs=f"EPSG:{EPSG}",
    )
    tagged = magnetic_followup._with_nearest_ip_zone(collars, result)
    assert list(tagged.columns)[:5] == [
        "drill_hole_id",
        "nearest_ip_zone",
        "nearest_ip_zone_distance_m",
        "nearest_ip_zone_depth_m",
        "nearest_ip_zone_mv_v",
    ]
    assert tagged.iloc[1]["nearest_ip_zone"] == ""
    notes = magnetic_followup._ip_zone_notes(tagged, None)
    # Ten iterations is a short fixture; whether it reaches the fit target decides whether its
    # zone may be cited beside a collar. Both outcomes are checked against the line's own record.
    if electrical_model_support(result.lines[0].metadata).eligible:
        assert tagged.iloc[0]["nearest_ip_zone"] == zone["zone_id"] and tagged.iloc[0][
            "nearest_ip_zone_distance_m"
        ] == pytest.approx(40.0, abs=0.2)
        assert len(notes) == 1 and notes[0].startswith(
            "scout hole MSC-01: inverted chargeable zone"
        )
        assert magnetic_followup._ip_support_notes(result) == []
    else:
        assert tagged.iloc[0]["nearest_ip_zone"] == "" and notes == []
        assert magnetic_followup._ip_support_notes(result)[0].startswith(
            "IP line T1 not used for proposals"
        )


def test_chargeable_zones_group_contiguous_columns_inside_the_doi():
    along = np.arange(0, 300, 10)
    chargeability = np.full(len(along), 2.0)
    chargeability[2:5] = [12.0, 15.0, 14.0]  # three adjacent hot columns at 20-40 m
    chargeability[10] = 20.0  # hotter still, but outside the depth of investigation
    doi = np.full(len(along), 0.1)
    doi[10] = 0.9
    cells = pd.DataFrame(
        {
            "line_id": "L",
            "along_m": along,
            "depth_m": 20.0,
            "cell_m": 10.0,
            "chargeability_mv_v": chargeability,
            "resistivity_ohm_m": 100.0,
            "doi_index": doi,
        }
    )
    zones, threshold = ip_inversion.chargeable_zones(
        cells, ip_inversion.InversionSettings(chargeable_min_mv_v=8.0)
    )
    assert threshold == 8.0  # the P90 of a mostly quiet line sits below the floor
    assert len(zones) == 1  # the 20 mV/V cell outside the DOI does not count
    zone = zones.iloc[0]
    assert (zone["along_from_m"], zone["along_to_m"]) == (15.0, 45.0)
    assert zone["chargeability_max_mv_v"] == 15.0 and zone["cells"] == 3
    empty, _t = ip_inversion.chargeable_zones(cells.iloc[:0])
    assert empty.empty


def test_the_chargeability_error_model_is_per_datum_and_never_below_its_floor():
    """One number for the whole line cannot tell a quiet reading from a noisy one.

    The receiver reports a stacking repeatability `q` per reading. On ZN-L1 a flat 10% + 1 mV/V
    was twenty times the median q, so the inversion reached target misfit on its first
    Gauss-Newton step and returned the most heavily damped model that fits. q is now the
    per-datum term - but only above a floor, because geometry, electrode contact and the 2.5-D
    approximation are not in it.
    """

    import numpy as np
    import pandas as pd

    from mining_pipeline.core.ip_inversion import InversionSettings, _ip_standard_deviation

    settings = InversionSettings()
    assert settings.ip_relative_error == 0.03 and settings.ip_noise_floor_mv_v == 0.2

    frame = pd.DataFrame({"q": [0.008, 0.079, 0.588, np.nan], "q_unit": "mV/V"})
    eta = np.array([0.004, 0.008228, 0.01205, 0.008])  # mV/V / 1000

    std = _ip_standard_deviation(frame, eta, settings)

    # A quiet reading sits on the floor; a noisy one is weighted down by its own q.
    assert std[0] == pytest.approx(0.03 * 0.004 + 0.0002)
    assert std[1] == pytest.approx(0.03 * 0.008228 + 0.0002)
    assert std[2] == pytest.approx(0.03 * 0.01205 + 0.000588)
    # A missing q falls back to the floor rather than to zero uncertainty.
    assert std[3] == pytest.approx(0.03 * 0.008 + 0.0002)
    assert np.all(std >= 0.0002)

    # And the whole point: the median is far below the flat model it replaces.
    flat = 0.10 * np.abs(eta) + 0.001
    assert np.median(std) < np.median(flat) / 2

    # A line whose file carried no q column still inverts, at the floor.
    bare = _ip_standard_deviation(pd.DataFrame({"x": [1, 2, 3, 4]}), eta, settings)
    assert np.all(bare == 0.03 * np.abs(eta) + 0.0002)


def test_decay_diagnostics_separate_a_real_decay_from_coupling():
    """The integrated chargeability cannot tell a body from a cable fault; the curve can.

    A chargeability of 5 mV/V reads the same whether it came from a curve that fell from 10
    to 2 or from one that sat flat at 5, and only the first is a polarisable body.
    """

    import json

    import pandas as pd

    from mining_pipeline.core import ip_inversion

    falling = [10.0 - 0.4 * i for i in range(20)]
    rising = [2.0 + 0.4 * i for i in range(20)]
    negative = [5.0] * 19 + [-1.0]
    frame = pd.DataFrame(
        {
            "reading": [1, 2, 3],
            "window_m_mv_v": [json.dumps(falling), json.dumps(rising), json.dumps(negative)],
        }
    )

    q = ip_inversion.decay_diagnostics(frame).set_index("reading")

    assert bool(q.loc[1, "physical"])
    assert q.loc[1, "monotone_fraction"] == 1.0
    assert q.loc[1, "decay_ratio"] > 1.0
    # A curve that ends higher than it began is disqualified however smooth it is.
    assert not bool(q.loc[2, "physical"])
    assert bool(q.loc[2, "rises"])
    assert q.loc[2, "monotone_fraction"] == 0.0
    # So is one that goes negative, which no polarisable ground does.
    assert not bool(q.loc[3, "physical"])
    assert bool(q.loc[3, "has_negative_window"])


def test_decay_diagnostics_read_windows_after_a_parquet_round_trip():
    """``read_elrec_bin`` serialises the windows as JSON so the frame stays writable."""

    import pandas as pd

    from mining_pipeline.core import ip_inversion

    curve = [8.0, 6.0, 5.0, 4.0, 3.0, 2.0]
    as_text = pd.DataFrame({"reading": [1], "window_m_mv_v": ["[8.0,6.0,5.0,4.0,3.0,2.0]"]})
    as_list = pd.DataFrame({"reading": [1], "window_m_mv_v": [curve]})

    text = ip_inversion.decay_diagnostics(as_text)
    native = ip_inversion.decay_diagnostics(as_list)

    assert text["windows"].tolist() == native["windows"].tolist() == [6]
    assert bool(text.loc[0, "physical"]) and bool(native.loc[0, "physical"])
    assert text.loc[0, "decay_ratio"] == pytest.approx(native.loc[0, "decay_ratio"])


def test_decay_diagnostics_on_a_frame_without_windows_is_empty_not_an_error():
    import pandas as pd

    from mining_pipeline.core import ip_inversion

    assert ip_inversion.decay_diagnostics(pd.DataFrame({"reading": [1]})).empty


def test_one_blank_window_cell_does_not_cost_the_whole_file_its_qc():
    """The reviewer's case: a ragged stack lost the diagnostic for every other reading."""

    import json

    import pandas as pd

    from mining_pipeline.core import ip_inversion

    frame = pd.DataFrame(
        {
            "reading": [1, 2, 3],
            "window_m_mv_v": [
                json.dumps([10.0 - 0.4 * i for i in range(20)]),
                None,  # what a blank cell or malformed JSON parses to
                json.dumps([9.0 - 0.3 * i for i in range(20)]),
            ],
        }
    )

    q = ip_inversion.decay_diagnostics(frame).set_index("reading")

    assert len(q) == 3
    assert bool(q.loc[1, "physical"]) and bool(q.loc[3, "physical"])
    # The unreadable one is reported as unassessable, not silently dropped.
    assert not bool(q.loc[2, "physical"])
    assert q.loc[2, "windows"] == 0


def test_a_short_curve_does_not_truncate_the_readings_beside_it():
    """Assessing every reading at the shortest length collapses real decays toward 1.0."""

    import json

    import pandas as pd

    from mining_pipeline.core import ip_inversion

    full = [10.0, 9.0, 8.0, 7.0, 6.0, 5.0, 4.0, 3.0, 2.0, 1.0]
    frame = pd.DataFrame(
        {"reading": [1, 2], "window_m_mv_v": [json.dumps(full), json.dumps([5.0, 4.9])]}
    )

    q = ip_inversion.decay_diagnostics(frame).set_index("reading")

    assert q.loc[1, "windows"] == 10 and q.loc[2, "windows"] == 2
    # The long curve keeps its real decay instead of being cut to two windows.
    assert q.loc[1, "decay_ratio"] > 4.0
