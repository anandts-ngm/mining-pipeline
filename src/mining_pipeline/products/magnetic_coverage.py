"""Portable red gap maps, GPS polygons and field coordinate sheets."""

from __future__ import annotations

import json
import textwrap
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from shapely.geometry import box

from mining_pipeline.products import pdf_map, qgis_project


def write_kmz(destination, gaps, points):
    ns = "http://www.opengis.net/kml/2.2"
    ET.register_namespace("", ns)

    def element(parent, name, text=None):
        child = ET.SubElement(parent, "{" + ns + "}" + name)
        if text is not None:
            child.text = str(text)
        return child

    root = ET.Element("{" + ns + "}kml")
    doc = element(root, "Document")
    element(doc, "name", "MagArrow survey gaps - red polygons")
    style = element(doc, "Style")
    style.set("id", "gap")
    poly = element(style, "PolyStyle")
    element(poly, "color", "800000ff")
    element(poly, "fill", 1)
    line = element(style, "LineStyle")
    element(line, "color", "ff0000ff")
    element(line, "width", 2)
    for row in gaps.to_crs(4326).itertuples():
        mark = element(doc, "Placemark")
        element(mark, "name", row.gap_id)
        element(mark, "styleUrl", "#gap")
        element(
            mark,
            "description",
            f"{row.area_ha:.2f} ha without accepted airborne line coverage. Interior reference: {row.latitude:.6f}, {row.longitude:.6f}. Ground-only support: {row.ground_coverage_ha:.2f} ha. Field gap: {row.field_gap}. Polygon boundary, not a flight mission.",
        )
        polygon = element(mark, "Polygon")
        element(polygon, "tessellate", 1)
        element(polygon, "altitudeMode", "clampToGround")
        for index, ring in enumerate([row.geometry.exterior, *row.geometry.interiors]):
            boundary = element(polygon, "outerBoundaryIs" if index == 0 else "innerBoundaryIs")
            linear = element(boundary, "LinearRing")
            element(linear, "coordinates", " ".join(f"{x:.9f},{y:.9f},0" for x, y in ring.coords))
    folder = element(doc, "Folder")
    element(folder, "name", "Field gap reference coordinates")
    for row in points[points.field_gap].to_crs(4326).itertuples():
        mark = element(folder, "Placemark")
        element(mark, "name", row.gap_id)
        point = element(mark, "Point")
        element(point, "altitudeMode", "clampToGround")
        element(point, "coordinates", f"{row.geometry.x:.9f},{row.geometry.y:.9f},0")
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("doc.kml", ET.tostring(root, encoding="utf-8", xml_declaration=True))


def _text(x, y, value, size=10):
    return (
        f"0.08 0.13 0.18 rg BT /F1 {size} Tf {x} {y} Td ({pdf_map._escape_text(str(value))}) Tj ET"
    )


def _paragraph(value, x, y, width=115, size=10):
    return [
        _text(x, y - i * (size + 4), s, size) for i, s in enumerate(textwrap.wrap(value, width))
    ]


def map_commands(frames, bounds, *, labels=True):
    frame = pdf_map.map_frame(bounds, map_left=48, map_bottom=100, map_width=746, map_height=395)
    commands = list(frame.open_commands())
    extent = box(*bounds)
    for name, colour, fill in [
        ("flight_gap", "1 0.55 0.55", True),
        ("ground_only_in_airborne_gap", "1 0.7 0.15", True),
        ("accepted_flight_line", "0.2 0.4 0.7", False),
        ("ground_survey_line", "0.1 0.6 0.5", False),
        ("survey_envelope", "0.15 0.25 0.25", False),
    ]:
        commands += [f"{colour} RG {colour} rg 0.6 w"]
        for geometry in frames[name].geometry:
            if geometry.intersects(extent):
                commands += frame.geometry_commands(geometry, fill=fill)
    if labels:
        occupied = []
        for row in frames["gap_reference_point"].itertuples():
            if not row.field_gap or not extent.covers(row.geometry):
                continue
            x, y = frame.transform(row.easting, row.northing)
            x, y, rect = pdf_map._label_position(
                x,
                y,
                row.gap_id,
                map_left=frame.map_left,
                map_bottom=frame.map_bottom,
                map_width=frame.map_width,
                map_height=frame.map_height,
                occupied=occupied,
            )
            if any(pdf_map._boxes_overlap(rect, other) for other in occupied):
                continue
            occupied.append(rect)
            commands += [
                f"1 1 1 rg {rect[0]} {rect[1]} {rect[2] - rect[0]} {rect[3] - rect[1]} re f",
                _text(x, y, row.gap_id, 8),
            ]
    return commands + frame.close_commands()


