"""Build clipped remote-sensing, terrain, interpretation, and QGIS products for Phase 02.

Derived products remain support evidence until validated against field and laboratory data.
"""

from __future__ import annotations

import re
from pathlib import Path

from mining_pipeline.core import (
    aster,
    aster_readiness,
    dem,
    geological_campaign,
    hydrology,
    kompsat,
    lineaments,
    naming,
    raster_writers,
    registers,
    remote_sensing_project,
    sentinel,
    vector_io,
)
from mining_pipeline.core import crs as crs_mod
from mining_pipeline.core.evidence_manifest import (
    EvidenceExecutionMode,
    EvidenceRole,
    PhaseEvidenceProduct,
)
from mining_pipeline.core.methodology import load_phase02_processing_contract
from mining_pipeline.core.qaqc import RECORDED_ACCEPTANCE, Decision, QAQCReport, new_report
from mining_pipeline.phases.base import Phase, PhaseResult, RequiredProduct, RunContext

# Support-evidence stamp required on every Phase 02 output (guides §13/§16).
SUPPORT_VALIDATION = "Support evidence only"
SUPPORT_LIMITATION = "Not ore proof; requires field/lab validation"

_RS_LOG_COLUMNS = [
    "no",
    "filename",
    "source_group",
    "native_epsg",
    "output_crs",
    "processing_action",
    "clip_buffer",
    "compression",
    "output",
    "derivative",
    "validation_status",
    "limitation",
    "decision",
    "note",
]

_TERRAIN_INDEX_COLUMNS = [
    "dem_source_no",
    "dem_source_file",
    "derivative",
    "output_filename",
    "output_crs",
    "validation_status",
    "limitation",
]

# Per-product input groups (raw input numbers).
_DEM_ELEV = {9, 12}  # ASTER GDEM, ALOS-PALSAR DEM -> reproject+clip+COG + terrain derivatives
_DEM_SUPPORT = {10, 16, 20}  # NumObservations (int), ALOS hillshade (float), ALOS slope (float)
_DEM_CATEGORICAL = {10}  # only #10 (NumObservations) is a true count raster; #16 is continuous
_SENTINEL = {74, 77, 78}  # received composites/ratio stacks -> reproject+clip(1 km)+COG
_BASEMAP_NOCLIP = {75}  # 2.4 m Google basemap -> reproject only
_BASEMAP_CLIP = {76}  # 0.15 m high-res basemap -> reproject + clip 1 km
_KOMPSAT_BANDS = {24, 28, 32, 36, 40}
#: Buduunkhad's ASTER granule. Retained because that chain's outputs are byte-pinned against this
#: exact input number, but membership is no longer decided by it: an area that registers its ASTER
#: source at a different number, or registers no primary granule at all, is answered by
#: :func:`_is_aster_primary_source` instead.
_ASTER_HDF = {73}


def _processing_role(rec: object, *, legacy_numbering: bool) -> str:
    """What Phase 02 should do with this raster.

    ``file_type`` is "raster" for an elevation model, a hillshade, a Sentinel composite and a
    basemap alike, so the role came from sets of input numbers describing Buduunkhad's register.
    A register that states the role answers for itself. One that does not keeps the legacy sets,
    but only where those numbers mean what they meant - an area binding by its own primary_phase
    column must not inherit another licence's routing because its numbering happens to overlap.
    """

    declared = str(getattr(rec, "processing_role", "") or "").strip()
    if declared:
        return declared
    if not legacy_numbering:
        return ""
    number = getattr(rec, "no", None)
    for role, numbers in (
        ("aster-granule", _ASTER_HDF),
        ("kompsat-band", _KOMPSAT_BANDS),
        ("dem-elevation", _DEM_ELEV),
        ("dem-support", _DEM_SUPPORT),
        ("sentinel-composite", _SENTINEL),
        ("basemap-full", _BASEMAP_NOCLIP),
        ("basemap-clip", _BASEMAP_CLIP),
    ):
        if number in numbers:
            return role
    return ""


def _is_aster_primary_source(rec: object) -> bool:
    """Whether a registered input is a primary ASTER granule this phase can process.

    The band maths needs the granule, not a picture of its result. An area that arrives with
    alteration indices already computed elsewhere has no primary source here, and saying so is
    different from saying the chain failed.
    """

    return getattr(rec, "file_type", "") == "hdf" or getattr(rec, "no", None) in _ASTER_HDF


_DEM_CLIP_M = 5000
_SENTINEL_CLIP_M = 1000
_BASEMAP_CLIP_M = 1000

# NumObservations (#10) is a uint8 count where 0 is a valid reading, so the clip must not leave
# out-of-AOI margins as 0 (that conflates with genuine zero-observation cells). Flag the margin
# with 255 (uint8 max, above the observed count range) so it is recorded as nodata instead.
_SUPPORT_NODATA_FALLBACK: dict[int, float] = {10: 255.0}

# A few received Sentinel "composites" bundle extra raw-reflectance bands alongside the named
# product. #78 (LithologyIndex) ships 8 bands, but the deliverable is the 3 named ratios
# (B11/B12, B08/B11, B04/B03) = bands 1-3; keep those, drop the rest. (Confirmed in the register
# reconciliation: bands 4-8 are raw reflectance DN, not part of the lithology index.)
_SENTINEL_BAND_SUBSET: dict[int, tuple[int, ...]] = {78: (1, 2, 3)}

# The Sentinel composites (#74, #77) are float32 with NO source nodata, so clipping to the
# non-rectangular licence-plus-1-km AOI can fill its bounding-box margin with 0.0 that then reads
# as valid reflectance. Flag the margin with -9999.0 (far outside any reflectance/index/RGB range)
# so it is recorded as nodata — same fix class as #10 above. #78 already carries its own source
# nodata and is left untouched (no entry here -> .get() returns None -> source nodata preserved).
_SENTINEL_NODATA_FALLBACK: dict[int, float] = {74: -9999.0, 77: -9999.0}

# tokens stripped from a raw filename stem when building a clean output description
_STRIP_TOKENS = re.compile(r"_(raw|received_?raw|v\d{2})$", re.IGNORECASE)


def _output_desc(filename: str, data_prefix: str) -> str:
    stem = Path(filename).stem
    if stem.startswith(data_prefix + "_"):
        stem = stem[len(data_prefix) + 1 :]
    prev = None
    while prev != stem:  # strip trailing _raw / _ReceivedRaw / _vNN, possibly stacked
        prev = stem
        stem = _STRIP_TOKENS.sub("", stem)
    return stem


