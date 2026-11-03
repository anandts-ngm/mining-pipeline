import pytest

from mining_pipeline.engine.workflows.drill_logs import MeasuredHole


def test_recorded_survey_cannot_extend_beyond_recorded_hole_length():
    with pytest.raises(ValueError, match="survey.*depth"):
        MeasuredHole(
            id="H1",
            e=0,
            n=0,
            z=100,
            depth_m=40,
            position_basis="survey",
            elevation_basis="survey",
            survey_record="record",
            surveys=[
                {"depth_m": 0, "azimuth_deg": 0, "dip_deg_below_horizontal": 60},
                {"depth_m": 100, "azimuth_deg": 10, "dip_deg_below_horizontal": 65},
            ],
        )
