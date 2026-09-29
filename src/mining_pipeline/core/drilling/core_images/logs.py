"""Convert only explicitly depth-referenced photo observations to interval logs."""

from mining_pipeline.core.datasets.fingerprints import sha256_value


def photo_logs(rows):
    channels = []
    for field in (
        "lithology",
        "weathering",
        "alteration",
        "veins",
        "visible_minerals",
        "fractures",
    ):
        intervals = []
        for row in rows:
            value = getattr(row, field)
            if row.from_m is None or not value.strip():
                continue
            intervals.append(
                {
                    "from_m": row.from_m,
                    "to_m": row.to_m,
                    "value": value,
                    "sample_id": row.annotation_id,
                    "source": row.depth_record,
                    "method": f"Core photo observation; {row.observation_basis}",
                    "notes": f"{row.notes} Logged by: {row.logged_by or 'not recorded'}",
                    "photo": f"rows/{sha256_value(row.model_dump())}.png",
                }
            )
        if intervals:
            channels.append(
                {
                    "key": f"photo_{field}",
                    "label": "Core photo · " + field.replace("_", " "),
                    "unit": "",
                    "type": "categorical",
                    "intervals": intervals,
                }
            )
    return channels
