"""Geological interpretations retain measured support, screened gaps and unknown ages."""

import json
from pathlib import Path
from xml.etree import ElementTree as ET

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import Point, box

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.scientific_contract import (
    HashedAsset,
    QualityDeclaration,
    QuantityDeclaration,
    ScientificDatasetContract,
    ScientificPrerequisiteError,
    ScientificProvenance,
    SpatialDeclaration,
)
from mining_pipeline.core.geology.geology_inputs import read_observations, stratigraphic_context
from mining_pipeline.core.remote_sensing.aster_geology import (
    LITHOLOGY,
    attribute_ground_evidence,
    build_mapping,
    domain_polygons,
    relative_high,
    response_classes,
    spectral_structures,
)
from mining_pipeline.core.remote_sensing.spectral_contract import (
    SpectralBand,
    SpectralProcessing,
    SpectralStage,
    bind_spectral_processing,
)
from mining_pipeline.products.qgis_project import categorized_qml
from tests.helpers.rasters import write_raster


def frame(records):
    return gpd.GeoDataFrame(pd.DataFrame(records), geometry="geometry", crs=32646)  # ty: ignore[no-matching-overload]


def test_constant_surface_has_no_anomalies_and_invalid_is_not_background():
    high, _ = relative_high(np.ones((8, 8)), 90)
    assert not high.any()
    valid = np.ones_like(high)
    valid[2:4, 2:4] = False
    high[0, 0] = True
    other = np.zeros_like(high)
    other[0, 0] = other[0, 1] = True
    classes = response_classes([high, other, np.zeros_like(high)], valid)
    assert classes[0, 0] == 4
    assert classes[0, 1] == 2
    assert classes[7, 7] == 0
    assert np.all(classes[2:4, 2:4] == 255)
    with pytest.raises(ValueError, match="no screened"):
        relative_high(np.full((2, 2), np.nan), 90)


def test_polygon_domains_preserve_area_holes_and_ground_evidence():
    classes = np.zeros((8, 8), "uint8")
    classes[2:4, 2:4] = 255
    classes[5:, 5:] = 1
    profile = {"crs": "EPSG:32646", "transform": from_origin(500000, 5100000, 90, 90)}
    aoi = box(500000, 5099280, 500720, 5100000)
    domains = domain_polygons(classes, profile, aoi, LITHOLOGY, "TEST")
    observations = frame(
        {"observation_id": ["F1"], "rock_type": ["Gneiss"], "geometry": [Point(500045, 5099955)]}
    )
    assays = frame(
        {"sample_id": ["A1", "A2"], "geometry": [Point(500045, 5099955), Point(500225, 5099775)]}
    )
    result = attribute_ground_evidence(domains, observations, assays, frame({"geometry": []}))
    assert result.area_ha.sum() * 10000 == pytest.approx(60 * 90 * 90)
    assert result.field_observations.sum() == 1
    assert result.metal_anomaly_samples.sum() == 1  # A2 is inside the screened gap.
    assert set(result.age) == {"Unknown"}
    assert "Gneiss" in result.observed_rocks.to_list()


def test_spectral_edges_trace_a_contact_but_not_mask_boundaries():
    profile = {"crs": "EPSG:32646", "transform": from_origin(500000, 5100000, 30, 30)}
    values = np.ones((100, 100))
    values[:, 50:] = 2
    valid = np.ones(values.shape, bool)
    valid[35:45, 10:20] = False
    values[~valid] = np.nan
    result = spectral_structures([values, values * 2], profile, valid, minimum_length_m=300)
    assert len(result) > 0
    assert result.length_m.sum() > 2000
    assert result.geometry.bounds.minx.min() > 501400
    assert result.geometry.bounds.maxx.max() < 501600
    assert result.dip_deg.isna().all()
    flat = np.where(valid, 1.0, np.nan)
    assert spectral_structures([flat, flat], profile, valid).empty


def test_loose_field_database_resync_uses_latest_observation_and_keeps_id_conflicts(tmp_path):
    for name, day, rock, point in [
        ("a", "2026-09-11", "Granite", Point(500000, 5100000)),
        ("b", "2026-09-12", "Gneiss", Point(500000, 5100000)),
        ("c", "2026-09-13", "Schist", Point(500030, 5100000)),
    ]:
        frame(
            {"observation_id": ["F1"], "work_date": [day], "rock_type": [rock], "geometry": [point]}
        ).to_file(tmp_path / f"{name}.gpkg", layer="observation")
    records, audit = read_observations(
        [{"path": str(tmp_path), "glob": "*.gpkg", "layer": "observation"}],
        resolve=Path,
        fingerprint=lambda *a: None,
        epsg=32646,
        aoi=box(499000, 5099000, 501000, 5101000),
    )
    assert len(records) == 2
    assert set(records.rock_type) == {"Gneiss", "Schist"}
    assert audit["duplicates"] == 1
    assert audit["identifier_conflicts"] == ["F1"]


