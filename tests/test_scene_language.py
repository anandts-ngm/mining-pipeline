"""The licence's 3-D view in Mongolian: every word the page shows comes from the viewer's
dictionary or the licence's translations, and only data names stay as recorded."""

import json
import re
from pathlib import Path

import numpy as np

from tests.helpers.browser import (
    SRC_PRODUCTS,
    before_first_draw,
    browser_result,
    require_browser,
    require_node,
    run_node,
    viewer_scripts,
)

#: Element symbols, which stay as recorded in every language. The one-letter symbols are left
#: out, so that a compass letter (N, S, E, W) left in English is still caught; the fixtures
#: record no such element.
ELEMENTS = [
    "He", "Li", "Be", "Ne", "Na", "Mg", "Al", "Si", "Cl", "Ar", "Ca", "Sc", "Ti", "Cr", "Mn", "Fe",
    "Co", "Ni", "Cu", "Zn", "Ga", "Ge", "As", "Se", "Br", "Kr", "Rb", "Sr", "Zr", "Nb", "Mo", "Tc",
    "Ru", "Rh", "Pd", "Ag", "Cd", "In", "Sn", "Sb", "Te", "Xe", "Cs", "Ba", "La", "Ce", "Pr", "Nd",
    "Sm", "Eu", "Gd", "Tb", "Dy", "Ho", "Er", "Tm", "Yb", "Lu", "Hf", "Ta", "Re", "Os", "Ir", "Pt",
    "Au", "Hg", "Tl", "Pb", "Bi", "Th",
]  # fmt: skip
#: Latin words the page keeps on purpose: the units and the currency stated with a number, the
#: probability of a predicted grade (P), the points of a measurement, the keys and file format the
#: controls name, the dots an inch a print snapshot's size is given in (dpi), the satellite (Sentinel) and the colour space (sRGB) a natural-colour image names, the language buttons, acronyms and
#: software the dictionary keeps, the design system the controls follow, its maker and its licence
#: as About credits them, the palettes' names, and the codes proposed hole and trench ids
#: carry for their tier (NM a near miss, DB a deposit-body hole, EX a best exploration hole, SA a
#: shared anomaly), the Bayes factor's abbreviation a deposit body's label gives before its number
#: (BF), as the drill, trench and line packages print it, and the JORC Code's term the
#: exploration note gives in English beside its Mongolian, so it reads as the Code's; the Code's
#: own name (JORC), and the axes a body's centroid is given along (X, Y, Z).
KEPT = [
    "m", "km", "m3", "mV", "V", "mS", "ohm", "SI", "nT", "ppm", "ha", "USD", "P", "A", "B", "R", "H", "Shift",
    "NM", "DB", "EX", "SA", "BF",
    "Esc", "Home", "End", "Enter", "PNG", "dpi", "EN", "MN", "MVI", "pXRF", "EPSG", "RGB", "sRGB", "WebGL", "QGIS", "GemPy", "Sentinel", "inferno",
    "Blueprint", "Palantir", "Technologies", "Apache", "Mineral", "Resource", "JORC", "X", "Y", "Z",
    "plasma", "viridis", "cividis", "magma", "twilight", "gray", "terrain", "RdBu_r", "BrBG",
    "YlOrRd", "lapaz",
]  # fmt: skip

