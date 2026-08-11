**NET MINING GROUP**

**ДРОНЫ ӨГӨГДЛИЙН НЭГДСЭН PHASE SOP**

L2/L3 LiDAR, P1 нислэг ба Metashape, QGIS геологийн тайлал, 3D outcrop болон AI preview

**Дэлгэрэнгүй нэгдсэн хувилбар**

| Талбар | Агуулга |
| ----- | ----- |
| Баримт бичгийн төрөл | Стандарт ажиллагааны нэгдсэн заавар (SOP) |
| Хувилбар | v1.1 \- Expanded detailed edition |
| Огноо | 2026-08-05 |
| Хамрах сенсор | DJI Zenmuse L2; Zenmuse L3; Zenmuse P1 35 мм; DJI DL 50 мм LS ASPH |
| Үндсэн программ | DJI Terra; Agisoft Metashape Professional; QGIS; GDAL/OSGeo4W; шаардлагатай үед PDAL, CloudCompare, GRASS, SAGA, WhiteboxTools |
| Эцсийн зорилго | Bare-earth DTM/DEM, hillshade, slope, curvature/LRM/TPI/TRI, drainage, lineament, fracture density, 3D outcrop, structural target болон AI geological interpretation package |
| Үндсэн зарчим | Original raw data-г өөрчлөхгүй; master/derived/preview бүтээгдэхүүнийг салгаж, phase gate, version control, independent QA/QC, field validation-тай ажиллана. |

| Чухал: AI preview нь master data биш. Албан эх нь approved LAS/LAZ, master GeoTIFF, GeoPackage database, processing report, checkpoint table болон version register байна. |
| :---- |

# **БАРИМТ БИЧГИЙН ХЯНАЛТ**

| Үзүүлэлт | Мэдээлэл |
| ----- | ----- |
| Document owner | Drone / GIS / Exploration Data team |
| Technical reviewers | GIS/Data analyst, Drone lead, Geologist, Chief geologist |
| Approval authority | Project manager / Chief geologist |
| Review frequency | Программ, сенсор, CRS/height standard эсвэл production workflow өөрчлөгдөх бүрд |
| Master copy | Read-only approved DOCX/PDF болон document register |
| Working copy | Version-controlled editable DOCX |

## **Хувилбарын түүх**

| Хувилбар | Огноо | Өөрчлөлт |
| :---: | ----- | ----- |
| v1.0 | 2026-08-05 | Phase 5.0-5.10-ийн товч нэгдсэн бүтэц үүсгэсэн. |
| v1.1 | 2026-08-05 | Өмнөх L2/L3, P1, Metashape, backup, QGIS, structural geology, AI preview баримтуудын нарийвчилсан алхам, тохиргоо, decision matrix, checklist, layer schema болон acceptance threshold-ийг phase бүрт дэлгэрүүлэн нэгтгэсэн. |

## **Хэрэглэх заавар**

* Энэ SOP нь нэг төсөлд бүх хэсгийг заавал ижил хэмжээнд хэрэглэхийг шаардахгүй. Phase бүрийн “Applicability” болон decision gate-ийг ашиглаж шаардлагатай sensor/workflow-ийг сонгоно.  
* L2/L3 raw өгөгдлийг proprietary форматтай үед DJI Terra reconstruction шат шаардлагатай. DJI Terra-аас гарсан master LAS/GeoTIFF-ээс хойших terrain, drainage, lineament, AI preview ажлыг open-source орчинд гүйцэтгэж болно.  
* P1 processing-ийн баталсан project workflow нь Metashape байна. Өмнөх жишээ баримтад DJI Terra P1 processing орсон боловч энэхүү SOP-д P1 \= Metashape, L2/L3 \= DJI Terra гэсэн үндсэн production стандарт мөрдөнө.  
* Баримтад орсон numerical threshold нь source SOP-уудын operational/QA утга. Төслийн approved survey specification илүү хатуу бол төслийн шаардлагыг давуу мөрдөнө.

# **АГУУЛГА**

**1\.** 1\. Нэгдсэн зорилго, бүтээгдэхүүн ба phase архитектур

**2\.** 2\. Үүрэг, хариуцлага, phase gate ба QA статус

**3\.** 3\. Master folder, нэршил, version control ба traceability

**4\.** PHASE 5.0 \- Project control, CRS/height decision ба data intake

**5\.** PHASE 5.1 \- Нислэгийн төлөвлөлт, GCP/CP ба field acquisition

**6\.** PHASE 5.2 \- Raw backup, checksum, handover ба SD card release

**7\.** PHASE 5.3 \- L2/L3 DJI Terra reconstruction, classification ба QC

**8\.** PHASE 5.4 \- P1 Metashape processing, georeference ба QA/QC

**9\.** PHASE 5.5 \- Нэгдсэн point cloud/raster QA, GCP/CP decision ба LiDAR-P1 comparison

**10\.** PHASE 5.6 \- QGIS master project, DTM/DEM ба terrain derivative

**11\.** PHASE 5.7 \- Drainage, lineament, fracture density ба target ranking

**12\.** PHASE 5.8 \- 3D outcrop, structural measurement ба field validation

**13\.** PHASE 5.9 \- QGIS AI geological interpretation package

**14\.** PHASE 5.10 \- Geological integration, final deliverable ба archive

**15\.** Appendix A \- Daily/phase checklists

**16\.** Appendix B \- GeoPackage layer schema

**17\.** Appendix C \- Metadata, processing register ба error table templates

**18\.** Appendix D \- File naming examples ба source document register

# **1\. Нэгдсэн зорилго, бүтээгдэхүүн ба phase архитектур**

Энэхүү SOP нь L2/L3 LiDAR болон P1 RGB нислэгийн raw өгөгдлийг хүлээн авахаас эхлэн structural geology бүтээгдэхүүн, AI preview, field verification болон final archive хүртэлх ажлыг нэг мөр phase дарааллаар удирдана. Үндсэн зорилго нь 7 геологийн бүтээгдэхүүнийг гаргахын зэрэгцээ эх файл, координат, өндрийн сан, processing parameter, QA/QC болон final interpretation-ийн мөрөөр бүрэн traceability хадгалах явдал юм.

## **1.1 Гаргах үндсэн 7 бүтээгдэхүүн**

| № | Бүтээгдэхүүн | Үндсэн эх | Эрэл хайгуулын хэрэглээ |
| :---: | ----- | ----- | ----- |
| 1 | Bare-earth DTM/DEM | Ground-classified L2/L3 point cloud | Ил гарц, хучаас, micro-relief, terrain context, drainage суурь |
| 2 | Multi-azimuth hillshade | Approved DTM/DEM | Fault, fracture, scarp, linear valley, ridge илрүүлэх |
| 3 | Slope / break-in-slope | Approved DTM/DEM | Contact, dyke-like ridge, fault scarp, cliff, trench edge ялгах |
| 4 | Curvature / LRM / TPI / TRI | Approved DTM/DEM | Fold hinge candidate, ridge-valley morphology, жижиг scarp/old working тодруулах |
| 5 | Lineament extraction | Hillshade, slope, RGB, drainage, intensity, terrain indices | Structural fabric, corridor, fault/fracture/contact candidate |
| 6 | Fracture density / intersection | QA/QC хийсэн lineament layer | Ore-fluid pathway candidate, jog/intersection hotspot, target ranking |
| 7 | 3D outcrop | L3/L2/P1 point cloud, mesh, oblique images | Joint, vein, bedding, fault plane-ийн strike-dip, spacing, persistence, width |

## **1.2 Sensor бүрийн үүрэг**

| Sensor / data | Primary role | Secondary role | Хязгаарлалт |
| ----- | ----- | ----- | ----- |
| L3 LiDAR \+ dual RGB | Regional reconnaissance, bare-earth terrain, high-density context, long-range acquisition | RGB context, outcrop/terrain 3D | Хүдэржилтийг шууд тодорхойлохгүй; L3-specific public exploration cases хязгаарлагдмал |
| L2 LiDAR \+ RGB | Prospect/detail terrain, vegetation penetration, DTM, intensity | Structural drainage, outcrop point cloud | Ground classification болон strip/POS чанарт мэдрэмтгий |
| P1 35 мм | 0.4 см/px detail RGB, trench, vein, fault exposure | DSM, dense point cloud, sample targeting | Ургамлын доорх terrain харуулахгүй; low-flight geometry/blur эрсдэлтэй |
| P1 DL 50 мм | ≈0.28 см/px ultra-detail RGB | Very fine veinlet/fracture/outcrop documentation | Нарийн FOV, олон зураг, processing ачаалал, blur эрсдэл өндөр |

## **1.3 Нэгдсэн phase map**

| Phase | Нэр | Үндсэн ажиллагаа | Үндсэн output | Gate |
| :---: | ----- | ----- | ----- | ----- |
| 5.0 | Project control | CRS/height, input register, folder, readiness | Project register, input checklist | INPUT READY |
| 5.1 | Flight & field | L2/L3/P1 planning, GCP/CP, acquisition | Raw mission, field log | FLIGHT ACCEPTED |
| 5.2 | Raw protection | 3-copy backup, count/size/checksum, handover | Protected raw, checksum log | RAW PROTECTED |
| 5.3 | L2/L3 processing | Terra POS/PPK, LiDAR, RGB, ground class | LAS, DTM, DSM, DOM, report | LIDAR MASTER |
| 5.4 | P1 processing | Metashape alignment, depth, point cloud, DSM, ortho, georef | Ortho, DSM, LAZ, report | P1 MASTER |
| 5.5 | Integrated QA | Check points, issue mapping, LiDAR-P1 comparison | QA layers, error tables | MASTER APPROVED |
| 5.6 | Terrain products | QGIS DTM, hillshade, slope, curvature, LRM/TPI/TRI | Master terrain derivatives | TERRAIN ACCEPTED |
| 5.7 | Interpretation | Drainage, lineament, density, target areas | Structural GPKG | GEOLOGIST REVIEW |
| 5.8 | 3D outcrop | ROI, plane/facet, strike-dip, spacing, trace | 3D structural measurements | MEASUREMENT ACCEPTED |
| 5.9 | AI package | 12 см/px, 4096 tiles, overlays, metadata, index | AI geological preview set | AI PACKAGE PASS |
| 5.10 | Integration | Support data, field validation, final deliverable/archive | Maps, GPKG, reports, archive | FINAL APPROVAL |

## **1.4 Үндсэн зарчим**

* Original raw data, original LAS/LAZ болон first approved master бүтээгдэхүүнийг хэзээ ч overwrite хийхгүй.  
* Нэг төсөл \= нэг horizontal CRS \+ нэг vertical height system. Өөр zone/datum-тай блокийг шууд нэг mosaic болгон холихгүй.  
* GCP нь adjustment-д нөлөөлнө; Check Point нь үр дүнг өөрчлөхгүйгээр бодит алдааг шалгана. Final accuracy-г independent Check Point-оор тайлагнана.  
* Ground-classified DTM/DEM нь terrain derivative, drainage, lineament morphology-ийн primary source; DSM нь vegetation/object context.  
* Lineament нь fault гэсэн баталгаа биш. Evidence, confidence, artificial-feature exclusion болон field validation заавал байна.  
* AI preview нь тайлбарын туслах бүтээгдэхүүн; master resolution-ийг нэмэгдүүлсэн мэт ойлгуулахгүй, source resolution/resampled status-ийг metadata-д бичнэ.

| Хязгаарлалт: LiDAR, RGB болон AI нь mineralogy, grade, ore continuity-г өөрсдөө батлахгүй. Structural interpretation-ийг geological map, assay, alteration, geochemistry, geophysics, field measurements болон sample data-тай нэгтгэнэ. |
| :---- |

# **2\. Үүрэг, хариуцлага, phase gate ба QA статус**

## **2.1 Үүргийн матриц**

| Үүрэг | Үндсэн хариуцлага | Заавал гаргах нотолгоо | Approve эрх |
| ----- | ----- | ----- | ----- |
| Drone operator | Mission plan хэрэгжүүлэх; RTK/PPK, weather, battery, sensor settings; raw handover | Flight log, mission KMZ, setting screenshot, raw folder | Flight self-check |
| Survey/GNSS | Base coordinate, antenna height, GCP/CP, height type, occupation quality | Coordinate sheet, raw GNSS, point photo, field note | Survey data release |
| Data manager | Folder, backup, checksum, file register, version control, raw release | Input register, checksum log, handover form | RAW PROTECTED gate |
| GIS/Data analyst | Terra/Metashape/QGIS processing, QA/QC, derived products, metadata | Processing report, action log, issue layer, exports | Technical recommendation |
| Geologist | Lineament, drainage, target, 3D structural interpretation, field plan | GPKG, confidence, target rationale, field-check tasks | Interpretation review |
| Reviewer/Chief geologist | Phase gate, acceptance, reprocess/refly/final decision | Signed checklist, issue disposition, approval status | Final approval |

