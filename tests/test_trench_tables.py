import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling.trench_tables import (
    measured_attitudes,
    read_trench_logs,
    zone_attitude,
)

STRUCT = """HOLE_ID,AT,DOMAIN,TYPE,REACHES_FLOOR,AZ,DIP,AZ_TXT,DIP_TXT,FLAG_CONF,LINK_PT
K-1,10.0,WALL,contact,Y,265.0,29.0,265°,∠29°,H,1.7
K-1,48.0,WALL,fault,Y,80.0,70.0,80°,∠70°,H,0.5
K-1,51.0,WALL,fault,Y,300.0,40.0,300°,∠40°,L,0.5
K-1,58.0,FLOOR,fault,Y,,,,,,
K-1,90.0,WALL,fault,Y,100.0,65.0,100°,∠65°,H,1.0
"""


def _trench(root, trench_id, collar, zone=None, struct=None):
    folder = root / trench_id / "csv"
    folder.mkdir(parents=True)
    (folder / f"{trench_id}_COLLAR.csv").write_text(collar, encoding="utf-8-sig")
    if zone is not None:
        (folder / f"{trench_id}_ZONE.csv").write_text(zone, encoding="utf-8-sig")
    if struct is not None:
        (folder / f"{trench_id}_STRUCT.csv").write_text(struct, encoding="utf-8-sig")


def test_trench_logs_read_their_zones_and_drawn_attitudes(tmp_path):
    _trench(
        tmp_path,
        "K-1",
        "HOLE_ID,X,Y,Z,LENGTH,AZ\nK-1,,,,120.0,270.0\n",
        "HOLE_ID,FROM,TO,LEN,ZONE\nK-1,0,50,50,NONE\nK-1,50,55,5,CRUSH\nK-1,55,120,65,NONE\n",
        STRUCT,
    )
    # A trench drawn without attitude flags has a STRUCT table of positions only.
    _trench(
        tmp_path,
        "K-2",
        "HOLE_ID,X,Y,Z,LENGTH,AZ\nK-2,,,,30.0,284.0\n",
        "HOLE_ID,FROM,TO,LEN,ZONE\nK-2,0,30,30,NONE\n",
        "HOLE_ID,AT\nK-2,12.0\n",
    )
    logs = read_trench_logs(tmp_path)
    assert [log.trench_id for log in logs] == ["K-1", "K-2"]
    first = logs[0]
    assert (first.length_m, first.azimuth_deg) == (120.0, 270.0)
    assert first.zones.ZONE.tolist() == ["NONE", "CRUSH", "NONE"]

    # The confident fault 2 m before the zone is its attitude; the low-confidence one inside
    # it, the unflagged one and the contact are not.
    assert zone_attitude(
        first.structures, 50.0, 55.0, types=("fault",), tolerance_m=5.0
    ) == pytest.approx((80.0, 70.0))
    assert zone_attitude(first.structures, 70.0, 75.0, types=("fault",), tolerance_m=5.0) is None
    assert zone_attitude(logs[1].structures, 0.0, 30.0, types=("fault",), tolerance_m=5.0) is None
    assert zone_attitude(pd.DataFrame(), 0.0, 30.0, types=("fault",), tolerance_m=5.0) is None

    population = measured_attitudes(logs, types=("fault",))
    assert population.tolist() == [[80.0, 70.0], [100.0, 65.0]]
    assert measured_attitudes(logs[1:], types=("fault",)).shape == (0, 2)
    assert np.isfinite(population).all()
