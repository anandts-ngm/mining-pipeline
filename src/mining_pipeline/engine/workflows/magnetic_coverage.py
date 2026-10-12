"""Execute the magnetic coverage assessment and publish its shared local products."""

import json
from pathlib import Path

from mining_pipeline.core.magnetics.coverage import assess_campaign
from mining_pipeline.products.magnetic_coverage import write_delivery


def execute(campaign, source_root, output, *, min_area_m2=2500.0, min_width_m=20.0):
    audit, gaps, vertices, frames, metadata = assess_campaign(
        campaign, source_root, min_area_m2=min_area_m2, min_width_m=min_width_m
    )
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    audit.to_csv(output / "Source_Audit.csv", index=False)
    gaps.drop(columns="geometry").to_csv(
        output / "All_Gap_Coordinates.csv", index=False, float_format="%.6f"
    )
    gaps[gaps.field_gap].drop(columns="geometry").to_csv(
        output / "Field_Gap_Coordinates.csv", index=False, float_format="%.6f"
    )
    vertices.to_csv(output / "Gap_Boundary_Vertices.csv", index=False, float_format="%.6f")
    (output / "Coverage_Summary.json").write_text(
        json.dumps(metadata, indent=2, allow_nan=False), encoding="utf-8"
    )
    write_delivery(output, frames, metadata)
    return metadata