## **2.2 Phase gate-ийн ажиллагаа**

**1\.** Оператор тухайн phase-ийн checklist, output register, processing report болон issue list-ийг бүрдүүлнэ.

**2\.** Reviewer mandatory шалгуурыг PASS/REVIEW/FAIL гэж ангилна.

**3\.** FAIL болсон critical issue-г “accepted with note” болгон хаахгүй. Reprocess, reclassify, re-export эсвэл refly action үүсгэнэ.

**4\.** REVIEW статус зөвхөн minor, тайлбарлагдсан, эрлийн шийдвэрт нөлөө хязгаарлагдмал зөрүүнд хэрэглэнэ.

**5\.** Gate pass болсон output-ийн файлын hash/version-ийг бүртгэж дараагийн phase-ийн input болгон freeze хийнэ.

## **2.3 PASS / REVIEW / FAIL**

| Статус | Нөхцөл | Жишээ | Шийдвэр |
| :---: | ----- | ----- | ----- |
| PASS | Mandatory шалгуур бүрэн хангасан | CRS/datum зөв, QA thresholds дотор, metadata бүрэн | Дараагийн phase |
| REVIEW | Minor issue, тайлбарлагдсан, workaround/uncertainty documented | Edge NoData, limited low-density zone, minor color variation | Reviewer sign-off |
| FAIL | Geometry, position, height, coverage, raw integrity эсвэл traceability-ийн ноцтой алдаа | Wrong UTM, large strip mismatch, blur, missing raw, unknown height type | Reprocess/refly; gate хаахгүй |

## **2.4 Issue log minimum fields**

| Field | Тайлбар |
| ----- | ----- |
| issue\_id | Unique ID: QA001, QA002 ... |
| phase | 5.0-5.10 |
| block/mission | Аль block/mission-д хамаарах |
| issue\_type | raw\_missing, crs, datum, strip, noise, classification, blur, seamline, metadata ... |
| severity | critical / high / medium / low |
| evidence | Screenshot, profile, report page, point residual |
| action | reprocess / reclassify / re-export / refly / accept\_with\_note |
| owner | Action хариуцагч |
| status | open / in progress / corrected / accepted / rejected |
| closed\_by/date | Хаасан хүн, огноо |

# **3\. Master folder, нэршил, version control ба traceability**

## **3.1 Master folder structure**

PROJECT\_NAME/  
├── 00\_Project\_Control/  
│   ├── Project\_Register/  
│   ├── Input\_File\_Register/  
│   ├── Processing\_Action\_Log/  
│   ├── Issue\_Log/  
│   ├── Version\_Register/  
│   └── Approval/  
├── 01\_Raw\_Data/  
│   ├── L2/  
│   ├── L3/  
│   ├── P1\_35mm/  
│   ├── P1\_50mm/  
│   └── GCP\_Check\_Base\_GNSS/  
├── 02\_Backup\_Raw/  
├── 03\_Field\_Flight\_Log\_GCP/  
├── 04\_DJI\_Terra\_L2\_L3/  
├── 05\_Metashape\_P1/  
├── 06\_Master\_PointCloud\_Raster/  
├── 07\_QA\_QC/  
├── 08\_Terrain\_Products/  
├── 09\_GPKG\_Interpretation/  
├── 10\_3D\_Outcrop/  
├── 11\_AI\_Preview\_ChatGPT/  
├── 12\_Reports/  
└── 13\_Final\_Deliverables/

## **3.2 Raw naming convention**

Үндсэн бүтэц: YYYYMMDD\_PROJECT\_BLOCK\_SENSOR\_MISSION\_STATUS

| Component | Жишээ | Дүрэм |
| ----- | ----- | ----- |
| YYYYMMDD | 20260805 | Нислэгийн бодит огноо |
| PROJECT | BUDUUNKHAD | Project code; space хэрэглэхгүй |
| BLOCK | B001 | Unique, zero-padded |
| SENSOR | L3 / L2 / P1\_35 / P1\_50 | Sensor/lens тодорхой |
| MISSION | M001 | Тухайн block-ийн mission sequence |
| STATUS | RAW / R01 / REPEAT01 | Raw эсвэл repeat flight |

20260805\_BUDUUNKHAD\_B001\_L3\_M001\_RAW  
20260805\_BUDUUNKHAD\_B017\_P1\_35\_M002\_REPEAT01

## **3.3 Processed output naming**

| Output | Нэршлийн жишээ |
| ----- | ----- |
| Original LAS | BUDUUNKHAD\_B001\_L3\_LAS\_original\_UTM47N\_HAE.las |
| Corrected LAS | BUDUUNKHAD\_B001\_L3\_LAS\_corrected\_v02\_UTM47N\_HAE.laz |
| DTM | BUDUUNKHAD\_B001\_L3\_DTM\_025m\_UTM47N\_HAE\_v01.tif |
| P1 35 мм ortho | P1\_GSD04\_B017\_ORTHO\_20260805\_v01.tif |
| P1 50 мм ortho | P1\_GSD028\_B017\_ORTHO\_20260805\_v01.tif |
| Lineament GPKG | BUDUUNKHAD\_Structural\_Interpretation\_UTM47N\_v03.gpkg |
| AI tile | BUDUUNKHAD\_B001\_T001\_RGB\_12cm\_4096\_v01.tif |

## **3.4 Version control**

* Original гэсэн suffix-тэй output-ийг өөрчлөхгүй.  
* Processing parameter өөрчилж дахин гаргасан бол corrected\_v01, corrected\_v02 гэх мэт дараалал хэрэглэнэ.  
* Final approved output-д “final” гэдэг үгийг дангаар хэрэглэхгүй; approved version number болон approval date/register ID ашиглана.  
* Repeat flight нь хуучин mission-ийг overwrite хийхгүй. M001\_REPEAT01, M001\_REPEAT02 гэх мэт тусдаа хадгална.  
* QGIS project, QML style, GPKG schema болон report-ийн хувилбарыг output version-той уялдуулна.

## **3.5 Raw хамгаалалтын хориг**

| Хориглоно: 01\_Raw\_Data болон 02\_Backup\_Raw доторх файлын нэр өөрчлөх, дотоод файл устгах, LDR/IMU/RTK/JPG-г салгах, original LAS/GeoTIFF дээр шууд засвар хадгалах, backup баталгаажаагүй үед SD card format хийх. |
| :---- |

# **PHASE 5.0 \- PROJECT CONTROL, CRS/HEIGHT DECISION БА DATA INTAKE**

| Талбар | Агуулга |
| ----- | ----- |
| Зорилго | Төсөл, sensor, block, CRS, vertical height, base/GCP/CP, input completeness болон processing readiness-ийг баталгаажуулах. |
| Үндсэн input | Project brief, boundary, planned sensors, survey specification, existing GIS layers, raw/field delivery. |
| Үндсэн output | Project register, CRS/height decision record, input register, folder structure, readiness checklist. |
| Phase gate | INPUT READY |

## **5.0.1 Project register үүсгэх**

**1\.** Project code, license/area name, total area, block count, sensor availability, expected products болон delivery deadline-ийг бүртгэнэ.

**2\.** Block ID болон mission ID-ийн unique sequence тогтооно. 3800 га зэрэг том production талбайд B001, B002 ... хэлбэрээр давхардахгүй ID хэрэглэнэ.

**3\.** Sensor-to-purpose matrix гаргана: L3 regional reconnaissance; L2 conditional/detail terrain; P1 35 мм detail; P1 50 мм ultra-detail.

**4\.** Responsible operator, data manager, analyst, geologist, reviewer болон approval authority-г нэрлэнэ.

**5\.** Project folder болон register-ийг үүсгэж read/write permission, storage capacity, processing workstation readiness-ийг шалгана.

## **5.0.2 Horizontal CRS сонголт**

Монгол орон 84°-120°E орчимд WGS84 / UTM 45N-50N зурвасыг хамарна. Төслийн гол уртрагаар zone сонгож бүх блокт нэг хэвтээ CRS хэрэглэнэ. Zone boundary-д талбай том тархсан бол геодезичтэй тусгай projection эсвэл dataset split-ийг тохирно.

| UTM zone | Уртраг | EPSG | Ерөнхий нутаг |
| :---: | ----- | ----- | ----- |
| 45N | 84°-90°E | 32645 | Баян-Өлгийн баруун хэсэг |
| 46N | 90°-96°E | 32646 | Ховд, Увс, Баян-Өлгийн зүүн, баруун Завхан/Говь-Алтай |
| 47N | 96°-102°E | 32647 | Завхан, Говь-Алтай, Баянхонгор, баруун Архангай/Хөвсгөл |
| 48N | 102°-108°E | 32648 | Улаанбаатар, Төв, Өвөрхангай, Дундговь, Орхон, Сэлэнгэ, баруун Өмнөговь |
| 49N | 108°-114°E | 32649 | Хэнтий, Дорноговь, Говьсүмбэр, баруун Сүхбаатар, зүүн Өмнөговь |
| 50N | 114°-120°E | 32650 | Дорнод, Сүхбаатарын зүүн хэсэг |

| Дүрэм: EPSG:4326-г зөвхөн KML, data exchange, overview-д хэрэглэнэ. DEM, slope, drainage, area/length, 0.12 м pixel export болон structural measurement-д projected CRS хэрэглэнэ. |
| :---- |

## **5.0.3 Vertical height system**

| Height system | Хэрэглэх нөхцөл | Анхаарах зүйл |
| ----- | ----- | ----- |
| WGS84 ellipsoidal height (HAE) | RTK/P1 camera coordinates, internal consistency, change monitoring | Далайн түвшний өндөр биш; report/file name-д HAE гэж бичнэ |
| EGM2008 orthometric | External exchange, general mapping | Монголын national height-тэй local зөрүү байж болно |
| Монголын geoid 2012 | National/official height connection | Terra/Metashape compatibility, converted grid, version-ийг document хийнэ |
| Local/project datum | Existing mine/survey network | Transformation parameters, benchmarks required |
| Unknown | Зөвхөн morphology preview | GCP, volume, absolute Z QA-д ашиглахгүй |

* Base Z ellipsoidal, GCP/CP Z orthometric бол шууд холихгүй. Нэг height system-д хөрвүүлж байж ашиглана.  
* Geoid file name, version, software, grid coverage болон conversion method-ийг README/register-д бичнэ.  
* Блокуудыг өөр height system-д боловсруулбал mosaic seam нь “system Z shift” шиг харагдана.

## **5.0.4 Input minimum checklist**

| Input | Minimum requirement | Шалгах арга | Critical? |
| ----- | ----- | ----- | ----- |
| L2/L3 mission folder | LDR, IMU, GNSS/support, calibration, RPT, JPG бүрэн | File list/count/size | YES |
| P1 images | JPG processing; DNG archive; numbering/timestamps complete | Folder scan, EXIF | YES |
| Boundary | KML/KMZ/GPKG; CRS known | QGIS overlay | YES |
| Base/PPK | RINEX/DAT/RTCM/OEM, coordinate, antenna height, coverage time | GNSS log | Conditional |
| GCP/CP | ID, X,Y,Z, height type, accuracy, photo | Field sheet/CSV | Conditional |
| Flight report | RTK/IMU/coverage/setting evidence | Report/screenshot | YES |
| Existing GIS | Geology, occurrence, DEM, road, sample, geochemistry | QGIS catalog | Recommended |

## **5.0.5 Processing workstation readiness**

| Component | Minimum | Recommended production |
| ----- | ----- | ----- |
| RAM | 32-64 GB | 64-128 GB; P1 1000+ image/detail block-д 128 GB |
| GPU | NVIDIA compute capability 6.1+, 4 GB VRAM | 8-24 GB VRAM |
| Storage | Raw-ийн 3x чөлөөт зай | NVMe SSD; LiDAR block 100-300 GB, P1 block 300-500 GB |
| Terra | L2 v3.4.0+; L3 v5.1.0+ | Бүх block-д ижил version |
| Metashape | Professional 2.3.1 workflow | Нэг project/lens group; local SSD |
| QGIS | Current approved version | Project/plugin/provider version documented |

| Version consistency: Нэг төслийн блокуудыг өөр өөр Terra/Metashape algorithm version-оор боловсруулах нь calibration, classification, surface model-ийн systematic ялгаа үүсгэж болно. Version шинэчилсэн бол comparability review эсвэл full reprocessing decision гаргана. |
| :---- |

## **5.0.6 Gate checklist \- INPUT READY**

□ Project/block/mission ID unique.

□ Horizontal CRS баталгаажсан.

□ Vertical height system баталгаажсан.

□ Base/GCP/CP height type тодорхой.

□ Raw/support file completeness шалгагдсан.

□ Storage/workstation/license бэлэн.

□ Project register, folder, issue log үүссэн.

