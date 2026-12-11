"""The short name every package and the 3-D view give a deposit model.

A model's label in the catalogue (``config/methodology/deposit_models.json``) is a sentence that
no table cell or label at licence scale has room for, so pages name a model by its short name and
keep the full label for its details. The 3-D view reads each model's short name from its scene
(``short_label`` of each ranked model, written by ``scene_deposits``), so the view and the
packages name a model alike.
"""

from __future__ import annotations

__all__ = ["SHORT_NAMES", "short_label"]

#: Each catalogue model's short name, by its key. A model the table lacks is named by its label's
#: head (:func:`short_label`).
SHORT_NAMES = {
    "porphyry_cu_mo": "Porphyry Cu-Mo",
    "porphyry_mo": "Porphyry Mo",
    "buried_intrusion": "Buried intrusion",
    "cu_au_skarn": "Cu skarn",
    "fe_zn_skarn": "Fe-Zn skarn",
    "polymetallic_vein": "Polymetallic vein",
    "epithermal_ag_au": "Epithermal Ag-Au",
    "greisen": "Greisen Sn-W",
    "intrusion_related_gold": "Intrusion-related Au",
    "cu_zn_vms": "Cu-Zn VMS",
    "pyritic_silicified_replacement": "Pyritic replacement",
    "barren_lithology": "Barren rock",
}


def short_label(model: str, label: str) -> str:
    """The short name of the deposit model ``model`` (its catalogue key), whose full label is
    ``label``: its name in :data:`SHORT_NAMES`, or for a model the table lacks its label without
    its parenthesised qualifier or its alternative ("vein or replacement" is "vein")."""

    return SHORT_NAMES.get(model) or label.split(" (", 1)[0].split(" or ", 1)[0]
