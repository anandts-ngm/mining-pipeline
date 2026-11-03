"""ip.package draws finished ip.process runs as they stand, from each run's own records."""

from __future__ import annotations

import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from pypdf import PdfReader

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.ip.package import read_runs
from mining_pipeline.engine.workflows.ip_package import execute
from mining_pipeline.products import color_ramps
from mining_pipeline.products.ip_package import _layout
from mining_pipeline.products.ip_section_display import station_doi_depths

EPSG = 32649
PREFIX = "TEST_Area"
E0, N0 = 600000.0, 5400000.0
GROUND = 1000.0
#: The display grid's step, the tolerance of a depth read off a section.
DISPLAY = 2.5


def _terrain(path):
    import rasterio
    from rasterio.transform import from_origin

    size, step = 120, 10.0
    elevation = np.full((size, size), GROUND, dtype="float32")
    elevation += np.linspace(0.0, 30.0, size, dtype="float32")[None, :]
    profile = {
        "driver": "GTiff",
        "width": size,
        "height": size,
        "count": 1,
        "dtype": "float32",
        "crs": f"EPSG:{EPSG}",
        "transform": from_origin(E0 - 300.0, N0 + 600.0, step, step),
        "nodata": -9999.0,
    }
    with rasterio.open(path, "w", **profile) as target:
        target.write(elevation, 1)


def _polygon(path, bounds, *, crs=True):
    import geopandas as gpd
    from shapely.geometry import box

    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["area"]}, geometry=[box(*bounds)], crs=f"EPSG:{EPSG}" if crs else None
    )
    frame.to_file(path)
    return path


def _cells(line_id: str, northing: float) -> pd.DataFrame:
    """A section 0-500 m long, 25 m cells to 200 m deep, flat ground. The IP index admits the top
    three layers (to 75 m) and the DC index the top layer (to 25 m) at 0.4."""

    along = np.arange(-87.5, 600.0, 25.0)
    depth = np.arange(12.5, 200.0, 25.0)
    a, d = np.meshgrid(along, depth)
    a, d = a.ravel(), d.ravel()
    rng = np.random.default_rng(5)
    charge = rng.uniform(2.0, 20.0, a.size)
    rho = rng.uniform(50.0, 500.0, a.size)
    # Values the stretch must not take: chargeable cells below the IP DOI and a resistivity
    # held at the inversion's 0.1 ohm m bound inside the DC DOI.
    charge[d > 100.0] = 300.0
    rho[(d < 20.0) & (a > 200.0) & (a < 300.0)] = 0.1
    ip_index = d / 200.0
    dc_index = d / 50.0
    return pd.DataFrame(
        {
            "line_id": line_id,
            "along_m": a,
            "elevation_m": GROUND - d,
            "depth_m": d,
            "cell_m": 25.0,
            "resistivity_ohm_m": rho,
            "conductivity_s_m": 1.0 / rho,
            "chargeability_mv_v": charge,
            "doi_index": ip_index,
            "doi_ip_index": ip_index,
            "doi_dc_index": dc_index,
            "sensitivity_doi_ip_index": ip_index,
            "sensitivity_doi_dc_index": dc_index,
            "in_core": True,
            "easting": E0 + a,
            "northing": northing,
        }
    )


def _readings(line_id: str) -> pd.DataFrame:
    rows = []
    for a in np.arange(0.0, 500.0, 50.0):
        for n in range(1, 5):
            m = a + 50.0 * n
            if m > 500.0:
                continue
            rows.append(
                {
                    "line_id": line_id,
                    "x_a": a,
                    "x_b": 1e6,
                    "x_m": m,
                    "x_n": 1e6,
                    "remote_b": True,
                    "remote_n": True,
                    "use_ip": True,
                    "pseudo_x_m": (a + m) / 2.0,
                    "pseudo_depth_m": 0.35 * (m - a),
                    "rho_a_ohm_m": 100.0 + a / 5.0,
                    "rho_a_predicted_ohm_m": 102.0 + a / 5.0,
                    "dc_normalised_residual": 0.5,
                    "m_mv_v": 5.0 + n,
                    "m_predicted_mv_v": 5.2 + n,
                    "ip_normalised_residual": -0.3,
                }
            )
    return pd.DataFrame(rows)


