"""A drill calculation's geology stage takes saved geological models in place of building them
only where they are the ones it would build, and computes from them exactly what it computes
from models it built.

One small model is built with GemPy (a granite stock in sandstone, 100 m cells, two jointly
sampled scenarios); every other test reuses a copy of it or is refused one.
"""

from __future__ import annotations

import json
import shutil
from types import SimpleNamespace

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import Point, box

EPSG = 32649
BLOCK = (600_000.0, 5_000_000.0, 601_200.0, 5_001_200.0)
RULES = [
    {"name": "granite", "tokens": ["granite"], "map_codes": ["gJ"]},
    {"name": "sandstone", "tokens": ["sandstone"], "map_codes": ["D2"]},
]
#: The tables later stages read, which a reuse must write with the bytes a build wrote.
STAGE_TABLES = (
    "Geology_Classes.npz",
    "Geology_Scenario_Weights.csv",
    "Geology_Leave_One_Hole_Out.csv",
    "Geology_Logged_Contacts.csv",
)


def _write_map(path, *, stock_x=600_600.0):
    frame = box(599_800.0, 4_999_800.0, 601_400.0, 5_001_400.0)
    stock = Point(stock_x, 5_000_600.0).buffer(260.0, 32)
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"CODE": ["gJ", "D2"], "NAME": ["granite stock", "sandstone"]},
        geometry=[stock, frame.difference(stock)],
        crs=EPSG,
    ).to_file(path, layer="geology", driver="GPKG")
    return path


def _write_terrain(path, elevation=900.0):
    import rasterio
    from rasterio.transform import from_origin

    values = np.full((80, 80), elevation, dtype="float32")
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=80,
        height=80,
        count=1,
        dtype="float32",
        crs=f"EPSG:{EPSG}",
        transform=from_origin(599_000.0, 5_002_000.0, 50.0, 50.0),
        nodata=-9999.0,
    ) as raster:
        raster.write(values, 1)
    return path


def _terrain(path):
    from mining_pipeline.core.terrain.terrain_sampling import terrain_sampler

    return terrain_sampler(path, epsg=EPSG, fallback_elevation=float("nan"))


def _holes(*, b_log=("sandstone", "sandstone")):
    """Hole A, collared just outside the stock, logs sandstone over granite; hole B, in the
    sandstone, logs ``b_log`` over its two halves."""

    from mining_pipeline.core.drilling.hole_evidence import HoleEvidence, class_rules
    from mining_pipeline.core.drilling.positions import HolePosition

    collars = {"A": (600_320.0, 5_000_600.0), "B": (600_150.0, 5_000_150.0)}
    rules = class_rules(RULES)
    index = {rule.name: number for number, rule in enumerate(rules)}
    logs = [("A", 0.0, 40.0, "sandstone"), ("A", 40.0, 160.0, "granite")]
    logs += [("B", 0.0, 80.0, b_log[0]), ("B", 80.0, 160.0, b_log[1])]
    return HoleEvidence(
        records=[
            {
                "position": HolePosition(hole, x, y, 2.0, 2.0, 1.0, 0.0, 90.0, 160.0, None, "t"),
                "role": "recent",
            }
            for hole, (x, y) in collars.items()
        ],
        holes=pd.DataFrame(
            {
                "hole_id": list(collars),
                "easting": [x for x, _ in collars.values()],
                "northing": [y for _, y in collars.values()],
            }
        ),
        classes=pd.DataFrame(
            {
                "hole_id": [hole for hole, *_ in logs],
                "from_m": [start for _, start, _, _ in logs],
                "to_m": [end for _, _, end, _ in logs],
                "class_index": [index[name] for *_, name in logs],
                "class_name": [name for *_, name in logs],
                "source": "test",
                "text": [name for *_, name in logs],
            }
        ),
        analyses=pd.DataFrame(),
        composites=pd.DataFrame(),
        rules=rules,
    )