def write_pdf(output, frames, metadata):
    gaps = frames["flight_gap"]
    bounds = frames["survey_envelope"].total_bounds
    pages = []
    commands = [
        _text(48, 552, metadata["project"] + " | MagArrow gap-filling field map", 21),
        _text(
            48,
            525,
            f"Acquisitions through {metadata['source_dates'][-1]} | {metadata['field_gap_polygons']} field gaps | {metadata['airborne_gap_km2']:.2f} km2 without accepted airborne coverage",
            11,
        ),
    ]
    commands += map_commands(frames, bounds)
    commands += _paragraph(
        "Red: airborne gaps. Orange: ground-only coverage inside airborne gaps. Blue: accepted flights. Teal: ground survey. Labels identify interior reference coordinates, not flight waypoints. Outside the campaign envelope is not assessed.",
        48,
        67,
        width=135,
        size=9,
    )
    pages.append(pdf_map.PdfPage("\n".join(commands)))
    x0, y0, x1, y1 = bounds
    xm, ym = (x0 + x1) / 2, (y0 + y1) / 2
    for label, tile in [
        ("Northwest", (x0, ym, xm, y1)),
        ("Northeast", (xm, ym, x1, y1)),
        ("Southwest", (x0, y0, xm, ym)),
        ("Southeast", (xm, y0, x1, ym)),
    ]:
        if not gaps.intersects(box(*tile)).any():
            continue
        commands = [
            _text(48, 552, label + " | airborne gap detail", 21),
            _text(48, 526, f"EPSG:{metadata['epsg']} | WGS84 coordinates in register and KMZ", 11),
        ]
        commands += map_commands(frames, tile)
        commands += _paragraph(
            "Red areas are outside the accepted flight-line buffers. Small residual slivers remain in the full GeoPackage; the field register uses the stated area and width thresholds. Use polygon boundaries to plan coverage.",
            48,
            67,
            width=135,
            size=9,
        )
        pages.append(pdf_map.PdfPage("\n".join(commands)))
    field = gaps[gaps.field_gap]
    for start in range(0, len(field), 26):
        commands = [
            _text(
                48,
                552,
                "Field gap reference coordinates | WGS84 / UTM 49N"
                if metadata["epsg"] == 32649
                else f"Field gap reference coordinates | EPSG:{metadata['epsg']}",
                20,
            )
        ]
        columns = [
            (48, "Gap"),
            (127, "Area ha"),
            (209, "Easting"),
            (309, "Northing"),
            (417, "Latitude"),
            (518, "Longitude"),
            (627, "Empty width m"),
            (745, "Ground %"),
        ]
        commands += [_text(x, 517, label, 9) for x, label in columns]
        for i, row in enumerate(field.iloc[start : start + 26].itertuples()):
            values = [
                row.gap_id,
                f"{row.area_ha:.2f}",
                f"{row.easting:.1f}",
                f"{row.northing:.1f}",
                f"{row.latitude:.6f}",
                f"{row.longitude:.6f}",
                f"{row.maximum_empty_width_m:.0f}",
                f"{row.ground_coverage_fraction * 100:.0f}",
            ]
            commands += [
                _text(x, 492 - i * 15, value, 9)
                for (x, _), value in zip(columns, values, strict=True)
            ]
        commands += _paragraph(
            "Reference points lie inside each gap. Empty width is the largest inscribed-circle diameter; it is not average line spacing. Ground % is buffered walking-survey overlap. CSVs retain precision; KMZ and vertex CSV retain holes and boundary rings.",
            48,
            65,
            width=135,
            size=9,
        )
        pages.append(pdf_map.PdfPage("\n".join(commands)))
    commands = [_text(48, 552, "Coverage basis and source verification", 20)]
    y = 516
    notes = [
        f"All {metadata['source_hashes_verified']} consumed files match the processed campaign by SHA-256. {metadata['source_counts'].get('survey', 0)} MagArrow files; {metadata['source_counts'].get('base', 0)} base logs; {metadata['source_counts'].get('ground_survey', 0)} walking survey. {metadata['duplicates']} duplicate files were verified without rerecording them.",
        "Read but no accepted production line: " + ", ".join(metadata["airborne_qa_only_files"]),
        f"Coverage uses the campaign's {metadata['airborne_buffer_m']:g} m flight-line buffer. Field register: area >= {metadata['min_field_area_m2'] / 10000:g} ha and largest empty width >= {metadata['min_field_width_m']:g} m. Every residual gap remains available in All_Gap_Coordinates.csv and the GeoPackage.",
        *metadata["notes"],
        "No new inversion, live AI provider or external upload was used. Source_Audit.csv records file-level processing and duplicate status.",
    ]
    for note in notes:
        chunk = _paragraph(note, 48, y, width=121, size=10)
        if y - len(chunk) * 14 < 45:
            pages.append(pdf_map.PdfPage("\n".join(commands)))
            commands = [_text(48, 552, "Coverage notes", 20)]
            y = 516
            chunk = _paragraph(note, 48, y, width=121, size=10)
        commands += chunk
        y -= len(chunk) * 14 + 12
    pages.append(pdf_map.PdfPage("\n".join(commands)))
    return pdf_map.write_pdf_document(
        output / "MagArrow_Flight_Gaps.pdf",
        [
            pdf_map.PdfPage(p.content + "\n" + _text(740, 22, f"{i + 1} / {len(pages)}", 8))
            for i, p in enumerate(pages)
        ],
        page_width=842,
        page_height=595,
    )


