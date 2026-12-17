"""Attributable scientific scene; canonical scientific assets remain the data authority."""

from __future__ import annotations

import base64
import copy
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from pyproj import CRS

from mining_pipeline.core.datasets.scientific_contract import ScientificDatasetContract
from mining_pipeline.core.model_support import DIAGNOSTIC_ONLY, ModelSupport
from mining_pipeline.core.spatial.model_surfaces import (
    DELTA_VARINT_FACES,
    MESHOPT_GEOMETRY,
    QUANTIZED_VERTICES,
    decode_surface,
    pack_indices,
    triangle_arrays,
)

SCENE_SCHEMA = "scientific-scene/1"


def _known_declaration(value):
    if isinstance(value, str) and value.strip().casefold() in {
        "unknown",
        "unrecorded",
        "unspecified",
        "undeclared",
        "not_supplied",
    }:
        return None
    return value


def _dataset_reference(value):
    if isinstance(value, ScientificDatasetContract):
        contract = ScientificDatasetContract.model_validate(value)
    elif isinstance(value, dict) and not ("path" in value and "provenance" not in value):
        contract = ScientificDatasetContract.model_validate_json(json.dumps(value, allow_nan=False))
    else:
        return copy.deepcopy(value), None
    return contract.model_dump(mode="json"), contract.fingerprint()


#: The largest step a quantised vertex may take along any axis, so no vertex is drawn more than
#: half of it, 2.5 cm, from where it was computed. Every mesh the view draws is contoured or
#: laid out on cells of 12.5 m or more (the finest: a 25 m model contoured on a grid twice as fine,
#: and the 2.5-D sections' 12.5 m cells), so the step is at most 0.4 % of the finest cell.
MAX_QUANTIZATION_STEP_M = 0.05
#: The steps a 16-bit position takes across its mesh's bounding box.
QUANTIZATION_STEPS = 65535
#: A quantised mesh's origin and step are whole multiples of 2^-10 m (just under a millimetre), so
#: every decoded position, origin + steps x step, is exact in float64 wherever it is computed (the
#: page, the OMF writer, the native viewer) and holds no more significant bits than the float32
#: offsets it replaces, which keeps the OMF file's compressed arrays as short. The step is the
#: least multiple that spans the box in 65,535 steps, so a vertex still moves at most half a step.
QUANTIZATION_GRID_M = 2.0**-10


def quantization_frame(low, high) -> tuple[np.ndarray, np.ndarray]:
    """The corner and each axis's step of 16-bit positions spanning the box from ``low`` to
    ``high``: each a whole multiple of ``QUANTIZATION_GRID_M``, the step the least such multiple
    that spans the box in ``QUANTIZATION_STEPS`` steps, so a position moves at most half a step
    (``quantized_steps``)."""

    grid = QUANTIZATION_GRID_M
    corner = np.floor(np.asarray(low, dtype=float) / grid) * grid
    step = np.ceil((np.asarray(high, dtype=float) - corner) / QUANTIZATION_STEPS / grid) * grid
    return corner, step


def quantized_steps(points, corner, step) -> np.ndarray:
    """``points`` as whole steps of ``step`` from ``corner`` (``quantization_frame``), 16-bit."""

    points = np.asarray(points, dtype=float)
    scaled = np.divide(points - corner, step, out=np.zeros_like(points), where=step > 0)
    return np.clip(np.rint(scaled), 0, QUANTIZATION_STEPS).astype("<u2")


def _world_vector(record, key):
    value = np.asarray(record.get(key), dtype=float)
    if value.shape != (3,) or not np.isfinite(value).all():
        raise ValueError(f"scene surface requires a finite float64 {key}")
    return value


