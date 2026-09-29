import math

import numpy as np
import pytest

from mining_pipeline.core.drilling.depths import depth_profile
from mining_pipeline.engine.workflows.drill_logs import MeasuredHole


def hole():
    return {
        "id": "H1",
        "e": 0,
        "n": 0,
        "z": 1000,
        "e1": 0,
        "n1": 50,
        "z1": 1000 - 50 * math.sqrt(3),
        "depth_m": 100,
        "path_basis": "straight design",
    }


def test_depth_relative_to_sloping_ground_and_common_datum_shift():
    profile = depth_profile(hole(), [0, 40, 100], lambda x, y: 1000 + 0.1 * y)
    np.testing.assert_allclose(
        profile.vertical_drop_from_collar_m, [0, 20 * math.sqrt(3), 50 * math.sqrt(3)]
    )
    np.testing.assert_allclose(
        profile.depth_below_local_ground_m, [0, 2 + 20 * math.sqrt(3), 5 + 50 * math.sqrt(3)]
    )
    shifted = hole() | {"z": 1026, "z1": 1026 - 50 * math.sqrt(3)}
    check = depth_profile(shifted, [0, 40, 100], lambda x, y: 1026 + 0.1 * y)
    np.testing.assert_allclose(check.depth_below_local_ground_m, profile.depth_below_local_ground_m)
    with pytest.raises(ValueError, match="terrain"):
        depth_profile(hole(), [40], lambda x, y: np.full_like(x, np.nan))
    with pytest.raises(ValueError, match="within"):
        depth_profile(hole(), [101], lambda x, y: 1000 + 0 * y)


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
