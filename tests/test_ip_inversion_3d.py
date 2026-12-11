"""The joint 3-D DC/IP inversion, on two short parallel lines over one chargeable block.

Kept small enough to run with SciPy's LU solver: eight electrodes a line, two lines 60 m apart,
a block between them. The point is not resolution but that the machinery is right end to end -
electrodes placed on the DEM, a survey SimPEG accepts, a model that puts the anomaly between the
lines rather than under one of them, and products in the shape the scene and project read.
"""

from __future__ import annotations

import json
import math

import numpy as np
import pytest

from mining_pipeline.core.ip import inversion_3d as ip_inversion_3d
from mining_pipeline.core.ip import volume_bodies as ip_volume_bodies
from mining_pipeline.core.ip.contracts import IP3D_CLASS_SCOPE
from mining_pipeline.core.ip.iris_binary import REMOTE_M
from mining_pipeline.core.ip.volume_outputs import CELL_LAYER

# One writer for the receiver-file layout, shared with the 2.5-D test rather than copied.
from tests.helpers.ip import _write_bin
from tests.helpers.scenes import record_doi_levels

EPSG = 32647
REMOTE = REMOTE_M * 1.1


def _two_lines(tmp_path, line_y=None, delays=None):
    """Forward-model pole-pole readings on two parallel lines over a chargeable, conductive block
    (or on the lines ``line_y`` places, by their northing offset); ``delays`` gives a line's
    receiver another decay window (``_write_bin``)."""

    from discretize import TreeMesh
    from discretize.utils import active_from_xyz
    from simpeg import maps
    from simpeg.electromagnetics.static import induced_polarization as ip
    from simpeg.electromagnetics.static import resistivity as dc

    spacing = 25.0
    xe = np.arange(0.0, 175.1, spacing)
    line_y = line_y or {"T1": 0.0, "T2": 60.0}
    z0 = 800.0
    origin_e, origin_n = 600_000.0, 5_000_000.0
    electrodes = np.array([(origin_e + x, origin_n + y, z0) for y in line_y.values() for x in xe])
    gx = np.arange(-400.0, 600.1, 25.0)
    gy = np.arange(-400.0, 460.1, 25.0)
    xx, yy = np.meshgrid(gx, gy)
    topo = np.c_[origin_e + xx.ravel(), origin_n + yy.ravel(), np.full(xx.size, z0)]

    mesh = TreeMesh(
        [[(12.5, 128)], [(12.5, 128)], [(12.5, 64)]],
        origin=[origin_e - 700.0, origin_n - 770.0, z0 - 700.0],
        diagonal_balance=True,
    )
    mesh.refine_surface(topo, level=-1, padding_cells_by_level=[2, 2], finalize=False)
    mesh.refine_points(electrodes, level=-1, padding_cells_by_level=[3, 3], finalize=False)
    mesh.finalize()
    active = active_from_xyz(mesh, topo)

    sources = []
    pairs = []
    for line_id, y in line_y.items():
        for i, xa in enumerate(xe):
            locs = [j for j in range(i + 1, len(xe)) if xe[j] - xa <= 100.0]
            if not locs:
                continue
            m = np.array([(origin_e + xe[j], origin_n + y, z0) for j in locs])
            rx = dc.receivers.Pole(m, data_type="volt")
            sources.append(dc.sources.Pole([rx], np.r_[origin_e + xa, origin_n + y, z0]))
            pairs.extend((line_id, i, j) for j in locs)
    survey = dc.Survey(sources)
    survey.drape_electrodes_on_topography(
        mesh, active, topo_cell_cutoff="top", shift_horizontal=False
    )

    cc = mesh.cell_centers
    sigma = np.full(mesh.nC, 1.0 / 200.0)
    block = (
        (cc[:, 0] > origin_e + 60)
        & (cc[:, 0] < origin_e + 120)
        & (cc[:, 1] > origin_n + 10)
        & (cc[:, 1] < origin_n + 50)
        & (cc[:, 2] > z0 - 60)
        & (cc[:, 2] < z0 - 15)
    )
    sigma[block] = 1.0 / 40.0
    sigma[~active] = 1e-8
    eta = np.zeros(mesh.nC)
    eta[block] = 0.08
    volts = dc.Simulation3DNodal(mesh, survey=survey, sigmaMap=maps.IdentityMap(mesh)).dpred(sigma)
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
    eta_a = ip.Simulation3DNodal(
        mesh, survey=ip.Survey(ip_sources), sigma=sigma, etaMap=maps.IdentityMap(mesh)
    ).dpred(eta)
    rng = np.random.default_rng(7)
    volts = volts * (1 + 0.02 * rng.standard_normal(volts.size))
    eta_a = eta_a + 0.0005 * rng.standard_normal(eta_a.size)

    folder = tmp_path / "IP"
    folder.mkdir()
    per_line = {line_id: [] for line_id in line_y}
    for (line_id, i, j), v, m in zip(pairs, volts, eta_a, strict=True):
        per_line[line_id].append(
            {
                "x_a": xe[i],
                "x_b": REMOTE,
                "x_m": xe[j],
                "x_n": REMOTE,
                "z_a": z0,
                "z_m": z0,
                "vp_mv": float(v * 1000.0),
                "iab_ma": 1000.0,
                "rho": float(2 * math.pi * (xe[j] - xe[i]) * v),
                "m": float(m * 1000.0),
            }
        )
    for line_id, readings in per_line.items():
        _write_bin(folder / f"{line_id}.bin", readings, delay_ms=(delays or {}).get(line_id, 240.0))
    return folder, xe, line_y, (origin_e, origin_n, z0), block, cc


@pytest.fixture(scope="module")
def inverted(tmp_path_factory):
    """The two lines over the block, inverted under the error its readings were given.

    The readings carry 2 % noise, so they are fitted to 2 %: at the default 5 % the fit reaches
    its target with the block barely drawn (no core cell under 159 ohm m, against 123 at 2 %).
    The chargeable threshold is stated, a fifth of the block's 80 mV/V. Left to the model's
    90th percentile (10 mV/V) it calls more than half of the classed conductive ground
    chargeable, and a shell at a level below its field's median is not drawn
    (``bodies._level_specs``), so the run would write no class shell. Only the top layer is
    inside the DC fit's depth of investigation, and the smoothest chargeability model at its
    target holds the block's top there at 16 to 19 mV/V, so a quarter of 80 classes none of it.
    """

    return _invert(
        tmp_path_factory.mktemp("ip3d"),
        None,
        padding_m=250.0,
        min_depth_m=80.0,
        max_iterations=12,
        doi=False,
        sparse_ip=True,
        slice_depths_m=(30.0,),
        dc_relative_error=0.02,
        chargeable_min_mv_v=16.0,
    )