def _ip_run(root, line_id: str, *, northing: float = N0, station_crs: str = f"EPSG:{EPSG}"):
    """A finished ip.process run of one line: its verified 2.5-D collection and its records."""

    run = root / "runs" / f"ip-{line_id.lower()}" / "phases" / "11" / "scientific"
    scope = run / "inversion" / "IP_2D"
    scope.mkdir(parents=True)
    stem = f"{PREFIX}_Phase11_IP_Inversion_{line_id.replace('-', '_')}"
    stations = np.arange(0.0, 501.0, 50.0)
    easting, north = E0 + stations, np.full(stations.size, northing)
    if station_crs != f"EPSG:{EPSG}":
        from pyproj import Transformer

        easting, north = Transformer.from_crs(EPSG, station_crs, always_xy=True).transform(
            easting, north
        )
    metadata = {
        "line_id": line_id,
        "array": "pole-pole",
        "electrodes": len(stations),
        "electrode_spacing_m": 50.0,
        "max_separation_m": 200.0,
        "qc": {
            "input_readings": 40,
            "dc_used": 38,
            "ip_used": 38,
            "readings_by_reason": {
                "primary_voltage_below_minimum": 2,
                "decay_shape_warning_downweighted": 3,
            },
            "declared_exclusions": [],
        },
        "dc": {
            "status": "FIT_TARGET_REACHED",
            "normalised_rms": 1.01,
            "objective_normalised_rms": 0.95,
            "iterations": 12,
            "bounds": [-11.512925464970229, 2.302585092994046],
        },
        "ip": {
            "status": "FIT_TARGET_REACHED",
            "normalised_rms": 0.98,
            "objective_normalised_rms": 0.9,
            "iterations": 3,
            "bounds": [0.0, 0.5],
        },
        "depth_of_investigation": {
            "threshold": 0.4,
            "basis": {"dc": "sensitivity", "ip": "reference_pair"},
        },
        "class_section": {"chargeable_threshold_mv_v": 10.0},
        "model_support": {"decision_use": "eligible"},
        "station_crs": station_crs,
        "stations": [
            {"station_m": s, "easting": e, "northing": n, "elevation_m": GROUND}
            for s, e, n in zip(stations, easting, north, strict=True)
        ],
        "terrain_source": "",
    }
    (scope / f"{stem}_Metadata_v01.json").write_text(json.dumps(metadata), encoding="utf-8")
    _cells(line_id, northing).to_parquet(scope / f"{stem}_Model_v01.parquet")
    _readings(line_id).to_parquet(scope / f"{stem}_Data_v01.parquet")
    files = {
        path.name: {"bytes": path.stat().st_size, "sha256": sha256_file(path)}
        for path in sorted(scope.iterdir())
    }
    (scope / "IP_Collection.json").write_text(
        json.dumps(
            {"version": 1, "prefix": PREFIX, "method": "2D", "line_ids": [line_id], "files": files}
        ),
        encoding="utf-8",
    )
    (run / f"{PREFIX}_Phase11_IP_Line_Support_v01.json").write_text(
        json.dumps(
            {
                "lines": [
                    {"line_id": line_id, "instrument": "Elrec Pro", "acquired_local": "today"}
                ],
                "repeats": [],
            }
        ),
        encoding="utf-8",
    )
    (run / f"{PREFIX}_IP_Reciprocity.json").write_text(
        json.dumps({"paired_observations": 0, "observations": 40}), encoding="utf-8"
    )
    return run


def _spec(tmp_path, *, detail_lines=(), detail_crs=True):
    terrain = tmp_path / "terrain.tif"
    _terrain(terrain)
    boundary = _polygon(tmp_path / "licence.gpkg", (E0 - 200, N0 - 300, E0 + 700, N0 + 500))
    area = _polygon(tmp_path / "area.gpkg", (E0 - 100, N0 - 50, E0 + 600, N0 + 50), crs=detail_crs)
    spec = {
        "project": "Test licence",
        "epsg": EPSG,
        "boundary": boundary.name,
        "terrain": terrain.name,
        "detail_areas": [{"name": "Area A", "path": area.name, "lines": list(detail_lines)}],
    }
    path = tmp_path / "ip_package.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


