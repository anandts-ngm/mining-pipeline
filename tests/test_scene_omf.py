"""The 3-D view's data written beside it as an Open Mining Format file, read back as an OMF reader
(Leapfrog) reads it."""

import json
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from tests.helpers.laboratory import passing_gate
from tests.test_ip_package import E0, EPSG, N0, _ip_run, _polygon, _terrain


def _read(path: Path):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        import omf

        return omf.OMFReader(str(path)).get_project()


def _data(element) -> dict:
    return {item.name: np.asarray(item.array.array) for item in element.data}


def _magnetics_run(root: Path) -> Path:
    """A models-only magnetic run: a susceptibility blob centred 900 m up, resolved above 900 m,
    in a model whose core is the cells west of E0 + 300 m."""

    import pyvista as pv

    scope = root / "inversion" / "block_GROUND_B01"
    scope.mkdir(parents=True)
    mesh = pv.ImageData(
        dimensions=(21, 11, 11), spacing=(20.0, 20.0, 20.0), origin=(E0, N0 - 100.0, 790.0)
    ).cast_to_unstructured_grid()
    centres = np.asarray(mesh.cell_centers().points)
    blob = np.exp(-(((centres - [E0 + 200.0, N0, 900.0]) / 80.0) ** 2).sum(axis=1))
    mesh.cell_data["susceptibility_si"] = 0.001 + 0.05 * blob
    mesh.cell_data["sensitivity_doi_index"] = np.where(centres[:, 2] > 900.0, 0.1, 0.6)
    mesh.cell_data["in_core"] = (centres[:, 0] < E0 + 300.0).astype(float)
    mesh.save(scope / "block_GROUND_B01_Scalar_Susceptibility_Model_v01.vtu")
    # The level its inversion judged its depth of investigation at, which the view reads.
    (scope / "block_GROUND_B01_Inversion_Metadata_v01.json").write_text(
        json.dumps({"depth_of_investigation": {"threshold": 0.2}}), encoding="utf-8"
    )
    return root


def _pxrf_run(folder: Path) -> Path:
    folder.mkdir()
    pd.DataFrame(
        {
            "population": "field", "area": "Field", "sample_id": [f"S{i}" for i in range(4)],
            "easting": E0 + 50.0 + 100.0 * np.arange(4), "northing": N0 + 150.0,
            "instrument": "Bruker", "Cu_ppm": [5.0, 50.0, 500.0, None],
            "Cu_raw": ["5", "50", "500", "<LOD"],
        }
    ).to_csv(folder / "pXRF_samples.csv", index=False)  # fmt: skip
    passing_gate(folder, "field", ["Cu"])
    return folder


def _drill_specification(root: Path) -> Path:
    """The historical drilling specification of the test register, its holes north of the IP
    line, read over a box holding them all."""

    import geopandas as gpd
    from shapely.geometry import box

    from tests.helpers.historical import write_drill_specification

    x0, y0 = E0 + 100.0, N0 + 200.0
    path = write_drill_specification(root, epsg=EPSG, origin=(x0, y0))
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["holes"]},
        geometry=[box(x0 - 20.0, y0 - 20.0, x0 + 160.0, y0 + 120.0)],
        crs=f"EPSG:{EPSG}",
    ).to_file(root / "inputs" / "holes.gpkg", driver="GPKG")
    spec = json.loads(path.read_text(encoding="utf-8"))
    extent = {"footprints": [{"vector": "../inputs/holes.gpkg"}], "buffer_m": 0.0}
    spec["grid"] = {"extent": {**extent, "clip_to_boundary": False}, "cell_m": 10.0}
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