□ Reviewer INPUT READY статус өгсөн.

# **PHASE 5.1 \- НИСЛЭГИЙН ТӨЛӨВЛӨЛТ, GCP/CP БА FIELD ACQUISITION**

| Талбар | Агуулга |
| ----- | ----- |
| Зорилго | Геологийн зорилгод тохирсон L2/L3/P1 mission plan үүсгэж, RTK/PPK, overlap, return/scan mode, weather, GCP/CP, nadir/oblique acquisition-ийг баримтжуулах. |
| Үндсэн input | Priority/target polygons, DTM, access, safety constraints, equipment, survey plan. |
| Үндсэн output | Mission files, raw data, flight log, setting screenshots, GCP/CP coordinates/photos. |
| Phase gate | FLIGHT ACCEPTED |

## **5.1.1 Deposit/structural objective тодорхойлох**

| Objective | Үндсэн sensor/mission | Expected evidence |
| ----- | ----- | ----- |
| Regional fault/dyke/contact corridor | L3 regional terrain mapping | Bare-earth morphology, lineament fabric, drainage |
| Vegetated/covered prospect DTM | L2/L3 multi-return | Ground return, local relief, valley/ridge |
| Trench/vein/fault exposure detail | P1 35 мм | 0.4 см RGB, fracture/vein trace |
| Very fine veinlet/sample target | P1 50 мм | ≈0.28 см RGB detail |
| Cliff/trench wall structural plane | L3/L2 oblique \+ P1 oblique | 3D surface, texture, plane orientation |

## **5.1.2 L2 return mode ба side overlap decision**

| Нөхцөл | Return mode | Side overlap | Тайлбар |
| ----- | ----- | ----- | ----- |
| Хурдан preview, ил задгай тал | Single/Dual | 30-40% | Final DTM-д хангалтгүй байж болно |
| Ерөнхий structural mapping | Triple | 40-50% | L2-ийн үндсэн balanced setting |
| Жалга, ridge, fault scarp | Triple | 50-60% | Occlusion ба terrain continuity сайжруулна |
| Бут/ургамалтай, ground чухал | Penta боломжтой бол | 50-60% | File/processing ихсэнэ |
| Жижиг high-priority target | Triple/Penta | 70-80% | Бүх талбайд бус, зөвхөн ROI |

| L3 return rule: L3 нь L2-оос өөр return capability-тэй. L3 дээр sensor/firmware-д боломжит multi-return setting-ийг mission objective-д тохируулж сонгон, actual return count-ийг mission parameters болон LAS Number of Returns/Return Number attribute-аар баталгаажуулна. L2-ийн “Penta” нэршлийг L3-д шууд хуулж болохгүй. |
| :---- |

## **5.1.3 Scan mode ба terrain acquisition**

| Mode / арга | Хэрэглэх нөхцөл | Анхаарах зүйл |
| ----- | ----- | ----- |
| Repetitive / Linear | Regional mapping, uniform DTM/DSM | Жигд point pattern; үндсэн production |
| Non-repetitive / Star-shaped | Cliff, trench wall, complex/oblique surface | Нэмэлт mission; uniform regional block-тэй тусад нь |
| Cross-line | Strip/boresight QA, structural direction bias багасгах | Main line-тэй огтлолцох verification line |
| Terrain Follow | Relief variation, constant AGL/density | DEM quality, obstacle clearance, RTH highest point |
| Oblique acquisition | Vertical wall/outcrop/fault face | Nadir mission-оос тусдаа folder/mission |

## **5.1.4 P1 35 мм detail zone \- 0.4 см/px**

| Үзүүлэлт | Стандарт | Operational note |
| ----- | ----- | ----- |
| Block | 100-115 м × 100-115 м | 1-1.3 га; 1 block \= 1 mission |
| Height | ≈32 м AGL | 35-40 м AGL safety adjustment үед GSD муудна |
| Overlap | Front 90%, Side 85% | Rocky/steep terrain-д хадгална |
| Speed | 2.5-4.0 м/с | Wind/light муу үед 2.0-2.5 м/с |
| Gimbal | \-90° nadir | \-45°/-60° oblique тусдаа mission |
| Image | JPG \+ DNG | JPG processing; DNG archive |
| RTK | FIX | FLOAT/SINGLE үед үндсэн mapping эхлүүлэхгүй |
| GCP/CP | 5 GCP \+ 1-2 CP | Corners 10-15 м inward \+ center \+ independent CP |

## **5.1.5 P1 DL 50 мм detail zone \- ≈0.28 см/px**

| Үзүүлэлт | Стандарт | Operational note |
| ----- | ----- | ----- |
| Block | 80-100 м × 80-100 м | 60×60 м ultra-detail; 100×100 м max context |
| Height | 32 м AGL | 35-40 м AGL safety үед ≈0.31-0.35 см/px |
| Overlap | Front 90%, Side 85% | Зураг хоорондын зай богино |
| Speed | 1.8-2.2 м/с | Wind/light муу үед 1.5-1.8 м/с |
| Gimbal | \-90° nadir | \-45°/-60° oblique, 2-3 directions |
| Camera | ISO 100; f/5.6-f/8; ≥1/1000 s; fixed WB | 50 мм blur эрсдэл өндөр |
| Image | JPG \+ DNG | JPG processing; DNG archive |
| GCP/CP | 5 GCP \+ 1-2 CP | 40-50 см marker |

## **5.1.6 Camera/light adjustment**

| Гэрлийн нөхцөл | 35 мм guideline | 50 мм guideline | Шийдвэр |
| ----- | ----- | ----- | ----- |
| Хурц нарлаг | ISO100, f/7.1-f/8, 1/1250-1/2000, 2.5-4 м/с | ISO100, f/7.1-f/8, 1/1250-1/2000, 1.8-2.2 м/с | Fixed Sunny WB |
| Нимгэн үүлтэй | ISO100, f/6.3-f/7.1, 1/1000-1/1600 | ISO100, f/6.3-f/7.1, 1/1000-1/1600 | WB-г block дуустал солихгүй |
| Жигд үүлэрхэг | ISO100, f/5.6-f/6.3, 1/800-1/1250 | ISO100, f/5.6-f/6.3, 1/1000-1/1250 | Fixed Cloudy WB |
| Бараан үүлэрхэг | ISO≤200, f/5.6, ≥1/800, 2-2.5 м/с | ISO≤200, f/5.6, ≥1/1000, 1.5-1.8 м/с | Test photo fail бол хойшлуулах |

## **5.1.7 Нислэгийн цаг, салхи, temperature ба battery**

| Нөхцөл | Decision | Required action |
| ----- | ----- | ----- |
| Нарны өндөр ≥30°, боломжтой 35-60° | Үндсэн orthomosaic | Зуны жишиг 10:30-15:30; test photo |
| 0-5 м/с wind | Normal | Base speed/overlap |
| 5-7 м/с | Caution | Speed бууруулна, block багасгана, shutter хурд, reserve нэмнэ |
| 7-8 м/с stable, no gust | Conditional | Small test block; line tracking/blur шалгана |
| \>8 м/с эсвэл gust \>10 м/с | No mapping | Нислэг хойшлуулна |
| Бороо, нойтон цас, манан, утаа, dust, lens fog | No flight / stop | Линз хуурай, visibility restore, test photo repeat |
| \-10...0°C | Caution | Battery warm, short block, start 90-100%, return ≥40% |
| \>+35°C | Caution | Shade/cooling, battery monitoring |
| Battery | Internal minimum | Start 90-100%; normal return ≥35%; landing ≥25-30% |

## **5.1.8 GCP/Check Point layout ба marker**

| Item | Requirement |
| ----- | ----- |
| Layout | 4 corner GCP-ийг boundary-гаас 10-15 м дотогш; 1 center GCP; CP-ийг control geometry-ээс тусдаа байрлуулах |
| Marker | 40×40 см minimum; 50×50 см preferred; high contrast; center unambiguous |
| Surface | Тэгш, хатуу, хөдөлгөөнгүй, ил задгай; trench wall/loose rock/vehicle дээр биш |
| Measurement | RTK FIX; 30-60 sec; repeat at least twice |
| Accuracy | Horizontal 2-3 см or better; vertical 3-5 см or better |
| Record | Point ID, type, E,N,Z, height type, CRS, H/V accuracy, time, operator, close/context photo |

## **5.1.9 Field acquisition sequence**

**1\.** QGIS дээр flight block, takeoff/landing, highest terrain, access, exclusion zone, RTH height болон GCP/CP layout-ийг бэлтгэнэ.

**2\.** Marker байрлуулж RTK FIX хэмжилт, close/context photo, field sheet бөглөнө.

**3\.** Sensor, lens, storage, RTK, IMU, terrain follow, return/scan mode, overlap, speed, gimbal, camera settings болон battery-г шалгана.

**4\.** 1-3 test photo эсвэл test strip авч sharpness, exposure, WB, blur, density/coverage indication шалгана.

**5\.** Main nadir mapping mission гүйцэтгэнэ.

**6\.** Хэрэгтэй бол oblique/cross-line/detail mission-ийг тусдаа mission ID/folder-оор гүйцэтгэнэ.

**7\.** Mission дуусмагц marker moved/shadowed эсэх, log/report completeness болон raw folder-ийг шалгана.

## **5.1.10 Шууд зогсоох шалгуур**

□ RTK FIX алдагдаж FLOAT/SINGLE болсон.

□ P1 35 мм shutter \<1/800 s эсвэл P1 50 мм shutter \<1/1000 s болсон.

□ Test photo дээр motion blur, over/under exposure, heavy noise.

□ Нар/үүл хурдан солигдож block дотор radiometry огцом өөрчлөгдсөн.

□ Rain, snow, fog, smoke, dust, lens fog.

□ Wind \>8 м/с эсвэл gust \>10 м/с.

□ Terrain/DSM follow, obstacle clearance, RTH safety эргэлзээтэй.

□ Line tracking алдагдсан, overlap тасарсан, sensor warning гарсан.

# **PHASE 5.2 \- RAW BACKUP, CHECKSUM, HANDOVER БА SD CARD RELEASE**

| Талбар | Агуулга |
| ----- | ----- |
| Зорилго | Нислэгийн эх файлыг алдахгүй, өөрчлөхгүй, 3 хувь хадгалж, file count/size/checksum-аар баталгаажуулах. |
| Үндсэн input | SD card/raw mission, field log, base/GCP/CP, mission files. |
| Үндсэн output | 3 verified copies, checksum log, file register, handover form, SD release approval. |
| Phase gate | RAW PROTECTED |

## **5.2.1 Өдөр тутмын 10 алхам**

**1\.** Нислэг дуусмагц SD card/SSD-г write-protect боломжтой бол идэвхжүүлж, operator handover note-той data manager-д өгнө.

**2\.** Field laptop дээр standard raw folder үүсгэнэ. Дотоод DJI file/folder нэрийг өөрчлөхгүй.

**3\.** SD card-аас 01\_Raw\_Data руу бүтнээр хуулна.

**4\.** Source ба copy дээр file count/photo count-ийг тулгана.

**5\.** Source ба copy total size-ийг тулгана.

**6\.** 0 KB, unusually small, corrupt/open error файлыг хайна.

**7\.** Checksum manifest (SHA256 preferred) үүсгэж source/copy verify хийнэ.

**8\.** External SSD/HDD рүү 2 дахь verified copy хийнэ.

**9\.** Office/server/cloud руу 3 дахь copy/sync хийнэ.

**10\.** 3 copy \+ verification complete бол SD card format/reuse approval өгнө.

## **5.2.2 Backup minimum architecture**

| Copy | Location | Purpose | Release condition |
| :---: | ----- | ----- | ----- |
| 1 | Field laptop/local workstation | Immediate working copy | Count/size/checksum pass |
| 2 | External SSD/HDD | Field redundancy | Independent verification |
| 3 | Office server/cloud/archive | Off-site recovery | Sync/hash confirmation |

## **5.2.3 Checksum log**

| Field | Example / requirement |
| ----- | ----- |
| date\_time | 2026-08-05 19:20 |
| project/block/mission | BUDUUNKHAD / B001 / L3\_M001 |
| source\_device | SD01 / payload SSD |
| source\_file\_count | \#\#\#\# |
| source\_total\_size | \#\#\#.\#\# GB |
| copy\_1\_path | D:/PROJECT/01\_Raw\_Data/... |
| copy\_2\_path | SSD:/PROJECT/02\_Backup\_Raw/... |
| copy\_3\_path | Server:/Archive/... |
| checksum\_algorithm | SHA256 |
| verification\_status | PASS / FAIL |
| operator/data\_manager | Name / signature |
| sd\_release | Approved by/date |

## **5.2.4 Allowed/forbidden naming characters**