CHECKS = r"""
(() => {
 const result={leftovers:[]};
 const DATA=__DATA__.sort((a,b)=>b.length-a.length),KEPT=new Set(__KEPT__);
 const crs=SceneTools.crsName(S);
 // What the details quote from the records stays as recorded: a value, a field name, a JSON record.
 const recorded=new Set();
 (function walk(v){if(typeof v==='string')recorded.add(v);else if(Array.isArray(v))v.forEach(walk);
  else if(v&&typeof v==='object')for(const [k,item] of Object.entries(v)){recorded.add(k.replaceAll('_',' '));walk(item);}})([S,drillLogData]);
 const quoted=text=>{if(recorded.has(text))return true;try{const parsed=JSON.parse(text);return typeof parsed==='object'&&parsed!==null;}catch{return false;}};
 function leftover(text){let rest=String(text).split(crs).join(' ').replace(/\S+\.(tif|gpkg|csv|json|xlsx|vtu)\b/gi,' ');
  for(const name of DATA)rest=rest.split(name).join(' ');
  return (rest.match(/[A-Za-z0-9_]*[A-Za-z][A-Za-z0-9_]*/g)||[]).filter(t=>!/[0-9_]/.test(t)&&!KEPT.has(t));}
 function check(where,text){const words=leftover(text);if(words.length)result.leftovers.push([where,String(text).slice(0,160),[...new Set(words)].slice(0,8)]);}
 function sweep(where,root){if(!root)return;
  const walker=document.createTreeWalker(root,NodeFilter.SHOW_TEXT);let node;
  while((node=walker.nextNode())){const text=node.textContent.trim(),parent=node.parentElement;
   if(!text||parent.closest('script,style,pre'))continue;
   if(parent.closest('#feature-inspector dd,#feature-inspector td,#feature-inspector dt,#drill-log-legend details')&&quoted(text))continue;
   check(where,text);}
  for(const element of root.querySelectorAll('[title]'))check(where+' tip',element.title);
  // What a screen reader says of a control, and the tooltip an icon button shows, are words too.
  for(const element of [root,...root.querySelectorAll('[aria-label],[aria-description]')])for(const name of ['aria-label','aria-description'])if(element.hasAttribute(name))check(where+' '+name,element.getAttribute(name));
  for(const group of root.querySelectorAll('optgroup'))check(where+' list',group.label);}
 const shot=[];const fill=CanvasRenderingContext2D.prototype.fillText;
 CanvasRenderingContext2D.prototype.fillText=function(text,...rest){shot.push(String(text));return fill.call(this,text,...rest);};
 HTMLAnchorElement.prototype.click=function(){shot.forEach(text=>check('snapshot',text));finish();};
 try{
  document.querySelector('[data-language="mn"]').click();
  // Everything the tree can show: every layer, label and switch on, every group open.
  for(const tick of document.querySelectorAll('#hud input[type=checkbox]'))if(!tick.checked)tick.click();
  for(const details of document.querySelectorAll('#hud details'))details.open=true;
  draw();
  result.goto=[...document.getElementById('goto').options].map(o=>o.textContent);
  result.areas=[...document.querySelectorAll('details.area-group>summary')].map(s=>s.textContent.trim());
  // Each shell under its level is named by its inversion, in its area's group.
  result.headings=[...document.querySelectorAll('#layers-geophysics details.area-group')].flatMap(area=>[...area.querySelectorAll('details.level-group label.shell')].map(label=>`${area.querySelector(':scope>summary').textContent} — ${[...label.childNodes].filter(node=>node.nodeType===3).map(node=>node.textContent).join('').trim()}`));
  result.levels=[...document.querySelectorAll('#layers-geophysics details.level-group>summary')].map(s=>s.textContent);
  result.methods=[...document.querySelectorAll('#layers-geophysics details.method-group')].map(d=>[d.id,d.querySelector(':scope>summary').textContent]);
  // Where each shell's tick is: under its method's heading, or with the deposit hypotheses.
  result.placed=[...new Set([...document.querySelectorAll('#hud input[data-i]')].map(t=>{const bd=S.bodies[+t.dataset.i];return `${bd.deposit?'deposit':bd.category}:${t.closest('details.method-group,#layers-deposits').id}`;}))].sort();
  for(const id of ['toolbar','action-bar','dock','hud','legend','labels','coords','compass','minimap'])sweep(id,document.getElementById(id));
  check('title',document.title);
  // Every ground image of every list (Magnetics', IP's and the maps') with its legend, and every
  // drill-log channel with its own.
  result.groundLists=[...document.querySelectorAll('select[data-drape]')].map(drape=>[drape.id,drape.options.length]);
  for(const drape of document.querySelectorAll('select[data-drape]'))for(const option of [...drape.options]){drape.value=option.value;drape.dispatchEvent(new Event('change'));sweep('legend '+option.value,document.getElementById('legend'));}
  const channel=document.getElementById('drill-log-channel');
  for(const option of channel?[...channel.options]:[]){channel.value=option.value;channel.dispatchEvent(new Event('change'));
   for(const details of document.querySelectorAll('#drill-log-legend details'))details.open=true;sweep('log '+option.value,document.getElementById('drill-log-controls'));}
  // The details of every shell, its part below the depth of investigation, part, hole, log
  // reading, outline and dug trench.
  const keys=[...S.bodies.map((_,i)=>'body:'+i),...S.bodies.flatMap((b,i)=>b.beyond_doi_basis?['beyond:'+i]:[]),...parts.map((_,i)=>'part:'+i),...holes.map((_,i)=>'hole:'+i),
   ...drillLogs.picks.map(p=>p.key),...overlayFeatures.map(m=>`overlay:${m.ov}:${m.ri}`),
   ...(S.textured||[]).flatMap((t,i)=>t.trench?['trench:'+i]:[])];
  for(const key of new Set(keys)){inspector.inspect(key);const panel=document.getElementById('feature-inspector');
   for(const details of panel.querySelectorAll('details'))details.open=true;sweep('details '+key,panel);}
  // A shell isolated: the banner, the legend's note and the menu a right-click opens.
  if(S.bodies.length){isolate('body',0);sweep('isolation',document.getElementById('isolation'));sweep('legend isolated',document.getElementById('legend'));
   openMenu(canvas.width/2,canvas.height/2);sweep('menu',document.getElementById('context-menu'));closeMenu();showAll();}
  document.querySelector('#feature-inspector button')?.click();
  document.getElementById('parts-table')?.click();sweep('parts',document.getElementById('panel'));
  const about=document.getElementById('about');about.showModal();sweep('about',about);about.close();
  document.getElementById('tool-slice').click();const mode=document.getElementById('slice-mode');
  for(const value of ['vertical','horizontal']){mode.value=value;mode.dispatchEvent(new Event('change'));sweep('slice '+value,document.getElementById('slice-panel'));}
  document.getElementById('tool-measure').click();sweep('measure',document.getElementById('measure-panel'));
  measurePoints=[[0,0,0],[30,40,-10]];renderMeasure();sweep('measured',document.getElementById('measure-panel'));
  document.getElementById('tool-measure').click();
  // The hole sketch, asking for a collar and then with a hole placed at the view's middle.
  const sketching=document.getElementById('tool-sketch'),sketchPanel=document.getElementById('sketch-panel');
  sketching.click();sweep('sketch',sketchPanel);
  const middle=canvas.getBoundingClientRect(),[x,y]=[(middle.left+middle.right)/2,(middle.top+middle.bottom)/2];
  canvas.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,clientX:x,clientY:y}));canvas.dispatchEvent(new MouseEvent('click',{bubbles:true,clientX:x,clientY:y}));
  draw();result.sketched=sketch.declared().length;sweep('sketched',sketchPanel);sketching.click();
  // The snapshot's sizes, then the snapshot at the screen's size.
  document.getElementById('tool-snapshot-size').click();sweep('snapshot sizes',document.getElementById('snapshot-menu'));
  document.getElementById('tool-snapshot').click();
 }catch(error){result.error=String(error&&error.stack||error);finish();}
 function finish(){if(document.getElementById('language-result'))return;const output=document.createElement('pre');output.id='language-result';output.textContent=JSON.stringify(result);document.body.append(output);}
})();
"""


