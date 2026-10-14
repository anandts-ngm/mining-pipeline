"""Process declared satellite acquisitions into one portable, qualified evidence inventory."""

from __future__ import annotations

import json
import re
from dataclasses import asdict
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast

from mining_pipeline.core.datasets.evidence import (
    EvidenceExecutionMode,
    EvidenceRole,
    PhaseEvidenceProduct,
)
from mining_pipeline.core.datasets.fingerprints import sha256_file, sha256_value
from mining_pipeline.core.datasets.run_artifacts import require_regular_file_under
from mining_pipeline.core.datasets.scientific_contract import (
    ScientificDatasetContract,
    canonical_parameters,
)
from mining_pipeline.core.remote_sensing import landsat, sentinel
from mining_pipeline.core.remote_sensing.satellite_common import (
    NoUsableData,
    resolve_path,
    verify_product,
)
from mining_pipeline.core.remote_sensing.spectral_contract import read_spectral_processing
from mining_pipeline.strict_json import load_json

STANDARD = {
    "SENTINEL2": "regional VNIR/SWIR surface-reflectance base",
    "LANDSAT": "VNIR/SWIR historical surface-reflectance and separate thermal context",
    "ENMAP": "hyperspectral surface-reflectance and declared absorption evidence",
    "PRISMA": "hyperspectral surface-reflectance and declared absorption evidence",
    "EMIT": "surface-reflectance and provider mineral-identification evidence",
    "ASTER_GED": "historical composite multispectral emissivity",
    "ASTER": "archived calibrated spectral and thermal evidence",
    "ECOSTRESS": "dated emissivity and separate surface-temperature context",
}
MANIFEST = "Satellite_Evidence.json"
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")


def _scenes(spec: dict) -> list[dict]:
    scenes = spec.get("scenes")
    if not isinstance(scenes, list) or not scenes:
        raise ValueError("satellite processing requires a nonempty scenes list")
    ids = []
    for scene in scenes:
        if not isinstance(scene, dict) or not _SAFE_ID.fullmatch(str(scene.get("id", ""))):
            raise ValueError("each satellite scene requires a unique safe id")
        if scene.get("sensor") not in STANDARD:
            raise ValueError(f"unsupported satellite sensor: {scene.get('sensor')}")
        ids.append(scene["id"])
    if len(set(ids)) != len(ids):
        raise ValueError("satellite scene ids must be unique")
    return scenes


def plan_scenes(spec: dict) -> list[dict]:
    """Resolve explicitly requested downstream products before their source bands are processed."""
    scenes = [dict(scene) for scene in _scenes(spec)]
    profile = spec.get("profile", "essentials")
    if profile not in {"essentials", "all"}:
        raise ValueError("satellite profile must be essentials or all")
    indexed = {scene["id"]: scene for scene in scenes}
    for scene in scenes:
        scene.setdefault("product_profile", profile)
        if scene["product_profile"] not in {"essentials", "all"}:
            raise ValueError("scene product_profile must be essentials or all")
        if "products" in scene:
            products = scene["products"]
            if (
                not isinstance(products, list)
                or not products
                or any(not isinstance(p, str) or not p.strip() for p in products)
            ):
                raise ValueError("scene products must be a nonempty list of product names")
            if len(set(products)) != len(products):
                raise ValueError("scene products must be unique")
            scene["products"] = list(products)
    requested: dict[str, list[str]] = {identifier: [] for identifier in indexed}
    mosaics = {f"mosaic:{item['id']}": item for item in spec.get("mosaics", ())}
    if len(mosaics) != len(spec.get("mosaics", ())):
        raise ValueError("mosaic ids must be unique")

    def require_product(identifier: str | None, name: str):
        if identifier is None:
            if len(scenes) != 1:
                raise ValueError("multi-scene product planning requires a scene_id selector")
            identifier = scenes[0]["id"]
        if identifier in mosaics:
            if name != mosaics[identifier]["id"]:
                raise ValueError("screening names a product not produced by the selected mosaic")
            return
        if identifier not in indexed:
            raise ValueError(f"product selection names an unknown scene: {identifier}")
        if name not in requested[identifier]:
            requested[identifier].append(name)

    for definition in spec.get("mosaics", ()):
        for item in definition["inputs"]:
            if str(item["scene_id"]).startswith("mosaic:"):
                raise ValueError("mosaic inputs must select original scene products")
            require_product(item["scene_id"], item["name"])
    for rule in spec.get("screening", ()):
        require_product(rule.get("scene_id"), rule["product_name"])
    for scene in scenes:
        required = requested[scene["id"]]
        if required and ("products" in scene or scene["product_profile"] != "all"):
            scene["products"] = list(dict.fromkeys([*scene.get("products", ()), *required]))
    return scenes


