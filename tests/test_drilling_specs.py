"""The checked-in drill calculation specifications are consistent before any input is read.

A drill calculation runs for hours on inputs that may not exist yet, so the choices that can be
checked from the specification alone are checked here: its keys, its search settings, the
grade model against the downhole groups, and every declared sensitivity variant.
"""

import json
import math
from pathlib import Path

import pytest

from mining_pipeline.core.drilling.contracts import TrajectorySearch
from mining_pipeline.core.drilling.hole_analyses import method_precedence
from mining_pipeline.core.geochemistry.surface_indicators import SurfaceSpec
from mining_pipeline.core.geostatistics import Anisotropy
from mining_pipeline.core.interpretation.evidence_sources import (
    ip_hypothesis_prior,
    magnetic_hypothesis_prior,
)
from mining_pipeline.core.interpretation.geophysical_members import MEMBER_DOI_CHOICES
from mining_pipeline.core.interpretation.ip_volume_members import volume_model_patterns
from mining_pipeline.core.remote_sensing.assemblage_support import SatelliteSource
from mining_pipeline.engine.phase_registry import operation_spec
from mining_pipeline.engine.workflows.drill_targeting import _with_overrides, variant_rebuilds

SPECS = sorted(
    (Path(__file__).resolve().parents[1] / "config" / "drilling").glob("*_targeting.json")
)


@pytest.mark.parametrize("path", SPECS, ids=[path.stem for path in SPECS])
def test_a_drill_specification_is_consistent(path):
    spec = json.loads(path.read_text(encoding="utf-8"))
    assert set(spec) <= (operation_spec("drilling.calculate").native_keys or frozenset())
    TrajectorySearch.declared(spec["designs"]["search"])
    window = spec["grid"]["extent"].get("window")
    if window:
        xmin, ymin, xmax, ymax = window["bounds"]
        assert xmin < xmax and ymin < ymax
    sources = spec["targets"]["sources"]
    if "holes" in spec:
        downhole = sources["downhole"]
        assert downhole["elements"], "outcome intervals and blind tests are scored on these levels"
        # Which of a sample's analyses counts is declared, not left to column order.
        method_precedence(spec["holes"]["historical"]["analyses"])
        for recent in spec["holes"].get("recent", []):
            if recent.get("core_pxrf"):
                # Each reading stands for the core halfway to its neighbours, up to this spacing.
                assert "pxrf_support_m" not in recent
                assert recent["pxrf_maximum_spacing_m"] > 0
    else:
        # An area never drilled has no drilled analyses to score, krige or withhold.
        assert "downhole" not in sources and "grade_model" not in spec
        assert not spec["holdout"].get("blind_holes")
    # An area no IP line crosses declares neither the sections nor the source; an area no
    # magnetic survey covers lists no magnetic model and declares the magnetic source null.
    assert ("ip" in spec["geophysics"]) == ("ip" in sources)
    assert bool(spec["geophysics"]["magnetics"]["models"]) == (sources["magnetics"] is not None)
    panels = spec.get("structure", {}).get("trench_panels")
    if panels:
        assert {"path", "layer", "text_columns", "zones", "depth_m", "position_sd_m"} <= set(panels)
        assert panels["maximum_residual_m"] > 0
        assert set(panels["zones"]) & set(spec["structure"]["trench_zones"])
    if "grade_model" in spec:
        grade = spec["grade_model"]
        downhole = sources["downhole"]
        assert "grade_model" in spec["targets"]["sources"]
        read_twice = {
            name
            for name, sources in downhole["groups"].items()
            if set(sources) & set(grade["sources"])
        }
        assert not read_twice, "one survey cannot corroborate itself"
        for element in grade["elements"].values():
            assert element["target_cutoff"] in element["cutoffs"]
        orientation = grade["anisotropy"]
        ranges = orientation["ranges_m"]
        Anisotropy(
            orientation["dip_azimuth_deg"],
            orientation["dip_deg"],
            orientation.get("pitch_deg", 0.0),
            ranges[1] / ranges[0],
            ranges[2] / ranges[0],
        )
        assert 0.0 <= grade["variogram"]["nugget"] < 1.0
        assert 0.0 < grade.get("informed_relative_variance", 0.75) < 1.0
    assert spec["geophysics"].get("ip", {}).get("member_doi", "member_sensitivity") in (
        MEMBER_DOI_CHOICES
    )
    if sources["magnetics"] is not None:
        magnetic_hypothesis_prior(sources["magnetics"]["hypothesis_prior"])
    _check_ip_readings(sources.get("ip"))
    variants = spec.get("sensitivity", {}).get("variants", [])
    if volume_model_patterns(spec["geophysics"].get("ip")):
        # What the joint 3-D IP models change is measured against the sections alone.
        assert any(
            variant["overrides"].get("geophysics.ip.volume_models") == [] for variant in variants
        )
    for variant in variants:
        changed = _varied(spec, variant["overrides"])
        variant_rebuilds(variant["overrides"])
        assert changed["geophysics"].get("ip", {}).get("member_doi", "member_sensitivity") in (
            MEMBER_DOI_CHOICES
        )
        volume_model_patterns(changed["geophysics"].get("ip"))
        magnetics = changed["targets"]["sources"]["magnetics"]
        if magnetics is not None:
            magnetic_hypothesis_prior(magnetics["hypothesis_prior"])
        _check_ip_readings(changed["targets"]["sources"].get("ip"))
        satellite = changed["targets"]["sources"].get("satellite")
        if satellite is not None:
            SatelliteSource.model_validate(satellite)
    if spec.get("surface"):
        SurfaceSpec.model_validate(spec["surface"])