def test_the_view_writes_what_it_draws_as_an_omf_file_beside_it(tmp_path):
    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.core.terrain.terrain_sampling import SceneRasterTerrain
    from mining_pipeline.engine.workflows.interpretation_scene import execute

    _terrain(tmp_path / "terrain.tif")
    _polygon(tmp_path / "licence.gpkg", (E0 - 200, N0 - 300, E0 + 700, N0 + 500))
    spec = tmp_path / "scene.json"
    spec.write_text(
        json.dumps(
            {
                "project": "OMF licence", "epsg": EPSG, "terrain": "terrain.tif",
                "boundary": "licence.gpkg", "areas": [{"name": "Area A", "path": "licence.gpkg"}],
                "elements": ["Cu"], "margin_m": 50.0, "terrain_cells": 32,
                "standard_exceptions": {"margin_m": "a small test licence", "terrain_cells": "a small test terrain",
                                        "elements": "the test samples hold Cu alone"},
            }
        ),
        encoding="utf-8",
    )  # fmt: skip
    out = tmp_path / "out"
    facts = execute(
        spec,
        out,
        magnetics_runs=[_magnetics_run(tmp_path / "mag")],
        ip_runs=[_ip_run(tmp_path, "L1")],
        pxrf_run=_pxrf_run(tmp_path / "pxrf"),
        drill_specs=[_drill_specification(tmp_path / "drill")],
    )

    # The file stands beside the page and the run's facts list it as they list the page.
    assert facts["omf"] == "OMF_licence_3D_View.omf" and facts["html"] == "OMF_licence_3D_View.html"
    assert (out / facts["omf"]).stat().st_size == facts["omf_bytes"] > 0
    assert not list(out.glob("*.partial.omf"))
    project = _read(out / facts["omf"])
    assert facts["omf_elements"] == {
        kind: sum(type(element).__name__ == kind for element in project.elements)
        for kind in ("SurfaceElement", "PointSetElement", "LineSetElement")
    }
    # OMF v1 records no coordinate system: every description states it, with the units, the
    # undeclared vertical datum and the view's run.
    assert project.units == "m"
    for text in (project.description, *(element.description for element in project.elements)):
        assert "WGS 84 / UTM zone 49N (EPSG:32649), in metres" in text
        assert "vertical datum is not recorded" in text and "3-D view run out" in text
    elements = {element.name: element for element in project.elements}
    kinds = {name: type(element).__name__ for name, element in elements.items()}

    # The ground is the view's own terrain grid, at absolute coordinates.
    page = read_scene_payload(out / facts["html"])
    ground = elements["Terrain (terrain.tif)"]
    vertices = ground.geometry.vertices.array
    # The declared 32 nodes lie along the longer side (1,000 m), square cells across the 900 m.
    assert (page["terrain"]["nx"], page["terrain"]["ny"]) == (32, 29)
    assert kinds["Terrain (terrain.tif)"] == "SurfaceElement" and len(vertices) == 32 * 29
    west, south, east, north = page["terrain"]["extent"]
    assert (vertices[:, 0].min(), vertices[:, 1].max()) == pytest.approx((west, north))
    assert west == pytest.approx(E0 - 250.0)
    assert len(ground.geometry.triangles.array) == 2 * 31 * 28
    assert np.allclose(_data(ground)["elevation_m"], vertices[:, 2])

    # Every body as the view names it: its whole shell, and its solid inside the DOI, which
    # ends where the resolved ground (cell centres above 900 m) ends.
    bodies = page["bodies"]
    assert bodies and {body["run_id"] for body in bodies} == {"mag"}
    solids = 0
    for body in bodies:
        whole = elements[f"mag: {body['name']} (whole shell)"]
        assert type(whole).__name__ == "SurfaceElement"
        assert "susceptibility" in whole.description and "run mag" in whole.description
        assert whole.geometry.vertices.array[:, 0].min() > E0 - 1.0
        solid = elements.get(f"mag: {body['name']} (inside the DOI)")
        if solid is not None:
            solids += 1
            low = solid.geometry.vertices.array[:, 2].min()
            assert low > 895.0 and whole.geometry.vertices.array[:, 2].min() < low
            assert "sensitivity_doi_index at most 0.2" in solid.description
    assert solids

    # The model the shells were contoured from: its cell centres inside its core, with its
    # value fields; the core flag itself is not a value.
    model = elements["mag: block_GROUND_B01_Scalar_Susceptibility_Model_v01 cells"]
    centres, values = model.geometry.vertices.array, _data(model)
    assert kinds[model.name] == "PointSetElement" and len(centres) == 15 * 10 * 10
    assert centres[:, 0].max() < E0 + 300.0 and centres[:, 0].min() == pytest.approx(E0 + 10.0)
    assert set(values) == {"susceptibility_si", "sensitivity_doi_index"}
    assert all(len(array) == len(centres) for array in values.values())

    # The 2.5-D section's cells, each hung its depth below the view's terrain as the view hangs
    # the section, with the values and DOI indices the run wrote.
    section = elements["L1 2.5-D IP model cells"]
    points, values = section.geometry.vertices.array, _data(section)
    assert kinds[section.name] == "PointSetElement" and len(points) == 28 * 8
    assert {"chargeability_mv_v", "resistivity_ohm_m", "doi_index", "doi_dc_index"} <= set(values)
    assert all(len(array) == len(points) for array in values.values())
    terrain = SceneRasterTerrain(tmp_path / "terrain.tif", epsg=EPSG, fallback=np.nan)
    hung = terrain(points[:, 0], points[:, 1]) - values["depth_m"]
    assert points[:, 2] == pytest.approx(hung)
    assert points[:, 0].min() == pytest.approx(E0 - 87.5) and points[:, 1] == pytest.approx(N0)
    assert "at most 0.4" in section.description and "run ip-l1" in section.description

    # The samples on the ground with the view's element; one below detection is empty.
    (name,) = [name for name in elements if name.endswith(" samples")]
    samples, values = elements[name], _data(elements[name])
    points = samples.geometry.vertices.array
    assert kinds[name] == "PointSetElement" and len(points) == 4
    assert points[:, 2] == pytest.approx(terrain(points[:, 0], points[:, 1]))
    assert values["sample_id"].tolist() == ["S0", "S1", "S2", "S3"]
    assert values["Cu_ppm"][:3] == pytest.approx([5.0, 50.0, 500.0])
    assert np.isnan(values["Cu_ppm"][3]) and values["Cu_below_detection"].tolist() == [0, 0, 0, 1]

    # The holes as borehole traces, one segment per step down each, and the outlines draped on
    # the view's terrain.
    holes = elements["Drillholes"]
    assert kinds["Drillholes"] == "LineSetElement" and holes.subtype == "borehole"
    values = _data(holes)
    assert set(values["hole_id"]) == {hole["id"] for hole in page["drillholes"]}
    assert len(values["from_m"]) == len(holes.geometry.segments.array)
    assert values["to_m"].max() <= max(hole["depth_m"] for hole in page["drillholes"])
    assert {"Licence boundary", "Sub-areas", "IP lines", "Trench centre-lines"} <= set(elements)
    lines = elements["IP lines"]
    assert kinds["IP lines"] == "LineSetElement" and set(_data(lines)["label"]) == {"L1"}
    assert lines.geometry.vertices.array[:, 2].min() > 1000.0


