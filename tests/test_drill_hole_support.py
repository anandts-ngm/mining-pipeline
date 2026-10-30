"""Drill holes from a drilling specification, drawn beside a magnetic campaign."""

from __future__ import annotations

import json
import math
import zipfile
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling import hole_support
from mining_pipeline.core.magnetics import sections
from mining_pipeline.engine.workflows.drill_targeting import hole_source_paths
from tests.helpers.historical import (
    FIELD_SCATTER,
    FIELD_SHIFT,
    MAP_POSITIONS,
    RECENT_OFFSET,
    write_drill_specification,
)

EPSG = 32649
ORIGIN = (500_000.0, 5_500_000.0)
BOUNDS = (ORIGIN[0] - 100.0, ORIGIN[1] - 100.0, ORIGIN[0] + 300.0, ORIGIN[1] + 300.0)


def _terrain(eastings, northings):
    x, _y = np.broadcast_arrays(
        np.asarray(eastings, dtype=float), np.asarray(northings, dtype=float)
    )
    return 1000.0 + 0.01 * (x - ORIGIN[0])


def _support(tmp_path):
    spec = write_drill_specification(tmp_path, epsg=EPSG, origin=ORIGIN)
    notes: list[str] = []
    support = hole_support.read_drill_holes(
        spec, epsg=EPSG, bounds=BOUNDS, terrain=_terrain, notes=notes
    )
    return spec, support, notes


def test_holes_are_read_from_the_specification_and_drawn_on_nominal_paths(tmp_path):
    spec, support, _notes = _support(tmp_path)

    assert support.summary() == {"historical": 5, "recent": 1, "trenches": 1}
    collars = support.collars.set_index("hole_id")
    assert sorted(collars.index) == [
        "DH-3694-1",
        "DH-3694-2",
        "DH-3694-3",
        "DH-3694-4",
        "DH-3694-7",
        "RC01",
    ]
    # A field-located hole stands at its GPS fix, not at its digitised map position.
    controlled = collars.loc["DH-3694-1"]
    assert controlled.field_controlled
    assert (controlled.easting, controlled.northing) == pytest.approx(
        (ORIGIN[0] + 20.0 + FIELD_SHIFT[0], ORIGIN[1] + 20.0 + FIELD_SHIFT[1])
    )
    assert controlled.depth_m == pytest.approx(305.9)
    # A hole never field-located takes the correction fitted to the four that were.
    corrected = collars.loc["DH-3694-7"]
    assert not corrected.field_controlled
    assert corrected.correction_model == "translation" and corrected.correction_controls == 4
    mean_scatter = np.mean(list(FIELD_SCATTER.values()), axis=0)
    assert (corrected.easting - corrected.map_easting) == pytest.approx(
        FIELD_SHIFT[0] + mean_scatter[0]
    )
    assert corrected.map_shift_m == pytest.approx(
        math.hypot(FIELD_SHIFT[0] + mean_scatter[0], FIELD_SHIFT[1] + mean_scatter[1])
    )
    assert corrected.depth_m == pytest.approx(57.6)
    assert collars.loc["DH-3694-2"].depth_m == pytest.approx(MAP_POSITIONS[2][2])
    # Collars stand on the terrain; historical holes go straight down to their recorded depth.
    traces = support.traces.set_index("hole_id")
    collar, toe = np.asarray(traces.loc["DH-3694-1"].geometry.coords)
    assert collar[2] == pytest.approx(_terrain([collar[0]], [collar[1]])[0])
    assert controlled.rl_m == pytest.approx(collar[2])
    assert toe == pytest.approx(collar - [0.0, 0.0, 305.9])
    # The recent hole follows its collar sheet: 120 m east-dipping at 60 degrees.
    recent = collars.loc["RC01"]
    assert (recent.easting, recent.northing) == pytest.approx(
        (ORIGIN[0] + RECENT_OFFSET[0], ORIGIN[1] + RECENT_OFFSET[1])
    )
    collar, toe = np.asarray(traces.loc["RC01"].geometry.coords)
    assert toe - collar == pytest.approx([60.0, 0.0, -120.0 * math.sin(math.radians(60.0))])
    assert recent.role == "recent" and math.isnan(recent.map_easting)
    assert "azimuth 90 deg, dip 60 deg" in recent.path_basis
    assert list(support.trenches.trench_id) == ["K-1"]

    sources = hole_source_paths(json.loads(spec.read_text(encoding="utf-8")), spec.parent)
    written = hole_support.write_drill_hole_package(
        support, tmp_path / "out", "XV", sources=sources
    )
    package = tmp_path / "out" / "XV_Drill_Holes.gpkg"
    assert written.outputs == (package,)
    collars_layer = gpd.read_file(package, layer=hole_support.COLLAR_LAYER)
    assert collars_layer.role.value_counts().to_dict() == {"historical": 5, "recent": 1}
    assert {
        "hole_id",
        "role",
        "easting",
        "northing",
        "rl_m",
        "depth_m",
        "azimuth_deg",
        "dip_deg",
        "sd_easting_m",
        "map_shift_m",
        "correction_model",
        "position_basis",
    } <= set(collars_layer.columns)
    traces_layer = gpd.read_file(package, layer=hole_support.TRACE_LAYER)
    assert len(traces_layer) == 6 and traces_layer.has_z.all()
    assert len(gpd.read_file(package, layer=hole_support.TRENCH_LAYER)) == 1
    provenance = gpd.read_file(package, layer=hole_support.SOURCE_TABLE)
    assert provenance.path.tolist() == [str(spec), *map(str, sources)]
    assert provenance.sha256.str.len().eq(64).all()


