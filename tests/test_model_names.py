"""Every package and the 3-D view name a deposit model by one short name (``products.model_names``),
so a model reads the same on a drill page and on its body's label in the view."""

from __future__ import annotations

import json
import re
from pathlib import Path

from mining_pipeline.products.model_names import SHORT_NAMES, SHORT_NAMES_MN, short_label
from tests.helpers.viewer_words import viewer_words

ROOT = Path(__file__).resolve().parents[1]


def test_every_catalogue_model_has_a_short_name_and_a_new_one_its_labels_head():
    catalogue = json.loads(
        (ROOT / "config" / "methodology" / "deposit_models.json").read_text(encoding="utf-8")
    )
    assert set(SHORT_NAMES) == set(catalogue["models"]) == set(SHORT_NAMES_MN)
    label = catalogue["models"]["polymetallic_vein"]["label"]
    assert short_label("polymetallic_vein", label) == "Polymetallic vein"
    assert short_label("a_new_model", "Sediment-hosted Cu (reduced) or Co") == "Sediment-hosted Cu"


def test_the_views_names_for_pages_without_them_are_the_pipelines():
    """The page reads each model's short name from its scene; a page written before the scene
    carried them reads its own copy of the table, which is held to Python's here, as the hole
    sketch's keys are."""

    source = (
        ROOT / "src" / "mining_pipeline" / "products" / "viewer" / "scene_inspection.ts"
    ).read_text(encoding="utf-8")
    table = re.search(r"const EARLIER_SHORT_NAMES[^{]*\{(.*?)\};", source, flags=re.S)
    assert table is not None
    assert dict(re.findall(r"(\w+): \"([^\"]+)\"", table.group(1))) == SHORT_NAMES


def test_the_views_dictionary_holds_no_copy_of_the_mongolian_short_names():
    """The view takes a model's Mongolian short name from the glossary its page carries, which
    takes it from here, so its dictionary translates no short name; a short name that is also a
    catalogue label (Greisen Sn-W) is translated there as the label."""

    catalogue = json.loads(
        (ROOT / "config" / "methodology" / "deposit_models.json").read_text(encoding="utf-8")
    )
    labels = {model["label"] for model in catalogue["models"].values()}
    dictionary = dict(viewer_words())
    copied = {name: dictionary[name] for name in SHORT_NAMES.values() if name in dictionary}
    assert set(copied) <= labels, copied
    assert all(
        dictionary[name] == SHORT_NAMES_MN[key]
        for key, name in SHORT_NAMES.items()
        if name in copied
    )
