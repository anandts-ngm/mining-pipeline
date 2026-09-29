"""Explicit row bounds; photographed length is never silently converted to depth."""

import math
from pathlib import Path
from typing import Literal

import pandas as pd
from PIL import Image, ImageOps
from pydantic import BaseModel, ConfigDict, Field, model_validator


class CoreRow(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    annotation_id: str = Field(min_length=1)
    photo_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    box_id: str = ""
    row_id: str = ""
    rectangle: tuple[float, float, float, float]
    direction: Literal[
        "unknown", "top_to_bottom", "bottom_to_top", "left_to_right", "right_to_left"
    ] = "unknown"
    from_m: float | None = Field(default=None, ge=0)
    to_m: float | None = Field(default=None, gt=0)
    depth_record: str = ""
    notes: str = ""
    lithology: str = ""
    weathering: str = ""
    alteration: str = ""
    veins: str = ""
    visible_minerals: str = ""
    fractures: str = ""
    logged_by: str = ""
    observation_basis: Literal["operator_entry", "visual_draft"] = "operator_entry"

    @model_validator(mode="after")
    def validate_bounds(self):
        x0, y0, x1, y1 = self.rectangle
        if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
            raise ValueError("rectangle must be ordered normalized image coordinates within [0, 1]")
        if (self.from_m is None) != (self.to_m is None):
            raise ValueError("supply both depth bounds or neither")
        if self.from_m is not None and self.to_m is not None:
            if self.to_m <= self.from_m or not self.depth_record.strip():
                raise ValueError("depth bounds must increase and cite a drilling/depth record")
            if self.direction == "unknown":
                raise ValueError("depth-referenced rows require an explicit reading direction")
        return self


def validate_annotations(value: dict, photo_ids: set[str]) -> list[CoreRow]:
    if value.get("version") != 1 or set(value) != {"version", "rows"}:
        raise ValueError("unsupported core-row annotation contract")
    rows = [CoreRow.model_validate(item) for item in value["rows"]]
    seen = set()
    for row in rows:
        if row.photo_id not in photo_ids:
            raise ValueError(f"annotation references an unavailable photo: {row.photo_id}")
        if row.annotation_id in seen:
            raise ValueError("duplicate annotation identity")
        seen.add(row.annotation_id)
    return rows


def row_frame(rows: list[CoreRow]) -> pd.DataFrame:
    columns = list(CoreRow.model_fields) + ["depth_basis"]
    records = [
        row.model_dump()
        | {
            "depth_basis": "recorded interval bounds only"
            if row.from_m is not None
            else "unassigned"
        }
        for row in rows
    ]
    return pd.DataFrame(records, columns=columns)


def extract_row(source: Path, row: CoreRow) -> Image.Image:
    """Crop in display coordinates, then orient the declared row start to the top."""
    with Image.open(source) as image:
        image = ImageOps.exif_transpose(image).convert("RGB")
        x0, y0, x1, y1 = row.rectangle
        box = (
            math.floor(x0 * image.width),
            math.floor(y0 * image.height),
            math.ceil(x1 * image.width),
            math.ceil(y1 * image.height),
        )
        result = image.crop(box)
    rotations = {
        "bottom_to_top": Image.Transpose.ROTATE_180,
        "left_to_right": Image.Transpose.ROTATE_270,
        "right_to_left": Image.Transpose.ROTATE_90,
    }
    if row.direction in rotations:
        result = result.transpose(rotations[row.direction])
    return result
