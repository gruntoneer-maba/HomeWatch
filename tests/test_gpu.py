"""Graphics card video: decoding streams, compressing clips, and drawing live pictures only on demand."""
import shutil
import subprocess
import time

import cv2
import numpy as np
import pytest

from homewatch import camera, recorder
from homewatch.camera import RtspSource
from homewatch.recorder import ClipWriter, EncoderChoice, encode_args
from tests.test_settings import post, saved, sc  # noqa: F401 - fixture reuse


# ---------------------------------------------------------------- choosing the encoder
def _fake_run(works):
    def run(cmd, **kw):
        codec = cmd[cmd.index("-c:v") + 1]
        return subprocess.CompletedProcess(cmd, 0 if codec in works else 1, b"", b"no device")
    return run


def test_probe_picks_first_working_card_encoder(monkeypatch):
    monkeypatch.setattr(recorder.subprocess, "run", _fake_run({"h264_amf", "h264_mf", "libx264"}))
    ch = EncoderChoice()
    assert ch.current() == "cpu"                      # nothing known yet: safe choice
    assert ch.probe(ffmpeg="ffmpeg") == ["amf", "mf", "cpu"]
    assert ch.current() == "amf"
    st = ch.status()
    assert st["gpu"] and st["current_name"] == "AMD (AMF)" and not st["probing"]
    ch.mark_failed("amf")
    assert ch.current() == "mf"
    ch.mark_failed("mf")
    assert ch.current() == "cpu"
    ch.mark_failed("cpu")                             # the processor is never dropped
    assert ch.current() == "cpu"


def test_probe_without_ffmpeg(monkeypatch):
    monkeypatch.setattr(recorder.shutil, "which", lambda name: None)
    ch = EncoderChoice()
    assert ch.probe() == [] and ch.current() == "cpu"


def test_probe_survives_ffmpeg_crash(monkeypatch):
    def boom(*a, **kw):
        raise OSError("cannot start")
    monkeypatch.setattr(recorder.subprocess, "run", boom)
    assert EncoderChoice().probe(ffmpeg="ffmpeg") == ["cpu"]


def test_fixed_choice_and_unknown_value():
    ch = EncoderChoice("nvenc")
    assert ch.current() == "nvenc"                    # used even before probing
    ch.mark_failed("nvenc")
    assert ch.current() == "cpu"
    assert EncoderChoice("bogus").preference == "auto"
    assert encode_args("cpu")[:2] == ["-c:v", "libx264"]
    assert "h264_amf" in encode_args("amf")


# ---------------------------------------------------------------- recording falls back
class FakeStdin:
    def __init__(self, fail_after=None):
        self.chunks, self.fail_after = [], fail_after

    def write(self, b):
        if self.fail_after is not None and len(self.chunks) >= self.fail_after:
            raise BrokenPipeError("encoder gone")
        self.chunks.append(b)

    def close(self):
        pass


class FakeProc:
    made = []

    def __init__(self, cmd, **kw):
        self.cmd = cmd
        codec = cmd[cmd.index("-c:v") + 1]
        self.stdin = FakeStdin(fail_after=2 if codec != "libx264" else None)
        FakeProc.made.append(self)

    def wait(self, timeout=None):
        return 0

    def kill(self):
        pass


def test_card_encoder_failure_restarts_clip_on_processor(monkeypatch, tmp_path):
    FakeProc.made = []
    monkeypatch.setattr(recorder.shutil, "which", lambda n: "ffmpeg")
    monkeypatch.setattr(recorder.subprocess, "Popen", FakeProc)
    ch = EncoderChoice("nvenc")
    w = ClipWriter(tmp_path / "a.mp4", 10, (64, 48), encoder=ch)
    assert w.encoder == "nvenc"
    frames = [np.full((48, 64, 3), i, np.uint8) for i in range(5)]
    for f in frames:
        w.write(f)
    w.close()
    assert w.encoder == "cpu" and "nvenc" in ch.failed
    first, second = FakeProc.made
    assert "h264_nvenc" in first.cmd and "libx264" in second.cmd
    # nothing lost: the processor's clip has every frame from the start
    assert second.stdin.chunks == [f.tobytes() for f in frames]
    # the next clip goes straight to the processor
    assert ClipWriter(tmp_path / "b.mp4", 10, (64, 48), encoder=ch).encoder == "cpu"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_real_clip_with_detected_encoder(tmp_path):
    ch = EncoderChoice()
    ch.probe()
    w = ClipWriter(tmp_path / "c.mp4", 10, (160, 120), encoder=ch)
    for i in range(20):
        w.write(np.full((120, 160, 3), i * 10, np.uint8))
    w.close()
    cap = cv2.VideoCapture(str(tmp_path / "c.mp4"))
    assert cap.isOpened() and cap.read()[0]
    cap.release()


