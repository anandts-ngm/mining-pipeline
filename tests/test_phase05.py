from __future__ import annotations

import struct
import zipfile
from dataclasses import replace
from pathlib import Path
from xml.etree import ElementTree as ET

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.enums import ColorInterp, Compression
from rasterio.transform import from_origin
from shapely.geometry import box

from mining_pipeline.core.execution_policy import ExecutionMode, resolve_execution_policy
from mining_pipeline.core.qaqc import Decision
from mining_pipeline.core.spatial import vector_io
from mining_pipeline.core.terrain import drone_survey
from mining_pipeline.phases.base import RunContext
from mining_pipeline.phases.phase05_drone_lidar import Phase05DroneLidar


def _raster(
    path: Path,
    *,
    x: float,
    bands: int = 1,
    dtype: str = "float32",
    crs: object = "EPSG:32647",
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = np.arange(36, dtype=dtype).reshape(6, 6)
    profile = {
        "driver": "GTiff",
        "height": 6,
        "width": 6,
        "count": bands,
        "dtype": dtype,
        "crs": crs,
        "transform": from_origin(x, 5_096_000, 1, 1),
        "nodata": -9999 if dtype == "float32" else 0,
    }
    with rasterio.open(path, "w", **profile) as target:
        for band in range(1, bands + 1):
            target.write(data, band)
    return path


def _las(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = bytearray(227)
    header[:4] = b"LASF"
    header[24:26] = bytes((1, 2))
    struct.pack_into("<H", header, 94, 227)
    struct.pack_into("<I", header, 96, 227)
    struct.pack_into("<I", header, 100, 0)
    header[104] = 3
    struct.pack_into("<H", header, 105, 34)
    struct.pack_into("<I", header, 107, 10)
    struct.pack_into("<3d", header, 131, 0.01, 0.01, 0.01)
    struct.pack_into("<3d", header, 155, 0, 0, 0)
    struct.pack_into("<6d", header, 179, 314_006, 314_000, 5_096_000, 5_095_994, 1200, 1100)
    path.write_bytes(header)
    return path


def _campaign(root: Path) -> Path:
    original = root / "2. Processed" / "01_DJI_TERRA_ORIGINAL_EXPORT_DO_NOT_EDIT"
    colours = root / "2. Processed" / "02_METASHAPE_ORTHO_COLOR_CORRECTED"
    final = root / "2. Processed" / "03_DEM_MOSAIC_FINAL"
    for number in range(1, 80):
        block = original / f"B{number}_export"
        x = 314_000 + number * 10
        _raster(block / "dem.tif", x=x)
        _raster(block / "dsm.tif", x=x)
        _raster(block / "dom.tif", x=x, bands=4, dtype="uint8")
        (block / f"B{number}_{'L3' if number <= 4 else 'L2'}_report.pdf").write_bytes(
            b"%PDF synthetic"
        )
        if number != 69:
            _las(block / "cloud_merged.las")
    _raster(colours / "Ortho_B1.tif", x=314_010, bands=4, dtype="uint8")
    _raster(final / "MINING_PIPELINE_FULL_AREA_DEM_MOSAIC_FINAL.tif", x=314_000)
    control = root / "4. Conrol point"
    control.mkdir(parents=True)
    (control / "control-certificate.pdf").write_bytes(b"%PDF control")
    reports = root / "5.Daily_report"
    reports.mkdir(parents=True)
    (reports / "daily-01.pdf").write_bytes(b"%PDF daily")
    return root


def _phase04_output(config) -> None:
    path = config.output_root / "04_Phase_4_Preliminary_Prospect_Delineation_and_Ranking"
    target = path / "prospects.gpkg"
    prospects = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [
            {
                "candidate_id": "P-001",
                "prospect_class": "C",
                "geometry": box(314_000, 5_095_990, 314_100, 5_096_010),
            }
        ],
        geometry="geometry",
        crs="EPSG:32647",
    )
    vector_io.write_layer(prospects, target, layer="prospect_candidate_areas")


def test_processed_masters_are_selected_and_tracked(tmp_path):
    campaign = tmp_path / "campaign"
    processed = tmp_path / "photogrammetry"
    _raster(campaign / "B1" / "dom.tif", x=314_000, bands=4, dtype="uint8")
    master = _raster(
        processed / "B1" / "runs" / "run1" / "master" / "B1_ORTHO_MASTER.tif",
        x=314_000,
        bands=4,
        dtype="uint8",
    )
    spec = drone_survey.SurveyLayoutSpec(processed_ortho_root=processed)
    survey = drone_survey.inspect_survey(campaign, target_epsg=32647, survey=spec)
    ortho = survey.blocks[0].preferred_ortho
    assert ortho is not None
    assert ortho.path == master
    assert ortho.relative_path == master.relative_to(processed).as_posix()
    assert survey.blocks[0].colour_ortho is None
    before = drone_survey.source_tree_identity(campaign, survey=spec)
    (master.parent / "qa.json").write_text('{"status":"PASS"}')
    assert drone_survey.source_tree_identity(campaign, survey=spec) != before
    master.unlink()
    with pytest.raises(drone_survey.Phase05DataError, match="missing=\\[1\\]"):
        drone_survey.inspect_survey(campaign, target_epsg=32647, survey=spec)


def test_jpeg_mosaic_preserves_validity_mask(tmp_path):
    from mining_pipeline.core.spatial import raster_writers, vrt_mosaic

    source = tmp_path / "rgba.tif"
    data = np.full((4, 64, 64), 180, dtype="uint8")
    data[3] = 255
    data[3, :16, :16] = 0
    with rasterio.open(
        source,
        "w",
        driver="GTiff",
        width=64,
        height=64,
        count=4,
        dtype="uint8",
        crs="EPSG:32647",
        transform=from_origin(314_000, 5_096_000, 1, 1),
        photometric="RGB",
        alpha="YES",
    ) as writer:
        writer.write(data)
        writer.colorinterp = tuple(ColorInterp(i) for i in (3, 4, 5, 6))
    destination = tmp_path / "jpeg.tif"
    raster_writers.write_cog(source, destination, compress="JPEG", quality=90)
    with rasterio.open(source) as original, rasterio.open(destination) as compressed:
        assert compressed.compression == Compression.jpeg
        assert compressed.crs == original.crs
        assert compressed.transform == original.transform
        np.testing.assert_array_equal(compressed.dataset_mask(), original.dataset_mask())
    vrt = tmp_path / "portable.vrt"
    vrt_mosaic.build_vrt_mosaic((destination,), vrt)
    with rasterio.open(vrt) as virtual, rasterio.open(destination) as compressed:
        np.testing.assert_array_equal(virtual.dataset_mask(), compressed.dataset_mask())


def test_campaign_inventory_identity_survives_relocation(tmp_path):
    import shutil

    source = _campaign(tmp_path / "original")
    before = drone_survey.source_tree_identity(source)
    moved = tmp_path / "another_mount" / "campaign"
    shutil.copytree(source, moved)
    assert drone_survey.source_tree_identity(moved) == before


@pytest.mark.parametrize("bands,dtype", [(3, "uint16"), (1, "uint8"), (4, "uint8")])
def test_jpeg_mosaic_validates_later_blocks_before_merge(tmp_path, bands, dtype):
    paths = [
        _raster(tmp_path / "first.tif", x=314_000, bands=3, dtype="uint8"),
        _raster(tmp_path / "second.tif", x=314_010, bands=bands, dtype=dtype),
    ]
    sources = tuple(drone_survey.inspect_raster(path, tmp_path) for path in paths)
    with pytest.raises(drone_survey.Phase05DataError, match="JPEG viewing mosaics require"):
        drone_survey.build_mosaic(
            sources,
            tmp_path / "mosaic.tif",
            target_epsg=32647,
            label="orthomosaic",
            compress="JPEG",
        )


@pytest.mark.parametrize("use_previews", [False, True])
def test_phase05_postflight_slice_produces_real_outputs(project, monkeypatch, use_previews):
    config, register, work = project
    campaign = _campaign(work / "campaign")
    if use_previews:
        config.paths.phase05_ortho_preview_sources = {
            name: _raster(
                work / "producer" / f"{name}_overview.tif", x=314_000, bands=4, dtype="uint8"
            )
            for name in ("L", "P1")
        }
        for master in campaign.rglob("dom.tif"):
            master.unlink()
    monkeypatch.setenv("MINING_PIPELINE_PHASE05_SOURCE_ROOT", str(campaign))
    monkeypatch.setenv("MINING_PIPELINE_PDAL_BIN", "")
    _phase04_output(config)
    phase = Phase05DroneLidar()
    ctx = RunContext(config=config, register=register, run_id="phase05-test")

    phase.prepare(ctx)
    result = phase.run(ctx)
    report = phase.qaqc(ctx)

    assert result.status == "ok"
    assert all(path.is_file() for path in result.outputs)
    # Name the structural terrain products rather than pinning a count: a magic number says nothing
    # about whether a geologist received the illuminations and derivatives the reading depends on.
    produced = {path.name for path in result.outputs}
    for token in (
        # Four illumination directions that fold to four *distinct* axes modulo 180. The set
        # was 045/135/225/315, which spent four rasters on two axes because reciprocal
        # illuminations are one look. 315 is kept: north-west light is the cartographic
        # convention and relief lit from the south-east reads inside-out.
        "Drone_DTM_Hillshade_000deg",
        "Drone_DTM_Hillshade_045deg",
        "Drone_DTM_Hillshade_090deg",
        "Drone_DTM_Hillshade_315deg",
        "Drone_DTM_SlopeDeg",
        "Drone_DTM_Aspect",
        "Drone_DTM_Curvature_Profile",
        "Drone_DTM_Curvature_Plan",
        "Drone_DTM_TPI",
        "Drone_DTM_LRM_10m",
        "Drone_DTM_LRM_25m",
        "Drone_DTM_LRM_50m",
        "Drone_DTM_TRI",
        "Drone_DTM_Roughness",
    ):
        assert any(token in name for name in produced), f"missing terrain product: {token}"
    failed = {item.item for item in report.items if item.decision is Decision.FAIL}
    assert failed == {"Terrain interpretations"}
    assert not phase.gate(report, ctx).can_advance
    interpretation_check = next(
        item for item in report.items if item.item == "Terrain interpretations"
    )
    assert "structure_interpretation_line=0" in interpretation_check.note
    assert "outcrop_interpretation_polygon=0" in interpretation_check.note
    dependent = {
        item.item: item.decision
        for item in report.items
        if item.item in {"Field observation targets", "Sample planning targets"}
    }
    assert dependent == {
        "Field observation targets": Decision.NA,
        "Sample planning targets": Decision.NA,
    }
    portable_vrt = next(path for path in result.outputs if path.suffix == ".vrt")
    assert (
        "Orthomosaic_Portable_1p00m" if use_previews else "Orthomosaic_Portable_0p10m"
    ) in portable_vrt.name
    if use_previews:
        assert len(phase._preview_products) == 2
        assert any("Drone_Orthomosaic_P1" in path.name for path in result.outputs)
        assert all("missing DEM/DSM/DOM" not in str(row["data_gaps"]) for row in phase._block_rows)
    vrt_xml = ET.parse(portable_vrt).getroot()
    sources = list(vrt_xml.iter("SourceFilename"))
    assert sources
    assert {source.get("relativeToVRT") for source in sources} == {"1"}
    assert all(not Path(source.text or "").is_absolute() for source in sources)
    assert all(
        (portable_vrt.parent / (source.text or "")).resolve().is_file() for source in sources
    )
    moved_campaign = work / "campaign-source-unavailable"
    campaign.rename(moved_campaign)
    try:
        with rasterio.open(portable_vrt) as opened:
            assert opened.width > 0 and opened.height > 0
            opened.read(1, window=((0, 1), (0, 1)))
    finally:
        moved_campaign.rename(campaign)
    source = drone_survey.inspect_survey(campaign, target_epsg=32647)
    assert len(source.blocks) == 79
    assert sum(block.point_cloud is None for block in source.blocks) == 1
    interpretation = next(path for path in result.outputs if "Structure_Outcrop" in path.name)
    assert {
        "drone_block_coverage",
        "structure_interpretation_line",
        "outcrop_interpretation_polygon",
        "field_observation_point",
        "sample_planning_point",
        "phase04_prospect_candidates",
    } <= set(vector_io.list_gpkg_layers(interpretation))

    project_path = next(path for path in result.outputs if path.suffix == ".qgz")
    with zipfile.ZipFile(project_path) as archive:
        member = next(name for name in archive.namelist() if name.endswith(".qgs"))
        xml = ET.fromstring(archive.read(member))
    # Terrain is a property of the project, not of the 3D view: QGIS reads a per-view
    # <terrain type="dem"> back as flat ground, so a project that only declares it there opens a
    # 3D panel showing a plane.
    provider = xml.find('./ElevationProperties/terrainProvider[@type="raster"]/TerrainProvider')
    assert provider is not None
    assert provider.get("layer") == "Drone DTM_mining_pipeline"
    # The elevation model itself stays in true metres so the profile tool reports real heights.
    assert float(provider.get("scale") or 0) == 1.0

    # The 3D view must open usable: a saved camera pose (otherwise QGIS starts looking straight
    # down, which a 3D panel adds nothing over) and vertical exaggeration (this terrain is
    # kilometres wide and tens of metres high, so at true scale it reads as flat).
    view = xml.find("./mapViewDocks3D/view")
    assert view is not None
    terrain_element = view.find("./qgis3d/terrain")
    assert terrain_element is not None
    assert float(terrain_element.get("exaggeration") or 0) > 1.0
    # A restored scene keeps its own terrain, so the DEM must be named on the scene as well as in
    # the project's elevation properties, or the view opens on flat ground.
    assert terrain_element.get("layer") == "Drone DTM_mining_pipeline"
    generator_element = terrain_element.find("./generator")
    assert generator_element is not None
    assert generator_element.get("type") == "dem"
    pose = view.find("./camera-pose")
    assert pose is not None
    assert float(pose.get("pitch") or 0) > 0.0
    assert float(pose.get("dist") or 0) > 0.0

    # Every raster must carry its own stretch. Without one QGIS renders a float band across the
    # whole float range, and terrain spanning a couple of hundred metres arrives as flat grey.
    rasters = [layer for layer in xml.iter("maplayer") if layer.get("type") == "raster"]
    assert rasters
    for layer in rasters:
        renderer = layer.find("./pipe/rasterrenderer")
        assert renderer is not None, f"{layer.findtext('layername')} has no renderer"
        bounds = [
            float(node.text or "nan")
            for tag in ("minValue", "maxValue")
            for node in renderer.iter(tag)
        ]
        ramp = renderer.find("./rastershader/colorrampshader")
        if ramp is not None:
            bounds += [
                float(ramp.get("minimumValue") or "nan"),
                float(ramp.get("maximumValue") or "nan"),
            ]
        assert bounds, f"{layer.findtext('layername')} has no stretch"
        assert all(abs(value) < 1e30 for value in bounds), (
            f"{layer.findtext('layername')} stretches over the whole float range"
        )


def test_coverage_falls_back_to_target_crs_terrain_and_keeps_empty_schema(tmp_path):
    campaign = _campaign(tmp_path / "campaign")
    survey = drone_survey.inspect_survey(campaign, target_epsg=32647)
    first = survey.blocks[0]
    assert first.dom is not None
    blocks = (
        replace(first, colour_ortho=None, dom=replace(first.dom, epsg=4326)),
        *survey.blocks[1:],
    )
    survey = replace(survey, blocks=blocks)

    coverage = drone_survey.coverage_geodataframe(survey, target_epsg=32647)

    first_coverage = coverage[coverage["block_id"] == first.block_id].iloc[0]
    assert first_coverage["ortho_src"] == "point-cloud DSM footprint"
    assert "orthomosaic CRS" in first_coverage["data_gap"]

    empty = drone_survey.coverage_geodataframe(replace(survey, blocks=()), target_epsg=32647)
    assert empty.empty
    assert "geometry" in empty.columns


def test_inspect_raster_uses_horizontal_epsg_from_compound_crs(tmp_path):
    from pyproj import CRS
    from pyproj.crs import CompoundCRS

    compound = CompoundCRS(
        "WGS 84 / UTM zone 47N + Baltic 1977 height",
        [CRS.from_epsg(32647), CRS.from_epsg(5705)],
    )
    path = _raster(tmp_path / "compound.tif", x=314_000, crs=compound.to_wkt())

    metadata = drone_survey.inspect_raster(path, tmp_path)

    assert metadata.open_status == "pass"
    assert metadata.epsg == 32647


def test_phase05_source_identity_detects_metadata_change(project):
    _config, _register, work = project
    campaign = _campaign(work / "campaign")
    before = drone_survey.source_tree_identity(campaign)
    report = campaign / "5.Daily_report" / "daily-01.pdf"
    report.write_bytes(report.read_bytes() + b"changed")
    assert drone_survey.source_tree_identity(campaign) != before


def test_phase05_is_an_automated_real_execution_mode():
    binding = resolve_execution_policy(["05"], dry_run=False)
    assert binding.phase_modes[0].execution_mode is ExecutionMode.AUTOMATED


def test_phase05_target_requirements_follow_their_derived_prerequisites():
    decide = drone_survey.interpretation_decisions

    absent = decide({})
    assert absent == {
        "terrain": Decision.FAIL,
        "field": Decision.NA,
        "sample": Decision.NA,
    }

    unresolved_targets = decide(
        {
            "structure_interpretation_line": 8,
            "outcrop_interpretation_polygon": 12,
            "field_observation_point": 0,
            "sample_planning_point": 0,
        }
    )
    assert unresolved_targets == {
        "terrain": Decision.PASS,
        "field": Decision.FAIL,
        "sample": Decision.FAIL,
    }

    populated = decide(
        {
            "structure_interpretation_line": 8,
            "outcrop_interpretation_polygon": 12,
            "field_observation_point": 2,
            "sample_planning_point": 3,
        }
    )
    assert set(populated.values()) == {Decision.PASS}


def test_phase05_lineament_scale_is_drone_resolution_not_regional_dem_scale():
    params = Phase05DroneLidar._drone_lineament_params(0.5)

    assert params.edge_tolerance_px == 1
    assert params.min_length_m == pytest.approx(50.0)
    assert params.simplify_tolerance_m == pytest.approx(1.5)


def test_drone_hillshades_are_four_independent_looks():
    """Corroboration counts illumination axes, not files.

    Azimuths 180 degrees apart light the same slope break from opposite sides, so the previous
    045/135/225/315 set bought only two independent looks for four rasters — the weakest
    corroboration the consensus rule can be given, at full cost.
    """

    from pathlib import Path as _Path

    from mining_pipeline.core.lineaments import illumination_family
    from mining_pipeline.core.terrain.drone_survey import TERRAIN_AZIMUTHS

    families = {
        illumination_family(_Path(f"x_Hillshade_{int(azimuth):03d}deg.tif"))
        for azimuth in TERRAIN_AZIMUTHS
    }
    assert len(families) == len(TERRAIN_AZIMUTHS)
    # The conventional north-west illumination stays the default view.
    assert 315.0 in TERRAIN_AZIMUTHS


def _terrain_raster(path, values):
    import rasterio
    from rasterio.transform import from_origin

    profile = {
        "driver": "GTiff",
        "height": values.shape[0],
        "width": values.shape[1],
        "count": 1,
        "dtype": "float32",
        "crs": "EPSG:32649",
        "transform": from_origin(670000, 5447000, 1.0, 1.0),
        "nodata": -9999.0,
    }
    with rasterio.open(path, "w", **profile) as target:
        target.write(values.astype("float32"), 1)
    return path


def test_outcrop_draft_needs_all_three_signals(tmp_path):
    """Steep, rough and uncovered together — any one alone is ordinary ground.

    A steep grass slope, a rough ploughed flat and bare soil are each common; their
    intersection is a reasonable first pass at exposed rock.
    """

    from mining_pipeline.core.terrain.drone_survey import draft_outcrop_candidates

    shape = (40, 40)
    slope = np.full(shape, 5.0)
    roughness = np.full(shape, 0.01)
    height = np.zeros(shape)
    # One patch satisfies all three.
    slope[5:20, 5:20] = 45.0
    roughness[5:20, 5:20] = 0.4
    # A steep patch that is covered by vegetation must not qualify.
    slope[25:35, 25:35] = 50.0
    roughness[25:35, 25:35] = 0.4
    height[25:35, 25:35] = 3.0

    outcrops = draft_outcrop_candidates(
        _terrain_raster(tmp_path / "slope.tif", slope),
        _terrain_raster(tmp_path / "rough.tif", roughness),
        _terrain_raster(tmp_path / "height.tif", height),
        target_epsg=32649,
    )
    assert len(outcrops) == 1
    assert outcrops.iloc[0]["area_m2"] == pytest.approx(225.0)
    assert outcrops.iloc[0]["interpretation"] == "candidate"
    assert "field work" in outcrops.iloc[0]["limitation"]


def test_outcrop_mean_slope_matches_a_whole_grid_mask(tmp_path):
    """The windowed read must agree with masking the entire grid, patch for patch.

    The mean is computed from each candidate's own bounding box rather than from a mask the size
    of the raster. That is purely a cost change and must not move a single number, so this pins
    the equivalence against the obvious-but-quadratic formulation.
    """

    import numpy as np
    import rasterio
    from rasterio.features import geometry_mask

    from mining_pipeline.core.terrain.drone_survey import draft_outcrop_candidates

    shape = (60, 60)
    slope = np.full(shape, 5.0)
    roughness = np.full(shape, 0.01)
    height = np.zeros(shape)
    # Three separate patches at different slopes, in different corners.
    for (r0, c0), value in (((4, 4), 40.0), ((4, 40), 55.0), ((40, 20), 70.0)):
        slope[r0 : r0 + 12, c0 : c0 + 12] = value
        roughness[r0 : r0 + 12, c0 : c0 + 12] = 0.4
    # Give one patch internal variation so a mean is not trivially its only value.
    slope[4:10, 4:10] = 33.0

    slope_path = _terrain_raster(tmp_path / "slope.tif", slope)
    outcrops = draft_outcrop_candidates(
        slope_path,
        _terrain_raster(tmp_path / "rough.tif", roughness),
        _terrain_raster(tmp_path / "height.tif", height),
        target_epsg=32649,
    )
    assert len(outcrops) == 3

    with rasterio.open(slope_path) as source:
        values = source.read(1, masked=True)
        transform = source.transform
    for row in outcrops.itertuples():
        whole = geometry_mask(
            [row.geometry], out_shape=values.shape, transform=transform, invert=True
        )
        expected = np.ma.masked_array(values, mask=~whole | np.ma.getmaskarray(values)).mean()
        assert row.mean_slope_deg == pytest.approx(round(float(expected), 1))


def test_outcrop_draft_returns_nothing_rather_than_something(tmp_path):
    """Terrain with no exposed rock must yield an empty layer.

    The thresholds are absolute for this reason. A percentile rule would flag a fixed share of
    every survey whether or not any rock is exposed, which manufactures a result.
    """

    from mining_pipeline.core.terrain.drone_survey import draft_outcrop_candidates

    shape = (30, 30)
    outcrops = draft_outcrop_candidates(
        _terrain_raster(tmp_path / "slope.tif", np.full(shape, 3.0)),
        _terrain_raster(tmp_path / "rough.tif", np.full(shape, 0.01)),
        _terrain_raster(tmp_path / "height.tif", np.zeros(shape)),
        target_epsg=32649,
    )
    assert outcrops.empty


def test_phase05_declares_every_publishable_file_it_writes(project, monkeypatch):
    """Whatever the phase leaves in its directory must also be in ``result.outputs``.

    A real Sant run failed sealing with eighteen unrecorded block terrain rasters: the gridding
    step wrote them and never declared them. The end-to-end test above missed it because its
    synthetic clouds are unreadable, so the gridding branch never ran. Comparing the declared set
    against the written set catches the whole class rather than that one step, and needs no
    fixture to keep in sync with whatever the phase produces next.
    """

    from mining_pipeline.core.datasets.run_artifacts import is_publishable_relative

    config, register, work = project
    campaign = _campaign(work / "campaign")
    monkeypatch.setenv("MINING_PIPELINE_PHASE05_SOURCE_ROOT", str(campaign))
    monkeypatch.setenv("MINING_PIPELINE_PDAL_BIN", "")
    _phase04_output(config)
    phase = Phase05DroneLidar()
    ctx = RunContext(config=config, register=register, run_id="phase05-inventory")

    phase.prepare(ctx)
    result = phase.run(ctx)

    root = ctx.phase_dir(phase.id).resolve()
    declared = {
        path.resolve().relative_to(root).as_posix()
        for path in result.outputs
        if path.resolve().is_relative_to(root)
    }
    written = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() and is_publishable_relative(path.relative_to(root))
    }
    assert not (written - declared), f"written but never declared: {sorted(written - declared)}"


