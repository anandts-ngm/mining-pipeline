"""ip.package and ip.volume-package draw finished ip.process runs as they stand, from each run's
own records: the 2.5-D sections, and the joint 3-D models."""

from __future__ import annotations

import json
import re
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from pypdf import PdfReader

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.ip.package import read_runs
from mining_pipeline.engine.workflows.ip_package import execute, execute_volumes
from mining_pipeline.products import color_ramps
from mining_pipeline.products.ip_package import _layout
from mining_pipeline.products.ip_section_display import station_doi_depths

EPSG = 32649
PREFIX = "TEST_Area"
FACTS = "Test_licence_IP_Package_Facts.json"
VOLUME_FACTS = "Test_licence_IP_3D_Package_Facts.json"
VOLUME_GPKG = "Test_licence_IP_3D_Package.gpkg"
E0, N0 = 600000.0, 5400000.0
GROUND = 1000.0
#: The display grid's step, the tolerance of a depth read off a section.
DISPLAY = 2.5
#: Two receivers' chargeabilities, measured over different decay windows.
IRIS_M = "IRIS M chargeability over 240-1840 ms after turn-off"
GDP32_MX = "Zonge GDP-32 Mx over 450-1100 ms"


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


def _cells(line_id: str, northing: float, *, north: bool = False) -> pd.DataFrame:
    """A section 0-500 m long, 25 m cells to 200 m deep, flat ground, running east from (E0,
    ``northing``), or north where ``north``. The IP index admits the top three layers (to 75 m)
    and the DC index the top layer (to 25 m) at 0.4."""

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
            "easting": E0 if north else E0 + a,
            "northing": northing + a if north else northing,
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


def _ip_run(
    root, line_id: str, *, northing: float = N0, station_crs: str = f"EPSG:{EPSG}",
    north: bool = False,
):  # fmt: skip
    """A finished ip.process run of one line, running east from (E0, ``northing``) or north
    where ``north``: its verified 2.5-D collection and its records."""

    run = root / "runs" / f"ip-{line_id.lower()}" / "phases" / "11" / "scientific"
    scope = run / "inversion" / "IP_2D"
    scope.mkdir(parents=True)
    stem = f"{PREFIX}_Phase11_IP_Inversion_{line_id.replace('-', '_')}"
    stations = np.arange(0.0, 501.0, 50.0)
    easting, northings = E0 + stations, np.full(stations.size, northing)
    if north:
        easting, northings = np.full(stations.size, E0), northing + stations
    if station_crs != f"EPSG:{EPSG}":
        from pyproj import Transformer

        easting, northings = Transformer.from_crs(EPSG, station_crs, always_xy=True).transform(
            easting, northings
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
        "model_support": {
            "fit_status": "DC FIT_TARGET_REACHED; IP FIT_TARGET_REACHED",
            "doi_state": "computed",
            "decision_use": "eligible",
            "decision_basis": "DC and IP fits reached their target.",
        },
        "station_crs": station_crs,
        "stations": [
            {"station_m": s, "easting": e, "northing": n, "elevation_m": GROUND}
            for s, e, n in zip(stations, easting, northings, strict=True)
        ],
        "terrain_source": "",
        "vertical_datum": "EGM2008",
    }
    (scope / f"{stem}_Metadata_v01.json").write_text(json.dumps(metadata), encoding="utf-8")
    _cells(line_id, northing, north=north).to_parquet(scope / f"{stem}_Model_v01.parquet")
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
        json.dumps({"paired_observations": 4, "observations": 40}), encoding="utf-8"
    )
    pd.DataFrame(
        {
            "line_id": [line_id] * 40,
            "has_dc_reciprocal": [True] * 4 + [False] * 36,
            "dc_reciprocal_relative_error": [0.02, 0.03, 0.05, 0.10] + [np.nan] * 36,
        }
    ).to_csv(run / f"{PREFIX}_IP_Observations_QC.csv", index=False)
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


def _facts(out, name: str = FACTS) -> dict:
    return json.loads((out / "package" / name).read_text(encoding="utf-8"))


def test_each_line_carries_its_own_reciprocal_readings_not_its_runs(tmp_path):
    from mining_pipeline.core.ip.package import line_reciprocity

    table = tmp_path / "readings.csv"
    pd.DataFrame(
        {
            "line_id": ["Line-1", "Line-1", "Line-1", "Line-2", "Line-2"],
            "has_dc_reciprocal": [True, False, True, False, False],
            "dc_reciprocal_relative_error": [0.02, np.nan, 0.04, np.nan, np.nan],
        }
    ).to_csv(table, index=False)
    found = line_reciprocity(table)
    assert found["Line-1"]["paired_observations"] == 2
    assert found["Line-1"]["observations"] == 3
    assert found["Line-1"]["median_relative_error"] == pytest.approx(0.03)
    assert found["Line-2"] == {
        "paired_observations": 0,
        "observations": 2,
        "median_relative_error": None,
        "p95_relative_error": None,
    }
    # The package reads the line's own count from the run's per-reading table.
    (line,) = read_runs([_ip_run(tmp_path, "L1")], EPSG)
    assert (line.reciprocity["paired_observations"], line.reciprocity["observations"]) == (4, 40)
    assert line.reciprocity["median_relative_error"] == pytest.approx(0.04)


def test_a_3d_slice_stretch_leaves_out_the_cells_held_at_an_inversion_bound(tmp_path):
    import rasterio
    from rasterio.transform import from_origin

    from mining_pipeline.products.ip_section_display import volume_scale

    profile = {
        "driver": "GTiff", "width": 8, "height": 4, "count": 1, "dtype": "float32",
        "crs": f"EPSG:{EPSG}", "transform": from_origin(E0, N0, 25.0, 25.0),
    }  # fmt: skip
    # Half the resolved cells sit at the 100,000 ohm m ceiling of the licence standard.
    rho = np.where(
        np.arange(32).reshape(4, 8) % 2, 100_000.0, np.linspace(50, 2000, 32).reshape(4, 8)
    )
    paths = {}
    for name, values in (("resistivity", rho), ("doi_dc", np.full((4, 8), 0.1))):
        paths[name] = tmp_path / f"{name}.tif"
        with rasterio.open(paths[name], "w", **profile) as out:
            out.write(values.astype("float32"), 1)
    volume = SimpleNamespace(
        metadata={
            "dc": {"bounds": [-11.512925464970229, 2.302585092994046]},
            "ip": {"bounds": [0.0, 0.5]},
        },
        slices={25.0: paths},
        doi_threshold=0.4,
    )
    scale = volume_scale(volume, "resistivity")
    assert scale.maximum < 2_000.0
    # A run that records no bounds keeps every resolved cell.
    assert (
        volume_scale(SimpleNamespace(**{**vars(volume), "metadata": {}}), "resistivity").maximum
        > 10_000.0
    )


def test_a_package_draws_every_line_of_its_runs(tmp_path):
    runs = [_ip_run(tmp_path, "L1"), _ip_run(tmp_path, "L2", northing=N0 + 300.0)]
    out = tmp_path / "out"
    result = execute(_spec(tmp_path), out, ip_runs=runs)

    assert result["lines"] == ["L1", "L2"]
    # L2 lies outside the area, so an area declaring no lines holds the line crossing it.
    assert result["detail_areas"] == {"Area A": ["L1"]}
    assert result["package"] == "package/Test_licence_IP_Package.pdf"
    facts = _facts(out)
    pages = facts["pages"]
    sheets = [page.split("_", 3)[-1] for page in pages]
    # The fit confidence and the chargeable ground follow the summary; each line's data fit
    # follows its sections. One receiver's lines have no receivers sheet.
    assert sheets == [
        "Summary.png",
        "Fit_Confidence.png",
        "Chargeable_Ground_01.png",
        "Licence_Plan.png",
        "Line_Notes.png",
        "Line_L1_Sections.png",
        "Line_L1_Data_Fit.png",
        "Line_L2_Sections.png",
        "Line_L2_Data_Fit.png",
        "Area_A_Plan.png",
        "Methods.png",
        "Sources.png",
        "Terms_Used.png",
    ]
    # Table 1 is a file of its own beside the PDF, not sheets of it.
    assert (out / "package" / "Test_licence_IP_Package_JORC_Table1.csv").is_file()
    assert all((out / "package" / page).is_file() for page in pages)
    assert len(PdfReader(out / "package" / facts["pdf"]).pages) == len(pages)
    # The area's own document opens with its plan, then its own notes to the line pages, drawn
    # for it alone and of its line alone (Altan Jim's held all the licence's lines, documents
    # audit of 5 December 2026), then its lines' sheets, one line a page, and closes with the
    # package's Methods and Sources and the terms its own pages print, which name the document.
    document = facts["area_pdfs"]["Area A"]
    area = [
        page.extract_text().replace(" ", "") for page in PdfReader(out / "package" / document).pages
    ]
    assert [next(name for name in [*pages, document] if name in text) for text in area] == [
        pages[9],
        document,
        pages[5],
        pages[6],
        *pages[10:12],
        document,
    ]
    package_notes = PdfReader(out / "package" / facts["pdf"]).pages[4].extract_text()
    assert "L2" in package_notes.replace(" ", "")
    assert "NotestothelinepagesofAreaA" in area[1]
    assert "L1" in area[1] and "L2" not in area[1]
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


def test_a_package_writes_the_standard_outputs_beside_its_sheets(tmp_path):
    import zipfile

    import geopandas as gpd

    runs = [_ip_run(tmp_path, "L1"), _ip_run(tmp_path, "L2", northing=N0 + 300.0)]
    out = tmp_path / "out"
    execute(_spec(tmp_path), out, ip_runs=runs)
    package = out / "package"
    index = json.loads((package / "Test_licence_IP_Package_Index.json").read_text("utf-8"))
    roles = {item["file"]: item["role"] for item in index["outputs"]}
    assert roles[FACTS] == "facts"
    assert roles["Test_licence_IP_Package.pdf"] == "report"
    assert roles["Test_licence_IP_Area_A.pdf"] == "report"
    assert roles["Test_licence_IP_Package.gpkg"] == "layers"
    assert roles["Test_licence_IP_Package.qgz"] == "project"
    assert roles["Test_licence_IP_Package_Sources.csv"] == "sources"
    assert {
        f"tables/{name}.csv"
        for name in ("lines", "readings_set_aside", "fits", "colour_scales", "chargeable_stretches")
    } <= {file for file, role in roles.items() if role == "table"}
    # No joint 3-D model, so no rasters.
    assert not any(role == "raster" for role in roles.values())

    gpkg = package / "Test_licence_IP_Package.gpkg"
    lines = gpd.read_file(gpkg, layer="lines")
    assert list(lines.line_id) == ["L1", "L2"] and list(lines.detail_area) == ["Area A", ""]
    assert {"run_id", "length_m", "chargeable_threshold_mv_v", "dc_nrms"} <= set(lines.columns)
    electrodes = gpd.read_file(gpkg, layer="electrodes")
    assert len(electrodes) == 22 and {"line_id", "station_m"} <= set(electrodes.columns)
    assert sorted(electrodes[electrodes.line_id == "L1"].station_m) == list(np.arange(0, 501, 50.0))
    # The sections' chargeable cells (2-20 mV/V above 100 m) reach the 10 mV/V threshold inside
    # the IP DOI (75 m), so each line has stretches within its electrode spread.
    stretches = gpd.read_file(gpkg, layer="chargeable_stretches")
    assert set(stretches.line_id) == {"L1", "L2"}
    assert (stretches.from_m >= 0.0).all() and (stretches.to_m <= 500.0).all()
    assert (stretches.peak_mv_v >= 10.0).all() and (stretches.top_depth_m <= 75.0).all()
    assert {"areas", "licence"} <= set(gpd.list_layers(gpkg).name)
    # Each table carries the style it is drawn with.
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(gpkg)) as db:
        styled = {row[0] for row in db.execute("SELECT f_table_name FROM layer_styles")}
    assert {"lines", "electrodes", "chargeable_stretches", "areas", "licence"} <= styled

    fits = pd.read_csv(package / "tables" / "fits.csv")
    assert len(fits) == 4 and set(fits.quantity) == {"DC", "IP"}
    assert fits[(fits.lines == "L1") & (fits.quantity == "DC")].normalised_rms.item() == 1.01
    set_aside = pd.read_csv(package / "tables" / "readings_set_aside.csv")
    assert set(set_aside.effect) == {"set aside", "down-weighted"}
    with zipfile.ZipFile(package / "Test_licence_IP_Package.qgz") as archive:
        project = archive.read(archive.namelist()[0]).decode("utf-8")
    assert "Test_licence_IP_Package.gpkg|layername=chargeable_stretches" in project
    sources = pd.read_csv(package / "Test_licence_IP_Package_Sources.csv").fillna("")
    assert any(path.endswith("licence.gpkg") for path in sources.path)

    # Every package closes the same way: Methods, then Sources, then the terms its pages print.
    pages = _facts(out)["pages"]
    assert [page.split("_", 3)[-1] for page in pages[-3:]] == [
        "Methods.png",
        "Sources.png",
        "Terms_Used.png",
    ]