| Allowed | Avoid/forbidden |
| ----- | ----- |
| A-Z, a-z, 0-9, underscore, hyphen | Space, slash, backslash, colon, asterisk, question mark, quotes, angle brackets, pipe |
| Short ASCII project codes | Very long descriptive sentences |
| Consistent zero-padded IDs | Duplicate block/mission IDs |

## **5.2.5 Handover package**

* Raw mission folder \+ DCIM/JPG/DNG.  
* Flight log/quality report/mission KMZ.  
* Base GNSS raw \+ coordinate/antenna record.  
* GCP/CP CSV \+ photos \+ field sheet.  
* Weather/battery/operator notes.  
* File register/checksum manifest.

| SD card release: Source media-г format/reuse хийх эрх зөвхөн Data manager-ийн RAW PROTECTED gate батлагдсаны дараа үүснэ. Нэг copy эсвэл зөвхөн file count хангалтгүй. |
| :---- |

# **PHASE 5.3 \- L2/L3 DJI TERRA RECONSTRUCTION, CLASSIFICATION БА QC**

| Талбар | Агуулга |
| ----- | ----- |
| Зорилго | Zenmuse L2/L3 raw mission-ийг POS/PPK-тай reconstruction хийж master LAS, DTM/DEM, DSM, DOM, report гаргах. |
| Үндсэн input | Verified raw mission, base/PPK, boundary, CRS/height decision, control/check points. |
| Үндсэн output | Original LAS/LAZ, classified/ground LAS, DTM/DEM, DSM, DOM/RGB, intensity, quality report, parameter register. |
| Phase gate | LIDAR MASTER |

## **5.3.1 Sensor/import requirements**

| File/type | Үүрэг | Дутуу бол |
| ----- | ----- | ----- |
| \*.LDR | LiDAR raw measurement | Point cloud processing бүрэн эхлэхгүй |
| \*.IMU | Inertial data | Trajectory шийдэгдэхгүй |
| \*.RTK / \*.RTB / \*.RTS / \*.RTL / \*.RPOS | GNSS, RTK/PPK, POS | Position/trajectory unreliable |
| \*.CLC / \*.CLI | Calibration parameters | Layering/geometry issue |
| \*.RPT | Flight/diagnostic report | Diagnostics хязгаарлагдана |
| DCIM/\*.JPG | RGB colorization/2D map | Color/orthomosaic unavailable |

| L3 RGB: L3 dual RGB camera-ийн зурагнуудыг хоёуланг import хийнэ. Нэг camera-ийн зураг дутуу бол visible-light overlap/alignment шаардлага хангахгүй байж болно. |
| :---- |

## **5.3.2 POS / PPK method**

| Method | Хэзээ | Үйлдэл |
| ----- | ----- | ----- |
| Raw POS / RTK | RTK FIX тогтвортой | Sensor RTB/RTK solution ашиглана |
| Local PPK | RTK тасалдсан, холбоо сул | Known base file \+ coordinate \+ antenna height import |
| Cloud PPK | Base data байхгүй, service available | Cloud solution; evidence хадгална |

Local PPK-д DAT, RINEX v2/v3, RTCM v3, OEM4/OEM6 зэрэг source SOP-д дурдсан format ашиглаж болно. Base-drone distance, GNSS constellation, observation coverage болон base coordinate quality-г survey specification-тэй шалгана.

| Base coordinate traceability: Terra quality report нь base station coordinate-ийг заавал бүрэн хадгалдаггүй. Base coordinate, height type, antenna height, file name, observation time-ийг project register-д тусад нь хадгална. |
| :---- |

## **5.3.3 DJI Terra project sequence**

**1\.** New Mission → LiDAR Point Cloud Processing сонгож project/block/sensor/date-аар нэрлэнэ.

**2\.** Raw mission folder-ийг бүх support file-тай import хийнэ; file/image count-ийг field log-той тулгана.

**3\.** POS method сонгож Local PPK бол base file, coordinate, height type, antenna height оруулна.

**4\.** Output CRS болон vertical system-ийг Phase 5.0 decision-тэй яг ижил сонгоно.

**5\.** ROI/block boundary, Control/Check Point байвал import хийнэ. Initial diagnostic run-д points-ийг Check байдлаар ашиглана.

**6\.** Processing parameters-ийг regional/detail purpose болон terrain class-д тохируулна.

**7\.** Processing run хийж quality report, output file list, log, parameters screenshot/export хадгална.

## **5.3.4 Production processing parameter**

| Parameter | Regional/large block | Detail/structural ROI | Reason |
| ----- | ----- | ----- | ----- |
| Effective density | Medium (25%) | High | Regional efficiency vs fine ROI detail |
| Smoothing | OFF | OFF or Low | Fault scarp/micro-relief хадгалах |
| Accuracy optimization | ON | ON | Strip alignment/layering бууруулах |
| Coloring | ON | ON | Lithology/context |
| Output | LAS 1.2/1.4, fixed project standard | Same | Downstream compatibility |
| Ground classification | ON; terrain-class parameter | ON; detail test | DTM source |
| DEM grid | 0.5 м; forest 1.0 м | 0.12-0.25 м only if density supports | Avoid artificial interpolation |
| 2D map | As required | As required | DOM/DSM context |
| Color enhancement | OFF/raw radiometry | OFF/raw radiometry | Later mosaic harmonization |

## **5.3.5 Ground classification parameter-ийн утга**

| Parameter | Юуг хянадаг | Ихэсгэвэл | Багасгавал |
| ----- | ----- | ----- | ----- |
| Building Max Diagonal | Initial terrain/object scale | Large objects remove; real ridges may be removed | Ridges retained; large boulder/building may remain ground |
| Iteration Angle | TIN-to-point slope tolerance | Steep faces included; vegetation/boulder may become ground | Vegetation removed; steep ridges/berms may be cut |
| Iteration Distance | TIN-to-point distance/roughness tolerance | Rough rock retained; low vegetation may remain | Vegetation removed; rock micro-relief smoothed |

## **5.3.6 Terrain-class settings**

| Terrain class | Preset | Angle | Distance | Max diag. | Density / DEM |
| ----- | ----- | ----- | ----- | ----- | ----- |
| T1 Steep bare rock \>30° | Steep | 12-15° | 0.4-0.6 м | 10-15 м | Medium / 0.5 м |
| T2 Mountain slope 15-30° | Steep | 10° | 0.3-0.5 м | 15-20 м | Medium / 0.5 м |
| T3 Grass 0.1-0.4 м | Gentle | 5-6° | 0.10-0.15 м | 20 м | High / 0.5 м |
| T4 Tall grass/shrub 0.4-1.5 м | Steep base | 6-8° | 0.15-0.25 м | 20 м | High / 1.0 м |
| T5 Gully/drainage | Steep | 12° | 0.25-0.35 м | 10 м | High / 0.25-0.5 м |
| T6 Mine/bench/dump | Steep | 12-15° | 0.3-0.5 м | 25-30 м | Medium / 0.5 м |
| T7 Flat bare surface | Gentle | 5° | 0.10 м | 20 м | Medium / 0.25-0.5 м |
| T8 Forest | Steep base | 8° | 0.2-0.3 м | 20 м | High / 1.0 м |

## **5.3.7 Terrain-class validation protocol**

**1\.** Project blocks-ийг slope/vegetation/landform-аар 3-8 terrain class-д хуваана.

**2\.** Class бүрээс сайн check point/profile бүхий representative block сонгоно.

**3\.** 2-3 classification parameter variant-аар DTM гаргана.

**4\.** Variant difference raster, statistics, hillshade болон 3-5 cross-section profile харьцуулна.

**5\.** Check point Z-г cover type-аар (bare rock, gravel, grass, shrub, road) салгаж mean/RMSE тооцно.

**6\.** Ground density raster гаргаж \<1 point/m² (forest \<0.5) хэсгийг mask/issue болгон тэмдэглэнэ.

**7\.** Selected parameter-ийг class standard болгон README/SOP/register-д freeze хийнэ.

| Validation criterion | Acceptance |
| ----- | ----- |
| Bare surface Z mean | |mean| \<3 см |
| Grass point bias | \<5 см |
| Bench crest profile difference | \<10 см |
| Gully bottom profile difference | \<10 см |
| Ground density | ≥1 point/m²; forest ≥0.5 |
| Variant DEM sigma | Explainable and documented |

## **5.3.8 Vegetation bias vs geoid/base bias**

| Pattern | Geoid/base/antenna error | Classification/vegetation bias |
| ----- | ----- | ----- |
| Direction | Positive or negative; often constant | Usually DEM high |
| Surface dependence | All surfaces similar | Vegetated surfaces only |
| Magnitude | Centimeter to meter | Often 5-30 см, related to vegetation |
| Between blocks | Same base/datum → similar | Varies with cover |
| Diagnostic | Mean all check-point Z | Group by cover type |

## **5.3.9 Terra хүрэлцэхгүй бол external ground classification**

| Terrain | CSF rigidness | Cloth resolution | Class threshold |
| ----- | ----- | ----- | ----- |
| Steep rock | 1 | 0.5-1.0 м | 0.5 м |
| Moderate slope | 2 | 1.0-1.5 м | 0.5 м |
| Flat grass | 3 | 1.0-2.0 м | 0.3-0.5 м |

* Max iterations initial 500; steep terrain-д slope processing ON.  
* External classification-ийг тухайн terrain class-ийн бүх block-д ижил method/parameter-аар хэрэглэнэ.  
* Terra-classified DTM болон CSF-classified DTM-ийг нэг seamless mosaic-д traceabilityгүйгээр холихгүй.  
* CloudCompare/Whitebox/SAGA result-ийг profile, density, check point-оор баталгаажуулна.

## **5.3.10 RGB 2D map ба fusion**

**1\.** New Mission → 2D Map/Visible Light Reconstruction үүсгэнэ.

**2\.** L2-ийн RGB эсвэл L3 dual camera-ийн бүх шаардлагатай JPG-г import хийнэ.

**3\.** Application scenario Field; artificial/urban block-д Urban; Fruit Tree ашиглахгүй.

**4\.** Resolution 1× GSD final; 2-3× зөвхөн quick test.

**5\.** Output CRS/height-ийг LiDAR project-тэй ижил тавина.

**6\.** Block-level automatic color enhancement-г OFF байлгаж raw radiometry хадгална; mosaic harmonization-ийг final mosaic phase-д хийнэ.

Fusion workflow ашиглах бол forward overlap ≥80%, side overlap ≥60%, RGB coloring ON, RTK/PPK positioning зэрэг source requirement-ийг хангана. Gaussian Splatting/3D visualization-ийг regional output биш, selected outcrop/wall object-д хэрэглэнэ.

## **5.3.11 LiDAR QC threshold**

| Indicator | Target | Action if failed |
| ----- | ----- | ----- |
| RTK/PPK Fix share | ≥99% | Local PPK; unresolved → refly |
| Vertical RMSE | L2 ≤5 см; L3 ≤4 см | Geoid/base/antenna/classification check |
| Horizontal RMSE | ≤5 см | Base coordinate/CRS check |
| Systematic Z mean | |mean| \<3 см | Height system diagnostic |
| Adjacent overlap Z sigma | ≤5-8 см | Common control/network reprocess |
| Ground density | Terrain-class minimum | Coarser DTM, reclassify, refly |
| DTM void/hole | Explained/limited | Classification/interpolation/refly |
| Strip mismatch | No visually/geologically significant step | Optimization/POS/calibration reprocess |

## **5.3.12 Output package**

□ Original LAS/LAZ.

□ Ground-classified LAS/LAZ.

□ DTM/DEM, DSM, DOM/RGB, intensity/density where available.

□ Quality report and processing log.

□ Parameter register: Terra version, density, smoothing, optimization, ground class values, CRS/height.

□ Check-point/error table.

□ README with base/PPK and height system.

□ LIDAR MASTER approval status.

# **PHASE 5.4 \- P1 METASHAPE PROCESSING, GEOREFERENCE БА QA/QC**

| Талбар | Агуулга |
| ----- | ----- |
| Зорилго | P1 35 мм болон DL 50 мм raw JPG-г RTK metadata-д тулгуурлан 1 block/1 project зарчмаар processing хийж orthomosaic, DSM, LAZ, report болон corrected georeferenced products гаргах. |
| Үндсэн input | Verified P1 JPG, DNG archive, RTK metadata/flight log, GCP/CP CSV, project CRS/height. |
| Үндсэн output | Metashape project, orthomosaic, DSM, LAZ, report, georeferenced copies, README, residual table. |
| Phase gate | P1 MASTER |

## **5.4.1 Input pre-check**

