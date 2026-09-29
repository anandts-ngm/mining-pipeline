"use strict";
(() => {
  const data = JSON.parse(document.getElementById("core-data").textContent);
  const el = id => document.getElementById(id);
  let index = 0, rows = data.annotations.rows, rectangle = null, first = null, editing = null, dirty = false;
  const fields = ["box", "row", "from", "to", "reference", "notes"];
  const geology = ['lithology','weathering','alteration','veins','visible_minerals','fractures','logged_by'];
  function message(text, error = false) { el("message").textContent = text; el("message").className = error ? "error" : ""; }
  function shape(rect, selected) {
    const node = document.createElementNS("http://www.w3.org/2000/svg", "rect");
    const [x0, y0, x1, y1] = rect;
    for (const [key, value] of Object.entries({x:x0*1000,y:y0*1000,width:(x1-x0)*1000,height:(y1-y0)*1000,fill:"none",stroke:selected?"#ffbd51":"#5adee0","stroke-width":3,"vector-effect":"non-scaling-stroke"})) node.setAttribute(key, String(value));
    return node;
  }
  function draw() {
    el("overlay").replaceChildren();
    for (const row of rows.filter(r => r.photo_id === data.photos[index].photo_id)) el("overlay").append(shape(row.rectangle, false));
    if (rectangle) el("overlay").append(shape(rectangle, true));
  }
  function reset() { rectangle = null; first = null; editing = null; [...fields,...geology].forEach(f => el(f).value = ""); el("direction").value = "unknown"; message(""); draw(); }
  function edit(row) {
    editing = row.annotation_id; rectangle = row.rectangle.slice(); first = null;
    for (const [field, key] of Object.entries({box:"box_id",row:"row_id",from:"from_m",to:"to_m",reference:"depth_record",notes:"notes",direction:"direction"})) el(field).value = row[key] ?? "";
    for(const field of geology)el(field).value=row[field]||'';
    message("Editing selected row."); draw();
  }
  function list() {
    el("rows").replaceChildren();
    for (const row of rows.filter(r => r.photo_id === data.photos[index].photo_id)) {
      const card = document.createElement("div"); card.className = "row-card";
      const label = document.createElement("div"); label.textContent = `${row.box_id || "Tray unassigned"} / ${row.row_id || "Row"} · ${row.from_m === null ? "Depth unassigned" : `${row.from_m}–${row.to_m} m`}`;
      const select = document.createElement("button"); select.textContent = "Edit"; select.onclick = () => edit(row);
      const remove = document.createElement("button"); remove.textContent = "Remove"; remove.onclick = () => { rows = rows.filter(r => r.annotation_id !== row.annotation_id); dirty = true; reset(); list(); };
      card.append(label, select, remove); el("rows").append(card);
    }
  }
  function show() {
    const photo = data.photos[index]; el("photo").src = photo.preview; el("large").href = photo.preview;
    el("photo-name").textContent = `${index+1} / ${data.photos.length} · ${photo.relative_path}`;
    el("photo-meta").textContent = `${photo.width_px} × ${photo.height_px} px · Camera time: ${photo.captured_at_camera || "not recorded"} · Depth assigned only from recorded row bounds`;
    [...el("thumbnails").children].forEach((node, i) => node.classList.toggle("active", i === index));
    reset(); list();
  }
  data.photos.forEach((photo, i) => {
    const button = document.createElement("button"); button.className = "thumb"; button.setAttribute("aria-label", `Photo ${i+1}`);
    const image = document.createElement("img"); image.src = photo.preview; image.alt = photo.relative_path; image.loading = "lazy";
    const label = document.createElement("span"); label.textContent = `${i+1} / ${data.photos.length}`;
    button.append(image,label); button.onclick = () => { index = i; show(); }; el("thumbnails").append(button);
  });
  el("previous").onclick = () => { index = (index + data.photos.length - 1) % data.photos.length; show(); };
  el("next").onclick = () => { index = (index+1) % data.photos.length; show(); };
  el("new").onclick = reset;
  el("clear").onclick = () => { rectangle = null; first = null; draw(); };
  el("overlay").onclick = event => {
    const bounds = el("overlay").getBoundingClientRect();
    const point = [(event.clientX-bounds.left)/bounds.width, (event.clientY-bounds.top)/bounds.height].map(v => Math.min(1, Math.max(0, v)));
    if (!first) { first = point; rectangle = null; message("Click the opposite corner."); }
    else { rectangle = [Math.min(first[0],point[0]),Math.min(first[1],point[1]),Math.max(first[0],point[0]),Math.max(first[1],point[1])]; first = null; message("Row selected. Add its details and save."); }
    draw();
  };
  function valid(row) {
    if (!row || typeof row.annotation_id !== "string" || !row.annotation_id.trim()) throw Error("Every row needs an identifier.");
    if (!data.photos.some(p => p.photo_id === row.photo_id)) throw Error("An annotation refers to a photograph outside this collection.");
    const r = row.rectangle;
    if (!Array.isArray(r) || r.length !== 4 || !r.every(v => typeof v === "number" && Number.isFinite(v) && v >= 0 && v <= 1) || r[0] >= r[2] || r[1] >= r[3]) throw Error("Select a non-empty row rectangle.");
    if (!["unknown","top_to_bottom","bottom_to_top","left_to_right","right_to_left"].includes(row.direction)) throw Error("Choose a supported reading direction.");
    if (!fields.every(f => ["from","to"].includes(f) || typeof row[({box:"box_id",row:"row_id",reference:"depth_record",notes:"notes"})[f]] === "string")) throw Error("Row text fields must be strings.");
    if (!["operator_entry","visual_draft"].includes(row.observation_basis)) throw Error("Unknown observation basis.");
    if ((row.from_m === null) !== (row.to_m === null)) throw Error("Supply both depth bounds or leave both blank.");
    if (row.from_m !== null && (typeof row.from_m !== "number" || typeof row.to_m !== "number" || !Number.isFinite(row.from_m) || !Number.isFinite(row.to_m) || row.from_m < 0 || row.to_m <= row.from_m || !row.depth_record.trim() || row.direction === "unknown")) throw Error("Depth bounds must increase and include a record reference and reading direction.");
    if(geology.some(k=>row[k]!==undefined&&typeof row[k]!=='string'))throw Error('Geological observations must be text.');
    const keys = ["annotation_id","photo_id","box_id","row_id","rectangle","direction","from_m","to_m","depth_record","notes","observation_basis",...geology];
    if (Object.keys(row).some(k => !keys.includes(k))) throw Error("Unrecognised annotation field.");
  }
  el("save").onclick = () => {
    try {
      const row = {annotation_id:editing || crypto.randomUUID(),photo_id:data.photos[index].photo_id,box_id:el("box").value,row_id:el("row").value,rectangle,direction:el("direction").value,from_m:el("from").value === "" ? null : Number(el("from").value),to_m:el("to").value === "" ? null : Number(el("to").value),depth_record:el("reference").value,notes:el("notes").value,observation_basis:"operator_entry"};
      for(const field of geology)row[field]=el(field).value;
      valid(row); rows = rows.filter(r => r.annotation_id !== row.annotation_id); rows.push(row); dirty = true; reset(); list(); message("Row saved in this page. Export annotations to retain your work.");
    } catch(error) { message(error.message, true); }
  };
  el("export").onclick = () => {
    const url = URL.createObjectURL(new Blob([JSON.stringify({version:1,rows}, null, 2)], {type:"application/json"}));
    const link = document.createElement("a"); link.href = url; link.download = "Core_Row_Annotations.json"; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000); dirty = false; message("Annotations exported. Keep the downloaded JSON with your logging records.");
  };
  el("import").onchange = async event => {
    try {
      if (!event.target.files[0]) return;
      const value = JSON.parse(await event.target.files[0].text());
      if (value.version !== 1 || !Array.isArray(value.rows) || Object.keys(value).sort().join(",") !== "rows,version") throw Error("Unsupported annotation file.");
      value.rows.forEach(valid);
      if (new Set(value.rows.map(r => r.annotation_id)).size !== value.rows.length) throw Error("Duplicate row identifiers.");
      rows = value.rows; dirty = false; reset(); list(); message("Annotations imported.");
    } catch(error) { message(error.message, true); }
    event.target.value = "";
  };
  window.addEventListener("beforeunload", event => { if (dirty) { event.preventDefault(); event.returnValue = ""; } });
  show();
})();