@pytest.mark.licence_config
@pytest.mark.parametrize(
    ("stem", "non_magnetic"),
    [
        ("nergui_undur_sant_targeting", 0.5),
        ("nergui_undur_khargant_targeting", 0.5),
        ("nergui_undur_zuun_targeting", 0.0),
        ("nergui_undur_zn_l5_targeting", 0.0),
    ],
)
def test_only_the_sulphide_studies_weigh_a_target_the_magnetics_cannot_see(stem, non_magnetic):
    prior = magnetic_hypothesis_prior(
        _spec(stem)["targets"]["sources"]["magnetics"]["hypothesis_prior"]
    )
    assert prior["non_magnetic"] == non_magnetic
    assert prior["direct"] == prior["halo"]


@pytest.mark.licence_config
def test_urtiin_gol_weighs_its_magnetic_readings_by_its_deposit_types():
    """Urtiin Gol links its realisations to the deposit models (targets.deposit_types), so its
    magnetic prior is the mixture its deposit-hypotheses run gives the area's types (the owner's
    decision of 24 November 2026), not the even split of the studies above: every reading,
    including a target the magnetics cannot see, keeps a share."""

    spec = _spec("nergui_undur_urtiin_gol_targeting")
    prior = magnetic_hypothesis_prior(spec["targets"]["sources"]["magnetics"]["hypothesis_prior"])
    assert "deposit_types" in spec["targets"]
    assert math.isclose(sum(prior.values()), 1.0, abs_tol=1e-9)
    assert all(share > 0 for share in prior.values())


#: The units of register input 13 (Nergui_undur_2026.gpkg) by code, with the class and age the
#: F-3694 legend gives them: Q4 cover; K1dz Zuunbayan sandstone, conglomerate, clay and marl;
#: J3-K1cc Tsagaantsav amygdaloidal basalt, andesite-basalt and their tuffs; gpJ syenite and
#: granite to quartz porphyries; gT grey biotite granite (phase II); gP pink pegmatoid biotite
#: granite; P1gd Gazar rhyolite and dacite lavas and tuffs; D2 shale, sandstone, siltstone,
#: tuffaceous sandstone and limestone.
LICENCE_MAP_UNITS = {
    "Q₄": ("cover", (0.0, 2.58)),
    "K₁dz": ("sedimentary", (100.5, 143.1)),
    "J₃-K₁cc": ("volcanic", (100.5, 161.5)),
    "γπJ": ("jurassic_intrusive", (143.1, 201.4)),
    "γT": ("granite", (201.4, 251.902)),
    "γP": ("granite", (251.902, 298.9)),
    "P₁gd": ("volcanic", (274.4, 298.9)),
    "D₂": ("sedimentary", (382.31, 393.47)),
}
#: Every unit code of HesegUul_Geology_MASTER_v3.gpkg and the class it has always taken.
MASTER_MAP_UNITS = {
    "Q_IV": "cover",
    "Q_IV э": "cover",
    "qδπJ": "jurassic_intrusive",
    "qπJ": "jurassic_intrusive",
    "βπJ": "jurassic_intrusive",
    "γJ": "jurassic_intrusive",
    "γP": "granite",
    "γδT": "granodiorite",
    "γξJ": "jurassic_intrusive",
    "γξπJ": "jurassic_intrusive",
    "γπJ": "jurassic_intrusive",
    "δπJ": "jurassic_intrusive",
    "δπJ [?]": "jurassic_intrusive",
    "λζP1gd": "volcanic",
}


