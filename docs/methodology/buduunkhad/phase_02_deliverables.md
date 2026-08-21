For **Phase 2 — Remote Sensing Preprocessing**, the geology-facing outputs should be more interpretation-oriented than Phase 1. Phase 1 built the trusted GIS foundation; **Phase 2 converts Sentinel-2, ASTER, KOMPSAT-2, ALOS/ASTER DEM and basemap data into geological support layers for alteration, lithology, structure, terrain, drainage, outcrop visibility and access planning**. The document explicitly states that these are **support evidence**, not proof of mineralization.

## A. Expected outputs from Phase 2

| #  | Expected output                                  | Format                  | Main geological use                                           |
| -- | ------------------------------------------------ | ----------------------- | ------------------------------------------------------------- |
| 1  | **Processed Sentinel-2 package**                 | GeoTIFF                 | Lithology / alteration / vegetation support                   |
| 2  | Sentinel Natural RGB                             | GeoTIFF                 | Surface context                                               |
| 3  | Sentinel geological SWIR–NIR–visible composite   | GeoTIFF                 | Lithology / alteration contrast                               |
| 4  | Sentinel lithology-index stack                   | GeoTIFF                 | Lithological / alteration support                             |
| 5  | Sentinel NDVI                                    | GeoTIFF                 | Vegetation masking                                            |
| 6  | Sentinel NDWI                                    | GeoTIFF                 | Water masking                                                 |
| 7  | Vegetation / water / shadow masks                | GeoTIFF                 | Remove misleading signatures                                  |
| 8  | **ASTER alteration raw scores**                  | Float32 GeoTIFF         | Alteration-support evidence                                   |
| 9  | ASTER porphyry alteration score                  | GeoTIFF                 | Porphyry-style alteration screening                           |
| 10 | ASTER alteration class map                       | GeoTIFF                 | Low / Moderate / High support                                 |
| 11 | ASTER high-support binary mask                   | GeoTIFF                 | Target-support screening                                      |
| 12 | ASTER individual mineral/alteration score layers | GeoTIFF                 | Sericite, clay, silica, iron oxide, chlorite, carbonate, etc. |
| 13 | **KOMPSAT-2 orthorectified PAN/MS**              | GeoTIFF                 | Detailed visual interpretation                                |
| 14 | KOMPSAT true-color composite                     | GeoTIFF                 | Surface / outcrop context                                     |
| 15 | KOMPSAT false-color composite                    | GeoTIFF                 | Vegetation / lithologic contrast                              |
| 16 | KOMPSAT pansharpened orthobasemap                | GeoTIFF                 | Outcrop, lineament, tracks, disturbance                       |
| 17 | KOMPSAT NDVI                                     | GeoTIFF                 | Outcrop visibility                                            |
| 18 | KOMPSAT lineament interpretation                 | GPKG                    | Structural-support layer                                      |
| 19 | KOMPSAT outcrop interpretation                   | GPKG                    | Outcrop mapping support                                       |
| 20 | Access track / disturbance mapping               | GPKG                    | Field planning                                                |
| 21 | **ALOS / ASTER DEM**                             | GeoTIFF                 | Regional terrain                                              |
| 22 | Multi-azimuth hillshade                          | GeoTIFF                 | Structural morphology                                         |
| 23 | Slope                                            | GeoTIFF                 | Structure / access / safety                                   |
| 24 | Aspect                                           | GeoTIFF                 | Terrain orientation                                           |
| 25 | Contours                                         | GPKG                    | Topographic planning                                          |
| 26 | Drainage network                                 | GPKG                    | Structural / geochemical follow-up                            |
| 27 | Watershed / catchments                           | GPKG                    | Stream-sediment targeting                                     |
| 28 | Terrain ruggedness                               | GeoTIFF                 | Exposure / access                                             |
| 29 | Curvature                                        | GeoTIFF                 | Structural / morphology support                               |
| 30 | Reprojected high-resolution basemap              | GeoTIFF                 | Outcrop / access / disturbance                                |
| 31 | Remote-sensing QA/QC package                     | XLSX/DOCX               | Traceability                                                  |
| 32 | Phase 3 handover package                         | Folders / raster / GPKG | Geological synthesis                                          |