def encode_display_surface(points, faces):
    """A display mesh as the page stores it: each vertex as three 16-bit steps within the mesh's
    bounding box where a step of ``MAX_QUANTIZATION_STEP_M`` or less spans it on every axis,
    else as float32 offsets from the box's centre (a float64 origin, so the float32 values stay
    small); its triangle indices as varints of their changes (``pack_indices``). The positions
    are display-only: the models' cells stay the data, and ``coordinate_rounding_m`` records the
    furthest any vertex was moved."""

    points, faces = triangle_arrays(points, faces)
    low = points.min(axis=0) if len(points) else np.zeros(3)
    high = points.max(axis=0) if len(points) else np.zeros(3)
    corner, step = quantization_frame(low, high)
    if len(points) and (step <= MAX_QUANTIZATION_STEP_M).all():
        steps = quantized_steps(points, corner, step)
        decoded = corner + steps * step
        packed_points = steps.tobytes()
        placement = {
            "encoding": QUANTIZED_VERTICES,
            "quantization_origin_m": corner.tolist(),
            "quantization_step_m": step.tolist(),
        }
    else:
        origin = (low + high) / 2
        local = (points - origin).astype("<f4")
        if not np.isfinite(local).all():
            raise ValueError("surface coordinates exceed scene precision range")
        decoded = local + origin
        packed_points = local.tobytes()
        placement = {"encoding": "local_float32", "render_origin_m": origin.tolist()}
    packed_faces = pack_indices(faces)
    return {
        "vertices": base64.b64encode(packed_points).decode("ascii"),
        "faces": base64.b64encode(packed_faces).decode("ascii"),
        **placement,
        "face_encoding": DELTA_VARINT_FACES,
        "geometry_sha256": hashlib.sha256(packed_points + packed_faces).hexdigest(),
        "coordinate_rounding_m": float(np.max(np.abs(points - decoded))) if points.size else 0.0,
        "geometry_authority": "display_only",
    }


def compressed_surface(record: Mapping, *, keep_order: bool = False) -> dict:
    """``record``, a display surface in any encoding a scene has held, with its vertices and
    triangles in meshoptimizer's codecs (``MESHOPT_GEOMETRY``), which the page reads with
    meshoptimizer's own decoder. Each vertex keeps its stored numbers and the record its
    placement, so the positions are exactly those it held.

    The triangles are put in meshoptimizer's order for the vertex cache, and the vertices in
    the order the triangles first use them, leaving out any no triangle uses: on Nudengiin Khar's
    shells that order halved the triangles' bytes. A surface whose triangles come in runs
    (``triangle_groups``, how many triangles each run holds: a body's pieces,
    ``scene_solids.cell_surface``) is put in that order within each run, the runs kept in turn,
    so a run's triangles stay where its count says. ``keep_order`` keeps every vertex and
    triangle where it is: a layer of sample markers reads its vertices in fours. Texture
    coordinates (``uv``, float32) follow their vertices. A record already in the codecs is
    returned as it is."""

    from mining_pipeline.core.spatial import meshopt

    if record.get("geometry_codec") == MESHOPT_GEOMETRY:
        return dict(record)
    stored, faces = decode_surface(record)
    faces = faces.astype("<u4")
    groups = [int(count) for count in record.get("triangle_groups") or [len(faces)]]
    if min(groups, default=0) < 0 or sum(groups) != len(faces):
        raise ValueError("a surface's triangle groups must count its triangles")
    if keep_order or not len(faces):
        used = np.arange(len(stored))
        triangles = faces.ravel()
    else:
        ordered, start = [], 0
        for count in groups:
            run = faces[start : start + count].ravel()
            start += count
            if not len(run):
                continue
            low = int(run.min())
            local = run - low
            ordered.append(meshopt.vertex_cache_order(local, int(local.max()) + 1) + low)
        flat = np.concatenate(ordered)
        first_seen, first = np.unique(flat, return_index=True)
        used = first_seen[np.argsort(first, kind="stable")]
        renumber = np.zeros(len(stored), dtype="<u4")
        renumber[used] = np.arange(len(used), dtype="<u4")
        triangles = renumber[flat]
    if record.get("encoding") == QUANTIZED_VERTICES:
        rows = np.zeros((len(used), 4), dtype="<u2")
        rows[:, :3] = stored[used]
    else:
        rows = stored[used].astype("<f4")
    width = rows.itemsize * rows.shape[1]
    packed_points = meshopt.encode_vertices(rows.view(np.uint8).reshape(len(used), width))
    packed_faces = meshopt.encode_triangles(triangles, len(used))
    result = {key: value for key, value in record.items() if key != "face_encoding"}
    result |= {
        "vertices": base64.b64encode(packed_points).decode("ascii"),
        "faces": base64.b64encode(packed_faces).decode("ascii"),
        "geometry_codec": MESHOPT_GEOMETRY,
        "vertex_count": len(used),
        "triangle_count": len(faces),
        "geometry_sha256": hashlib.sha256(packed_points + packed_faces).hexdigest(),
    }
    if "uv" in record:
        uv = np.frombuffer(base64.b64decode(record["uv"], validate=True), dtype="<f4")
        result["uv"] = base64.b64encode(uv.reshape(-1, 2)[used].tobytes()).decode("ascii")
    return result