def test_a_package_draws_every_line_of_its_runs(tmp_path):
    runs = [_ip_run(tmp_path, "L1"), _ip_run(tmp_path, "L2", northing=N0 + 300.0)]
    out = tmp_path / "out"
    result = execute(_spec(tmp_path), out, ip_runs=runs)

    assert result["lines"] == ["L1", "L2"]
    # L2 lies outside the area, so an area declaring no lines holds the line crossing it.
    assert result["detail_areas"] == {"Area A": ["L1"]}
    facts = json.loads((out / "IP_Package_Facts.json").read_text(encoding="utf-8"))
    pages = facts["pages"]
    assert [page.split("_", 3)[-1] for page in pages] == [
        "Summary.png",
        "Licence_Plan.png",
        "Line_L1_Sections.png",
        "Line_L1_Data_Fit.png",
        "Line_L2_Sections.png",
        "Line_L2_Data_Fit.png",
        "Area_A_Plan.png",
        "Area_A_Sections.png",
    ]
    assert all((out / "package" / page).is_file() for page in pages)
    assert len(PdfReader(out / facts["pdf"]).pages) == len(pages)
    # The area's own document opens with its plan and sections, then gives its line's sheets.
    area = [
        page.extract_text().replace(" ", "")
        for page in PdfReader(out / facts["area_pdfs"]["Area A"]).pages
    ]
    assert [next(name for name in pages if name in text) for text in area] == [
        pages[6],
        pages[7],
        pages[2],
        pages[3],
    ]
    line = facts["lines"][0]
    assert line["run_id"] == "ip-l1" and line["area"] == "Area A"
    assert line["dc_fit"]["normalised_rms"] == 1.01
    scales = line["colour_scales"]
    assert scales["chargeability"]["palette_name"] == "plasma"
    assert scales["resistivity"]["palette_name"] == "viridis"
    assert scales["resistivity"]["normalization"] == "log"
    assert facts["style_version"] == color_ramps.STYLE_VERSION
    # Every file the package read is listed with its hash.
    assert any(item["path"].endswith("IP_Collection.json") for item in facts["inputs"])


def test_each_line_is_stretched_over_its_own_cells_inside_its_doi(tmp_path):
    run = _ip_run(tmp_path, "L1")
    out = tmp_path / "out"
    execute(_spec(tmp_path), out, ip_runs=[run])
    scales = json.loads((out / "IP_Package_Facts.json").read_text(encoding="utf-8"))["lines"][0][
        "colour_scales"
    ]
    cells = _cells("L1", N0)
    # Cells inside the electrode spread and not held at the 0.1 ohm m bound may set either stretch.
    kept = (cells.along_m >= 0.0) & (cells.along_m <= 500.0) & (cells.resistivity_ohm_m > 0.2)
    # Chargeability: the IP DOI admits the top three layers; the 300 mV/V cells below it take no
    # part in the stretch.
    charge = cells.chargeability_mv_v[kept & (cells.doi_ip_index <= 0.4)]
    assert (scales["chargeability"]["minimum"], scales["chargeability"]["maximum"]) == (
        pytest.approx(tuple(np.percentile(charge, [2, 98])))
    )
    assert scales["chargeability"]["maximum"] < 300.0
    # Resistivity: the DC DOI admits the top layer alone.
    rho = cells.resistivity_ohm_m[kept & (cells.doi_dc_index <= 0.4)]
    assert scales["resistivity"]["minimum"] == pytest.approx(np.percentile(rho, 2))
    assert scales["resistivity"]["minimum"] > 0.1


def test_each_panels_doi_follows_its_own_index_by_the_runs_threshold(tmp_path):
    (line,) = read_runs([_ip_run(tmp_path, "L1")], EPSG)
    stations = line.stations.station_m.to_numpy(float)
    ip = station_doi_depths(line.cells, line.admitted("ip"), stations)
    dc = station_doi_depths(line.cells, line.admitted("dc"), stations)
    # The base of the deepest admitted cell: 75 m for the IP index (d / 200 <= 0.4) and 25 m for
    # the DC index (d / 50 <= 0.4).
    assert np.allclose(ip, 75.0) and np.allclose(dc, 25.0)