def _mongolian(tmp_path: Path, page: Path, data: set[str]) -> dict:
    """The page switched to Mongolian with everything it can show opened, and the text left in
    English beyond ``data``, the data names the fixture records."""

    browser = require_browser("the 3-D view in Mongolian")
    checks = CHECKS.replace("__DATA__", json.dumps(sorted(data), ensure_ascii=False)).replace(
        "__KEPT__", json.dumps(KEPT + ELEMENTS)
    )
    return browser_result(
        browser,
        tmp_path,
        before_first_draw(page.read_text(encoding="utf-8"), checks),
        "language-result",
        window="1400,1000",
        budget_ms=8000,
        timeout=120,
    )


def _joint_ip_run(root: Path) -> Path:
    """A joint 3-D IP run in the south: a model that is chargeable, conductive and resistive in
    one place, and the chargeability (at a chargeable threshold), conductor and resistor shells
    its run wrote from it."""

    import pyvista as pv

    from mining_pipeline.core.magnetics import bodies
    from tests.test_ip_package import E0, EPSG, N0

    run = root / "runs" / "ip-3d" / "phases" / "11" / "scientific"
    scope = run / "inversion" / "IP_3D"
    scope.mkdir(parents=True)
    mesh = pv.ImageData(
        dimensions=(19, 9, 9), spacing=(25.0, 25.0, 25.0), origin=(E0, N0 - 250.0, 780.0)
    ).cast_to_unstructured_grid()
    centres = np.asarray(mesh.cell_centers().points)
    blob = np.exp(-(((centres - [E0 + 225.0, N0 - 150.0, 900.0]) / 70.0) ** 2).sum(axis=1))
    fields = {
        "chargeability": ("chargeability_mv_v", 5.0 + 30.0 * blob, "mV/V"),
        "conductivity": ("conductivity_ms_m", 1.0 + 40.0 * blob, "mS/m"),
        "resistivity": ("resistivity_ohm_m", 100.0 + 4000.0 * blob, "ohm m"),
    }
    for field, values, _ in fields.values():
        mesh.cell_data[field] = values
    for name in ("sensitivity_doi_ip_index", "sensitivity_doi_dc_index"):
        mesh.cell_data[name] = np.where(centres[:, 2] > 850.0, 0.1, 0.9)
    mesh.save(scope / "IP_3D_Chargeability_Model_v01.vtu")
    for quantity, scope_name in (
        ("chargeability", "IP_3D"),
        ("conductivity", "IP_3D_Conductors"),
        ("resistivity", "IP_3D_Resistors"),
    ):
        _, values, unit = fields[quantity]
        bodies.write_scope_bodies(
            centres=centres,
            widths=np.full_like(centres, 25.0),
            quantities={quantity: values},
            output_dir=scope,
            scope=scope_name,
            cell=25.0,
            epsg=EPSG,
            terrain_of=lambda e, n: np.full(np.shape(e), 1010.0),
            absolute_levels_si=(20.0,) if quantity == "chargeability" else (),
            level_unit=unit,
            contour_scale=None if quantity == "chargeability" else {quantity: "log10"},
        )
    return run


#: The licence's own names in Mongolian, as a licence's scene settings give them.
TRANSLATIONS = {
    "mn": {
        "Area licence": "Талбайн тусгай зөвшөөрөл",
        "North": "Хойд хэсэг",
        "South": "Өмнөд хэсэг",
        "South map": "Өмнөд хэсгийн геологийн зураг",
        "Soil, Vanta": "Хөрс, Vanta",
    }
}


