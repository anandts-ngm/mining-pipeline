# Current handoff — 2026-10-15

## Owner decisions, 15 Oct

- The drill-targeting work below and the GEDTM30 decimetre fix are committed and pushed to `main` (the decimetre fix as its own commit first).
- **The whole-Zuun `drilling.calculate` run is skipped for now.** The whole-area magnetics run **r5 completed and sealed at 15:36 on 15 Oct** (`zuun\work\runs\zuun-mag-whole-20261014-r5`, 147 sealed files, started 10:58 by the owner outside the development tool): 10,719 binned readings, 434,638 active cells, 66 tiles, 1.27 GiB scalar and 3.80 GiB MVI kernels; the scalar and MVI fits and all 9 ensemble members of each reached the target misfit; scalar DOI estimated. Each ensemble member took 18-27 min (most of the run), the case for the parallel/kernel-reuse benchmark. One QA/QC workbook cell (318,334 characters) was truncated by Excel to 32,767 (`products/magnetics.py:370`).
- Done 16 Oct (branch `chore/fiona-to-pyogrio-20261016`): fiona is retired, every vector layer call goes through pyogrio (`core/spatial/vector_io.py`), and the repository targets Python 3.14 (pydantic floor 2.12.0). Any `.venv` built for 3.13 must be rebuilt with `uv sync --locked --all-extras`; 3.14 code (`except A, B:`) does not parse on 3.13.
- **This pipeline processes no drone data (L2/L3/P1).** The drone photogrammetry pipeline (DPP, `C:\Users\anand.ts\Downloads\drone-photogrammetry-pipeline`, run on the processing workstation) makes the drone products; Phase 05 only adopts them. Satellite data, including the satellite DEMs, is the default.

## Legacy retirement, branch `chore/retire-legacy-20261015` (15 Oct evening)

Owner, 15 Oct: remove the register-driven Phase 02 processing that overlaps `remote-sensing.process`, remove the legacy, remove ASTER GDEM (other DEMs cover terrain), resolve the phase-output audit items as necessary, and drop the Nudengiin Khar and Darkhan Suujiin Khudag areas.
- Removed: the unused Qgis2threejs draft and out-of-scope capability rows; the Nudengiin Khar and Darkhan Suujiin Khudag configurations, registers and raw manifests.
- Phase 02 now owns only its registered operations (`remote-sensing.process`, `terrain.process`, `interpretation.geological-mapping`), like Phase 11; phase selections skip it and `--only 02` is refused. Deleted with it: `phase02_remote_sensing.py`, `aster_readiness.py`, `remote_sensing_project.py`, `anomaly_stack.py`, `geological_campaign.py` and their tests.
- `config/methodology/phase02_processing.json` became `terrain_profiles.json` (format 2.0.0): GLO30, GEDTM30 and AW3D30 only. ASTER GDEM, generic profiles and register input numbers are gone from the terrain contract.
- Lineaments moved into `terrain.process` (`"lineaments": {"source": ..., "min_length_m": 500}`), drafted from at least two hillshade illuminations into `<source>/lineaments.gpkg`.
- Pinned register numbering is retired: every phase takes the inputs whose `primary_phase` names it; `input_register.phase_binding` is stripped from old documents on load. Buduunkhad's Phase 03 source set therefore follows the register (it now includes input 79 and not 8).
- Phase-output audit (item 7 below): the evidence stack counts all IP lines as one line of evidence; `interpretation.sample-targets` no longer guesses ferric support rasters from the retired producer's file names and accepts ferric polygons without its index column (ferric polygons now come from outside, e.g. a future DPP product). `interpretation.prospect-ranking` and Phase 04 read registered evidence only; nothing to change.
- Followed by the fiona-to-pyogrio and Python 3.14 branch (16 Oct).

## Analyses, 15 Oct evening

- **DDH-02 against the other team's ZN-26-DD12P**, `C:\MINING_PIPELINE_WORK\nergui_undur\ddh02_dd12p_section_20261015` (README, three figures, down-hole CSVs; magnetics from r5, the 29 Sep version kept in `with_29sep_magnetics`). DD12P lies 3-5 m from the surveyed ZN-L3 stations (its workbook says ~40 m); both holes aim at the same chargeability body about 50 m apart. The 29 Sep models stand on the ALOS PALSAR DEM, which is about 24 m below GEDTM30 (EGM2008) here; that is why the GPS, Baltic-77 and r5 heights all read ~25 m higher.
- **ZN-L3 hypothesis test**, `C:\MINING_PIPELINE_WORK\nergui_undur\l3_hypothesis_20261015`: the 12 Oct L3 run's data fit equally well with DD12P's predicted 45 mV/V forced in below 205 m (Huber misfit 590 -> 593-595 after re-fitting the rest), so the L3 data neither require nor exclude the deep chargeability DD12P expects.
- **Zuun 3-D view**, `C:\Users\anand.ts\Desktop\NerguiUndur_Zuun_View_20261015` (composer `C:\MINING_PIPELINE_WORK\nergui_undur\zuun_view_20261015\compose_view.py`): the 6 Oct view with the r5 magnetic bodies (drawn 26 m lower, on the ALOS ground) and drapes, DD12P as a planned hole, and model intervals and 10 m model profiles on DDH-02, DD12P and ZHDH2601.
- **Local 3-D IP, ready for the owner to start**: lines ZN-L2-L4 at 25 m core cells (29 Sep used 50 m), `& 'C:\MINING_PIPELINE_WORK\nergui_undur\specs\start_zuun_ip_local3d_20261015.ps1'` in the owner's own PowerShell, from snapshot `zuun\dev\ip_local3d_20261015_src` (main 4aa5fe4). Run it when CI and other inversions are idle.
## Worktree `C:\Users\anand.ts\Downloads\mp-terrain` (15 Oct, not pushed)

