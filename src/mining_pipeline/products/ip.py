"""Inspectable IP delivery using the shared PDF and QGIS renderers."""

from __future__ import annotations

import json
import textwrap
from dataclasses import replace
from pathlib import Path

import numpy as np

from mining_pipeline.products import (
    magnetic_atlas,
    magnetic_atlas_qc,
    magnetics,
    pdf_map,
    qgis_project,
)


def _fit_fact(name, result):
    if result["status"] == "INPUT_ABSENT":
        return f"{name}: no usable observations; model unavailable."
    return (
        f"{name} nRMS {result['normalised_rms']:.3f}; "
        f"objective nRMS {result['objective_normalised_rms']:.3f}; "
        f"{result['status']}; {result['iterations']} iterations."
    )


def _doi_facts(metadata):
    paragraphs = []
    for quantity in ("dc", "ip"):
        result = metadata.get("depth_of_investigation", {}).get(quantity, {})
        state = "available" if result.get("usable") else "unavailable"
        runs = result.get("runs", {})
        details = "; ".join(
            f"{name} reference: {fit['status']}, objective nRMS {fit['objective_normalised_rms']:.3f}"
            for name, fit in runs.items()
        )
        paragraphs.append(
            f"{quantity.upper()} DOI {state}. "
            + (details + ". " if details else "")
            + result.get("reason", "")
        )
    return paragraphs


def _ensemble_summary(metadata, scope):
    ensemble = metadata.get("sensitivity_ensemble")
    if not ensemble:
        return [], []
    facts = [
        f"{scope}: sensitivity scenarios {ensemble['accepted_members']}/{ensemble['total_members']} accepted. "
        + (
            "Cell-wise minimum, median and maximum resistivity and chargeability are stored in the model. "
            if ensemble["complete"]
            else "A complete fit-qualified model range is unavailable. "
        )
        + "The scenarios vary measurement-error and regularization-length scales, recovering DC before IP each time. These are sensitivity ranges, not posterior uncertainty or probabilities."
    ]
    rows = []
    for member in ensemble["members"]:
        row = {
            "scope": scope,
            "error_scale_factor": member["error_scale_factor"],
            "regularization_length_factor": member["regularization_length_factor"],
            "accepted": member["accepted"],
            "elapsed_seconds": member["elapsed_seconds"],
        }
        for kind in ("dc", "ip"):
            fit = member[f"{kind}_fit"]
            row[f"{kind}_status"] = fit["status"]
            row[f"{kind}_normalised_rms"] = fit.get("normalised_rms")
            row[f"{kind}_objective_normalised_rms"] = fit.get("objective_normalised_rms")
        rows.append(row)
    return facts, rows


def _summary_pages(title, paragraphs, page_number):
    def header(number):
        return [pdf_map.pdf_text(45, 552, title, 18), pdf_map.pdf_text(765, 552, str(number), 9)]

    pages = []
    content = header(page_number)
    y = 517.0
    for paragraph in paragraphs:
        lines = textwrap.wrap(paragraph, 122)
        if y < 517 and 517 - 13 * len(lines) >= 48 and y - 13 * len(lines) < 48:
            pages.append(pdf_map.PdfPage("\n".join(content), {}))
            content = header(page_number + len(pages))
            y = 517
        for line in lines:
            if y < 48:
                pages.append(pdf_map.PdfPage("\n".join(content), {}))
                content = header(page_number + len(pages))
                y = 517
            content.append(pdf_map.pdf_text(45, y, line, 9))
            y -= 13
        y -= 7
    pages.append(pdf_map.PdfPage("\n".join(content), {}))
    return pages