def test_survey_reads_the_derived_dtm_and_prefers_it_over_a_delivered_dem(tmp_path):
    """A block whose terrain was regridded still describes itself.

    The regridding writes ``dtm.tif`` beside the cloud, while the inspector only recognised
    ``dem.tif`` — the name DJI Terra delivers and the one we deleted. Every block in both live
    campaigns therefore reported no terrain at all: harmless mid-run, because regridding replaces
    it, but it left the campaign directory unable to describe itself to anything reading it after
    the run.
    """

    export = tmp_path / "2. Processed" / "01_DJI_TERRA_ORIGINAL_EXPORT_DO_NOT_EDIT"
    for number, names in ((1, ("dtm.tif",)), (2, ("dem.tif",)), (3, ("dtm.tif", "dem.tif"))):
        block = export / f"B{number}_export"
        for offset, name in enumerate(names):
            _raster(block / name, x=314_000 + number * 10 + offset)
        _las(block / "cloud_merged.las")

    survey = drone_survey.inspect_survey(tmp_path, target_epsg=32647)
    found = {block.block_number: block.dem for block in survey.blocks}

    assert found[1] is not None, "a regridded block reports no terrain"
    assert found[1].path.name == "dtm.tif"
    assert found[2] is not None, "a delivered campaign must keep working"
    assert found[2].path.name == "dem.tif"
    # Where both exist the derived one wins: it is gridded from this block's own point cloud.
    assert found[3] is not None
    assert found[3].path.name == "dtm.tif"


