import numpy as np

from homewatch.detector import Detection, decode_yolox, in_zone, letterbox


def test_letterbox_keeps_aspect():
    img = np.zeros((360, 640, 3), np.uint8)
    out, r = letterbox(img, 640)
    assert out.shape == (640, 640, 3) and r == 1.0
    assert out[400, 10].tolist() == [114, 114, 114]


def test_decode_yolox_single_box():
    raw = np.zeros((1, 8400, 85), np.float32)
    # stride-8 grid is 80x80; cell (x=10, y=5) -> index 5*80+10
    i = 5 * 80 + 10
    raw[0, i, :4] = [0.5, 0.5, np.log(4), np.log(8)]
    raw[0, i, 4] = 0.9
    raw[0, i, 5] = 0.9  # person
    dets = decode_yolox(raw, scale=0.5, size=640, min_confidence=0.5)
    assert len(dets) == 1
    d = dets[0]
    assert d.label == "person" and abs(d.confidence - 0.81) < 1e-5
    # centre (10.5*8, 5.5*8) = (84, 44), size (32, 64); /0.5 scale => doubled
    assert d.box == (136, 24, 200, 152)


def test_decode_yolox_filters_low_scores():
    raw = np.zeros((1, 8400, 85), np.float32)
    raw[0, 0, 4], raw[0, 0, 6] = 0.5, 0.5
    assert decode_yolox(raw, 1.0, 640, 0.5) == []


def test_zone():
    zone = [[0, 0.5], [1, 0.5], [1, 1], [0, 1]]
    inside = Detection("person", 0.9, (10, 10, 50, 90))   # feet at y=90 of 100
    outside = Detection("person", 0.9, (10, 10, 50, 40))
    assert in_zone(inside, zone, (100, 100))
    assert not in_zone(outside, zone, (100, 100))
    assert in_zone(outside, None, (100, 100))
