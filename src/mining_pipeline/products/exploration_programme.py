"""Maps, sections and portable GIS for integrated trench and drill designs."""

from __future__ import annotations

import html
import json

import geopandas as gpd
import numpy as np
import pandas as pd

from mining_pipeline.core.magnetics import bodies
from mining_pipeline.products import qgis_project


def write_programme(
    output,
    *,
    holes,
    trenches,
    stations,
    evidence,
    volumes,
    terrain,
    metadata,
    boundary,
    render=True,
):
    from mining_pipeline.core.drilling.surfaces import supported_surface

    package = output / "Exploration_Programme.gpkg"
    if package.exists():
        package.unlink()
    trenches.to_file(package, layer="planned_trench", driver="GPKG", geometry_type="LineString Z")
    stations.to_file(package, layer="trench_setout_station", driver="GPKG", geometry_type="Point Z")
    body_rows = []
    for volume in volumes:
        surface = supported_surface(volume)
        faces = surface.faces.reshape(-1, 4)[:, 1:]
        body_rows.append(
            {
                "model": volume.name,
                "quantity": volume.quantity,
                "threshold": volume.threshold,
                "triangles": surface.n_cells,
                "method": str(surface.field_data["render_method"][0]),
                "geometry": bodies.body_surface_geometry(surface.points, faces),
            }
        )
    gpd.GeoDataFrame(body_rows, crs=metadata["epsg"]).to_file(  # ty: ignore[no-matching-overload]
        package, layer="supported_model_surface", driver="GPKG"
    )
    layers = [
        qgis_project.QgzLayer(
            name="Proposed exploration trenches",
            source=package.name + "|layername=planned_trench",
            geometry="LineString",
            group="Current trench and drill programme",
            symbol=qgis_project.line_symbol("235,117,25,255", 1.0),
        ),
        qgis_project.QgzLayer(
            name="Trench set-out stations",
            source=package.name + "|layername=trench_setout_station",
            geometry="Point",
            group="Current trench and drill programme",
            symbol=qgis_project.point_symbol("235,117,25,255", 2.0),
            visible=False,
        ),
        qgis_project.QgzLayer(
            name="Supported model contours",
            source=package.name + "|layername=supported_model_surface",
            geometry="Polygon",
            group="Current trench and drill programme",
            symbol=("fill", {"color": "70,150,210,90", "outline_style": "no"}),
            visible=False,
            polygon_3d_style=qgis_project.Polygon3DStyle(),
        ),
    ]
    qgis_project.write_layered_qgz(
        output / "Trench_Programme.qgz",
        epsg=metadata["epsg"],
        title=metadata["project"],
        layers=layers,
        initial_extent=qgis_project.QgzExtent(*boundary.bounds),
    )
    from mining_pipeline.products.qgis_merge import add_group

    add_group(output / "Drill_Programme.qgz", output / "Trench_Programme.qgz")
    if render:
        images = _maps(output, holes, trenches, evidence, volumes, terrain, boundary)
        _report(output, holes, trenches, evidence, metadata, images)
    columns = [
        "drill_hole_id",
        "stage",
        "easting",
        "northing",
        "azimuth_deg",
        "dip_deg",
        "planned_depth_m",
        "vertical_drop_m",
        "expected_test",
    ]
    trench_columns = [
        "trench_id",
        "start_easting",
        "start_northing",
        "end_easting",
        "end_northing",
        "length_m",
        "azimuth_deg",
        "elements",
        "depth_basis",
    ]
    committed = ""
    if metadata.get("committed_hole_ids"):
        committed = (
            "<p>Committed drilling: "
            + html.escape(", ".join(metadata["committed_hole_ids"]))
            + '. Its recorded design is preserved in <a href="Committed_Drill_Collars.csv">the committed schedule</a>. '
            + "The rankings and metre totals below cover remaining proposals.</p>"
        )
    document = f"""<!doctype html><html lang="en"><meta charset="utf-8"><title>{html.escape(metadata["project"])}</title>
<style>body{{font:16px/1.5 system-ui;color:#213142;max-width:1300px;margin:35px auto;padding:0 20px}}h1,h2{{color:#123b57}}table{{border-collapse:collapse;font-size:13px;width:100%}}th,td{{padding:8px;border-bottom:1px solid #ccd7df;text-align:left}}th{{background:#eaf1f6}}img{{max-width:100%}}a{{color:#0064aa}}</style>
<h1>{html.escape(metadata["project"])}</h1><p>{metadata["initial_metres"]:.0f} m initial drilling; {metadata["reserve_metres"]:.0f} m reserves. {len(trenches)} trench lines, {trenches.length_m.sum():.0f} m in total.</p>
<p><a href="Drill_Programme_3D.html">Interactive 3D</a> | <a href="Drill_Programme.qgz">QGIS</a> | <a href="Drill_Programme.pdf">PDF report</a> | <a href="Drill_Collars.csv">Drill schedule</a> | <a href="Trench_Schedule.csv">Trench schedule</a></p>
{committed}<img src="Programme_Overview.png" alt="Trench and drill locations"><h2>Ranked drill holes</h2>{holes[columns].round(1).to_html(index=False, border=0)}
<h2>Exploration trenches</h2><p>{html.escape(_trench_status(metadata, trenches))}</p>{trenches[trench_columns].round(1).to_html(index=False, border=0)}
<p>Coordinates: EPSG:{metadata["epsg"]}. Grid azimuth clockwise from north; negative drill dip below horizontal. Hole length is downhole. Excavation depth remains unknown where cover has not been measured.</p>
<h2>Evidence and sensitivity</h2><p>{html.escape(metadata["score"])}</p><p>Historical measurements and pXRF screening inform target ranking. Modelled intersections do not predict grades. Detailed comparisons: Historical_Evidence.csv, Ranking_Sensitivity.csv and Intersection_Scenarios.csv.</p></html>"""
    (output / "Drill_Programme.html").write_text(document, encoding="utf8")
    (output / "Exploration_Programme.json").write_text(
        json.dumps(
            {
                "project": metadata["project"],
                "trenches": len(trenches),
                "trench_status": metadata.get(
                    "trench_status", "PLANNED" if len(trenches) else "NO_ELIGIBLE_TRENCHES"
                ),
                "trench_screening": metadata.get("trench_screening", []),
                "trench_metres": float(trenches.length_m.sum()),
                "initial_metres": metadata["initial_metres"],
                "reserve_metres": metadata["reserve_metres"],
                "excavation_depth_measured": False,
                "historical_located_holes": len(evidence.collars),
                "historical_element_records": len(evidence.historical),
                "surface_rendering": "Native mesh contours with target-cell boundary fallback; planning uses original cells",
                "live_ai_provider_used": False,
                "external_delivery_used": False,
            },
            indent=2,
        ),
        encoding="utf8",
    )