| Check | Requirement | Method |
| ----- | ----- | ----- |
| Image format | JPG processing; DNG archive; do not mix | Folder content |
| RTK status | Prefer all FIX; FLOAT/SINGLE documented | EXIF/XMP/flight log |
| Image count | Typical 600-1300/block | Count/sequence |
| Numbering | No unexplained gaps | Filename sequence |
| Capture interval | Not too close to camera limit | Timestamp |
| Motion blur | 10-15 images at 100% manual check | Photos pane |
| Exposure/WB | Manual locked/fixed | EXIF |
| Oblique | Separate chunk/project from nadir | Gimbal pitch |
| GCP/CP | EPSG/height type known | CSV/field sheet |
| Naming | Block/project/output same ID | Folder/project |

## **5.4.2 Workstation/folder**

D:/Metashape\_processing/B001/  
├── 01\_photos\_jpg/  
├── 02\_project/       \# B001.psx \+ B001.files  
├── 03\_output/        \# pre-georeference ORTHO/DSM/PC/REPORT  
├── 04\_georef/        \# GCP CSV, offsets, transformed products  
├── 05\_reference/     \# flight log, RTK/base/geoid notes  
└── README.txt

* Project .psx болон .files-ийг local SSD дээр хадгална; network drive дээр live processing хийхгүй.  
* Block бүрт 300-500 GB working space төлөвлөнө.  
* Batch эхлэхийн өмнө project-ийг нэг удаа гараар Save хийнэ.  
* 35 мм ба 50 мм-г нэг camera calibration group-д нэгтгэхгүй.

## **5.4.3 CRS, height, reference settings**

| Parameter | Value / rule | Reason |
| ----- | ----- | ----- |
| Chunk CRS | Project approved CRS, e.g. EPSG:32647 | Consistent output |
| Camera input | WGS84 geographic or native EXIF converted | P1 metadata |
| Camera height | WGS84 ellipsoidal unless verified conversion | Avoid hidden Z shift |
| Output height | Ellipsoidal or orthometric; one standard | Match GCP/CP and project |
| Camera accuracy (m) | 0.03 | Realistic RTK weight; avoid overconstraint |
| Camera accuracy (deg) | 2 | IMU weight; not \<1 without validation |
| Tie point accuracy | 1 px | Standard |
| Capture distance | 32 м | Terrain-based accuracy |
| Reference source | Source RTK coordinate | Not Estimated |
| Rolling shutter | OFF | Mechanical shutter |
| Additional corrections | OFF | Avoid overfit/doming without bundle GCP |

## **5.4.4 Stage 1 \- Align \+ Optimize \+ Report**

| Setting | 35 мм | 50 мм |
| ----- | ----- | ----- |
| Accuracy | High (downscale 1\) | High (downscale 1\) |
| Key/Tie limit | 40,000 / 4,000 | 40,000 / 4,000 |
| Generic preselection | ON | ON |
| Reference preselection | ON | ON |
| Adaptive fitting | OFF | OFF |
| Optimize fit | f,cx,cy,b1,b2,k1,k2,k3,p1,p2 ON; k4 OFF | Same |
| Additional corrections | OFF | OFF |
| Tie point covariance | ON | ON |

**1\.** Add Photos хийж зөвхөн тухайн block-ийн nadir JPG-г оруулна.

**2\.** Camera calibration/lens group, pixel size 4.4 µm, focal length 35/50 мм-г шалгана.

**3\.** Reference settings-ийг batch-аас өмнө гараар тохируулна.

**4\.** Align Photos ажиллуулна.

**5\.** Camera alignment coverage, unaligned images, overlap, sparse cloud, camera error шалгана.

**6\.** Gradual Selection/Reprojection Error cleanup хийхдээ нэг удаад tie points-ийн 10%-иас ихийг хасахгүй.

**7\.** Optimize Cameras ажиллуулж Stage 1 report export хийнэ.

**8\.** QA pass бол Stage 2 руу шилжинэ.

## **5.4.5 Stage 2 \- Build \+ Export**

| Product/stage | 35 мм | 50 мм |
| ----- | ----- | ----- |
| Depth Maps | High, Mild | High, Mild |
| Point Cloud | Depth maps; colors/confidence/keep depth ON | Same |
| Model | Depth maps; High; Arbitrary for wall / Height field for terrain | Same |
| DEM/DSM | 0.008 м | 0.006 м |
| Orthomosaic surface | Model for vertical/complex; DEM for uniform terrain | Same |
| Ortho resolution | 0.004 м | 0.0028 м |
| Blending | Mosaic; refine seamlines ON; fill holes ON | Same |
| Color enhancement/WB | OFF/OFF | OFF/OFF |
| Export | BigTIFF tiled overviews, Deflate; LAZ; PDF | Same |

## **5.4.6 Internal QA threshold**

| Indicator | Target | Action |
| ----- | ----- | ----- |
| Aligned photos | 100%; minimum 99% | Blur/exposure review, remove bad, realign |
| RMS reprojection | \<0.5 px; good \<0.3 | Clean high-error tie points, reoptimize |
| Max reprojection | \<1.0 px | Review outliers |
| Tie point count | \>300,000 for 600+ images | Key point/overlap review |
| Camera location XY | 2-4 см | RTK/base/antenna check |
| Camera location Z | 3-6 см | Geoid/base/antenna check |
| Effective overlap | ≥9 images | Unreliable zones mark/refly |
| Actual GSD | 0.4/0.28 см ±5% | AGL/terrain follow review |
| Doming/bowl | Edge-center \<3 см | fit\_corrections OFF, reprocess |
| Seamline/color | No break across vein/trench/ridge | Refine/manual seam |

## **5.4.7 External QA**

| Method | Target |
| ----- | ----- |
| P1 DSM vs L2/L3 DTM/DSM on bare hard surface | Median offset \<10 см; std \<5 см |
| Adjacent P1 block DSM overlap | Median \<5 см; std \<5 см |
| Overview ortho common objects | Horizontal shift \<10 см |
| Independent RTK point | H \<5 см; V \<8 см |

| Camera error caution: Metashape camera location error нь RTK source coordinates-тэй хийсэн internal comparison. RTK/base/datum систем алдаатай байсан ч энэ indicator сайн харагдаж болно. Independent ground/LiDAR check шаардлагатай. |
| :---- |

## **5.4.8 Orthomosaic/DSM/LAZ georeference ба rectify**

**1\.** Pre-georef ORTHO, DSM, LAZ, report-ийг export хийнэ.

**2\.** GCP/CP CSV-г project CRS болон height type-т бэлтгэнэ.

**3\.** QGIS/Global Mapper дээр ortho дахь marker/common point-оос E,N, DSM Z уншина.

**4\.** Point бүрт ΔE \= E\_field \- E\_ortho, ΔN, ΔZ тооцно.

**5\.** 1-2 point-ийг Check Point болгон hold-out хийнэ.

**6\.** ΔE/ΔN mean/std pattern-аар transformation type сонгоно.

**7\.** ORTHO, DSM, LAZ-д ижил transformation parameter хэрэглэнэ.

**8\.** Hold-out CP residual/RMSE болон post-transform overlay/profile-ийг шалгана.

| Condition | Transformation | Rule |
| ----- | ----- | ----- |
| ΔE/ΔN std \<2 см, constant | Translation only | No resampling if possible; preferred |
| std 2-5 см, rotation/scale pattern | Helmert/similarity | Min 3 points; preserve shape |
| Axis-specific scale/shear | Affine | Min 3, recommended 5; only if justified |
| std \>10 см or center-edge residual | Do not rectify | Likely doming/internal deformation; reprocess |

| Хориглоно: 2nd/3rd order polynomial, Thin Plate Spline, rubber-sheeting-ийг structural measurement ортод хэрэглэхгүй. Эдгээр нь local geometry, vein/fracture length/direction-ийг гажуудуулна. |
| :---- |

## **5.4.9 P1 output package**

□ Metashape .psx \+ .files.

□ Pre-georef ORTHO/DSM/LAZ/report.

□ GCP/CP field/ortho coordinate and ΔE/ΔN/ΔZ table.

□ Transformation type/parameters.

□ Georeferenced ORTHO/DSM/LAZ.

□ Internal and external QA summary.

□ README with CRS, height, lens, GSD, RTK/base, limitations.

□ P1 MASTER approval.

# **PHASE 5.5 \- НЭГДСЭН POINT CLOUD/RASTER QA, GCP/CP DECISION БА LiDAR-P1 COMPARISON**

| Талбар | Агуулга |
| ----- | ----- |
| Зорилго | L2/L3/P1 master outputs-ийн CRS, XY/Z, strip, classification, density, geometry, coverage болон independent accuracy-г нэг QA framework-д шалгах. |
| Үндсэн input | L2/L3 LAS/DTM/DSM/DOM/report, P1 ORTHO/DSM/LAZ/report, GCP/CP, boundary. |
| Үндсэн output | QA issue layers, check-point table, difference raster/zones, corrected versions, master approval. |
| Phase gate | MASTER APPROVED |

## **5.5.1 Initial Check Point-first rule**

Хэмжсэн цэгийг processing эхлэхэд бүгдийг Control болгохгүй. Эхний run-д сайн хэмжсэн бүх цэгийг independent Check болгон ашиглаж RTK/PPK, height system, classification болон spatial deformation-ийн хэв шинжийг оношлоно.

| Good points | Initial run | Possible final use | Report status |
| :---: | ----- | ----- | ----- |
| 0 | RTK/PPK only | No Control/Check | No independent ground check |
| 1 | 1 Check | Usually Check only | Single-point check |
| 2 | 2 Check | If consistent: 1 Control \+ 1 Check | Limited control |
| 3 | 3 Check | 2 Control \+ 1 Check; or all Check for geology | Moderate sample |
| 4-6 | All Check | 60-70% Control, rest independent Check | Controlled and checked |
| 7+ | All Check | 60-70% Control covering edge/center/high/low | Strong validation |

## **5.5.2 Error table calculation**

| Field | Formula / content |
| ----- | ----- |
| Point ID / cover | ID; bare rock/gravel/grass/shrub/road |
| ΔE | E\_field \- E\_product |
| ΔN | N\_field \- N\_product |
| Horizontal error | sqrt(ΔE² \+ ΔN²) |
| ΔZ | Z\_field \- Z\_product |
| Mean / median | Systematic bias |
| RMSE XY / Z | Independent accuracy |
| Max / outlier | Worst case and investigation |
| Spatial pattern | Constant / tilt / edge-center / terrain-dependent |

## **5.5.3 Error pattern decision**

| Pattern | Example | Likely cause | Action |
| ----- | ----- | ----- | ----- |
| Constant Z bias | \+0.09,+0.11,+0.10 м | Datum/base/antenna offset | Verify height system; limited vertical correction/control |
| Opposite signs | \+0.14,-0.12 м | Tilt, marking, trajectory, deformation | Do not force with few GCP; diagnose/reprocess |
| Single outlier | \+0.03,+0.04,+0.42 м | Point/marker/antenna issue | Field note/point recheck |
| Terrain-dependent | Ridge \+0.15; valley 0.00 | Classification/terrain effect | Profile, ground class, density |
| Meters all points | Large systematic | Wrong CRS/datum/zone | Stop; correct system |

## **5.5.4 QGIS point cloud/raster QA sequence**

**1\.** QGIS project CRS баталгаажуулж LAS/LAZ, DTM, DSM, RGB, boundary, CP оруулна.

**2\.** Point cloud-ийг RGB, elevation, classification, intensity, return attribute болон 3D view-ээр шалгана.

**3\.** Raster info: CRS, extent, pixel size, band, NoData, min/max/statistics бүртгэнэ.

**4\.** Boundary/road/drainage/outcrop/GCP edge дээр horizontal overlay шалгана.

**5\.** Profile tool/cross-section-оор strip step, ridge duplication, valley fill, DTM smoothing шалгана.

**6\.** Issue бүрийг polygon layer дээр тэмдэглэж screenshot/profile/report reference холбоно.

**7\.** QGIS style-аар алдааг нуухгүй; source processing шатанд corrected version гаргана.

## **5.5.5 QA issue layer**

| Field | Allowed values / example |
| ----- | ----- |
| issue\_id | QA001 |
| issue\_type | noise / mismatch / hole / ground\_error / crs / color / vertical\_datum / low\_density / blur / seamline |
| severity | critical / high / medium / low |
| source | LAS / DTM / DSM / RGB / P1\_ORTHO / report |
| action | reprocess / reclassify / filter / refly / re-export / accept\_note |
| status | open / corrected / accepted / rejected |
| evidence | Screenshot/profile/report page |
| note | Coordinates, cause, decision |

## **5.5.6 L3/L2 control package ба P1 comparison**

| L3/L2 reference | P1 comparison |
| ----- | ----- |
| Classified point cloud | Cloud-to-cloud/footprint/3D consistency |
| DTM | Bare ground Z reference, terrain context |
| DSM | P1 DSM difference |
| DOM/hillshade | Horizontal shift/coverage/seam |
| Trajectory/QA report | Compare RTK/accuracy/coverage evidence |
| GCP/CP master | Same independent check network |

## **5.5.7 Raster difference**