def _spec(map_path, **settings):
    return {
        "model_prefix": "Reuse",
        "map": {
            "path": str(map_path),
            "layer": "geology",
            "code_column": "CODE",
            "name_column": "NAME",
            "age_tokens": [["J", "Jurassic"], ["D", "Middle Devonian"]],
        },
        "model_settings": {
            "cell_m": 100.0,
            "margin_m": 0.0,
            "depth_m": 200.0,
            "contact_spacing_m": 80.0,
            "orientation_spacing_m": 160.0,
            "scenario_sampling": "joint",
            "scenario_samples": 2,
            "scenario_seed": 11,
            **settings,
        },
        "logged_contacts": {
            "minimum_interval_m": 10.0,
            "maximum_gap_m": 10.0,
            "ignore_classes": [],
            "nugget": 1e-5,
        },
        "likelihood": {
            "sample_step_m": 10.0,
            "correlation_length_m": 10.0,
            "historical_error_rate": 0.2,
            "recent_error_rate": 0.1,
            "position_draws": 4,
            "minimum_ess_fraction": 0.25,
        },
        "effective_sample_size_flag_fraction": 0.5,
    }


def _grid(shape=(12, 12, 3)):
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

    return VoxelGrid(origin=(BLOCK[0], BLOCK[1], 600.0), cell=100.0, shape=shape)


def _ensemble(out, *, spec, terrain_path, holes=None, grid=None, blind=(), reuse=False, **given):
    """The geology stage's ensemble into ``out``, with its notes and its generator's state; the
    terrain is read from ``terrain_path``, which is also its ``terrain_source`` unless given."""

    from mining_pipeline.core.geology.drill_ensemble import geology_ensemble

    notes: list[str] = []
    rng = np.random.default_rng(5)
    geology = geology_ensemble(
        spec,
        holes if holes is not None else _holes(),
        grid if grid is not None else _grid(),
        terrain=_terrain(terrain_path),
        epsg=EPSG,
        out=out,
        resolve=lambda value: value,
        notes=notes,
        rng=rng,
        blind_holes=blind,
        vertical_datum="EGM2008",
        reuse=reuse,
        terrain_source=given.get("terrain_source", terrain_path),
    )
    return geology, notes, rng.bit_generator.state


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """The models built once, and everything the stage computed from them."""

    pytest.importorskip("gempy")
    folder = tmp_path_factory.mktemp("geology-reuse")
    map_path = _write_map(folder / "map.gpkg")
    terrain_path = _write_terrain(folder / "terrain.tif")
    spec = _spec(map_path)
    out = folder / "built" / "02_geology"
    out.mkdir(parents=True)
    geology, notes, state = _ensemble(out, spec=spec, terrain_path=terrain_path)
    return SimpleNamespace(
        folder=folder,
        map_path=map_path,
        terrain_path=terrain_path,
        spec=spec,
        out=out,
        geology=geology,
        notes=notes,
        state=state,
    )


def _copied(built, tmp_path):
    """The built stage folder copied whole, as the run given as previous is copied in."""

    out = tmp_path / "02_geology"
    shutil.copytree(built.out, out)
    return out


def _no_build(monkeypatch):
    from mining_pipeline.core.geology import geological_model

    def refuse(*_, **__):
        raise AssertionError("the geological model was built again")

    monkeypatch.setattr(geological_model, "build_geological_model", refuse)