def _volume_pages(output, support, project_name, epsg, first_page):
    import rasterio

    scope = output / "inversion" / "IP_3D"
    pages = []
    for quantity, units in (
        ("Chargeability", "mV/V"),
        ("Resistivity", "ohm m"),
        ("Chargeability_Sparse", "mV/V"),
    ):
        paths = sorted(scope.glob(f"IP_3D_{quantity}_Depth_*m_v01.tif"))
        if not paths:
            continue
        selected = sorted(
            {
                min(
                    paths, key=lambda p: abs(int(p.stem.split("_Depth_")[1].split("m_")[0]) - depth)
                )
                for depth in (50, 150)
            }
        )
        rasters = []
        for path in selected:
            with rasterio.open(path) as ds:
                rasters.append((path, ds.read(1, masked=True).filled(np.nan), tuple(ds.bounds)))
        values = np.concatenate([array[np.isfinite(array)] for _, array, _ in rasters])
        if not len(values):
            continue
        lo, hi = np.percentile(values, [2, 98])
        hi = max(hi, lo + 1e-6)
        for path, array, extent in rasters:
            frame = pdf_map.map_frame(extent)
            image = magnetic_atlas._render_image(array, magnetic_atlas.SEQUENTIAL, lo, hi)
            content = frame.open_commands()
            content.extend(frame.image_commands("Im1", *extent))
            content.extend(frame.graticule_commands())
            content.extend(("0 0 0 RG", "1.2 w"))
            for row in support.lines.to_dict("records"):
                content.extend(frame.geometry_commands(row["geometry"]))
                point = row["geometry"].interpolate(0.5, normalized=True)
                x, y = frame.transform(point.x, point.y)
                content.append(pdf_map.pdf_text(x + 4, y + 4, str(row["line_id"]), 9))
            content.extend(frame.close_commands())
            depth = int(path.stem.split("_Depth_")[1].split("m_")[0])
            content.extend(
                (
                    pdf_map.pdf_text(
                        48, 560, f"3-D {quantity.replace('_', ' ')} at {depth} m below ground", 15
                    ),
                    pdf_map.pdf_text(48, 544, f"{project_name} | EPSG:{epsg}", 8),
                    *magnetic_atlas._colour_bar(
                        670, 335, 125, magnetic_atlas.SEQUENTIAL, lo, hi, units
                    ),
                    pdf_map.pdf_text(670, 305, "Black lines: measured survey", 8),
                    pdf_map.pdf_text(670, 283, "Colours: recovered model", 8),
                    pdf_map.pdf_text(670, 261, "Same scale across these depths", 8),
                    pdf_map.pdf_text(670, 239, "Stretch: pooled P2 to P98", 8),
                    pdf_map.pdf_text(
                        48,
                        30,
                        "Model values between lines are interpolated; apparent continuity is not proof of resolution.",
                        8,
                    ),
                    pdf_map.pdf_text(760, 30, f"Page {first_page + len(pages)}", 8),
                )
            )
            pages.append(pdf_map.PdfPage("\n".join(content), {"Im1": image}))
    return pages


