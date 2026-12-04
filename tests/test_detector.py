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


def _fake_ort(monkeypatch, fail_on=()):
    """A stand-in for onnxruntime: DirectML 'available'; selected providers can be made to fail."""
    import sys
    import types

    calls = []

    class Session:
        def __init__(self, path, opts=None, providers=None):
            calls.append(list(providers))
            self.providers = providers

        def get_inputs(self):
            return [types.SimpleNamespace(name="images")]

        def get_providers(self):
            return self.providers

        def run(self, _out, feeds):
            if self.providers[0] in fail_on:
                raise RuntimeError(f"{self.providers[0]} broke")
            assert feeds["images"].shape == (1, 3, 640, 640)
            raw = np.zeros((1, 8400, 85), np.float32)
            raw[0, 0, :5] = [0, 0, 2, 2, 0.9]
            raw[0, 0, 5] = 0.9
            return [raw]

    fake = types.SimpleNamespace(
        get_available_providers=lambda: ["DmlExecutionProvider", "CPUExecutionProvider"],
        SessionOptions=lambda: types.SimpleNamespace(), ExecutionMode=types.SimpleNamespace(ORT_SEQUENTIAL=0),
        InferenceSession=Session)
    monkeypatch.setitem(sys.modules, "onnxruntime", fake)
    return calls


def test_gpu_detector_picks_directml(monkeypatch):
    from homewatch.detector import make_detector

    calls = _fake_ort(monkeypatch)
    d = make_detector("m.onnx", "auto")
    assert d.device == "GPU (DirectML)" and calls == [["DmlExecutionProvider", "CPUExecutionProvider"]]
    assert d.detect(np.zeros((360, 640, 3), np.uint8))[0].label == "person"
    assert make_detector("m.onnx", "cpu").device == "CPU"
    assert make_detector("m.onnx", "nonsense").device == "GPU (DirectML)"


def test_broken_gpu_falls_back_to_processor(monkeypatch):
    from homewatch.detector import make_detector

    calls = _fake_ort(monkeypatch, fail_on=("DmlExecutionProvider",))
    d = make_detector("m.onnx", "directml")
    assert d.device == "CPU" and calls[-1] == ["CPUExecutionProvider"]


def test_broken_onnxruntime_falls_back_to_opencv(monkeypatch):
    import homewatch.detector as det

    _fake_ort(monkeypatch, fail_on=("DmlExecutionProvider", "CPUExecutionProvider"))
    monkeypatch.setattr(det, "YoloxDetector", lambda path, use_cuda=False: type("D", (), {})())
    assert det.make_detector("m.onnx", "auto").device == "OpenCV (CPU)"


def test_gpu_runs_one_inference_at_a_time(monkeypatch):
    """DirectML can't take Run() calls from several camera threads at once."""
    import threading
    import time

    from homewatch.detector import make_detector

    _fake_ort(monkeypatch)
    d = make_detector("m.onnx", "directml")
    busy, overlap = [0], [False]
    real_run = d.sess.run

    def run(*a):
        busy[0] += 1
        overlap[0] |= busy[0] > 1
        time.sleep(0.02)
        busy[0] -= 1
        return real_run(*a)

    d.sess.run = run
    ts = [threading.Thread(target=d.detect, args=(np.zeros((360, 640, 3), np.uint8),)) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not overlap[0]


def test_gpu_failure_while_running_switches_to_processor(monkeypatch):
    """The field log: DirectML 'Unspecified error' after hours of running."""
    from homewatch.detector import make_detector

    calls = _fake_ort(monkeypatch)
    d = make_detector("m.onnx", "directml")
    assert d.device == "GPU (DirectML)"

    def broken(*_a):
        raise RuntimeError("DmlFusedNode_0_1 80004005 Unspecified error")

    d.sess.run = broken
    dets = d.detect(np.zeros((360, 640, 3), np.uint8))
    assert dets and d.device == "CPU" and calls[-1] == ["CPUExecutionProvider"]
