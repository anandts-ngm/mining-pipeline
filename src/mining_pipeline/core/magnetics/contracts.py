"""Data contracts shared by magnetic acquisition, correction and inversion."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field, fields, replace
from enum import StrEnum
from numbers import Integral, Real
from pathlib import Path
from typing import Any, Literal

from mining_pipeline.core.magnetics.decision_acceptance import (
    checked_acceptance,
    checked_flown_decision_use,
    checked_measured_heading_compensation,
    checked_provisional_decision_use,
)
from mining_pipeline.core.magnetics.delivered_columns import checked_table_columns
from mining_pipeline.core.magnetics.not_acquisition import checked_not_acquisition
from mining_pipeline.core.magnetics.record_dates import checked_base_record_dates
from mining_pipeline.core.output_profile import OutputProfile
from mining_pipeline.core.sensitivity_doi import (
    DEFAULT_MODE,
    DOI_METHODS,
    MAGNETIC_CUTOFF,
    MAGNETIC_DOI_THRESHOLD,
    validate_sensitivity_doi,
)


class MagneticCampaignError(RuntimeError):
    """A resolved magnetic campaign cannot be processed defensibly."""


class CampaignStage(StrEnum):
    RAW = "RAW"
    GEOMETRY_VALID = "GEOMETRY_VALID"
    QA_VALID = "QA_VALID"
    COMPENSATED = "COMPENSATED"
    BASE_CORRECTED = "BASE_CORRECTED"
    LEVELLED = "LEVELLED"
    INTERPRETATION_READY = "INTERPRETATION_READY"
    INVERSION_READY = "INVERSION_READY"


class CampaignStatus(StrEnum):
    PRODUCTION = "PRODUCTION"
    PROVISIONAL_NON_SCORING = "PROVISIONAL_NON_SCORING"
    DATA_GAP = "DATA_GAP"


#: The data misfits a magnetic fit may use (``inversion_data_loss``).
DATA_LOSSES = ("l2", "huber")
#: The levels removed from the readings before a fit (``inversion_data_reference``).
DATA_REFERENCES = ("scope_median", "campaign_median")
#: Which DOI judges a model (``doi_basis``).
DOI_BASES = ("usable_pair", "sensitivity", "reference_pair")
#: Which models carry a posterior standard deviation (``inversion_posterior_sd``).
POSTERIOR_SD_MODELS = ("off", "scalar", "both")
#: Which scopes' models it is estimated for (``inversion_posterior_scopes``).
POSTERIOR_SCOPES = ("all", "areas")
#: How a walking reading's total field is screened (``walking_field_range``).
WALKING_FIELD_RANGES = ("fixed", "main_field")
#: What a fit may do with observations that average a reading the placement rule cannot place
#: (``inversion_unplaceable_readings``, ``receiver_heights.disposed``). ``refuse``, the default:
#: the fit stops, since a bin's mean position hides a reading the rule refuses. ``accepted``:
#: the scope declares, with its basis, that a review of the campaign's vertical reference
#: accepted them as recorded, and the scope's record carries it. Dropping such readings or
#: correcting their heights waits on that vertical reference.
UNPLACEABLE_DISPOSITIONS = ("refuse", "accepted")
#: What a fit may do with a fitted observation whose own position lies inside the model's ground
#: and at or below the terrain (``inversion_unplaceable_observations``,
#: ``receiver_heights.without_observations``). No placement holds such a receiver: the prism
#: response holds only outside the magnetised volume, and it has no recorded height above the
#: terrain to stand at over the top of the ground. ``refuse``, the default: the fit stops.
#: ``omitted``: the scope declares, with its basis, that such observations are left out of the
#: fit; the scope's record lists each one, the readings it held and their lines.
UNPLACEABLE_OBSERVATION_DISPOSITIONS = ("refuse", "omitted")
#: The forward operator of a block-averaged bin (``inversion_bin_operator``). ``centre``, the
#: method of record: the model's response at the bin's readings' mean position. ``pooled``: the
#: weighted mean of the responses at the bin's own readings, the quantity its observed mean
#: measures (``pooled_bins.py``, audit MAG-01).
BIN_OPERATORS = ("centre", "pooled")
#: The kinds of survey a campaign may hold, each with its own settings overlay.
SURVEY_KINDS = ("ground", "airborne")
#: Licence facts and the overlay machinery itself, which no kind of survey sets for itself.
NOT_PER_KIND = frozenset(
    {
        "target_epsg",
        "base_record_dates",
        "base_record_dates_basis",
        "delivered_table_columns",
        "not_acquisition",
        "provisional_decision_use",
        "flown_decision_use",
        "sensor_qaqc_validated",
        "sensor_qaqc_acceptance",
        "vertical_reference_validated",
        "vertical_reference_acceptance",
        "short_line_acceptance",
        "measured_heading_compensation",
        "base_station_fixed",
        "base_station_datum_nt",
        "base_station_basis",
        "ground_settings",
        "airborne_settings",
        "survey_kind",
        "standard_exceptions",
    }
)

TARGET_COVERAGE_FIELDS = (
    "target_area_m2",
    "overlap_area_m2",
    "coverage_fraction",
    "processing_production",
    "interpreted_coverage",
    "area_crs",
    "support_basis",
)


@dataclass(frozen=True)
class CampaignSettings:
    target_epsg: int
    grid_spacing_m: float = 10.0
    production_speed_min_knots: float = 3.0
    production_speed_max_knots: float = 9.0
    line_heading_tolerance_deg: float = 25.0
    line_min_duration_s: float = 240.0
    line_min_length_m: float = 900.0
    line_buffer_m: float = 35.0
    #: How far a block's grid reaches from its production lines. Unset, it is
    #: ``survey_lines.GRID_BLANKING_SPACING_FRACTION`` of the block's measured line spacing, so
    #: the space between adjacent lines is gridded; ``line_buffer_m`` remains the floor and the
    #: fallback where no spacing can be measured.
    grid_blanking_distance_m: float | None = None
    #: Largest height difference between a line and a tie at their crossing for the crossover to
    #: count as levelling evidence. A drape-flown UAV never crosses itself at exactly the same
    #: height; a larger separation compares two different fields and stays QA-only.
    crossover_height_tolerance_m: float = 5.0
    survey_selection: str = "production_lines"
    #: An optional acquisition-quality exclusion, not a classifier of ground activity.
    minimum_terrain_clearance_m: float = 0.0
    terrain_clearance_basis: str = ""
    map_support_distance_m: float | None = None
    base_gap_floor_s: float = 10.0
    base_gap_ceiling_s: float = 60.0
    #: Base records whose instrument wrote a stale date in their header, each base file's name
    #: with the date it was recorded on (ISO, ``YYYY-MM-DD``), with ``base_record_dates_basis``.
    #: ``magnetics.process`` fills both from the area config's ``magnetic_survey``. Given as a
    #: mapping; held as sorted (name, date) pairs.
    base_record_dates: Any = ()
    base_record_dates_basis: str = ""
    #: What the columns of the contractor's processed tables hold, each role of
    #: ``delivered_columns.ROLES`` naming a column or a list of alternatives; roles not declared
    #: are recognised by their common names. ``magnetics.process`` fills it from the area
    #: config's ``magnetic_survey``. Held as sorted (role, names) pairs.
    delivered_table_columns: Any = ()
    #: Files under the campaign folders that the licence declares are not acquisition, each
    #: ``{"file", "sha256", "basis"}`` (``not_acquisition.checked_entry``), which discovery reads
    #: as nothing once their bytes are the declared ones (``acquisition.discover_campaign``).
    #: ``magnetics.process`` fills it from the area config's ``magnetic_survey``. Held sorted by
    #: file.
    not_acquisition: Any = ()
    #: The licence owner's acceptance of the licence's provisional walking surveys for decision
    #: use, ``{"accepted_on": YYYY-MM-DD, "basis": text}`` (``decision_acceptance``), or ``None``.
    #: ``magnetics.process`` fills it from the area config's ``magnetic_survey``; the record of
    #: every walked block carries it beside ``campaign_status``. It changes no status and no
    #: computation.
    provisional_decision_use: dict[str, str] | None = None
    #: The licence owner's acceptance of the licence's flown survey for decision use while it
    #: fails the checks it names, for the flights of the UTC days it names, ``{"accepted_on":
    #: YYYY-MM-DD, "accepts": [check names], "flights_from": YYYY-MM-DD, "flights_until":
    #: YYYY-MM-DD, "basis": text}`` (``decision_acceptance.checked_flown_decision_use``), or
    #: ``None``. ``magnetics.process`` fills it from the area config's ``magnetic_survey``; the
    #: record of every flown block carries it beside ``campaign_status``,
    #: ``production_correction_checks`` and ``campaign_flight_dates``. It changes no status and
    #: no computation.
    flown_decision_use: dict[str, Any] | None = None
    #: Whether the licence's base station stood at one place for the whole survey
    #: (``magnetic_survey.base_station``). A fixed station's records are all measured against one
    #: datum, ``base_station_datum_nt`` or, unset, the median of the records' own medians, so a
    #: day's readings keep the level of every other day. A station set up somewhere else each day
    #: reads a different steady field, so by default each record is measured against its own
    #: median. ``magnetics.process`` fills the three from the area config.
    base_station_fixed: bool = False
    base_station_datum_nt: float | None = None
    base_station_basis: str = ""
    #: Settings of this class that apply only to the walked (``ground_settings``) or the flown
    #: (``airborne_settings``) blocks, laid over the campaign's own for that kind of survey
    #: (:meth:`for_kind`). They hold the values the two legitimately need differently, such as
    #: the position error of a walker's handheld GPS against a drone's receiver.
    ground_settings: Any = ()
    airborne_settings: Any = ()
    #: The kind of survey these settings were laid out for by :meth:`for_kind`, else empty.
    survey_kind: str = ""
    #: Why a run's invocation departs from its licence's standard settings, by the dotted path of
    #: each value it changes (``magnetic_survey.inversion_settings.target_depth_m``). The run
    #: records them with its settings, so a deviation is visible wherever the settings are read.
    standard_exceptions: Any = ()
    navigation_tolerance_s: float = 1.0
    #: A block's levelling is accepted when the misfit left at its crossovers is within this
    #: many times their RMS uncertainty, which counts sensor noise and the field's change over
    #: the two readings' height separation.
    crossover_uncertainty_factor: float = 3.0
    #: Parts of a block's crossover network that no crossover joins are tied through readings of
    #: the two parts within this horizontal distance of each other (and within
    #: ``crossover_height_tolerance_m`` in height).
    overlap_tie_radius_m: float = 25.0
    #: The fewest pairs of lines, one from each part, an overlap tie needs to be accepted.
    overlap_tie_min_line_pairs: int = 3
    #: The fewest reading pairs a pair of lines needs to count as one of those ties.
    overlap_tie_min_reading_pairs: int = 5
    #: Microlevel the production lines no tie crosses, in blocks whose levelling passed.
    microlevel_untied_lines: bool = True
    #: Microlevel every production line, tied ones included. Off by default: it removes real
    #: geology parallel to the flight lines along with their level errors.
    microlevel_all_lines: bool = False
    #: The largest correction microlevelling may make to one reading, over all its passes.
    microlevel_limit_nt: float = 20.0
    #: Microlevelling repeats, regridding after each pass, until a line's median change falls
    #: below ``microlevel_convergence_nt`` or ``microlevel_max_passes`` passes have run.
    microlevel_max_passes: int = 3
    microlevel_convergence_nt: float = 0.1
    upward_continuations_m: tuple[float, ...] = (25.0, 50.0, 100.0)
    inversion_mode: str = "auto"
    target_depth_m: float = 250.0
    max_inversion_observations: int = 12_000
    #: Memory, in GiB, the dense sensitivity kernel may occupy. Unset, it is 60% of the installed
    #: physical memory; a larger kernel is applied without being stored.
    inversion_sensitivity_memory_gib: float | None = None
    inversion_sensitivity_storage: str = "auto"
    inversion_sensitivity_directory: Path | str | None = None
    inversion_sensitivity_disk_reserve_gib: float = 1.0
    inversion_min_lines_per_scope: int = 4
    inversion_slice_depths_m: tuple[float, ...] = (25.0, 50.0, 100.0, 150.0, 200.0, 250.0)
    dem_vertical_offset_m: float | None = None
    dem_vertical_offset_basis: str = "unresolved"
    vertical_reference_validated: bool = False
    sensor_qaqc_validated: bool = False
    #: The licence owner's declarations behind three of a flown campaign's production checks,
    #: each ``{"accepted_on": YYYY-MM-DD, "basis": text}`` (``decision_acceptance``) or ``None``:
    #: that the sensor QA/QC and the readings' vertical reference were validated (either sets its
    #: ``*_validated`` flag), and that lines kept under the relaxed short-line rule are accepted
    #: for production. ``magnetics.process`` fills them from the area config's
    #: ``magnetic_survey``.
    sensor_qaqc_acceptance: dict[str, str] | None = None
    vertical_reference_acceptance: dict[str, str] | None = None
    short_line_acceptance: dict[str, str] | None = None
    #: A heading correction measured from the survey's own readings, applied to every flown
    #: reading by its track before levelling and checked against the run's own lines
    #: (``heading_compensation``); its fields are ``decision_acceptance``'s. Never taken for
    #: vendor-validated compensation.
    measured_heading_compensation: dict[str, Any] | None = None
    sensor_noise_max_nt: float = 0.5
    voxel_min_sensitivity_percentile: float = 25.0
    #: Estimate depth of investigation by re-running the scalar inversion against a second,
    #: non-zero reference model (Oldenburg & Li 1999). Doubles the scalar inversion cost.
    depth_of_investigation: bool = False
    #: Susceptibility (SI) of the second reference model; the first is zero. ``None`` takes it
    #: from the recovered model's own p90, which is what keeps the test honest: the pair has to
    #: bracket values the data could plausibly support. A fixed 0.02 SI against a model whose
    #: median is 0.00075 pulls the two runs 27x further apart than the model ever goes, and the
    #: index saturates at 1 everywhere for that reason alone.
    doi_reference_susceptibility_si: float | None = None
    #: A cell whose normalised model difference exceeds this is "not constrained by the data".
    #: The sensitivity DOI is placed on the same scale, so the threshold reads the same for both.
    doi_threshold: float = MAGNETIC_DOI_THRESHOLD
    #: Which depth of investigation is run. The sensitivity DOI (``core/sensitivity_doi.py``)
    #: costs no inversion and is always written beside the scalar and MVI models.
    #: ``reference_pair`` also runs the Oldenburg & Li pair where ``depth_of_investigation``
    #: asks for it, ``both`` runs the pair whatever that switch says, and ``sensitivity`` never
    #: runs it. A model is judged against the pair where a usable pair exists, else against the
    #: sensitivity DOI.
    doi_method: str = "reference_pair"
    #: Which DOI judges every model (``DOI_BASES``): ``usable_pair``, the reference pair where a
    #: usable one was run and the sensitivity DOI elsewhere; ``sensitivity``, the sensitivity DOI
    #: for every model, the pair (where run) kept beside it for comparison; ``reference_pair``,
    #: the pair alone, so a scalar model whose pair failed has no usable DOI. The MVI models have
    #: only their sensitivity DOI. Areas judged on different bases cannot be compared, which is
    #: why a licence standard names one.
    doi_basis: str = "usable_pair"
    #: How the sensitivity DOI cuts the data-weighted sensitivity: ``percentile``, ``percent``
    #: or ``log_percent`` of the assessed core's values, at ``doi_sensitivity_cutoff`` percent.
    doi_sensitivity_mode: str = DEFAULT_MODE
    doi_sensitivity_cutoff: float = MAGNETIC_CUTOFF
    #: How observations are thinned before inversion. ``index`` keeps every n-th record of the
    #: ordered survey (the historical behaviour); ``block`` averages readings into mesh-cell
    #: sized bins so every line contributes and high-frequency noise is reduced before fitting.
    inversion_observation_selection: str = "index"
    #: Explicit per-datum noise floor in nT for provisional inversions. ``None`` keeps the
    #: conservative leave-one-line-out gridding RMSE as the floor.
    inversion_noise_floor_nt: float | None = None
    #: Gauss-Newton iteration budget per inversion stage and IRLS (sparse-norm) iterations.
    inversion_max_iterations: int = 40
    inversion_irls_iterations: int = 10
    #: A scalar step solved by at most 12 CG iterations left the Zuun walking block short of its
    #: target misfit after 40 Gauss-Newton iterations; 30 reached it by the 19th and settled the
    #: sparse stage by the 29th. Each solve still stops at ``inversion_cg_relative_tolerance``.
    inversion_scalar_cg_max_iterations: int = 30
    inversion_vector_cg_max_iterations: int = 15
    inversion_cg_relative_tolerance: float = 1e-3
    inversion_line_search_max_iterations: int = 12
    inversion_gradient_tolerance: float | None = None
    inversion_function_tolerance: float | None = None
    inversion_step_tolerance: float | None = None
    inversion_numba_threads: int | None = None
    #: The BLAS threads every magnetic fit's products run on, wherever it runs: part of the fit,
    #: since its numbers follow them (``solver_resources.pinned_blas``), unlike Numba's threads.
    inversion_blas_threads: int = 2
    #: How many of a scope's independent fits run at once, each in a worker process of its own:
    #: its base scalar and MVI fits beside its depth-of-investigation pair, then its
    #: sensitivity-ensemble members. ``auto`` lets the memory and the threads decide
    #: (``fit_workers.schedule``). A scheduling setting, like ``inversion_numba_threads``: every
    #: fit holds its BLAS pool to ``inversion_blas_threads``, so a fit run beside others is the
    #: fit run alone.
    inversion_ensemble_workers: int | Literal["auto"] = 1
    inversion_validate_original_response: bool = False
    inversion_validation_batch_size: int = 256
    #: What the fit does with observations that average a reading recorded at or below the
    #: terrain inside the model's ground (``receiver_heights.UNPLACEABLE_DISPOSITIONS``):
    #: ``refuse`` stops the fit; ``accepted`` needs ``inversion_unplaceable_readings_basis``, the
    #: review of the campaign's vertical reference that accepted them (audit MAG-02).
    inversion_unplaceable_readings: str = "refuse"
    inversion_unplaceable_readings_basis: str | None = None
    #: What the fit does with an observation whose own position lies inside the model's ground at
    #: or below the terrain (``UNPLACEABLE_OBSERVATION_DISPOSITIONS``): ``refuse`` stops the fit;
    #: ``omitted`` leaves such observations out and needs
    #: ``inversion_unplaceable_observations_basis``.
    inversion_unplaceable_observations: str = "refuse"
    inversion_unplaceable_observations_basis: str | None = None
    #: The forward operator of a block-averaged bin (``BIN_OPERATORS``). ``pooled`` is a
    #: numerical-method change (audit MAG-01, 17 December 2026) kept off until the owner has
    #: compared it with ``centre`` on a licence. Under ``pooled`` a bin is placed where its
    #: readings were taken, so a bin holding a reading recorded at or below the terrain inside
    #: the model's ground is an unplaceable observation (``inversion_unplaceable_observations``).
    inversion_bin_operator: str = "centre"
    inversion_regularization_scale: float = 1.0
    #: The smoothing lengths across (x and y) and down (z) the model where they differ, in model
    #: cells, the core cell the scope's mesh is built from; each, unset, is
    #: ``inversion_regularization_scale``. ``inversion_regularization_horizontal_line_spacings``
    #: sets the horizontal length instead as a multiple of the scope's measured line spacing.
    #: How a length reaches the solver is in ``smoothing.py``.
    inversion_regularization_scale_horizontal: float | None = None
    inversion_regularization_scale_vertical: float | None = None
    inversion_regularization_horizontal_line_spacings: float | None = None
    #: Fit each bin of a block-averaged fit to the field continued upward from its readings to
    #: this height above the terrain under it, through the equivalent sources the grids are made
    #: with (``continuation.py``), or to ``inversion_continuation_line_spacings`` times the
    #: scope's measured line spacing. Unset, each bin is fitted where its readings were taken.
    inversion_continuation_height_m: float | None = None
    inversion_continuation_line_spacings: float | None = None
    #: Split the ground cells within about one model cell of the terrain down to this size, the
    #: model cell halved one or more times (12.5 or 6.25 m of 25 m), so the model's ground
    #: stands closer to the terrain and a walked sensor lies inside a ground cell less often and
    #: is raised less (``receiver_heights.py``). Unset, the ground keeps the model cell.
    inversion_surface_cell_m: float | None = None
    #: The data misfit of every magnetic fit: ``l2``, or ``huber`` with its threshold in standard
    #: deviations, as the DC/IP fits take it. Under Huber a reading's weight grows only linearly
    #: beyond the threshold, so the few readings a walker took off the line, or beside a fence,
    #: do not set the fit.
    inversion_data_loss: str = "l2"
    inversion_huber_threshold: float = 1.5
    #: The band of normalised misfit a fit must end in to have settled at its target. A fit
    #: above ``inversion_maximum_nrms`` has not fitted its data; one below
    #: ``inversion_minimum_nrms`` has fitted its noise as well, and its model holds structure
    #: the readings do not require. Zero keeps the lower limit off.
    inversion_maximum_nrms: float = 1.2
    inversion_minimum_nrms: float = 0.0
    #: Padding of the mesh beyond the readings on every side. Unset, it is the core depth plus
    #: four core cells, at least 200 m.
    inversion_padding_m: float | None = None
    #: The scalar susceptibility bounds (SI) where no petrophysical constraint sets them, and the
    #: largest MVI magnetisation amplitude (SI; its Cartesian components lie within the same
    #: magnitude). A cell held at a bound is set by the limit, not by the readings, and is marked.
    inversion_susceptibility_bounds_si: tuple[float, ...] = (0.0, 1.0)
    inversion_mvi_amplitude_upper_si: float = 10.0
    #: The horizontal position error of a reading, one standard deviation per axis in metres. A
    #: reading placed a few metres off where it was taken reads the field there, so its error
    #: grows with the field's horizontal gradient. With ``inversion_position_error_estimate``
    #: the error is measured from the survey's own close repeat readings
    #: (``repeat_pairs.position_error``) and this declared value is the fall-back. Unset, and
    #: not estimated, no position term is added.
    inversion_position_error_m: float | None = None
    inversion_position_error_estimate: bool = False
    #: Readings within this distance of a declared inversion area are inverted with it, so the
    #: area's model sees the field around it; the area's products are drawn inside it alone.
    inversion_area_margin_m: float = 500.0
    #: The level removed from the readings before a fit: ``scope_median``, the median of the
    #: scope's own readings, or ``campaign_median``, one median of every reading of that kind of
    #: survey in the campaign. Two areas inverted apart under the campaign median share one
    #: zero, but an area whose readings sit below it can only be fitted by magnetising its
    #: padding, since susceptibility may not be negative (the share is recorded,
    #: ``numerical_inversion._outside_core``), and what it shows inside is then measured against
    #: that invented surround. The processing standard therefore takes each scope's own median.
    inversion_data_reference: str = "scope_median"
    inversion_sensitivity_ensemble: bool = False
    #: Write each model's per-cell standard deviation from its linearised posterior
    #: (``core/linearised_posterior.py``), and its ratio to the regularisation's own: ``scalar``
    #: for the susceptibility (``posterior_sd_susceptibility_si``), ``both`` for the MVI
    #: amplitude as well (``posterior_sd_magnetization_amplitude_si``, of a smooth Cartesian
    #: model only). It changes no model. At most ``inversion_posterior_max_rank`` directions of
    #: the readings are kept, two kernel products each and one vector of the model's size each
    #: in memory; two cells probed together lie at least
    #: ``inversion_posterior_period_cells - 1`` core cells apart along some axis, at that number
    #: cubed of sparse solves (three times as many for the MVI);
    #: ``inversion_posterior_check_cells`` cells are solved exactly to measure the error.
    inversion_posterior_sd: str = "off"
    #: ``areas`` estimates it only for the scopes of declared ``inversion_areas``
    #: (``inversion_scopes.posterior_withheld``), ``all`` for every scope. A run over a whole
    #: licence (its flown blocks, tiles and targets) already holds 19 to 21 GB of the
    #: workstation's 31.7 GB, and the kept directions, one vector of the model's size each, do
    #: not fit beside it.
    inversion_posterior_scopes: str = "all"
    inversion_posterior_max_rank: int = 2000
    inversion_posterior_period_cells: int = 8
    inversion_posterior_check_cells: int = 16
    #: Write each 3-D scope's models (with their depth of investigation and any ensemble members),
    #: data residuals and metadata, and draw nothing from them: no body shells or their meshes,
    #: no voxel package or depth slices, no 3-D scene and no body figures. The models are all
    #: ``drilling.calculate`` reads; the renderings are what a reader inspects.
    inversion_models_only: bool = False
    #: Invert in square tiles of readings, each against its own coarsened copy of the global
    #: mesh, so the dense kernels fit in memory (see ``tiling.py``). ``None`` keeps one global
    #: operator over every reading.
    inversion_tile_size_m: float | None = None
    #: Ground under readings within this distance of a tile also refines that tile's mesh.
    inversion_tile_buffer_m: float = 100.0
    #: Invert the walking-magnetometer blocks beside the flown ones, each as its own scope. The
    #: sensor rides a staff, so its elevation is the terrain plus ``ground_sensor_height_m``
    #: rather than the handheld GPS altitude, whose metre-scale noise would put the sensor
    #: below ground on one reading and 5 m up on the next.
    invert_ground_survey: bool = True
    ground_sensor_height_m: float = 2.0
    #: How a walking reading's total field is screened (``ground.walking_field_range``).
    #: ``fixed``, the method of record, keeps readings within ``ground.FIXED_FIELD_RANGE_NT``
    #: wherever the survey lies; ``main_field`` keeps those within
    #: ``walking_field_range_half_width_nt`` of the IGRF-14 main field at the survey's middle,
    #: inside the GSM-19's operating range, so a survey where the main field is below 40,000 nT
    #: keeps its readings. ``main_field`` changes which readings a survey keeps (audit of
    #: 13cc647d, MAG-05); the owner's decision of 15 December 2026 kept it off, because it
    #: changes no current survey's readings (Mongolia lies mid-window) and its half-width has no
    #: better basis than the fixed window's.
    walking_field_range: str = "fixed"
    #: Judgement: the method of record's window reaches 20,000 nT either side of its middle.
    walking_field_range_half_width_nt: float = 20_000.0
    #: Upper bound on held-out lines in the leave-one-line-out gridding cross-validation; each
    #: held-out line costs one equivalent-source fit. 0 means every line.
    lolo_max_lines: int = 12
    #: Choose each block's equivalent-source depth and damping by how well they predict withheld
    #: tuning lines (``equivalent_sources.select_equivalent_source_parameters``), each candidate
    #: fitted on a window of ``equivalent_source_tuning_observation_limit`` reduced readings
    #: around a tuning line's middle, instead of the fixed depth of one line spacing and damping
    #: of one. The depths tried are the fixed depth times each of
    #: ``equivalent_source_depth_factors``, each with each of ``equivalent_source_dampings``:
    #: half the line spacing to four times it, and dampings over four orders of magnitude either
    #: side of one, the range Soler and Uieda (2021) cross-validate. Off by default: on
    #: Nudengiin Khar's walking block it chose a pair that predicted the withheld lines no better
    #: than the fixed one (skill 0.249 against 0.245 on the same 12 lines, 9 December 2026).
    equivalent_source_parameter_search: bool = False
    equivalent_source_depth_factors: tuple[float, ...] = (0.5, 1.0, 2.0, 4.0)
    equivalent_source_dampings: tuple[float, ...] = (0.01, 0.1, 1.0, 10.0, 100.0)
    equivalent_source_tuning_observation_limit: int = 1500
    #: Absolute isosurface cutoffs (SI effective susceptibility) drawn beside the percentile
    #: shells, so two surveys can be compared on the same thresholds.
    body_absolute_levels_si: tuple[float, ...] = (0.01, 0.02, 0.05)
    #: Euler deconvolution structural indices tried for independent depth estimates.
    euler_structural_indices: tuple[float, ...] = (1.0, 2.0, 3.0)
    euler_window_cells: int = 11
    #: Across-strike model sections drawn through the largest cores.
    section_count: int = 4
    #: Reduction to the pole is drawn whenever the field is steeper than this; below it the
    #: operator is unstable and the sheet is withheld rather than caveated.
    reduced_to_pole_min_inclination_deg: float = 45.0
    #: Build the geological model drawn in the 3-D scene and the geological sections. It is
    #: display support only: no inversion, body or drill calculation reads it.
    scene_geology: bool = True
    #: The geological map that model is built from, declared like the drill calculation's
    #: ``geology.map``: one map source (path, layer, code_column, name_column, age_tokens,
    #: optionally minimum_unit_area_ha and support_buffer_m) or an ordered list of them, each
    #: filling only where no earlier one has a polygon. Without it the largest registered polygon
    #: layer with a unit-code column is used, which can pick a coarser or less reliable map than
    #: the one intended.
    scene_geology_map: dict | list | None = None

    output_profile: str = OutputProfile.ESSENTIALS

    def __post_init__(self):
        OutputProfile(self.output_profile)
        try:
            dates = checked_base_record_dates(self.base_record_dates, self.base_record_dates_basis)
            columns = checked_table_columns(self.delivered_table_columns)
            set_aside = checked_not_acquisition(self.not_acquisition)
            acceptance = checked_provisional_decision_use(self.provisional_decision_use)
            flown_acceptance = checked_flown_decision_use(self.flown_decision_use)
            declared = {
                name: checked_acceptance(getattr(self, name), name)
                for name in (
                    "sensor_qaqc_acceptance",
                    "vertical_reference_acceptance",
                    "short_line_acceptance",
                )
            }
            heading = checked_measured_heading_compensation(self.measured_heading_compensation)
        except ValueError as exc:
            raise MagneticCampaignError(str(exc)) from exc
        object.__setattr__(self, "base_record_dates", dates)
        object.__setattr__(self, "delivered_table_columns", columns)
        object.__setattr__(self, "not_acquisition", set_aside)
        object.__setattr__(self, "provisional_decision_use", acceptance)
        object.__setattr__(self, "flown_decision_use", flown_acceptance)
        for name, value in declared.items():
            object.__setattr__(self, name, value)
        object.__setattr__(self, "measured_heading_compensation", heading)
        # A declaration sets the flag the checks read. The flag can still be set without one in
        # code, but not by an invocation or the processing standard (``NOT_PER_KIND``), so a run's
        # validation rests on the licence's dated declaration.
        if self.sensor_qaqc_acceptance is not None:
            object.__setattr__(self, "sensor_qaqc_validated", True)
        if self.vertical_reference_acceptance is not None:
            object.__setattr__(self, "vertical_reference_validated", True)
        if self.scene_geology_map is not None:
            from mining_pipeline.core.geology.drill_ensemble import map_sources

            try:
                map_sources(self.scene_geology_map)
            except ValueError as exc:
                raise MagneticCampaignError(
                    f"scene_geology_map is declared as geology.map is: {exc}"
                ) from exc
        if self.walking_field_range not in WALKING_FIELD_RANGES:
            raise MagneticCampaignError(
                f"walking_field_range must be one of {', '.join(WALKING_FIELD_RANGES)}"
            )
        if not (
            math.isfinite(self.walking_field_range_half_width_nt)
            and self.walking_field_range_half_width_nt > 0
        ):
            raise MagneticCampaignError(
                "the walking field range's half-width must be a positive number of nT"
            )
        if self.survey_selection not in {"production_lines", "all_valid"}:
            raise MagneticCampaignError(f"Unsupported survey selection: {self.survey_selection!r}")
        if not math.isfinite(self.minimum_terrain_clearance_m) or (
            self.minimum_terrain_clearance_m < 0
        ):
            raise MagneticCampaignError(
                "minimum terrain clearance must be a finite, non-negative height"
            )
        if (
            self.minimum_terrain_clearance_m > 0
            and not self.vertical_reference_validated
            and not self.terrain_clearance_basis.strip()
        ):
            raise MagneticCampaignError(
                "positive terrain clearance requires a validated vertical reference or an explicit clearance basis"
            )
        if self.map_support_distance_m is not None and (
            not math.isfinite(self.map_support_distance_m) or self.map_support_distance_m <= 0
        ):
            raise MagneticCampaignError("map support distance must be positive and finite")
        if self.grid_blanking_distance_m is not None and (
            not math.isfinite(self.grid_blanking_distance_m) or self.grid_blanking_distance_m <= 0
        ):
            raise MagneticCampaignError("grid blanking distance must be positive and finite")
        if (
            not math.isfinite(self.crossover_height_tolerance_m)
            or self.crossover_height_tolerance_m < 0
        ):
            raise MagneticCampaignError(
                "crossover height tolerance must be a finite, non-negative height"
            )
        for name in ("overlap_tie_radius_m", "microlevel_limit_nt", "microlevel_convergence_nt"):
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, Real)
                or not math.isfinite(value)
                or value <= 0
            ):
                raise MagneticCampaignError(f"{name} must be positive and finite")
        for name in (
            "overlap_tie_min_line_pairs",
            "overlap_tie_min_reading_pairs",
            "microlevel_max_passes",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, Integral) or value < 1:
                raise MagneticCampaignError(f"{name} must be a positive integer")
        for name in ("microlevel_untied_lines", "microlevel_all_lines", "inversion_models_only"):
            if not isinstance(getattr(self, name), bool):
                raise MagneticCampaignError(f"{name} must be boolean")
        if (
            isinstance(self.max_inversion_observations, bool)
            or not isinstance(self.max_inversion_observations, Integral)
            or self.max_inversion_observations < 40
        ):
            raise MagneticCampaignError(
                "max_inversion_observations must be an integer allowing at least 40 observations"
            )
        if self.inversion_sensitivity_memory_gib is not None and not (
            not isinstance(self.inversion_sensitivity_memory_gib, bool)
            and isinstance(self.inversion_sensitivity_memory_gib, Real)
            and math.isfinite(self.inversion_sensitivity_memory_gib)
            and self.inversion_sensitivity_memory_gib > 0
        ):
            raise MagneticCampaignError("the sensitivity memory budget must be positive and finite")
        if self.inversion_ensemble_workers != "auto" and (
            isinstance(self.inversion_ensemble_workers, bool)
            or not isinstance(self.inversion_ensemble_workers, Integral)
            or self.inversion_ensemble_workers <= 0
        ):
            raise MagneticCampaignError(
                "inversion_ensemble_workers must be a positive integer or auto"
            )
        for name in (
            "inversion_blas_threads",
            "inversion_scalar_cg_max_iterations",
            "inversion_vector_cg_max_iterations",
            "inversion_line_search_max_iterations",
            "inversion_validation_batch_size",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, Integral) or value <= 0:
                raise MagneticCampaignError(f"{name} must be a positive integer")
        if self.inversion_numba_threads is not None and (
            isinstance(self.inversion_numba_threads, bool)
            or not isinstance(self.inversion_numba_threads, Integral)
            or self.inversion_numba_threads <= 0
        ):
            raise MagneticCampaignError("inversion_numba_threads must be a positive integer")
        for name in (
            "inversion_cg_relative_tolerance",
            "inversion_gradient_tolerance",
            "inversion_function_tolerance",
            "inversion_step_tolerance",
        ):
            value = getattr(self, name)
            if value is None and name != "inversion_cg_relative_tolerance":
                continue
            if (
                isinstance(value, bool)
                or not isinstance(value, Real)
                or not math.isfinite(value)
                or value <= 0
            ):
                raise MagneticCampaignError(f"{name} must be positive and finite")
        if self.inversion_sensitivity_storage not in {"auto", "ram", "disk", "forward_only"}:
            raise MagneticCampaignError("unsupported sensitivity storage mode")
        for name, optional in (("inversion_tile_size_m", True), ("inversion_tile_buffer_m", False)):
            value = getattr(self, name)
            if value is None and optional:
                continue
            if (
                isinstance(value, bool)
                or not isinstance(value, Real)
                or not math.isfinite(value)
                or value <= 0
            ):
                raise MagneticCampaignError(f"{name} must be positive and finite")
        if (
            self.inversion_sensitivity_storage == "disk"
            and not self.inversion_sensitivity_directory
        ):
            raise MagneticCampaignError("disk sensitivities require an explicit owned directory")
        if self.inversion_sensitivity_directory is not None:
            if (
                not isinstance(self.inversion_sensitivity_directory, (str, Path))
                or not str(self.inversion_sensitivity_directory).strip()
            ):
                raise MagneticCampaignError("sensitivity directory must be an explicit path")
            object.__setattr__(
                self, "inversion_sensitivity_directory", Path(self.inversion_sensitivity_directory)
            )
        reserve = self.inversion_sensitivity_disk_reserve_gib
        if (
            isinstance(reserve, bool)
            or not isinstance(reserve, Real)
            or not math.isfinite(reserve)
            or reserve < 0
        ):
            raise MagneticCampaignError(
                "the sensitivity disk reserve must be finite and non-negative"
            )
        if not isinstance(self.inversion_validate_original_response, bool):
            raise MagneticCampaignError("inversion_validate_original_response must be boolean")
        if self.inversion_unplaceable_readings not in UNPLACEABLE_DISPOSITIONS:
            raise MagneticCampaignError(
                "inversion_unplaceable_readings must be one of "
                f"{', '.join(UNPLACEABLE_DISPOSITIONS)}"
            )
        if self.inversion_unplaceable_readings == "accepted" and not (
            isinstance(self.inversion_unplaceable_readings_basis, str)
            and self.inversion_unplaceable_readings_basis.strip()
        ):
            raise MagneticCampaignError(
                "accepted unplaceable readings need inversion_unplaceable_readings_basis, the "
                "review of the campaign's vertical reference that accepted them"
            )
        if self.inversion_unplaceable_observations not in UNPLACEABLE_OBSERVATION_DISPOSITIONS:
            raise MagneticCampaignError(
                "inversion_unplaceable_observations must be one of "
                f"{', '.join(UNPLACEABLE_OBSERVATION_DISPOSITIONS)}"
            )
        if self.inversion_unplaceable_observations == "omitted" and not (
            isinstance(self.inversion_unplaceable_observations_basis, str)
            and self.inversion_unplaceable_observations_basis.strip()
        ):
            raise MagneticCampaignError(
                "omitted unplaceable observations need inversion_unplaceable_observations_basis, "
                "the decision that left them out"
            )
        self._check_bin_operator()
        if self.doi_method not in DOI_METHODS:
            raise MagneticCampaignError(f"doi_method must be one of {', '.join(DOI_METHODS)}")
        if (
            isinstance(self.doi_threshold, bool)
            or not isinstance(self.doi_threshold, Real)
            or not 0 < self.doi_threshold < 1
        ):
            raise MagneticCampaignError("doi_threshold must be between zero and one")
        try:
            validate_sensitivity_doi(self.doi_sensitivity_mode, self.doi_sensitivity_cutoff)
        except (TypeError, ValueError) as exc:
            raise MagneticCampaignError(str(exc)) from exc
        self._check_standard_settings()

    def _check_bin_operator(self) -> None:
        if self.inversion_bin_operator not in BIN_OPERATORS:
            raise MagneticCampaignError(
                f"inversion_bin_operator must be one of {', '.join(BIN_OPERATORS)}"
            )
        if self.inversion_bin_operator == "centre":
            return
        if self.inversion_observation_selection != "block":
            raise MagneticCampaignError(
                "a pooled bin operator pools block-averaged bins, so it needs "
                "inversion_observation_selection block"
            )
        if self.continues_readings:
            raise MagneticCampaignError(
                "a continued bin is the field continued to the bin's own position, not the mean "
                "of its readings' responses, so it cannot be pooled"
            )
        if self.inversion_unplaceable_readings == "accepted":
            raise MagneticCampaignError(
                "a pooled fit evaluates each reading where it was taken, so it cannot accept a "
                "reading the placement rule refuses: declare the bins holding such readings "
                "omitted (inversion_unplaceable_observations) or correct the heights"
            )

    def _check_standard_settings(self) -> None:
        """The checks of the settings a licence standard declares: misfit, fit band, bounds,
        error model, areas, data level, DOI basis, base station and the per-kind overlays."""

        def positive(name: str, *, optional: bool = False, zero: bool = False) -> None:
            value = getattr(self, name)
            if value is None and optional:
                return
            if (
                isinstance(value, bool)
                or not isinstance(value, Real)
                or not math.isfinite(value)
                or value < 0
                or (value == 0 and not zero)
            ):
                raise MagneticCampaignError(f"{name} must be positive and finite")

        for name, least in (("inversion_max_iterations", 1), ("inversion_irls_iterations", 0)):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, Integral) or value < least:
                raise MagneticCampaignError(f"{name} must be an integer of at least {least}")
        if self.inversion_data_loss not in DATA_LOSSES:
            raise MagneticCampaignError(f"inversion_data_loss must be one of {DATA_LOSSES}")
        for name in ("inversion_huber_threshold", "inversion_maximum_nrms"):
            positive(name)
        positive("inversion_minimum_nrms", zero=True)
        if self.inversion_minimum_nrms >= self.inversion_maximum_nrms:
            raise MagneticCampaignError(
                "inversion_minimum_nrms must lie below inversion_maximum_nrms"
            )
        for name in ("inversion_padding_m", "inversion_position_error_m"):
            positive(name, optional=True, zero=name == "inversion_position_error_m")
        for name in (
            "inversion_regularization_scale_horizontal",
            "inversion_regularization_scale_vertical",
            "inversion_regularization_horizontal_line_spacings",
            "inversion_continuation_height_m",
            "inversion_continuation_line_spacings",
            "inversion_surface_cell_m",
        ):
            positive(name, optional=True)
        positive("inversion_regularization_scale")
        for first, second in (
            (
                "inversion_regularization_scale_horizontal",
                "inversion_regularization_horizontal_line_spacings",
            ),
            ("inversion_continuation_height_m", "inversion_continuation_line_spacings"),
        ):
            if getattr(self, first) is not None and getattr(self, second) is not None:
                raise MagneticCampaignError(f"set {first} or {second}, not both")
        if self.continues_readings and self.inversion_observation_selection != "block":
            raise MagneticCampaignError(
                "readings are continued upward bin by bin, so continuation needs "
                "inversion_observation_selection block"
            )
        if self.continues_readings and self.inversion_validate_original_response:
            raise MagneticCampaignError(
                "the original-response check compares a model with the readings it was fitted "
                "to, and a fit to continued readings was fitted to none of them"
            )
        positive("inversion_area_margin_m", zero=True)
        positive("inversion_mvi_amplitude_upper_si")
        bounds = tuple(self.inversion_susceptibility_bounds_si)
        if not (
            len(bounds) == 2
            and all(isinstance(v, Real) and not isinstance(v, bool) for v in bounds)
            and all(math.isfinite(v) for v in bounds)
            and bounds[0] < bounds[1]
        ):
            raise MagneticCampaignError(
                "inversion_susceptibility_bounds_si must be two finite values, lower first"
            )
        object.__setattr__(self, "inversion_susceptibility_bounds_si", tuple(map(float, bounds)))
        for name in ("inversion_position_error_estimate", "base_station_fixed"):
            if not isinstance(getattr(self, name), bool):
                raise MagneticCampaignError(f"{name} must be boolean")
        if self.inversion_posterior_sd not in POSTERIOR_SD_MODELS:
            raise MagneticCampaignError(
                f"inversion_posterior_sd must be one of {', '.join(POSTERIOR_SD_MODELS)}"
            )
        if self.inversion_posterior_scopes not in POSTERIOR_SCOPES:
            raise MagneticCampaignError(
                f"inversion_posterior_scopes must be one of {', '.join(POSTERIOR_SCOPES)}"
            )
        for name, least in (
            ("inversion_posterior_max_rank", 1),
            ("inversion_posterior_period_cells", 2),
            ("inversion_posterior_check_cells", 0),
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, Integral) or value < least:
                raise MagneticCampaignError(f"{name} must be an integer of at least {least}")
        if self.inversion_data_reference not in DATA_REFERENCES:
            raise MagneticCampaignError(
                f"inversion_data_reference must be one of {', '.join(DATA_REFERENCES)}"
            )
        if self.doi_basis not in DOI_BASES:
            raise MagneticCampaignError(f"doi_basis must be one of {', '.join(DOI_BASES)}")
        if self.base_station_datum_nt is not None:
            positive("base_station_datum_nt")
            if not self.base_station_fixed:
                raise MagneticCampaignError("a base station datum is declared for a fixed station")
        if self.base_station_fixed and not str(self.base_station_basis).strip():
            raise MagneticCampaignError("a fixed base station needs its base_station_basis")
        exceptions = dict(self.standard_exceptions or {})
        if any(not (isinstance(v, str) and v.strip()) for v in exceptions.values()):
            raise MagneticCampaignError("every standard exception needs its reason")
        object.__setattr__(self, "standard_exceptions", dict(sorted(exceptions.items())))
        if self.survey_kind not in ("", *SURVEY_KINDS):
            raise MagneticCampaignError(f"survey_kind must be one of {SURVEY_KINDS}")
        for kind in SURVEY_KINDS:
            overlay = dict(getattr(self, f"{kind}_settings") or {})
            refused = sorted(set(overlay) & NOT_PER_KIND) + sorted(
                set(overlay) - {f.name for f in fields(self)}
            )
            if refused:
                raise MagneticCampaignError(f"{kind}_settings cannot set {', '.join(refused)}")
            object.__setattr__(self, f"{kind}_settings", dict(sorted(overlay.items())))
        if self.ground_settings or self.airborne_settings:
            for kind in SURVEY_KINDS:
                self.for_kind(kind)

    def for_kind(self, kind: str) -> CampaignSettings:
        """These settings as the ``kind`` (``ground`` or ``airborne``) blocks use them: the
        kind's overlay laid over the campaign's own values. The result holds no overlays, so
        laying out the other kind always starts again from the campaign's values."""

        if kind not in SURVEY_KINDS:
            raise MagneticCampaignError(f"survey kind must be one of {SURVEY_KINDS}")
        overlay = dict(getattr(self, f"{kind}_settings") or {})
        return replace(self, ground_settings=(), airborne_settings=(), survey_kind=kind, **overlay)

    @property
    def continues_readings(self) -> bool:
        """Whether a fit replaces its readings by the field continued upward from them."""

        return (
            self.inversion_continuation_height_m is not None
            or self.inversion_continuation_line_spacings is not None
        )

    @property
    def reference_pair_requested(self) -> bool:
        return self.doi_method == "both" or (
            self.doi_method == "reference_pair" and bool(self.depth_of_investigation)
        )

    def to_dict(self):
        document = {
            key: list(value) if isinstance(value, tuple) else value
            for key, value in asdict(self).items()
        }
        if self.inversion_sensitivity_directory is not None:
            document["inversion_sensitivity_directory"] = str(self.inversion_sensitivity_directory)
        # Recorded only where declared, so that a licence declaring no file records the same
        # settings, and compares equal to runs made before the declaration could be made.
        if not self.not_acquisition:
            del document["not_acquisition"]
        return document