@pytest.mark.licence_config
def test_the_licence_map_fills_the_whole_zuun_study_beyond_the_master():
    from mining_pipeline.core.drilling.hole_evidence import class_rules
    from mining_pipeline.core.drilling.logged_holes import classify_map_code
    from mining_pipeline.core.geology import chronostratigraphy
    from mining_pipeline.core.geology.drill_ensemble import map_sources

    spec = json.loads(
        next(path for path in SPECS if path.stem == "nergui_undur_zuun_targeting").read_text(
            encoding="utf-8"
        )
    )
    master, licence = map_sources(spec["geology"]["map"])
    assert master["path"].endswith("HesegUul_Geology_MASTER_v3.gpkg")
    assert licence["path"].endswith("Nergui_undur_2026.gpkg")
    # The codes and Mongolian legend descriptions, never the English guesses beside them.
    assert (licence["code_column"], licence["name_column"]) == (
        "utga_code",
        "lithology_description",
    )
    rules = class_rules(spec["geology"]["classes"])
    names = [rule.name for rule in rules]
    for code, (expected, interval) in LICENCE_MAP_UNITS.items():
        assert names[classify_map_code(code, rules)] == expected, code
        term = next(term for token, term in licence["age_tokens"] if token in code)
        reading = chronostratigraphy.read_age(term)
        assert reading is not None and reading.interval_ma == interval, code
    for code, expected in MASTER_MAP_UNITS.items():
        assert names[classify_map_code(code, rules)] == expected, code


@pytest.mark.licence_config
def test_the_zn_l5_study_reads_the_master_map_alone():
    # Its corridor lies inside the master, so the licence map would fill no ground there; listed
    # after the master it would only make its oldest unit the basement under the master's granite.
    from mining_pipeline.core.drilling.hole_evidence import class_rules
    from mining_pipeline.core.drilling.logged_holes import classify_map_code
    from mining_pipeline.core.geology.drill_ensemble import map_sources

    spec = json.loads(
        next(path for path in SPECS if path.stem == "nergui_undur_zn_l5_targeting").read_text(
            encoding="utf-8"
        )
    )
    (master,) = map_sources(spec["geology"]["map"])
    assert master["path"].endswith("HesegUul_Geology_MASTER_v3.gpkg")
    rules = class_rules(spec["geology"]["classes"])
    names = [rule.name for rule in rules]
    for code, expected in MASTER_MAP_UNITS.items():
        assert names[classify_map_code(code, rules)] == expected, code


def _check_ip_readings(ip: dict | None) -> None:
    """An IP source that weighs its readings declares valid shares, and the settings of the
    adjacent reading wherever it gives that reading a share."""

    if not ip or ip.get("hypothesis_prior") is None:
        return
    if ip_hypothesis_prior(ip["hypothesis_prior"])["adjacent"] > 0:
        adjacent = ip["adjacent"]
        assert {"high_percentile", "low_percentile", "distance_m", "basis"} <= set(adjacent)
        assert 0.0 <= adjacent["low_percentile"] <= adjacent["high_percentile"] <= 100.0
        assert adjacent["distance_m"] > 0


def _varied(spec: dict, overrides: dict) -> dict:
    """``spec`` as a sensitivity variant runs it: laid over the processing standard first, as
    the calculation reads every specification (``read_specification``), so a variant may
    change a value the specification leaves to the standard."""

    from mining_pipeline.core.processing_standard import standard_specification

    return _with_overrides(standard_specification("drilling.calculate", spec), overrides)


