# Phase 05 — Product Catalogue

**DJI Matrice 400 / Zenmuse L3 LiDAR / Photogrammetry Survey**
Areas: Buduunkhad (XV-023222, 79 blocks) · Sant (XV-023099, 9 blocks)

Every product Phase 05 produces today, and every product it could produce, written as
input → subproducts → processing → output → what mining decision it serves.

Feasibility statements here are measured from the delivered files, not inferred from
specification. Where a figure appears, it came from an actual measurement on Buduunkhad or Sant
data and the measurement is named.

---

## How to read this

Each entry follows the same shape:

| Field | Meaning |
| --- | --- |
| **In** | What the step consumes. Named to the file. |
| **Subproducts** | Intermediate artefacts that must exist first. These are real files or in-memory stages, not conceptual steps — if one is wrong, the main product is wrong. |
| **Process** | What happens, and *why it is done that way* rather than the obvious alternative. |
| **Out** | The delivered artefact. |
| **Why it matters** | The mining decision it feeds. A product with no answer here should not be built. |

Status vocabulary:

- **PRODUCING** — built by the current pipeline, verified.
- **READY** — buildable now from data on hand; not yet implemented.
- **GATED** — requires the full-density re-export from DJI Terra / uniform-colour re-export from Metashape.
- **FIELD** — requires a new acquisition. Cannot be recovered by any re-processing.
- **UNAVAILABLE** — the data cannot support it. Recorded so it is not proposed again.

---

# Part A — What Phase 05 produces today

## A1. Source inventory and block asset register

**Status: PRODUCING**

**In**
- The acquired campaign tree (`MINING_PIPELINE_INPUTS/<area>/<campaign>/<block>/`)
- Per block: `cloud_merged.laz`, `dom.tif`, and the derived `dtm.tif` / `dsm.tif`

**Subproducts**
1. **Layout resolution** — locate the export directory and match block folders against the area's
   block pattern (`^B(\d+)(?:_|$)` for Buduunkhad, `^N(\d+)$` for Sant). Areas lay out differently
   and the pattern is per-area config, not a constant.
2. **Header-only raster inspection** — CRS, dimensions, resolution, nodata, bounds, band count,
   open status for every raster, without reading pixel data.
3. **LAS header inspection** — version, point format, point count, bounds, CRS authority.
4. **Source tree identity hash** — SHA-256 over the path/size/mtime inventory of the whole
   campaign.

**Process**
Everything is read header-only. The campaign is 242 GB across both areas; streaming it to
checksum every byte would take hours and tell us nothing the header does not. The identity hash
covers path, size and mtime instead, which is enough to detect that the source changed between
runs — the property that actually matters for a sealed record.

The campaign is never copied into the run. Phase 05 reads it in place and writes only derivatives.

**Out**
- `01_Source_Inventory/<prefix>_Drone_Block_Asset_Register.xlsx` — one row per block, 17 columns
- `01_Source_Inventory/<prefix>_Drone_Source_Inventory.json` — machine-readable, with the identity hash

**Why it matters**
This is the evidentiary base of the whole phase. When a downstream product is questioned six
months later, this register answers "which file, what shape, what CRS, was it readable" without
anyone re-opening 242 GB. It is also what makes the phase's output sealable: the identity hash
pins the run to an exact state of the source campaign.

---

## A2. Per-block terrain: DTM and DSM gridded from the point cloud

**Status: PRODUCING** — this is the foundation everything else in Part A rests on.

**In**
- `cloud_merged.laz` per block (79 + 9 files, 92 GB, ~129 points/m²)
- Target CRS from area config (EPSG:32647 Buduunkhad, EPSG:32649 Sant)
- Grid resolution from config: `terrain_grid_resolution_m = 0.5`

**Subproducts**
1. **Snapped grid definition** — block bounds expanded to whole multiples of the cell size.
2. **Lowest-ground accumulator** — one float per cell, initialised to `+inf`.
3. **Highest-any accumulator** — one float per cell, initialised to `-inf`.
4. **Ground mask per chunk** — ASPRS classification == 2.

**Process**
Points are streamed in 4-million-point chunks so a block's 86–247 million returns never land in
memory at once. For each chunk, every point is mapped to a cell index; `np.maximum.at` keeps the
highest return of any class (the DSM) and `np.minimum.at` keeps the lowest ground-classified
return (the DTM).