def test_the_view_in_mongolian_leaves_only_data_names_in_english(tmp_path):
    """Switched to Mongolian, a view of every kind of layer - magnetic and joint 3-D IP shells
    (chargeability, conductors and resistors), how certain the magnetic bodies are and where a
    magnetic and a chargeable body coincide, IP sections and lines, samples, zonation,
    historical holes with their logs, proposed holes classed and unclassed (a deposit-body hole
    among them), trenches, a geological
    map, sub-areas, and the bodies and maps of the deposit hypotheses - shows no
    English but its data names, in its tree, legends, labels, details, notes, tools, status bar
    and snapshot; the licence's names reach every heading, list and title they appear in."""

    from shapely.geometry import box

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from tests.helpers import deposit_runs
    from tests.helpers.coincidence import joint_ip_run, magnetic_run
    from tests.helpers.proposed import (
        drill_run,
        empty_drill_run,
        hole_value_run,
        with_body_hole,
        with_surveys,
        with_trenches,
    )
    from tests.helpers.zonation import zonation_run
    from tests.test_drill_pxrf_tracks import database_run
    from tests.test_interpretation_scene import _area_view
    from tests.test_ip_package import E0, EPSG, N0

    # Recent holes in the north with core pXRF tracks: on the scale, part below detection and
    # read only by an unconverted instrument.
    database = database_run(
        tmp_path / "database",
        holes={"DH1": (E0 + 100.0, N0 + 300.0), "DH2": (E0 + 300.0, N0 + 300.0)},
        epsg=EPSG,
    )
    # Proposed holes in the north: one run classed by a hole-value run, one unclassed, one that
    # designed no hole, and one that designed no hole but programme trenches and valued the
    # surveys that would settle its near miss, which the view leaves to the drill package.
    classed = drill_run(tmp_path / "drill-north", E0 + 150.0, N0 + 250.0, epsg=EPSG)
    unclassed = drill_run(tmp_path / "drill-east", E0 + 450.0, N0 + 250.0, epsg=EPSG, prefix="UH")
    # Beside the unclassed run's holes, a deposit-body hole through the ranked chargeable body.
    with_body_hole(unclassed, E0 + 380.0, N0 + 250.0, prefix="UH", body="IP3D-01")
    valued = hole_value_run(
        tmp_path / "hole-value",
        classed,
        {
            "TV01-0001": ("resource", 1),
            "TV01-0003": ("exploration", 2),
            "TV01-0004": ("exploration", 3),
        },
    )
    # A magnetic model with its sensitivity ensemble and a joint 3-D IP model in the south whose
    # bodies coincide, so the view draws a coincidence volume and how certain the magnetic
    # bodies are.
    ground = (E0 + 300.0, N0 - 275.0, 700.0)
    ensemble = magnetic_run(
        tmp_path / "mag-ensemble",
        ground,
        ((4, 8), (4, 8), (6, 9)),
        members=lambda index, values: [values * factor for factor in np.linspace(0.6, 1.4, 9)],
    )
    # The south's magnetic body and a chargeable body west of it ranked by a deposit-hypotheses
    # run, the chargeable one with a deposit model first, and a deposit-maps run over the licence.
    ranked = joint_ip_run(
        tmp_path / "joint-ranked",
        (E0 - 150.0, N0 - 275.0, 700.0),
        ((2, 13), (2, 13), (3, 9)),
        epsg=EPSG,
        graded=True,
    )
    hypotheses = deposit_runs.body_hypotheses_run(
        tmp_path / "hypotheses",
        deposit_runs.licence(
            tmp_path, {"porphyry_cu_mo": 0.25, "cu_au_skarn": 0.25, "barren_lithology": 0.5}
        ),
        magnetic_runs=[ensemble],
        ip_volume_runs=[ranked],
        areas=[("South", box(E0 - 200, N0 - 300, E0 + 700, N0 + 100))],
        levels={
            "IP3D-01": {
                "ip": ["chargeable_conductive"],
                "host_rock": ["felsic_intrusive"],
                "intrusion_proximity": ["inside"],
            },
            "G01-SCALAR-01": {"magnetic": ["direct"], "intrusion_proximity": ["remote"]},
        },
    )
    maps = deposit_runs.deposit_maps_run(
        tmp_path / "maps", (E0 - 200, N0 - 300, E0 + 700, N0 + 500), epsg=EPSG
    )
    facts, out = _area_view(
        tmp_path,
        areas=True,
        translations=TRANSLATIONS,
        more_magnetics=(ensemble,),
        drill_runs=[
            classed,
            unclassed,
            empty_drill_run(tmp_path / "drill-none", epsg=EPSG),
            with_surveys(
                with_trenches(
                    empty_drill_run(tmp_path / "drill-trenched", epsg=EPSG),
                    E0 + 200.0,
                    N0 + 380.0,
                    ("TR-01", "TR-SA01"),
                    ("target", "shared anomaly"),
                ),
                E0 + 300.0,
                N0 + 300.0,
            ),
        ],
        hole_value_runs=[valued],
        ip_volume_runs=[
            _joint_ip_run(tmp_path / "joint"),
            joint_ip_run(
                tmp_path / "joint-coincident", ground, ((7, 11), (4, 8), (6, 9)), epsg=EPSG
            ),
            ranked,
        ],
        zonation_run=zonation_run(tmp_path / "zonation"),
        database_run=database,
        deposit_hypotheses_run=hypotheses,
        deposit_maps_run=maps,
        collar_only=True,
    )
    assert facts["layers"]["historical_collars_without_depth"] == 1
    assert facts["layers"]["pxrf_tracks"]["offered"] == ["Cu"]
    assert facts["layers"]["coincidence_volumes"] == 1 and facts["layers"]["certainty_shells"]
    # The magnetic shells reach below their models' depth of investigation, so the switch that
    # draws those parts, their legend row and their details are swept too.
    assert facts["layers"]["shells_with_part_beyond_doi"]
    # Every deposit body opens shown; the checks switch every layer on before reading the page.
    assert facts["layers"]["deposit_bodies"] == facts["layers"]["deposit_bodies_shown"] == 2
    scene = read_scene_payload(out / facts["html"])
    assert {body["quantity"] for body in scene["bodies"]} >= {
        "susceptibility",
        "chargeability",
        "conductivity",
        "resistivity",
    }
    # Each shell names the part of the tree it is listed in: its survey's, the coincidence's own,
    # or its shell's for a certainty shell; a deposit-hypothesis body is listed as one.
    magnetic = {"susceptibility", "mvi_amplitude"}
    assert {
        (body["quantity"] in magnetic, body["quantity"] == "coincidence", body["category"])
        for body in scene["bodies"]
        if not body.get("deposit")
    } == {(True, False, "magnetics"), (False, False, "ip"), (False, True, "coincidence")}
    assert {item["category"] for item in scene["absent_shells"]} <= {"magnetics"}
    # Data names: the runs' ids, the lines', holes' and trenches' ids, the instruments and the
    # geological map's unit codes.
    runs = facts["runs"]
    data = {
        scene["run_id"],
        *(value for value in runs.values() if isinstance(value, str)),
        *(value for values in runs.values() if isinstance(values, list) for value in values),
        *(hole["id"] for hole in scene["drillholes"]),
        *facts["historical"]["trenches"],
        *(trench for item in facts["proposed_trenches"] for trench in item["drawn"]),
        *(volume["magnetic_body"]["id"] for volume in facts["coincidence"]["volumes"]),
        *(volume["chargeable_body"]["id"] for volume in facts["coincidence"]["volumes"]),
        *facts["coincidence"]["drawn"],
        *(item["target"].rpartition(" ")[2] for item in facts["deposit_hypotheses"]["ranks"]),
        "L1",
        "L2",
        "Bruker",
        "Vanta",
        "U01",
    }
    assert {
        hole["proposal"]["hole_class"] for hole in scene["drillholes"] if "proposal" in hole
    } == {
        "resource",
        "exploration",
        None,
    }
    result = _mongolian(tmp_path, out / facts["html"], data)
    assert "error" not in result, result
    assert result["leftovers"] == [], json.dumps(result["leftovers"], ensure_ascii=False, indent=1)
    assert result["sketched"] == 1
    # The licence's names in the toolbar's places, the tree's area groups and the inversions'
    # names, each of two runs that read alike under one level named with its run as well.
    assert result["goto"] == ["Талбайн тусгай зөвшөөрөл", "Хойд хэсэг", "Өмнөд хэсэг"]
    assert set(result["areas"]) == {"Хойд хэсэг", "Өмнөд хэсэг", "Тусгай зөвшөөрлийн хэмжээнд"}
    assert {
        "Өмнөд хэсэг — 3D ӨТ",
        "Өмнөд хэсэг — 3D ӨТ: дамжуулагч биетүүд",
        "Өмнөд хэсэг — 3D ӨТ: эсэргүүцэл ихтэй биетүүд",
        "Өмнөд хэсэг — явган соронзон хайгуул",
    } <= {heading.split(" · ")[0] for heading in result["headings"]}
    # Geophysics heads each method apart, and lists each shell under its own: the magnetic models
    # under Magnetics, the joint 3-D IP models under IP, their coincidence under its own heading,
    # and the deposit-hypothesis bodies in their own group outside Geophysics.
    assert result["methods"] == [
        ["layers-magnetics", "Соронзон хайгуул"],
        ["layers-ip", "Өдөөгдсөн туйлшрал (ӨТ)"],
        ["layers-coincidence", "Соронзон ба цэнэглэгдэх биетийн давхцал"],
    ]
    assert result["placed"] == [
        "coincidence:layers-coincidence",
        "deposit:layers-deposits",
        "ip:layers-ip",
        "magnetics:layers-magnetics",
    ]


