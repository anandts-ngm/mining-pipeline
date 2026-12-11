"""Terrain processing preserves independent source meaning and physical calibration."""

import json
import math
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import rasterio
from rasterio.transform import from_origin
from rasterio.windows import Window
from shapely.geometry import LineString

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.scientific_contract import ScientificPrerequisiteError
from mining_pipeline.core.spatial.raster_writers import read_elevation
from mining_pipeline.core.terrain import dem, global_dem, processing
from tests.helpers.rasters import write_raster


def _source(tmp_path, identifier, product, *, offset=0.0, scale=1.0, resolution=30.0):
    rows, columns = np.mgrid[:20, :20]
    elevation = 900.0 + 0.1 * columns * resolution + 0.2 * rows * resolution + offset
    path = tmp_path / f"{identifier}.tif"
    mask = np.full(elevation.shape, 255, dtype="uint8")
    mask[8, 9] = 0
    write_raster(
        path,
        (elevation / scale).astype("float32"),
        crs="EPSG:32649",
        transform=from_origin(600000, 5100000, resolution, resolution),
        scales=[scale],
        offsets=[0.0],
        units="m",
        mask=mask,
    )
    surface, datum = global_dem.PRODUCTS[product]
    return {
        "id": identifier,
        "path": str(path),
        "product_id": product,
        "declaration": {
            "product_id": product,
            "product_version": "test-v1",
            "source_record_locator": "original band 1, zero-based row and column",
            "surface_type": surface,
            "vertical_datum": datum,
            "elevation_unit": "m",
            "native_resolution_m": resolution,
        },
    }


def _spec(*sources, **options):
    return {"target_crs": "EPSG:32649", "sources": list(sources), "workers": 1, **options}


def _product(result, name):
    return Path(next(item["path"] for item in result["products"] if item["name"] == name))


def test_global_products_use_physical_metres_and_separate_surface_roles(tmp_path):
    glo = _source(tmp_path, "regional", "COPERNICUS_GLO30")
    ged = _source(tmp_path, "ground", "GEDTM30", offset=-3, scale=0.1)
    aw = _source(tmp_path, "independent", "ALOS_AW3D30", offset=8)
    inputs = {item["path"]: sha256_file(Path(item["path"])) for item in (glo, ged, aw)}
    result = processing.process(_spec(glo, ged, aw, profile="all"), tmp_path / "out", base=tmp_path)

    assert [source["role"] for source in result["sources"]] == [
        "regional_dsm",
        "modelled_ground_geomorphology",
        "independent_comparison",
    ]
    with rasterio.open(_product(result, "ground:elevation")) as dataset:
        physical = read_elevation(dataset)
        assert physical[3, 3] == pytest.approx(924.0)
        assert physical.mask[8, 9]
        assert dataset.scales == (0.1,)
    with rasterio.open(_product(result, "ground:slope")) as dataset:
        assert dataset.read(1, masked=True)[3, 3] == pytest.approx(
            math.degrees(math.atan(math.hypot(0.1, 0.2))), abs=1e-4
        )
    comparison = result["comparisons"][0]
    assert comparison["status"] == "completed"
    assert comparison["mean_difference_m"] == pytest.approx(-3, abs=1e-5)
    assert comparison["rms_difference_m"] == pytest.approx(3, abs=1e-5)
    assert all(item["status"] == "blocked" for item in result["comparisons"][1:])
    assert not list((tmp_path / "out").glob("independent_minus_*.tif"))
    for path, before in inputs.items():
        assert sha256_file(Path(path)) == before
    assert all(product["evidence_role"] == "terrain_support" for product in result["products"])
    for product in result["products"]:
        assert Path(product["contract"]).is_file()


