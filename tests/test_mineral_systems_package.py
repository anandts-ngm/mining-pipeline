"""A mineral-systems mapping and its package are two operations: the package is drawn from a
sealed mapping run and recalculates nothing, so a drawing change makes no new mapping."""

from __future__ import annotations

import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
from rasterio.transform import from_origin
from shapely.geometry import LineString, Polygon, box

from mining_pipeline.core.remote_sensing import mineral_inputs
from mining_pipeline.core.remote_sensing import mineral_systems as ms
from tests.helpers.rasters import write_raster
from tests.test_mineral_systems import CELL, EPSG, LIBRARY, SIZE, X0, Y1, _evidence_runs, _scene

MAPPING = "interpretation.mineral-systems"
PACKAGE = "interpretation.mineral-systems-package"
VEIN = "Mapped quartz vein"
BLOCK = "Porphyry block"


def _licence(folder: Path) -> tuple[Path, Path]:
    """A licence's files and its two specifications: the mapping's, written as a licence wrote it
    for the combined operation (the package's settings beside the mapping's), and the package's
    own. The area's north-east corner is cut, a mapped vein runs along the silica strip and a
    detail area covers the porphyry block of ``test_mineral_systems._scene``."""

    folder.mkdir(parents=True, exist_ok=True)
    corner = [
        (X0, Y1 - SIZE * CELL), (X0 + SIZE * CELL, Y1 - SIZE * CELL),
        (X0 + SIZE * CELL, Y1 - 20 * CELL), (X0 + 80 * CELL, Y1), (X0, Y1),
    ]  # fmt: skip
    gpd.GeoDataFrame({"name": ["Test"]}, geometry=[Polygon(corner)], crs=EPSG).to_file(  # ty: ignore[no-matching-overload]
        folder / "area.gpkg", layer="licence"
    )
    vein = LineString([(X0 + 40 * CELL, Y1 - 71.5 * CELL), (X0 + 80 * CELL, Y1 - 71.5 * CELL)])
    gpd.GeoDataFrame(geometry=[vein], crs=EPSG).to_file(folder / "structures.gpkg", layer="veins")  # ty: ignore[no-matching-overload]
    block = box(X0 + 15 * CELL, Y1 - 40 * CELL, X0 + 40 * CELL, Y1 - 15 * CELL)
    gpd.GeoDataFrame(geometry=[block], crs=EPSG).to_file(folder / "block.gpkg", layer="block")  # ty: ignore[no-matching-overload]
    rows, columns = np.mgrid[0:SIZE, 0:SIZE]
    write_raster(
        folder / "dem.tif",
        (1500.0 + 2.0 * columns + 20.0 * np.sin(rows / 8.0)).astype("float32"),
        crs=EPSG,
        transform=from_origin(X0, Y1, CELL, CELL),
        nodata=np.nan,
    )
    package = {"terrain": "dem.tif", "detail_areas": [{"name": BLOCK, "path": "block.gpkg"}]}
    mapping = {
        "project": "Test", "epsg": EPSG, "boundary": "area.gpkg", "library": str(LIBRARY),
        "systems": ["porphyry", "greisen", "quartz_veins"], "percentile": 97.0,
        "structures": [{"path": "structures.gpkg", "layer": "veins", "description": VEIN}],
        "standard_exceptions": {"percentile": "A small synthetic scene."}, **package,
    }  # fmt: skip
    (folder / "systems.json").write_text(json.dumps(mapping), encoding="utf-8")
    (folder / "package.json").write_text(json.dumps(package), encoding="utf-8")
    return folder / "systems.json", folder / "package.json"


def _invoke(folder: Path, name: str, source_spec: Path, inputs: dict[str, str]) -> Path:
    path = folder / f"{name}.json"
    document = {"source_spec": str(source_spec), "inputs": inputs}
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def _sealed_mapping(project, monkeypatch, tmp_path):
    """A sealed mapping of the synthetic scene, made by the operation from the licence's
    specification; returns its scientific folder and the licence's files."""

    from mining_pipeline.engine.storage.run_storage import RunLayout
    from mining_pipeline.pipeline import run_pipeline

    config, register, work = project
    satellite, geology = _evidence_runs(tmp_path)
    products = _scene(tmp_path)
    monkeypatch.setattr(mineral_inputs, "satellite_products", lambda run: products)
    monkeypatch.setattr(mineral_inputs, "geology_products", lambda run: [])
    systems, package = _licence(work / "licence")
    invocation = _invoke(
        work, "mapping", systems, {"satellite_run": str(satellite), "geology_run": str(geology)}
    )
    manifest = run_pipeline(config, register, workflow=MAPPING, spec=invocation, run_id="ms-r1")
    assert not manifest.error, manifest.error
    folder = RunLayout(config.runs_root, "ms-r1").sealed_phase("02") / "scientific"
    return folder, systems, package, satellite, geology