def _spec(stem):
    return json.loads(next(path for path in SPECS if path.stem == stem).read_text(encoding="utf-8"))


#: The drill supervisor and drillers accept no hole flatter than 60 degrees below horizontal
#: (confirmed 2026-10-21): flatter holes risk technical failure and breakage.
SHALLOWEST_INCLINATION_DEG = 60.0


@pytest.mark.licence_config
@pytest.mark.parametrize("stem", [path.stem for path in SPECS])
def test_no_design_is_flatter_than_the_drillers_accept(stem):
    """Every drill specification and every sensitivity variant of it, on every licence."""

    from mining_pipeline.core.drilling.contracts import TrajectorySearch
    from mining_pipeline.core.processing_standard import standard_specification

    spec = _spec(stem)
    # Each specification as the calculation reads it, laid over the standard; one that declares
    # no inclinations searches the search's own, which the standard's shallowest bounds.
    choices = [standard_specification("drilling.calculate", spec)] + [
        _varied(spec, variant["overrides"])
        for variant in spec.get("sensitivity", {}).get("variants", [])
    ]
    for choice in choices:
        search = choice["designs"]["search"]
        inclinations = search.get("inclinations_deg") or TrajectorySearch().inclinations_deg
        assert min(inclinations) >= SHALLOWEST_INCLINATION_DEG
        assert search["shallowest_inclination_deg"] >= SHALLOWEST_INCLINATION_DEG


def test_no_search_or_rig_defaults_to_a_hole_flatter_than_the_drillers_accept():
    """The drillers' limit is the processing standard's, not a number in the code: a search left
    to its defaults, and a rig whose file states no limit, start at it, and a search that lists a
    flatter hole is refused."""

    from mining_pipeline.core.drilling.contracts import Rig
    from mining_pipeline.core.processing_standard import operation_standard

    standard = operation_standard("drilling.calculate")["designs?"]["search"]
    assert standard["shallowest_inclination_deg"] == SHALLOWEST_INCLINATION_DEG
    search = TrajectorySearch()
    assert min(search.inclinations_deg) == SHALLOWEST_INCLINATION_DEG
    assert max(search.inclinations_deg) == 90.0
    rig = Rig("C1300", {"HQ": 800.0}, 1200.0)
    assert rig.minimum_inclination_deg == SHALLOWEST_INCLINATION_DEG
    assert not rig.accepts("HQ", 45.0, 300.0) and rig.accepts("HQ", 60.0, 300.0)
    with pytest.raises(ValueError, match="flatter than the 60 degrees"):
        TrajectorySearch(inclinations_deg=(45, 60, 75, 90))


def _without_basis(block):
    return {key: value for key, value in block.items() if not key.endswith("basis")}


@pytest.mark.licence_config
@pytest.mark.parametrize("stem", ["nergui_undur_zn_l5_targeting", "nergui_undur_zuun_targeting"])
def test_a_zuun_target_plane_is_the_grade_continuity_plane(stem):
    # Grade intervals report their crossing angle to the grade model's plane and designs to
    # the declared target plane; one structural reading must give both, or a hole would be
    # ranked on one angle and reported on another.
    spec = _spec(stem)
    plane = spec["designs"]["geometry"]["plane"]
    orientation = spec["grade_model"]["anisotropy"]
    assert plane["dip_azimuth_deg"] == orientation["dip_azimuth_deg"]
    assert plane["dip_deg"] == orientation["dip_deg"]
    # The study judges IP members by the chargeability pair and tests the other two choices beside it.
    assert spec["geophysics"]["ip"]["member_doi"] == "base_judged_ip"
    switched = sorted(
        variant["overrides"]["geophysics.ip.member_doi"]
        for variant in spec["sensitivity"]["variants"]
        if "geophysics.ip.member_doi" in variant["overrides"]
    )
    assert switched == ["base_judged", "member_sensitivity"]