def test_stations_are_placed_in_the_package_crs_from_the_crs_their_section_declares(tmp_path):
    (line,) = read_runs([_ip_run(tmp_path, "L1", station_crs="EPSG:4326")], EPSG)
    assert line.stations.easting.to_numpy() == pytest.approx(E0 + np.arange(0.0, 501.0, 50.0))
    assert line.stations.northing.to_numpy() == pytest.approx(np.full(11, N0))


def test_a_line_inverted_by_two_runs_is_refused(tmp_path):
    first = _ip_run(tmp_path / "a", "L1")
    second = _ip_run(tmp_path / "b", "L1")
    with pytest.raises(ValueError, match="inverted by both"):
        read_runs([first, second], EPSG)


def test_a_changed_section_file_is_refused(tmp_path):
    run = _ip_run(tmp_path, "L1")
    model = next((run / "inversion" / "IP_2D").glob("*_Model_v01.parquet"))
    model.write_bytes(model.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="changed"):
        read_runs([run], EPSG)


def test_a_detail_area_without_a_crs_or_with_lines_no_run_inverted_is_refused(tmp_path):
    run = _ip_run(tmp_path, "L1")
    with pytest.raises(ValueError, match="declares no CRS"):
        execute(_spec(tmp_path, detail_crs=False), tmp_path / "out", ip_runs=[run])
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(ValueError, match="names lines no run inverted"):
        execute(_spec(other, detail_lines=["L9"]), other / "out", ip_runs=[run])


def test_every_panel_of_a_sheet_shares_one_horizontal_scale():
    shallow, deep = SimpleNamespace(z_span=300.0), SimpleNamespace(z_span=450.0)
    slots = [(0.06, 0.86, 0.70, 0.16), (0.06, 0.66, 0.70, 0.16)]
    exaggeration, rects = _layout(slots, [shallow, deep], 2000.0)  # ty: ignore[invalid-argument-type]
    (_, top_a, width_a, height_a), (_, top_b, width_b, height_b) = rects
    assert exaggeration >= 1.0
    assert width_a == pytest.approx(width_b)
    # The deeper line takes the taller panel, in proportion to its elevation range.
    assert height_b / height_a == pytest.approx(450.0 / 300.0)
    assert top_a + height_a == pytest.approx(0.86) and top_b + height_b == pytest.approx(0.66)


