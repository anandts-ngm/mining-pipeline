"""Portable pXRF tables, styled QGIS layers and QA report."""

from pathlib import Path

import geopandas as gpd
import pandas as pd

from mining_pipeline.core.datasets.fingerprints import sha256_file as sha256_of
from mining_pipeline.core.geochemistry.pxrf_campaign.workflow import CampaignData
from mining_pipeline.core.spatial import vector_io
from mining_pipeline.products import qgis_project
from mining_pipeline.strict_json import dump_json


def sample_points(data: CampaignData):
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        data.samples.copy(),
        geometry=gpd.points_from_xy(data.samples.easting, data.samples.northing),
        crs=data.spec.epsg,
    )


def scene_overlays(data: CampaignData) -> list[dict]:
    from mining_pipeline.core.magnetics.bodies import _json_safe
    from mining_pipeline.products.target_scene import _marker_rings

    points = sample_points(data)
    fields = [
        "sample_id",
        "area",
        "readings",
        *[f"{e}_ppm" for e in data.spec.elements],
        "anomalous_elements",
        "instrument",
        *[f"{e}_raw" for e in data.spec.elements],
        "geometry",
    ]
    points = points[[field for field in fields if field in points.columns]]
    for element in data.spec.elements:
        if f"{element}_ppm" in points:
            points[f"{element}_ppm"] = pd.to_numeric(points[f"{element}_ppm"])
    overlays = []
    for pop in data.spec.populations:
        frame = points[data.samples.population == pop.id]
        for kind, subset, colour in (
            ("samples", frame, [0.95, 0.75, 0.1]),
            ("anomalies", frame[frame.anomalous_elements != ""], [1.0, 0.35, 0.05]),
        ):
            key = f"pxrf_{pop.id}_{kind}"
            overlays.append(
                {
                    "id": key,
                    "source_family": "pxrf_campaign",
                    "name": f"pXRF {pop.name} | {kind} ({len(subset)})",
                    "title": f"{pop.name}: {kind}; element concentrations in ppm",
                    "visible_default": kind == "samples",
                    "classes": [
                        {"key": key, "label": pop.name, "colour": colour, "count": len(subset)}
                    ],
                    "rings": _marker_rings(
                        subset, key=key, label_column=None, title_column="sample_id"
                    ),
                }
            )
    return _json_safe(overlays)


def geochemistry_specs(data: CampaignData, output: Path) -> list[dict]:
    return [
        {
            "name": f"{pop.name} pXRF",
            "path": str((output / f"pXRF_Samples_{pop.id}.csv").resolve()),
            "epsg": data.spec.epsg,
            "sample_id": "sample_id",
            "easting": "easting",
            "northing": "northing",
            "elements": {
                e: {"pxrf": f"{e}_ppm", "pxrf_raw": f"{e}_raw", "unit": "ppm", "pxrf_unit": "ppm"}
                for e in data.spec.elements
            },
        }
        for pop in data.spec.populations
    ]