def test_table_1_gathers_each_lines_array_readings_fits_and_the_3d_model(tmp_path):
    from mining_pipeline.products import table1

    runs = [_ip_run(tmp_path, "L1"), _ip_run(tmp_path, "L2", northing=N0 + 300.0)]
    out = tmp_path / "out"
    execute(_spec(tmp_path), out, ip_runs=runs)
    package = out / "package"
    index = json.loads((package / "Test_licence_IP_Package_Index.json").read_text("utf-8"))
    roles = {item["file"]: item["role"] for item in index["outputs"]}
    assert roles["Test_licence_IP_Package_JORC_Table1.csv"] == "jorc table 1"
    table = pd.read_csv(
        package / "Test_licence_IP_Package_JORC_Table1.csv", encoding="utf-8-sig"
    ).fillna("")
    assert list(dict.fromkeys(table.criterion)) == [name for _, name in table1.CRITERIA]

    def held(criterion: str) -> str:
        return " ".join(table[table.criterion == criterion].statement)

    sampling = held(table1.SAMPLING)
    assert (
        "L1: pole-pole array, 11 electrodes 50 m apart over 500 m; receiver Elrec Pro" in sampling
    )
    assert "L2: pole-pole array" in sampling
    quality = held(table1.QUALITY)
    assert "38 in the DC fit" in quality and "2 primary voltage at or below the minimum" in quality
    assert "readings to 200 m" in held(table1.SPACING)
    # A line names the datum its section's heights are measured from.
    assert "L1:" in held(table1.LOCATION) and "heights above EGM2008" in held(table1.LOCATION)
    # Both lines run east-west.
    assert "L1 bears 090-270 degrees (grid)" in held(table1.ORIENTATION)
    assert "L1: chargeable threshold 10.0 mV/V" in held(table1.AGGREGATION)
    other = held(table1.OTHER_DATA)
    assert "DC fit: nRMS 1.01, target reached" in other and "reference pair index" in other
    assert "Joint 3-D model" not in " ".join(table.statement)
    sources = table[table.criterion == table1.SAMPLING].source
    assert sources.str.startswith("ip.process run ip-l").all()
    for criterion in (table1.LOGGING, table1.SECURITY, table1.WIDTHS, table1.FURTHER):
        assert held(criterion) == table1.NOT_HELD

    # The IP 3-D package's Table 1 states the joint 3-D model, not the lines' 2.5-D fits.
    volumes = tmp_path / "volumes"
    execute_volumes(_spec(tmp_path), volumes, ip_runs=runs, ip_volume_runs=[_volume_run(tmp_path)])
    table = pd.read_csv(
        volumes / "package" / "Test_licence_IP_3D_Package_JORC_Table1.csv", encoding="utf-8-sig"
    ).fillna("")
    assert "Joint 3-D model ip-3d: chargeable threshold 17.5 mV/V" in held(table1.AGGREGATION)
    other = held(table1.OTHER_DATA)
    assert "Joint 3-D model ip-3d of L1" in other and "depth slices at 25, 150 m" in other
    assert "L1: pole-pole array" not in held(table1.SAMPLING)


def test_a_chargeable_stretch_is_where_the_section_s_cells_reach_its_threshold_inside_its_doi():
    from mining_pipeline.products.ip_package_outputs import chargeable_stretches

    x = np.arange(0.0, 100.1, DISPLAY)
    z = np.arange(900.0, 1000.1, DISPLAY)
    ground = np.full(x.size, 1000.0)
    field = np.full((z.size, x.size), 5.0)
    # 20 mV/V between 10 and 20 m deep over stations 25 to 47.5; 30 mV/V at 60 m deep at
    # station 75, below the 50 m DOI, which no stretch takes.
    depth = 1000.0 - z
    field[np.ix_((depth >= 10.0) & (depth <= 20.0), (x >= 25.0) & (x <= 47.5))] = 20.0
    field[np.ix_(np.abs(depth - 60.0) < 1.0, x == 75.0)] = 30.0
    stations = pd.DataFrame(
        {"station_m": [0.0, 100.0], "easting": [E0, E0 + 100.0], "northing": [N0, N0]}
    )
    line = SimpleNamespace(
        line_id="L1", run_id="run", chargeable_mv_v=10.0, stations=stations,
        electrode_from=0.0, electrode_to=100.0,
    )  # fmt: skip
    # The stretches are read from the cells under each pixel, not from the drawing interpolated
    # between their centres, whose values here never reach the threshold.
    section = SimpleNamespace(
        line=line, x=x, z=z, ground=ground, fields={"chargeability": np.full_like(field, 5.0)},
        cell_fields={"chargeability": field}, doi={"chargeability": np.full(x.size, 950.0)},
    )  # fmt: skip
    (stretch,) = chargeable_stretches(section)  # ty: ignore[invalid-argument-type]
    assert (stretch["from_m"], stretch["to_m"]) == (25.0 - DISPLAY / 2, 47.5 + DISPLAY / 2)
    assert stretch["peak_mv_v"] == 20.0 and stretch["top_depth_m"] == 10.0
    assert 10.0 <= stretch["peak_depth_m"] <= 20.0
    assert stretch["base_depth_m"] == 20.0 and stretch["median_mv_v"] == 20.0
    # It ends 30 m above the DOI, so the readings see where it ends.
    assert stretch["open_at_depth"] is False
    assert stretch["geometry"].bounds == pytest.approx(
        (E0 + 25.0 - DISPLAY / 2, N0, E0 + 47.5 + DISPLAY / 2, N0)
    )
    # Chargeable ground down to the DOI line is open at depth: where it ends is not seen.
    field[np.ix_((depth >= 10.0) & (depth <= 50.0), (x >= 25.0) & (x <= 47.5))] = 20.0
    field[np.ix_((depth >= 30.0) & (depth <= 50.0), x == 40.0)] = 26.0
    (deep,) = chargeable_stretches(section)  # ty: ignore[invalid-argument-type]
    assert deep["open_at_depth"] is True and deep["base_depth_m"] == 50.0
    assert deep["peak_mv_v"] == 26.0 and deep["median_mv_v"] == 20.0


def test_the_chargeable_cells_below_a_sections_doi_line_are_counted():
    from mining_pipeline.products.ip_package_outputs import chargeable_below_doi

    cells = pd.DataFrame(
        {
            "along_m": [10.0, 10.0, 30.0, 30.0, 150.0],
            "elevation_m": [990.0, 940.0, 940.0, 920.0, 920.0],
            "chargeability_mv_v": [12.0, 12.0, 5.0, 11.0, 30.0],
        }
    )
    line = SimpleNamespace(
        cells=cells, chargeable_mv_v=10.0, electrode_from=0.0, electrode_to=100.0
    )
    x = np.arange(0.0, 100.1, DISPLAY)
    section = SimpleNamespace(line=line, x=x, doi={"chargeability": np.full(x.size, 950.0)})
    # Above the line (990 m), under the threshold (5 mV/V) and beyond the spread (150 m) are
    # not counted.
    assert chargeable_below_doi(section) == 2  # ty: ignore[invalid-argument-type]


def test_a_lines_fit_confidence_is_read_from_its_runs_records():
    from mining_pipeline.products.ip_package_outputs import fit_confidence

    metadata = {
        "dc": {"normalised_rms": 1.4, "objective_normalised_rms": 1.0, "large_residuals": 10,
               "target_phi_d": 200, "status": "FIT_TARGET_REACHED"},
        "ip": {"normalised_rms": 1.1, "objective_normalised_rms": 0.98, "large_residuals": 0,
               "target_phi_d": 198, "status": "FIT_TARGET_REACHED"},
        "sensitivity_ensemble": {"accepted_members": 6, "total_members": 9},
        "depth_of_investigation": {"agreement": {"ip": {"agreeing_fraction": 0.9}}},
    }  # fmt: skip
    found = fit_confidence(SimpleNamespace(metadata=metadata))
    assert found["dc_nrms"] == 1.4 and found["dc_robust_nrms"] == 1.0
    assert found["dc_share_beyond_3"] == 0.05 and found["ip_share_beyond_3"] == 0.0
    assert (found["ensemble_accepted"], found["ensemble_members"]) == (6, 9)
    assert found["doi_agreement_ip"] == 0.9 and found["doi_agreement_dc"] is None
    # A run with no ensemble and no fit record says so rather than a number.
    bare = fit_confidence(SimpleNamespace(metadata={}))
    assert bare["ensemble_members"] is None and bare["ip_share_beyond_3"] is None


def test_the_threshold_rule_names_each_chargeability_definitions_floor():
    from mining_pipeline.products.ip_package_outputs import threshold_rule_words

    lines = [
        SimpleNamespace(metadata={"chargeable_zones": {"definition": IRIS_M, "floor_mv_v": 8.0}}),
        SimpleNamespace(
            metadata={"chargeable_zones": {"definition": GDP32_MX, "floor_mv_v": 16.7}}
        ),
        SimpleNamespace(metadata={"chargeable_zones": {"definition": IRIS_M, "floor_mv_v": 8.0}}),
    ]
    words = threshold_rule_words(lines)
    assert f"8 mV/V for {IRIS_M}; 16.7 mV/V for {GDP32_MX}" in words
    assert words.endswith("90th percentile by area inside its IP depth of investigation")


def test_the_doi_line_is_a_running_median_over_the_same_ground_on_every_line():
    from mining_pipeline.products.ip_section_display import (
        DOI_MEDIAN_HALF_WIDTH_M,
        running_median,
    )

    assert DOI_MEDIAN_HALF_WIDTH_M == 100.0
    depths = np.array([10.0, 10.0, 90.0, 10.0, 10.0, np.nan])
    # 50 m stations: five stations within 100 m either side; the spike is gone.
    fine = running_median(depths, np.arange(6) * 50.0, DOI_MEDIAN_HALF_WIDTH_M)
    assert fine[2] == 10.0
    # 100 m stations: three, so the same 200 m of ground.
    coarse = running_median(depths, np.arange(6) * 100.0, DOI_MEDIAN_HALF_WIDTH_M)
    assert coarse[1] == 10.0 and coarse[2] == 10.0
    # Near an end the window holds the stations there are, and a station without a depth is
    # left out of its neighbours' median.
    assert coarse[5] == 10.0 and fine[0] == 10.0


def test_the_notes_say_once_what_every_line_or_most_of_them_say_alike(monkeypatch):
    from mining_pipeline.products import ip_package

    def facts(_c, line):
        return [
            ("run", "Run r1."),
            ("survey", f"{line.line_id} survey."),
            ("array", "Pole-dipole." if line.line_id != "C" else "Dipole-dipole."),
            ("instrument", "Receiver X."),
            ("decision", "Decision use: eligible."),
        ]

    monkeypatch.setattr(ip_package, "_line_facts", facts)
    lines = [SimpleNamespace(line_id=name) for name in "ABC"]
    context = SimpleNamespace(lines=lines, area_of=lambda _line_id: "")
    notes = ip_package._sections_notes(context)  # ty: ignore[invalid-argument-type]
    shared = notes.index("Every line")
    assert notes[shared + 1] == "  Run r1. Receiver X. Decision use: eligible."
    usual = notes.index("Unless a line's record below says otherwise")
    assert notes[usual + 1] == "  Pole-dipole."
    each = notes[notes.index("Each line") + 1 :]
    assert each == ["  A: A survey.", "  B: B survey.", "  C: C survey. Dipole-dipole."]