def test_the_mapping_run_holds_the_mapping_alone(project, monkeypatch, tmp_path):
    """The mapping writes its rasters, layers and summary and no package; every reader of the
    mapping's data reads them from it."""

    from mining_pipeline.core.interpretation.deposit_sources import system_rasters
    from mining_pipeline.products import scene_imagery

    folder, *_ = _sealed_mapping(project, monkeypatch, tmp_path)

    assert not (folder / "package").exists()
    assert {"Mineral_Systems.json", "Mineral_Systems.gpkg", "systems", "groups"} <= {
        path.name for path in folder.iterdir()
    }
    facts = json.loads((folder / "Operation_Facts.json").read_text(encoding="utf-8"))
    assert facts["operation"] == MAPPING
    assert not {"package", "project", "sheets"} & set(facts["result"])
    assert facts["result"]["systems"]["porphyry"]["candidates"] >= 1
    # The mapping bound the files it reads and none of the package's: the terrain and the detail
    # area its licence file still names are the package's.
    spec = json.loads((folder / "Operation_Spec.json").read_text(encoding="utf-8"))
    assert spec["native_source"]["specification"]["terrain"] == "dem.tif"
    manifest = json.loads((folder.parents[2] / "run_manifest.json").read_text(encoding="utf-8"))
    bound = {
        Path(entry["configured_path"]).name
        for snapshot in manifest["input_snapshots"]
        for entry in snapshot["entries"]
        if entry.get("configured_path")
    }
    assert {"area.gpkg", "structures.gpkg", "mineral_systems.json"} <= bound
    assert not {"dem.tif", "block.gpkg"} & bound
    # The drill calculation's and the deposit maps' satellite source and the 3-D view read the
    # mapping's own files.
    assert system_rasters(folder, EPSG, ["porphyry"])["porphyry"].minimum_groups == 3
    assert scene_imagery.mineral_system_drapes(folder, "ms-r1")
    assert scene_imagery.mineral_system_overlays(folder, "ms-r1")


def _combined_drawing(systems: Path, satellite: Path, geology: Path, output: Path, provenance):
    """The package as ``interpretation.mineral-systems`` drew it before the package became an
    operation of its own: the mapping made in the same call, its summary as computed, the area
    read from the boundary and the structures and detail areas from the licence's file."""

    from mining_pipeline.core.processing_standard import read_specification
    from mining_pipeline.core.spatial.vector_io import read_boundary, read_layer_in, to_target_crs
    from mining_pipeline.engine.workflows.mineral_systems import mapping_spec
    from mining_pipeline.engine.workflows.package_layers import background
    from mining_pipeline.products.mineral_systems import MappingRun
    from mining_pipeline.products.mineral_systems_sheets import write_package

    base = systems.parent
    document = read_specification(systems, MAPPING)
    spec = mapping_spec(document)
    area = to_target_crs(read_boundary(base / spec.boundary), spec.epsg)

    def read_vector(path, layer, feature=None):
        return read_layer_in(base / path, layer, spec.epsg, feature=feature)

    summary = ms.map_mineral_systems(
        spec,
        ms.load_library(Path(spec.library)),
        area,
        [
            *mineral_inputs.satellite_products(satellite),
            *mineral_inputs.geology_products(geology),
        ],
        output,
        read_vector=read_vector,
    )
    terrain = base / document["terrain"]
    facts = write_package(
        MappingRun(output, "combined", summary, area),
        output,
        terrain=terrain,
        structures=[
            (item.description, list(read_vector(item.path, item.layer).geometry.dropna()))
            for item in spec.structures
        ],
        details=[
            (item["name"], read_vector(item["path"], None).geometry.union_all())
            for item in document["detail_areas"]
        ],
        provenance=provenance,
        satellite_run=satellite,
        geology_run=geology,
        background=background(satellite, boundary=area, terrain=terrain),
    )
    return summary, facts


