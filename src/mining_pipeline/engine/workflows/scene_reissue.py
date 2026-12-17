"""``interpretation.scene-reissue``: a sealed 3-D view drawn again by today's viewer.

The scene is read from the page a sealed ``interpretation.scene`` run wrote and written again,
value for value, by the code that writes every page (``drill_logs.execute``): the viewer's
scripts, look and words and the colours it draws in are today's, and the scene the run built is
not touched. A change to the viewer alone so reaches a view in seconds, without its layers being
built again; a change to what the view draws needs ``interpretation.scene``. Before the run is
sealed, the scene the new page holds is checked equal to the one the sealed page holds.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

#: The facts of a reissued view, beside its page.
FACTS = "Scene_Reissue.json"
#: The name every 3-D view's page takes (``interpretation.scene``'s required output).
PAGE = "*_3D_View.html"


def source_page(folder: Path) -> Path:
    """The one 3-D view page in ``folder``, a scene run's scientific folder."""

    pages = sorted(Path(folder).glob(PAGE))
    if len(pages) != 1:
        raise ValueError(
            f"{folder} holds {len(pages)} 3-D view pages ({PAGE}); a view is drawn again from "
            "exactly one"
        )
    return pages[0]


def execute(scene_folder: Path, output: Path) -> dict[str, Any]:
    """Write the page of the view in ``scene_folder`` again into ``output``, under its name, with
    today's viewer; return the run's facts."""

    from mining_pipeline.core.datasets.atomic import atomic_bytes
    from mining_pipeline.core.datasets.fingerprints import sha256_file, sha256_value
    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.engine.workflows import drill_logs
    from mining_pipeline.products.color_ramps import STYLE_VERSION

    page = source_page(scene_folder)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    written = output / page.name
    report = drill_logs.execute(page, written)
    read_back = sha256_value(read_scene_payload(written))
    if not report["original_scene_sha256"] == report["scene_sha256"] == read_back:
        raise ValueError(
            f"the page drawn again holds a scene other than {page.name}'s (keys renamed or links "
            "moved); a view whose scene changes is drawn by interpretation.scene"
        )
    facts = {
        "source_page": page.name,
        "source_page_sha256": sha256_file(page),
        "scene_sha256": read_back,
        "html": written.name,
        "html_bytes": written.stat().st_size,
        "colour_standard": STYLE_VERSION,
        "holes": report["holes"],
        "log_channels": report["channels"],
    }
    atomic_bytes(
        output / FACTS,
        json.dumps(facts, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8"),
    )
    return facts