*Why gridded here rather than using the delivered rasters:* the delivered pair could not be used
together. Each `dem.tif` covered two to three times the area its cloud spans, so only 25–39% of it
carried data, and each `dsm.tif` arrived at its own resolution — 0.051, 0.071, 0.100 m across
neighbouring blocks — against a uniform 0.5 m DEM. Their elevations were sound to about five
centimetres; the coverage and gridding were not, and no downstream resample repairs that.
Subtracting one from the other produced resampling artefacts rather than object heights.

*Why bounds snap to the grid:* snapping to whole multiples of the cell size rather than to the
data means neighbouring blocks share cell edges. The per-block rasters then mosaic without
resampling and without a half-pixel drift between them.

*Why empty cells stay nodata:* an unreached cell is missing data. Interpolating it would invent
terrain nobody measured, and that invention would then propagate into every volume and slope
figure downstream with no way to tell it from real ground.

*Why lowest-ground and highest-any specifically:* that is the pair for which `DSM − DTM` means
object height. Any other combination gives a number without a physical meaning.

Blocks are gridded in parallel across `min(16, cpus − 2)` processes; one block's gridding never
looks at another's, so the only shared resource is disk.

**Out**
- `03_Raster_Products/01_Block_Terrain/<block>_DTM_0.5m.tif` (88 files)
- `03_Raster_Products/01_Block_Terrain/<block>_DSM_0.5m.tif` (88 files)
- Mirrored into the campaign block folders as `dtm.tif` / `dsm.tif` so a block directory describes itself

Float32, DEFLATE, tiled 256×256, nodata −9999, predictor 3.

**Verification performed:** all 88 blocks checked against their own ground returns —
mean dz +0.044 to +0.134 m, p99 |dz| under 0.31 m.

**Why it matters**
Every elevation number the project ever quotes — pad cut/fill, collar elevation, trench volume,
slope for access — traces back to this raster. It is also the reason the delivered DEM/DSM were
deleted: two elevation sources that disagree are worse than one that is understood.

---

## A3. Campaign terrain mosaic

**Status: PRODUCING**

**In** — the 88 per-block DTM/DSM pairs from A2

**Subproducts**
1. **Common grid check** — all blocks share cell edges by construction (A2 subproduct 1)
2. **Merge order** — deterministic, by block number

**Process**
Blocks are merged onto the shared grid. Because A2 snapped every block to the same grid origin,
this is a straight paste with no resampling — which is why the snapping mattered.

**Out**
- `03_Raster_Products/<prefix>_Drone_DTM_EPSG<code>_v01.tif`
- `03_Raster_Products/<prefix>_Drone_DSM_EPSG<code>_v01.tif`
- `03_Raster_Products/<prefix>_Drone_DEM_Mosaic_EPSG<code>_v01.tif`

**Why it matters**
Per-block rasters are how the data arrives; a single campaign surface is how anyone actually works
with it. Every derivative in A4 needs one continuous surface, and so does any volume computed
across a block boundary.

---

## A4. Terrain derivatives (14 rasters)

**Status: PRODUCING**

**In** — the campaign DTM from A3

**Subproducts**
1. **Gradient field** (∂z/∂x, ∂z/∂y) — shared by slope, aspect and both curvatures
2. **Smoothed surfaces at 10 m, 25 m, 50 m** — the reference surfaces for local relief
3. **Focal statistics windows** — for TRI, TPI and roughness

**Process and rationale, per family**