def _cloud_with_scan_angle(path: Path, half_fov: int) -> Path:
    """A tiny real LAZ whose extreme scan angle names the payload that recorded it."""

    import laspy

    path.parent.mkdir(parents=True, exist_ok=True)
    header = laspy.LasHeader(version="1.2", point_format=3)
    header.scales = np.array([0.001, 0.001, 0.001])
    header.offsets = np.array([314_000.0, 5_096_000.0, 0.0])
    las = laspy.LasData(header)
    count = 200
    las.x = np.linspace(314_000, 314_010, count)
    las.y = np.linspace(5_096_000, 5_096_010, count)
    las.z = np.full(count, 1700.0)
    las.classification = np.full(count, 2, dtype="uint8")
    las.scan_angle_rank = np.linspace(-half_fov, half_fov, count).astype("int8")
    las.write(str(path))
    return path


def test_sensor_is_read_from_the_cloud_when_no_quality_report_exists(tmp_path):
    """Buduunkhad ships no reports, and it is not a single-payload campaign.

    The flight log records 191 L2 flights against 28 L3, so treating the campaign as homogeneous
    misstates the one thing that is not comparable between payloads: intensity. With no report to
    read a name from, the beam geometry in the cloud is the evidence — the L3 sweeps 80 degrees and
    the L2 about 72.
    """

    assert (
        drone_survey._sensor_from_scan_angle(_cloud_with_scan_angle(tmp_path / "l3.laz", 40))
        == "L3"
    )
    assert (
        drone_survey._sensor_from_scan_angle(_cloud_with_scan_angle(tmp_path / "l2.laz", 36))
        == "L2"
    )
    # An unfamiliar sweep is reported as unknown rather than guessed into one of two answers.
    assert (
        drone_survey._sensor_from_scan_angle(_cloud_with_scan_angle(tmp_path / "x.laz", 22))
        == "unknown"
    )
    assert drone_survey._sensor_from_scan_angle(None) == "unknown"
    assert drone_survey._sensor_from_scan_angle(tmp_path / "absent.laz") == "unknown"


