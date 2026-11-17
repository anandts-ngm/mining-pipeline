"""A global terrain model's window over an area, read from its provider over HTTP range requests
and filed into the archive.

The provider here is a small synthetic GEDTM30 (three GeoTIFFs on one 0.00025 degree grid, with
GEDTM30's data types, scales, no-data values and tags). The suite allows no network, so its
answers to HEAD requests are mocked and its files are read through GDAL's Python file hook,
which hands GDAL the byte ranges it asks for as ``/vsicurl/`` does over HTTP.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from collections import Counter
from datetime import date
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from rasterio.windows import Window
from shapely.geometry import box
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.core.remote_sensing.catalogue import HttpResponse
from mining_pipeline.core.terrain import acquisition, global_dem

PIXEL = 0.00025
WEST, NORTH = 96.5, 46.0
SIZE = 1024
FILED = date(2026, 11, 17)


def _provider_files(root: Path) -> dict[str, Path]:
    """Elevation (Int32 decimetres), prediction SD (UInt16 centimetres) and selection mask (UInt8
    classes) on one north-up grid, written as tiled GeoTIFFs. The values are random, so every
    tile holds bytes of its own and a read of a few tiles is a small part of the file."""

    random = np.random.default_rng(0)
    layers = {
        "gedtm_rf_m": (
            random.integers(15000, 22000, (SIZE, SIZE), dtype="int32"), -2147483648, 0.1,
            {"VERTICAL_DATUM": "EGM2008/EPSG:3855"},
        ),
        "gedtm_rf_std": (random.integers(40, 3000, (SIZE, SIZE), dtype="uint16"), 0, 0.01, {}),
        "gedtm_mask_c": (
            random.integers(0, 3, (SIZE, SIZE), dtype="uint8"), 255, 1.0,
            {"0": "global", "1": "global-to-local", "2": "surfacewater"},
        ),
    }  # fmt: skip
    paths = {}
    for stem, (data, nodata, scale, tags) in layers.items():
        path = root / f"{stem}{acquisition.GEDTM30.suffix}"
        with rasterio.open(
            path, "w", driver="GTiff", width=SIZE, height=SIZE, count=1, dtype=data.dtype,
            crs="EPSG:4326", transform=from_origin(WEST, NORTH, PIXEL, PIXEL), nodata=nodata,
            tiled=True, blockxsize=256, blockysize=256, compress="deflate",
        ) as written:  # fmt: skip
            written.write(data, 1)
            written.scales = (scale,)
            written.update_tags(**tags)
        paths[path.name] = path
    return paths


class _Counted:
    """A provider file read through GDAL's Python file hook, counting the bytes it hands over,
    as a server answering range requests would."""

    def __init__(self, handle, counts: Counter, name: str):
        self.handle, self.counts, self.name = handle, counts, name

    def read(self, size: int = -1) -> bytes:
        chunk = self.handle.read(size)
        self.counts[self.name] += len(chunk)
        return chunk

    def seek(self, *args) -> int:
        return self.handle.seek(*args)

    def tell(self) -> int:
        return self.handle.tell()

    def close(self) -> None:
        self.handle.close()

    def __enter__(self):
        return self

    def __exit__(self, *args) -> None:
        self.close()


class _Provider:
    """The provider's server: HEAD answers with each file's size, ETag and modification time,
    and reads go through ranges of the file."""

    def __init__(self, paths: dict[str, Path]):
        self.paths = paths
        self.etag = '"first"'
        self.served: Counter = Counter()

    def transport(self, request) -> HttpResponse:
        assert request.get_method() == "HEAD"
        path = self.paths.get(request.full_url.rsplit("/", 1)[-1])
        if path is None:
            return HttpResponse(404, {}, b"")
        headers = {
            "content-length": str(path.stat().st_size),
            "etag": self.etag,
            "last-modified": "Thu, 12 Jun 2025 06:42:11 GMT",
        }
        return HttpResponse(200, headers, b"")

    def reader(self, url: str):
        name = url.rsplit("/", 1)[-1]

        def opener(path, mode="rb"):
            return _Counted(open(path, mode), self.served, name)  # noqa: SIM115 - GDAL closes it

        return rasterio.open(self.paths[name], opener=opener)


@pytest.fixture
def provider(tmp_path, monkeypatch):
    """The synthetic provider, and GEDTM30 and the command pointed at it."""

    folder = tmp_path / "provider"
    folder.mkdir()
    paths = _provider_files(folder)
    served = _Provider(paths)
    product = dataclasses.replace(acquisition.GEDTM30, base_url="https://provider.test/edtm/")
    monkeypatch.setitem(acquisition.PRODUCTS, "gedtm30", product)
    monkeypatch.setattr(acquisition, "urllib_transport", served.transport)
    monkeypatch.setattr(acquisition, "open_remote", served.reader)
    return served, product, paths


def _area(tmp_path) -> Path:
    """A 2 by 1.5 km licence in UTM 47N inside the provider's grid."""

    path = tmp_path / "licence.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["licence"]}, geometry=[box(310_000, 5_090_000, 312_000, 5_091_500)], crs=32647
    ).to_file(path)
    return path