**1\.** P1 DSM болон L3/L2 DSM/DTM-г ижил CRS, pixel alignment, extent, NoData-д бэлтгэнэ.

**2\.** dZ\_DSM \= P1\_DSM \- LiDAR\_DSM тооцно.

**3\.** Bare ground mask дээр dZ\_ground \= P1\_DSM \- LiDAR\_DTM тооцно.

**4\.** Vegetation/object, shadow, interpolation edge, water/no-data хэсгийг статистикаас хасна.

**5\.** Median, mean, std, percentile болон spatial pattern тооцно.

**6\.** Difference zones-ийг ≤5 см, 5-10 см, \>10 см зэрэг project threshold-оор ангилж polygon issue layer үүсгэнэ.

| Pattern | Interpretation | Decision |
| ----- | ----- | ----- |
| Uniform XY shift | CRS/reference/georeference offset | Translation/similarity if justified |
| Uniform Z offset | Height datum/base/antenna | Verify and document correction |
| Edge-center bowl | P1 internal deformation | Metashape reprocess; no 2D rubber sheet |
| Local high difference | Vegetation/low texture/shadow/classification | Mask/review/reflight |
| Block seam | Different processing/datum/settings | Reprocess common standard |

## **5.5.8 Gate checklist \- MASTER APPROVED**

□ All master files same CRS and height standard.

□ Independent CP error table complete.

□ Strip/point density/classification QA complete.

□ P1 internal/external QA complete.

□ LiDAR-P1 difference explained.

□ Critical issue closed.

□ Approved master versions frozen and registered.

# **PHASE 5.6 \- QGIS MASTER PROJECT, DTM/DEM БА TERRAIN DERIVATIVE**

| Талбар | Агуулга |
| ----- | ----- |
| Зорилго | Approved master data-г QGIS-д нэгтгэж bare-earth DTM сонгох/шаардлагатай бол rasterize хийх, hillshade, slope, curvature, LRM, TPI, TRI, roughness, aspect, contour гаргах. |
| Үндсэн input | Approved LAS/LAZ, DTM/DSM, RGB, intensity, boundary, QA layers. |
| Үндсэн output | QGIS project, master DTM, terrain derivative GeoTIFF, styles, metadata. |
| Phase gate | TERRAIN ACCEPTED |

## **5.6.1 QGIS project structure**

00\_BOUNDARY\_CONTROL  
01\_RGB\_ORTHOMOSAIC  
02\_POINT\_CLOUD  
03\_DTM\_DSM  
04\_INTENSITY\_DENSITY  
05\_TERRAIN\_DERIVATIVES  
06\_DRAINAGE  
07\_STRUCTURAL\_INTERPRETATION  
08\_TARGET\_FIELD\_CHECK  
09\_AI\_TILE\_GRID

**1\.** Project CRS-ийг approved EPSG кодоор тохируулж .qgz хадгална.

**2\.** Layer groups үүсгэж source master, derived, interpretation, QA-г салгана.

**3\.** Layer metadata-д source path, version, CRS, height, pixel size, processing date, operator бичнэ.

**4\.** Relative path эсвэл packaged project ашиглаж final archive дээр broken path шалгана.

**5\.** QML style-ийг тусдаа Styles\_QML folder-т export хийнэ.

## **5.6.2 DTM source priority ба resolution**

| Priority | Source | Use |
| :---: | ----- | ----- |
| 1 | Approved ground-classified DTM | Primary terrain source |
| 2 | Approved ground-class LAS-аас QGIS rasterized DTM | Terra DEM detail/smoothing issue үед |
| 3 | Terra DEM | If QA passed |
| 4 | DSM | Only surface/object/vegetation context |

| Ground point density | Recommended master cell size | Note |
| ----- | ----- | ----- |
| Very high | 0.10-0.15 м | Only if strip/classification supports |
| High | 0.15-0.25 м | Detail terrain |
| Medium | 0.25-0.50 м | Typical production |
| Sparse | 0.50-1.00 м | Avoid artificial fine grid |

## **5.6.3 QGIS point cloud rasterization**

**1\.** Layer → Add Point Cloud Layer ашиглан LAS/LAZ оруулна.

**2\.** Processing Toolbox-д Point Cloud / PDAL / Rasterize algorithm сонгоно.

**3\.** DTM-д Classification \= 2 ground filter хэрэглэнэ.

**4\.** DTM output statistic mean/min/robust; DSM-д maximum/highest; intensity-д Intensity mean; density-д count сонгоно.

**5\.** Cell size-ийг density table-аар сонгож project CRS/extent/NoData-г тохируулна.

**6\.** Result-ийг hillshade/profile/CP/density-гаар шалгаж master/derived folder-т version-той хадгална.

| Resolution note: 0.5 м master DTM-ийг 0.12 м болгож resample хийсэн нь шинэ 12 см terrain detail үүсгэхгүй. AI metadata-д source master resolution, preview resolution, resampled=yes гэж бичнэ. |
| :---- |

## **5.6.4 DTM/DEM QA**

| Check | Pass condition |
| ----- | ----- |
| CRS/extent | Boundary/RGB/master-тэй давхцана |
| Pixel size | Density/terrain-д тохирсон; X/Y equal |
| Elevation range | Field/check point/logical terrain-тэй нийцнэ |
| NoData/hole | Limited, explained, not structural-looking artefact |
| Spike/pit/stair | No significant artefact |
| Strip seam | No geologically misleading steps |
| Classification | Ridge/scarp retained; vegetation controlled |
| Vertical datum | Metadata/readme/file name-д documented |

## **5.6.5 Multi-azimuth hillshade**

**1\.** Processing Toolbox → GDAL → Raster analysis → Hillshade сонгоно.

**2\.** Input \= approved DTM; altitude \= 45°; Z factor \= 1 (units meter).

**3\.** Azimuth 45°, 135°, 225°, 315° тус бүрээр GeoTIFF export хийнэ.

**4\.** Ижил stretch/contrast style хэрэглэж .qml хадгална.

**5\.** Нэг azimuth дээр харагдсан feature бусад azimuth/terrain evidence дээр давтагдах эсэхийг шалгана.

| Output | Azimuth | Primary use |
| ----- | ----- | ----- |
| Hillshade\_NE | 45° | NE illumination; opposite-facing scarps |
| Hillshade\_SE | 135° | SE-direction lineaments |
| Hillshade\_SW | 225° | Opposite check |
| Hillshade\_NW | 315° | Common terrain/drainage view |

## **5.6.6 Slope**

**1\.** GDAL Slope algorithm ашиглаж degree raster гаргана; шаардлагатай бол percent хувилбар.

**2\.** Compute edges ON; project CRS meters.

**3\.** Pseudocolor style-аар low/medium/high slope class үүсгэнэ.

**4\.** AI preview-д raw single-band биш Rendered RGB GeoTIFF export хийнэ.

**5\.** Linear slope break, scarp, ridge edge, cliff, trench edge, contact/dyke candidate-г тэмдэглэнэ.

| Slope class example | Use |
| ----- | ----- |
| 0-5° | Flat/alluvial/plateau |
| 5-15° | Gentle slope |
| 15-30° | Moderate structural slope |
| 30-45° | Steep face/scarp |
| \>45° | Cliff/wall; occlusion risk |

## **5.6.7 Curvature**

| Product | Meaning | Geological use |
| ----- | ----- | ----- |
| Profile curvature | Slope-direction acceleration/concavity | Scarp/convex-concave change |
| Plan curvature | Across-slope flow convergence/divergence | Ridge/valley, drainage control |
| Mean/general curvature | Surface bending summary | Fold/hinge-like morphology candidate |

* QGIS Processing provider (GRASS/SAGA/native) болон algorithm version-ийг metadata-д бичнэ.  
* Curvature anomaly-г дангаар нь fold hinge гэж нэрлэхгүй; bedding trace, ridge axis, geology болон field evidence шаардлагатай.

## **5.6.8 Local Relief Model (LRM)**

**1\.** DTM-г neighborhood mean/filter ашиглан 10, 25, 50 м radius-аар smooth хийнэ.

**2\.** Raster Calculator: LRM \= DTM\_original \- DTM\_smooth.

**3\.** Symmetric color ramp, zero-center style хэрэглэнэ.

**4\.** Positive narrow anomaly \= local ridge; negative narrow anomaly \= local valley/depression candidate.

**5\.** Old trench, vein ridge, small scarp, low-relief structure-г RGB/hillshade-тай шалгана.

## **5.6.9 TPI, TRI, Roughness, Aspect**

| Layer | Use | Caution |
| ----- | ----- | ----- |
| TPI | Ridge/valley/local high-low classification | Window size scale-dependent |
| TRI | Rugged/blocky outcrop/weathering contrast | Dump/talus/artificial surface false positive |
| Roughness | Rock exposure vs smooth cover | Pixel/noise sensitivity |
| Aspect | Slope face direction/scarp orientation | Flat cells/no aspect; illumination bias |

## **5.6.10 Contour**

| Terrain | Interval |
| ----- | ----- |
| Flat | 0.5-1 м |
| Rolling terrain | 1-2 м |
| Mountain slope | 2-5 м |
| Overview/report | 5-10 м |

| Artefact exclusion: Flight strip-тэй параллель тогтмол зайтай шугам, raster tile edge, interpolation boundary, processing seam, shadow edge-ийг geological feature гэж digitize хийхгүй. |
| :---- |

## **5.6.11 Gate checklist \- TERRAIN ACCEPTED**

□ Approved DTM source/version documented.

□ DTM QA pass; significant artefact issue closed/masked.

□ Hillshade 4 directions complete.

□ Slope, curvature/LRM/TPI/TRI/aspect as required complete.

□ Algorithm/parameter/provider version documented.

□ QML styles saved.

□ Terrain derivative metadata complete.

# **PHASE 5.7 \- DRAINAGE, LINEAMENT, FRACTURE DENSITY БА TARGET RANKING**

| Талбар | Агуулга |
| ----- | ----- |
| Зорилго | QGIS terrain/RGB/intensity evidence-ээс drainage, lineament, density/intersection, structural corridor болон field targets гаргах. |
| Үндсэн input | Approved DTM/terrain products, RGB, intensity, geology/support layers. |
| Үндсэн output | Drainage, lineament, density rasters, targets, field-check points, structural interpretation GPKG. |
| Phase gate | GEOLOGIST REVIEW |

## **5.7.1 Drainage extraction**

**1\.** Approved ground DTM-г сонгож sink/depression fill хийнэ.

**2\.** Flow direction raster гаргана.

**3\.** Flow accumulation raster гаргаж logarithmic/contrast style-аар pattern шалгана.

**4\.** Small/medium/large threshold-ийн 3 хувилбар туршиж RGB/hillshade/known drainage-тай харьцуулна.

**5\.** Final stream raster үүсгээд vector line болгоно.

**6\.** Stream order/type, structural/topographic control, confidence, evidence талбар бөглөнө.

| Drainage sign | Possible interpretation | Required check |
| ----- | ----- | ----- |
| Straight valley | Fault/fracture/weak unit control | Hillshade, slope, geology, road |
| Drainage offset | Displacement/barrier | Topography, anthropogenic diversion |
| Elbow bend | Lineament/contact intersection | Lithology, slope, field |
| Parallel drainage | Structural grain/bedding/fracture trend | Regional slope bias |
| Linear valley | Fault/shear/weak lithology | Width/persistence/evidence |

## **5.7.2 Drainage layer schema**

| Field | Value |
| ----- | ----- |
| drain\_id | D001, D002 ... |
| type | main / secondary / ephemeral |
| order\_no | 1,2,3... |
| control | structural / topographic / artificial / uncertain |
| pattern | straight / offset / elbow / parallel / normal |
| evidence | DTM / hillshade / slope / RGB / field |
| confidence | high / medium / low |
| field\_check | yes / no / priority |
| note | Interpretation and uncertainty |

## **5.7.3 Lineament digitizing workflow**

**1\.** RGB orthomosaic дээр outcrop, quartz-like light ridge, gossan/oxidation, color/texture boundary, old working хайна.

**2\.** 45/135/225/315 hillshade бүр дээр linear morphology хайж feature олон illumination-д давтагдах эсэхийг шалгана.

**3\.** Slope дээр break-in-slope/scarp/ridge edge; LRM/TPI/TRI дээр local morphology; intensity дээр surface contrast шалгана.

**4\.** Drainage дээр straight valley, offset, elbow, parallel pattern шалгана.

**5\.** Road, fence, pipeline, vehicle track, trench, bench, seamline, shadow, flight strip, raster edge, agriculture line-ийг exclusion layer эсвэл note-оор хасна.

**6\.** Хоёр ба түүнээс олон independent evidence давхцвал lineament digitize хийнэ.

**7\.** Azimuth 0-180, length, scale, type candidate, confidence score, evidence\_count, field\_check, status бөглөнө.

