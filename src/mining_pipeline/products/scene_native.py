"""Native PyVista inspection of scene assets without promoting display triangles to evidence."""

from __future__ import annotations

import copy
import hashlib
from pathlib import Path
from urllib.parse import unquote, urlsplit

import numpy as np

from mining_pipeline.products.scientific_scene import ScientificScene, decode_display_surface


class NativeScene:
    def __init__(self, scene: ScientificScene, *, asset_root: Path | None = None):
        self.scene = scene
        self.asset_root = Path(asset_root or ".").resolve()
        self.origin = np.asarray(scene.payload["frame"]["world_origin_m"], dtype=float)
        self.nodes = {node["id"]: node for node in scene.payload["nodes"]}

    @classmethod
    def read(cls, path: Path):
        path = Path(path).resolve()
        return cls(ScientificScene.read(path), asset_root=path.parent)

    def _reference(self, node):
        value = node.get("authoritative_vtu") or node.get("authoritative_vtu_path")
        if isinstance(value, dict):
            path = value.get("path")
            expected = value.get("sha256")
        else:
            path, expected = value, node.get("authoritative_vtu_sha256")
        if path is None:
            raise ValueError("native scientific cell analysis requires an authoritative VTU asset")
        path = Path(path)
        if not path.is_absolute():
            link = urlsplit(str(path).replace("\\", "/"))
            if link.scheme or link.netloc:
                raise ValueError("native volume asset must be a local file reference")
            path = self.asset_root / unquote(link.path)
        with path.open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        if expected is not None and actual != expected:
            raise ValueError("authoritative scene asset hash differs from its recorded identity")
        return path, actual, expected is not None

    def _load_volume(self, node_id: str):
        import pyvista as pv

        path, actual, bound = self._reference(self.nodes[node_id])
        grid = pv.read(path)
        with path.open("rb") as stream:
            after_read = hashlib.file_digest(stream, "sha256").hexdigest()
        if after_read != actual:
            raise ValueError("authoritative scene asset changed during reading")
        if not isinstance(grid, pv.UnstructuredGrid):
            raise ValueError("authoritative volume asset must be an unstructured VTU grid")
        shift = float(self.nodes[node_id].get("elevation_shift_m", 0))
        if not np.isfinite(shift):
            raise ValueError("native scene elevation shift must be finite")
        if shift:
            points = np.asarray(grid.points, dtype=float).copy()
            points[:, 2] += shift
            grid.points = points
        grid.cell_data["scene_cell_ordinal"] = np.arange(grid.n_cells, dtype=np.int64)
        return grid, path, actual, bound

    def volume(self, node_id: str):
        return self._load_volume(node_id)[0]

    def slice(self, node_id: str, *, normal, origin):
        return self.volume(node_id).slice(normal=normal, origin=origin)

    def clip(self, node_id: str, *, normal, origin, invert=False):
        return self.volume(node_id).clip(normal=normal, origin=origin, invert=invert, crinkle=True)

    def pick(self, node_id: str, world_xyz) -> dict | None:
        node = self.nodes[node_id]
        grid, path, actual, bound = self._load_volume(node_id)
        point = np.asarray(world_xyz, dtype=float)
        if point.shape != (3,) or not np.isfinite(point).all():
            raise ValueError("native picking requires a finite world XYZ point")
        ordinal = int(grid.find_containing_cell(point))
        if ordinal < 0:
            return None
        values = {
            name: np.asarray(array)[ordinal].tolist() for name, array in grid.cell_data.items()
        }
        return {
            **copy.deepcopy(node),
            "node_id": node_id,
            "cell_ordinal": ordinal,
            "original_cell_id": values.get("original_cell_id"),
            "source_cell_ordinal": values.get("source_cell_ordinal"),
            "world_xyz_m": point.tolist(),
            "source_world_xyz_m": (
                point
                - [
                    0,
                    0,
                    node.get("source_elevation_shift_m", node.get("elevation_shift_m", 0)) or 0,
                ]
            ).tolist(),
            "cell_data": values,
            "quantity": node.get("quantity"),
            "unit": node.get("unit"),
            "qualification": copy.deepcopy(node["qualification"]),
            "planning_excluded": node["planning_excluded"],
            "scientific_metadata": copy.deepcopy(node["scientific_metadata"]),
            "dataset_manifest": copy.deepcopy(node.get("dataset_manifest")),
            "authoritative_vtu": str(path),
            "authoritative_vtu_sha256": actual,
            "identity_bound": bound,
            "geometry_authority": "native_model_cells",
        }

    def display_surface(self, node_id: str):
        import pyvista as pv

        node = self.nodes[node_id]
        display = node["display"]
        record = self.scene.payload[display["collection"]][display["index"]]
        points, faces = decode_display_surface(record)
        connectivity = np.column_stack((np.full(len(faces), 3), faces)).ravel()
        return pv.PolyData(points - self.origin, connectivity)

    def terrain_surface(self):
        import base64

        import pyvista as pv

        terrain = self.scene.payload.get("terrain")
        if not terrain:
            return None
        nx, ny = terrain["nx"], terrain["ny"]
        xmin, ymin, xmax, ymax = terrain["extent"]
        x, y = np.meshgrid(np.linspace(xmin, xmax, nx), np.linspace(ymin, ymax, ny))
        z = np.frombuffer(base64.b64decode(terrain["z"]), dtype="<f4")
        valid = ~np.asarray(terrain.get("display_fallback", np.ones(nx * ny)), dtype=bool)
        points = np.column_stack((x.ravel(), y.ravel(), z))
        faces = []
        for row in range(ny - 1):
            for column in range(nx - 1):
                a = row * nx + column
                b, c, d = a + 1, a + nx, a + nx + 1
                if valid[[a, b, c, d]].all():
                    faces.extend((3, a, b, d, 3, a, d, c))
        mesh = pv.PolyData(points - self.origin, np.asarray(faces, dtype=np.int64))
        for key in ("observed_valid", "derived_interpolated", "display_fallback", "source_index"):
            if key in terrain:
                mesh.point_data[key] = np.asarray(terrain[key])
        return mesh

    def plotter(
        self,
        *,
        off_screen=False,
        window_size=(900, 700),
        diagnostic=False,
        on_pick=None,
        volume_rendering=False,
    ):
        import pyvista as pv

        plotter = pv.Plotter(off_screen=off_screen, window_size=list(window_size))
        # PyVista 0.48.4's wrapped-method annotations retain an already bound self argument.
        plotter.set_background("#101418")  # ty: ignore[invalid-argument-type]
        candidates = []
        for node_id, node in self.nodes.items():
            if node["kind"] not in {"volume", "surface"}:
                continue
            if node["planning_excluded"] and not diagnostic:
                continue
            has_volume = bool(node.get("authoritative_vtu") or node.get("authoritative_vtu_path"))
            if has_volume:
                mesh = self.volume(node_id)
                mesh.points = np.asarray(mesh.points, float) - self.origin
                scalars = node.get("quantity_field")
                if scalars is None and node.get("quantity") in mesh.cell_data:
                    scalars = node["quantity"]
                limits = None
                if scalars is not None:
                    values = np.asarray(mesh.cell_data[scalars], dtype=float)
                    if values.ndim != 1 or not np.isfinite(values).any():
                        raise ValueError("native scalar display requires finite scalar cell values")
                    limits = (float(np.nanmin(values)), float(np.nanmax(values)))
                add_model = plotter.add_volume if volume_rendering else plotter.add_mesh
                if volume_rendering and scalars is None:
                    raise ValueError("volume rendering requires a declared quantity field")
                options = {"mapper": "ugrid", "opacity": "linear"} if volume_rendering else {}
                unit = node.get("unit") or "unit unknown"
                if node.get("calibration_state") == "pending":
                    unit = (
                        (node.get("quantity_calibration") or {}).get("source_unit")
                        or "unit unknown"
                    ) + "; calibration pending"
                add_model(
                    mesh,
                    scalars=scalars,
                    clim=limits,
                    preference="cell",
                    name=node_id,
                    scalar_bar_args={
                        "title": f"{node.get('quantity') or 'Model'} ({unit})",
                        "color": "white",
                        "title_font_size": 14,
                        "label_font_size": 10,
                        "position_y": 0.05,
                        "height": 0.08,
                    },
                    **options,
                )
                plotter.add_mesh_slice(
                    mesh,
                    normal="x",
                    origin=mesh.center,
                    scalars=scalars,
                    clim=limits,
                    preference="cell",
                    name=f"{node_id}:slice",
                    show_scalar_bar=False,
                )
                plotter.add_mesh_clip_plane(
                    mesh,
                    normal="y",
                    origin=mesh.center,
                    scalars=scalars,
                    clim=limits,
                    preference="cell",
                    crinkle=True,
                    name=f"{node_id}:clip",
                    opacity=0.25,
                    show_scalar_bar=False,
                )
                candidates.append(node_id)
            else:
                mesh = self.display_surface(node_id)
                display = node["display"]
                record = self.scene.payload[display["collection"]][display["index"]]
                plotter.add_mesh(
                    mesh,
                    color=record.get("colour", "white"),
                    opacity=0.5,
                    name=node_id,
                    pickable=False,
                )
        terrain = self.terrain_surface()
        if terrain is not None and terrain.n_cells:
            plotter.add_mesh(terrain, color="tan", opacity=0.5, pickable=False)
        if on_pick is not None and candidates:
            actor_nodes = {
                plotter.actors[name].GetAddressAsString(""): node_id
                for node_id in candidates
                for name in (node_id, f"{node_id}:slice", f"{node_id}:clip")
            }

            def picked(local_xyz, picker):
                actor = (
                    picker.GetViewProp() if hasattr(picker, "GetViewProp") else picker.GetActor()
                )
                if actor is None:
                    return
                node_id = actor_nodes.get(actor.GetAddressAsString(""))
                if node_id is None:
                    return
                world = np.asarray(local_xyz, float) + self.origin
                record = self.pick(node_id, world)
                if record is not None:
                    on_pick(record)

            plotter.enable_surface_point_picking(
                callback=picked, picker="cell", show_point=False, use_picker=True
            )  # ty: ignore[missing-argument]
        plotter.add_text(
            "Native model cells; diagnostic inspection"
            if diagnostic
            else "Native model cells; qualification retained",
            font_size=10,
            color="white",
        )
        plotter.view_isometric()  # ty: ignore[missing-argument]
        return plotter

    def screenshot(
        self, path: Path, *, diagnostic=False, window_size=(900, 700), volume_rendering=False
    ) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        plotter = self.plotter(
            off_screen=True,
            window_size=window_size,
            diagnostic=diagnostic,
            volume_rendering=volume_rendering,
        )
        try:
            plotter.show(screenshot=str(path), auto_close=False)
        finally:
            plotter.close()
        return path
