"""A drill design package draws the joint 3-D DC/IP models its specification lists where the
drill calculation reads them: panels of their own on the IP lines' long sections, on each line's
stretch, and a hole section's IP panels wherever a model holds the section's plane."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.engine.workflows.drill_package import execute
from tests.helpers.ip import ELIGIBLE_SUPPORT
from tests.helpers.sheets import collisions, parts_of
from tests.test_drill_package import _synthetic_run

pytest.importorskip("pyvista")

#: L1 runs east along northing 5400250 from 600000 to 600180 m, the 2.5-D line beside AR-01; L2,
#: inverted only in the joint model, runs north along easting 600250, under AR-02.
L1_NORTH, L1_END = 5_400_250.0, 180.0
L2_EAST, L2_END = 600_250.0, 400.0


def _terrain(east) -> np.ndarray:
    """The synthetic run's ground: 1000 m rising 1 m per 100 m east."""

    return 1000.0 + 0.01 * (np.asarray(east, float) - 600000.0)


def _section(folder: Path, support=ELIGIBLE_SUPPORT) -> Path:
    """L1's 2.5-D model: 20 m cells to 200 m deep under its electrodes, chargeability rising
    along the line, resolved above 150 m deep, its run recording the decision state
    ``support``."""

    folder.mkdir(parents=True)
    along, depth = (
        values.ravel()
        for values in np.meshgrid(np.arange(10.0, 180.0, 20.0), np.arange(10.0, 200.0, 20.0))
    )
    pd.DataFrame(
        {
            "line_id": "L1",
            "along_m": along,
            "easting": 600000.0 + along,
            "northing": L1_NORTH,
            "in_core": True,
            "depth_m": depth,
            "elevation_m": _terrain(600000.0 + along) - depth,
            "cell_m": 20.0,
            "chargeability_mv_v": 10.0 + 0.1 * along,
            "resistivity_ohm_m": 300.0 + along,
            "metal_factor": 0.0,
            "doi_index": np.where(depth < 150.0, 0.1, 0.9),
            "doi_ip_index": np.where(depth < 150.0, 0.1, 0.9),
            "doi_dc_index": np.where(depth < 150.0, 0.1, 0.9),
        }
    ).to_parquet(folder / "L1_Model_v01.parquet")
    electrodes = np.arange(0.0, L1_END + 1.0, 20.0)
    pd.DataFrame(
        {
            "x_a": electrodes[:-2],
            "x_m": electrodes[1:-1],
            "x_n": electrodes[2:],
            "x_b": 99999.99,
            "remote_b": True,
            "remote_n": False,
            "use_ip": True,
        }
    ).to_parquet(folder / "L1_Data_v01.parquet")
    (folder / "L1_Metadata_v01.json").write_text(
        json.dumps(
            {
                "class_section": {
                    "chargeable_threshold_mv_v": 15.0,
                    "weakly_chargeable_threshold_mv_v": 7.5,
                },
                "model_support": support,
            }
        ),
        encoding="utf-8",
    )
    return folder / "L1_Model_v01.parquet"


def _readings(line_id: str, chainage: np.ndarray, east, north) -> pd.DataFrame:
    """Pole-dipole readings along a line, electrodes at ``chainage`` standing at (``east``,
    ``north``), the remote current electrode left out of every footprint."""

    rows = []
    for a, m, n in zip(chainage[:-2], chainage[1:-1], chainage[2:], strict=True):
        rows.append(
            {
                "line_id": line_id,
                "use_ip": True,
                "remote_b": True,
                "remote_n": False,
                **{f"x_{end}": x for end, x in (("a", a), ("b", 99999.99), ("m", m), ("n", n))},
                **{f"e_{end}": east(x) for end, x in (("a", a), ("b", 0.0), ("m", m), ("n", n))},
                **{f"n_{end}": north(x) for end, x in (("a", a), ("b", 0.0), ("m", m), ("n", n))},
            }
        )
    return pd.DataFrame(rows)


