"""Each Nergui Undur area inverts its own IP lines under the licence's one IP standard."""

from __future__ import annotations

import json
import shutil
from pathlib import Path, PurePosixPath

import pytest

from mining_pipeline.config import load_config
from mining_pipeline.core.ip.contracts import Settings3D, section_settings
from mining_pipeline.core.ip.survey import discover_ip_lines
from tests.conftest import BUDUUNKHAD_CONFIG_DIR
from tests.helpers.ip import _write_bin, pole_pole_readings, remeasured, station_folder

AREAS = Path(__file__).resolve().parents[1] / "config" / "areas"
IP_RAW = PurePosixPath(
    "C:/MINING_PIPELINE_INPUTS/nergui_undur/1. Geological Data Acquisition/5. Geophysics/"
    "5.2 IP & Resistivity/01. Raw Data Collection"
)
#: The lines each area config must find, and the folder below the raw collection holding them.
AREA_LINES = {
    "zuun": {f"ZN-L{number}": "Zuun" for number in range(1, 10)},
    "khargant": {"HRG-1": "Khargant", "HRG-2": "Khargant"},
    "sant": {"ST-L1": "Sant", "ST-L2": "Sant"},
    "urtiin_gol": {"UT-LN1": "Urtiin gol", "UT-LN2": "Urtiin gol"},
}


#: The areas that change a value of the IP standard, each by the dotted paths it names under its
#: ``standard_exceptions`` with the reason.
IP_EXCEPTIONS = {
    # The nine lines' joint 3-D model takes 50 m core cells: at the standard's 25 m their mesh
    # is out of reach of the workstation's memory.
    "zuun": {"ip_survey.volume_settings.core_cell_m"},
}
#: The 3-D core cell is one setting held in two keys: ``core_cell_m`` where it is set, otherwise
#: ``cell_fraction`` of the shortest electrode spacing, so an exception for the one covers both.
CORE_CELL = {"ip_survey.volume_settings.core_cell_m", "ip_survey.volume_settings.cell_fraction"}


def _changed(area: dict, licence: dict, prefix: str) -> set[str]:
    """The dotted paths at which an area's settings differ from its licence's."""

    changed = set()
    for key in area.keys() | licence.keys():
        mine, theirs = area.get(key), licence.get(key)
        if isinstance(mine, dict) and isinstance(theirs, dict):
            changed |= _changed(mine, theirs, f"{prefix}{key}.")
        elif mine != theirs:
            changed.add(f"{prefix}{key}")
    return changed


@pytest.mark.licence_config
@pytest.mark.parametrize("area", [*AREA_LINES, "kheseg_uul"])
def test_every_area_inherits_the_licence_ip_standard(area):
    licence = load_config(AREAS / "nergui_undur.json")
    config = load_config(AREAS / f"nergui_undur-{area}.json")

    # An area differs from its licence's IP survey only where it names the standard value it
    # changes, with its reason; any other difference would invert its lines under another
    # standard than the licence's other areas.
    declared = {path for path in config.standard_exceptions if path.startswith("ip_survey.")}
    assert declared == IP_EXCEPTIONS.get(area, set())
    assert all(config.standard_exceptions[path].strip() for path in declared)
    covered = declared | (CORE_CELL if declared & CORE_CELL else set())
    changed = _changed(
        config.ip_survey.model_dump(), licence.ip_survey.model_dump(), prefix="ip_survey."
    )
    assert changed <= covered
    if area == "zuun":
        # One cell per 50 m electrode spacing.
        cell = Settings3D(**config.ip_survey.volume_settings)
        assert (cell.core_cell_m, cell.cell_fraction) == (None, 1.0)
    assert config.ip_survey.source_crs == 32649
    declared = config.ip_survey.inversion_settings
    section = section_settings(declared)
    assert (section.data_loss, section.huber_threshold) == ("huber", 1.5)
    # Per-reading receiver deviations stay in the chargeability errors.
    assert (section.ip_relative_error, section.ip_noise_floor_mv_v) == (0.03, 0.2)
    # The same block is the base of a 3-D volume, so it holds nothing dimension-specific: the
    # volume keeps its own mesh, regularization lengths and sparse norms.
    volume = Settings3D(**declared)
    assert (volume.cell_fraction, volume.min_depth_m, len(volume.sparse_norms)) == (0.5, 300.0, 4)
    assert volume.data_loss == "huber"