def write_delivery(data: CampaignData, output: Path) -> dict:
    from mining_pipeline.products.pxrf_report import write_report

    output = output.resolve()
    if output.exists() and any(output.iterdir()):
        raise ValueError(f"pXRF output must be empty: {output}")
    output.mkdir(parents=True, exist_ok=True)
    tables = {
        name: getattr(data, name)
        for name in (
            "samples",
            "readings",
            "results",
            "thresholds",
            "controls",
            "crm",
            "blanks",
            "duplicates",
            "insertion",
        )
    }
    tables["qa_readings"] = pd.concat([p.qa.readings for p in data.populations], ignore_index=True)
    tables["qa_results"] = pd.concat(
        [p.qa.results.assign(population=p.spec.id) for p in data.populations], ignore_index=True
    )
    with pd.ExcelWriter(output / "pXRF_Field_Screening_Register.xlsx") as book:
        for name, frame in tables.items():
            frame.to_csv(output / f"pXRF_{name}.csv", index=False)
            # XLSX has a hard row limit; the CSV always retains the complete tidy table.
            if len(frame) < 1_048_576:
                frame.to_excel(book, sheet_name=name, index=False)
    points = sample_points(data)
    layers = []
    gpkg = output / "pXRF_Field_Screening.gpkg"
    layer_counts = {}
    for pop in data.spec.populations:
        frame = points[points.population == pop.id]
        raw = data.readings[
            (data.readings.population == pop.id) & (data.readings.coordinate_source != "none")
        ].copy()
        values = (
            data.results[data.results.population == pop.id]
            .pivot(index="reading_key", columns="element", values="concentration_ppm")
            .add_suffix("_ppm")
        )
        raw = raw.merge(values, on="reading_key", how="left")
        results = data.results[data.results.population == pop.id].copy()
        results["qualifier"] = [
            (
                "<LOD"
                if row.censored
                else None
                if pd.isna(row.concentration_ppm)
                else f"{row.concentration_ppm:.8g}"
            )
            for row in results.itertuples()
        ]
        qualifiers = results.pivot(
            index="reading_key", columns="element", values="qualifier"
        ).add_suffix("_raw")
        raw = raw.merge(qualifiers, on="reading_key", how="left")
        reading_points = gpd.GeoDataFrame(
            raw, geometry=gpd.points_from_xy(raw.easting, raw.northing), crs=data.spec.epsg
        )  # ty: ignore[no-matching-overload]
        data.samples[data.samples.population == pop.id].to_csv(
            output / f"pXRF_Samples_{pop.id}.csv", index=False
        )
        for kind, subset, colour in (
            ("reading", reading_points, "150,120,30,255"),
            ("sample", frame, "235,185,25,255"),
            ("anomaly", frame[frame.anomalous_elements != ""], "245,90,20,255"),
        ):
            if subset.empty:
                continue
            name = f"{pop.id}_{kind}"
            symbol = qgis_project.point_symbol(colour, 2.4 if kind == "sample" else 3.2)
            qml = qgis_project.single_symbol_qml(symbol, geometry_type=0)
            if kind == "sample":
                value_column = next(
                    (f"{e}_ppm" for e in data.spec.elements if subset[f"{e}_ppm"].notna().any()),
                    None,
                )
                if value_column:
                    qml = vector_io.value_style(
                        subset,
                        value_column,
                        minimum=float(subset[value_column].min()),
                        maximum=float(subset[value_column].max()),
                    )
            vector_io.write_layer(subset, gpkg, layer=name, style=qml)
            loaded = gpd.read_file(gpkg, layer=name)
            if len(loaded) != len(subset) or loaded.crs.to_epsg() != data.spec.epsg:
                raise ValueError(f"pXRF layer verification failed: {name}")
            layer_counts[name] = len(subset)
            layers.insert(
                0,
                qgis_project.QgzLayer(
                    name=f"{pop.name} pXRF {kind}",
                    source=f"./{gpkg.name}|layername={name}",
                    geometry="Point",
                    visible=kind != "reading",
                    group="pXRF field screening",
                    renderer_qml=qml,
                ),
            )
    if layers:
        x0, y0, x1, y1 = points.total_bounds
        padding = max(x1 - x0, y1 - y0, 100) * 0.05
        qgis_project.write_layered_qgz(
            output / "pXRF_Field_Screening.qgz",
            epsg=data.spec.epsg,
            title=data.spec.name,
            layers=layers,
            initial_extent=qgis_project.QgzExtent(
                x0 - padding, y0 - padding, x1 + padding, y1 + padding
            ),
        )
    write_report(data, output / "pXRF_Report.pdf", points=points)
    (output / "pXRF_Provenance.json").write_text(dump_json(data.provenance), encoding="utf8")
    spec = data.spec.model_dump(mode="json")
    spec["input_root"] = "."
    (output / "pXRF_Campaign.json").write_text(dump_json(spec), encoding="utf8")
    chemistry = geochemistry_specs(data, output)
    for item in chemistry:
        item["path"] = "./" + Path(item["path"]).name
    (output / "pXRF_Geochemistry_Specs.json").write_text(dump_json(chemistry), encoding="utf8")
    manifest = {
        "layers": layer_counts,
        "files": [
            {
                "path": p.relative_to(output).as_posix(),
                "bytes": p.stat().st_size,
                "sha256": sha256_of(p),
            }
            for p in sorted(output.iterdir())
            if p.is_file()
        ],
    }
    (output / "pXRF_Manifest.json").write_text(dump_json(manifest), encoding="utf8")
    return {
        "output": str(output),
        "samples": len(data.samples),
        "layers": layer_counts,
        "populations": data.provenance["populations"],
        "files": len(manifest["files"]) + 1,
    }