def test_quality_report_outranks_the_scan_angle_heuristic(tmp_path):
    """A named report is a statement; the scan angle is an inference. The statement wins."""

    export = tmp_path / "2. Processed" / "01_DJI_TERRA_ORIGINAL_EXPORT_DO_NOT_EDIT"
    block = export / "B1_export"
    _raster(block / "dtm.tif", x=314_000)
    _cloud_with_scan_angle(block / "cloud_merged.laz", 36)  # geometry says L2
    (block / "B1_L3_report.pdf").write_bytes(b"%PDF synthetic")  # report says L3

    survey = drone_survey.inspect_survey(tmp_path, target_epsg=32647)

    assert survey.blocks[0].sensor == "L3"


def test_a_block_from_another_zone_is_refused_rather_than_adopted(tmp_path):
    r"""The licence numbers blocks once and then divides them between zones.

    Nergui Undur runs 1-9 sant, 10-24 urtiin_gol, 25-31 kheseg_uul and so on, while each zone keeps
    its own directory. Numbering that spans zones and directories that do not means the pattern
    cannot tell whose block a directory is - ``^N(\d+)$`` matches N10 as readily under sant as
    under urtiin_gol. Only the range knows.
    """

    import dataclasses

    export = tmp_path / "2. Processed" / "01_DJI_TERRA_ORIGINAL_EXPORT_DO_NOT_EDIT"
    for number in (1, 2, 10):
        block = export / f"B{number}_export"
        _raster(block / "dtm.tif", x=314_000 + number * 10)
        _las(block / "cloud_merged.las")

    spec = dataclasses.replace(drone_survey.DEFAULT_SURVEY_LAYOUT, block_range=(1, 9))
    with pytest.raises(drone_survey.Phase05DataError, match=r"outside this area's range 1-9"):
        drone_survey.inspect_survey(tmp_path, target_epsg=32647, survey=spec)

    # Without a range the same tree is accepted, which is exactly the silence the range removes.
    accepted = drone_survey.inspect_survey(tmp_path, target_epsg=32647)
    assert {b.block_number for b in accepted.blocks} == {1, 2, 10}