def test_an_area_refines_one_ip_setting_without_restating_the_standard(tmp_path):
    config_dir = tmp_path / "config"
    shutil.copytree(BUDUUNKHAD_CONFIG_DIR, config_dir)
    licence_path = config_dir / "areas" / "buduunkhad.json"
    licence = json.loads(licence_path.read_text(encoding="utf-8"))
    licence["ip_survey"] = {
        "source_crs": 32647,
        "inversion_settings": {"max_iterations": 40},
    }
    # Both the licence and its area change a value of the company standard, so the licence names
    # it with its reason; the area inherits the exception with the rest of the licence.
    licence["standard_exceptions"] = {
        "ip_survey.inversion_settings.max_iterations": "a test's own value, to see it refined"
    }
    licence_path.write_text(json.dumps(licence), encoding="utf-8")
    area_path = config_dir / "areas" / "buduunkhad-north.json"
    area_path.write_text(
        json.dumps(
            {
                "extends": "buduunkhad",
                "survey_area": {"name": "North", "slug": "north"},
                "ip_survey": {"inversion_settings": {"max_iterations": 9}},
            }
        ),
        encoding="utf-8",
    )

    area = load_config(area_path)

    assert area.ip_survey.source_crs == 32647
    settings = area.ip_survey.inversion_settings
    assert (settings["data_loss"], settings["huber_threshold"], settings["max_iterations"]) == (
        "huber",
        1.5,
        9,
    )
    # What neither restates comes from the company standard.
    assert settings["repeat_uncertainty"] is True
    assert load_config(licence_path).ip_survey.inversion_settings["max_iterations"] == 40


def _local(path: Path, raw: Path) -> Path:
    """Where a configured raw-collection folder sits in the synthetic copy of the collection."""

    relative = PurePosixPath(Path(path).as_posix()).relative_to(IP_RAW)
    return raw.joinpath(*relative.parts)


@pytest.mark.licence_config
def test_each_area_config_reads_only_its_own_ip_lines(tmp_path):
    raw = tmp_path / "01. Raw Data Collection"
    for lines in AREA_LINES.values():
        for line_id, parent in lines.items():
            folder = station_folder(raw / parent, line_id)
            readings = pole_pole_readings()
            _write_bin(folder / f"{line_id}.bin", readings)
            if parent == "Khargant":
                _write_bin(
                    folder / f"{line_id}_davtalt.bin", [remeasured(row) for row in readings[3:9]]
                )
    # The extracted contractor archive beside the lines holds Res2DInv inputs and exports only.
    exports = raw / "IP data" / "ZN-L1"
    exports.mkdir(parents=True)
    (exports / "ZN-L1.Dat").write_text("ZN-L1\n50\n11\n", encoding="utf-8")
    (exports / "XYZ ASCII L1.csv").write_text("x,y,z\n", encoding="utf-8")
    assert discover_ip_lines(raw / "IP data") == ()

    claimed: dict[Path, str] = {}
    for area, lines in AREA_LINES.items():
        config = load_config(AREAS / f"nergui_undur-{area}.json")
        roots = [_local(path, raw) for path in config.phase11_ip_roots]
        for root in roots:
            assert root.is_dir() and "IP data" not in root.parts
            assert claimed.setdefault(root, area) == area, f"{root} is read by two areas"

        found = discover_ip_lines(roots)

        assert sorted(d.line_id for d in found) == sorted(lines)
        for delivery in found:
            assert delivery.raw_binary is not None
            assert delivery.raw_binary.name == f"{delivery.line_id}.bin"
            assert [p.name for p in delivery.repeat_binaries] == (
                [f"{delivery.line_id}_davtalt.bin"] if area == "khargant" else []
            )


@pytest.mark.licence_config
def test_the_khargant_area_flies_both_magarrow_blocks():
    config = load_config(AREAS / "nergui_undur-khargant.json")
    assert config.survey_area is not None and config.storage_path.as_posix() == (
        "nergui_undur/khargant"
    )
    assert [root.name for root in config.phase11_magnetic_roots] == ["Khargant 1", "Khargant 2"]