The source defines the final EPSG:32647 package as Sentinel products, ASTER alteration outputs, KOMPSAT pansharpened imagery/NDVI/lineament-outcrop interpretation, ALOS terrain derivatives and the Remote Sensing QA/QC report.

---

# B. What should the geologists actually receive?

I would package the Phase 2 output as a **Remote Sensing Geological Interpretation Workspace**, rather than handing geologists dozens of disconnected rasters.

## 1. Phase 2 Geological QGIS Project

Recommended:

**`XV-023222_Buduunkhad_Phase2_RemoteSensing_Geology.qgz`**

Suggested layer organization:

```text
00_PROJECT_CONTROL
    License
    Buffers

01_BASEMAP_REFERENCE
    High Resolution RGB
    Google / Reference Basemap

02_SENTINEL2
    Natural RGB
    Geological RGB
    Lithology Index
    NDVI
    NDWI
    Vegetation Mask
    Water / Shadow Mask

03_ASTER_ALTERATION
    Sericite
    AlOH
    Clay
    Argillic
    Quartz
    Silicification
    Silica
    Iron Oxide
    Ferric
    Chlorite
    MgOH
    Carbonate
    Lithology Score
    Porphyry Alteration Score
    Alteration Class
    High-Support Binary Mask

04_KOMPSAT2
    Pansharpened RGB
    False Color
    NDVI
    Outcrop Interpretation
    Lineament Interpretation
    Access Tracks
    Disturbance

05_TERRAIN
    ALOS DEM
    ASTER GDEM
    Hillshade
    Slope
    Aspect
    Curvature
    Ruggedness
    Contours

06_DRAINAGE
    Drainage Network
    Watersheds

07_REMOTE_SENSING_INTERPRETATION

08_QAQC_CONFIDENCE

09_PHASE3_HANDOVER
```

All final spatial products are required to use **EPSG:32647**.

---

# 2. Sentinel Geological Interpretation Package

For the geology team, Sentinel should be delivered as a coherent set of interpretation layers.

### Mandatory

**Natural RGB**

* regional surface context

**Geological composite**

* B12 / B08 / B03

**Lithology-index product**

* B11/B12
* B08/B11
* B04/B03

**NDVI**

* vegetation masking

**NDWI**

* water masking

**Cloud / shadow / vegetation masks**

The source explicitly defines these products and their formulas/compositions.

### Geologist use

They should primarily answer:

* Where are exposed surfaces?
* Where are spectral/lithological contrasts?
* Where are vegetation effects masking geology?
* Where do broad alteration-support anomalies occur?
* Which zones deserve closer ASTER/KOMPSAT/geological comparison?

---

# 3. ASTER Alteration Package

This is probably the most important Phase 2 package for alteration screening.

The source calls for separate raw scores including:

* sericite
* AlOH
* clay
* argillic
* quartz
* silicification
* silica
* iron oxide
* ferric
* chlorite
* MgOH
* carbonate
* carbonate SWIR
* structural score
* lithology score

Then it creates a weighted:

**`score_porpyhry_alteration`**

followed by:

* raw Float32 score
* Low / Moderate / High class
* high-class binary mask.

For geologists, I would therefore deliver:

```text
ASTER_ALTERATION/
├── Raw_Scores/
├── Porphyry_Alteration_Score.tif
├── Porphyry_Alteration_Class.tif
├── High_Alteration_Support_Mask.tif
└── ASTER_QAQC.xlsx
```

### Important interpretation rule

The binary mask should **not** be called:

`Porphyry_Target`

Prefer:

**`ASTER_High_Alteration_Support`**

because the document explicitly says it is support evidence only.

---

# 4. KOMPSAT Detailed Geological Support Package

KOMPSAT becomes the higher-spatial-resolution visual layer for geologists.

The primary deliverable should be:

**`KOMPSAT2_Pansharpened_Orthobasemap`**

supported by:

* true-color RGB
* false-color NIR/Red/Green
* NDVI
* lineament interpretation
* outcrop interpretation
* access tracks
* disturbance polygons

The methodology specifically states that the pansharpened product is intended for:

* lineament interpretation
* outcrop mapping
* access road / track / disturbance mapping
* field-route planning.