def _joint(root: Path, weak: float | None = None) -> Path:
    """A finished joint 3-D run of L1 and L2: 25 m cells holding 30 mV/V and 1,000 ohm m above
    900 m, 5 mV/V and 100 ohm m below, resolved (both DOI indices 0.1) above 800 m and not below
    (0.9), its chargeable threshold 17.5 mV/V, all in its verified 3-D collection. ``weak`` is
    the weakly chargeable threshold it records; a run written before 20 November 2026, as by
    default, records none."""

    import pyvista as pv
    import rasterio
    from rasterio.transform import from_origin

    from mining_pipeline.core.datasets.fingerprints import sha256_file

    scope = root / "runs" / "ip-3d" / "phases" / "11" / "scientific" / "inversion" / "IP_3D"
    scope.mkdir(parents=True)
    grid = pv.ImageData(
        dimensions=(21, 21, 13), spacing=(25.0, 25.0, 25.0), origin=(599950.0, 5399950.0, 700.0)
    ).cast_to_unstructured_grid()
    z = np.asarray(grid.cell_centers().points)[:, 2]
    grid.cell_data["chargeability_mv_v"] = np.where(z > 900.0, 30.0, 5.0)
    grid.cell_data["resistivity_ohm_m"] = np.where(z > 900.0, 1000.0, 100.0)
    for name in ("sensitivity_doi_ip_index", "sensitivity_doi_dc_index"):
        grid.cell_data[name] = np.where(z > 800.0, 0.1, 0.9)
    grid.cell_data["in_core"] = np.ones(len(z))
    grid.cell_data["resistivity_at_bound"] = np.zeros(len(z))
    grid.cell_data["chargeability_at_bound"] = np.zeros(len(z))
    grid.save(scope / "IP_3D_Chargeability_Model_v01.vtu")
    # Its depth slices, which set the model's one colour stretch (``volume_scale``): 30 mV/V
    # and 1,000 ohm m at 50 m, 5 mV/V and 100 ohm m at 150 m, both resolved, unresolved at 300 m.
    profile = {
        "driver": "GTiff", "width": 20, "height": 20, "count": 1, "dtype": "float32",
        "crs": "EPSG:32649", "transform": from_origin(599950.0, 5400450.0, 25.0, 25.0),
    }  # fmt: skip
    for depth, charge, doi in ((50, 30.0, 0.1), (150, 5.0, 0.1), (300, 5.0, 0.9)):
        for name, value in (
            ("Chargeability", charge),
            ("Resistivity", 1000.0 if charge > 10.0 else 100.0),
            ("DOI_IP", doi),
            ("DOI_DC", doi),
        ):
            with rasterio.open(
                scope / f"IP_3D_{name}_Depth_{depth:03d}m_v01.tif", "w", **profile
            ) as out:
                out.write(np.full((20, 20), value, dtype="float32"), 1)
    pd.concat(
        [
            _readings(
                "L1", np.arange(0.0, L1_END + 1.0, 20.0), lambda x: 600000.0 + x, lambda x: L1_NORTH
            ),
            _readings(
                "L2", np.arange(0.0, L2_END + 1.0, 20.0), lambda x: L2_EAST, lambda x: 5400000.0 + x
            ),
        ],
        ignore_index=True,
    ).to_parquet(scope / "TEST_Phase11_IP_Inversion_3D_Data_v01.parquet")
    (scope / "IP_3D_Inversion_Metadata_v01.json").write_text(
        json.dumps(
            {
                "chargeable_threshold_mv_v": 17.5,
                **({"weakly_chargeable_threshold_mv_v": weak} if weak is not None else {}),
                "depth_of_investigation": {"threshold": 0.4},
                "dc": {"status": "FIT_TARGET_REACHED"},
                "ip": {"status": "FIT_TARGET_REACHED"},
                "model_support": ELIGIBLE_SUPPORT,
            }
        ),
        encoding="utf-8",
    )
    files = {
        path.name: {"bytes": path.stat().st_size, "sha256": sha256_file(path)}
        for path in sorted(scope.iterdir())
    }
    (scope / "IP_Collection.json").write_text(
        json.dumps(
            {
                "version": 1,
                "prefix": "TEST",
                "method": "3D",
                "line_ids": ["L1", "L2"],
                "files": files,
            }
        ),
        encoding="utf-8",
    )
    return scope / "IP_3D_Chargeability_Model_v01.vtu"