def _surface(record) -> bool:
    return (
        isinstance(record, dict)
        and isinstance(record.get("vertices"), str)
        and isinstance(record.get("faces"), str)
    )


def compressed_geometry(scene: dict) -> dict:
    """``scene`` with every display surface its records hold in meshoptimizer's codecs
    (:func:`compressed_surface`), as every scene document and page holds them: each textured
    mesh, each geological unit and each part of the surface a body is drawn as between its
    cells' centres (``surface``; a body's cells, ``cell_mask``, are no surface). A layer of
    sample markers keeps its order. A surface whose geometry waits in a file beside the page
    stays as it is. ``scene`` itself is not changed."""

    result = dict(scene)
    for collection in ("textured", "geology"):
        if scene.get(collection):
            result[collection] = [
                compressed_surface(record, keep_order=float(record.get("marker_radius_m") or 0) > 0)
                if _surface(record)
                else record
                for record in scene[collection]
            ]
    if scene.get("bodies"):
        result["bodies"] = [
            {
                **body,
                "surface": {
                    name: compressed_surface(part) if _surface(part) else part
                    for name, part in body["surface"].items()
                },
            }
            if isinstance(body.get("surface"), dict)
            else body
            for body in scene["bodies"]
        ]
    return result


def decode_display_surface(record):
    """A scene surface's world positions and triangles, from any encoding a page holds: 16-bit
    steps within its box, float32 offsets from a float64 origin, or the absolute float32
    coordinates of views written before either."""
    points, faces = decode_surface(record)
    encoding = record.get("encoding", "absolute_float32")
    if encoding == QUANTIZED_VERTICES:
        step = _world_vector(record, "quantization_step_m")
        if (step < 0).any() or (step > MAX_QUANTIZATION_STEP_M).any():
            raise ValueError("quantised scene surface step lies outside its tolerance")
        points = _world_vector(record, "quantization_origin_m") + points * step
    elif encoding == "local_float32":
        points = points + _world_vector(record, "render_origin_m")
    elif encoding != "absolute_float32":
        raise ValueError(f"unsupported scene surface encoding: {encoding}")
    return points, faces