class Phase02RemoteSensing(Phase):
    id = "02"
    name = "Remote Sensing Preprocessing"
    mode = "build"
    consumes_raw_archive = False
    input_numbers = [*range(9, 47), *range(73, 79)]
    required_products = (
        RequiredProduct("Processed remote-sensing raster", "**/*.tif"),
        RequiredProduct(
            "Integrated remote-sensing anomalies",
            "06_RemoteSensing_QAQC/*_RemoteSensing_Anomalies_*.gpkg",
        ),
        RequiredProduct("Remote-sensing QGIS project", "06_RemoteSensing_QAQC/*.qgz"),
        RequiredProduct("Remote-sensing QA/QC report", "06_RemoteSensing_QAQC/*.docx"),
    )
    gate_condition = (
        "Remote-sensing rasters reprojected/clipped to the project target CRS, written as valid "
        "COGs, labelled support evidence; QA/QC passed."
    )
    custom_subfolders = [
        "00_Input_Working_Copy",
        "01_Sentinel2_SNAP13/01_Input",
        "01_Sentinel2_SNAP13/02_QAQC",
        "01_Sentinel2_SNAP13/03_Masks",
        "01_Sentinel2_SNAP13/04_Indices",
        "01_Sentinel2_SNAP13/05_Composites",
        "01_Sentinel2_SNAP13/06_Export_EPSG32647",
        "02_ASTER_Workflow_v5/01_Input_HDF",
        "02_ASTER_Workflow_v5/02_Band_Extraction",
        "02_ASTER_Workflow_v5/03_Project_UTM47",
        "02_ASTER_Workflow_v5/04_Index_Calculation",
        "02_ASTER_Workflow_v5/05_Score_Class_Binary",
        "02_ASTER_Workflow_v5/06_QAQC",
        "03_KOMPSAT2_ILWIS368_QGIS/01_Input_Bundle",
        "03_KOMPSAT2_ILWIS368_QGIS/02_Metadata_RPC_EPH_Check",
        "03_KOMPSAT2_ILWIS368_QGIS/03_Band_Stack",
        "03_KOMPSAT2_ILWIS368_QGIS/04_Orthorectification",
        "03_KOMPSAT2_ILWIS368_QGIS/05_Pansharpen",
        "03_KOMPSAT2_ILWIS368_QGIS/06_NDVI_Lineament_Outcrop",
        "03_KOMPSAT2_ILWIS368_QGIS/07_QAQC",
        "04_ALOS_ASTERGDEM_GlobalMapper_QGIS/01_Input_DEM",
        "04_ALOS_ASTERGDEM_GlobalMapper_QGIS/02_DEM_QAQC",
        "04_ALOS_ASTERGDEM_GlobalMapper_QGIS/03_Reproject_Clip",
        "04_ALOS_ASTERGDEM_GlobalMapper_QGIS/04_Terrain_Derivatives",
        "04_ALOS_ASTERGDEM_GlobalMapper_QGIS/05_Drainage_Watershed",
        "04_ALOS_ASTERGDEM_GlobalMapper_QGIS/06_Access_Safety",
        "05_Basemap_Google_HighRes/01_Input",
        "05_Basemap_Google_HighRes/02_Reproject_Clip",
        "05_Basemap_Google_HighRes/03_QAQC",
        "06_RemoteSensing_QAQC",
        "07_Final_Export_EPSG32647",
    ]

    _rows: list[dict[str, object]]
    _outputs: list[Path]
    _terrain_rows: list[dict[str, object]]
    _derivatives: int
    _reprojected: int
    _skipped: int
    _failed: int
    _flow_skips: list[str]
    _aster_processed: bool
    _aster_targets: int
    _aster_readiness_status: aster_readiness.AsterReadinessStatus | None
    _aster_readiness_path: Path | None
    _aster_extras: list[Path]  # non-COG ASTER outputs (polygons gpkg, threshold register)
    _hydrology_note: str  # "" until attempted; then a produced/skipped summary
    #: The clipped elevation DEM this run produced, set by the dem-elevation role.
    _primary_dem_path: Path | None
    _lineaments_note: str
    _vector_outputs: list[Path]  # hydrology/lineament GPKGs (not COGs)
    _sentinel_safe_processed: bool
    _sentinel_safe_note: str
    _sentinel_extras: list[Path]
    _kompsat_inventory_path: Path | None
    _kompsat_inventory_note: str
    _kompsat_processing_path: Path | None
    _kompsat_processing_note: str
    _anomaly_note: str

    def __init__(self) -> None:
        self._rows = []
        self._outputs = []
        self._terrain_rows = []
        self._derivatives = 0
        self._reprojected = 0
        self._skipped = 0
        self._failed = 0
        self._flow_skips = []
        self._aster_processed = False
        self._aster_targets = 0
        self._aster_readiness_status = None
        self._aster_readiness_path = None
        self._aster_extras = []
        self._hydrology_note = ""
        self._primary_dem_path = None
        #: Raster records the register routed to this phase, whatever became of them.
        self._raster_candidates = 0
        self._lineaments_note = ""
        self._vector_outputs = []
        self._received_alteration_vectors: list[Path] = []
        self._sentinel_safe_processed = False
        self._sentinel_safe_note = ""
        self._sentinel_extras = []
        self._kompsat_inventory_path = None
        self._kompsat_inventory_note = ""
        self._kompsat_processing_path = None
        self._kompsat_processing_note = ""
        self._anomaly_note = "not attempted"

    # ------------------------------------------------------------------ #

    def run(self, ctx: RunContext) -> PhaseResult:
        pdir = ctx.phase_dir(self.id)
        cfg = ctx.config
        result = PhaseResult(self.id, status="dry-run" if ctx.dry_run else "ok")
        rs_log = (
            pdir / "06_RemoteSensing_QAQC" / f"{cfg.register_prefix}_RemoteSensing_QAQC_Log.xlsx"
        )

        if ctx.dry_run:
            registers.write_table_xlsx(
                [], _RS_LOG_COLUMNS, rs_log, sheet_title="RemoteSensing QAQC"
            )
            for note in self._write_method_notes(ctx, pdir):
                result.add_output(note)
            self._write_handover(ctx, pdir, [], result)
            result.add_output(rs_log)
            result.log("dry-run: per-sensor RS folders + method notes + empty QA/QC log + report")
            return result

        epsg = cfg.target_epsg
        dem_aoi = self._load_buffer_aoi(ctx, _DEM_CLIP_M)
        sentinel_aoi = self._load_buffer_aoi(ctx, _SENTINEL_CLIP_M)
        basemap_aoi = self._load_buffer_aoi(ctx, _BASEMAP_CLIP_M)

        dem_reproj_dir = pdir / "04_ALOS_ASTERGDEM_GlobalMapper_QGIS" / "03_Reproject_Clip"
        deriv_dir = pdir / "04_ALOS_ASTERGDEM_GlobalMapper_QGIS" / "04_Terrain_Derivatives"
        sentinel_dir = pdir / "01_Sentinel2_SNAP13" / "06_Export_EPSG32647"
        basemap_dir = pdir / "05_Basemap_Google_HighRes" / "02_Reproject_Clip"
        sar_dir = pdir / "04_ALOS_ASTERGDEM_GlobalMapper_QGIS" / "07_PALSAR_Support"
        generic_dir = pdir / "06_RemoteSensing_QAQC" / "Processed_Rasters"

        # Per-input tuning below is keyed by Buduunkhad's input numbers, so it applies only where
        # those numbers are that register's.
        legacy_numbering = ctx.config.input_register.phase_binding == "pinned"
        for rec in sorted(self.records(ctx), key=lambda r: r.no):
            role = _processing_role(rec, legacy_numbering=legacy_numbering)
            tuning_no = rec.no if legacy_numbering else None
            if rec.file_type == "raster":
                self._raster_candidates += 1
            with ctx.step(f"raster:{role}"):
                if role == "received-alteration-polygon":
                    self._rows.append(self._do_received_alteration_polygon(ctx, rec, dem_aoi, pdir))
                    continue
                if role == "aster-granule" or _is_aster_primary_source(rec):
                    self._rows.append(self._do_aster(ctx, rec, pdir, dem_aoi))
                    continue
                if role == "kompsat-band":
                    self._rows.append(
                        self._note_row(ctx, rec, "KOMPSAT band → exact-bundle RPC+DEM processing")
                    )
                    continue
                if rec.file_type != "raster":
                    continue  # sidecars / browse / thumbnail / pdf

                if role == "dem-elevation":
                    self._rows.append(
                        self._do_dem_elev(ctx, rec, dem_aoi, dem_reproj_dir, deriv_dir, epsg)
                    )
                elif role == "received-alteration":
                    # An alteration index computed elsewhere. It is reprojected and clipped like any
                    # other support raster, but it belongs with the ASTER products it is one of, not
                    # under terrain derivatives - and nothing here recomputed it, which its
                    # provenance has to keep saying.
                    self._rows.append(
                        self._do_passthrough(
                            ctx,
                            rec,
                            aoi=dem_aoi,
                            dest_dir=pdir / "02_ASTER_Workflow_v5" / "04_Index_Calculation",
                            epsg=epsg,
                            clip_label=f"{_DEM_CLIP_M // 1000}km",
                            compress="DEFLATE",
                            categorical=False,
                        )
                    )
                elif role == "dem-support":
                    self._rows.append(
                        self._do_passthrough(
                            ctx,
                            rec,
                            aoi=dem_aoi,
                            dest_dir=deriv_dir,
                            epsg=epsg,
                            clip_label=f"{_DEM_CLIP_M // 1000}km",
                            compress="DEFLATE",
                            categorical=tuning_no in _DEM_CATEGORICAL,
                            nodata_fallback=_SUPPORT_NODATA_FALLBACK.get(tuning_no),
                        )
                    )
                elif role in {"sentinel-composite", "sentinel-lithology"}:
                    self._rows.append(
                        self._do_passthrough(
                            ctx,
                            rec,
                            aoi=sentinel_aoi,
                            dest_dir=sentinel_dir,
                            epsg=epsg,
                            clip_label=f"{_SENTINEL_CLIP_M // 1000}km",
                            compress="DEFLATE",
                            categorical=False,
                            band_subset=(
                                (1, 2, 3)
                                if role == "sentinel-lithology"
                                else _SENTINEL_BAND_SUBSET.get(tuning_no)
                            ),
                            nodata_fallback=(
                                -9999.0
                                if not legacy_numbering
                                else _SENTINEL_NODATA_FALLBACK.get(tuning_no)
                            ),
                        )
                    )
                elif role in {"sar-support", "sar-mask"}:
                    self._rows.append(
                        self._do_passthrough(
                            ctx,
                            rec,
                            aoi=dem_aoi,
                            dest_dir=sar_dir,
                            epsg=epsg,
                            clip_label=f"{_DEM_CLIP_M // 1000}km",
                            compress="DEFLATE",
                            categorical=role == "sar-mask",
                        )
                    )
                elif role == "remote-sensing-composite":
                    self._rows.append(
                        self._do_passthrough(
                            ctx,
                            rec,
                            aoi=dem_aoi,
                            dest_dir=generic_dir,
                            epsg=epsg,
                            clip_label=f"{_DEM_CLIP_M // 1000}km",
                            compress="DEFLATE",
                            categorical=False,
                            nodata_fallback=0.0,
                        )
                    )
                elif role == "basemap-full":
                    self._rows.append(
                        self._do_passthrough(
                            ctx,
                            rec,
                            aoi=None,
                            dest_dir=basemap_dir,
                            epsg=epsg,
                            clip_label="Full",
                            compress="ZSTD",
                            categorical=False,
                            require_aoi=False,
                        )
                    )
                elif role == "basemap-clip":
                    self._rows.append(
                        self._do_passthrough(
                            ctx,
                            rec,
                            aoi=basemap_aoi,
                            dest_dir=basemap_dir,
                            epsg=epsg,
                            clip_label=f"{_BASEMAP_CLIP_M // 1000}km",
                            compress="ZSTD",
                            categorical=False,
                        )
                    )

        if root := ctx.config.phase02_geological_deliverables_root:
            self._aster_extras.extend(
                geological_campaign.materialize(
                    root, pdir / "02_ASTER_Workflow_v5" / "08_Campaign", epsg=epsg
                )
            )
        with ctx.step("sentinel-safe"):
            self._do_sentinel_safe(ctx, pdir, sentinel_aoi)
        with ctx.step("kompsat-inventory"):
            self._do_kompsat_inventory(ctx, pdir)
        with ctx.step("kompsat-processing"):
            self._do_kompsat_processing(ctx, pdir, sentinel_aoi)

        # Post-loop vector products derived from the clipped DEM + its hillshades: the
        # contour/drainage/watershed package (guide §04.5, previously method-note-only) and the
        # first-pass lineament draft. Both degrade to a note when their optional dep is absent.
        with ctx.step("hydrology"):
            self._do_hydrology(ctx, dem_reproj_dir, pdir)
        with ctx.step("lineaments"):
            self._do_lineaments(ctx, deriv_dir)
        with ctx.step("anomaly-stack"):
            self._do_anomaly_stack(ctx, pdir)

        registers.write_table_xlsx(
            self._rows, _RS_LOG_COLUMNS, rs_log, sheet_title="RemoteSensing QAQC"
        )
        for note in self._write_method_notes(ctx, pdir):
            result.add_output(note)
        self._write_handover(ctx, pdir, self._terrain_rows, result)
        result.add_output(rs_log)
        for p in self._outputs:
            result.add_output(p)
        for p in self._aster_extras:
            result.add_output(p)
        self._declare_alteration_evidence(pdir, result)
        for p in self._vector_outputs:
            result.add_output(p)
        for p in self._sentinel_extras:
            result.add_output(p)
        if self._kompsat_inventory_path is not None:
            result.add_output(self._kompsat_inventory_path)
        if self._kompsat_processing_path is not None:
            result.add_output(self._kompsat_processing_path)
        with ctx.step("geology-project"):
            project_layers = self._write_geology_project(ctx, pdir, result)
        result.log(
            f"reprojected/clipped {self._reprojected} raster(s) → COG; "
            f"{self._derivatives} terrain derivative(s); {self._skipped} skipped (no overlap); "
            f"{self._failed} failed"
            + (
                f"; ASTER frozen support chain: {self._aster_targets} target polygon(s)"
                if self._aster_processed
                else "; ASTER: calibrated geological campaign reused"
                if ctx.config.phase02_geological_deliverables_root
                else "; ASTER: method-note fallback"
            )
            + f"; Sentinel SAFE: {self._sentinel_safe_note or 'not attempted'}"
            + f"; KOMPSAT inventory: {self._kompsat_inventory_note or 'not attempted'}"
            + f"; KOMPSAT processing: {self._kompsat_processing_note or 'not attempted'}"
            + f"; geology QGIS project: {project_layers} layer(s)"
            + f"; anomaly stack: {self._anomaly_note}"
        )
        return result

    # ---- unified anomaly layer ---------------------------------------- #

    def _do_anomaly_stack(self, ctx: RunContext, pdir: Path) -> None:
        """Reconcile the separate sensor evidence onto one set of footprints.

        Phase 02 hands over ~80 products, each stamped support-only and each answering a different
        question. Working out which lines agree on the same ground is mechanical, and doing it by
        hand in QGIS is how footprints get missed. The layer records what was measured and which
        lines are present; it deliberately computes no composite score, because weighting the lines
        against each other is Phase 04's job and Phase 04 is accountable for it.
        """

        from mining_pipeline.core import anomaly_stack

        source = self._find_output("ASTER_High_Alteration_Support_Polygons", suffix=".gpkg")
        support_class = None
        spine_line = "aster-alteration"
        if source is not None:
            try:
                anomalies = vector_io.read_layer(source, "aster_high_alteration_support")
            except Exception as exc:  # pragma: no cover - unreadable source is reported, not fatal
                self._anomaly_note = f"skipped ({type(exc).__name__})"
                return
            support_class = self._find_output("ASTER_Alteration_Support_Class", suffix=".tif")
        elif self._received_alteration_vectors:
            anomalies = self._received_alteration_candidates(ctx.config.target_epsg)
            if anomalies.empty:
                self._anomaly_note = "no received alteration polygon exceeds the minimum area"
                return
            source = self._received_alteration_vectors[0]
            spine_line = "received-alteration-mapping"
        else:
            source = self._find_output("lith", suffix=".tif")
            if source is None:
                self._anomaly_note = "skipped (no ASTER or Sentinel spectral candidate source)"
                return
            try:
                anomalies = anomaly_stack.spectral_contrast_candidates(
                    source,
                    target_epsg=ctx.config.target_epsg,
                    band_names=("B11/B12", "B08/B11", "B04/B03"),
                )
            except Exception as exc:  # noqa: BLE001 - finding is retained for the phase gate
                self._anomaly_note = f"skipped ({type(exc).__name__}: {str(exc)[:120]})"
                return
            if anomalies.empty:
                self._anomaly_note = "no coherent multi-index Sentinel spectral candidates"
                return
            spine_line = "sentinel-spectral-contrast"

        rasters = []
        if spine_line == "sentinel-spectral-contrast":
            rasters.extend(
                [
                    anomaly_stack.EvidenceRaster("sentinel_b11_b12_mean", source, band=1),
                    anomaly_stack.EvidenceRaster("sentinel_b08_b11_mean", source, band=2),
                    anomaly_stack.EvidenceRaster("sentinel_b04_b03_mean", source, band=3),
                ]
            )
        for column, marker, line in (
            ("sentinel_clay_index_mean", "Sentinel2_ClaySWIRIndex", "sentinel-spectral"),
            ("sentinel_ferric_index_mean", "Sentinel2_FerricIndex", "sentinel-spectral"),
            ("slope_deg_mean", "ALOS-PALSAR_DEM_12p5m_UTM47N_SlopeDeg", None),
        ):
            path = self._find_output(marker, suffix=".tif")
            if path is not None:
                rasters.append(anomaly_stack.EvidenceRaster(column=column, path=path, line=line))

        stacked = anomaly_stack.stack_remote_sensing_anomalies(
            anomalies,
            support_class_raster=support_class,
            evidence_rasters=tuple(rasters),
            vectors=anomaly_stack.EvidenceLines(
                lineaments=self._anomaly_vector("Lineament", "lineament"),
                exposure=self._anomaly_vector("Lineament_Outcrop", "outcrop"),
            ),
            target_epsg=ctx.config.target_epsg,
            spine_line=spine_line,
        )
        destination = (
            pdir
            / "06_RemoteSensing_QAQC"
            / ctx.data_name(
                "Phase2_RemoteSensing_Anomalies",
                crs_or_param=f"EPSG{ctx.config.target_epsg}",
                ext="gpkg",
            )
        )
        vector_io.write_layer(stacked, destination, layer=anomaly_stack.ANOMALY_LAYER)
        self._vector_outputs.append(destination)
        multi = int((stacked["evidence_line_count"] > 1).sum()) if len(stacked) else 0
        self._anomaly_note = (
            f"{len(stacked)} {spine_line} candidate footprint(s), "
            f"{multi} with 2+ evidence lines; machine draft, support only"
        )

    def _received_alteration_candidates(self, target_epsg: int):
        """Merge contiguous received alteration polygons into reviewable footprints."""

        import geopandas as gpd
        import pandas as pd

        frames = [
            vector_io.read_layer(path, "received_alteration")
            for path in self._received_alteration_vectors
        ]
        combined = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            pd.concat(frames, ignore_index=True),
            geometry="geometry",
            crs=frames[0].crs,
        )
        if combined.crs is None or combined.crs.to_epsg() != target_epsg:
            combined = combined.to_crs(epsg=target_epsg)
        dissolved = combined[["alteration_type", "geometry"]].dissolve(
            by="alteration_type", as_index=False
        )
        dissolved = dissolved.explode(index_parts=False).reset_index(drop=True)
        dissolved["candidate_basis"] = "received digitised alteration polygon"
        dissolved["source_file"] = dissolved["alteration_type"].map(
            {
                str(frame["alteration_type"].iloc[0]): str(frame["source_file"].iloc[0])
                for frame in frames
                if len(frame)
            }
        )
        return dissolved

    def _find_output(self, marker: str, *, suffix: str) -> Path | None:
        """The single emitted product whose filename carries ``marker``."""

        candidates = [
            path
            for path in dict.fromkeys(
                self._outputs + self._aster_extras + self._sentinel_extras + self._vector_outputs
            )
            if path.suffix == suffix and marker in path.name
        ]
        return sorted(candidates)[0] if candidates else None

    def _anomaly_vector(self, marker: str, layer_marker: str):
        """Read the first layer matching ``layer_marker`` out of the product named ``marker``."""

        path = self._find_output(marker, suffix=".gpkg")
        if path is None:
            return None
        for layer_name in vector_io.list_gpkg_layers(path):
            if layer_marker in layer_name:
                frame = vector_io.read_layer(path, layer_name)
                return frame if len(frame) else None
        return None

    def _write_geology_project(self, ctx: RunContext, pdir: Path, result: PhaseResult) -> int:
        """One QGIS project carrying every Phase 02 product, grouped and styled.

        Phase 02 answers where to look: where alteration support sits, which structures show,
        where outcrop is exposed and where terrain allows access. That is a reading task, and it
        needs the layers in one project in a sensible order - not eighty files in six folders.
        """

        import os

        import rasterio

        from mining_pipeline.core import qgis_project

        qgz_path = (
            pdir
            / "06_RemoteSensing_QAQC"
            / (f"{ctx.config.register_prefix}_Phase2_RemoteSensing_Geology.qgz")
        )

        def rel(path: Path) -> str:
            return Path(os.path.relpath(path, qgz_path.parent)).as_posix()

        layers: list[qgis_project.QgzLayer] = []
        boundary = remote_sensing_project.boundary_source(
            ctx.phase_dir("01") / "05_KMZ_KML_to_GPKG"
        )
        if boundary is not None:
            layers.append(
                qgis_project.QgzLayer(
                    name="License Boundary",
                    source=f"{rel(boundary)}|layername=license_boundary",
                    geometry="MultiPolygon",
                    symbol=qgis_project.polygon_outline("227,26,28,255", 0.8),
                    group="00_PROJECT_CONTROL",
                )
            )

        rasters = [
            p
            for p in dict.fromkeys(self._outputs + self._aster_extras + self._sentinel_extras)
            if p.suffix == ".tif"
        ]
        terrain_name: str | None = None
        for path in sorted(rasters, key=lambda p: p.name):
            try:
                with rasterio.open(path) as reader:
                    band_count = reader.count
            except Exception:
                continue
            group = remote_sensing_project.group(path.name)
            # The clipped DEM is the terrain surface, and it is a Phase 02 output - so unlike
            # Phase 01 this project can carry a 3D scene without referencing anything it does
            # not own.
            is_terrain = "DEM" in path.name and "Clip" in path.name and "ALOS" in path.name
            name = path.stem.replace(f"{ctx.config.data_prefix}_", "")
            if is_terrain and terrain_name is None:
                terrain_name = name
            layers.append(
                qgis_project.QgzLayer(
                    name=name,
                    source=rel(path),
                    geometry="Raster",
                    provider="gdal",
                    # Only the basemap starts visible: eighty rasters drawn at once is unreadable,
                    # and a geologist switches one interpretation layer on at a time.
                    visible=group == "01_BASEMAP_REFERENCE" and "HighResolution" in path.name,
                    group=group,
                    raster_style=remote_sensing_project.raster_style(path, band_count),
                )
            )

        for path in dict.fromkeys(self._aster_extras + self._vector_outputs):
            if path.suffix != ".gpkg":
                continue
            for layer_name in vector_io.list_gpkg_layers(path):
                geometry = remote_sensing_project.vector_geometry(path, layer_name)
                if geometry is None:
                    continue
                layers.append(
                    qgis_project.QgzLayer(
                        name=layer_name,
                        source=f"{rel(path)}|layername={layer_name}",
                        geometry=geometry,
                        symbol=remote_sensing_project.vector_symbol(geometry, layer_name),
                        group=remote_sensing_project.group(path.name),
                    )
                )

        qgis_project.write_layered_qgz(
            qgz_path,
            epsg=ctx.config.target_epsg,
            title=f"{ctx.config.project.name} Phase 2 Remote Sensing Geology",
            layers=layers,
            initial_extent=remote_sensing_project.boundary_extent(boundary),
            terrain_layer_name=terrain_name,
        )
        result.add_output(qgz_path)
        return len(layers)

    # ------------------------------------------------------------------ #

    def _phase01_gpkg_dir(self, ctx: RunContext) -> Path:
        return ctx.phase_dir("01") / "05_KMZ_KML_to_GPKG"

    def _load_buffer_aoi(self, ctx: RunContext, distance_m: int):
        cfg = ctx.config
        name = naming.data_name(
            cfg.data_prefix,
            "Project",
            crs_or_param=f"{naming.buffer_param(cfg.boundary.buffers_m)}_"
            f"{naming.epsg_tag(cfg.target_epsg)}",
            version=None,
            ext="gpkg",
        )
        path = self._phase01_gpkg_dir(ctx) / name
        if not path.exists():
            return None
        gdf = vector_io.read_layer(path, "project_buffers")
        sub = gdf[gdf["distance_m"] == distance_m]
        return sub if len(sub) else None

    # ------------------------------------------------------------------ #
    # per-raster processing
    # ------------------------------------------------------------------ #

    def _do_sentinel_safe(self, ctx: RunContext, pdir: Path, aoi) -> None:
        """Process one exact supplementary L2A SAFE archive when Phase 00 contains it."""

        profile = load_phase02_processing_contract().supplementary_sentinel_safe
        try:
            source = sentinel.resolve_safe_archive(
                ctx.phase_dir("00"),
                profile.archive_relative_path,
                expected_sha256=profile.source_sha256,
                expected_size_bytes=profile.source_size_bytes,
            )
        except sentinel.SentinelProcessingError as exc:
            self._sentinel_safe_note = f"unavailable: {exc}; received-derivative branch retained"
            return
        if aoi is None:
            self._failed += 1
            self._sentinel_safe_note = "failed: Phase 01 1 km Sentinel AOI is missing"
            return

        cfg = ctx.config
        epsg_tag = naming.epsg_tag(cfg.target_epsg)
        composite_dir = pdir / "01_Sentinel2_SNAP13" / "05_Composites"
        index_dir = pdir / "01_Sentinel2_SNAP13" / "04_Indices"
        mask_dir = pdir / "01_Sentinel2_SNAP13" / "03_Masks"
        products = {
            "NaturalRGB": composite_dir,
            "Geology_RGB_B12_B08_B03": composite_dir,
            "FalseColor_B08_B04_B03": composite_dir,
            "LithologyIndex_B11B12_B08B11_B04B03": index_dir,
            "NDVI": index_dir,
            "NDWI": index_dir,
            "VegetationMask": mask_dir,
            "WaterMask": mask_dir,
            "CloudShadowMask": mask_dir,
            "UsablePixelMask": mask_dir,
            "IronOxideIndex_B04B02": index_dir,
            "FerricIndex_B11B08": index_dir,
            "ClaySWIRIndex_B11B12": index_dir,
            "FerrousIndex_B12B08": index_dir,
            "BrightnessIndex": index_dir,
        }
        output_paths = {
            product: directory
            / naming.data_name(
                cfg.data_prefix,
                f"Sentinel2_{product}",
                crs_or_param=epsg_tag,
                version=1,
                ext="tif",
            )
            for product, directory in products.items()
        }
        record_path = (
            pdir
            / "01_Sentinel2_SNAP13"
            / "02_QAQC"
            / f"{cfg.register_prefix}_Sentinel2_SAFE_Processing_Record.json"
        )
        try:
            processed = sentinel.process_safe_archive(
                source,
                aoi,
                output_paths,
                record_path,
                source_run_id=ctx.source_run_id_for("00"),
                processing_run_id=ctx.run_id,
                target_epsg=cfg.target_epsg,
                target_resolution_m=profile.target_resolution_m,
                clip_buffer_m=profile.clip_buffer_m,
            )
        except Exception as exc:  # noqa: BLE001 - preserve other Phase 02 outputs and fail QA/QC
            self._failed += 1
            self._sentinel_safe_note = f"failed: {type(exc).__name__}: {str(exc)[:160]}"
            ctx.logger.warning("Sentinel SAFE processing failed: %s", exc)
            return
        self._sentinel_safe_processed = True
        self._outputs.extend(processed.outputs)
        self._sentinel_extras.append(processed.record_path)
        self._sentinel_safe_note = (
            f"{len(processed.outputs)} product(s), "
            f"{processed.record.valid_pixel_count} valid 10 m pixel(s)"
        )
        self._rows.append(
            {
                "no": "supplementary-safe",
                "filename": source.name,
                "source_group": "07_Basemap_Sentinel2_ASTER/Sentinel2_L2A_SAFE",
                "native_epsg": "SAFE granule metadata",
                "output_crs": f"EPSG:{cfg.target_epsg}",
                "processing_action": "L2A SAFE align/clip/reflectance/composites/indices/masks",
                "clip_buffer": f"{_SENTINEL_CLIP_M // 1000}km",
                "compression": "DEFLATE COG",
                "output": processed.record_path.name,
                "derivative": f"{len(processed.outputs)} deterministic raster products",
                "validation_status": SUPPORT_VALIDATION,
                "limitation": SUPPORT_LIMITATION,
                "decision": "Pass",
                "note": "BOA quantification and per-band additive offsets applied from MTD_MSIL2A.xml.",
            }
        )

    def _do_kompsat_inventory(self, ctx: RunContext, pdir: Path) -> None:
        """Record the exact bundle/sidecar bytes without opening excluded imagery."""

        legacy_numbering = ctx.config.input_register.phase_binding == "pinned"
        if not legacy_numbering and not any(
            _processing_role(record, legacy_numbering=False) == "kompsat-band"
            for record in self.records(ctx)
        ):
            self._kompsat_inventory_note = "not registered for this area"
            return

        phase00 = ctx.phase_dir("00")
        input_roles = (("PAN", 24), ("GREEN", 28), ("BLUE", 32), ("NIR", 36), ("RED", 40))
        record_path = (
            pdir
            / "03_KOMPSAT2_ILWIS368_QGIS"
            / "02_Metadata_RPC_EPH_Check"
            / f"{ctx.config.register_prefix}_KOMPSAT2_Bundle_Inventory_Record.json"
        )
        try:
            images = {
                role: phase00
                / ctx.record_by_no(input_no).evidence_group
                / ctx.record_by_no(input_no).filename
                for role, input_no in input_roles
            }
            record = kompsat.inventory_bundle(
                phase00,
                images,
                record_path,
                source_run_id=ctx.source_run_id_for("00"),
                processing_run_id=ctx.run_id,
            )
        except Exception as exc:  # noqa: BLE001 - preserve unrelated Phase 02 products
            self._kompsat_inventory_note = f"failed: {type(exc).__name__}: {str(exc)[:160]}"
            ctx.logger.warning("KOMPSAT inventory failed: %s", exc)
            return
        self._kompsat_inventory_path = record_path
        file_count = sum(1 + len(asset.sidecars) for asset in record.assets)
        self._kompsat_inventory_note = (
            f"{len(record.assets)} image parent(s) and {file_count - len(record.assets)} "
            "required sidecar(s) hash-bound before processing"
        )

    def _do_kompsat_processing(self, ctx: RunContext, pdir: Path, aoi) -> None:
        """Create the guide-named local KOMPSAT support products from exact source bytes."""

        if self._kompsat_inventory_path is None:
            self._kompsat_processing_note = "unavailable: exact bundle inventory did not pass"
            return
        if aoi is None:
            self._kompsat_processing_note = "unavailable: Phase 01 1 km AOI is missing"
            return

        profile = load_phase02_processing_contract().kompsat_profile
        phase00 = ctx.phase_dir("00")
        input_roles = (("PAN", 24), ("GREEN", 28), ("BLUE", 32), ("NIR", 36), ("RED", 40))
        images = {
            role: phase00
            / ctx.record_by_no(input_no).evidence_group
            / ctx.record_by_no(input_no).filename
            for role, input_no in input_roles
        }
        dem_record = ctx.record_by_no(profile.rpc_dem_input_number)
        dem_path = phase00 / dem_record.evidence_group / dem_record.filename
        base = pdir / "03_KOMPSAT2_ILWIS368_QGIS"
        prefix = ctx.config.data_prefix
        epsg_tag = naming.epsg_tag(profile.target_epsg)
        output_paths = {
            "pan_ortho": base
            / "04_Orthorectification"
            / naming.data_name(
                prefix, "KOMPSAT2_PAN_Orthorectified", crs_or_param=epsg_tag, version=1, ext="tif"
            ),
            "ms_ortho_bundle": base
            / "04_Orthorectification"
            / naming.data_name(
                prefix,
                "KOMPSAT2_MS_Orthorectified_Bundle",
                crs_or_param=epsg_tag,
                version=1,
                ext="tif",
            ),
            "ms_stack": base
            / "03_Band_Stack"
            / naming.data_name(
                prefix, "KOMPSAT2_MS_BandStack_BGRNIR", crs_or_param=epsg_tag, version=1, ext="tif"
            ),
            "true_color": base
            / "03_Band_Stack"
            / naming.data_name(
                prefix, "KOMPSAT2_TrueColor_RGB", crs_or_param=epsg_tag, version=1, ext="tif"
            ),
            "false_color": base
            / "03_Band_Stack"
            / naming.data_name(
                prefix,
                "KOMPSAT2_FalseColor_NIR_Red_Green",
                crs_or_param=epsg_tag,
                version=1,
                ext="tif",
            ),
            "ndvi": base
            / "06_NDVI_Lineament_Outcrop"
            / naming.data_name(
                prefix, "KOMPSAT2_NDVI", crs_or_param=epsg_tag, version=1, ext="tif"
            ),
            "pansharpened": base
            / "05_Pansharpen"
            / naming.data_name(
                prefix,
                "KOMPSAT2_Pansharpened_Orthobasemap",
                crs_or_param=epsg_tag,
                version=1,
                ext="tif",
            ),
        }
        interpretation_path = (
            base
            / "06_NDVI_Lineament_Outcrop"
            / naming.data_name(
                prefix,
                "KOMPSAT2_Lineament_Outcrop_Interpretation",
                crs_or_param=epsg_tag,
                version=1,
                ext="gpkg",
            )
        )
        record_path = (
            base / "07_QAQC" / f"{ctx.config.register_prefix}_KOMPSAT2_Processing_Record.json"
        )
        try:
            processed = kompsat.process_bundle(
                phase00,
                images,
                dem_path,
                aoi,
                pdir,
                output_paths,
                interpretation_path,
                record_path,
                source_run_id=ctx.source_run_id_for("00"),
                processing_run_id=ctx.run_id,
                target_epsg=profile.target_epsg,
                clip_buffer_m=profile.clip_buffer_m,
                pan_resolution_m=profile.pan_resolution_m,
                multispectral_resolution_m=profile.multispectral_resolution_m,
                licence_record_present=False,
            )
        except Exception as exc:  # noqa: BLE001 - keep unrelated Phase 02 products available
            self._kompsat_processing_note = f"unavailable: {type(exc).__name__}: {str(exc)[:180]}"
            ctx.logger.warning("KOMPSAT processing unavailable: %s", exc)
            return

        self._outputs.extend(processed.raster_outputs)
        self._vector_outputs.append(processed.interpretation_path)
        self._kompsat_processing_path = processed.record_path
        self._kompsat_processing_note = (
            f"{len(processed.raster_outputs)} COG(s), "
            f"{processed.record.lineament_feature_count} machine lineament candidate(s), "
            f"NDVI {processed.record.ndvi_min:.3f}..{processed.record.ndvi_max:.3f}"
        )
        for row in self._rows:
            if row.get("no") in _KOMPSAT_BANDS:
                row.update(
                    output=processed.record_path.name,
                    derivative="RPC+DEM ortho / stack / composite / NDVI / Brovey support products",
                    decision="Pass",
                    note="Exact source, embedded RPC and registered ALOS DEM validated locally.",
                )

    def _do_passthrough(
        self,
        ctx: RunContext,
        rec,
        *,
        aoi,
        dest_dir: Path,
        epsg: int,
        clip_label: str,
        compress: str,
        categorical: bool,
        nodata_fallback: float | None = None,
        band_subset: tuple[int, ...] | None = None,
        require_aoi: bool = True,
    ) -> dict[str, object]:
        cfg = ctx.config
        action = "reproject+clip+COG" if require_aoi else "reproject+COG"
        row = self._base_row(ctx, rec, action=action, clip_label=clip_label, compress=compress)
        wc = ctx.phase_dir("00") / rec.evidence_group / rec.filename
        if not wc.exists():
            self._failed += 1
            row.update(decision="Fail", note="working copy missing (run Phase 00 first)")
            return row
        if aoi is None and require_aoi:
            self._failed += 1
            row.update(decision="Fail", note="Phase 01 clip AOI not found (run Phase 01 first)")
            return row

        audit = crs_mod.audit_raster(wc, target_epsg=epsg)
        row["native_epsg"] = audit.epsg if audit.epsg is not None else ""
        predictor = raster_writers.predictor_for(audit.dtype) if audit.readable else None
        token = f"Clip{clip_label}" if require_aoi else "Reprojected"
        desc = f"{_output_desc(rec.filename, cfg.data_prefix)}_{token}"
        out_name = naming.data_name(
            cfg.data_prefix, desc, crs_or_param=naming.epsg_tag(epsg), version=1, ext="tif"
        )
        out_path = dest_dir / out_name
        try:
            result_path, clip_applied = crs_mod.reproject_clip_cog(
                wc,
                out_path,
                aoi,
                dst_epsg=epsg,
                cog_compress=compress,
                cog_predictor=predictor,
                cog_overview_resampling="NEAREST" if categorical else "AVERAGE",
                resampling="nearest" if categorical else "bilinear",
                nodata_fallback=nodata_fallback,
            )
        except Exception as exc:  # noqa: BLE001 - record and continue the batch
            self._failed += 1
            row.update(decision="Fail", note=f"{type(exc).__name__}: {exc}")
            return row

        if result_path is None:
            self._skipped += 1
            row.update(decision="Skip", note=f"no overlap with {clip_label} AOI")
            return row
        note = ""
        if band_subset is not None and audit.band_count and audit.band_count > len(band_subset):
            raster_writers.subset_cog_bands(result_path, list(band_subset))
            note = (
                f"kept bands {list(band_subset)}; dropped "
                f"{audit.band_count - len(band_subset)} extra received band(s)"
            )
        self._reprojected += 1
        self._outputs.append(result_path)
        row.update(output=result_path.name, clip_buffer=clip_label if clip_applied else "(none)")
        row.update(decision="Pass", note=note)
        return row

    def _do_received_alteration_polygon(
        self,
        ctx: RunContext,
        rec,
        aoi,
        pdir: Path,
    ) -> dict[str, object]:
        """Normalize a supplied alteration interpretation and retain its source identity."""

        import geopandas as gpd
        from shapely import make_valid

        row = self._base_row(
            ctx,
            rec,
            action="validate+reproject+clip",
            clip_label=f"{_DEM_CLIP_M // 1000}km",
            compress="GPKG",
        )
        source = ctx.phase00_input_path(rec)
        if not source.is_file():
            self._failed += 1
            row.update(decision="Fail", note="working copy missing (run Phase 00 first)")
            return row
        if aoi is None:
            self._failed += 1
            row.update(decision="Fail", note="Phase 01 clip AOI not found (run Phase 01 first)")
            return row

        try:
            frame = gpd.read_file(source)
            if frame.crs is None:
                raise ValueError("received alteration polygons do not declare a CRS")
            row["native_epsg"] = frame.crs.to_epsg() or frame.crs.to_string()
            frame = frame.to_crs(epsg=ctx.config.target_epsg)
            frame.geometry = frame.geometry.map(make_valid)
            frame = frame[frame.geometry.geom_type.isin(("Polygon", "MultiPolygon"))]
            frame = frame.clip(aoi.union_all())
            frame = frame[frame.geometry.notna() & ~frame.geometry.is_empty].copy()
            if frame.empty:
                self._skipped += 1
                row.update(decision="Skip", note="no overlap with 5km AOI")
                return row

            source_token = Path(rec.filename).stem.casefold()
            alteration_type = "kaolinite-alunite" if "kao_alu" in source_token else "muscovite"
            frame["source_file"] = rec.filename
            frame["alteration_type"] = alteration_type
            frame["candidate_basis"] = "received digitised alteration polygon"
            frame["validation_status"] = SUPPORT_VALIDATION
            frame["limitation"] = SUPPORT_LIMITATION
            output = (
                pdir
                / "02_ASTER_Workflow_v5"
                / "04_Index_Calculation"
                / naming.data_name(
                    ctx.config.data_prefix,
                    f"Received_Alteration_{alteration_type}",
                    crs_or_param=naming.epsg_tag(ctx.config.target_epsg),
                    version=1,
                    ext="gpkg",
                )
            )
            vector_io.write_layer(frame, output, layer="received_alteration")
        except Exception as exc:  # noqa: BLE001 - retain the finding alongside other inputs
            self._failed += 1
            row.update(decision="Fail", note=f"{type(exc).__name__}: {exc}")
            return row

        self._received_alteration_vectors.append(output)
        self._vector_outputs.append(output)
        row.update(
            output=output.name,
            output_crs=f"EPSG:{ctx.config.target_epsg}",
            decision="Pass",
            note=f"{len(frame)} supplied {alteration_type} polygon(s)",
        )
        return row

    def _do_dem_elev(
        self, ctx: RunContext, rec, aoi, reproj_dir: Path, deriv_dir: Path, epsg: int
    ) -> dict[str, object]:
        row = self._do_passthrough(
            ctx,
            rec,
            aoi=aoi,
            dest_dir=reproj_dir,
            epsg=epsg,
            clip_label=f"{_DEM_CLIP_M // 1000}km",
            compress="DEFLATE",
            categorical=False,
            nodata_fallback=-9999.0,
        )
        if row.get("decision") != "Pass":
            return row
        cfg = ctx.config
        dem_path = reproj_dir / str(row["output"])
        # Remember it rather than re-deriving it later from a filename. The vector hydrology used
        # to find this raster by globbing "*ALOS-PALSAR_DEM*Clip*", which is one area's naming:
        # a second licence writing "Alos_Palsar_DEM" matched nothing, so its contours, drainage
        # and watersheds were silently skipped while the phase still gated go.
        if self._primary_dem_path is None:
            self._primary_dem_path = dem_path
        dem_desc = _output_desc(rec.filename, cfg.data_prefix)

        def name(suffix: str) -> Path:
            return deriv_dir / naming.data_name(
                cfg.data_prefix,
                f"{dem_desc}_{suffix}",
                crs_or_param=naming.epsg_tag(epsg),
                version=1,
                ext="tif",
            )

        outputs = {
            "hillshade": name("Hillshade_Az315"),
            "hillshade_az045": name("Hillshade_Az045"),
            "hillshade_az090": name("Hillshade_Az090"),
            "hillshade_az135": name("Hillshade_Az135"),
            "slope": name("SlopeDeg"),
            "aspect": name("Aspect"),
            "tri": name("TerrainRuggedness"),
            "profile_curvature": name("ProfileCurvature"),
            "plan_curvature": name("PlanCurvature"),
            "flow": name("FlowAccumulation"),
        }
        written, skipped = dem.derive_terrain(dem_path, outputs)
        self._derivatives += len(written)
        self._outputs.extend(written)
        self._flow_skips.extend(skipped)
        written_set = set(written)
        for key, path in outputs.items():
            if path in written_set:
                self._terrain_rows.append(
                    {
                        "dem_source_no": rec.no,
                        "dem_source_file": rec.filename,
                        "derivative": key,
                        "output_filename": path.name,
                        "output_crs": f"EPSG:{epsg}",
                        "validation_status": SUPPORT_VALIDATION,
                        "limitation": SUPPORT_LIMITATION,
                    }
                )
        note = f"{len(written)} terrain layer(s)" + (f"; {'; '.join(skipped)}" if skipped else "")
        row["derivative"] = note
        return row

    def _declare_alteration_evidence(self, pdir: Path, result: PhaseResult) -> None:
        """Publish the ASTER alteration polygons as Phase 03/04 support evidence.

        These polygons are the only remote-sensing input the Phase 04 criterion can score, and
        for as long as registration was a manual step they were catalogued against whichever run
        a person last happened to register - so the criterion scored zero while the pipeline
        produced the layer on every run. Declaring it here means the current run's own output is
        what a later phase reads.
        """

        source = self._find_output("ASTER_High_Alteration_Support_Polygons", suffix=".gpkg")
        layer_name = "aster_high_alteration_support"
        source_description = "ASTER high-alteration support polygons"
        if source is None:
            source = self._find_output("Phase2_RemoteSensing_Anomalies", suffix=".gpkg")
            layer_name = "remote_sensing_anomaly_polygon"
            source_description = "integrated received remote-sensing anomaly polygons"
        if source is None or not source.is_file():
            return
        result.evidence_products.append(
            PhaseEvidenceProduct(
                relative_path=source.relative_to(pdir).as_posix(),
                layer_name=layer_name,
                evidence_role=EvidenceRole.ALTERATION_SUPPORT,
                # Phase 04 admits remote sensing only as a legacy comparator; the record must say
                # so explicitly or EvidenceRecord refuses it.
                eligible_phases=("03", "04"),
                eligible_modes=(
                    EvidenceExecutionMode.LEGACY_COMPARATOR,
                    EvidenceExecutionMode.SUPPORT_EVIDENCE,
                ),
                limitations=(
                    "Alteration mineralogy is inferred from received remote-sensing products "
                    "and has not been confirmed in the field.",
                ),
                registration_reason=(
                    f"Phase 02 registers its own {source_description} so downstream phases use "
                    "this run's resolved evidence."
                ),
            )
        )

    def _write_handover(
        self,
        ctx: RunContext,
        pdir: Path,
        terrain_rows: list[dict[str, object]],
        result: PhaseResult,
    ) -> None:
        """Emit the master-doc-named Phase 02 outputs: the Terrain Derivatives index and the
        RemoteSensing QA/QC report (.docx), alongside the per-raster QA/QC log."""
        cfg = ctx.config
        index_path = (
            pdir
            / "04_ALOS_ASTERGDEM_GlobalMapper_QGIS"
            / "04_Terrain_Derivatives"
            / naming.data_name(cfg.data_prefix, "Terrain_Derivatives_Index", version=1, ext="xlsx")
        )
        registers.write_table_xlsx(
            terrain_rows, _TERRAIN_INDEX_COLUMNS, index_path, sheet_title="Terrain Derivatives"
        )
        report_path = (
            pdir
            / "06_RemoteSensing_QAQC"
            / naming.register_name(
                cfg.register_prefix, "RemoteSensing_QAQC_Report", ext="docx", version=1
            )
        )
        self.qaqc(ctx).write_docx(report_path)
        result.add_output(index_path)
        result.add_output(report_path)

    def _base_row(
        self,
        ctx: RunContext,
        rec,
        *,
        action: str,
        clip_label: str,
        compress: str,
    ) -> dict[str, object]:
        return {
            "no": rec.no,
            "filename": rec.filename,
            "source_group": rec.evidence_group,
            "native_epsg": "",
            "output_crs": f"EPSG:{ctx.config.target_epsg}",
            "processing_action": action,
            "clip_buffer": clip_label,
            "compression": compress,
            "output": "",
            "derivative": "",
            "validation_status": SUPPORT_VALIDATION,
            "limitation": SUPPORT_LIMITATION,
            "decision": "Pending",
            "note": "",
        }

    # ------------------------------------------------------------------ #
    # ASTER frozen support chain (#73): extract → project → indices → score → targets
    # ------------------------------------------------------------------ #

    def _do_aster(self, ctx: RunContext, rec, pdir: Path, stats_aoi) -> dict[str, object]:
        """Run the frozen ASTER support chain, degrading to the method note on any obstacle.

        ``stats_aoi`` (the 5 km buffer GeoDataFrame, or None) is the frozen METH-DISC-021
        anomaly-statistics basis: thresholds from AOI pixels, applied full-scene. Degradation
        (missing working copy, no HDF4-capable gdalwarp, extraction/processing failure) is
        recorded as a Method-note row rather than a batch failure; ASTER remains an explicit
        provisional data gap under METH-READY-003.
        """
        row = self._base_row(
            ctx,
            rec,
            action=(
                f"HDF4 extract → EPSG:{ctx.config.target_epsg} → frozen alteration support score"
            ),
            clip_label="Full scene",
            compress="DEFLATE",
        )
        wc = ctx.phase_dir("00") / rec.evidence_group / rec.filename
        if not wc.exists():
            row.update(
                output_crs=f"EPSG:{ctx.config.target_epsg} (target)",
                decision="Method-note",
                note="working copy missing (run Phase 00 first) — method-note fallback.",
            )
            return row
        gdalwarp = aster.find_hdf4_gdalwarp()
        if gdalwarp is None:
            readiness = self._write_aster_readiness(
                ctx,
                source=wc,
                phase_root=pdir,
                gdalwarp=None,
                finding="ASTER processing was unavailable because HDF4-capable GDAL was absent.",
            )
            row.update(
                output_crs=f"EPSG:{ctx.config.target_epsg} (target)",
                decision="Method-note",
                note="No HDF4-capable GDAL found (install QGIS or set MINING_PIPELINE_GDAL_BIN) — "
                f"method-note fallback; readiness={readiness.status.value}.",
            )
            return row
        try:
            res = self._run_aster_chain(ctx, wc, pdir / "02_ASTER_Workflow_v5", gdalwarp, stats_aoi)
        except Exception as exc:  # noqa: BLE001 - degrade to the note, keep the batch going
            ctx.logger.warning("ASTER chain failed; method-note fallback: %s", exc)
            readiness = self._write_aster_readiness(
                ctx,
                source=wc,
                phase_root=pdir,
                gdalwarp=gdalwarp,
                finding=f"ASTER processing failed: {type(exc).__name__}: {str(exc)[:200]}",
            )
            row.update(
                output_crs=f"EPSG:{ctx.config.target_epsg} (target)",
                decision="Method-note",
                note=f"ASTER processing failed ({type(exc).__name__}: {str(exc)[:160]}) — "
                f"method-note fallback; readiness={readiness.status.value}.",
            )
            return row
        readiness = self._write_aster_readiness(
            ctx,
            source=wc,
            phase_root=pdir,
            gdalwarp=gdalwarp,
            output_rasters=(*res.band_files, *res.index_files, *res.score_files),
        )
        self._aster_processed = True
        self._aster_targets = res.n_targets
        score_file = res.score_files[-1] if res.score_files else None
        row.update(
            native_epsg="(swath GCPs)",
            output_crs=f"EPSG:{ctx.config.target_epsg}",
            output=score_file.name if score_file else "",
            derivative=f"{len(res.index_files)} indices + {len(res.score_files) - 1} binaries "
            f"+ score + {res.n_targets} target polygon(s)",
            decision="Pass",
            note="Frozen support chain: 11 bands → 7 indices → mean+1.5σ binaries → weighted score "
            "(2·clay+ferric+chlorite+silica) → targets ≥3; "
            f"readiness={readiness.status.value}.",
        )
        return row

    def _write_aster_readiness(
        self,
        ctx: RunContext,
        *,
        source: Path,
        phase_root: Path,
        gdalwarp: Path | None,
        output_rasters: tuple[Path, ...] = (),
        finding: str | None = None,
    ) -> aster_readiness.AsterReadinessRecord:
        record = aster_readiness.validate_aster_readiness(
            source_run_id=ctx.source_run_id_for("00"),
            processing_run_id=ctx.run_id,
            source_phase_root=ctx.phase_dir("00"),
            source_path=source,
            phase_root=phase_root,
            target_epsg=ctx.config.target_epsg,
            gdalwarp=gdalwarp,
            output_rasters=output_rasters,
            processing_finding=finding,
        )
        path = (
            phase_root
            / "02_ASTER_Workflow_v5"
            / "06_QAQC"
            / f"{ctx.config.register_prefix}_ASTER_HDF_Readiness_Record.json"
        )
        aster_readiness.write_aster_readiness_record(record, path)
        self._aster_readiness_status = record.status
        self._aster_readiness_path = path
        self._aster_extras.append(path)
        return record

    def _run_aster_chain(
        self,
        ctx: RunContext,
        hdf_wc: Path,
        aster_dir: Path,
        gdalwarp: Path,
        stats_aoi,
    ) -> aster.AsterResult:
        cfg = ctx.config
        epsg = cfg.target_epsg
        params = aster.AsterParams(epsg=epsg)

        def out_name(desc: str, ext: str = "tif") -> str:
            return naming.data_name(
                cfg.data_prefix, desc, crs_or_param=naming.epsg_tag(epsg), version=1, ext=ext
            )

        bands = aster.extract_bands(hdf_wc, aster_dir / "03_Project_UTM47", gdalwarp, epsg=epsg)
        arrays, profile = aster.read_aligned(bands)
        indices = aster.compute_indices(arrays)
        res = aster.AsterResult(band_files=list(bands.values()))

        idx_dir = aster_dir / "04_Index_Calculation"
        for name, arr in indices.items():
            out = idx_dir / out_name(f"ASTER_{name}")
            aster.write_index_raster(arr, profile, out)
            res.index_files.append(out)

        # Threshold statistics basis: the licence-area subset (5 km buffer) per the geologist's
        # 2026-07-07 decision (02-3) — matching how the reference outputs were thresholded on
        # licence-clipped rasters. Thresholds apply full-scene (district context preserved).
        if stats_aoi is not None:
            stats_mask = aster.aoi_mask(stats_aoi, profile)
            stats_basis = "5 km buffer AOI (licence-area subset)"
        else:
            stats_mask = None
            stats_basis = "full scene (no Phase-01 buffer AOI found)"
        binaries, score, stats = aster.score_targets(
            indices, params=params, stats_mask=stats_mask, stats_basis=stats_basis
        )
        res.stats_rows = stats
        score_dir = aster_dir / "05_Score_Class_Binary"
        for short, binary in binaries.items():
            out = score_dir / out_name(f"ASTER_{short.capitalize()}_Anomaly_Binary")
            aster.write_index_raster(binary, profile, out)
            res.score_files.append(out)
        # Named for what it measures, not for what it might mean. This phase produces support
        # evidence: a weighted spectral score over ASTER indices. Calling the raster a porphyry
        # target score, and 3,562 polygons "porphyry targets", asserts a deposit model that no
        # remote-sensing product can establish - and a geologist opening the layer reads exactly
        # what the filename says it is.
        score_out = score_dir / out_name("ASTER_High_Alteration_Support_Score")
        aster.write_index_raster(score, profile, score_out)
        res.score_files.append(score_out)  # kept last: _do_aster reports it as THE output

        # Methodology deliverable: the Low/Moderate/High class map that turns a continuous
        # support score into something readable on a map.
        class_out = score_dir / out_name("ASTER_Alteration_Support_Class")
        aster.write_index_raster(aster.classify_support(score, params=params), profile, class_out)
        res.score_files.insert(0, class_out)

        gdf = aster.polygonize_targets(score, profile, params=params)
        res.n_targets = len(gdf)
        if len(gdf):
            poly_out = score_dir / out_name("ASTER_High_Alteration_Support_Polygons", ext="gpkg")
            vector_io.write_layer(gdf, poly_out, layer="aster_high_alteration_support")
            res.polygon_file = poly_out
            self._aster_extras.append(poly_out)

        reg = aster_dir / "06_QAQC" / f"{cfg.register_prefix}_ASTER_Anomaly_Threshold_Register.xlsx"
        registers.write_table_xlsx(
            stats,
            [
                "component",
                "index",
                "weight",
                "threshold_basis",
                "mean",
                "std",
                "threshold",
                "anomaly_pixels",
                "valid_pixels",
            ],
            reg,
            sheet_title="ASTER thresholds",
        )
        self._aster_extras.append(reg)
        self._outputs.extend(res.index_files + res.score_files)  # COGs (is_cog-checked in qaqc)
        return res

    # ------------------------------------------------------------------ #
    # DEM vector products: hydrology package + lineament first pass
    # ------------------------------------------------------------------ #

    def _primary_clipped_dem(self, dem_reproj_dir: Path) -> Path | None:
        """The clipped ALOS-PALSAR 12.5 m DEM COG (the primary DEM for vector products)."""
        if self._primary_dem_path is not None and self._primary_dem_path.is_file():
            return self._primary_dem_path
        # Fallback for a run that reused an earlier phase directory rather than producing one.
        hits = sorted(dem_reproj_dir.glob("*DEM*Clip*_v01.tif"))
        return hits[0] if hits else None

    def _do_hydrology(self, ctx: RunContext, dem_reproj_dir: Path, pdir: Path) -> None:
        """Contours + drainage network + watersheds from the clipped DEM (WhiteboxTools).

        Degrades to a note (method note stays authoritative) when whitebox is unavailable
        or fails — the vector package is a Doc A expected output but support evidence only.
        """
        import tempfile

        cfg = ctx.config
        dem_cog = self._primary_clipped_dem(dem_reproj_dir)
        if dem_cog is None:
            self._hydrology_note = "skipped: clipped ALOS DEM not found"
            return
        wbt = hydrology.find_whitebox()
        if wbt is None:
            self._hydrology_note = "skipped: whitebox not installed (pip install whitebox)"
            return
        out_dir = pdir / "04_ALOS_ASTERGDEM_GlobalMapper_QGIS" / "05_Drainage_Watershed"
        params = hydrology.HydrologyParams()
        try:
            with tempfile.TemporaryDirectory(prefix="wbt_") as tmp:
                contours, streams, basins = hydrology.build_hydrology(
                    dem_cog, Path(tmp), wbt=wbt, params=params
                )
        except Exception as exc:  # noqa: BLE001 - degrade to the note
            ctx.logger.warning("hydrology chain failed: %s", exc)
            self._hydrology_note = f"failed: {type(exc).__name__}: {str(exc)[:120]}"
            return
        epsg = cfg.target_epsg
        named = [
            (contours, f"DEM_Contours_{int(params.contour_interval_m)}m", "contours"),
            (streams, "DEM_Drainage_Network", "drainage_network"),
            (basins, "DEM_Watersheds", "watersheds"),
        ]
        for gdf, desc, layer in named:
            if not len(gdf):
                continue
            gdf["validation_status"] = SUPPORT_VALIDATION
            gdf["limitation"] = SUPPORT_LIMITATION
            out = out_dir / naming.data_name(
                cfg.data_prefix, desc, crs_or_param=naming.epsg_tag(epsg), version=1, ext="gpkg"
            )
            vector_io.write_layer(gdf.to_crs(epsg=epsg), out, layer=layer)
            self._vector_outputs.append(out)
        self._hydrology_note = (
            f"{len(contours)} contour line(s) @ {int(params.contour_interval_m)} m, "
            f"{len(streams)} stream segment(s) (threshold "
            f"{params.stream_threshold_cells} cells), {len(basins)} watershed(s)"
        )

    def _do_lineaments(self, ctx: RunContext, deriv_dir: Path) -> None:
        """First-pass lineament draft from the ALOS multi-azimuth hillshades (Canny+Hough).

        The output is a MACHINE DRAFT of an interpretive product — stamped for geologist
        review, never fed to scoring unreviewed. Degrades to a note without scikit-image.
        """
        cfg = ctx.config
        shades = sorted(deriv_dir.glob("*Hillshade_Az*_v01.tif"))
        if len(shades) < 2:
            self._lineaments_note = "skipped: <2 ALOS azimuth hillshades found"
            return
        try:
            gdf = lineaments.extract_lineaments(shades)
        except lineaments.LineamentError as exc:
            self._lineaments_note = f"skipped: {exc}"
            return
        except Exception as exc:  # noqa: BLE001 - degrade to the note
            ctx.logger.warning("lineament extraction failed: %s", exc)
            self._lineaments_note = f"failed: {type(exc).__name__}: {str(exc)[:120]}"
            return
        if not len(gdf):
            self._lineaments_note = "0 segments above the length threshold"
            return
        out = deriv_dir / naming.data_name(
            cfg.data_prefix,
            "DEM_Lineament_Draft",
            crs_or_param=naming.epsg_tag(cfg.target_epsg),
            version=1,
            ext="gpkg",
        )
        vector_io.write_layer(gdf.to_crs(epsg=cfg.target_epsg), out, layer="lineament_draft")
        self._vector_outputs.append(out)
        self._lineaments_note = (
            f"{len(gdf)} draft segment(s) from {len(shades)} azimuth hillshades "
            "(machine draft — geologist review required)"
        )

    def _note_row(self, ctx: RunContext, rec, action: str) -> dict[str, object]:
        row = self._base_row(
            ctx,
            rec,
            action=action,
            clip_label="(external)",
            compress="(n/a)",
        )
        row.update(output_crs=f"EPSG:{ctx.config.target_epsg} (target)", decision="Method-note")
        row["note"] = "External tool step — see method note in the sensor subfolder."
        return row

    # ------------------------------------------------------------------ #
    # method notes (formula-complete, for the external operator)
    # ------------------------------------------------------------------ #

    def _write_method_notes(self, ctx: RunContext, pdir: Path) -> tuple[Path, ...]:
        prefix = f"{ctx.config.project.project_code}_{ctx.config.project.name}"
        notes = {
            pdir
            / "01_Sentinel2_SNAP13"
            / "04_Indices"
            / f"{prefix}_Sentinel2_Method_Note.md": _SENTINEL_NOTE,
            pdir
            / "02_ASTER_Workflow_v5"
            / "04_Index_Calculation"
            / f"{prefix}_ASTER_Method_Note.md": _ASTER_NOTE,
            pdir
            / "03_KOMPSAT2_ILWIS368_QGIS"
            / "04_Orthorectification"
            / f"{prefix}_KOMPSAT2_Method_Note.md": _KOMPSAT_NOTE,
            pdir
            / "04_ALOS_ASTERGDEM_GlobalMapper_QGIS"
            / "05_Drainage_Watershed"
            / f"{prefix}_Drainage_Watershed_Contour_Method_Note.md": _HYDRO_NOTE,
            pdir
            / "05_Basemap_Google_HighRes"
            / "03_QAQC"
            / f"{prefix}_Basemap_Interpretation_Method_Note.md": _BASEMAP_NOTE,
        }
        for path, text in notes.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return tuple(sorted(notes))

    # ------------------------------------------------------------------ #

    def qaqc(self, ctx: RunContext) -> QAQCReport:
        report = new_report(self.id, self.name)
        if ctx.dry_run:
            report.add(
                "Remote-sensing scaffolding created",
                "Per-sensor folders, method notes and empty QA/QC log present (dry-run).",
                decision=Decision.PASS,
                note="Dry-run: no raster data processed.",
            )
            return report

        any_fail = any(r.get("decision") == "Fail" for r in self._rows)
        # Producing nothing is not the same as nothing going wrong. This item read the failure
        # count alone, so a phase that routed no raster at all passed it: the register's
        # processing_role column was never parsed, Sant reprojected zero rasters across several
        # runs, and every one of them gated go while the note printed three honest zeros. What
        # separates a real zero from a broken one is whether the register offered any raster.
        produced_nothing = self._raster_candidates > 0 and self._reprojected == 0
        if produced_nothing or any_fail:
            decision = Decision.FAIL
        elif self._raster_candidates == 0:
            decision = Decision.NA
        else:
            decision = Decision.PASS
        note = (
            f"{self._reprojected} reprojected/clipped; {self._skipped} skipped (no overlap); "
            f"{self._failed} failed."
        )
        if produced_nothing:
            note = (
                f"the register routes {self._raster_candidates} raster(s) to this phase and none "
                f"were processed. {note}"
            )
        elif self._raster_candidates == 0:
            note = "the register routes no raster to this phase."
        report.add(
            f"Rasters reprojected/clipped to EPSG:{ctx.config.target_epsg} (per-product buffer)",
            RECORDED_ACCEPTANCE,
            decision=decision,
            note=note,
        )
        cogs_ok = all(raster_writers.is_cog(p) for p in self._outputs)
        report.add(
            "Outputs are valid COGs (tiled + overviews where larger than blocksize)",
            RECORDED_ACCEPTANCE,
            decision=Decision.PASS if cogs_ok else Decision.FAIL,
            note=f"{len(self._outputs)} COG(s) verified."
            if cogs_ok
            else "Non-COG output detected.",
        )
        report.add(
            "Native CRS + compression recorded per output",
            RECORDED_ACCEPTANCE,
            decision=Decision.PASS,
            note="native_epsg, output_crs and compression captured per row in the QA/QC log.",
        )
        report.add(
            "DEM terrain derivatives generated",
            RECORDED_ACCEPTANCE,
            decision=Decision.PASS if self._derivatives else Decision.PENDING,
            note=f"{self._derivatives} derivative(s) "
            "(multi-azimuth hillshade/slope/aspect/TRI/curvature/flow)."
            + (f" Flow notes: {'; '.join(self._flow_skips)}." if self._flow_skips else ""),
        )
        report.add(
            "ASTER alteration indices + porphyry target score produced (frozen support chain)",
            RECORDED_ACCEPTANCE,
            decision=Decision.PASS if self._aster_processed else Decision.NA,
            note=(
                f"7 ratio indices, mean+1.5σ binaries (licence-subset stats basis), weighted "
                f"target score, {self._aster_targets} target polygon(s); thresholds logged."
                if self._aster_processed
                else "Method-note fallback (no HDF4-capable GDAL, or extraction failed) — "
                "acceptable: ASTER is support evidence."
            ),
        )
        # An area that registers no primary ASTER granule is not an area whose ASTER chain failed.
        # Sant arrives with alteration indices already computed elsewhere: there is no granule to
        # establish readiness over, and reporting that absence as a failure would block a phase
        # that has nothing left to do.
        aster_primary_registered = any(_is_aster_primary_source(rec) for rec in self.records(ctx))
        if not aster_primary_registered:
            report.add(
                "ASTER exact-source technical readiness recorded",
                RECORDED_ACCEPTANCE,
                decision=Decision.NA,
                note=(
                    "No primary ASTER granule is registered for this area; any ASTER index present "
                    "is a received derivative computed outside this pipeline, and its readiness is "
                    "the responsibility of whoever produced it."
                ),
            )
        else:
            report.add(
                "ASTER exact-source technical readiness recorded",
                RECORDED_ACCEPTANCE,
                decision=(
                    Decision.PASS if self._aster_readiness_path is not None else Decision.FAIL
                ),
                note=(
                    f"Machine-readable result: {self._aster_readiness_status.value}; "
                    "technical readiness remains distinct from geological acceptance."
                    if self._aster_readiness_status is not None
                    else "No exact-source ASTER readiness record was emitted."
                ),
            )
        hydro_ok = self._hydrology_note and not self._hydrology_note.startswith(
            ("skipped", "failed")
        )
        report.add(
            "Vector hydrology package (contours / drainage network / watersheds)",
            RECORDED_ACCEPTANCE,
            decision=Decision.PASS if hydro_ok else Decision.NA,
            note=self._hydrology_note or "not attempted",
        )
        lin_ok = self._lineaments_note and not self._lineaments_note.startswith(
            ("skipped", "failed")
        )
        report.add(
            "Lineament first-pass draft (multi-azimuth hillshade Canny+Hough)",
            "MACHINE DRAFT stamped for geologist review; never scored unreviewed.",
            decision=Decision.PASS if lin_ok else Decision.NA,
            note=self._lineaments_note or "not attempted",
        )
        report.add(
            "Remote-sensing outputs labelled SUPPORT evidence only (not ore proof)",
            "Every output row + method note carries validation_status/limitation (invariant #8).",
            decision=Decision.PASS,
            note=f"Stamped on all {len(self._rows)} log rows and the method notes.",
        )
        report.add(
            "Sentinel-2 L2A SAFE composites, indices and masks",
            RECORDED_ACCEPTANCE,
            decision=Decision.PASS if self._sentinel_safe_processed else Decision.NA,
            note=self._sentinel_safe_note
            or "No supplementary L2A SAFE archive was selected; registered received derivatives remain available.",
        )
        report.add(
            "KOMPSAT-2 exact bundle and sidecar inventory",
            "Exact parent and sidecar identities are sealed before raster access.",
            decision=Decision.PASS if self._kompsat_inventory_path is not None else Decision.NA,
            note=self._kompsat_inventory_note or "Inventory was not attempted.",
        )
        report.add(
            "KOMPSAT-2 RPC orthorectification and pansharpening",
            "Local support processing follows METH-DISC-074; external egress/publication remain disabled.",
            decision=Decision.PASS if self._kompsat_processing_path is not None else Decision.NA,
            note=self._kompsat_processing_note or "Processing was not attempted.",
        )
        return report


