"""Portable offline browser view of the scientific product scene."""

import json
import math
from pathlib import Path

import numpy as np

#: The viewer's JavaScript, compiled from the TypeScript beside it and committed, so rendering a
#: page never needs Node.
VIEWER = Path(__file__).parent / "viewer"

#: The order the page runs the scripts in. They are classic scripts sharing one global scope: each
#: defines a global (SceneI18n, SceneTools, ...) that the later ones use, and scene_page.js, last,
#: starts the page.
VIEWER_SCRIPTS = (
    "scene_i18n.js",
    "scene_tools.js",
    "scene_inspection.js",
    "scene_camera.js",
    "scene_transparency.js",
    "scene_shading.js",
    "scene_labels.js",
    "scene_minimap.js",
    "scene_drill_logs.js",
    "scene_asset_loader.js",
    "scene_site.js",
    "scene_page.js",
)

#: The scripts every page inlines, bound into the code identity of each run that renders one
#: (core/datasets/code_identity). That scan reads this literal without importing the module, so it
#: repeats the files of VIEWER_SCRIPTS, which alone gives their order; a test holds the two equal.
PROVENANCE_ASSETS = (
    "viewer/scene_i18n.js",
    "viewer/scene_tools.js",
    "viewer/scene_inspection.js",
    "viewer/scene_camera.js",
    "viewer/scene_transparency.js",
    "viewer/scene_shading.js",
    "viewer/scene_labels.js",
    "viewer/scene_minimap.js",
    "viewer/scene_drill_logs.js",
    "viewer/scene_asset_loader.js",
    "viewer/scene_site.js",
    "viewer/scene_page.js",
)


def _inlined_viewer() -> str:
    """The viewer scripts, in order, as one text the page inlines in a single script element.

    Inside that element the HTML parser ends the script at the first ``</script`` in any case, and
    ``<!--`` puts it in a state where a later ``<script`` can keep it from ending at all; either
    would cut the page where the script holds it, so a script holding one is refused.
    """

    scripts = []
    for name in VIEWER_SCRIPTS:
        text = (VIEWER / name).read_text(encoding="utf-8")
        folded = text.casefold()
        for marker in ("</script", "<!--"):
            if marker in folded:
                raise ValueError(
                    f"viewer/{name} holds {marker!r}, which would cut the page it is inlined in"
                )
        scripts.append(text)
    return "\n".join(scripts)


def _json_safe(value):
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, np.ndarray)):
        return [_json_safe(item) for item in value]
    if isinstance(value, np.generic):
        return _json_safe(value.item())
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, Path):
        return str(value)
    return value


def render_scene_html(scene: dict) -> str:
    """Render existing models with shared drill symbols and source-preserving logs."""
    from mining_pipeline.core.drilling.interval_logs import build_scene_logs
    from mining_pipeline.products.drill_style import drillhole_path, drillhole_style

    if scene.get("coordinate_mode") == "local_hole":
        if scene.get("epsg") is not None:
            raise ValueError("local hole view cannot declare a geospatial CRS")
        if not str(scene.get("coordinate_basis") or "").strip():
            raise ValueError("local hole view requires an explicit spatial assumption basis")
        if any(
            scene.get(key)
            for key in ("bodies", "geology", "terrain", "surfaces", "overlays", "boundary")
        ):
            raise ValueError(
                "local hole view cannot contain geospatial model, terrain or overlay inputs"
            )
        for hole in scene.get("drillholes", []):
            if (
                hole.get("coordinate_mode") != "local_hole"
                or not str(hole.get("path_basis") or "").strip()
            ):
                raise ValueError(
                    "local hole geometry requires its own explicit local spatial path basis"
                )
    payload = json.dumps(_json_safe(scene), allow_nan=False).replace("</", "<\\/")
    viewer = _inlined_viewer()
    logs_payload = build_scene_logs(scene)
    paths = {
        str(index): path
        for index, hole in enumerate(scene.get("drillholes", []))
        if (path := drillhole_path(hole)) is not None
    }
    logs_payload["paths"] = {index: path["points"] for index, path in paths.items()}
    logs_payload["path_basis"] = {index: path["path_basis"] for index, path in paths.items()}
    logs_payload["unlocated_hole_indices"] = [
        index for index in range(len(scene.get("drillholes", []))) if str(index) not in paths
    ]
    log_data = json.dumps(logs_payload, allow_nan=False).replace("<", "\\u003c")
    style_data = json.dumps(drillhole_style(scene), allow_nan=False).replace("<", "\\u003c")
    return (
        _SCENE_TEMPLATE.replace("__VIEWER_JS__", viewer)
        .replace("__DRILL_LOG_DATA__", log_data)
        .replace("__DRILLHOLE_STYLE__", style_data)
        .replace("__SCENE_JSON__", payload)
    )


