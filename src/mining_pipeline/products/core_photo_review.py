"""Portable review of source photographs and recorded core-row annotations."""

import html
import json
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.fingerprints import sha256_value
from mining_pipeline.core.drilling.core_images.annotations import extract_row


def write_review(output, *, photo_root, photos, rows, hole_id):
    artifacts, records = [], []
    for photo in photos.to_dict("records"):
        path = output / "previews" / f"{photo['photo_id']}.jpg"
        with Image.open(photo_root / photo["relative_path"]) as image:
            preview = ImageOps.exif_transpose(image).convert("RGB")
            preview.thumbnail((1800, 1800), Image.Resampling.LANCZOS)
            buffer = BytesIO()
            preview.save(buffer, "JPEG", quality=90)
            atomic_bytes(path, buffer.getvalue())
        artifacts.append(path)
        records.append(photo | {"preview": path.relative_to(output).as_posix()})
    photo_paths = {r["photo_id"]: photo_root / r["relative_path"] for r in records}
    for row in rows:
        cropped = extract_row(photo_paths[row.photo_id], row)
        buffer = BytesIO()
        cropped.save(buffer, "PNG")
        path = output / "rows" / f"{sha256_value(row.model_dump())}.png"
        atomic_bytes(path, buffer.getvalue())
        artifacts.append(path)
    data = {
        "hole_id": hole_id,
        "photos": records,
        "annotations": {"version": 1, "rows": [r.model_dump() for r in rows]},
    }
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf8")
    page = template.replace(
        "__CORE_DATA__", json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    )
    page = page.replace("__CORE_TITLE__", html.escape(hole_id))
    review = output / "Core_Photo_Review.html"
    atomic_bytes(review, page.encode("utf8"))
    script = output / "core_photo_review.js"
    atomic_bytes(script, Path(__file__).with_suffix(".js").read_bytes())
    return artifacts + [review, script]