| Product | How | Why this and not something else |
| --- | --- | --- |
| **Hillshade ×4** (000°, 045°, 090°, 315°) | Analytical shading from four azimuths | Four *distinct* axes modulo 180°. The obvious set 045/135/225/315 spends four rasters on two axes, because reciprocal illuminations are the same look. 315° is retained because north-west light is the cartographic convention — relief lit from the south-east reads inside-out. |
| **Slope (degrees)** | `atan(hypot(dz/dx, dz/dy))` | Access routing, drill pad siting, trafficability, and the first filter on where a rig can physically go. |
| **Aspect** | `atan2` of the gradient | Combined with slope it drives the kinematic stability screen; also controls insolation and therefore vegetation and snow-lie patterns. |
| **Profile curvature** | Second derivative along the slope direction | Marks breaks in slope — where erosion changes to deposition. Lithological contacts often sit on them. |
| **Plan curvature** | Second derivative across the slope direction | Separates convergent from divergent flow. Convergent hollows concentrate stream sediment, which matters for Phase 08 sampling. |
| **TPI** | Cell minus mean of its neighbourhood | Ridge/valley classification. Useful for structural domain boundaries. |
| **LRM 10 m / 25 m / 50 m** | DTM minus its own smoothed version at each scale | Local relief at three scales. Small features (workings, trenches, scarps) appear at 10 m; regional grain appears at 50 m. Three scales because a single window either drowns the small features or misses the large ones. |
| **TRI** | Mean absolute difference to the eight neighbours | Surface roughness proxy — bare rock reads differently from soil and scree. |
| **Roughness** | Local elevation range | Complements TRI; more sensitive to isolated outliers. |

**Out** — 14 GeoTIFFs in `03_Raster_Products/`, all float32 COG-profile.

**Why it matters**
These are the interpretive substrate. Nobody makes a decision from a bare DTM; they make it from
a hillshade with slope draped over it. The lineament draft, the outcrop interpretation, and the
structural reading all come off these rasters rather than off the elevation values directly.

---

## A5. Object height model

**Status: PRODUCING**

**In** — campaign DSM and DTM from A3

**Subproducts** — none; this is a direct difference, and it is only valid because A2 put both
surfaces on one grid at one resolution.

**Process** — `DSM − DTM`, nodata preserved where either input is absent.

**Out** — `03_Raster_Products/<prefix>_Drone_Object_Height_EPSG<code>_v01.tif`

**Why it matters**
On this ground the answer is mostly "near zero", and that is itself the finding. Measured p99 is
0.2–0.94 m and cells above 1 m are 0.0–0.8% of area, which says the terrain is genuinely bare —
no canopy, no structures. That has three consequences worth stating plainly:

1. The DTM is trustworthy nearly everywhere, because there was almost nothing to see through.
2. Anything that *does* stand above 1 m is worth looking at — spoil heaps, ger camps, vehicles,
   fences, and standing outcrop.
3. It is why the multi-return products in Part D are unavailable: nothing to penetrate.

---

## A6. Block coverage footprints

**Status: PRODUCING**

**In** — per-block cloud bounds and raster bounds from A1

**Subproducts**
1. **Valid-data footprint per block** — the extent actually carrying data, not the bounding box
2. **Per-block attribute set** — point count, density, resolution, CRS, open status

**Process**
The footprint is derived from where data exists rather than from the file's bounding box. The
distinction matters here: the delivered rasters had bounding boxes two to three times their data
extent, which is exactly the defect that made them unusable.

**Out** — `05_GIS_and_3D/<prefix>_Drone_Block_Coverage_EPSG<code>_v01.gpkg`, layer
`drone_block_coverage`

**Why it matters**
Answers "is this location actually surveyed?" before anyone plans work there. Buduunkhad's 79
blocks produce 422 overlapping pairs, so coverage is not a simple tiling and the overlaps are
themselves useful — they are where cross-block consistency can be checked.

---

## A7. Drone-scale hydrology: contours, drainage, watersheds

**Status: PRODUCING**

**In** — campaign DTM from A3

**Subproducts** — in strict order, each feeding the next:
1. **Nodata-normalised working DEM** — float32 with nodata −9999
2. **Depression-filled surface**
3. **Range guard** — assert the filled surface stayed inside its source range
4. **D8 flow pointer**
5. **D8 flow accumulation**
6. **Stream raster** at the cell threshold
7. **Vector streams** from the stream raster + pointer
8. **Subbasin raster** partitioned at stream junctions
9. **Polygonised and dissolved catchments**, slivers below 25 ha dropped

**Process**
Subproducts 1 and 3 exist because of a real failure. The regional DEM used in Phase 02 is int16
with nodata 32767, and WhiteboxTools read those as elevation: the ground became one enormous
walled depression, filling flooded it, and the filled surface came back spanning 1673 to 98,303 m
against a true 1509 to 2170. Contours came out 98.6% spurious and the drainage network was derived
from a valley floor flooded 164 m deep. Normalising to float32 with a negative nodata removes the
ambiguity — 32767 is a plausible elevation in centimetres, −9999 is not plausible as anything —
and the range guard now fails the phase rather than shipping a corrupted surface.