def test_readings_set_aside_at_named_potential_electrodes_are_not_called_whole_injections():
    from mining_pipeline.products.ip_package_outputs import declared_notes

    whole = {"current_electrodes_m": [400.0], "readings": 16, "reason": "Typed current. More."}
    single = {
        "current_electrodes_m": [1550.0],
        "potential_electrodes_m": [1650.0, 1700.0, 1750.0],
        "readings": 3,
        "reason": "Far below their neighbours. More.",
    }
    line = SimpleNamespace(
        line_id="ZN-L3", metadata={"qc": {"declared_exclusions": [whole, single]}}
    )
    assert declared_notes(SimpleNamespace(lines=[line])) == [  # ty: ignore[invalid-argument-type]
        "ZN-L3: injections at A = 400 m set aside by declaration (16 readings): Typed current.",
        "ZN-L3: readings of the injections at A = 1550 m with M at 1650, 1700, 1750 m set "
        "aside by declaration (3 readings): Far below their neighbours.",
    ]


def test_each_line_is_stretched_over_its_own_cells_inside_its_doi(tmp_path):
    run = _ip_run(tmp_path, "L1")
    out = tmp_path / "out"
    execute(_spec(tmp_path), out, ip_runs=[run])
    scales = _facts(out)["lines"][0]["colour_scales"]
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


def test_a_section_is_drawn_in_full_colour_below_its_doi_line():
    from mining_pipeline.products import map_sheets
    from mining_pipeline.products.ip_package import _draw_section

    x, z = np.arange(0.0, 100.0, 2.5), np.arange(700.0, 800.0, 2.5)
    field = np.tile(np.linspace(1.0, 10.0, len(z))[:, None], (1, len(x)))
    style = color_ramps.quantity_style("chargeability", unit="mV/V")
    s = SimpleNamespace(
        x=x,
        z=z,
        fields={"chargeability": field},
        scales={"chargeability": color_ramps.resolve_scale(style, field)},
        doi={"chargeability": np.full(len(x), 760.0)},
        ground=np.full(len(x), 797.5),
        stations=x[::4],
        station_ground=np.full(len(x[::4]), 797.5),
        line=SimpleNamespace(chargeable_mv_v=5.0),
        base=None,
        unmodelled=None,
    )
    figure = map_sheets.new_sheet()
    _draw_section(
        figure, (0.1, 0.1, 0.8, 0.8), s,  # ty: ignore[invalid-argument-type]
        "chargeability", limits=(0.0, 100.0, 700.0, 800.0), title="L1",
    )  # fmt: skip
    image = np.asarray(figure.axes[0].images[0].get_array())
    # Every cell keeps its whole colour, above and below the DOI line alike.
    assert (image[..., 3] == 255).all()
    assert np.array_equal(image, color_ramps.colourize(field, s.scales["chargeability"]))
    # The page shows the section only below its ground line, at 797.5 m, the pixels the line
    # crosses cut at it.
    axes = figure.axes[0]
    clip = axes.images[0].get_clip_path().get_fully_transformed_path()
    for elevation, inside in ((797.4, True), (797.6, False), (701.0, True)):
        for station in (1.0, 50.0, 98.0):
            point = axes.transData.transform((station, elevation))
            assert clip.contains_point(point) == inside


def test_a_depth_slice_draws_the_edge_of_its_doi_as_the_sections_draw_their_doi_line():
    from matplotlib.contour import ContourSet

    from mining_pipeline.products import map_sheets
    from mining_pipeline.products.ip_package import _draw_doi_edge
    from mining_pipeline.products.ip_section_display import DOI_LINE

    values = np.ones((20, 20))
    values[:, :2] = np.nan
    index = np.tile(np.linspace(0.0, 1.0, 20), (20, 1))
    xs, ys = np.arange(20.0), np.arange(20.0)
    axes = map_sheets.new_sheet().add_subplot()
    _draw_doi_edge(axes, xs, ys, values, index, 0.5)
    (edge,) = axes.collections
    assert isinstance(edge, ContourSet) and list(edge.levels) == [0.5]
    assert edge.get_path_effects() == DOI_LINE["path_effects"]
    # A slice wholly inside, or wholly beyond, its DOI has no edge to draw.
    axes.clear()
    _draw_doi_edge(axes, xs, ys, values, np.zeros_like(index), 0.5)
    assert not axes.collections


def test_each_page_draws_its_line_at_the_true_scale_that_fills_its_panels():
    """A page's panels share one true scale and take their slots' whole width (the owner's
    decision of 7 December 2026): a long shallow line fills the width and shows more ground
    below, a short deep one keeps the slots' height and runs on past both its ends alike."""

    from mining_pipeline.products import map_sheets

    sheet_w, sheet_h = map_sheets.SHEET_SIZE_IN
    slots = [(0.06, 0.86, 0.70, 0.16), (0.06, 0.66, 0.70, 0.16)]
    for length, depth in ((2000.0, 300.0), (500.0, 450.0)):
        section = SimpleNamespace(
            x=np.array([0.0, length]), z=np.array([800.0 - depth, 800.0]),
            x_span=length, z_span=depth,
        )  # fmt: skip
        placed = _layout(slots, [section, section])  # ty: ignore[invalid-argument-type]
        for (rect, (x0, x1, z0, z1)), (left, top, width, height) in zip(placed, slots, strict=True):
            # The panel is its slot, whatever the line's length.
            assert rect == pytest.approx((left, top - height, width, height))
            # A metre along the line is as long on the sheet as a metre in depth.
            assert (rect[2] * sheet_w) / (x1 - x0) == pytest.approx((rect[3] * sheet_h) / (z1 - z0))
            # The panel spans the line's electrode spread, centred on it.
            first, last = -DISPLAY / 2, length - DISPLAY / 2
            assert x0 <= first + 1e-9 and x1 >= last - 1e-9
            assert first - x0 == pytest.approx(x1 - last)
            assert z1 == pytest.approx(800.0 + DISPLAY / 2) and z1 - z0 >= depth - 1e-9
        (_, (x0, x1, z0, z1)), _ = placed
        if length == 2000.0:
            # The long line fills the width and the panel shows more ground below it.
            assert (x0, x1) == pytest.approx((-DISPLAY / 2, length - DISPLAY / 2))
            assert z1 - z0 > depth
        else:
            # The short deep line keeps its full depth and runs on past both its ends.
            assert x1 - x0 > length + 100.0 and z1 - z0 == pytest.approx(depth)


def test_sections_fill_their_panels_at_one_scale_growing_along_or_down_never_back_or_up():
    """A section with no ends of its own, such as a plane along a hole, fills its panel."""

    from mining_pipeline.products.ip_section_display import section_views

    size = (10.0, 5.0)
    rects = [(0.1, 0.5, 0.4, 0.4), (0.1, 0.0, 0.4, 0.4)]  # each 4 x 2 inches
    # A long shallow section sets the scale along the plane; the panel shows more below it.
    ((x0, x1, z0, z1),) = section_views([(0, 3000, 500, 800)], rects[:1], size)
    assert (x0, x1, z0, z1) == pytest.approx((0, 3000, -700, 800))
    # A short deep one sets it in depth; the panel shows more of the plane along.
    ((x0, x1, z0, z1),) = section_views([(100, 400, 500, 800)], rects[:1], size)
    assert (x0, x1, z0, z1) == pytest.approx((100, 700, 500, 800))
    # Two sections on one sheet share the scale at which both fit: the deeper one's.
    shallow, deep = section_views([(0, 600, 700, 800), (0, 600, 500, 800)], rects, size)
    assert deep == pytest.approx((0, 600, 500, 800))
    assert shallow == pytest.approx((0, 600, 500, 800))


def test_a_section_along_a_line_takes_its_panel_s_whole_width_at_one_true_scale():
    from mining_pipeline.products.ip_section_display import line_views, scale_denominator

    size = (10.0, 5.0)
    rects = [(0.1, 0.5, 0.4, 0.4), (0.1, 0.0, 0.4, 0.4)]  # each 4 x 2 inches
    # A long shallow line fills the panel's width; the panel shows more below it.
    (view,) = line_views([(0, 3000, 500, 800)], rects[:1], size)
    assert view == pytest.approx((0, 3000, -700, 800))
    assert scale_denominator(view[:2], rects[0], size) == pytest.approx(3000 / (4 * 0.0254))
    # A short deep one keeps true scale and runs on past both its ends alike, 150 m each way.
    (view,) = line_views([(100, 400, 500, 800)], rects[:1], size)
    assert view == pytest.approx((-50, 550, 500, 800))
    # Two panels of one page share the scale at which both fit.
    shallow, deep = line_views([(0, 600, 700, 800), (0, 600, 500, 800)], rects, size)
    assert deep == pytest.approx((0, 600, 500, 800)) and shallow == pytest.approx(deep)


def _refined_cells() -> pd.DataFrame:
    """A tree mesh's cells as a 2.5-D run writes them: one 20 m cell beside four 10 m cells under
    a surface at 1000 m, the mesh laid from 3.7 m along, off every 2.5 m display step."""

    return pd.DataFrame(
        {
            "along_m": [13.7, 28.7, 38.7, 28.7, 38.7],
            "elevation_m": [990.0, 995.0, 995.0, 985.0, 985.0],
            "depth_m": [10.0, 5.0, 5.0, 15.0, 15.0],
            "cell_m": [20.0, 10.0, 10.0, 10.0, 10.0],
            "chargeability_mv_v": [1.0, 2.0, 3.0, 4.0, 5.0],
            "resistivity_ohm_m": [10.0, 20.0, 30.0, 40.0, 50.0],
        }
    )


def test_a_point_reads_the_cell_that_contains_it_either_side_of_a_cell_edge():
    from mining_pipeline.products.ip_section_display import cell_index

    index = cell_index(_refined_cells())
    assert index.at([23.6, 23.8, 33.6, 33.8], [999.0, 999.0, 989.9, 990.1]).tolist() == [
        0,
        1,
        3,
        2,
    ]
    assert index.at([3.6, 43.8, 20.0], [990.0, 990.0, 1000.5]).tolist() == [-1, -1, -1]


def _grid_line():
    """A line over four by three 10 m cells under flat ground at 1000 m, centres at 5-35 m along
    and 995, 985 and 975 m, so the 2.5 m display grid laid from the first electrode at 5 m has a
    pixel on every centre. Chargeability rises 1 mV/V a metre along and 0.5 a metre down;
    resistivity is ten times larger with each cell along."""

    along, depth = np.meshgrid(np.arange(5.0, 40.0, 10.0), np.arange(5.0, 30.0, 10.0))
    along, depth = along.ravel(), depth.ravel()
    cells = pd.DataFrame(
        {
            "along_m": along,
            "elevation_m": GROUND - depth,
            "depth_m": depth,
            "cell_m": 10.0,
            "chargeability_mv_v": along + depth / 2,
            "resistivity_ohm_m": 10.0 ** (1.0 + (along - 5.0) / 10.0),
            # Every cell inside both depths of investigation.
            "doi_index": 0.1,
            "doi_dc_index": 0.1,
        }
    )
    line = SimpleNamespace(
        cells=cells,
        electrode_from=5.0,
        electrode_to=40.0,
        stations=pd.DataFrame({"station_m": [5.0, 40.0]}),
        bounds=None,
        doi_threshold=0.4,
    )
    return line, cells


def test_a_section_reaches_its_panels_foot_unmodelled_below_its_model_base():
    """A panel at true scale reaches below the model's last cells: the section is drawn down to
    the panel's foot, the added rows blank and marked unmodelled for the page to hatch, the
    model's own drawing and the colour stretches as they were, nothing above the ground, the
    cells under the added rows none, and the model's base kept for the page's dashed line."""

    from mining_pipeline.products.ip_section_display import flush, line_section

    line, _cells = _grid_line()
    s = line_section(line)
    low = float(s.z.min()) - 40.0
    out = flush(s, low)
    assert out.z.min() <= low + 2.5 and np.all(np.diff(out.z) > 0)
    below = out.z[:, None] <= out.ground[None, :]
    added = out.z < s.z.min()
    kept = ~added
    order = np.argsort(s.z)
    # The colour stretches and DOI lines are the cells', which the hatch does not touch.
    assert out.scales is s.scales and out.doi is s.doi
    assert out.base is not None and out.unmodelled is not None
    for name in ("chargeability", "resistivity"):
        drawn = out.fields[name]
        # The model's rows are drawn as before; the added rows are blank and unmodelled.
        assert np.array_equal(drawn[kept], s.fields[name][order], equal_nan=True)
        assert np.isnan(drawn[added]).all() and out.unmodelled[name][added].all()
        # Every pixel under the ground is drawn from the model or hatched, never both.
        model = np.isfinite(drawn)
        assert np.array_equal(model | out.unmodelled[name], below)
        assert not (model & out.unmodelled[name]).any() and np.isnan(drawn[~below]).all()
        assert np.isnan(out.cell_fields[name][added]).all()
        reached = np.isfinite(s.fields[name][int(np.argmin(s.z))])
        assert reached.any()
        assert np.allclose(out.base[name][reached], s.z.min() - 1.25)
        assert np.isnan(out.base[name][~reached]).all()