def _adapter(scene: dict):
    if scene["sensor"] in {"ENMAP", "PRISMA", "EMIT"}:
        from mining_pipeline.core.remote_sensing import hyperspectral

        return hyperspectral
    if scene["sensor"] in {"ASTER_GED", "ECOSTRESS"} or scene.get("product") == "AST05":
        from mining_pipeline.core.remote_sensing import thermal

        return thermal
    return None


def _aster_options(scene: dict, base: Path) -> dict:
    if "corrected_products" in scene:
        raise ValueError("ASTER corrected_products belong in scene.processing")
    options = dict(scene.get("processing", {}))
    products = options.get("corrected_products", ())
    if not isinstance(products, list | tuple):
        raise ValueError("ASTER corrected_products must be a list of provider product declarations")
    resolved = []
    for product in products:
        item = dict(product)
        item["bands"] = {
            band: dict(value, path=str(resolve_path(value["path"], base=base)))
            for band, value in product["bands"].items()
        }
        if item.get("valid_mask"):
            item["valid_mask"] = str(resolve_path(item["valid_mask"], base=base))
        resolved.append(item)
    if products:
        options["corrected_products"] = tuple(resolved)
    return options


def source_paths(spec: dict, *, base: Path) -> tuple[Path, ...]:
    paths = []
    if spec.get("boundary"):
        from mining_pipeline.core.spatial.sidecars import find_sidecars

        boundary = resolve_path(spec["boundary"], base=base)
        paths.extend((boundary, *find_sidecars(boundary)))
    for scene in plan_scenes(spec):
        adapter = _adapter(scene)
        if adapter is not None:
            paths.extend(adapter.source_paths(scene, base=base))
        elif scene["sensor"] == "LANDSAT":
            metadata = resolve_path(scene["metadata"], base=base)
            selected = landsat.select_products(
                metadata, scene.get("products"), profile=scene["product_profile"]
            )
            paths.extend(landsat.scene_files(metadata, products=selected))
        elif scene["sensor"] == "SENTINEL2":
            paths.append(resolve_path(scene["source"], base=base))
        elif scene["sensor"] == "ASTER":
            paths.append(resolve_path(scene["source"], base=base))
            for product in _aster_options(scene, base).get("corrected_products", ()):
                paths.extend(Path(band["path"]) for band in product["bands"].values())
                if product.get("valid_mask"):
                    paths.append(Path(product["valid_mask"]))
    return tuple(dict.fromkeys(paths))


def _record(
    path: Path, contract: ScientificDatasetContract, name: str, *, contract_root: Path | None = None
) -> dict:
    import rasterio

    declaration = read_spectral_processing(contract)
    with rasterio.open(path) as raster:
        parameters = contract.provenance.parameters | {
            "grid": {
                "crs": raster.crs.to_wkt() if raster.crs else None,
                "transform": list(raster.transform)[:6],
                "width": raster.width,
                "height": raster.height,
                "count": raster.count,
            }
        }
    root = contract_root or path.parent
    payloads = []
    for asset in contract.provenance.payloads:
        if asset.path is None:
            raise ValueError("satellite payload must declare its relative path")
        payload = require_regular_file_under(
            root, path.parent / asset.path, description="satellite canonical payload"
        )
        payloads.append(asset.model_copy(update={"path": payload.relative_to(root).as_posix()}))
    contract = contract.model_copy(
        update={
            "provenance": contract.provenance.model_copy(
                update={
                    "parameters_json": canonical_parameters(parameters),
                    "payloads": tuple(payloads),
                }
            )
        }
    )
    sidecar = root / path.with_suffix(".contract.json").name
    sidecar.write_text(contract.model_dump_json(indent=2), encoding="utf8")
    return {
        "path": str(path.resolve()),
        "contract": str(sidecar.resolve()),
        "sha256": sha256_file(path),
        "contract_sha256": sha256_file(sidecar),
        "name": name,
        "quantity": declaration.output_quantity,
        "evidence_role": "surface_spectral_support"
        if declaration.output_quantity in {"surface_reflectance", "spectral_index"}
        else "context",
    }