*Why subbasins rather than basins:* on a clipped DEM, `Basins` returns a single catchment covering
almost the whole area plus slivers, which cannot localise a stream-sediment anomaly to anywhere.
`Subbasins` partitions at stream junctions, giving one catchment per stream link — the unit
follow-up sampling actually works in.

**Out** — `05_GIS_and_3D/<prefix>_Drone_Drainage_EPSG<code>_v01.gpkg` with three layers:
`drone_contours`, `drone_drainage_line`, `drone_watershed_polygon`.

Sant: 8,600 contours over 613 km, 221 drainage lines over 35.4 km, 164 catchments.

**Why it matters**
The catchments are the single most reusable thing Phase 05 makes. Every stream-sediment and
heavy-mineral sample the project has ever taken, or will take, sits in one of them — and an
anomaly is only interpretable once you know what area drained into it. This is the direct input
to Phase 08.

---

## A8. Structure and outcrop interpretation draft

**Status: PRODUCING** (partially populated)

**In** — multi-azimuth hillshades, slope, roughness, TRI from A4; ortho from the campaign

**Subproducts**
1. **Normalised illumination stack** — the four hillshades on a common stretch
2. **Edge response** — Canny detection per azimuth
3. **Line candidates** — Hough transform on the combined response
4. **Bare-rock likelihood** — combining roughness, TRI and object height

**Process**
An outcrop polygon is only drafted where several independent signals agree: high roughness, high
TRI, and near-zero object height. Requiring agreement rather than any single threshold is
deliberate — a single-signal draft produces thousands of polygons a geologist then has to reject,
which costs more time than it saves.

**Out** — `05_GIS_and_3D/<prefix>_Drone_Structure_Outcrop_Interpretation_EPSG<code>_v01.gpkg`

Sant: 127 outcrop polygons; `structure_interpretation_line`, `field_observation_point` and
`sample_planning_point` ship as empty typed layers.

*Why empty layers are shipped rather than omitted:* they are the schema a geologist fills in the
field, and every machine-drafted feature carries
`validation_status = "Machine draft — requires geologist review"`. The draft is a starting point
for interpretation, never evidence of ore.

**Why it matters**
Turns 92 GB of point cloud into a few hundred polygons worth walking to. Phase 06 and 07 field
crews work from this.

---

## A9. Flight plan and handoff records

**Status: PRODUCING**

**Out**
- `07_Final_Deliverables/<prefix>_Drone_Flight_Plan.pdf`
- QGIS project (`.qgz`) with all layers styled and grouped
- Handoff report declaring what the next phase receives

**Why it matters**
The QGIS project is what a geologist actually opens. Its datasources are written *relative to the
project file*, which is why the whole output tree stays portable — and which is what makes the
QField package in B4 mostly a packaging job rather than a rebuild.

---

# Part B — Ready now, not yet built

These need no new data and no re-export.

## B1. DTM confidence layer — ground density and void mask

**Status: READY** · **Cheapest high-value product available** · Belongs in the already-existing
but empty `08_QAQC_and_Confidence/`

**In** — `cloud_merged.laz` per block; the A2 grid definition

**Subproducts**
1. **Ground-point count per cell** — a counting pass alongside the existing min/max accumulators
2. **Void mask** — cells with zero ground returns
3. **Distance-to-nearest-ground-point raster** — how far a nodata cell is from any real measurement
4. **Per-block coverage summary** — already computed as `dtm_coverage` in `GridResult`

**Process**
`GridResult` already carries `dtm_filled_cells` and `dsm_filled_cells`; the per-cell count is the
same accumulation pattern applied to a counter instead of a minimum. Essentially free — one extra
array in a loop that already runs.

**Out**
- `<prefix>_Drone_DTM_PointDensity_EPSG<code>_v01.tif`
- `<prefix>_Drone_DTM_VoidMask_EPSG<code>_v01.tif`
- A confidence class raster (high / moderate / interpolated / absent)

**Why it matters**
Every volume, pad design and collar elevation inherits terrain uncertainty that currently nobody
can see. A cut/fill figure computed across a void is a guess presented as a measurement. This
turns that from invisible to explicit, and it is the difference between a defensible earthworks
estimate and an indefensible one.

---