def _run(
    tmp_path: Path, *, joint: bool, support=ELIGIBLE_SUPPORT, joint_weak=None, **ip_changes
) -> tuple[Path, Path]:
    """The synthetic drill run, its specification reading L1's 2.5-D section, whose run
    recorded the decision state ``support``, and, with ``joint``, the joint model of L1 and L2,
    recording the weakly chargeable threshold ``joint_weak``; ``ip_changes`` are set in its
    ``geophysics.ip``."""

    tmp_path.mkdir(parents=True, exist_ok=True)
    spec_path, run = _synthetic_run(tmp_path)
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    ip = {
        "section_models": [str(_section(tmp_path / "ip2d" / "runs" / "ip-2d" / "L1", support))],
        "lateral_support_m": 50.0,
        "doi_threshold": 0.4,
        **ip_changes,
    }
    if joint:
        ip["volume_models"] = [str(_joint(tmp_path / "ip3d", joint_weak))]
    spec["geophysics"] = {"ip": ip}
    for path in (spec_path, run / "Operation_Native_Spec.json"):
        path.write_text(json.dumps(spec), encoding="utf-8")
    return spec_path, run


def test_the_joint_model_is_drawn_where_the_calculation_reads_it(tmp_path):
    """Along L1 the joint model's own pages hold its cells, interpolated between their centres,
    on L1's own stretch, its DOI where its resolved cells end; AR-02's section, which no 2.5-D
    line reaches, draws it in its IP panels beside L2 on the fit's own stretch, and AR-01's,
    along L1, draws the joint model wherever it holds the plane, along L1's electrode spread
    and beside L2, keeping L1's 2.5-D section only in the gap between, where the joint model is
    not read; L1 runs along AR-01's plane, so no crossing of it is marked."""

    from mining_pipeline.core.drilling.package_scene import PackageSettings, load_scene
    from mining_pipeline.products.drill_package_joint import JointSource, take_joint_models
    from mining_pipeline.products.drill_package_long import long_sections
    from mining_pipeline.products.drill_package_sections import prepare_drawing, section_for

    spec, run = _run(tmp_path, joint=True)
    settings = PackageSettings(area="Test", declination_date="2026-10-28")
    S = load_scene(spec, run, settings, tmp_path / "cache")
    (model,) = S.joint_models
    assert model.run_id == "ip-3d" and sorted(model.traces) == ["L1", "L2"]
    D = prepare_drawing(S)
    sections = {d["name"]: section_for(D, d) for d in S.designs}
    longs = long_sections(D)
    take_joint_models(D, list(sections.values()), longs)
    (line,) = S.ip_lines
    (along,) = [ls for ls in longs if ls.name == "L1"]
    (joint,) = along.joints
    source = joint.joint
    assert isinstance(source, JointSource) and source.chargeable == 17.5
    # One colour is one value on both pages: the joint page takes L1's own stretch.
    assert source.display["charge_scale"] is line.display["charge_scale"]
    assert source.display["rho_scale"] is line.display["rho_scale"]
    sec = joint.sec
    # The panels run on past L1's ends where the page is wider than the line at its scale; the
    # models are drawn along the line's own stations and nowhere beyond the lateral reach.
    stations = line.line.s
    inside = (sec.fxs >= stations[0]) & (sec.fxs <= stations[-1])
    beyond = (sec.fxs < stations[0] - S.lateral) | (sec.fxs > stations[-1] + S.lateral)
    drawn = sec.fine_pick >= 0
    assert drawn[inside].all() and (along.sec.fine_pick[inside] >= 0).all()
    assert not drawn[beyond].any() and not (along.sec.fine_pick[beyond] >= 0).any()
    column = int(np.argmin(np.abs(sec.fxs - 90.0)))
    charge = sec.fine["chargeability_mv_v_display"][:, column]

    def at(z):
        return charge[int(np.argmin(np.abs(sec.fzs - z)))]

    # At the centres of the cells either side of the step at 900 m the drawing is the cells'
    # own, between them linear; the 2.5-D page keeps the 2.5-D model.
    assert at(912.5) == pytest.approx(30.0) and at(887.5) == pytest.approx(5.0)
    assert at(900.0) == pytest.approx(17.5)
    assert np.nanmax(along.sec.fine["chargeability_mv_v"]) < 30.0
    assert sec.fine["line:doi_ip_index"][column] == pytest.approx(800.0, abs=2.5)

    # AR-02's section runs along L2, 80 m past L1's end: the joint model fills its IP panels.
    near = sections["AR-02"]
    (filled,) = [source for source in near.ip_sources if isinstance(source, JointSource)]
    # The fit is one source for the package: drawn beside L1 on AR-01's section and beside L2
    # on this one.
    assert isinstance(filled, JointSource) and filled.lines == ["L1", "L2"]
    assert (near.fine_pick >= 0).any()
    lo, hi = filled.display["charge_scale"].minimum, filled.display["charge_scale"].maximum
    assert 5.0 <= lo < hi <= 30.0
    assert "L2" in near.ip_words["note"] and "joint 3-D ip-3d" in near.ip_words["charge"]
    # AR-01's section lies along L1: the joint model is drawn over L1's spread and within 50 m
    # of L2, L1's 2.5-D section only between, past L1's end electrode and farther from L2.
    along_l1 = sections["AR-01"]
    assert along_l1.ip_sources == [*S.ip_lines, filled]
    east = np.asarray(along_l1.plane.xy(along_l1.fxs)[0], float)
    drawn = {k: east[along_l1.fine_pick == k] for k in (0, 1)}
    assert len(drawn[0]) and len(drawn[1])
    assert drawn[0].min() > 600000.0 + L1_END and drawn[0].max() < L2_EAST - 50.0
    assert ((drawn[1] <= 600000.0 + L1_END) | (drawn[1] >= L2_EAST - 50.0)).all()
    assert drawn[1].min() < 600000.0 + L1_END - 100.0
    assert along_l1.crossings == [] and near.crossings == []
    assert "dotted" not in along_l1.ip_words["charge"]
    # Away from one line's own section the fit takes the one stretch its IP 3-D package draws
    # its depth slices on, and says so; its DOI is read at its own run's level.
    from mining_pipeline.products.drill_package_joint import MODEL_STRETCH
    from mining_pipeline.products.ip_section_display import volume_scale

    for quantity, key in (("chargeability", "charge_scale"), ("resistivity", "rho_scale")):
        own = volume_scale(filled.volume, quantity)
        assert (filled.display[key].minimum, filled.display[key].maximum) == (
            own.minimum, own.maximum,
        )  # fmt: skip
    assert filled.stretch == MODEL_STRETCH and source.stretch.startswith("L1's own stretch")
    assert filled.volume.doi_threshold == 0.4