def _scene(output, prefix, project_name, epsg, support, sections, metadata):
    import pyvista as pv
    from scipy.interpolate import NearestNDInterpolator

    from mining_pipeline.core.ip.survey import scene_overlays
    from mining_pipeline.core.magnetics import bodies

    scope = output / "inversion" / "IP_3D"
    grid = pv.read(scope / "IP_3D_Chargeability_Model_v01.vtu")
    points = np.asarray(grid.cell_centers().points)
    heights = points[:, 2] + np.asarray(grid.cell_data["depth_below_surface_m"])
    valid = np.isfinite(heights)
    terrain = NearestNDInterpolator(points[valid, :2], heights[valid])
    elevation = float(np.median(heights[valid]))
    dem = Path(metadata.get("terrain_source") or "")
    terrain_name = "terrain sampled from the inversion mesh"
    if dem.is_file():
        terrain = bodies.terrain_sampler(dem, epsg=epsg, fallback_elevation=elevation)
        terrain_name = "the inversion DEM"
    xmin, ymin, xmax, ymax = (float(v) for v in support.lines.total_bounds)
    doi_status = (
        "unknown"
        if metadata["body_doi_support"] == "unknown"
        else "fraction within conditional IP DOI reported per body"
    )
    return bodies.write_scene_html(
        output,
        prefix,
        project_name=project_name,
        run_id=output.name,
        epsg=epsg,
        bodies=[
            body
            for body in bodies.load_bodies(scope.parent)
            if body.get("quantity") == "chargeability"
        ],
        surface_rgb=None,
        surface_extent=(xmin, ymin, xmax, ymax),
        surface_elevation_m=elevation,
        boundary=None,
        status=f"DC: {metadata['dc']['status']}; IP: {metadata['ip']['status']}; smooth-model bodies; DOI support: {doi_status}",
        surface_name="IP survey terrain",
        overlays=scene_overlays(
            support,
            (line.line_id for line in sections.lines) if sections else (),
            (line["line_id"] for line in metadata["lines"]),
        ),
        terrain_of=terrain,
        terrain_name=terrain_name,
        filename=f"{prefix}_IP_3D_Scene.html",
        method="ip",
        blocks=(
            {
                "scope": "IP_3D",
                "id": "IP3D",
                "title": "Joint DC/IP inversion",
                "facts": metadata["cross_line_statement"],
                "note": "Smooth chargeability bodies. Sparse comparison is stored separately. DOI is not a resolution estimate.",
            },
        ),
    )


def _essential_depth_slices(paths, preferred_depth_m=100.0):
    import math
    import re

    if not math.isfinite(preferred_depth_m) or preferred_depth_m < 0:
        raise ValueError("map depth must be finite and non-negative")
    choices = {}
    for path in paths:
        match = re.fullmatch(r"(.+)_Depth_(\d+)m_v01", path.stem)
        if match:
            kind, depth = match[1], int(match[2])
            choices.setdefault(kind, []).append((abs(depth - preferred_depth_m), depth, path))
    return {min(options)[2] for options in choices.values()}


def write_delivery(
    output,
    *,
    prefix,
    project_name,
    epsg,
    support,
    sections=None,
    volume=None,
    output_profile="essentials",
    map_depth_m=100,
):
    """Render one current volume while its collection is protected from replacement."""
    from mining_pipeline.core.ip.storage import read_collection

    with read_collection(Path(output), prefix, "3D"):
        return _write_delivery(
            output,
            prefix=prefix,
            project_name=project_name,
            epsg=epsg,
            support=support,
            sections=sections,
            volume=volume,
            output_profile=output_profile,
            map_depth_m=map_depth_m,
        )