def scene_body_context(body: Mapping, *, epsg: int) -> dict:
    source_epsg = body.get("crs_epsg", body.get("epsg"))
    metadata = copy.deepcopy(body.get("scientific_metadata") or {})
    source_epsg = (
        _known_declaration(metadata.get("processing_crs"))
        or _known_declaration(metadata.get("crs_epsg"))
        or _known_declaration(source_epsg)
    )
    if source_epsg is not None and CRS.from_user_input(source_epsg) != CRS.from_epsg(epsg):
        raise ValueError("scene body and scene coordinate systems differ")
    fields = body.get("qualification") or body
    if body.get("qualification") and any(
        key in body and body[key] != fields.get(key)
        for key in ("fit_status", "doi_state", "decision_use", "decision_basis")
    ):
        raise ValueError("nested and flat model qualification disagree")
    support = ModelSupport.from_fields(fields)
    excluded = bool(body.get("planning_excluded")) or not support.eligible
    result = {
        **support.fields(),
        "qualification": support.fields(),
        "planning_excluded": excluded,
        "exclusion_reason": body.get("exclusion_reason")
        or (support.decision_basis if excluded else None),
        "scientific_metadata": metadata,
        "source_crs_state": "declared"
        if _known_declaration(metadata.get("source_crs", body.get("crs_epsg", body.get("epsg"))))
        is not None
        else "unrecorded",
        "processing_crs_state": "declared" if source_epsg is not None else "unrecorded",
        "geometry_authority": "display_only",
        "elevation_shift_m": body.get("elevation_shift_m", metadata.get("elevation_shift_m", 0)),
    }
    for key in (
        "dataset_manifest",
        "dataset_manifest_asset_root",
        "authoritative_vtu",
        "authoritative_vtu_path",
        "authoritative_vtu_sha256",
        "quantity_field",
        "source_ids",
        "source_hashes",
        "acquisition_ids",
        "evidence_family_ids",
        "uncertainty",
        "native_support",
        "vertical_datum",
        "processing_parameters",
        "software_versions",
        "parent_product_ids",
        "source_elevation_shift_m",
        "model_qualification",
        "source_node_id",
        "source_scene_sha256",
        "centroid_basis",
        "orientation_basis",
        "orientation_basis_description",
    ):
        if key in body:
            result[key] = copy.deepcopy(body[key])
    manifest = result.get("dataset_manifest", metadata.get("dataset_manifest"))
    manifest, fingerprint = _dataset_reference(manifest)
    if "dataset_manifest" in metadata:
        metadata["dataset_manifest"] = manifest
    if manifest is not None:
        result["dataset_manifest"] = manifest
    if fingerprint is not None:
        result["dataset_manifest_fingerprint"] = fingerprint
        processing_crs = manifest["spatial"]["processing_crs"]
        if processing_crs is not None and CRS.from_user_input(processing_crs) != CRS.from_epsg(
            epsg
        ):
            raise ValueError("canonical dataset and scene coordinate systems differ")
        quantities = manifest["quantities"]
        quantity = next(
            (
                item
                for item in quantities
                if item["field"] is not None and item["field"] == body.get("quantity_field")
            ),
            None,
        )
        if quantity is None:
            quantity = next(
                (item for item in quantities if item["name"] == body.get("quantity")),
                quantities[0] if len(quantities) == 1 else None,
            )
        pending = False
        if quantity is not None:
            field = body.get("quantity_field")
            if field is not None and quantity["field"] is not None and field != quantity["field"]:
                raise ValueError("scene quantity field disagrees with its canonical quantity field")
            result["quantity_calibration"] = copy.deepcopy(quantity)
            pending = (
                quantity["calibration_scale"] is not None and not quantity["calibration_applied"]
            )
            unit = _known_declaration(body.get("unit"))
            expected_units = {quantity["unit"]} - {None}
            if pending and quantity["source_unit"] is not None:
                expected_units.add(quantity["source_unit"])
            if unit is not None and expected_units and str(unit).strip() not in expected_units:
                raise ValueError("scene quantity unit disagrees with its canonical quantity unit")
            result["calibration_state"] = (
                "pending"
                if pending
                else "applied"
                if quantity["calibration_applied"]
                else "unrecorded"
            )
        elif (
            quantities
            and body.get("quantity_field") is not None
            and all(item["field"] is not None for item in quantities)
        ):
            raise ValueError("scene quantity field is absent from its canonical quantity fields")
        quality = manifest["quality"]
        reasons = []
        if quality["decision_qualification"] != "eligible":
            reasons.append(f"Canonical dataset qualification: {quality['decision_qualification']}.")
        if pending:
            reasons.append(
                "Declared physical calibration is pending; stored values remain diagnostic."
            )
        if reasons:
            original = result.setdefault("model_qualification", support.fields())
            reason = " ".join([*reasons, *quality["limitations"]])
            effective = ModelSupport(
                fit_status=support.fit_status,
                doi_state=support.doi_state,
                decision_use=DIAGNOSTIC_ONLY,
                decision_basis=f"{ModelSupport.from_fields(original).decision_basis} {reason}",
            )
            exclusion = result.get("exclusion_reason") or ""
            result.update(
                **effective.fields(),
                qualification=effective.fields(),
                planning_excluded=True,
                exclusion_reason=exclusion
                if reason in exclusion
                else f"{exclusion} {reason}".strip(),
            )
    reference = result.get("authoritative_vtu") or result.get("authoritative_vtu_path")
    if (
        isinstance(reference, str)
        and metadata.get("source_path")
        and metadata.get("source_sha256")
        and Path(reference).resolve() == Path(metadata["source_path"]).resolve()
    ):
        result.setdefault("authoritative_vtu_sha256", metadata["source_sha256"])
    return result