def test_holes_outside_the_extent_are_not_drawn(tmp_path):
    spec = write_drill_specification(tmp_path, epsg=EPSG, origin=ORIGIN)
    # A box around DH-3694-1 alone: the recent hole, kept by the reader wherever it is, falls
    # outside it like the other historical holes.
    bounds = (ORIGIN[0], ORIGIN[1], ORIGIN[0] + 60.0, ORIGIN[1] + 30.0)
    support = hole_support.read_drill_holes(spec, epsg=EPSG, bounds=bounds, terrain=_terrain)
    assert support.collars.hole_id.tolist() == ["DH-3694-1"]
    assert support.summary()["recent"] == 0
    with pytest.raises(ValueError, match="EPSG:32649"):
        hole_support.read_drill_holes(spec, epsg=32650, bounds=bounds, terrain=_terrain)


def test_scene_receives_the_holes_with_their_logged_classes_and_analyses(tmp_path):
    from mining_pipeline.core.datasets.scientific_scene import ScientificScene
    from mining_pipeline.core.drilling.interval_logs import build_scene_logs
    from mining_pipeline.products import magnetic_scene
    from mining_pipeline.products.drill_style import drillhole_path

    _spec, support, _notes = _support(tmp_path)
    holes = {hole["id"]: hole for hole in hole_support.scene_drillholes(support)}
    assert holes["DH-3694-1"]["kind"] == "historical" and holes["RC01"]["kind"] == "current"
    assert all(drillhole_path(hole) is not None for hole in holes.values())
    classes = holes["DH-3694-1"]["logs"][0]
    assert classes["type"] == "categorical"
    assert [row["value"] for row in classes["intervals"]] == ["cover", "granodiorite"]
    assert [row["value"] for row in holes["RC01"]["logs"][0]["intervals"]] == [
        "cover",
        "granodiorite",
    ]
    copper = holes["DH-3694-1"]["historical"]["assay_channels"]
    assert [(c["label"], c["maximum"], c["records"]) for c in copper] == [
        ("Cu | historical spectral", 0.12, 2)
    ]

    logs = build_scene_logs({"drillholes": list(holes.values())})
    channels = {channel["key"]: channel for channel in logs["channels"]}
    assert channels["logged_class"]["categories"] == ["cover", "granodiorite", "volcanic"]
    assert not logs["issues"]

    scene = magnetic_scene.write_scene_html(
        tmp_path,
        "XV_Test",
        project_name="Test",
        run_id="drill-test",
        epsg=EPSG,
        bodies=[],
        surface_rgb=np.full((2, 2, 3), 128, dtype=np.uint8),
        surface_extent=BOUNDS,
        surface_elevation_m=1000.0,
        boundary=None,
        status="PROVISIONAL_NON_SCORING",
        overlays=hole_support.scene_overlays(support),
        drillholes=hole_support.scene_drillholes(support),
    )
    payload = ScientificScene.read(scene).payload
    assert sorted(hole["id"] for hole in payload["drillholes"]) == sorted(holes)
    assert payload["overlays"][0]["name"] == "Trenches"