# --------------------------------------------------------------------------- #
# method-note bodies
# --------------------------------------------------------------------------- #

_SUPPORT_FOOTER = (
    "\n\n> **validation_status:** Support evidence only.  \n"
    "> **limitation:** Not ore proof; requires field/lab validation.\n"
)

_SENTINEL_NOTE = (
    "# Phase 02 — Sentinel-2 indices/masks/composites\n\n"
    "Registered inputs #74/#77/#78 remain integrity-bound received composites/ratios and are\n"
    "reprojected and clipped to the adopted 1 km context. When Phase 00 also contains exactly one\n"
    "supplementary L2A `.SAFE.zip`, the pipeline binds its SHA-256, reads the BOA scale/offsets,\n"
    "aligns B02–B12 and SCL to a 10 m EPSG:32647 grid, clips to the same 1 km AOI, and writes the\n"
    "products below as COGs. A missing SAFE source leaves the received-derivative branch intact.\n\n"
    "Formulas (EPSG:32647, 10 m, bilinear):\n"
    "- NDVI = (B08 − B04) / (B08 + B04); vegetation mask NDVI > 0.3\n"
    "- NDWI = (B03 − B08) / (B03 + B08); water mask NDWI > 0.2\n"
    "- shadow/dark mask: B04 < 0.05 (reflectance) or < 500 (DN scale)\n"
    "- usable-pixel mask = (VegetationMask==0) AND (WaterShadowMask==0)\n"
    "- Natural RGB = B04/B03/B02; Geology RGB = B12/B08/B03; FalseColor = B08/B04/B03\n"
    "- lithology index stack = ratios B11/B12, B08/B11, B04/B03\n"
    "- alteration indices (master step 17): iron-oxide B04/B02, ferric B11/B08, clay/SWIR B11/B12,\n"
    "  ferrous B12/B08, brightness (B02+B03+B04)/3\n" + _SUPPORT_FOOTER
)

