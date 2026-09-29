"""Portable comparison of geological drill hypotheses and native model support."""

import html
import json

import geopandas as gpd
import numpy as np
from shapely.geometry import LineString, Point

from mining_pipeline.core.magnetics import bodies
from mining_pipeline.products import qgis_project


def write_comparison(
    output, rows, models, profiles, *, metadata, budgets_m=(), notes=(), render=True
):
    rows.to_csv(output / "Drill_Design_Comparison.csv", index=False)
    models.to_csv(output / "Drill_Design_Model_Support.csv", index=False)
    for name, profile in profiles.items():
        profile.to_csv(output / f"Comparison_{name}_Profile.csv", index=False)
    programmes = []
    for name, group in rows.groupby("group", sort=False):
        total = float(group.planned_depth_m.sum())
        programmes.append(
            {
                "programme": name,
                "holes": len(group),
                "metres": total,
                "all_geometry_feasible": bool(group.geometry_status.eq("FEASIBLE_DESIGN").all()),
                **{
                    f"within_{float(budget):g}m_budget": total <= float(budget)
                    for budget in budgets_m
                },
            }
        )
    import pandas as pd

    totals = pd.DataFrame(programmes)
    totals.to_csv(output / "Drill_Programme_Budget_Comparison.csv", index=False)
    epsg = metadata["epsg"]
    collars = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        rows, geometry=[Point(r.easting, r.northing, r.rl_m) for r in rows.itertuples()], crs=epsg
    )
    traces = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        rows,
        geometry=[
            LineString(
                [
                    (r.easting, r.northing, r.rl_m),
                    (r.end_easting, r.end_northing, r.end_elevation_m),
                ]
            )
            for r in rows.itertuples()
        ],
        crs=epsg,
    )
    package = output / "Drill_Design_Comparison.gpkg"
    collars.to_file(package, layer="comparison_collar", driver="GPKG")
    traces.to_file(package, layer="comparison_trace", driver="GPKG")
    xmin, ymin, xmax, ymax = traces.total_bounds
    margin = max(50.0, max(xmax - xmin, ymax - ymin) * 0.05)
    qgis_project.write_layered_qgz(
        output / "Drill_Design_Comparison.qgz",
        epsg=epsg,
        title="Drill design comparison",
        layers=[
            qgis_project.QgzLayer(
                name="Alternative and updated drill collars",
                source=package.name + "|layername=comparison_collar",
                geometry="Point",
                group="Design comparison",
                symbol=qgis_project.point_symbol("110,70,180,255", 2.5),
            ),
            qgis_project.QgzLayer(
                name="Alternative and updated drill trajectories",
                source=package.name + "|layername=comparison_trace",
                geometry="LineString",
                group="Design comparison",
                symbol=qgis_project.line_symbol("110,70,180,255", 0.8),
            ),
        ],
        initial_extent=qgis_project.QgzExtent(
            xmin - margin, ymin - margin, xmax + margin, ymax + margin
        ),
    )
    from mining_pipeline.products.qgis_merge import add_group

    if (output / "Drill_Programme.qgz").is_file():
        add_group(output / "Drill_Programme.qgz", output / "Drill_Design_Comparison.qgz")
    scene_path = output / "Drill_Programme_3D.html"
    if scene_path.is_file():
        from mining_pipeline.products.programme_delivery import read_scene

        (output / "Drill_Design_Comparison_3D.html").write_text(
            render_comparison_scene(read_scene(scene_path), rows, metadata), encoding="utf8"
        )
    method = "Straight trajectories sampled on native model cells. Supported metres retain the configured DOI, sensitivity, survey-distance and depth filters. Midpoint sampling has the listed step; unsupported intervals are not extrapolated. Model support and high response are separate from geological hypothesis validity."
    method += f" Midpoint spacing: {float(rows.sampling_step_m.iloc[0]):g} m; partial interval lengths are retained."
    (output / "Drill_Design_Comparison.json").write_text(
        json.dumps(
            {
                "method": method,
                "coordinate_convention": metadata["coordinate_convention"],
                "programmes": programmes,
                "notes": list(notes),
                "model_thresholds": metadata["model_thresholds"],
                "grade_predictions": "Not estimated",
                "maximum_target_depth_m": metadata.get(
                    "comparison_maximum_target_depth_m",
                    metadata["settings"].get("maximum_target_depth_m"),
                ),
                "excluded_models": metadata.get("comparison_excluded_models", []),
            },
            indent=2,
        ),
        encoding="utf8",
    )
    if render:
        _report(output, rows, models, totals, metadata, method, notes)


def render_comparison_scene(scene, rows, metadata):
    import copy

    scene = copy.deepcopy(scene)
    records = []
    for r in rows.to_dict("records"):
        records.append(
            {
                "id": r["design_id"],
                "label": r["design_id"],
                "kind": "proposed",
                "stage": r["group"],
                "e": r["easting"],
                "n": r["northing"],
                "z": r["rl_m"],
                "e1": r["end_easting"],
                "n1": r["end_northing"],
                "z1": r["end_elevation_m"],
                "depth_m": r["planned_depth_m"],
                "azimuth_deg": r["azimuth_deg"],
                "dip_deg": r["dip_deg"],
                "vertical_drop_m": r["vertical_drop_m"],
                "expected_test": r["hypothesis"],
                "title": r["group"] + " | " + r["hypothesis"],
                "rig": r["compatible_rigs"],
                "core_size": metadata["settings"]["core_size"],
            }
        )
    from mining_pipeline.products.programme_delivery import merge_drillholes

    existing = scene.get("drillholes", [])
    committed_ids = set(metadata.get("committed_hole_ids", []))
    scene["drillholes"] = merge_drillholes(
        existing, records, committed_ids.intersection(h["id"] for h in existing)
    )
    scene["project"] = metadata["project"] + " | alternative design comparison"
    for low, high, first, last in (
        ("zmin", "zmax", "rl_m", "end_elevation_m"),
        ("emin", "emax", "easting", "end_easting"),
        ("nmin", "nmax", "northing", "end_northing"),
    ):
        values = rows[[first, last]].to_numpy()
        scene["bounds"][low] = min(scene["bounds"][low], float(values.min()))
        scene["bounds"][high] = max(scene["bounds"][high], float(values.max()))
    return bodies.render_scene_html(scene)