def _trench_status(metadata, trenches):
    if len(trenches):
        return "Surface anomalies are tested using shallow supported IP and magnetic responses, historical evidence and mapped context."
    reasons = sorted({str(r["reason"]) for r in metadata.get("trench_screening", [])})
    return "No trench proposed. " + "; ".join(reasons)


def _overview(output, holes, trenches, evidence, terrain, boundary):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle

    x = [*holes.easting, *holes.end_easting, *trenches.start_easting, *trenches.end_easting]
    y = [*holes.northing, *holes.end_northing, *trenches.start_northing, *trenches.end_northing]
    extent = (min(x) - 250, max(x) + 250, min(y) - 250, max(y) + 250)
    xs, ys = np.linspace(extent[0], extent[1], 450), np.linspace(extent[2], extent[3], 450)
    xx, yy = np.meshgrid(xs, ys)
    z = terrain(xx.ravel(), yy.ravel()).reshape(xx.shape)
    fig, (ax, locator) = plt.subplots(
        1, 2, figsize=(12, 9), layout="constrained", gridspec_kw={"width_ratios": [4, 1]}
    )
    ax.imshow(z, origin="lower", extent=extent, cmap="Greys", alpha=0.45)
    scope = gpd.GeoSeries([boundary]).boundary
    scope.plot(ax=ax, color="#566875", linewidth=0.7, label="Planning boundary")
    scope.plot(ax=locator, color="#566875", linewidth=0.6)
    locator.add_patch(
        Rectangle(
            (extent[0], extent[2]),
            extent[1] - extent[0],
            extent[3] - extent[2],
            fill=False,
            edgecolor="#247baa",
            linewidth=1.5,
        )
    )
    locator.set_title("Search footprint", fontsize=9)
    locator.set_xticks([])
    locator.set_yticks([])
    locator.set_aspect("equal")
    chemistry = evidence.chemistry.drop_duplicates("sample_id")
    inside = chemistry[
        (chemistry.easting.between(extent[0], extent[1]))
        & (chemistry.northing.between(extent[2], extent[3]))
    ]
    ax.scatter(
        inside.easting, inside.northing, s=6, c="#808890", label="Surface samples", alpha=0.6
    )
    anomalous = evidence.chemistry[
        evidence.chemistry.anomalous & evidence.chemistry.element.isin(evidence.elements)
    ].drop_duplicates("sample_id")
    ax.scatter(anomalous.easting, anomalous.northing, s=16, c="#d2387a", label="Surface anomalies")
    if len(evidence.collars):
        evidence.collars.plot(
            ax=ax, color="#756185", marker="x", markersize=35, label="Historical collars"
        )
    if len(trenches):
        trenches.plot(ax=ax, color="#e77519", linewidth=2, label="Trenches")
    for row in trenches.itertuples():
        ax.annotate(
            row.trench_id,
            (row.start_easting, row.start_northing),
            fontsize=7,
            color="#9b4609",
            xytext=(4, 4),
            textcoords="offset points",
        )
    for row in holes.itertuples():
        colour = "#11622f" if row.stage == "INITIAL" else "#267da0"
        ax.plot(
            [row.easting, row.end_easting],
            [row.northing, row.end_northing],
            color=colour,
            linewidth=2,
        )
        ax.scatter(row.easting, row.northing, color=colour, s=40)
        ax.annotate(
            row.drill_hole_id,
            (row.easting, row.northing),
            xytext=(5, 5),
            textcoords="offset points",
            fontsize=9,
            color=colour,
        )
    ax.set(
        xlim=extent[:2],
        ylim=extent[2:],
        xlabel="Easting (m)",
        ylabel="Northing (m)",
        title="Exploration trenches and ranked drill holes",
    )
    ax.ticklabel_format(style="plain", useOffset=False)
    ax.set_aspect("equal")
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.14), ncol=3, fontsize=8)
    ax.grid(alpha=0.15)
    fig.savefig(output / "Programme_Overview.png", dpi=160)
    plt.close(fig)
    return anomalous