_ASTER_NOTE = (
    "# Phase 02 — ASTER L1B alteration processing (frozen support-evidence chain)\n\n"
    "The exact master requires the ASTER HDF/band/project/index/score/class/mask sequence. The\n"
    "standalone `ASTER_QGIS_402_SOP_non_geologist_MN` is unlocated and obsolete as authority\n"
    "under METH-DISC-063. For reproducibility, the repository retains its historical numeric\n"
    "algorithm from METH-DISC-020/021 without claiming independent reference-output validation:\n"
    "11 swath\n"
    "bands (VNIR/SWIR/TIR) GCP-warped to EPSG:32647 via an HDF4-capable `gdalwarp`\n"
    "(QGIS-bundled; `MINING_PIPELINE_GDAL_BIN` overrides discovery), aligned to the 30 m SWIR grid\n"
    "(bilinear), then:\n\n"
    "- **Frozen indices:** Ferric_Iron=B02/B01 · Clay_AlOH=B05/B06 (≡ Sericite/\n"
    "  Illite) · Advanced_Argillic=B04/B06 · Chlorite_Epidote_MgOH=B07/B08 (≡ Carbonate/\n"
    "  Mg-OH) · Silica=B13/B12 · Quartz_Rich=B14/B12 · NDVI=(B3N−B02)/(B3N+B02)\n"
    "- **Anomaly binaries:** index > mean + 1.5·σ with the statistics computed on the\n"
    "  **licence-area subset (5 km buffer AOI)** — the frozen METH-DISC-021 statistics basis —\n"
    "  and the threshold applied full-scene (thresholds + basis logged in the\n"
    "  `ASTER_Anomaly_Threshold_Register`).\n"
    "- **Porphyry target score:** 2·clay + ferric + chlorite + silica (0–5); **target\n"
    "  polygons** = score ≥ 3, area ≥ 0.5 ha; confidence High ≥ 5 / Moderate 3–4.\n\n"
    "Without an HDF4-capable GDAL the chain degrades to this note (install QGIS or set\n"
    "`MINING_PIPELINE_GDAL_BIN`).\n\n"
    '**Workflow-v5 weighted score (NOT automated).** The older ILWIS "workflow v5" formula —\n'
    "0.12282·sericite + 0.08776·aloh + 0.07022·clay + 0.05265·argilic + 0.05765·quartz\n"
    "+ 0.08020·silicification + 0.06013·silica + 0.08270·iron_oxide + 0.06766·ferric\n"
    "+ 0.06013·chlorite + 0.04511·mgoh + 0.03008·carbonate + 0.01503·carbonate_swir\n"
    "+ 0.03760·structure_v1 + 0.10527·lithology — mixes spectral scores with non-spectral\n"
    "inputs (structure_v1, lithology) whose derivations are not documented in any available\n"
    "source; retained for reference only (see config/methodology/discrepancies.json, "
    "METH-DISC-005).\n" + _SUPPORT_FOOTER
)