## **5.7.4 Lineament confidence**

| Score | Class | Evidence rule |
| :---: | ----- | ----- |
| 5 | High | Hillshade \+ slope \+ RGB \+ drainage \+ intensity/LRM дээр тод |
| 4 | High | 3-4 independent evidence |
| 3 | Medium | 2 independent evidence дээр тогтвортой |
| 2 | Low | Нэг evidence дээр тод, context сул |
| 1 | Low | Таамаг; field verification required |

## **5.7.5 Lineament layer schema**

| Field | Value / rule |
| ----- | ----- |
| line\_id | L001 ... |
| type | fault\_candidate / fracture / ridge / valley / contact / dyke\_candidate / drainage\_control / uncertain |
| azimuth | 0-180° |
| length\_m | Calculated geometry |
| confidence\_score | 1-5 |
| evidence\_count | Number of independent evidence |
| evidence | hillshade/slope/RGB/drainage/intensity/LRM/TPI/field |
| source\_scale | 1:500 / 1:1000 / 1:2000 / regional |
| field\_check | yes / no / priority |
| status | interpreted / verified / rejected / updated |
| note | Geological rationale/uncertainty |

## **5.7.6 Fracture density ба intersection**

**1\.** QA/QC хийсэн lineament layer-ийн selected type/confidence subset үүсгэнэ.

**2\.** 10, 25, 50, 100 м grid/window variants үүсгэнэ.

**3\.** Total lineament length / area гэсэн length density тооцно.

**4\.** Line intersection points үүсгэж intersection density raster гаргана.

**5\.** Azimuth/orientation domain болон rose diagram гаргана.

**6\.** High density \+ multi-direction intersection \+ favorable lithology/alteration/geochemistry давхцлыг target candidate болгоно.

| Interpretation rule: Fracture density өндөр \= хүдэржилт гэсэн үг биш. Exposure bias, mapping scale, drainage density, anthropogenic features, lineament confidence болон lithology effect-ийг тайлагнана. |
| :---- |

## **5.7.7 Target area creation**

| Target type | Minimum rationale |
| ----- | ----- |
| Fault intersection / jog | 2+ high-confidence lineaments \+ geometry \+ support data |
| Structural corridor | Persistent aligned lineament/density/drainage |
| Fold hinge candidate | Curvature/ridge/bedding pattern |
| Dyke/contact candidate | RGB \+ ridge/slope break \+ geology |
| Vein-ridge candidate | Fine linear RGB/relief feature \+ outcrop context |
| Outcrop priority | Exposure, access, structural relevance |
| Drainage anomaly | Offset/elbow/linear valley \+ terrain evidence |

## **5.7.8 Target ranking**

| Factor | Example scoring |
| ----- | ----- |
| Structural favorability | Lineament confidence, density, intersection, jog/hinge |
| Geochemistry | Assay/soil/rock anomaly proximity and strength |
| Geophysics | Magnetic/IP/resistivity anomaly |
| Alteration/lithology | Favorable host/contact/alteration |
| Exposure/access | Outcrop quality, terrain, road/safety |
| Uncertainty | Coverage, density, field validation gap |

## **5.7.9 Field-check point schema**

| Field | Example |
| ----- | ----- |
| point\_id | FC001 |
| target\_id | TAR012 |
| reason | Verify lineament intersection / quartz vein / alteration |
| priority | A/B/C or high/medium/low |
| field\_task | Strike-dip, photo, sample, lithology, alteration, kinematic indicator |
| access/safety | Route, slope, cliff, permission |
| sample\_required | yes/no/type |
| status | planned / visited / verified / rejected |

# **PHASE 5.8 \- 3D OUTCROP, STRUCTURAL MEASUREMENT БА FIELD VALIDATION**

| Талбар | Агуулга |
| ----- | ----- |
| Зорилго | Selected outcrop/trench/cliff point cloud/mesh-ээс plane/facet, strike-dip, joint/vein set, spacing, persistence, width болон confidence гаргах. |
| Үндсэн input | High-density L2/L3/P1 point cloud, oblique images, ROI/target polygons, field photos. |
| Үндсэн output | Cropped/cleaned point cloud, 3D model, structural measurements, stereonet/rose, field-check results. |
| Phase gate | MEASUREMENT ACCEPTED |

## **5.8.1 Applicability ба limitations**

| Appropriate | Not reliable alone |
| ----- | ----- |
| Exposed rock wall, trench, cliff, quarry, outcrop face | Covered/buried structure |
| Joint/vein/bedding/fault surface orientation | Mineralogy/grade |
| Trace length, spacing, surface roughness | Subsurface continuity |
| Multi-angle/oblique coverage | Single nadir view of vertical wall |

## **5.8.2 Processing workflow**

**1\.** Priority outcrop polygon/3D ROI-г QGIS/point-cloud viewer дээр тодорхойлно.

**2\.** Master point cloud-оос ROI crop хийж original ROI copy болон working copy салгана.

**3\.** Noise/outlier, low-confidence/occluded portions-ийг mask/clean хийнэ; cleaning log хадгална.

**4\.** Point density, viewing geometry, wall completeness, scale/control-ийг шалгана.

**5\.** Surface normals тооцож planar/facet segmentation эсвэл manual plane fit хийнэ.

**6\.** Strike, dip, dip direction, spacing, persistence, trace, vein width, roughness хэмжинэ.

**7\.** Orientation sets-ийг cluster/rose/stereonet хэлбэрээр ангилна.

**8\.** RGB texture/oblique photos/field mapping-тай харьцуулж feature type ба confidence өгнө.

**9\.** Result-ийг GPKG болон measurement table-д export хийнэ.

## **5.8.3 Measurement fields**

| Field | Requirement |
| ----- | ----- |
| feature\_id | J001 / V001 / BED001 / F001 |
| outcrop\_id | Related outcrop/target |
| feature\_type | joint / vein / bedding / foliation / fault surface / uncertain |
| strike\_deg | 0-360°; convention documented |
| dip\_deg | 0-90° |
| dip\_dir | 0-360° |
| spacing\_cm | Set spacing; method documented |
| width\_cm | Vein/aperture; image/point precision noted |
| trace\_m | Visible persistence |
| roughness | Method/index or descriptive |
| method | fitted\_plane / facet / manual trace |
| confidence | high/medium/low |
| field\_verified | yes/no |

## **5.8.4 Bias and QA**

* Plane orientation нь visible surface sampling bias-тэй; only exposed/observable planes хэмжигдэнэ.  
* Nadir acquisition vertical wall-ийг дутуу авдаг; oblique/cross-line coverage шаардлагатай.  
* Point density өндөр боловч absolute accuracy муу бол orientation/spacing validation шаардлагатай.  
* Automatic facets-ийг геологич RGB/photo/context-оор review хийнэ.  
* CloudCompare/other open-source tool version, normal radius, segmentation threshold, minimum points зэрэг parameter-ийг хадгална.

## **5.8.5 Field validation**

| Field observation | Compare with UAV result |
| ----- | ----- |
| Strike/dip station | Orientation error |
| Joint/vein spacing | Scale/visibility bias |
| Lithology/contact | Feature classification |
| Kinematic indicator | Fault interpretation |
| Vein/mineral assemblage | Ore relevance |
| Alteration/sample | Target ranking |

# **PHASE 5.9 \- QGIS AI GEOLOGICAL INTERPRETATION PACKAGE**

| Талбар | Агуулга |
| ----- | ----- |
| Зорилго | Master RGB/terrain/interpretation layers-ийг ChatGPT-д уншигдах 12 см/px, 4096 px, 3-band, metadata/index бүхий tile багц болгох. |
| Үндсэн input | Approved RGB, DTM-derived hillshade/slope/LRM, drainage/lineament/target GPKG, tile grid. |
| Үндсэн output | RGB/Hillshade/Slope/Overlay tiles, metadata.txt, Tile Index Map, AI prompt/instruction, QA checklist. |
| Phase gate | AI PACKAGE PASS |

## **5.9.1 Preview standard**

| Indicator | Standard |
| ----- | ----- |
| Pixel size | 0.12 м/px |
| Image size | 4096 × 4096 px |
| Ground coverage | 491.52 × 491.52 м |
| Overlap | 10% ≈410 px ≈49.15 м |
| Format | TIFF / GeoTIFF |
| Compression | JPEG quality 85-90; tiled |
| Bands | RGB 3 bands only |
| Data type | Byte / 8-bit |
| Alpha | None |
| File size | \<20 MB/file |
| Metadata | Each tile |
| Tile Index Map | Required |

## **5.9.2 QGIS master layer preparation**

**1\.** RGB orthomosaic-г project CRS, 0.12 м target resolution, cubic resampling, JPEG compression-тай working preview master болгон export хийнэ.

**2\.** Hillshade-г readable contrast-тай rendered RGB GeoTIFF болгоно.

**3\.** Slope/TPI/TRI/LRM зэрэг pseudocolor layer-ийг raw single-band биш Rendered image хэлбэрээр export хийнэ.

**4\.** Lineament/drainage/target overlay-ийн line width, label, legend-ийг 4096 tile scale-д тохируулна.

**5\.** Master source resolution ба resampled status-ийг metadata field-д бэлтгэнэ.

## **5.9.3 Tile grid**

**1\.** Create Grid tool-оор 491.52 м × 491.52 м tile polygon үүсгэнэ.

**2\.** 10% overlap хэрэгжүүлэхийн тулд adjacent origin step-ийг ойролцоогоор 442.37 м болгоно эсвэл batch extent list ашиглана.

**3\.** tile\_id, row, column, xmin/xmax/ymin/ymax, center, edge\_tile, priority, status талбар үүсгэнэ.

**4\.** Boundary-аас гадуур edge tile байвал valid coverage percentage/NoData-г metadata-д бичнэ.

## **5.9.4 Tile export**

**1\.** GDAL Clip Raster by Extent tool-ийг Run as Batch Process ашиглан tile grid extent-ээр RGB/hillshade/slope/overlay бүрт ажиллуулна.

**2\.** Output filename-д project/block/tile/layer/resolution/size/version ашиглана.

**3\.** Rendered overlay export-д CRS, extent, resolution, background/NoData, JPEG quality-г ижил барина.

**4\.** Band count 3, alpha none, Byte, 4096×4096, 0.12 м, CRS, file size-г шалгана.

**5\.** 20 MB-аас их бол alpha/NoData edge багасгах, JPEG 88→85→80, tile content readibility-г дахин шалгана.

## **5.9.5 Нэг tile-ийн package**

T001\_RGB\_12cm\_4096.tif  
T001\_Hillshade\_12cm\_4096.tif  
T001\_SlopeRGB\_12cm\_4096.tif  
T001\_Lineament\_Drainage\_Overlay\_12cm\_4096.tif  
T001\_metadata.txt

## **5.9.6 Metadata template**

Project:  
Block:  
Tile ID:  
Purpose: AI-assisted geological structural interpretation  
Pixel size: 0.12 m/px  
Image size: 4096 x 4096 px  
Ground coverage: 491.52 x 491.52 m  
Overlap: 10% / approximately 410 px / 49.15 m  
CRS: EPSG:\_\_\_\_  
Vertical datum:  
Source master resolution:  
AI preview resolution: 0.12 m  
Resampled: yes/no  
Upper left / upper right / lower left / lower right / center coordinates:  
Source data and versions:  
Layer set:  
Legend:  
QA file size / bands / alpha / checked by / date:  
Limitations:

## **5.9.7 Tile Index Map**

□ License/block boundary.

□ Tile grid and tile ID labels.

□ 10% overlap explanation.

□ Priority target areas.

□ Main drainage and high-confidence lineaments.

□ North arrow, scale bar, CRS, coordinate grid.

□ Readable legend.

□ Version/date/source note.

## **5.9.8 AI instruction prompt**

Эдгээр файлууд нь ижил tile-ийн RGB orthomosaic, bare-earth DTM-derived hillshade,  
slope болон interpreted lineament/drainage overlay юм.

Дараахыг үнэл:  
1\. Ил гарц, хадархаг гадарга, хөрс, аллюви, ургамлын ялгаа.  
2\. Linear ridge, linear valley, slope break, scarp.  
3\. Fault/fracture/contact/dyke candidate.  
4\. Drainage offset, elbow bend, parallel drainage.  
5\. Structural corridor, intersection, fold-hinge candidate.  
6\. RGB дээр alteration/oxidation/quartz-like ridge candidate.  
7\. Human-made feature болон processing artefact-ийг ялгах.  
8\. Field-check target, priority, required observation/sample.  
9\. Evidence ба confidence-ийг High/Medium/Low гэж тайлагнах.  
10\. Tile edge дээр үргэлжилбэл хөрш tile ID-г заах.

Анхаар: lineament нь fault гэдгийг автоматаар батлахгүй; field validation шаардлагатай.

## **5.9.9 AI tile QA**

