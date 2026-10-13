import pandas as pd

from mining_pipeline.core.geochemistry.pxrf_readers import read_vanta_export


def test_header_rows_restated_inside_a_merged_export_are_not_readings(tmp_path):
    header = ["Reading #", "Sample ID", "Units", "Cu Concentration", "Cu Error1s"]
    rows = [
        [1, "NU26-ZN-001-SS", "PPM", 25.0, 2.0],
        header,
        [2, "NU26-ZN-002-SS", "PPM", 40.0, 3.0],
    ]
    path = tmp_path / "merged.xlsx"
    pd.DataFrame(rows, columns=header).to_excel(path, index=False)
    export = read_vanta_export(path)
    assert len(export.readings) == 2
    copper = export.results[export.results.element == "Cu"].concentration_ppm.tolist()
    assert copper == [25.0, 40.0]
