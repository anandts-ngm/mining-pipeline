"""drilling.database-package with a deposit check: each hole's core pXRF against the deposit
models, set beside the hypotheses its area held before drilling."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from shapely.geometry import box

from tests.helpers import deposit_runs
from tests.test_deposit_check import _specification

STEM = "Test_licence_Drillhole_Package"
#: Three areas over the SKARN hole, each ranked first by another deposit model, and one over the
#: GRANITE hole that shows nothing a model favours. BLIND lies in none.
AROUND_SKARN = box(684_900, 5_451_900, 685_100, 5_452_100)
AREAS = {
    "Skarn ground": (
        AROUND_SKARN,
        {"magnetic": ["direct"], "geochemistry:fe_zn_skarn": ["strong"]},
    ),
    "Vein ground": (
        AROUND_SKARN,
        {"geochemistry:polymetallic_vein": ["strong"], "magnetic": ["absent"]},
    ),
    "Porphyry ground": (
        AROUND_SKARN,
        {
            "geochemistry:porphyry_cu_mo": ["strong"],
            "mineral_system:porphyry": ["expressed"],
            "magnetic": ["absent"],
        },
    ),
    "Quiet ground": (box(685_900, 5_452_400, 686_100, 5_452_600), {"magnetic": ["absent"]}),
}


def _drawable(database: Path) -> Path:
    """The deposit check's database run with what the package draws besides: each collar's toe,
    the logs of the two logged holes, and the rock classes its composites were read as."""

    from mining_pipeline.core.drilling.hole_database import trace_points

    path = database / "csv" / "Collars.csv"
    collars = pd.read_csv(path)
    columns = ["easting", "northing", "elevation_m", "azimuth_deg", "dip_deg", "length_m"]
    toes = np.array(
        [
            trace_points((east, north, z), azimuth, dip, [length])[0]
            for east, north, z, azimuth, dip, length in collars[columns].to_numpy(float)
        ]
    )
    collars.assign(
        toe_easting=toes[:, 0], toe_northing=toes[:, 1], toe_elevation_m=toes[:, 2]
    ).to_csv(path, index=False)
    pd.DataFrame(
        [
            ("SKARN", 0.0, 50.0, "Skarn"),
            ("SKARN", 50.0, 100.0, "Granodiorite"),
            ("GRANITE", 0.0, 100.0, "Granodiorite"),
        ],
        columns=["hole_id", "from_m", "to_m", "label"],
    ).to_csv(database / "csv" / "Geology_Intervals.csv", index=False)
    summary_path = database / "Drillhole_Database.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    summary["rock_classes"] = {"classes": {"skarn": ["SK"], "granitoid": ["GD"]}}
    summary_path.write_text(json.dumps(summary), encoding="utf-8")
    return database


def _record_inputs(check: Path, inputs: dict[str, Path]) -> None:
    """The records the operation runner leaves beside a check's package: which operation it was
    and the folders it read."""

    (check / "Operation_Facts.json").write_text(
        json.dumps({"operation": "drilling.deposit-check"}), encoding="utf-8"
    )
    (check / "Operation_Spec.json").write_text(
        json.dumps(
            {
                "resolved_inputs": {key: str(path) for key, path in inputs.items()},
                "sealed_run_inputs": {},
            }
        ),
        encoding="utf-8",
    )


@pytest.fixture
def checked(tmp_path):
    from mining_pipeline.engine.workflows.deposit_check import execute

    spec = _specification(tmp_path)
    targets = [
        ("area", name, name, polygon, 0.0, 500.0, levels)
        for name, (polygon, levels) in AREAS.items()
    ]
    hypotheses = deposit_runs.hypotheses_run(
        tmp_path / "hypotheses", tmp_path / "test_deposit_priors.json", targets
    )
    database = _drawable(deposit_runs.database_run(tmp_path / "database"))
    check = tmp_path / "check"
    execute(spec, check, database_run=database, hypotheses_run=hypotheses)
    _record_inputs(check, {"database_run": database, "hypotheses_run": hypotheses})
    package_spec = tmp_path / "package.json"
    package_spec.write_text(
        json.dumps({"project": "Test licence", "epsg": deposit_runs.EPSG, "elements": ["Zn"]}),
        encoding="utf-8",
    )
    return package_spec, database, check, hypotheses


def _check_table(check: Path, name: str) -> pd.DataFrame:
    return pd.read_csv(check / "package" / "tables" / f"{name}.csv")


def test_each_hole_is_set_against_the_hypotheses_its_area_held_before_drilling(checked, tmp_path):
    import sqlite3

    import geopandas as gpd

    from mining_pipeline.engine.phase_registry import operation_spec
    from mining_pipeline.engine.workflows import drill_database_package

    spec, database, check, _hypotheses = checked
    result = drill_database_package.execute(
        spec, database, tmp_path / "drawn", deposit_check_run=check
    )
    package = tmp_path / "drawn" / "package"
    facts = json.loads((package / f"{STEM}_Facts.json").read_text("utf-8"))
    sheets = [page["sheet"] for page in facts["pages"]]
    # The summary and one page per hole, in number and name order, come after the core pXRF
    # and rock-class sheets.
    start = sheets.index("Models_Summary")
    assert sheets[start - 1] == "Rock_Classes"
    assert sheets[start + 1 : start + 4] == ["Models_BLIND", "Models_GRANITE", "Models_SKARN"]
    assert sheets[start + 4] == "Methods"
    assert result["deposit_models"]["check_run"] == "check"
    assert facts["deposit_models"]["hypotheses_run"] == "hypotheses"

    table = pd.read_csv(package / "tables" / "deposit_model_agreement.csv")
    skarn = table[table.hole_id == "SKARN"].set_index("before_drilling")
    assert set(skarn.favoured_model) == {"fe_zn_skarn"}
    assert set(skarn.favoured_suite_level) == {"strong"}
    # Same type where the area leads with the model the hole favours; related where the two
    # share a commodity (Zn, Pb and Ag are mined from both); different otherwise.
    assert skarn.loc["Skarn ground", "agreement"] == "same type"
    assert skarn.loc["Vein ground", "agreement"] == "related type"
    assert skarn.loc["Vein ground", "shared_commodities"] == "Zn, Pb, Ag"
    assert "both are deposits of Zn, Pb, Ag" in str(skarn.loc["Vein ground", "statement"])
    assert skarn.loc["Porphyry ground", "agreement"] == "different type"
    # Each area ranks a deposit model first, and the hole raises the skarn and lowers the others.
    assert skarn.loc["Skarn ground", "movement"] == "stronger"
    assert skarn.loc["Vein ground", "movement"] == "weaker"
    # The weights before and after the hole are the check's own, not recomputed.
    verdicts = _check_table(check, "hole_verdicts")
    recorded = verdicts[verdicts.hole_id == "SKARN"].set_index("prediction")
    for area in ("Skarn ground", "Vein ground", "Porphyry ground"):
        assert skarn.loc[area, "first_weight_before"] == pytest.approx(
            recorded.loc[area, "predicted_weight"]
        )
        assert skarn.loc[area, "first_weight_after"] == pytest.approx(
            recorded.loc[area, "updated_weight_of_predicted"]
        )
    quiet = table[table.hole_id == "GRANITE"].iloc[0]
    assert quiet.before_drilling == "Quiet ground" and quiet.first_model == "barren_lithology"
    expected = (
        "less barren" if quiet.first_weight_after < quiet.first_weight_before else "more barren"
    )
    assert quiet.movement == expected
    blind = table[table.hole_id == "BLIND"]
    assert blind.agreement.tolist() == ["licence priors only"]
    assert facts["deposit_models"]["agreement"]["BLIND"]["before_drilling"] is None

    # The readings drawn are judged against the check's fences exactly as the check counted them.
    elements = pd.read_csv(package / "tables" / "core_pxrf_fences_by_hole.csv")
    counted = elements[elements.judged > 0].set_index(["hole_id", "element"])
    by_hole = _check_table(check, "readings_by_hole").set_index(["hole_id", "element"])
    assert (
        counted[["judged", "above_fence"]]
        .sort_index()
        .equals(by_hole[["judged", "above_fence"]].sort_index())
    )
    skarn_elements = elements[elements.hole_id == "SKARN"].set_index("element")
    assert {"Zn", "Pb", "Fe"} <= set(skarn_elements.index[skarn_elements.anomalous_in_hole])
    # W lies below a limit far above its fence in almost every reading, so the check never read
    # it; Mo is unusable on the pXRF and has no fence at all.
    assert not skarn_elements.loc["W", "read_by_check"]
    assert "Mo" not in set(elements.element)
    suites = pd.read_csv(package / "tables" / "deposit_model_suites.csv")
    assert suites.set_index(["hole_id", "model"]).loc[("SKARN", "fe_zn_skarn"), "level"] == "strong"

    gpkg = package / f"{STEM}.gpkg"
    above = gpd.read_file(gpkg, layer="core_pxrf_above_fence")
    assert (above.value_ppm > above.fence_ppm).all() and above.geometry.has_z.all()
    assert len(above) == int(by_hole.loc[["SKARN", "GRANITE", "BLIND"], "above_fence"].sum())
    agreement = gpd.read_file(gpkg, layer="deposit_model_agreement").set_index("hole_id")
    # The layer sets each hole against its summary row's hypothesis: the first area it tests.
    assert agreement.loc["SKARN", "agreement"] == table[table.hole_id == "SKARN"].agreement.iloc[0]
    assert agreement.loc["BLIND", "agreement"] == "licence priors only"
    with sqlite3.connect(gpkg) as connection:
        styles = dict(connection.execute("SELECT f_table_name, styleQML FROM layer_styles"))
    assert 'attr="agreement"' in styles["deposit_model_agreement"]

    workbook = pd.ExcelFile(package / f"{STEM}.xlsx")
    assert {"deposit_model_agreement", "deposit_model_suites", "core_pxrf_fences_by_hole"} <= set(
        workbook.sheet_names
    )
    methods = pd.read_excel(workbook, "Methods")
    assert methods.statement.str.contains("a commodity in common").any()
    assert methods.statement.str.contains("reads no gold").any()
    assert all((package / page["file"]).is_file() for page in facts["pages"])
    operation = operation_spec("drilling.database-package")
    assert "deposit_check_run" in operation.input_keys
    assert "deposit_check_run" in operation.run_folder_inputs


def test_a_hole_page_names_the_levels_in_words(checked, tmp_path, monkeypatch):
    """Nergui Undur's hole pages printed the check's levels by their keys ("Host rock:
    carbonate or felsic_intrusive; felsic_intrusive 18 m", "not_expressed") (documents audit,
    5 December 2026); the other evidence a hole page lists names each level in words."""

    from mining_pipeline.engine.workflows import drill_database_package
    from mining_pipeline.products import drill_model_agreement

    read = drill_model_agreement.read_deposit_models
    found = []

    def reading(*args, **kwargs):
        found.append(read(*args, **kwargs))
        return found[-1]

    monkeypatch.setattr(drill_model_agreement, "read_deposit_models", reading)
    spec, database, check, _hypotheses = checked
    drill_database_package.execute(spec, database, tmp_path / "drawn", deposit_check_run=check)
    others = [line for hole in found[0].holes.values() for line in hole.others]
    assert any(line.startswith("Host rock:") for line in others)
    assert not [line for line in others if "_" in line]
    assert drill_model_agreement.level_words(
        "carbonate or felsic_intrusive; felsic_intrusive 18 m"
    ) == ("carbonate or felsic intrusive; felsic intrusive 18 m")


def test_a_check_of_other_holes_or_another_hypotheses_run_is_refused(checked, tmp_path):
    from mining_pipeline.engine.workflows import drill_database_package

    spec, database, check, hypotheses = checked
    other = tmp_path / "other_database"
    shutil.copytree(database, other)
    with pytest.raises(ValueError, match="was made on database run database, not on other"):
        drill_database_package.execute(spec, other, tmp_path / "a", deposit_check_run=check)
    # The check's record of its inputs must lead to the hypotheses run it names.
    renamed = tmp_path / "renamed_hypotheses"
    shutil.copytree(hypotheses, renamed)
    _record_inputs(check, {"database_run": database, "hypotheses_run": renamed})
    with pytest.raises(ValueError, match="its record of its inputs leads to renamed_hypotheses"):
        drill_database_package.execute(spec, database, tmp_path / "b", deposit_check_run=check)
    _record_inputs(check, {"database_run": database, "hypotheses_run": hypotheses})
    # A database run whose readings changed since the check judged them is refused, so no page
    # highlights a reading the check never saw above its fence.
    path = database / "csv" / "pXRF_Reference_Scale.csv"
    readings = pd.read_csv(path)
    readings[
        ~((readings.hole_id == "SKARN") & (readings.element == "Zn") & (readings.depth_m < 10))
    ].to_csv(path, index=False)
    with pytest.raises(ValueError, match="judged other core pXRF readings"):
        drill_database_package.execute(spec, database, tmp_path / "c", deposit_check_run=check)
