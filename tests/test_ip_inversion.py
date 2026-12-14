"""DC/IP inversion of an acquired line: the receiver file, the 2.5-D inversion, the products."""

from __future__ import annotations

import json
import math
import re

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.ip import workflow
from mining_pipeline.core.ip.contracts import InversionSettings
from mining_pipeline.core.ip.geometry import classify_array, geometric_factor, pseudo_positions
from mining_pipeline.core.ip.inversion_2d import chargeable_zones
from mining_pipeline.core.ip.quality import decay_diagnostics
from mining_pipeline.core.ip.readers import read_elrec_bin
from tests.helpers.ip import REMOTE, _write_bin

EPSG = 32649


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
    metadata, frame = read_elrec_bin(path)
    assert metadata["instrument"] == "Elrec Pro" and metadata["acquired"] == "9/6/2026 8:49:51 PM"
    assert len(frame) == 3 and frame["remote_b"].all() and frame["remote_n"].all()
    assert frame["r_ohm"].tolist() == pytest.approx([0.4, 0.2, 0.45])
    assert frame["m_mv_v"].tolist() == [4.5, 5.5, 6.0] and frame["stacks"].tolist() == [4.0] * 3
    assert json.loads(frame["window_m_mv_v"].iloc[0]) == [1.125] * 20
    assert frame["vab_v"].tolist() == [400.0] * 3 and frame["measurement_num"].tolist() == [7] * 3
    assert classify_array(frame) == "pole-pole"
    # Pole-pole geometric factor is 2 pi a (a slight elevation difference makes it a little larger).
    k = geometric_factor(frame)
    assert k[0] == pytest.approx(2 * math.pi * math.hypot(50.0, 1.0), rel=1e-6)
    x, depth = pseudo_positions(frame)
    assert x.tolist() == [-25.0, 0.0, 25.0] and depth.tolist() == pytest.approx([17.5, 35.0, 17.5])
    with pytest.raises(ValueError):
        read_elrec_bin(tmp_path / "short.bin") if (tmp_path / "short.bin").write_bytes(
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
    survey.drape_electrodes_on_topography(
        mesh, active, topo_cell_cutoff="top", shift_horizontal=False
    )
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
    settings = InversionSettings(padding_m=400.0, max_iterations=10, min_depth_m=120.0)
    result = workflow.invert_delivered_lines(
        support, out, data_prefix="XV_Test", target_epsg=EPSG, settings=settings,
        vertical_datum="EGM2008",
    )  # fmt: skip
    return result, out, stations


def test_inversion_recovers_the_chargeable_block_and_writes_its_products(inverted):
    import geopandas as gpd

    from mining_pipeline.core.ip.model_support import electrical_model_support
    from mining_pipeline.core.spatial import vector_io

    result, out, stations = inverted
    assert result is not None and len(result.lines) == 1
    line = result.lines[0]
    assert line.array == "pole-pole" and line.metadata["readings"] == len(line.readings)
    # The section names what its heights are measured from, and compares each electrode's
    # station height with the ground it stood on, here the stations' own (no DEM).
    assert line.metadata["vertical_datum"] == "EGM2008"
    heights = line.metadata["electrode_heights"]
    assert heights["state"] == "compared" and heights["used_vertical_datum"] == "EGM2008"
    assert heights["electrodes"] == len(stations) and heights["max_abs_difference_m"] < 0.5
    assert (
        line.metadata["dc"]["normalised_rms"] < 1.6 and line.metadata["ip"]["normalised_rms"] < 2.5
    )
    # The repetition record reads the fit's own residuals: as fitted it is the fit's misfit.
    for fit in ("dc", "ip"):
        repeated = line.metadata["repetition"][fit]
        assert repeated["readings"] > 0 and repeated["quadripoles"] <= repeated["readings"]
        assert repeated["objective_normalised_rms"] == pytest.approx(
            line.metadata[fit]["objective_normalised_rms"], rel=1e-9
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
    # Each quantity is judged against its reference pair where the pair is usable, else against
    # its sensitivity DOI, which every run writes and the record names.
    doi = line.metadata["depth_of_investigation"]
    for quantity in ("dc", "ip"):
        index = cells[f"doi_{quantity}_index"]
        sensitivity = cells[f"sensitivity_doi_{quantity}_index"]
        assert index.between(0, 1).all() and sensitivity.between(0, 1).all()
        assert doi["sensitivity"][quantity]["status"] == "ESTIMATED"
        if doi[quantity]["usable"]:
            assert doi["basis"][quantity] == "reference_pair"
            assert set(doi["agreement"][quantity]) >= {"agreeing_fraction"}
        else:
            assert doi["basis"][quantity] == "sensitivity"
            assert index.equals(sensitivity)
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
    assert set(vector_io.layer_names(result.geopackage)) == {
        "ip_inversion_line",
        "ip_chargeable_zone",
        "ip_model_cell",
        "ip_depth_strip",
    }
    loaded = workflow.load_ip_inversion(out, "XV_Test")
    assert (
        loaded is not None
        and loaded.lines[0].line_id == "T1"
        and len(loaded.lines[0].cells) == len(cells)
    )
    assert len(loaded.lines[0].zones) == len(line.zones)
    assert set(loaded.outputs) == set(result.outputs)
    assert len(loaded.lines[0].qc_readings) == len(line.qc_readings)
    assert workflow.load_ip_inversion(out, "nobody") is None
    history = line.metadata["dc"]["history"]
    assert len(history["phi_d"]) == line.metadata["dc"]["iterations"] >= 1
    # The resistivity fit is the one converged at the trade-off that puts it at its target: the
    # cooling that found the trade-off first crossed the target somewhere under it.
    search = line.metadata["dc"]["trade_off"]
    assert search["rule"] == "landed_at_target" and search["reached"]
    assert search["cooled_normalised_rms"] <= 1.0 and len(search["cooled"]["phi_d"]) >= 1
    assert line.metadata["dc"]["objective_normalised_rms"] == pytest.approx(1.0, abs=0.05)
    assert line.metadata["dc"]["beta"] == pytest.approx(search["beta"])


def test_each_section_carries_conductivity_scaled_quantities_and_a_class(inverted):
    from mining_pipeline.core.ip.section_products import IP_CLASSES, doi_constrained

    result, _out, _stations = inverted
    line = result.lines[0]
    cells = line.cells
    np.testing.assert_allclose(
        cells["normalized_chargeability_ms_m"],
        cells["chargeability_mv_v"] / cells["resistivity_ohm_m"],
    )
    np.testing.assert_allclose(
        cells["metal_factor"], 1000.0 * cells["normalized_chargeability_ms_m"]
    )
    derived = line.metadata["derived_quantities"]
    assert derived["normalized_chargeability"]["unit"] == "mS/m"
    assert "Slater" in derived["normalized_chargeability"]["reference"]
    assert "Conventions differ" in derived["metal_factor"]["conventions"]

    record = line.metadata["class_section"]
    threshold = record["chargeable_threshold_mv_v"]
    zones = line.metadata["chargeable_zones"]
    assert threshold == zones["threshold_mv_v"]
    # The section records the definition its chargeability was measured under and the floor of
    # that definition its threshold kept to.
    assert zones["definition"] == line.metadata["chargeability_definition"][0]["label"]
    assert zones["floor_mv_v"] == InversionSettings().chargeable_floor(zones["definition"])
    assert threshold >= zones["floor_mv_v"]
    assert record["weakly_chargeable_threshold_mv_v"] == pytest.approx(threshold / 2)
    settings = InversionSettings()
    # The split is the area-weighted median resistivity inside this run's resistivity DOI.
    inside = doi_constrained(cells, settings.doi_threshold, quantities=("dc",))
    values = cells.loc[inside, "resistivity_ohm_m"].to_numpy()
    weights = cells.loc[inside, "cell_m"].to_numpy() ** 2
    order = np.argsort(values)
    cumulative = np.cumsum(weights[order])
    expected = values[order][np.searchsorted(cumulative, cumulative[-1] / 2)]
    split = record["resistivity_split_ohm_m"]
    assert split == pytest.approx(expected) and record["resistivity_split_lines"] == ["T1"]
    assert set(cells["ip_class"]) <= {key for key, _label in IP_CLASSES}
    assert sum(record["cells"].values()) == len(cells)
    constrained = doi_constrained(cells, settings.doi_threshold)
    assert (cells.loc[~constrained, "ip_class"] == "unconstrained").all()
    chargeable = constrained & (cells["chargeability_mv_v"] >= threshold)
    assert (
        cells.loc[chargeable & (cells["resistivity_ohm_m"] < split), "ip_class"]
        == "chargeable_conductive"
    ).all()


def test_depth_strips_carry_the_cell_the_cut_passes_through(inverted):
    import geopandas as gpd

    result, _out, stations = inverted
    cells = result.lines[0].cells
    strips = gpd.read_file(result.geopackage, layer="ip_depth_strip")
    assert strips.crs.to_epsg() == EPSG and set(strips.geom_type) == {"LineString"}
    depth_core = result.lines[0].metadata["mesh"]["depth_m"]
    assert set(strips["depth_m"]) == {d for d in (50.0, 100.0, 150.0, 200.0) if d < depth_core}
    start, end = float(stations["station_m"].min()), float(stations["station_m"].max())
    for _depth, strip in strips.groupby("depth_m"):
        strip = strip.sort_values("along_from_m")
        # The strips of one depth tile the line, end to end, without gaps or overlaps.
        assert strip["along_from_m"].iloc[0] == pytest.approx(start)
        assert strip["along_to_m"].iloc[-1] == pytest.approx(end)
        np.testing.assert_allclose(strip["along_from_m"].iloc[1:], strip["along_to_m"].iloc[:-1])
        for row in strip.itertuples():
            # Each strip holds the values of one model cell that the cut passes through.
            match = cells[
                np.isclose(cells["chargeability_mv_v"], row.chargeability_mv_v)
                & np.isclose(cells["resistivity_ohm_m"], row.resistivity_ohm_m)
            ]
            assert len(match) >= 1 and row.ip_class in set(match["ip_class"])
            middle = (row.along_from_m + row.along_to_m) / 2
            assert (np.abs(match["along_m"] - middle) <= match["cell_m"] / 2 + 1e-6).any()
            assert row.geometry.length == pytest.approx(row.along_to_m - row.along_from_m)


def test_sheets_and_project_layers_read_the_inversion(inverted):
    from mining_pipeline.products import inversion_figures as qc
    from mining_pipeline.products import magnetics as magnetic_products

    result, out, stations = inverted
    pages = qc.ip_inversion_pages(result, "test | run", 5, stations=stations)
    assert len(pages) == 2
    assert r"IP inversion QC: line T1 \(pole-pole" in pages[0].content  # PDF escapes parentheses
    assert "IP inversion models: line T1" in pages[1].content
    assert {"Sec0", "Sec1"} <= set(pages[1].images) and not pages[0].images
    # Each of the six pseudosections draws every reading as a mark of its own, at true scale.
    readings = len(result.lines[0].readings)
    marks = re.findall(r"^[-\d.]+ [-\d.]+ [-\d.]+ [-\d.]+ re$", pages[0].content, re.MULTILINE)
    assert len(marks) == 6 * readings
    assert pages[0].content.count("true scale, 1:") == 6
    assert qc.ip_inversion_pages(None, "s", 1) == []

    layers = magnetic_products._ip_inversion_qgis_layers(out / "p.qgz", out, "XV_Test")
    sections = [layer for layer in layers if layer.group == magnetic_products.IP_INVERSION_GROUP]
    strips = [layer for layer in layers if layer.group == magnetic_products.IP_STRIP_GROUP]
    assert len(sections) + len(strips) == len(layers)
    # Named per line, so the layer panel says which line a section belongs to.
    assert [layer.name for layer in sections] == [
        "T1 - inverted IP line (fit)",
        "T1 - chargeable zone (inverted; inspect DOI support)",
        "T1 - IP model cell (resistivity, chargeability, DOI)",
    ]
    assert all(layer.subset_string == "\"line_id\" = 'T1'" for layer in sections)
    assert "NC [%" in sections[2].map_tip and 'class [% "ip_class" %]' in sections[2].map_tip
    # The strips are plan maps: one depth per map, the class first, then each value ramp.
    assert [layer.name for layer in strips[:5]] == [
        "IP 50 m below surface - resistivity-chargeability class",
        "IP 50 m below surface - chargeability (mV/V)",
        "IP 50 m below surface - resistivity (ohm m)",
        "IP 50 m below surface - normalized chargeability (mS/m)",
        "IP 50 m below surface - metal factor (1000 (mV/V)/(ohm m))",
    ]
    assert {layer.subset_string for layer in strips} == {'"depth_m" = 50', '"depth_m" = 100'}
    assert [layer.name for layer in strips if layer.visible] == [
        "IP 100 m below surface - resistivity-chargeability class"
    ]
    class_style = strips[0].renderer_qml
    assert class_style is not None and 'attr="ip_class"' in class_style
    assert 'value="chargeable_conductive"' in class_style and "189,59,89" in class_style
    resistivity_style = strips[2].renderer_qml
    assert resistivity_style is not None and "graduatedSymbol" in resistivity_style
    # A strip's ramp is the graduated style every package draws, coloured as its sheet is.
    assert resistivity_style.count("<range ") == 12 and 'type="line"' in resistivity_style
    from mining_pipeline.products import qgis_project

    project = qgis_project.write_layered_qgz(
        out / "p.qgz", epsg=EPSG, title="IP", layers=list(layers)
    )
    written = {layer["name"] for layer in qgis_project.read_qgz_layers(project)}
    assert {layer.name for layer in layers} <= written
    assert magnetic_products._ip_inversion_qgis_layers(out / "p.qgz", out / "none", "x") == ()


def test_chargeable_zones_group_contiguous_columns_inside_the_doi():
    # 36 of the 39 cells inside the DOI are quiet, more than nine tenths of the line's area.
    along = np.arange(0, 400, 10)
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
    zones, threshold = chargeable_zones(cells, InversionSettings(chargeable_min_mv_v=8.0))
    assert threshold == 8.0  # the P90 of a mostly quiet line sits below the floor
    assert len(zones) == 1  # the 20 mV/V cell outside the DOI does not count
    zone = zones.iloc[0]
    assert (zone["along_from_m"], zone["along_to_m"]) == (15.0, 45.0)
    assert zone["chargeability_max_mv_v"] == 15.0 and zone["cells"] == 3
    empty, _t = chargeable_zones(cells.iloc[:0])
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

    from mining_pipeline.core.ip.quality import _ip_standard_deviation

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

    falling = [10.0 - 0.4 * i for i in range(20)]
    rising = [2.0 + 0.4 * i for i in range(20)]
    negative = [5.0] * 19 + [-1.0]
    frame = pd.DataFrame(
        {
            "reading": [1, 2, 3],
            "window_m_mv_v": [json.dumps(falling), json.dumps(rising), json.dumps(negative)],
        }
    )

    q = decay_diagnostics(frame).set_index("reading")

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

    curve = [8.0, 6.0, 5.0, 4.0, 3.0, 2.0]
    as_text = pd.DataFrame({"reading": [1], "window_m_mv_v": ["[8.0,6.0,5.0,4.0,3.0,2.0]"]})
    as_list = pd.DataFrame({"reading": [1], "window_m_mv_v": [curve]})

    text = decay_diagnostics(as_text)
    native = decay_diagnostics(as_list)

    assert text["windows"].tolist() == native["windows"].tolist() == [6]
    assert bool(text.loc[0, "physical"]) and bool(native.loc[0, "physical"])
    assert text.loc[0, "decay_ratio"] == pytest.approx(native.loc[0, "decay_ratio"])


def test_decay_diagnostics_on_a_frame_without_windows_is_empty_not_an_error():
    import pandas as pd

    assert decay_diagnostics(pd.DataFrame({"reading": [1]})).empty


def test_one_blank_window_cell_does_not_cost_the_whole_file_its_qc():
    """The reviewer's case: a ragged stack lost the diagnostic for every other reading."""

    import json

    import pandas as pd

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

    q = decay_diagnostics(frame).set_index("reading")

    assert len(q) == 3
    assert bool(q.loc[1, "physical"]) and bool(q.loc[3, "physical"])
    # The unreadable one is reported as unassessable, not silently dropped.
    assert not bool(q.loc[2, "physical"])
    assert q.loc[2, "windows"] == 0


def test_a_short_curve_does_not_truncate_the_readings_beside_it():
    """Assessing every reading at the shortest length collapses real decays toward 1.0."""

    import json

    import pandas as pd

    full = [10.0, 9.0, 8.0, 7.0, 6.0, 5.0, 4.0, 3.0, 2.0, 1.0]
    frame = pd.DataFrame(
        {"reading": [1, 2], "window_m_mv_v": [json.dumps(full), json.dumps([5.0, 4.9])]}
    )

    q = decay_diagnostics(frame).set_index("reading")

    assert q.loc[1, "windows"] == 10 and q.loc[2, "windows"] == 2
    # The long curve keeps its real decay instead of being cut to two windows.
    assert q.loc[1, "decay_ratio"] > 4.0


def test_a_stored_section_is_put_back_on_its_mesh_with_the_sensitivity_its_fit_used(inverted):
    from mining_pipeline.core.ip.body_response import cube_responses, line_sensitivity

    result, _out, _stations = inverted
    (model_path,) = (p for p in result.outputs if p.name.endswith("_Model_v01.parquet"))
    cells = pd.read_parquet(model_path)
    line = line_sensitivity(model_path)
    # Every written cell finds its own cell of the rebuilt mesh.
    assert line.matched == len(cells)
    # Apparent chargeability per unit chargeability: a uniform chargeability reads back itself.
    assert line.sensitivity.sum(axis=1) == pytest.approx(1.0, abs=1e-3)
    # With the written chargeability in the core (and its nearest written value outside it) the
    # rebuilt operator predicts what the fit predicted.
    from scipy.spatial import KDTree

    nearest = KDTree(cells[["along_m", "elevation_m"]].to_numpy(float)).query(line.centres)[1]
    predicted = line.sensitivity @ cells["chargeability_mv_v"].to_numpy(float)[nearest]
    recorded = line.readings["m_predicted_mv_v"].to_numpy(float)
    assert np.corrcoef(predicted, recorded)[0, 1] > 0.99
    # A cube far smaller than the section's endless strip sees less of the chargeable block.
    rows = np.flatnonzero((cells.along_m - 200.0).abs().lt(7.0) & (cells.depth_m.between(20, 60)))
    endless = cube_responses(line, rows[:1], size_m=1e7, offsets_m=[0.0])[0]
    compact = cube_responses(line, rows[:1], size_m=40.0, offsets_m=[0.0])[0]
    assert np.abs(compact).max() < np.abs(endless).max()


def test_a_line_read_farther_out_tests_only_the_new_offsets_and_matches_a_new_test(
    inverted, monkeypatch
):
    """A sensitivity variant that reads a section out to a farther lateral limit keeps the run's
    REML fit and the run's offsets, tests only the new offsets, and gets the numbers a test
    made from nothing gets, bit for bit."""

    from mining_pipeline.core.interpretation import body_detection
    from mining_pipeline.core.interpretation.body_test_cache import BodyTestCache
    from mining_pipeline.core.interpretation.body_tests import ip_line_test
    from mining_pipeline.core.ip import body_response

    result, _out, _stations = inverted
    (model_path,) = (p for p in result.outputs if p.name.endswith("_Model_v01.parquet"))
    fits, asked = [], []
    covariance, responses = body_detection._covariance, body_response.cube_responses

    def counted(*args, **kwargs):
        fits.append(1)
        return covariance(*args, **kwargs)

    def recorded(line, rows, *, size_m, offsets_m):
        asked.append(np.asarray(offsets_m).tolist())
        return responses(line, rows, size_m=size_m, offsets_m=offsets_m)

    monkeypatch.setattr(body_detection, "_covariance", counted)
    monkeypatch.setattr(body_response, "cube_responses", recorded)
    body_test = {"body_size_m": 40.0}
    # The offsets ip_section_members tests out to 50 m and to 100 m across a line.
    near, far = np.arange(0.0, 60.0, 20.0), np.arange(0.0, 110.0, 20.0)
    cache = BodyTestCache()
    run = ip_line_test(str(model_path), body_test, near, cache)
    variant = ip_line_test(str(model_path), body_test, far, cache)
    assert len(fits) == 1 and asked == [[0.0, 20.0, 40.0], [60.0, 80.0, 100.0]]
    assert cache.counts["background covariance"] == {"computed": 1, "reused": 1}
    again = ip_line_test(str(model_path), body_test, near, cache)
    assert len(fits) == 1 and len(asked) == 2
    fresh = ip_line_test(str(model_path), body_test, far, BodyTestCache())
    assert len(fits) == 2
    for key in ("estimate", "information"):
        assert np.array_equal(variant[key], fresh[key])
        assert np.array_equal(run[key], fresh[key][:3]) and np.array_equal(run[key], again[key])
    assert variant["record"] == fresh["record"]
    assert run["record"] == {**fresh["record"], "offsets_m": [0.0, 20.0, 40.0]}
    # Another cube is another test, of every offset; the readings' fit still serves it.
    other = ip_line_test(str(model_path), {"body_size_m": 30.0}, near, cache)
    assert len(fits) == 2 and asked[-1] == [0.0, 20.0, 40.0]
    assert not np.array_equal(other["estimate"], run["estimate"])
