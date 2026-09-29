"""Inspect existing trajectory and terrain references without rerunning an inversion."""

import json
from pathlib import Path

import numpy as np
import pandas as pd
import rasterio

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.drilling.depths import depth_profile
from mining_pipeline.core.terrain.terrain_sampling import RasterTerrain
from mining_pipeline.products.drill_depth import write_section
from mining_pipeline.products.scene_update import SceneDocument


def execute(
    scene_path: Path,
    dem: Path,
    output: Path,
    *,
    hole_id: str,
    kind="proposed",
    reported_depth_m=None,
    model_profile: Path | None = None,
    intersections: Path | None = None,
    photo_predictions: Path | None = None,
):
    text = scene_path.read_text(encoding="utf8")
    document = SceneDocument(text)
    scene = json.loads(text[document.start : document.end])
    holes = [h for h in scene.get("drillholes", []) if h["id"] == hole_id and h.get("kind") == kind]
    if len(holes) != 1:
        raise ValueError("depth inspection requires one unambiguous hole and trajectory kind")
    hole = holes[0]
    if reported_depth_m is not None and (
        not np.isfinite(reported_depth_m) or not 0 <= reported_depth_m <= hole["depth_m"]
    ):
        raise ValueError("reported depth is outside the selected trajectory")
    terrain = RasterTerrain(dem, epsg=scene["epsg"], fallback=float("nan"))
    md = sorted(
        set(np.linspace(0, hole["depth_m"], 401))
        | ({reported_depth_m} if reported_depth_m is not None else set())
    )
    frame = depth_profile(hole, md, terrain)
    inputs = {
        "scene": {"name": scene_path.name, "sha256": sha256_file(scene_path)},
        "dem": {"name": dem.name, "sha256": sha256_file(dem)},
    }
    alignment_error = None
    if model_profile:
        supplied = pd.read_csv(model_profile)
        expected = depth_profile(hole, supplied.downhole_m, terrain)
        alignment_error = float(
            np.max(
                np.abs(
                    supplied[["easting", "northing", "elevation_m"]].to_numpy()
                    - expected[["easting", "northing", "elevation_m"]].to_numpy()
                )
            )
        )
        if not np.isfinite(alignment_error) or alignment_error > 0.01:
            raise ValueError("saved model profile does not follow the selected trajectory")
        inputs["model_profile"] = {"name": model_profile.name, "sha256": sha256_file(model_profile)}
    responses = []
    if intersections:
        table = pd.read_csv(intersections)
        responses = (
            table[table.drill_hole_id.eq(hole_id)]
            .rename(columns={"model": "name"})
            .to_dict("records")
        )
        for row in responses:
            if not (0 <= row["from_m"] < row["to_m"] <= hole["depth_m"]):
                raise ValueError("model interval lies outside the selected trajectory")
        inputs["intersections"] = {"name": intersections.name, "sha256": sha256_file(intersections)}
    photos = []
    if photo_predictions:
        prediction = json.loads(photo_predictions.read_text())
        if prediction["hole_id"] != hole_id:
            raise ValueError("photo predictions belong to a different hole")
        photos = prediction["intervals"]
        if any(not 0 <= r["from_m"] < r["to_m"] <= hole["depth_m"] for r in photos):
            raise ValueError("photo intervals exceed the selected trajectory")
        inputs["photo_predictions"] = {
            "name": photo_predictions.name,
            "sha256": sha256_file(photo_predictions),
        }
    with rasterio.open(dem) as ds:
        raster = {
            "crs": ds.crs.to_string(),
            "pixel_size": list(ds.res),
            "dtype": ds.dtypes[0],
            "tags": ds.tags(),
        }
    report = {
        "hole_id": hole_id,
        "kind": kind,
        "inputs": inputs,
        "epsg": scene["epsg"],
        "terrain": raster,
        "collar_elevation_m": hole["z"],
        "collar_ground_difference_m": float(hole["z"] - frame.local_ground_elevation_m.iloc[0]),
        "trajectory_basis": hole.get("path_basis"),
        "elevation_basis": hole.get("elevation_basis"),
        "model_profile_coordinate_error_m": alignment_error,
        "reported_progress_basis": "User-reported downhole progress projected onto selected trajectory; actual collar and surveys are separate observations",
        "reported_depth": frame[frame.downhole_m.eq(reported_depth_m)].to_dict("records")
        if reported_depth_m is not None
        else [],
        "model_intervals": responses,
        "vertical_accuracy": "Grid spacing is not vertical accuracy; source vertical datum and surveyed collar need separate verification",
        "depth_definitions": {
            "measured_depth": "distance along trajectory",
            "vertical_drop": "collar elevation minus point elevation",
            "local_ground_cover": "DEM at point easting/northing minus point elevation",
        },
    }
    output.mkdir(parents=True, exist_ok=True)
    frame.to_csv(output / "Drill_Depth_Profile.csv", index=False)
    atomic_bytes(
        output / "Drill_Depth_Audit.json", json.dumps(report, indent=2, allow_nan=False).encode()
    )
    notes = [
        f"Terrain: {dem.name}; {raster['crs']}; raster spacing {raster['pixel_size'][0]:g} m. Collar elevation {hole['z']:g} m in the planning reference.",
        f"Trajectory: {hole.get('path_basis', 'recorded geometry')}. Elevation basis: {hole.get('elevation_basis', 'not recorded')}.",
        "The terrain is retained. Flattening only the ground would change the apparent cover; a ground-relative view must subtract the same local DEM from every object.",
        report["vertical_accuracy"],
    ]
    if report["reported_depth"]:
        current = report["reported_depth"][0]
        notes.append(
            f"At the reported {reported_depth_m:g} m along the selected path: {current['vertical_drop_from_collar_m']:.1f} m vertically below the collar and {current['depth_below_local_ground_m']:.1f} m below local DEM ground. This placement follows the planned direction until an actual collar and downhole surveys are supplied."
        )
    write_section(
        output,
        hole,
        frame,
        reported_depth_m=reported_depth_m,
        intersections=responses,
        photo_intervals=photos,
        notes=notes,
    )
    return report
