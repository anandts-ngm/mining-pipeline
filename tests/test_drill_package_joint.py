"""A drill design package draws the joint 3-D DC/IP models its specification lists where the
drill calculation reads them: pages of their own along the IP lines, on each line's stretch, and
the IP panels of the sections no 2.5-D line reaches."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.engine.workflows.drill_package import execute
from tests.helpers.ip import ELIGIBLE_SUPPORT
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
                "class_section": {"chargeable_threshold_mv_v": 15.0},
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
    line reaches, draws it in its IP panels beside L2 on the fit's own stretch, and AR-01's
    keeps L1's 2.5-D section where L1's electrode spread reaches it and draws the joint model
    only past it, beside L2."""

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
    assert source.display["charge_norm"] is line.display["charge_norm"]
    assert source.display["rho_norm"] is line.display["rho_norm"]
    sec = joint.sec
    drawn = sec.fine_pick >= 0
    assert drawn.all() and (along.sec.fine_pick >= 0).all()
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
    assert isinstance(filled, JointSource) and filled.lines == ["L2"]
    assert (near.fine_pick >= 0).any()
    lo, hi = filled.display["charge_norm"].vmin, filled.display["charge_norm"].vmax
    assert 5.0 <= lo < hi <= 30.0
    assert "L2" in near.ip_words["note"] and "joint 3-D ip-3d" in near.ip_words["charge"]
    # AR-01's section lies along L1's 2.5-D section, which it keeps inside L1's spread.
    along_l1 = sections["AR-01"]
    assert along_l1.ip_sources == [*S.ip_lines, filled]
    east = np.asarray(along_l1.plane.xy(along_l1.fxs)[0], float)
    drawn = {k: east[along_l1.fine_pick == k] for k in (0, 1)}
    assert drawn[0].max() < drawn[1].min() and drawn[1].min() >= L2_EAST - 50.0 - 2.5


def test_a_package_with_a_joint_model_adds_its_pages_and_one_without_is_unchanged(tmp_path):
    """The joint pages follow L1's own pages of each quantity, in the PDF, the index, the facts
    and the Methods; the package of the same run without the joint model draws its 2.5-D pages
    as they were, and says nothing of a joint model."""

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
    assert longs == [
        f"{stem}_Chargeability.png",
        f"{stem}_Chargeability_Joint_3D.png",
        f"{stem}_Resistivity.png",
        f"{stem}_Resistivity_Joint_3D.png",
        f"{stem}_Susceptibility.png",
    ]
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
        f"{stem}_{quantity}.png" for quantity in ("Chargeability", "Resistivity", "Susceptibility")
    ]
    assert not any("Joint 3-D" in statement for statement in plain["methods"])
    for name in (f"{stem}_Chargeability.png", f"{stem}_Resistivity.png"):
        assert (out_joint / "package" / name).read_bytes() == (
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
