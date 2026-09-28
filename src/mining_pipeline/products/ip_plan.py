"""Portable field maps, interactive line selection and QGIS for a proposed IP programme."""

from __future__ import annotations

import json
import math
import textwrap
from pathlib import Path

from mining_pipeline.products import pdf_map, qgis_project


def _text(x, y, value, size=10):
    return (
        f"0.08 0.13 0.18 rg BT /F1 {size} Tf {x} {y} Td ({pdf_map._escape_text(str(value))}) Tj ET"
    )


def _paragraph(value, x, y, width=110, size=10):
    rows = textwrap.wrap(str(value), width=width) or [""]
    return [_text(x, y - i * (size + 4), row, size) for i, row in enumerate(rows)]


def _assay_label(value):
    return f"{value:g} ppm" if math.isfinite(value) else "no numeric result"


def _map(
    boundary, targets, samples, lines, magnetic, *, bounds, bottom=110, height=370, labels=True
):
    frame = pdf_map.map_frame(
        bounds, map_left=48, map_bottom=bottom, map_width=746, map_height=height
    )
    commands = list(frame.open_commands())
    for geometries, colour, width in [
        (boundary.geometry, (0.3, 0.4, 0.4), 1),
        (targets.geometry, (0.72, 0.57, 0.12), 1),
        (magnetic.geometry, (0.54, 0.4, 0.7), 0.6),
        (samples.geometry, (0.6, 0.65, 0.7), 0.4),
    ]:
        commands.append(
            f"{' '.join(map(str, colour))} RG {' '.join(map(str, colour))} rg {width} w"
        )
        for geometry in geometries:
            commands += pdf_map._geometry_commands(geometry, frame.transform, fill=False)
    occupied = []
    for line in lines.itertuples():
        commands.append(
            {"TRAVERSE": "0.8 0.12 0.12 RG 0.8 w", "CONSOLIDATED": "0.55 0.05 0.65 RG 1.2 w"}.get(
                line.role, "0.0 0.48 0.62 RG 1 w"
            )
        )
        commands += pdf_map._geometry_commands(line.geometry, frame.transform, fill=False)
        if labels:
            for fraction in (0.12, 0.88, 0.35, 0.65):
                point = line.geometry.interpolate(fraction, normalized=True)
                x, y = frame.transform(point.x, point.y)
                x, y, bounds = pdf_map._label_position(
                    x,
                    y,
                    line.line_id,
                    map_left=frame.map_left,
                    map_bottom=frame.map_bottom,
                    map_width=frame.map_width,
                    map_height=frame.map_height,
                    occupied=occupied,
                )
                if any(pdf_map._boxes_overlap(bounds, other) for other in occupied):
                    continue
                occupied.append(bounds)
                commands.append(
                    f"1 1 1 rg {bounds[0]} {bounds[1]} {bounds[2] - bounds[0]} {bounds[3] - bounds[1]} re f"
                )
                commands.append(_text(x, y, line.line_id, 7))
                break
    commands += frame.close_commands()
    return commands


