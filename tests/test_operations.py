"""Standalone scientific operations share sealed inputs and phase execution semantics."""

import json
from pathlib import Path

import pandas as pd
import pytest
from pydantic import ValidationError

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.qaqc import Decision
from mining_pipeline.engine.phase_registry import (
    OPERATION_IDS,
    PHASE_SPECS,
    adapter_module,
    scientific_operations,
)
from mining_pipeline.engine.run_context import RunContext
from mining_pipeline.engine.workflows.operations import resolve_operation


def _invocation(work, identifier, document, cfg, register):
    path = work / "operation.json"
    path.write_text(json.dumps(document), encoding="utf8")
    operation = resolve_operation(identifier, path)
    operation.bind_context(cfg, register)
    return operation


def _context(cfg, register, operation):
    return RunContext(cfg, register, run_id="operation-test")


@pytest.mark.parametrize("specification", scientific_operations(), ids=lambda item: item.id)
def test_each_operation_is_declared_in_the_adapter_named_for_it(specification):
    assert specification.phase_id in {phase.id for phase in PHASE_SPECS}
    assert len(specification.input_keys) == len(set(specification.input_keys))
    # The adapter module seeds the operation's code identity, so it must be the one named for it.
    assert specification.module == adapter_module(specification.id)
    assert callable(specification.run)
    assert specification.native_keys is None or specification.native_spec
    # A run-folder input skipped here would bind an unverified folder with no run record.
    run_like = {
        key
        for key in specification.input_keys
        if key == "previous" or key.endswith(("_run", "_runs", "_delivery"))
    }
    assert set(specification.run_folder_inputs) == run_like


def test_every_adapter_module_is_registered():
    from mining_pipeline.engine.workflows import adapters

    folder = Path(adapters.__file__).parent
    files = {path.stem for path in folder.glob("*.py") if not path.stem.startswith("_")}
    assert files == {adapter_module(item).rsplit(".", 1)[1] for item in OPERATION_IDS}


def test_one_operation_is_looked_up_without_importing_the_others():
    import subprocess
    import sys

    code = (
        "import sys; from mining_pipeline.engine import phase_registry as r; "
        "r.operation_spec('pxrf.process'); "
        "print(sorted(m for m in sys.modules if '.adapters.' in m))"
    )
    loaded = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout
    assert loaded.strip() == "['mining_pipeline.engine.workflows.adapters.pxrf_process']"


def _borrowed_run(operation, ctx, output):
    return {}


def test_an_adapter_must_define_the_run_it_declares(monkeypatch):
    """The run function's module seeds the code identity, so it must be the adapter itself."""

    import sys
    from types import ModuleType

    from mining_pipeline.engine import phase_registry
    from mining_pipeline.engine.workflows.operation_support import ScientificOperation

    fake = ModuleType(adapter_module("test.borrowed"))
    vars(fake)["OPERATION"] = ScientificOperation(
        id="test.borrowed", phase_id="11", run=_borrowed_run
    )
    monkeypatch.setitem(sys.modules, fake.__name__, fake)
    monkeypatch.setattr(phase_registry, "OPERATION_IDS", (*OPERATION_IDS, "test.borrowed"))
    with pytest.raises(RuntimeError, match="not its adapter"):
        phase_registry.operation_spec("test.borrowed")


def test_an_operations_code_identity_covers_the_code_its_adapter_calls():
    """No hand-kept list of modules: the adapter's own imports give the identity's closure."""

    from mining_pipeline.core.datasets.code_identity import static_dependency_records
    from mining_pipeline.engine.phase_registry import operation_spec

    def covered(operation_id):
        seeds = ["mining_pipeline.engine.workflows.operations", operation_spec(operation_id).module]
        return {record.module for record in static_dependency_records(seeds)}

    assert {
        "mining_pipeline.products.drill_package_structure",
        "mining_pipeline.core.drilling.structure_map",
    } <= covered("drilling.package")
    assert "mining_pipeline.core.magnetics.processing" in covered("magnetics.process")
    assert "mining_pipeline.core.radiometrics.fsa_operator" in covered("radiometrics.process")
    assert "mining_pipeline.products.terrain" in covered("terrain.process")
    assert "mining_pipeline.engine.workflows.magnetics" not in covered("drilling.package")


