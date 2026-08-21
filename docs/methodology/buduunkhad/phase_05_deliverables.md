For **Phase 05**, I would define the outputs at two levels: **(A) the complete technical Phase 05 output package** and **(B) the geologist-ready deliverables**. The latter should go beyond receiving LAS/GeoTIFF files — it should be a usable **2D + 3D QGIS geological interpretation environment**.

The SOP already defines the progression from terrain products → drainage/lineament interpretation → 3D outcrop measurements → AI package → final geological integration.

## A. Expected outputs from Phase 05

| #  | Expected output                                      | Main format                     | Purpose                                           |
| -- | ---------------------------------------------------- | ------------------------------- | ------------------------------------------------- |
| 1  | **P1 high-resolution orthomosaic**                   | GeoTIFF                         | Outcrop, lithology, veins, alteration, structures |
| 2  | **LiDAR master point cloud**                         | LAS/LAZ                         | 3D terrain and outcrop analysis                   |
| 3  | **Bare-earth DTM/DEM**                               | GeoTIFF                         | True terrain beneath vegetation                   |
| 4  | **DSM**                                              | GeoTIFF                         | Surface/outcrop/vegetation context                |
| 5  | **RGB/DOM**                                          | GeoTIFF                         | Geological visual interpretation                  |
| 6  | **Multi-azimuth hillshade**                          | GeoTIFF                         | Faults, scarps, ridges, linear valleys            |
| 7  | **Slope / break-in-slope**                           | GeoTIFF                         | Fault scarps, contacts, cliffs, trench planning   |
| 8  | **Curvature / LRM / TPI / TRI / roughness / aspect** | GeoTIFF                         | Micro-relief and structural morphology            |
| 9  | **Drainage interpretation**                          | GPKG                            | Structurally controlled drainage                  |
| 10 | **Lineament interpretation**                         | GPKG                            | Fault/fracture/contact/dyke candidates            |
| 11 | **Fracture-density & intersection maps**             | GeoTIFF/GPKG                    | Structural corridor and intersection hotspots     |
| 12 | **Orientation / structural domains**                 | GPKG + charts                   | Dominant structural trends                        |
| 13 | **Target areas**                                     | GPKG                            | Ranked exploration targets                        |
| 14 | **Field-check points**                               | GPKG                            | Ground-validation program                         |
| 15 | **3D outcrop models**                                | Point cloud / mesh / 3D project | Detailed structural geology                       |
| 16 | **3D structural measurements**                       | GPKG/CSV                        | Strike, dip, spacing, persistence, width          |
| 17 | **Stereonet / rose diagrams**                        | PDF/PNG/Report                  | Structural-set interpretation                     |
| 18 | **Final QGIS project**                               | QGZ + QML                       | Integrated geological interpretation              |
| 19 | **Field planning package**                           | GPKG/PDF                        | Traverse/sample/trench/drill planning             |
| 20 | **QA/QC + interpretation report**                    | PDF/DOCX/XLSX                   | Traceability and limitations                      |

The SOP identifies the seven geological core products specifically as DTM/DEM, multi-azimuth hillshade, slope, curvature/LRM/TPI/TRI, lineaments, fracture density/intersections and **3D outcrop structural analysis**.

The earlier Phase 05 definition also lists the core files as the flight plan, P1 orthomosaic, LiDAR point cloud, DTM/DSM and structure/outcrop interpretation GeoPackage, with slope, hillshade, QA/QC report, field-planning map and trench/drill-planning GPKG as additional deliverables.

---

# B. Deliverables specifically for the geologists

This is where I would make the requirements more explicit.

### 1. **Integrated 2D + 3D QGIS Geological Project — mandatory**

This should be the main geologist working environment, not simply a folder of rasters.

**Deliverable:**

`XV-023222_Buduunkhad_Phase05_Geology_2D_3D_Master.qgz`

It should contain:

* Orthomosaic / P1 imagery
* L2/L3 point clouds
* DTM and DSM
* RGB draped over terrain
* Hillshade 45°, 135°, 225°, 315°
* Slope
* Curvature
* LRM
* TPI / TRI / roughness / aspect
* Drainage
* Interpreted lineaments
* Fault/contact/dyke/vein candidates
* Fracture density
* Structural intersections
* Outcrop polygons
* Structural measurements
* Existing geology/lithology
* Alteration
* Geochemistry/assays
* Geophysics where available
* Existing samples/occurrences
* Phase 4 targets
* Phase 5 ranked targets
* Proposed field checks
* Traverse/sample/trench/drill locations

The final integration hierarchy in the SOP explicitly combines terrain, drainage/lineaments, fracture density/intersections, **3D outcrop measurements**, geological mapping, geochemistry/geophysics and field targets in the final QGIS project.