def test_a_crossing_is_keyed_in_the_line_style_it_is_drawn_in():
    """The key's entry of a 2.5-D line crossing a joint model is the dash-dotted vertical the
    panel draws, never a body outline's dots."""

    from types import SimpleNamespace

    import matplotlib.pyplot as plt

    from mining_pipeline.products import section_panel
    from mining_pipeline.products.drill_package_section_marks import crossing_key, draw_crossings

    def dashes(line):
        return line._unscaled_dash_pattern

    figure, axes = plt.subplots()
    axes.set_ylim(0.0, 1.0)
    assert draw_crossings(axes, SimpleNamespace(crossings=[(0.5, "L1")]))  # ty: ignore[invalid-argument-type]
    (drawn,) = axes.lines
    key = crossing_key()
    assert dashes(key) == dashes(drawn) and key.get_linewidth() == drawn.get_linewidth()
    assert dashes(key) != dashes(section_panel.outline_key("body"))
    plt.close(figure)


def test_a_strip_narrower_than_a_cell_between_two_lines_reach_is_drawn_from_the_model():
    """Between two of a joint model's lines farther apart than twice the reach the calculation
    reads neither: a strip narrower than one of the model's core cells is drawn from the model,
    each column from the nearer line's fit, so no sliver of no model splits it; a wider strip, a
    strip between two models' stretches and a model recording no cell size are left alone."""

    from mining_pipeline.core.drilling.package_volumes import JointModel, bridged_columns

    def model(cell: float) -> JointModel:
        return JointModel(Path("m.vtu"), "ip-3d", [], {}, core_cell_m=cell)

    x = np.arange(12) * 2.5
    found = [(0, "L1", None), (0, "L2", None), (1, "L9", None)]
    pick = np.array([0, 0, -1, 1, 1, -1, -1, 1, -1, -1, -1, 2])
    bridged = bridged_columns(pick, found, [model(25.0), model(25.0)], x)
    # One column between L1 and L2, two between L2's stretches: drawn, each from the nearer
    # side. Three columns between L2 and the other model's L9: left alone.
    assert bridged.tolist() == [0, 0, 0, 1, 1, 1, 1, 1, -1, -1, -1, 2]
    assert bridged_columns(pick, found, [model(5.0), model(5.0)], x).tolist() == [
        0, 0, 0, 1, 1, -1, -1, 1, -1, -1, -1, 2,
    ]  # fmt: skip
    assert bridged_columns(pick, found, [model(0.0), model(0.0)], x).tolist() == pick.tolist()


