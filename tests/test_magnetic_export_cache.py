"""Native inputs retain identity through the shared conversion cache."""

from __future__ import annotations

import os
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import geopandas
import pytest
from shapely.geometry import box

from mining_pipeline.core.magnetics import acquisition, processing
from mining_pipeline.core.magnetics.contracts import CampaignInputs
from mining_pipeline.engine.workflows import magnetics

gpd: Any = geopandas


@pytest.fixture
def conversion_inputs(tmp_path, monkeypatch):
    calls = []

    def convert(converter, source, output, rate):
        calls.append((source, rate))
        output.parent.mkdir(parents=True, exist_ok=True)
        field = float(source.read_text()) + float(converter.read_text())
        output.write_text(
            "Counter,Date,Time,Latitude,Longitude,Altitude,Mag,MagValid,Track,SpeedOverGround,LocationSource\n"
            + "".join(
                f"{index},2026/08/01,00:00:{index:02d}.000,49.2,113.5,1000,{field},1,0,5,G\n"
                for index in range(12)
            ),
            encoding="utf8",
        )

    monkeypatch.setattr(processing, "_run_converter", convert)
    monkeypatch.setattr(acquisition, "_run_converter", convert)
    converter = tmp_path / "converter.exe"
    converter.write_text("100")
    sources = []
    for day, field in (("day1", "59000"), ("day2", "59020")):
        source = tmp_path / day / "survey.magdata"
        source.parent.mkdir()
        source.write_text(field)
        sources.append(source)
    return tuple(sources), converter, calls


def _exports(sources, cache, converter):
    exports = acquisition.build_export_cache(
        CampaignInputs(root=cache, survey=tuple(sources)), cache, converter_path=converter
    )
    return tuple(item.csv_10hz for item in exports), tuple(item.parquet_100hz for item in exports)


def test_repeated_native_names_keep_distinct_values(tmp_path, conversion_inputs):
    sources, converter, _calls = conversion_inputs
    ten, hundred = _exports(sources, tmp_path / "cache", converter)
    for exports in (ten, hundred):
        assert len(set(exports)) == 2
        assert [acquisition.read_export(path).mag_nt.iloc[0] for path in exports] == [59100, 59120]


def test_runs_sharing_the_cache_convert_a_flight_once(tmp_path, monkeypatch, conversion_inputs):
    """Two runs needing one flight at once: one converts, the other waits and reuses it."""

    sources, converter, calls = conversion_inputs
    convert = acquisition._run_converter
    started = threading.Event()

    def slow(converter, source, output, rate):
        started.set()
        time.sleep(0.2)
        convert(converter, source, output, rate)

    monkeypatch.setattr(acquisition, "_run_converter", slow)
    cache = tmp_path / "shared-cache"
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(_exports, sources[:1], cache, converter)
        assert started.wait(5)
        second = pool.submit(_exports, sources[:1], cache, converter)
        assert first.result() == second.result()
    assert sorted(rate for _source, rate in calls) == [10, 100, 1000]


@pytest.mark.parametrize("changed", ["source", "converter"])
def test_cache_depends_on_bytes_not_mtime(tmp_path, conversion_inputs, changed):
    sources, converter, calls = conversion_inputs
    cache = tmp_path / "cache"
    _exports(sources[:1], cache, converter)
    calls.clear()
    _exports(sources[:1], cache, converter)
    assert not calls
    path = sources[0] if changed == "source" else converter
    stat = path.stat()
    path.write_text("59100" if changed == "source" else "200")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    ten, hundred = _exports(sources[:1], cache, converter)
    assert calls
    assert acquisition.read_export(ten[0]).mag_nt.iloc[0] == 59200
    assert acquisition.read_export(hundred[0]).mag_nt.iloc[0] == 59200


@pytest.mark.parametrize("changed", ["source", "converter"])
def test_campaign_reuses_its_native_conversion_cache(
    tmp_path, monkeypatch, conversion_inputs, changed
):
    sources, converter, calls = conversion_inputs
    boundary = gpd.GeoDataFrame(geometry=[box(400000, 5400000, 600000, 5600000)], crs=32646)
    cache_root = tmp_path / "cache"
    exports = []

    class CacheComplete(Exception):
        pass

    def normalize(inputs, output, cache_root, prefix, converter_path, refresh):
        exports[:] = acquisition.build_export_cache(
            inputs, cache_root, converter_path=converter, refresh=refresh
        )
        # Exercise the real campaign entrypoint up to the native conversion boundary.
        # Subsequent survey processing does not decide whether cached exports are valid.
        raise CacheComplete

    monkeypatch.setattr(magnetics, "_normalize_campaign", normalize)

    def campaign():
        with pytest.raises(CacheComplete):
            magnetics.process_campaign(
                source_root=tuple(source.parent for source in sources),
                output_dir=tmp_path / "campaign",
                cache_root=cache_root,
                project_name="Cache test",
                data_prefix="Cache_Test",
                target_epsg=32646,
                boundary=boundary,
                dem_path=None,
                run_id="cache-test",
                converter_path=converter,
            )

    campaign()
    assert len(calls) == 6
    assert all(export.cache_dir.is_relative_to(cache_root) for export in exports)
    first_exports = tuple(export.cache_dir for export in exports)
    calls.clear()
    campaign()
    assert not calls
    assert tuple(export.cache_dir for export in exports) == first_exports

    path = sources[0] if changed == "source" else converter
    stat = path.stat()
    path.write_text("59100" if changed == "source" else "200")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    campaign()
    assert len(calls) == (3 if changed == "source" else 6)
    assert acquisition.read_export(exports[0].csv_10hz).mag_nt.iloc[0] == 59200
    calls.clear()
    campaign()
    assert not calls


def test_the_converter_working_files_are_removed_with_its_temporary_folder(tmp_path, monkeypatch):
    """The converter's temp folder is its own, removed when it ends, and short.

    SQLite cannot open a working copy whose path exceeds 260 characters. The export cache sits
    two hash levels deep under a work root (about 230 characters at Nergui Undur), and a temp
    folder there failed every conversion of the 2026.10.21 Sant 2 flights.
    """

    seen = {}

    def converter_run(command, *, env, **_options):
        seen["temp"] = (env["TEMP"], env["TMP"])
        # The real converter leaves a working copy of each flight in its temp folder.
        working = os.path.join(env["TEMP"], "62e278ea-97fb-4eed-84da-e57219a025d0.dbt")
        with open(working, "wb") as handle:
            handle.write(b"SQLite format 3\x00")
        staged = next(argument for argument in command if argument.startswith("output="))
        with open(staged.removeprefix("output="), "w", encoding="utf8") as handle:
            handle.write(
                "Counter,Date,Time,Latitude,Longitude,Altitude,Mag,MagValid\n"
                "0,2026/08/01,00:00:00.000,49.2,113.5,1000,59000,1\n"
            )
        return processing.subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(processing.subprocess, "run", converter_run)
    monkeypatch.setattr(processing, "_validate_export", lambda path: None)
    output = tmp_path / "cache" / ("a" * 64) / ("b" * 64) / "survey_10hz.csv"
    processing._run_converter(
        tmp_path / "MagArrowConverter.exe", tmp_path / "f.magdata", output, 10
    )

    temp, tmp = seen["temp"]
    assert temp == tmp
    assert os.path.dirname(temp) == tempfile.gettempdir()
    assert not temp.startswith(str(tmp_path))
    assert output.is_file()
    assert not os.path.exists(temp)
    assert [path.name for path in output.parent.iterdir()] == [output.name]