def _invert(tmp_path, line_y, delays=None, **settings):
    import geopandas as gpd
    from shapely.geometry import LineString, Point

    folder, xe, line_y, (oe, on, z0), block, cc = _two_lines(tmp_path, line_y, delays)
    station_frames = []
    line_rows = []
    for line_id, y in line_y.items():
        station_frames.append(
            gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                {
                    "line_id": line_id,
                    "station_m": xe,
                    "easting": oe + xe,
                    "northing": on + y + 0.0 * xe,
                    "elevation_m": np.full(len(xe), z0),
                },
                geometry=[Point(oe + x, on + y) for x in xe],
                crs=f"EPSG:{EPSG}",
            )
        )
        line_rows.append(
            {
                "line_id": line_id,
                "electrode_spacing_m": 25.0,
                "source_folder": str(folder),
                "geometry": LineString([(oe, on + y), (oe + xe[-1], on + y)]),
            }
        )
    import pandas as pd

    support = type(
        "Support",
        (),
        {
            "lines": gpd.GeoDataFrame(
                pd.DataFrame(line_rows), geometry="geometry", crs=f"EPSG:{EPSG}"
            ),  # ty: ignore[no-matching-overload]
            "stations": pd.concat(station_frames, ignore_index=True),
        },
    )()
    out = tmp_path / "deliverables"
    out.mkdir()
    result = ip_inversion_3d.invert_lines_3d(
        support,
        out,
        data_prefix="XV_Test",
        target_epsg=EPSG,
        terrain_of=lambda e, n: np.full(len(np.atleast_1d(e)), z0),
        settings=ip_inversion_3d.Settings3D(**settings),
    )
    return result, out, (oe, on, z0), block, cc


def test_the_joint_model_puts_the_anomaly_between_the_lines(inverted):
    """Two lines see one block from either side; the 3-D model should place it between them."""

    import pyvista as pv

    result, _out, (oe, on, z0), _block, _cc = inverted
    assert result is not None
    assert set(result.lines) == {"T1", "T2"}
    assert result.readings > 0
    # Twelve iterations on a mesh that is not the forward mesh: falling, not yet at one.
    assert result.dc_normalised_rms < 3.0
    assert result.ip_normalised_rms < 4.0

    grid = pv.read(result.model)
    eta = np.asarray(grid.cell_data["chargeability_mv_v"], dtype=float)
    core = np.asarray(grid.cell_data["in_core"], dtype=float) > 0.5
    centres = np.asarray(grid.cell_centers().points, dtype=float)
    finite = np.isfinite(eta) & core
    peak = centres[finite][np.argmax(eta[finite])]
    # The block spans x 60-120, y 10-50 (between the lines at y 0 and 60), z 740-785.
    assert 30.0 <= peak[0] - oe <= 150.0, "peak is off the block along the lines"
    assert 0.0 <= peak[1] - on <= 60.0, "peak is outside the corridor between the two lines"
    assert peak[2] < z0, "peak is above ground"


def test_the_footprint_reaches_half_a_line_spacing_beside_the_outer_lines():
    from shapely.geometry import Point

    electrodes = np.array([[x, y, 0.0] for y in (0.0, 100.0, 200.0) for x in range(0, 501, 50)])
    separations = [
        {"lines": ["A", "B"], "nearest_m": 100.0},
        {"lines": ["B", "C"], "nearest_m": 100.0},
        {"lines": ["A", "C"], "nearest_m": 200.0},
    ]
    hull, basis = ip_inversion_3d._survey_footprint(electrodes, separations, 50.0)
    assert hull.contains(Point(250, 245)) and not hull.contains(Point(250, 255))
    assert "buffered 50 m: half the 100 m spacing between lines" in basis
    # Two lines that pass 9 m apart without crossing are one traverse, not a 9 m line spacing.
    near = [*separations, {"lines": ["A", "D"], "nearest_m": 9.0}]
    hull, basis = ip_inversion_3d._survey_footprint(electrodes, near, 50.0)
    assert hull.contains(Point(250, 245)) and not hull.contains(Point(250, 255))
    assert "half the 100 m spacing between lines" in basis
    # A tie line crossing all three is at no distance from them, which says nothing of their
    # spacing: the parallel lines keep theirs.
    crossed = [*separations, *({"lines": [line, "TIE"], "nearest_m": 0.0} for line in "ABC")]
    tied, _ = ip_inversion_3d._survey_footprint(electrodes, crossed, 50.0)
    assert tied.equals(hull)
    # Half the spacing stays between half and two electrode spacings: lines 30 m apart are
    # widened by 25 m, lines 1 km apart are trusted no further than two spacings out.
    close, basis = ip_inversion_3d._survey_footprint(
        electrodes, [{"lines": ["A", "B"], "nearest_m": 30.0}], 50.0
    )
    assert close.contains(Point(250, 220)) and "buffered 25 m" in basis
    # Lines in one row 10 m apart are one traverse split between files: widened as one line is,
    # so they still enclose cells.
    row, basis = ip_inversion_3d._survey_footprint(
        electrodes, [{"lines": ["A", "B"], "nearest_m": 10.0}], 50.0
    )
    assert row.contains(Point(250, 245)) and "one electrode spacing" in basis
    wide, basis = ip_inversion_3d._survey_footprint(
        electrodes, [{"lines": ["A", "B"], "nearest_m": 1000.0}], 50.0
    )
    assert not wide.contains(Point(250, 305)) and "buffered 100 m" in basis
    # A line with no separated neighbour: one electrode spacing beside it.
    single, basis = ip_inversion_3d._survey_footprint(electrodes[:11], [], 50.0)
    assert single.contains(Point(250, 45)) and not single.contains(Point(250, 55))
    assert "one electrode spacing" in basis


def _pole_pole_frame(line_y: dict[str, float], spacing: float = 25.0):
    """Placed pole-pole readings on parallel lines, as ``_line_readings`` leaves them."""

    import pandas as pd

    xe = np.arange(0.0, 175.1, spacing)
    rows = [
        {
            "line_id": line_id,
            **{f"e_{end}": float(x) for end, x in (("a", xa), ("m", xm), ("b", xa), ("n", xm))},
            **{f"n_{end}": float(y) for end in "ambn"},
            **{f"z_{end}_terrain": 800.0 for end in "ambn"},
            "remote_b": True,
            "remote_n": True,
        }
        for line_id, y in line_y.items()
        for xa, xm in zip(xe[:-1], xe[1:], strict=True)
    ]
    return pd.DataFrame(rows)