def _maps(output, holes, trenches, evidence, volumes, terrain, boundary):
    anomalous = _overview(output, holes, trenches, evidence, terrain, boundary)
    import matplotlib.pyplot as plt

    images = {"overview": "Programme_Overview.png"}
    images.update(_trench_maps(output, trenches, evidence, anomalous))
    for hole in holes.itertuples():
        direction = np.array(
            [np.sin(np.radians(hole.azimuth_deg)), np.cos(np.radians(hole.azimuth_deg))]
        )
        normal = np.array([-direction[1], direction[0]])
        collar = np.array([hole.easting, hole.northing])
        fig, axes = plt.subplots(1, 2, figsize=(12, 5), layout="constrained", sharey=True)
        for family, ax in zip(("ip", "magnetic"), axes, strict=True):
            for volume in [
                v for v in volumes if v.family == family and (family == "ip" or "MVI" in v.name)
            ]:
                offset = volume.centres[:, :2] - collar
                along, across = offset @ direction, offset @ normal
                selected = volume.valid & (abs(across) <= 50) & (along >= -250) & (along <= 450)
                if selected.any():
                    im = ax.scatter(
                        along[selected],
                        volume.centres[selected, 2],
                        c=volume.values[selected] / volume.threshold,
                        s=12,
                        cmap="viridis",
                        vmin=0,
                        vmax=2,
                    )
                    fig.colorbar(im, ax=ax, label="Model response / target threshold", shrink=0.65)
            ts = np.linspace(-250, 450, 150)
            txy = collar + ts[:, None] * direction
            ax.plot(ts, terrain(txy[:, 0], txy[:, 1]), color="#52534b", lw=1)
            horizontal = np.hypot(
                hole.end_easting - hole.easting, hole.end_northing - hole.northing
            )
            ax.plot(
                [0, horizontal],
                [hole.rl_m, hole.end_elevation_m],
                color="#ca3329",
                lw=2,
                label="Proposed trajectory",
            )
            a, b = hole.target_intercept_from_m, hole.target_intercept_to_m
            ax.plot(
                np.array([a, b]) * np.cos(np.radians(hole.dip_deg)),
                hole.rl_m + np.array([a, b]) * np.sin(np.radians(hole.dip_deg)),
                color="#e99920",
                lw=5,
                label="Primary model interval",
            )
            ax.set(
                xlim=(-250, 450),
                ylim=(hole.rl_m - 400, hole.rl_m + 80),
                xlabel="Distance along section from collar (m)",
                title=family.upper() + " | 100 m section corridor",
            )
            ax.grid(alpha=0.15)
        axes[0].set_ylabel("Elevation in common DEM reference (m)")
        axes[0].legend(fontsize=7, loc="lower left")
        fig.suptitle(
            f"{hole.drill_hole_id} | grid azimuth {hole.azimuth_deg:.0f} deg | dip {hole.dip_deg:.0f} deg"
        )
        filename = hole.drill_hole_id + "_Section.png"
        fig.savefig(output / filename, dpi=150)
        plt.close(fig)
        images[hole.drill_hole_id] = filename
    return images