def test_comparison_applies_only_the_verified_hashed_datum_offset(tmp_path):
    glo = _source(tmp_path, "regional", "COPERNICUS_GLO30")
    aw = _source(tmp_path, "independent", "ALOS_AW3D30", offset=8)
    record = {
        "status": "verified",
        "source_datum": "EGM96",
        "target_datum": "EGM2008",
        "offset_m": -8.0,
        "uncertainty_m": 0.2,
        "crs": "EPSG:32649",
        "bounds": [600000, 5099400, 600600, 5100000],
    }
    verification = tmp_path / "vertical-offset.json"
    verification.write_text(json.dumps(record), encoding="utf8")
    correction = {
        key: value for key, value in record.items() if key not in {"status", "crs", "bounds"}
    }
    correction.update(
        basis="Independent control establishes this local constant offset",
        verification_path=str(verification),
        verification_sha256=sha256_file(verification),
    )
    spec = _spec(
        glo,
        aw,
        comparisons=[
            {"reference": "regional", "candidate": "independent", "vertical_offset": correction}
        ],
    )
    assert verification in processing.source_paths(spec, base=tmp_path)
    result = processing.process(spec, tmp_path / "out", base=tmp_path)
    assert result["comparisons"][0]["mean_difference_m"] == pytest.approx(0.0, abs=1e-5)
    assert result["sources"][1]["vertical_datum"] == "EGM96"
    verification.write_text("changed", encoding="utf8")
    with pytest.raises(ValueError, match="verification changed"):
        processing.source_paths(spec, base=tmp_path)


@pytest.mark.parametrize(
    "dx,dy,azimuth", [(1.0, 0.0, 270.0), (-1.0, 0.0, 90.0), (0.0, 1.0, 0.0), (0.0, -1.0, 180.0)]
)
def test_planar_illumination_and_aspect_use_compass_directions(dx, dy, azimuth):
    rows, columns = np.mgrid[:8, :8]
    values = 1000 + dx * columns + dy * rows
    assert dem.illumination_cosine(values, 1, 1, azimuth=azimuth, altitude=45)[
        3, 3
    ] == pytest.approx(1.0)
    assert dem.aspect_degrees(values, 1, 1)[3, 3] == pytest.approx(azimuth)
    assert dem.hillshade(values, 1, 1, azimuth=azimuth, altitude=45)[3, 3] >= 254
    profile, plan = dem.curvature(values, 1, 1)
    assert profile[3, 3] == pytest.approx(0.0)
    assert plan[3, 3] == pytest.approx(0.0)


def test_wrong_product_or_angular_processing_grid_is_refused(tmp_path):
    source = _source(tmp_path, "terrain", "COPERNICUS_GLO30")
    with pytest.raises(ScientificPrerequisiteError, match="projected metric"):
        processing.process(_spec(source, target_crs="EPSG:4326"), tmp_path / "out", base=tmp_path)
    source["declaration"]["surface_type"] = "estimated_DTM"
    with pytest.raises(ScientificPrerequisiteError, match="matching source declaration"):
        processing.process(_spec(source), tmp_path / "other", base=tmp_path)


def test_declared_provider_calibration_cannot_disagree_with_stored_scaling(tmp_path):
    source = _source(tmp_path, "ground", "GEDTM30", scale=0.1)
    source["declaration"].update(calibration_scale=1.0, calibration_offset=0.0)
    with pytest.raises(ScientificPrerequisiteError, match="calibration conflicts"):
        processing.process(_spec(source), tmp_path / "out", base=tmp_path)


def test_terrain_specification_declares_no_hydrology(tmp_path):
    from pydantic import ValidationError

    source = _source(tmp_path, "ground", "GEDTM30")
    with pytest.raises(ValidationError, match="hydrology"):
        processing.process(
            _spec(source, hydrology={"source": "ground"}), tmp_path / "out", base=tmp_path
        )


def test_declared_polygon_masks_terrain_and_is_bound_as_a_processing_source(tmp_path):
    import geopandas as gpd
    from shapely.geometry import Polygon

    source = _source(tmp_path, "regional", "COPERNICUS_GLO30")
    boundary = tmp_path / "licence.gpkg"
    frame = gpd.GeoDataFrame(
        {"geometry": [Polygon([(600000, 5100000), (600600, 5100000), (600000, 5099400)])]}
    ).set_crs("EPSG:32649")
    assert frame is not None
    frame.to_file(boundary, driver="GPKG")
    spec = _spec(source, boundary=str(boundary), bounds=[600000, 5099400, 600600, 5100000])
    result = processing.process(spec, tmp_path / "out", base=tmp_path)
    path = _product(result, "regional:elevation")
    with rasterio.open(path) as dataset:
        valid = dataset.dataset_mask() > 0
        assert valid[2, 2] and not valid[18, 18]
    contract = global_dem.read_terrain_contract(path)
    assert contract is not None
    assert any(
        asset.sha256 == sha256_file(boundary) for asset in contract.provenance.source_components
    )
    assert boundary in processing.source_paths(spec, base=tmp_path)