def test_the_joint_models_chargeable_threshold_is_the_p90_of_its_volume():
    """An octree model's fine cells under the electrodes outnumber its coarse cells below them
    without holding more ground, so the threshold weights each cell by its volume."""

    gdp = "Zonge GDP-32 Mx chargeability over 450-1100 ms after turn-off"
    settings = ip_inversion_3d.Settings3D(
        chargeable_min_mv_v=8.0, chargeable_min_by_definition_mv_v={gdp: 16.7}
    )
    charge = np.array([30.0] * 8 + [9.0, 10.0, 11.0, 12.0, 40.0, 50.0])
    volumes = np.array([12.5**3] * 8 + [50.0**3] * 6)
    doi = np.array([0.1] * 12 + [0.9, 0.1])
    core = np.array([True] * 13 + [False])
    inside = (doi <= settings.doi_threshold) & core
    # Eight of the twelve cells inside the DOI and the core read 30, in 3 % of their volume.
    assert np.percentile(charge[inside], 90) == pytest.approx(30.0)
    found = ip_inversion_3d._chargeable_threshold(charge, doi, core, volumes, settings, "")
    assert found == pytest.approx(12.0)
    quiet = ip_inversion_3d._chargeable_threshold(charge / 10.0, doi, core, volumes, settings, "")
    assert quiet == settings.chargeable_min_mv_v
    none = ip_inversion_3d._chargeable_threshold(charge, doi, ~core & core, volumes, settings, "")
    assert none == settings.chargeable_min_mv_v
    # A fit of another definition keeps to that definition's floor.
    own = ip_inversion_3d._chargeable_threshold(charge, doi, core, volumes, settings, gdp)
    assert own == 16.7


def test_the_core_cell_is_a_fraction_of_the_shortest_electrode_spacing():
    """Four 100 m lines and one 50 m line: the median spacing is 100 m, but the core cell must
    resolve the 50 m line's shortest dipoles, so it is set from 50 m. Lines sharing one spacing
    take the same cell as before."""

    mixed = [{"line_id": f"L{i}", "electrode_spacing_m": 100.0} for i in range(4)]
    mixed.append({"line_id": "IRIS", "electrode_spacing_m": 50.0})
    assert ip_inversion_3d._electrode_spacing(mixed) == pytest.approx(100.0)
    assert ip_inversion_3d._cell_spacing(mixed) == pytest.approx(50.0)
    assert ip_inversion_3d._cell_setting_lines(mixed) == ["IRIS"]
    basis = ip_inversion_3d._core_cell_basis(mixed, ip_inversion_3d.Settings3D())
    assert (basis["set_by_lines"], basis["median_electrode_spacing_m"]) == (["IRIS"], 100.0)
    same = [{"line_id": f"L{i}", "electrode_spacing_m": 50.0} for i in range(3)]
    assert ip_inversion_3d._cell_spacing(same) == ip_inversion_3d._electrode_spacing(same)
    assert ip_inversion_3d._cell_spacing([{"line_id": "X", "electrode_spacing_m": None}]) == 50.0


def test_the_run_records_its_core_cell_and_the_finer_cells_its_potential_was_solved_on(
    inverted,
):
    """The potential is solved on cells one level finer than the core at the electrodes, and
    the run says so; the model it writes keeps its core cells, so nothing read from it works at
    the finer cells."""

    import pyvista as pv

    result, out, _origin, _block, _cc = inverted
    scope = out / "inversion" / ip_inversion_3d.IP3D_SCOPE
    metadata = json.loads((scope / "IP_3D_Inversion_Metadata_v01.json").read_text(encoding="utf-8"))
    basis = metadata["core_cell_basis"]
    assert basis["shortest_electrode_spacing_m"] == pytest.approx(25.0)
    mesh = metadata["mesh"]
    assert mesh["core_cell_m"] == pytest.approx(
        max(basis["cell_fraction"] * basis["shortest_electrode_spacing_m"], 1.0)
    )
    assert mesh["electrode_refinement_levels"] == 1
    assert mesh["electrode_cell_m"] == pytest.approx(mesh["core_cell_m"] / 2)
    assert mesh["electrode_refinement_basis"].startswith("Judgement")
    assert mesh["forward_mesh"]["cells"] > mesh["cells"]
    model = pv.read(result.model)
    assert model.n_cells == mesh["cells"] == result.cells
    edges = np.cbrt(np.asarray(model.compute_cell_sizes()["Volume"], dtype=float))
    assert edges.min() == pytest.approx(mesh["core_cell_m"])


def test_the_chargeability_footprint_stays_within_the_resistivitys():
    """Lines with chargeability at 0 m and 120 m and a resistivity-only line at 40 m: the
    chargeability's own lines are 120 m apart, so their outline is widened by 50 m (two electrode
    spacings), the whole set's by 20 m (half its 40 m median spacing). Ground the chargeability
    outline would add beyond the resistivity's is in no reader of the model core, so the
    chargeability keeps within the resistivity's outline."""

    frame = _pole_pole_frame({"T1": 0.0, "T2": 120.0, "T3": 40.0})
    facts = [{"line_id": line, "electrode_spacing_m": 25.0} for line in ("T1", "T2", "T3")]
    separations = [
        {"lines": ["T1", "T2"], "nearest_m": 120.0},
        {"lines": ["T1", "T3"], "nearest_m": 40.0},
        {"lines": ["T2", "T3"], "nearest_m": 80.0},
    ]
    from mining_pipeline.core.ip.chargeability_groups import chargeability_groups

    groups = chargeability_groups(facts, frozenset({"T3"}))
    (rho, rho_basis), [(charge, charge_basis)] = ip_inversion_3d._footprints(
        frame, facts, separations, frozenset({"T3"}), groups
    )
    assert rho.bounds[1] == pytest.approx(-20.0) and rho.bounds[3] == pytest.approx(140.0)
    assert "buffered 20 m" in rho_basis
    # Alone, T1 and T2 would reach 50 m beyond themselves, 30 m past the resistivity.
    alone, _ = ip_inversion_3d._survey_footprint(
        ip_inversion_3d._electrodes(frame[frame.line_id != "T3"]), separations[:1], 25.0
    )
    assert alone.bounds[1] == pytest.approx(-50.0)
    assert charge.difference(rho).area == pytest.approx(0.0, abs=1e-6)
    assert charge.bounds == pytest.approx(rho.bounds)
    assert "chargeability is inverted (T1, T2)" in charge_basis
    assert charge_basis.endswith("kept within the resistivity's footprint")


def test_resistivity_only_lines_are_declared_as_a_list_of_line_ids():
    # A recorded run or an invocation gives a JSON list; a frozen dataclass compares a list and a
    # tuple as different, so the settings hold a tuple.
    settings = ip_inversion_3d.Settings3D(resistivity_only_lines=["TD-IP-01"])  # ty: ignore[invalid-argument-type]
    assert settings.resistivity_only_lines == ("TD-IP-01",)
    assert settings == ip_inversion_3d.Settings3D(resistivity_only_lines=("TD-IP-01",))
    with pytest.raises(ValueError, match="lists line ids"):
        ip_inversion_3d.Settings3D(resistivity_only_lines="TD-IP-01")  # ty: ignore[invalid-argument-type]


def test_the_chargeability_doi_is_read_where_its_own_lines_are():
    from mining_pipeline.core.ip.depth_of_investigation import DoiGeometry

    core = np.array([True, True, False])
    shared = DoiGeometry(core, np.zeros(3), core)
    assert shared.of("ip") is shared and shared.of("dc") is shared
    first = np.array([True, False, False])
    split = DoiGeometry(core, np.zeros(3), core, ip_core=first, ip_survey_columns=first)
    assert split.of("dc") is split
    assert split.of("ip").core.tolist() == [True, False, False]
    assert split.of("ip").survey_columns.tolist() == [True, False, False]