def test_remote_sensing_in_mongolian_leaves_only_the_runs_own_labels(tmp_path):
    """The satellite and mineral-system layers in Mongolian: their groups, legends and notes are
    the dictionary's; the scenes', layers' and classes' names the runs record stay as they are."""

    from tests.test_interpretation_scene import _mineral_systems_run, _satellite_run, _spec

    spec = _spec(tmp_path)
    declared = json.loads(spec.read_text(encoding="utf-8"))
    declared["translations"] = {
        "mn": {
            "Test licence": "Туршилтын тусгай зөвшөөрөл",
            "Block": "Блок",
            "Porphyry Cu-Mo-Au": "Порфирын Cu-Mo-Au",
            "Silica": "Цахиурлаг",
        }
    }
    spec.write_text(json.dumps(declared), encoding="utf-8")
    from mining_pipeline.engine.workflows.interpretation_scene import execute

    facts = execute(
        spec,
        tmp_path / "out",
        satellite_run=_satellite_run(tmp_path / "satellite"),
        mineral_systems_run=_mineral_systems_run(tmp_path / "minerals"),
    )
    # The runs' own labels: their ids, the satellite scenes and layers and the provider's
    # classes, and the candidate area's id.
    data = {
        "out",
        "satellite",
        "minerals",
        "S2",
        "EMIT",
        "NaturalRGB",
        "Ferric",
        "MineralId",
        "Provider code 0",
        "Provider code 8",
        "RGB wavelengths",
        "um",
        "Categorical provider codes",
        "PORPHYRY-001",
    }
    result = _mongolian(tmp_path, tmp_path / "out" / facts["html"], data)
    assert "error" not in result, result
    assert result["leftovers"] == [], json.dumps(result["leftovers"], ensure_ascii=False, indent=1)


#: Where the viewer's scripts write words of their own: what they hand the dictionary (``say``,
#: ``format``), a details row's label, a table column's heading, a details title and the name a
#: lookup table gives a key (a quantity's, a log status's, a drape group's).
VIEWER_WORDS = (
    re.compile(r"\b(?:say|format)\(\s*(['\"])((?:(?!\1).)+)\1"),
    re.compile(r"\[\s*(['\"])([A-Z][^'\"]*)\1\s*,"),
    re.compile(r"\[\s*(['\"])[a-z_0-9]+\1\s*,\s*(['\"])([A-Z][^'\"]*)\2\s*\]"),
    re.compile(r"\b(?:title|subtitle)\s*:\s*(['\"])([^'\"]+)\1"),
    re.compile(r"\b[a-z_]+\s*:\s*(['\"])([A-Z][^'\"]*)\1"),
)


#: The keys the shortcuts dialog names as their caps print them, which a Mongolian keyboard
#: prints in Latin too.
KEY_NAMES = {"Home", "End", "Enter", "Esc"}


def test_every_word_the_viewer_writes_has_its_mongolian(tmp_path):
    """The words the viewer's scripts write themselves, including those only a local hole log,
    a lost graphics device or an unlocated record shows, which no licence fixture reaches, and
    the words, tooltips and names the page's own markup gives its controls, are each in the
    Mongolian dictionary."""

    node = require_node("the viewer's dictionary")
    words = sorted(
        {
            match.group(match.lastindex or 0)
            for source in sorted((SRC_PRODUCTS / "viewer").glob("scene_*.ts"))
            if source.name != "scene_i18n.ts"
            for pattern in VIEWER_WORDS
            for match in pattern.finditer(source.read_text(encoding="utf-8"))
        }
    )
    markup = (SRC_PRODUCTS / "scene_browser.py").read_text(encoding="utf-8")
    words = sorted({*words, *re.findall(r'data-(?:say|tip|label)="([^"]+)"', markup)} - KEY_NAMES)
    assert "Conductivity" in words and "Depth along hole" in words
    assert "Back to the opening view" in words and "North arrow" in words
    checks = f"""
const words={json.dumps(words, ensure_ascii=False)};
const english=words.map(word=>SceneI18n.format(word));SceneI18n.set('mn');
const missing=words.filter((word,i)=>SceneI18n.format(word)===english[i]&&SceneI18n.t(word)===word);
if(missing.length){{console.error(JSON.stringify(missing,null,1));process.exit(1);}}
"""
    run_node(
        node,
        tmp_path,
        viewer_scripts() + checks,
    )


