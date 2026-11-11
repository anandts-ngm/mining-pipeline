"""Native inspection of attributable interval and point VTP exports."""

from __future__ import annotations

import copy
import csv
import json
import textwrap
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import numpy as np
import pyvista as pv
from matplotlib.colors import ListedColormap

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.scene_transport import read_scene_payload
from mining_pipeline.core.datasets.scientific_scene import ScientificScene
from mining_pipeline.products.drill_style import drillhole_path, drillhole_style


class NativeDrillLogView:
    def __init__(self, manifest_path: Path, *, scene: dict | None = None, off_screen=False):
        self.manifest_path = Path(manifest_path).resolve()
        self.directory = self.manifest_path.parent
        self.manifest_sha256 = sha256_file(self.manifest_path)
        self.manifest = json.loads(self.manifest_path.read_text(encoding="utf8"))
        self.hole_id = self.manifest["hole"]
        if (
            not isinstance(self.hole_id, str)
            or not self.hole_id.strip()
            or any(character in self.hole_id for character in "/\\:")
        ):
            raise ValueError("native drill export requires a simple hole identifier")
        self.products = {}
        for reference, digest in self.manifest["products"].items():
            path = (self.directory / reference.replace("\\", "/")).resolve()
            if not path.is_relative_to(self.directory):
                raise ValueError("native export product path escapes its asset directory")
            self.products[path] = digest
        self.paths = [
            self._product(f"{self.hole_id}_Intervals.vtp"),
            self._product(f"{self.hole_id}_Point_Observations.vtp"),
        ]
        self.csv_path = self._product(f"{self.hole_id}_Point_Observations.csv")
        self.html_path = self.directory / f"{self.hole_id}_3D.html"
        expected_html = self.manifest.get("source_html_sha256")
        if expected_html is not None:
            self._check_hash(self.html_path, expected_html)
            source_scene = read_scene_payload(self.html_path)
            self._check_hash(self.html_path, expected_html)
            if scene is not None and any(
                self._source_support(scene.get(key), key)
                != self._source_support(source_scene.get(key), key)
                for key in ("coordinate_mode", "coordinate_basis", "epsg", "origin", "drillholes")
            ):
                raise ValueError("supplied scene geometry disagrees with hash-bound source scene")
            scene = source_scene if scene is None else scene
        if scene is None:
            raise ValueError("native drill log display requires its source scene geometry")
        self.scene = copy.deepcopy(scene)
        self._validate_frame()
        self.origin = np.asarray(self.scene["origin"], dtype=float)
        if self.origin.shape != (3,) or not np.isfinite(self.origin).all():
            raise ValueError("native drill scene requires a finite XYZ origin")
        self.style = drillhole_style(self.scene)
        self.meshes = []
        for path in self.paths:
            self._check_hash(path, self.products[path])
            mesh = pv.read(path)
            self._check_hash(path, self.products[path])
            if not isinstance(mesh, pv.PolyData):
                raise ValueError("native drill exports must be PolyData VTP assets")
            units = mesh.field_data.get("coordinate_units")
            if (
                units is None
                or len(units) != 1
                or str(units[0]).strip().casefold()
                not in {"m", "metre", "metres", "meter", "meters"}
            ):
                raise ValueError("native drill coordinates require declared metre units")
            if str(mesh.field_data["coordinate_mode"][0]) != self.manifest["coordinate_mode"]:
                raise ValueError("native export and manifest coordinate modes differ")
            if (
                "source_html_sha256" in mesh.field_data
                and expected_html is not None
                and str(mesh.field_data["source_html_sha256"][0]) != expected_html
            ):
                raise ValueError("native VTP source identity differs from its manifest")
            if "hole_id" in mesh.cell_data and any(
                str(value) != self.hole_id for value in mesh.cell_data["hole_id"]
            ):
                raise ValueError("native log asset contains a different hole identity")
            self.meshes.append(mesh)
        self.metadata = json.loads(str(self.meshes[0].field_data["channel_metadata_json"][0]))
        if self.metadata != json.loads(str(self.meshes[1].field_data["channel_metadata_json"][0])):
            raise ValueError("interval and point assets disagree on log channel definitions")
        if len({item["key"] for item in self.metadata}) != len(self.metadata):
            raise ValueError("native log channels require unique identities")
        self.channels = [
            [item for item in self.metadata if (item.get("support") == "point") == bool(pane)]
            for pane in range(2)
        ]
        self.indices = [0, 0]
        for pane, field in ((0, "native_interval_channel"), (1, "native_point_channel")):
            key = self.scene.get(field)
            if key is not None:
                self.indices[pane] = next(
                    (index for index, item in enumerate(self.channels[pane]) if item["key"] == key),
                    0,
                )
        self.unlocated = {}
        self._check_hash(self.csv_path, self.products[self.csv_path])
        with self.csv_path.open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                if not row.get("depth_m"):
                    self.unlocated.setdefault(row["channel"], []).append(row)
        self._check_hash(self.csv_path, self.products[self.csv_path])
        count = self.manifest.get("unlocated_point_records")
        if count is not None and sum(map(len, self.unlocated.values())) != count:
            raise ValueError("unlocated point CSV records disagree with the export manifest")
        self.verify_source_integrity()
        self.plotter = pv.Plotter(
            shape=(1, 2),
            off_screen=off_screen,
            window_size=[1600, 1000],
            title=f"{self.hole_id} — PyVista + VTK — attributable drill logs",
        )
        self.selected_records = []
        self.displayed: list[pv.UnstructuredGrid | None] = [None, None]
        self.rendered: list[pv.PolyData | None] = [None, None]
        self.data_actors: list[pv.Actor | None] = [None, None]
        self.bars = [None, None]
        for pane in range(2):
            self.plotter.subplot(0, pane)
            self.plotter.set_background("#111924")  # ty: ignore[invalid-argument-type]
            self._render_paths()
            basis = (
                "LOCAL illustrative metres; no geographic/model alignment. "
                + str(self.scene["coordinate_basis"])
                if self.scene.get("coordinate_mode") == "local_hole"
                else f"EPSG:{self.scene['epsg']}; source trajectory assumptions retained."
            )
            instructions = (
                textwrap.fill(basis, 76)
                + "\nSymbol thickness is not a measured borehole diameter."
                + "\nLeft-drag rotate; middle-drag pan; wheel zoom; P at cursor to inspect."
                + "\nUP/DOWN: interval channel; LEFT/RIGHT: point channel; C: reset view"
            )
            self.plotter.add_text(
                instructions,
                position="lower_left",
                font_size=10,
                color="#dae4ef",
                name="instructions",
            )
            self.plotter.add_axes(color="white", viewport=(0.80, 0.02, 0.98, 0.20))  # ty: ignore[missing-argument]
            self.render_channel(pane)
            self.plotter.view_xz()  # ty: ignore[missing-argument]
            self.plotter.reset_camera()  # ty: ignore[missing-argument]
        self.plotter.link_views()
        # PyVista's wrapped annotation includes self after the method is already bound.
        add_key = cast(Callable[[str, Callable[[], None]], None], self.plotter.add_key_event)
        for key, pane, step in (("Up", 0, 1), ("Down", 0, -1), ("Right", 1, 1), ("Left", 1, -1)):
            add_key(key, lambda pane=pane, step=step: self.cycle(pane, step))
        add_key("c", self.reset_view)
        self.plotter.enable_surface_point_picking(
            callback=self.picked,
            picker="cell",
            use_picker=True,
            show_point=False,
            show_message=False,
            tolerance=0.003,
        )  # ty: ignore[missing-argument]

    def _product(self, name):
        matches = [path for path in self.products if path.name == name]
        if len(matches) != 1:
            raise ValueError(f"native export must contain one attributable product: {name}")
        return matches[0]

    @staticmethod
    def _source_support(value, key):
        result = copy.deepcopy(value)
        if key == "drillholes" and isinstance(result, list):
            for hole in result:
                for field, rows in (("logs", "intervals"), ("point_logs", "points")):
                    for channel in hole.get(field, []):
                        for record in channel.get(rows, []):
                            record.pop("photo", None)
        return result

    @staticmethod
    def _check_hash(path, expected):
        if sha256_file(path) != expected:
            raise ValueError(f"native source asset hash changed: {path.name}")

    def verify_source_integrity(self):
        self._check_hash(self.manifest_path, self.manifest_sha256)
        for path in (*self.paths, self.csv_path):
            self._check_hash(path, self.products[path])
        if self.manifest.get("source_html_sha256") is not None:
            self._check_hash(self.html_path, self.manifest["source_html_sha256"])

    def _validate_frame(self):
        if self.scene.get("coordinate_mode") != self.manifest["coordinate_mode"]:
            raise ValueError("native source scene and export coordinate modes differ")
        if self.scene.get("coordinate_mode") == "local_hole":
            if self.scene.get("epsg") is not None or not self.scene.get("coordinate_basis"):
                raise ValueError(
                    "local drill geometry requires a local assumption basis, not a CRS"
                )
            if any(
                self.scene.get(key)
                for key in ("bodies", "geology", "surfaces", "overlays", "boundary")
            ):
                raise ValueError("local drill geometry cannot establish geographic/model alignment")
            if any(
                hole.get("coordinate_mode") != "local_hole" or not hole.get("path_basis")
                for hole in self.scene.get("drillholes", [])
            ):
                raise ValueError("local drill paths require their own explicit local basis")
        else:
            ScientificScene.from_portable(self.scene)

    def _render_paths(self):
        for index, hole in enumerate(self.scene.get("drillholes", [])):
            path = drillhole_path(hole)
            if path is None:
                continue
            line = pv.PolyData()
            line.points = np.asarray(path["points"], dtype=float) - self.origin
            line.lines = np.concatenate(([line.n_points], np.arange(line.n_points)))
            tube = line.tube(radius=self.style["radius_m"], n_sides=self.style["tube_sides"])
            colour = (
                self.style["planned_color"]
                if hole.get("kind") == "proposed"
                else self.style["inactive_color"]
            )
            self.plotter.add_mesh(
                tube, color=colour, smooth_shading=True, pickable=False, name=f"path:{index}"
            )
            self.plotter.add_mesh(
                self._sphere(line.points[0], self.style["point_radius_m"]),
                color=self.style["planned_color"]
                if hole.get("kind") == "proposed"
                else self.style["actual_color"],
                smooth_shading=True,
                pickable=False,
                name=f"collar:{index}",
            )

    def _sphere(self, center=(0, 0, 0), radius=None):
        return pv.Sphere(
            center=center,
            radius=self.style["point_radius_m"] if radius is None else radius,
            theta_resolution=self.style["sphere_theta_resolution"],
            phi_resolution=self.style["sphere_phi_resolution"],
        )

    def _geometry(self, mesh, pane):
        if pane:
            centers = pv.PolyData(np.asarray(mesh.cell_centers().points, dtype=float) - self.origin)
            centers.point_data["display_record_id"] = np.arange(mesh.n_cells, dtype=np.int64)
            for name in ("numeric_value", "display_rgb"):
                if name in mesh.cell_data:
                    centers.point_data[name] = np.asarray(mesh.cell_data[name]).copy()
            centers.set_active_scalars(None)
            geometry = centers.glyph(orient=False, scale=False, geom=self._sphere())
        else:
            lines = mesh.extract_surface(algorithm="dataset_surface")
            lines.points = np.asarray(lines.points, dtype=float) - self.origin
            lines.cell_data["display_record_id"] = np.arange(mesh.n_cells, dtype=np.int64)
            lines.set_active_scalars(None)
            geometry = lines.tube(
                radius=self.style["interval_radius_m"],
                n_sides=self.style["tube_sides"],
                capping=True,
            )
        geometry.field_data["geometry_authority"] = ["display_only"]
        geometry.field_data["radius_is_physical"] = [False]
        return geometry

    def render_channel(self, pane):
        self.plotter.subplot(0, pane)
        self.plotter.renderer.remove_actor("selected", render=False)
        if self.bars[pane] is not None:
            self.plotter.remove_scalar_bar(self.bars[pane], render=False)
            self.bars[pane] = None
        for name in ("data", "repeats", "selection"):
            self.plotter.renderer.remove_actor(name, render=False)
        for index in range(8):
            self.plotter.renderer.remove_actor(f"category_label_{index}", render=False)
        if not self.channels[pane]:
            self.plotter.add_text("No source channels for this support type", name="heading")
            return
        channel = self.channels[pane][self.indices[pane]]
        source = self.meshes[pane]
        mesh = source.extract_cells(
            np.flatnonzero(np.asarray(source.cell_data["channel"]) == channel["key"])
        )
        self.displayed[pane] = mesh
        self.rendered[pane] = None
        unit = channel["unit"] or (
            "unit unknown" if channel["type"] == "numeric" else "categorical"
        )
        count = len(self.unlocated.get(channel["key"], [])) if pane else 0
        heading = textwrap.fill(channel["label"], 62) + f"\n{unit} · {mesh.n_cells} located records"
        heading += (
            f" · {count} unlocated (CSV only)\nPoint observations; no interval grades. Repeats are preserved."
            if pane
            else "\nRecorded depth intervals; geological labels are interpretations."
        )
        self.plotter.add_text(
            heading, position="upper_left", font_size=13, color="white", name="heading"
        )
        if not mesh.n_cells:
            self.plotter.add_text(
                "No supported geometry for this channel; see source CSV.",
                position=(12, 240),
                font_size=12,
                color="white",
                name="selected",
            )
            return
        options: dict[str, Any] = {
            "name": "data",
            "preference": "point" if pane else "cell",
            "reset_camera": False,
            "smooth_shading": True,
        }
        numeric = channel["type"] == "numeric"
        values = (
            np.asarray(mesh.cell_data["numeric_value"], dtype=float) if numeric else np.array([])
        )
        status_field = "group_status" if pane else "status"
        statuses = (
            np.asarray(mesh.cell_data[status_field])
            if status_field in mesh.cell_data
            else np.full(mesh.n_cells, "value")
        )
        limits = None
        if numeric:
            finite = values[np.isfinite(values) & (statuses == "value")]
            declared = [channel.get("minimum"), channel.get("maximum")]
            if all(isinstance(value, int | float) and np.isfinite(value) for value in declared):
                limits = tuple(declared)
                if limits[0] > limits[1]:
                    raise ValueError("native log channel numerical display bounds are inverted")
            elif len(finite):
                limits = (float(finite.min()), float(finite.max()))
            if channel["unit"] == "%" and limits is not None:
                limits = (0.0, 100.0)
            palette = np.asarray(self.style["point_palette" if pane else "numeric_palette"])
            colours = np.tile(self.style["actual_color"], (mesh.n_cells, 1))
            if limits is not None and limits[0] < limits[1]:
                valid = np.isfinite(values)
                indices = np.clip(
                    np.floor((values[valid] - limits[0]) / (limits[1] - limits[0]) * len(palette)),
                    0,
                    len(palette) - 1,
                ).astype(int)
                colours[valid] = palette[indices]
            else:
                if limits is not None:
                    # One recorded value has no range to stretch over: the middle of its palette,
                    # as the 3-D view draws it, never the trace's own colour.
                    colours[:] = palette[len(palette) // 2]
                suffix = (
                    f"\nConstant recorded value: {limits[0]:g} {unit}"
                    if limits is not None
                    else "\nNo unambiguous numeric scale; qualified/missing values are gray, repeats/conflicts pink."
                )
                self.plotter.add_text(
                    heading + suffix,
                    position="upper_left",
                    font_size=13,
                    color="white",
                    name="heading",
                )
            colours[~np.isfinite(values)] = self.style["qualified_color"]
        else:
            categories = channel.get("categories") or list(
                np.unique(np.asarray(mesh.cell_data["value_text"])[statuses == "value"])
            )
            palette = self.style[
                "categorical_palette_wide" if len(categories) > 10 else "categorical_palette"
            ]
            category_colours = {
                str(category): palette[i % len(palette)] for i, category in enumerate(categories)
            }
            colours = np.asarray(
                [
                    category_colours.get(str(value), self.style["missing_color"])
                    for value in mesh.cell_data["value_text"]
                ]
            )
            if len(categories) <= 8 and max(map(len, categories), default=0) <= 70:
                for index, category in enumerate(categories):
                    self.plotter.add_text(
                        str(category),
                        position=(12, 240 + 22 * (len(categories) - index - 1)),
                        font_size=10,
                        color=category_colours[str(category)],
                        name=f"category_label_{index}",
                    )
        colours[np.isin(statuses, ["missing", "qualified"])] = self.style["qualified_color"]
        colours[np.isin(statuses, ["repeat", "conflict"])] = self.style["conflict_color"]
        mesh.cell_data["display_rgb"] = np.round(255 * colours).astype(np.uint8)
        geometry = self._geometry(mesh, pane)
        actor = self.plotter.add_mesh(
            geometry, scalars="display_rgb", rgb=True, show_scalar_bar=False, **options
        )
        if numeric and limits is not None and limits[0] < limits[1]:
            actor.mapper.lookup_table = pv.LookupTable(
                cmap=ListedColormap(palette), n_values=len(palette), scalar_range=limits
            )
            actor.mapper.scalar_range = limits
            title = f"{'Point result' if pane else channel['label'].split(' - ')[0]} ({unit})"
            cast(Callable[..., Any], self.plotter.add_scalar_bar)(
                title=title,
                mapper=actor.mapper,
                color="white",
                vertical=False,
                title_font_size=11,
                label_font_size=10,
                position_x=0.1,
                width=0.8,
                position_y=0.17,
            )
            self.bars[pane] = title
        self.data_actors[pane] = actor
        self.rendered[pane] = cast(pv.PolyData, actor.mapper.dataset)
        if pane and "group_status" in mesh.cell_data:
            repeated = np.unique(
                mesh.cell_data["depth_m"][mesh.cell_data["group_status"] == "repeat"]
            )
            if len(repeated):
                centers = mesh.cell_centers().points
                points = (
                    np.asarray(
                        [
                            centers[np.flatnonzero(mesh.cell_data["depth_m"] == depth)[0]]
                            for depth in repeated
                        ]
                    )
                    - self.origin
                )
                marks = pv.PolyData(points).glyph(
                    orient=False,
                    scale=False,
                    geom=self._sphere(radius=self.style["point_radius_m"] * 1.25),
                )
                self.plotter.add_mesh(
                    marks,
                    color=self.style["conflict_color"],
                    style="wireframe",
                    name="repeats",
                    pickable=False,
                    reset_camera=False,
                )

    def cycle(self, pane, step):
        if not self.channels[pane]:
            return
        self.indices[pane] = (self.indices[pane] + step) % len(self.channels[pane])
        self.selected_records = []
        self.render_channel(pane)
        self.plotter.render()

    def reset_view(self):
        self.plotter.view_xz()  # ty: ignore[missing-argument]
        self.plotter.reset_camera()  # ty: ignore[missing-argument]
        self.plotter.render()

    def records_at(self, pane, cell):
        mesh = self.displayed[pane]
        if mesh is None or not 0 <= cell < mesh.n_cells:
            raise ValueError("native log record selection lies outside the active source support")
        if pane:
            indices = np.flatnonzero(
                np.asarray(mesh.cell_data["depth_m"]) == mesh.cell_data["depth_m"][cell]
            )
            return [json.loads(str(mesh.cell_data["record_json"][index])) for index in indices]
        return json.loads(str(mesh.cell_data["record_json"][cell]))

    def picked(self, location, picker):
        selected = picker.GetDataSet()
        cell = picker.GetCellId()
        if selected is None or cell < 0:
            return
        geometry = pv.wrap(selected)
        actor = (
            picker.GetViewProp()
            if hasattr(picker, "GetViewProp")
            else picker.GetActor()
            if hasattr(picker, "GetActor")
            else None
        )
        pane = next(
            (
                index
                for index, displayed_actor in enumerate(self.data_actors)
                if displayed_actor is not None
                and actor is not None
                and displayed_actor.GetAddressAsString("") == actor.GetAddressAsString("")
            ),
            None,
        )
        if pane is None:
            pane = next(
                (
                    index
                    for index, mesh in enumerate(self.rendered)
                    if mesh is not None
                    and mesh.GetAddressAsString("") == geometry.GetAddressAsString("")
                ),
                None,
            )
        if pane is None:
            return
        if "display_record_id" in geometry.cell_data:
            original = int(geometry.cell_data["display_record_id"][cell])
        elif "display_record_id" in geometry.point_data:
            point = geometry.GetCell(cell).GetPointId(0)
            original = int(geometry.point_data["display_record_id"][point])
        else:
            return
        records = self.records_at(pane, original)
        self.selected_records = records
        lines = []
        for row in records:
            depth = f"{row['depth_m']:g} m" if pane else f"{row['from_m']:g}–{row['to_m']:g} m"
            result = row.get("raw_value") or row.get("value")
            lines.extend(
                (
                    f"{depth} · {row.get('sample_id') or 'Source record'}",
                    f"Recorded result: {result}; qualifier: {row.get('qualifier') or 'none reported'}",
                )
            )
            for key, label, unit in (
                ("reported_error", "Source-reported error", "error_unit"),
                ("lod", "LOD / screening bound (see source notes)", "lod_unit"),
            ):
                if row.get(key) is not None:
                    lines.append(
                        f"{label}: {row[key]} {row.get(unit) or '(unit/convention unknown)'}"
                    )
            if row.get("notes"):
                lines.append("Source notes: " + str(row["notes"]))
            lines.append("Source: " + str(row.get("source") or "unrecorded"))
            if row.get("source_locator"):
                lines.append(str(row["source_locator"]))
        lines.append("Full metadata retained in VTP record_json and source CSV.")
        self.plotter.subplot(0, pane)
        self.plotter.add_text(
            "\n".join(textwrap.fill(line, 60) for line in lines),
            position=(12, 340),
            font_size=10,
            color="#e0ecfa",
            name="selected",
        )
        self.plotter.render()
