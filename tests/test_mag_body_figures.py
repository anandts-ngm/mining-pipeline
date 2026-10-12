"""Body dimension figures travel in the campaign's figure bundle and so reach the run report."""

from __future__ import annotations

import json

import numpy as np
from pypdf import PdfReader

from mining_pipeline.products.inversion_figures import write_campaign_figures
from mining_pipeline.products.scientific_report import write_run_report

EPSG = 32649
PREFIX = "Test"


def _block(root):
    """One flown block whose scalar and MVI models share a mesh holding one magnetic body."""

    import pyvista as pv

    scope = root / "inversion" / "block_MAG_B01"
    scope.mkdir(parents=True)
    grid = pv.ImageData(
        dimensions=(11, 11, 7), spacing=(25.0, 25.0, 25.0), origin=(600_000.0, 5_000_000.0, 550.0)
    )
    centres = np.asarray(grid.cell_centers().points, dtype=float)
    i, j, k = (np.floor((centres[:, a] - grid.origin[a]) / 25.0).astype(int) for a in range(3))
    hot = (i >= 3) & (i < 7) & (j >= 2) & (j < 8) & (k >= 2) & (k < 5)
    background = 1e-4 * np.arange(len(centres)) / len(centres)
    for name, quantity, value in (
        ("Scalar_Susceptibility_Model", "susceptibility_si", 0.05),
        ("MVI_Sparse_Spherical_Model", "magnetization_amplitude_a_per_m", 2.0),
    ):
        model = grid.copy()
        values = value / 20.0 + background
        values[hot] = value + background[hot]
        model.cell_data[quantity] = values
        model.cell_data["depth_below_surface_m"] = 725.0 - centres[:, 2]
        model.cell_data["sensitivity"] = np.ones(len(centres))
        model.cell_data["doi_index"] = np.full(len(centres), 0.1)
        model.cast_to_unstructured_grid().save(str(scope / f"block_MAG_B01_{name}_v01.vtu"))
    (scope / "block_MAG_B01_Inversion_Metadata_v01.json").write_text(
        json.dumps(
            {
                "mesh": {"depth_core_m": 250.0},
                "depth_of_investigation": {"status": "ESTIMATED", "threshold": 0.2},
                "model_quality": {
                    "scalar": {"status": "FIT_TARGET_REACHED"},
                    "mvi": {"status": "FIT_TARGET_REACHED"},
                },
                "scalar_assumption": "induced magnetization parallel to IGRF-14",
            }
        ),
        encoding="utf-8",
    )


def test_each_mvi_body_gets_a_dimension_page_in_the_report(tmp_path):
    root = tmp_path / "campaign"
    _block(root)
    outputs = write_campaign_figures(
        root,
        PREFIX,
        epsg=EPSG,
        grids={},
        transform=None,
        section_lines=(),
        terrain_of=lambda e, n: np.full(np.shape(e), 725.0),
        boundary=None,
        lines=None,
        anomalies=None,
    )
    bundle = root / f"{PREFIX}_Scientific_Figures.json"
    assert bundle in outputs
    document = json.loads(bundle.read_text(encoding="utf-8"))
    body_pages = [page for page in document["pages"] if "Body B01-MVI-" in page["content"]]
    assert body_pages and all("Body" in page["images"] for page in body_pages)
    assert not any("-SCALAR-" in page["content"] for page in document["pages"])
    assert any("body dimension figure" in item for item in document["qualifications"])
    assert any("not that rock crops out" in item for item in document["qualifications"])

    report = write_run_report(
        root / "report.pdf",
        project_name="Body figures",
        run_id="body-figures",
        epsg=EPSG,
        phases=[],
        artifacts=[{"path": bundle.name, "role": "scientific_figures"}],
    )
    text = " ".join(" ".join(page.extract_text().split()) for page in PdfReader(report).pages)
    assert "Body B01-MVI-01" in text
    assert "Decision use" in text
