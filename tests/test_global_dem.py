import json
import shutil

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.scientific_contract import ScientificPrerequisiteError
from mining_pipeline.core.methodology import load_terrain_profiles
from mining_pipeline.core.spatial.raster_writers import read_elevation
from mining_pipeline.core.spatial.sidecars import find_sidecars
from mining_pipeline.core.terrain import global_dem, stack
from tests.helpers.rasters import write_raster


def test_a_terrain_names_the_vertical_datum_its_source_declares(tmp_path):
    source, _output, _profile, metadata = _source(tmp_path, "GEDTM30")
    assert global_dem.declared_vertical_datum(source) == "EGM2008"
    # A declaration written as the EPSG code reads as the datum's name.
    sidecar = global_dem.source_metadata_path(source)
    sidecar.write_text(json.dumps({**metadata, "vertical_datum": "EGM2008/EPSG:3855"}), "utf8")
    assert global_dem.declared_vertical_datum(source) == "EGM2008"
    # A raster without a declaration names none.
    sidecar.unlink()
    assert global_dem.declared_vertical_datum(source) is None


def _source(tmp_path, product="COPERNICUS_GLO30"):
    profile = next(p for p in load_terrain_profiles().dem_profiles if p.product_id == product)
    source = tmp_path / f"{product}.tif"
    values = np.ma.array(np.arange(81, dtype="float32").reshape(9, 9) + 1000, mask=False)
    values[0, 0] = np.ma.masked
    write_raster(
        source,
        values.filled(-9999),
        crs="EPSG:32649",
        transform=from_origin(600000, 5100000, 30, 30),
        nodata=-9999,
        units="m",
    )
    metadata = {
        "product_id": product,
        "product_version": "analytical1",
        "surface_type": profile.surface_type,
        "vertical_datum": profile.vertical_datum,
        "native_resolution_m": 30.0,
        "elevation_unit": "m",
        "source_record_locator": "band1;row,column=zero-based original pixel indices",
        "access_use_terms": "analytical fixture",
    }
    global_dem.source_metadata_path(source).write_text(json.dumps(metadata), encoding="utf8")
    output = tmp_path / f"derived_{product}.tif"
    shutil.copyfile(source, output)
    return source, output, profile, metadata


@pytest.mark.parametrize("product", list(global_dem.PRODUCTS))
def test_products_preserve_physical_values_masks_surface_types_datums_and_sources(
    tmp_path, product
):
    source, output, profile, _ = _source(tmp_path, product)
    original_hash = sha256_file(source)
    contract = global_dem.bind_terrain_product(source, output, profile=profile)
    assert sha256_file(source) == original_hash
    assert global_dem.read_terrain_contract(output) == contract
    assert contract.spatial.processing_vertical_datum == profile.vertical_datum
    assert contract.provenance.parameters["terrain_product"]["surface_type"] == profile.surface_type
    assert contract.spatial.native_resolution == (30.0, 30.0)
    assert contract.evidence_kind == ("model_prediction" if product == "GEDTM30" else "derived")
    with rasterio.open(output) as raster:
        values = read_elevation(raster)
        assert values[4, 4] == 1040
        assert values.mask[0, 0]


@pytest.mark.parametrize(
    "mutation", ["datum", "calibration", "unit", "source_identity", "use_pending"]
)
def test_source_conflicts_never_enter_canonical_terrain(tmp_path, mutation):
    source, output, profile, metadata = _source(tmp_path)
    if mutation == "datum":
        metadata["vertical_datum"] = "EGM96"
    elif mutation == "unit":
        metadata["elevation_unit"] = "ft"
    elif mutation == "source_identity":
        metadata["product_id"] = "ALOS_AW3D30"
    elif mutation == "calibration":
        metadata.update(
            calibration_status="conflict", calibration_basis="file scale0.1 versus provider scale1"
        )
    else:
        metadata["access_use_status"] = "pending"
    global_dem.source_metadata_path(source).write_text(json.dumps(metadata), encoding="utf8")
    with pytest.raises(ScientificPrerequisiteError):
        global_dem.bind_terrain_product(source, output, profile=profile)
    assert not global_dem.contract_path(output).exists()


@pytest.mark.parametrize("identity", ["filename", "metadata", "source_ancestry"])
def test_shared_elevation_reader_rejects_retired_palsar_without_deleting_sources(
    tmp_path, identity
):
    path = tmp_path / ("PALSAR_dem.tif" if identity == "filename" else "renamed.tif")
    tags = (
        {"product_id": "ALOS_PALSAR"}
        if identity == "metadata"
        else {"source_raster_contract": json.dumps({"path": "immutable/ALOS_PALSAR_dem.tif"})}
        if identity == "source_ancestry"
        else {}
    )
    write_raster(
        path,
        np.ones((3, 3), dtype="float32"),
        crs="EPSG:32649",
        transform=from_origin(0, 90, 30, 30),
        tags=tags,
    )
    original = sha256_file(path)
    with rasterio.open(path) as raster, pytest.raises(ScientificPrerequisiteError, match="retired"):
        read_elevation(raster)
    assert sha256_file(path) == original


