"""Grids of levelled gamma-ray values: ordinary kriging per survey block and quantity, merged.

Gamma rays are not a potential field, so the magnetic equivalent sources do not apply; each
block is kriged from the accepted records on its own lines (``core/geostatistics.krige``). A
record's reported counting variance is random counting noise plus a floor ``b`` that does not
shrink with counts (``OperatorFit.variance_floor``). Consecutive readings of a line show how much
of the floor changes from reading to reading (``noise.consecutive_excess``): each record's
random error is its random counting variance plus that excess, and only what of ``b`` the
excess leaves (``noise.shared_floor``) is carried as an error every record shares. The random
error is each record's measurement-error variance in the kriging system and the floor of the
variogram's nugget (``fit_variogram``'s ``nugget_floor``): the nugget of raw records holds that
noise, which the error variance already carries, and counting it twice would smooth the grid
twice. The kriged surface is the noise-free signal (the nugget filtered).

Each cell carries these uncertainties beside the estimate:
- ``kriging_sigma``: the model's uncertainty of the signal there, short-range geology and the
  records' random counting errors included;
- ``counting_sigma``: that random counting part alone, carried through the kriging weights,
  for reference; it is inside ``kriging_sigma``, not beside it;
- ``level_sigma``: the flights' level errors carried through the kriging weights, shared by the
  records of a flight and correlated between flights that were levelled together (the levelling
  report's offset covariance). A record kept at its level as flown, or every record of a
  quantity that is not levelled, carries a level error of its flight's own, with the spread of
  flight levels (``as_flown_spread``): omega's estimate, or the upper end of its 68% interval
  (about one sigma) where the estimate is zero, the same basis for every quantity. Where flight
  levels cannot be identified the layer is missing, with the reason;
- ``floor_sigma``: what of the counting-sigma floor the excess leaves (``noise.shared_floor``),
  shared by every record, carried through the weights;
- ``total_sigma``: the root of the sum of the squares of ``kriging_sigma``, ``level_sigma`` and
  ``floor_sigma``, which are separate errors; missing where ``level_sigma`` is. It is cautious: the
  variogram of values that are partly unlevelled already holds some of the level variance, and
  the level sigma adds it again. Leaving lines out measures how cautious
  (``rms_error_over_total_sigma``). It is the uncertainty of an absolute value;
- ``anomaly_sigma``: ``kriging_sigma`` and ``level_sigma`` combined, without the floor; missing
  where ``level_sigma`` is. The shared floor is one error common to every record of a block, so
  it moves the whole block's surface together and cancels when one place is compared with
  another. This is the uncertainty that judges whether a place stands out from its
  surroundings.
The height coefficient's uncertainty and the calibration's are common to the whole survey and
stay in the corrections ledger, not in the grids.

A block's cells reach as far from its lines as each line's blanking distance
(``survey_lines.assign_blanking``) and no further than the licence boundary. Where the reaches of
blocks overlap, the block with the smaller measured line spacing, the finer of them, takes the
whole overlap, one choice for every quantity: the only seam lies at the overlap's edge, and a
ratio of two grids never mixes blocks. Choosing per cell, by the nearest line, switched block
along every line and corrugated the grid. Each block's grid is judged by leaving one line out at
a time (``geostatistics.cross_validate`` with groups). Dense kriging holds a few square matrices
of a block's record count, so a block with more than ``grid_max_block_records`` records is
skipped with the reason and the memory it would need, and its reach is left to other blocks.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely

from mining_pipeline.core import geostatistics, survey_lines
from mining_pipeline.core.radiometrics import noise
from mining_pipeline.core.radiometrics.contracts import RadiometricSettings

#: Gridded quantity -> (levelled record column, unit).
GRIDDED = {
    "k_pct": ("k_pct_levelled", "%"),
    "eu_ppm": ("eu_ppm_levelled", "ppm"),
    "eth_ppm": ("eth_ppm_levelled", "ppm"),
    "tc_cps": ("tc_cps_at_reference_levelled", "cps"),
}
#: Gridded quantity -> its quantity in the levelling report.
LEVELLING = {"k_pct": "k", "eu_ppm": "eu", "eth_ppm": "eth", "tc_cps": "tc"}
LAYERS = (
    "estimate",
    "kriging_sigma",
    "counting_sigma",
    "level_sigma",
    "floor_sigma",
    "total_sigma",
    "anomaly_sigma",
)
#: The unlevelled columns ratios are formed from: a ratio needs both its values treated alike,
#: and with one levelled and the other not it would carry the levelled one's flight offsets.
UNLEVELLED = {"k_pct": "k_pct", "eu_ppm": "eu_ppm", "eth_ppm": "eth_ppm"}
#: Ratio -> (numerator, denominator, unit), from the unlevelled grids.
RATIOS = {
    "k_eth_ratio": ("k_pct", "eth_ppm", "%/ppm"),
    "eu_eth_ratio": ("eu_ppm", "eth_ppm", "ppm/ppm"),
    "eu_k_ratio": ("eu_ppm", "k_pct", "ppm/%"),
}
#: Targets kriged at once; bounds the memory of the record-by-target covariance.
_BATCH = 2000
#: Peak bytes per squared record in a block: kriging peaked at 51.4 and leave-one-line-out at 41.0
#: on 3,000 synthetic records, one after the other. States what a refused block needs.
PEAK_BYTES_PER_SQUARED_RECORD = 52.0


@dataclass(frozen=True)
class Frame:
    """A north-up grid: west and north edges, square cells, columns and rows."""

    west: float
    north: float
    cell_m: float
    columns: int
    rows: int

    def centres(self) -> tuple[np.ndarray, np.ndarray]:
        """Cell-centre eastings and northings, row 0 at the north."""

        x = self.west + (np.arange(self.columns) + 0.5) * self.cell_m
        y = self.north - (np.arange(self.rows) + 0.5) * self.cell_m
        return np.meshgrid(x, y)

    def transform(self):
        from rasterio.transform import from_origin

        return from_origin(self.west, self.north, self.cell_m, self.cell_m)


@dataclass
class Grids:
    frame: Frame
    #: Quantity -> layer (``LAYERS``) -> array, north row first.
    layers: dict[str, dict[str, np.ndarray]]
    coverage: gpd.GeoDataFrame
    #: The block each cell was kriged from ("" outside every block), one for all quantities.
    owner: np.ndarray
    #: Block -> its gridding report, or why it was not gridded.
    blocks: dict[str, dict] = field(default_factory=dict)


def coverage(lines, boundary, settings: RadiometricSettings) -> tuple[gpd.GeoDataFrame, dict]:
    """Each griddable block's cells' reach: its lines buffered by their blanking distances.

    A block needs ``grid_min_production_lines`` production lines; one with fewer is reported,
    not gridded. The reach is clipped to the licence boundary when one is bound.
    """

    blanked, blanking = survey_lines.assign_blanking(
        lines,
        configured_m=settings.grid_blanking_distance_m,
        floor_m=settings.grid_blanking_floor_m,
    )
    area = shapely.union_all(boundary.geometry.to_numpy()) if boundary is not None else None
    rows, skipped = [], {}
    for block_id, part in blanked.groupby("block_id", sort=True):
        production = int((part.line_role == "production").sum())
        if production < settings.grid_min_production_lines:
            skipped[str(block_id)] = {
                "gridded": False,
                "reason": f"{production} production lines, fewer than "
                f"{settings.grid_min_production_lines}",
            }
            continue
        reach = shapely.union_all(
            [
                geometry.buffer(float(distance))
                for geometry, distance in zip(part.geometry, part.blanking_distance_m, strict=True)
            ]
        )
        if area is not None:
            reach = reach.intersection(area)
        if reach.is_empty:
            skipped[str(block_id)] = {"gridded": False, "reason": "no cell inside the licence"}
            continue
        record = blanking.get(str(block_id), {})
        rows.append(
            {
                "block_id": str(block_id),
                "production_lines": production,
                "line_spacing_m": float(record.get("line_spacing_m", math.nan)),
                "blanking_distance_m": float(part.blanking_distance_m.max()),
                "geometry": reach,
            }
        )
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        rows,
        columns=[
            "block_id",
            "production_lines",
            "line_spacing_m",
            "blanking_distance_m",
            "geometry",
        ],
        geometry="geometry",
        crs=lines.crs,
    )
    return frame, skipped


def frame_for(reach: gpd.GeoDataFrame, cell_m: float) -> Frame:
    """The grid holding every block's reach, its edges on multiples of the cell size."""

    west, south, east, north = reach.total_bounds
    west, south = math.floor(west / cell_m) * cell_m, math.floor(south / cell_m) * cell_m
    east, north = math.ceil(east / cell_m) * cell_m, math.ceil(north / cell_m) * cell_m
    return Frame(
        west,
        north,
        cell_m,
        int(round((east - west) / cell_m)),
        int(round((north - south) / cell_m)),
    )