def test_a_panel_hatches_the_ground_it_holds_no_model_in_and_colours_none_of_it():
    """Below the model's base the panel draws no colour but a light grey diagonal hatch over
    exactly the pixels that hold no model, cut at the ground line like the drawing; the model's
    pixels keep their colours, and the dashed base line is drawn at the hatch's top."""

    from matplotlib.colors import to_rgba
    from matplotlib.patches import PathPatch

    from mining_pipeline.products import map_sheets
    from mining_pipeline.products.ip_package import _draw_section
    from mining_pipeline.products.ip_section_display import (
        BASE_LINE,
        NO_MODEL_HATCH,
        flush,
        line_section,
    )

    line, _cells = _grid_line()
    line.chargeable_mv_v = float("nan")
    s = line_section(line)
    out = flush(s, float(s.z.min()) - 40.0)
    assert out.unmodelled is not None
    unmodelled = out.unmodelled["chargeability"]
    figure = map_sheets.new_sheet()
    half = 1.25
    limits = (out.x[0] - half, out.x[-1] + half, out.z[0] - half, GROUND + 5.0)
    _draw_section(
        figure, (0.1, 0.1, 0.8, 0.8), out, "chargeability", limits=limits, title="L1",
    )  # fmt: skip
    axes = figure.axes[0]
    image = np.asarray(axes.images[0].get_array())
    # The model's pixels keep their colours; the unmodelled ones are drawn in none.
    assert np.array_equal(
        image, color_ramps.colourize(out.fields["chargeability"], out.scales["chargeability"])
    )
    assert (image[unmodelled, 3] == 0).all()
    assert (image[np.isfinite(out.fields["chargeability"]), 3] == 255).all()
    (hatch,) = [patch for patch in axes.patches if isinstance(patch, PathPatch)]
    assert hatch.get_hatch() == NO_MODEL_HATCH["hatch"]
    assert hatch.get_facecolor()[3] == 0.0 and hatch.get_linewidth() == 0.0
    assert to_rgba(hatch.get_hatchcolor()) == to_rgba(NO_MODEL_HATCH["colour"])
    # The hatch covers every unmodelled pixel's centre and no modelled pixel's.
    path = hatch.get_path()
    X, Z = np.meshgrid(out.x, out.z)
    inside = path.contains_points(np.c_[X.ravel(), Z.ravel()]).reshape(X.shape)
    assert np.array_equal(inside, unmodelled)
    # It is cut at the ground line as the drawing is.
    assert hatch.get_clip_path() is not None
    # The dashed line at the model's base runs along the hatch's top.
    assert out.base is not None
    model_base = out.base["chargeability"]
    (base,) = [item for item in axes.lines if item.get_color() == BASE_LINE["color"]]
    assert np.allclose(base.get_ydata(), model_base, equal_nan=True)
    # The last column, at the model's far edge, holds no cell, so it is hatched whole under the
    # ground, as past a line's end electrodes.
    below = out.z <= GROUND
    assert np.isnan(model_base[-1]) and inside[below, -1].all()


def test_a_section_running_on_past_its_line_s_ends_holds_no_model_there_and_is_hatched():
    """Where a panel runs on past its line's ends, the section is carried on to the panel's
    edges on the same display grid: the columns added hold no model and no depth of
    investigation, under the model's surface held level from the line's end, and every pixel
    of them under the ground is marked for the page to hatch; the line's own columns are drawn
    as before."""

    from mining_pipeline.products.ip_section_display import flush, line_section, widen

    line, _cells = _grid_line()
    line.chargeable_mv_v = float("nan")
    s = line_section(line)
    low = float(s.z.min())
    out = flush(widen(s, float(s.x[0]) - 20.0, float(s.x[-1]) + 30.0), low)
    own = flush(s, low)
    added = (out.x < s.x[0]) | (out.x > s.x[-1])
    assert out.x[0] == pytest.approx(s.x[0] - 20.0) and out.x[-1] == pytest.approx(s.x[-1] + 30.0)
    assert np.allclose(np.diff(out.x), DISPLAY)
    assert (out.ground[out.x < s.x[0]] == s.ground[0]).all()
    assert (out.ground[out.x > s.x[-1]] == s.ground[-1]).all()
    assert out.unmodelled is not None and own.unmodelled is not None
    under = out.z[:, None] <= out.ground[None, :]
    for name in ("chargeability", "resistivity"):
        assert np.isnan(out.fields[name][:, added]).all()
        assert np.isnan(out.doi[name][added]).all()
        assert out.unmodelled[name][:, added][under[:, added]].all()
        assert np.array_equal(out.fields[name][:, ~added], own.fields[name], equal_nan=True)
        assert np.array_equal(out.unmodelled[name][:, ~added], own.unmodelled[name])


def test_a_section_running_on_past_its_line_s_ends_stands_on_its_run_s_terrain(tmp_path):
    """Past a line's ends the section's ground is the terrain its run took its ground from,
    read along the line carried on straight past its ends, as the drill package's long sections
    read theirs, cut at the panel's top and never setting the panel's scale or top; where the
    run's terrain is not there, the model's surface held level."""

    import rasterio
    from rasterio.transform import from_origin

    from mining_pipeline.products.ip_package import _fit, _ground_words
    from mining_pipeline.products.ip_section_display import flush, line_section, widen

    run_on_words = "past the line's ends the terrain its run read"
    east, north = 600_000.0, 5_400_000.0
    terrain = tmp_path / "terrain.tif"
    centres = east - 100.0 + 5.0 * np.arange(60) + 2.5
    with rasterio.open(
        terrain, "w", driver="GTiff", width=60, height=20, count=1, dtype="float64",
        crs="EPSG:32648", transform=from_origin(east - 100.0, north + 50.0, 5.0, 5.0),
    ) as target:  # fmt: skip
        target.write(np.tile(1000.0 + 0.2 * (centres - east), (20, 1)), 1)
    line, _cells = _grid_line()
    line.stations = pd.DataFrame(
        {"station_m": [5.0, 40.0], "easting": [east + 5.0, east + 40.0], "northing": north}
    )
    line.metadata = {"terrain_source": str(terrain)}
    s = line_section(line)
    out = widen(s, float(s.x[0]) - 20.0, float(s.x[-1]) + 30.0, epsg=32648)
    added = (out.x < s.x[0]) | (out.x > s.x[-1])
    assert added.any()
    assert out.ground[added] == pytest.approx(1000.0 + 0.2 * out.x[added])
    assert np.array_equal(out.ground[~added], s.ground)
    # The grid reaches up to the highest ground past the end, every pixel under it hatched.
    assert out.z.max() >= out.ground.max() > s.z.max()
    drawn = flush(out, float(s.z.min()))
    assert drawn.unmodelled is not None
    under = drawn.z[:, None] <= drawn.ground[None, :]
    assert drawn.unmodelled["chargeability"][:, added][under[:, added]].all()
    # The ground past the ends never sets the panel: its scale and top are the section's own,
    # as with no terrain, and the ground rising above the top is cut at the frame, the grid
    # reaching no higher than the top.
    slot = [(0.1, 0.9, 0.8, 0.2)]
    ((_, run_on, view),) = _fit(slot, [s], epsg=32648)
    line.metadata = {}
    ((_, _, held_view),) = _fit(slot, [s], epsg=32648)
    assert view == held_view
    assert run_on.ground.max() > view[3] > run_on.z.max() - DISPLAY
    line.metadata = {"terrain_source": str(terrain)}
    # The page's key says what the ground line is past the line's ends only where it runs on.
    surface = "ground: the model's surface"
    assert _ground_words(line, [(None, out, None)]) == f"{surface}, {run_on_words}"
    assert _ground_words(line, [(None, s, None)]) == surface
    line.metadata = {"terrain_source": str(tmp_path / "gone.tif")}
    held = widen(s, float(s.x[0]) - 20.0, float(s.x[-1]) + 30.0, epsg=32648)
    assert (held.ground[held.x < s.x[0]] == s.ground[0]).all()
    assert (held.ground[held.x > s.x[-1]] == s.ground[-1]).all()
    assert _ground_words(line, [(None, held, None)]) == surface


def test_the_ip_and_drill_packages_draw_one_section_alike(monkeypatch):
    """The IP package's line page and the drill package's long section hand the same section to
    the one shared renderer (``products.section_panel``), so they draw it alike: the same
    image, the same lines (depth of investigation, ground, electrodes), the same hatch over the
    ground no model reaches, the same chargeable contour and the same colour bar."""

    from types import SimpleNamespace

    from matplotlib.patches import PathPatch

    from mining_pipeline.products import drill_package_sections as sections
    from mining_pipeline.products import map_sheets
    from mining_pipeline.products.ip_package import _draw_section
    from mining_pipeline.products.ip_section_display import flush, line_section, widen

    line, _cells = _grid_line()
    line.chargeable_mv_v = 20.0
    own = line_section(line)
    first, last = float(own.x[0]), float(own.x[-1])
    s = flush(widen(own, first - 20.0, last + 20.0), float(own.z.min()) - 20.0)
    half = DISPLAY / 2
    limits = (s.x[0] - half, s.x[-1] + half, s.z[0] - half, s.z[-1] + half)
    rect = (0.1, 0.3, 0.6, 0.4)
    ip_figure = map_sheets.new_sheet()
    _draw_section(ip_figure, rect, s, "chargeability", limits=limits, title="L1")
    (ip,) = ip_figure.axes

    # The drill package's own marks: none reach this section, and the words it writes on the
    # threshold's contour, which cut the line under them, are left off.
    for name, none in (
        ("draw_regions", False),
        ("draw_historical", set()),
        ("draw_trenches", False),
        ("label_contour", None),
    ):
        monkeypatch.setattr(sections, name, lambda *args, none=none, **kwargs: none)
    charge = s.fields["chargeability"]
    source = SimpleNamespace(
        line_id="L1",
        chargeable=20.0,
        display={"charge_scale": s.scales["chargeability"], "section": s},
    )
    sec = SimpleNamespace(
        fine={"chargeability_mv_v_display": charge, "line:doi_ip_index": s.doi["chargeability"]},
        fine_pick=np.where((s.x >= first) & (s.x <= last), 0, -1),
        ip_sources=[source],
        fxs=s.x, fzs=s.z, fground=s.ground, limits=limits, labels=[], threshold_note="",
    )  # fmt: skip
    drawing = SimpleNamespace(scene=SimpleNamespace(designs=[]))
    drill_figure = map_sheets.new_sheet()
    drill = drill_figure.add_axes(rect)
    sections.draw_panel(drill, drawing, sec, "charge", stations=s.stations)  # ty: ignore[invalid-argument-type]

    assert np.array_equal(ip.images[0].get_array(), drill.images[0].get_array())
    assert len(ip.lines) == len(drill.lines) >= 3
    for one, other in zip(ip.lines, drill.lines, strict=True):
        assert np.array_equal(one.get_xydata(), other.get_xydata(), equal_nan=True)
        assert (one.get_color(), one.get_linewidth(), one.get_linestyle()) == (
            other.get_color(), other.get_linewidth(), other.get_linestyle(),
        )  # fmt: skip
    (ip_hatch,), (drill_hatch,) = (
        [patch for patch in axes.patches if isinstance(patch, PathPatch)] for axes in (ip, drill)
    )
    assert np.array_equal(ip_hatch.get_path().vertices, drill_hatch.get_path().vertices)
    (ip_contour,), (drill_contour,) = (
        [item for item in axes.collections if hasattr(item, "levels")] for axes in (ip, drill)
    )
    assert list(ip_contour.levels) == list(drill_contour.levels) == [20.0]
    assert len(ip_contour.get_paths()) == len(drill_contour.get_paths())
    for one, other in zip(ip_contour.get_paths(), drill_contour.get_paths(), strict=True):
        assert np.array_equal(one.vertices, other.vertices)
    (ip_bar,), (drill_bar,) = ip.child_axes, drill.child_axes
    assert ip_bar.get_position().bounds == drill_bar.get_position().bounds
    assert np.array_equal(ip_bar.images[0].get_array(), drill_bar.images[0].get_array())
    assert [line.get_ydata() for line in ip_bar.lines] == [
        line.get_ydata() for line in drill_bar.lines
    ]
    assert ip.get_xlim() == drill.get_xlim() and ip.get_ylim() == drill.get_ylim()