def _write_delivery(
    output,
    *,
    prefix,
    project_name,
    epsg,
    support,
    sections=None,
    volume=None,
    output_profile="essentials",
    map_depth_m=100.0,
):
    """Render saved numerical results; never rerun an inversion to refresh a report."""
    import pandas as pd
    import rasterio

    from mining_pipeline.core.ip.reciprocity import reciprocal_diagnostics
    from mining_pipeline.core.ip.storage import MANIFEST, collection_scope, verify_collection
    from mining_pipeline.core.ip.workflow import load_ip_inversion
    from mining_pipeline.core.output_profile import OutputProfile

    profile = OutputProfile(output_profile)
    _essential_depth_slices((), map_depth_m)
    output = Path(output)
    if sections is None:
        sections = load_ip_inversion(output, prefix)
    volume_scope = collection_scope(output, prefix, "3D")
    volume_base = volume_scope if (volume_scope / MANIFEST).is_file() else output
    if (volume_scope / MANIFEST).is_file():
        verify_collection(volume_scope)
    volume_metadata = volume_scope / "IP_3D_Inversion_Metadata_v01.json"
    metadata = (
        json.loads(volume_metadata.read_text(encoding="utf-8"))
        if volume_metadata.is_file()
        else None
    )
    qc_paths = list(volume_base.glob(f"{prefix}_Phase11_IP_Inversion_3D_QC_v01.parquet"))
    if not qc_paths:
        qc_paths = (
            [path for path in sections.outputs if path.name.endswith("_QC_v01.parquet")]
            if sections
            else []
        )
    diagnostic_outputs = []
    fit_tables = {}
    if sections is not None:
        fit_tables["2_5D"] = pd.concat(
            [line.readings for line in sections.lines], ignore_index=True
        )
    volume_data = volume_base / f"{prefix}_Phase11_IP_Inversion_3D_Data_v01.parquet"
    if volume_data.is_file():
        fit_tables["3D"] = pd.read_parquet(volume_data)
    for method, table in fit_tables.items():
        fit_path = output / f"{prefix}_IP_{method}_Fit.csv"
        table.to_csv(fit_path, index=False)
        diagnostic_outputs.append(fit_path)
    reciprocity = None
    large_ip_count = 0
    remote_count = 0
    if qc_paths:
        frames = []
        for path in qc_paths:
            part = pd.read_parquet(path)
            if "line_id" not in part:
                meta_path = path.with_name(
                    path.name.replace("_QC_v01.parquet", "_Metadata_v01.json")
                )
                part["line_id"] = json.loads(meta_path.read_text(encoding="utf-8"))["line_id"]
            frames.append(part)
        readings, reciprocity = reciprocal_diagnostics(pd.concat(frames, ignore_index=True))
        large_ip_count = int((readings["m_mv_v"].abs() > 100).sum())
        remote_count = int((readings["remote_b"] | readings["remote_n"]).sum())
        readings["large_apparent_ip_linearization_warning"] = readings["m_mv_v"].abs() > 100
        observations = output / f"{prefix}_IP_Observations_QC.csv"
        readings.to_csv(observations, index=False)
        diagnostics = output / f"{prefix}_IP_Reciprocity.json"
        diagnostics.write_text(json.dumps(reciprocity, indent=2) + "\n", encoding="utf-8")
        diagnostic_outputs.extend((observations, diagnostics))
    lines = support.lines["line_id"].astype(str).tolist()
    facts = [
        f"{project_name} | EPSG:{epsg} | Acquired lines: {', '.join(lines)}",
        "Elevation datum: "
        + ", ".join(
            sorted(set(support.stations["vertical_datum"].astype(str)))
            if "vertical_datum" in support.stations
            else ["unknown"]
        )
        + ". Vertical coordinates are displayed in metres; no vertical-datum transformation was applied.",
        "Method: DC voltage/current data recover bounded log-conductivity. Linearized IP then recovers intrinsic chargeability with that conductivity fixed. Chargeability is inverted as a fraction and displayed in mV/V.",
        "The per-reading QC files retain all observations and exclusion reasons. Decay-shape warnings increase IP uncertainty; negative measurements alone are retained. Unknown receiver q units are not treated as mV/V errors.",
        "The inversion fits integrated apparent chargeability. Decay windows support QC; full waveform/spectral IP inversion and electromagnetic-coupling separation are not implemented.",
    ]
    ensemble_rows = []
    for item in sections.lines if sections else ():
        dc, ip = item.metadata["dc"], item.metadata["ip"]
        facts.append(
            f"{item.line_id}: {len(item.readings)} DC readings. {_fit_fact('DC', dc)} "
            f"{_fit_fact('IP', ip)} Loss: {dc.get('data_loss', 'l2')}."
        )
        facts.append(" ".join(_doi_facts(item.metadata)))
        scenario_facts, scenario_rows = _ensemble_summary(item.metadata, item.line_id)
        facts.extend(scenario_facts)
        ensemble_rows.extend(scenario_rows)
    facts += [
        "nRMS uses exactly the solver's per-reading uncertainties. For Huber loss, fit status uses the robust objective; ordinary nRMS is still reported. A numerical fit is not geological validation.",
        "Separate DC and IP DOI indices describe reference-model dependence. IP DOI is conditional on conductivity; it is unavailable when conductivity or reference fits are inadequate. Neither index proves resolution, depth accuracy, or continuity between lines.",
        "Reference: Li & Oldenburg (2000), 3-D inversion of induced polarization data, Geophysics 65, 1931-1945; doi:10.1190/1.1444877. This implements the two-stage DC-to-IP approach through SimPEG. RES2DINV / RES3DINV remain comparison references; numerical equivalence has not been established.",
    ]
    if reciprocity:
        median = reciprocity["median_relative_error"]
        facts.append(
            f"Reciprocity: {reciprocity['paired_observations']} of {reciprocity['observations']} observations have a measured reciprocal; "
            + (
                f"median symmetric error {median:.1%}."
                if median is not None
                else "reciprocal error cannot be estimated."
            )
            + " This diagnostic does not change data weights. Observations and QC are exported to CSV for independent review."
        )
    if large_ip_count:
        facts.append(
            f"{large_ip_count} apparent chargeability observations exceed 100 mV/V in magnitude. They are retained and flagged: inspect acquisition quality and uncertainty, and check nonlinear IP effects if strong polarization is confirmed."
        )
    if remote_count:
        facts.append(
            f"{remote_count} observations encode remote electrodes, which are modelled at infinity. "
            "Finite remote-electrode positions are not represented in these records; surveyed positions are needed to model finite-remote effects."
        )
    for method, table in fit_tables.items():
        residual = table["dc_normalised_residual"].abs()
        if not len(residual) or residual.max() <= 5:
            continue
        row = table.iloc[[int(np.nanargmax(residual.to_numpy()))]].to_dict("records")[0]
        facts.append(
            f"Largest {method.replace('_', '.')} DC residual: line {row['line_id']}, reading {int(row['reading'])}, "
            f"{abs(row['dc_normalised_residual']):.1f} uncertainty units; measured V/I {row['r_ohm']:.6g} ohm, predicted {row['r_predicted_ohm']:.6g} ohm. "
            "The observation is retained. Inspect its acquisition QC before interpreting a model feature at this location. Predictions, uncertainties and residuals are exported to the fit CSV."
        )
    pages = _summary_pages("DC / IP inversion and quality report", facts, 1)
    if metadata:
        dc, ip = metadata["dc"], metadata["ip"]
        facts3d = [
            f"Jointly inverted lines: {', '.join(str(x['line_id']) for x in metadata['lines'])}; {metadata['readings']} DC observations; {metadata['mesh']['active_cells']:,} active octree cells.",
            f"Core cell: {metadata['mesh']['core_cell_m']:g} m; depth core: {metadata['depth_core_m']:g} m; padding: {metadata['mesh']['padding_m']:g} m.",
            _fit_fact("DC", dc),
            _fit_fact("IP", ip),
            metadata["cross_line_statement"],
            "Bodies and depth slices represent the recovered model. Bodies include cells beyond the DOI threshold: each body's fraction within conditional smooth-model IP DOI is reported when usable, otherwise marked unknown. DOI does not trim the surfaces. The volume and data tables retain full values for independent inspection.",
        ]
        facts3d.extend(_doi_facts(metadata))
        scenario_facts, scenario_rows = _ensemble_summary(metadata, "3D")
        facts3d.extend(scenario_facts)
        ensemble_rows.extend(scenario_rows)
        sparse = metadata.get("ip_sparse")
        if sparse:
            facts3d.append(
                f"Separate sparse IRLS model: nRMS {sparse['normalised_rms']:.3f}; objective nRMS {sparse['objective_normalised_rms']:.3f}; {sparse['status']}. Its predictions and residuals are stored separately. Sparse-model DOI is not estimated."
            )
        facts3d += metadata.get("interpretation_limits", [])
        pages.extend(_summary_pages("Joint 3-D inversion", facts3d, len(pages) + 1))
    pages.extend(
        magnetic_atlas_qc.ip_inversion_pages(
            sections, project_name, len(pages) + 1, stations=support.stations
        )
    )
    if metadata:
        pages.extend(_volume_pages(output, support, project_name, epsg, len(pages) + 1))
    if ensemble_rows:
        scenarios = output / f"{prefix}_IP_Sensitivity_Scenarios.csv"
        pd.DataFrame(ensemble_rows).to_csv(scenarios, index=False)
        diagnostic_outputs.append(scenarios)
    report = output / f"{prefix}_IP_Report.pdf"
    pdf_map.write_pdf_document(report, pages, page_width=842, page_height=595)

    project = output / f"{prefix}_IP_Interpretation.qgz"
    layers = [
        *magnetics._ip_qgis_layers(project, output, prefix, output_profile=profile),
        *magnetics._ip_inversion_qgis_layers(project, output, prefix),
        *magnetics._ip_3d_qgis_layers(project, output, prefix),
    ]
    for package in sorted(volume_scope.rglob("*Bodies*.gpkg")):
        entries, _ = qgis_project.layers_from_geopackages(
            project, ((package, "IP bodies - interpreted model"),)
        )
        for layer in entries:
            if "Polygon" in layer.geometry:
                layers.extend(
                    replace(body_layer, visible=False)
                    for body_layer in magnetics._body_qgis_layers(
                        layer, package, output_profile=profile
                    )
                )
            else:
                layers.append(replace(layer, visible=False, read_only=True))
    slice_paths = sorted(volume_scope.rglob("*.tif"))
    selected_slices = _essential_depth_slices(slice_paths, map_depth_m)
    for path in slice_paths:
        if profile == OutputProfile.ESSENTIALS and path not in selected_slices:
            continue
        with rasterio.open(path) as ds:
            values = ds.read(1, masked=True).compressed()
        if not len(values):
            continue
        lo, hi = np.percentile(values, [2, 98])
        label = path.stem.replace("_v01", "").replace("_", " ")
        if "DOI" in label:
            lo, hi = 0, 1
        layers.append(
            qgis_project.QgzLayer(
                name=label,
                source=path.relative_to(output).as_posix(),
                geometry="Raster",
                provider="gdal",
                group="IP depth slices",
                visible=(
                    path.name == "IP_3D_Chargeability_Depth_050m_v01.tif"
                    if profile == OutputProfile.TECHNICAL
                    else path.name.startswith("IP_3D_Chargeability_Depth_")
                ),
                raster_style=qgis_project.pseudocolor_style(
                    float(lo), float(max(hi, lo + 1e-6)), ramp="spectral", continuous_legend=True
                ),
            )
        )
    if profile == OutputProfile.ESSENTIALS:
        from mining_pipeline.core.ip.inversion_2d import CELL_LAYER
        from mining_pipeline.core.ip.inversion_3d import CELL_LAYER as VOLUME_CELL_LAYER

        layers = [
            layer
            for layer in layers
            if layer.source.rpartition("layername=")[2] not in {CELL_LAYER, VOLUME_CELL_LAYER}
        ]
    # Cell tables are inspection layers; displaying every depth as a surface map obscures slices.
    layers = [
        replace(layer, visible=False) if "model cell" in layer.name else layer for layer in layers
    ]
    bounds = support.lines.total_bounds
    extent = qgis_project.QgzExtent(
        float(bounds[0] - 100),
        float(bounds[1] - 100),
        float(bounds[2] + 100),
        float(bounds[3] + 100),
    )
    qgis_project.write_layered_qgz(
        project, epsg=epsg, title=f"{project_name} DC / IP", layers=layers, initial_extent=extent
    )
    if metadata:
        diagnostic_outputs.append(
            _scene(output, prefix, project_name, epsg, support, sections, metadata)
        )
    return report, project, *diagnostic_outputs