def test_a_sentence_keeps_its_data_and_takes_the_licences_names(tmp_path):
    """A sentence the pipeline writes keeps the name or number it holds as recorded, unless the
    licence's translations name it; a label joined with ' · ' is read part by part; a one-letter
    data name is never read as a compass letter; and English is left as it is."""

    node = require_node("the viewer's dictionary")
    checks = r"""
const assert=require('node:assert/strict'),{t,format,letter}=SceneI18n;
SceneI18n.configure({translations:{mn:{'South':'Өмнөд хэсэг','Soil, Vanta':'Хөрс, Vanta'}}});SceneI18n.set('mn');
assert.equal(t('Surface samples: W'),'Гадаргын дээж: W');
assert.equal(t('Reduced to the pole (nT) · walking survey · mag-r1'),'Туйлд шилжүүлсэн орон (nT) · явган зураглал · mag-r1');
// A magnetic map's heading, its group told apart by its run, and its note with the cells left blank.
assert.equal(t('Licence-wide · merged flown and walking field'),'Тусгай зөвшөөрлийн хэмжээнд · агаарын ба явган зураглалын нэгтгэсэн орон');
assert.equal(t('South · merged field of the flown blocks · mag-r2'),'Өмнөд хэсэг · агаарын блокуудын нэгтгэсэн орон · mag-r2');
assert.equal(t('XV_Ground_Magnetic_tilt_derivative_v01.tif of run mag-r1, as the magnetics package draws it, between the cell centres.'),'mag-r1 ажиллагааны XV_Ground_Magnetic_tilt_derivative_v01.tif, соронзон багцын зурдагаар, нүдний төвүүдийн хооронд.');
assert.equal(t("XV_Magnetic_Merged_tilt_derivative_v01.tif of run mag-r1, as the magnetics package draws it, between the cell centres. Cells more than 394 m from any reading (2,935 ha of 12,012 ha) are left blank, as on the run's sheets; the GeoTIFF keeps their values."),
 'mag-r1 ажиллагааны XV_Magnetic_Merged_tilt_derivative_v01.tif, соронзон багцын зурдагаар, нүдний төвүүдийн хооронд. Аль ч уншилтаас 394 m-ээс хол нүднүүдийг (12,012 ha-гаас 2,935 ha) ажиллагааны зургуудын адил хоосон үлдээсэн; GeoTIFF файл тэдгээрийн утгыг хадгална.');
// The contours drawn between a grid's cell centres (the owner's decisions of 2 December 2026):
// a magnetic grid's outline named after its image, its two classes, and the deposit maps' and
// the zonation's outlines and classes.
assert.equal(t('walking survey · Residual total magnetic intensity (nT) · contours'),'явган зураглал · Үлдэгдэл бүрэн соронзон орон (nT) · контур');
assert.equal(t('contour every 20 nT'),'контур 20 nT тутамд');
assert.equal(t('index contour every 100 nT'),'тэргүүлэх контур 100 nT тутамд');
assert.equal(t('Porphyry Cu-Mo(-Au) stockwork · Bayes factor against barren ground, contours'),'Порфирын Cu-Mo(-Au) штокверк · Хүдэржилтгүй чулуулагтай харьцуулсан Байесийн фактор, контур');
assert.equal(t('Porphyry Cu-Mo(-Au) stockwork · relative weight, contours'),'Порфирын Cu-Mo(-Au) штокверк · харьцангуй жин, контур');
assert.equal(t('Deposit model ranked first, outlines'),'Нэгдүгээр эрэмбэтэй ордын загвар, хүрээ');
assert.equal(t('Bayes factor 3 against barren ground (positive evidence)'),'Хүдэржилтгүй чулуулагтай харьцуулсан Байесийн фактор 3 (эерэг нотолгоо)');
assert.equal(t('Bayes factor 150 against barren ground (very strong evidence)'),'Хүдэржилтгүй чулуулагтай харьцуулсан Байесийн фактор 150 (маш хүчтэй нотолгоо)');
assert.equal(t('relative weight 0.75'),'харьцангуй жин 0.75');
assert.equal(t('Soil, Vanta: Cu/Zn P50, contours'),'Хөрс, Vanta: Cu/Zn P50, контур');
assert.equal(t('Soil, Vanta: proximity index, contours'),'Хөрс, Vanta: эх үүсвэрт ойр байдлын индекс, контур');
assert.equal(t('P50 0.541 (median of the mapped cells)'),'P50 0.541 (зураглагдсан нүднүүдийн медиан)');
assert.equal(t('0.367 (90th percentile of the mapped cells)'),'0.367 (зураглагдсан нүднүүдийн 90-р перцентиль)');
assert.equal(t('0 (neither proximal nor distal)'),'0 (ойр ч биш, хол ч биш)');
assert.equal(t('probability 0.9'),'магадлал 0.9');
assert.equal(t('Soil, Vanta: proximity index'),'Хөрс, Vanta: эх үүсвэрт ойр байдлын индекс');
assert.equal(t('South · Geology'),'Өмнөд хэсэг · Геологи');
assert.equal(t('doi_dc_index at most 0.4'),'doi_dc_index ≤ 0.4');
assert.equal(format('top {0} m below ground',12),'орой газраас доош 12 m');
for(const code of ['N','S','E','W'])assert.equal(t(code),code);
assert.equal(letter('N'),'Х');
SceneI18n.set('en');
assert.equal(t('Conductivity'),'Conductivity');assert.equal(letter('N'),'N');
assert.equal(format('top {0} m below ground',12),'top 12 m below ground');
"""
    run_node(
        node,
        tmp_path,
        viewer_scripts() + checks,
    )