def test_a_section_is_drawn_through_every_cell_centre_and_linear_between_them():
    """Interpolated for display between the cells' centres: at a centre the drawn value is the
    cell's own, between two centres it is linear (resistivity in log10), beyond the outermost
    centres each point is drawn from its cell's centre line and above the ground nothing is
    drawn.
    The cell under each pixel is kept beside the drawing for every quoted value."""

    from mining_pipeline.products.ip_section_display import line_section

    line, cells = _grid_line()
    s = line_section(line)

    def at(name, x, z, frame=None):
        frame = s.fields if frame is None else frame
        return frame[name][int(np.flatnonzero(np.isclose(s.z, z))[0]), int(np.argmin(abs(s.x - x)))]

    for cell in cells.itertuples():
        assert at("chargeability", cell.along_m, cell.elevation_m) == cell.chargeability_mv_v
        assert at("resistivity", cell.along_m, cell.elevation_m) == cell.resistivity_ohm_m
    # Halfway between two centres along and up: the mean, resistivity the mean of its log10.
    assert at("chargeability", 10.0, 995.0) == pytest.approx(10.0 + 2.5)
    assert at("chargeability", 7.5, 995.0) == pytest.approx(7.5 + 2.5)
    assert at("chargeability", 15.0, 990.0) == pytest.approx(15.0 + 5.0)
    assert at("resistivity", 10.0, 995.0) == pytest.approx(10.0**1.5)
    assert at("resistivity", 30.0, 985.0) == pytest.approx(10.0**3.5)
    # Beyond the last centre along (35 m) and above the top centres (995 m) nothing is invented:
    # each point keeps the value of the cell holding it.
    assert at("chargeability", 37.5, 985.0) == 35.0 + 7.5
    assert at("chargeability", 15.0, 997.5) == 15.0 + 2.5
    drawn = s.fields["chargeability"][np.isfinite(s.fields["chargeability"])]
    assert drawn.min() >= cells.chargeability_mv_v.min()
    assert drawn.max() <= cells.chargeability_mv_v.max()
    # The cells under each pixel stay as inverted, for the values a page quotes.
    assert at("chargeability", 10.0, 995.0, s.cell_fields) in (7.5, 17.5)
    held = s.cell_fields["resistivity"][np.isfinite(s.cell_fields["resistivity"])]
    assert set(np.unique(held)) == set(cells.resistivity_ohm_m)
    # Where the model's surface lies 4 m below its top cells' tops, nothing is drawn above it.
    lowered = SimpleNamespace(**{**vars(line), "cells": cells.assign(depth_m=cells.depth_m - 4.0)})
    low = line_section(lowered)
    assert np.allclose(low.ground, GROUND - 4.0)
    for frame in (low.fields, low.cell_fields):
        assert np.isnan(frame["chargeability"][low.z > GROUND - 4.0]).all()
        # The cells end at 40 m along, where the last electrode stands.
        assert np.isfinite(frame["chargeability"][low.z == 995.0][:, low.x < 40.0]).all()
    # Where the model's surface lies 6 m above its top cells' tops, as the terrain does between
    # a mesh's steps, each column's uppermost cell is drawn up to the ground: no pixel between
    # the ground and the model is blank, and none above the ground is drawn.
    raised = SimpleNamespace(**{**vars(line), "cells": cells.assign(depth_m=cells.depth_m + 6.0)})
    high = line_section(raised)
    assert np.allclose(high.ground, GROUND + 6.0)
    model = high.x < 40.0
    below = high.z[:, None] <= high.ground[None, :]
    gap = (high.z > GROUND - 0.01)[:, None] & below
    assert gap.any()
    for name, column in (
        ("chargeability", "chargeability_mv_v"),
        ("resistivity", "resistivity_ohm_m"),
    ):
        drawn = high.fields[name]
        assert np.isnan(drawn[~below]).all()
        assert np.isfinite(drawn[:, model][below[:, model] & (high.z >= 970.0)[:, None]]).all()
        # Each pixel over the model's top takes the drawing at its column's top: level with the
        # top cells' centres, linear between them (resistivity in log10), and past the last
        # centre in line with it.
        top = cells[cells.depth_m == 5.0].set_index("along_m")[column].sort_index()
        centres, values = top.index.to_numpy(float), top.to_numpy(float)
        if name == "resistivity":
            expected = 10.0 ** np.interp(high.x[model], centres, np.log10(values))
        else:
            expected = np.interp(high.x[model], centres, values)
        rows = gap[:, model]
        assert drawn[:, model][rows] == pytest.approx(np.broadcast_to(expected, rows.shape)[rows])
        # The cells under each pixel stay as inverted: none holds the pixels over the top.
        assert np.isnan(high.cell_fields[name][gap]).all()


def test_the_run_s_own_ip_model_page_paints_its_cells_where_they_lie():
    """The IP model page paints the run's cells on the lattice the sections share: from the
    cells' own lowest edge, so an edge off the step's multiples is drawn where it lies."""

    from mining_pipeline.products.ip_section_display import cells_to_grid

    grid, origin, step = cells_to_grid(_refined_cells(), "chargeability_mv_v")
    assert origin == pytest.approx((3.7, 980.0)) and step == 10.0
    assert grid.tolist() == [[1.0, 1.0, 4.0, 5.0], [1.0, 1.0, 2.0, 3.0]]


def test_a_section_is_drawn_to_its_doi_and_a_margin_so_its_panel_takes_the_sheet_width(tmp_path):
    from dataclasses import replace

    from mining_pipeline.products.ip_section_display import (
        DEPTH_MARGIN,
        DISPLAY_STEP_M,
        crop,
        doi_window,
        line_section,
    )

    full = line_section(read_runs([_ip_run(tmp_path, "L1")], EPSG)[0])
    low, high = doi_window(full)
    top = float(np.max(full.ground))
    reach = min(float(np.nanmin(doi)) for doi in full.doi.values())
    # The window ends a set share of its range below the deepest DOI, above the mesh's floor.
    assert low == pytest.approx(reach - DEPTH_MARGIN * (top - reach))
    assert low > full.z[0] and high > top
    s = crop(full, low, high)
    assert s.z[0] >= low - 2 * DISPLAY_STEP_M and s.z[0] < reach
    assert s.fields["chargeability"].shape == (len(s.z), len(s.x))
    # Every resolved cell is still drawn: the rows kept are those of the whole section there.
    kept = (full.z >= s.z[0]) & (full.z <= s.z[-1])
    assert np.array_equal(s.fields["resistivity"], full.fields["resistivity"][kept], equal_nan=True)
    # In the IP package the panel takes its whole slot at the scale the cut section sets, and is
    # drawn as deep as the slot then reaches, never shallower than the cut.
    from mining_pipeline.products.ip_package import _fit

    slot = [(0.06, 0.85, 0.66, 0.33)]
    ((rect, drawn, (x0, x1, z0, _z1)),) = _fit(slot, [full])
    assert rect == pytest.approx((0.06, 0.52, 0.66, 0.33))
    assert z0 <= low + DISPLAY_STEP_M and x1 - x0 >= s.x_span - DISPLAY_STEP_M
    assert drawn.z[0] <= max(z0, full.z[0]) + DISPLAY_STEP_M
    # A section with no depth of investigation keeps its whole grid.
    blind = replace(full, doi={name: np.full_like(doi, np.nan) for name, doi in full.doi.items()})
    assert doi_window(blind)[0] == pytest.approx(full.z[0] - DISPLAY_STEP_M / 2)


#: The depth slices of the joint 3-D run of :func:`_volume_run`: each depth with its
#: chargeability (resistivity 30 times it) and its IP and DC DOI indices, a value or a row of the
#: slice's 32 columns. The 150 m slice lies wholly beyond the run's DOI threshold of 0.4.
SLICES = ((25, 30.0, 0.1, 0.1), (150, 5.0, 0.9, 0.9))


def _volume_run(
    root,
    line_ids=("L1",),
    resistivity_only=(),
    *,
    resistors=True,
    second_fit=(),
    air_above=None,
    slices=SLICES,
):
    """A finished joint 3-D run over the lines: a cell model whose chargeability is 30 mV/V above
    900 m and 5 below, resolved (both DOI indices 0.1) above 850 m and not below (0.9), with the
    depth slices ``slices`` (:data:`SLICES`) of each quantity and the footprints of two shells of
    each body set, all listed in its verified 3-D collection. ``resistivity_only`` lines entered its resistivity fit alone.
    Without ``resistors`` it is a run written before the resistor shells, which has none.
    ``second_fit`` lines measured chargeability over another decay window and are fitted on their
    own (``IP_3D_2``, threshold 9 mV/V, 12 mV/V at 25 m). Cells centred above ``air_above`` are
    the mesh's air, holding no value, as an inversion's mesh keeps them."""

    import geopandas as gpd
    import pyvista as pv
    import rasterio
    from rasterio.transform import from_origin
    from shapely.geometry import box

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
    if air_above is not None:
        for name in list(grid.cell_data):
            grid.cell_data[name] = np.where(z > air_above, np.nan, grid.cell_data[name])
    grid.save(scope / "IP_3D_Chargeability_Model_v01.vtu")
    profile = {
        "driver": "GTiff", "width": 32, "height": 8, "count": 1, "dtype": "float32",
        "crs": f"EPSG:{EPSG}", "transform": from_origin(E0 - 100.0, N0 + 100.0, 25.0, 25.0),
    }  # fmt: skip
    for depth, charge, doi_ip, doi_dc in slices:
        for name, value in (
            ("Chargeability", charge),
            ("Resistivity", charge * 30.0),
            ("DOI_IP", doi_ip),
            ("DOI_DC", doi_dc),
        ):
            with rasterio.open(
                scope / f"IP_3D_{name}_Depth_{depth:03d}m_v01.tif", "w", **profile
            ) as out:
                out.write(np.full((8, 32), value, dtype="float32"), 1)
            if second_fit and name in ("Chargeability", "DOI_IP"):
                with rasterio.open(
                    scope / f"IP_3D_2_{name}_Depth_{depth:03d}m_v01.tif", "w", **profile
                ) as out:
                    out.write(np.full((8, 32), 12.0 if name == "Chargeability" else doi_ip), 1)
    metadata: dict[str, object] = {
        "chargeable_threshold_mv_v": 17.5,
        "depth_of_investigation": {"threshold": 0.4},
        "dc": {"status": "FIT_TARGET_REACHED", "normalised_rms": 1.1},
        "ip": {"status": "FIT_TARGET_REACHED", "normalised_rms": 1.2},
    }
    if resistivity_only:
        metadata |= {
            "lines": [
                {
                    "line_id": line,
                    "chargeability": IRIS_M if line in resistivity_only else GDP32_MX,
                    "chargeability_inverted": line not in resistivity_only,
                }
                for line in line_ids
            ],
            "resistivity_only_lines": list(resistivity_only),
            "footprint_basis": "convex hull of the electrodes of the lines whose chargeability "
            "is inverted (L1), buffered 50 m",
            "resistivity_footprint_basis": "convex hull of the inverted electrodes, buffered 50 m",
        }
    if second_fit:
        metadata |= {
            "lines": [
                {
                    "line_id": line,
                    "chargeability": IRIS_M if line in second_fit else GDP32_MX,
                    "chargeability_inverted": True,
                }
                for line in line_ids
            ],
            "chargeability_groups": [
                {
                    "group": 1, "scope": "IP_3D", "chargeability": GDP32_MX, "readings": 10,
                    "lines": [line for line in line_ids if line not in second_fit],
                    "chargeable_threshold_mv_v": 17.5, "ip": metadata["ip"],
                    "depth_of_investigation": {"threshold": 0.4},
                },
                {
                    "group": 2, "scope": "IP_3D_2", "chargeability": IRIS_M, "readings": 10,
                    "lines": list(second_fit), "chargeable_threshold_mv_v": 9.0,
                    "ip": {"status": "FIT_TARGET_REACHED", "normalised_rms": 0.6},
                    "depth_of_investigation": {"threshold": 0.4},
                },
            ],
        }  # fmt: skip
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {
                "body": ["IP_3D_2_chargeability_p90_Body_v01"],
                "level": [10.0],
                "level_kind": ["percentile"],
                "percentile": [90.0],
                "depth_to_top_m": [0.0],
            },
            geometry=[box(E0, N0 + 40, E0 + 400, N0 + 110)],
            crs=f"EPSG:{EPSG}",
        ).to_file(scope / "IP_3D_2_Inversion_Body_Footprints_v01.gpkg")
    (scope / "IP_3D_Inversion_Metadata_v01.json").write_text(json.dumps(metadata), encoding="utf-8")
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "body": ["IP_3D_chargeability_p90_Body_v01", "IP_3D_chargeability_mvv17p5_Body_v01"],
            "level": [12.0, 17.5],
            "level_kind": ["percentile", "absolute"],
            "percentile": [90.0, None],
            "depth_to_top_m": [0.0, 10.0],
        },
        geometry=[box(E0, N0 - 50, E0 + 400, N0 + 50), box(E0 + 100, N0 - 25, E0 + 300, N0 + 25)],
        crs=f"EPSG:{EPSG}",
    ).to_file(scope / "IP_3D_Inversion_Body_Footprints_v01.gpkg")
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "body": [
                "IP_3D_Conductors_conductivity_p90_Body_v01",
                "IP_3D_Conductors_conductivity_p97_Body_v01",
            ],
            "level": [2.7, 5.5],
            "level_kind": ["percentile", "percentile"],
            "percentile": [90.0, 97.0],
            "depth_to_top_m": [0.0, 0.0],
        },
        geometry=[box(E0, N0 - 60, E0 + 300, N0 + 60), box(E0 + 50, N0 - 30, E0 + 200, N0 + 30)],
        crs=f"EPSG:{EPSG}",
    ).to_file(scope / "IP_3D_Conductors_Inversion_Body_Footprints_v01.gpkg")
    if resistors:
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {
                "body": [
                    "IP_3D_Resistors_resistivity_p90_Body_v01",
                    "IP_3D_Resistors_resistivity_p97_Body_v01",
                ],
                "level": [420.0, 1250.0],
                "level_kind": ["percentile", "percentile"],
                "percentile": [90.0, 97.0],
                "depth_to_top_m": [0.0, 0.0],
            },
            geometry=[
                box(E0 + 100, N0 - 60, E0 + 400, N0 + 60),
                box(E0 + 200, N0 - 30, E0 + 350, N0 + 30),
            ],
            crs=f"EPSG:{EPSG}",
        ).to_file(scope / "IP_3D_Resistors_Inversion_Body_Footprints_v01.gpkg")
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