def test_an_empty_compressed_surface_writes_no_omf_element():
    # A shell with nothing inside its depth of investigation keeps an empty solid. In
    # meshoptimizer's codecs its encoded text is not empty (the codecs write a header), so a
    # reader must ask for its triangles, not for text: the OMF file refuses an empty surface.
    from mining_pipeline.core.datasets.scientific_scene import (
        compressed_surface,
        encode_display_surface,
    )
    from mining_pipeline.core.spatial.model_surfaces import has_triangles
    from mining_pipeline.products import scene_omf

    triangle = encode_display_surface(
        np.array([[0.0, 0.0, 0.0], [10.0, 0.0, 0.0], [0.0, 10.0, 0.0]]), np.array([[0, 1, 2]])
    )
    empty = compressed_surface(
        encode_display_surface(np.zeros((0, 3)), np.zeros((0, 3), dtype=int))
    )
    assert empty["faces"]
    assert not has_triangles(empty)
    assert has_triangles(compressed_surface(triangle))
    assert not has_triangles(encode_display_surface(np.zeros((0, 3)), np.zeros((0, 3), dtype=int)))
    body = {
        "name": "shell",
        **compressed_surface(triangle),
        "doi_solid": empty,
        "display_shell": empty,
    }

    elements = list(scene_omf._shells([body]))

    assert [element.name for element in elements] == ["shell (whole shell)"]
    cells = elements[0].cells
    assert cells is not None and cells.shape == (1, 3)