@dataclass(frozen=True)
class CampaignInputs:
    root: Path
    survey: tuple[Path, ...]
    base: tuple[Path, ...] = ()
    vendor_compensation: tuple[Path, ...] = ()
    navigation: tuple[Path, ...] = ()
    ground_survey: tuple[Path, ...] = ()
    reports: tuple[Path, ...] = ()
    #: Every file under the campaign folders that is read as nothing, with the reason.
    not_read: tuple[tuple[Path, str], ...] = ()
    #: Every folder searched; ``root`` is the first of them. Files whose bytes repeat
    #: across roots are kept once and listed here.
    roots: tuple[Path, ...] = ()
    duplicates: tuple[Path, ...] = ()
    point_survey: tuple[Path, ...] = ()

    @property
    def ignored(self) -> tuple[Path, ...]:
        return tuple(path for path, _ in self.not_read)

    @property
    def consumed(self) -> tuple[Path, ...]:
        return (
            self.survey
            + self.base
            + self.vendor_compensation
            + self.navigation
            + self.ground_survey
            + self.reports
            + self.point_survey
        )


@dataclass(frozen=True)
class ExportSet:
    source: Path
    source_sha256: str
    converter_sha256: str
    cache_dir: Path
    csv_10hz: Path
    parquet_100hz: Path
    parquet_1000hz: Path
    metadata: Path