def test_operation_invocation_rejects_ignored_inputs_and_fields(project, monkeypatch):
    from tests.helpers.runs import LITERAL_WORKFLOW, register_literal_operation

    cfg, register, work = project
    register_literal_operation(monkeypatch)
    with pytest.raises(ValidationError, match="Extra inputs"):
        _invocation(work, LITERAL_WORKFLOW, {"render": True}, cfg, register)
    with pytest.raises(ValueError, match="unknown inputs"):
        _invocation(work, LITERAL_WORKFLOW, {"inputs": {"source": "wrong"}}, cfg, register)
    for retired in ("magnetics.retired-report", "ip.plan"):
        with pytest.raises(ValueError, match="unknown scientific workflow"):
            _invocation(work, retired, {}, cfg, register)
    with pytest.raises(ValueError, match="requires source_spec"):
        _invocation(work, "drilling.calculate", {}, cfg, register)


def test_native_specification_paths_resolve_against_the_specification(project):
    cfg, register, work = project
    native_dir = work / "native"
    native_dir.mkdir()
    boundary, analysis, scene = (
        native_dir / "boundary.gpkg",
        work / "analysis.gpkg",
        native_dir / "scene.hdf",
    )
    for path in (boundary, analysis, scene):
        path.write_bytes(b"declared input")
    native = native_dir / "mapping.json"
    native.write_text(
        json.dumps(
            {
                "boundary": "boundary.gpkg",
                "analysis_boundary": "../analysis.gpkg",
                "scenes": [{"id": "A", "path": "scene.hdf"}],
            }
        )
    )
    operation = _invocation(
        work,
        "interpretation.geological-mapping",
        {"source_spec": "native/mapping.json"},
        cfg,
        register,
    )
    assert {item.path for item in operation.input_candidates()} == {
        operation.spec_path,
        native,
        boundary,
        analysis,
        scene,
    }


def test_an_operation_computes_with_records_and_copies_the_bytes_it_read(project, monkeypatch):
    """Files edited after the operation read them change nothing it computes, binds or copies
    (REP-07); the input snapshot refuses the edit before a run starts."""

    import hashlib

    from tests.helpers.runs import LITERAL_WORKFLOW, register_literal_operation

    cfg, register, work = project
    seen = []

    def record(operation, ctx, output):
        seen.append(dict(operation.native_specification()))
        output.mkdir(parents=True, exist_ok=True)
        (output / "result.txt").write_text("done", encoding="utf8")
        return {}

    register_literal_operation(monkeypatch, run=record)
    native = work / "native.json"
    native.write_text(json.dumps({"cutoff": 1}), encoding="utf8")
    spec = work / "operation.json"
    spec.write_text(json.dumps({"source_spec": native.name}), encoding="utf8")
    declared = {path: path.read_bytes() for path in (spec, native)}
    operation = resolve_operation(LITERAL_WORKFLOW, spec)
    operation.bind_context(cfg, register)
    spec.write_text(json.dumps({"source_spec": native.name, "parameters": {}}), encoding="utf8")
    native.write_text(json.dumps({"cutoff": 2}), encoding="utf8")

    result = operation.run(_context(cfg, register, operation))

    output = {path.name: path for path in result.outputs}
    assert seen == [{"cutoff": 1}]
    assert output["Operation_Invocation.json"].read_bytes() == declared[spec]
    assert output["Operation_Native_Spec.json"].read_bytes() == declared[native]
    recorded = json.loads(output["Operation_Spec.json"].read_text(encoding="utf8"))
    assert recorded["spec_sha256"] == hashlib.sha256(declared[spec]).hexdigest()
    assert recorded["native_source"]["specification"] == {"cutoff": 1}