def test_a_hole_is_projected_onto_a_section_it_passes_near():
    line = sections.SectionLine("S1", "test", 0.0, 0.0, 1000.0, 0.0, 90.0, 1000.0, "east-west")
    vertical = {
        "hole_id": "V",
        "role": "historical",
        "points": [[300.0, 120.0, 900.0], [300.0, 120.0, 700.0]],
    }
    projected = sections.project_hole(vertical, line)
    assert projected is not None
    assert projected["along_m"].tolist() == [300.0, 300.0]
    assert projected["elevation_m"].tolist() == [900.0, 700.0]
    assert projected["offset_m"] == pytest.approx(120.0)
    far = dict(vertical, points=[[300.0, 220.0, 900.0], [300.0, 220.0, 700.0]])
    assert sections.project_hole(far, line) is None
    assert sections.project_hole(far, line, max_offset_m=250.0) is not None
    # An inclined hole collared 220 m off the plane that drills through it is drawn.
    crossing = dict(vertical, points=[[500.0, 220.0, 900.0], [500.0, -50.0, 600.0]])
    crossed = sections.project_hole(crossing, line)
    assert crossed is not None and crossed["offset_m"] == 0.0
    beyond = dict(vertical, points=[[1200.0, 0.0, 900.0], [1200.0, 0.0, 700.0]])
    assert sections.project_hole(beyond, line) is None


def test_an_ip_line_places_a_projected_hole_at_its_station_chainage():
    import pandas as pd

    from mining_pipeline.products.inversion_figures import _hole_path_commands, _ip_line_geometry

    # Stations numbered from chainage 100 m, running north.
    stations = pd.DataFrame(
        {
            "line_id": "L1",
            "station_m": [100.0, 300.0, 600.0],
            "easting": 1000.0,
            "northing": [0.0, 200.0, 500.0],
            "elevation_m": [900.0, 905.0, 910.0],
        }
    )
    chain0, line, (chain, _ground) = _ip_line_geometry(stations)
    assert chain0 == 100.0 and chain.tolist() == [100.0, 300.0, 600.0]
    assert (line.azimuth_deg, line.length_m) == (0.0, 500.0)
    hole = {"hole_id": "H1", "role": "recent", "points": [[1040.0, 250.0, 905.0]]}
    projected = sections.project_hole(hole, line)
    assert projected is not None and projected["along_m"].tolist() == [250.0]
    commands = _hole_path_commands([projected], lambda along: chain0 + along, lambda z: z)
    assert "350.00 905.00 m S" in commands and any("(H1) Tj" in text for text in commands)


def test_the_drill_specification_inputs_are_never_delivered_interpretation(tmp_path):
    import shutil

    from mining_pipeline.core.interpretation import delivered_vectors

    spec = write_drill_specification(tmp_path / "drill", epsg=EPSG, origin=ORIGIN)
    sources = hole_source_paths(json.loads(spec.read_text(encoding="utf-8")), spec.parent)
    drilling = tmp_path / "drill" / "inputs"
    survey = tmp_path / "survey"
    survey.mkdir()
    # A copy of the collar package in the survey folder is still the collar package.
    shutil.copy(drilling / "controls.gpkg", survey / "collar_copy.gpkg")
    interpretation = survey / "magnetic_interpretation.gpkg"
    gpd.read_file(drilling / "trenches.gpkg").to_file(interpretation, layer="outline")
    roots = (survey, drilling)

    found = delivered_vectors.discover_delivered_vectors(roots)
    assert {path.name for path in found} == {
        "collar_copy.gpkg",
        "magnetic_interpretation.gpkg",
        "trenches.gpkg",
    }
    found = delivered_vectors.discover_delivered_vectors(roots, exclude=sources)
    assert [path.name for path in found] == ["magnetic_interpretation.gpkg"]


def test_the_geological_model_checks_itself_on_the_specification_logs(tmp_path, monkeypatch):
    from mining_pipeline.core.geology import geological_model
    from mining_pipeline.core.magnetics.contracts import ProcessingState
    from mining_pipeline.engine.workflows import magnetic_context, magnetics

    _spec, support, _notes = _support(tmp_path)
    seen = {}

    def build(geology, output_dir, **kwargs):
        seen.update(kwargs)

    empty = gpd.GeoDataFrame(geometry=[], crs=EPSG)  # ty: ignore[no-matching-overload]
    monkeypatch.setattr(magnetics.magnetic_maps, "geology_frame", lambda context: empty)
    monkeypatch.setattr(geological_model, "build_geological_model", build)
    magnetic_context.geological_model_support(
        None,
        tmp_path,
        data_prefix="XV",
        target_epsg=EPSG,
        extent_xy=BOUNDS,
        terrain_of=_terrain,
        dem_path=None,
        state=ProcessingState(),
        drill_holes=support,
    )
    logs = seen["historical"]
    assert "DH-3694-1" in set(logs.collars.hole_id)
    cover = type("Unit", (), {"kind": "cover", "code": "Q"})()
    pins, summaries = geological_model.drill_constraints([cover], logs, _terrain, BOUNDS)
    first = summaries.set_index("hole_id").loc["DH-3694-1"]
    assert (first.cover_thickness_m, first.bedrock_class) == (2.0, "intrusive")
    assert set(pins.hole_id) >= {"DH-3694-1", "DH-3694-7"}

    seen.clear()
    magnetic_context.geological_model_support(
        None,
        tmp_path,
        data_prefix="XV",
        target_epsg=EPSG,
        extent_xy=BOUNDS,
        terrain_of=_terrain,
        dem_path=None,
        state=ProcessingState(),
    )
    assert seen["historical"] is None