def test_the_products_take_the_shape_the_scene_and_project_read(inverted):
    """One manifest format and one colour convention: the scene loads these like magnetic bodies."""

    import pyvista as pv

    from mining_pipeline.core.magnetics import bodies

    result, out, _origin, _block, _cc = inverted
    scope = out / "inversion" / ip_inversion_3d.IP3D_SCOPE
    assert (scope / "IP_3D_Inversion_Metadata_v01.json").is_file()
    metadata = json.loads((scope / "IP_3D_Inversion_Metadata_v01.json").read_text(encoding="utf-8"))
    assert metadata["depth_core_m"] > 0
    assert metadata["line_separations_m"][0]["lines"] == ["T1", "T2"]
    assert metadata["line_separations_m"][0]["nearest_m"] == pytest.approx(60.0, abs=0.5)

    every = bodies.load_bodies(out / "inversion")
    loaded = [b for b in every if b["scope"] == ip_inversion_3d.IP3D_SCOPE]
    assert loaded, "no chargeability body surface was written"
    # The bodies were contoured within the lines' ground, half their 60 m spacing beside them,
    # and carry that outline, so a view contouring the model again keeps to it.
    assert "half the 60 m spacing between lines" in metadata["footprint_basis"]
    assert {b["footprint_wkt"] for b in loaded} == {metadata["footprint_wkt"]}
    # Without resistivity-only lines both quantities share that one footprint.
    assert "resistivity_footprint_wkt" not in metadata
    assert all(line["chargeability_inverted"] for line in metadata["lines"])
    assert {b["quantity"] for b in loaded} == {"chargeability"}
    assert all(b["unit"] == "mV/V" for b in loaded)
    labels = {bodies.body_label(b) for b in loaded}
    assert all("mV/V" in label and "SI" not in label for label in labels), labels
    assert any("shell" in bodies.level_tag(b) and "mV/V" in bodies.level_tag(b) for b in loaded)
    # The tag stamped into the manifest at write time, not just the one recomputed on read:
    # the first real run shipped "20.4 SI shell" because the writer built it without the unit.
    stamped = [b["level_tag"] for b in loaded if b.get("level_kind") == "absolute"]
    assert stamped and all(tag.endswith("mV/V shell") for tag in stamped), stamped

    # The conductors are a body set of their own: conductivity in mS/m at its 90th and 97th
    # percentiles (resistivity at its 10th and 3rd), with no absolute cutoff, contoured from the
    # model's conductivity_ms_m field and judged against the DC DOI and the DC fit alone.
    conductors = [b for b in every if b["scope"] == ip_inversion_3d.IP3D_CONDUCTOR_SCOPE]
    assert {b["scope"] for b in every} == {
        ip_inversion_3d.IP3D_SCOPE,
        ip_inversion_3d.IP3D_CONDUCTOR_SCOPE,
        ip_inversion_3d.IP3D_RESISTOR_SCOPE,
        IP3D_CLASS_SCOPE,
    }
    assert conductors, "no conductor shell was written"
    assert {b["quantity"] for b in conductors} == {"conductivity"}
    assert all(b["unit"] == "mS/m" for b in conductors)
    assert {b["percentile"] for b in conductors} <= {90.0, 97.0}
    assert all(b.get("level_kind", "percentile") == "percentile" for b in conductors)
    assert all("mS/m" in bodies.body_label(b) for b in conductors)
    assert {b["footprint_wkt"] for b in conductors} == {metadata["footprint_wkt"]}
    assert {b["quantity_field"] for b in conductors} == {"conductivity_ms_m"}
    assert {b["authoritative_vtu"]["path"] for b in conductors} == {str(result.model.resolve())}
    recorded = metadata["conductor_bodies"]
    assert recorded["scope"] == ip_inversion_3d.IP3D_CONDUCTOR_SCOPE
    assert (recorded["quantity"], recorded["field"], recorded["unit"]) == (
        "conductivity",
        "conductivity_ms_m",
        "mS/m",
    )
    assert {b["doi_basis"] for b in conductors} == {recorded["doi_basis"]}
    assert recorded["doi_basis"] == metadata["depth_of_investigation"]["basis"]["dc"]
    assert all(
        b["fit_status"].startswith("DC ") and "IP" not in b["fit_status"] for b in conductors
    )

    # The resistors are a third set from the same resistivity: resistivity in ohm m at its own
    # 90th and 97th percentiles, contoured from the model's resistivity_ohm_m field and judged
    # exactly as the conductors are.
    resistors = [b for b in every if b["scope"] == ip_inversion_3d.IP3D_RESISTOR_SCOPE]
    assert resistors, "no resistor shell was written"
    assert {b["quantity"] for b in resistors} == {"resistivity"}
    assert all(b["unit"] == "ohm m" for b in resistors)
    assert {b["percentile"] for b in resistors} <= {90.0, 97.0}
    assert all(b.get("level_kind", "percentile") == "percentile" for b in resistors)
    assert all("ohm m" in bodies.body_label(b) for b in resistors)
    assert {b["footprint_wkt"] for b in resistors} == {metadata["footprint_wkt"]}
    assert {b["quantity_field"] for b in resistors} == {"resistivity_ohm_m"}
    assert {b["authoritative_vtu"]["path"] for b in resistors} == {str(result.model.resolve())}
    assert {(b["contour_scale"], b["held_at_bound_field"]) for b in resistors} == {
        ("log10", ip_volume_bodies.RESISTIVITY_AT_BOUND)
    }
    assert {b["doi_basis"] for b in resistors} == {recorded["doi_basis"]}
    assert all(b["fit_status"].startswith("DC ") and "IP" not in b["fit_status"] for b in resistors)
    resisted = metadata["resistor_bodies"]
    assert (resisted["scope"], resisted["quantity"], resisted["field"], resisted["unit"]) == (
        ip_inversion_3d.IP3D_RESISTOR_SCOPE,
        "resistivity",
        "resistivity_ohm_m",
        "ohm m",
    )
    shared = (
        "contour_scale",
        "levels_percentile",
        "footprint_wkt",
        "footprint_basis",
        "doi_basis",
        "held_at_bound",
    )
    assert {key: resisted[key] for key in shared} == {key: recorded[key] for key in shared}
    # A conductor is the resistivity's low and a resistor its high: every resistor level lies
    # above the resistivity every conductor level stands for.
    assert min(b["level"] for b in resistors) > max(1000.0 / b["level"] for b in conductors)
    model = pv.read(result.model)
    assert np.allclose(
        np.asarray(model.cell_data["conductivity_ms_m"]),
        1000.0 * np.asarray(model.cell_data["conductivity_s_m"]),
        equal_nan=True,
    )

    assert result.geopackage.is_file()
    assert result.data.is_file()
    assert any(p.name.endswith("_Depth_030m_v01.tif") for p in result.slices)
    import pandas as pd

    fitted_data = pd.read_parquet(result.data)
    sparse = metadata["ip_sparse"]
    assert sparse is not None
    assert sparse["normalised_rms"] == pytest.approx(
        float(np.sqrt(np.mean(fitted_data.ip_sparse_normalised_residual**2)))
    )
    assert any("Chargeability_Sparse" in path.name for path in result.slices)

    import zipfile
    from xml.etree import ElementTree as ET

    import geopandas as gpd

    from mining_pipeline.core.ip.survey import IpLineSupport
    from mining_pipeline.products.ip import write_delivery

    support = IpLineSupport(
        lines=gpd.read_file(result.geopackage, layer="ip3d_line"),
        stations=gpd.GeoDataFrame(),
        readings=gpd.GeoDataFrame(),
    )
    outputs = write_delivery(
        out, prefix="XV_Test", project_name="Test IP", epsg=EPSG, support=support, volume=result
    )
    assert all(path.is_file() for path in outputs)
    # The joint model's bodies are drawn in 3-D by interpretation.scene, not by the run.
    assert not any(path.suffix == ".html" for path in outputs)
    from mining_pipeline.core.ip.campaign import write_run_inventory

    inventory_path = write_run_inventory(out, "XV_Test", roots=[out.parent / "IP"])
    inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
    assert inventory["fit_status"]["3D"]["ip_sparse"] == sparse["status"]
    # A report refresh preserves source provenance and inventories the actual saved volume.
    write_run_inventory(out, "XV_Test")
    assert json.loads(inventory_path.read_text(encoding="utf-8")) == inventory
    assert result.model.relative_to(out).as_posix() in inventory["products"]
    project = next(path for path in outputs if path.suffix == ".qgz")
    with zipfile.ZipFile(project) as archive:
        xml = ET.fromstring(
            archive.read(next(name for name in archive.namelist() if name.endswith(".qgs")))
        )
    for layer in xml.findall(".//projectlayers/maplayer"):
        source = layer.findtext("datasource")
        assert source is not None
        path = (out / source.split("|")[0]).resolve()
        assert path.is_file()


