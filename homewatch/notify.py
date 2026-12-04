"""Home Assistant integration: MQTT (with auto-discovery) and/or a webhook."""
from __future__ import annotations

import json
import logging
import queue
import socket
import threading
import time
import uuid

from .config import CameraConfig, EmailConfig, MqttConfig, WebhookConfig

log = logging.getLogger(__name__)

try:
    import paho.mqtt.client as paho
except ImportError:  # pragma: no cover - optional dependency
    paho = None


class MqttPublisher:
    def __init__(self, cfg: MqttConfig, cameras: list[CameraConfig]):
        if paho is None:
            raise RuntimeError("MQTT enabled but paho-mqtt is not installed (pip install paho-mqtt)")
        self.cfg = cfg
        self.cameras = cameras
        self.avail = f"{cfg.base_topic}/status"
        # A broker disconnects a client when another one connects with the same ID, and both
        # then keep reconnecting. So each copy of HomeWatch gets its own ID.
        client_id = f"homewatch-{socket.gethostname()[:20]}-{uuid.uuid4().hex[:6]}"
        try:
            self.client = paho.Client(paho.CallbackAPIVersion.VERSION2, client_id=client_id)
        except AttributeError:  # paho < 2
            self.client = paho.Client(client_id=client_id)
        if cfg.username:
            self.client.username_pw_set(cfg.username, cfg.password)
        self.client.will_set(self.avail, "offline", retain=True)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self._connected_once = False
        self.client.reconnect_delay_set(1, 60)
        self.client.connect_async(cfg.host, cfg.port, keepalive=60)
        self.client.loop_start()

    def _on_connect(self, client, *_args, **_kw):
        log.log(logging.DEBUG if self._connected_once else logging.INFO,
                "MQTT connected to %s:%s", self.cfg.host, self.cfg.port)
        self._connected_once = True
        client.publish(self.avail, "online", retain=True)
        for cam in self.cameras:
            self._discovery(cam)

    def _on_disconnect(self, _client, _userdata, *args, **_kw):
        # paho 2: (flags, reason_code, properties); paho 1: (rc)
        reason = args[1] if len(args) >= 2 else (args[0] if args else "")
        if str(reason) not in ("0", "Success", "Normal disconnection"):
            log.warning("MQTT connection to %s:%s lost (%s) - reconnecting", self.cfg.host, self.cfg.port, reason)

    def _discovery(self, cam: CameraConfig):
        p, b, s = self.cfg.discovery_prefix, self.cfg.base_topic, cam.slug
        device = {"identifiers": [f"homewatch_{s}"], "name": f"HomeWatch {cam.name}",
                  "manufacturer": "HomeWatch", "model": "CCTV camera"}
        common = {"availability_topic": self.avail, "device": device}
        entities = [
            ("binary_sensor", "motion", {"name": "Motion", "device_class": "motion"}),
            ("binary_sensor", "person", {"name": "Person", "device_class": "occupancy"}),
            ("binary_sensor", "unknown_face", {"name": "Unknown face", "icon": "mdi:account-question"}),
            ("sensor", "last_person", {"name": "Last recognised person", "icon": "mdi:account-check"}),
            ("sensor", "last_object", {"name": "Last detected object", "icon": "mdi:cctv"}),
        ]
        for component, key, extra in entities:
            cfg = {**common, **extra, "unique_id": f"homewatch_{s}_{key}", "state_topic": f"{b}/{s}/{key}"}
            if component == "binary_sensor":
                cfg.update(payload_on="ON", payload_off="OFF")
            self.client.publish(f"{p}/{component}/homewatch_{s}/{key}/config", json.dumps(cfg), retain=True)
        if self.cfg.publish_snapshots:
            cam_cfg = {**common, "name": "Snapshot", "unique_id": f"homewatch_{s}_snapshot",
                       "topic": f"{b}/{s}/snapshot"}
            self.client.publish(f"{p}/camera/homewatch_{s}/snapshot/config", json.dumps(cam_cfg), retain=True)

    def state(self, cam: CameraConfig, key: str, value: str, retain: bool = True):
        self.client.publish(f"{self.cfg.base_topic}/{cam.slug}/{key}", value, retain=retain)

    def snapshot(self, cam: CameraConfig, jpeg: bytes):
        if self.cfg.publish_snapshots:
            self.client.publish(f"{self.cfg.base_topic}/{cam.slug}/snapshot", jpeg, retain=True)

    def event(self, cam: CameraConfig, payload: dict):
        self.client.publish(f"{self.cfg.base_topic}/{cam.slug}/event", json.dumps(payload))

    def close(self):
        self.client.publish(self.avail, "offline", retain=True)
        self.client.loop_stop()
        self.client.disconnect()