def _expected_window(product, paths, area) -> acquisition.Window:
    with rasterio.open(paths[product.url(product.layers[0]).rsplit("/", 1)[-1]]) as local:
        return acquisition.native_window(
            local.transform, local.width, local.height, area.buffered.bounds
        )


def test_the_plan_reads_only_headers_and_names_each_window_and_destination(tmp_path, provider):
    _, product, paths = provider
    area = acquisition.read_area(_area(tmp_path), buffer_m=500)
    archive = tmp_path / "archive"
    archive.mkdir()

    plan = acquisition.plan_terrain(product, area, label="Test", archive=archive, filed=FILED)
    written = acquisition.write_plan(plan, tmp_path / "work")

    assert area.epsg == 32647 and area.extent == "licence_plus_0.5km"
    expected = _expected_window(product, paths, area)
    assert [layer.window for layer in plan.layers] == [expected] * 3
    assert [layer.name for layer in plan.layers] == [
        "gedtm_rf_m_Test_licence_plus_0.5km_v1.1.tif",
        "gedtm_rf_std_Test_licence_plus_0.5km_v1.1.tif",
        "gedtm_mask_c_Test_licence_plus_0.5km_v1.1.tif",
    ]
    assert {layer.destination for layer in plan.layers} == {
        f"{acquisition.TERRAIN_SOURCES}/2026-11-17/GEDTM30_v1.1"
    }
    assert all(layer.remote.etag == '"first"' and not layer.held for layer in plan.layers)
    document = json.loads(written["Terrain_Plan.json"].read_text(encoding="utf8"))
    assert document["layers"][0]["col_off"] == expected.col_off
    assert not any(archive.iterdir())


def test_the_window_is_filed_with_its_records_and_declaration(tmp_path, provider):
    served, product, paths = provider
    area = acquisition.read_area(_area(tmp_path), buffer_m=500)
    archive = tmp_path / "archive"
    archive.mkdir()
    plan = acquisition.plan_terrain(product, area, label="Test", archive=archive, filed=FILED)
    served.served.clear()

    filed = acquisition.acquire(plan, archive, tmp_path / "work" / "staging")

    folder = archive.joinpath(*plan.layers[0].destination.split("/"))
    assert len(filed) == 7 and {item["status"] for item in filed} == {"filed"}
    # Only the header and the tiles under the window were asked for, never a whole file.
    assert all(served.served[name] < path.stat().st_size / 2 for name, path in paths.items())
    window = plan.layers[0].window
    for layer in plan.layers:
        local = paths[layer.url.rsplit("/", 1)[-1]]
        with rasterio.open(local) as source, rasterio.open(folder / layer.name) as copy:
            read = Window.from_slices(
                (window.row_off, window.row_off + window.height),
                (window.col_off, window.col_off + window.width),
            )
            assert np.array_equal(copy.read(1), source.read(1, window=read))
            assert copy.transform == source.window_transform(read)
            assert (copy.scales, copy.nodata, copy.dtypes) == (
                source.scales,
                source.nodata,
                source.dtypes,
            )
            assert copy.tags() == source.tags()
        record = json.loads((folder / f"{layer.name}.retrieval.json").read_text(encoding="utf-8"))
        assert record["sha256"] == hashlib.sha256((folder / layer.name).read_bytes()).hexdigest()
        assert record["path"] == str(folder / layer.name)
        assert record["source_retrieval_metadata"]["window"] == window.record()
        assert record["source_retrieval_metadata"]["etag"] == '"first"'
    elevation = folder / plan.layers[0].name
    declaration = json.loads(
        (folder / f"{elevation.name}.terrain-source.json").read_text(encoding="utf-8")
    )
    assert declaration["product_id"] == "GEDTM30" and declaration["vertical_datum"] == "EGM2008"
    assert declaration["source_record_locator"].endswith(
        json.dumps(window.record(), sort_keys=True)
    )
    coverage = declaration["source_retrieval_metadata"]["inspection"]["coverage"]
    assert coverage["licence"]["valid_pixels"] > 0
    assert coverage["licence_plus_0.5km"]["pixels"] > coverage["licence"]["pixels"]
    assert declaration["source_retrieval_metadata"]["selection_mask"]["counts"].keys() <= {
        "0",
        "1",
        "2",
    }
    # The terrain stage binds the declaration and checks every sibling it names by hash.
    assert len(global_dem.source_files(elevation)) == 7
    assert global_dem.declared_vertical_datum(elevation) == "EGM2008"
    assert not any((tmp_path / "work" / "staging").iterdir())  # fmt: skip


