import json
import shutil

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.scientific_contract import ScientificPrerequisiteError
from mining_pipeline.core.methodology import load_phase02_processing_contract
from mining_pipeline.core.spatial.raster_writers import read_elevation
from mining_pipeline.core.spatial.sidecars import copy_bundle, find_sidecars, parent_filename
from mining_pipeline.core.terrain import dem, global_dem
from tests.helpers.rasters import write_raster


def _source(tmp_path, product="COPERNICUS_GLO30"):
    profile = next(
        p for p in load_phase02_processing_contract().dem_profiles if p.product_id == product
    )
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


def test_derivatives_bind_parent_and_selectors_use_quantity_and_identity(tmp_path):
    source, output, profile, _ = _source(tmp_path)
    global_dem.bind_terrain_product(source, output, profile=profile)
    slope = tmp_path / "arbitrary_name.tif"
    dem.derive_terrain(output, {"slope": slope})
    contract = global_dem.bind_terrain_derivative(
        output, slope, quantity="slope_angle", method="Horn complete-neighbourhood gradient"
    )
    assert contract.quantities[0].unit == "degree"
    assert contract.provenance.parameters["parent_elevation_sha256"] == sha256_file(output)
    assert global_dem.select_terrain([slope, output]) == output
    assert global_dem.read_terrain_contract(slope) == contract
    output.write_bytes(output.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="payload changed"):
        global_dem.select_terrain([output])


def test_terrain_declarations_travel_with_source_and_canonical_rasters(tmp_path):
    source, output, profile, _ = _source(tmp_path)
    global_dem.bind_terrain_product(source, output, profile=profile)
    assert global_dem.source_metadata_path(source) in find_sidecars(source)
    assert global_dem.contract_path(output) in find_sidecars(output)
    assert parent_filename(global_dem.source_metadata_path(source)) == source.name
    bundle = copy_bundle(source, tmp_path / "snapshot")
    assert any(path.name.endswith("terrain-source.json") for path in bundle.sidecars)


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


def test_phase00_transports_declared_terrain_dependencies_even_when_processing_is_blocked(project):
    from mining_pipeline.config import InputRecord
    from mining_pipeline.phases.base import RunContext
    from mining_pipeline.phases.phase00_archive import Phase00Archive

    config, _, _ = project
    directory = config.raw_root / "terrain"
    directory.mkdir(parents=True)
    source, output, profile, metadata = _source(directory)
    output.unlink()
    ancillary = directory / "provider_mask.bin"
    ancillary.write_bytes(b"immutable provider validity flag bytes")
    metadata.update(
        calibration_status="conflict",
        related_assets=[
            {"path": ancillary.name, "role": "quality", "sha256": sha256_file(ancillary)}
        ],
    )
    global_dem.source_metadata_path(source).write_text(json.dumps(metadata), encoding="utf8")
    record = InputRecord(
        no=92,
        evidence_group="terrain",
        filename=source.name,
        relative_path=source.relative_to(config.raw_root).as_posix(),
        file_type="raster",
        primary_phase="02",
        processing_role="dem-elevation",
        processing_profile_id=profile.profile_id,
    )
    context = RunContext(config=config, register=[record], run_id="terrain-archive-fixture")
    Phase00Archive().run(context)
    archived = context.phase00_input_path(record)
    assert sha256_file(archived) == sha256_file(source)
    assert (archived.parent / ancillary.name).read_bytes() == ancillary.read_bytes()
    assert (
        global_dem.source_metadata_path(archived).read_bytes()
        == global_dem.source_metadata_path(source).read_bytes()
    )
    with (
        rasterio.open(archived) as raster,
        pytest.raises(ScientificPrerequisiteError, match="calibration conflict"),
    ):
        global_dem.validate_terrain_source(raster)


def test_terrain_bundle_cannot_escape_or_accept_modified_related_assets(tmp_path):
    source, _, _, metadata = _source(tmp_path)
    metadata["related_assets"] = [{"path": "../outside.bin", "role": "quality", "sha256": "a" * 64}]
    global_dem.source_metadata_path(source).write_text(json.dumps(metadata), encoding="utf8")
    with pytest.raises(ValueError, match="root|sibling"):
        global_dem.source_files(source)