def test_a_trenches_run_takes_the_previous_runs_stages_but_its_variants(project, monkeypatch):
    """A run of the trenches stage alone trenches an earlier run again from the layer it stored:
    every stage folder of it but its sensitivity variants is copied in as an input, and no
    geology is reused, since no stage before the trenches runs."""

    from mining_pipeline.engine.workflows import drill_calculation, drill_targeting

    cfg, register, work = project
    previous = work / "previous-targeting"
    for stage, name in (
        ("02_geology", "Geology_Classes.npz"),
        ("05_targets", "Target_Model.npz"),
        ("06_designs", "Trench_Layer.npz"),
        ("08_sensitivity", "Sensitivity_Summary.csv"),
    ):
        (previous / stage).mkdir(parents=True)
        (previous / stage / name).write_bytes(stage.encode())
    native = work / "design.json"
    native.write_text("{}")

    def execute(spec, output, *, stages):
        assert stages == ["trenches"]
        assert (output / "06_designs" / "Trench_Layer.npz").read_bytes() == b"06_designs"
        assert (output / "05_targets" / "Target_Model.npz").is_file()
        assert (output / "02_geology" / "Geology_Classes.npz").is_file()
        assert not (output / "08_sensitivity").exists()
        (output / "Targeting_Run.json").write_text(json.dumps({"stages": stages}))
        return {}

    monkeypatch.setattr(drill_calculation, "execute", execute)
    monkeypatch.setattr(drill_targeting, "source_paths", lambda spec, base: [])
    operation = _invocation(
        work,
        "drilling.calculate",
        {
            "source_spec": native.name,
            "inputs": {"previous": str(previous)},
            "parameters": {"stages": ["trenches"]},
        },
        cfg,
        register,
    )
    result = operation.run(_context(cfg, register, operation))
    assert result.facts["copied_input_files"] == 3


def _sealed_geology_run(monkeypatch, cfg, register, work, run_id="prior-geology"):
    """A sealed run whose phase 11 holds a geology stage folder, as a drill calculation leaves
    it; the literal operation stands in for the calculation only while the run is made."""

    from mining_pipeline.engine.run_context import PhaseResult
    from mining_pipeline.pipeline import run_pipeline
    from tests.helpers.runs import LITERAL_WORKFLOW, literal_operation

    def write(operation, ctx):
        science = ctx.phase_dir(operation.id) / "scientific"
        (science / "02_geology").mkdir(parents=True)
        (science / "02_geology" / "Geology_Ensemble.bin").write_bytes(b"frozen ensemble")
        (science / "Targeting_Run.json").write_text("{}")
        outputs = sorted(path for path in science.rglob("*") if path.is_file())
        return PhaseResult(operation.id, outputs=outputs)

    with monkeypatch.context() as patch:
        spec = literal_operation(patch, work, write, phase_id="11", name="prior-geology")
        run_pipeline(cfg, register, workflow=LITERAL_WORKFLOW, spec=spec, run_id=run_id)
    return cfg.runs_root / run_id


def test_geology_reuse_reads_only_a_verified_copy_of_a_sealed_run(project, monkeypatch):
    from mining_pipeline.engine.workflows import drill_calculation, drill_targeting

    cfg, register, work = project
    run = _sealed_geology_run(monkeypatch, cfg, register, work)
    ensemble = run / "phases" / "11" / "scientific" / "02_geology" / "Geology_Ensemble.bin"
    native = work / "design.json"
    native.write_text("{}")
    before = {path: path.read_bytes() for path in run.rglob("*") if path.is_file()}

    def execute(spec, output, *, reuse, reused_from, seed):
        assert reuse == ("geology",) and seed == 7
        # The geology summary keeps the record of the sealed run the models came from.
        assert reused_from["run_id"] == "prior-geology" and reused_from["phase_id"] == "11"
        copied = output / "02_geology" / ensemble.name
        assert copied != ensemble and copied.read_bytes() == b"frozen ensemble"
        assert not (output / "Targeting_Run.json").exists()
        (output / "Targeting_Run.json").write_text(json.dumps({"designs": 1}))
        return {"designs": 1}

    monkeypatch.setattr(drill_calculation, "execute", execute)
    monkeypatch.setattr(drill_targeting, "source_paths", lambda spec, base: [])
    operation = _invocation(
        work,
        "drilling.calculate",
        {
            "source_spec": native.name,
            "inputs": {"previous": "prior-geology"},
            "parameters": {"seed": 7},
        },
        cfg,
        register,
    )
    assert ensemble in {item.path for item in operation.input_candidates()}
    result = operation.run(_context(cfg, register, operation))
    assert result.facts["copied_input_files"] == 1
    # The facts name the run, which keeps it from runs prune while this run is kept.
    assert result.facts["sealed_run_inputs"]["previous"]["run_id"] == "prior-geology"
    assert {path: path.read_bytes() for path in run.rglob("*") if path.is_file()} == before


