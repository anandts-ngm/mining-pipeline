"""A finished ``remote-sensing.process`` run, read for its package.

The run's inventory (``Satellite_Evidence.json``) is read through
``core.remote_sensing.processing.load_evidence``, which checks the inventory's identity and every
product's bytes, contract and grid, so the package draws only products the run sealed. Beside
each product stand its spectral declaration (bands, formula, stages, limitations), how the run's
own QGIS project styled it (``Satellite_Layer_Styles.json``) and the run's measure of its usable
coverage of the area. Nothing here computes a scientific quantity.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = ["SENSOR_LABELS", "Product", "SatelliteRun", "Scene", "read_run"]

#: The order the package draws sensors in: the optical scenes first, then the hyperspectral and
#: thermal ones. A sensor not listed follows them.
SENSOR_ORDER = ("SENTINEL2", "EMIT", "ASTER", "ASTER_GED", "ECOSTRESS")
SENSOR_LABELS = {
    "SENTINEL2": "Sentinel-2",
    "EMIT": "EMIT",
    "ASTER": "ASTER",
    "ASTER_GED": "ASTER GED",
    "ECOSTRESS": "ECOSTRESS",
}
#: Sentinel-2 band names as the run writes them into its formulas (``B11/B08``).
_S2_BAND = re.compile(r"\bB(?:0[1-9]|1[0-2]|8A)\b")


@dataclass(frozen=True)
class Product:
    """One verified product of the run.

    ``purpose`` is the role the run's QGIS project gave the layer (``optical_context``,
    ``geological_support``, ``quality``...), empty where the run drew none; ``style`` is that
    layer's record. ``provider_names`` gives a mineral identification's provider library record
    by class code, from the contract's class legend.
    """

    scene: str
    sensor: str
    name: str
    path: Path
    file: str
    quantity: str
    unit: str
    purpose: str
    bands: int
    descriptions: tuple[str, ...]
    spectral: Any
    native_m: float | None
    style: dict[str, Any]
    coverage: dict[str, Any] | None
    provider_names: dict[int, str]

    @property
    def key(self) -> tuple[str, str]:
        return (self.scene, self.name)

    @property
    def formula_bands(self) -> tuple[Any, ...]:
        """The spectral bands the product's own formula names (``B11/B08``), else every science
        band its contract declares."""

        named = {band for text in self.descriptions for band in _S2_BAND.findall(text)}
        science = [band for band in self.spectral.bands if band.role == "science"]
        chosen = [band for band in science if band.band_id in named]
        return tuple(chosen or science)

    @property
    def stage(self) -> dict[str, tuple[str, str]]:
        """Each processing stage's status and basis, by stage name."""

        return {item.name: (item.status, item.basis) for item in self.spectral.stages}


@dataclass(frozen=True)
class Scene:
    """One scene of the run: its sensor, provider product and version, the date it was
    acquired (none for a multi-year composite), and its products in the run's order; a scene the
    run found ``unavailable`` keeps its reason and has none."""

    id: str
    sensor: str
    status: str
    reason: str
    product: str
    version: str
    acquired: str | None
    products: tuple[Product, ...]

    @property
    def sensor_label(self) -> str:
        return SENSOR_LABELS.get(self.sensor, self.sensor)

    @property
    def source(self) -> str:
        """The sensor and provider product, as ``EMIT L2A`` or ``Sentinel-2 L2A SAFE``."""

        if self.product.startswith(self.sensor_label):
            return self.product
        return f"{self.sensor_label} {self.product}".strip()

    @property
    def date(self) -> str:
        return self.acquired or "-"


@dataclass(frozen=True)
class SatelliteRun:
    """The run: its scientific folder and id, its scenes in drawing order, the run's coverage
    rows (``area_coverage``), its limitations, its view profile and the layers its QGIS project
    could not draw."""

    folder: Path
    run_id: str
    scenes: tuple[Scene, ...]
    coverage: tuple[dict[str, Any], ...]
    limitations: tuple[str, ...]
    profile: str
    not_rendered: tuple[dict[str, Any], ...]

    @property
    def products(self) -> tuple[Product, ...]:
        return tuple(product for scene in self.scenes for product in scene.products)

    def scene(self, scene_id: str) -> Scene:
        return next(scene for scene in self.scenes if scene.id == scene_id)