### 2. **QGIS 3D Geological Mapping Scene**

I recommend making this an **explicit contractual deliverable**, even though the SOP currently spreads it between the QGIS project and 3D-outcrop sections.

The geologist should be able to open QGIS → **3D Map View** and immediately inspect:

* DTM as terrain surface
* P1 orthomosaic draped on DTM/DSM
* LiDAR point cloud in 3D
* Outcrop surfaces
* Fault/contact/vein traces
* Structural planes
* Strike/dip measurements
* Target polygons
* Sample points
* Proposed trenches
* Proposed drill pads
* Access routes

For important outcrops, create named 3D scenes such as:

`3D_OUTCROP_001`
`3D_FAULT_CORRIDOR_002`
`3D_VEIN_TARGET_003`
`3D_TRENCH_TARGET_004`

This is consistent with the SOP requirement to identify a **3D ROI in QGIS/point-cloud viewer**, crop the master cloud, build the 3D model and measure geological structures.

---

## 3. 3D Structural Geology / Outcrop Package

For each priority outcrop, trench wall, cliff or fault exposure, geologists should receive:

**3D data**

* Cropped original point cloud
* Cleaned working point cloud
* Textured mesh/model where appropriate
* P1 oblique imagery
* 3D ROI polygon

**Structural interpretation**

* Bedding planes
* Joint sets
* Fault surfaces
* Foliation
* Veins
* Fractures

**Measurements**

* Strike
* Dip
* Dip direction
* Spacing
* Vein/fracture width
* Trace length / persistence
* Surface roughness
* Interpretation method
* Confidence
* Field verification status

These fields are already specified in the SOP.

The resulting package should therefore include:

`Outcrop_Structural_Measurements.gpkg`
`Outcrop_Structural_Measurements.xlsx`
`3D_Outcrop_Models/`
`Stereonets/`
`Rose_Diagrams/`

---

# 4. Structural Interpretation GeoPackage

This is probably the most important **editable geologist database**.

The SOP schema already calls for:

* `Drainage`
* `Lineament_Interpretation`
* `Target_Areas`
* `Field_Check_Points`
* `Outcrop_Structural_Measurements`
* `P1_LiDAR_Difference_Zones`
* QA/QC issue layers

I would call the final database:

**`XV-023222_Buduunkhad_Phase05_Geological_Interpretation.gpkg`**

and additionally include geological layers such as:

`Interpreted_Faults`
`Interpreted_Contacts`
`Vein_Corridors`
`Outcrop_Mapping`
`Structural_Domains`
`Fracture_Density_Hotspots`
`Structural_Intersections`
`Phase05_Targets`
`Field_Verification`

Every interpreted lineament should carry its geological type, azimuth, length, confidence, supporting evidence, mapping scale and field-validation status.

---

# 5. Fracture / Structural Analysis Package

This should contain more than the interpreted lines.

Required geologist products:

* Lineament azimuth map
* Rose diagrams
* Structural-domain polygons
* Lineament length-density raster
* Fracture-density raster
* Intersection-point layer
* Intersection-density raster
* Multi-direction structural intersection hotspots
* Fault jog / relay / intersection candidates

The SOP specifies 10, 25, 50 and 100 m analysis windows, lineament length density, intersection density and azimuth/orientation domains with rose diagrams.

---

# 6. Geological Target Ranking Package

Each target should have a defined geological reason rather than just a polygon.

Examples:

**TAR-001 — Fault intersection**
Two high-confidence structures intersecting + alteration/geochemical support.

**TAR-002 — Vein corridor**
Linear P1 RGB feature + positive local relief + structural control.

**TAR-003 — Structural corridor**
High lineament density + persistent drainage/terrain expression.

**TAR-004 — Fold-hinge candidate**

**TAR-005 — Contact/dyke target**

**TAR-006 — Priority outcrop**

The SOP identifies these target classes and requires target ranking using structure, geochemistry, geophysics, alteration/lithology, exposure/access and uncertainty.

---

# 7. Field Geology Planning Package

The geologist should receive a **field-ready QGIS layer package**, not simply interpreted targets.

Each field-check location should show:

* Target ID
* Coordinates
* Geological reason
* Priority
* Access route
* Terrain/slope
* Safety issue
* Required observation
* Required photograph
* Required structural measurement
* Required sample
* Status

Field tasks specifically include **strike/dip, photographs, samples, lithology, alteration and kinematic indicators**.

Then provide:

**Traverse plan**

* geological traverse routes
* structure-crossing traverses
* priority outcrop visits

**Sampling plan**

* rock samples
* structural samples
* alteration samples

**Trench plan**

* proposed trench lines
* orientation relative to target structure

**Drill planning support**

* proposed pads
* target direction
* access/topographic constraints