def test_reused_models_give_the_later_stages_exactly_what_the_build_gave(
    built, tmp_path, monkeypatch
):
    from mining_pipeline.core.geology.model_provenance import bundle_files

    out = _copied(built, tmp_path)
    # A table the earlier run wrote and this one does not is not left to be read as this run's.
    (out / "Geology_Magnetic_Susceptibilities.csv").write_text("left by the earlier run\n")
    _no_build(monkeypatch)

    geology, notes, state = _ensemble(
        out, spec=built.spec, terrain_path=built.terrain_path, reuse=True
    )

    assert sorted(path.name for path in out.iterdir()) == sorted(
        path.name for path in built.out.iterdir()
    )
    manifest = json.loads(next(out.glob("Reuse*_Geological_Model_v01.json")).read_text("utf-8"))
    for name in (*STAGE_TABLES, *bundle_files(manifest)):
        assert (out / name).read_bytes() == (built.out / name).read_bytes(), name
    for key in ("classes", "weights", "log_likelihood"):
        np.testing.assert_array_equal(geology[key], built.geology[key])
    for key in ("holes", "fields", "weighting_applied", "magnetic_log_likelihood"):
        assert geology[key] == built.geology[key]
    pd.testing.assert_frame_equal(geology["table"], built.geology["table"])
    # The same draws were taken from the run's generator and the same notes written, so every
    # later stage draws and reports as it would after a build.
    assert state == built.state
    assert notes == built.notes
    reused, fresh = geology["summary"], built.geology["summary"]
    record, made = reused.pop("geological_model"), fresh["geological_model"]
    assert {k: v for k, v in reused.items() if k != "model_manifest"} == {
        k: v for k, v in fresh.items() if k not in ("model_manifest", "geological_model")
    }
    assert record["reused"] and not made["reused"]
    for key in ("requested_inputs_fingerprint", "requested_inputs", "manifest", "files"):
        assert record[key] == made[key]


def test_a_run_without_reuse_builds_its_models_and_records_what_they_are_built_from(
    built, tmp_path, monkeypatch
):
    from mining_pipeline.core.geology import geological_model

    given = {}

    class Built(Exception):
        pass

    def build(*_, requested_inputs, **__):
        given["requested_inputs"] = requested_inputs
        raise Built

    monkeypatch.setattr(geological_model, "build_geological_model", build)
    # Saved models in the folder are not reused unless the run declares it.
    with pytest.raises(Built):
        _ensemble(_copied(built, tmp_path), spec=built.spec, terrain_path=built.terrain_path)
    path = next(built.out.glob("Reuse*_Geological_Model_v01.json"))
    recorded = json.loads(path.read_text(encoding="utf-8"))
    assert recorded["requested_inputs"] == given["requested_inputs"]
    assert recorded["requested_inputs"]["parts"]["blind_holes"] == []


def _moved_map(built, tmp_path):
    return {"spec": _spec(_write_map(tmp_path / "moved.gpkg", stock_x=600_650.0))}


def _changed_settings(built, tmp_path):
    return {"spec": _spec(built.map_path, contact_position_sd_m=30.0)}


def _blind(built, tmp_path):
    return {"blind": ("B",)}


def _relogged(built, tmp_path):
    return {"holes": _holes(b_log=("sandstone", "granite"))}


def _other_terrain(built, tmp_path):
    return {"terrain_path": _write_terrain(tmp_path / "terrain.tif", elevation=905.0)}


def _narrower_grid(built, tmp_path):
    return {"grid": _grid((10, 12, 3))}


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (_moved_map, "the geological map as the model reads it: (2 rows, sha256"),
        (_changed_settings, "geology.model_settings: contact_position_sd_m 25.0 now 30.0"),
        (_blind, "the blind holes: B added"),
        (_relogged, "the collars and logs that pin the cover (blind holes left out): lithology"),
        (_other_terrain, "the terrain raster: sha256"),
        (_narrower_grid, "the modelled extent: [600000.0, 5000000.0, 601200.0, 5001200.0] now"),
    ],
    ids=["map", "settings", "blind holes", "logs", "terrain", "extent"],
)
def test_models_built_from_other_inputs_are_refused_naming_what_differs(
    built, tmp_path, monkeypatch, change, expected
):
    from mining_pipeline.core.geology.drill_ensemble import ModelNotReusable

    out = _copied(built, tmp_path)
    _no_build(monkeypatch)
    given = {"spec": built.spec, "terrain_path": built.terrain_path, **change(built, tmp_path)}
    with pytest.raises(ModelNotReusable, match="built from other inputs than this run's") as error:
        _ensemble(out, reuse=True, **given)
    assert expected in str(error.value)
    # Nothing of the saved stage was removed before the refusal.
    assert sorted(path.name for path in out.iterdir()) == sorted(
        path.name for path in built.out.iterdir()
    )