def test_geology_is_reused_only_from_a_sealed_run_given_as_previous(project, monkeypatch):
    from mining_pipeline.engine.workflows import drill_calculation, drill_targeting

    cfg, register, work = project
    previous = work / "previous-targeting"
    (previous / "02_geology").mkdir(parents=True)
    (previous / "02_geology" / "Geology_Ensemble.bin").write_bytes(b"unsealed ensemble")
    native = work / "design.json"
    native.write_text("{}")
    monkeypatch.setattr(drill_calculation, "execute", lambda *_, **__: pytest.fail("ran"))
    monkeypatch.setattr(drill_targeting, "source_paths", lambda spec, base: [])

    def run(document):
        operation = _invocation(work, "drilling.calculate", document, cfg, register)
        return operation.run(_context(cfg, register, operation))

    with pytest.raises(ValueError, match="which is no sealed run"):
        run({"source_spec": native.name, "inputs": {"previous": str(previous)}})
    # Reuse is declared by previous alone, never by a parameter that could name any run.
    for parameters in ({"reuse": ["geology"]}, {"reused_from": {"run_id": "elsewhere"}}):
        with pytest.raises(ValueError, match="is not a parameter"):
            run({"source_spec": native.name, "parameters": parameters})


def test_a_package_binds_the_run_it_draws_and_the_models_its_specification_names(
    project, monkeypatch
):
    from mining_pipeline.engine.workflows import drill_package

    cfg, register, work = project
    run = work / "drill-run"
    run.mkdir()
    (run / "Target_Model.npz").write_bytes(b"targets")
    model = work / "section_Model_v01.parquet"
    model.write_bytes(b"ip section")
    native = work / "design.json"
    native.write_text(json.dumps({"epsg": 32649}))
    magnetics = work / "magnetics-run"
    magnetics.mkdir()
    (magnetics / "Magnetic_Merged_tilt_derivative_v01.tif").write_bytes(b"tilt")
    # The governance records the package's Sources read are bound with the run, the copies of
    # superseded register versions left out.
    governance = work / "governance"
    (governance / "Previous register versions").mkdir(parents=True)
    (governance / "Inventory.csv").write_text("Source_Tree,Source_Path,Current_Path\n")
    (governance / "Previous register versions" / "Old.csv").write_text("sha256\n")
    calls = {}

    def execute(
        spec,
        drill_run,
        output,
        *,
        trenches,
        trench_tables,
        compare_run,
        magnetics_run,
        terrain_run,
        geology_run,
        value_run,
        satellite_run,
        settings_base,
        **parameters,
    ):
        calls.update(
            drill_run=drill_run,
            compare_run=compare_run,
            structure_runs=(magnetics_run, terrain_run, geology_run),
            value_run=value_run,
            satellite_run=satellite_run,
            settings_base=settings_base,
            parameters=parameters,
        )
        package = output / "package"
        package.mkdir(parents=True, exist_ok=True)
        for name in (".pdf", "_Facts.json", ".gpkg", ".qgz", "_Sources.csv", "_Index.json"):
            (package / f"Area_Drill_Design_Package{name}").write_bytes(b"{}")
        return {"pdf_pages": 1}

    monkeypatch.setattr(drill_package, "execute", execute)
    monkeypatch.setattr(drill_package, "source_paths", lambda spec, base: [model])
    parameters = {
        "area": "Area",
        "archive_root": str(work),
        "provenance": [{"folder": "governance", "root": str(work)}],
    }
    document = {
        "source_spec": native.name,
        "inputs": {"drill_run": str(run), "magnetics_run": str(magnetics)},
        "parameters": parameters,
    }
    operation = _invocation(work, "drilling.package", document, cfg, register)
    candidates = operation.input_candidates()
    bound = {item.path.resolve() for item in candidates}
    tilt = magnetics / "Magnetic_Merged_tilt_derivative_v01.tif"
    assert {(run / "Target_Model.npz").resolve(), model.resolve(), tilt.resolve()} <= bound
    provenance = [item.path.name for item in candidates if item.source_key == "provenance"]
    assert provenance == ["Inventory.csv"]
    operation.run(_context(cfg, register, operation))
    # The package's settings, its sources among them, reach it as given, with the folder their
    # relative paths resolve against: the invocation's.
    assert calls == {
        "drill_run": run,
        "compare_run": None,
        "structure_runs": (magnetics, None, None),
        "value_run": None,
        "satellite_run": None,
        "settings_base": work,
        "parameters": parameters,
    }
    native.write_text(json.dumps({"epsg": 32649, "render": True}))
    with pytest.raises(ValueError, match="no consumer reads"):
        _invocation(work, "drilling.package", document, cfg, register)