class Notifier:
    """Fan-out of camera events. Runs on its own thread so slow networks never stall video."""

    def __init__(self, mqtt_cfg: MqttConfig, webhook_cfg: WebhookConfig, cameras: list[CameraConfig],
                 email_cfg: EmailConfig | None = None):
        from .mailer import EmailAlerts

        self.email = EmailAlerts(email_cfg or EmailConfig())
        self.mqtt = MqttPublisher(mqtt_cfg, cameras) if mqtt_cfg.enabled else None
        self.webhook = webhook_cfg if webhook_cfg.enabled and webhook_cfg.url else None
        self.q: queue.Queue = queue.Queue(maxsize=500)
        self.listeners = []  # callables(cam, kind, payload) - used by the web UI / tests
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, name="notifier", daemon=True)
        self._t.start()

    def reconfigure(self, mqtt_cfg: MqttConfig, webhook_cfg: WebhookConfig, cameras: list[CameraConfig],
                    email_cfg: EmailConfig | None = None):
        """Apply new MQTT / webhook / email settings from the Settings page without a restart."""
        if email_cfg is not None:
            self.email.cfg = email_cfg
        old, self.mqtt = self.mqtt, None
        if old:
            try:
                old.close()
            except Exception:  # noqa: BLE001
                pass
        self.webhook = webhook_cfg if webhook_cfg.enabled and webhook_cfg.url else None
        if mqtt_cfg.enabled:
            self.mqtt = MqttPublisher(mqtt_cfg, cameras)

    # --- public API used by camera workers -------------------------------------------
    def state(self, cam: CameraConfig, key: str, on: bool | str):
        value = ("ON" if on else "OFF") if isinstance(on, bool) else on
        self._put(("state", cam, key, value))

    def event(self, cam: CameraConfig, kind: str, payload: dict, snapshot: bytes | None = None):
        self._put(("event", cam, kind, {"type": kind, "camera": cam.name, "time": time.time(), **payload},
                   snapshot))

    # ---------------------------------------------------------------------------------
    def _put(self, item):
        try:
            self.q.put_nowait(item)
        except queue.Full:
            log.warning("Notification queue full - dropping %s", item[0])

    def _run(self):
        import requests  # local import keeps module import cheap

        while not self._stop.is_set():
            try:
                item = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                mqtt, webhook = self.mqtt, self.webhook   # either may be swapped by reconfigure()
                if item[0] == "state":
                    _, cam, key, value = item
                    if mqtt:
                        mqtt.state(cam, key, value)
                    continue
                _, cam, kind, payload, snap = item
                for fn in self.listeners:
                    fn(cam, kind, payload)
                if not getattr(cam, "notify", True):
                    continue  # alerts switched off for this camera
                self.email.offer(cam, kind, payload, snap)   # queued; sent on its own thread
                if mqtt:
                    mqtt.event(cam, payload)
                    if snap:
                        mqtt.snapshot(cam, snap)
                if webhook:
                    requests.post(webhook.url, json=payload, timeout=5)
            except Exception as e:  # noqa: BLE001 - never let notifications kill the thread
                log.warning("Notification failed: %s", self._redact(e))

    def _redact(self, err: Exception) -> str:
        """Error text without the webhook address: Home Assistant webhook IDs are secrets."""
        text = f"{type(err).__name__}: {err}"
        if self.webhook and self.webhook.url:
            text = text.replace(self.webhook.url, "<webhook url>")
            webhook_id = self.webhook.url.rstrip("/").rsplit("/", 1)[-1]
            if len(webhook_id) >= 8:
                text = text.replace(webhook_id, "<webhook id>")
        return text

    def close(self):
        self._stop.set()
        self._t.join(timeout=2)
        self.email.close()
        if self.mqtt:
            self.mqtt.close()
