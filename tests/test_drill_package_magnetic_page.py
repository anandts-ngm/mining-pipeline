"""A long section's susceptibility page draws the area's two models of the magnetic readings,
the scalar susceptibility model above the MVI model's magnetisation amplitude, as the IP pages
pair the 2.5-D and the joint 3-D model: through the shared section renderer, on one colour
scale, each with its own depth of investigation by the one rule and named with its model files
and run (the owner's request of 7 December 2026). An area with no MVI model draws the scalar
model alone in the page's one slot."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from tests.helpers.sheets import collisions, parts_of
from tests.test_drill_package_joint import _run

pytest.importorskip("pyvista")

#: The magnetic run's id, its scope and the elevations above which each model's DOI index
#: admits its cells: the MVI model sees less deep than the scalar one.
RUN, SCOPE = "mag-3d", "block_GROUND_T"
SCALAR_DOI_M, MVI_DOI_M = 850.0, 900.0


def _magnetics(root: Path, *, mvi: bool) -> list[dict]:
    """A finished magnetic run of 25 m cells under the synthetic area, its scalar model 0.02 SI
    above 900 m and 0.001 below and, with ``mvi``, its MVI model's amplitude half of that; each
    model's sensitivity DOI index 0.1 above its own depth of investigation and 0.9 below. Returns
    the specification's ``geophysics.magnetics.models``."""

    import pyvista as pv

    run = root / "runs" / RUN
    scope = run / "phases" / "11" / "scientific" / "inversion" / SCOPE
    scope.mkdir(parents=True)
    (run / "run_manifest.json").write_text("{}", encoding="utf-8")
    (run / "phases" / "11" / "scientific" / "T_residual_tmi_v01.tif").write_bytes(b"")
    grid = pv.ImageData(
        dimensions=(21, 21, 13), spacing=(25.0, 25.0, 25.0), origin=(599950.0, 5399950.0, 700.0)
    ).cast_to_unstructured_grid()
    z = np.asarray(grid.cell_centers().points)[:, 2]
    scalar = grid.copy()
    scalar.cell_data["susceptibility_si"] = np.where(z > 900.0, 0.02, 0.001)
    scalar.cell_data["sensitivity_doi_index"] = np.where(z > SCALAR_DOI_M, 0.1, 0.9)
    scalar.save(scope / f"{SCOPE}_Scalar_Susceptibility_Model_v01.vtu")
    pd.DataFrame({"observed_nt": [1.0]}).to_parquet(
        scope / f"{SCOPE}_Scalar_Data_Residuals_v01.parquet"
    )
    (scope / f"{SCOPE}_Inversion_Metadata_v01.json").write_text("{}", encoding="utf-8")
    pattern = str(scope.parent / "*" / "*_{}_Model_v01.vtu")
    models = [{"pattern": pattern.format("Scalar_Susceptibility"), "quantity": "susceptibility_si"}]
    if mvi:
        vector = grid.copy()
        vector.cell_data["magnetization_amplitude_si"] = np.where(z > 900.0, 0.01, 0.0005)
        vector.cell_data["sensitivity_doi_index"] = np.where(z > MVI_DOI_M, 0.1, 0.9)
        vector.save(scope / f"{SCOPE}_MVI_Sparse_Spherical_Model_v01.vtu")
        models.append(
            {
                "pattern": pattern.format("MVI_Sparse_Spherical"),
                "quantity": "magnetization_amplitude_si",
                "kind": "mvi",
            }
        )
    return models


def _drawn(tmp_path: Path, *, mvi: bool):
    """The synthetic area with the joint model of L1 and L2 and a magnetic run, read and drawn
    as the package draws it up to its pages: its drawing and its long section along L1."""

    from mining_pipeline.core.drilling.package_scene import PackageSettings, load_scene
    from mining_pipeline.products.drill_package_joint import take_joint_models
    from mining_pipeline.products.drill_package_long import long_sections
    from mining_pipeline.products.drill_package_sections import (
        build_norms,
        prepare_drawing,
        section_for,
        take_section_magnetics,
    )

    spec, run = _run(tmp_path, joint=True)
    written = json.loads(spec.read_text(encoding="utf-8"))
    written["geophysics"]["magnetics"] = {
        "models": _magnetics(tmp_path / "mag", mvi=mvi),
        "doi_threshold": 0.2,
    }
    for path in (spec, run / "Operation_Native_Spec.json"):
        path.write_text(json.dumps(written), encoding="utf-8")
    settings = PackageSettings(area="Test", declination_date="2026-10-28")
    S = load_scene(spec, run, settings, tmp_path / "cache")
    D = prepare_drawing(S)
    sections = [section_for(D, d) for d in S.designs]
    longs = long_sections(D)
    take_section_magnetics(D, sections, [ls.sec for ls in longs])
    take_joint_models(D, sections, longs)
    build_norms(D, [*sections, *(ls.sec for ls in longs)])
    (along,) = [ls for ls in longs if ls.name == "L1"]
    return spec, D, along


