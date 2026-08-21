from mining_pipeline.core.qaqc import Decision, new_report
from mining_pipeline.phases.base import (
    Phase,
    PhaseResult,
    RequiredProduct,
    RunContext,
)


class _ContractPhase(Phase):
    id = "05"
    name = "contract test"
    required_products = (RequiredProduct("result", "result.bin"),)

    def run(self, ctx: RunContext) -> PhaseResult:  # pragma: no cover - contract is gate-scoped
        return PhaseResult(self.id)

    def qaqc(self, ctx: RunContext):  # pragma: no cover - contract is gate-scoped
        return new_report(self.id, self.name)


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
