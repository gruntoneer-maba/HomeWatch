"""Shutting down HomeWatch from the web page closes the program only, and saves recordings first."""
import time

from homewatch.app import HomeWatch
from tests.conftest import FakeDetector, FakeFaceEngine
from tests.test_pipeline import run_scenario
from tests.test_settings import post, sc  # noqa: F401 - fixture reuse
from tests.test_two_streams import FakeSegments


def test_shutdown_button_only_when_launcher_allows(sc):  # noqa: F811
    assert "Shut down HomeWatch" not in sc.get("/settings/system").text
    r = post(sc, "/settings/system/shutdown")
    assert "can't shut itself down" in r.text
    calls = []
    sc.hw.shutdown = lambda: calls.append(1)
    page = sc.get("/settings/system").text
    assert "Shut down HomeWatch" in page and "The computer stays on" in page
    r = post(sc, "/settings/system/shutdown")
    assert calls == [1] and "Shutting down HomeWatch" in r.text and "computer stays on" in r.text


def test_shutdown_needs_csrf(sc):  # noqa: F811
    calls = []
    sc.hw.shutdown = lambda: calls.append(1)
    assert sc.post("/settings/system/shutdown").status_code == 400
    assert calls == []


def test_recording_in_progress_saved_on_stop(cfg, frames):
    hw = HomeWatch(cfg, detector=FakeDetector(), face_engine=FakeFaceEngine(), source_factory=lambda url: None)
    w = hw.workers["front_door"]
    seg = w.segments = FakeSegments()
    t = 1000.0
    for _ in range(40):
        w.process_frame(frames(), t); t += 0.1
    for _ in range(10):
        w.process_frame(frames(person=True), t); t += 0.1
    assert w.event is not None
    eid = w.event.id
    seg.running = False                      # what close() does on shutdown
    w._end_event(time.time(), final=True)    # run()'s finally block
    assert seg.calls, "clip joined straight away, not on a background thread"
    assert cfg.clip_file(hw.store.get(eid)["clip"]).read_bytes() == b"mp4"
    hw.notifier.close()


def test_pending_clip_joined_without_waiting_when_stopping(cfg, frames):
    hw = HomeWatch(cfg, detector=FakeDetector(), face_engine=FakeFaceEngine(), source_factory=lambda url: None)
    w = hw.workers["front_door"]
    seg = w.segments = FakeSegments()
    seg.SEGMENT = 30                          # would normally wait ~92 s for the last piece
    run_scenario(hw, frames)
    assert w._joins
    seg.running = False                       # HomeWatch closing: stop waiting
    start = time.monotonic()
    for j in w._joins:
        j.join(timeout=10)
    assert time.monotonic() - start < 5 and seg.calls
    hw.notifier.close()
