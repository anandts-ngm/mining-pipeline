"""A download folder becomes the specifications the satellite and ASTER operations accept."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
from rasterio.transform import from_origin
from shapely.geometry import box
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.core.remote_sensing import (
    catalogue,
    download_specs,
    hyperspectral_selection,
    processing,
    thermal,
)
from mining_pipeline.engine.input_snapshot import InputStatus
from mining_pipeline.engine.phase_registry import operation_spec
from mining_pipeline.engine.workflows import geological_mapping, operations
from tests.helpers.rasters import write_raster

h5py = pytest.importorskip("h5py")

REFERENCE = Path(__file__).resolve().parents[1] / "config" / "satellite"
AREA = box(682900, 5453500, 683400, 5454100)
EMIT = "001_20260406T033155_2609602_016"
AST05_DIRECTORY = "AST_05_00408032025022445_20251010163416"
L2T = "ECOv002_L2T_LSTE_16477_007_49UFQ_20210602T074620_0712_01"
L2G = "ECOv003_L2G_LSTE_46239_012_20260831T174317"
EARLY_L1B = "AST_L1B_00408102001034705_20250211022406"
LATE_L1B = "AST_L1B_00407242026015406_20260824091851"


def _tif(path: Path, value, dtype, spacing=70):
    return write_raster(
        path,
        np.full((2, 3), value, dtype=dtype),
        crs=32649,
        transform=from_origin(683000, 5454000, spacing, spacing),
    )


def _ast05(folder: Path, granule: str):
    for number in range(10, 15):
        _tif(folder / f"{granule}_SRE_TIR_B{number}.tif", 950, "uint16", spacing=90)
    _tif(folder / f"{granule}_SRE_TIR_QA_DataPlane.tif", 0, "uint8", spacing=90)
    _tif(folder / f"{granule}_SRE_TIR_QA_DataPlane2.tif", 0, "uint32", spacing=90)


def _packed(degrees: float) -> float:
    sign, value = (-1 if degrees < 0 else 1), abs(degrees)
    whole = int(value)
    minutes = int((value - whole) * 60)
    seconds = ((value - whole) * 60 - minutes) * 60
    return sign * (whole * 1_000_000 + minutes * 1_000 + seconds)


def _l2g(path: Path, bounds, *, cells=12):
    west, south, east, north = (
        bounds[0] - 0.01,
        bounds[1] - 0.01,
        bounds[2] + 0.01,
        bounds[3] + 0.01,
    )
    structure = "\n".join(
        (
            "GROUP=SwathStructure",
            "END_GROUP=SwathStructure",
            "GROUP=GridStructure",
            "\tGROUP=GRID_1",
            '\t\tGridName="ECO_L2G_LSTE_70m"',
            f"\t\tXDim={cells}",
            f"\t\tYDim={cells}",
            f"\t\tUpperLeftPointMtrs=({_packed(west):.6f},{_packed(north):.6f})",
            f"\t\tLowerRightMtrs=({_packed(east):.6f},{_packed(south):.6f})",
            "\t\tProjection=HE5_GCTP_GEO",
            "\t\tSphereCode=12",
            "\tEND_GROUP=GRID_1",
            "END_GROUP=GridStructure",
            "END",
        )
    )
    fields = "HDFEOS/GRIDS/ECO_L2G_LSTE_70m/Data Fields/"
    with h5py.File(path, "w") as handle:
        handle["HDFEOS INFORMATION/StructMetadata.0"] = np.bytes_(structure)
        handle[fields + "LST"] = np.full((cells, cells), 15000, dtype="uint16")
        handle[fields + "QC"] = np.zeros((cells, cells), dtype="uint16")
        handle[fields + "cloud_mask"] = np.zeros((cells, cells), dtype="uint8")
        for band in range(1, 6):
            handle[fields + f"Emis{band}"] = np.full((cells, cells), 250, dtype="uint8")
    return (west, south, east, north)


def _downloads(tmp_path: Path) -> tuple[Path, Path, tuple[float, ...]]:
    area = tmp_path / "inputs" / "licence.gpkg"
    area.parent.mkdir()
    frame = gpd.GeoDataFrame({"name": ["licence"]}, geometry=[AREA], crs=32649)  # ty: ignore[no-matching-overload]
    frame.to_file(area)
    folder = tmp_path / "downloads"
    safe = folder / "S2A_MSIL2A_20250901T033151_N0511_R018_T49UFQ_20250901T061016.SAFE.zip"
    safe.parent.mkdir()
    with zipfile.ZipFile(safe, "w") as archive:
        archive.writestr("S2A_MSIL2A_20250901T033151.SAFE/MTD_MSIL2A.xml", "<metadata/>")
    (folder / "S2B_MSIL2A_20250907T033539_N0511_R061_T49UFQ_20250907T060056.SAFE").mkdir()
    (
        folder
        / "S2B_MSIL2A_20250907T033539_N0511_R061_T49UFQ_20250907T060056.SAFE"
        / "MTD_MSIL2A.xml"
    ).write_text("<metadata/>")
    emit = folder / "EMIT"
    emit.mkdir()
    for kind in ("L2A_RFL", "L2A_RFLUNCERT", "L2A_MASK", "L2B_MIN", "L2B_MINUNCERT"):
        (emit / f"EMIT_{kind}_{EMIT}.nc").write_bytes(b"provider netCDF")
    (emit / f"EMIT_L2A_RFL_{EMIT}.png").write_bytes(b"browse")
    (emit / "EMIT_L2A_RFL_002_20220810T034103.nc").write_bytes(b"version 2")
    (folder / "AG100.v003.50.113.0001.h5").write_bytes(b"ged")
    directory = folder / AST05_DIRECTORY
    _ast05(directory, AST05_DIRECTORY)
    (directory / f"{AST05_DIRECTORY}.cmr.json").write_text(
        json.dumps({"CollectionReference": {"ShortName": "AST_05", "Version": "004"}})
    )
    _ast05(folder / "loose", "AST_05_00407012024030000_20250101000000")
    _ast05(folder / "loose", "AST_05_00407022024030000_20250101000000")
    _tif(folder / "loose" / "AST_05_00407032024030000_20250101000000_SRE_TIR_B10.tif", 1, "uint16")
    tile = folder / "ECOSTRESS"
    for part, value, dtype in (
        ("LST", 300.0, "float32"),
        ("LST_err", 1.0, "float32"),
        ("QC", 0, "uint16"),
        ("cloud", 0, "uint8"),
        ("EmisWB", 0.97, "float32"),
        ("water", 0, "uint8"),
    ):
        _tif(tile / f"{L2T}_{part}.tif", value, dtype)
    bounds = catalogue.read_area(area).bounds
    _l2g(tile / f"{L2G}_03.h5", bounds)
    (tile / f"{L2G}_02.h5").write_bytes(b"older iteration")
    for name in (EARLY_L1B, LATE_L1B):
        (folder / f"{name}.hdf").write_bytes(b"HDF4")
    (folder / f"{EARLY_L1B}.cmr.json").write_text("{}")
    (folder / "field_notes.docx").write_bytes(b"notes")
    return area, folder, bounds


@pytest.fixture
def built(tmp_path):
    area, folder, bounds = _downloads(tmp_path)
    out = tmp_path / "specs"
    summary = download_specs.build_specs(area, folder, out, project="Test licence", epsg=32649)
    return summary, out, folder, bounds


def _spec(out: Path, name: str) -> dict:
    return json.loads((out / name).read_text(encoding="utf8"))


def test_written_specifications_pass_the_operation_and_adapter_readers(built):
    summary, out, _folder, _bounds = built
    satellite = _spec(out, download_specs.SATELLITE_SPEC)
    assert set(satellite) <= (operation_spec("remote-sensing.process").native_keys or frozenset())
    assert _spec(out, download_specs.SATELLITE_OPERATION) == {"source_spec": "satellite.json"}
    assert (satellite["project"], satellite["epsg"]) == ("Test licence", 32649)
    # The profile is the processing standard's, laid when the operation reads the file.
    assert "profile" not in satellite
    assert satellite["boundary"] == "../inputs/licence.gpkg"
    assert [scene["id"] for scene in satellite["scenes"]] == [
        "AG100_50_113",
        "AST05_20240701T030000",
        "AST05_20240702T030000",
        "AST05_20250803T022445",
        "ECO_L2G_20260831T174317",
        "ECO_L2T_20210602T074620_49UFQ",
        "EMIT_L2A_20260406T033155",
        "EMIT_L2B_20260406T033155",
        "S2_L2A_20250901T033151_T49UFQ",
    ]
    planned = processing.plan_scenes(satellite)
    assert all(path.is_file() for path in processing.source_paths(satellite, base=out))
    phase = operations.resolve_operation(
        "remote-sensing.process", out / download_specs.SATELLITE_OPERATION
    )
    statuses = {item.status for item in phase.input_candidates()}
    assert not statuses & {InputStatus.MISSING, InputStatus.FAILED}
    for scene in planned:
        assert not Path(scene.get("source", "x")).is_absolute()
        if scene["sensor"] == "EMIT":
            plan = hyperspectral_selection.plan(scene)
            if scene["product"] == "L2A":
                assert set(plan["requested"]) == set(scene["products"])
    assert summary["satellite_spec"] == str(out / "satellite.json")


@pytest.mark.licence_config
def test_emit_declarations_match_the_reference_including_masks_and_features(built):
    _summary, out, _folder, bounds = built
    scenes = {scene["id"]: scene for scene in _spec(out, "satellite.json")["scenes"]}
    reference = {
        scene["id"]: scene
        for scene in json.loads((REFERENCE / "nergui_undur_satellite.json").read_text())["scenes"]
    }
    l2a, l2b = scenes["EMIT_L2A_20260406T033155"], scenes["EMIT_L2B_20260406T033155"]
    expected = reference["EMIT_L2A_20260406"]
    assert list(l2a) == list(expected)
    assert l2a["analysis"] == expected["analysis"] and l2a["products"] == expected["products"]
    for key in ("product", "acquisition_time", "version", "tile_size", "working_memory_mb"):
        assert l2a[key] == expected[key]
    mask = f"../downloads/EMIT/EMIT_L2A_MASK_{EMIT}.nc"
    assert l2a["quality"] == expected["quality"] | {"source": mask}
    assert l2a["band_mask"] == {"source": mask, "dataset": "band_mask"}
    assert l2a["uncertainty"] == {"source": f"../downloads/EMIT/EMIT_L2A_RFLUNCERT_{EMIT}.nc"}
    assert l2a["bounds"] == {"crs": "EPSG:4326", "coordinates": list(bounds)}
    assert list(l2b) == list(reference["EMIT_L2B_20260406"])
    assert l2b["quality"] == l2a["quality"]
    assert l2b["uncertainty"] == {"source": f"../downloads/EMIT/EMIT_L2B_MINUNCERT_{EMIT}.nc"}


def test_thermal_declarations_process_through_the_thermal_adapter(built, tmp_path):
    _summary, out, _folder, bounds = built
    planned = {scene["id"]: scene for scene in processing.plan_scenes(_spec(out, "satellite.json"))}
    ged = planned["AG100_50_113"]
    assert thermal._identity(ged) == ("ASTER_GED", "AG100", "003", 100.0)
    folder_scene = planned["AST05_20250803T022445"]
    assert folder_scene["source"] == f"../downloads/{AST05_DIRECTORY}"
    assert folder_scene["metadata_path"].endswith(f"{AST05_DIRECTORY}.cmr.json")
    assert folder_scene["acquisition_time"] == "2025-08-03T02:24:45Z"
    loose = planned["AST05_20240701T030000"]
    assert "source" not in loose and set(loose["assets"]) == {
        *(f"emissivity_{n}" for n in range(10, 15)),
        "quality",
        "quality2",
    }
    l2t = planned["ECO_L2T_20210602T074620_49UFQ"]
    assert (l2t["active_bands"], l2t["encoding"], l2t["products"]) == (
        [2, 4, 5],
        "physical",
        ["temperature"],
    )
    assert set(l2t["assets"]) == {"temperature", "uncertainty_temperature", "quality", "cloud"}
    l2g = planned["ECO_L2G_20260831T174317"]
    assert l2g["source"].endswith(f"{L2G}_03.h5") and l2g["encoding"] == "packed"
    assert l2g["active_bands"] == [1, 2, 3, 4, 5] and "products" not in l2g
    west, south, east, north = (
        bounds[0] - 0.01,
        bounds[1] - 0.01,
        bounds[2] + 0.01,
        bounds[3] + 0.01,
    )
    assert l2g["grid"]["transform"] == pytest.approx(
        [(east - west) / 12, 0.0, west, 0.0, (south - north) / 12, north], abs=1e-9
    )
    expected = {
        "AST05_20250803T022445": {f"emissivity_{n}" for n in range(10, 15)},
        "AST05_20240701T030000": {f"emissivity_{n}" for n in range(10, 15)},
        "ECO_L2T_20210602T074620_49UFQ": {"temperature", "uncertainty_temperature"},
        "ECO_L2G_20260831T174317": {f"emissivity_{n}" for n in range(1, 6)},
    }
    for identifier, products in expected.items():
        result = thermal.process_scene(planned[identifier], tmp_path / identifier, base=out)
        assert {item["name"] for item in result["products"]} == products, identifier


def test_ecostress_grid_comes_from_the_files_own_structural_metadata(tmp_path):
    bounds = (113.3367, 49.1005, 113.5839, 49.2561)
    path = tmp_path / f"{L2G}_03.h5"
    west, south, east, north = _l2g(path, bounds, cells=5)
    grid, encoding, bands = download_specs.ecostress_hdf_grid(path)
    assert grid["transform"] == pytest.approx(
        [(east - west) / 5, 0.0, west, 0.0, (south - north) / 5, north], abs=1e-9
    )
    assert encoding == "packed" and bands == {1, 2, 3, 4, 5}
    assert download_specs._packed_dms(109043059.255) == pytest.approx(109.7331263888889)
    with h5py.File(path, "r+") as handle:
        for band in range(1, 6):
            del handle[f"HDFEOS/GRIDS/ECO_L2G_LSTE_70m/Data Fields/Emis{band}"]
    assert download_specs.ecostress_hdf_grid(path)[2] == set()
    with h5py.File(path, "r+") as handle:
        del handle["HDFEOS/GRIDS/ECO_L2G_LSTE_70m/Data Fields/LST"]
        handle["HDFEOS/GRIDS/ECO_L2G_LSTE_70m/Data Fields/LST"] = np.zeros((4, 5), "uint16")
    with pytest.raises(ValueError, match="differs from the LST array"):
        download_specs.ecostress_hdf_grid(path)
    with h5py.File(path, "r+") as handle:
        text = handle["HDFEOS INFORMATION/StructMetadata.0"][()].decode()
        del handle["HDFEOS INFORMATION/StructMetadata.0"]
        handle["HDFEOS INFORMATION/StructMetadata.0"] = np.bytes_(
            text.replace("HE5_GCTP_GEO", "HE5_GCTP_UTM")
        )
    with pytest.raises(ValueError, match="not the geographic"):
        download_specs.ecostress_hdf_grid(path)


@pytest.mark.licence_config
def test_aster_l1b_goes_to_the_geological_mapping_specification(built):
    summary, out, _folder, _bounds = built
    geology = _spec(out, download_specs.GEOLOGY_SPEC)
    assert set(geology) <= (
        operation_spec("interpretation.geological-mapping").native_keys or frozenset()
    )
    assert _spec(out, download_specs.GEOLOGY_OPERATION) == {"source_spec": "aster_geology.json"}
    # The mapping's settings are the processing standard's, laid when the operation reads it.
    assert not set(geology) & {"spectral_percentile", "minimum_polygon_area_m2", "output_profile"}
    assert geology["boundary"] == geology["analysis_boundary"] == "../inputs/licence.gpkg"
    loaded = geological_mapping.load_specification(out / download_specs.GEOLOGY_SPEC)
    assert [scene["id"] for scene in loaded.scenes] == [
        "ASTER_20010810T034705",
        "ASTER_20260724T015406",
    ]
    assert all(loaded.resolve(scene["path"]).is_file() for scene in loaded.scenes)
    phase = operations.resolve_operation(
        "interpretation.geological-mapping", out / download_specs.GEOLOGY_OPERATION
    )
    assert not {item.status for item in phase.input_candidates()} & {
        InputStatus.MISSING,
        InputStatus.FAILED,
    }
    late = next(row for row in summary["scenes"] if row["id"] == "ASTER_20260724T015406")
    assert any("SWIR unusable" in note for note in late["notes"])
    early = next(row for row in summary["scenes"] if row["id"] == "ASTER_20010810T034705")
    assert early["notes"] == []
    readme = (out / download_specs.README).read_text(encoding="utf8")
    assert "ASTER_20260724T015406" in readme and "NOTE: SWIR unusable" in readme


def test_unrecognised_and_unread_files_are_listed_not_guessed(built):
    summary, out, folder, _bounds = built
    reasons = {Path(row["path"]).name: row["reason"] for row in summary["not_declared"]}
    assert reasons["field_notes.docx"] == "no provider file-name pattern matched"
    assert "version 001 layout" in reasons["EMIT_L2A_RFL_002_20220810T034103.nc"]
    assert "metadata or browse" in reasons[f"EMIT_L2A_RFL_{EMIT}.png"]
    assert "metadata or browse" in reasons[f"{EARLY_L1B}.cmr.json"]
    assert "older processing" in reasons[f"{L2G}_02.h5"]
    assert (
        "zipped archive"
        in reasons["S2B_MSIL2A_20250907T033539_N0511_R061_T49UFQ_20250907T060056.SAFE"]
    )
    assert "not read by the thermal processing" in reasons[f"{L2T}_EmisWB.tif"]
    assert "incomplete" in reasons["AST_05_00407032024030000_20250101000000_SRE_TIR_B10.tif"]
    declared = {Path(path).name for row in summary["scenes"] for path in row["files"]}
    assert not declared & set(reasons)
    unzipped = {path.name for path in folder.glob("*.SAFE")}
    files = {
        path.name
        for path in folder.rglob("*")
        if path.is_file() and not path.parent.name.endswith(".SAFE")
    }
    assert files == declared | (set(reasons) - unzipped)
    readme = (out / download_specs.README).read_text(encoding="utf8")
    assert "field_notes.docx: no provider file-name pattern matched" in readme


def test_existing_specifications_are_never_replaced(built):
    _summary, out, folder, _bounds = built
    area = folder.parent / "inputs" / "licence.gpkg"
    with pytest.raises(ValueError, match="new folder"):
        download_specs.build_specs(area, folder, out, project="Test licence", epsg=32649)
    with pytest.raises(ValueError, match="not a projected CRS"):
        download_specs.build_specs(area, folder, out.parent / "other", project="x", epsg=4326)


def test_a_folder_of_aster_l1b_alone_writes_only_the_geology_specification(tmp_path):
    area = tmp_path / "licence.gpkg"
    gpd.GeoDataFrame(geometry=[AREA], crs=32649).to_file(area)  # ty: ignore[no-matching-overload]
    folder = tmp_path / "downloads"
    folder.mkdir()
    (folder / f"{LATE_L1B}.hdf").write_bytes(b"HDF4")
    summary = download_specs.build_specs(area, folder, tmp_path / "out", project="P", epsg=32649)
    assert summary["satellite_spec"] is None and summary["aster_geology_spec"] is not None
    assert not (tmp_path / "out" / download_specs.SATELLITE_SPEC).exists()


def test_cli_specs_reports_the_written_files_and_fails_when_nothing_is_recognised(tmp_path):
    area, folder, _bounds = _downloads(tmp_path)
    out = tmp_path / "specs"
    arguments = ["satellite", "specs", "--area", str(area), "--folder", str(folder)]
    result = CliRunner().invoke(
        app, [*arguments, "--out", str(out), "--project", "Test", "--epsg", "32649"]
    )
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["satellite_spec"] == str(out / "satellite.json")
    assert report["aster_geology_spec"] == str(out / "aster_geology.json")
    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / "readme.txt").write_text("nothing here")
    nothing = CliRunner().invoke(
        app,
        [
            "satellite",
            "specs",
            "--area",
            str(area),
            "--folder",
            str(empty),
            "--out",
            str(tmp_path / "none"),
            "--project",
            "Test",
            "--epsg",
            "32649",
        ],
    )
    assert nothing.exit_code == 1
    assert "No supported product" in nothing.output


def _ast07xt(folder: Path, granule: str, *, swir_stamp: str, without=()):
    """The per-band GeoTIFFs of one AST_07XT version 004 granule; its SWIR files carry a
    production time a second after the VNIR's, as the provider writes them."""

    stem, vnir_stamp = granule.rsplit("_", 1)
    for part in ("VNIR_B01", "VNIR_B02", "VNIR_B03N", "VNIR_QA_DataPlane"):
        if part not in without:
            (folder / f"{stem}_{vnir_stamp}_SRF_{part}.tif").write_bytes(b"tif")
    for part in (*(f"SWIR_B0{n}" for n in range(4, 10)), "SWIR_QA_DataPlane2"):
        if part not in without:
            (folder / f"{stem}_{swir_stamp}_SRF_{part}.tif").write_bytes(b"tif")