def test_a_joint_model_is_drawn_on_its_line_s_pages_and_named_where_it_is_drawn(tmp_path):
    """The joint model is drawn on L1's own page of each quantity, in the PDF, the index, the
    facts and the Methods; the package of the same run without the joint model draws L1's pages
    with the 2.5-D model alone, and says nothing of a joint model."""

    out_joint, out_plain = tmp_path / "joint", tmp_path / "plain"
    execute(
        *_run(tmp_path / "a", joint=True),
        out_joint,
        area="Test",
        declination_date="2026-10-28",
        dpi=30,
    )
    execute(
        *_run(tmp_path / "b", joint=False),
        out_plain,
        area="Test",
        declination_date="2026-10-28",
        dpi=30,
    )
    joint, plain = (
        json.loads((out / "package" / "Test_Drill_Design_Package_Facts.json").read_text("utf-8"))
        for out in (out_joint, out_plain)
    )
    stem = "Test_Long_Section_L1"
    longs = [page for page in joint["pages"] if page.startswith(stem)]
    # The joint model is drawn on L1's own pages, below the 2.5-D model, not on pages of its own.
    assert longs == [f"{stem}_Chargeability.png", f"{stem}_Resistivity.png"]
    assert longs == sorted(longs) and joint["pdf_pages"] == len(joint["pages"])
    index = json.loads(
        (out_joint / "package" / "Test_Drill_Design_Package_Index.json").read_text("utf-8")
    )
    assert set(longs) <= {item["file"] for item in index["outputs"]}
    (record,) = joint["joint_ip_models"]
    assert record["run"] == "ip-3d" and record["fits"][0]["chargeable_mv_v"] == 17.5
    (page,) = record["long_sections"]
    assert page["name"] == "L1" and page["lines"] == ["L1"]
    assert page["charge_stretch_mv_v"] == joint["ip_lines"][0]["charge_stretch_mv_v"]
    assert [item["name"] for item in record["sections"]] == ["AR-01", "AR-02", "D-0003"]
    assert any(
        item["path"].endswith("IP_3D_Chargeability_Model_v01.vtu") and item.get("sha256")
        for item in joint["inputs"]
    )
    assert any(
        statement.startswith("Joint 3-D DC/IP models (ip-3d (L1, L2))")
        for statement in joint["methods"]
    )

    assert plain["joint_ip_models"] == []
    assert [page for page in plain["pages"] if page.startswith(stem)] == [
        f"{stem}_{quantity}.png" for quantity in ("Chargeability", "Resistivity")
    ]
    assert not any("Joint 3-D" in statement for statement in plain["methods"])
    # Without the joint model L1's pages hold its 2.5-D panel alone; with it, the same pages
    # also draw the joint model's panel below it.
    for name in (f"{stem}_Chargeability.png", f"{stem}_Resistivity.png"):
        assert (out_joint / "package" / name).read_bytes() != (
            out_plain / "package" / name
        ).read_bytes(), name
    # The holes' IP panels draw the joint model only where it is listed.
    for name in ("Test_Section_AR-01.png", "Test_Section_AR-02.png"):
        assert (out_joint / "package" / name).read_bytes() != (
            out_plain / "package" / name
        ).read_bytes(), name


