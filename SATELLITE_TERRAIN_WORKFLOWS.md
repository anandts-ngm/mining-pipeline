# Satellite and terrain processing

The registered `remote-sensing.process` and `terrain.process` operations use the
same source snapshots, raw-baseline checks, sealed runs and delivery mechanism as
other scientific operations. Project paths and scientific choices live in a native
JSON specification. Original files remain immutable.

## Essentials and explicit requests

Campaigns now default to `profile: "essentials"`. Set `profile: "all"` for the
previous complete inspection products, or put an explicit `products` list on a
scene. A scene can override the campaign with `product_profile`. These controls
select work before reading/calibrating pixels, not merely before drawing layers.

| Adapter | Essentials behavior |
| --- | --- |
| Sentinel-2 | Natural RGB, iron-oxide proxy, clay/SWIR proxy and usable-pixel mask; only contributing bands and QA dependencies are processed. |
| Landsat | Available optical reflectance bands and required QA; unrelated thermal assets are not processed. |
| Archived ASTER spectral workflow | VNIR RGB, ferric proxy and QA, plus required calibrated VNIR dependencies; SWIR/TIR and coincidence processing require explicit requests. |
| EnMAP/PRISMA/EMIT L2A | A small visible-wavelength context when no analysis is requested; declared features read their required band union. Full calibrated cubes are opt-in. |
| EMIT L2B | Provider class, depth, fit and supplied uncertainty needed to qualify those classes. |
| ASTER GED/AST05/ECOSTRESS | Requested emissivity and its supplied uncertainty; temperature and standalone QA views are opt-in. |

For example, `products: ["EMIT_reflectance"]` explicitly requests the full EMIT
reflectance cube. An `analysis` definition named `absorption_2200`, together with
`products: ["absorption_2200"]`, requests only that feature and its reproducible
dependencies. It does not claim that the feature establishes a mineral identity.

The default QGIS project loads essential layers only. The separate inventory QGIS
project retains access to diagnostics using the same rasters. Configure the view
independently of computation:

```json
{
  "view": {
    "profile": "essentials",
    "selection": [{"scene_id": "emit_reflectance", "product_name": "EMIT_visible_context"}]
  }
}
```

An explicit view selection must refer to produced products; it does not silently
request new scientific calculations. `view.profile: "all"` shows the detailed
inventory. Required QA, uncertainty, raw acquisitions and source lineage are
retained regardless of whether they are loaded into the essentials project.

## Source standard

| Purpose | Products | Qualification retained |
| --- | --- | --- |
| Regional VNIR/SWIR base | Sentinel-2 L2A | SAFE calibration/offsets, SCL and exposure masks, native band support |
| Multispectral historical comparison | Landsat Collection 2 Level 2 | Current adapter supports Landsat 8/9; reflectance, temperature, emissivity support and QA remain separate |
| Detailed spectral evidence | EnMAP L2A, PRISMA L2D | Wavelengths, FWHM, bad bands, provider calibration, georeferencing and declared quality masks |
| Surface mineral reference | EMIT L2A/L2B | Reflectance/uncertainty/masks or provider mineral codes, band depths, fit and uncertainties; native GLT geometry |
| Historical thermal lithology support | ASTER GED AG100/AG1km v003 and archived AST05 v003/v004 | Emissivity, acquisition/compositing time, uncertainty and QA; GED is not a dated scene |
| Dated thermal support | ECOSTRESS L2G/L2T LSTE v002/v003 | Supplied emissivity/temperature assets, active bands, separate cloud and retrieval QA, uncertainties |
| Regional terrain | Copernicus GLO-30 | DSM, EGM2008, native sampling and source masks |
| Modelled ground and geomorphology | GEDTM30 | Estimated DTM, EGM2008, calibration and model qualifications |
| Independent elevation comparison | ALOS AW3D30 | Optical-stereo DSM, EGM96; compare only after resolving the vertical reference |
| Local fine-scale terrain | Drone DTM/DSM from the drone photogrammetry pipeline, adopted by Phase 05 and not processed here | The producer's terrain manifest: sampling, frame, vertical datum, checks and hashes |

All spectral sources use `ScientificDatasetContract` and `SpectralProcessing`.
Physical quantities are explicit: temperature cannot substitute for emissivity,
mineral class codes cannot substitute for reflectance, and resampling cannot
improve the measurement's native support. Product versions and source metadata
must satisfy the implemented adapter; an unsupported format is a visible error.