def test_stratigraphy_requires_a_real_source_and_does_not_invent_thickness(tmp_path):
    source = tmp_path / "source.tif"
    source.write_bytes(b"source fingerprint fixture")
    spec = {
        "sources": [{"id": "historic", "path": str(source)}],
        "units": [
            {
                "source_id": "historic",
                "age": "Devonian",
                "order_youngest_first": 1,
                "description": "Historical metamorphic unit",
            }
        ],
    }
    context = stratigraphic_context(spec, resolve=Path, fingerprint=lambda *a: None)
    text = json.dumps(context)
    assert "Devonian" in text
    assert "not measured thickness" in text
    assert "ages are not assigned to ASTER domains" in text
    spec["units"][0]["source_id"] = "unresolved"
    with pytest.raises(ValueError, match="resolvable source"):
        stratigraphic_context(spec, resolve=Path, fingerprint=lambda *a: None)


def test_categorical_geological_renderer_keeps_class_symbols():
    qml = categorized_qml(
        "class_id",
        [
            ("0", "Unknown", ("fill", {"color": "200,200,200,255"})),
            ("1", "Quartz-rich", ("fill", {"color": "250,200,100,255"})),
        ],
        geometry_type=2,
    )
    root = ET.fromstring(qml)
    renderer = root.find("renderer-v2")
    assert renderer is not None
    assert renderer.get("type") == "categorizedSymbol"
    assert [s.get("name") for s in root.findall("renderer-v2/symbols/symbol")] == ["0", "1"]


@pytest.fixture
def mapping_rasters(tmp_path):
    y, x = np.mgrid[:40, :40]
    fields = {
        "TIR_Quartz_Index": 1 + x / 40,
        "TIR_Carbonate_Index": 1 + y / 40,
        "TIR_Mafic_Index": 2 - x / 40,
        "VNIR_Ferric_Proxy": 1 + x / 40,
        "SWIR_AlOH_Proxy": 1 + y / 40,
        "SWIR_Argillic_Proxy": 1 + y / 40,
        "SWIR_MgOH_Carbonate_Proxy": 1 + x / 40,
    }
    fields.update({f"ASTER_B{band}_TOA_Reflectance": 1 + x / 40 for band in ("1", "3N", "4", "6")})
    rasters = []
    for name, values in fields.items():
        source = tmp_path / f"{name}.tif"
        values = values.astype("float32")
        values[10:13, 10:13] = -9999
        write_raster(
            source,
            values,
            crs="EPSG:32646",
            transform=from_origin(500000, 5100000, 90, 90),
            nodata=-9999,
        )
        region = (
            "TIR"
            if name.startswith("TIR")
            else "SWIR"
            if name.startswith("SWIR") or name.startswith(("ASTER_B4_", "ASTER_B6_"))
            else "VNIR"
        )
        quantity = "toa_reflectance" if name.endswith("TOA_Reflectance") else "spectral_index"
        digest = sha256_file(source)
        contract = ScientificDatasetContract(
            family="analytical_spectral_fixture",
            representation="raster",
            evidence_kind="derived",
            quantities=(QuantityDeclaration(name=quantity, unit="1"),),
            spatial=SpatialDeclaration(
                processing_crs="EPSG:32646",
                coordinate_convention="projected easting,northing",
                horizontal_unit="m",
                native_resolution=(90.0, 90.0),
                support_kind="grid",
            ),
            quality=QualityDeclaration(
                validity_fields=("raster_nodata",), support_status="recorded"
            ),
            provenance=ScientificProvenance(
                source_id=digest,
                source_components=(HashedAsset(name="analytical input", sha256=digest),),
                payloads=(HashedAsset(name=name, sha256=digest, path=source.name),),
            ),
        )
        contract = bind_spectral_processing(
            contract,
            SpectralProcessing(
                sensor="ASTER analytical fixture",
                source_product="Constructed physical test fields",
                output_quantity=quantity,
                bands=(
                    SpectralBand(
                        band_id=name,
                        region=region,
                        radiometric_quantity="at_sensor_radiance"
                        if region == "TIR"
                        else "toa_reflectance",
                        source_asset_sha256=digest,
                        source_record_locator="band:1",
                        native_resolution_m=90.0,
                    ),
                ),
                stages=(
                    SpectralStage(
                        name="calibration",
                        status="applied",
                        basis="Explicit independently constructed physical values",
                    ),
                    SpectralStage(
                        name="quality_mask",
                        status="applied",
                        basis="Explicit screened gap in fixture",
                    ),
                ),
                method="Analytical geological-mapping fixture",
            ),
        )
        rasters.append(
            {
                "path": str(source),
                "scientific_contract": contract.model_dump(mode="json"),
                "scientific_contract_sha256": contract.fingerprint(),
            }
        )
    return rasters