def test_a_depth_slice_wholly_beyond_the_doi_has_no_page_and_the_models_record_says_so(
    tmp_path,
):
    """Audit L11: a slice whose every cell of both quantities lies beyond the model's depth of
    investigation draws the same unresolved picture as the slice below it, so it gets no page,
    and the model's record in the notes names the depths left out and why, where a depth page's
    notes may have no room for it (Urtiin Gol's had none). A slice of which either quantity is
    partly resolved keeps its page; the package's rasters keep every slice."""

    from mining_pipeline.core.ip.package import read_volumes
    from mining_pipeline.products.ip_depth_slices import beyond_doi

    west = np.where(np.arange(32) < 16, 0.1, 0.9)
    line_run = _ip_run(tmp_path, "L1")
    volume_run = _volume_run(
        tmp_path,
        slices=(
            (25, 30.0, 0.1, 0.1),
            (100, 5.0, west, 0.9),  # the chargeability resolved over its western half
            (150, 8.0, 0.9, 0.1),  # the resistivity resolved, the chargeability not
            (200, 5.0, 0.9, 0.9),
            (250, 5.0, 0.9, 0.9),
        ),
    )
    volume = read_volumes(volume_run)[0]
    assert [beyond_doi(volume, depth) for depth in volume.slices] == [
        False, False, False, True, True,
    ]  # fmt: skip
    out = tmp_path / "out"
    execute_volumes(_spec(tmp_path), out, ip_runs=[line_run], ip_volume_runs=[volume_run])
    facts = _facts(out, VOLUME_FACTS)
    pages = [page.split("_", 3)[-1] for page in facts["pages"]]
    assert [page for page in pages if "_3D_Depth_" in page] == [
        "ip-3d_3D_Depth_025m.png", "ip-3d_3D_Depth_100m.png", "ip-3d_3D_Depth_150m.png",
    ]  # fmt: skip
    assert facts["volumes"][0]["depths_beyond_doi_m"] == [200.0, 250.0]
    assert (out / "package" / "rasters" / "ip-3d_Chargeability_250m.tif").is_file()

    words = [
        "".join(page.extract_text().split())
        for page in PdfReader(out / "package" / facts["pdf"]).pages
    ]
    left_out = "Nopagedrawstheslicesat200and250mbelowground:theyliewhollybeyondthemodel's"
    (saying,) = [page for page in words if left_out in page]
    assert "Line_Notes" in saying


def test_a_depth_slice_that_repeats_the_one_above_has_no_page_and_the_models_record_says_so(
    tmp_path,
):
    """Nergui Undur's Urtiin Gol model drew the same picture at 200 and 250 m below ground. A
    slice whose resolved cells keep their colours, in both quantities, gets no page, and the
    model's record in the notes says so. Audit L11 of 5 December 2026: Zuun's, Khargant's and
    Sant's deepest slices looked alike, kept because the test counted cells beyond the depth of
    investigation, where the model drifts with depth toward its reference, and cells that only
    crossed the DOI; neither counts now. A slice whose resolved ground changes keeps its page."""

    line_run = _ip_run(tmp_path, "L1")
    west = np.where(np.arange(32) < 16, 0.1, 0.9)
    drifting = np.where(np.arange(32) < 16, 5.0, 9.0)
    volume_run = _volume_run(
        tmp_path,
        slices=(
            (25, 30.0, 0.1, 0.1),
            (100, 5.0, 0.1, 0.1),
            (150, 5.0, 0.1, 0.1),  # the 100 m slice again
            # Its eastern half beyond the DOI, where both quantities drift; the west repeats.
            (200, drifting, west, west),
            (250, 12.0, 0.1, 0.1),  # resolved ground that changes
        ),
    )
    out = tmp_path / "out"
    execute_volumes(_spec(tmp_path), out, ip_runs=[line_run], ip_volume_runs=[volume_run])
    facts = _facts(out, VOLUME_FACTS)
    pages = [page.split("_", 3)[-1] for page in facts["pages"]]
    assert [page for page in pages if "_3D_Depth_" in page] == [
        "ip-3d_3D_Depth_025m.png", "ip-3d_3D_Depth_100m.png", "ip-3d_3D_Depth_250m.png",
    ]  # fmt: skip
    assert facts["volumes"][0]["depths_repeating_m"] == [150.0, 200.0]
    assert (out / "package" / "rasters" / "ip-3d_Chargeability_200m.tif").is_file()
    words = [
        "".join(page.extract_text().split())
        for page in PdfReader(out / "package" / facts["pdf"]).pages
    ]
    left_out = "Nopagedrawstheslicesat150and200mbelowground:eachrepeatstheslicedrawnaboveit"
    (saying,) = [page for page in words if left_out in page]
    assert "Line_Notes" in saying
    assert "Groundbeyondthedepthofinvestigationisnotcompared" in saying


def test_a_joint_3d_model_is_drawn_beside_its_lines_and_in_depth_slices(tmp_path):
    from mining_pipeline.core.ip.package import read_volumes
    from mining_pipeline.products.ip_section_display import line_section, volume_section

    line_run = _ip_run(tmp_path, "L1")
    volume_run = _volume_run(tmp_path)
    out = tmp_path / "out"
    result = execute_volumes(_spec(tmp_path), out, ip_runs=[line_run], ip_volume_runs=[volume_run])
    assert result["volumes"] == ["ip-3d"]
    assert result["package"] == "package/Test_licence_IP_3D_Package.pdf"
    facts = _facts(out, VOLUME_FACTS)
    pages = [page.split("_", 3)[-1] for page in facts["pages"]]
    # The IP 3-D package draws the 3-D model, a page of each quantity of each line; the 2.5-D
    # sections are the IP package's.
    assert pages[:4] == [
        "Licence_Plan.png",
        "Line_Notes.png",
        "Line_L1_3D_Chargeability.png",
        "Line_L1_3D_Resistivity.png",
    ]
    assert not any("Sections" in page or "Summary" in page for page in pages)
    # The 150 m slice lies wholly beyond the model's DOI, so only the 25 m slice has a page.
    assert [page for page in pages if "_3D_Depth_" in page] == ["ip-3d_3D_Depth_025m.png"]
    volume = facts["volumes"][0]
    assert volume["lines"] == ["L1"] and volume["depths_m"] == [25.0, 150.0]
    assert volume["depths_beyond_doi_m"] == [150.0]
    assert volume["chargeable_threshold_mv_v"] == 17.5
    # The depth slices share one stretch over their resolved cells only: the 25 m slice.
    assert volume["colour_scales"]["chargeability"]["minimum"] == pytest.approx(30.0, abs=1e-6)
    assert any(
        item["path"].endswith("IP_3D_Chargeability_Model_v01.vtu") for item in facts["inputs"]
    )
    # The line's area document carries the 3-D sheets with its own.
    area = " ".join(
        page.extract_text().replace(" ", "")
        for page in PdfReader(out / "package" / facts["area_pdfs"]["Area A"]).pages
    )
    assert "Line_L1_3D_Chargeability" in area and "ip-3d_3D_Depth_025m" in area

    # The 3-D panel holds the model along the line on the line's own frame and stretch, with its
    # DOI where the resolved cells end (850 m) and the 3-D run's threshold.
    line = read_runs([line_run], EPSG)[0]
    s = line_section(line)
    v = volume_section(line, s, read_volumes(volume_run)[0])
    assert v.scales is s.scales and v.line.chargeable_mv_v == 17.5
    column = int(np.argmin(np.abs(s.x - 250.0)))

    def row(z):
        return int(np.flatnonzero(np.isclose(s.z, z))[0])

    # At the centres of the 25 m cells either side of the step at 900 m (887.5 and 912.5 m) the
    # drawing is the cells' own 5 and 30 mV/V, and between them linear, resistivity in log10;
    # the cells under each pixel are kept as inverted.
    charge, rho = v.fields["chargeability"][:, column], v.fields["resistivity"][:, column]
    assert charge[row(950.0)] == 30.0 and charge[row(800.0)] == 5.0
    assert charge[row(912.5)] == 30.0 and charge[row(887.5)] == 5.0
    assert charge[row(900.0)] == pytest.approx(17.5)
    assert charge[row(905.0)] == pytest.approx(5.0 + (30.0 - 5.0) * (905.0 - 887.5) / 25.0)
    assert rho[row(912.5)] == 1000.0 and rho[row(900.0)] == pytest.approx(10.0**2.5)
    assert v.cell_fields["chargeability"][row(902.5), column] == 30.0
    assert v.cell_fields["chargeability"][row(897.5), column] == 5.0
    assert v.doi["chargeability"][column] == pytest.approx(850.0, abs=DISPLAY)
    # Under a line whose ground stands 10 m above the 3-D model's top (1000 m), each column's
    # uppermost cell is drawn up to that ground and nothing above it; the cells under the
    # pixels between stay as inverted, none.
    from dataclasses import replace

    raised = replace(line, cells=line.cells.assign(depth_m=line.cells.depth_m + 10.0))
    high = line_section(raised)
    lifted = volume_section(raised, high, read_volumes(volume_run)[0])
    inside = (high.x > 0.0) & (high.x < 500.0)
    below = high.z[:, None] <= high.ground[None, :]
    gap = (high.z > GROUND)[:, None] & below & inside[None, :]
    assert gap.any()
    for name, top in (("chargeability", 30.0), ("resistivity", 1000.0)):
        drawn = lifted.fields[name]
        assert (drawn[gap] == top).all() and np.isnan(drawn[~below]).all()
        assert np.isfinite(drawn[:, inside][below[:, inside] & (high.z > 700.0)[:, None]]).all()
        assert np.isnan(lifted.cell_fields[name][gap]).all()


def test_a_joint_3d_model_s_air_cells_leave_no_gap_under_the_line_s_ground(tmp_path):
    """The joint 3-D mesh keeps its air cells, holding no value, above its own terrain, here
    everything above 950 m under a line whose ground stands at 1000 m: the uppermost cell that
    holds a value (925-950 m, 30 mV/V and 1,000 ohm m) is drawn up to the ground."""

    from mining_pipeline.core.ip.package import read_volumes
    from mining_pipeline.products.ip_section_display import line_section, volume_section

    line = read_runs([_ip_run(tmp_path, "L1")], EPSG)[0]
    s = line_section(line)
    v = volume_section(line, s, read_volumes(_volume_run(tmp_path, air_above=950.0))[0])
    inside = (s.x > 0.0) & (s.x < 500.0)
    gap = ((s.z > 950.0) & (s.z <= GROUND))[:, None] & inside[None, :]
    for name, top in (("chargeability", 30.0), ("resistivity", 1000.0)):
        assert (v.fields[name][gap] == top).all()
        assert np.isnan(v.cell_fields[name][gap]).all()
        assert np.isnan(v.fields[name][s.z > GROUND + DISPLAY / 2]).all()


