"""Registered magnetic follow-up orchestration on a run-owned campaign copy."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from mining_pipeline.core.interpretation.magnetic_followup import (
    PICKS_LAYER,
    FollowupProposal,
    ProposalSettings,
    base_cell_m,
    build_proposal,
)
from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
from mining_pipeline.products.magnetic_followup import write_proposal

if TYPE_CHECKING:
    from mining_pipeline.core.drilling.historical_workings import ConfiguredHistoricalSources


def run_followup(
    campaign_dir: Path,
    *,
    boundary,
    decision_boundary=None,
    epsg: int,
    project_name: str,
    dem_path=None,
    context=None,
    settings: ProposalSettings | None = None,
    link_external_context: bool = True,
    source_root=None,
    previous_exploration_root: Path | None = None,
    historical_source_selection: ConfiguredHistoricalSources | None = None,
    ip_station_options: dict | None = None,
    ip_delivery: Path | None = None,
) -> tuple[FollowupProposal, tuple[Path, ...]]:
    """Derive supported missing products, propose, and refresh shared GIS inspection.

    ``ip_delivery`` is a finished IP run whose 2.5-D sections are reused; without it the IP
    lines found under ``source_root`` are inverted on the campaign's terrain.
    """

    import fiona

    from mining_pipeline.core.magnetics import bodies
    from mining_pipeline.core.magnetics.acquisition import as_roots
    from mining_pipeline.core.magnetics.contracts import ProcessingState
    from mining_pipeline.engine.workflows.magnetics import (
        _ip_inversion_support,
        derive_campaign_results,
    )
    from mining_pipeline.products import magnetic_maps
    from mining_pipeline.products import magnetics as magnetic_products

    campaign_dir = Path(campaign_dir)
    prefix, gpkg = _campaign_package(campaign_dir)
    outputs: list[Path] = []
    source_roots = as_roots(source_root)
    vertical_offset = bodies.campaign_dem_vertical_offset(campaign_dir)
    ip_support = None
    if source_roots:
        from mining_pipeline.core.ip import survey as ip_survey

        ip_support = ip_survey.build_ip_line_support(
            source_roots,
            campaign_dir,
            data_prefix=prefix,
            target_epsg=epsg,
            boundary=boundary,
            **(ip_station_options or {}),
        )
        if ip_support is not None:
            outputs.extend(ip_support.outputs)
    if ip_support is not None or ip_delivery is not None:
        ip_model = _ip_inversion_support(
            ip_support,
            campaign_dir,
            data_prefix=prefix,
            target_epsg=epsg,
            state=ProcessingState(),
            dem_path=dem_path,
            vertical_offset_m=vertical_offset,
            vertical_offset_basis="recorded in the campaign manifest",
            existing=ip_delivery,
        )
        if ip_model is not None:
            outputs.extend(ip_model.outputs)
    if source_roots:
        from mining_pipeline.core.interpretation import delivered_vectors

        delivered = delivered_vectors.build_delivered_vector_support(
            source_roots, campaign_dir, data_prefix=prefix, target_epsg=epsg
        )
        if delivered is not None:
            outputs.extend(delivered.outputs)
    if PICKS_LAYER not in fiona.listlayers(gpkg):
        outputs.extend(
            derive_campaign_results(
                campaign_dir,
                boundary=boundary,
                epsg=epsg,
                project_name=project_name,
                context=context,
                dem_path=dem_path,
            )
        )
    terrain = bodies.terrain_sampler(
        dem_path,
        epsg=epsg,
        fallback_elevation=float("nan"),
        vertical_offset_m=vertical_offset,
    )
    from mining_pipeline.core.drilling import historical_workings

    selection = historical_source_selection or historical_workings.ConfiguredHistoricalSources(
        (), (), ()
    )
    historical_roots = sorted(
        {
            Path(r)
            for r in (*source_roots, previous_exploration_root, *selection.roots)
            if r is not None
        }
    )
    if historical_roots or selection.records or selection.diagnostics:
        historical = historical_workings.build_historical_workings(
            [Path(r) for r in historical_roots],
            campaign_dir,
            data_prefix=prefix,
            target_epsg=epsg,
            terrain_of=terrain,
            extent_xy=_campaign_block(campaign_dir, prefix),
            registered_sources=selection.records,
            source_diagnostics=selection.diagnostics,
        )
        if historical is not None:
            outputs.extend(historical.outputs)
    from mining_pipeline.core.geology import geological_model

    geology = magnetic_maps.geology_frame(context)
    if geology is not None:
        from mining_pipeline.core.drilling import historical_workings

        residual = magnetic_maps.residual_raster(campaign_dir, prefix)
        if residual is not None:
            import rasterio

            with rasterio.open(residual) as dataset:
                block = tuple(float(v) for v in dataset.bounds)
            geomodel = geological_model.build_geological_model(
                geology.to_crs(epsg=epsg) if geology.crs is not None else geology,
                campaign_dir,
                data_prefix=prefix,
                target_epsg=epsg,
                extent_xy=block,
                terrain_of=terrain,
                dem_path=dem_path,
                historical=historical_workings.load_historical_workings(campaign_dir, prefix),
            )
            if geomodel is not None:
                outputs.extend(geomodel.outputs)
    if settings is None:
        cell = base_cell_m(campaign_dir)
        settings = ProposalSettings(surface_tolerance_m=cell) if cell else ProposalSettings()
    prefix, proposal = build_proposal(
        campaign_dir,
        boundary=decision_boundary if decision_boundary is not None else boundary,
        epsg=epsg,
        terrain_of=terrain if dem_path is not None else None,
        settings=settings,
    )
    outputs.extend(write_proposal(campaign_dir, prefix, proposal))
    outputs.append(
        magnetic_products.rebuild_qgis_from_deliverables(
            campaign_dir,
            project_name=project_name,
            epsg=epsg,
            dem_path=dem_path if link_external_context else None,
            context=context if link_external_context else None,
        )
    )
    return proposal, tuple(outputs)


def _campaign_block(campaign_dir: Path, prefix: str):
    """The airborne residual grid's bounds (xmin, ymin, xmax, ymax), or None without a grid."""

    from mining_pipeline.products import magnetic_maps

    residual = magnetic_maps.residual_raster(Path(campaign_dir), prefix)
    if residual is None:
        return None
    import rasterio

    with rasterio.open(residual) as dataset:
        return tuple(float(v) for v in dataset.bounds)


def _campaign_package(directory: Path) -> tuple[str, Path]:
    manifests = sorted(Path(directory).glob("*_Phase11_Magnetic_Campaign_Manifest_v01.json"))
    if not manifests:
        raise MagneticCampaignError(f"no Phase 11 campaign manifest under {directory}")
    prefix = manifests[0].name.removesuffix("_Phase11_Magnetic_Campaign_Manifest_v01.json")
    gpkg = Path(directory) / f"{prefix}_Phase11_Magnetic_Campaign_Data_v01.gpkg"
    if not gpkg.is_file():
        raise MagneticCampaignError(f"campaign GeoPackage is missing: {gpkg}")
    return prefix, gpkg
