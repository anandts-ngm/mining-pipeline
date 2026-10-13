"""Isolated IP operations reuse only numerical checkpoints with matching inputs."""

import json
import shutil
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.config import IpSurveyConfig
from mining_pipeline.core.datasets.run_artifacts import sha256_file
from mining_pipeline.core.ip import campaign, inversion
from mining_pipeline.core.ip.inversion_2d import invert_line
from mining_pipeline.core.magnetics import processing
from mining_pipeline.engine.workflows.operations import resolve_operation
from mining_pipeline.phases.base import RunContext
from mining_pipeline.products import ip
from tests.helpers.ip import mixed_readings


@pytest.mark.parametrize("drift", [None, "measurement", "settings"])
def test_ip_operation_reuses_unchanged_lines_and_invalidates_affected_fits(
    project, monkeypatch, drift
):
    cfg, register, work = project
    roots = work / "observations"
    roots.mkdir()
    frames = []
    for line in ("L1", "L2"):
        frame = mixed_readings()
        frame["reading"] = np.arange(1, len(frame) + 1)
        frame["m_mv_v"] = np.nan
        frame["line_id"] = line
        frames.append(frame)
    source = roots / "observations.csv"
    pd.concat(frames, ignore_index=True).to_csv(source, index=False)
    settings = {
        "doi": False,
        "padding_m": 100,
        "min_depth_m": 50,
        "cell_fraction": 0.5,
        "max_iterations": 1,
        "max_cg_iterations": 3,
        "linear_solver": "scipy",
    }
    solved = []
    solve = inversion.solve

    def record_fit(*args, **kwargs):
        solved.append(kwargs["kind"])
        return solve(*args, **kwargs)

    def process(roots, output, *, section_settings, **kwargs):
        output.mkdir(parents=True, exist_ok=True)
        status = {}
        data = pd.read_csv(roots[0] / "observations.csv")
        for line, frame in data.groupby("line_id"):
            line = str(line)
            result = invert_line(
                frame.drop(columns="line_id").reset_index(drop=True),
                np.array([[-200.0, 0.0], [300.0, 0.0]]),
                line_id=line,
                settings=section_settings,
                station_spacing_m=20,
                checkpoint_dir=output / ".ip_cache" / line,
            )
            result.cells.to_parquet(output / f"{line}_Model.parquet", index=False)
            status[line] = result.metadata["dc"]
        return SimpleNamespace(
            support=None, sections=None, volume=None, dem_path=None, fit_status=status
        )

    monkeypatch.setattr(inversion, "solve", record_fit)
    monkeypatch.setattr(campaign, "process", process)
    monkeypatch.setattr(campaign, "write_run_inventory", lambda *a, **kw: None)
    monkeypatch.setattr(ip, "write_delivery", lambda *a, **kw: ())
    monkeypatch.setattr(processing, "resolve_registered_support_paths", lambda *a: (None, None))

    def execute(run_id, *, previous=None):
        declared = cfg.model_copy(
            update={"ip_survey": IpSurveyConfig(inversion_settings=dict(settings))}
        )
        inputs = {"source_roots": [str(roots)]}
        if previous is not None:
            # Operation run-folder inputs refuse unsealed staging folders inside the runs root, so
            # the earlier result is handed over as a delivered copy outside it.
            delivered = work / f"delivered-{run_id}"
            shutil.copytree(previous, delivered)
            inputs["previous_delivery"] = str(delivered)
        invocation = work / f"{run_id}.json"
        invocation.write_text(
            json.dumps({"inputs": inputs, "parameters": {"volume_settings": None}})
        )
        operation = resolve_operation("ip.process", invocation)
        operation.bind_context(declared, register)
        candidates = {item.path for item in operation.input_candidates()}
        assert source in candidates
        if previous is not None:
            assert {path.name for path in previous.rglob("*.npz")} <= {
                path.name for path in candidates if path is not None
            }
        ctx = RunContext(
            declared, register, run_id, run_isolated=True, active_phase_id=operation.id
        )
        result = operation.run(ctx)
        assert operation.qaqc(ctx).passed
        output = ctx.phase_dir(operation.id) / "scientific"
        assert set(output.rglob("*.npz")) <= set(result.outputs)
        return output

    previous = execute("initial-ip")
    assert solved == ["dc", "dc"]
    (previous / "previous-only-interpretation.json").write_text('{"baseline":"frozen"}')
    original = {
        path.relative_to(previous): sha256_file(path)
        for path in previous.rglob("*")
        if path.is_file()
    }
    before = {line: pd.read_parquet(previous / f"{line}_Model.parquet") for line in ("L1", "L2")}
    solved.clear()
    if drift == "measurement":
        data = pd.read_csv(source)
        data.loc[data.line_id.eq("L2"), "r_ohm"] = [1.5, 2.5, 3.5, 4.5]
        data.to_csv(source, index=False)
    elif drift == "settings":
        settings["dc_relative_error"] = 0.06
    output = execute("reused-ip", previous=previous)
    assert not (output / "previous-only-interpretation.json").exists()
    assert len(solved) == {None: 0, "measurement": 1, "settings": 2}[drift]
    if drift != "settings":
        pd.testing.assert_frame_equal(pd.read_parquet(output / "L1_Model.parquet"), before["L1"])
    if drift is None:
        pd.testing.assert_frame_equal(pd.read_parquet(output / "L2_Model.parquet"), before["L2"])
    assert original == {
        path.relative_to(previous): sha256_file(path)
        for path in previous.rglob("*")
        if path.is_file()
    }