def test_a_shells_details_name_it_in_words_and_keep_its_model(tmp_path):
    """A shell's details are titled by its quantity and level, as the layer tree names it, in the
    page's language; the run's identifier of its model, which its recorded name carried, is a row
    of its own, behind More."""

    node = require_node("a shell's details")
    checks = r"""
const assert=require('node:assert/strict');
const body={name:'ip-3d: IP_3D_Conductors conductivity p90 (>= 10.9 mS/m)',scope:'ip-3d: IP_3D_Conductors',
 quantity:'conductivity',level:10.9,unit:'mS/m',percentile:90,parts:[{part:1}]};
let details=SceneInspection.bodyDetails(body,32649);
assert.equal(details.title,'Conductivity ≥ 10.9 mS/m (P90)');
assert.equal(Object.fromEntries(details.sections.find(s=>s.title==='Model and fit').rows).Model,'ip-3d: IP_3D_Conductors');
SceneI18n.set('mn');
details=SceneInspection.bodyDetails(body,32649,body.parts[0]);
assert.equal(details.title,'Цахилгаан дамжуулах чанар ≥ 10.9 mS/m (P90) · Хэсэг 1');
assert.equal(Object.fromEntries(details.rows).Type,'Цахилгаан дамжуулах чанар');
"""
    scripts = viewer_scripts("scene_inspection.js")
    run_node(node, tmp_path, scripts + checks)


def test_the_words_a_run_records_of_a_model_or_a_hole_read_in_mongolian(tmp_path):
    """A shell's details write its model's decision use, fit and depth-of-investigation state as
    its run records them, and a hole's details its position, elevation, path and survey basis.
    The words and the sentences the pipeline writes the same for every model or hole of a kind
    read in Mongolian; a run identifier inside one stays as recorded."""

    from mining_pipeline.core.ip import model_support
    from mining_pipeline.core.model_support import DECISION_ELIGIBLE, DIAGNOSTIC_ONLY
    from mining_pipeline.products import drill_database, historical_holes, proposed_holes

    node = require_node("the recorded words in Mongolian")
    eligible = f"DC and IP fits reached their target; {model_support._DOI_BASIS['computed_reference_pair']}"
    sentences = [
        DECISION_ELIGIBLE,
        DIAGNOSTIC_ONLY,
        "grid",
        "interpretation",
        "model_prediction",
        "observation",
        *(
            f"DC and IP fits reached their target; {model_support._DOI_BASIS[key]}"
            for key in ("computed", "computed_reference_pair", "computed_sensitivity")
        ),
        *(f"DC fit reached its target; {basis}" for basis in model_support._DC_DOI_BASIS.values()),
        proposed_holes.ELEVATION_BASIS,
        proposed_holes.TERRAIN_ELEVATION_BASIS,
        proposed_holes.PATH_BASIS,
        proposed_holes.SURVEY_RECORD,
        drill_database.COLLAR_SURVEY_RECORD,
        historical_holes.HISTORICAL_SURVEY,
        historical_holes.COLLAR_ONLY_RECORD,
    ]
    position = proposed_holes.POSITION_BASIS.format(run_id="nkh-drill-altan-jim-r1")
    checks = f"""
const assert=require('node:assert/strict');
SceneI18n.set('mn');
for(const sentence of {json.dumps(sentences)}){{const said=SceneI18n.t(sentence);
 assert.notEqual(said,sentence,sentence);
 assert.ok(!/[A-Za-z]{{4,}}/.test(said.replace('rl_m','')),said);}}
const position=SceneI18n.t({json.dumps(position)});
assert.ok(position.includes('nkh-drill-altan-jim-r1')&&position!=={json.dumps(position)},position);
const body={{name:'ip-3d: IP_3D chargeability p90',scope:'ip-3d: IP_3D',quantity:'chargeability',level:6.3,unit:'mV/V',
 percentile:90,parts:[{{part:1}}],decision_use:{json.dumps(DECISION_ELIGIBLE)},decision_basis:{json.dumps(eligible)}}};
const details=SceneInspection.bodyDetails(body,32649);
const rows=[...(details.rows||[]),...(details.sections||[]).flatMap(section=>section.rows||[])];
const row=label=>(rows.find(([key])=>key===label)||[])[1];
assert.equal(row('Decision use'),SceneI18n.t({json.dumps(DECISION_ELIGIBLE)}));
assert.equal(row('Decision basis'),SceneI18n.t({json.dumps(eligible)}));
"""
    run_node(node, tmp_path, viewer_scripts("scene_inspection.js") + checks)