def _optical(scene: dict, spec: dict, output: Path, base: Path, *, aoi=None) -> dict:
    if scene["sensor"] == "LANDSAT":
        source = resolve_path(scene["metadata"], base=base)
        selected = landsat.select_products(
            source, scene.get("products"), profile=scene["product_profile"]
        )
        result = landsat.normalize_scene(
            source,
            output,
            policy=landsat.QAPolicy(**scene.get("qa", {})),
            products=selected,
            aoi=aoi,
        )
        products = [
            _record(
                output / item["file"],
                ScientificDatasetContract.model_validate_json(
                    json.dumps(item["scientific_contract"])
                ),
                name,
            )
            for name, item in result.manifest["products"].items()
        ]
        return {"products": products, "limitations": result.manifest.get("gaps", [])}
    if not spec.get("boundary"):
        raise ValueError("Sentinel/archived ASTER processing requires a declared boundary")
    boundary = aoi
    if boundary is None:
        raise ValueError("optical AOI was not resolved from the declared boundary")
    epsg = int(spec["epsg"])
    output.mkdir(parents=True, exist_ok=True)
    if scene["sensor"] == "SENTINEL2":
        selected = sentinel.select_products(scene.get("products"), profile=scene["product_profile"])
        result = sentinel.process_safe_archive(
            resolve_path(scene["source"], base=base),
            boundary,
            {name: output / f"{name}.tif" for name in selected or sentinel.PRODUCT_KEYS},
            output / "Sentinel_Processing.json",
            source_run_id=scene.get("source_run_id", "external-acquisition"),
            processing_run_id=spec.get("run_id", "satellite-processing"),
            target_epsg=epsg,
            target_resolution_m=float(scene.get("resolution_m", 20.0)),
            clip_buffer_m=int(scene.get("clip_buffer_m", 0)),
            products=selected,
        )
        return {
            "products": [
                _record(output / item.path, item.scientific_contract, item.product)
                for item in result.record.outputs
            ],
            "limitations": [result.record.limitation],
        }
    from mining_pipeline.core.remote_sensing import aster_support

    selected = aster_support.select_products(
        scene.get("products"), profile=scene["product_profile"]
    )
    result = aster_support.process_support_scene(
        resolve_path(scene["source"], base=base),
        output / "native",
        boundary,
        target_epsg=epsg,
        data_prefix=scene["id"],
        source_run_id=scene.get("source_run_id", "external-acquisition"),
        processing_run_id=spec.get("run_id", "satellite-processing"),
        products=selected,
        **_aster_options(scene, base),
    )
    products = []
    for item in result.metadata["products"]:
        contract_value = item.get("scientific_contract")
        if contract_value is not None:
            products.append(
                _record(
                    result.record_path.parent / item["path"],
                    ScientificDatasetContract.model_validate_json(json.dumps(contract_value)),
                    str(item.get("product", Path(item["path"]).stem)),
                    contract_root=output,
                )
            )
    return {"products": products, "limitations": [result.metadata["limitation"]]}


def _dependencies(spec, sources):
    code = [
        *Path(__file__).parent.glob("*.py"),
        Path(__file__).parents[1] / "datasets/scientific_contract.py",
        Path(__file__).parents[1] / "spatial/raster_writers.py",
    ]
    software = {}
    for name in ("numpy", "rasterio", "pyproj", "pydantic", "geopandas", "shapely", "h5py"):
        try:
            software[name] = version(name)
        except PackageNotFoundError:
            software[name] = "unavailable"
    return {
        "specification": spec,
        "sources": sources,
        "code": {
            path.relative_to(Path(__file__).parents[1]).as_posix(): sha256_file(path)
            for path in sorted(code)
        },
        "software": software,
    }


def _summary(document, output, support=None):
    return {
        "manifest": str(output / MANIFEST),
        "scenes": document["scenes"],
        "layers": len(document["products"]),
        "limitations": document["limitations"],
        "status": "completed" if document["products"] else "unavailable",
        "phase_evidence_products": [] if support is None else support["phase_evidence_products"],
        "screening": None if support is None else support.get("facts"),
    }


def _run_scene(scene, spec, output, base, aoi):
    destination = output / scene["id"]
    if destination.exists():
        raise ValueError("satellite scene destination already exists; use a new output directory")
    with TemporaryDirectory(prefix=f".{scene['id']}-", dir=output) as temporary:
        staging = Path(temporary) / scene["id"]
        adapter = _adapter(scene)
        result = (
            adapter.process_scene(scene, staging, base=base, aoi=aoi)
            if adapter is not None
            else _optical(scene, spec, staging, base, aoi=aoi)
        )
        if not result.get("products"):
            raise NoUsableData("acquisition has no requested usable satellite products")
        paths = []
        for record in result["products"]:
            verify_product(record)
            paths.append(
                {
                    key: require_regular_file_under(
                        staging, Path(record[key]), description="satellite output"
                    ).relative_to(staging)
                    for key in ("path", "contract")
                }
            )
        staging.rename(destination)
        for record, relative in zip(result["products"], paths, strict=True):
            for key, value in relative.items():
                record[key] = str(destination / value)
    return result