def test_derivatives_bind_parent_quantity_and_identity(tmp_path):
    source, output, profile, _ = _source(tmp_path)
    global_dem.bind_terrain_product(source, output, profile=profile)
    slope = tmp_path / "arbitrary_name.tif"
    stack.write_terrain_stack(output, {"slope": slope}, workers=1)
    contract = global_dem.bind_terrain_derivative(
        output, slope, quantity="slope_angle", method="Horn complete-neighbourhood gradient"
    )
    assert contract.quantities[0].unit == "degree"
    assert contract.provenance.parameters["parent_elevation_sha256"] == sha256_file(output)
    assert global_dem.read_terrain_contract(slope) == contract


@pytest.mark.parametrize(
    ("key", "quantity"),
    [("tpi", "topographic_position_index"), ("hillshade_315", "hillshade_intensity")],
)
def test_a_checked_terrain_derivative_never_provides_a_height(tmp_path, key, quantity):
    """DEM-01: a derivative whose contract and payload hash are valid is still not elevation, so
    no height reader takes it, whatever its unit."""

    from mining_pipeline.core.terrain.terrain_sampling import RasterTerrain, terrain_cells

    source, output, profile, _ = _source(tmp_path)
    global_dem.bind_terrain_product(source, output, profile=profile)
    derived = tmp_path / f"{key}.tif"
    stack.write_terrain_stack(output, {key: derived}, workers=1)
    contract = global_dem.bind_terrain_derivative(
        output, derived, quantity=quantity, method="fixture"
    )
    assert global_dem.read_terrain_contract(derived) == contract

    with rasterio.open(output) as raster:
        assert read_elevation(raster)[4, 4] == 1040
    assert RasterTerrain(output, epsg=32649, fallback=0.0)(600135.0, 5099865.0) == 1040
    with (
        rasterio.open(derived) as raster,
        pytest.raises(ScientificPrerequisiteError, match=quantity),
    ):
        read_elevation(raster)
    with pytest.raises(ScientificPrerequisiteError, match=quantity):
        RasterTerrain(derived, epsg=32649, fallback=0.0)
    with pytest.raises(ScientificPrerequisiteError, match=quantity):
        terrain_cells(derived, (600030, 5099760, 600240, 5099970), 32649)


def test_a_malformed_terrain_contract_provides_no_height(tmp_path):
    source, output, profile, _ = _source(tmp_path)
    global_dem.bind_terrain_product(source, output, profile=profile)
    global_dem.contract_path(output).write_text("{not a contract", encoding="utf8")
    with rasterio.open(output) as raster, pytest.raises(ValueError):
        read_elevation(raster)


def test_a_legacy_raster_without_a_contract_reads_its_declared_unit(tmp_path):
    feet = tmp_path / "contractor_dem.tif"
    write_raster(
        feet,
        np.full((3, 3), 1000.0, dtype="float32"),
        crs="EPSG:32649",
        transform=from_origin(0, 90, 30, 30),
        units="ft",
    )
    with rasterio.open(feet) as raster:
        assert read_elevation(raster)[1, 1] == pytest.approx(304.8)


def test_terrain_declarations_travel_with_source_and_canonical_rasters(tmp_path):
    source, output, profile, _ = _source(tmp_path)
    global_dem.bind_terrain_product(source, output, profile=profile)
    assert global_dem.source_metadata_path(source) in find_sidecars(source)
    assert global_dem.contract_path(output) in find_sidecars(output)


def test_known_geoid_alias_and_stored_tenths_of_metres_are_decoded_once(tmp_path):
    source, output, profile, _ = _source(tmp_path, "GEDTM30")
    with rasterio.open(source, "r+") as raster:
        raster.scales = (0.1,)
        raster.update_tags(VERTICAL_DATUM="EGM2008/EPSG:3855")
    shutil.copyfile(source, output)
    contract = global_dem.bind_terrain_product(source, output, profile=profile)
    assert contract.quantities[0].calibration_scale == 0.1
    assert not contract.quantities[0].calibration_applied
    with rasterio.open(output) as raster:
        assert read_elevation(raster)[4, 4] == pytest.approx(104.0)
    assert contract.spatial.processing_vertical_datum == "EGM2008"


@pytest.mark.parametrize("field", ["unit", "datum", "calibration", "grid"])
def test_terrain_reader_rechecks_scientific_declaration_against_payload(tmp_path, field):
    source, output, profile, _ = _source(tmp_path)
    global_dem.bind_terrain_product(source, output, profile=profile)
    sidecar = global_dem.contract_path(output)
    document = json.loads(sidecar.read_text(encoding="utf8"))
    if field == "unit":
        document["quantities"][0]["unit"] = "ft"
    elif field == "datum":
        document["spatial"]["processing_vertical_datum"] = "EGM96"
    elif field == "calibration":
        document["quantities"][0]["calibration_scale"] = 0.1
    else:
        parameters = json.loads(document["provenance"]["parameters_json"])
        parameters["terrain_product"]["processing_grid"]["shape"] = [1, 1]
        document["provenance"]["parameters_json"] = json.dumps(parameters)
    sidecar.write_text(json.dumps(document), encoding="utf8")
    with pytest.raises(ScientificPrerequisiteError):
        global_dem.read_terrain_contract(output)


def test_terrain_bundle_cannot_escape_or_accept_modified_related_assets(tmp_path):
    source, _, _, metadata = _source(tmp_path)
    metadata["related_assets"] = [{"path": "../outside.bin", "role": "quality", "sha256": "a" * 64}]
    global_dem.source_metadata_path(source).write_text(json.dumps(metadata), encoding="utf8")
    with pytest.raises(ValueError, match="root|sibling"):
        global_dem.source_files(source)