## B2. Catchment-attributed geochemistry framework

**Status: READY** · **Highest immediate value** · Consumer: **Phase 08**

**In**
- `drone_watershed_polygon` from A7 (and the 342-catchment Phase 02 set for regional scale)
- Buduunkhad: 1987 stream-sediment and heavy-mineral sampling maps, field observation tables
- Sant: `NU26_all_sampling.xlsx`, pXRF results, Au fire assay CSVs

**Subproducts**
1. **Georeferenced historic sample points** — the 1987 maps are raw scans; they must be
   georeferenced and the sample points digitised before anything can be attributed
2. **Sample-to-catchment spatial join**
3. **Per-catchment terrain attributes** — area, mean slope, relief, dominant aspect
4. **Per-catchment interpreted lithology** — from the Phase 03 geology synthesis
5. **Upstream contributing area** — from the A7 flow accumulation

**Process**
Each sample is assigned the catchment that drains to it, then the catchment's own attributes are
attached. Raw anomaly values become values per unit source area, which is what makes two samples
from differently sized catchments comparable at all.

**Out**
- `<prefix>_Catchment_Geochemistry_EPSG<code>_v01.gpkg` — catchments with sample statistics
- A ranked catchment table for follow-up sampling

**Why it matters**
This is the product that most directly changes where people dig. A stream-sediment anomaly is a
statement about everything upstream of the sample point; without knowing that area, the anomaly is
uninterpretable. It re-uses drainage work already done and needs nothing from the drone team.

**Note:** this was impossible until recently. Before the Phase 02 nodata fix, the catchments were
computed on a flooded surface and any attribution would have been wrong.

---

## B3. Geophysics drape surface and terrain corrections

**Status: READY** · Consumer: **Phase 11**

**In** — campaign DSM from A3; the vertical datum, now known to be ellipsoidal (WGS 84)

**Subproducts**
1. **Obstacle surface** — DSM with isolated spikes removed, since a single noisy point would push
   a whole flight line up
2. **Smoothed drape** — low-pass filtered so the aircraft is not asked to follow steps it cannot fly
3. **Climb-rate feasibility mask** — where the required vertical rate exceeds the airframe's limit
4. **Near-station topography grid** at 0.5 m for gravity terrain correction

**Process**
The drape is the obstacle surface plus a constant AGL offset, smoothed to a flyable gradient. The
feasibility mask matters because a mathematically correct drape can still be unflyable — and
finding that out in the field wastes a mobilisation.

*Why the datum finally makes this possible:* the drone terrain sits +50.2 m above the regional DEM
at Buduunkhad and +22.8 m at Sant. Those offsets are stable within each area to a few tenths of a
metre and vary smoothly between them, which is a geoid separation. Terra's report confirms
`WGS 84 / UTM zone 49N | Default` — ellipsoidal, no geoid applied. A drape built on an unstated
datum encodes a 23–50 m error into flight planning.

**Out**
- `<prefix>_Drone_Drape_<n>mAGL_EPSG<code>_v01.tif`
- `<prefix>_Drone_TerrainCorrection_EPSG<code>_v01.tif`
- Flyability mask

**Why it matters**
Phase 11 cannot fly tight, low, terrain-following magnetometer or EM lines safely without this,
and a 12.5 m regional DEM cannot supply near-station topography for gravity correction. This may
be the single product that most justifies the survey's cost, because it enables a survey that
otherwise cannot be flown.

---

## B4. Offline field package (QField)

**Status: READY** · Belongs in the empty `06_Field_Planning/` · Consumers: **Phases 06, 07**

**In** — the A9 QGIS project; A6 coverage; A7 drainage; A8 interpretation; a decimated ortho

**Subproducts**
1. **Simplified vector set** — the drainage layer is 22.3 MB of a 24 MB package; field use needs
   a generalised version, not every 0.5 m stream vertex
2. **Per-prospect decimated ortho** — campaign-wide orthos are 2–4.65 GB per block; a tablet needs
   perhaps 0.25 m over the prospect only
3. **Editable observation layer** — empty GeoPackage with a defined schema: station ID, lithology,
   alteration, structure measurement, sample reference, photo link
4. **Relative-path project** — already the case; `qgis_project.py` writes datasources relative to
   the project file
5. **Merge-back procedure** — documented path for returning field edits into the pipeline

