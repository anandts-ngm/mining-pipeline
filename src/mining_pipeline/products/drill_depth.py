"""True-scale trajectory section and the corresponding depth definitions."""

from html import escape

import matplotlib
import numpy as np

from mining_pipeline.core.datasets.atomic import atomic_bytes


def interval_path(profile, start_m: float, end_m: float) -> tuple[np.ndarray, np.ndarray]:
    """Section coordinates of the trajectory from ``start_m`` to ``end_m`` measured depth.

    The interval follows every profile sample between its ends, so on a curved hole it stays on
    the trajectory instead of cutting the chord between its end points.
    """

    md = profile.downhole_m.to_numpy(float)
    inside = md[(md > start_m) & (md < end_m)]
    depths = np.concatenate(([start_m], inside, [end_m]))
    return (
        np.interp(depths, md, profile.horizontal_offset_m.to_numpy(float)),
        np.interp(depths, md, profile.elevation_m.to_numpy(float)),
    )


def write_section(output, hole, profile, *, reported_depth_m=None, intersections=(), notes=()):
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(1, 2, figsize=(12, 7), layout="constrained")
    ax = axes[0]
    x = profile.horizontal_offset_m.to_numpy()
    z = profile.elevation_m.to_numpy()
    ax.plot(
        x, profile.local_ground_elevation_m, color="#6a7945", label="DEM ground above trajectory"
    )
    ax.plot(
        x,
        z,
        color="#444444",
        linewidth=2,
        label="Planned trajectory" if hole.get("kind") == "proposed" else "Recorded trajectory",
    )
    colors = {"ip": "#8237ad", "magnetic": "#197fbc"}
    for interval in intersections:
        start, end = interval["from_m"], interval["to_m"]
        xx, zz = interval_path(profile, start, end)
        color = colors.get(interval.get("family"), "#b58a27")
        ax.plot(
            xx,
            zz,
            color=color,
            linewidth=6,
            alpha=0.55,
            label=f"{interval['name']}: {start:g}–{end:g} m MD",
        )
    if reported_depth_m is not None:
        xx, zz = (
            np.interp(reported_depth_m, profile.downhole_m, x),
            np.interp(reported_depth_m, profile.downhole_m, z),
        )
        ax.scatter(
            [xx],
            [zz],
            c="#dc5034",
            s=50,
            zorder=5,
            label=f"Reported {reported_depth_m:g} m on planned path",
        )
    ax.set_aspect("equal", adjustable="datalim")
    ax.set_xlabel("Horizontal distance from collar (m)")
    ax.set_ylabel("Elevation in planning reference (m)")
    ax.set_title("Vertical section · equal horizontal and vertical scale")
    axes[1].plot(
        profile.downhole_m,
        profile.vertical_drop_from_collar_m,
        label="Vertical drop below collar",
        color="#a74d24",
    )
    axes[1].plot(
        profile.downhole_m,
        profile.depth_below_local_ground_m,
        label="Depth below local DEM ground",
        color="#197fbc",
    )
    axes[1].plot(
        profile.downhole_m,
        profile.downhole_m,
        linestyle="--",
        color="#777777",
        label="Distance drilled along hole",
    )
    axes[1].set_xlabel("Distance along hole / measured depth (m)")
    axes[1].set_ylabel("Depth or distance (m)")
    axes[1].set_title("Three different depth quantities")
    for panel in axes:
        panel.grid(alpha=0.2)
        panel.legend(fontsize=7, loc="best")
    fig.suptitle(f"{hole['id']} · terrain and trajectory inspection", fontsize=14)
    fig.savefig(output / "Drill_Depth_Section.png", dpi=160)
    plt.close(fig)
    note_html = "".join(f"<p>{escape(str(note))}</p>" for note in notes)
    atomic_bytes(
        output / "Drill_Depth_Review.html",
        f"""<!doctype html><html lang="en"><meta charset="utf-8"><title>{escape(hole["id"])} depth inspection</title>
<style>body{{font:16px/1.6 system-ui;background:#101820;color:#e6edf3;max-width:1200px;margin:25px auto;padding:20px}}img{{width:100%}}a{{color:#7dc5ed}}</style>
<h1>{escape(hole["id"])} · terrain and depth</h1>{note_html}<img src="Drill_Depth_Section.png" alt="True-scale drill section and depth comparison">
<p>Model response intervals are existing predictions along the trajectory; the figure does not show the full body cross-section or measured mineral grades.</p>
<p><a href="Drill_Depth_Profile.csv">Depth calculations</a> · <a href="Drill_Depth_Audit.json">Elevation and source record</a></p></html>""".encode(),
    )