def _pdf(output, *, lines, stations, targets, samples, magnetic, boundary, metadata, evidence=None):
    pages = []
    selected = targets[targets.selected]
    title = metadata["project"] + " - IP survey programme"
    commands = [
        _text(48, 552, title, 21),
        _text(
            48,
            525,
            f"{len(lines)} planned lines | {metadata['line_km']:.2f} line-km | {len(selected)} supported targets | EPSG:{metadata['epsg']}",
            12,
        ),
    ]
    commands += _map(
        boundary, selected, samples, lines, magnetic, bounds=boundary.total_bounds, labels=False
    )
    commands += _paragraph(
        "Red: proposed traverses. Blue: cross-lines. Gold: target hypotheses. Purple: magnetic footprints. Grey: laboratory sample locations. Proposed IP geometry is not measured chargeability.",
        48,
        70,
    )
    pages.append(pdf_map.PdfPage("\n".join(commands)))
    settings = metadata["settings"]
    commands = [_text(48, 550, "Acquisition design and interpretation limits", 20)]
    bullets = [
        f"Set out in EPSG:{metadata['epsg']}. CSVs include WGS84 longitude/latitude, grid and true azimuths. Lengths and station spacing are horizontal grid metres; terrain lengths are separate estimates.",
        f"Nominal line spacing {settings['line_spacing_m']:g} m, electrode spacing {settings['electrode_spacing_m']:g} m. Dipole-dipole lengths: {', '.join(str(v * settings['electrode_spacing_m']) for v in settings['dipole_multiples'])} m; n=1..{settings['maximum_n']}. {settings['reciprocal_fraction']:.0%} reciprocal checks are added to the forward schedule.",
        "Use the ABMN schedule as an acquisition plan, not as an instrument upload file. Record measured electrode XYZ, current, primary voltage, stack errors, complete decay windows/timings, contact resistance and repeats. No voltage or chargeability is fabricated.",
        "As a reference, a=50/100 m and n=6 give homogeneous-earth median sensitivity depths of approximately 87/173 m (Loke, Table 2). These are scale indicators, not a guaranteed depth of investigation; pilot signal levels and inversion sensitivity determine usable depth.",
        "Lines cross a supplied geological trend or the target polygon's long axis. The latter is a geometry proxy, not measured strike. Cross-lines test orientation and off-line structure. Use 3-D topographic inversion for non-2-D targets; cross-line resolution is limited by line spacing.",
        f"Design shoulders are {settings['shoulder_m']:g} m on each side. The largest scheduled spread is {(settings['maximum_n'] + 2) * max(settings['dipole_multiples']) * settings['electrode_spacing_m']:g} m. Boundary-limited lines carry reduced shoulder/deep-aperture flags; do not extrapolate full depth beneath their edges.",
        f"Ground DEM elevations exist at {metadata['terrain_station_coverage_fraction']:.1%} of stations. Blank elevations remain unknown. DEM heights, local slopes, access and cable routes require field surveying; aircraft-altitude terrain was not used.",
        "Priority orders bedrock metal support, magnetic hypotheses, stream reconnaissance, then other geochemistry. Counts within each tier are not discovery probabilities. Stream samples can represent upstream sources; rare-metal anomalies alone do not establish chargeable sulphides.",
    ]
    y = 510
    for value in bullets:
        chunk = _paragraph(value, 48, y, width=123, size=10)
        commands += chunk
        y -= len(chunk) * 14 + 11
    pages.append(pdf_map.PdfPage("\n".join(commands)))
    for target in selected.itertuples():
        relevant = lines[lines.intersects(target.geometry)]
        if relevant.empty:
            continue
        bounds = relevant.total_bounds
        commands = [
            _text(
                48,
                552,
                textwrap.shorten(
                    f"{target.target_id} | Priority {target.priority} | {target.name}",
                    width=92,
                    placeholder="...",
                ),
                13,
            )
        ]
        commands += _paragraph(target.purpose, 48, 528, width=125, size=10)
        commands += _map(
            boundary,
            selected[selected.target_id == target.target_id],
            samples,
            relevant,
            magnetic,
            bounds=bounds,
            bottom=140,
            height=335,
        )
        commands += _paragraph(
            f"Evidence: {target.bedrock_metal_samples} bedrock metal-anomaly samples; {target.sediment_metal_samples} sediment metal-anomaly samples; {target.magnetic_bodies} magnetic footprints. Maximum numeric assays: Cu {_assay_label(target.max_cu_ppm)}; Au {_assay_label(target.max_au_ppm)}.",
            48,
            98,
            width=124,
        )
        commands += _paragraph(
            (
                "Crossing lines: " + ", ".join(relevant.line_id) + "."
                if len(relevant) <= 14
                else f"{len(relevant)} crossing lines; complete line IDs are in IP_Target_Coverage.csv."
            )
            + " See the coordinate register and IP_Electrodes.csv for set-out.",
            48,
            53,
            width=125,
            size=9,
        )
        pages.append(pdf_map.PdfPage("\n".join(commands)))
    records = list(lines.itertuples())
    for start in range(0, len(records), 29):
        commands = [
            _text(48, 552, f"Line coordinate register | EPSG:{metadata['epsg']} | metres", 19)
        ]
        columns = [
            (48, "Line"),
            (107, "Target"),
            (210, "Start E"),
            (297, "Start N"),
            (391, "End E"),
            (478, "End N"),
            (573, "Length"),
            (646, "Grid az."),
            (713, "Stations"),
        ]
        commands += [_text(x, 520, label, 9) for x, label in columns]
        for i, row in enumerate(records[start : start + 29]):
            values = [
                row.line_id,
                row.target_id,
                f"{row.start_easting:.1f}",
                f"{row.start_northing:.1f}",
                f"{row.end_easting:.1f}",
                f"{row.end_northing:.1f}",
                f"{row.length_m:.0f}",
                f"{row.grid_azimuth_deg:.1f}",
                str(row.stations),
            ]
            commands += [
                _text(x, 495 - 14 * i, value, 8)
                for (x, _), value in zip(columns, values, strict=True)
            ]
        commands += _paragraph(
            "Rounded map coordinates are for reading. CSV/GeoPackage coordinates retain precision. CROSS_LINE and boundary-limited/deep-aperture flags are in IP_Lines.csv. Electrode elevations remain blank where no ground DEM exists.",
            48,
            58,
            width=135,
            size=9,
        )
        pages.append(pdf_map.PdfPage("\n".join(commands)))
    commands = [_text(48, 550, "Sources, unresolved inputs and use", 20)]
    y = 515
    for value in metadata["gaps"] + metadata["notes"]:
        chunk = _paragraph(value, 48, y, width=124, size=10)
        commands += chunk
        y -= len(chunk) * 14 + 10
    for reference in metadata["references"]:
        if y < 100:
            pages.append(pdf_map.PdfPage("\n".join(commands)))
            commands = [_text(48, 550, "References and source provenance", 20)]
            y = 515
        chunk = _paragraph(reference["title"] + " - " + reference["url"], 48, y, width=123, size=8)
        commands += chunk
        y -= len(chunk) * 12 + 10
    if y < 100:
        pages.append(pdf_map.PdfPage("\n".join(commands)))
        commands = [_text(48, 550, "Source provenance", 20)]
        y = 515
    commands += _paragraph(
        "Source file hashes and settings are recorded in IP_Plan.json. Delivery is local; no live AI provider, inversion solver or external upload was used to generate this survey design.",
        48,
        y,
        width=123,
        size=9,
    )
    pages.append(pdf_map.PdfPage("\n".join(commands)))
    if evidence:
        from mining_pipeline.products.geological_mapping import report_pages

        pages.extend(report_pages(evidence, boundary))
    numbered = [
        pdf_map.PdfPage(
            page.content + "\n" + _text(740, 22, f"{i + 1} / {len(pages)}", 8), images=page.images
        )
        for i, page in enumerate(pages)
    ]
    return pdf_map.write_pdf_document(
        output / "IP_Survey_Plan.pdf", numbered, page_width=842, page_height=595
    )