def test_an_ip_package_binds_every_run_it_draws_and_refuses_unread_settings(project, monkeypatch):
    from mining_pipeline.engine.phase_registry import operation_spec
    from mining_pipeline.engine.workflows import ip_package

    cfg, register, work = project
    runs = []
    for line in ("L1", "L2"):
        run = work / f"ip-{line}"
        (run / "inversion" / "IP_2D").mkdir(parents=True)
        (run / "inversion" / "IP_2D" / "IP_Collection.json").write_text("{}")
        runs.append(run)
    boundary = work / "licence.gpkg"
    boundary.write_bytes(b"licence")
    native = work / "ip_package.json"
    native.write_text(json.dumps({"project": "P", "epsg": 32649, "boundary": boundary.name}))
    calls = {}

    def execute(spec, output, *, ip_runs, satellite_run):
        calls.update(ip_runs=ip_runs, satellite_run=satellite_run)
        (output / "package").mkdir(parents=True, exist_ok=True)
        for name in (
            "IP_Package.pdf",
            "IP_Package.gpkg",
            "IP_Package.qgz",
            "IP_Package_Sources.csv",
        ):
            (output / "package" / f"P_{name}").write_bytes(b"output")
        for name in ("IP_Package_Facts.json", "IP_Package_Index.json"):
            (output / "package" / f"P_{name}").write_text("{}")
        return {"lines": []}

    monkeypatch.setattr(ip_package, "execute", execute)
    document = {"source_spec": native.name, "inputs": {"ip_runs": [str(run) for run in runs]}}
    operation = _invocation(work, "ip.package", document, cfg, register)
    bound = {item.path.resolve() for item in operation.input_candidates()}
    assert {
        boundary.resolve(),
        *((run / "inversion" / "IP_2D" / "IP_Collection.json").resolve() for run in runs),
    } <= bound
    result = operation.run(_context(cfg, register, operation))
    # The IP package draws the sections alone; it takes no joint 3-D models.
    assert calls == {"ip_runs": runs, "satellite_run": None}
    assert "ip_volume_runs" not in operation_spec("ip.package").input_keys
    volumes = operation_spec("ip.volume-package")
    assert volumes.input_keys == ("ip_runs", "ip_volume_runs", "satellite_run")
    assert all("_IP_3D_Package" in output for output in volumes.required_outputs)
    report = operation.qaqc(_context(cfg, register, operation))
    assert {item.decision for item in report.items} == {Decision.PASS}
    assert result.facts["result"] == {"lines": []}
    with pytest.raises(ValueError, match="settings belong in the native source_spec"):
        _invocation(
            work, "ip.package", {**document, "parameters": {"dpi": 100}}, cfg, register
        ).run(_context(cfg, register, operation))
    native.write_text(json.dumps({"project": "P", "epsg": 32649, "lines": ["L1"]}))
    with pytest.raises(ValueError, match="no consumer reads"):
        _invocation(work, "ip.package", document, cfg, register)


