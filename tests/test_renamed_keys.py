"""A run written before a key was renamed is read under the key's current name by every reader
(``core.datasets.renamed_keys``): the weighted support ratio against barren ground, which runs
before 15 December 2026 wrote as a Bayes factor (audit HYP-01). A sealed run is never rewritten,
so each reader below is given a copy of fresh runs aged to the old keys and must read exactly
what it reads from the fresh ones."""

from __future__ import annotations

import csv
import io
import json
import shutil
import sqlite3
from pathlib import Path

import pandas as pd
import pytest

from mining_pipeline.core.datasets.renamed_keys import (
    RENAMED,
    RENAMED_WORDS,
    current_columns,
    current_keys,
    current_text,
)

#: Each current key and the old one runs wrote before the rename.
OLD = {new: old for old, new in RENAMED.items()}


def _old_keys(value):
    if isinstance(value, dict):
        return {OLD.get(key, key): _old_keys(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_old_keys(item) for item in value]
    return value


def _aged(source: Path, target: Path) -> tuple[Path, set[str]]:
    """A copy of the runs under ``source`` as runs written before the rename hold them: every
    renamed key under its old name, in each CSV's header, each JSON record, each GeoPackage
    layer and each Parquet table, the values untouched. Returns the copy and the old keys it
    holds, so a test can show it read old keys at all."""

    shutil.copytree(source, target)
    found: set[str] = set()
    for path in sorted(target.rglob("*")):
        if path.suffix == ".csv":
            text = path.read_text(encoding="utf-8-sig")
            if not text.strip():
                continue
            head, _, rest = text.partition("\n")
            names = next(csv.reader([head]))
            if not any(name in OLD for name in names):
                continue
            found |= {OLD[name] for name in names if name in OLD}
            out = io.StringIO()
            csv.writer(out, lineterminator="").writerow([OLD.get(name, name) for name in names])
            path.write_text(out.getvalue() + "\n" + rest, encoding="utf-8")
        elif path.suffix == ".json":
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                continue
            aged = _old_keys(record)
            if aged != record:
                found |= {old for old in OLD.values() if f'"{old}"' in json.dumps(aged)}
                path.write_text(json.dumps(aged), encoding="utf-8")
        elif path.suffix == ".gpkg":
            # Renamed in place by SQL, so the data and geometry stay byte for byte.
            with sqlite3.connect(path) as db:
                layers = [row[0] for row in db.execute("SELECT table_name FROM gpkg_contents")]
                for layer in layers:
                    for row in db.execute(f'PRAGMA table_info("{layer}")').fetchall():
                        if row[1] in OLD:
                            found.add(OLD[row[1]])
                            db.execute(
                                f'ALTER TABLE "{layer}" RENAME COLUMN "{row[1]}" TO "{OLD[row[1]]}"'
                            )
        elif path.suffix == ".parquet":
            table = pd.read_parquet(path)
            if any(name in OLD for name in table.columns):
                found |= {OLD[name] for name in table.columns if name in OLD}
                table.rename(columns=OLD).to_parquet(path)
    return target, found


# ---- the table itself --------------------------------------------------------------------------


def test_every_old_key_has_one_current_name_and_none_is_a_current_key():
    assert all("bayes_factor" in old and "bayes_factor" not in new for old, new in RENAMED.items())
    assert not set(RENAMED) & set(RENAMED.values())
    # The drill calculation's test against a null writes a cross-validated (pseudo-) Bayes
    # factor, another quantity under its own name: it is not renamed.
    for kept in (
        "log_bayes_factor",
        "cumulative_log_bayes_factor",
        "target_model_log_bayes_factor",
    ):
        assert kept not in RENAMED


def test_keys_are_renamed_at_any_depth_and_values_are_left_alone():
    record = {
        "bayes_factor_vs_barren": 7.1,
        "models": [{"leading_bayes_factor": 22.5, "label": "bayes_factor"}],
        "holdout": {"log_bayes_factor": -1.0},
    }
    assert current_keys(record) == {
        "support_ratio_vs_barren": 7.1,
        "models": [{"leading_support_ratio": 22.5, "label": "bayes_factor"}],
        "holdout": {"log_bayes_factor": -1.0},
    }
    # A record that holds no old key is given back as it is, not copied: a scene holds millions
    # of numbers.
    plain = {"mesh": [[1.0, 2.0], [3.0, 4.0]], "label": "x"}
    assert current_keys(plain) is plain


def test_a_record_or_table_holding_both_names_is_refused():
    with pytest.raises(ValueError, match="both the old and the current name"):
        current_keys({"bayes_factor": 1.0, "support_ratio": 2.0})
    with pytest.raises(ValueError, match="both the old and the current name"):
        current_columns(pd.DataFrame({"body_bayes_factor": [1.0], "body_support_ratio": [2.0]}))
    table = pd.DataFrame({"body_bayes_factor": [1.0], "x": [2]})
    assert current_columns(table).columns.tolist() == ["body_support_ratio", "x"]


def test_a_benchmark_frozen_under_the_old_words_is_read_under_the_current():
    from mining_pipeline.core.interpretation import hypotheses_scorecard as card
    from mining_pipeline.engine.storage.run_scorecard import _frozen_series

    for old, new in RENAMED_WORDS.items():
        assert current_text(f"porphyry_cu_mo · {old}") == f"porphyry_cu_mo · {new}"
    content = {
        "series": [
            {
                "source": "deposit hypotheses",
                "name": "porphyry_cu_mo · area log10 Bayes factor against barren ground",
                "label_kind": "core_pxrf_cut",
                "prediction_kind": "log10_bayes_factor",
                "provenance": {},
                "has_cost": False,
                "units": [{"unit": "H1", "score": 0.4}],
            }
        ]
    }
    (series,) = _frozen_series(content)
    assert series.name == "porphyry_cu_mo · area log10 weighted support ratio against barren ground"
    assert series.prediction_kind == "log10_support_ratio" in card.PREDICTION_KINDS


# ---- every reader, given runs written before the rename ----------------------------------------


def _assert_same(fresh, aged):
    if isinstance(fresh, pd.DataFrame):
        pd.testing.assert_frame_equal(
            pd.DataFrame(fresh).reset_index(drop=True), pd.DataFrame(aged).reset_index(drop=True)
        )
    else:
        assert fresh == aged


def test_a_hypotheses_value_and_drill_run_written_before_the_rename_are_valued_alike(tmp_path):
    """The deposit-hypotheses, deposit-value and drill-calculation runs a hole-value run reads,
    written under the old keys, give the same hole and trench values, and the hole-value run
    itself, written under them, is read back alike: through the readers of every product and of
    the 3-D view."""

    from mining_pipeline.engine.workflows.hole_value import candidates, execute
    from mining_pipeline.products.deposit_hypotheses import read_results as read_hypotheses
    from mining_pipeline.products.deposit_value import read_results as read_values
    from mining_pipeline.products.hole_value import read_hole_values
    from tests.test_body_trench_values import _with_body_trench
    from tests.test_hole_value import _inputs, _with_body_hole

    fresh = tmp_path / "fresh"
    fresh.mkdir()
    spec, inputs = _inputs(fresh)
    _with_body_hole(inputs["drill_run"])
    _with_body_trench(inputs["drill_run"])
    aged, found = _aged(fresh, tmp_path / "aged")
    # The copy holds the old keys in the hypotheses run's tables, layers and record, the value
    # run's tables and the drill run's designs.
    assert {
        "bayes_factor_vs_barren",
        "leading_bayes_factor",
        "top_bayes_factor",
        "body_bayes_factor",
    } <= found
    moved = {name: aged / Path(path).relative_to(fresh) for name, path in inputs.items()}

    before, after = (
        read_hypotheses(inputs["hypotheses_run"]),
        read_hypotheses(moved["hypotheses_run"]),
    )
    for name in ("rankings", "areas", "bodies"):
        _assert_same(getattr(before, name), getattr(after, name))
    assert before.facts == after.facts
    _assert_same(before.dimensions(), after.dimensions())
    assert before.ranking("open body", "body", "barren_lithology") == after.ranking(
        "open body", "body", "barren_lithology"
    )
    values = read_values(inputs["value_run"]), read_values(moved["value_run"])
    _assert_same(values[0].targets, values[1].targets)
    assert values[0].facts == values[1].facts
    _assert_same(candidates(inputs["drill_run"]), candidates(moved["drill_run"]))

    execute(spec, fresh / "out", **inputs)
    execute(aged / spec.name, aged / "out", **moved)
    for name in ("Hole_Values.csv", "Trench_Values.csv"):
        _assert_same(pd.read_csv(fresh / "out" / name), pd.read_csv(aged / "out" / name))
    (fresh / "out" / "Operation_Facts.json").write_text(
        json.dumps({"operation": "drilling.hole-value"}), encoding="utf-8"
    )
    valued, found = _aged(fresh / "out", tmp_path / "valued")
    assert "body_bayes_factor" in found
    before, after = read_hole_values(fresh / "out"), read_hole_values(valued)
    _assert_same(before.holes, after.holes)
    _assert_same(before.trenches, after.trenches)


def test_a_drill_run_written_before_the_rename_is_drawn_alike_in_its_package_and_the_view(
    tmp_path,
):
    from mining_pipeline.core.drilling.design_records import design_tables
    from mining_pipeline.products.proposed_holes import proposed_holes
    from mining_pipeline.products.proposed_trenches import proposed_trenches
    from tests.helpers.proposed import drill_run, with_body_hole, with_trenches

    epsg, e, n = 32649, 500_000.0, 4_500_000.0
    drill = with_body_hole(drill_run(tmp_path / "fresh" / "drill", e, n, epsg=epsg), e + 300, n)
    with_trenches(drill, e, n)
    # The first programme trench made one across a deposit-hypothesis body.
    path = drill / "06_designs" / "Trench_Designs.csv"
    table = pd.read_csv(path)
    body = {"ground_kind": "deposit body", "body_target": "IP3D-01", "body_id": "IP3D-01",
            "body_model_label": "Cu skarn", "body_support_ratio": 22.5, "body_band": "strong"}  # fmt: skip
    for name, value in body.items():
        table[name] = table.get(name, pd.Series([None] * len(table))).astype(object)
        table.loc[0, name] = value
    table.to_csv(path, index=False)
    aged, found = _aged(tmp_path / "fresh", tmp_path / "aged")
    assert "body_bayes_factor" in found
    moved = aged / drill.relative_to(tmp_path / "fresh")

    before, after = design_tables(drill / "06_designs"), design_tables(moved / "06_designs")
    _assert_same(before.programme, after.programme)
    _assert_same(before.pareto, after.pareto)

    def text(found, folder: Path) -> str:
        # The records name their run's folder, which differs between the two copies.
        written = json.dumps(found, default=str)
        for form in (str(folder), folder.as_posix(), json.dumps(str(folder))[1:-1]):
            written = written.replace(form, "<run>")
        return written

    holes = text(proposed_holes([drill], epsg=epsg), drill)
    assert holes == text(proposed_holes([moved], epsg=epsg), moved)
    assert "support_ratio" in holes and "bayes_factor" not in holes
    trenches = text(proposed_trenches([drill]), drill)
    assert trenches == text(proposed_trenches([moved]), moved)
    assert '"body_support_ratio": 22.5' in trenches


def test_a_deposit_check_written_before_the_rename_is_read_under_the_current_names(tmp_path):
    from mining_pipeline.products.deposit_check import read_results

    folder = tmp_path / "check"
    tables = folder / "package" / "tables"
    tables.mkdir(parents=True)
    (folder / "Operation_Facts.json").write_text(
        json.dumps({"operation": "drilling.deposit-check"}), encoding="utf-8"
    )
    (folder / "package" / "T_Deposit_Check_Facts.json").write_text(
        json.dumps({"holes": [{"hole_top_bayes_factor": 4.0, "hole_bayes_factors": {"a": 4.0}}]}),
        encoding="utf-8",
    )
    pd.DataFrame(
        {"hole_id": ["H1"], "model": ["a"], "hole_top_bayes_factor": [4.0],
         "bayes_factor_vs_barren": [4.0]}
    ).to_csv(tables / "hole_verdicts.csv", index=False)  # fmt: skip
    pd.DataFrame(
        {"hole_id": ["H1"], "model": ["a"], "log_bayes_factor_vs_null": [0.3],
         "cumulative_log_bayes_factor_vs_null": [0.3]}
    ).to_csv(tables / "models_vs_references.csv", index=False)  # fmt: skip

    run = read_results(folder)
    assert run.facts == {
        "holes": [{"hole_top_support_ratio": 4.0, "hole_support_ratios": {"a": 4.0}}]
    }
    assert {"hole_top_support_ratio", "support_ratio_vs_barren"} <= set(run.verdicts.columns)
    assert {"log_support_ratio_vs_null", "cumulative_log_support_ratio_vs_null"} <= set(
        run.references.columns
    )


def test_a_view_written_before_the_rename_is_given_its_drill_logs_under_the_current_names(
    tmp_path,
):
    """Drill logs write a view's scene again with today's viewer, which reads the current keys."""

    from mining_pipeline.engine.workflows.drill_logs import execute
    from tests.test_drill_log_workflow_points import output_scene, specification, write_scene

    path, payload = write_scene(tmp_path)
    payload["deposits"] = [
        {"rank": 1, "leading": {"model": "skarn", "bayes_factor_vs_barren": 7.1}}
    ]
    payload["trenches"] = [{"id": "TR-DB01", "proposed": {"body_bayes_factor": 22.5}}]
    path.write_text(
        '<script id="scene" type="application/json">' + json.dumps(payload) + "</script>",
        encoding="utf8",
    )
    spec, _ = specification(tmp_path)
    execute(path, tmp_path / "out" / "logs.html", specification=spec)
    scene = output_scene(tmp_path / "out" / "logs.html")
    assert scene["deposits"][0]["leading"]["support_ratio_vs_barren"] == 7.1
    assert scene["trenches"][0]["proposed"]["body_support_ratio"] == 22.5
    assert "bayes_factor" not in json.dumps(scene)