def _volume_run(root, line_ids=("L1",)):
    """A finished joint 3-D run over the lines: a cell model whose chargeability is 30 mV/V above
    900 m and 5 below, resolved (both DOI indices 0.1) above 850 m and not below (0.9), with two
    depth slices of each quantity, all listed in its verified 3-D collection."""

    import pyvista as pv
    import rasterio
    from rasterio.transform import from_origin

    run = root / "runs" / "ip-3d" / "phases" / "11" / "scientific"
    scope = run / "inversion" / "IP_3D"
    scope.mkdir(parents=True)
    grid = pv.ImageData(
        dimensions=(33, 9, 13), spacing=(25.0, 25.0, 25.0), origin=(E0 - 100.0, N0 - 100.0, 700.0)
    ).cast_to_unstructured_grid()
    z = np.asarray(grid.cell_centers().points)[:, 2]
    grid.cell_data["chargeability_mv_v"] = np.where(z > 900.0, 30.0, 5.0)
    grid.cell_data["resistivity_ohm_m"] = np.where(z > 900.0, 1000.0, 100.0)
    for name in ("sensitivity_doi_ip_index", "sensitivity_doi_dc_index"):
        grid.cell_data[name] = np.where(z > 850.0, 0.1, 0.9)
    grid.save(scope / "IP_3D_Chargeability_Model_v01.vtu")
    profile = {
        "driver": "GTiff", "width": 32, "height": 8, "count": 1, "dtype": "float32",
        "crs": f"EPSG:{EPSG}", "transform": from_origin(E0 - 100.0, N0 + 100.0, 25.0, 25.0),
    }  # fmt: skip
    for depth, charge, doi in ((25, 30.0, 0.1), (150, 5.0, 0.9)):
        for name, value in (
            ("Chargeability", charge),
            ("Resistivity", charge * 30.0),
            ("DOI_IP", doi),
            ("DOI_DC", doi),
        ):
            with rasterio.open(
                scope / f"IP_3D_{name}_Depth_{depth:03d}m_v01.tif", "w", **profile
            ) as out:
                out.write(np.full((8, 32), value, dtype="float32"), 1)
    metadata = {
        "chargeable_threshold_mv_v": 17.5,
        "depth_of_investigation": {"threshold": 0.4},
        "dc": {"status": "FIT_TARGET_REACHED", "normalised_rms": 1.1},
        "ip": {"status": "FIT_TARGET_REACHED", "normalised_rms": 1.2},
    }
    (scope / "IP_3D_Inversion_Metadata_v01.json").write_text(json.dumps(metadata), encoding="utf-8")
    files = {
        path.name: {"bytes": path.stat().st_size, "sha256": sha256_file(path)}
        for path in sorted(scope.iterdir())
    }
    (scope / "IP_Collection.json").write_text(
        json.dumps(
            {
                "version": 1,
                "prefix": PREFIX,
                "method": "3D",
                "line_ids": list(line_ids),
                "files": files,
            }
        ),
        encoding="utf-8",
    )
    return run


def test_a_joint_3d_model_is_drawn_beside_its_lines_and_in_depth_slices(tmp_path):
    from mining_pipeline.core.ip.package import read_volume
    from mining_pipeline.products.ip_package import _volume_section, line_section

    line_run = _ip_run(tmp_path, "L1")
    volume_run = _volume_run(tmp_path)
    out = tmp_path / "out"
    result = execute(_spec(tmp_path), out, ip_runs=[line_run], ip_volume_runs=[volume_run])
    assert result["volumes"] == ["ip-3d"]
    facts = json.loads((out / "IP_Package_Facts.json").read_text(encoding="utf-8"))
    pages = [page.split("_", 3)[-1] for page in facts["pages"]]
    assert pages[pages.index("Line_L1_Data_Fit.png") + 1] == "Line_L1_3D_Model.png"
    assert {"ip-3d_3D_Depth_025m.png", "ip-3d_3D_Depth_150m.png"} <= set(pages)
    volume = facts["volumes"][0]
    assert volume["lines"] == ["L1"] and volume["depths_m"] == [25.0, 150.0]
    assert volume["chargeable_threshold_mv_v"] == 17.5
    # The depth slices share one stretch over their resolved cells only: the 25 m slice.
    assert volume["colour_scales"]["chargeability"]["minimum"] == pytest.approx(30.0, abs=1e-6)
    assert any(
        item["path"].endswith("IP_3D_Chargeability_Model_v01.vtu") for item in facts["inputs"]
    )
    # The line's area document carries the 3-D sheets with its own.
    area = " ".join(
        page.extract_text().replace(" ", "")
        for page in PdfReader(out / facts["area_pdfs"]["Area A"]).pages
    )
    assert "Line_L1_3D_Model" in area and "ip-3d_3D_Depth_025m" in area

    # The 3-D panel holds the model's cells along the line on the line's own frame and stretch,
    # with its DOI where the resolved cells end (850 m) and the 3-D run's threshold.
    line = read_runs([line_run], EPSG)[0]
    s = line_section(line)
    v = _volume_section(line, s, read_volume(volume_run))
    assert v.scales is s.scales and v.line.chargeable_mv_v == 17.5
    column = int(np.argmin(np.abs(s.x - 250.0)))
    upper, lower = np.argmin(np.abs(s.z - 950.0)), np.argmin(np.abs(s.z - 800.0))
    assert v.fields["chargeability"][upper, column] == 30.0
    assert v.fields["chargeability"][lower, column] == 5.0
    assert v.doi["chargeability"][column] == pytest.approx(850.0, abs=DISPLAY)