**Process**
Mostly packaging rather than computation. Subproduct 3 is what separates a useful package from a
read-only one: without an editable capture layer this is a fancy PDF.

**Out** — `06_Field_Planning/<prefix>_QField_Package/` plus a printed 1:2000 atlas per prospect

**Why it matters**
Changes how the field season runs rather than adding another raster nobody opens. A geologist
recording observations directly against the machine interpretation closes the loop between A8's
draft and ground truth.

---

## B5. Earthworks, access routing and drill planning

**Status: READY** · Consumer: **Phase 11**

**In** — campaign DTM from A3; slope and aspect from A4; prospect polygons from Phase 04

**Subproducts**
1. **Design surface per pad / trench / road** — the target geometry
2. **Cut/fill difference grid** against the DTM
3. **Slope-cost surface** — impassable above a gradient threshold
4. **Least-cost path network** from existing tracks to each pad
5. **Collar and trace geometry** intersected with Phase 03 structural surfaces

**Process**
Volumes are the integral of the cut/fill grid. Routing is a least-cost path over the slope-cost
surface, constrained by maximum gradient. Buduunkhad's median slope is 18–23° with maxima near
74°, so gradient is a real constraint there, not a formality.

**Out** — volume tables per site, an access route layer, planned collar positions with pierce points

**Why it matters**
Directly a line in the drilling budget. It also converts drill planning from "put a hole here" to
"plan the intersection with that structure at that depth", which is the difference between a hole
that tests a hypothesis and a hole that just gets drilled.

---

## B6. Structural fabric raster

**Status: READY** · Consumer: **Phase 10**

**In** — campaign DTM and the four hillshades from A4

**Subproducts**
1. **Local gradient orientation field**
2. **Windowed orientation tensor** per cell
3. **Anisotropy strength** — the eigenvalue ratio of that tensor
4. **Per-domain rose diagrams**

**Process**
Each cell gets a dominant azimuth and a strength value. The strength matters as much as the
azimuth: a strong fabric in one direction is a structural statement, while a weak one is noise
that happens to have a direction.

**Out** — dominant-azimuth raster, anisotropy raster, rose diagrams per structural domain

**Why it matters**
Turns the A8 lineament draft from a set of lines into a continuous grain map. Lines require an
interpreter to have noticed them; a fabric raster shows structural grain everywhere, including
where nobody thought to look.

---

## B7. Historic workings inventory

**Status: READY** · Consumers: **Phases 06, 10**

**In** — LRM 10 m from A4; object height from A5; ortho; hillshades

**Subproducts**
1. **Candidate depression and mound detection** from LRM and object height
2. **Manual classification** — adit, shaft, pit, dump, trench, costean
3. **Volume estimate per feature** against an interpolated pre-disturbance surface

**Process**
LRM at 10 m is the right scale: it shows features of a few metres' extent while suppressing
regional relief. Classification is manual because the difference between a collapsed adit and a
natural hollow is a judgement, not a threshold.

**Out** — workings point/polygon layer with type, dimensions and volume

**Why it matters**
On ground with previous exploration this frequently rewrites the target model — old workings mark
where someone already found something worth digging for. Dump volumes also estimate how much
material was moved, which indicates how seriously it was worked.

---

## B8. Environmental and closure baseline

**Status: READY** · Consumer: **Phase 99**

**In** — DTM, slope, drainage, catchments, ortho

**Subproducts**
1. **LS factor** (slope length and steepness) for erosion susceptibility
2. **Sink and ponding map** from the unfilled DTM — the depressions A7 removes are the ponding here
3. **Viewshed** from likely public vantage points
4. **Pre-disturbance surface of record** — the DTM, sealed and dated

**Process**
Subproduct 2 is a nice inversion: A7 fills depressions because they break flow routing, and the
filled volume is exactly the ponding potential. The same computation serves both, read
differently.

**Out** — erosion susceptibility, inundation, viewshed, and the archived pre-disturbance topography

**Why it matters**
Pre-disturbance topography is a closure-bond and permitting document, not an optional extra. Its
evidentiary value depends entirely on being dated, sealed, and datum-stated — all of which the
pipeline already does.

---

## B9. Land access and social baseline

**Status: READY** · Consumers: **Phases 06, 07**

**In** — orthos; object height from A5