def test_the_package_drawn_from_a_sealed_mapping_matches_what_the_combined_operation_drew(
    project, monkeypatch, tmp_path
):
    """Every sheet, raster, table and source the package operation draws from a sealed mapping
    run is the one the combined operation drew from the mapping it had just made. Both are given
    the same lineage, which names the runs each read, so the Sources pages compare too."""

    import pandas as pd
    import pyogrio

    from mining_pipeline.core.datasets.package_lineage import RunRecord, SourceFile
    from mining_pipeline.engine.storage.run_storage import RunLayout
    from mining_pipeline.engine.workflows import package_layers
    from mining_pipeline.pipeline import run_pipeline
    from mining_pipeline.products import licence_project

    config, register, work = project
    folder, systems, package, satellite, geology = _sealed_mapping(project, monkeypatch, tmp_path)
    lineage = (
        [RunRecord("ms-r1", MAPPING, "2026-12-05T01:00:00", "0.8.1", str(folder))],
        [SourceFile("C:/INPUTS/lic/scene.tif", "a" * 64, 10, "native_source", "ms-r1")],
    )
    traced = []
    monkeypatch.setattr(
        package_layers,
        "package_lineage",
        lambda spec, base, runs, own: traced.append((runs, own)) or lineage,
    )
    invocation = _invoke(work, "package", package, {"mineral_systems_run": "ms-r1"})
    manifest = run_pipeline(config, register, workflow=PACKAGE, spec=invocation, run_id="msp-r1")
    assert not manifest.error, manifest.error
    drawn = RunLayout(config.runs_root, "msp-r1").sealed_phase("02") / "scientific"
    reference = tmp_path / "combined"
    summary, expected = _combined_drawing(systems, satellite, geology, reference, lineage)

    # The package read the mapping's run and traced its own files beside it.
    ((runs, own),) = traced
    assert [Path(run).resolve() for run in runs] == [folder.resolve()]
    assert own[0] == package.resolve()
    # The summary the package read is the one the mapping computed.
    assert json.loads(json.dumps(summary, default=str)) == json.loads(
        (folder / "Mineral_Systems.json").read_text(encoding="utf-8")
    )
    facts = json.loads((drawn / "package" / "Test_Mineral_Systems_Facts.json").read_text("utf-8"))
    assert facts == expected and facts["evidence_layers"] == 4 and "background" in facts
    for page in facts["pages"]:
        assert (drawn / "package" / page).read_bytes() == (
            reference / "package" / page
        ).read_bytes(), page
    for path in sorted((reference / "package").rglob("*")):
        relative = path.relative_to(reference / "package")
        if path.suffix in {".csv", ".tif"}:
            assert (drawn / "package" / relative).read_bytes() == path.read_bytes(), relative
    gpkg = "Test_Mineral_Systems.gpkg"
    names = sorted(str(name) for name, _ in pyogrio.list_layers(reference / "package" / gpkg))
    assert names == sorted(str(name) for name, _ in pyogrio.list_layers(drawn / "package" / gpkg))
    for name in (name for name in names if name != "layer_styles"):
        ours = gpd.read_file(drawn / "package" / gpkg, layer=name)
        theirs = gpd.read_file(reference / "package" / gpkg, layer=name)
        pd.testing.assert_frame_equal(pd.DataFrame(ours), pd.DataFrame(theirs), check_dtype=False)
    # The mapping's run is only read.
    assert not (folder / "package").exists()
    # The licence project gathers the package from the package's run; the mapping's run holds
    # no package.
    assert licence_project.read_package(drawn).kind == "mineral systems"
    with pytest.raises(ValueError, match="holds 0 package indexes"):
        licence_project.read_package(folder)


def test_the_package_refuses_a_run_that_is_not_a_sealed_mapping(project, monkeypatch):
    """A folder no run sealed, and a sealed run of another operation, are refused before
    anything is read; the package's reader refuses a run of another operation too."""

    from mining_pipeline.engine.workflows.operations import resolve_operation
    from mining_pipeline.pipeline import run_pipeline
    from mining_pipeline.products.mineral_systems import read_run
    from tests.helpers.runs import LITERAL_WORKFLOW, literal_operation

    config, register, work = project
    package = work / "package_spec.json"
    package.write_text("{}", encoding="utf-8")

    def bound(run: str):
        operation = resolve_operation(
            PACKAGE, _invoke(work, "package", package, {"mineral_systems_run": run})
        )
        operation.bind_context(config, register)
        return operation

    loose = work / "loose"
    loose.mkdir()
    (loose / "Mineral_Systems.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="which is no sealed run"):
        bound(str(loose))
    with monkeypatch.context() as patch:
        other = literal_operation(patch, work)
        manifest = run_pipeline(
            config, register, workflow=LITERAL_WORKFLOW, spec=other, run_id="other-r1"
        )
        assert not manifest.error, manifest.error
    with pytest.raises(ValueError, match=f"a {LITERAL_WORKFLOW} run"):
        bound("other-r1")
    (loose / "Operation_Facts.json").write_text(json.dumps({"operation": PACKAGE}), "utf-8")
    with pytest.raises(ValueError, match=f"is a {PACKAGE} run, not a {MAPPING} run"):
        read_run(loose)


def test_the_readers_of_a_mapping_read_the_mapping_and_the_licence_project_its_package():
    """The deposit models, deposit maps and 3-D view read the mapping's data from the mapping's
    run; the package reads one sealed mapping run; the licence project gathers packages, the
    mineral-systems package among them."""

    from mining_pipeline.engine.phase_registry import OPERATION_IDS, operation_spec

    for reader in ("interpretation.deposit-hypotheses", "interpretation.deposit-maps",
                   "interpretation.scene"):  # fmt: skip
        assert "mineral_systems_run" in operation_spec(reader).run_folder_inputs
    package = operation_spec(PACKAGE)
    assert package.input_keys == package.run_folder_inputs == ("mineral_systems_run",)
    assert OPERATION_IDS.index(PACKAGE) == OPERATION_IDS.index(MAPPING) + 1
    assert "package_runs" in operation_spec("interpretation.licence-project").run_folder_inputs
    mapping = operation_spec(MAPPING).required_outputs
    assert not any(pattern.startswith("package/") for pattern in mapping)