_KOMPSAT_NOTE = (
    "# Phase 02 — KOMPSAT-2 orthorectification & pan-sharpening\n\n"
    "The pipeline hashes the five registered parent images and every `.txt`, `.rpc` and `.eph`\n"
    "sidecar, validates the embedded RPC and L1G metadata, and uses the registered ALOS-PALSAR\n"
    "DEM for RPC terrain correction onto the exact Phase 01 licence-plus-1-km AOI. Band identity:\n"
    "PN=PAN, M1=Green, M2=Blue, M3=NIR, M4=Red. Steps: ortho each band → EPSG:32647; MS band\n"
    "stack (B1=Blue,B2=Green,B3=Red,B4=NIR); true-colour (R/G/B = Red/Green/Blue); false-colour\n"
    "(NIR/Red/Green); NDVI = (NIR − Red)/(NIR + Red); Brovey RGB pan-sharpen → orthobasemap;\n"
    "Canny/Hough lineament candidates → review GeoPackage. Outcrop, access-track and disturbance\n"
    "layers stay empty until an evidence-based interpretation supplies them. The registered EULA\n"
    "remains absent, so METH-DISC-074 permits local processing only and forbids provider egress or\n"
    "external publication. Keep .rpc/.eph/.txt with their parent.\n" + _SUPPORT_FOOTER
)