**Subproducts**
1. **Structure candidates** from object height above 1 m
2. **Manual digitising and classification** — ger camps, winter shelters, water points, fences,
   livestock routes, tracks
3. **Proximity buffers** around each

**Process**
Interpretation work, not computation. Object height narrows where to look — anything standing
above bare ground on terrain measured as essentially flat is worth a glance.

**Out** — land-use layer with buffers

**Why it matters**
In this jurisdiction access negotiation is materially affected by what is on the ground and who
uses it. Knowing before the conversation is better than learning during it.

---

# Part C — Gated on the re-export

Requires the DJI Terra re-export at `High (100%)` and the Metashape uniform-colour re-export.

## C1. Range-normalised LiDAR intensity

**Status: GATED** — needs the solved trajectory exported alongside the cloud

**In** — full-density `.laz` with intensity; the trajectory (from the raw `.IMU` / `.RTK` /
`.RTB` / `.RPOS` already in the mission folders)

**Subproducts**
1. **Per-point sensor position** by interpolating the trajectory at each point's GPS time
2. **Range per point** — distance from sensor to return
3. **Incidence angle per point** — from the local surface normal and the beam vector
4. **Range-corrected intensity** — normalised to a reference range
5. **Incidence-corrected intensity**
6. **Per-block gain reconciliation**

**Process**
Raw intensity falls off with range squared and with the cosine of incidence angle. Removing both
leaves a value that responds to surface reflectance rather than to flight geometry.

*Why this is currently unusable:* block means run 9,662 to 16,439 at Buduunkhad, with per-block
ceilings of 33,536 / 38,656 / 65,280. Different ceilings mean different gain settings per flight,
so today the numbers are not comparable between blocks at all.

*What it will and will not deliver:* range and incidence normalisation is achievable. Absolute
calibrated reflectance is not — that needs a reflectance reference target placed on the ground at
acquisition, and none were used. The result is a relative discriminator, useful for separating
quartz-rich from mafic, wet from dry, bare rock from soil crust *within* the campaign.

**Out** — normalised intensity raster; an intensity-based surface-material classification

**Why it matters**
A lithological discriminator that costs no field time, at 905/1064 nm where quartz and mafic
minerals genuinely differ. It complements the colour work in C3, which is weaker.

---

## C2. Decimetre-scale terrain (0.1–0.25 m)

**Status: GATED** — this is the main thing the extra points buy