---

# 5. Remote-Sensing Structural Interpretation GeoPackage

The existing Phase 2 methodology already calls for:

* `lineament_interpretation_line`
* `outcrop_interpretation_polygon`
* `access_track_line`
* `disturbance_surface_polygon`

I would expand the geology handover into:

**`XV-023222_Buduunkhad_Phase2_RS_Interpretation.gpkg`**

with:

```text
RS_Lineaments
RS_Outcrops
RS_Lithology_Contrast
RS_Alteration_Support
RS_Spectral_Anomalies
RS_Access_Tracks
RS_Disturbance
RS_Field_Check_Candidates
RS_Data_Limitations
```

But all interpreted layers should preserve the fields already required by the source:

* feature_id
* feature_type
* interpretation_basis
* source raw input
* source filename
* processing phase
* confidence
* validation status
* limitation
* reviewer/date.

---

# 6. Terrain / Structural Morphology Package

Phase 2 should provide geologists with a complete regional terrain package.

### DEM

* ALOS-PALSAR 12.5 m DEM
* ASTER GDEM

### Derivatives

* hillshade
* slope
* aspect
* contours
* ruggedness
* profile / plan curvature
* drainage
* watershed

The source explicitly defines these DEM final outputs.

### I would strengthen the hillshade requirement

Instead of delivering only one 315° hillshade, provide at least:

* 045°
* 090°
* 135°
* 315°

because the methodology already permits these additional azimuths for lineament visualization.

For geology, these should be viewed together when interpreting structural lineaments to reduce illumination bias.

---

# 7. Drainage / Watershed Geological Package

This is especially useful for later geochemistry.

Required:

**Drainage Network**

* streams / channels

**Watershed / Catchments**

* upstream source areas

The document specifically links this output to later **stream sediment / heavy mineral follow-up**.

For geology, I would make sure these are ready for later overlay with:

* stream-sediment samples
* heavy-mineral anomalies
* alteration zones
* structures
* lithology
* mineral occurrences.

---

# 8. Geological Remote-Sensing Anomaly Layer

This is one addition I would make explicit for the geologists.

The source provides all the input evidence but does not define one unified geological-anomaly database.

I recommend creating:

**`Phase2_RemoteSensing_Anomalies.gpkg`**

with polygons representing interpreted support anomalies.

Recommended attributes:

| Field               | Meaning                                      |
| ------------------- | -------------------------------------------- |
| `rs_id`             | Unique anomaly                               |
| `anomaly_type`      | alteration / lithology / structure / outcrop |
| `aster_support`     | yes/no/strength                              |
| `sentinel_support`  | yes/no/strength                              |
| `kompsat_support`   | yes/no/strength                              |
| `terrain_support`   | yes/no                                       |
| `lineament_support` | yes/no                                       |
| `confidence`        | high/medium/low                              |
| `validation_status` | unverified/field checked                     |
| `limitation`        | uncertainty                                  |
| `phase3_priority`   | high/medium/low                              |

This would be a **derived geologist-facing interpretation layer**, rather than a new remote-sensing measurement.

---

# 9. Phase 2 Remote Sensing Support Map Set

I would require at least:

1. **Sentinel Geological Composite Map**
2. **ASTER Alteration Support Map**
3. **ASTER High Alteration Support Map**
4. **KOMPSAT Orthobasemap / Outcrop Map**
5. **Remote-Sensing Lineament Map**
6. **Terrain / Hillshade Structural Map**
7. **Drainage & Watershed Map**
8. **Outcrop Visibility / Vegetation Mask Map**
9. **Remote-Sensing Integrated Support Map**
10. **Phase 3 Handover Evidence Map**

These maps are not individually named in the source as formal deliverables, so this is a recommended geology handover structure based on the Phase 2 outputs.

---

# 10. Phase 2 geologist interpretation register

Every interpreted anomaly should retain:

* source data
* processing method
* confidence
* limitations
* whether it has been validated

The methodology already mandates metadata such as source raw file, processing software/action, native/output CRS, pixel size, version, QA/QC status, validation status, confidence, limitation and reviewer.

For geology-facing interpretation, this is critical because:

**ASTER anomaly ≠ mapped alteration**
**Sentinel spectral contrast ≠ lithological contact**
**KOMPSAT lineament ≠ confirmed fault**

---

# 11. Should Phase 2 include 3D QGIS?

I would include it, but like Phase 1 it should be **regional terrain / remote-sensing visualization**, not detailed 3D structural geology.

Recommended QGIS 3D scene:

### `Phase2_RemoteSensing_3D_Context`

Use:

* ALOS DEM as terrain
* KOMPSAT pansharpened imagery draped over DEM
* Sentinel geology RGB draped over DEM
* ASTER alteration-support layer
* lineaments
* outcrop polygons
* drainage
* license boundary

This can help the geologist visually assess relationships such as:

* alteration anomaly + ridge
* lineament + linear valley
* spectral boundary + slope break
* exposed outcrop + structural corridor
* target + access constraints

However, **true 3D outcrop structural measurements should remain Phase 05**, because Phase 2 contains regional DEM/optical remote-sensing products rather than UAV-scale 3D point clouds.

---

# 12. Recommended geology handover folder

```text
PHASE_02_GEOLOGIST_DELIVERABLES/
│
├── 01_QGIS_MASTER/
│   ├── Phase2_RemoteSensing_Geology.qgz
│   └── Styles_QML/
│
├── 02_SENTINEL2/
│   ├── Natural_RGB/
│   ├── Geological_RGB/
│   ├── Lithology_Index/
│   ├── NDVI_NDWI/
│   └── Masks/
│
├── 03_ASTER_ALTERATION/
│   ├── Raw_Scores/
│   ├── Porphyry_Alteration_Score/
│   ├── Alteration_Class/
│   └── High_Support_Mask/
│
├── 04_KOMPSAT2/
│   ├── Orthorectified/
│   ├── Pansharpened/
│   ├── NDVI/
│   └── Interpretation/
│
├── 05_TERRAIN/
│   ├── DEM/
│   ├── Hillshade/
│   ├── Slope/
│   ├── Aspect/
│   ├── Curvature/
│   ├── Ruggedness/
│   └── Contours/
│
├── 06_DRAINAGE_WATERSHED/
│
├── 07_RS_INTERPRETATION/
│   ├── RS_Lineaments.gpkg
│   ├── RS_Outcrops.gpkg
│   ├── RS_Alteration_Support.gpkg
│   └── RS_Integrated_Anomalies.gpkg
│
├── 08_3D_CONTEXT/
│   └── QGIS_Regional_3D_Scene/
│
├── 09_MAPS/
│   ├── ASTER_Alteration_Support_Map.pdf
│   ├── Sentinel_Geology_Map.pdf
│   ├── KOMPSAT_Outcrop_Lineament_Map.pdf
│   ├── Terrain_Structure_Map.pdf
│   └── Integrated_RS_Support_Map.pdf
│
├── 10_QAQC/
│   ├── Sentinel_QAQC.xlsx
│   ├── ASTER_QAQC.xlsx
│   ├── KOMPSAT_QAQC.xlsx
│   ├── DEM_QAQC.xlsx
│   └── RemoteSensing_QAQC_Report.pdf
│
└── 11_PHASE3_HANDOVER/
```

This matches the formal Phase 3 handover structure in the guide: Sentinel processed products, ASTER alteration products, KOMPSAT orthobasemap/lineament outputs, terrain derivatives, basemap reference and QA/QC.

## Recommended Phase 2 deliverable statement

> **“Phase 2 shall deliver a QA/QC-controlled remote-sensing geological support package in EPSG:32647 comprising processed Sentinel-2 geological composites and masks, ASTER alteration-support indices and anomaly classes, KOMPSAT-2 orthorectified/pansharpened imagery with outcrop and lineament interpretation, DEM-derived terrain, drainage and watershed products, and an integrated QGIS project containing confidence-ranked remote-sensing support layers for Phase 3 geological synthesis and Phase 4 target ranking.”**

And I would make the final geological rule very explicit:

> **Phase 2 identifies where geological features should be investigated; it does not prove that mineralization exists.**

That is exactly the intent of the source: determine **where to check, what structures are visible, where alteration support exists, where terrain/access is favorable, and where Phase 3–4 should focus the detailed geological overlay**.