_HYDRO_NOTE = (
    "# Phase 02 — Contour / drainage network / watershed (computed)\n\n"
    "The pipeline produces the raster terrain derivatives (multi-azimuth hillshade, slope,\n"
    "aspect, TRI, profile/plan curvature, flow-accumulation) in 04_Terrain_Derivatives, and the\n"
    "**vector** products below from the clipped ALOS-PALSAR 12.5 m DEM using WhiteboxTools:\n\n"
    "- Contour (gpkg): interval 20 m, attribute `HEIGHT`.\n"
    "- Drainage network (gpkg): FillDepressions → D8Pointer → D8FlowAccumulation →\n"
    "  ExtractStreams (threshold 1000 cells at 12.5 m) → RasterStreamsToVector.\n"
    "- Watershed / catchments (gpkg): Subbasins, one catchment per stream link, slivers below\n"
    "  25 ha dropped. Subbasins rather than Basins: on a clipped DEM the latter returns a single\n"
    "  catchment covering nearly the whole clip, which cannot localize a stream-sediment anomaly.\n"
    "  Pour points are not produced.\n\n"
    "The DEM is cast to float32 with nodata -9999 before filling. As delivered it is int16 with\n"
    "nodata 32767 and roughly a third of its bounding box nodata, which WhiteboxTools read as\n"
    "terrain: the ground became one walled depression, filling flooded it, and every product\n"
    "downstream of the fill was wrong. A range check on the filled surface now fails the phase\n"
    "rather than shipping that.\n"
    "Used in Phase 8 stream-sediment / heavy-mineral follow-up.\n" + _SUPPORT_FOOTER
)

_BASEMAP_NOTE = (
    "# Phase 02 — Google / high-resolution basemap interpretation (orchestrated)\n\n"
    "The pipeline reprojects #75 (2.4 m, WGS84→EPSG:32647) and reprojects+clips #76 (0.15 m,\n"
    "EPSG:3857→EPSG:32647, licence + 1 km) as COGs in 02_Reproject_Clip. Manual digitising on\n"
    "the high-res basemap produces (EPSG:32647 gpkg): field-access tracks, outcrop-visibility\n"
    "zones, old-workings/disturbance, road/track mapping — for field access & route planning.\n"
    + _SUPPORT_FOOTER
)


PHASE = Phase02RemoteSensing
