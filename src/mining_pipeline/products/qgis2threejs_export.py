"""Optional QGIS 4 / Qgis2threejs 3.2.1 export of an existing qualified project.

Run this file with the installed QGIS Python interpreter and a JSON export job.
The pipeline's normal environment does not need QGIS or the plugin installed.
"""

from __future__ import annotations

import argparse
import configparser
import hashlib
import html
import importlib
import json
import os
import sys
import tempfile
from pathlib import Path


def file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def load_export_job(path: Path) -> dict:
    job = json.loads(Path(path).read_text(encoding="utf8"))
    if job.get("format_version") != "1.0.0":
        raise ValueError("Unsupported Qgis2threejs export job version")
    if not job.get("qualifications") or not all(
        isinstance(value, str) and value.strip() for value in job["qualifications"]
    ):
        raise ValueError("Export must retain explicit source and interpretation qualifications")
    if not job.get("sources"):
        raise ValueError("Export requires the project's local data dependencies")
    for record in (job["project"], job["settings"], *job["sources"]):
        source = Path(record["path"])
        if not source.is_absolute() or not source.is_file():
            raise ValueError(f"Export input must be an existing absolute file: {source}")
        if file_sha256(source) != record["sha256"]:
            raise ValueError(f"Export input content changed: {source.name}")
    plugin = Path(job["plugin_directory"])
    metadata = configparser.ConfigParser(interpolation=None)
    metadata.read(plugin / "metadata.txt", encoding="utf8")
    if metadata.get("general", "version", fallback="") != "3.2.1":
        raise ValueError("This optional exporter requires verified Qgis2threejs 3.2.1")
    return job


def require_physical_dem(dataset) -> None:
    """The plugin's GDAL terrain reader does not apply band scale or offset."""
    if dataset.RasterCount != 1:
        raise ValueError("3D terrain must contain one physical elevation band")
    band = dataset.GetRasterBand(1)
    scale, offset = band.GetScale(), band.GetOffset()
    if scale is not None and scale != 1 or offset is not None and offset != 0:
        raise ValueError("Materialize calibrated physical metres before Qgis2threejs export")
    if band.GetUnitType() not in {"m", "metre", "meter", "metres", "meters"}:
        raise ValueError("3D terrain must explicitly declare metre elevation units")


def export_job(job_path: Path) -> Path:
    job = load_export_job(job_path)
    destination = Path(job["output_directory"]).resolve()
    if destination.exists():
        raise FileExistsError("Choose a new output directory to preserve an existing export")
    plugin = Path(job["plugin_directory"]).resolve()
    sys.path.insert(0, str(plugin.parent))
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        qt = importlib.import_module("qgis.PyQt.QtCore")
        core = importlib.import_module("qgis.core")
        gdal = importlib.import_module("osgeo.gdal")
    except ImportError as error:
        raise RuntimeError(
            "Run this exporter with an installed QGIS 4 Python interpreter"
        ) from error
    if not 40000 <= core.Qgis.QGIS_VERSION_INT < 50000:
        raise ValueError("This optional exporter supports QGIS 4")
    qt.QCoreApplication.setAttribute(qt.Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".qgis2threejs-", dir=destination.parent) as temp:
        temporary = Path(temp)
        app = core.QgsApplication([], True, str(temporary / "profile"))
        app.initQgis()
        project = core.QgsProject.instance()
        try:
            importlib.import_module("Qgis2threejs.utils.logging").configureLoggers()
            settings_type = importlib.import_module(
                "Qgis2threejs.core.exportsettings"
            ).ExportSettings
            exporter_type = importlib.import_module(
                "Qgis2threejs.core.export.export"
            ).ThreeJSExporter
            if not project.read(job["project"]["path"]):
                raise ValueError("QGIS project could not be opened")
            declared = {Path(row["path"]).resolve() for row in job["sources"]}
            layers = list(project.mapLayers().values())
            for layer in layers:
                if not layer.isValid():
                    raise ValueError(f"QGIS layer is unavailable: {layer.name()}")
                source = Path(layer.source().split("|", 1)[0]).resolve()
                if source not in declared:
                    raise ValueError(
                        f"Project layer is outside hashed dependencies: {layer.name()}"
                    )
            settings = settings_type()
            if not settings.loadSettingsFromFile(job["settings"]["path"]):
                raise ValueError("Qgis2threejs export settings could not be opened")
            map_settings = core.QgsMapSettings()
            map_settings.setDestinationCrs(project.crs())
            map_settings.setLayers(project.layerTreeRoot().layerOrder())
            map_settings.setOutputSize(qt.QSize(1400, 900))
            map_settings.setExtent(
                project.viewSettings().defaultViewExtent().outputExtentFromLayer(project.crs())
            )
            settings.setMapSettings(map_settings)
            for layer in settings.layers(export_only=True):
                if layer.type == 0 and layer.mapLayer is not None:
                    dataset = gdal.Open(layer.mapLayer.source())
                    if dataset is None:
                        raise ValueError("Export terrain could not be opened by GDAL")
                    require_physical_dem(dataset)
                    dataset = None
            settings.setTitle(job["title"])
            settings.setWidgetProperties(
                "Label",
                {
                    "Header": '<span style="color:white;background:#18232de6;padding:8px;display:inline-block">'
                    + html.escape(job["title"])
                    + "</span>",
                    "Footer": '<span style="color:white;background:#18232de6;padding:8px;display:inline-block">'
                    + html.escape(" · ".join(job["qualifications"]))
                    + "</span>",
                },
            )
            staging = temporary / "web"
            staging.mkdir()
            settings.setOutputFilename(str(staging / "index.html"))
            exporter_type(settings=settings).export()
            receipt = {
                "format_version": "1.0.0",
                "qgis_version": core.Qgis.QGIS_VERSION,
                "plugin_version": "3.2.1",
                "job_sha256": file_sha256(Path(job_path)),
                "job": job,
                "outputs": [
                    {"path": str(p.relative_to(staging)), "sha256": file_sha256(p)}
                    for p in sorted(staging.rglob("*"))
                    if p.is_file()
                ],
            }
            (staging / "export_receipt.json").write_text(
                json.dumps(receipt, indent=2, ensure_ascii=False), encoding="utf8"
            )
            staging.rename(destination)
        finally:
            project.clear()
            app.exitQgis()
    return destination / "index.html"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "job", type=Path, help="JSON job binding project, settings, sources and qualifications"
    )
    args = parser.parse_args()
    print(export_job(args.job))


if __name__ == "__main__":
    main()