def test_a_range_that_covers_the_zone_accepts_it(tmp_path):
    import dataclasses

    export = tmp_path / "2. Processed" / "01_DJI_TERRA_ORIGINAL_EXPORT_DO_NOT_EDIT"
    for number in (10, 24):
        block = export / f"B{number}_export"
        _raster(block / "dtm.tif", x=314_000 + number * 10)
        _las(block / "cloud_merged.las")

    spec = dataclasses.replace(drone_survey.DEFAULT_SURVEY_LAYOUT, block_range=(10, 24))
    survey = drone_survey.inspect_survey(tmp_path, target_epsg=32647, survey=spec)

    assert {b.block_number for b in survey.blocks} == {10, 24}


def test_the_terrain_stack_is_the_same_however_many_processes_derive_it(tmp_path):
    """Splitting the window pass across processes must not change a single cell.

    Each window is computed from a halo-padded read so a cell near an edge sees the same
    neighbourhood it would in a whole-array derivation. A worker that read its window without
    that padding, or wrote it at the wrong offset, would still produce fourteen plausible
    rasters - the seams are the only place it would show, and only against a serial run.
    """

    rng = np.random.default_rng(1)
    size = 1536  # three 512-blocks square: nine windows, so the pool is really used
    relief = np.add.outer(
        np.sin(np.linspace(0, 8, size)) * 40.0, np.cos(np.linspace(0, 6, size)) * 25.0
    )
    elevation = (1200.0 + relief + rng.normal(0, 0.4, (size, size))).astype("float32")
    source = tmp_path / "dem.tif"
    with rasterio.open(
        source,
        "w",
        driver="GTiff",
        height=size,
        width=size,
        count=1,
        dtype="float32",
        crs="EPSG:32649",
        transform=from_origin(670_000, 5_447_000, 0.5, 0.5),
        tiled=True,
        blockxsize=512,
        blockysize=512,
    ) as writer:
        writer.write(elevation, 1)

    keys = drone_survey.terrain_stack_keys()
    written = {
        label: drone_survey.write_terrain_stack(
            source, {key: tmp_path / label / f"{key}.tif" for key in keys}, workers=workers
        )
        for label, workers in (("serial", 1), ("parallel", None))
    }

    assert len(written["serial"]) == len(keys) == len(written["parallel"])
    for serial_path, parallel_path in zip(written["serial"], written["parallel"], strict=True):
        with rasterio.open(serial_path) as one, rasterio.open(parallel_path) as many:
            assert one.profile["dtype"] == many.profile["dtype"]
            assert np.array_equal(one.read(1), many.read(1)), serial_path.name