@pytest.mark.parametrize(
    ("scope", "quantity"),
    [
        (ip_inversion_3d.IP3D_CONDUCTOR_SCOPE, "conductivity"),
        (ip_inversion_3d.IP3D_RESISTOR_SCOPE, "resistivity"),
    ],
)
def test_the_resistivity_shells_keep_a_qgis_layer_in_the_essentials_profile(
    inverted, scope, quantity
):
    """The conductors and the resistors each come in a body package of their own, so the
    essentials profile, which keeps one 90th-percentile shell per package, keeps theirs rather
    than none."""

    from mining_pipeline.products import magnetics as magnetic_products
    from mining_pipeline.products import qgis_project

    _result, out, _origin, _block, _cc = inverted
    package = out / "inversion" / ip_inversion_3d.IP3D_SCOPE / f"{scope}_Inversion_Bodies_v01.gpkg"
    layer = qgis_project.QgzLayer(
        "IP bodies", f"{package}|layername=inversion_bodies", "MultiPolygon"
    )
    essentials = magnetic_products._body_qgis_layers(layer, package, output_profile="essentials")
    assert [item.name for item in essentials] == [f"{scope}: {quantity} p90 body (3D)"]
    technical = magnetic_products._body_qgis_layers(layer, package, output_profile="technical")
    assert {item.name.split(" ")[1] for item in technical} == {quantity}


def test_the_target_table_reads_the_3d_chargeability_scope_with_the_electrical_caveat(inverted):
    """The joint model's bodies become IP3D-* targets, and never carry the magnetic depth caveat."""

    from mining_pipeline.core.interpretation import target_geometry as tg
    from mining_pipeline.core.interpretation import target_table

    _result, out, _origin, _block, _cc = inverted
    targets, masks, lattices, facts = target_table.ip3d_targets(out)

    model_facts = facts["IP_3D:IP3D"]
    # The persisted electrode footprint excludes padding that can join a tiny p90 contour.
    # Empty extraction is valid only with explicit successful-mask/size evidence and the
    # unchanged minimum of eight 25m cells; the full diagnostic model remains inspectable.
    if not targets:
        assert model_facts["horizontal_core_applied"] is True
        assert model_facts["octree_cells_interpretable"] > 0
        assert model_facts["largest_rejected_component_cells"] < model_facts["minimum_body_cells"]
        assert model_facts["empty_reason"]
        assert (out / "inversion/IP_3D/IP_3D_Chargeability_Model_v01.vtu").is_file()
    assert all(t.target_id.startswith("IP3D-") for t in targets)
    assert all(t.quantity == "chargeability" and t.unit == "mV/V" for t in targets)
    assert all(t.depth_caveat == tg.ELECTRICAL_DEPTH_CAVEAT for t in targets)
    assert set(masks) == {t.target_id for t in targets}
    assert list(lattices) == ["IP_3D:IP3D"]
    assert facts["IP_3D:IP3D"]["lines"] == ["T1", "T2"]
    # Twelve iterations with the reference pair switched off: the model is judged against its
    # sensitivity DOI, and the record, not the table, decides decision use.
    metadata = json.loads(
        (out / "inversion" / "IP_3D" / "IP_3D_Inversion_Metadata_v01.json").read_text("utf-8")
    )
    recorded = metadata["model_support"]
    assert recorded["doi_state"] == "computed"
    assert metadata["depth_of_investigation"]["basis"]["ip"] == "sensitivity"
    assert facts["IP_3D:IP3D"]["model_support"] == recorded
    if targets:
        assert {t.decision_use for t in targets} == {recorded["decision_use"]}
    assert facts["IP_3D:IP3D"]["doi_applied"] is True
    assert facts["IP_3D:IP3D"]["doi_basis"] == "sensitivity"


@pytest.fixture(scope="module")
def resistivity_only(tmp_path_factory):
    """Three lines 60 m apart; the southern one, T3, joins the resistivity fit only."""

    return _invert(
        tmp_path_factory.mktemp("ip3d_resistivity_only"),
        {"T1": 0.0, "T2": 60.0, "T3": -60.0},
        padding_m=250.0,
        min_depth_m=80.0,
        max_iterations=6,
        doi=False,
        slice_depths_m=(30.0,),
        resistivity_only_lines=["T3"],
    )


#: The bounds the ``held`` run is given. Both lie inside what the fit recovers of the block (40
#: ohm m, 80 mV/V) where nothing holds it, about 110 ohm m and 39 mV/V in six iterations, and
#: the floor lies under the 200 ohm m ground around the block, so the fits hold the block's
#: cells at both and leave the ground free.
HELD_FLOOR_OHM_M, HELD_CEILING_MV_V = 130.0, 30.0