CELL_RULE = (
    "where block reaches overlap, the block with the smaller measured line spacing takes the "
    "whole overlap, for every quantity"
)


def cell_owners(reach: gpd.GeoDataFrame, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Each cell's block (``CELL_RULE``): the finer block first, so an overlap has one seam."""

    owner = np.full(x.shape, "", dtype=object)
    ordered = reach.assign(order=reach.line_spacing_m.fillna(np.inf)).sort_values(
        ["order", "block_id"]
    )
    for row in ordered.itertuples():
        owner[shapely.contains_xy(row.geometry, x, y) & (owner == "")] = row.block_id
    return owner


def fit_model(xy, values, random_variance, settings: RadiometricSettings, rng):
    """The block's covariance model for a quantity, the records' random error below its nugget.

    The fitted nugget is held at or above the records' mean random error variance, their random
    counting variance and the consecutive readings' excess (``fit_variogram``'s
    ``nugget_floor``), and the model keeps what lies above it.
    """

    picked = rng.choice(
        len(values), min(len(values), settings.variogram_max_records), replace=False
    )
    experimental = geostatistics.experimental_variogram(
        xy[picked],
        values[picked],
        lag_m=settings.variogram_lag_m,
        max_distance_m=settings.variogram_max_distance_m,
    )
    floor = float(np.mean(random_variance))
    fitted = geostatistics.fit_variogram(experimental, kind="spherical", nugget_floor=floor)
    model = geostatistics.CovarianceModel(
        "spherical", fitted.sill, fitted.range_m, max(fitted.nugget - floor, 0.0)
    )
    return model, {
        "kind": "spherical",
        "sill": fitted.sill,
        "range_m": fitted.range_m,
        "nugget_fitted": fitted.nugget,
        "mean_random_error_variance": floor,
        "nugget_floor_binds": bool(fitted.nugget <= floor * (1 + 1e-6) + 1e-12),
        "nugget": model.nugget,
        "variogram_records": len(picked),
        "variogram_lags": len(experimental),
    }


#: A likelihood ratio for omega = 0 below this is rounding, not evidence of flight levels (eU's
#: omega on Artsat came out at 7e-8, with a ratio of 2e-9).
ZERO_ESTIMATE_RATIO = 1e-6


def as_flown_spread(entry: dict) -> tuple[float | None, str]:
    """The level uncertainty of a flight kept at its level as flown, and its basis.

    Omega's estimate where it is above zero, otherwise the upper end of omega's 68% interval
    (about one sigma), since the estimate can be zero without the levels being known. The
    optimiser stops just short of a zero estimate, so an estimate whose likelihood ratio against
    zero is below ``ZERO_ESTIMATE_RATIO`` counts as zero. The same basis serves a levelled
    quantity and one that is not levelled. None where flight levels cannot be identified.
    """

    omega = entry.get("omega")
    ratio = entry.get("likelihood_ratio_omega_zero")
    if omega and (ratio is None or ratio >= ZERO_ESTIMATE_RATIO):
        return float(omega), "omega, the fitted spread of flight levels"
    interval = entry.get("omega_interval_68") or (None, None)
    if interval[1] is None:
        return None, "flight levels not identifiable, so their uncertainty is unknown"
    return float(interval[1]), "the upper end of omega's 68% interval, omega's estimate being zero"


def level_errors(part: pd.DataFrame, quantity: str, column: str, entry: dict):
    """Each record's coefficient on its flight's level error, its group, and the groups' covariance.

    Returns ``(coefficient, groups, covariance)`` or, where flight levels cannot be identified, a
    reason. On the log scale a level error moves a value in proportion to it, so the coefficient
    is the value; on the additive scale it is one.
    """

    name = LEVELLING[quantity]
    values = part[column].to_numpy(dtype=float)
    coefficient = values if entry.get("scale", "log") == "log" else np.ones(len(part))
    flights = part.recording.astype(str).to_numpy()
    applied = bool(entry.get("applied"))
    spread, spread_basis = as_flown_spread(entry)
    if spread is None:
        return spread_basis
    if applied:
        tied = (part[f"level_status_{name}"] == "levelled").to_numpy()
        basis = (
            "offset covariance of the flights levelled together; levels kept as flown: "
            + spread_basis
        )
    else:
        tied = np.zeros(len(part), dtype=bool)
        basis = "not levelled, per flight: " + spread_basis
    groups = np.where(tied, flights, np.char.add(flights.astype(str), "|as flown"))
    labels = sorted(set(groups))
    covariance = pd.DataFrame(0.0, index=labels, columns=labels)
    if applied and entry.get("offset_covariance"):
        fitted = pd.DataFrame(
            entry["offset_covariance"]["matrix"],
            index=entry["offset_covariance"]["flights"],
            columns=entry["offset_covariance"]["flights"],
        )
        own = [label for label in labels if label in fitted.index]
        covariance.loc[own, own] = fitted.loc[own, own].to_numpy()
    for label in labels:
        if label.endswith("|as flown"):
            covariance.loc[label, label] = spread**2
    return coefficient, groups, covariance, basis


def _validation(xy, values, random_variance, lines_of, model, other_sigma) -> dict:
    """Leave-one-line-out errors against the kriging sigma and against the total sigma.

    ``other_sigma`` is each record's level and floor sigma, which the total adds to the kriging
    variance of a left-out reading.
    """

    table = geostatistics.cross_validate(
        xy, values, model, groups=lines_of, error_variance=random_variance
    )
    standardised = table.standardised_error.to_numpy(dtype=float)
    error = table.error.to_numpy(dtype=float)
    total = np.sqrt(table.kriging_variance.to_numpy(dtype=float) + other_sigma**2)
    return {
        "rms_error_over_total_sigma": survey_lines.rms(error / total)
        if np.isfinite(total).all()
        else None,
        "method": "leave one line out",
        "lines": int(len(np.unique(lines_of))),
        "mean_error": float(np.mean(error)),
        "rms_error": survey_lines.rms(error),
        "rms_error_relative_to_mean": survey_lines.rms(error) / float(np.mean(values)),
        "rms_standardised_error": survey_lines.rms(standardised),
    }


#: The fewest lines of the first block over which block agreement is given an interval.
AGREEMENT_MIN_LINES = 3


def block_agreement(records: pd.DataFrame, lines, settings: RadiometricSettings) -> list[dict]:
    """How each pair of blocks agrees on the ground they share.

    Each accepted record of one block is paired with the nearest accepted record of the other
    within ``block_agreement_distance_m``. Per quantity the median ratio of the first block's
    levelled value to the second's is reported with a 95% bootstrap interval over the first
    block's lines (records along a line are not independent; with fewer than
    ``AGREEMENT_MIN_LINES`` lines there is no interval, as resampling one line only repeats it),
    and the median difference of
    their equivalent clearances, since a height-normalisation bias would show as a ratio that
    follows it. Days flown apart are not tied by crossovers, so this is the only evidence that
    blocks flown on different days share a level.
    """

    from scipy.spatial import KDTree

    block_of = dict(zip(lines.line_id, lines.block_id, strict=True))
    accepted = records[records.accepted.astype(bool) & np.isfinite(records.x)]
    accepted = accepted.assign(block_id=accepted.line_id.map(block_of)).dropna(subset=["block_id"])
    names = sorted(accepted.block_id.unique())
    rng = np.random.default_rng(settings.seed)
    out = []
    for index, first in enumerate(names):
        for second in names[index + 1 :]:
            a = accepted[accepted.block_id == first]
            b = accepted[accepted.block_id == second]
            distance, nearest = KDTree(b[["x", "y"]].to_numpy()).query(
                a[["x", "y"]].to_numpy(), distance_upper_bound=settings.block_agreement_distance_m
            )
            paired = np.isfinite(distance)
            if paired.sum() < 10:
                continue
            pa, pb = a[paired], b.iloc[nearest[paired]]
            lines_of = pa.line_id.to_numpy()
            unique = np.unique(lines_of)
            members = {line: np.flatnonzero(lines_of == line) for line in unique}
            record = {
                "blocks": [first, second],
                "pairs": int(paired.sum()),
                "lines": len(unique),
                "median_clearance_difference_m": float(
                    np.median(
                        pa.equivalent_clearance_m.to_numpy() - pb.equivalent_clearance_m.to_numpy()
                    )
                )
                if "equivalent_clearance_m" in pa
                else None,
                "quantities": {},
            }
            for quantity, (column, _unit) in GRIDDED.items():
                with np.errstate(divide="ignore", invalid="ignore"):
                    log_ratio = np.log(
                        pa[column].to_numpy(dtype=float) / pb[column].to_numpy(dtype=float)
                    )
                usable = np.isfinite(log_ratio)
                if usable.sum() < 10:
                    continue
                draws = []
                for _ in range(
                    settings.bootstrap_samples if len(unique) >= AGREEMENT_MIN_LINES else 0
                ):
                    pick = np.concatenate(
                        [members[line] for line in rng.choice(unique, len(unique))]
                    )
                    pick = pick[usable[pick]]
                    if pick.size:
                        draws.append(float(np.exp(np.median(log_ratio[pick]))))
                record["quantities"][quantity] = {
                    "median_ratio": float(np.exp(np.median(log_ratio[usable]))),
                    "interval_95": [
                        float(np.percentile(draws, 2.5)),
                        float(np.percentile(draws, 97.5)),
                    ]
                    if draws
                    else None,
                }
            out.append(record)
    return out


def unlevelled_inputs(records: pd.DataFrame) -> dict[str, tuple[str, str]]:
    """The unlevelled ratio inputs that differ from their levelled grids, to be kriged too.

    Where a quantity is not levelled its levelled grid is the unlevelled one, so only a
    levelled quantity needs a second grid (``<quantity>_unlevelled``) for the ratios.
    """

    out = {}
    for quantity, column in UNLEVELLED.items():
        levelled = GRIDDED[quantity][0]
        if not np.array_equal(
            records[column].to_numpy(dtype=float),
            records[levelled].to_numpy(dtype=float),
            equal_nan=True,
        ):
            out[f"{quantity}_unlevelled"] = (column, GRIDDED[quantity][1])
    return out


def unlevelled_layers(grids: Grids, quantity: str) -> dict[str, np.ndarray]:
    """A quantity's unlevelled grid: its ``<quantity>_unlevelled`` grid where it was levelled,
    its own grid where it was not (``unlevelled_inputs``)."""

    return grids.layers.get(f"{quantity}_unlevelled", grids.layers[quantity])


def counting_cross_variance(parts, correlation) -> np.ndarray | float:
    """The cross terms the nuclides' correlated counting errors add to the relative variance of
    a product of powers of grids, ``Q = prod X_i^p_i``: by the delta method
    ``(sigma_Q/Q)^2 = sum p_i^2 r_i^2 + 2 sum_{i<j} p_i p_j rho_ij c_i c_j``, ``r_i`` each grid's
    relative kriging sigma and ``c_i`` its relative counting sigma (``counting_sigma``, the part
    of ``kriging_sigma`` the records' counting errors make). This returns the second sum, 0
    where ``correlation`` is None (the errors taken as independent).

    ``parts`` are ``(quantity, layers, power)``; ``correlation`` maps ``"a/b"`` (either order)
    to the records' counting correlation of ``a`` and ``b``
    (``RadiometricSettings.ratio_counting_correlation``), and a pair the product needs must be
    in it. Each grid is kriged with its own weights, so ``rho c_A c_B`` is the covariance of the
    two counting parts only where the weights and the records' sigma ratio agree; otherwise it
    bounds that covariance in size (Cauchy-Schwarz), which makes a negative correlation widen
    a ratio's sigma by at most this much.
    """

    if correlation is None:
        return 0.0
    total: np.ndarray | float = 0.0
    for first in range(len(parts)):
        for second in range(first + 1, len(parts)):
            (a, top, p), (b, bottom, q) = parts[first], parts[second]
            rho = correlation.get(f"{a}/{b}", correlation.get(f"{b}/{a}"))
            if rho is None:
                raise ValueError(f"the counting correlation of {a}/{b} is not declared")
            with np.errstate(divide="ignore", invalid="ignore"):
                shares = (top["counting_sigma"] / top["estimate"]) * (
                    bottom["counting_sigma"] / bottom["estimate"]
                )
            total = total + 2.0 * p * q * float(rho) * shares
    return total


def ratios(grids: Grids, counting_correlation=None) -> dict[str, dict[str, np.ndarray]]:
    """Each ratio's estimate and relative sigma, from the unlevelled grids.

    Both grids come from the same block at every cell (``Grids.owner``). The relative sigma
    combines the two grids' relative kriging sigmas as if independent, for comparing one place
    with another as ``anomaly_sigma`` does for a quantity. The counting floors are left out: each
    is one error shared by a block's records, so it scales the block's whole ratio surface and
    cancels between places. The level sigmas are left out too, because a level factor shared by
    a flight's quantities cancels in the ratio. The onboard analysis correlates the nuclides'
    counting errors (on the 2026 Artsat survey U with Th about -0.65 and K with U -0.41), which
    widens eU/eTh and eU/K beyond it: with ``counting_correlation`` declared
    (``RadiometricSettings.ratio_counting_correlation``) the sigma carries it
    (:func:`counting_cross_variance`).
    """

    out = {}
    for name, (numerator, denominator, _unit) in RATIOS.items():
        top, bottom = unlevelled_layers(grids, numerator), unlevelled_layers(grids, denominator)
        with np.errstate(divide="ignore", invalid="ignore"):
            usable = (bottom["estimate"] > 0) & (top["estimate"] > 0)
            estimate = np.where(usable, top["estimate"] / bottom["estimate"], np.nan)
            relative = np.sqrt(
                sum((part["kriging_sigma"] / part["estimate"]) ** 2 for part in (top, bottom))
            )
            if counting_correlation is not None:
                cross = counting_cross_variance(
                    ((numerator, top, 1.0), (denominator, bottom, -1.0)), counting_correlation
                )
                relative = np.sqrt(np.maximum(relative**2 + cross, 0.0))
        out[name] = {"estimate": estimate, "relative_sigma": np.where(usable, relative, np.nan)}
    return out


def median_relative_sigmas(layers: dict[str, np.ndarray]) -> dict[str, float | None]:
    """Each sigma layer's median share of the estimate, over the cells that have both."""

    out: dict[str, float | None] = {}
    for name, sigma in layers.items():
        if name == "estimate":
            continue
        with np.errstate(divide="ignore", invalid="ignore"):
            share = np.abs(sigma / layers["estimate"])
        finite = share[np.isfinite(share)]
        out[name] = float(np.median(finite)) if finite.size else None
    return out


@dataclass(frozen=True)
class BlockErrors:
    """A block's usable records of one grid column and their errors (``core/radiometrics/noise``).

    ``usable`` marks them among the records given; ``random_variance`` is each record's random
    counting variance plus the block's consecutive excess, and ``shared_floor`` what of the
    reported floor the excess leaves.
    """

    records: pd.DataFrame
    usable: np.ndarray
    values: np.ndarray
    reported_floor: np.ndarray
    counting_variance: np.ndarray
    excess: noise.Excess
    shared_floor: np.ndarray

    @property
    def random_variance(self) -> np.ndarray:
        return self.counting_variance + self.excess.variance


def block_errors(part: pd.DataFrame, column: str) -> BlockErrors:
    """The errors of one block's records of ``column``, as the kriging uses them."""

    values = part[column].to_numpy(dtype=float)
    counting = part[f"{column}_sigma_counting"].to_numpy(dtype=float)
    floor = part[f"{column}_sigma_counting_floor"].to_numpy(dtype=float)
    usable = np.isfinite(values) & np.isfinite(counting) & np.isfinite(floor)
    kept = part[usable]
    values, floor = values[usable], floor[usable]
    counting_variance = np.maximum(counting[usable] ** 2 - floor**2, 0.0)
    excess = noise.consecutive_excess(
        kept.line_id,
        kept.centre_time_ms,
        values,
        np.sqrt(counting_variance),
        x=kept.x,
        y=kept.y,
    )
    return BlockErrors(
        kept,
        usable,
        values,
        floor,
        counting_variance,
        excess,
        noise.shared_floor(floor, excess.variance),
    )


def grid(
    records: pd.DataFrame,
    lines,
    boundary,
    settings: RadiometricSettings,
    levelling: dict | None = None,
    quantities: dict[str, tuple[str, str]] | None = None,
) -> Grids:
    """Krige every griddable block and quantity and merge the blocks into one grid.

    ``levelling`` is the levelling report (``levelling.level``), which gives each quantity's
    flight-level errors; without it no level sigma is carried. ``quantities`` maps a grid to its
    record column and unit (``GRIDDED`` by default, with ``unlevelled_inputs`` for ratios); an
    unlevelled input carries the level errors of a quantity that is not levelled, and only the
    ``GRIDDED`` grids are validated.
    """

    quantities = quantities or GRIDDED

    reach, skipped = coverage(lines, boundary, settings)
    line_block = dict(zip(lines.line_id, lines.block_id, strict=True))
    accepted = records[records.accepted.astype(bool)]
    sizes = accepted.line_id.map(line_block).value_counts()
    for block_id in list(reach.block_id):
        count = int(sizes.get(block_id, 0))
        if count > settings.grid_max_block_records:
            need = PEAK_BYTES_PER_SQUARED_RECORD * count**2 / 2**30
            skipped[block_id] = {
                "gridded": False,
                "reason": f"{count} records, more than grid_max_block_records "
                f"({settings.grid_max_block_records}); dense kriging would need about "
                f"{need:.1f} GiB",
            }
    reach = reach[~reach.block_id.isin(skipped)].reset_index(drop=True)
    if reach.empty:
        return Grids(
            Frame(0.0, 0.0, settings.grid_cell_m, 0, 0),
            {},
            reach,
            np.empty((0, 0), dtype=object),
            skipped,
        )
    frame = frame_for(reach, settings.grid_cell_m)
    x, y = frame.centres()
    owner = cell_owners(reach, x, y)
    layers = {
        quantity: {name: np.full((frame.rows, frame.columns), np.nan) for name in LAYERS}
        for quantity in quantities
    }
    rng = np.random.default_rng(settings.seed)
    blocks: dict[str, dict] = dict(skipped)
    levelled = (levelling or {}).get("quantities", {})
    for row in reach.itertuples():
        block_id = str(row.block_id)
        cells = owner == block_id
        part = records[records.line_id.map(line_block).eq(block_id) & records.accepted.astype(bool)]
        report: dict = {
            "gridded": True,
            "cells": int(cells.sum()),
            "cell_rule": CELL_RULE,
            "quantities": {},
        }
        for quantity, (column, unit) in quantities.items():
            errors = block_errors(part, column)
            count = len(errors.values)
            if count < settings.grid_min_records:
                report["quantities"][quantity] = {
                    "gridded": False,
                    "reason": f"{count} usable records, fewer than {settings.grid_min_records}",
                }
                continue
            kept = errors.records
            xy = kept[["x", "y"]].to_numpy(dtype=float)
            values, reported_floor = errors.values, errors.reported_floor
            counting_variance, excess = errors.counting_variance, errors.excess
            random_variance = errors.random_variance
            floor = errors.shared_floor
            try:
                model, fitted = fit_model(xy, values, random_variance, settings, rng)
            except ValueError as error:
                report["quantities"][quantity] = {"gridded": False, "reason": str(error)}
                continue
            propagate = {
                "counting": (np.sqrt(counting_variance), None),
                "floor": (floor, np.zeros(len(values), dtype=int)),
            }
            base = quantity.removesuffix("_unlevelled")
            entry = levelled.get(LEVELLING[base], {})
            if base != quantity:
                entry = {**entry, "applied": False}
            level = level_errors(kept, base, column, entry)
            level_basis = level if isinstance(level, str) else level[3]
            record_level = np.full(len(values), np.nan)
            if not isinstance(level, str):
                propagate["level"] = level[:3]
                coefficient, groups, covariance = level[:3]
                own = np.sqrt(np.diag(covariance.to_numpy(dtype=float)))
                position = {label: index for index, label in enumerate(covariance.index)}
                record_level = np.abs(coefficient) * own[[position[group] for group in groups]]
            result = geostatistics.krige(
                xy,
                values,
                np.column_stack((x[cells], y[cells])),
                model,
                error_variance=random_variance,
                batch=_BATCH,
                propagate=propagate,
            )
            target = layers[quantity]
            kriging_sigma = np.sqrt(result.variance)
            level_sigma = result.propagated.get("level", np.full(len(kriging_sigma), np.nan))
            target["estimate"][cells] = result.estimate
            target["kriging_sigma"][cells] = kriging_sigma
            target["counting_sigma"][cells] = result.propagated["counting"]
            target["level_sigma"][cells] = level_sigma
            target["floor_sigma"][cells] = result.propagated["floor"]
            target["total_sigma"][cells] = np.sqrt(
                kriging_sigma**2 + level_sigma**2 + result.propagated["floor"] ** 2
            )
            target["anomaly_sigma"][cells] = np.sqrt(kriging_sigma**2 + level_sigma**2)
            entry = {
                "gridded": True,
                "unit": unit,
                "records": count,
                "model": fitted,
                "level_sigma_basis": level_basis,
                "median_floor_sigma": float(np.median(floor)),
                "median_reported_floor_sigma": float(np.median(reported_floor)),
                "consecutive_excess": excess.report["survey"],
            }
            if settings.grid_validation and quantity in GRIDDED:
                entry["validation"] = _validation(
                    xy,
                    values,
                    random_variance,
                    kept.line_id.to_numpy(),
                    model,
                    np.sqrt(record_level**2 + floor**2),
                )
            report["quantities"][quantity] = entry
        blocks[block_id] = report
    return Grids(frame, layers, reach, owner, blocks)