def test_the_footnote_of_a_hole_or_trench_no_vehicle_reaches_reads_in_mongolian(tmp_path):
    """The footnote a run words for the asterisk after a hole or trench kept without an
    accessible site (``collar_sites.site_footnote``) reads in Mongolian with the run's limits in
    it, whichever limits the run recorded. The page sweep skips a details value its scene records
    word for word, so the dictionary is checked here."""

    from mining_pipeline.core.drilling.collar_sites import site_footnote

    node = require_node("the site footnote in Mongolian")
    reach = {"travel_grade_deg": 12.5, "side_slope_deg": 8.0}
    footnotes = [
        site_footnote({"maximum_terrain_slope_deg": 15.0, "reachability": reach}),
        site_footnote({"maximum_terrain_slope_deg": 17.5, "reachability": None}),
        site_footnote({"reachability": reach}, trench=True),
    ]
    checks = f"""
const assert=require('node:assert/strict');
SceneI18n.set('mn');
const limits=[['15','12.5','8'],['17.5'],['12.5','8']];
{json.dumps(footnotes)}.forEach((footnote,i)=>{{const said=SceneI18n.t(footnote);
 assert.notEqual(said,footnote,footnote);
 assert.ok(!/[A-Za-z]{{3,}}/.test(said),said);
 assert.ok(said.startsWith('* '),said);
 for(const limit of limits[i])assert.ok(said.includes(limit+'°'),said);}});
"""
    run_node(node, tmp_path, viewer_scripts("scene_inspection.js") + checks)


def test_a_deposit_body_hole_kept_beyond_its_limits_or_barren_first_says_so_in_both_languages(
    tmp_path,
):
    """The owner's decisions of 8 December 2026: a deposit-body hole kept though no design met
    every limit names, apart from what its collar breaks, each limit of the hole it breaks, with
    the footnote its run worded; a hole or trench through a body whose run ranks barren ground
    first says so in its body's details. Switched to Mongolian, each reads in Mongolian with its
    numbers and hole ids kept."""

    from mining_pipeline.core.drilling.body_holes import BARREN_FIRST_HOLE, BARREN_FIRST_TRENCH
    from mining_pipeline.core.drilling.collar_sites import LONGER, NO_RIG, WITHIN, site_footnote

    node = require_node("a kept or barren-first deposit-body hole in both languages")
    flag = "; ".join(["too steep", LONGER.format(300.0), NO_RIG, WITHIN.format(50.0, "TDDH-DB01")])
    footnote = site_footnote(
        {
            "maximum_terrain_slope_deg": 15.0,
            "maximum_length_m": 300.0,
            "minimum_separation_m": 50.0,
        },
        beyond=True,
    )
    body = {
        "target": "run IP3D-01", "body": "IP3D-01", "area": "Tsagaan Del", "rank": 3, "ranked": 9,
        "model": "m", "model_label": "Porphyry Cu-Mo", "bayes_factor": 4.5, "band": "barren",
        "flag": BARREN_FIRST_HOLE, "from_m": 180, "to_m": 230, "metres": 50, "crossing_share": 0.4,
        "crossed": [],
    }  # fmt: skip
    proposal = {
        "drill_run": "run", "value_run": None, "design_id": "DB02-0001", "region_id": "DB02",
        "candidate": "programme", "tier": "deposit body", "rank": 2, "drawn": 2,
        "rank_basis": "programme", "best": False, "hole_class": None, "intervals": [],
        "deposit_body": body, "site_flag": flag, "site_note": footnote, "terrain_slope_deg": 18.2,
    }  # fmt: skip
    trench = {"id": "TDTR-DB04", "run": "run", "design_id": "DB04-TR01", "region_id": "DB04",
              "ground_kind": "deposit body", "body_id": "IP3D-02", "body_model_label": "m",
              "body_bayes_factor": 3.4, "body_band": "barren", "body_flag": BARREN_FIRST_TRENCH,
              "body_m": 20, "families": []}  # fmt: skip
    checks = f"""
const assert=require('node:assert/strict');
const hole={{id:'TDDH-DB02',kind:'proposed',e:1,n:2,z:3,depth_m:320,azimuth_deg:40,dip_deg:-60,proposal:{json.dumps(proposal)}}};
const flat=details=>[...(details.rows||[]),...(details.sections||[]).flatMap(section=>section.rows||[])];
const row=(details,label)=>(flat(details).find(([key])=>key===label)||[])[1];
let details=SceneInspection.drillDetails(hole,32648);
assert.equal(details.title,'TDDH-DB02*');
assert.equal(row(details,'Site'),'Too steep for a rig');
assert.equal(row(details,"Beyond the hole's limits"),{json.dumps("; ".join(flag.split("; ")[1:]))});
assert.equal(row(details,'Note'),{json.dumps(footnote)});
assert.equal(row(details,'Flag'),{json.dumps(BARREN_FIRST_HOLE)});
const trench={json.dumps(trench)};
assert.equal(row(SceneInspection.proposedTrenchDetails(trench),'Flag'),{json.dumps(BARREN_FIRST_TRENCH)});
SceneI18n.set('mn');
details=SceneInspection.drillDetails(hole,32648);
const limits=row(details,"Beyond the hole's limits"),note=row(details,'Note'),flagged=row(details,'Flag');
for(const said of [limits,note,flagged,row(SceneInspection.proposedTrenchDetails(trench),'Flag')]){{
 assert.ok(said,said);
 assert.ok(!/[A-Za-z]{{4,}}/.test(said.replaceAll('TDDH-DB01','')),said);}}
assert.ok(limits.includes('300 m')&&limits.includes('50 m')&&limits.includes('TDDH-DB01'),limits);
assert.ok(note.startsWith('* ')&&note.includes('300 m')&&note.includes('50 m'),note);
assert.equal(SceneI18n.t('Flag'),'Тэмдэглэгээ');
assert.notEqual(SceneI18n.t("Beyond the hole's limits"),"Beyond the hole's limits");
assert.notEqual(SceneI18n.t('a drilled or context hole'),'a drilled or context hole');
"""
    run_node(node, tmp_path, viewer_scripts("scene_inspection.js") + checks)