def _html(output, lines, targets, samples, boundary, metadata, evidence=None):
    from shapely.geometry import mapping

    def features(frame):
        value = json.loads(frame.to_json(drop_id=True))
        return value["features"]

    data = {
        "lines": features(lines),
        "targets": features(targets),
        "samples": features(
            samples[["sample_id", "ip_metal_anomaly", "bedrock_sample", "geometry"]]
        ),
        "boundary": mapping(boundary.geometry.union_all()),
        "bounds": boundary.total_bounds.tolist(),
        "summary": {
            k: metadata[k] for k in ("project", "epsg", "line_count", "line_km", "targets_selected")
        },
    }
    data["rasters"] = []
    data["alterations"] = []
    data["consolidated"] = None
    data["geology"] = []
    if evidence:
        from mining_pipeline.products.geological_mapping import interactive_layers
        from mining_pipeline.products.ip_evidence import previews

        data["rasters"] = previews(evidence)
        data["geology"] = interactive_layers(evidence["frames"])
        consolidated = evidence["frames"].get("consolidated_ip_line")
        if consolidated is not None:
            data["lines"] += features(consolidated)
            data["consolidated"] = evidence["metadata"]["consolidated"]
        alterations = evidence["frames"].get("alteration_hypothesis")
        if alterations is not None:
            data["alterations"] = features(alterations)
    template = r"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>IP survey plan</title><style>
