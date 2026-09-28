"""Phase 06 integration of the shared campaign processor and products."""

from mining_pipeline.core.geochemistry.pxrf_campaign import load_spec, process_campaign
from mining_pipeline.products.pxrf import write_delivery


def write_configured_campaign(phase, ctx, root):
    path = ctx.config.paths.phase06_pxrf_campaign
    path = ctx.config._resolve(path)
    input_root = ctx.config.paths.phase06_pxrf_input_root
    if input_root is not None:
        input_root = ctx.config._resolve(input_root)
    data = process_campaign(load_spec(path, input_root=input_root))
    if data.spec.epsg != ctx.config.target_epsg:
        raise ValueError("pXRF campaign and Phase 06 must use the same target CRS")
    output = root / "03_pXRF_VantaM_Primary"
    write_delivery(data, output)
    phase._readings = len(data.readings)
    phase._georeferenced = int((data.readings.coordinate_source != "none").sum())
    phase._instruments = tuple(sorted(data.readings.instrument.unique()))
    phase._screening = data.thresholds
    phase._unclassified = int((data.readings.control_kind == "unknown").sum())
    phase._control_counts = {
        str(k): int(v) for k, v in data.controls.groupby("control_kind").readings.sum().items()
    }
    phase._controls_identifiable = any(
        phase._control_counts.get(k) for k in ("crm", "blank", "field_duplicate")
    )
    phase._pxrf_candidates = sum(len(p.sources) for p in data.spec.populations)
    phase._pxrf_parsed = phase._pxrf_candidates
    phase._notes.append(
        f"Configured pXRF campaign: {len(data.samples)} mapped samples; separate population fences. Control assessments and unit provenance: 03_pXRF_VantaM_Primary/pXRF_Report.pdf and pXRF_Field_Screening_Register.xlsx."
    )
    return sorted(output.iterdir())