def process(spec: dict, output_dir: Path, *, base: Path) -> dict:
    """Process each acquisition once; catalogue every output with its scientific contract.

    Pixel QA is evaluated inside each acquisition. A scene-wide cloud percentage is metadata,
    never a rejection of the clear part of a licence. This inventory does not turn surface
    measurements into calibrated mineralisation probabilities or independent evidence votes.
    """
    scenes = plan_scenes(spec)
    output = Path(output_dir).resolve()
    paths = source_paths(spec, base=base)
    if any(path.resolve().is_relative_to(output) for path in paths):
        raise ValueError("satellite outputs cannot replace their original inputs")
    before = {str(path): sha256_file(path) for path in paths}
    dependency = _dependencies(spec, before)
    output.mkdir(parents=True, exist_ok=True)
    if (output / MANIFEST).is_file():
        existing = cast(dict[str, Any], load_json(output / MANIFEST))
        load_evidence(output / MANIFEST)
        if existing.get("dependencies") != dependency:
            raise ValueError(
                "satellite output dependencies changed; preserve it and use a new output directory"
            )
        support = None
        if existing.get("support_manifest"):
            from mining_pipeline.core.remote_sensing.evidence_products import load_support

            load_support(
                output / existing["support_manifest"]["path"], target_epsg=int(spec["epsg"])
            )
            publications = [
                PhaseEvidenceProduct(
                    **(
                        item
                        | {
                            "evidence_role": EvidenceRole(item["evidence_role"]),
                            "eligible_phases": tuple(item["eligible_phases"]),
                            "eligible_modes": tuple(
                                EvidenceExecutionMode(mode) for mode in item["eligible_modes"]
                            ),
                            "limitations": tuple(item["limitations"]),
                        }
                    )
                )
                for item in existing.get("evidence_publications", [])
            ]
            support = {
                "phase_evidence_products": publications,
                "facts": existing.get("screening_facts"),
            }
        return dict(_summary(existing, output, support), cache_reused=True)
    aoi = None
    if spec.get("area_id_column") is not None and not spec.get("boundary"):
        raise ValueError("area_id_column requires a licence boundary")
    if spec.get("boundary"):
        import geopandas as gpd

        aoi = gpd.read_file(resolve_path(spec["boundary"], base=base))
        if aoi.crs is None or aoi.empty or not aoi.geometry.is_valid.all():
            raise ValueError("satellite boundary must contain valid geometry in a declared CRS")
        identity_column = spec.get("area_id_column")
        if identity_column is not None and (
            identity_column not in aoi.columns or aoi[identity_column].isna().any()
        ):
            raise ValueError("area_id_column must identify every licence polygon")
    rows, records, limitations = [], [], []
    for scene in scenes:
        try:
            result = _run_scene(scene, spec, output, base, aoi)
        except NoUsableData as error:
            rows.append(
                {
                    "id": scene["id"],
                    "sensor": scene["sensor"],
                    "status": "unavailable",
                    "reason": str(error),
                    "products": 0,
                }
            )
            limitations.append(f"{scene['id']}: {error}")
            continue
        for item in result["products"]:
            verify_product(item)
            record = dict(item, scene_id=scene["id"], sensor=scene["sensor"])
            records.append(record)
        rows.append(
            {
                "id": scene["id"],
                "sensor": scene["sensor"],
                "status": "completed",
                "product_profile": scene["product_profile"],
                "requested_products": scene.get("products"),
                "products": len(result["products"]),
                "facts": result.get("facts", {}),
            }
        )
        limitations.extend(result.get("limitations", []))
    unavailable = {row["id"] for row in rows if row["status"] == "unavailable"}
    mosaic_status = []
    if spec.get("mosaics"):
        from mining_pipeline.core.remote_sensing.mosaics import build_mosaics

        for definition in spec["mosaics"]:
            missing = [item for item in definition["inputs"] if item["scene_id"] in unavailable]
            usable_inputs = [
                item for item in definition["inputs"] if item["scene_id"] not in unavailable
            ]
            if not usable_inputs:
                unavailable.add(f"mosaic:{definition['id']}")
                mosaic_status.append(
                    {
                        "id": definition["id"],
                        "status": "unavailable",
                        "reason": "Every selected acquisition has no usable observations.",
                        "unavailable_inputs": missing,
                    }
                )
            else:
                resolved = dict(
                    definition,
                    inputs=usable_inputs,
                    requested_inputs=definition["inputs"],
                    unavailable_inputs=missing,
                )
                records.extend(build_mosaics(records, [resolved], output, base=base))
                mosaic_status.append(
                    {"id": definition["id"], "status": "completed", "unavailable_inputs": missing}
                )
    coverage = []
    if aoi is not None:
        from mining_pipeline.core.remote_sensing.coverage import area_coverage

        identity_column = spec.get("area_id_column")
        if identity_column is None:
            coverage = area_coverage(records, aoi)
        else:
            coverage = [
                dict(item, area_id=str(identifier))
                for identifier, area in aoi.groupby(identity_column, sort=True)
                for item in area_coverage(records, area)
            ]
    support = None
    skipped_rules = []
    if spec.get("screening"):
        from mining_pipeline.core.remote_sensing.evidence_products import generate_support

        rules = []
        for rule in spec["screening"]:
            identifier = rule.get("scene_id", scenes[0]["id"] if len(scenes) == 1 else None)
            if identifier in unavailable:
                skipped_rules.append(
                    {
                        "id": rule["id"],
                        "scene_id": identifier,
                        "status": "unavailable",
                        "reason": "Selected acquisition or mosaic has no usable observations.",
                    }
                )
            else:
                rules.append(rule)
        if rules:
            support = generate_support(
                records, rules, output, target_epsg=int(spec["epsg"]), aoi=aoi
            )
    portable = []
    for item in records:
        record = dict(item)
        for key in ("path", "contract"):
            path = require_regular_file_under(
                output, Path(record[key]), description="satellite product"
            )
            record[key] = path.relative_to(output).as_posix()
        portable.append(record)
    if before != {str(path): sha256_file(path) for path in paths}:
        raise ValueError("satellite sources changed during processing")
    document = {
        "format_version": "1.0.0",
        "standard": STANDARD,
        "source_files": [
            {"path": path, "sha256": digest} for path, digest in sorted(before.items())
        ],
        "specification": spec,
        "dependencies": dependency,
        "scenes": rows,
        "products": portable,
        "area_coverage": coverage,
        "mosaics": mosaic_status,
        "unavailable_screening": skipped_rules,
        "screening_facts": None if support is None else support.get("facts"),
        "evidence_publications": []
        if support is None
        else [asdict(item) for item in support["phase_evidence_products"]],
        "support_manifest": None
        if support is None
        else {
            "path": Path(support["manifest"]).relative_to(output).as_posix(),
            "sha256": sha256_file(Path(support["manifest"])),
        },
        "limitations": list(dict.fromkeys(str(item) for item in limitations))
        + [
            "Scene-level cloud percentages do not establish clear coverage within a licence; use pixel quality masks.",
            "Surface spectral evidence does not establish buried geometry, grade or discovery probability.",
            "Products from one acquisition share a source and must not corroborate themselves.",
        ],
    }
    document = json.loads(json.dumps(document, allow_nan=False))
    document["identity"] = sha256_value(document)
    (output / MANIFEST).write_text(json.dumps(document, indent=2, allow_nan=False), encoding="utf8")
    return _summary(document, output, support)


def load_evidence(path: Path) -> tuple[dict, ...]:
    """Verify a relocated evidence inventory before analytical consumers use its layers."""
    path = Path(path)
    manifest = load_json(path)
    if not isinstance(manifest, dict) or manifest.get("format_version") != "1.0.0":
        raise ValueError("unsupported satellite evidence inventory")
    manifest = cast(dict[str, Any], manifest)
    if manifest.get("identity") != sha256_value(
        {k: v for k, v in manifest.items() if k != "identity"}
    ):
        raise ValueError("satellite evidence inventory identity differs")
    products = []
    for item in manifest["products"]:
        record = dict(item)
        for key in ("path", "contract"):
            record[key] = str(
                require_regular_file_under(
                    path.parent, path.parent / record[key], description="satellite evidence"
                )
            )
        verify_product(record)
        products.append(record)
    if manifest.get("support_manifest"):
        reference = manifest["support_manifest"]
        support = require_regular_file_under(
            path.parent, path.parent / reference["path"], description="satellite support manifest"
        )
        if sha256_file(support) != reference["sha256"]:
            raise ValueError("satellite support manifest identity changed")
    return tuple(products)