def test_the_package_binds_the_joint_model_s_files(tmp_path):
    from mining_pipeline.engine.workflows.drill_package import source_paths

    spec, _run_folder = _run(tmp_path, joint=True)
    found = {path.name for path in source_paths(json.loads(spec.read_text("utf-8")), spec.parent)}
    assert {
        "IP_3D_Chargeability_Model_v01.vtu",
        "IP_3D_Inversion_Metadata_v01.json",
        "TEST_Phase11_IP_Inversion_3D_Data_v01.parquet",
        "IP_Collection.json",
        "L1_Model_v01.parquet",
    } <= found


def test_a_long_section_page_draws_the_joint_model_below_the_2_5_d_model_at_one_scale(tmp_path):
    """L1's chargeability and resistivity pages each hold two panels, the 2.5-D model (a.) above
    the joint 3-D model (b.): one true scale, one stretch of the line, both reaching the section's
    floor, so a hole is at the same place in each (the owner's request of 3 December 2026)."""

    import matplotlib.pyplot as plt

    from mining_pipeline.core.drilling.package_scene import PackageSettings, load_scene
    from mining_pipeline.products.drill_package_joint import take_joint_models
    from mining_pipeline.products.drill_package_long import (
        long_section_figure,
        long_sections,
        panels_of,
    )
    from mining_pipeline.products.drill_package_sections import prepare_drawing, section_for

    spec, run = _run(tmp_path, joint=True)
    settings = PackageSettings(area="Test", declination_date="2026-10-28")
    S = load_scene(spec, run, settings, tmp_path / "cache")
    D = prepare_drawing(S)
    sections = {d["name"]: section_for(D, d) for d in S.designs}
    longs = long_sections(D)
    take_joint_models(D, list(sections.values()), longs)
    (along,) = [ls for ls in longs if ls.name == "L1"]
    assert along.floor is not None
    assert [(p.joint is None, kind) for p, kind in panels_of(D, along, "charge")] == [
        (True, "charge"),
        (False, "charge"),
    ]
    # A joint model holds no susceptibility, and no magnetic model covers the area.
    assert panels_of(D, along, "chi") == []
    for kind, words in (("charge", "Chargeability"), ("rho", "Resistivity")):
        fig = long_section_figure(D, along, kind)
        panels = [ax for ax in fig.axes if ax.get_title(loc="left")[:3] in ("a. ", "b. ")]
        assert [ax.get_title(loc="left")[:3] for ax in panels] == ["a. ", "b. "]
        top, bottom = panels
        assert top.get_title(loc="left").startswith(f"a. {words}")
        assert "joint 3-D" in bottom.get_title(loc="left")
        assert top.get_position().y0 > bottom.get_position().y1
        assert top.get_xlim() == bottom.get_xlim() and top.get_ylim() == bottom.get_ylim()
        # One true scale: the same metres per inch along the line and in elevation, on both.
        size = fig.get_size_inches()
        for ax in panels:
            box = ax.get_position()
            (x0, x1), (z0, z1) = ax.get_xlim(), ax.get_ylim()
            assert (x1 - x0) / (box.width * size[0]) == pytest.approx(
                (z1 - z0) / (box.height * size[1]), rel=1e-6
            )
            assert z0 <= along.floor + 1e-6
        assert "2.5-D model above the joint 3-D model" in fig.texts[0].get_text()
        # Nothing on the page runs into anything else or off the page.
        assert collisions(parts_of(fig)) == []
        plt.close(fig)
    # No magnetic survey covers the area, so the section has no susceptibility page to place.
    assert set(along.views) == {2}