@pytest.mark.licence_config
def test_the_whole_zuun_study_reads_the_inputs_and_method_of_the_zn_l5_study():
    import re

    spec, l5 = _spec("nergui_undur_zuun_targeting"), _spec("nergui_undur_zn_l5_targeting")
    geophysics = spec["geophysics"]
    # One run per line under the IP standard with both pair fits at the target misfit: ZN-L5's
    # run is the corridor study's own, the other eight lines were re-inverted on 21 October.
    runs = sorted(
        run
        for pattern in geophysics["ip"]["section_models"]
        for run in re.findall(r"/zuun-ip-l(\d)-(\d{8})/", pattern)
    )
    assert runs == [(str(line), "20261020" if line == 5 else "20261021") for line in range(1, 10)]
    assert l5["geophysics"]["ip"]["section_models"][0] in geophysics["ip"]["section_models"]
    # The r5 magnetics from the copies with the corrected DOI, read exactly as the corridor
    # study reads them: every model carries its own DOI, so none borrows the scalar one.
    assert geophysics["magnetics"]["models"] == l5["geophysics"]["magnetics"]["models"]
    assert all(
        "r5_sensitivity_doi_20261019" in item["pattern"] and "doi_from_replace" not in item
        for item in geophysics["magnetics"]["models"]
    )
    # The sealed body inventory relates targets to bodies within two grid cells.
    inventory = geophysics["body_inventory"]
    assert "/zuun-body-inventory-20261022-r2/" in inventory["path"]
    assert inventory["reach_m"] == 2 * spec["grid"]["cell_m"]
    # Drilled grades enter through the grade model alone, by the corridor study's method.
    assert spec["targets"]["sources"]["downhole"]["groups"] == {}
    assert _without_basis(spec["targets"]["sources"]["grade_model"]) == _without_basis(
        l5["targets"]["sources"]["grade_model"]
    )

    def method(grade):
        blocks = {name: _without_basis(grade[name]) for name in ("anisotropy", "variogram")}
        return _without_basis(grade) | blocks

    assert method(spec["grade_model"]) == method(l5["grade_model"])
    assert set(spec["grade_model"]["sources"]) == {"historical analysis", "2026 core pXRF"}
    assert spec["grade_model"]["variogram"]["fit"] is True
    variants = {variant["name"] for variant in spec["sensitivity"]["variants"]}
    assert {"grade_across_plane_60m", "realisation_planes"} <= variants


def _drilled_in(hole: dict, area: str) -> bool:
    """Whether a drillhole database's hole was drilled in ``area``: its files are filed under the
    area's folder of the 2026 drilling (``.../2026/Zuun/ZHDH2601/...``)."""

    return f"/2026/{area}/{hole['hole_id']}/" in json.dumps(hole, ensure_ascii=False)


#: The collar table a Zuun study places its 2026 holes from where it is not the database's: the
#: ZN-L5 corridor study, which the full Nergui Undur rerun of 11 November 2026 does not repeat,
#: keeps the table of 2 November it was declared on. The whole-Zuun study reads the database's.
OWN_COLLAR_TABLE = {"nergui_undur_zn_l5_targeting": "NUDH_COLLAR (2026-11-02).xlsx"}


