"""Output and band dependencies for hyperspectral scenes, resolved before reading pixels."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import numpy as np

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.remote_sensing import satellite_common as common
from mining_pipeline.core.remote_sensing.spectral_contract import (
    bind_spectral_processing,
    read_spectral_processing,
)


def plan(spec):
    sensor = spec["sensor"]
    analyses = list(spec.get("analysis", ()))
    if any(
        not isinstance(item.get("name"), str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", item["name"])
        for item in analyses
    ):
        raise ValueError("spectral feature names must be portable identifiers")
    if any(item.get("method") != "continuum_band_depth" for item in analyses):
        raise ValueError("hyperspectral analysis supports explicitly declared continuum_band_depth")
    if len({item["name"] for item in analyses}) != len(analyses):
        raise ValueError("hyperspectral feature names must be unique")
    minerals = sensor == "EMIT" and str(spec["product"]).upper() in {"L2B", "L2B_MIN", "L2BMIN"}
    if minerals:
        cubes = []
        available = {
            f"EMIT_group_{group}_{suffix}"
            for group in (1, 2)
            for suffix in ("mineral_id", "band_depth")
        }
        if spec.get("uncertainty"):
            available |= {
                f"EMIT_group_{group}_{suffix}"
                for group in (1, 2)
                for suffix in ("fit", "band_depth_unc")
            }
    else:
        cubes = (
            ["EnMAP_surface_reflectance"]
            if sensor == "ENMAP"
            else [f"PRISMA_{region}_Cube" for region in spec.get("regions", ("VNIR", "SWIR"))]
            if sensor == "PRISMA"
            else ["EMIT_reflectance"]
        )
        available = set(cubes)
        if sensor == "EMIT" and spec.get("uncertainty"):
            available.add("EMIT_reflectance_uncertainty")
    context = f"{sensor}_visible_context"
    context_source = "PRISMA_VNIR_Cube" if sensor == "PRISMA" else (cubes[0] if cubes else None)
    ordinary = available | {item["name"] for item in analyses}
    if available & {item["name"] for item in analyses}:
        raise ValueError("spectral feature names cannot replace native products")
    available = ordinary | ({context} if cubes else set())
    essential = (
        {item["name"] for item in analyses} if analyses else {context} if cubes else ordinary
    )
    requested = common.select_products(spec, available, essential)
    if spec.get("products") is None and spec.get("product_profile", "all") == "all":
        requested = ordinary
    active = [item for item in analyses if item["name"] in requested]
    for definition in active:
        selected = definition.get("product_name")
        if selected is None:
            if len(cubes) != 1:
                raise ValueError(
                    "analysis must select one surface-reflectance cube by product_name"
                )
            definition = definition.copy()
            definition["product_name"] = cubes[0]
        elif selected not in cubes:
            raise ValueError("analysis references an unavailable reflectance cube")
    active = [
        {**item, "product_name": item.get("product_name", cubes[0] if len(cubes) == 1 else None)}
        for item in active
    ]
    needed = set(requested & ordinary) - {item["name"] for item in analyses}
    needed.update(item["product_name"] for item in active)
    if context in requested:
        needed.add(context_source)
    if "EMIT_reflectance_uncertainty" in requested:
        needed.add("EMIT_reflectance")
    if "EMIT_reflectance" in needed and spec.get("uncertainty"):
        needed.add("EMIT_reflectance_uncertainty")
    for group in (1, 2):
        if f"EMIT_group_{group}_band_depth" in needed and spec.get("uncertainty"):
            needed.add(f"EMIT_group_{group}_band_depth_unc")
    return {
        "requested": requested,
        "needed": needed,
        "analyses": active,
        "context": context,
        "context_source": context_source,
        "bands": {},
    }


def nearest_bands(wavelengths, bad, requested, tolerance, *, context=False):
    wavelengths = np.asarray(wavelengths, dtype=float)
    candidates = np.flatnonzero(
        np.isfinite(wavelengths) & (wavelengths > 0) & ~np.asarray(bad, dtype=bool)
    )
    if len(candidates) < len(requested):
        error = common.NoUsableData if context else ValueError
        raise error(
            "three good bands are required for the declared spectral feature or visible context"
        )
    indices = [
        int(candidates[np.argmin(abs(wavelengths[candidates] - wanted))]) for wanted in requested
    ]
    if len(set(indices)) != len(indices) or np.any(
        abs(wavelengths[indices] - requested) > tolerance
    ):
        error = common.NoUsableData if context else ValueError
        raise error("good source bands cannot resolve the requested wavelengths within tolerance")
    return indices


def band_indices(spec, name, wavelengths, bad, count):
    selection = spec["_selection"]
    if name == "EMIT_reflectance_uncertainty":
        return selection["bands"]["EMIT_reflectance"]
    if (
        name in selection["requested"]
        or name == "EMIT_reflectance"
        and "EMIT_reflectance_uncertainty" in selection["requested"]
    ):
        indices = list(range(count))
    else:
        indices = []
        if name == selection["context_source"] and selection["context"] in selection["requested"]:
            indices += nearest_bands(
                wavelengths, bad, np.array([0.65, 0.55, 0.47]), 0.06, context=True
            )
        for definition in selection["analyses"]:
            if definition["product_name"] == name:
                targets = np.array(
                    [definition[key] for key in ("left_um", "center_um", "right_um")], dtype=float
                )
                tolerance = float(definition["max_distance_um"])
                if (
                    not np.isfinite(targets).all()
                    or not np.all(np.diff(targets) > 0)
                    or not np.isfinite(tolerance)
                    or tolerance <= 0
                ):
                    raise ValueError(
                        "feature wavelengths must increase and tolerance must be positive"
                    )
                indices += nearest_bands(wavelengths, bad, targets, tolerance)
        indices = sorted(set(indices))
    selection["bands"][name] = indices
    return indices


def copy_product(record, destination):
    contract = common.verify_product(record)
    destination = Path(destination)
    for asset in contract.provenance.payloads:
        if asset.path is None:
            raise ValueError("a spectral dependency requires its portable payload path")
        shutil.copy2(Path(record["contract"]).parent / asset.path, destination / asset.path)
    sidecar = destination / Path(record["contract"]).name
    shutil.copy2(record["contract"], sidecar)
    return {
        **record,
        "path": str(destination / Path(record["path"]).name),
        "contract": str(sidecar),
    }


def visible_context(record, output, name):
    import rasterio

    from mining_pipeline.core.datasets.scientific_contract import (
        HashedAsset,
        QuantityDeclaration,
        canonical_parameters,
    )

    contract = common.verify_product(record)
    spectral = read_spectral_processing(contract)
    indices = nearest_bands(
        [b.wavelength_center_um for b in spectral.bands],
        [b.bad_band for b in spectral.bands],
        np.array([0.65, 0.55, 0.47]),
        0.06,
        context=True,
    )
    path = Path(output) / f"{name}.tif"
    with rasterio.open(record["path"]) as source:
        profile = source.profile.copy()
        profile.update(count=3)
        with rasterio.open(path, "w", **profile) as target:
            for window in common.windows(source.width, source.height):
                target.write(source.read([i + 1 for i in indices], window=window), window=window)
            for output_index, index in enumerate(indices, 1):
                target.set_band_description(
                    output_index, f"Reflectance {spectral.bands[index].wavelength_center_um} um"
                )
                target.set_band_unit(output_index, "1")
    spectral = spectral.model_copy(
        update={
            "bands": tuple(spectral.bands[index] for index in indices),
            "method": "Three physical VNIR bands for visible context; not mineral evidence",
        }
    )
    parameters = contract.provenance.parameters
    parameters["grid"]["count"] = 3
    parameters["selected_parent_bands"] = [i + 1 for i in indices]
    parameters["evidence_role"] = "visible_context"
    contract = contract.model_copy(
        update={
            "quantities": (QuantityDeclaration(name=name, unit="1"),),
            "provenance": contract.provenance.model_copy(
                update={
                    "payloads": (
                        HashedAsset(name=path.name, path=path.name, sha256=sha256_file(path)),
                    ),
                    "parameters_json": canonical_parameters(parameters),
                }
            ),
        }
    )
    contract = bind_spectral_processing(contract, spectral)
    sidecar = path.with_suffix(".contract.json")
    sidecar.write_text(contract.model_dump_json(indent=2), encoding="utf8")
    return {
        "path": str(path),
        "contract": str(sidecar),
        "sha256": sha256_file(path),
        "contract_sha256": sha256_file(sidecar),
        "quantity": "surface_reflectance",
        "name": name,
        "evidence_role": "visible_context",
    }


def bind_dependencies(record, parents, output):
    from mining_pipeline.core.datasets.scientific_contract import HashedAsset, canonical_parameters

    folder = Path(output) / "dependencies"
    folder.mkdir(exist_ok=True)
    contract = common.verify_product(record)
    payloads = {asset.path: asset for asset in contract.provenance.payloads}
    dependencies = []
    for parent in parents:
        existing = Path(output) / Path(parent["path"]).name
        if existing.is_file() and sha256_file(existing) == parent["sha256"]:
            copied = {
                **parent,
                "path": str(existing),
                "contract": str(Path(output) / Path(parent["contract"]).name),
            }
        else:
            copied = copy_product(parent, folder)
        declaration = common.verify_product(copied)
        paths = [
            Path(copied["contract"]),
            *(
                Path(copied["contract"]).parent / asset.path
                for asset in declaration.provenance.payloads
                if asset.path is not None
            ),
        ]
        for path in paths:
            relative = path.relative_to(output).as_posix()
            payloads[relative] = HashedAsset(name=relative, path=relative, sha256=sha256_file(path))
        dependencies.append(
            {
                "path": Path(copied["path"]).relative_to(output).as_posix(),
                "contract": Path(copied["contract"]).relative_to(output).as_posix(),
                "quantity": copied["quantity"],
            }
        )
    parameters = contract.provenance.parameters | {"input_products": dependencies}
    contract = contract.model_copy(
        update={
            "provenance": contract.provenance.model_copy(
                update={
                    "payloads": tuple(payloads.values()),
                    "parameters_json": canonical_parameters(parameters),
                }
            )
        }
    )
    Path(record["contract"]).write_text(contract.model_dump_json(indent=2), encoding="utf8")
    record["contract_sha256"] = sha256_file(Path(record["contract"]))
    return record