*{box-sizing:border-box}body{margin:0;background:#f3f5f7;color:#142c39;font:15px system-ui}header{padding:20px 28px;background:#123344;color:white}h1{margin:0 0 6px;font-size:25px}header a{color:#a5e7ff;margin-right:18px}main{display:grid;grid-template-columns:minmax(500px,1fr) 370px;gap:16px;padding:16px}section,aside{background:white;border-radius:10px;padding:18px}svg{width:100%;height:72vh;background:#f5f6ed;touch-action:none;cursor:grab}.line{fill:none;stroke:#d02730;stroke-width:2;vector-effect:non-scaling-stroke;cursor:pointer}.cross{stroke:#087e98}.consolidated{stroke:#8d1aaa;stroke-width:3}.alteration{fill:#e88820;fill-opacity:.18;stroke:#d07711;stroke-width:1;vector-effect:non-scaling-stroke}.line:hover,.chosen{stroke:#111;stroke-width:5}.target{fill:#ebc762;fill-opacity:.15;stroke:#b98d20;stroke-width:1;vector-effect:non-scaling-stroke}.boundary{fill:none;stroke:#536e5e;stroke-width:2;vector-effect:non-scaling-stroke}.sample{fill:#77818b}.anomaly{fill:#b55821}button,select{padding:7px;margin:0 8px 10px 0}dt{font-weight:600;margin-top:10px}dd{margin:0;overflow-wrap:anywhere}small{color:#536574}#panel{line-height:1.45}.legend{font-size:13px;margin-bottom:12px}@media(max-width:900px){main{grid-template-columns:1fr}svg{height:60vh}}</style>
<header><h1 id="title"></h1><p id="summary"></p><a href="IP_Survey_Plan.pdf">Field report</a><a href="IP_Survey_Plan.qgz">QGIS project</a><a href="IP_Lines.csv">Line coordinates</a><a href="IP_Electrodes.csv">Electrode stations</a><a href="IP_ABMN_Schedule.csv">ABMN schedule</a></header>
<main><section><button id="reset">Full extent</button><select id="background"><option value="">No raster background</option></select><select id="line-mode"><option value="grid">Full survey grid</option><option value="consolidated">Multi-target lines</option><option value="both">Both line sets</option><option value="none">Hide IP lines</option></select><select id="target"><option value="">All targets</option></select><label><input id="samples" type="checkbox" checked> Samples</label><details id="geology-controls"><summary>Geological layers and legend</summary><label><input id="unified-geology" type="checkbox"> Unified geological map - all four themes</label><div id="geology-options"></div><p>Click a geological polygon or field point for source attributes. Satellite colours are interpretations; they do not establish ore or formation age.</p></details><p id="raster-legend" class="legend"></p><p class="legend">Purple: multi-target lines  |  Orange: spectral hypotheses  |  Red: traverses  |  Blue: cross-lines  |  Gold: target hypotheses  |  Brown dots: metal anomalies</p><svg id="map" aria-label="Interactive IP line map"></svg><small>Scroll to zoom; drag to pan; click a line for start/end coordinates. All lines are proposals, not acquired IP measurements.</small></section><aside><h2>Line details</h2><p id="evidence-link"></p><div id="panel">Select a line on the map.</div><hr><p>Grid metres in the stated projected CRS. Ground DEM heights are estimates; blank heights need field measurement. No reliable chargeability depth or detection probability is implied.</p><p>Pilot signal and contact resistance determine the usable electrode schedule. See the field report for design settings and assumptions.</p></aside></main>
<script id="data" type="application/json">__DATA__</script><script>
const D=JSON.parse(document.querySelector('#data').textContent),svg=document.querySelector('#map'),NS='http://www.w3.org/2000/svg';
const el=(t,a)=>{let e=document.createElementNS(NS,t);Object.entries(a).forEach(([k,v])=>e.setAttribute(k,v));return e};
__MAP_SCRIPT__
const path=MapInteraction.geometryPath;
let view;function bounds(b){const m=Math.max(b[2]-b[0],b[3]-b[1])*.04;view=[b[0]-m,-b[3]-m,b[2]-b[0]+2*m,b[3]-b[1]+2*m];drawview()}function drawview(){svg.setAttribute('viewBox',view.join(' '))}bounds(D.bounds);
document.querySelector('#title').textContent=D.summary.project+' | IP survey programme';document.querySelector('#summary').textContent=`${D.summary.line_count} lines  |  ${D.summary.line_km.toFixed(2)} km  |  ${D.summary.targets_selected} supported targets  |  EPSG:${D.summary.epsg}`;
const bg=el('g',{});svg.append(bg);D.rasters.forEach((r,i)=>{const o=document.createElement('option');o.value=i;o.textContent=r.name;document.querySelector('#background').append(o)});document.querySelector('#background').onchange=e=>{bg.replaceChildren();document.querySelector('#raster-legend').textContent='';if(e.target.value==='')return;let r=D.rasters[+e.target.value],[x0,y0,x1,y1]=r.bounds;bg.append(el('image',{x:x0,y:-y1,width:x1-x0,height:y1-y0,href:r.uri,opacity:.9}));document.querySelector('#raster-legend').textContent=r.name+(r.legend?Object.values(r.legend).map(c=>' | '+c.label).join(''):r.kind==='rgb'?' | False colour; separate 2-98 percentile band stretches':(' | '+r.minimum.toPrecision(3)+' to '+r.maximum.toPrecision(3)+' '+r.units+' | Blue = low, red = high'))+' | Blank = unavailable/screened';};D.alterations.filter(f=>!D.geology.length&&f.properties.within_licence).forEach(f=>svg.append(el('path',{d:path(f.geometry),class:'alteration'})));

const geoControls=document.querySelector('#geology-options'),unifiedControl=document.querySelector('#unified-geology'),geologyViews=new Map();
function updateUnified(){const state=MapInteraction.unifiedState(D.geology,id=>geologyViews.get(id).check.checked);unifiedControl.checked=state.checked;unifiedControl.indeterminate=state.indeterminate;}
function showGeology(id,visible){const item=geologyViews.get(id);item.check.checked=visible;item.group.style.display=visible?'':'none';}
unifiedControl.onchange=()=>{MapInteraction.setUnified(D.geology,unifiedControl.checked,showGeology);updateUnified();};
document.querySelector('#geology-controls').hidden=!D.geology.length;
D.geology.forEach(layer=>{const group=el('g',{'data-geology':layer.id});svg.append(group);group.style.display=layer.visible?'':'none';const row=document.createElement('div'),label=document.createElement('label'),check=document.createElement('input');check.type='checkbox';check.checked=layer.visible;check.dataset.layer=layer.id;geologyViews.set(layer.id,{group,check});check.onchange=()=>{showGeology(layer.id,check.checked);updateUnified();};label.append(check,document.createTextNode(' '+layer.name));row.append(label);geoControls.append(row);const colours=new Map();layer.features.forEach(f=>{let colour=f.properties.colour||layer.colour;if(colours.size<8&&f.properties.interpretation)colours.set(colour,f.properties.interpretation.split(' | ')[0]);let e;if(f.geometry.type==='Point'){const [x,y]=f.geometry.coordinates;e=el('circle',{cx:x,cy:-y,r:30,fill:colour,stroke:'white','stroke-width':.5,'vector-effect':'non-scaling-stroke'});}else{e=el('path',{d:path(f.geometry),fill:layer.geometry==='Polygon'?colour:'none','fill-rule':'evenodd','fill-opacity':layer.id==='geological_mapping'||layer.id==='aster_lithology'?.85:.45,stroke:layer.geometry==='Polygon'?'none':colour,'stroke-width':1.1,'vector-effect':'non-scaling-stroke'});}e.classList.add('geology-feature');e.style.cursor='pointer';e.onclick=()=>{const panel=document.querySelector('#panel');panel.replaceChildren();const title=document.createElement('h3');title.textContent=layer.name;panel.append(title);const dl=document.createElement('dl');Object.entries(f.properties).filter(([k,v])=>v!==null&&v!==''&&k!=='colour').forEach(([k,v])=>{const dt=document.createElement('dt'),dd=document.createElement('dd');dt.textContent=k.replaceAll('_',' ');dd.textContent=String(v);dl.append(dt,dd)});panel.append(dl)};group.append(e)});colours.forEach((name,colour)=>{const entry=document.createElement('span');entry.style.cssText='display:inline-block;margin:3px 12px 5px 20px;font-size:12px';const swatch=document.createElement('span');swatch.style.cssText='display:inline-block;width:12px;height:12px;margin-right:5px;background:'+colour;entry.append(swatch,document.createTextNode(name));row.append(entry)});});

updateUnified();
svg.append(el('path',{d:path(D.boundary),class:'boundary'}));D.targets.forEach(f=>{svg.append(el('path',{d:path(f.geometry),class:'target'}));if(f.properties.selected){const o=document.createElement('option');o.value=f.properties.target_id;o.textContent=f.properties.target_id+' - '+f.properties.name;document.querySelector('#target').append(o)}});
const dots=el('g',{});svg.append(dots);D.samples.forEach(f=>{let [x,y]=f.geometry.coordinates;dots.append(el('circle',{cx:x,cy:-y,r:12,class:f.properties.ip_metal_anomaly?'anomaly':'sample'}))});
let active;D.lines.forEach(f=>{const e=el('path',{d:path(f.geometry),class:'line '+(f.properties.role==='CONSOLIDATED'?'consolidated':f.properties.role==='CROSS_LINE'?'cross':''),'data-role':f.properties.role});svg.append(e);e.onclick=()=>{if(active)active.classList.remove('chosen');active=e;e.classList.add('chosen');const p=f.properties,panel=document.querySelector('#panel');panel.replaceChildren();const title=document.createElement('h3');title.textContent=p.line_id+' / '+p.target_id;panel.append(title);const dl=document.createElement('dl');Object.entries({'Role':p.role,'Targets crossed':p.target_count??'see target coverage register','Distinct ground areas':p.distinct_ground_areas??'see target coverage register','ASTER areas crossed':p.alteration_areas_crossed??'see evidence map','Start E, N':p.start_easting.toFixed(2)+', '+p.start_northing.toFixed(2),'End E, N':p.end_easting.toFixed(2)+', '+p.end_northing.toFixed(2),'Start lat, lon':p.start_latitude.toFixed(6)+', '+p.start_longitude.toFixed(6),'End lat, lon':p.end_latitude.toFixed(6)+', '+p.end_longitude.toFixed(6),'Length':p.length_m.toFixed(0)+' m','Grid / true azimuth':p.grid_azimuth_deg.toFixed(1)+' / '+p.true_azimuth_deg.toFixed(1)+' deg','Electrode stations':p.stations,'Orientation basis':p.orientation_basis,'Minimum target shoulder':p.minimum_target_shoulder_m.toFixed(0)+' m','Largest aperture across target':p.deep_aperture_at_target?'available geometrically':'limited at target edge','DEM coverage':(100*p.terrain_coverage_fraction).toFixed(1)+'%'}).forEach(([k,v])=>{let dt=document.createElement('dt'),dd=document.createElement('dd');dt.textContent=k;dd.textContent=v;dl.append(dt,dd)});panel.append(dl)}});
document.querySelector('#line-mode').onchange=e=>document.querySelectorAll('.line').forEach(l=>l.style.display=e.target.value==='both'||e.target.value!=='none'&&(e.target.value==='consolidated')===(l.dataset.role==='CONSOLIDATED')?'':'none');if(D.consolidated){document.querySelector('#line-mode').value='consolidated';document.querySelector('#line-mode').dispatchEvent(new Event('change'));let a=document.createElement('a');a.href='IP_Evidence_And_Consolidated_Lines.pdf';a.textContent='Evidence atlas and consolidated coordinates';document.querySelector('#evidence-link').append(a);const c=document.createElement('a');c.href='IP_Consolidated_Lines.csv';c.textContent='Multi-target line coordinates (CSV)';document.querySelector('header').append(c);document.querySelector('#summary').textContent+=` | Alternative: ${D.consolidated.line_count} multi-target lines / ${D.consolidated.line_km.toFixed(2)} km`;let tilt=D.rasters.findIndex(r=>r.units==='degrees');if(tilt>=0&&!D.geology.length){document.querySelector('#background').value=tilt;document.querySelector('#background').dispatchEvent(new Event('change'));}}
document.querySelector('#samples').onchange=e=>dots.style.display=e.target.checked?'':'none';document.querySelector('#reset').onclick=()=>{bounds(D.bounds);document.querySelector('#target').value=''};
function coords(g){if(g.type==='Polygon')return g.coordinates.flat();if(g.type==='MultiPolygon')return g.coordinates.flat(2);return g.coordinates}
document.querySelector('#target').onchange=e=>{const f=D.targets.find(f=>f.properties.target_id===e.target.value);if(!f){bounds(D.bounds);return}let ps=coords(f.geometry);bounds([Math.min(...ps.map(p=>p[0]))-500,Math.min(...ps.map(p=>p[1]))-500,Math.max(...ps.map(p=>p[0]))+500,Math.max(...ps.map(p=>p[1]))+500])};
svg.onwheel=e=>{e.preventDefault();const k=e.deltaY>0?1.15:1/1.15;view[0]-=view[2]*(k-1)/2;view[1]-=view[3]*(k-1)/2;view[2]*=k;view[3]*=k;drawview()};MapInteraction.enablePan(svg,()=>view,value=>{view=value;drawview();});
</script></html>"""
    (output / "IP_Survey_Plan.html").write_text(
        template.replace(
            "__MAP_SCRIPT__",
            Path(__file__).with_name("map_interaction.js").read_text(encoding="utf-8"),
        ).replace("__DATA__", json.dumps(data).replace("<", "\\u003c")),
        encoding="utf-8",
    )


def write_delivery(
    output,
    *,
    lines,
    stations,
    targets,
    samples,
    magnetic,
    boundary,
    metadata,
    terrain_path=None,
    hypotheses=None,
    evidence=None,
):
    from mining_pipeline.core.output_profile import OutputProfile

    technical = (
        OutputProfile(metadata.get("output_profile", "essentials")) == OutputProfile.TECHNICAL
    )
    output = Path(output)
    package = output / "IP_Survey_Plan.gpkg"
    # Only this writer's package is replaced; upstream interpretation products are read-only.
    if package.exists():
        package.unlink()
    frames = [
        ("planned_ip_line", lines),
        ("planned_electrode", stations),
        ("target_assessment", targets),
        ("laboratory_sample", samples),
        ("magnetic_context", magnetic),
        ("licence_boundary", boundary),
    ]
    if hypotheses is not None:
        frames.append(("original_target_hypothesis", hypotheses))
    if evidence:
        frames.extend(evidence["frames"].items())
    for layer, frame in frames:
        if not frame.empty:
            frame.to_file(package, layer=layer, driver="GPKG")
    layers = []

    def vector(name, layer, geometry, color, visible=True, labels=None, subset=None):
        if not technical:
            if layer in {
                "planned_electrode",
                "consolidated_electrode",
                "original_target_hypothesis",
                "analysis_boundary",
            }:
                return
            if (
                layer == "alteration_hypothesis"
                and evidence
                and "aster_alteration" in evidence["frames"]
            ):
                return
        kind = {"LineString": "line", "Point": "marker", "Polygon": "fill"}[geometry]
        props = (
            {"line_color": color, "line_width": "0.55"}
            if kind == "line"
            else (
                {"color": color, "size": "1.5"}
                if kind == "marker"
                else {"color": "0,0,0,0", "outline_color": color, "outline_width": "0.4"}
            )
        )
        layers.append(
            qgis_project.QgzLayer(
                name=name,
                source=f"{package.name}|layername={layer}",
                geometry=geometry,
                symbol=(kind, props),
                group="IP survey plan",
                visible=visible,
                label_field=labels,
                subset_string=subset,
                epsg=metadata["epsg"],
            )
        )

    if evidence:
        if "consolidated_ip_line" in evidence["frames"]:
            vector(
                "IP consolidated multi-target traverses - alternative",
                "consolidated_ip_line",
                "LineString",
                "140,20,170,255",
                labels="line_id",
            )
            vector(
                "Consolidated electrodes",
                "consolidated_electrode",
                "Point",
                "140,20,170,255",
                visible=False,
                labels="station_id",
            )
        if (
            "alteration_hypothesis" in evidence["frames"]
            and not evidence["frames"]["alteration_hypothesis"].empty
        ):
            vector(
                "ASTER coincident spectral response - alteration hypotheses",
                "alteration_hypothesis",
                "Polygon",
                "230,110,10,255",
                labels="alteration_id",
                subset='"within_licence" = 1',
            )
            vector(
                "ASTER spectral hypotheses - full buffer context",
                "alteration_hypothesis",
                "Polygon",
                "230,110,10,255",
                visible=False,
                labels="alteration_id",
            )
        if "analysis_boundary" in evidence["frames"]:
            vector(
                "ASTER analysis boundary - supplied 5 km buffer",
                "analysis_boundary",
                "Polygon",
                "90,90,90,255",
                visible=False,
            )
    vector(
        "IP traverses - proposed",
        "planned_ip_line",
        "LineString",
        "205,35,45,255",
        labels="line_id",
        subset="\"role\" = 'TRAVERSE'",
        visible=not bool(evidence),
    )
    vector(
        "IP cross-lines - proposed",
        "planned_ip_line",
        "LineString",
        "0,125,155,255",
        labels="line_id",
        subset="\"role\" = 'CROSS_LINE'",
        visible=not bool(evidence),
    )
    vector(
        f"Electrodes - {metadata['settings']['electrode_spacing_m']:g} m set-out grid",
        "planned_electrode",
        "Point",
        "25,45,55,255",
        visible=False,
        labels="station_id",
    )
    vector(
        "Bedrock metal-anomaly samples",
        "laboratory_sample",
        "Point",
        "175,95,25,255",
        subset='"ip_metal_anomaly" = 1 AND "bedrock_sample" = 1',
    )
    vector(
        "All laboratory samples",
        "laboratory_sample",
        "Point",
        "120,130,140,255",
        visible=False,
        labels="sample_id",
    )
    vector(
        "Target hypotheses - support in attributes",
        "target_assessment",
        "Polygon",
        "190,150,30,255",
        labels="target_id",
        subset='"selected" = 1',
    )
    if hypotheses is not None:
        vector(
            "Original target outlines - context",
            "original_target_hypothesis",
            "Polygon",
            "165,160,120,255",
            visible=False,
            labels="target_id",
        )
    if not magnetic.empty:
        points = magnetic.geom_type.isin(["Point", "MultiPoint"]).all()
        vector(
            "Magnetic anomaly picks - measured field context"
            if points
            else "Magnetic footprints - hypothesis context",
            "magnetic_context",
            "Point" if points else "Polygon",
            "145,95,180,255",
        )
    vector("Licence boundary", "licence_boundary", "Polygon", "45,90,65,255")
    if evidence:
        from mining_pipeline.products.geological_mapping import qgis_layers

        layers.extend(qgis_layers(package, evidence["frames"], metadata["epsg"]))
        for item in evidence["rasters"]:
            if not technical and item.get("units") != "degrees":
                continue
            layers.append(
                qgis_project.QgzLayer(
                    name=item["name"],
                    source=Path(item["path"]).relative_to(output).as_posix(),
                    geometry="Raster",
                    provider="gdal",
                    group=item["group"],
                    visible=item.get("visible", False),
                    epsg=metadata["epsg"],
                    raster_style=qgis_project.RasterStyle(kind="rgb")
                    if item.get("kind") == "rgb"
                    else qgis_project.pseudocolor_style(
                        item["minimum"],
                        item["maximum"],
                        ramp="diverging" if item["units"] == "degrees" else "spectral",
                        continuous_legend=True,
                    ),
                )
            )
    bounds = boundary.total_bounds
    qgis_project.write_layered_qgz(
        output / "IP_Survey_Plan.qgz",
        title=metadata["project"] + " - proposed IP survey",
        epsg=metadata["epsg"],
        layers=layers,
        initial_extent=qgis_project.QgzExtent(*bounds),
    )
    _pdf(
        output,
        lines=lines,
        stations=stations,
        targets=targets,
        samples=samples,
        magnetic=magnetic,
        boundary=boundary,
        metadata=metadata,
        evidence=evidence,
    )
    _html(output, lines, targets, samples, boundary, metadata, evidence=evidence)
    if evidence:
        from mining_pipeline.products.ip_evidence import write_atlas

        write_atlas(
            output,
            evidence,
            boundary=boundary,
            targets=targets,
            samples=samples,
            magnetic=magnetic,
            metadata=metadata,
        )