@pytest.fixture(scope="module")
def held(tmp_path_factory):
    """Lines with chargeability at 0 m and 120 m and a resistivity-only line between them at
    40 m, over the conductive, chargeable block, inverted with a resistivity floor and a
    chargeability ceiling the recovered block lies beyond, so the fits hold its cells at both.
    The readings carry 2 % noise and are fitted to 2 %."""

    return _invert(
        tmp_path_factory.mktemp("ip3d_held"),
        {"T1": 0.0, "T2": 120.0, "T3": 40.0},
        padding_m=250.0,
        min_depth_m=80.0,
        max_iterations=6,
        doi=False,
        slice_depths_m=(30.0,),
        resistivity_only_lines=["T3"],
        dc_relative_error=0.02,
        conductivity_max=1.0 / HELD_FLOOR_OHM_M,
        eta_upper=HELD_CEILING_MV_V / 1000.0,
    )


def test_cells_held_at_a_chosen_bound_are_in_no_shell(held):
    """A cell the DC fit held at the resistivity floor, or the IP fit at the chargeability
    ceiling, is set by that limit: the run marks it in the model file, counts it, and leaves it
    out of the percentile population, the chargeable threshold and the shells. The conductors
    are contoured on a logarithmic scale; the chargeability stays linear."""

    import pyvista as pv
    from shapely import wkt

    from mining_pipeline.core.magnetics import bodies

    result, out, _origin, _block, _cc = held
    scope = out / "inversion" / ip_inversion_3d.IP3D_SCOPE
    metadata = json.loads((scope / "IP_3D_Inversion_Metadata_v01.json").read_text("utf-8"))
    # The chargeability's lines are 120 m apart, the whole set's 40 m: its footprint keeps
    # within the resistivity's, which every reader of the model core keeps to.
    charge_ground = wkt.loads(metadata["footprint_wkt"])
    rho_ground = wkt.loads(metadata["resistivity_footprint_wkt"])
    assert charge_ground.difference(rho_ground).area == pytest.approx(0.0, abs=1e-6)

    model = pv.read(result.model)
    core = np.asarray(model.cell_data["in_core"]) > 0.5
    rho = np.asarray(model.cell_data["resistivity_ohm_m"])
    charge = np.asarray(model.cell_data["chargeability_mv_v"])
    rho_held = np.asarray(model.cell_data[ip_volume_bodies.RESISTIVITY_AT_BOUND]) > 0.5
    charge_held = np.asarray(model.cell_data[ip_volume_bodies.CHARGEABILITY_AT_BOUND]) > 0.5
    assert (rho_held & core).any() and (charge_held & core).any()
    assert np.allclose(rho[rho_held], HELD_FLOOR_OHM_M, rtol=0.05)
    assert np.allclose(charge[charge_held], HELD_CEILING_MV_V, rtol=0.05)

    conductors = metadata["conductor_bodies"]
    assert conductors["contour_scale"] == "log10"
    assert conductors["held_at_bound"] == {
        "field": ip_volume_bodies.RESISTIVITY_AT_BOUND,
        "bounds_ohm_m": [pytest.approx(HELD_FLOOR_OHM_M), pytest.approx(1e5)],
        "tolerance": 0.05,
        "cells": int(rho_held.sum()),
        "core_cells": int((rho_held & core).sum()),
    }
    ceiling = metadata["chargeability_held_at_bound"]
    assert ceiling["field"] == ip_volume_bodies.CHARGEABILITY_AT_BOUND
    assert ceiling["bounds_mv_v"] == [pytest.approx(HELD_CEILING_MV_V)]
    assert ceiling["cells"] == int(charge_held.sum()) and ceiling["core_cells"] > 0

    for name, quantity, field, scale, cells in (
        (ip_inversion_3d.IP3D_CONDUCTOR_SCOPE, "conductivity", "resistivity_at_bound", "log10", rho_held),
        (ip_inversion_3d.IP3D_RESISTOR_SCOPE, "resistivity", "resistivity_at_bound", "log10", rho_held),
        (ip_inversion_3d.IP3D_SCOPE, "chargeability", "chargeability_at_bound", "linear", charge_held),
    ):  # fmt: skip
        manifest = json.loads((scope / f"{name}_Inversion_Bodies_v01.json").read_text("utf-8"))
        assert manifest["contour_scale"] == {quantity: scale}
        assert manifest["held_at_bound"] == {quantity: {"field": field, "cells": int(cells.sum())}}
    loaded = bodies.load_bodies(out / "inversion")
    shells = [b for b in loaded if b["scope"] == ip_inversion_3d.IP3D_CONDUCTOR_SCOPE]
    assert shells
    assert {(b["contour_scale"], b["held_at_bound_field"]) for b in shells} == {
        ("log10", "resistivity_at_bound")
    }
    # Every cell left in is more resistive than the floor's tolerance, so no conductor level
    # can reach the conductivity of a held cell; the levels are stated in mS/m.
    assert all(b["unit"] == "mS/m" for b in shells)
    assert max(b["level"] for b in shells) < 1000.0 / (1.05 * HELD_FLOOR_OHM_M)
    # Likewise every chargeability shell and the chargeable threshold stay below the ceiling.
    charged = [b for b in loaded if b["scope"] == ip_inversion_3d.IP3D_SCOPE]
    assert charged and {b["contour_scale"] for b in charged} == {"linear"}
    assert max(b["level"] for b in charged) < 0.95 * HELD_CEILING_MV_V
    assert metadata["chargeable_threshold_mv_v"] < 0.95 * HELD_CEILING_MV_V


def _cells_lie_within_their_shells(shells) -> None:
    """The model cells each shell holds inside its depth of investigation, which the view draws
    solid in its place, are the run's shell's: read again from the model by what the shell
    records, their centres lie nowhere the run's shell does not reach, give or take a cell, and
    at least one shell holds some. The cells beyond it, which the run leaves out, the view
    draws faint."""

    from mining_pipeline.core.spatial.model_surfaces import read_surface
    from mining_pipeline.products.scene_compose import mask_cells

    assert any(shell.get("cell_mask") for shell in shells)
    for shell in shells:
        if not shell.get("cell_mask"):
            continue
        run_points, _ = read_surface(shell["path"])
        held, beyond, origin, cell = mask_cells(shell["cell_mask"])
        if not (held & ~beyond).any():
            continue
        k, j, i = np.nonzero(held & ~beyond)
        centres = np.asarray(origin) + (np.column_stack((i, j, k)) + 0.5) * cell
        assert (centres.min(axis=0) >= run_points.min(axis=0) - cell).all()
        assert (centres.max(axis=0) <= run_points.max(axis=0) + cell).all()


def test_the_view_reads_a_conductor_as_its_run_did(held):
    """The view reads each conductor shell's cells again from the model file by what the shell
    records, so they are the run's shell's."""

    from mining_pipeline.core.magnetics import bodies
    from mining_pipeline.products.scene_solids import shell_cells

    _result, out, (_oe, _on, z0), _block, _cc = held
    shells = [
        b
        for b in bodies.load_bodies(out / "inversion")
        if b["scope"] == ip_inversion_3d.IP3D_CONDUCTOR_SCOPE
    ]
    record_doi_levels(shells, magnetic=0.2, ip=0.4)
    shell_cells(shells, lambda e, n: np.full(np.shape(e), z0))
    _cells_lie_within_their_shells(shells)


