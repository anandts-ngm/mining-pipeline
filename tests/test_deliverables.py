"""Final-package assembly: collection plan, size routing, verification, integrity."""

from __future__ import annotations

from pathlib import Path

from mining_pipeline.core.datasets.run_artifacts import RunOutputArtifact
from mining_pipeline.engine.publication import deliverables


def _phase_dir(tmp_path: Path, phase: str, files: dict[str, bytes]) -> Path:
    root = tmp_path / f"phase_{phase}"
    for relative, content in files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    return root


def _artifacts(phase_dirs: dict[str, Path]) -> dict[str, tuple[RunOutputArtifact, ...]]:
    return {
        phase_id: tuple(
            RunOutputArtifact(
                path=f"phases/{phase_id}/{path.relative_to(root).as_posix()}",
                sha256=deliverables.sha256_of(path),
                size_bytes=path.stat().st_size,
            )
            for path in sorted(root.rglob("*"))
            if path.is_file() and not path.name.startswith("~$")
        )
        for phase_id, root in phase_dirs.items()
    }


def test_collect_routes_by_plan_and_reports_missing_and_duplicates(tmp_path: Path):
    package = tmp_path / "package"
    phase_dirs = {
        "07": _phase_dir(
            tmp_path,
            "07",
            {
                "05_Lab_Submission/Register_v01.xlsx": b"a" * 10,
                "05_Lab_Submission/~$Register_v01.xlsx": b"lock",
            },
        ),
        "09": _phase_dir(tmp_path, "09", {"05_QAQC/Register_v01.xlsx": b"b" * 10}),
    }
    collected, missing, duplicates = deliverables.collect(
        phase_dirs, _artifacts(phase_dirs), package
    )
    names = {(item.source_phase, item.name) for item in collected}
    # Both colliding files are retained; the later one gains a phase prefix.
    assert ("07", "Register_v01.xlsx") in names
    assert len(collected) == 2
    assert any("Register_v01.xlsx" in finding for finding in duplicates)
    assert "10" in missing and "11" in missing
    packaged = package / "06_Assay_and_QAQC_Tables" / "Register_v01.xlsx"
    assert packaged.is_file()
    assert (package / "06_Assay_and_QAQC_Tables" / "P09_Register_v01.xlsx").is_file()


def test_collect_versions_only_the_packaged_copy(tmp_path: Path):
    phase_dirs = {
        "03": _phase_dir(tmp_path, "03", {"Method_Note.md": b"method"}),
    }

    collected, _, _ = deliverables.collect(phase_dirs, _artifacts(phase_dirs), tmp_path / "package")

    assert collected[0].source_path.name == "Method_Note.md"
    assert collected[0].name == "Method_Note_v01.md"
    assert collected[0].packaged_path == tmp_path / "package" / "01_Reports" / "Method_Note_v01.md"


def test_oversize_files_are_referenced_not_copied(tmp_path: Path):
    package = tmp_path / "package"
    phase_dirs = {
        "05": _phase_dir(tmp_path, "05", {"orthomosaic_v01.tif": b"x" * 2048}),
    }
    collected, _, _ = deliverables.collect(
        phase_dirs, _artifacts(phase_dirs), package, copy_limit_bytes=1024
    )
    assert len(collected) == 1
    item = collected[0]
    assert not item.copied
    rows = deliverables.checksum_rows(collected)
    assert rows[0]["algorithm"] == "sha256"
    inventory = deliverables.build_inventory(collected)
    assert inventory.iloc[0]["included_as"] in {
        "hardlink (oversize)",
        "archive stream (oversize)",
    }


def test_naming_findings_catch_the_guides_bad_examples():
    findings = deliverables.naming_findings(
        [
            "final report last.pdf",
            "new_map_copy_v01.tif",
            "Buduunkhad_Target_Ranking_v01.xlsx",
            "target_ranking_final_final.xlsx",
        ]
    )
    joined = " | ".join(findings)
    assert "final report last.pdf" in joined
    assert "new_map_copy_v01.tif" in joined
    assert "final_final" in joined
    assert "Buduunkhad_Target_Ranking_v01.xlsx" not in joined


def test_checksums_and_archive_round_trip(tmp_path: Path):
    package = tmp_path / "package"
    phase_dirs = {"09": _phase_dir(tmp_path, "09", {"Register_v01.xlsx": b"payload"})}
    collected, _, _ = deliverables.collect(phase_dirs, _artifacts(phase_dirs), package)
    rows = deliverables.checksum_rows(collected)
    assert rows[0]["algorithm"] == "sha256"
    packaged = collected[0].packaged_path
    assert packaged is not None
    assert rows[0]["hash"] == deliverables.sha256_of(packaged)
    archive = tmp_path / "archive.zip"
    members = deliverables.write_archive(package, archive)
    assert members == 1 and archive.stat().st_size > 0


