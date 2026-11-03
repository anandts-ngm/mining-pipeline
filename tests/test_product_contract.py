import geopandas as gpd
from shapely.geometry import Point

from mining_pipeline.core.qaqc import Decision, new_report
from mining_pipeline.core.spatial import vector_io
from mining_pipeline.phases.base import (
    Phase,
    PhaseResult,
    RequiredProduct,
    RunContext,
)
from mining_pipeline.products import qgis_project


class _ContractPhase(Phase):
    id = "05"
    name = "contract test"
    required_products = (RequiredProduct("result", "result.bin"),)

    def run(self, ctx: RunContext) -> PhaseResult:  # pragma: no cover - contract is gate-scoped
        return PhaseResult(self.id)

    def qaqc(self, ctx: RunContext):  # pragma: no cover - contract is gate-scoped
        return new_report(self.id, self.name)


class _SpatialContractPhase(_ContractPhase):
    required_products = (
        RequiredProduct("spatial database", "result.gpkg"),
        RequiredProduct("portable project", "result.qgz"),
    )


def _passing_report():
    report = new_report("05", "contract test")
    report.add("Processing", "Processing succeeded.", decision=Decision.PASS)
    return report


def test_required_product_must_be_nonempty_at_gate(project):
    config, register, _work = project
    ctx = RunContext(config=config, register=register, run_id="product-contract")
    product = ctx.phase_dir("05") / "result.bin"
    product.parent.mkdir(parents=True, exist_ok=True)
    product.write_bytes(b"")
    phase = _ContractPhase()

    empty_report = _passing_report()
    assert not phase.gate(empty_report, ctx).can_advance
    assert empty_report.items[-1].decision is Decision.FAIL
    ctx.override = True
    assert not phase.gate(empty_report, ctx).can_advance
    ctx.override = False

    product.write_bytes(b"functional result")
    complete_report = _passing_report()
    assert phase.gate(complete_report, ctx).can_advance
    assert complete_report.items[-1].decision is Decision.PASS


def test_required_product_is_rechecked_after_qaqc(project):
    config, register, _work = project
    ctx = RunContext(config=config, register=register, run_id="product-contract-recheck")
    product = ctx.phase_dir("05") / "result.bin"
    product.parent.mkdir(parents=True, exist_ok=True)
    product.write_bytes(b"functional result")
    phase = _ContractPhase()
    report = phase.apply_product_contract(_passing_report(), ctx)
    assert report.items[-1].decision is Decision.PASS

    product.write_bytes(b"")

    assert not phase.gate(report, ctx).can_advance
    assert report.items[-1].decision is Decision.FAIL


def test_spatial_contract_requires_features_and_resolved_qgis_sources(project):
    config, register, _work = project
    ctx = RunContext(config=config, register=register, run_id="spatial-product-contract")
    root = ctx.phase_dir("05")
    root.mkdir(parents=True, exist_ok=True)
    gpkg = root / "result.gpkg"
    qgz = root / "result.qgz"

    vector_io.write_typed_layer(
        gpkg,
        "license_boundary",
        "MultiPolygon",
        {"feature_id": "str"},
        crs_wkt=f"EPSG:{config.target_epsg}",
    )
    layers = [
        qgis_project.QgzLayer(
            "Evidence",
            "result.gpkg|layername=license_boundary",
            "MultiPolygon",
        )
    ]
    qgis_project.write_layered_qgz(
        qgz,
        epsg=config.target_epsg,
        title="Contract",
        layers=layers,
    )
    phase = _SpatialContractPhase()
    report = phase.apply_product_contract(_passing_report(), ctx)
    assert [item.decision for item in report.items[-2:]] == [Decision.FAIL, Decision.PASS]

    points = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"feature_id": ["P1"]},
        geometry=[Point(500000, 5000000)],
        crs=f"EPSG:{config.target_epsg}",
    )
    vector_io.write_layer(points, gpkg, layer="observations", mode="a")
    qgis_project.write_layered_qgz(
        qgz,
        epsg=config.target_epsg,
        title="Contract",
        layers=[
            qgis_project.QgzLayer(
                "Observations",
                "result.gpkg|layername=observations",
                "Point",
            )
        ],
    )
    complete = phase.apply_product_contract(_passing_report(), ctx)
    assert [item.decision for item in complete.items[-2:]] == [Decision.PASS, Decision.PASS]

    qgis_project.write_layered_qgz(
        qgz,
        epsg=config.target_epsg,
        title="Contract",
        layers=[qgis_project.QgzLayer("Missing", "missing.gpkg|layername=x", "Point")],
    )
    missing_source = phase.apply_product_contract(_passing_report(), ctx)
    assert missing_source.items[-1].decision is Decision.FAIL