def test_registered_terrain_operation_processes_and_seals_real_small_rasters(project):
    from mining_pipeline.engine.storage.run_manifest import load_run_manifest
    from mining_pipeline.engine.storage.run_storage import RunLayout
    from mining_pipeline.pipeline import run_pipeline

    config, register, work = project
    source = _source(work, "regional", "COPERNICUS_GLO30")
    native = work / "terrain-native.json"
    native.write_text(json.dumps(_spec(source)), encoding="utf8")
    invocation = work / "terrain-operation.json"
    invocation.write_text(json.dumps({"source_spec": str(native)}), encoding="utf8")

    result = run_pipeline(config, register, workflow="terrain.process", spec=invocation)

    assert not result.error
    assert result.phases[0].sealed_files
    stored = load_run_manifest(RunLayout(config.runs_root, result.run_id))
    assert stored.workflow is not None
    assert stored.workflow["id"] == "terrain.process"
    assert any(
        item.path.endswith("Terrain_Processing.json") for item in stored.phases[0].sealed_files
    )


def test_default_terrain_essentials_derive_only_selected_ground_support(tmp_path, monkeypatch):
    glo = _source(tmp_path, "regional", "COPERNICUS_GLO30")
    ged = _source(tmp_path, "ground", "GEDTM30", scale=0.1)

    def unrequested(*args, **kwargs):
        raise AssertionError("an unrequested derivative was calculated")

    for name in (
        "aspect_degrees",
        "curvature",
        "local_relief",
        "terrain_ruggedness_index",
        "roughness",
    ):
        monkeypatch.setattr(dem, name, unrequested)
    result = processing.process(_spec(glo, ged), tmp_path / "out", base=tmp_path)
    assert result["default_derivative_source"] == "ground"
    assert {item["name"] for item in result["products"]} == {
        "regional:elevation",
        "ground:elevation",
        "ground:slope",
        "ground:hillshade_315",
    }
    assert result["comparisons"] == [] and "hydrology" not in result
    assert not list((tmp_path / "out").rglob("aspect.tif"))


def test_explicit_derivative_overrides_are_preserved_for_each_source(tmp_path):
    glo = _source(tmp_path, "regional", "COPERNICUS_GLO30")
    ged = _source(tmp_path, "ground", "GEDTM30", scale=0.1)
    glo["derivatives"] = []
    result = processing.process(
        _spec(glo, ged, derivatives=["aspect"]), tmp_path / "out", base=tmp_path
    )
    assert {item["name"] for item in result["products"]} == {
        "regional:elevation",
        "ground:elevation",
        "ground:aspect",
    }
    with rasterio.open(_product(result, "ground:aspect")) as raster:
        assert raster.read(1, masked=True)[3, 3] == pytest.approx(
            math.degrees(math.atan2(-0.1, 0.2)) % 360, abs=1e-3
        )


def test_hillshade_directions_and_local_relief_radii_are_requested_by_name(tmp_path):
    ged = _source(tmp_path, "ground", "GEDTM30", scale=0.1)
    result = processing.process(
        _spec(ged, derivatives=["hillshade_000", "hillshade_045", "lrm_60m"]),
        tmp_path / "out",
        base=tmp_path,
    )

    assert {item["name"] for item in result["products"]} == {
        "ground:elevation",
        "ground:hillshade_000",
        "ground:hillshade_045",
        "ground:lrm_60m",
    }
    with rasterio.open(_product(result, "ground:elevation")) as dataset:
        elevation = read_elevation(dataset).filled(np.nan)
    for azimuth in (0, 45):
        with rasterio.open(_product(result, f"ground:hillshade_{azimuth:03d}")) as dataset:
            expected = dem.hillshade(elevation, 30.0, 30.0, azimuth=azimuth)
            assert dataset.read(1, masked=True)[4, 4] == pytest.approx(expected[4, 4], abs=1)
    relief = _product(result, "ground:lrm_60m")
    with rasterio.open(relief) as dataset:
        # A plane equals its own neighbourhood mean wherever the whole window is observed.
        assert dataset.read(1, masked=True)[4, 4] == pytest.approx(0.0, abs=1e-3)
    contract = global_dem.read_terrain_contract(relief)
    assert contract is not None
    assert contract.quantities[0].name == "local_relief"


