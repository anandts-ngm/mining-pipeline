"""Dispatch body decision qualification to the model's physical domain."""

from collections.abc import Mapping

from mining_pipeline.core.model_support import ModelSupport


def body_model_support(metadata: Mapping, quantity: str) -> ModelSupport:
    """Classify a body using the inversion record for its physical quantity."""
    if quantity in {"susceptibility", "mvi_amplitude"}:
        from mining_pipeline.core.magnetics.model_quality import magnetic_model_support

        return magnetic_model_support(metadata, "mvi" if quantity == "mvi_amplitude" else "scalar")
    if quantity == "chargeability":
        from mining_pipeline.core.ip.model_support import electrical_model_support

        return electrical_model_support(metadata)
    if quantity in {"conductivity", "resistivity"}:
        from mining_pipeline.core.ip.model_support import resistivity_model_support

        return resistivity_model_support(metadata)
    return ModelSupport.from_fields({})