def test_models_built_by_other_code_or_software_are_refused(built, tmp_path, monkeypatch):
    from mining_pipeline.core.datasets import code_identity, environment_identity
    from mining_pipeline.core.geology.drill_ensemble import ModelNotReusable

    _no_build(monkeypatch)
    records = code_identity.static_dependency_records

    def edited(seeds):
        return tuple(
            record
            if not record.path.endswith("gempy_solve.py")
            else code_identity.SourceRecord(record.module, record.path, "0" * 64)
            for record in records(seeds)
        )

    with monkeypatch.context() as patch:
        patch.setattr(code_identity, "static_dependency_records", edited)
        with pytest.raises(ModelNotReusable) as error:
            _ensemble(
                _copied(built, tmp_path / "code"),
                spec=built.spec,
                terrain_path=built.terrain_path,
                reuse=True,
            )
    assert "the code that builds the model: mining_pipeline/core/geology/gempy_solve.py " in str(
        error.value
    )
    installed = environment_identity.execution_environment
    environment = installed()
    monkeypatch.setattr(
        environment_identity,
        "execution_environment",
        lambda *extra: {**installed(*extra), "package:gempy": "2099.1.0"},
    )
    with pytest.raises(ModelNotReusable) as error:
        _ensemble(
            _copied(built, tmp_path / "software"),
            spec=built.spec,
            terrain_path=built.terrain_path,
            reuse=True,
        )
    assert f"package:gempy {environment['package:gempy']} now 2099.1.0" in str(error.value)


def test_models_whose_record_cannot_vouch_for_them_are_refused(built, tmp_path, monkeypatch):
    from mining_pipeline.core.geology.drill_ensemble import ModelNotReusable
    from mining_pipeline.core.geology.model_provenance import seal_model_manifest

    _no_build(monkeypatch)

    def refused(out, **given):
        with pytest.raises(ModelNotReusable) as error:
            _ensemble(out, spec=built.spec, terrain_path=built.terrain_path, reuse=True, **given)
        return str(error.value)

    # Built before the requested inputs were recorded: what they were built from is unknown.
    legacy = _copied(built, tmp_path / "legacy")
    path = next(legacy.glob("Reuse*_Geological_Model_v01.json"))
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest.pop("requested_inputs")
    path.write_text(json.dumps(seal_model_manifest(manifest)), encoding="utf-8")
    assert "records no requested inputs" in refused(legacy)
    # A file changed since the build no longer has the bytes the sealed manifest records.
    altered = _copied(built, tmp_path / "altered")
    with next(altered.glob("*.vtu")).open("ab") as stream:
        stream.write(b"\0")
    assert "no longer match their sealed manifest" in refused(altered)
    # No saved model, and a terrain read from no file, are refused too.
    empty = tmp_path / "empty"
    empty.mkdir()
    assert "there is no geological model Reuse_Phase11_Geological_Model_v01" in refused(empty)
    unknown = refused(_copied(built, tmp_path / "unknown"), terrain_source=None)
    assert "reads its terrain from no file" in unknown


def _context(tmp_path):
    from mining_pipeline.engine.workflows.drill_context import Context

    ctx = Context(
        spec={"geology": {}, "epsg": EPSG, "terrain": "terrain.tif"},
        spec_dir=tmp_path,
        output=tmp_path / "run",
        rng=np.random.default_rng(0),
    )
    ctx.grid = _grid()
    return ctx


