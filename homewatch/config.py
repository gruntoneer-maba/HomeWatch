"""Configuration loading (YAML -> dataclasses)."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DEFAULT_OBJECTS = ["person", "car", "truck", "motorcycle", "bicycle", "dog", "cat", "bird"]


@dataclass
class CameraConfig:
    name: str
    url: str
    enabled: bool = True
    analysis_fps: float = 5.0          # how often frames are analysed
    record_fps: float = 10.0           # fps of saved clips
    motion_threshold: float = 0.004    # fraction of frame that must change
    objects: list[str] = field(default_factory=lambda: list(DEFAULT_OBJECTS))
    min_confidence: float = 0.5
    face_recognition: bool = True
    record: bool = True
    notify: bool = True                # send this camera's events to Home Assistant / webhook
    # Optional polygon (list of [x, y] in 0..1) - detections outside are ignored
    zone: list[list[float]] | None = None

    @property
    def slug(self) -> str:
        return re.sub(r"[^a-z0-9]+", "_", self.name.lower()).strip("_") or "camera"


@dataclass
class DetectionConfig:
    model_dir: str = "models"
    object_model: str = "object_detection_yolox_2022nov.onnx"
    face_detect_model: str = "face_detection_yunet_2023mar.onnx"
    face_recognize_model: str = "face_recognition_sface_2021dec.onnx"
    face_match_threshold: float = 0.40   # cosine similarity; SFace's recommended value is 0.363
    face_min_size: int = 40              # px - ignore tiny faces
    device: str = "auto"                 # auto | directml | cuda | cpu (where object detection runs)
    use_cuda: bool = False               # older setting; same as device: cuda


@dataclass
class EventConfig:
    pre_roll_seconds: float = 3.0
    post_roll_seconds: float = 5.0
    max_event_seconds: float = 120.0
    retention_days: int = 14
    max_storage_gb: float = 0.0          # 0 = no limit; otherwise oldest clips go first


@dataclass
class MqttConfig:
    enabled: bool = False
    host: str = "localhost"
    port: int = 1883
    username: str | None = None
    password: str | None = None
    discovery_prefix: str = "homeassistant"
    base_topic: str = "homewatch"
    publish_snapshots: bool = True


@dataclass
class WebhookConfig:
    enabled: bool = False
    url: str = ""  # e.g. http://homeassistant.local:8123/api/webhook/homewatch


@dataclass
class WebConfig:
    # Loopback is the safe default; set host: 0.0.0.0 explicitly to expose on the LAN.
    host: str = "127.0.0.1"
    port: int = 8080
    username: str = "admin"
    password: str = ""           # required unless password_hash is set
    password_hash: str = ""      # werkzeug hash; used instead of password when set (Windows app)
    secret_key: str = ""         # generated and stored in data dir if empty


@dataclass
class UiConfig:
    title: str = "HomeWatch"             # shown in the sidebar and browser tab
    theme: str = "dark"                  # dark | light | auto
    live_layout: int = 4                 # default number of tiles on the Live page
    live_refresh_ms: int = 500           # picture refresh for large grids
    clock_24h: bool = True


LAYOUTS = (1, 2, 3, 4, 6, 8, 10, 12, 14, 16)
DEVICES = ("auto", "directml", "cuda", "cpu")


def login_configured(web: "WebConfig") -> bool:
    """A login is set up: a password hash, or a plain password of 8+ characters."""
    return bool(web.password_hash) or len(web.password) >= 8


@dataclass
class Config:
    data_dir: str = "data"
    cameras: list[CameraConfig] = field(default_factory=list)
    detection: DetectionConfig = field(default_factory=DetectionConfig)
    events: EventConfig = field(default_factory=EventConfig)
    mqtt: MqttConfig = field(default_factory=MqttConfig)
    webhook: WebhookConfig = field(default_factory=WebhookConfig)
    web: WebConfig = field(default_factory=WebConfig)
    ui: UiConfig = field(default_factory=UiConfig)
    recordings_dir: str = ""  # where clips go; empty = <data_dir>/clips (e.g. set to a big D: drive)
    source: str = ""  # path of the YAML file this was loaded from (not a YAML option)

    @property
    def data_path(self) -> Path:
        return Path(self.data_dir)

    @property
    def clips_path(self) -> Path:
        return Path(self.recordings_dir) if self.recordings_dir else self.data_path / "clips"

    def clip_file(self, rel: str) -> Path:
        """Event clips are stored as 'clips/<camera>/<day>/<id>.mp4' relative to clips_path's parent."""
        rel = (rel or "").replace("\\", "/")
        return self.clips_path / rel.removeprefix("clips/")


_ENV = re.compile(r"\$\{([A-Z0-9_]+)(?::-([^}]*))?\}")


def _expand_env(value: Any) -> Any:
    """Replace ${VAR} or ${VAR:-default} in strings so secrets can live in env vars."""
    if isinstance(value, str):
        return _ENV.sub(lambda m: os.environ.get(m.group(1), m.group(2) or ""), value)
    if isinstance(value, list):
        return [_expand_env(v) for v in value]
    if isinstance(value, dict):
        return {k: _expand_env(v) for k, v in value.items()}
    return value


def _build(cls, data: dict | None):
    data = data or {}
    known = {f for f in cls.__dataclass_fields__}
    unknown = set(data) - known
    if unknown:
        raise ValueError(f"Unknown {cls.__name__} option(s): {', '.join(sorted(unknown))}")
    return cls(**data)