#: The resistivity ceiling the ``ceiling`` run is given, just under the 200 ohm m ground around
#: the block: the fit pushes most of that ground up to it and holds it there. It lies above the
#: model the fit starts from (the readings' median apparent resistivity, 183 ohm m); a ceiling
#: under that holds every cell from the first step and leaves no ground to draw.
CEILING_OHM_M = 190.0


@pytest.fixture(scope="module")
def ceiling(tmp_path_factory):
    """The two lines over the block, inverted with a resistivity ceiling the ground around the
    block lies beyond, so the DC fit holds a large share of the model at the ceiling. The
    readings carry 2 % noise and are fitted to 2 %."""

    return _invert(
        tmp_path_factory.mktemp("ip3d_ceiling"),
        None,
        padding_m=250.0,
        min_depth_m=80.0,
        max_iterations=6,
        doi=False,
        slice_depths_m=(30.0,),
        dc_relative_error=0.02,
        conductivity_min=1.0 / CEILING_OHM_M,
    )


def test_cells_held_at_the_resistivity_ceiling_are_in_no_resistor(ceiling):
    """A cell the DC fit held at the resistivity ceiling is set by that limit, not by the
    readings: it is unknown, not resistive. The resistor shells leave it out of their percentile
    population and their shells, as the conductors leave out a cell held at the floor, and are
    contoured on a logarithmic scale with their levels in ohm m."""

    import pyvista as pv

    from mining_pipeline.core.magnetics import bodies

    result, out, _origin, _block, _cc = ceiling
    scope = out / "inversion" / ip_inversion_3d.IP3D_SCOPE
    metadata = json.loads((scope / "IP_3D_Inversion_Metadata_v01.json").read_text("utf-8"))
    model = pv.read(result.model)
    core = np.asarray(model.cell_data["in_core"]) > 0.5
    rho = np.asarray(model.cell_data["resistivity_ohm_m"])
    held = np.asarray(model.cell_data[ip_volume_bodies.RESISTIVITY_AT_BOUND]) > 0.5
    assert np.allclose(rho[held], CEILING_OHM_M, rtol=0.05)
    # So much of the core is held that, counted in, the ceiling itself would be the 90th
    # percentile and the resistors would wrap the held ground.
    assert np.percentile(rho[core], 90) >= 0.95 * CEILING_OHM_M

    resistors = metadata["resistor_bodies"]
    assert (resistors["scope"], resistors["field"], resistors["unit"]) == (
        ip_inversion_3d.IP3D_RESISTOR_SCOPE,
        "resistivity_ohm_m",
        "ohm m",
    )
    assert resistors["contour_scale"] == "log10"
    assert resistors["held_at_bound"] == {
        "field": ip_volume_bodies.RESISTIVITY_AT_BOUND,
        "bounds_ohm_m": [pytest.approx(0.1), pytest.approx(CEILING_OHM_M)],
        "tolerance": 0.05,
        "cells": int(held.sum()),
        "core_cells": int((held & core).sum()),
    }
    manifest = json.loads(
        (scope / f"{ip_inversion_3d.IP3D_RESISTOR_SCOPE}_Inversion_Bodies_v01.json").read_text(
            "utf-8"
        )
    )
    assert manifest["contour_scale"] == {"resistivity": "log10"}
    assert manifest["held_at_bound"] == {
        "resistivity": {"field": ip_volume_bodies.RESISTIVITY_AT_BOUND, "cells": int(held.sum())}
    }
    shells = [
        b
        for b in bodies.load_bodies(out / "inversion")
        if b["scope"] == ip_inversion_3d.IP3D_RESISTOR_SCOPE
    ]
    assert {b["percentile"] for b in shells} == {90.0, 97.0}
    assert {(b["contour_scale"], b["held_at_bound_field"]) for b in shells} == {
        ("log10", ip_volume_bodies.RESISTIVITY_AT_BOUND)
    }
    # Every cell left in lies below the ceiling's tolerance, and so does every resistor level.
    assert all(b["unit"] == "ohm m" for b in shells)
    assert max(b["level"] for b in shells) < 0.95 * CEILING_OHM_M


def test_the_view_reads_a_resistor_as_its_run_did(ceiling):
    """The view reads each resistor shell's cells again from the model file by what the shell
    records, leaving out the cells held at the ceiling, so they are the run's shell's, judged
    against the resistivity's own depth of investigation."""

    from mining_pipeline.core.magnetics import bodies
    from mining_pipeline.products.scene_solids import shell_cells

    _result, out, (_oe, _on, z0), _block, _cc = ceiling
    shells = [
        b
        for b in bodies.load_bodies(out / "inversion")
        if b["scope"] == ip_inversion_3d.IP3D_RESISTOR_SCOPE
    ]
    assert shells
    record_doi_levels(shells, magnetic=0.2, ip=0.4)
    shell_cells(shells, lambda e, n: np.full(np.shape(e), z0))
    _cells_lie_within_their_shells(shells)
    for shell in shells:
        assert shell["inside_doi_basis"].startswith(("sensitivity_doi_dc_index", "doi_dc_index"))


def test_a_run_written_before_the_resistor_shells_still_loads(inverted, tmp_path):
    """A joint run from before the resistor shells holds chargeability and conductor bodies
    only (and so none of the later class shells). The view loads it, reads its cells, heads it
    and opens it as any joint model: its bodies shown, its conductors hidden as context."""

    import shutil

    from mining_pipeline.core.magnetics import bodies
    from mining_pipeline.products.licence_scene import name_scopes, open_shells
    from mining_pipeline.products.scene_solids import shell_cells

    _result, out, (_oe, _on, z0), _block, _cc = inverted
    shutil.copytree(
        out / "inversion" / ip_inversion_3d.IP3D_SCOPE,
        tmp_path / "inversion" / ip_inversion_3d.IP3D_SCOPE,
        ignore=shutil.ignore_patterns(
            f"{ip_inversion_3d.IP3D_RESISTOR_SCOPE}_*", f"{IP3D_CLASS_SCOPE}_*"
        ),
    )
    shells = bodies.load_bodies(tmp_path / "inversion")
    assert {b["scope"] for b in shells} == {
        ip_inversion_3d.IP3D_SCOPE,
        ip_inversion_3d.IP3D_CONDUCTOR_SCOPE,
    }
    record_doi_levels(shells, magnetic=0.2, ip=0.4)
    shell_cells(shells, lambda e, n: np.full(np.shape(e), z0))
    # Every shell that holds cells is judged against its depth of investigation.
    assert any(shell.get("cell_mask") for shell in shells)
    assert all("inside_doi_fraction" in shell for shell in shells if shell.get("cell_mask"))
    name_scopes(shells, [])
    open_shells(shells)
    assert {b["scope_method"] for b in shells} == {"3-D IP", "3-D IP conductors"}
    # The view opens on the shells that are bodies (the owner's decision of 10 December 2026):
    # the chargeability shells at and above the leading level; the conductors are context.
    chargeable = [b for b in shells if b["scope"] == ip_inversion_3d.IP3D_SCOPE]
    lead = next(b for b in chargeable if b["leading"])
    assert all(b["visible_default"] == (b["level"] >= lead["level"]) for b in chargeable)
    assert not any(
        b["visible_default"] for b in shells if b["scope"] == ip_inversion_3d.IP3D_CONDUCTOR_SCOPE
    )
    assert {b["scope"] for b in shells if b["leading"]} == {
        ip_inversion_3d.IP3D_SCOPE,
        ip_inversion_3d.IP3D_CONDUCTOR_SCOPE,
    }


