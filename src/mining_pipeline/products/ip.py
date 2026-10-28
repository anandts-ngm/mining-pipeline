"""Inspectable IP delivery using the shared PDF and QGIS renderers."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import numpy as np

from mining_pipeline.products import (
    color_ramps,
    magnetic_scene,
    magnetics,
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
    record = metadata.get("depth_of_investigation", {})
    bases = record.get("basis") if isinstance(record.get("basis"), dict) else {}
    for quantity in ("dc", "ip"):
        result = record.get(quantity, {})
        state = "available" if result.get("usable") else "unavailable"
        runs = result.get("runs", {})
        details = "; ".join(
            f"{name} reference: {fit['status']}, objective nRMS {fit['objective_normalised_rms']:.3f}"
            for name, fit in runs.items()
        )
        judged = {
            "reference_pair": " Judged against the reference-model DOI.",
            "sensitivity": " Judged against the sensitivity DOI.",
        }.get(str(bases.get(quantity)), "")
        paragraphs.append(
            f"{quantity.upper()} reference-model DOI {state}. "
            + (details + ". " if details else "")
            + result.get("reason", "")
            + judged
        )
    return paragraphs


def _class_fact(line_id, record):
    """The class-section rule of one line and how many of its cells fell in each class."""

    from mining_pipeline.core.ip.section_products import IP_CLASSES

    split = record.get("resistivity_split_ohm_m")
    counts = record.get("cells", {})
    return (
        f"{line_id}: class section - chargeable from {record['chargeable_threshold_mv_v']:.1f} "
        f"mV/V, weakly chargeable from {record['weakly_chargeable_threshold_mv_v']:.1f} mV/V, "
        + (
            f"conductive below {split:.0f} ohm m ({record.get('resistivity_split_basis', '')}); "
            if split is not None
            else "no resistivity split (no cell inside the resistivity DOI); "
        )
        + "cells: "
        + ", ".join(f"{label} {counts.get(key, 0)}" for key, label in IP_CLASSES)
        + "."
    )


def _repeat_fact(record):
    resistance = record["resistance_relative_difference"]
    chargeability = record["chargeability_difference_mv_v"]
    if not record["pairs"]:
        return (
            f"{record['line_id']}: repeat acquisition {record['repeat_file']} holds no "
            "independent re-measurement of the line."
        )
    return (
        f"{record['line_id']}: repeat acquisition {record['repeat_file']} re-measured "
        f"{record['quadripoles']} quadripoles ({record['pairs']} readings; "
        f"{record['copies_of_line_readings']} stored copies of the line's readings set aside). "
        f"Resistance differs by {resistance['median']:.1%} at the median "
        f"(P90 {resistance['p90']:.1%}, median signed {resistance['median_signed']:+.1%}); "
        f"chargeability by {chargeability['median']:.2f} mV/V (P90 {chargeability['p90']:.2f} "
        "mV/V). The repeat is compared with the line as an empirical error check and is not "
        "inverted."
    )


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
    return magnetic_scene.write_scene_html(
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

    from mining_pipeline.core.ip.iris_binary import CHARGEABILITY_LIMITS_MV_V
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
        "The per-reading QC files retain all observations and exclusion reasons. Readings the "
        "receiver flagged as overloaded, readings at either limit of its "
        f"{CHARGEABILITY_LIMITS_MV_V[0]} to {CHARGEABILITY_LIMITS_MV_V[1]} mV/V chargeability "
        "range (which arrive without the flag) and readings at or below the minimum primary "
        "voltage are excluded. Decay-shape warnings increase IP uncertainty; negative "
        "measurements alone are retained. Unknown receiver q units are not treated as mV/V "
        "errors.",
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
        facts.append(
            f"{item.line_id}: model terrain basis: {item.metadata.get('terrain_source') or 'unrecorded'}. "
            "Model depths use this terrain assumption; it does not establish surveyed collar elevations."
        )
        facts.extend(item.metadata.get("interpretation_limits", []))
        if item.metadata.get("class_section"):
            facts.append(_class_fact(item.line_id, item.metadata["class_section"]))
        scenario_facts, scenario_rows = _ensemble_summary(item.metadata, item.line_id)
        facts.extend(scenario_facts)
        ensemble_rows.extend(scenario_rows)
    derived = next(
        (
            item.metadata["derived_quantities"]
            for item in (sections.lines if sections else ())
            if item.metadata.get("derived_quantities")
        ),
        None,
    )
    if derived:
        normalized, metal = derived["normalized_chargeability"], derived["metal_factor"]
        facts.append(
            f"Normalized chargeability ({normalized['unit']}): {normalized['definition']} "
            f"{normalized['reference']} Metal factor: {metal['definition']} {metal['conventions']}"
        )
    facts.extend(_repeat_fact(record) for record in getattr(support, "repeats", ()))
    facts += [
        "nRMS uses exactly the solver's per-reading uncertainties. For Huber loss, fit status uses the robust objective; ordinary nRMS is still reported. A numerical fit is not geological validation.",
        "Separate DC and IP DOI indices describe reference-model dependence where a usable reference pair was run, and data-weighted sensitivity otherwise (Christiansen & Auken 2012). IP DOI is conditional on conductivity; its reference pair is unavailable when conductivity or reference fits are inadequate. Neither index proves resolution, depth accuracy, or continuity between lines.",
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
    if metadata:
        dc, ip = metadata["dc"], metadata["ip"]
        facts3d = [
            f"Jointly inverted lines: {', '.join(str(x['line_id']) for x in metadata['lines'])}; {metadata['readings']} DC observations; {metadata['mesh']['active_cells']:,} active octree cells.",
            f"Core cell: {metadata['mesh']['core_cell_m']:g} m; depth core: {metadata['depth_core_m']:g} m; padding: {metadata['mesh']['padding_m']:g} m.",
            f"3D: model terrain basis: {metadata.get('terrain_source') or 'unrecorded'}. "
            "Model depths use this terrain assumption; it does not establish surveyed collar elevations.",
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
        facts.extend(facts3d)
    if ensemble_rows:
        scenarios = output / f"{prefix}_IP_Sensitivity_Scenarios.csv"
        pd.DataFrame(ensemble_rows).to_csv(scenarios, index=False)
        diagnostic_outputs.append(scenarios)
    if sections is not None and not sections.is_empty:
        from mining_pipeline.products import inversion_figures, pdf_map

        pages = inversion_figures.ip_inversion_pages(
            sections,
            f"{project_name} | EPSG:{epsg}",
            1,
            stations=support.stations if support is not None else None,
        )
        diagnostic_outputs.extend(
            pdf_map.write_figure_bundle(
                output / f"{prefix}_Scientific_Figures.json",
                pages,
                qualifications=facts,
            )
        )
    fact_path = output / f"{prefix}_IP_Interpretation_Facts.json"
    fact_path.write_text(
        json.dumps(
            {"title": "DC/IP evidence and interpretation", "epsg": epsg, "facts": facts},
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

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
        lo, hi = color_ramps.stretch_limits(values)
        label = path.stem.replace("_v01", "").replace("_", " ")
        quantity = (
            "doi_index"
            if "DOI" in label
            else "resistivity"
            if "Resistivity" in label
            else "chargeability"
        )
        if quantity == "doi_index":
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
                    float(lo),
                    float(max(hi, lo + 1e-6)),
                    quantity=quantity,
                    continuous_legend=True,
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
    return fact_path, project, *diagnostic_outputs