def test_the_magnetic_operation_binds_the_specification_and_its_hole_files(project, monkeypatch):
    from mining_pipeline.engine.workflows.operations import resolve_operation
    from mining_pipeline.phases.base import RunContext

    cfg, register, work = project
    spec = write_drill_specification(work / "drilling", epsg=cfg.target_epsg, origin=ORIGIN)
    boundary = work / "boundary.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["licence"]},
        geometry=gpd.GeoSeries.from_xy([ORIGIN[0]], [ORIGIN[1]]).buffer(500.0),
        crs=cfg.target_epsg,
    ).to_file(boundary, layer="licence", driver="GPKG")
    invocation = work / "requests" / "magnetics.json"
    invocation.parent.mkdir()
    invocation.write_text(
        json.dumps(
            {
                "inputs": {
                    "source_roots": [],
                    "boundary": str(boundary),
                    "dem": None,
                    "drill_spec": "../drilling/spec/drill_spec.json",
                }
            }
        ),
        encoding="utf8",
    )
    operation = resolve_operation("magnetics.process", invocation)
    operation.bind_context(cfg, register)
    candidates = operation.input_candidates()
    roles: dict[Path, set[str]] = {}
    for candidate in candidates:
        if candidate.path is not None:
            roles.setdefault(candidate.path, set()).add(candidate.source_key)
    sources = hole_source_paths(json.loads(spec.read_text(encoding="utf-8")), spec.parent)
    assert "drill_spec" in roles[spec]
    assert all("drill_spec source" in roles[path] for path in sources)
    assert {path.name for path in sources} == {
        "register.xlsx",
        "map_positions.csv",
        "controls.gpkg",
        "collars.xlsx",
        "log.xlsx",
        "trenches.gpkg",
    }

    seen = {}

    def consume(**kwargs):
        seen.update(kwargs)
        kwargs["output_dir"].mkdir(parents=True, exist_ok=True)
        (kwargs["output_dir"] / "Campaign.json").write_text("{}")
        return {"campaign": 1}

    monkeypatch.setattr("mining_pipeline.engine.workflows.magnetics.process_campaign", consume)
    ctx = RunContext(cfg, register, "drill-test", run_isolated=True, active_phase_id=operation.id)
    operation.run(ctx)
    assert seen["drill_spec"] == spec
    recorded = json.loads(
        (ctx.phase_dir(operation.id) / "scientific" / "Operation_Spec.json").read_text("utf8")
    )
    assert recorded["resolved_inputs"]["drill_spec"] == str(spec)


def _bury_a_dipole(package):
    """Replace the fixture's readings with the field of a dipole 80 m under the survey centre.

    The Euler sheet that carries the collars needs depths that sit below ground; the fixture's
    own field is a sinusoid in reading order with no source to find.
    """

    hm = pytest.importorskip("harmonica")
    from pyproj import Transformer

    from tests.test_mag_drape_terrain import EPSG as SURVEY_EPSG
    from tests.test_mag_drape_terrain import _ground

    readings = gpd.read_file(package, layer="readings")
    x, y = Transformer.from_crs(4326, SURVEY_EPSG, always_xy=True).transform(
        readings["Longitude"].to_numpy(float), readings["Latitude"].to_numpy(float)
    )
    centre = (450_095.0, 5_100_045.0)
    depth = float(_ground(*centre)) - 80.0
    unit = np.array([0.0, np.cos(np.radians(65.0)), -np.sin(np.radians(65.0))])
    field = hm.dipole_magnetic(
        (x, y, readings["Altitude"].to_numpy(float)),
        (centre[0], centre[1], depth),
        unit * 2.0e7,
        field="b",
    )
    readings["Mag"] = 58_000.0 + hm.total_field_anomaly(field, 65.0, 0.0)
    readings.to_file(package, layer="readings", driver="GPKG")