def _inner_boundary(tmp_path):
    import geopandas as gpd
    from shapely.geometry import box

    path = tmp_path / "licence.gpkg"
    frame = gpd.GeoDataFrame({"geometry": [box(600150, 5099550, 600450, 5099850)]})
    frame = frame.set_crs("EPSG:32649")
    assert frame is not None
    frame.to_file(path, driver="GPKG")
    return path


def test_derivatives_near_a_boundary_read_the_terrain_beyond_it(tmp_path):
    rows, columns = np.mgrid[:20, :20]
    source = _source(tmp_path, "ground", "GEDTM30")
    with rasterio.open(source["path"], "r+") as dataset:
        bumpy = 900 + 3 * np.sin(columns / 2.0) * np.cos(rows / 3.0) + 0.1 * columns * 30
        dataset.write(bumpy.astype("float32"), 1)
    keys = ["slope", "lrm_90m"]
    whole = processing.process(_spec(source, derivatives=keys), tmp_path / "whole", base=tmp_path)
    cut = processing.process(
        _spec(source, derivatives=keys, boundary=str(_inner_boundary(tmp_path))),
        tmp_path / "cut",
        base=tmp_path,
    )

    for key in keys:
        with (
            rasterio.open(_product(whole, f"ground:{key}")) as reference,
            rasterio.open(_product(cut, f"ground:{key}")) as delivered,
        ):
            values = delivered.read(1, masked=True)
            column, row = ~reference.transform * (delivered.transform.c, delivered.transform.f)
            window = Window(round(column), round(row), delivered.width, delivered.height)  # ty: ignore[too-many-positional-arguments]
            expected = reference.read(1, masked=True, window=window)
            # Edge cells keep their derivative; only windows reaching the source's own masked
            # cell lose it, exactly as in the uncut run.
            assert np.array_equal(np.ma.getmaskarray(values), np.ma.getmaskarray(expected))
            assert values[-1].count() == values.shape[1]
            np.testing.assert_allclose(values.compressed(), expected.compressed(), atol=1e-4)


def test_lineament_draft_follows_a_scarp_and_needs_two_illuminations(tmp_path):
    pytest.importorskip("skimage")
    rows, columns = np.mgrid[:80, :80]
    source = _source(tmp_path, "ground", "GEDTM30")
    path = Path(source["path"])
    from rasterio.transform import from_origin as origin

    write_raster(
        path,
        (900.0 + 40.0 * (columns > rows)).astype("float32"),
        crs="EPSG:32649",
        transform=origin(600000, 5100000, 30.0, 30.0),
        units="m",
    )
    shades = ["hillshade_000", "hillshade_090"]
    drafted = processing.process(
        _spec(source, derivatives=shades, lineaments={"source": "ground", "min_length_m": 600}),
        tmp_path / "two",
        base=tmp_path,
    )

    assert drafted["lineaments"]["status"] == "completed"
    assert drafted["lineaments"]["features"] >= 1
    frame = gpd.read_file(_product(drafted, "ground:lineaments"), layer="lineament_draft")
    # The scarp runs from the top-left to the bottom-right corner of the grid.
    assert ((frame["azimuth_deg"] - 135).abs() < 15).all()
    assert (frame["validation_status"] == "Machine draft — requires geologist review").all()

    assert set(frame["review"].fillna("")) == {""}

    single = processing.process(
        _spec(source, derivatives=shades[:1], lineaments={"source": "ground"}),
        tmp_path / "one",
        base=tmp_path,
    )
    assert single["lineaments"]["status"] == "blocked"
    assert any("two hillshade" in note for note in single["limitations"])

    # A geologist's copy of the draft, the first line accepted, the rest rejected, and a line
    # of their own the draft never drew: the review is declared and bound, the draft takes it.
    marked = frame[["geometry"]].assign(Review=["Accepted"] + ["rejected"] * (len(frame) - 1))
    own = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"Review": ["accepted"]},
        geometry=[LineString([(601000, 5098000), (601500, 5098500)])],
        crs=frame.crs,
    )
    pd.concat([marked.to_crs(4326), own.to_crs(4326)]).to_file(tmp_path / "review.gpkg")
    review = {"path": "review.gpkg", "field": "review", "match_tolerance_m": 1.0, "basis": "test"}
    spec = _spec(source, derivatives=shades,
                 lineaments={"source": "ground", "min_length_m": 600, "review": review})  # fmt: skip
    assert (tmp_path / "review.gpkg").resolve() in processing.source_paths(spec, base=tmp_path)
    reviewed = processing.process(spec, tmp_path / "reviewed", base=tmp_path)
    counts = reviewed["lineaments"]["review"]
    assert (counts["accepted"], counts["rejected"]) == (1, len(frame) - 1)
    assert counts["unreviewed"] == 0 and counts["review_lines_on_no_draft_line"] == 1
    again = gpd.read_file(_product(reviewed, "ground:lineaments"), layer="lineament_draft")
    assert list(again["review"]) == ["accepted"] + ["rejected"] * (len(frame) - 1)
    assert again["validation_status"].iloc[0] == "Accepted by geologist review"


