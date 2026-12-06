"""HomeWatch starts itself again after a crash, and each graphics card gets its own job."""
import subprocess
import sys

import cv2

from homewatch import camera, gpus, watchdog
from homewatch.detector import OrtYoloxDetector
from tests.test_gpu import FakeCap, _source
from tests.test_settings import post, saved, sc  # noqa: F401 - fixture reuse

CRASH = 0xC0000005 - (1 << 32)       # how Windows reports an access violation to Python (signed)


class FakeProc:
    def __init__(self, code):
        self.code = code

    def wait(self):
        return self.code


def _run(codes, tmp_path, **kw):
    envs, sleeps = [], []
    seq = iter(codes)

    def spawn(cmd, env):
        envs.append(env)
        return FakeProc(next(seq))

    t = [0.0]

    def clock():
        return t[0]

    def sleep(s):
        sleeps.append(s)
        t[0] += s

    code = watchdog.supervise(["hw"], tmp_path / "stop.request", "HW_RESTART", spawn=spawn, sleep=sleep,
                              clock=clock, now=lambda: 1_700_000_000, **kw)
    return code, envs, sleeps


def test_crash_then_restart_then_normal_stop(tmp_path):
    code, envs, sleeps = _run([CRASH, watchdog.RESTART_CODE, 0], tmp_path)
    assert code == 0 and len(envs) == 3
    assert all(e[watchdog.CHILD_ENV] == "1" for e in envs)
    assert watchdog.CRASH_ENV not in envs[0]
    when, why, recent = envs[1][watchdog.CRASH_ENV].split("|")
    assert when == "1700000000" and "graphics card driver" in why and "0xc0000005" in why and recent == "1"
    assert envs[1]["HW_RESTART"] == "1"                     # waits for the port, opens no browser
    assert envs[2]["HW_RESTART"] == "1" and watchdog.CRASH_ENV not in envs[2]
    assert sum(sleeps) == 5                                 # only the crash waited


def test_repeated_crashes_wait_longer(tmp_path):
    _, envs, sleeps = _run([CRASH, CRASH, CRASH, 0], tmp_path)
    assert sum(sleeps) == 5 + 5 + 60
    assert envs[3][watchdog.CRASH_ENV].endswith("|3")


def test_stop_requested_while_down(tmp_path):
    (tmp_path / "stop.request").write_text("x")
    code, envs, _ = _run([CRASH, 0], tmp_path)
    assert code == 0 and len(envs) == 1 and not (tmp_path / "stop.request").exists()


def test_real_processes(tmp_path):
    counter = tmp_path / "runs"
    script = ("import os,sys,pathlib;p=pathlib.Path(sys.argv[1]);n=int(p.read_text()) if p.exists() else 0;"
              "p.write_text(str(n+1));sys.exit(0 if os.environ.get('HOMEWATCH_RECOVERED') else 7)")
    code = watchdog.supervise([sys.executable, "-c", script, str(counter)], tmp_path / "stop", "HW_R",
                              spawn=subprocess.Popen, sleep=lambda s: None)
    assert code == 0 and counter.read_text() == "2"


def test_descriptions_and_recovered_info(monkeypatch):
    assert "out of memory" in watchdog.exit_description(0xC0000017)
    assert watchdog.exit_description(5) == "it stopped with exit code 0x5"
    monkeypatch.setenv(watchdog.CRASH_ENV, "1700000000|a driver crashed|2")
    assert watchdog.recovered_info() == {"at": 1700000000.0, "why": "a driver crashed", "recent": 2}
    monkeypatch.setenv(watchdog.CRASH_ENV, "nonsense")
    assert watchdog.recovered_info() is None


def test_recovered_notice_on_pages(sc):  # noqa: F811
    assert "stopped unexpectedly" not in sc.get("/").text
    import time
    sc.hw.recovered = {"at": time.time() - 60, "why": watchdog.exit_description(0xC0000005), "recent": 2}
    for page in ("/", "/settings/system"):
        text = sc.get(page).text
        assert "stopped unexpectedly" in text and "2 times in the last hour" in text and "Settings &gt; Detection" in text