def test_every_map_and_section_fills_its_panel_whatever_the_shape_of_what_it_shows(
    tmp_path, monkeypatch
):
    from mining_pipeline.products import map_sheets, section_frame
    from tests.helpers.sheets import a4_landscape, record

    panels = record(monkeypatch)
    line_run = _ip_run(tmp_path, "L1")
    execute(_spec(tmp_path), tmp_path / "out", ip_runs=[line_run])
    execute_volumes(
        _spec(tmp_path), tmp_path / "volumes", ip_runs=[line_run],
        ip_volume_runs=[_volume_run(tmp_path)],
    )  # fmt: skip
    # The licence is about as tall as it is wide, the area seven times as wide as it is tall
    # and the 3-D model's line one straight line: every map, locator and section drawn at one
    # scale across and up still takes its whole panel.
    sheets = {panel.sheet.split("_", 3)[-1] for panel in panels if panel.equal}
    assert {"Licence_Plan.png", "Area_A_Plan.png", "ip-3d_3D_Depth_025m.png"} <= sheets
    assert not [(panel.sheet, panel.title) for panel in panels if panel.equal and panel.shrunk]
    plans = {
        tuple(round(v, 2) for v in p.drawn[2:]) for p in panels if p.sheet.endswith("Plan.png")
    }
    assert len(plans) == 1
    # A line's page draws its locator at the top right, its top on the top of the page's title.
    width, height = panels[0].page
    assert any(
        p.sheet.endswith("_Sections.png") and p.equal
        and p.drawn[0] + p.drawn[2] == pytest.approx(section_frame.RIGHT * width, abs=0.01)
        and height - p.drawn[1] - p.drawn[3] == pytest.approx(map_sheets.TITLE_TOP_IN, abs=0.01)
        for p in panels
    )  # fmt: skip
    pdfs = [*(tmp_path / "out" / "package").glob("*.pdf")]
    pdfs += [*(tmp_path / "volumes" / "package").glob("*.pdf")]
    assert len(pdfs) >= 4 and all(a4_landscape(pdf) for pdf in pdfs)


def test_each_line_page_spans_its_line_at_the_true_scale_it_states(tmp_path, monkeypatch):
    """Every section panel of a line's page, in the IP package and the IP 3-D package, takes
    the page's width with no column beside it: the 2.5-D page's spans the line's electrode
    spread (0 to 500 m, with half a display step either side), and the joint 3-D pages',
    whose deeper window sets their scale, run on past both its ends alike. The page states the
    true scale its panels are drawn at, its coordinate system and its datum under its station
    axis. What every page draws is said on the notes sheet ahead of them, none of it cut
    off."""

    from mining_pipeline.products import sheet_package
    from mining_pipeline.products.section_frame import BAR_IN, LEFT, RIGHT
    from tests.helpers.sheets import record

    panels = record(monkeypatch)
    labels: dict[str, list[str]] = {}
    texts: dict[str, list[str]] = {}
    saving = sheet_package.save_sheet

    def keeping_labels(figure, destination, **kwargs):
        labels[destination.name] = [axes.get_xlabel() for axes in figure.axes]
        texts[destination.name] = [text.get_text() for text in figure.texts]
        return saving(figure, destination, **kwargs)

    monkeypatch.setattr(sheet_package, "save_sheet", keeping_labels)
    line_run = _ip_run(tmp_path, "L1")
    execute(_spec(tmp_path), tmp_path / "out", ip_runs=[line_run])
    execute_volumes(
        _spec(tmp_path), tmp_path / "volumes", ip_runs=[line_run],
        ip_volume_runs=[_volume_run(tmp_path)],
    )  # fmt: skip
    for suffix in (
        "Line_L1_Sections.png", "Line_L1_3D_Chargeability.png", "Line_L1_3D_Resistivity.png",
    ):  # fmt: skip
        page = next(name for name in labels if name.endswith(suffix))
        sections = [
            p for p in panels
            if p.sheet == page and re.match(r"[ab]\. (Chargeability|Resistivity)", p.title)
        ]  # fmt: skip
        assert len(sections) == 2
        for panel in sections:
            x0, x1, z0, z1 = panel.limits
            first, last = -DISPLAY / 2, 500.0 + DISPLAY / 2
            if suffix.endswith("Sections.png"):
                assert (x0, x1) == pytest.approx((first, last))
            else:
                assert x0 < first and x1 > last and first - x0 == pytest.approx(x1 - last)
            assert not panel.shrunk
            assert (x1 - x0) / panel.drawn[2] == pytest.approx((z1 - z0) / panel.drawn[3])
            # The panel runs from the elevation labels to the colour bar's room at the page's
            # right, more than four fifths of the page's width, on every page.
            width = panel.page[0]
            right = (panel.slot[0] + panel.slot[2]) / width
            assert panel.slot[0] / width < LEFT + 0.05
            assert RIGHT - BAR_IN / width - panel.slot[0] / width > 0.8
            assert right == pytest.approx(RIGHT - BAR_IN / width, abs=1e-3)
        # The lower panel states the scale its panels are drawn at, the page's coordinate
        # system and its datum; the upper one writes no station axis.
        stated = [label for label in labels[page] if "true scale" in label]
        assert len(stated) == 1 and "EPSG:32649, elevations above EGM2008" in stated[0]
        (value,) = re.findall(r"true scale 1:([\d,]+),", stated[0])
        x0, x1, _, _ = sections[0].limits
        denominator = (x1 - x0) / (sections[0].drawn[2] * 0.0254)
        assert float(value.replace(",", "")) == pytest.approx(denominator, rel=1e-3)
        # No column of notes beside the panels: nothing is written right of the colour bars.
        assert not any(len(text) > 200 for text in texts[page])
    notes = [name for name in texts if name.endswith("Line_Notes.png")]
    assert len(notes) == 2
    for name in notes:
        assert any(text.startswith("What each line's page") for text in texts[name])
        assert "..." not in texts[name]


def test_every_part_of_a_line_page_keeps_inside_the_pages_margins(tmp_path, monkeypatch):
    """A line's page wrote its locator's title 2 mm from the page's top edge, where most
    printers print nothing (documents audit of 5 December 2026). Every part of it keeps inside
    the margins its titles and footer keep, the locator's top on the top of the page's title
    and its title left of it."""

    from mining_pipeline.products import map_sheets, section_frame
    from tests.helpers.sheets import record, record_margins

    margins = record_margins(monkeypatch, "DC/IP sections |")
    panels = record(monkeypatch)
    execute(_spec(tmp_path), tmp_path / "out", ip_runs=[_ip_run(tmp_path, "L1")])
    page = next(name for name in margins if name.endswith("Line_L1_Sections.png"))
    assert margins[page] == []
    width, height = map_sheets.SHEET_SIZE_IN
    (locator,) = [
        p for p in panels
        if p.sheet == page and p.equal
        and p.drawn[0] + p.drawn[2] == pytest.approx(section_frame.RIGHT * width, abs=0.01)
    ]  # fmt: skip
    assert height - locator.drawn[1] - locator.drawn[3] == pytest.approx(
        map_sheets.TITLE_TOP_IN, abs=0.01
    )


def test_a_line_page_keys_the_model_base_and_the_hatch_only_where_a_panel_draws_them():
    from matplotlib.text import Text

    from mining_pipeline.products import map_sheets, section_panel
    from mining_pipeline.products.ip_package import _key
    from mining_pipeline.products.section_panel import scale_between

    x, z = np.arange(0.0, 50.0, 2.5), np.arange(900.0, 1000.0, 2.5)
    clear = np.zeros((len(z), len(x)), bool)
    hatched = clear.copy()
    hatched[:4] = True
    limits = (0.0, 50.0, 900.0, 1000.0)
    scale = scale_between("resistivity", "ohm m", 10.0, 1000.0)

    def keyed(*panels) -> set[str]:
        figure = map_sheets.new_sheet()
        drawn = [
            section_panel.draw(
                figure.add_axes((0.1, 0.1, 0.3, 0.3)),
                section_panel.SectionPanel(
                    x=x, z=z, field=np.full((len(z), len(x)), 100.0), scale=scale,
                    ground=np.full(len(x), 995.0), base=np.full(len(x), base),
                    unmodelled=unmodelled if unmodelled.any() else None,
                ),
                limits=limits,
            )
            for base, unmodelled in panels
        ]  # fmt: skip
        _key(figure, drawn, "ground: the model's surface")
        return {text.get_text() for text in figure.findobj(Text)}

    base, hatch = "model base: no model below it", "no model: hatched, drawn in no colour"
    # A model base below the panel's foot is not drawn, so neither is keyed.
    assert not {base, hatch} & keyed((890.0, clear), (np.nan, clear))
    assert {base, hatch} & keyed((910.0, clear)) == {base}
    assert {base, hatch} & keyed((np.nan, clear), (890.0, hatched)) == {hatch}


def test_a_line_inverted_for_resistivity_only_has_no_3d_chargeability(tmp_path):
    """A joint model fitted to L2's resistivity and L1's chargeability holds no chargeability of
    L2's: its 3-D panel along L2 says why instead, and every record of the model's chargeability
    names L1 alone."""

    from mining_pipeline.core.ip.package import read_volumes
    from mining_pipeline.products import table1
    from mining_pipeline.products.ip_section_display import line_section, volume_section

    runs = [_ip_run(tmp_path, "L1"), _ip_run(tmp_path, "L2", northing=N0 + 75.0)]
    volume_run = _volume_run(tmp_path, ("L1", "L2"), resistivity_only=("L2",))
    out = tmp_path / "out"
    execute_volumes(_spec(tmp_path), out, ip_runs=runs, ip_volume_runs=[volume_run])
    facts = _facts(out, VOLUME_FACTS)
    assert facts["volumes"][0]["resistivity_only_lines"] == ["L2"]
    pages = [page.split("_", 3)[-1] for page in facts["pages"]]
    assert {"Line_L1_3D_Chargeability.png", "Line_L2_3D_Chargeability.png"} <= set(pages)

    (volume,) = read_volumes(volume_run)
    assert volume.resistivity_only == ("L2",) and volume.chargeability_lines == ("L1",)
    assert volume.chargeability_of("L2") == IRIS_M
    lines = {line.line_id: line for line in read_runs(runs, EPSG)}
    along = volume_section(lines["L2"], line_section(lines["L2"]), volume)
    assert np.isnan(along.fields["chargeability"]).all()
    assert np.isfinite(along.fields["resistivity"]).any()
    assert np.isfinite(
        volume_section(lines["L1"], line_section(lines["L1"]), volume).fields["chargeability"]
    ).any()

    package = out / "package"
    fits = pd.read_csv(package / "tables" / "fits.csv")
    joint = fits[fits.model == "joint 3-D"].set_index("quantity").lines
    assert (joint["IP"], joint["DC"]) == ("L1", "L1, L2")
    # The conductors and resistors are the resistivity's shells, which both lines speak for.
    import geopandas as gpd

    for layer, speaking in (
        ("shell_footprints_ip_3d", "L1"),
        ("conductor_footprints_ip_3d", "L1, L2"),
        ("resistor_footprints_ip_3d", "L1, L2"),
    ):
        drawn = gpd.read_file(package / VOLUME_GPKG, layer=layer)
        assert set(drawn.lines) == {speaking}, layer
    table = pd.read_csv(
        package / "Test_licence_IP_3D_Package_JORC_Table1.csv", encoding="utf-8-sig"
    ).fillna("")
    other = " ".join(table[table.criterion == table1.OTHER_DATA].statement)
    assert "ip-3d: L2 not in its chargeability, inverted for resistivity only" in other
    assert "the chargeability is that of L1" in other
    spacing = " ".join(table[table.criterion == table1.SPACING].statement)
    assert "the ground its chargeability lines constrain is the convex hull of the electrodes" in (
        spacing
    )
    assert "for the resistivity, the ground all its lines constrain is the convex hull of" in (
        spacing
    )