# ---------------------------------------------------------------- decoding on the card
class FakeCap:
    calls = []
    hw_works = True

    def __init__(self, url, api=None, params=None):
        FakeCap.calls.append(params)
        self.params = params
        self.ok = not (params and not FakeCap.hw_works)

    def isOpened(self):
        return self.ok

    def get(self, prop):
        return 1.0 if self.params else 0.0

    def release(self):
        pass


def _source(hw=True):
    s = RtspSource.__new__(RtspSource)       # no reader thread
    s.url, s.want_hw, s.hw, s._hw_broken, s.hw_device = "rtsp://cam/1", hw, False, False, -1
    return s


def test_stream_opens_on_graphics_card(monkeypatch):
    FakeCap.calls, FakeCap.hw_works = [], True
    monkeypatch.setattr(camera.cv2, "VideoCapture", FakeCap)
    s = _source()
    assert s._open().isOpened() and s.hw
    assert FakeCap.calls[0][0] == cv2.CAP_PROP_HW_ACCELERATION


def test_stream_falls_back_to_processor(monkeypatch):
    FakeCap.calls, FakeCap.hw_works = [], False
    monkeypatch.setattr(camera.cv2, "VideoCapture", FakeCap)
    s = _source()
    assert s._open().isOpened() and not s.hw
    assert FakeCap.calls[0] and FakeCap.calls[1] is None
    FakeCap.calls = []
    s._open()                                    # remembers: straight to the processor
    assert FakeCap.calls == [None]


def test_decoding_switched_off(monkeypatch):
    FakeCap.calls = []
    monkeypatch.setattr(camera.cv2, "VideoCapture", FakeCap)
    s = _source(hw=False)
    s._open()
    assert FakeCap.calls == [None] and not s.hw


# ---------------------------------------------------------------- live pictures on demand
def test_live_picture_only_made_when_viewed(sc, monkeypatch):  # noqa: F811
    w = next(iter(sc.hw.workers.values()))
    made = []
    real = w._jpeg
    monkeypatch.setattr(w, "_jpeg", lambda img, q=80: made.append(1) or real(img, q))
    frame = np.zeros((360, 640, 3), np.uint8)
    for _ in range(10):
        w.process_frame(frame, time.time(), analyse=False)
    assert made == []                            # nobody watching: no compressing
    a = w.live_jpeg()
    assert a[:2] == b"\xff\xd8" and len(made) == 1
    assert w.live_jpeg() is a and len(made) == 1  # same frame: reused
    w.process_frame(frame, time.time(), analyse=False)
    assert w.live_jpeg() is not a and len(made) == 2


# ---------------------------------------------------------------- settings and system page
def test_gpu_settings_saved_and_shown(sc):  # noqa: F811
    page = sc.get("/settings/detection").text
    assert "Video on the graphics card" in page and 'name="hw_decode"' in page
    r = post(sc, "/settings/detection", gpu_section="1", video_encoder="cpu", device="auto",
             face_threshold="0.4", face_min_size="40")
    assert r.status_code == 200
    cfg = saved(sc)
    assert cfg.events.video_encoder == "cpu" and cfg.detection.hw_decode is False
    assert sc.hw.encoder.preference == "cpu"
    post(sc, "/settings/detection", gpu_section="1", hw_decode="1", video_encoder="nope", device="auto")
    cfg = saved(sc)
    assert cfg.detection.hw_decode is True and cfg.events.video_encoder == "auto"
    # a form without the section leaves both alone
    post(sc, "/settings/detection", device="auto")
    assert saved(sc).detection.hw_decode is True
    assert "Clip recording" in sc.get("/settings/system").text
    st = sc.hw.gpu_status()
    assert st["decode_enabled"] and st["cameras"][0]["decode"] == "cpu"


def test_failed_encoder_named_on_settings_page(sc):  # noqa: F811
    sc.hw.encoder.available = ["amf", "cpu"]
    sc.hw.encoder.mark_failed("amf")
    page = sc.get("/settings/detection").text
    assert "Now using: Processor (x264)" in page and "Stopped using AMD (AMF) after it failed" in page