def test_ast07xt_surface_reflectance_is_declared_in_place_of_its_l1b_bands(tmp_path):
    """An L1B acquisition held with its AST_07XT is mapped from the crosstalk-corrected surface
    reflectance: both telescope groups where the SWIR is usable, VNIR alone after the SWIR
    failed, and an AST_07XT without its L1B is listed, not declared."""

    from mining_pipeline.core.remote_sensing import provider_names

    parsed = provider_names.parse("AST_07XT_00408102001034705_20250211025821_SRF_SWIR_B04.tif")
    assert parsed is not None and parsed.product == "AST_07XT" and parsed.part == "SWIR_B04"
    assert parsed.acquisition == ("AST_07XT", "08102001034705")
    assert parsed.processing == ("004", "20250211")
    folder = tmp_path / "downloads"
    folder.mkdir()
    (folder / f"{EARLY_L1B}.hdf").write_bytes(b"hdf")
    (folder / f"{LATE_L1B}.hdf").write_bytes(b"hdf")
    _ast07xt(folder, "AST_07XT_00408102001034705_20250211025820", swir_stamp="20250211025821")
    _ast07xt(folder, "AST_07XT_00407242026015406_20260824091900", swir_stamp="20260824091901")
    _ast07xt(folder, "AST_07XT_00410052004033830_20250401141500", swir_stamp="20250401141501")
    plan = download_specs._plan(folder, tmp_path / "specs", {"crs": "EPSG:32649"})
    scenes = {scene["id"]: scene for scene in plan.geology}
    early = scenes["ASTER_20010810T034705"]["corrected_products"]
    assert [(p["product"], p["version"], p["acquisition_date"]) for p in early] == [
        ("AST_07XT", "004", "2001-08-10")
    ]
    bands = early[0]["bands"]
    assert set(bands) == {"1", "2", "3N", "4", "5", "6", "7", "8", "9"}
    assert bands["4"]["path"].endswith("_20250211025821_SRF_SWIR_B04.tif")
    assert bands["3N"] | {"path": ""} == {
        "path": "", "scale": 0.001, "offset": 0.0, "valid_range": [1, 1000]
    }  # fmt: skip
    late = scenes["ASTER_20260724T015406"]["corrected_products"]
    assert set(late[0]["bands"]) == {"1", "2", "3N"}
    skipped = {Path(row["path"]).name: row["reason"] for row in plan.not_declared}
    swir = "AST_07XT_00407242026015406_20260824091901_SRF_SWIR_B04.tif"
    assert "after the SWIR detectors failed" in skipped[swir]
    qa = "AST_07XT_00408102001034705_20250211025820_SRF_VNIR_QA_DataPlane.tif"
    assert "QA data plane" in skipped[qa]
    alone = "AST_07XT_00410052004033830_20250401141500_SRF_VNIR_B01.tif"
    assert "without the AST_L1B" in skipped[alone]
    # A telescope group missing a band is not declared: the reader takes whole groups only.
    partial = tmp_path / "partial"
    partial.mkdir()
    (partial / f"{EARLY_L1B}.hdf").write_bytes(b"hdf")
    _ast07xt(
        partial, "AST_07XT_00408102001034705_20250211025820", swir_stamp="20250211025821",
        without=("SWIR_B06",),
    )  # fmt: skip
    plan = download_specs._plan(partial, tmp_path / "specs", {"crs": "EPSG:32649"})
    (scene,) = plan.geology
    assert set(scene["corrected_products"][0]["bands"]) == {"1", "2", "3N"}