# ---------------------------------------------------------------- graphics cards
INTEL = {"index": 0, "name": "Intel(R) UHD Graphics 630", "vendor": "Intel", "memory": 128 << 20}
RADEON = {"index": 1, "name": "Radeon (TM) Pro WX 5100", "vendor": "AMD", "memory": 4 << 30}


def test_choose_cards():
    assert gpus.choose([]) == (None, None)
    assert gpus.choose([RADEON]) == (None, None)                     # one card: Windows decides
    assert gpus.choose([INTEL, RADEON]) == (INTEL, RADEON)           # video on Intel, detection on Radeon
    assert gpus.choose([RADEON, INTEL], RADEON["name"], "auto") == (RADEON, RADEON)
    assert gpus.choose([INTEL, RADEON], "auto", INTEL["name"]) == (INTEL, INTEL)
    assert gpus.choose([INTEL, RADEON], "Gone card", "auto") == (None, RADEON)   # removed card: Windows decides
    assert gpus.describe(RADEON) == "Radeon (TM) Pro WX 5100 (4 GB)" and gpus.describe(None) == "Chosen by Windows"
    found = gpus.list_adapters()                                      # real cards on Windows, none elsewhere
    assert isinstance(found, list)
    if sys.platform != "win32":
        assert found == []
    for a in found:
        assert {"index", "name", "vendor", "memory"} <= set(a)


def test_decoding_on_chosen_card(monkeypatch):
    FakeCap.calls, FakeCap.hw_works = [], True
    monkeypatch.setattr(camera.cv2, "VideoCapture", FakeCap)
    s = _source()
    s.hw_device = 1
    s._open()
    params = FakeCap.calls[0]
    assert params[2:] == [cv2.CAP_PROP_HW_DEVICE, 1]


def test_detection_on_chosen_card():
    class FakeOrt:
        class SessionOptions:
            pass

        class ExecutionMode:
            ORT_SEQUENTIAL = 1

        def InferenceSession(self, path, opts, providers):
            self.providers = providers
            sess = type("S", (), {"get_inputs": lambda s: [type("I", (), {"name": "images"})()]})()
            return sess

    d = OrtYoloxDetector.__new__(OrtYoloxDetector)
    d._ort, d.model_path, d.gpu_index = FakeOrt(), "m.onnx", 1
    d._open(["DmlExecutionProvider"])
    assert d._ort.providers == [("DmlExecutionProvider", {"device_id": "1"}), "CPUExecutionProvider"]
    d.gpu_index = None
    d._open(["DmlExecutionProvider"])
    assert d._ort.providers == ["DmlExecutionProvider", "CPUExecutionProvider"]


def test_card_settings(sc):  # noqa: F811
    assert 'name="decode_gpu"' not in sc.get("/settings/detection").text   # one card or none: nothing to choose
    sc.hw.gpus = [INTEL, RADEON]
    sc.hw.decode_gpu, sc.hw.detect_gpu = INTEL, RADEON
    page = sc.get("/settings/detection").text
    assert 'name="decode_gpu"' in page and "Now: Radeon (TM) Pro WX 5100 (4 GB)" in page
    post(sc, "/settings/detection", gpu_section="1", hw_decode="1", device="auto", video_encoder="auto",
         decode_gpu=INTEL["name"], detect_gpu="Not a card")
    d = saved(sc).detection
    assert d.decode_gpu == INTEL["name"] and d.detect_gpu == "auto"
    assert "graphics card choice" in sc.hw.restart_needed


def test_stop_wait_when_not_running(tmp_path, monkeypatch):
    import time

    from homewatch import desktop

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    root = desktop.app_root()
    desktop.ensure_config(root, tmp_path / "models", port=18931)
    t = time.monotonic()
    assert desktop.main(["--stop", "--wait"]) == 0
    assert time.monotonic() - t < 5 and not (root / desktop.STOP_FILE).exists()
