"""Tests for the fixes from the December 2026 security review."""
import hashlib

import pytest
from werkzeug.security import generate_password_hash

from homewatch import models
from homewatch.config import DetectionConfig, MqttConfig, WebhookConfig
from homewatch.notify import Notifier
from homewatch.throttle import LoginThrottle
from tests.test_web import client, login  # noqa: F401 - fixture reuse


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_throttle_locks_after_repeated_failures_and_resets_on_success():
    clock = FakeClock()
    t = LoginThrottle(free_attempts=3, base_lock=30, max_lock=120, clock=clock)
    assert [t.failed("1.2.3.4") for _ in range(2)] == [0, 0]
    assert t.failed("1.2.3.4") == 30          # 3rd failure locks for 30s
    assert t.retry_after("1.2.3.4") == 30
    assert t.retry_after("5.6.7.8") == 0      # other addresses unaffected
    clock.t += 31
    assert t.retry_after("1.2.3.4") == 0
    assert t.failed("1.2.3.4") == 60          # doubles
    clock.t += 61
    assert t.failed("1.2.3.4") == 120 and t.failed("1.2.3.4") == 120  # capped
    t.succeeded("1.2.3.4")
    assert t.retry_after("1.2.3.4") == 0 and t.failed("1.2.3.4") == 0


def test_login_is_locked_out_after_repeated_wrong_passwords(client):
    for _ in range(5):
        client.post("/login", data={"username": "admin", "password": "wrong"})
    r = client.post("/login", data={"username": "admin", "password": "testpassword"})
    assert r.status_code == 429 and "Too many wrong passwords" in r.text
    assert client.get("/").status_code == 302   # still not signed in


def test_changing_password_signs_out_existing_sessions(client):
    login(client)
    assert client.get("/").status_code == 200
    client.hw.cfg.web.password = "a-brand-new-password"
    assert client.get("/").status_code == 302
    assert client.get("/api/events").status_code == 401


def test_password_reset_to_hash_signs_out_sessions(client):
    login(client)
    client.hw.cfg.web.password_hash = generate_password_hash("reset-value")
    assert client.get("/").status_code == 302


def test_security_headers(client):
    r = client.get("/login")
    assert r.headers["X-Frame-Options"] == "DENY"
    assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
    assert r.headers["X-Content-Type-Options"] == "nosniff"


def test_api_limit_is_clamped(client):
    login(client)
    assert client.get("/api/events?limit=-1").status_code == 200
    assert len(client.get("/api/events?limit=-1").json) <= 1


def test_live_streams_are_capped(client, monkeypatch):
    import homewatch.web as web

    login(client)
    if not client.hw.workers:
        pytest.skip("no camera workers in this fixture")
    slug = next(iter(client.hw.workers))
    opened = [client.get(f"/stream/{slug}", buffered=False) for _ in range(web.MAX_LIVE_STREAMS)]
    assert all(r.status_code == 200 for r in opened)
    assert client.get(f"/stream/{slug}").status_code == 503
    for r in opened:
        r.close()
    assert client.get(f"/stream/{slug}", buffered=False).status_code == 200


def test_model_download_rejects_wrong_checksum(tmp_path, monkeypatch):
    payload = b"x" * 20_000

    class FakeResponse:
        url = "https://example.invalid/model.onnx"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def raise_for_status(self):
            pass

        def iter_content(self, chunk_size):
            yield payload

    monkeypatch.setattr(models.requests, "get", lambda *a, **k: FakeResponse())
    with pytest.raises(RuntimeError, match="SHA-256"):
        models.ensure_models(DetectionConfig(model_dir=str(tmp_path)))
    assert not list(tmp_path.glob("*.onnx")) and not list(tmp_path.glob("*.part"))

    name = DetectionConfig().face_detect_model
    monkeypatch.setitem(models.SHA256, DetectionConfig().object_model, hashlib.sha256(payload).hexdigest())
    with pytest.raises(RuntimeError, match=name):  # first model accepted, the next one refused
        models.ensure_models(DetectionConfig(model_dir=str(tmp_path)))
    assert (tmp_path / DetectionConfig().object_model).exists()


def test_webhook_secret_not_logged():
    url = "http://ha.local:8123/api/webhook/homewatch-9f8e7d6c5b4a"
    n = Notifier(MqttConfig(enabled=False), WebhookConfig(enabled=True, url=url), [])
    try:
        text = n._redact(RuntimeError(f"Connection refused for url: {url}"))
        assert "9f8e7d6c5b4a" not in text and "<webhook" in text
    finally:
        n.close()


def test_live_stream_never_cached(client):
    """A cached stream shows one frozen picture: the browser must open a new stream each time."""
    from pathlib import Path

    login(client)
    if not client.hw.workers:
        pytest.skip("no camera workers in this fixture")
    slug = next(iter(client.hw.workers))
    r = client.get(f"/stream/{slug}?t=123", buffered=False)
    assert r.status_code == 200 and "no-store" in r.headers["Cache-Control"]
    r.close()
    js = (Path(__file__).parent.parent / "homewatch/static/live.js").read_text()
    assert "/stream/${encodeURIComponent(img.dataset.slug)}?t=${Date.now()}" in js