def test_ip_process_binds_and_reads_the_lines_its_specification_declares(project, monkeypatch):
    from types import SimpleNamespace

    from mining_pipeline.core.ip import campaign
    from mining_pipeline.core.magnetics import processing
    from mining_pipeline.engine.workflows.adapters import ip_process
    from mining_pipeline.products import ip as ip_products

    cfg, register, work = project
    folder = work / "raw" / "Line-4"
    folder.mkdir(parents=True)
    for name in ("Line-4.raw", "Line-4-2.raw", "Line-4.csv"):
        (folder / name).write_bytes(b"declared")
    native = work / "ip_lines.json"
    spec = {
        "root": "raw",
        "chargeability": {
            "receiver": "Zonge GDP-32 Mx",
            "window_ms": [450, 1100],
            "unit": "mV/V",
            "basis": "declared",
        },
        "lines": [
            {
                "line_id": "Line-4",
                "receiver_files": ["Line-4/Line-4.raw", "Line-4/Line-4-2.raw"],
                "stations": "Line-4/Line-4.csv",
            }
        ],
    }
    native.write_text(json.dumps(spec))
    calls = {}

    def process(roots, output, **kwargs):
        calls.update(roots=roots, deliveries=kwargs["deliveries"])
        return SimpleNamespace(
            support=None, sections=None, volume=None, dem_path=None, fit_status={}
        )

    monkeypatch.setattr(campaign, "process", process)
    monkeypatch.setattr(campaign, "write_run_inventory", lambda *args, **kwargs: None)
    monkeypatch.setattr(ip_products, "write_delivery", lambda *args, **kwargs: None)
    # The registered boundary and terrain are bound as for any IP run; this project holds none.
    monkeypatch.setattr(processing, "resolve_registered_support_paths", lambda *args: (None, None))
    document = {"source_spec": native.name, "parameters": {"volume_settings": None}}
    operation = _invocation(work, "ip.process", document, cfg, register)
    assert operation.inputs.get("source_roots") is None
    bound = {item.path.resolve() for item in operation.input_candidates()}
    assert {
        (folder / name).resolve() for name in ("Line-4.raw", "Line-4-2.raw", "Line-4.csv")
    } <= bound

    ip_process.OPERATION.run(operation, _context(cfg, register, operation), work / "out")
    (delivery,) = calls["deliveries"]
    assert [path.name for path in delivery.receivers] == ["Line-4.raw", "Line-4-2.raw"]
    assert delivery.chargeability is not None and delivery.chargeability.window_ms == (
        450.0,
        1100.0,
    )
    with pytest.raises(ValueError, match="declared lines or source_roots, not both"):
        both = _invocation(
            work,
            "ip.process",
            {**document, "inputs": {"source_roots": [str(folder)]}},
            cfg,
            register,
        )
        ip_process.OPERATION.run(both, _context(cfg, register, both), work / "out")
    native.write_text(json.dumps({**spec, "stations_crs": 32647}))
    with pytest.raises(ValidationError, match="stations_crs"):
        _invocation(work, "ip.process", document, cfg, register).input_candidates()


def test_mineral_systems_bind_their_runs_and_refuse_unread_settings(project, monkeypatch):
    from mining_pipeline.engine.workflows import mineral_systems

    cfg, register, work = project
    satellite = work / "satellite-run"
    satellite.mkdir()
    (satellite / "Satellite_Evidence.json").write_text("{}")
    native = work / "systems.json"
    native.write_text(
        json.dumps(
            {
                "project": "P",
                "epsg": 32649,
                "boundary": "a.gpkg",
                "library": "l.json",
                "terrain": "dem.tif",
                "detail_areas": [{"name": "Block", "path": "block.gpkg"}],
                "archive_root": "inputs",
                "provenance": [{"folder": "inputs/governance", "root": "inputs"}],
            }
        )
    )
    calls = {}

    def execute(spec, output, *, satellite_run, geology_run):
        calls.update(satellite_run=satellite_run, geology_run=geology_run)
        output.mkdir(parents=True, exist_ok=True)
        (output / "Mineral_Systems.json").write_text("{}")
        return {"systems": {}}

    monkeypatch.setattr(mineral_systems, "execute", execute)
    monkeypatch.setattr(mineral_systems, "source_paths", lambda spec, base: [])
    document = {"source_spec": native.name, "inputs": {"satellite_run": str(satellite)}}
    operation = _invocation(work, "interpretation.mineral-systems", document, cfg, register)
    assert (satellite / "Satellite_Evidence.json").resolve() in {
        item.path.resolve() for item in operation.input_candidates()
    }
    operation.run(_context(cfg, register, operation))
    assert calls == {"satellite_run": satellite, "geology_run": None}
    native.write_text(json.dumps({"project": "P", "epsg": 32649, "score": 1}))
    with pytest.raises(ValueError, match="no consumer reads"):
        _invocation(work, "interpretation.mineral-systems", document, cfg, register)