def test_general_mapping_runs_without_ip_or_stratigraphic_sources(tmp_path, mapping_rasters):
    products, frames, metadata = build_mapping(
        mapping_rasters,
        tmp_path / "output",
        aoi=box(500000, 5096400, 503600, 5100000),
        epsg=32646,
        spec={},
        resolve=Path,
        fingerprint=lambda *a: None,
    )
    assert [Path(item["path"]).stem for item in products] == [
        "ASTER_TIR_Index_Domains",
        "ASTER_Alteration_Groups",
        "ASTER_Spectral_Coincidence",
        "ASTER_TIR_Index_Domains_Response_State",
        "ASTER_Alteration_Groups_Response_State",
        "ASTER_Spectral_Coincidence_Response_State",
        "ASTER_Trace_Context",
        "ASTER_TIR_Filter_Support",
        "ASTER_Optical_Filter_Support",
    ]
    assert not frames["aster_tir_domains"].empty
    assert not frames["aster_spectral_coincidence"].empty
    assert frames["geological_mapping"].area_ha.sum() * 10000 == pytest.approx((1600 - 9) * 8100)
    assert set(frames["geological_mapping"].age) == {"Unknown"}
    assert metadata["stratigraphy"]["units"] == []
    with rasterio.open(products[0]["class_path"]) as ds:
        assert ds.read(1, masked=True).mask[10:13, 10:13].all()


def test_every_supplied_trace_carries_its_class(tmp_path, mapping_rasters):
    """A map whose legend names its traces in its own words declares each layer's class; a map
    that already classes its traces keeps its own."""

    from shapely.geometry import LineString

    traces = tmp_path / "traces.gpkg"
    line = LineString([(500500, 5097000), (503000, 5099000)])
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"legend_name_en": ["Quartz vein"]}, geometry=[line], crs="EPSG:32646"
    ).to_file(traces, layer="veins")
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"STD_CLASS": ["FAULT"]}, geometry=[line], crs="EPSG:32646"
    ).to_file(traces, layer="classed")

    def mapping(structures):
        return build_mapping(
            mapping_rasters,
            tmp_path / "output",
            aoi=box(500000, 5096400, 503600, 5100000),
            epsg=32646,
            spec={"structures": structures},
            resolve=Path,
            fingerprint=lambda *a: None,
        )

    _products, frames, _metadata = mapping(
        [
            {"path": str(traces), "layer": "veins", "std_class": "ORE_VEIN"},
            {"path": str(traces), "layer": "classed"},
        ]
    )
    assert list(frames["mapped_geological_trace"].STD_CLASS) == ["ORE_VEIN", "FAULT"]
    with pytest.raises(ValueError, match="'veins' carries no STD_CLASS; declare the std_class"):
        mapping([{"path": str(traces), "layer": "veins"}])
    with pytest.raises(ValueError, match="'classed' carries its own STD_CLASS"):
        mapping([{"path": str(traces), "layer": "classed", "std_class": "FAULT"}])


@pytest.mark.parametrize("mutation", ["legacy", "payload", "quantity", "screening"])
def test_geological_mapping_requires_verified_shared_spectral_inputs(
    tmp_path, mapping_rasters, mutation
):
    product = mapping_rasters[0]
    if mutation == "legacy":
        product.pop("scientific_contract")
    elif mutation == "payload":
        path = Path(product["path"])
        path.write_bytes(path.read_bytes() + b"changed")
    else:
        contract = product["scientific_contract"]
        parameters = json.loads(contract["provenance"]["parameters_json"])
        processing = parameters["spectral_processing"]
        if mutation == "quantity":
            processing["bands"][0]["radiometric_quantity"] = "surface_emissivity"
        else:
            next(stage for stage in processing["stages"] if stage["name"] == "quality_mask")[
                "status"
            ] = "not_applied"
        contract["provenance"]["parameters_json"] = json.dumps(parameters)
        product["scientific_contract_sha256"] = ScientificDatasetContract.model_validate_json(
            json.dumps(contract)
        ).fingerprint()
    with pytest.raises(
        (ValueError, ScientificPrerequisiteError), match="canonical|spectral|quality"
    ):
        build_mapping(
            mapping_rasters,
            tmp_path / "out",
            aoi=box(500000, 5096400, 503600, 5100000),
            epsg=32646,
            spec={},
            resolve=Path,
            fingerprint=lambda *args: None,
        )