def test_the_geology_summary_and_notes_name_the_sealed_run_whose_models_were_reused(
    tmp_path, monkeypatch
):
    from mining_pipeline.core.geology import drill_ensemble
    from mining_pipeline.engine.workflows.drill_targeting import geology_ensemble

    given = {}

    def ensemble(*_, reuse, terrain_source, **__):
        given.update(reuse=reuse, terrain_source=terrain_source)
        record = {"reused": reuse, "requested_inputs_fingerprint": "f" * 64}
        return {"summary": {"geological_model": record}}

    monkeypatch.setattr(drill_ensemble, "geology_ensemble", ensemble)
    sealed = {"run_id": "zuun-backtest-r1", "phase_id": "11", "manifest_sha256": "a" * 64}
    ctx = _context(tmp_path)
    geology_ensemble(ctx, SimpleNamespace(), reuse=True, reused_from=sealed)  # ty: ignore[invalid-argument-type]

    assert given == {"reuse": True, "terrain_source": tmp_path / "terrain.tif"}
    summary = json.loads(
        (ctx.output / "02_geology" / "Geology_Summary.json").read_text(encoding="utf-8")
    )
    assert summary["geological_model"]["reused_from"] == sealed
    reused = "Geology: the geological models of run zuun-backtest-r1 were reused"
    assert any(note.startswith(reused) for note in ctx.notes)

    def refuse(*_, **__):
        raise drill_ensemble.ModelNotReusable(
            "they were built from other inputs than this run's: the blind holes: B added"
        )

    monkeypatch.setattr(drill_ensemble, "geology_ensemble", refuse)
    with pytest.raises(ValueError, match="models of run zuun-backtest-r1 cannot be reused: they"):
        geology_ensemble(
            _context(tmp_path),
            SimpleNamespace(),  # ty: ignore[invalid-argument-type]
            reuse=True,
            reused_from=sealed,
        )


def test_every_stage_after_the_geology_reads_the_geology_this_run_made_or_checked(
    tmp_path, monkeypatch
):
    from mining_pipeline.engine.workflows import drill_calculation

    calls = []

    def ensemble(ctx, holes, *, reuse, reused_from):
        calls.append((reuse, reused_from))
        return {"summary": {}}

    stand_ins = {
        "build_grid": lambda ctx: None,
        "prepare_holes": lambda ctx: SimpleNamespace(summary={}),
        "satellite_evidence": lambda ctx: None,
        "surface_geochemistry": lambda ctx: {"summary": {}},
        "geology_ensemble": ensemble,
        "geophysical_members": lambda ctx: {
            "ip": {"lines": [], "members": [], "left_out": []},
            "magnetics": {"scopes": []},
            "posterior": {},
            "physical_floor": False,
            "negative_support": "value",
            "cell_states": {"ip": {}, "magnetics": {}},
        },
        "shared_evidence": lambda *_: None,
        "target_model": lambda *_, **__: {"summary": {"regions": 0}},
    }
    for name, stand_in in stand_ins.items():
        monkeypatch.setattr(drill_calculation, name, stand_in)
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"seed": 1, "targets": {}}), encoding="utf-8")
    sealed = {"run_id": "earlier"}

    # Asking for the targets alone runs the geology stage first, with the declared reuse.
    drill_calculation.execute(
        spec, tmp_path / "a", stages=("targets",), reuse=("geology",), reused_from=sealed
    )
    assert calls == [(True, sealed)]
    run = json.loads((tmp_path / "a" / "Targeting_Run.json").read_text(encoding="utf-8"))
    assert run["stages"] == ["geology", "targets"]
    drill_calculation.execute(spec, tmp_path / "b", stages=("targets",))
    assert calls[-1] == (False, None)
    with pytest.raises(ValueError, match="no stage asked for reads it"):
        drill_calculation.execute(
            spec, tmp_path / "c", stages=("holes", "surface"), reuse=("geology",)
        )
    with pytest.raises(ValueError, match="only the geology stage is reused"):
        drill_calculation.execute(spec, tmp_path / "d", stages=("targets",), reuse=("targets",))