- Branch `feature/terrain-spectral-20261015`, commit 60bc35d: `terrain.process` takes `hillshade_<azimuth>` and `lrm_<radius>m` derivatives, computes neighbourhoods from the terrain beyond the licence (edge cells keep every derivative), and `hydrology.context_buffer_m` routes upstream ground. Licence run `nergui_undur\work\runs\nergui-terrain-full-20261015-v02`: 20 products, every derivative on all 196,275 licence cells, 177 drainage lines, 272 catchments (49 wholly inside). The `-20261015` folder without a suffix is a dry-run reservation, kept.
- Branch `feature/phase05-dpp-adoption-20261015` (on top, uncommitted): Phase 05 reads DPP's `terrain_manifest.json` (schema 1) through `core/terrain/dpp_delivery.py`, verifies sizes and SHA-256, requires the project EPSG, checks zone blocks, and hard-links the products into the run under the old names, so Phase 10 and the target products read them unchanged; `paths.phase05_imagery` optionally adopts DPP's visual mosaic. Removed: `drone_survey.py` (its terrain stack moved to `core/terrain/stack.py`, `display_range` to `core/spatial/raster_display.py`), `lidar_grid.py`, `ortho_previews.py` with `terrain.previews`, `interpretation.ferric-oxide`, drone sources in `terrain.process`, PDAL/CloudCompare/OpenDroneMap capability probes, LAS deliverable checks, and the `laspy`/`lazrs` dependencies. The four area configs lost their DJI-tree Phase 05 paths; a DPP delivery path must be configured before Phase 05 runs again.
- The former Phase 05 functions DPP lacks (field QGIS project, block register, handoff report, ferric-oxide staining, an imagery manifest, per-zone deliveries, optional point audit) were sent to the DPP session as a backlog request for the owner on 15 Oct.
- Static checks pass and the affected tests pass; the full suite waits for memory while r5 runs.
- **Satellite alteration and geology (15 Oct)**, work folder `C:\MINING_PIPELINE_WORK\nergui_undur\satellite_geology_20261015` (specs, frozen code snapshot, validation scripts):
  - `interpretation.geological-mapping` on the three ASTER L1B scenes, run `nergui_undur\work\runs\nergui-aster-geology-20261015-v02` (technical profile; the Heseg Uul master's 35 faults and 61 quartz veins supplied as mapped traces through `mapped_structures.gpkg`). Usable licence coverage (VNIR / SWIR / TIR): 2004-10-05 69% / 61% / 65%; 2001-08-10 26% / 18% / 7%; 2005-08-05 8% / 4% / 1%. Its first real run found a delivery bug: technical-profile rasters without a recorded range (the QA bitfield) crashed the QGIS writer. Fixed in this branch (`products/geological_mapping._raster_style`, test in `test_output_profiles.py`); the two failed runs' folders are kept.
  - EMIT 2026-04-06 continuum band depths at 0.88 (ferric), 2.165 (kaolinite), 2.20 (Al-OH), 2.26 (Fe-OH) and 2.335 um (Mg-OH/carbonate), run `nergui-emit-absorption-20261015`. The SWIR depths are uniform across the licence with negative 2.20 um depths, the dry-vegetation (cellulose/lignin) signature EMIT's own classes report; this acquisition cannot show alteration.
  - Against 838 soil pXRF samples (spatial shift test, 999 shifts, `soil_validation.json`): the ASTER 2004 ferric index follows soil Fe (rho +0.35, p 0.003), Zn (+0.30), Mn (+0.22) and Cu (+0.16, p 0.028); no SWIR or TIR index and no EMIT depth tracks Cu; after Holm correction over 72 tests nothing is individually significant (smallest 0.09). ASTER's 44 mineralization-indicator polygons fall outside the soil grid. Satellite alteration has no demonstrated link to copper here and stays out of targeting.

## Resolving the deferred drill-targeting findings (owner, 14 Oct: "ok lets resolve all")

Work happened in the `mp-structure` worktree (branch `feature/structural-evidence-20261013`, based on `main` f239df8; a backup diff of an earlier state is in `C:\MINING_PIPELINE_WORK\nergui_undur\specs\logs\mp-structure-backup-20261014.diff`).

**Whole-Zuun extent: what the data show** (`C:\MINING_PIPELINE_WORK\nergui_undur\zuun_extent_20261014\`, map `zuun_coverage.png`):
- The Zuun MagArrow survey (folders Heseg_Uul_Nemelt, Heseg_Uul_Skarn, Heseg_Uul_Skarn_Left) is one block of about 60 km², from about 5,444,000 to 5,454,400 N and 679,600 to 688,400 E. The 2026-10-12 analysis polygon covers only its northern quarter.
- The tiled magnetics run used that polygon as its boundary, so it dropped 1,594,045 readings and kept 1,301,136. 114 flights contributed nothing.
- Heseg_Uul_Hoid (12 flights) is the separate Kheseg Uul area (92% inside its working boundary); it is not Zuun.
- IP lines, soil grid, holes and trenches all lie in the northern quarter. The south has magnetics only, so the whole-area result there will mostly be uncommitted.

**Plan, in order:**
1. Split `engine/workflows/drill_targeting.py` into core adapters, one per evidence source, with the engine module orchestrating only (architecture: readers and adapters live in core domain modules). Verify unchanged outputs on the existing spec before changing behaviour.
2. Derive the analysis extent from declared source footprints (magnetic coverage, IP lines, soil, collars, trenches), buffered and clipped to the boundary. Record the extent with the run.
3. Memory for a 4× grid: active-cell compression and float32 layers in the realisation loop.
4. Structure: zones keep their observed segment, so thickness perpendicular to each sampled plane comes from the observation geometry. Where a log interval only mentions crushing, the crushed part's position and thickness inside it are sampled.
5. Designs: every eligible target volume is searched, or excluded with a recorded reason (fixes TV12/TV14 being cut by the 8-largest rule).
6. Reliabilities that are fitted to drilled outcomes are fitted inside each hold-out fold (Beta-shrunk precision on training composites). Report each source's attainable standalone belief against the cutoff.
7. A persisted evaluation utility: pooled and within-hole ROC-AUC, hole-bootstrap intervals, paired comparison between runs, and declared sensitivity/ablation variants (reliability, reach, width, trench-only, hole-only).
8. Hold-out speed: fold-invariant sources built once; folds run in parallel with per-fold seeds; parallel equals serial (tested).
9. Register reader takes a declared column map.
10. `structure` allowed in the `drilling.calculate` spec keys.
11. GEDTM30 decimetre fix (already made) → new whole-area magnetics run (without Hoid), then geology on the new grid, then the final sealed `drilling.calculate` run and the sensitivity variants.

**Status (14 Oct, afternoon):**
- **Steps 1-10 are implemented in `mp-structure`; lint, format and types are clean; the focused tests pass.** New tests: `test_source_calibration.py`, `test_analysis_extent.py`, `test_holdout_metrics.py`, plus additions to `test_target_sources.py`, `test_drill_targeting.py`, `test_realisation_planning.py` and `test_register_readers.py`.
- **The module split was verified before any behaviour changed.** It reproduces yesterday's structure run exactly: every table is identical and the target-model arrays differ by 0.0 (check output `zuun\dev\refactor_check_20261014`, run from the frozen copy `zuun\dev\refactor_check_src`).
- **Behaviour changes after that point:**
  - observation-geometry thickness;
  - all regions searched (`06_designs\Search_Coverage.csv`);
  - fold-refitted reliabilities;
  - per-fold generators;
  - float32 active-cell layers;
  - `Analysis_Extent.gpkg/json` when the extent is declared as footprints;
  - the `sensitivity` stage (`08_sensitivity\Sensitivity_Summary.csv`).
- **Recent-hole source labels are declared** (`log_source`, `pxrf_source`), and so are the geology model prefix (`geology.model_prefix`) and the vertical datum label. Each config keeps today's values.
- **Whole-area kernel sizes, measured** (`zuun_extent_20261014\kernel_probe.py`):
  - cap 12,000 gives 63 m bins and a 13.6 GiB MVI kernel;
  - cap 20,000 gives 19.3 GiB, over the 60%-of-RAM limit;
  - so the run uses 12,000.
- **Running:**
  - `zuun-mag-whole-20261014-run` (spec `specs\zuun_magnetics_whole_20261014.json`: licence boundary, no Hoid). It runs from the frozen worktree `C:\Users\anand.ts\Downloads\mp-mag-whole` (branch `fix/gedtm-terrain-scale-20261014` = main + only the decimetre fix; do not edit it while the run is alive). Logs `specs\logs\zuun-mag-whole.*.txt`.
  - An end-to-end check of the new code on the northern data, `zuun\dev\north_check_20261014`, run from the snapshot `zuun\dev\north_check_src`.
- **Gap found:** the geological map in use (`HesegUul_Geology_MASTER_v3.gpkg`) covers only 681,462-687,581 E, 5,449,719-5,454,426 N. The southern flown block has no map in it; a search of the inputs for a wider one is running.
  - Ground more than `geology.map.support_buffer_m` (250 m) from the map now has unknown rock class (`drill_ensemble.beyond_map`) instead of extrapolated GemPy units.
  - **The search found a licence-wide map**, `1.4\...\3694\Digitization\Nergui Undur geology source package\Output\Nergui_undur_2026.gpkg` (layer `Nergui_undur_geology`, 86 polygons, 8 units, six copies elsewhere in the GDA). It covers the whole southern block.
  - **It is not used.** Its descriptions do not match its codes: γT is described as "Argillite, siltstone, coal-bearing", γπJ as "Argillite, carbonaceous siltstone" and γP as "Clay, sand, tuff, volcanic material", which look shifted against the codes. The geological model classifies units partly from those descriptions.
  - **Decision:** keep the detailed northern master and mark the south as unknown rock. Host rock carries zero weight in targeting (measured as non-discriminating), so this changes only the predicted rock logs in the south.
  - **Open data item:** correct the attribute table of `Nergui_undur_2026.gpkg` against its source legend; then it can extend the model south.
- **GemPy speed (measured on the northern Zuun model, one solve).** It took 62.4 s as built. 44 of the 47.6 s with mesh extraction off are GemPy's numpy kernel evaluation on one core; our code is about 3 s.
  - **Mesh extraction is now off.** GemPy's dual-contouring meshes were computed and discarded, because our surfaces come from contouring the unit grid. That brings one solve to 48.7 s with an identical unit grid.
  - **The PyTorch backend is now the default** (`ModelSettings.engine_backend = "pytorch"`, float64): 10.5 s against 47.0 s, with 0 of 258,324 cells different.
  - **torch is declared** in `pyproject.toml`, from the PyTorch CPU index (`[tool.uv.sources]`). PyPI's Linux torch pulls CUDA 13.0 libraries that conflict with the CuPy `gpu` extra's CUDA 13.2. `uv lock` has been updated; `uv sync` is still to run once no job imports from the shared `.venv` (it already holds 2.14.0+cpu).
  - **A CUDA build has not been benchmarked.**
- **The 3-D IP inversion does not use GemPy.** It is SimPEG on its own octree mesh.
- **Magnetics scene geology** is display support only:
  - **New settings:** `scene_geology` (default on) and `scene_geology_map`, declared like `geology.map` and read through `drill_ensemble.map_frame`. With `support_buffer_m`, the model is built only over the mapped ground.
  - **Why it mattered:** before, it took the largest registered polygon layer, which here is the licence-wide map with shifted attributes, and spent more than 75 min on one core over the whole flown block.
  - **Tests:** `test_magnetic_scene_geology.py`.
- **The first whole-area magnetics run (`zuun-mag-whole-20261014-run`) was stopped at 15:38 while still in that scene model.** Its folder is kept; its stale lock (pid 44944, dead) was removed. It was restarted as **`zuun-mag-whole-20261014-r2`** (spec `specs\zuun_magnetics_whole_20261014_r2.json`, which declares the Heseg Uul master as the scene map with a 250 m buffer). It runs from the snapshot `zuun\dev\mag_whole_r2_src`; logs `specs\logs\zuun-mag-whole-r2.*.txt`. The drill config points at r2.
- **Northern end-to-end check passed** (`zuun\dev\north_check_20261014`; the old polygon and tiled magnetics, all the new code). It took 41 min for targets, designs and hold-out, with the hold-out running 4 folds in parallel.
  - **Fitted reliabilities** (all 714 intervals):

    | Source | Declared | Fitted | Support at drilled intervals |
    |---|---|---|---|
    | IP | 0.60 | 0.58 | 0.8 (the lines reach almost no drilled interval, so drilling cannot test IP) |
    | Magnetics | 0.40 | 0.17 | about 10% mineralised (base rate 11%) |
    | Soil Cu | 0.40 | 0.18 | 6% mineralised |
    | Structure | 0.50 | 0.23 | 20% mineralised (about twice the base rate) |

  - **Only IP (0.58) and the drilled assays can reach the 0.5 belief cutoff on their own**, so targets remain IP-driven. The sensitivity variant `ip_at_tested_level` shows how much rests on that.
  - **All 22 regions were searched** (1,320 designs; `Search_Coverage.csv`).
  - **Hold-out:** pooled ROC-AUC 0.570 (90% interval 0.444-0.689), within-hole 0.497 (chance level). Against the tiled baseline 0.416 the gain is +0.154 (0.023 to 0.278; positive in 97% of draws). Against yesterday's structure run 0.557 it is +0.013 (−0.044 to 0.090), no material change.
  - **Reading:** the evidence ranks which holes are mineralised but not where within a hole.
- **Tiled magnetics fix (14 Oct evening).** r2 used one core of 24: over 80% of each solver step was `core/magnetics/tiling.py` overhead (the model compared once per tile, each tile's sparse projection multiplied over all 1.73 M cells, identity maps rebuilt per tile). Its vector fit held about 27 GB (three copies of every tile projection plus the 13.6 GiB kernel), so the kernel went to disk and the run thrashed; it was stopped in the base MVI (folder kept).
  - Each `Tile` now holds one local index and one volume fraction per global cell; all tiles are projected at once by parallel Numba loops; the local Jacobian is the kernel G (local maps are identities by construction). MVI projections drop from about 12.6 GB to 1.5 GB.
  - At whole-Zuun scale one Jvec+Jtvec projection round trip went from 1.36 s to 0.069 s (scalar) and 4.98 s to 0.215 s (vector) (`zuun\dev\tiling_fix_20261014\projection_benchmark.py`). A full synthetic scalar inversion gives a bit-identical model; the MVI model differs by at most 4e-11 (`compare_inversions.py`). New test `test_tiled_products_match_simpeg_tile_projections`; all 588 magnetics tests pass.
  - **r3** (`zuun-mag-whole-20261014-r3`, snapshot `zuun\dev\mag_whole_r3_src`) finished the scalar base and DOI models (16:49-16:59) and was then stopped by the development tool's background-job memory guard in the base MVI (its stale lock was removed 15 Oct).
  - **r4** (15 Oct 10:00, owner approved; spec `specs\zuun_magnetics_whole_20261014_r4.json` = r2 settings + `inversion_sensitivity_storage: "disk"` in `D:/MINING_PIPELINE_SCRATCH/magnetic_sensitivity`; snapshot `mag_whole_r3_src`) reached the inversion in 19 min, finished the scalar base and DOI by 10:25 and the base MVI by 10:33, and was then stopped by the same memory guard. Its stale lock (pid 47068) is still in `zuun\work\runs\.pipeline.lock`; its kernel scratch folder was cleaned up.
    - Real sizes: 434,638 active cells, so the scalar kernel is 1.36 GB and the MVI 4.1 GB (the 13.6 GiB estimate was wrong). A synthetic tiled fit gives bit-identical models with disk and RAM kernels (new test `test_tiled_disk_kernels_match_ram_and_are_removed`).
    - The process held 19-21 GB private memory during the fits with the kernel on disk; other programs held about 12 GB of the 31.7 GB. The normalised survey is only 1.9 GiB in pandas (4.3 M rows), so most of the rest is still unexplained; it builds up between the geology scene (7.3 GB at 10:16) and the first scalar fit (18.5 GB at 10:20).
    - **r5 is run by the owner** from a normal PowerShell window, outside the development tool's background jobs: `specs\start_zuun_mag_whole_r5.ps1` (same spec and snapshot as r4; it removes the stale lock only if its process is dead; logs `specs\logs\zuun-mag-whole-r5.*.txt`). The drill config's magnetics patterns and extent footprint point at r5. Watch it with `specs\watch_run.ps1 -Run <run dir> -RunId zuun-mag-whole-20261014-r5`.
- **Fault surfaces checked and not adopted** (`C:\MINING_PIPELINE_WORK\nergui_undur\zuun_faults_20261014\FAULT_FEASIBILITY.md`).
  - The Heseg Uul master's `lines` layer holds 35 fault traces (39 km: 7 proven, 22 inferred, 6 from geophysics/air photos), with no dips or displacements, over the northern map sheet only. Targeting does not read them.
  - No fault is observed twice: the trenches run east-west about 500 m apart and offset, and no measured trench fault plane crosses another trench within 400 m.
  - Vertical, unoriented holes cannot place a steep (median 65°) plane in depth: 84% of the depth windows contain logged crushing by chance.
  - Mapped traces show no link to logged crushing against randomly shifted copies (trenches p = 0.60 on 3 crossings; holes within 100 m are 15% crushed against 8% beyond, p = 0.25 on 15 holes).
  - The 99 trench fault attitudes strike N-S, like the proven mapped faults; that population already drives the structure source. GemPy fault groups or LoopStructural would need invented geometry. Oriented core, angled holes across the N-S faults and a southern fault map would change this.

The acceptance repairs and satellite/terrain essentials implementation are now in the main
working folder `C:\Users\anand.ts\Downloads\mining-pipeline`, on `main`, based on
`ad46624` and included in this publication batch. The isolated
development copies remain in `mp-acceptance` and `mp-satellite-essentials`; do not
reapply their diffs over this folder. The structural work in `mp-structure` remains
separate and uncommitted. The concurrent shared scientific colour scheme changes
are preserved, including the QGIS metadata and geological-age colours.

Read [ACCEPTANCE_AND_SATELLITE_2026-10-14.md](ACCEPTANCE_AND_SATELLITE_2026-10-14.md)
for implemented changes, actual data, runtimes and remaining limits, and
[SATELLITE_TERRAIN_WORKFLOWS.md](SATELLITE_TERRAIN_WORKFLOWS.md) for the registered
`remote-sensing.process` and `terrain.process` operations. Drill-targeting review
findings are deferred in [BACKLOG.txt](BACKLOG.txt); no new drill programme was
calculated. The historical notes below retain the structural-run context.

The latest full suite passed against the frozen integration tree: **4,012 tests
passed, 7 skipped** in 353.18 seconds. The integrated files were byte-verified in
the main folder, where Ruff, formatting (623 files), ty, lock validation, wheel
build and both installed-wheel tests passed. Five skips are Windows/environment
limitations; the other two are wheel tests exercised in the separate wheel gate.
Latest verification artifacts are in
`C:\MINING_PIPELINE_WORK\satellite_essentials_20261014`; the earlier acceptance
gate remains in `C:\MINING_PIPELINE_WORK\acceptance_checks_20261013`.

Campaigns now default to `profile: "essentials"`; complete inspection products
require `profile: "all"` or explicit per-scene requests. Product dependencies are
planned before reading pixels. Shared native-grid AOI cropping, per-licence QA,
exact scene screening selectors and unavailable-scene isolation are tested.
EnMAP QA raster validity masks are enforced. A legitimately empty/cloudy scene
is recorded as unavailable without discarding successful scenes; malformed
metadata remains an error. Required provenance and scientific dependencies stay
with the output. Terrain defaults to source elevations and slope/hillshade from
the preferred qualified terrain source; extra derivatives/comparisons are opt-in.

NASA downloads completed: 20 files, 5.11 GB, with source hashes and processing
checks. EnMAP access requires the Geoservice account, distinct from the working
Planning Portal account; PRISMA acquisitions remain unavailable. Do not ask for
passwords or tokens in chat or store credentials in the repository. Existing local
provider sessions are encrypted for the Windows user outside the repository.

The current **10-layer** local review project is
`C:\MINING_PIPELINE_WORK\nergui_undur\essentials_review_20261014\NerguiUndur_Essentials_Review.qgz`.
It includes five satellite views, four terrain layers and the licence outline.
The adjacent `Satellite_All.qgz` retains the 34-product satellite inventory.
The previous 56-layer review project remains in `satellite_evidence_view_20261014_v02`.
These are qualified surface observations, not a validated drill targeting programme.

Real-data essentials processing took 26.54 seconds for five scenes and 1.63
seconds for terrain. Satellite output decreased from 583.94 MB to 3.12 MB through
AOI cropping and product/band selection; full spectral acquisitions are retained.
The 1,743,884 retained band-pixels matched the earlier outputs exactly, with no
mask mismatches or valid pixels outside the licence. Use
`satellite_essentials_20261014_v01\Essentials_Validation_Verified.json` under the
Nergui Undur work directory: it corrects a rotated-grid comparison in the initial
validation script, not the processing outputs. Raw hashes are unchanged.

---

# Historical handoff — Zuun drill calculation, structural evidence, inversion fixes

Updated: 2026-10-13, about 17:10 Asia/Ulaanbaatar. Replaces the 15:10 version of this file.

## Start here

1. Read `AGENTS.md` and `architecture.md`. `architecture.md` records the inversion-performance decisions, the drill-calculation evidence rules (now including the structural source) and the terrain-sampling rule.
2. **Never delete runs** under `C:\MINING_PIPELINE_WORK` or `runs/`; never delete source data. (Checked 15 Oct: the repository's `tmp/` now holds 3 files and there is no repository `runs/` folder, so the earlier 10.5 GB `tmp/` and July runs are no longer in the checkout.)
3. **Long runs import code lazily from the tree they were launched against.** Do not edit, delete or check out files in a tree a live run imports from. Use **absolute paths** everywhere: PowerShell/.NET calls such as `[IO.File]::WriteAllText` resolve relative paths against the process directory (the main tree). Two accidental writes into the main tree occurred this way on 2026-10-13 (both reverted).
4. Check what is running first: `Get-CimInstance Win32_Process -Filter "Name='python.exe'" | ? { $_.CommandLine -match 'run-id|targeting|pytest' }`. The venv `python.exe` is a shim; the worker is its child.
5. Commit/push only when the owner asks. No assistant attribution in commits, trailers or tracked files.

## Result of the structure run (finished 17:48, exit 0)

**Historical hold-out ROC-AUC 0.557, up from 0.416** (714 composites, 79 mineralised; `zuun\dev\targeting_structure\07_holdout\`).
- **The gain is consistent.** A hole-level bootstrap (2,000 resamples of the 14 holes) gives a gain of +0.04 to +0.23 at 90% confidence, and the gain was positive in every resample.
- **Skill is still not demonstrated.** The AUC's own 90% interval is 0.43–0.68, which includes chance (0.5).
- **Where the gain comes from.** Mostly DH-3694-22 (within-hole AUC 0.30 → 0.66), plus higher beliefs in holes 19, 22 and 26, which are the mineralised ones.
- **Where it got worse.** Within DH-3694-19 (0.26 → 0.19): neighbouring zones (trench K-22 on the same profile, holes 20–22) support its barren intervals more than its mineralised ones.
- Beliefs at held-out intercepts are still low (0.0–0.19).
- The 0.5 reliability was measured on the same holes, so this is slightly optimistic.
- The ZHDH2601 blind test is unchanged (rock type Brier 0.081; that hole has no target bins).
- The bootstrap was a quick script run from the shell, not saved. Rerun it from the two `Historical_Holdout.csv` files, joined on hole_id/from_m/to_m.

The process details below are kept for the record.

## Running right now (finished — see above)

**Drill calculation with the structural source — hold-out stage.** Started 16:37. The targets and designs stages are finished, and the hold-out is still running (historically about 1 h).
- Historical PIDs: 23000 was the shim, 19484 the worker. The run finished at 17:48; these IDs do not describe a current job.
- If `07_holdout\` has no summary and the process is gone, relaunch with:
  ```powershell
  $env:PYTHONPATH='C:\Users\anand.ts\Downloads\mp-structure\src'
  & C:\Users\anand.ts\Downloads\mining-pipeline\.venv\Scripts\python.exe C:\MINING_PIPELINE_WORK\nergui_undur\specs\run_targeting_stage.py C:\MINING_PIPELINE_WORK\nergui_undur\specs\zuun_targeting_structure.json C:\MINING_PIPELINE_WORK\nergui_undur\zuun\dev\targeting_structure targets designs holdout
  ```
  Any of the three stages recomputes the target model; the geology ensemble is reused from the hardlinked `02_geology`.
- Output: `C:\MINING_PIPELINE_WORK\nergui_undur\zuun\dev\targeting_structure`. Logs: `C:\MINING_PIPELINE_WORK\nergui_undur\specs\logs\zuun-targeting-structure.{out,err}.txt`. `Targeting_Run.json` is written at the end.
- Spec: `specs\zuun_targeting_structure.json`, made by `specs\make_structure_spec.py` from the tiled spec plus the repository `structure` blocks. Its magnetics point at the sealed run's `phases` folder; the tiled spec's `staging` paths no longer exist since the run was sealed.
- **The question it answers:** does the structure source lift the historical hold-out ROC-AUC above **0.416** (the tiled baseline)? Read it from `Targeting_Run.json` → `holdout.historical`.

Results so far from this run:
- **Zones:** 53 crush zones. 22 come from hole logs: DH-3694-19, 20, 21, 22, 23, 25, 26, 27 and ZHDH2601, some of them long (DH-3694-22 has 91 m crushed at 200–291 m). 31 come from trenches: K-18 5, K-21 5, K-22 12, K-26 5, K-29 4. Only 5 trench zones have a confidently drawn fault within 5 m; the rest draw from the 99 confident fault attitudes. The table is `05_targets\Structure_Zones.csv`.
- **Target volumes:** 23. Structure supports only TV12 (683751 E / 5452389 N, near K-18/K-29, with historical drilling) and TV14 (685093 / 5452407). The other volumes are IP-driven and away from any mapped zone.
- **Programme** (`06_designs\Drill_Programme.csv`): no programme hole uses structure (source balance 0 on all six); they still target the IP volumes.

| Hole | Volume | Collar E/N | Az/dip | Depth | Hit | Target m P10/50/90 |
|---|---|---|---|---|---|---|
| ZDH-01 | TV02 | 685362/5451604 | 100/−55 | 360 | 0.95 | 25/85/110 |
| ZDH-02 | TV01 | 686034/5452048 | 250/−45 | 430 | 0.93 | 35/82.5/107.5 |
| ZDH-03 | TV05 | 685473/5451984 | 060/−45 | 350 | 0.88 | 0/65/70 |
| ZDH-04 (reserve) | TV06 | 686187/5453734 | 150/−55 | 330 | 0.67 | 0/90/122.5 |
| ZDH-05 (reserve) | TV01 | 685859/5452148 | 140/−45 | 430 | 0.88 | 5/90/102.5 |
| ZDH-06 (reserve) | TV08 | 685296/5450380 | 090/−55 | 350 | 0.62 | 0/32.5/60 |

## Uncommitted work — worktree `C:\Users\anand.ts\Downloads\mp-structure`

The branch is `feature/structural-evidence-20261013`, created from `main` at ad46624. Nothing is committed. Two independent changes; commit them separately when the owner asks:

**1. GEDTM30 decimetre bug (fix, should go in first).**
- **The bug:** `core/magnetics/numerical_inversion._terrain_values` sampled the DEM with raw `dataset.sample`. GEDTM30 stores int32 decimetres with a 0.1 scale, so terrain came out ×10.
- **Fix:** it now uses the shared `core/terrain/terrain_sampling.RasterTerrain`, which applies the scale and offset. The regression test is a decimetre raster in `tests/test_magnetic_processing.py::test_walked_readings_are_inverted_from_the_terrain_at_the_carried_sensor_height`.
- **Damage done:**
  - The walking block `block_GROUND_B01` in the sealed `zuun-mag-tiled-20261013` was inverted on that terrain; its model spans 7.7–10.9 km elevation and is invalid.
  - The regional *model* is fine, because its geometry comes from the flight. Its terrain-referenced *products* (`products/magnetic_inversion.py`: bodies, depth slices, voxel GeoPackage) used the same sampler, and the regional folder holds none of them.
  - The drill calculation is **unaffected**: it reads the regional VTUs with its own correct sampler.
- **Needs:** a new magnetics run (never edit the sealed one) for GROUND_B01 and the regional products, after this fix is on the tree the run imports.

**2. Structural (crush-zone) evidence source for `drilling.calculate`** (the owner's request: "lets use the k trench tables and crush zones to refine our drillhole calculations").
- `core/interpretation/target_sources.py`:
  - `CrushZone` holds a zone's position, thickness, position sd, its group (hole or trench) and an optional measured attitude.
  - `plane_normal`.
  - `structural_source`: each zone becomes a plane. The support is a Gaussian across the plane (width = max(half thickness, minimum half-width) + position sd) times a Wendland taper along it out to the reach. There are options for reach × attitude draw. A zone only ever commits mass to the target.
- `core/drilling/logged_holes.token_intervals`: merged spans whose log text names any crush token.
- `core/drilling/trench_tables.py` (new): reads the K-trench `csv\<ID>_{COLLAR,ZONE,STRUCT}.csv`.
  - `zone_attitude`: the nearest FLAG_CONF=H fault/zone_edge within the tolerance.
  - `measured_attitudes`: the population.
  - It copes with K-27's STRUCT table, which has positions only.
- `engine/workflows/drill_targeting.py`:
  - `crush_zones` places hole zones from the hole's position draws, using its own seeded generator. It places trench zones by chainage along the peg-fitted centre-lines (statuses PLACED/PROVISIONAL), 1.2 m below ground.
  - **A held-out hole's own zones are withheld.**
  - Wired into `target_model` as source `structure`; writes `Structure_Zones.csv`.
  - `source_paths` includes the trench CSVs and centre-lines.
  - Logged-class `text` is no longer cut at 160 characters: the cut hid 3 of 28 "дроблен" mentions and half the mylonite ones. This also passes full descriptions to the geology stage's cover classifier.
- `config/drilling/nergui_undur_zuun_targeting.json`: the top-level `structure` block (paths, tokens, attitude rules) and `targets.sources.structure` (reliability 0.5, attitude sd 7.5°, 16 draws, reach 100/200/400 m), each with a basis text.
  - The 0.5 reliability comes from the same historical holes the hold-out scores, which flatters the hold-out slightly. The basis text says so.
- Tests: `tests/test_target_sources.py` (structural source, plane normals), `tests/test_logged_holes.py` (`token_intervals`), new `tests/test_trench_tables.py`, and `tests/test_drill_targeting.py` (`crush_zones` placement, unresolved trenches ignored, held-out hole withheld).
- `architecture.md`: a structural-source paragraph and the terrain-sampling rule.

**Checks done:** `ruff check .`, `ruff format --check .` and `ty check` are clean in the worktree. The focused tests pass: the four files above plus `tests/test_magnetic_processing.py`. **Not done:** the full suite, `uv lock --check`, the wheel build. Run the full gate before committing (`pytest -n 8`, or `-n 3` while a long run holds memory).

Worktree recipe: `$env:PYTHONPATH='C:\Users\anand.ts\Downloads\mp-structure\src'; & C:\Users\anand.ts\Downloads\mining-pipeline\.venv\Scripts\python.exe -m pytest ...`. Use `ruff.exe`/`ty.exe` from the same `.venv\Scripts`, with `ty check --python C:\Users\anand.ts\Downloads\mining-pipeline\.venv`.

## Data filed today

- **K-trench interval tables** (all eight: K-18, 21, 22, 24, 25, 26, 27, 29): `C:\MINING_PIPELINE_INPUTS\nergui_undur\1. Geological Data Acquisition\7. Trenching\02. Processing & QA-QC\Historical Trench Digitization\Interval Tables 2026-10-13\`, with `PROVENANCE.txt`.
  - They are drillhole-style tables: COLLAR, SURVEY, POINTS, LITH, ZONE, ALT, MIN, STRUCT, SAMPLE, QC, CODES (K-21 and later also have SYMBOLS and TEXT).
  - They carry no coordinates and no assays; join samples by SAMPLE_ID when assays exist.
  - STRUCT AZ is the dip azimuth, in Soviet notation.
- **Trench centre-lines from the survey pegs** replace the footprints the owner called "the wrong one and overdrawn".
  - Folder: `...\1. Geospatial Framework & Historical Data\1.4 Historical & Legacy Data\02. Georeferencing, Digitization & QA-QC\3694\Digitization\Trench\GPKG\`.
  - Files: `3694_trench_centrelines_from_pegs_20261013.gpkg` (layers `trench_centrelines`, `trench_pegs`, `grid_fit`), `_QA.csv` and `README.txt`.
  - Script: `C:\MINING_PIPELINE_WORK\nergui_undur\trench_georef_20261013\georef_trenches_from_pegs.py`.
  - PLACED: K-21 (sd 12.9 m), K-22 (5.0), K-25 (7.9), K-26 (11.8), K-27 (6.2). PROVISIONAL: K-18 (25.6), K-24 (9.1), K-29 (25.8).
  - Each line starts at chainage 0 and is exactly COLLAR LENGTH long.
  - Grid A (50 m pegs) is calibrated on holes 19, 20, 22, 23 and 25; grid B (25 m pegs) on holes 27, 30, 32 and 33.
  - The drawn azimuths needed −2.6° to −10.4° of rotation (median −7.6°), probably magnetic bearings; this is unverified.
  - **Open issues:**
    - K-18/K-29 east–west position: profile ПР43 has no calibration hole. A 2026 GPS fix at either end would settle it.
    - K-25 and K-26 labels need re-reading on the scans.
    - K-21 may run beside the drill line, not over it.
    - Drill-register corrections: hole 24 is ПК374; 26 is on ПР13; 39 is on ПР47; 38 is about 97 m north of ПР19; 21's map position is about 40 m west of the drill site found in 2026.
    - The old polygon labelled "K-27" is a different trench.
  - The old footprints GPKG (`3694_trench_footprints_original_v2.gpkg`) is now in `GPKG\superseded\`, moved unchanged after QGIS was closed (sha256 A5E29C68…092681, noted at the end of the README).
- **One-off 3-D view of the tiled programme** (owner request), in `C:\MINING_PIPELINE_WORK\nergui_undur\zuun\dev\drill_programme_view_20261013\`:
  - `Zuun_Drill_Programme_20261013.gpkg`: planned collars, traces, predicted target intervals, predicted 10 m log bins, existing holes and target-volume centroids; all 3-D, EPSG:32649.
  - `Zuun_Drill_Programme_3D_20261013.html`: a copy of the tiled magnetics scene with ZDH-01..06, 18 existing holes and the 22 target volumes. The 10 GROUND_B01 bodies are withheld because of the bug.
  - Built by `build_view.py` in the same folder. It shows the **tiled** programme (`targeting_tiled`), not the structure run. Rebuild by pointing `CALC` at `targeting_structure` if the owner wants the new one.

## State of `main`

`main` = `origin/main` = **ad46624** (full gate passed). The main working tree `C:\Users\anand.ts\Downloads\mining-pipeline` is still on branch `refactor/essentials-20261012` at 5466651; `git switch main` there once nothing imports from it. The worktrees `mp-cut-safe`, `mp-cut-followup`, `mp-cut-trial`, `mp-cut-refresh`, `mp-cut-plans` and `mp-cuts` under `C:\Users\anand.ts\Downloads\` are merged and can be removed with `git worktree remove`.

Commits since 030f376:
- 4923934: `drilling.calculate`; `drilling.plan` and trench planning retired.
- 5466651: magnetic tiling, IP SuperLU, parallel IP ensembles, parallel MagArrow conversion.
- c286ee6, da04dc5, f82fc5f, 84fbffc, 504c0c6: operation retirements and dead code.
- e0a5215: caveats in report.pdf, raw lineage, shared IP base settings.
- ad46624: IP runs may refine the declared section settings.

Source went from 118.8K to 109.1K lines.

## Runs

- **Tiled magnetics** `zuun-mag-tiled-20261013`, **sealed**. Spec `specs\zuun_magnetics_tiled_20261013.json`; models in `zuun\work\runs\zuun-mag-tiled-20261013\phases\11\scientific\inversion\{regional,block_GROUND_B01}`. The regional model is good. **GROUND_B01 is invalid** (decimetre bug).
- **Drill calculation, tiled baseline:** `zuun\dev\targeting_tiled`. Historical hold-out ROC-AUC **0.416**. IP carries the ranking; magnetics is about 0 (its core and halo readings cancel); soil Cu slightly opposes; 21–73% of each path is unknown.
- **Drill calculation with structure:** `zuun\dev\targeting_structure` (see "Running right now").
- The untiled run `zuun-mag-20261012` was stopped by the owner; its base models are in its `staging`.

## Drill calculation — how it works

- Operation `drilling.calculate`; implementation `engine/workflows/drill_targeting.py`; spec `config/drilling/nergui_undur_zuun_targeting.json`. Every prior, reliability and threshold has a basis text.
- Dev runner: `python C:\MINING_PIPELINE_WORK\nergui_undur\specs\run_targeting_stage.py <spec> <output> [targets designs holdout | geology]`. It reuses `02_geology`. Launcher scripts need the `if __name__ == "__main__":` guard, because Windows spawn re-imports the launcher.
- Inputs: raw GDA files (holes, logs, geology map, pXRF, GEDTM30, licence boundary, trench tables and centre-lines), the 9 IP line runs (`C:\MINING_PIPELINE_WORK\nergui_undur\parallel\ip-zn-l*`; L3 and L5 are Huber reruns) and the regional magnetic VTUs.
- Geology: 64 jointly sampled GemPy models (`zuun\dev\targeting_conditioned\02_geology`), conditioned on 7 logged contacts. Log-weighting was rejected on held-out holes (Brier 0.88 weighted vs 0.68 equal).
- Host rock is neutral (9.0% / 8.3% of composites at follow-up grade in either intrusive, against 50% in logged crush/breccia zones). That is why the structural source exists.
- The hold-out is slow because `historical_holdout` rebuilds the full target model per held-out hole (14 folds × 128 realisations), sequentially. Only the downhole and structure sources change between folds.

## Owner direction, 2026-10-13 ~17:40: general-purpose, modular, the whole Zuun area, best methods

> "all of this should be a general purpose solution, and modular, also we are going to calculate drill holes on the entire zuun area (not just the northern part) using the best possible methodologies we have"

**Extent today.** The analysis grid is a hand-made polygon, `specs\Zuun_Analysis_Area_20261012.gpkg`: 14.5 km², 682513–688082 E, 5450282–5454426 N. Its basis says it is the hull of the collars, IP **ZN-L1..L7** and the soil grid, buffered 750 m and clipped to the licence.
- **What it covers:** all of the regional magnetic survey (13.6 km²), the whole ZN soil-plan area (`Subarea Boundaries\Zuun\NU26_ZN_plan.gpkg`, layer `ZN_area`, 4.9 km²) and the walking block.
- **What it misses in the south:** ZN-L9 runs at 5449865–5450458 N, so most of it is south of the grid. Only about 16% of its model columns are inside, and ZN-L8 is cut too. These lines were added after the polygon was drawn.
- **Magnetics:** the survey also stops at 5450282 N. South of that the only geophysics is IP.

**What "general purpose and modular" still needs:**
1. **Derive the analysis extent from the evidence**, not from a hand-drawn file. Take the union of every declared source's footprint (IP line models, magnetic coverage, soil grid, collars, trench lines), buffered and clipped to a declared boundary, and record it. This also fixes the L8/L9 cut. The geology ensemble must then be recomputed on the larger grid, because GemPy runs on the grid extent (64 models, about 1 h).
2. **Split `engine/workflows/drill_targeting.py` (2,080 lines) into per-source adapters**: holes and logs, geology, IP, magnetics, surface, structure. `target_model` would then just collect sources. Each adapter's science should stay in `core`, and a new area should need only a spec.
3. **Generalise the historical register reader.** `register_readers._read_register` reads the converted F-3694 workbook by column position. It should take a declared column map so other licences' registers work.
4. **Run the calculation as the sealed `drilling.calculate` operation** for the final result, not through the dev runner scripts in `C:\MINING_PIPELINE_WORK\nergui_undur\specs`.

**What "best possible methods" means here.** The evidence stack has **no demonstrated skill yet**: hold-out ROC-AUC 0.416 (0.5 is chance). So the most valuable work is evidence that can be tested, not more machinery:
- The structure source (hold-out pending).
- Fix and rerun magnetics: the decimetre bug for GROUND_B01, plus the 21 MagArrow flights the collection audit found never ingested. Check whether the tiled run included them.
- A joint 3-D IP inversion, so cells between lines stop being unknown. Check memory admission first (the last attempt peaked around 23 GB).
- SGS assays when they arrive.
- Reliabilities fitted by hold-out instead of declared, as a regularised fit checked by leave-one-hole-out, with only 79 mineralised composites.
- Then rank across the whole area.

## Open work, in priority order

1. **Structure hold-out: done (0.557 vs 0.416; reported to the owner).** It helps, but skill above chance is not yet demonstrated.
   - Next, with the owner's agreement: sensitivity to reliability, reach and minimum width; trench zones only versus hole zones only; and whether the IP-only volumes, which the programme still targets, deserve their rank now that structure, not IP, carries the hold-out gain.
2. **Gate and commit the worktree** when the owner asks: two commits (decimetre fix; structural source), then merge to `main`.
3. **Rerun magnetics** after the decimetre fix, for GROUND_B01 and the regional products, in a new run. Then decide whether walking-block members enter the drill calculation (the target model merges members across scopes, and the first-listed scope keeps overlapping cells).
4. **Hold-out speed:** cache the fold-invariant sources and run the folds in parallel processes.
5. **Lab assays:** when SGS results arrive, bring them in with the phases' CRM/blank/duplicate QC. Then join the trench SAMPLE ids too.
6. **Raw integrity for operations:** Phase 00's raw check skips operations, including `drilling.calculate`.
7. **Phase-output audit** - done 15 Oct on `chore/retire-legacy-20261015` (see the top of this file).
8. **Carried items:** regenerating visual deliverables under colour policy 2.0, the magnetic hillshade aspect bug, and the Khetsuu Khutul Phase 10 magnetics gap.

## Owner decisions in force

- Only drill holes are calculated for now; trench and survey planning will be rebuilt from the ground up later.
- K-trench tables and crush zones are now in use (2026-10-13). Satellite (VNIR/SWIR/TIR) evidence is still deferred.
- Keep both the scalar and MVI magnetics, with ensembles.
- The output is ranked complete trajectories with predicted intervals, supporting sources and unknown share, never weighted-map coordinates. Scores are frequencies over the stated models, not discovery probabilities.
- Commit/push only when asked; no assistant attribution.

## Environment

- Windows, PowerShell. Python 3.14 venv; `uv run --no-sync ...`.
- Checks: `ruff check .`, `ruff format --check .`, `ty check`, `uv lock --check`, `pytest -n 8` (`-n 3` when a long run holds memory).
- Hardware: i9-14900HX (32 threads), 32 GB RAM, RTX 4060 laptop 8 GB.
- Magnetics: SimPEG 0.25.2. Use `inversion_tile_size_m` for any survey whose MVI kernel would exceed about 19 GiB.
- IP: 2-D lines use SuperLU automatically; `ensemble_workers` runs members in parallel.
- Another session's pytest (`pythoncore-3.13-64\python.exe -m pytest -ra`) was seen running at 16:28. Check before switching branches in the main tree.
