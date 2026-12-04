import json
import shutil
import subprocess

import pytest

from homewatch.app import HomeWatch
from tests.conftest import FakeDetector, FakeFaceEngine


def run_scenario(hw, frames, who=0):
    w = hw.workers["front_door"]
    t = 1000.0
    for _ in range(40):            # empty scene - background model learns
        w.process_frame(frames(), t); t += 0.1
    for _ in range(30):            # someone walks in
        w.process_frame(frames(person=True, who=who), t); t += 0.1
    for _ in range(40):            # they leave; post-roll (2s) expires
        w.process_frame(frames(), t); t += 0.1
    return w


@pytest.fixture
def hw(cfg):
    h = HomeWatch(cfg, detector=FakeDetector(), face_engine=FakeFaceEngine(),
                  source_factory=lambda url: None)
    seen = []
    h.notifier.listeners.append(lambda cam, kind, payload: seen.append((kind, payload)))
    h.seen = seen
    yield h
    h.notifier.close()


def _wait(hw, n):
    import time
    for _ in range(50):
        if len(hw.seen) >= n:
            return
        time.sleep(0.05)


def test_unknown_person_event(hw, frames, cfg):
    w = run_scenario(hw, frames)
    assert w.event is None
    evs = hw.store.search()
    assert len(evs) == 1
    ev = evs[0]
    assert ev["labels"] == ["person"] and ev["people"] == []
    assert ev["unknown_faces"] == 1 and ev["ended"]
    _wait(hw, 3)
    kinds = [k for k, _ in hw.seen]
    assert kinds == ["event_start", "unknown_face", "event_end"]
    clip = cfg.data_path / ev["clip"]
    assert clip.exists() and clip.stat().st_size > 1000
    if shutil.which("ffprobe"):
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
                              "-show_entries", "stream=codec_name,nb_read_frames", "-of", "json", str(clip)],
                             capture_output=True, text=True, check=True)
        s = json.loads(out.stdout)["streams"][0]
        assert s["codec_name"] == "h264"
        # 1s pre-roll (10) + 30 person frames + ~2s post-roll (20)
        assert 50 <= int(s["nb_read_frames"]) <= 65
    assert (cfg.data_path / "snapshots" / ev["snapshot"]).exists()
    assert len(hw.store.unknown_faces(ev["id"])) == 1


def test_known_person_recognised(hw, frames):
    face = FakeFaceEngine().find_faces(frames(person=True, who=2))[0]
    hw.facedb.add("Mihai", face)
    run_scenario(hw, frames, who=2)
    ev = hw.store.search()[0]
    assert ev["people"] == ["Mihai"] and ev["unknown_faces"] == 0
    _wait(hw, 3)
    assert ("known_person" in [k for k, _ in hw.seen])


def test_no_event_without_detection(hw, frames):
    w = hw.workers["front_door"]
    for i in range(60):
        w.process_frame(frames(), 1000 + i * 0.1)
    assert hw.store.search() == []
    assert w.live_jpeg()[:2] == b"\xff\xd8"


def test_retention(hw, frames, cfg):
    run_scenario(hw, frames)        # event at t~1000 (1970) -> way past retention
    ev = hw.store.search()[0]
    assert hw.cleanup() == 1
    assert not (cfg.data_path / ev["clip"]).exists()
    assert hw.store.search() == []


def test_ffmpeg_starts_without_a_console_window_on_windows(tmp_path, monkeypatch):
    """The Windows app has no console, so each ffmpeg would otherwise pop up a CMD window."""
    import subprocess

    from homewatch import recorder

    seen = {}

    class FakeProc:
        stdin = None
        def __init__(self, cmd, **kw):
            seen.update(kw)

    monkeypatch.setattr(recorder.shutil, "which", lambda name: "ffmpeg")
    monkeypatch.setattr(recorder.subprocess, "Popen", FakeProc)
    monkeypatch.setattr(recorder.os, "name", "nt")
    recorder.ClipWriter(tmp_path / "a.mp4", 10, (64, 48))
    assert seen["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    monkeypatch.setattr(recorder.os, "name", "posix")
    seen.clear()
    recorder.ClipWriter(tmp_path / "b.mp4", 10, (64, 48))
    assert "creationflags" not in seen