def read_run(folder: Path) -> SatelliteRun:
    """The ``remote-sensing.process`` run whose scientific folder is ``folder``.

    Refused: a folder that is not such a run (``sheet_package.run_folder``) and a run whose
    inventory or products no longer match what the run recorded (``processing.load_evidence``).
    """

    import rasterio

    from mining_pipeline.core.datasets.scientific_contract import ScientificDatasetContract
    from mining_pipeline.core.remote_sensing import processing
    from mining_pipeline.core.remote_sensing.spectral_contract import read_spectral_processing
    from mining_pipeline.products.satellite import LAYER_STYLES
    from mining_pipeline.products.sheet_package import run_folder

    folder, run_id = run_folder(Path(folder), "remote-sensing.process", processing.MANIFEST)
    records = processing.load_evidence(folder / processing.MANIFEST)
    inventory = json.loads((folder / processing.MANIFEST).read_text(encoding="utf-8"))
    styles_path = folder / LAYER_STYLES
    styles = json.loads(styles_path.read_text(encoding="utf-8")) if styles_path.is_file() else {}
    styled = {
        (str(item.get("scene_id")), str(item["name"])): item for item in styles.get("layers", [])
    }
    coverage = {
        (str(row.get("scene_id")), str(row["product"])): row
        for row in inventory.get("area_coverage") or []
        if row.get("area_id") is None
    }
    products: dict[str, list[Product]] = {}
    for record in records:
        path = Path(record["path"])
        contract = ScientificDatasetContract.model_validate_json(
            Path(record["contract"]).read_text(encoding="utf-8")
        )
        spectral = read_spectral_processing(contract)
        with rasterio.open(path) as dataset:
            count = dataset.count
            descriptions = tuple(text or "" for text in dataset.descriptions)
        key = (str(record["scene_id"]), str(record["name"]))
        style = styled.get(key, {})
        native = contract.spatial.native_resolution
        products.setdefault(key[0], []).append(
            Product(
                scene=key[0],
                sensor=str(record.get("sensor") or ""),
                name=key[1],
                path=path,
                file=path.resolve().relative_to(folder.resolve()).as_posix(),
                quantity=spectral.output_quantity,
                unit=contract.quantities[0].unit or "1",
                purpose=str(style.get("purpose") or ""),
                bands=count,
                descriptions=descriptions,
                spectral=spectral,
                native_m=float(native[0]) if native else None,
                style=style,
                coverage=coverage.get(key),
                provider_names=_provider_names(contract.provenance.parameters.get("class_legend")),
            )
        )
    declared = {
        str(item.get("id")): item
        for item in (inventory.get("specification") or {}).get("scenes", [])
    }
    scenes = [
        _scene(row, declared.get(str(row["id"]), {}), products.get(str(row["id"]), []))
        for row in inventory.get("scenes") or []
    ]
    rank = {sensor: index for index, sensor in enumerate(SENSOR_ORDER)}
    scenes.sort(key=lambda s: (rank.get(s.sensor, len(rank)), s.acquired or "", s.id))
    return SatelliteRun(
        folder=folder,
        run_id=run_id,
        scenes=tuple(scenes),
        coverage=tuple(inventory.get("area_coverage") or ()),
        limitations=tuple(dict.fromkeys(str(item) for item in inventory.get("limitations") or ())),
        profile=str(
            styles.get("profile") or (inventory.get("specification") or {}).get("profile") or ""
        ),
        not_rendered=tuple(styles.get("not_rendered") or ()),
    )


def _scene(row: dict[str, Any], declared: dict[str, Any], products: list[Product]) -> Scene:
    from mining_pipeline.products.satellite_background import scene_date

    spectral = products[0].spectral if products else None
    acquired = declared.get("acquisition_time") or (spectral.acquisition_time if spectral else None)
    if not acquired and scene_date(str(row["id"])) != str(row["id"]):
        acquired = scene_date(str(row["id"]))
    return Scene(
        id=str(row["id"]),
        sensor=str(row.get("sensor") or (products[0].sensor if products else "")),
        status=str(row.get("status") or ""),
        reason=str(row.get("reason") or ""),
        product=str(declared.get("product") or (spectral.source_product if spectral else "")),
        version=str(
            declared.get("version") or (spectral.processing_version if spectral else "") or ""
        ),
        acquired=str(acquired)[:10] if acquired else None,
        products=tuple(products),
    )


def _provider_names(legend: Any) -> dict[int, str]:
    """A provider class legend as names by code: EMIT L2B's lists of library ``index`` and
    ``name``, or a ``code_labels`` mapping; empty where the contract holds neither."""

    if not isinstance(legend, dict):
        return {}
    if isinstance(legend.get("index"), list) and isinstance(legend.get("name"), list):
        return {
            int(code): str(name)
            for code, name in zip(legend["index"], legend["name"], strict=False)
        }
    labels = legend.get("code_labels")
    if isinstance(labels, dict):
        return {int(code): str(name) for code, name in labels.items()}
    return {}