def load_config(path: str | os.PathLike) -> Config:
    raw = _expand_env(yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {})
    cams = [_build(CameraConfig, c) for c in raw.pop("cameras", [])]
    cfg = Config(
        data_dir=raw.pop("data_dir", "data"),
        cameras=cams,
        detection=_build(DetectionConfig, raw.pop("detection", None)),
        events=_build(EventConfig, raw.pop("events", None)),
        mqtt=_build(MqttConfig, raw.pop("mqtt", None)),
        webhook=_build(WebhookConfig, raw.pop("webhook", None)),
        web=_build(WebConfig, raw.pop("web", None)),
        ui=_build(UiConfig, raw.pop("ui", None)),
        recordings_dir=str(raw.pop("recordings_dir", "") or ""),
        source=str(path),
    )
    if raw:
        raise ValueError(f"Unknown top-level option(s): {', '.join(sorted(raw))}")
    slugs = [c.slug for c in cams]
    if len(slugs) != len(set(slugs)):
        raise ValueError("Camera names must be unique")
    return cfg


def _yaml_str(value: str) -> str:
    import json

    return json.dumps(value)  # a JSON string is a valid YAML double-quoted string


def append_camera(path: str | os.PathLike, cam: CameraConfig) -> None:
    """Add a camera to the `cameras:` list of a config file, keeping its comments.

    The new file is checked with load_config before it replaces the old one.
    """
    path = Path(path)
    lines = path.read_text(encoding="utf-8").splitlines()
    entry = [f"- name: {_yaml_str(cam.name)}", f"  url: {_yaml_str(cam.url)}",
             f"  objects: [{', '.join(cam.objects)}]"]
    if not cam.face_recognition:
        entry.append("  face_recognition: false")
    at = next((i for i, l in enumerate(lines) if re.match(r"^cameras\s*:", l)), None)
    if at is None:
        lines += ["", "cameras:"] + ["  " + e for e in entry]
    elif re.match(r"^cameras\s*:\s*\[\s*\]\s*(#.*)?$", lines[at]):
        lines[at:at + 1] = ["cameras:"] + ["  " + e for e in entry]
    else:
        # Match the indentation of the existing list items, and add after the last one.
        indent, last = "  ", at
        for i in range(at + 1, len(lines)):
            line = lines[i]
            if line.strip() and not line[0].isspace() and not line.lstrip().startswith("#"):
                break  # next top-level key
            m = re.match(r"^(\s*)- ", line)
            if m and not line.lstrip().startswith("#"):
                indent = m.group(1)
            if line.strip() and not line.lstrip().startswith("#"):
                last = i
        lines[last + 1:last + 1] = [indent + e for e in entry]
    text = "\n".join(lines) + "\n"
    tmp = path.with_suffix(".check.yaml")
    tmp.write_text(text, encoding="utf-8")
    try:
        cfg = load_config(tmp)
        if not any(c.slug == cam.slug for c in cfg.cameras):
            raise ValueError("The camera didn't end up in the settings file")
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(path)


# --------------------------------------------------------------------------- saving
def config_dict(cfg: Config) -> dict:
    from dataclasses import asdict

    d = asdict(cfg)
    d.pop("source", None)
    for cam in d["cameras"]:
        if not cam.get("zone"):
            cam.pop("zone", None)
    return d


def _keep_env_refs(new: Any, raw: Any) -> Any:
    """Where the file said ${VAR} and the value is unchanged, keep ${VAR} so secrets stay in env vars."""
    if isinstance(new, dict) and isinstance(raw, dict):
        return {k: _keep_env_refs(v, raw.get(k)) for k, v in new.items()}
    if isinstance(new, list) and isinstance(raw, list):
        if new and isinstance(new[0], dict) and "name" in new[0]:  # cameras: match by name
            by_name = {r.get("name"): r for r in raw if isinstance(r, dict)}
            return [_keep_env_refs(v, by_name.get(v.get("name"))) for v in new]
        return [_keep_env_refs(v, r) for v, r in zip(new, raw)] + new[len(raw):]
    if isinstance(raw, str) and "${" in raw and _expand_env(raw) == new:
        return raw
    return new


def save_config(cfg: Config, path: str | os.PathLike | None = None) -> Path:
    """Write the settings to YAML (used by the web Settings pages).

    - values that came from ${ENV_VARS} are written back as ${ENV_VARS}, never as the secret
    - the first web save keeps the hand-written file as config.yaml.bak
    - the new file is checked with load_config before it replaces the old one
    """
    path = Path(path or cfg.source or "config.yaml")
    data = config_dict(cfg)
    if path.exists():
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            raw = {}
        data = _keep_env_refs(data, raw)
        backup = path.with_name(path.name + ".bak")
        text = path.read_text(encoding="utf-8")
        if not backup.exists() and not text.startswith(SAVED_HEADER):
            backup.write_text(text, encoding="utf-8")
    text = SAVED_HEADER + yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=120)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    try:
        load_config(tmp)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, path)
    cfg.source = str(path)
    return path


SAVED_HEADER = ("# HomeWatch settings - managed from the web page (Settings).\n"
                "# You can still edit this file by hand; restart HomeWatch afterwards.\n")