def test_a_window_the_archive_holds_is_not_read_again(tmp_path, provider):
    _, product, _ = provider
    area = acquisition.read_area(_area(tmp_path), buffer_m=500)
    archive = tmp_path / "archive"
    archive.mkdir()
    first = acquisition.plan_terrain(product, area, label="Test", archive=archive, filed=FILED)
    acquisition.acquire(first, archive, tmp_path / "staging")

    again = acquisition.plan_terrain(
        product, area, label="Test", archive=archive, filed=date(2026, 12, 1)
    )

    assert again.held and all(layer.held for layer in again.layers)
    assert {item["status"] for item in acquisition.acquire(again, archive, tmp_path / "s2")} == {
        "already held"
    }
    assert not (archive / acquisition.TERRAIN_SOURCES / "2026-12-01").exists()


def test_nothing_is_read_or_filed_over_an_existing_file(tmp_path, provider):
    _, product, _ = provider
    area = acquisition.read_area(_area(tmp_path), buffer_m=500)
    archive = tmp_path / "archive"
    plan = acquisition.plan_terrain(product, area, label="Test", archive=archive, filed=FILED)
    folder = archive.joinpath(*plan.layers[0].destination.split("/"))
    folder.mkdir(parents=True)
    (folder / plan.layers[1].name).write_bytes(b"other bytes")

    with pytest.raises(acquisition.TerrainAcquisitionError, match="already holds"):
        acquisition.acquire(plan, archive, tmp_path / "staging")
    assert sorted(path.name for path in folder.iterdir()) == [plan.layers[1].name]


def test_a_remote_file_that_changed_since_the_plan_is_not_read(tmp_path, provider):
    served, product, _ = provider
    area = acquisition.read_area(_area(tmp_path), buffer_m=500)
    archive = tmp_path / "archive"
    plan = acquisition.plan_terrain(product, area, label="Test", archive=archive, filed=FILED)
    served.etag = '"second"'

    with pytest.raises(acquisition.TerrainAcquisitionError, match="changed since"):
        acquisition.acquire(plan, archive, tmp_path / "staging")
    assert not archive.exists()


def test_the_window_holds_whole_pixels_of_the_buffered_area(tmp_path):
    transform = from_origin(WEST, NORTH, PIXEL, PIXEL)
    window = acquisition.native_window(transform, SIZE, SIZE, (96.5101, 45.9601, 96.5199, 45.9699))
    assert window == acquisition.Window(40, 120, 40, 40)
    with pytest.raises(acquisition.TerrainAcquisitionError, match="beyond"):
        acquisition.native_window(transform, SIZE, SIZE, (96.49, 45.96, 96.52, 45.97))


def test_the_command_plans_by_default_and_files_with_download(tmp_path, provider):
    area = _area(tmp_path)
    archive = tmp_path / "archive"
    archive.mkdir()
    arguments = [
        "intake", "terrain", "--area", str(area), "--archive", str(archive),
        "--out", str(tmp_path / "work"), "--name", "Test", "--buffer-m", "500",
    ]  # fmt: skip

    planned = CliRunner().invoke(app, arguments)
    assert planned.exit_code == 0, planned.output
    report = json.loads(planned.stdout)
    assert report["downloaded"] is False and report["filed"] == [] and not any(archive.iterdir())
    assert report["buffer_epsg"] == 32647

    fetched = CliRunner().invoke(app, [*arguments, "--download"])
    assert fetched.exit_code == 0, fetched.output
    assert len(json.loads(fetched.stdout)["filed"]) == 7

    inside = CliRunner().invoke(app, [*arguments[:6], "--out", str(archive / "w"), *arguments[8:]])
    assert inside.exit_code == 2 and "outside the archive" in inside.output