def _trench_maps(output, trenches, evidence, anomalous):
    import matplotlib.pyplot as plt
    from matplotlib.ticker import MaxNLocator
    from shapely.geometry import Point

    images = {}
    for trench in trenches.itertuples():
        fig, (map_ax, profile_ax) = plt.subplots(1, 2, figsize=(12, 4), layout="constrained")
        xy = np.array(trench.geometry.coords)
        map_ax.plot(xy[:, 0], xy[:, 1], color="#e77519", linewidth=2)
        cx, cy = xy[:, :2].mean(axis=0)
        radius = max(trench.length_m, 200) * 0.7
        local = evidence.chemistry.drop_duplicates("sample_id")
        local = local[np.hypot(local.easting - cx, local.northing - cy) <= radius * 1.5]
        map_ax.scatter(local.easting, local.northing, s=12, c="#808890")
        near = anomalous[np.hypot(anomalous.easting - cx, anomalous.northing - cy) <= radius * 1.5]
        map_ax.scatter(near.easting, near.northing, s=25, c="#d2387a")
        label_index = 0
        for sample in near.itertuples():
            if trench.geometry.distance(Point(sample.easting, sample.northing)) > 25:
                continue
            right = sample.easting > cx + radius * 0.4
            top = label_index % 2 == 1
            label_index += 1
            map_ax.annotate(
                str(sample.sample_id),
                (sample.easting, sample.northing),
                fontsize=6,
                xytext=(-3 if right else 3, -8 if top else 8),
                textcoords="offset points",
                ha="right" if right else "left",
                va="top" if top else "bottom",
                clip_on=True,
            )
        map_ax.set(
            xlim=(cx - radius, cx + radius),
            ylim=(cy - radius, cy + radius),
            xlabel="Easting (m)",
            ylabel="Northing (m)",
            title=trench.trench_id + " | surface sampling",
        )
        map_ax.ticklabel_format(style="plain", useOffset=False)
        map_ax.xaxis.set_major_locator(MaxNLocator(nbins=3))
        map_ax.set_aspect("equal")
        distance = np.r_[0, np.cumsum(np.linalg.norm(np.diff(xy[:, :2], axis=0), axis=1))]
        profile_ax.plot(distance, xy[:, 2], color="#52534b")
        profile_ax.set(
            xlabel="Chainage (m)",
            ylabel="DEM elevation (m)",
            title="Ground profile; excavation depth unmeasured",
        )
        profile_ax.grid(alpha=0.2)
        filename = trench.trench_id + "_Plan_Profile.png"
        fig.savefig(output / filename, dpi=150)
        plt.close(fig)
        images[trench.trench_id] = filename
    return images