def _modelled(sec, field: str) -> np.ndarray:
    """The section's columns its magnetic models reach."""

    return np.isfinite(sec.fine[field]).any(axis=0)


def test_the_susceptibility_page_draws_the_scalar_model_above_the_mvi_amplitude(
    tmp_path, monkeypatch
):
    import matplotlib.pyplot as plt

    from mining_pipeline.products import section_panel
    from mining_pipeline.products.drill_package_long import long_section_figure

    spec, D, along = _drawn(tmp_path, mvi=True)
    # The page lies as the section's IP pages of two panels (the 2.5-D and the joint model) do.
    assert along.views["chi"] == along.views[2]
    sec = along.sec
    # Each model is drawn from its own cells and judged by its own DOI index by the one rule.
    columns = _modelled(sec, "chi")
    assert columns.any() and np.array_equal(columns, _modelled(sec, "mvi"))
    assert np.nanmax(sec.fine["mvi"]) == pytest.approx(0.01)
    assert np.nanmax(sec.fine["chi"]) == pytest.approx(0.02)
    assert sec.fine["line:mag_doi"][columns] == pytest.approx(SCALAR_DOI_M, abs=3.0)
    assert sec.fine["line:mvi_doi"][columns] == pytest.approx(MVI_DOI_M, abs=3.0)

    drawn = []

    def recording(axes, panel, *, limits):
        drawn.append(panel)
        return drawing(axes, panel, limits=limits)

    drawing = section_panel.draw
    monkeypatch.setattr(section_panel, "draw", recording)
    fig = long_section_figure(D, along, "chi")
    scalar, vector = drawn
    # One colour scale, the scalar model's, for both.
    assert scalar.scale == vector.scale == D.norms["chi"]
    assert np.array_equal(scalar.doi, sec.fine["line:mag_doi"], equal_nan=True)
    assert np.array_equal(vector.doi, sec.fine["line:mvi_doi"], equal_nan=True)
    panels = [ax for ax in fig.axes if ax.get_title(loc="left")[:3] in ("a. ", "b. ")]
    top, bottom = panels
    a, b = (ax.get_title(loc="left").replace("\n", " ") for ax in panels)
    assert a.startswith("a. Magnetic susceptibility (SI, linear 0-")
    assert f"{SCOPE}_Scalar_Susceptibility_Model_v01.vtu of run {RUN}" in a
    assert b.startswith("b. Magnetisation amplitude, the effective susceptibility")
    assert f"{SCOPE}_MVI_Sparse_Spherical_Model_v01.vtu of run {RUN}" in b
    assert "its own depth of investigation by a.'s rule" in b
    assert top.get_xlim() == bottom.get_xlim() and top.get_ylim() == bottom.get_ylim()
    assert top.get_position().y0 > bottom.get_position().y1
    size = fig.get_size_inches()
    for ax in panels:
        box = ax.get_position()
        (x0, x1), (z0, z1) = ax.get_xlim(), ax.get_ylim()
        assert (x1 - x0) / (box.width * size[0]) == pytest.approx(
            (z1 - z0) / (box.height * size[1]), rel=1e-6
        )
    assert "scalar 3-D model above the MVI model's magnetisation amplitude" in (
        fig.texts[0].get_text()
    )
    assert collisions(parts_of(fig)) == []
    plt.close(fig)


def test_an_area_without_an_mvi_model_draws_its_scalar_model_alone(tmp_path):
    import matplotlib.pyplot as plt

    from mining_pipeline.products.drill_package_long import long_section_figure, long_slots

    _, D, along = _drawn(tmp_path, mvi=False)
    ((slot, _),) = along.views["chi"]
    assert slot == long_slots(1)[0]
    assert "mvi" not in along.sec.fine
    fig = long_section_figure(D, along, "chi")
    (panel,) = [ax for ax in fig.axes if ax.get_title(loc="left").startswith("Magnetic")]
    assert f"of run {RUN}" in panel.get_title(loc="left").replace("\n", " ")
    assert "magnetic susceptibility, scalar 3-D model," in fig.texts[0].get_text()
    plt.close(fig)


def test_the_package_binds_both_magnetic_models_and_not_the_run_s_grid(tmp_path):
    """The package's lineage holds each scalar and MVI model it draws, and the scalar model's
    readings and inversion record its hole data copy; not the run's gridded field, which no
    page draws."""

    from mining_pipeline.engine.workflows.drill_package import source_paths

    models = _magnetics(tmp_path / "mag", mvi=True)
    found = {
        path.name
        for path in source_paths({"geophysics": {"magnetics": {"models": models}}}, tmp_path)
    }
    assert found == {
        f"{SCOPE}_Scalar_Susceptibility_Model_v01.vtu",
        f"{SCOPE}_MVI_Sparse_Spherical_Model_v01.vtu",
        f"{SCOPE}_Scalar_Data_Residuals_v01.parquet",
        f"{SCOPE}_Inversion_Metadata_v01.json",
    }