def test_each_chargeability_fit_of_a_model_is_drawn_as_its_own(tmp_path):
    """A model whose lines measured chargeability over two decay windows: each fit is a volume
    of its own, with its own slices, threshold, stretch, depth sheets and shell outlines, and the
    model's one resistivity is copied once."""

    import geopandas as gpd

    from mining_pipeline.core.ip.package import read_volumes
    from mining_pipeline.core.spatial import vector_io

    runs = [_ip_run(tmp_path, "L1"), _ip_run(tmp_path, "L2", northing=N0 + 75.0)]
    volume_run = _volume_run(tmp_path, ("L1", "L2"), second_fit=("L2",))
    first, second = read_volumes(volume_run)
    assert (first.key, second.key) == ("ip-3d", "ip-3d IP_3D_2")
    assert first.chargeability_lines == ("L1",) and second.chargeability_lines == ("L2",)
    assert (first.chargeable_mv_v, second.chargeable_mv_v) == (17.5, 9.0)
    assert second.slices[25.0]["chargeability"].name == "IP_3D_2_Chargeability_Depth_025m_v01.tif"
    assert second.slices[25.0]["resistivity"] == first.slices[25.0]["resistivity"]
    assert set(first.footprints) == {"IP_3D", "IP_3D_Conductors", "IP_3D_Resistors"}
    assert set(second.footprints) == {"IP_3D"}
    assert first.owns("L1") and not first.owns("L2") and second.owns("L2")

    out = tmp_path / "out"
    execute_volumes(_spec(tmp_path), out, ip_runs=runs, ip_volume_runs=[volume_run])
    facts = _facts(out, VOLUME_FACTS)
    assert [volume["fit"] for volume in facts["volumes"]] == ["ip-3d", "ip-3d IP_3D_2"]
    scales = [volume["colour_scales"]["chargeability"] for volume in facts["volumes"]]
    assert scales[0]["minimum"] == pytest.approx(30.0) and scales[1]["minimum"] == pytest.approx(
        12.0
    )
    pages = [page.split("_", 3)[-1] for page in facts["pages"]]
    assert {"Line_L1_3D_Resistivity.png", "Line_L2_3D_Resistivity.png"} <= set(pages)
    assert {"ip-3d_3D_Depth_025m.png", "ip-3d_IP_3D_2_3D_Depth_025m.png"} <= set(pages)
    package = out / "package"
    rasters = {path.name for path in (package / "rasters").glob("*.tif")}
    assert "ip-3d_IP_3D_2_Chargeability_025m.tif" in rasters
    assert "ip-3d_Resistivity_025m.tif" in rasters
    assert not any(name.startswith("ip-3d_IP_3D_2_Resistivity") for name in rasters)
    layers = set(vector_io.layer_names(package / VOLUME_GPKG))
    assert {"shell_footprints_ip_3d", "shell_footprints_ip_3d_ip_3d_2"} <= layers
    assert "conductor_footprints_ip_3d_ip_3d_2" not in layers
    second_shells = gpd.read_file(package / VOLUME_GPKG, layer="shell_footprints_ip_3d_ip_3d_2")
    assert set(second_shells.lines) == {"L2"}
    fits = pd.read_csv(package / "tables" / "fits.csv")
    assert list(fits.quantity) == ["IP", "DC", "IP"]


def test_a_joint_3d_models_slices_and_shells_are_written_as_rasters_and_layers(tmp_path):
    import zipfile

    import geopandas as gpd
    import rasterio

    line_run = _ip_run(tmp_path, "L1")
    volume_run = _volume_run(tmp_path)
    out = tmp_path / "out"
    execute_volumes(_spec(tmp_path), out, ip_runs=[line_run], ip_volume_runs=[volume_run])
    package = out / "package"
    scope = volume_run / "inversion" / "IP_3D"
    index = json.loads((package / "Test_licence_IP_3D_Package_Index.json").read_text("utf-8"))
    assert index["package"] == "ip-3d"
    rasters = {item["file"] for item in index["outputs"] if item["role"] == "raster"}
    assert rasters == {
        f"rasters/ip-3d_{quantity}_{depth}m{mask}.tif"
        for depth in ("025", "150")
        for quantity in ("Chargeability", "Resistivity")
        for mask in ("", "_beyond_DOI")
    }
    # A slice is the run's own, byte for byte.
    copied = package / "rasters" / "ip-3d_Chargeability_025m.tif"
    assert copied.read_bytes() == (scope / "IP_3D_Chargeability_Depth_025m_v01.tif").read_bytes()
    # The mask marks the cells beyond the DOI, as the sheets fade them: none at 25 m (index 0.1),
    # every cell at 150 m (index 0.9).
    for depth, beyond in (("025", 0), ("150", 32 * 8)):
        with rasterio.open(
            package / "rasters" / f"ip-3d_Chargeability_{depth}m_beyond_DOI.tif"
        ) as mask:
            assert mask.nodata == 0 and int((mask.read(1) == 1).sum()) == beyond
    slices = pd.read_csv(package / "tables" / "depth_slices.csv")
    assert list(slices.cells_inside_doi) == [256, 256, 0, 0]

    shells = gpd.read_file(package / VOLUME_GPKG, layer="shell_footprints_ip_3d")
    assert len(shells) == 2 and set(shells.run_id) == {"ip-3d"}
    assert set(shells.body) == {
        "IP_3D_chargeability_p90_Body_v01",
        "IP_3D_chargeability_mvv17p5_Body_v01",
    }
    # The conductor shells' outlines are a layer of their own, coloured as the resistivity they
    # are on the resistivity slices' stretch: the more conductive (P97) shell the darker.
    conductors = gpd.read_file(package / VOLUME_GPKG, layer="conductor_footprints_ip_3d")
    assert len(conductors) == 2 and set(conductors.run_id) == {"ip-3d"}
    assert list(conductors.level) == [2.7, 5.5]
    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.ip_package_outputs import _shell_style

    scale = color_ramps.resolve_scale(
        color_ramps.quantity_style("resistivity", unit="ohm m"), np.geomspace(10.0, 1000.0, 50)
    )
    style = _shell_style(conductors, scale, "conductivity")
    assert "conductivity P97 of the model, 5.5 mS/m (182 ohm m)" in style
    # The colours are bytes, summed as integers so the sum cannot wrap around.
    light, dark = color_ramps.colourize(1000.0 / np.array([2.7, 5.5]), scale)[:, :3].astype(int)
    assert sum(dark) < sum(light)
    # The resistor shells' outlines are a third layer, each coloured by its level as it stands on
    # the same stretch, with no reciprocal: the more resistive (P97) shell the brighter.
    resistors = gpd.read_file(package / VOLUME_GPKG, layer="resistor_footprints_ip_3d")
    assert len(resistors) == 2 and set(resistors.run_id) == {"ip-3d"}
    assert set(resistors.lines) == {"L1"}
    assert list(resistors.level) == [420.0, 1250.0]
    style = _shell_style(resistors, scale, "resistivity")
    assert "resistivity P90 of the model, 420 ohm m" in style
    assert "resistivity P97 of the model, 1,250 ohm m" in style
    dim, bright = color_ramps.colourize(np.array([420.0, 1250.0]), scale)[:, :3].astype(int)
    assert sum(bright) > sum(dim)
    assert "{},{},{},255".format(*bright) in style

    with zipfile.ZipFile(package / "Test_licence_IP_3D_Package.qgz") as archive:
        project = archive.read(archive.namelist()[0]).decode("utf-8")
    assert f"{VOLUME_GPKG}|layername=conductor_footprints_ip_3d" in project
    assert f"{VOLUME_GPKG}|layername=resistor_footprints_ip_3d" in project
    # Every set of shell footprints is hidden when the project opens.
    from xml.etree import ElementTree as ET

    checked = {
        node.get("name"): node.get("checked")
        for node in ET.fromstring(project).iter("layer-tree-layer")
    }
    assert {
        checked[f"Joint 3-D model {words} (ip-3d)"]
        for words in ("shell footprints", "conductor footprints", "resistor footprints")
    } == {"Qt::Unchecked"}
    from types import SimpleNamespace

    from mining_pipeline.core.ip.package import read_volumes
    from mining_pipeline.products.ip_package_outputs import VOLUMES, methods

    said = " ".join(
        methods(SimpleNamespace(volumes=read_volumes(volume_run), geology=(), kind=VOLUMES))  # ty: ignore[invalid-argument-type]
    )
    assert "resistor footprints the same of each resistor shell" in said
    assert "the shell, conductor, resistor and class footprints" in said
    # The project holds the GeoPackage's layers and each slice on its sheet's colour scale, with
    # paths relative to it.
    assert f"{VOLUME_GPKG}|layername=lines" in project
    assert "rasters/ip-3d_Chargeability_025m.tif" in project
    assert "rasters/ip-3d_Chargeability_025m_beyond_DOI.tif" in project
    assert "Joint 3-D model, 25 m below ground" in project
    scale = _facts(out, VOLUME_FACTS)["volumes"][0]["colour_scales"]["chargeability"]
    assert f'classificationMax="{scale["maximum"]:.6f}"' in project
    assert str(tmp_path.resolve()) not in project and str(tmp_path) not in project


def test_a_joint_3d_run_written_before_the_resistor_shells_is_packaged_as_before(tmp_path):
    """A run from before the resistor shells holds no resistor footprints: it is read and
    packaged with its shell and conductor footprints, and no resistor layer."""

    from mining_pipeline.core.ip.package import read_footprints, read_volumes
    from mining_pipeline.core.spatial import vector_io

    volume_run = _volume_run(tmp_path, resistors=False)
    (volume,) = read_volumes(volume_run)
    assert set(volume.footprints) == {"IP_3D", "IP_3D_Conductors"}
    assert read_footprints(volume, EPSG, scope="IP_3D_Resistors") is None
    assert read_footprints(volume, EPSG, scope="IP_3D_Conductors") is not None
    out = tmp_path / "out"
    execute_volumes(
        _spec(tmp_path), out, ip_runs=[_ip_run(tmp_path, "L1")], ip_volume_runs=[volume_run]
    )
    layers = set(vector_io.layer_names(out / "package" / VOLUME_GPKG))
    assert {"shell_footprints_ip_3d", "conductor_footprints_ip_3d"} <= layers
    assert "resistor_footprints_ip_3d" not in layers


def test_every_joint_3d_model_opens_on_its_shallowest_chargeability_slice():
    """A licence's models cover separate areas, so each opens shown, not only the first."""

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.ip_package_outputs import _rasters, _Slice

    scale = color_ramps.resolve_scale(
        color_ramps.quantity_style("concentration_ppm", unit="ppm"), np.array([1.0, 20.0])
    )
    slices = [
        _Slice(
            run_id=run,
            depth=depth,
            quantity=quantity,
            label=quantity.title(),
            index="ip_doi",
            scale=scale,
            raster=f"rasters/{run}_{quantity}_{depth:g}.tif",
            mask=f"rasters/{run}_{quantity}_{depth:g}_beyond.tif",
            cells=4,
            cells_inside_doi=4,
        )  # fmt: skip
        for run, depths in (("north", (25.0, 50.0)), ("south", (50.0, 25.0, 100.0)))
        for depth in depths
        for quantity in ("chargeability", "resistivity")
    ]
    rasters = _rasters(slices)
    # The project draws each cell as inverted, the masks cell by cell with their slices.
    assert {raster.style.resampling for raster in rasters} == {"nearest"}
    masks = [raster for raster in rasters if raster.file.endswith("_beyond.tif")]
    assert masks and all(raster.style.kind == "pseudocolor" for raster in masks)
    shown = {(raster.group, raster.file) for raster in rasters if raster.visible}
    assert shown == {
        (f"Joint 3-D model, 25 m below ground ({run})", f"rasters/{run}_chargeability_25.tif")
        for run in ("north", "south")
    }
    # Every slice opens in full colour: the white mask over its cells beyond the DOI is hidden.
    assert not any(raster.visible for raster in masks)


def test_the_package_reads_the_3d_bodies_without_taking_the_inversion_into_its_code_identity():
    from mining_pipeline.core.datasets.code_identity import static_dependency_records

    for adapter in ("ip_package", "ip_volume_package"):
        modules = {
            record.module
            for record in static_dependency_records(
                [f"mining_pipeline.engine.workflows.adapters.{adapter}"]
            )
        }
        assert "mining_pipeline.core.ip.contracts" in modules
        assert not modules & {
            "mining_pipeline.core.ip.inversion_3d",
            "mining_pipeline.core.ip.inversion",
            "mining_pipeline.core.ip.solvers",
            "mining_pipeline.core.ip.chargeability_groups",
        }, adapter
