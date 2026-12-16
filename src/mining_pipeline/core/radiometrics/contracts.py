"""Settings a radiometric campaign declares in its operation invocation."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Window = tuple[float, float]
#: The quantities the ratios, the potassium deviation and the F-parameter are formed from.
RATIO_NUCLIDES = frozenset({"k_pct", "eu_ppm", "eth_ppm"})


class RadiometricSettings(BaseModel):
    """Acceptance limits and processing choices for one gamma-ray spectrometry campaign."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: Fewest valid onboard records a calibration segment needs before its operator is judged.
    operator_min_records: int = Field(default=500, ge=10)
    #: The recovered operator reproduces the onboard K, U and Th when its held-out R² reaches
    #: this and its median residual stays within this fraction of the reported one sigma.
    operator_min_r2: float = Field(default=0.98, gt=0, le=1)
    operator_max_residual_sigma: float = Field(default=0.1, gt=0)

    #: Values are normalised to this laser clearance, the planned flying height.
    reference_clearance_m: float = Field(default=30.0, gt=0)
    #: Clearances (laser, metres) inside which values are normalised and accepted. The measured
    #: response bends outside 15-45 m on the 2026 Artsat survey (Phase 1 review).
    normalisation_window_m: Window = (15.0, 45.0)
    #: Records within this fraction of the reference clearance are flagged nominal (IAEA 1991).
    nominal_fraction: float = Field(default=0.2, gt=0)
    #: Horizontal speed from positions; the GNSS speed field does not read in metres per second.
    speed_window_m_s: Window = (2.0, 6.0)
    max_horizontal_accuracy_m: float = Field(default=5.0, gt=0)
    min_live_fraction: float = Field(default=0.99, gt=0, le=1)
    min_total_counts: float = Field(default=500.0, ge=0)
    #: The stabilisation quality indicator is flagged outside this percentile band of the
    #: survey's airborne records; it has no published definition, so it does not reject.
    quality_percentiles: Window = (0.5, 99.5)
    #: Largest offset of the K-40 and Tl-208 centroids of a recording's stabilised spectra.
    peak_tolerance_kev: float = Field(default=10.0, gt=0)
    #: Longest gap between GNSS fixes or air readings that interpolation may bridge.
    position_gap_s: float = Field(default=2.0, gt=0)
    #: Added to each record's time before positioning, once a lag test on lines flown in opposite
    #: directions has measured it. Until then records are placed with no lag and the ledger
    #: records the timing as not yet determined.
    lag_ms: float | None = None
    #: Ground cells for the repeated-pass height fit, and what a cell needs to count. A pass is
    #: one continuous traverse of the cell; one pass over relief is not a repeat of its ground.
    height_cell_m: float = Field(default=40.0, gt=0)
    height_cell_min_records: int = Field(default=4, ge=2)
    height_cell_min_passes: int = Field(default=2, ge=2)
    height_cell_min_spread_m: float = Field(default=10.0, gt=0)
    #: The smallest height-coefficient uncertainty carried into values, per metre.
    height_mu_floor_per_m: float = Field(default=0.0025, ge=0)
    #: Along-track length over which the laser clearance is averaged: the detector sees ground
    #: over about this distance at survey height, the laser only the point below. On the 2026
    #: Artsat survey 100 m explained the most within-cell variance of the lengths tried (40-180 m).
    clearance_footprint_m: float = Field(default=100.0, gt=0)
    #: Height coefficients per metre at STP (0 degC, 1013.25 hPa), as vendor height libraries quote
    #: them ("k40", "th232", "tc"). They are scaled to the survey's reference air density and used
    #: instead of the fitted ones; the fits are still made and reported beside them.
    declared_height_mu_stp_per_m: dict[Literal["k40", "th232", "tc"], float] | None = None
    #: Laser clearance uncertainty, including unmeasured tilt and lever arm.
    laser_sigma_m: float = Field(default=0.5, ge=0)
    #: Climbs: readings within this radius of a take-off or landing spot, fitted in this window.
    climb_radius_m: float = Field(default=6.0, gt=0)
    climb_window_m: Window = (8.0, 45.0)
    bootstrap_samples: int = Field(default=200, ge=0)
    seed: int = 0
    #: A survey line is a straight run of positioned records at survey speed and above
    #: ``line_min_clearance_m``. It ends where the heading turns more than
    #: ``line_heading_break_deg`` from its first record's or consecutive records are more than
    #: ``line_max_gap_s`` apart, and it counts when it lasts ``line_min_duration_s``, its ends lie
    #: ``line_min_length_m`` apart and that distance is ``line_min_straightness`` of its path.
    line_min_clearance_m: float = Field(default=5.0, ge=0)
    line_heading_break_deg: float = Field(default=15.0, gt=0, lt=90)
    line_max_gap_s: float = Field(default=6.0, gt=0)
    line_min_duration_s: float = Field(default=30.0, gt=0)
    line_min_length_m: float = Field(default=150.0, gt=0)
    line_min_straightness: float = Field(default=0.95, gt=0, le=1)
    #: Line directions closer than this form one direction; two directions this close to
    #: perpendicular are one survey's production lines and ties.
    line_direction_gap_deg: float = Field(default=25.0, gt=0, lt=90)
    line_tie_tolerance_deg: float = Field(default=20.0, gt=0, lt=45)
    #: Lines of one direction pair this close to each other belong to one block. It is a
    #: distance, not a multiple of the line spacing, because spacing is measured within the blocks
    #: it forms: a survey flown with lines further apart than this needs a larger value, or each
    #: of its lines becomes a block of its own.
    block_join_distance_m: float = Field(default=200.0, gt=0)
    #: A crossover compares the mean of the accepted records within this many records either side
    #: of the crossing on each line, and needs at least ``crossover_min_records`` on each side.
    crossover_half_window_records: int = Field(default=5, ge=0)
    crossover_min_records: int = Field(default=3, ge=1)
    #: Flight offsets are applied only when offsets fitted without each of this many folds of
    #: crossovers lower the held-out misfit, pooled over the folds. A block is accepted when its misfit after levelling
    #: is within this factor of its crossovers' RMS uncertainty (counting and spatial).
    levelling_folds: int = Field(default=5, ge=2)
    levelling_tolerance_factor: float = Field(default=3.0, gt=0)
    #: The lag test tries lags within this many seconds either side of none, in these steps, on
    #: neighbouring lines flown in opposite directions that overlap by at least this length.
    lag_test_range_s: float = Field(default=4.0, gt=0)
    lag_test_step_s: float = Field(default=0.1, gt=0)
    lag_test_min_overlap_m: float = Field(default=200.0, gt=0)
    #: Grid cell, in metres: about a quarter of the wider block's line spacing (IAEA 1991,
    #: appendix A.3.4) and well inside the detector's footprint, one size for every block so
    #: blocks merge.
    grid_cell_m: float = Field(default=20.0, gt=0)
    #: Cells reach this far from every line when set; otherwise each line's blanking distance
    #: (``survey_lines.assign_blanking``), never less than the floor.
    grid_blanking_distance_m: float | None = Field(default=None, gt=0)
    grid_blanking_floor_m: float = Field(default=20.0, gt=0)
    #: A block is gridded with at least this many production lines, and a quantity with at
    #: least this many usable records in the block.
    grid_min_production_lines: int = Field(default=3, ge=1)
    grid_min_records: int = Field(default=50, ge=10)
    #: Dense kriging holds a few square matrices of a block's record count (about 52 bytes per
    #: squared record at the peak, so about 5 GB at 10,000 records); a block with more is
    #: refused with the reason rather than exhausting memory.
    grid_max_block_records: int = Field(default=10000, ge=100)
    #: The variogram's lag and reach, and the records drawn (seeded) to compute it.
    variogram_lag_m: float = Field(default=20.0, gt=0)
    variogram_max_distance_m: float = Field(default=600.0, gt=0)
    variogram_max_records: int = Field(default=3000, ge=100)
    #: Records of two blocks this close are compared to judge whether the blocks share a level.
    block_agreement_distance_m: float = Field(default=30.0, gt=0)
    #: Judge each block's grid by leaving one line out at a time.
    grid_validation: bool = True
    #: Cs-137 is averaged over cells this size, from at least this many accepted records each:
    #: its signal is weak, so it is context for disturbed ground, not a gridded quantity.
    cs137_cell_m: float = Field(default=100.0, gt=0)
    cs137_min_records: int = Field(default=5, ge=2)
    #: The correlation of two nuclides' counting errors in one record, keyed ``"a/b"`` by two of
    #: the ratio quantities (``k_pct``, ``eu_ppm``, ``eth_ppm``), for the sigmas of the ratios,
    #: the potassium deviation and the F-parameter (``gridding.counting_cross_variance``,
    #: audit of 13cc647d, RAD-04). Unset, the method of record, those sigmas treat the nuclides'
    #: errors as independent. A change of uncertainty representation (C), off until the owner
    #: has compared it with the held-out lines' ratio errors. A survey's value is measured: the
    #: recovered operator's counting covariance (``fsa_operator.OperatorFit.covariance``) gave
    #: a median eU/eTh correlation of -0.65 on Artsat's held-out recordings.
    ratio_counting_correlation: dict[str, float] | None = None
    #: Activity per unit concentration: IAEA-TECDOC-1363 (313/12.35/4.06) or mDOS (316/12.4/4.07).
    unit_factors: Literal["iaea_tecdoc_1363", "mdos"] = "iaea_tecdoc_1363"
    #: Invert the accepted line readings for ground-surface concentrations over the registered
    #: terrain after gridding (``core/radiometrics/inversion``). Off by default: it adds a
    #: kernel, two fits, the posterior and the held-out folds per quantity.
    terrain_inversion: bool = False
    inversion_quantities: tuple[Literal["k_pct", "eu_ppm", "eth_ppm", "tc_cps"], ...] = (
        "k_pct",
        "eu_ppm",
        "eth_ppm",
        "tc_cps",
    )
    #: Ground cells (about a quarter of the narrower line spacing, as Minty & Brodie use) and the
    #: radius within which each reading sees them. Beyond 300 m lies 3.4% of the flat-ground flux
    #: at 30 m (5.5% at 45 m) with the effective attenuation of K-40 on Artsat (0.002 per m), 1.1%
    #: with narrow-beam attenuation; the attenuation is calibrated with the same radius, so the
    #: truncated kernel stays consistent with its calibration.
    inversion_cell_m: float = Field(default=15.0, gt=0)
    inversion_kernel_radius_m: float = Field(default=300.0, gt=0)
    #: The calibration geometry of the onboard values: a detector this far above flat ground
    #: (Medusa's ``.a`` calibration file). The kernel reads one there over a unit plane.
    inversion_calibration_height_m: float = Field(default=0.8, gt=0)
    #: A facet is hidden when the terrain rises more than this above its line of sight.
    inversion_occlusion_tolerance_m: float = Field(default=0.5, ge=0)
    #: The detector's elevation in the kernel (``inversion.detector_elevation``). ``track_mean``:
    #: the terrain under each record plus its laser range, averaged along the track over
    #: ``clearance_footprint_m`` among moving records, as the footprint clearance is. ``gnss``:
    #: the receiver's orthometric height, spikes screened, plus its difference from the terrain
    #: plus laser range averaged the same way. The laser range alone jitters by about 1.5 m
    #: between readings that do not follow it.
    inversion_detector_height: Literal["track_mean", "gnss"] = "gnss"
    #: The regularisation is second differences along both axes plus a weak pull towards the
    #: survey's median ground value; this length sets their balance (curvature governs features
    #: shorter than about 2 pi times it), so the pull matters only where readings are weak.
    inversion_smallness_length_m: float = Field(default=300.0, gt=0)
    #: Beta starts at this ratio of the data and regularisation eigenvalues and is divided by the
    #: cooling factor each iteration until the misfit reaches the number of data.
    inversion_beta0_ratio: float = Field(default=1.0, gt=0)
    inversion_cooling_factor: float = Field(default=2.0, gt=1)
    inversion_max_iterations: int = Field(default=30, ge=1)
    inversion_cg_max_iterations: int = Field(default=50, ge=1)
    #: Lines are dealt into this many folds, each left out in turn (0 turns the check off); a
    #: fold's fit runs at the full fit's beta per datum for at most this many iterations.
    inversion_folds: int = Field(default=10, ge=0)
    inversion_fold_max_iterations: int = Field(default=15, ge=1)
    #: Non-inferiority margin of the leave-lines-out check against the Stage 2 kriging, in
    #: percent of the readings' mean. None, the method of record, fails a block only where the
    #: terrain fit is shown worse, so an unresolved difference passes. A margin passes a block
    #: only where the 90% interval's upper end lies below it; it is a scientific setting that
    #: needs its basis and the owner's approval before a specification names one. The owner's
    #: decision of 15 December 2026 kept it unset (audit RAD-03): no margin has a basis, and each
    #: block already records an unresolved difference as ``unresolved``.
    inversion_non_inferiority_margin_pct: float | None = Field(default=None, gt=0)
    #: Posterior probing: cells of one probe lie this many cells apart in both directions, and
    #: this many cells are also solved exactly to measure the probing error. On a synthetic
    #: survey (15 m cells, lines 40 m apart at 30 m) 8 cells left resolution errors of up to a
    #: quarter at single cells and 12 cells up to 4%.
    inversion_probe_spacing_cells: int = Field(default=12, ge=1)
    inversion_probe_checks: int = Field(default=12, ge=0)
    #: Readings drawn at random from each block whose prediction variance is solved exactly, to
    #: check the sigmas against the held-out errors (one solve column each).
    inversion_predictive_readings: int = Field(default=150, ge=0)

    @model_validator(mode="after")
    def _inversion_folds(self):
        if self.inversion_folds == 1:
            raise ValueError("inversion_folds must be 0 (no check) or at least 2")
        return self

    @model_validator(mode="after")
    def _counting_correlation(self):
        for pair, value in (self.ratio_counting_correlation or {}).items():
            names = pair.split("/")
            if len(names) != 2 or names[0] == names[1] or not set(names) <= RATIO_NUCLIDES:
                raise ValueError(
                    f"ratio_counting_correlation key {pair!r} must name two of "
                    f"{', '.join(sorted(RATIO_NUCLIDES))} as 'a/b'"
                )
            if not -1.0 <= value <= 1.0:
                raise ValueError(f"the counting correlation of {pair} must lie in [-1, 1]")
        return self

    @model_validator(mode="after")
    def _ordered_windows(self):
        for name in (
            "normalisation_window_m",
            "speed_window_m_s",
            "quality_percentiles",
            "climb_window_m",
        ):
            low, high = getattr(self, name)
            if not low < high:
                raise ValueError(f"{name} must run from a lower to a higher value")
        return self