□ Pixel size 0.12 м.

□ 4096×4096 pixels.

□ Project CRS correct.

□ Byte / 8-bit.

□ RGB 3 bands only.

□ No alpha.

□ JPEG compression.

□ File \<20 MB.

□ Tile extent matches grid.

□ Metadata and index exist.

□ Legend/readability pass.

□ Preview labeled as non-master.

# **PHASE 5.10 \- GEOLOGICAL INTEGRATION, FINAL DELIVERABLE БА ARCHIVE**

| Талбар | Агуулга |
| ----- | ----- |
| Зорилго | 7 core products, P1/LiDAR imagery, support geology/geochemistry/geophysics болон field validation-ийг нэгтгэн final maps, GPKG, reports, targets, archive гаргах. |
| Үндсэн input | Approved master/derived/interpretation/AI/field results. |
| Үндсэн output | Final QGIS project, GeoPackages, master rasters, maps, reports, target/field plan, checksum archive. |
| Phase gate | FINAL APPROVAL |

## **5.10.1 Integration layer order**

| Order | Layer group |
| :---: | ----- |
| 1 | Boundary, control/check, base/reference |
| 2 | RGB orthomosaic and P1 detail |
| 3 | DTM/DSM/intensity/density |
| 4 | Hillshade/slope/curvature/LRM/TPI/TRI/aspect |
| 5 | Drainage and lineament |
| 6 | Fracture density/intersection/orientation domains |
| 7 | 3D outcrop/structural measurements |
| 8 | Geological map/lithology/contact/occurrence |
| 9 | Geochemistry/assay/alteration/geophysics |
| 10 | Targets, field checks, samples, proposed traverse/trench/drill |

## **5.10.2 Field validation feedback**

**1\.** Field-check point package-ийг coordinate, access, safety, task, required photo/sample/measurement-тэй гаргана.

**2\.** Field team structural station, lithology, contact, kinematic indicator, vein/mineral assemblage, alteration, sample data цуглуулна.

**3\.** Field result-ийг GeoPackage-д import хийж interpreted feature-тэй relationship/ID-аар холбоно.

**4\.** Lineament/target status-ийг verified, rejected, modified, pending гэж шинэчилнэ.

**5\.** Confidence score болон target ranking-ийг шинэчилнэ.

**6\.** Rejected feature болон interpretation change-ийг устгахгүй; audit history/status хадгална.

## **5.10.3 Final deliverable package**

13\_Final\_Deliverables/  
├── 01\_Master\_LAS\_LAZ/  
├── 02\_DTM\_DSM\_DOM/  
├── 03\_Terrain\_Derivatives/  
├── 04\_Structural\_GPKG/  
├── 05\_3D\_Outcrop/  
├── 06\_QGIS\_Project\_Styles/  
├── 07\_Maps\_PDF\_GeoTIFF/  
├── 08\_AI\_Preview/  
├── 09\_Methodology\_Processing\_Report/  
├── 10\_QA\_QC\_Checklists/  
├── 11\_Metadata\_Registers/  
├── 12\_Field\_Validation/  
└── 13\_Checksum\_Archive/

## **5.10.4 Product acceptance**

| Product | Acceptance condition |
| ----- | ----- |
| LAS/LAZ | CRS/height correct; strip/noise/classification/density controlled |
| DTM/DEM | Ground-classified; holes/spikes/steps controlled; source/resolution documented |
| DSM/DOM/RGB | Coverage, blur, seamline, distortion controlled |
| Terrain derivatives | Approved DTM source; algorithm/parameter/version recorded |
| Drainage | Flow-derived; threshold and structural interpretation documented |
| Lineament | Evidence/confidence/scale/artificial exclusion/field status complete |
| Density/intersection | Source subset and grid/window documented |
| 3D outcrop | Method/coverage/orientation/confidence/field comparison documented |
| AI preview | 12 см, 4096, 3 band, alpha none, \<20 MB, metadata/index |
| QGIS/GPKG | No broken paths; schemas/styles/IDs complete |
| Reports | Methods, QA/QC, limitations, reviewer approval |

## **5.10.5 Archive close-out**

**1\.** Final deliverable files-ийн checksum manifest үүсгэнэ.

**2\.** Approved master/derived/preview-ийг read-only archive-д хадгална.

**3\.** Working cache/temp/depth maps-ийг retention policy-ийн дагуу салгана; master source-г устгахгүй.

**4\.** Document/source/software/version register-ийг final болгон хаана.

**5\.** Open REVIEW issues болон known limitations-ийг final report-д жагсаана.

**6\.** Recovery test: QGIS project нээх, sample LAS/GeoTIFF/GPKG унших, checksum verify хийх.

# **APPENDIX A \- DAILY БА PHASE CHECKLISTS**

## **A.1 Өглөөний field checklist**

□ Weather, wind/gust, visibility, sun angle checked.

□ Mission/boundary/terrain-follow DEM correct.

□ Drone, payload, lens, storage, battery, RTK/IMU ready.

□ Base/GCP/CP plan and equipment ready.

□ RTH/highest terrain/obstacle/safety reviewed.

□ Project/block/mission ID confirmed.

## **A.2 Нислэгийн дараах checklist**

□ Mission complete/coverage checked.

□ RTK/IMU/report status recorded.

□ Marker moved/shadowed checked.

□ Raw folder and image count checked.

□ Field log, setting screenshots, weather/battery notes saved.

□ Data handed to Data manager.

## **A.3 Data manager checklist**

□ Standard folder created.

□ Copy 1 complete.

□ File/photo count and size match.

□ Small/zero/corrupt file check complete.

□ Checksum verified.

□ Copy 2 and Copy 3 verified.

□ Input register updated.

□ SD release approved/denied.

## **A.4 LiDAR processing checklist**

□ Terra version and license recorded.

□ Raw/support files complete.

□ POS/PPK method/base coordinate/antenna documented.

□ CRS/height correct.

□ Density/smoothing/optimization/coloring/output set.

□ Terrain-class ground parameters documented.

□ Quality report saved.

□ CP/strip/density/classification QA complete.

□ Outputs named/versioned.

## **A.5 P1 processing checklist**

□ JPG only; DNG archived.

□ Nadir/oblique separated.

□ 35/50 mm groups separated.

□ RTK/EXIF/image/blur checked.

□ Reference settings applied.

□ Stage 1 QA pass.

□ Stage 2 outputs exported.

□ Internal/external QA pass.

□ Georeference method and CP residual documented.

## **A.6 QGIS/interpretation checklist**

□ Master data same CRS/height.

□ DTM source approved.

□ Hillshade 4 azimuths.

□ Slope/curvature/LRM/TPI/TRI/aspect as required.

□ Drainage threshold tested.

□ Lineament evidence/confidence complete.

□ Artificial features excluded.

□ Density/intersection parameters documented.

□ Targets and field-check tasks complete.

# **APPENDIX B \- GEOPACKAGE LAYER SCHEMA**

| Layer | Geometry | Minimum fields |
| ----- | ----- | ----- |
| LAS\_RASTER\_QA\_Issues | Polygon | issue\_id, phase, type, severity, source, evidence, action, status, note |
| Drainage | Line | drain\_id, order, type, control, pattern, evidence, confidence, field\_check, note |
| Lineament\_Interpretation | Line | line\_id, type, azimuth, length\_m, confidence\_score, evidence\_count, evidence, scale, status, note |
| Target\_Areas | Polygon | target\_id, target\_type, priority, rationale, lineament\_ids, support evidence, uncertainty, status |
| Field\_Check\_Points | Point | point\_id, target\_id, reason, priority, task, access, sample/photo/measurement, status |
| Tile\_Grid\_4096\_12cm | Polygon | tile\_id, row, col, bounds, center, edge\_tile, valid\_percent, status |
| Outcrop\_Structural\_Measurements | Point/Line/Polygon | feature\_id, outcrop\_id, type, strike, dip, dip\_dir, spacing, width, trace, method, confidence, verified |
| P1\_LiDAR\_Difference\_Zones | Polygon | zone\_id, block, dz\_mean, dz\_median, dz\_std, dz\_max, cause, action, status |

# **APPENDIX C \- METADATA, PROCESSING REGISTER БА ERROR TABLE**

## **C.1 Processing register minimum**

| Field | Example |
| ----- | ----- |
| project/block/mission | BUDUUNKHAD / B001 / L3\_M001 |
| sensor/lens | L3 / P1 35 мм |
| software/version | DJI Terra 5.1.x / Metashape 2.3.1 / QGIS x.x |
| input version/hash | Raw checksum manifest ID |
| CRS/height | EPSG:32647 / HAE |
| base/PPK | Method, file, coordinate, antenna |
| processing parameters | Density, smoothing, classification, align/depth/ortho settings |
| start/end/operator | Date/time/name |
| output paths/version | Master/derived products |
| QA result | PASS/REVIEW/FAIL |
| reviewer/date | Name/date |

## **C.2 Check-point error table**

| Point | Cover | E field | N field | Z field | ΔE | ΔN | ΔZ | Use |
| ----- | ----- | ----- | ----- | ----- | ----- | ----- | ----- | ----- |
| CP01 | bare rock |  |  |  |  |  |  | Check |
| CP02 | grass |  |  |  |  |  |  | Check |
| CP03 | road |  |  |  |  |  |  | Control/Check |

## **C.3 Terrain derivative metadata**

Product:  
Source DTM file/version:  
Source DTM resolution:  
CRS / vertical datum:  
Algorithm/provider/version:  
Parameters (azimuth, altitude, window, threshold, grid):  
Output resolution/type/NoData:  
Operator/date:  
QA notes:  
Approved by/date:

# **APPENDIX D \- FILE NAMING EXAMPLES БА SOURCE DOCUMENT REGISTER**

## **D.1 Naming examples**

| Category | Example |
| ----- | ----- |
| Raw L3 | 20260805\_BUDUUNKHAD\_B001\_L3\_M001\_RAW |
| Raw P1 35 | 20260805\_BUDUUNKHAD\_B017\_P1\_35\_M001\_RAW |
| Repeat | 20260806\_BUDUUNKHAD\_B017\_P1\_35\_M001\_REPEAT01 |
| L3 LAS | BUDUUNKHAD\_B001\_L3\_LAS\_original\_UTM47N\_HAE.las |
| L3 corrected LAS | BUDUUNKHAD\_B001\_L3\_LAS\_corrected\_v01\_UTM47N\_HAE.laz |
| DTM | BUDUUNKHAD\_B001\_L3\_DTM\_025m\_UTM47N\_HAE\_v01.tif |
| P1 ortho | P1\_GSD04\_B017\_ORTHO\_20260805\_GEOREF\_v02.tif |
| Hillshade | BUDUUNKHAD\_B001\_Hillshade\_315\_v01.tif |
| Lineament GPKG | BUDUUNKHAD\_Structural\_Interpretation\_UTM47N\_v03.gpkg |
| AI tile | BUDUUNKHAD\_B001\_T001\_Hillshade\_12cm\_4096\_v01.tif |

## **D.2 Source document register**

| Source file | Integrated content |
| ----- | ----- |
| 13\. Phase5\_Raw\_Data\_Backup\_Naming\_Convention\_Detailed\_Guide.docx | Folder naming, 3-copy backup, daily workflow, checksum, repeat flight, SD release |
| BH\_DJI\_Terra\_L2\_L3\_Processing\_SOP\_v1.2.docx | Sensor differences, hardware, raw structure, CRS/height, POS/PPK, Terra parameters, terrain classification, QC |
| LiDAR\_Return\_Mode\_Overlap\_Settings\_Summary\_MN.docx | L2 return mode/overlap decision and verification |
| Matrice\_400\_L3\_structural\_geology\_mineral\_exploration.docx | Structural geology role, products, 3D outcrop, integration, limitations |
| P1\_35mm\_M400\_Detail\_Zone\_0\_4cm\_Negdsen\_SOP\_rev3.docx | 35 мм flight, weather, camera, GCP/CP, oblique, checklists |
| P1\_DL50mm\_M400\_Detail\_Zone\_0\_28cm\_32m\_AGL\_SOP\_rev3.docx | 50 мм ultra-detail flight, weather, camera, GCP/CP, oblique |
| P1\_Detail\_Zone\_Metashape\_Processing\_SOP\_rev2.docx | Metashape settings, two-stage processing, QA, georeference/rectify |
| Zenmuse\_L2\_DJI\_Terra\_QGIS\_AI\_Preview\_Shuud\_Dagah\_Zaavar\_v3.docx | QGIS QA, DTM rasterization, terrain, drainage, lineament, 12 см AI tiles |
| XV-023222 Phase 5 v0.5 / folder guides | Stage 1 L3 → Stage 2 P1/L2 logic, control package, QA/QC, folder/traceability |
| Phase5 3800 ha guides | Block/priority/production scale, team, daily production, deliverables, decision gate |