def _report(output, rows, models, totals, metadata, method, notes):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import (
        KeepTogether,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    styles = getSampleStyleSheet()
    styles["BodyText"].fontSize = 9
    styles["BodyText"].leading = 12
    story = [
        Paragraph("Drill design comparison", styles["Title"]),
        Paragraph(html.escape(metadata["project"]), styles["BodyText"]),
        Spacer(1, 10),
    ]

    def paragraph(text):
        return Paragraph(html.escape(str(text)), styles["BodyText"])

    def table(frame, widths):
        data = [[paragraph(str(c).replace("_", " ")) for c in frame.columns]]
        data.extend(
            [
                [
                    paragraph(
                        f"{v:.1f}"
                        if isinstance(v, (float, np.floating)) and np.isfinite(v)
                        else "Unknown"
                        if isinstance(v, (float, np.floating))
                        else v
                    )
                    for v in row
                ]
                for row in frame.itertuples(index=False, name=None)
            ]
        )
        t = Table(data, colWidths=widths, repeatRows=1, hAlign="LEFT")
        t.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eaf1f6")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                    ("LINEBELOW", (0, 0), (-1, -1), 0.3, colors.lightgrey),
                ]
            )
        )
        return t

    story.extend([paragraph(method), paragraph(metadata["coordinate_convention"]), Spacer(1, 10)])
    for note in notes:
        story.extend([paragraph(note), Spacer(1, 5)])
    story.extend(
        [
            Paragraph("Programme metre budgets", styles["Heading2"]),
            table(totals, [760 / len(totals.columns)] * len(totals.columns)),
        ]
    )
    story.extend(
        [
            Paragraph("Collars and trajectories", styles["Heading2"]),
            table(
                rows[
                    [
                        "design_id",
                        "easting",
                        "northing",
                        "azimuth_deg",
                        "dip_deg",
                        "planned_depth_m",
                        "vertical_drop_m",
                        "geometry_status",
                    ]
                ],
                [120, 90, 90, 65, 60, 70, 80, 185],
            ),
        ]
    )
    for r in rows.itertuples():
        section_start = len(story)
        story.extend(
            [
                Paragraph(html.escape(r.design_id + " | " + r.group), styles["Heading2"]),
                paragraph(r.hypothesis),
                paragraph("Source: " + r.source),
            ]
        )
        distance = getattr(r, "nearest_historical_collar_m", None)
        if distance is not None and np.isfinite(distance):
            story.append(
                paragraph(
                    f"Nearest historical collar: {distance:.0f} m. Collar proximity alone does not establish a repeated subsurface test."
                )
            )
        subset = models[(models.design_id == r.design_id) & (models.family == "ip")]
        if len(subset):
            quantities = ", ".join(
                sorted(
                    {
                        {"chargeability_mv_v": "Chargeability (mV/V)"}.get(q, q)
                        for q in subset.quantity.astype(str)
                    }
                )
            )
            story.append(
                paragraph(
                    "Response field and units: "
                    + quantities
                    + ". Length columns are downhole metres."
                )
            )
            story.append(
                table(
                    subset[
                        [
                            "model",
                            "supported_m",
                            "unsupported_m",
                            "supported_high_m",
                            "target_supported_m",
                            "target_unsupported_m",
                            "target_supported_mean",
                        ]
                    ],
                    [130, 100, 100, 100, 110, 110, 110],
                )
            )
            reason_names = {
                "failed_finite_value_m": "no finite model value",
                "failed_below_surface_m": "cell at or above DEM",
                "failed_within_depth_limit_m": "beyond comparison depth",
                "failed_within_model_core_m": "outside model core",
                "failed_within_planning_area_m": "outside planning area",
                "failed_within_footprint_m": "outside measured footprint",
                "failed_doi_dc_index_passes_m": "DC DOI above limit or unavailable",
                "failed_doi_ip_index_passes_m": "IP DOI above limit or unavailable",
                "failed_sensitivity_passes_m": "low or missing sensitivity",
                "failed_near_ip_line_m": "beyond profile-distance limit",
            }
            for model_row in subset.to_dict("records"):
                failures = [
                    f"{reason_names.get(key, key)}: {value:.0f} m"
                    for key, value in model_row.items()
                    if key.startswith("failed_") and isinstance(value, (int, float)) and value > 0
                ]
                if failures:
                    story.append(
                        paragraph(
                            model_row["model"]
                            + " | Failed support checks (may overlap): "
                            + "; ".join(failures)
                        )
                    )
        story[section_start:] = [KeepTogether(story[section_start:])]
    SimpleDocTemplate(
        str(output / "Drill_Design_Comparison.pdf"),
        pagesize=landscape(A4),
        leftMargin=40,
        rightMargin=40,
        topMargin=35,
        bottomMargin=35,
    ).build(story)