@pytest.mark.licence_config
@pytest.mark.parametrize("stem", ["nergui_undur_zn_l5_targeting", "nergui_undur_zuun_targeting"])
def test_the_zuun_recent_holes_read_both_pxrf_instruments_on_the_database_scale(stem):
    from mining_pipeline.core.drilling.core_pxrf import ScaleSpec, core_pxrf_sources

    spec = _spec(stem)
    database = json.loads(
        (SPECS[0].parents[1] / "drillholes" / "nergui_undur_2026.json").read_text(encoding="utf-8")
    )
    recent = {hole["hole_id"]: hole for hole in spec["holes"]["recent"]}
    # Every hole of the licence's drillhole database drilled in Zuun is evidence.
    held = {hole["hole_id"]: hole for hole in database["holes"] if _drilled_in(hole, "Zuun")}
    if stem in OWN_COLLAR_TABLE:
        from mining_pipeline.core.drilling.register_readers import read_collar_sheet

        # A specification frozen on an earlier collar sheet reads the database's Zuun holes that
        # sheet holds; a hole collared since joins it only when it is refrozen on a later sheet.
        (table,) = {hole["collar_workbook"] for hole in recent.values()}
        listed = set(read_collar_sheet(Path(table), "NU_DH collar").hole_id)
        held = {hole_id: hole for hole_id, hole in held.items() if hole_id in listed}
    assert set(recent) == set(held)
    assert {hole["collar_sheet"] for hole in recent.values()} == {"NU_DH collar"}
    tables = {Path(hole["collar_workbook"]).name for hole in recent.values()}
    if stem in OWN_COLLAR_TABLE:
        assert tables == {OWN_COLLAR_TABLE[stem]}
    else:
        # On the database's collar table, each hole placed where the database places it.
        assert tables == {Path(hole["collar_workbook"]).name for hole in held.values()}
        for hole_id, hole in recent.items():
            for key in ("length_m", "trace_azimuth_deg"):
                assert hole.get(key) == held[hole_id].get(key), (hole_id, key)
    instruments = {
        hole_id: {source.instrument for source in core_pxrf_sources(hole)}
        for hole_id, hole in recent.items()
    }
    # The Bruker core of DTDH2601, DTDH2602 and ZHDH2601 is read and put on the scale the
    # drillhole database uses, so the two never average the instruments differently.
    assert all("Bruker" in instruments[hole] for hole in ("DTDH2601", "DTDH2602", "ZHDH2601"))
    scale = ScaleSpec.model_validate(spec["holes"]["core_pxrf_scale"])
    assert scale == ScaleSpec.model_validate(database["core_pxrf_scale"])
    assert scale.reference == "Vanta 801119"


#: Each Nudengiin Khar sub-area's specification, with the slug of its runs, the GDP-32 lines that
#: cross it and the IRIS lines it reads.
UNDRILLED = {
    "nudengiin_khar_altan_jim_targeting": (
        "altan-jim",
        (),
        [f"AJ_1_L{k}" for k in range(5)] + [f"AJ_2_L{k}" for k in range(1, 5)],
    ),
    "nudengiin_khar_nogoon_tolgoi_targeting": ("nogoon-tolgoi", (1, 2, 3, 4, 5), []),
    "nudengiin_khar_tsagaan_del_targeting": (
        "tsagaan-del",
        (6, 7, 8, 9, 10),
        [f"TD_IP_{k}" for k in ("01", "02", "03", "04", "E1")],
    ),
    "nudengiin_khar_ulaan_del_targeting": ("ulaan-del", (11, 12, 13, 14, 15, 16), []),
}