def test_a_resistivity_only_lines_readings_join_the_dc_fit_alone(resistivity_only):
    import pandas as pd

    result, out, _origin, _block, _cc = resistivity_only
    assert set(result.lines) == {"T1", "T2", "T3"}
    qc = pd.read_parquet(result.qc)
    southern = qc[qc.line_id == "T3"]
    assert southern.use_dc.any() and not southern.use_ip.any()
    assert (southern.loc[southern.use_dc, "qc_reason"] == ip_inversion_3d.RESISTIVITY_ONLY).all()
    assert qc[qc.line_id != "T3"].use_ip.any()
    fitted = pd.read_parquet(result.data)
    assert fitted[fitted.line_id == "T3"].m_predicted_mv_v.isna().all()
    assert fitted[fitted.line_id == "T3"].r_predicted_ohm.notna().all()
    assert fitted[fitted.use_ip].m_predicted_mv_v.notna().all()

    scope = out / "inversion" / ip_inversion_3d.IP3D_SCOPE
    metadata = json.loads((scope / "IP_3D_Inversion_Metadata_v01.json").read_text("utf-8"))
    assert metadata["resistivity_only_lines"] == ["T3"]
    assert metadata["settings"]["resistivity_only_lines"] == ["T3"]
    inverted = {line["line_id"]: line["chargeability_inverted"] for line in metadata["lines"]}
    assert inverted == {"T1": True, "T2": True, "T3": False}
    assert metadata["qc"]["ip_used"] == int(qc.use_ip.sum()) < metadata["qc"]["dc_used"]
    assert any(note.startswith("T3: inverted for resistivity only") for note in metadata["notes"])


def test_each_quantity_keeps_to_the_ground_of_its_own_lines(resistivity_only):
    """The resistivity speaks for the ground of all three lines, the chargeability for that of T1
    and T2: its footprint, slices, bodies and core cells stop half a line spacing south of T1."""

    import geopandas as gpd
    import pyvista as pv
    import rasterio
    from shapely import wkt

    from mining_pipeline.core.ip.depth_of_investigation import volume_fraction
    from mining_pipeline.core.magnetics import bodies

    result, out, (oe, on, z0), _block, _cc = resistivity_only
    scope = out / "inversion" / ip_inversion_3d.IP3D_SCOPE
    metadata = json.loads((scope / "IP_3D_Inversion_Metadata_v01.json").read_text("utf-8"))
    charge_ground = wkt.loads(metadata["footprint_wkt"])
    rho_ground = wkt.loads(metadata["resistivity_footprint_wkt"])
    # 60 m between lines: each footprint reaches 30 m beyond its outer lines.
    assert charge_ground.bounds[1] == pytest.approx(on - 30.0, abs=1.0)
    assert rho_ground.bounds[1] == pytest.approx(on - 90.0, abs=1.0)
    assert charge_ground.bounds[3] == pytest.approx(rho_ground.bounds[3])
    assert "chargeability is inverted (T1, T2)" in metadata["footprint_basis"]
    assert "the inverted electrodes" in metadata["resistivity_footprint_basis"]
    loaded = bodies.load_bodies(out / "inversion")
    assert {b["footprint_wkt"] for b in loaded if b["scope"] == ip_inversion_3d.IP3D_SCOPE} == {
        metadata["footprint_wkt"]
    }
    # The conductors and resistors are the resistivity's own bodies, so they keep to the
    # resistivity's ground, T3's included.
    for scope, key in (
        (ip_inversion_3d.IP3D_CONDUCTOR_SCOPE, "conductor_bodies"),
        (ip_inversion_3d.IP3D_RESISTOR_SCOPE, "resistor_bodies"),
    ):
        shells = [b for b in loaded if b["scope"] == scope]
        assert shells, scope
        assert {b["footprint_wkt"] for b in shells} == {metadata["resistivity_footprint_wkt"]}
        assert metadata[key]["footprint_wkt"] == metadata["resistivity_footprint_wkt"]

    # On T3, 30 m down: resistivity, and no chargeability.
    on_t3 = [(oe + 87.5, on - 60.0)]
    on_t1 = [(oe + 87.5, on)]
    slices = {path.name: path for path in result.slices}
    for name, finite_on_t3 in (("Resistivity", True), ("DOI_DC", True), ("Chargeability", False)):
        with rasterio.open(slices[f"IP_3D_{name}_Depth_030m_v01.tif"]) as raster:
            assert bool(next(raster.sample(on_t3))[0] != raster.nodata) == finite_on_t3, name
            assert next(raster.sample(on_t1))[0] != raster.nodata, name

    # Core cells under T3 alone keep their resistivity and lose their chargeability.
    grid = pv.read(result.model)
    centres = np.asarray(grid.cell_centers().points)
    core = np.asarray(grid.cell_data["in_core"]) > 0.5
    charge = np.asarray(grid.cell_data["chargeability_mv_v"])
    beyond = core & (centres[:, 1] < on - 45.0)
    within = core & (centres[:, 1] > on - 15.0) & (np.abs(centres[:, 0] - oe - 87.5) < 87.5)
    assert beyond.any() and within.any()
    assert np.isnan(charge[beyond]).all() and np.isfinite(charge[within]).all()
    assert np.isfinite(np.asarray(grid.cell_data["resistivity_ohm_m"])[beyond]).all()
    assert np.isnan(np.asarray(grid.cell_data["sensitivity_doi_ip_index"])[beyond]).all()
    cells = gpd.read_file(result.geopackage, layer=CELL_LAYER)
    south = cells.northing < on - 45.0
    assert south.any() and cells[south].chargeability_mv_v.isna().all()
    assert cells[south].resistivity_ohm_m.notna().all()

    # The chargeability's share of its core inside its DOI is taken over its own core.
    ip_core = core & np.isfinite(np.asarray(grid.cell_data["sensitivity_doi_ip_index"]))
    sizes = grid.compute_cell_sizes(length=False, area=False, volume=True)
    fraction = volume_fraction(
        np.asarray(grid.cell_data["sensitivity_doi_ip_index"]),
        ip_core,
        np.abs(np.asarray(sizes.cell_data["Volume"])),
        metadata["depth_of_investigation"]["threshold"],
    )
    assert metadata["depth_of_investigation"]["constrained_fraction_of_core"] == pytest.approx(
        fraction
    )