@dataclass(frozen=True)
class ScientificScene:
    """One product manifest shared by portable and native scene adapters."""

    payload: dict

    @classmethod
    def from_portable(cls, payload: Mapping) -> ScientificScene:
        scene = copy.deepcopy(dict(payload))
        schema = scene.get("scene_schema")
        if schema is not None and schema != SCENE_SCHEMA:
            raise ValueError(f"unsupported scientific scene schema: {schema}")
        crs = CRS.from_epsg(int(scene["epsg"]))
        if not crs.is_projected or any(
            axis.unit_conversion_factor != 1 for axis in crs.axis_info[:2]
        ):
            raise ValueError("scene coordinates require a projected CRS in metres")
        origin = np.asarray(scene["origin"], dtype=float)
        if origin.shape != (3,) or not np.isfinite(origin).all():
            raise ValueError("scene world origin must contain finite XYZ coordinates")
        scene["scene_schema"] = SCENE_SCHEMA
        scene.setdefault(
            "frame",
            {
                "horizontal_crs": crs.to_wkt(),
                "epsg": int(scene["epsg"]),
                "axis_order": "XYZ",
                "axes": ["easting", "northing", "elevation"],
                "horizontal_unit": "m",
                "vertical_unit": "m",
                "vertical_datum": scene.get("vertical_datum"),
                "world_origin_m": origin.tolist(),
            },
        )
        frame = scene["frame"]
        if (
            CRS.from_user_input(frame["horizontal_crs"]) != crs
            or frame["axis_order"] != "XYZ"
            or frame["horizontal_unit"] != "m"
            or frame["vertical_unit"] != "m"
            or frame["axes"] != ["easting", "northing", "elevation"]
            or not np.array_equal(np.asarray(frame["world_origin_m"], float), origin)
        ):
            raise ValueError("scene frame disagrees with its portable coordinates")
        nodes = []
        for collection in ("bodies", "geology"):
            for index, record in enumerate(scene.get(collection, [])):
                context = scene_body_context(record, epsg=int(scene["epsg"]))
                record.update(context)
                identifier = str(record.get("node_id") or f"{collection}:{index}")
                record["node_id"] = identifier
                # Whether a record opens shown is its writer's to say (every shell of the
                # licence view opens hidden, licence_scene.open_shells); a model excluded from
                # planning opens as any other does, and its qualification travels with it, for
                # the details a reader opens.
                record["visible_default"] = bool(record.get("visible_default", True))
                nodes.append(
                    {
                        **context,
                        "id": identifier,
                        "kind": "volume"
                        if context.get("authoritative_vtu") or context.get("authoritative_vtu_path")
                        else "surface",
                        "role": "model_prediction" if collection == "bodies" else "interpretation",
                        "quantity": record.get("quantity"),
                        "unit": record.get("unit"),
                        "display": {"collection": collection, "index": index},
                    }
                )
        identifiers = [node["id"] for node in nodes]
        for collection, kind in (
            ("surfaces", "raster"),
            ("overlays", "vector"),
            ("drillholes", "drill"),
        ):
            for index, record in enumerate(scene.get(collection, [])):
                identifier = str(record.get("node_id") or f"{collection}:{index}")
                record["node_id"] = identifier
                role = record.get("role", "unrecorded")
                if collection == "drillholes":
                    role = (
                        "design_assumption"
                        if record.get("kind") == "proposed"
                        else "observation"
                        if record.get("kind") == "historical"
                        else role
                    )
                manifest, fingerprint = _dataset_reference(
                    record.get(
                        "dataset_manifest",
                        (record.get("scientific_metadata") or {}).get("dataset_manifest"),
                    )
                )
                if manifest is not None:
                    record["dataset_manifest"] = manifest
                    if "dataset_manifest" in (record.get("scientific_metadata") or {}):
                        record["scientific_metadata"]["dataset_manifest"] = manifest
                nodes.append(
                    {
                        "id": identifier,
                        "kind": kind,
                        "role": role,
                        "scientific_metadata": copy.deepcopy(
                            record.get("scientific_metadata") or {}
                        ),
                        "dataset_manifest": manifest,
                        "dataset_manifest_fingerprint": fingerprint,
                        "display": {"collection": collection, "index": index},
                        "geometry_authority": "display_only",
                    }
                )
                identifiers.append(identifier)
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("scene node identifiers must be unique")
        scene["nodes"] = nodes
        return cls(scene)

    @classmethod
    def read(cls, path: Path) -> ScientificScene:
        from mining_pipeline.core.datasets.scene_transport import read_scene_payload

        return cls.from_portable(read_scene_payload(path))

    def write_manifest(self, path: Path) -> Path:
        from mining_pipeline.core.datasets.atomic import atomic_bytes

        path = Path(path)
        atomic_bytes(
            path, json.dumps(self.payload, allow_nan=False, ensure_ascii=False).encode("utf8")
        )
        return path