Provider references: [Sentinel-2](https://sentiwiki.copernicus.eu/web/s2-processing),
[Landsat Collection 2](https://www.usgs.gov/landsat-missions/landsat-collection-2),
[EnMAP](https://www.enmap.org/data_access/),
[PRISMA](https://www.asi.it/en/earth-science/prisma/),
[EMIT reflectance](https://nasa.github.io/LPDAAC-Data-Resources/external/Exploring_EMIT_L2A_Reflectance.html),
[EMIT mineralogy](https://nasa.github.io/LPDAAC-Data-Resources/external/Working_with_EMIT_L2B_Mineralogy.html),
[ASTER GED](https://lpdaac.usgs.gov/documents/120/ASTERGED_User_Guide_V3.pdf),
[ASTER QA](https://asterweb.jpl.nasa.gov/content/03_data/04_Documents/ASTER%20QA%20Plan%20v2.0.pdf),
[ECOSTRESS](https://ecostress.jpl.nasa.gov/data/atbds-summary-table).

## Running an operation

Install the pinned optional capabilities with `uv sync --locked --all-extras`.
Native PRISMA/EMIT and thermal HDF5 readers use the `satellite` extra (`h5py`);
an installation without that extra reports the missing prerequisite.

Create an invocation file next to the native specification:

```json
{"source_spec": "satellite-processing.json"}
```

Run the registered operation with the project's existing configuration:

```powershell
uv run --no-sync mining-pipeline run --config config/areas/nergui_undur.json --workflow remote-sensing.process --spec config/satellite/nergui_undur_satellite_operation.json
```

Use `--workflow terrain.process` and a terrain invocation for elevation products.
Paths within each native specification resolve against that specification's
directory. All dependent metadata, masks, uncertainty files and boundary sidecars
enter the input snapshot. Operation parameters belong in the native specification.

## Satellite specification

```json
{
  "project": "Example licence",
  "epsg": 32649,
  "boundary": "boundary.gpkg",
  "scenes": [
    {"id": "sentinel", "sensor": "SENTINEL2", "source": "S2_L2A.SAFE.zip", "resolution_m": 20},
    {"id": "landsat", "sensor": "LANDSAT", "metadata": "LC09_MTL.json"},
    {
      "id": "emit_reflectance",
      "sensor": "EMIT",
      "product": "L2A",
      "source": "EMIT_L2A_RFL.nc",
      "uncertainty": {"source": "EMIT_L2A_RFLUNCERT.nc"},
      "quality": {"source": "EMIT_L2A_MASK.nc", "dataset": "mask", "bands": [1, 2, 3, 4, 5, 8], "valid_values": [0]},
      "band_mask": {"source": "EMIT_L2A_MASK.nc", "dataset": "band_mask"}
    }
  ]
}
```

The EMIT mask-band selection above corresponds to the inspected source's named
cloud, cirrus, water, spacecraft, dilated-cloud and aggregate flags. Check the
provider's `mask_bands` labels for each product version; aerosol/water-vapour
measurements are not Boolean cloud flags. Band numbers are one-based.

Additional scene declarations:

- EnMAP: `sensor: "ENMAP"`, `product: "L2A"`, `source` GeoTIFF,
  `metadata` XML, and explicit `quality` source/band/valid-values declarations.
  The accepted values must match the particular provider flag legend.
- PRISMA: `sensor: "PRISMA"`, `product: "L2D"`, native HDF5 `source`,
  `regions: ["VNIR", "SWIR"]`. Provider pixel-error matrices are retained;
  their availability alone is not proof of comprehensive cloud screening.
- EMIT mineralogy: `sensor: "EMIT"`, `product: "L2B"`, `source` MIN file,
  `uncertainty.source` MINUNCERT file, and the corresponding pixel-quality mask.
  L2A's packed spectral-band mask is not a mask for two-dimensional mineral codes.
- ASTER GED: `sensor: "ASTER_GED"`, `product: "AG100"`, `version: "003"`,
  native HDF5 `source` and `temporal_extent: ["2000-01-01", "2008-12-31"]`.
- AST05: `sensor: "ASTER"`, `product: "AST05"`, `version: "004"`,
  `source` directory containing native emissivity bands and both QA planes,
  plus the actual `acquisition_time`.
- ECOSTRESS: `sensor: "ECOSTRESS"`, `product: "ECO_L2G_LSTE"` or
  `"ECO_L2T_LSTE"`, `version`, `acquisition_time`, and named `assets`.
  Each asset declares its source path, HDF dataset if applicable and packed or
  physical encoding. HDF inputs require an authoritative provider grid.
  A broadband emissivity product is not a substitute for multiple spectral bands.

Only the scenes supplied in the specification are processed. This does not claim
that all missions have suitable acquisitions for every licence. Scene-wide cloud
percentages help organise searches; pixel masks inside each licence determine
usable coverage. The inventory records the denominator as the AOI/raster overlap,
not the whole licence when the scene covers only part of it. Diagnostic products
without established screening do not acquire a usable-coverage claim.

The campaign `boundary` now controls native-grid cropping and polygon masks for
every adapter. Optional per-scene bounds further restrict that area. Native CRS
and sampling are preserved; `epsg` controls project/vector presentation where
required, rather than forcing every raster through resampling. Use one configured
licence per job, or declare `area_id_column` in a multi-licence boundary to obtain
separate coverage statistics. Invalid geometry or missing CRS is an error.

Non-overlapping and fully masked scenes are recorded as unavailable. Good scenes
still produce a complete evidence inventory, and abandoned partial scene files
are not published. All-unavailable campaigns retain a gap inventory and an empty
review project. Metadata, calibration, missing declared files and integrity errors
remain hard failures. Mosaics retain the order of available acquisitions and record
which selected inputs supplied no usable observations.

### Products and evidence

`Satellite_Evidence.json` inventories portable raster/contract paths, hashes,
source files, scientific quantities, scene facts, local coverage and limitations.
Use `core.remote_sensing.processing.load_evidence` to validate that inventory
before analytical use. The operation also writes a QGIS project and a style
inventory using the shared scientific colour policy and units. Comparable scalar
layers share physical display limits. Products that need a declared multiband or
categorical interpretation remain explicitly listed rather than receiving a
misleading scalar rendering.

An optional `analysis` list on a hyperspectral scene can request
`continuum_band_depth`, with declared `left_um`, `center_um`, `right_um`,
`max_distance_um` and product/name selection. This is a measured absorption proxy;
it does not by itself establish a mineral identity.

Optional campaign `screening` rules select a product and band, physical units,
operator/thresholds, rationale, mineral-system hypotheses, minimum area and an
explicit heuristic score fraction/basis. No universal mineral threshold or
reliability is supplied by default. Rules require verified calibrated products
with established QA and preserve unknown pixels.

For multiple acquisitions, each screening rule identifies both `scene_id` and
`product_name`. A mosaic is selected as `scene_id: "mosaic:<id>"` and
`product_name: "<id>"`. Those selections also drive upstream product dependencies.
Standalone screening still permits a unique product name without a scene selector;
ambiguous names are rejected. Rules whose selected acquisition is unavailable are
recorded as unavailable, not scored as negative evidence.

`Satellite_Support.json` binds those rules, source contracts, support polygons
and three-state masks: **0 unknown, 1 observed criterion not met, 2 criterion met**.
The polygons are sealed with the run and verified whenever they are reused. They
are review context: no phase or operation scores them, and the declared score
fraction is recorded but not consumed.

Optional `mosaics` declare `id`, ordered `inputs` with `scene_id` and `name`,
`target_crs`, `resolution_m`, optional `bounds`, `method: "first_valid"`, and
`basis`. Only compatible sensor/product/quantity/band/calibration definitions can
be mosaicked. The order is recorded, masks and valid zero are preserved, and a
mosaic replaces a representation of its parents without creating another vote.

## Terrain specification

```json
{
  "target_crs": "EPSG:32649",
  "resolution_m": 30,
  "boundary": "boundary.gpkg",
  "workers": 2,
  "sources": [
    {"id": "glo30", "product_id": "COPERNICUS_GLO30", "path": "glo30.tif", "declaration": "glo30.tif.terrain-source.json"},
    {"id": "gedtm30", "product_id": "GEDTM30", "path": "gedtm30.tif", "declaration": "gedtm30.tif.terrain-source.json"}
  ],
  "comparisons": [{"reference": "glo30", "candidate": "gedtm30"}]
}
```

Available outputs include calibrated elevations, slope, aspect, hillshade, profile/plan
curvature, TRI, TPI and roughness, each with its source contract. The original
integer scale and offset are applied once. Separate surfaces remain separate.
Optional hydrology reuses the existing terrain tooling and reports missing
prerequisites explicitly.

By default only the separately declared elevations and slope/hillshade on the
preferred source are generated. Select additional `derivatives` globally or per
source; supported names are `slope`, `aspect`, `curvature_profile`,
`curvature_plan`, `tpi`, `tri`, `roughness`, `hillshade_<azimuth>` and
`lrm_<radius>m`. A hillshade names its illumination azimuth in three whole-degree
digits (`hillshade_000`, `hillshade_045`, `hillshade_315`); one azimuth hides
lineaments parallel to it, so structural review uses several directions that are
not 180 degrees apart. A local relief model names its window radius in metres
(`lrm_150m`, `lrm_300m`): elevation minus its mean over that square window,
positive on ridges and resistant units and negative in valleys and recessive units.
The radius must span at least one output cell. `comparisons` are explicit in
essentials mode. Use `profile: "all"` for the fixed derivatives with the 315-degree
hillshade and default pairwise comparisons. Hydrology (contours, drainage lines
and watersheds) always requires an explicit request.

`"lineaments": {"source": "glo30", "min_length_m": 500}` drafts lineaments from
the hillshades requested for that source, which need at least two illuminations
that are not 180 degrees apart. Segments shorter than `min_length_m` are dropped.
The draft is written to `<source>/lineaments.gpkg` (layer `lineament_draft`)
with the support each segment earned; it is a structural hypothesis to check in
the field or against mapped faults, not mapped structure.

Derivatives are delivered on the masked elevation's cells, but each neighbourhood
reads the source's own terrain beyond the bounds or boundary, so cells along the
licence edge keep their slope, curvature and local relief. Only windows that leave
the source itself, or reach its own missing cells, lose a value. Hydrology can do
the same for upstream ground: `hydrology.context_buffer_m` routes flow over the
source that far beyond the area, cuts contours and drainage to the area, and keeps
each catchment that reaches into it whole, with its `inside_fraction`.

Each run also writes `Terrain_Processing.qgz`. Rasters take the shared scientific
colours from the unit their contract records: cividis elevation, grey hillshade,
cyclic aspect, and zero-centred coolwarm for curvature, local relief, TPI and
DEM differences. Layers of one quantity share a stretch so they compare directly,
except that each local-relief radius keeps its own. The lineament draft and drainage
open switched on above one hillshade; everything else is listed but off.

For example, `derivatives: ["slope", "aspect"]` replaces the default derivative
selection. An empty list requests elevation only. Elevation surfaces keep their
declared DSM/DTM meaning even when one serves as a fallback for visual context.

AW3D30 and other cross-datum comparisons require a verified, hashed offset record
covering the comparison's CRS and extent. Without it, the comparison is blocked.
A datum offset is not inferred from the mean DSM–DTM difference. `dem.illumination_cosine` computes local
solar incidence; it does not claim an atmospheric correction, reflectance
correction or cast-shadow model.

## Combined review project

`remote-sensing.review` puts the terrain, satellite and ASTER geological-mapping
results into one QGIS project. Its inputs are sealed run folders (run ids or paths):
`terrain_run`, `satellite_run` and `geology_run`, any of which may be left out, and an
optional `boundary` for the opening view.

```json
{"inputs": {"terrain_run": "nergui-terrain-std-20261016",
            "satellite_run": "nergui-satellite-std-20261016",
            "geology_run": "nergui-aster-geology-std-20261016"}}
```

Each run contributes its own project unchanged (`Terrain_Processing.qgz`,
`Satellite_Evidence.qgz`, and one `Geological_Mapping.qgz` per ASTER scene) under
its own heading, keeping layer styling, grouping and visibility. Layers refer to the
sealed runs' files, so the review recomputes nothing and the runs must stay in place.
The review is context: it registers no evidence and adds nothing to targeting.

The Nergui Undur specifications live in `config/satellite/`, each with an invocation
file that `--spec` can name directly.

## Finding scenes and writing specifications

The pipeline finds scenes in public catalogues without a login; you download them
with your own accounts; one command then writes the specifications above.

```powershell
uv run --no-sync mining-pipeline satellite search --area licence.gpkg --out scene_search --start 2000-01-01 --end 2026-10-28 --sensors ASTER,EMIT,SENTINEL2
uv run --no-sync mining-pipeline satellite specs --area licence.gpkg --folder downloads --out satellite_specs --project "Example licence" --epsg 32649
```

`search` writes `Scene_Search.csv`, `Scene_Search.json` and `Download_List.txt`:
every candidate's acquisition time, cloud cover, share of the area covered and
download links, best first. `--sensors` takes SENTINEL2, ASTER, ASTER_GED, EMIT,
ECOSTRESS or a product key such as AST_L1B. ASTER L1B acquired from 2008-04-01 has
no usable SWIR; prefer earlier scenes for SWIR mapping. LP DAAC links (ASTER, EMIT,
ECOSTRESS) need a free NASA Earthdata Login and Sentinel-2 links a free Copernicus
Data Space account; keep the provider file names when saving.

`specs` reads the download folder and writes `satellite.json`,
`aster_geology.json` and their invocation files, ready for `--spec`, plus a
`README.txt` listing every declared scene, its notes and every file it did not
declare, with the reason. Add mapped structures to `aster_geology.json` by hand.

## Acquisition and validation limits

Provider accounts and authentication are separate from processing specifications.

Native-format regression fixtures exercise calibration, masks, geometry, physical
quantities and uncertainty. Real downloaded scenes need their own QA before
scientific promotion. Shared code does not remove source-specific retrieval
limitations or make correlated acquisitions independent evidence.