def test_a_magnetics_package_binds_its_run_and_refuses_unread_settings(project, monkeypatch):
    from mining_pipeline.engine.workflows import magnetics_package
    from mining_pipeline.products.magnetics_package import PackageSpec

    cfg, register, work = project
    run = work / "magnetics-run"
    run.mkdir()
    (run / "SYN_Phase11_Magnetic_Merged_residual_tmi_v01.tif").write_bytes(b"merged grid")
    boundary = work / "licence.gpkg"
    boundary.write_bytes(b"licence")
    governance = work / "governance"
    governance.mkdir()
    (governance / "File_Inventory.csv").write_text("current_path,source_tree\n")
    settings = {
        "project": "P",
        "epsg": 32649,
        "boundary": boundary.name,
        "detail_areas": [{"name": "Block", "path": "missing.gpkg"}],
        "archive_root": str(work),
        "provenance": [{"folder": governance.name, "root": str(work)}],
    }
    assert set(settings) <= set(PackageSpec.model_fields)
    native = work / "magnetics_package.json"
    native.write_text(json.dumps(settings))
    calls = {}

    def execute(spec, magnetics_run, output, *, satellite_run):
        calls.update(spec=spec, magnetics_run=magnetics_run, satellite_run=satellite_run)
        package = output / "package"
        package.mkdir(parents=True, exist_ok=True)
        for name in (".pdf", "_Facts.json", ".gpkg", ".qgz", "_Sources.csv", "_Index.json"):
            (package / f"P_Magnetics_Package{name}").write_bytes(b"written")
        return {"pdf_pages": 1}

    monkeypatch.setattr(magnetics_package, "execute", execute)
    document = {"source_spec": native.name, "inputs": {"magnetics_run": str(run)}}
    operation = _invocation(work, "magnetics.package", document, cfg, register)
    bound = {item.path.resolve() for item in operation.input_candidates()}
    assert {(run / "SYN_Phase11_Magnetic_Merged_residual_tmi_v01.tif").resolve(), boundary} <= bound
    # The governance records the Sources read are bound with the run.
    assert (governance / "File_Inventory.csv").resolve() in bound
    ctx = _context(cfg, register, operation)
    operation.run(ctx)
    assert calls == {"spec": native.resolve(), "magnetics_run": run, "satellite_run": None}
    assert all(item.decision is Decision.PASS for item in operation.qaqc(ctx).items)
    with pytest.raises(ValueError, match="belong in the native source_spec"):
        _invocation(
            work, "magnetics.package", {**document, "parameters": {"dpi": 300}}, cfg, register
        ).run(_context(cfg, register, operation))
    native.write_text(json.dumps({**settings, "render": True}))
    with pytest.raises(ValueError, match="no consumer reads"):
        _invocation(work, "magnetics.package", document, cfg, register)


def test_the_magnetics_package_settings_are_the_keys_the_operation_accepts():
    from mining_pipeline.engine.phase_registry import operation_spec
    from mining_pipeline.products.magnetics_package import PackageSpec

    assert operation_spec("magnetics.package").native_keys == set(PackageSpec.model_fields)


