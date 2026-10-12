"""Open delivered scenes in the installed native PyVista/VTK environment."""

from __future__ import annotations

import argparse
import textwrap
from pathlib import Path
from urllib.parse import unquote, urlsplit


def _local_reference(root: Path, value: str) -> Path:
    reference = Path(value)
    if reference.is_absolute():
        return reference
    link = urlsplit(value.replace("\\", "/"))
    if link.scheme or link.netloc or link.query or link.fragment:
        raise ValueError("native viewer inputs must be local file references")
    return root / unquote(link.path)


def scene_plotter(source: Path, *, off_screen: bool = False):
    """Preserve projected scientific scenes and separate illustrative local drill exports."""
    source = Path(source).resolve()
    from mining_pipeline.core.datasets.scene_transport import read_scene_payload

    payload = read_scene_payload(source)
    if (
        payload.get("status") == "EXPORTED"
        and "interval_cells" in payload
        and "products" in payload
    ):
        from mining_pipeline.products.drill_log_native import NativeDrillLogView

        return NativeDrillLogView(source, off_screen=off_screen).plotter
    if payload.get("coordinate_mode") == "local_hole":
        reference = payload.get("native_drill_export")
        if reference:
            manifest = _local_reference(source.parent, reference)
        else:
            holes = payload.get("drillholes", [])
            if len(holes) != 1:
                raise ValueError(
                    "local drill view requires an explicit native_drill_export reference"
                )
            manifest = source.with_name(f"{holes[0]['id']}_Native_Export.json")
        from mining_pipeline.products.drill_log_native import NativeDrillLogView

        return NativeDrillLogView(manifest, scene=payload, off_screen=off_screen).plotter
    if payload.get("epsg") is None:
        raise ValueError(
            "projected scene requires its declared EPSG CRS; local holes must remain explicitly local"
        )
    from mining_pipeline.core.datasets.scientific_scene import ScientificScene
    from mining_pipeline.products.scene_native import NativeScene

    def selected(record):
        if record.get("kind") == "drill":
            hole = record["hole"]
            status = (
                "Planned design"
                if hole.get("kind") == "proposed"
                else "Recorded current / historical hole"
            )
            lines = [
                f"{hole.get('id') or record['node_id']} · {status}",
                f"Depth on displayed trajectory: {record['measured_depth_m']:.2f} m",
                record["path_basis"],
                record["depth_basis"],
                "Tube thickness is a display symbol, not physical borehole diameter.",
            ]
            for key, label in (
                ("position_basis", "Position basis"),
                ("elevation_basis", "Elevation basis"),
                ("survey_record", "Survey / trajectory source"),
                ("azimuth_reference", "Display north reference"),
            ):
                if hole.get(key):
                    lines.append(f"{label}: {hole[key]}")
        else:
            metadata = record.get("scientific_metadata") or {}
            lines = [
                f"{record.get('quantity') or 'Model cell'} · {record.get('unit') or 'Unit unknown'}",
                str(
                    record.get("qualification", {}).get("decision_basis")
                    or "Model qualification unrecorded"
                ),
                "Model result; geological uniqueness is not established by this view.",
                f"CRS: EPSG:{payload['epsg']}; source: {Path(record.get('authoritative_vtu') or '').name or 'unrecorded'}",
                f"Method: {metadata.get('method') or payload.get('method') or 'unrecorded'}; version: {metadata.get('algorithm_version') or metadata.get('processing_version') or 'unrecorded'}",
            ]
            scale = record.get("display_color_scale")
            if scale:
                lines.append(
                    f"Display: {scale['minimum']:g} to {scale['maximum']:g} {scale['unit']}; {scale['normalization']}; {scale['palette']} {scale['palette_version']}"
                )
        plotter.add_text(
            "\n".join(textwrap.fill(line, 70) for line in lines),
            position="upper_right",
            font_size=10,
            color="white",
            name="source-inspector",
        )
        plotter.render()

    plotter = NativeScene(ScientificScene.from_portable(payload), asset_root=source.parent).plotter(
        off_screen=off_screen, on_pick=selected
    )
    return plotter


def open_scene(source: Path, *, snapshot: Path | None = None) -> None:
    plotter = scene_plotter(source, off_screen=snapshot is not None)
    try:
        if snapshot is not None:
            snapshot = Path(snapshot)
            snapshot.parent.mkdir(parents=True, exist_ok=True)
            plotter.show(interactive=False, auto_close=False)
            plotter.screenshot(snapshot)
        else:
            plotter.show()
    finally:
        plotter.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "scene", type=Path, help="Delivered scene HTML/JSON or native drill export manifest"
    )
    parser.add_argument(
        "--snapshot", type=Path, help="Render an image without opening a desktop window"
    )
    args = parser.parse_args()
    try:
        open_scene(args.scene, snapshot=args.snapshot)
    except ImportError as error:
        parser.exit(
            2,
            f"Native visualization dependencies are unavailable: {error}. Install mining-pipeline[visualization].\n",
        )
    except (OSError, ValueError, RuntimeError, KeyError) as error:
        parser.exit(2, f"Cannot open native scene: {error}\n")


if __name__ == "__main__":
    main()