def test_a_response_too_small_to_map_is_kept_apart_from_no_response():
    """SAT-14: with 90 m cells and a 20,000 m2 mapping area (three cells), a two-cell high patch
    beside a three-cell one is not mapped, but it stays a high response, not no response."""

    from mining_pipeline.core.remote_sensing.aster_geology import (
        generalize_classes,
        response_state,
    )

    classes = np.zeros((5, 8), "uint8")
    classes[1, 1:3] = 1
    classes[1, 5:8] = 1
    classes[4, :] = 255
    minimum = np.ceil(20000 / (90 * 90))
    mapped = generalize_classes(classes, minimum)
    assert mapped[1, 1:3].tolist() == [0, 0] and mapped[1, 5:8].tolist() == [1, 1, 1]
    state = response_state(classes, mapped)
    assert state[1, 1:3].tolist() == [2, 2]
    assert state[1, 5:8].tolist() == [1, 1, 1]
    assert state[0, 0] == 0
    assert (state[4] == 255).all()


def test_the_mapping_keeps_the_size_filter_the_trace_origin_and_the_filter_support_apart(
    tmp_path, mapping_rasters, monkeypatch
):
    """SAT-14, SAT-15, SAT-16: the mapping publishes which highs the mapping area removed,
    whether a nearby trace was traced in the same ASTER scene or supplied from a map, and how
    many cells of each median window held a measured value, without changing its classes."""

    from shapely.geometry import LineString

    from mining_pipeline.core.remote_sensing import aster_geology

    edge = LineString([(500045, 5099055), (503555, 5099055)])
    supplied = LineString([(500045, 5097255), (503555, 5097255)])
    traced = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"trace_id": ["AST-STR-0001"], "source_kind": ["ASTER spectral edge"]},
        geometry=[edge],
        crs="EPSG:32646",
    )
    monkeypatch.setattr(aster_geology, "spectral_structures", lambda *a, **k: traced)
    traces = tmp_path / "traces.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"STD_CLASS": ["FAULT"]}, geometry=[supplied], crs="EPSG:32646"
    ).to_file(traces, layer="faults")
    products, frames, metadata = build_mapping(
        mapping_rasters,
        tmp_path / "output",
        aoi=box(500000, 5096400, 503600, 5100000),
        epsg=32646,
        spec={"structures": [{"path": str(traces), "layer": "faults"}]},
        resolve=Path,
        fingerprint=lambda *a: None,
    )
    by_name = {Path(item["path"]).stem: item for item in products}

    def grid(name):
        with rasterio.open(by_name[name]["class_path"]) as raster:
            return raster.read(1)

    context = grid("ASTER_Trace_Context")
    assert context[10, 30] == 1  # row 10 is the edge's row: traced in this scene only
    assert context[30, 30] == 2  # row 30 is the supplied fault's row
    assert context[20, 30] == 0
    coincidence = grid("ASTER_Spectral_Coincidence")
    near = context[:40, :40] % 255 > 0
    assert not ((coincidence == 2) & ~near).any()
    assert metadata["trace_context_cells"]["same_scene_edge_only"] > 0
    domains = frames["geological_mapping"]
    assert {"same_scene_edge_traces", "supplied_traces"} <= set(domains.columns)
    assert (
        domains.structure_traces == domains.same_scene_edge_traces + domains.supplied_traces
    ).all()

    state = grid("ASTER_TIR_Index_Domains_Response_State")
    domains_grid = grid("ASTER_TIR_Index_Domains")
    assert ((state == 1) == ((domains_grid != 0) & (domains_grid != 255))).all()
    assert (state[10:13, 10:13] == 255).all()
    assert metadata["response_state"]["tir_domains"]["mapped_high_cells"] == int((state == 1).sum())

    with rasterio.open(by_name["ASTER_TIR_Filter_Support"]["path"]) as raster:
        support = raster.read(1, masked=True)
    assert support[20, 20] == 9
    assert support[9, 9] == 8  # its window holds one screened cell
    assert support[0, 0] == 4  # the raster's edge is not observed ground
    assert support.mask[10:13, 10:13].all()
    tir = metadata["filter_support"]["tir"]
    assert tir["window_cells"] == 9
    assert tir["cells_with_incomplete_window"] == int(((support < 9) & ~support.mask).sum())


def test_code_zero_is_labelled_as_unmapped_not_as_negative_ground():
    """SAT-14: code 0 also holds high responses whose patch is below the mapping area, so no
    legend may call it the absence of a response."""

    from mining_pipeline.core.geology.geology_legend import ALTERATION, LITHOLOGY, MINERALIZATION

    for legend in (LITHOLOGY, ALTERATION, MINERALIZATION):
        label = legend[0][0]
        assert "mapped" in label and "below the mapping area" in label