def test_a_licence_project_binds_every_package_it_draws_and_its_outlines(project, monkeypatch):
    from mining_pipeline.engine.phase_registry import operation_spec
    from mining_pipeline.engine.workflows import licence_project
    from mining_pipeline.products.licence_project import LicenceProjectSpec

    assert operation_spec("interpretation.licence-project").native_keys == set(
        LicenceProjectSpec.model_fields
    )
    cfg, register, work = project
    runs = [work / "geochemistry-package", work / "magnetics-package"]
    for run in runs:
        (run / "package").mkdir(parents=True)
        (run / "package" / f"{run.name}.gpkg").write_bytes(b"layers")
    boundary = work / "licence.gpkg"
    boundary.write_bytes(b"licence")
    native = work / "licence_project.json"
    native.write_text(json.dumps({"project": "P", "epsg": 32649, "boundary": boundary.name}))
    calls = {}

    def execute(spec, output, *, package_runs, satellite_run):
        calls.update(spec=spec, package_runs=package_runs, satellite_run=satellite_run)
        folder = output / "project"
        folder.mkdir(parents=True, exist_ok=True)
        for name in (".qgz", "_Facts.json", "_Sources.csv", "_Index.json"):
            (folder / f"P_Licence{name}").write_bytes(b"written")
        return {"layers": 1}

    monkeypatch.setattr(licence_project, "execute", execute)
    document = {"source_spec": native.name, "inputs": {"package_runs": [str(r) for r in runs]}}
    operation = _invocation(work, "interpretation.licence-project", document, cfg, register)
    bound = {item.path.resolve() for item in operation.input_candidates()}
    assert {boundary, *((r / "package" / f"{r.name}.gpkg").resolve() for r in runs)} <= bound
    ctx = _context(cfg, register, operation)
    operation.run(ctx)
    assert calls == {"spec": native.resolve(), "package_runs": runs, "satellite_run": None}
    assert all(item.decision is Decision.PASS for item in operation.qaqc(ctx).items)
    native.write_text(json.dumps({"project": "P", "epsg": 32649, "boundary": "x", "dpi": 300}))
    with pytest.raises(ValueError, match="no consumer reads"):
        _invocation(work, "interpretation.licence-project", document, cfg, register)


def test_design_facts_preserve_qualified_rows_and_explicit_omissions(project, monkeypatch):
    from mining_pipeline.engine.workflows import drill_calculation

    cfg, register, work = project
    native = work / "design.json"
    native.write_text("{}")
    columns = {
        "drill_hole_id": [f"TEST-{index:03}" for index in range(205)],
        "planned_depth_m": [100.0] * 205,
        "decision_use": ["diagnostic_only"] * 205,
    }

    def execute(spec, output, **parameters):
        (output / "06_designs").mkdir(parents=True)
        (output / "05_targets").mkdir()
        pd.DataFrame(columns).to_csv(output / "06_designs" / "Drill_Programme.csv", index=False)
        pd.DataFrame(
            {
                "region_id": ["R01"],
                "kind": ["model_prediction"],
                "uncertainty_basis": ["persistence over realisations"],
            }
        ).to_csv(output / "05_targets" / "Target_Regions.csv", index=False)
        (output / "Targeting_Run.json").write_text(
            json.dumps({"qualification": "Proposed holes; model support is diagnostic only."})
        )
        return {"designs": columns["drill_hole_id"]}

    monkeypatch.setattr(drill_calculation, "execute", execute)
    operation = _invocation(
        work, "drilling.calculate", {"source_spec": "design.json"}, cfg, register
    )
    result = operation.run(_context(cfg, register, operation))
    artifacts = {
        row["path"].rsplit("/", 1)[-1]: row for row in result.facts["result"]["qualified_artifacts"]
    }
    collars = artifacts["Drill_Programme.csv"]["data"]
    assert collars["total_rows"] == 205 and collars["omitted_rows"] == 5
    assert len(collars["rows"]) == 200
    assert collars["rows"][0]["decision_use"] == "diagnostic_only"
    assert artifacts["Target_Regions.csv"]["data"]["rows"][0]["kind"] == "model_prediction"
    output = _context(cfg, register, operation).phase_dir(operation.id) / "scientific"
    assert (output / "Operation_Native_Spec.json").read_bytes() == native.read_bytes()
    recorded = json.loads((output / "Operation_Spec.json").read_text())
    assert recorded["spec_sha256"] == sha256_file(operation.spec_path)
    assert recorded["native_source"]["sha256"] == sha256_file(native)


def test_a_missing_run_folder_is_reported_as_missing_not_as_an_unsafe_run_id(tmp_path):
    """A run-folder input naming a folder that does not exist yet (a run a chain will make) is
    an external path with no run record, which the input inventory then reports as missing;
    it is not refused as an unsafe run id."""

    from mining_pipeline.engine.workflows.operations import _sealed_run_folder

    missing = tmp_path / "elsewhere" / "nkh-x-r1" / "phases" / "11" / "scientific"
    path, record = _sealed_run_folder(str(missing), tmp_path / "runs", tmp_path)
    assert path == missing and record is None