def test_a_campaign_draws_its_drill_holes_and_without_them_is_unchanged(tmp_path):
    from mining_pipeline.core.magnetics.contracts import CampaignSettings
    from mining_pipeline.engine.workflows.magnetics import process_campaign
    from mining_pipeline.products.pdf_map import read_figure_bundle
    from tests.test_mag_drape_terrain import EPSG as SURVEY_EPSG
    from tests.test_mag_drape_terrain import _survey

    source, boundary, dem = _survey(tmp_path, draped=True)
    _bury_a_dipole(source / "points.gpkg")
    spec = write_drill_specification(
        tmp_path / "drilling", epsg=SURVEY_EPSG, origin=(450_000.0, 5_100_000.0)
    )

    def run(name, **options):
        return process_campaign(
            source_root=source,
            output_dir=tmp_path / name,
            cache_root=tmp_path / "cache",
            project_name="Test",
            data_prefix="Test",
            target_epsg=SURVEY_EPSG,
            boundary=boundary,
            dem_path=dem,
            run_id=name,
            settings=CampaignSettings(
                target_epsg=SURVEY_EPSG,
                survey_selection="all_valid",
                inversion_mode="off",
                lolo_max_lines=2,
                dem_vertical_offset_m=0.0,
                dem_vertical_offset_basis="fixture DEM shares the survey vertical frame",
            ),
            link_external_context=False,
            **options,
        )

    plain = run("plain")
    drawn = run("drawn", drill_spec=spec)

    assert {path.name for path in drawn.outputs} - {path.name for path in plain.outputs} == {
        "Test_Drill_Holes.gpkg"
    }
    assert {path.name for path in plain.outputs} <= {path.name for path in drawn.outputs}
    plain_metrics = json.loads(plain.manifest.read_text(encoding="utf8"))["metrics"]
    drawn_metrics = json.loads(drawn.manifest.read_text(encoding="utf8"))["metrics"]
    assert set(drawn_metrics) - set(plain_metrics) == {
        "drill_holes_historical",
        "drill_holes_recent",
        "drill_trenches",
    }
    assert (drawn_metrics["drill_holes_historical"], drawn_metrics["drill_holes_recent"]) == (5, 1)
    package = tmp_path / "drawn" / "Test_Drill_Holes.gpkg"
    assert len(gpd.read_file(package, layer=hole_support.COLLAR_LAYER)) == 6
    with zipfile.ZipFile(tmp_path / "drawn" / "Test_Phase11_Magnetic_Interpretation.qgz") as qgz:
        project_text = qgz.read(next(n for n in qgz.namelist() if n.endswith(".qgs"))).decode()
    assert 'name="Drill holes"' in project_text
    assert "Historical drill hole (collar)" in project_text
    # The map sheets carry the collars and their labels.
    pages, _notes = read_figure_bundle(tmp_path / "drawn" / "Test_Scientific_Figures.json")
    assert any("(DH-3694-1) Tj" in page.content for page in pages)
    pages, _notes = read_figure_bundle(tmp_path / "plain" / "Test_Scientific_Figures.json")
    assert not any("DH-3694" in page.content for page in pages)


def test_a_core_pxrf_series_is_one_channel_whichever_instrument_read_each_depth():
    from mining_pipeline.core.drilling.hole_support import _analysis_record

    series = "core pXRF on the Vanta 801119 scale"
    analyses = pd.DataFrame(
        {
            "hole_id": "H1",
            "element": "Cu",
            "from_m": [0.0, 1.0, 2.0],
            "to_m": [1.0, 2.0, 3.0],
            "value": [0.01, 0.02, 0.03],
            "unit": "%",
            "method": [
                "core pXRF Vanta 801119",
                "core pXRF Bruker on the Vanta 801119 scale",
                "fire assay",
            ],
            "series": [series, series, None],
            "sample_id": ["a", "b", "c"],
            "source": ["pxrf.csv", "pxrf.csv", "lab.csv"],
            "flagged": False,
        }
    )
    record = _analysis_record(analyses, "H1")
    assert record is not None
    channels = {channel["field"]: channel["records"] for channel in record["assay_channels"]}
    assert channels == {"cu_core_pxrf_on_the_vanta_801119_scale": 2, "cu_fire_assay": 1}
    # Each sample still names the instrument that read it.
    methods = [sample["method"] for sample in record["samples"]]
    assert methods[:2] == ["core pXRF Vanta 801119", "core pXRF Bruker on the Vanta 801119 scale"]