@dataclass
class ProcessingState:
    stage: CampaignStage = CampaignStage.RAW
    status: CampaignStatus = CampaignStatus.PROVISIONAL_NON_SCORING
    checks: dict[str, bool] = field(default_factory=dict)
    metrics: dict[str, float | int | str | bool | None] = field(default_factory=dict)
    gaps: list[str] = field(default_factory=list)
    #: QA comparisons recorded beside the processing, by the campaign manifest key each is written
    #: under; each gives its manifest section (``manifest()``) and its QA/QC workbook sheets
    #: (``sheets()``), as ``delivered_diurnal.DiurnalComparison`` does. They change no product.
    comparisons: dict[str, Any] = field(default_factory=dict)

    def advance(self, stage: CampaignStage, *, check: str | None = None) -> None:
        if list(CampaignStage).index(stage) < list(CampaignStage).index(self.stage):
            raise MagneticCampaignError(
                f"cannot move campaign backward from {self.stage} to {stage}"
            )
        self.stage = stage
        if check:
            self.checks[check] = True


@dataclass(frozen=True)
class CampaignResult:
    output_dir: Path
    status: CampaignStatus
    stage: CampaignStage
    source_files: tuple[Path, ...]
    outputs: tuple[Path, ...]
    geopackage: Path
    rasters: tuple[Path, ...]
    qgis_project: Path
    manifest: Path
    cache_artifacts: tuple[ExportSet, ...]
    production_line_count: int
    observation_count_10hz: int
    target_coverage: dict[str, bool]
    inversion_outputs: tuple[Path, ...] = ()
    metrics: dict[str, Any] = field(default_factory=dict)
    gaps: tuple[str, ...] = ()
    ground_line_count: int = 0
    ground_observation_count: int = 0
    target_coverage_evidence: dict[str, dict[str, float | str | bool]] = field(default_factory=dict)