def _report(output, holes, trenches, evidence, metadata, images):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import (
        Image,
        PageBreak,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    styles = getSampleStyleSheet()
    styles["BodyText"].fontSize = 9
    styles["BodyText"].leading = 13
    story: list = []

    def para(text, style="BodyText"):
        story.append(Paragraph(html.escape(str(text)), styles[style]))
        story.append(Spacer(1, 7))

    def table(data, widths=None):
        t = Table(
            [[Paragraph(html.escape(str(x)), styles["BodyText"]) for x in row] for row in data],
            colWidths=widths,
            repeatRows=1,
        )
        t.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eaf1f6")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LINEBELOW", (0, 0), (-1, -1), 0.4, colors.HexColor("#ccd7df")),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ]
            )
        )
        story.append(t)

    para(metadata["project"], "Title")
    para(
        f"{int((holes.stage == 'INITIAL').sum())} initial holes: {metadata['initial_metres']:.0f} m. {int((holes.stage == 'RESERVE').sum())} reserves: {metadata['reserve_metres']:.0f} m. {len(trenches)} exploration trench lines: {trenches.length_m.sum():.0f} m."
    )
    story.append(Image(str(output / images["overview"]), width=550, height=412))
    story.append(PageBreak())
    para("Drill schedule", "Heading1")
    if metadata.get("committed_hole_ids"):
        para(
            f"Committed drilling: {', '.join(metadata['committed_hole_ids'])}. "
            "The recorded design is preserved in Committed_Drill_Collars.csv. "
            "The rankings and metre totals here cover remaining proposals."
        )
    table(
        [["Hole", "Stage", "Easting", "Northing", "Grid az.", "Dip", "Length m", "Vertical m"]]
        + [
            [
                r.drill_hole_id,
                r.stage,
                f"{r.easting:.0f}",
                f"{r.northing:.0f}",
                f"{r.azimuth_deg:.0f}",
                f"{r.dip_deg:.0f}",
                f"{r.planned_depth_m:.0f}",
                f"{r.vertical_drop_m:.0f}",
            ]
            for r in holes.itertuples()
        ]
    )
    para(
        f"EPSG:{metadata['epsg']}. Bearings are clockwise from grid north; dip is negative below horizontal. Drill_Collars.csv also includes true bearings and latitude/longitude. Model intersections are downhole lengths, not true geological widths."
    )
    para("What the designs test", "Heading2")
    para(
        "Trenches test shallow continuity across surface geochemical anomalies. The drill holes test supported geophysical responses at depth, with historical and surface chemistry influencing priority. Inspect trenches and channel assays before committing linked drill alternatives."
    )
    para("Depth and material forecasts", "Heading2")
    para(
        "Hole completion depths include a tail beyond the primary model interval. Exact grades are not forecast. Nearby historical measurements are analogues whose collar positions and missing downhole surveys limit spatial transfer. The physical cause of an IP or magnetic response remains a geological question."
    )
    for hole in holes.itertuples():
        story.append(PageBreak())
        para(
            f"{hole.drill_hole_id} | {hole.stage.title()} | {hole.planned_depth_m:.0f} m",
            "Heading1",
        )
        para(hole.expected_test)
        para(
            f"E {hole.easting:.0f}, N {hole.northing:.0f}; RL {hole.rl_m:.1f} m. Grid bearing {hole.azimuth_deg:.1f}; true bearing {hole.azimuth_true_deg:.1f}; dip {hole.dip_deg:.1f}. Rig: {hole.rig}, {hole.core_size}."
        )
        para(
            f"Primary model interval {hole.target_intercept_from_m:.0f}-{hole.target_intercept_to_m:.0f} m downhole. {hole.inclination_basis}. Surface anomaly elements: {hole.surface_anomaly_elements or 'none within the local radius'}. Nearby historical holes: {hole.nearby_historical_holes or 'none within the local radius'}."
        )
        prognosis_path = output / "Model_Prognosis.csv"
        if prognosis_path.exists():
            forecast = pd.read_csv(prognosis_path)
            forecast = forecast[
                (forecast.drill_hole_id == hole.drill_hole_id)
                & (forecast.source_model == hole.source_model)
            ]
            labels = {
                "chargeability_mv_v": "Chargeability (mV/V)",
                "chargeability_sparse_mv_v": "Sparse chargeability (mV/V)",
                "resistivity_ohm_m": "Resistivity (ohm m)",
            }
            numbers = [
                f"{labels.get(str(r.quantity), str(r.quantity).replace('_', ' '))}: median {r.median:.3g}, range {r.minimum:.3g}-{r.maximum:.3g}"
                for r in forecast.itertuples()
            ]
            para("Modelled primary interval: " + "; ".join(numbers))
        story.append(Image(str(output / images[hole.drill_hole_id]), width=730, height=304))
        para(
            f"Collar/bearing/dip checks intersected the primary target in {hole.perturbation_hits}/{hole.perturbation_cases} scenarios. Threshold and elevation scenarios are in Intersection_Scenarios.csv; this is sensitivity testing, not a discovery probability."
        )
        if len(evidence.historical):
            h = evidence.historical[
                np.hypot(
                    evidence.historical.easting - hole.aim_easting,
                    evidence.historical.northing - hole.aim_northing,
                )
                <= evidence.history_radius_m
            ]
            rows = []
            for (hid, element, method), part in h.groupby(["hole_id", "element", "method"]):
                peak = part.loc[part.value_ppm.idxmax()]
                rows.append(
                    [hid, element, method, f"{peak.value_ppm:g}", f"{peak.from_m:g}-{peak.to_m:g}"]
                )
            if rows:
                story.append(PageBreak())
                para(hole.drill_hole_id + " | nearby recorded assays", "Heading1")
                para(
                    "Recorded maxima by hole, element and analytical method. Units converted to ppm; these are measured historical values, not predicted grades in the proposed hole. Full intervals, transcription status and quality weights are in Historical_Evidence.csv."
                )
                table(
                    [["Historical hole", "Element", "Method", "Peak ppm", "Recorded depth m"]]
                    + rows
                )
    story.append(PageBreak())
    para("Trench schedule", "Heading1")
    para(_trench_status(metadata, trenches))
    table(
        [["Line", "Start E / N", "End E / N", "Length m", "Bearing", "Elements"]]
        + [
            [
                r.trench_id,
                f"{r.start_easting:.1f} / {r.start_northing:.1f}",
                f"{r.end_easting:.1f} / {r.end_northing:.1f}",
                f"{r.length_m:.0f}",
                f"{r.azimuth_deg:.0f}",
                r.elements,
            ]
            for r in trenches.itertuples()
        ]
    )
    spacing = metadata["input_spec"].get("trenching", {})
    para(
        "Trench depth is not determined by the geophysical cell size. Where cover depth is unknown, use a pilot exposure to establish bedrock and excavation conditions. The schedule leaves depth, width and volume empty unless supplied as explicit design assumptions. "
        f"Channel interval: {spacing.get('sampling_interval_m', 2):g} m design spacing, shortened at geological contacts; set-out stations: {spacing.get('station_interval_m', 10):g} m."
    )
    for trench in trenches.itertuples():
        story.append(PageBreak())
        para(trench.trench_id + " | trench plan and ground profile", "Heading1")
        para(
            f"Start E {trench.start_easting:.1f}, N {trench.start_northing:.1f}; end E {trench.end_easting:.1f}, N {trench.end_northing:.1f}. Length {trench.length_m:.0f} m; grid bearing {trench.azimuth_deg:.1f} degrees."
        )
        para(
            f"{trench.orientation_basis}. Target elements: {trench.elements}. {trench.samples_within_25m} anomaly stations within 25 m of the line. {trench.expected_test}."
        )
        para(
            f"Shallow model test range: 0-{trench.shallow_model_depth_m:g} m below DEM. IP target footprint covers {trench.ip_target_fraction:.0%} of line stations; magnetic target footprint {trench.magnetic_target_fraction:.0%}. Contributions: IP {trench.ip_contribution:.2f}, magnetics {trench.magnetic_contribution:.2f}. Models: {trench.geophysical_models or 'no shallow target response under this line'}. This depth range is model context, not an excavation depth."
        )
        story.append(Image(str(output / images[trench.trench_id]), width=730, height=243))
        para(
            f"Maximum sampled surface slope {trench.maximum_slope_deg:.1f} degrees. {trench.depth_basis}. Set-out stations are provided in Exploration_Programme.gpkg; channel sampling follows actual rock exposures and contacts."
        )
    story.append(PageBreak())
    para("Ranking and model support", "Heading1")
    para(metadata["score"])
    para(
        "IP uses DC and conditional IP depth-of-investigation filters and acquisition proximity. Magnetic scalar and vector alternatives count as one family. MVI has no vector DOI estimate. Broad full-model shells remain available for interpretation; the supported contours show the subset used for planning."
    )
    para(
        "The historical register has no downhole surveys. Source-transcription checks are retained; historical values receive conservative quality weights. The magnetic vertical reference is aligned using the existing empirical offset. Surface terrain is the existing ALOS DEM, with drone imagery as a drape where available."
    )
    para(
        metadata["input_spec"].get(
            "processing_summary",
            "Source processing is reused; only evidence integration, targeting and presentation are recalculated.",
        )
        + " Ranking_Sensitivity.csv reports leave-one-family-out ranks among searched candidates. Refining a display mesh does not improve the underlying measurement resolution."
    )
    para(
        "Method references: CIM Mineral Exploration Best Practice Guidelines (2018); Seequent Leapfrog Geo drillhole planning and model evaluations. All source paths and hashes are recorded in Drill_Programme.json."
    )

    def footer(canvas, doc):
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#526777"))
        canvas.drawString(36, 20, metadata["project"])
        canvas.drawRightString(805, 20, str(doc.page))

    SimpleDocTemplate(
        str(output / "Drill_Programme.pdf"),
        pagesize=landscape(A4),
        rightMargin=36,
        leftMargin=36,
        topMargin=30,
        bottomMargin=34,
    ).build(story, onFirstPage=footer, onLaterPages=footer)
