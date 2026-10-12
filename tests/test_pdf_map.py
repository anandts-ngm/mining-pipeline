from mining_pipeline.products import pdf_map


def test_map_furniture_labels_remain_visible_after_white_scale_segment():
    scale = pdf_map._scale_bar(10, 20, 1000, 0.1)
    assert scale[-3] == "0 0 0 rg"
    assert "(0)" in scale[-2]
    north = pdf_map._north_arrow(10, 20)
    assert north[0] == "0 0 0 rg"
    assert "(N)" in north[1]