@pytest.mark.licence_config
@pytest.mark.parametrize("stem", sorted(UNDRILLED))
def test_a_nudengiin_khar_target_needs_independent_evidence_to_coincide(stem):
    import re

    spec = _spec(stem)
    area, lines, iris = UNDRILLED[stem]
    # No hole has been drilled there: nothing is fitted, every trust is declared.
    assert "holes" not in spec
    cutoff = spec["targets"]["belief_threshold"]
    # The cutoff variants (the package reviews of 9 December 2026) lower the cutoff and change
    # nothing else, to show where target volumes would first form; every other variant judges
    # targets by trust raised and lowered at the cutoff of record.
    choices = [spec]
    for variant in spec["sensitivity"]["variants"]:
        overrides = variant["overrides"]
        if "targets.belief_threshold" in overrides:
            assert set(overrides) == {"targets.belief_threshold"}, variant["name"]
            assert overrides["targets.belief_threshold"] < cutoff, variant["name"]
            continue
        choices.append(_varied(spec, overrides))
    for choice in choices:
        # A source commits at most its reliability to the target, and Dempster's rule never
        # lifts one source's support above it, so while every reliability stays below the
        # cutoff no source makes a target alone (the owner's method of 5 November 2026).
        assert choice["targets"]["belief_threshold"] == cutoff
        for name, source in choice["targets"]["sources"].items():
            if source is None:
                continue
            # A source of several features (the modelled structure) commits, at most, what
            # all of them together would: one less the chance that none holds.
            features = source.get("features") or {}
            reliability = (
                1.0 - math.prod(1.0 - feature["reliability"] for feature in features.values())
                if features
                else source["reliability"]
            )
            assert reliability < cutoff, (name, reliability)
            # Only the satellite source requires a prior count, which no fit uses here.
            assert "fit_prior_count" not in source or name == "satellite", name
        search = choice["designs"]["search"]
        assert min(search["inclinations_deg"]) >= SHALLOWEST_INCLINATION_DEG
        assert 1 <= search["initial_holes"] + search["reserve_holes"] <= 3
    # Which runs a specification reads changes with every rerun. What holds is whose they are:
    # the area's own magnetic models, and sections that one run of the licence's lines inverted,
    # with the ensemble a drill calculation reads.
    for model in spec["geophysics"]["magnetics"]["models"]:
        assert re.search(rf"/runs/nkh-mag-3d-{area}-(?:[a-z0-9]+-)?\d{{8}}-r\d+/", model["pattern"])
    sections = spec["geophysics"].get("ip", {}).get("section_models", [])
    runs = {path.split("/runs/")[1].split("/")[0] for path in sections}
    assert len(runs) == 1 and runs.pop().startswith("nkh-ip-lines-")
    names = [re.search(r"_IP_Inversion_(.+)_Model_v01", path) for path in sections]
    assert [found.group(1) for found in names if found] == [
        *(f"Line_{number}" for number in lines),
        *iris,
    ]
    # The joint 3-D models it reads, if any, are the area's own.
    for pattern in volume_model_patterns(spec["geophysics"].get("ip")):
        assert re.search(rf"/runs/nkh-ip-3d-{area}-(?:[a-z0-9]+-)?\d{{8}}-r\d+/", pattern)
    # The satellite evidence is not read in the base calculation: the mineral-systems mapping
    # qualifies it only as a source whose reliability is fitted on drilled holes, and none has
    # been drilled here, so it enters as the with_satellite variant (16 November 2026).
    # Altan Jim's variant listed an assemblage no mapped system holds and was dropped (the owner's
    # decision of 15 December 2026 on audit finding SAT-01).
    assert spec["targets"]["sources"]["satellite"] is None
    satellites = [v for v in spec["sensitivity"]["variants"] if v["name"] == "with_satellite"]
    assert len(satellites) == (0 if area == "altan-jim" else 1)
    for with_satellite in satellites:
        satellite = with_satellite["overrides"]["targets.sources.satellite"]
        assert re.search(r"/runs/nkh-mineral-systems-\d{8}-r\d+/", satellite["folder"])
    # The realisations are linked to the deposit models at the area (17 November 2026), and a
    # variant that changes the linked magnetic prior unlinks them, as the link requires.
    link = spec["targets"]["deposit_types"]
    assert link["target"] == {"kind": "area", "name": area.replace("-", " ").title()}
    assert re.search(r"/runs/nkh-deposit-value-(?:[a-z0-9]+-)?\d{8}-r\d+/", link["value_run"])
    for variant in spec["sensitivity"]["variants"]:
        if "targets.sources.magnetics.hypothesis_prior" in variant["overrides"]:
            assert variant["overrides"]["targets.deposit_types"] is None, variant["name"]
    # The magnetic readings' prior is drawn from a deposit-hypotheses run's relative weights, and
    # each of the two deposit models it names for the area is a variant of its own.
    prior = spec["targets"]["sources"]["magnetics"]["hypothesis_prior"]
    assert set(prior) == {"direct", "halo", "non_magnetic"}
    assert sum(prior.values()) == pytest.approx(1.0)
    assert "deposit-hypotheses run" in spec["hypothesis"]
    readings = [v for v in spec["sensitivity"]["variants"] if v["name"].endswith("_reading")]
    assert len(readings) == 2
    # Its invocation passes the operation's own checks of the specification, and asks for the
    # variants, which run within the hold-out stage.
    from mining_pipeline.engine.workflows.operations import resolve_operation

    invocation = SPECS[0].parent / f"{stem}_operation.json"
    operation = resolve_operation("drilling.calculate", invocation)
    assert operation.source_spec == SPECS[0].parent / f"{stem}.json"
    assert {"holdout", "sensitivity"} <= set(operation.invocation.parameters["stages"])