def write_html(output, frames, metadata):
    data = {"metadata": metadata, "bounds": frames["survey_envelope"].total_bounds.tolist()}
    for name in (
        "flight_gap",
        "accepted_flight_line",
        "ground_only_in_airborne_gap",
        "ground_survey_line",
        "survey_envelope",
        "qa_only_acquisition_point",
    ):
        frame = frames[name].copy()
        frame.geometry = frame.geometry.simplify(1, preserve_topology=True)
        data[name] = json.loads(frame.to_json(drop_id=True))["features"]
    template = r"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>MagArrow flight gaps</title>
<style>*{box-sizing:border-box}body{margin:0;background:#f3f5f7;color:#163340;font:15px system-ui}header{background:#173747;color:white;padding:20px 28px}h1{margin:0}header a{color:#b6eeff;margin-right:20px}main{display:grid;grid-template-columns:minmax(450px,1fr) 350px;gap:16px;padding:16px}section,aside{background:white;padding:18px;border-radius:8px}svg{width:100%;height:72vh;background:#f8faf7;touch-action:none}.gap{fill:#ff0000;fill-opacity:.4;stroke:#d90000;stroke-width:1;vector-effect:non-scaling-stroke;cursor:pointer}.gap:hover,.chosen{fill-opacity:.7;stroke:#4b0000;stroke-width:3}.flight{fill:none;stroke:#315f95;stroke-width:1;vector-effect:non-scaling-stroke}.ground{fill:none;stroke:#098d6c;stroke-width:1;vector-effect:non-scaling-stroke}.groundarea{fill:#f9ae32;fill-opacity:.7;stroke:none;pointer-events:none}.envelope{fill:none;stroke:#254b43;stroke-width:1.5;vector-effect:non-scaling-stroke;pointer-events:none}.label{font:11px system-ui;fill:#44201c;paint-order:stroke;stroke:white;stroke-width:3px;stroke-linejoin:round;pointer-events:none}select,button{padding:7px;margin:0 10px 12px 0}dt{font-weight:600;margin-top:9px}dd{margin:0}small{color:#58717b}#panel{line-height:1.5}@media(max-width:850px){main{grid-template-columns:1fr}svg{height:60vh}}</style>
<header><h1 id="title"></h1><p id="summary"></p><a href="MagArrow_Flight_Gaps.pdf">Field maps PDF</a><a href="MagArrow_Flight_Gaps.qgz">QGIS project</a><a href="MagArrow_Flight_Gaps.kmz">Red gap polygons KMZ</a><a href="Field_Gap_Coordinates.csv">Field coordinates CSV</a></header>
<main><section><button id="reset">Full extent</button><select id="gap"><option value="">Select a gap</option></select><label><input type="checkbox" id="labels" checked> Labels</label><label><input type="checkbox" id="qa"> Rejected-file GPS</label><p>Red: no accepted airborne coverage | Orange: ground-only coverage | Blue: accepted flight lines | Purple: rejected-file GPS</p><svg id="map"></svg><small>Scroll to zoom, drag to pan, click a red gap for coordinates. Coverage is assessed inside the displayed survey envelope.</small></section><aside><h2>Gap coordinates</h2><div id="panel">Select a red polygon or gap ID.</div><hr><p>Coordinates are interior reference points and polygon boundaries, not executable drone flight paths. The CSV includes WGS84 latitude/longitude and UTM eastings/northings.</p><p id="basis"></p></aside></main>
<script id="data" type="application/json">__DATA__</script><script>
const D=JSON.parse(document.querySelector('#data').textContent),svg=document.querySelector('#map'),NS='http://www.w3.org/2000/svg';const el=(t,a)=>{const e=document.createElementNS(NS,t);Object.entries(a).forEach(([k,v])=>e.setAttribute(k,v));return e};
const path=g=>g.type==='Polygon'?g.coordinates.map(r=>'M'+r.map(p=>p[0]+','+(-p[1])).join('L')+'Z').join(' '):g.type==='MultiPolygon'?g.coordinates.map(c=>path({type:'Polygon',coordinates:c})).join(' '):g.type==='LineString'?'M'+g.coordinates.map(p=>p[0]+','+(-p[1])).join('L'):g.type==='MultiLineString'?g.coordinates.map(c=>path({type:'LineString',coordinates:c})).join(' '):'';
let view,active;const drawview=()=>{svg.setAttribute('viewBox',view.join(' '));document.querySelectorAll('.label').forEach(e=>e.setAttribute('transform',`translate(${e.dataset.x},${e.dataset.y}) scale(${view[2]/1000})`))};function bounds(b){const p=Math.max(b[2]-b[0],b[3]-b[1])*.03;view=[b[0]-p,-b[3]-p,b[2]-b[0]+2*p,b[3]-b[1]+2*p];drawview()}
document.querySelector('#title').textContent=D.metadata.project+' | MagArrow flight gaps';document.querySelector('#summary').textContent=`${D.metadata.field_gap_polygons} field gaps | ${D.metadata.airborne_gap_km2.toFixed(2)} km2 outside accepted airborne coverage | Data through ${D.metadata.source_dates.at(-1)}`;document.querySelector('#basis').textContent=`Coverage buffer: ${D.metadata.airborne_buffer_m} m. Field list: at least ${D.metadata.min_field_area_m2/10000} ha and ${D.metadata.min_field_width_m} m largest empty width. EPSG:${D.metadata.epsg}.`;
const nodes={};function choose(f,e){if(active)active.classList.remove('chosen');active=e;e.classList.add('chosen');const p=f.properties,panel=document.querySelector('#panel');panel.replaceChildren();const h=document.createElement('h3');h.textContent=p.gap_id;panel.append(h);const dl=document.createElement('dl');Object.entries({'Latitude, longitude':p.latitude.toFixed(6)+', '+p.longitude.toFixed(6),'Easting, northing':p.easting.toFixed(2)+', '+p.northing.toFixed(2),'Area':p.area_ha.toFixed(2)+' ha','Largest empty width':p.maximum_empty_width_m.toFixed(0)+' m','Ground-only coverage':(100*p.ground_coverage_fraction).toFixed(1)+'%','Rejected-file GPS records':p.qa_only_gps_records,'Field list':p.field_gap?'included':'small/narrow residual; retained in full register'}).forEach(([k,v])=>{const dt=document.createElement('dt'),dd=document.createElement('dd');dt.textContent=k;dd.textContent=v;dl.append(dt,dd)});panel.append(dl);document.querySelector('#gap').value=p.gap_id}
D.flight_gap.forEach(f=>{const e=el('path',{d:path(f.geometry),class:'gap','fill-rule':'evenodd'});svg.append(e);nodes[f.properties.gap_id]=e;e.onclick=()=>choose(f,e);const o=document.createElement('option');o.value=f.properties.gap_id;o.textContent=f.properties.gap_id+' | '+f.properties.area_ha.toFixed(2)+' ha';document.querySelector('#gap').append(o)});
for(const [key,cls] of [['ground_only_in_airborne_gap','groundarea'],['accepted_flight_line','flight'],['ground_survey_line','ground'],['survey_envelope','envelope']])D[key].forEach(f=>svg.append(el('path',{d:path(f.geometry),class:cls,'fill-rule':'evenodd'})));
const qa=el('g',{});qa.style.display='none';svg.append(qa);D.qa_only_acquisition_point.forEach(f=>{let [x,y]=f.geometry.coordinates;qa.append(el('circle',{cx:x,cy:-y,r:3,fill:'#861caf'}))});document.querySelector('#qa').onchange=e=>qa.style.display=e.target.checked?'':'none';
const labels=el('g',{});svg.append(labels);D.flight_gap.filter(f=>f.properties.field_gap).forEach(f=>{const p=f.properties,e=el('text',{class:'label','data-x':p.easting,'data-y':-p.northing});e.textContent=p.gap_id;labels.append(e)});bounds(D.bounds);document.querySelector('#labels').onchange=e=>labels.style.display=e.target.checked?'':'none';
document.querySelector('#gap').onchange=e=>{const f=D.flight_gap.find(f=>f.properties.gap_id===e.target.value);if(!f)return;choose(f,nodes[f.properties.gap_id]);const p=f.properties;bounds([p.west_easting-80,p.south_northing-80,p.east_easting+80,p.north_northing+80])};document.querySelector('#reset').onclick=()=>{bounds(D.bounds);document.querySelector('#gap').value=''};
svg.onwheel=e=>{e.preventDefault();const k=e.deltaY>0?1.15:1/1.15;view[0]-=view[2]*(k-1)/2;view[1]-=view[3]*(k-1)/2;view[2]*=k;view[3]*=k;drawview()};let drag;svg.onpointerdown=e=>{if(e.target.classList.contains('gap'))return;drag=[e.clientX,e.clientY,view.slice()];svg.setPointerCapture(e.pointerId)};svg.onpointermove=e=>{if(!drag)return;const r=svg.getBoundingClientRect(),scale=Math.min(r.width/drag[2][2],r.height/drag[2][3]);view[0]=drag[2][0]-(e.clientX-drag[0])/scale;view[1]=drag[2][1]-(e.clientY-drag[1])/scale;drawview()};svg.onpointerup=()=>drag=null;
</script></html>"""
    (output / "MagArrow_Flight_Gaps.html").write_text(
        template.replace("__DATA__", json.dumps(data).replace("<", "\\u003c")), encoding="utf-8"
    )


def write_delivery(output, frames, metadata):
    output = Path(output)
    package = output / "MagArrow_Flight_Gaps.gpkg"
    if package.exists():
        package.unlink()
    for name, frame in frames.items():
        if not frame.empty:
            frame.to_file(package, layer=name, driver="GPKG")
    gaps, points = frames["flight_gap"], frames["gap_reference_point"]
    gaps.to_crs(4326).to_file(
        output / "MagArrow_Flight_Gaps.geojson", driver="GeoJSON", RFC7946="YES"
    )
    write_kmz(output / "MagArrow_Flight_Gaps.kmz", gaps, points)
    specs = [
        (
            "Gap reference coordinates",
            "gap_reference_point",
            "Point",
            qgis_project.point_symbol("140,0,0,255", 1.8),
            "gap_id",
            '"field_gap" = 1',
            True,
        ),
        (
            "Recorded GPS - files with no accepted survey line",
            "qa_only_acquisition_point",
            "Point",
            qgis_project.point_symbol("130,20,175,255", 1.0),
            None,
            None,
            False,
        ),
        (
            "Ground-only within airborne gaps",
            "ground_only_in_airborne_gap",
            "Polygon",
            qgis_project.polygon_fill("255,175,25,160", "210,120,0,255", 0.2),
            None,
            None,
            True,
        ),
        (
            "MagArrow gaps - RED",
            "flight_gap",
            "Polygon",
            qgis_project.polygon_fill("255,0,0,105", "230,0,0,255", 0.3),
            None,
            None,
            True,
        ),
        (
            "Accepted MagArrow flight lines",
            "accepted_flight_line",
            "LineString",
            ("line", {"line_color": "45,90,155,255", "line_width": ".2"}),
            None,
            None,
            True,
        ),
        (
            "Walking magnetic survey lines",
            "ground_survey_line",
            "LineString",
            ("line", {"line_color": "0,150,110,255", "line_width": ".3"}),
            None,
            None,
            True,
        ),
        (
            "Survey envelope - scope only",
            "survey_envelope",
            "Polygon",
            qgis_project.polygon_outline("40,70,65,255", 0.4),
            None,
            None,
            True,
        ),
        (
            "Accepted airborne coverage",
            "airborne_coverage",
            "Polygon",
            qgis_project.polygon_fill("75,140,200,45", "60,110,155,100", 0.1),
            None,
            None,
            False,
        ),
    ]
    layers = [
        qgis_project.QgzLayer(
            name=name,
            source=f"{package.name}|layername={layer}",
            geometry=geometry,
            symbol=symbol,
            label_field=label,
            subset_string=subset,
            visible=visible,
            epsg=metadata["epsg"],
            group="Flight gap planning",
        )
        for name, layer, geometry, symbol, label, subset, visible in specs
        if not frames[layer].empty
    ]
    qgis_project.write_layered_qgz(
        output / "MagArrow_Flight_Gaps.qgz",
        title=metadata["project"] + " - MagArrow flight gaps",
        epsg=metadata["epsg"],
        layers=layers,
        initial_extent=qgis_project.QgzExtent(*frames["survey_envelope"].total_bounds),
    )
    write_pdf(output, frames, metadata)
    write_html(output, frames, metadata)