@pytest.mark.parametrize(
    "derivatives", [["unknown"], ["slope", "slope"], ["hillshade_360"], ["lrm_5m"], ["lrm_15m"]]
)
def test_invalid_derivative_requests_fail_before_output_creation(tmp_path, derivatives):
    source = _source(tmp_path, "regional", "COPERNICUS_GLO30")
    with pytest.raises(ValueError):
        processing.process(_spec(source, derivatives=derivatives), tmp_path / "out", base=tmp_path)
    assert not (tmp_path / "out").exists()


def test_the_topographic_position_radius_is_counted_in_cells():
    from mining_pipeline.core.terrain import stack

    # The stack's 5 m default is one cell on a 30 m grid and ten on a 0.5 m one.
    assert stack.tpi_cells(30.0, stack.TPI_RADIUS_M, None) == 1
    assert stack.tpi_cells(0.5, stack.TPI_RADIUS_M, None) == 10
    assert stack.tpi_cells(30.0, stack.TPI_RADIUS_M, 2) == 2
    with pytest.raises(stack.TerrainStackError, match="at least one cell"):
        stack.tpi_cells(30.0, stack.TPI_RADIUS_M, 0)
    assert processing.TerrainProcessing.model_fields["tpi_radius_cells"].default == 1


def test_the_licence_polygon_is_widened_by_its_buffer(tmp_path):
    source = _source(tmp_path, "ground", "GEDTM30")
    inner = str(_inner_boundary(tmp_path))
    valid = {}
    for buffer in (0.0, 60.0):
        result = processing.process(
            _spec(source, boundary=inner, boundary_buffer_m=buffer, derivatives=[]),
            tmp_path / f"buffer_{buffer:g}",
            base=tmp_path,
        )
        with rasterio.open(_product(result, "ground:elevation")) as dataset:
            valid[buffer] = int((dataset.dataset_mask() > 0).sum())
    # The 300 m square holds about 10 x 10 cells; 60 m around it reaches two more on every
    # side, less the rounded corners.
    assert 90 <= valid[0.0] <= 100
    assert valid[60.0] >= valid[0.0] + 60


def test_a_warped_view_of_a_terrain_reads_heights_through_the_stored_rasters_calibration(
    tmp_path,
):
    """The comparison of two terrains reads each through a warped view onto a shared grid; the
    view's values are the stored ones, and the stored raster's scale, offset and unit turn them
    into metres (``read_elevation(view, calibration=stored)``)."""

    from rasterio.vrt import WarpedVRT

    heights = np.full((10, 10), 1_234.5)
    path = write_raster(
        tmp_path / "feet.tif",
        (heights / 0.3048 * 10.0).astype("float64"),
        crs="EPSG:32649",
        transform=from_origin(600000, 5100000, 30, 30),
        scales=[0.1],
        offsets=[0.0],
        units="ft",
    )
    with (
        rasterio.open(path) as stored,
        WarpedVRT(stored, crs=stored.crs, dtype="float64", nodata=np.nan) as view,
    ):
        assert np.allclose(read_elevation(stored), heights)
        assert np.allclose(read_elevation(view, calibration=stored), heights)