**In** — full-density clouds (~516 pts/m² against today's ~129)

**Subproducts** — identical to A2, at a finer grid

**Process**
Same gridding, smaller cells.

*Measured basis for the gate:* at 0.5 m the grid is already saturated — quartering the points
moves the surface 0.041 m on average, so quadrupling them moves it less. At 0.1 m it is
density-limited: coverage roughly halves with each halving of points, so it is still on the steep
part of the curve. **The re-export changes almost nothing at 0.5 m and a great deal at 0.1 m.**

**Out** — 0.1 m and 0.25 m DTM/DSM over priority areas

**Why it matters**
Decimetre terrain resolves individual outcrop faces, trench walls, small workings and
metre-scale structural features. It is the resolution at which terrain stops being context and
starts being an observation.

---

## C3. Cross-block colour indices — gossan and iron-oxide screening

**Status: GATED** — needs the uniform-colour Metashape re-export

**In** — orthos exported with identical colour settings across all blocks

**Subproducts**
1. **Per-block radiometric consistency check** — verify the re-export actually fixed it, using
   overlap regions
2. **Redness / iron-oxide index** (R−B)/(R+B) or similar
3. **Decorrelation stretch**
4. **RGB principal components**
5. **GLCM texture measures**

**Process**
Subproduct 1 is not optional. It is the same overlap test that detected the defect: blocks sharing
ground currently disagree by a median 11.0% at Buduunkhad and 15.1% at Sant, worst case 25.3%.
Until that drops to a few percent, any index computed across blocks tracks the processing.

*Honest limitation:* both cameras write 8-bit JPEG with an in-camera tone curve and white balance
baked in before Metashape sees anything. There is no raw imagery — the L camera writes JPEG only.
Uniform export makes indices *relatively* comparable; it never makes them radiometry. Treat the
output as qualitative screening that directs where to point a pXRF, not as a measurement.

**Out** — iron-oxide index raster, texture rasters, alteration screening polygons

**Why it matters**
Gossan and oxide staining are surface expressions of what may be below. At 1.6–5.0 cm per pixel
the spatial detail is real even if the radiometry is weak, and it is nearly free once the orthos
are consistent.

---

## C4. Discontinuity extraction — partial, Buduunkhad only

**Status: GATED (partial)** · Consumer: **Phase 11**

**In** — full-density cloud over steep ground

**Subproducts**
1. **Steep-face extraction** — points on slopes above ~60°
2. **Facet segmentation** — planar patch fitting
3. **Orientation per facet** — dip and dip direction
4. **Clustering into joint sets**
5. **Stereonets and spacing statistics per structural domain**
6. **Markland kinematic test** rasterised against slope and aspect

**Process**
Facet fitting works on the point cloud, not the grid, which is why density binds here in a way it
does not at 0.5 m.

*Scope, honestly:* Buduunkhad has real steep ground — slopes to 74°, roughly 650 m² above 60° per
block across 79 blocks. Four times the density helps materially there. But nadir capture
under-samples near-vertical faces by geometry, so coverage stays partial until oblique blocks are
flown. **Sant has effectively none** — median slope 3–12°, essentially nothing above 45°.

**Out** — joint set orientations, stereonets, spacing tables, kinematic hazard raster

**Why it matters**
Exhaustive structural measurement where a geologist can sample only a few stations, and years
before pit design it flags which walls are structurally hostile.

---

# Part D — Not available, and why

Recorded so they are not proposed again.

| Product | Status | Why |
| --- | --- | --- |
| **Return-ratio / penetration raster** | UNAVAILABLE | Tested directly, including the hypothesis that decimation destroyed it: `number_of_returns` is 1 for ~100% of points, orphan rate 0.01–0.6%. The pulses produced a single echo over bare ground. Full-density re-export creates nothing here. |
| **Colour work from raw camera frames** | UNAVAILABLE | There is no raw imagery. Both mission folders write JPEG — the L camera exclusively. In-camera processing is baked in before Metashape. |
| **Absolute calibrated reflectance** | FIELD | Needs a reflectance reference target in each block at acquisition. None were placed. |
| **Change detection / DEM-of-difference** | FIELD | Needs a repeat baseline strip over stable ground. This survey becomes that baseline for the next one. |
| **Full structural coverage of vertical faces** | FIELD | Nadir-only capture cannot see the side of a rock face. Oblique blocks over priority outcrop are the highest-value addition to the next survey. |

---

# Appendix — Folder structure and current fill state

The Phase 05 output tree already contains slots for most of Part B. Empty folders are not
oversights; they are the SOP anticipating products not yet built.

```
05_Phase_5_Drone_Survey/
├── 01_Source_Inventory/          A1  ✔ populated
├── 02_Flight_and_Control_Records/    ✗ empty — trajectory, base station, control report
├── 03_Raster_Products/           A2-A5 ✔ populated (36 rasters for Sant)
│   └── 01_Block_Terrain/         A2  ✔ 2 rasters per block
├── 04_Point_Cloud_Products/          ✗ empty — COPC, classified deliverable, density rasters
├── 05_GIS_and_3D/                A6-A8 ✔ populated (3 GeoPackages)
├── 06_Field_Planning/                ✗ empty — B4 QField package belongs here
├── 07_Final_Deliverables/        A9  ✔ flight plan, QGIS project
└── 08_QAQC_and_Confidence/           ✗ empty — B1 DTM confidence belongs here
```

## Priority order

| Order | Product | Gate | Consumer |
| --- | --- | --- | --- |
| 1 | B1 DTM confidence | none — extends existing code | Phase 10 |
| 2 | B2 Catchment geochemistry | none | Phase 08 |
| 3 | B3 Drape and terrain corrections | none | Phase 11 |
| 4 | B4 QField package | none | Phases 06, 07 |
| 5 | B5 Earthworks and routing | none | Phase 11 |
| 6 | C1 Normalised intensity | trajectory delivery | Phase 10 |
| 7 | C2 Decimetre terrain | full-density re-export | Phases 10, 11 |
| 8 | C3 Colour indices | uniform-colour re-export | Phase 06 |

**Five of the eight need nothing from the drone team.** There is no reason to pause Phase 05 work
while the re-export runs.