The original Phase 05 specification also explicitly connects outputs with field traverse, sampling, trench and drill-pad planning.

---

# 8. Geologist Map Set

I would require at least the following printable/exportable maps:

1. **Phase 05 Geological Interpretation Map**
2. **LiDAR Terrain & Structural Interpretation Map**
3. **Lineament / Fault / Contact Interpretation Map**
4. **Fracture Density & Structural Intersection Map**
5. **Outcrop & Structural Measurement Map**
6. **3D Outcrop / Structural Geometry Figures**
7. **Ranked Exploration Target Map**
8. **Field Verification Map**
9. **Traverse & Sampling Plan**
10. **Proposed Trench / Drill Planning Map**

Formats:

* PDF
* GeoTIFF where appropriate
* QGIS layout retained in the `.qgz`

---

# 9. Geological Interpretation Report

The Phase 05 geologist report should explain:

**Data**

* P1/L2/L3 coverage
* usable geological resolution
* data gaps

**Terrain geology**

* morphology
* drainage
* ridge/valley relationships
* structural controls

**Structural geology**

* dominant structural trends
* fault/fracture systems
* lineament domains
* intersections
* structural corridors

**3D outcrop geology**

* bedding
* joints
* faults
* veins
* structural sets
* stereonet/rose results

**Targets**

* target ID
* evidence
* confidence
* uncertainty
* recommendation

**Field verification**

* what must be checked
* where
* what measurement/sample is required

Importantly, the SOP states that a lineament is **not automatically a fault**, and interpretation requires supporting evidence, confidence and field validation.

---

# Recommended Phase 05 geologist handover structure

```text
PHASE_05_GEOLOGIST_DELIVERABLES/
│
├── 01_QGIS_MASTER/
│   ├── Phase05_Geology_2D_3D_Master.qgz
│   └── Styles_QML/
│
├── 02_BASE_RASTERS/
│   ├── P1_Orthomosaic/
│   ├── DTM/
│   ├── DSM/
│   └── LiDAR_Intensity/
│
├── 03_TERRAIN_DERIVATIVES/
│   ├── Hillshade_045/
│   ├── Hillshade_135/
│   ├── Hillshade_225/
│   ├── Hillshade_315/
│   ├── Slope/
│   ├── Curvature/
│   ├── LRM/
│   ├── TPI/
│   ├── TRI/
│   └── Aspect_Roughness/
│
├── 04_STRUCTURAL_INTERPRETATION/
│   └── Phase05_Geological_Interpretation.gpkg
│
├── 05_FRACTURE_ANALYSIS/
│   ├── Fracture_Density/
│   ├── Intersection_Density/
│   ├── Orientation_Domains/
│   └── Rose_Diagrams/
│
├── 06_3D_GEOLOGY/
│   ├── 3D_Outcrop_PointClouds/
│   ├── 3D_Meshes/
│   ├── Structural_Planes/
│   ├── Structural_Measurements/
│   └── Stereonets/
│
├── 07_TARGETS/
│   ├── Ranked_Targets.gpkg
│   └── Target_Register.xlsx
│
├── 08_FIELD_PLANNING/
│   ├── Field_Check_Points.gpkg
│   ├── Traverses.gpkg
│   ├── Sample_Plan.gpkg
│   ├── Trench_Plan.gpkg
│   └── Drill_Pad_Planning.gpkg
│
├── 09_MAPS/
│   ├── Geological_Interpretation.pdf
│   ├── Structural_Map.pdf
│   ├── Fracture_Density_Map.pdf
│   ├── Target_Map.pdf
│   └── Field_Planning_Map.pdf
│
└── 10_REPORT_QAQC/
    ├── Phase05_Geological_Interpretation_Report.pdf
    ├── Structural_Measurement_Report.pdf
    ├── QAQC_Report.pdf
    └── Metadata_Register.xlsx
```

This also aligns closely with the SOP's formal final-deliverables structure, which separately requires master LAS/LAZ, DTM/DSM/DOM, terrain derivatives, Structural GPKG, **3D Outcrop**, QGIS project/styles, maps, reports, QA/QC, metadata and field validation.

### The key requirement I would add to Phase 05

I would explicitly write the geology deliverable requirement as:

> **“Phase 05 shall deliver a fully packaged QGIS 2D/3D geological interpretation project integrating P1 orthomosaic, L2/L3 LiDAR point clouds, DTM/DSM and terrain derivatives with interpreted drainage, lineaments, faults, contacts, outcrops, fracture-density/intersection analysis, 3D structural measurements, ranked exploration targets and field traverse/sample/trench/drill planning layers.”**

That makes **3D QGIS geological mapping a required output**, rather than leaving it implicit under “3D outcrop” and “final QGIS project.”