def test_archive_streams_an_oversize_file_when_hardlinking_is_unavailable(
    tmp_path: Path, monkeypatch
):
    import zipfile

    package = tmp_path / "package"
    phase_dirs = {"05": _phase_dir(tmp_path, "05", {"Cloud_v01.laz": b"point-cloud"})}
    monkeypatch.setattr(deliverables.os, "link", lambda *_args: (_ for _ in ()).throw(OSError()))
    collected, _, _ = deliverables.collect(
        phase_dirs, _artifacts(phase_dirs), package, copy_limit_bytes=1
    )
    assert collected[0].packaged_path is None

    archive = tmp_path / "archive.zip"
    deliverables.write_archive(package, archive, files=tuple(collected))

    with zipfile.ZipFile(archive) as opened:
        name = "04_Drone_LiDAR_Orthomosaic_PointCloud/Cloud_v01.laz"
        assert opened.read(name) == b"point-cloud"


def test_readability_findings_flag_zero_byte_files(tmp_path: Path):
    package = tmp_path / "package"
    phase_dirs = {"09": _phase_dir(tmp_path, "09", {"Empty_v01.csv": b""})}
    collected, _, _ = deliverables.collect(phase_dirs, _artifacts(phase_dirs), package)
    assert collected
    assert deliverables.readability_findings(collected)
    phase_dirs = {"09": _phase_dir(tmp_path, "09b", {"Empty_v01.xlsx": b""})}
    collected, _, _ = deliverables.collect(phase_dirs, _artifacts(phase_dirs), package)
    findings = deliverables.readability_findings(collected)
    assert findings and "Empty_v01.xlsx" in findings[0]


def test_readability_findings_open_structured_binary_formats(tmp_path: Path):
    package = tmp_path / "package"
    phase_dirs = {
        "05": _phase_dir(
            tmp_path,
            "05",
            {
                "Broken_v01.tif": b"not a geotiff",
                "Broken_v01.vrt": b"<VRTDataset>",
                "Broken_v01.pdf": b"not a pdf",
                "Broken_v01.las": b"not a las file",
            },
        )
    }
    collected, _, _ = deliverables.collect(phase_dirs, _artifacts(phase_dirs), package)

    findings = " | ".join(deliverables.readability_findings(collected))

    for name in ("Broken_v01.tif", "Broken_v01.vrt", "Broken_v01.pdf", "Broken_v01.las"):
        assert name in findings


def test_point_cloud_crs_is_read_from_las_header(tmp_path: Path):
    import laspy
    import numpy as np
    from pyproj import CRS

    path = tmp_path / "Cloud_v01.las"
    header = laspy.LasHeader(point_format=3, version="1.4")
    header.add_crs(CRS.from_epsg(32647))
    cloud = laspy.LasData(header)
    cloud.x = np.array([500000.0])
    cloud.y = np.array([5000000.0])
    cloud.z = np.array([1200.0])
    cloud.write(str(path))

    assert deliverables.crs_of(path) == "EPSG:32647"


def test_compound_raster_crs_uses_its_horizontal_epsg(tmp_path: Path):
    import numpy as np
    import rasterio
    from pyproj import CRS
    from pyproj.crs import CompoundCRS
    from rasterio.transform import from_origin

    path = tmp_path / "Orthomosaic_v01.tif"
    compound = CompoundCRS(
        "WGS 84 / UTM zone 47N + Baltic 1977 height",
        [CRS.from_epsg(32647), CRS.from_epsg(5705)],
    )
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=2,
        width=2,
        count=1,
        dtype="uint8",
        crs=compound.to_wkt(),
        transform=from_origin(322_000, 5_091_000, 1, 1),
    ) as target:
        target.write(np.ones((2, 2), dtype="uint8"), 1)

    assert deliverables.crs_of(path) == "EPSG:32647"


def test_master_geopackage_preserves_spatial_layers_and_attribute_tables(tmp_path: Path):
    import geopandas as gpd
    import pandas as pd
    import pyogrio
    from shapely.geometry import Point

    from mining_pipeline.core.spatial import vector_io

    phase = tmp_path / "phase_03"
    source = phase / "evidence.gpkg"
    vector_io.write_layer(
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"name": ["target"]},
            geometry=[Point(300000, 5040000)],
            crs="EPSG:32647",
        ),
        source,
        layer="points",
    )
    vector_io.write_attribute_table(
        pd.DataFrame({"feature_id": ["A-1"], "value": [7.5]}),
        source,
        layer="attributes",
    )
    assert deliverables.crs_of(source) == "EPSG:32647"
    phase_dirs = {"03": phase}
    collected, _, _ = deliverables.collect(phase_dirs, _artifacts(phase_dirs), tmp_path / "package")

    master = tmp_path / "master.gpkg"
    trace = deliverables.write_master_geopackage(collected, master, target_epsg=32647)

    points = gpd.read_file(master, layer="p03_points")
    attributes = pyogrio.read_dataframe(master, layer="p03_attributes")
    assert points.crs.to_epsg() == 32647 and len(points) == 1
    assert attributes.loc[0, "feature_id"] == "A-1"
    assert set(attributes["_package_phase"]) == {"03"}
    assert {item["source_layer"] for item in trace} == {"points", "attributes"}
