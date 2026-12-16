"""The names every package and the 3-D view give a deposit model, in English and Mongolian.

A model's label in the catalogue (``config/methodology/deposit_models.json``) is a sentence that
no table cell or label at licence scale has room for, so pages name a model by its short name and
keep the full label for its details. The 3-D view reads each model's short name from its scene
(``short_label`` of each ranked model, written by ``scene_deposits``), so the view and the
packages name a model alike. Its Mongolian short name (:data:`SHORT_NAMES_MN`) reaches the view
through the glossary every page carries (``products.glossary``, whose entry of each model takes
its names from here), so the view's dictionary holds no copy of it. A model's full label has
its Mongolian here too (:data:`MODEL_MONGOLIAN`), for the area ranking's pages and the
glossary. The module imports nothing, so the glossary, which every package and page reads,
stays light.
"""

from __future__ import annotations

__all__ = ["MODEL_MONGOLIAN", "PAGE_METHODOLOGY", "SHORT_NAMES", "SHORT_NAMES_MN", "short_label"]

#: The methodology files every page the pipeline draws reads: the deposit catalogue, from which
#: the glossary each package's pages and each 3-D page carry (``products.glossary``) takes each
#: model's label, and the mineral-systems library the catalogue is read with. An operation that
#: writes such pages binds them (``ScientificOperation.methodology``), else its run is refused
#: as it reads them.
PAGE_METHODOLOGY = ("deposit_models.json", "mineral_systems.json")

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
#: Each catalogue model's short name in Mongolian, by its key: the name its English short name
#: reads as in the 3-D view.
SHORT_NAMES_MN = {
    "porphyry_cu_mo": "Порфирын Cu-Mo",
    "porphyry_mo": "Порфирын Mo",
    "buried_intrusion": "Далд интрузив",
    "cu_au_skarn": "Cu скарн",
    "fe_zn_skarn": "Fe-Zn скарн",
    "polymetallic_vein": "Олон металлын судал",
    "epithermal_ag_au": "Эпитермал Ag-Au",
    "greisen": "Грейзен Sn-W",
    "intrusion_related_gold": "Интрузитэй холбоотой Au",
    "cu_zn_vms": "Cu-Zn массив сульфид",
    "pyritic_silicified_replacement": "Пириттэй орлуулалт",
    "barren_lithology": "Хүдэржилтгүй чулуулаг",
}

#: Each catalogue model's full label in Mongolian, by its English label, as the area ranking's
#: pages and the 3-D view's dictionary (``products/viewer/scene_i18n.ts``) name it; a test holds
#: the two equal.
MODEL_MONGOLIAN = {
    "Porphyry Cu-Mo(-Au) stockwork": "Порфирын Cu-Mo(-Au) штокверк",
    "Porphyry Mo(-W-Cu) stockwork, low fluorine": "Порфирын Mo(-W-Cu) штокверк, фтор багатай",
    "Buried mineralised intrusion (cupola)": "Далд хүдэржсэн интрузив (купол)",
    "Cu(-Au-Mo) skarn": "Cu(-Au-Mo) скарн",
    "Fe-Zn(-Pb) skarn": "Fe-Zn(-Pb) скарн",
    "Polymetallic Ag-Pb-Zn(-Cu) vein or replacement": "Олон металлын Ag-Pb-Zn(-Cu) судал эсвэл орлуулалт",
    "Epithermal Ag-Au vein (low or intermediate sulphidation)": "Эпитермал Ag-Au судал (бага эсвэл дунд сульфиджилттай)",
    "Greisen Sn-W": "Грейзен Sn-W",
    "Intrusion-related gold (reduced)": "Интрузитэй холбоотой алт (ангижирсан)",
    "Cu-Zn volcanogenic massive sulphide": "Cu-Zn галт уулын гаралтай массив сульфид",
    "Pyritic silicified replacement (distal or epithermal)": "Пириттэй цахиуржсан орлуулалт (алслагдсан эсвэл эпитермал)",
    "Barren rock unit": "Хүдэржилтгүй чулуулгийн нэгж",
}  # fmt: skip


def short_label(model: str, label: str) -> str:
    """The short name of the deposit model ``model`` (its catalogue key), whose full label is
    ``label``: its name in :data:`SHORT_NAMES`, or for a model the table lacks its label without
    its parenthesised qualifier or its alternative ("vein or replacement" is "vein")."""

    return SHORT_NAMES.get(model) or label.split(" (", 1)[0].split(" or ", 1)[0]
