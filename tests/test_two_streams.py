"""Two streams per camera: watch the small one, record the main one by copying it."""
import shutil
import subprocess
import time

import cv2
import pytest

from homewatch import camera, web_settings
from homewatch.app import HomeWatch
from homewatch.recorder import SegmentRecorder
from homewatch.streams import main_stream_for, sub_stream_for
from tests.conftest import FakeDetector, FakeFaceEngine
from tests.test_pipeline import run_scenario
from tests.test_settings import post, saved, sc  # noqa: F401 - fixture reuse


@pytest.mark.parametrize("main, sub", [
    ("rtsp://a@10.0.0.5:554/cam/realmonitor?channel=3&subtype=0", "rtsp://a@10.0.0.5:554/cam/realmonitor?channel=3&subtype=1"),
    ("rtsp://a@10.0.0.5:554/Streaming/Channels/101", "rtsp://a@10.0.0.5:554/Streaming/Channels/102"),
    ("rtsp://a@10.0.0.5:554/Streaming/Channels/1201", "rtsp://a@10.0.0.5:554/Streaming/Channels/1202"),
    ("rtsp://a@10.0.0.5:554/h264Preview_01_main", "rtsp://a@10.0.0.5:554/h264Preview_01_sub"),
    ("rtsp://a@10.0.0.5:554/stream1", "rtsp://a@10.0.0.5:554/stream2"),
    ("rtsp://a@10.0.0.5:554/h264/ch1/main/av_stream", "rtsp://a@10.0.0.5:554/h264/ch1/sub/av_stream"),
])
def test_stream_pairs(main, sub):
    assert sub_stream_for(main) == sub
    assert main_stream_for(sub) == main


def test_unknown_brand():
    assert sub_stream_for("rtsp://10.0.0.5/live") is None
    assert main_stream_for("rtsp://10.0.0.5/live") is None


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_segments_copied_and_joined(tmp_path):
    src = tmp_path / "cam.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10",
                    "-t", "7", "-c:v", "libx264", "-g", "10", "-pix_fmt", "yuv420p", str(src)], check=True)
    rec = SegmentRecorder(str(src), tmp_path / "seg", keep_seconds=600, name="test")
    t0 = time.time()
    for _ in range(150):
        if rec.proc and rec.proc.poll() is not None:
            break
        time.sleep(0.1)
    rec.close()
    segs = rec.segments()
    assert len(segs) >= 3
    out = tmp_path / "clip.mp4"
    assert rec.save_clip(t0 - 5, time.time(), out)
    cap = cv2.VideoCapture(str(out))
    frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    assert cap.isOpened() and frames >= 20 and int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)) == 320
    cap.release()
    assert not list(out.parent.glob("*.txt")) and not list(out.parent.glob("*.part.mp4"))
    assert not rec.save_clip(t0 - 500, t0 - 400, tmp_path / "none.mp4")       # nothing that old


class FakeSegments:
    SEGMENT = 0
    running = True

    def __init__(self, ok=True):
        self.ok, self.calls = ok, []

    def save_clip(self, start, end, out):
        self.calls.append((start, end, out))
        if self.ok:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"mp4")
        return self.ok

    def close(self):
        pass


@pytest.mark.parametrize("ok", [True, False])
def test_event_clip_from_main_stream(cfg, frames, monkeypatch, ok):
    monkeypatch.setattr(camera.time, "sleep", lambda s: None)
    hw = HomeWatch(cfg, detector=FakeDetector(), face_engine=FakeFaceEngine(), source_factory=lambda url: None)
    w = hw.workers["front_door"]
    w.segments = FakeSegments(ok)
    run_scenario(hw, frames)
    ev = hw.store.search()[0]
    for _ in range(50):
        if w.segments.calls and (ok or hw.store.get(ev["id"])["clip"] == ""):
            break
        time.sleep(0.05)
    start, end, out = w.segments.calls[0]
    assert end > start and len(w.preroll.frames) == 0           # no frames kept for clips
    ev = hw.store.get(ev["id"])
    if ok:
        assert out == cfg.clip_file(ev["clip"]) and out.read_bytes() == b"mp4"
    else:
        assert ev["clip"] == ""                                 # no broken clip link
    hw.notifier.close()


def test_camera_page_and_switch_all(sc, monkeypatch):  # noqa: F811
    page = sc.get("/settings/cameras/front_door").text
    assert 'name="record_url"' in page and "Use stream1" in page      # fixture camera uses .../stream2
    assert "Switch to two streams" not in sc.get("/settings/cameras").text   # already on a small stream
    # a camera on its main stream gets switched once its small stream answers
    cam = sc.hw.cfg.cameras[0]
    sc.hw.update_camera(cam.slug, web_settings.replace(cam, url="rtsp://admin:cam-secret@192.168.1.50:554/stream1"))
    assert "Switch to two streams" in sc.get("/settings/cameras").text
    monkeypatch.setattr(web_settings, "stream_answers", lambda url: url.endswith("/stream2"))
    r = post(sc, "/settings/cameras/two-streams")
    assert "recording the main stream for: Front Door" in r.text
    c = saved(sc).cameras[0]
    assert c.url.endswith("/stream2") and c.record_url == "rtsp://admin:cam-secret@192.168.1.50:554/stream1"
    assert "two streams" in sc.get("/settings/cameras").text
    exported = sc.get("/settings/system/config.json").text
    assert "cam-secret" not in exported and "/stream1" in exported


def test_record_url_reuses_camera_password(sc):  # noqa: F811
    r = post(sc, "/settings/cameras/save", old_slug="front_door", name="Front Door",
             url="rtsp://admin@192.168.1.50:554/stream2", password="",
             record_url="rtsp://admin@192.168.1.50:554/stream1", objects="person", record="on", enabled="on")
    assert r.status_code == 200
    c = saved(sc).cameras[0]
    assert c.record_url == "rtsp://admin:cam-secret@192.168.1.50:554/stream1"
    assert c.url == "rtsp://admin:cam-secret@192.168.1.50:554/stream2"