_SCENE_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Geophysical inversion 3-D scene</title>
<style>
html,body{margin:0;height:100%;background:#101418;color:#e6e6e6;font:13px/1.4 system-ui,Segoe UI,Arial}
#c{display:block;width:100vw;height:100vh}
#toolbar{position:fixed;left:0;right:0;top:0;height:40px;display:flex;align-items:center;gap:10px;padding:0 12px;background:rgba(12,16,20,.94);border-bottom:1px solid rgba(255,255,255,.12);z-index:5;box-sizing:border-box;white-space:nowrap;overflow-x:auto}
#toolbar strong{font-size:14px;margin-right:6px}
#toolbar .group{display:flex;gap:2px;align-items:center}
#toolbar button,#toolbar select,#about button,#slice-panel button,#measure-panel button,#hud button{background:#1c2630;color:#e6e6e6;border:1px solid rgba(255,255,255,.2);border-radius:4px;padding:3px 8px;font:12px system-ui,Segoe UI,Arial;cursor:pointer}
#toolbar button[aria-pressed=true]{background:#2f5f86;border-color:#8dd8ff}
#toolbar button:hover,#hud button:hover{background:#2c3640}
#toolbar-title.switchable{cursor:pointer}
#toolbar #licence-switch{margin-left:-14px;padding:1px 6px;background:transparent;border-color:transparent;font-size:13px}
#toolbar #licence-switch:hover,#toolbar #licence-switch[aria-expanded=true]{background:#2c3640;border-color:rgba(255,255,255,.2)}
#licence-menu{position:fixed;top:40px;left:12px;min-width:200px;padding:4px 0;background:rgba(16,20,24,.97);border:1px solid rgba(255,255,255,.2);border-radius:0 0 6px 6px;box-shadow:0 6px 18px rgba(0,0,0,.45);z-index:7}
#licence-menu a{display:block;padding:6px 16px 6px 28px;color:#e6e6e6;text-decoration:none;white-space:nowrap;font-size:13px}
#licence-menu a:hover,#licence-menu a:focus{background:#2c3640;outline:none}
#licence-menu a[aria-current=page]{color:#8dd8ff;font-weight:600}#licence-menu a[aria-current=page]::before{content:'\2713';position:absolute;left:10px}
#documents-panel{position:fixed;top:40px;right:12px;width:min(440px,calc(100vw - 24px));max-height:calc(100vh - 100px);overflow:auto;padding:8px 0;background:rgba(16,20,24,.97);border:1px solid rgba(255,255,255,.2);border-radius:0 0 6px 6px;box-shadow:0 6px 18px rgba(0,0,0,.45);z-index:7;box-sizing:border-box}
#documents-panel:not([hidden]){display:flex;flex-direction:column}
#documents-panel h2{font-size:13px;margin:0 14px 6px}#documents-panel ul{list-style:none;margin:0;padding:0}
#documents-panel .tabs{display:flex;flex-wrap:wrap;gap:4px;margin:0 14px 6px}
#documents-panel [role=tab]{background:#1c2630;color:#e6e6e6;border:1px solid rgba(255,255,255,.2);border-radius:4px;padding:3px 8px;font:12px system-ui,Segoe UI,Arial;cursor:pointer}
#documents-panel [role=tab]:hover{background:#2c3640}#documents-panel [role=tab][aria-selected=true]{background:#2f5f86;border-color:#8dd8ff}
#documents-panel [role=tab] small{color:#9fb4c7}#documents-panel [role=tab][aria-selected=true] small{color:#e6e6e6}
#documents-panel [role=tabpanel]{min-height:0;overflow-y:auto}
#documents-panel a.document{display:flex;justify-content:space-between;gap:12px;padding:5px 14px;color:#e6e6e6;text-decoration:none;font-size:12px;overflow-wrap:anywhere}
#documents-panel a.document:hover,#documents-panel a.document:focus{background:#2c3640;outline:none}#documents-panel a.document small{color:#9fb4c7;white-space:nowrap}
#documents-panel a.all{display:block;margin:8px 14px 0;color:#8dd8ff;font-size:12px}
#hud{position:fixed;left:12px;top:52px;background:rgba(16,20,24,.9);padding:8px 12px;border-radius:6px;width:330px;max-height:calc(100vh - 100px);overflow-y:auto;box-sizing:border-box;overflow-wrap:anywhere}
#hud .layer-group>summary{font-size:13px}
#hud .row small,#legend small{opacity:.75}
#hud label.shell{display:block;margin:5px 0}#hud label.shell small{display:block;margin-left:42px}
#hud details.more{margin:2px 0 6px 22px;border:0;padding:0}#hud details.more>summary{font-weight:400;font-size:12px;opacity:.85}
#hud details.method-group{margin:6px 0 4px 6px}
#hud details.area-group{margin:4px 0 4px 8px;border-top:1px solid rgba(255,255,255,.1);padding-top:4px}#hud details.area-group>summary{font-size:12px}#hud details.area-group>summary>input{margin:0 4px 0 2px;vertical-align:middle}
#legend{position:fixed;right:14px;bottom:calc(118px + var(--minimap, 0px));background:rgba(16,20,24,.9);padding:6px 10px;border-radius:6px;max-width:300px;max-height:42vh;overflow:auto;font-size:11px;z-index:2;box-sizing:border-box}
#legend summary{cursor:pointer;font-weight:600;font-size:12px}
#legend .entry{margin:6px 0 0}
#legend .sw{display:inline-block;width:11px;height:11px;border-radius:2px;margin-right:5px;vertical-align:middle}
#legend:has(table.classes){max-width:min(480px,46vw)}#legend table.classes{border-collapse:collapse;margin:3px 0}#legend table.classes th,#legend table.classes td{padding:1px 4px 1px 0;text-align:left;font-weight:400;white-space:nowrap}#legend table.classes th{opacity:.8}
#compass{position:fixed;right:14px;bottom:40px;display:flex;flex-direction:column;align-items:flex-end;gap:4px;pointer-events:none;z-index:2;font:11px Consolas,monospace;color:#e6e6e6;text-shadow:0 0 3px #000}
#compass svg{width:44px;height:44px}
#scale-bar{height:6px;border:1px solid #e6e6e6;border-top:0;background:linear-gradient(to right,#e6e6e6 50%,transparent 50%)}
#slice-panel,#measure-panel{position:fixed;left:50%;transform:translateX(-50%);top:48px;background:rgba(16,20,24,.94);padding:8px 12px;border-radius:6px;z-index:4;font-size:12px;min-width:320px}
#slice-panel label,#measure-panel label{display:flex;justify-content:space-between;gap:8px;margin:3px 0}
#measure-panel dl{display:grid;grid-template-columns:140px 1fr;gap:2px 10px;margin:6px 0}#measure-panel dt{color:#9fb4c7}#measure-panel dd{margin:0;font-family:Consolas,monospace}
#about{max-width:720px;max-height:80vh;background:#141a20;color:#e6e6e6;border:1px solid rgba(255,255,255,.25);border-radius:8px;padding:14px 18px;font:13px/1.45 system-ui,Segoe UI,Arial}
#about::backdrop{background:rgba(0,0,0,.5)}#about h2{font-size:15px;margin:0 0 8px}#about .grpnote{font-size:12px;margin:0 0 6px}
#hud h1{font-size:14px;margin:0 0 6px}
#hud label{display:block;margin:4px 0}
#hud .row{display:flex;gap:8px;align-items:center}
#hud .row>label{min-width:0;max-width:100%}
#hud select{min-width:0;max-width:100%}
#hud input[type=range]{width:150px}
#hud .sw{display:inline-block;width:12px;height:12px;border-radius:2px;margin-right:6px;vertical-align:middle}
#hud .grp{margin:10px 0 2px;font-weight:600;border-top:1px solid rgba(255,255,255,.2);padding-top:6px}
#hud .grpnote{font-size:11px;opacity:.85;margin:0 0 4px}
#hud details{margin-top:8px;border-top:1px solid rgba(255,255,255,.2);padding-top:6px}
#hud summary{cursor:pointer;font-weight:600}
#hud summary:focus-visible{outline:2px solid #8dd8ff;outline-offset:3px}
#hud details .grpnote{margin-top:6px;overflow-wrap:anywhere}
#coords{position:fixed;left:0;right:0;bottom:0;height:28px;line-height:28px;background:rgba(12,16,20,.94);border-top:1px solid rgba(255,255,255,.12);padding:0 12px;font-family:Consolas,monospace;font-size:12px;z-index:5;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#labels{position:fixed;inset:0;pointer-events:none;overflow:hidden;z-index:1}
#labels div{position:absolute;transform:translate(-50%,-50%);white-space:nowrap;font:500 11px/1.25 system-ui,'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif;font-variant-numeric:tabular-nums;color:#eef2f6;text-shadow:0 0 1px rgba(9,12,16,.95),0 0 3px rgba(9,12,16,.85),0 0 6px rgba(9,12,16,.5)}
#labels .tick{color:#b9c6d3;font-size:10px;font-weight:400}
#labels .tick.floor{color:#e8c6a3}
#labels .area{font-size:13px;font-weight:650;letter-spacing:.02em;color:#fff}
#labels .deposit{font-size:11.5px;font-weight:600;color:#fff2de}
#labels .deposit::before{content:'';display:inline-block;width:7px;height:7px;margin-right:5px;border-radius:50%;vertical-align:1px;background:var(--swatch,#e0a0c0);box-shadow:0 0 0 1px rgba(9,12,16,.85)}
#labels .line{color:#e4d3ff;font-size:10.5px}
#labels .feature{color:#d4dce5;font-size:10px;font-weight:400}
#labels .depth{color:#ffe08a}
#labels .strike{color:#8ef0a4}
#labels .hole{color:#f6b5f0;cursor:help}
#labels .hole.proposed{color:#d8fffb}
#labels .hole.proposed.best{font-weight:700;font-size:12px}
#labels .track{color:#f2f2f2;font-size:10px;transform:translate(-50%,-140%)}
#labels .ground{color:#cfe6ff}
#labels .measure{color:#d7ff5a;font-weight:600}
#labels [data-inspect]{pointer-events:auto;cursor:pointer}
#feature-inspector{font:12px/1.4 system-ui,Segoe UI,Arial}
#feature-inspector .inspection-header{position:sticky;top:-8px;background:#141a20;margin:-8px -10px 8px;padding:8px 10px;z-index:2;border-bottom:1px solid rgba(255,255,255,.15)}
#feature-inspector .inspection-header h2{margin-right:60px}
#feature-inspector button{position:absolute;right:10px;top:8px;cursor:pointer;background:transparent;color:#e6e6e6;border:1px solid rgba(255,255,255,.2);border-radius:4px;padding:3px 9px;font:inherit}
#feature-inspector dl{display:grid;grid-template-columns:110px 1fr;gap:4px 12px;margin:8px 0 12px}
#feature-inspector dt{color:#9fb4c7}#feature-inspector dd{margin:0;overflow-wrap:anywhere}
#feature-inspector details{border-top:1px solid rgba(255,255,255,.15);margin-top:8px;padding-top:6px}#feature-inspector summary{cursor:pointer;font-weight:600}
#feature-inspector .inspection-table{overflow:auto;max-height:340px;margin-top:6px}
#feature-inspector table{width:max-content;min-width:100%}#panel #feature-inspector th,#panel #feature-inspector td{text-align:left;vertical-align:top;white-space:nowrap;overflow-wrap:normal;min-width:84px}
#panel #feature-inspector td.description{font:12px/1.5 system-ui,Segoe UI,Arial;white-space:normal;overflow-wrap:break-word;min-width:280px;max-width:420px}
#panel #feature-inspector td[data-field=source],#panel #feature-inspector td[data-field=source_locator],#panel #feature-inspector td[data-field=source_sha256],#panel #feature-inspector td[data-field=depth_basis]{white-space:normal;overflow-wrap:anywhere;min-width:220px;max-width:300px}
#panel #feature-inspector td[data-field=notes]{white-space:normal;overflow-wrap:anywhere;min-width:220px;max-width:320px}
#panel #feature-inspector td[data-field=notes] details{border:0;margin:0;padding:0;width:280px}#panel #feature-inspector td[data-field=notes] details div{white-space:pre-wrap;margin-top:6px}
#panel{position:fixed;right:12px;top:52px;background:rgba(16,20,24,.94);padding:8px 10px;border-radius:6px;width:min(560px,calc(100vw - 48px));max-height:calc(100vh - 100px);overflow:auto;z-index:3;box-sizing:border-box}
#hud{z-index:3}
#panel tbody tr.tgt td{background:rgba(255,140,90,.16)}
#panel h2{font-size:12px;margin:0 0 6px;font-weight:600}
#panel table{border-collapse:collapse;font-size:11px;font-family:Consolas,monospace}
#panel th,#panel td{padding:2px 6px;text-align:right;border-bottom:1px solid rgba(255,255,255,.08)}
#panel th{color:#9fb4c7;font-weight:600;position:sticky;top:0;background:#141a20}
#panel td.l,#panel th.l{text-align:left}
#panel tr.sel td{background:rgba(255,224,138,.14)}
#panel .sw{display:inline-block;width:9px;height:9px;border-radius:2px;margin-right:5px}
#panel a{color:#8dd8ff}
#panel .note{color:#9fb4c7;margin-top:6px;font-size:11px;max-width:44em;font-family:system-ui,Segoe UI,Arial}
#warn{position:fixed;left:12px;bottom:40px;background:rgba(120,30,30,.9);padding:8px 10px;border-radius:6px;max-width:420px}
#isolation{position:fixed;left:50%;transform:translateX(-50%);bottom:38px;background:rgba(16,20,24,.94);border:1px solid rgba(141,216,255,.5);padding:5px 10px;border-radius:6px;z-index:4;font-size:12px;max-width:70vw;gap:10px;align-items:center}#isolation:not([hidden]){display:flex}
#context-menu{position:fixed;z-index:8;background:rgba(16,20,24,.97);border:1px solid rgba(255,255,255,.25);border-radius:6px;padding:4px;min-width:150px;max-width:280px;box-shadow:0 6px 18px rgba(0,0,0,.45);flex-direction:column;gap:3px}#context-menu:not([hidden]){display:flex}
#context-menu .name{font-size:11px;opacity:.8;padding:2px 4px;overflow-wrap:anywhere}
#isolation button,#context-menu button{background:#1c2630;color:#e6e6e6;border:1px solid rgba(255,255,255,.2);border-radius:4px;padding:3px 8px;font:12px system-ui,Segoe UI,Arial;cursor:pointer;text-align:left}#isolation button:hover,#context-menu button:hover{background:#2c3640}
#feature-inspector .actions{margin:-2px 0 8px}#feature-inspector .actions button{position:static;margin-right:6px}
#legend .entry.ghost{opacity:.45}
#minimap{position:fixed;right:14px;bottom:118px;background:rgba(16,20,24,.9);padding:4px 6px 6px;border-radius:6px;z-index:2;font-size:11px}
#minimap .minimap-header{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:3px;font-weight:600}
#minimap button{background:#1c2630;color:#e6e6e6;border:1px solid rgba(255,255,255,.2);border-radius:4px;padding:0 7px;font:12px/16px system-ui,Segoe UI,Arial;cursor:pointer}#minimap button:hover{background:#2c3640}
#minimap canvas:not([hidden]){display:block;cursor:crosshair}
</style></head><body>
<canvas id="c"></canvas>
<div id="toolbar" role="toolbar"><strong id="toolbar-title"></strong><button type="button" id="licence-switch" hidden aria-haspopup="menu" aria-expanded="false" aria-controls="licence-menu" data-tip="Change licence">&#9662;</button>
<label class="group"><span data-say="Go to">Go to</span> <select id="goto"></select></label>
<span class="group"><button type="button" data-view="plan" data-say="Plan" data-tip="Plan view, north up">Plan</button><button type="button" data-view="n" data-letter="N" data-tip="Look north">N</button><button type="button" data-view="s" data-letter="S" data-tip="Look south">S</button><button type="button" data-view="e" data-letter="E" data-tip="Look east">E</button><button type="button" data-view="w" data-letter="W" data-tip="Look west">W</button><button type="button" data-view="oblique" data-say="3-D" data-tip="Oblique view">3-D</button><button type="button" id="view-reset" data-say="Reset" data-tip="Back to the opening view (R)">Reset</button></span>
<span class="group"><button type="button" id="tool-slice" aria-pressed="false" data-say="Slice">Slice</button><button type="button" id="tool-measure" aria-pressed="false" data-say="Measure">Measure</button><button type="button" id="tool-snapshot" data-say="Snapshot" data-tip="Save the view as a PNG image with its title, scale and north arrow">Snapshot</button></span>
<span class="group"><button type="button" data-language="en" aria-pressed="true">EN</button><button type="button" data-language="mn" aria-pressed="false">MN</button></span>
<span class="group"><button type="button" id="documents-open" hidden aria-haspopup="dialog" aria-expanded="false" aria-controls="documents-panel" data-say="Documents" data-tip="The licence's QGIS project to download and its reports to read">Documents</button><button type="button" id="about-open" data-say="About">About</button><button id="toggle" type="button">Hide panels</button></span></div>
<div id="licence-menu" role="menu" hidden></div><div id="documents-panel" role="dialog" aria-labelledby="documents-heading" hidden></div>
<div id="hud"></div><div id="panel"></div><div id="labels"></div>
<div id="minimap"></div>
<div id="legend"><details><summary data-say="Legend">Legend</summary><div id="legend-body"></div></details></div>
<div id="compass"><svg viewBox="-22 -22 44 44" aria-label="North arrow"><circle r="20" fill="rgba(16,20,24,.7)" stroke="rgba(255,255,255,.35)"/><g id="north-arrow"><path d="M0,-17 L6,4 L0,0 L-6,4 Z" fill="#e6e6e6"/><text y="15" text-anchor="middle" fill="#e6e6e6" font-size="9" data-letter="N">N</text></g></svg><div id="scale-bar"></div><div id="scale-text"></div></div>
<div id="coords"></div>
<div id="slice-panel" hidden></div><div id="measure-panel" hidden></div>
<div id="isolation" role="status" hidden></div><div id="context-menu" role="menu" hidden></div>
<dialog id="about"></dialog><div id="warn" hidden></div>
<script id="scene" type="application/json">__SCENE_JSON__</script>
<script id="drill-log-data" type="application/json">__DRILL_LOG_DATA__</script>
<script id="drillhole-style" type="application/json">__DRILLHOLE_STYLE__</script>
<script>
__VIEWER_JS__</script></body></html>
"""
