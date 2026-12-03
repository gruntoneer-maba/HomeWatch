"""Download the ONNX models (all from the OpenCV model zoo, Apache-2.0 licensed)."""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path

import requests

from .config import DetectionConfig

log = logging.getLogger(__name__)

# Pinned to one commit of the model zoo, and every download is checked against the
# SHA-256 from that commit's Git LFS pointer, so a changed or tampered file is refused.
ZOO_COMMIT = "48b10fa505aeb51fbd127fc60a5c660040e823b7"
ZOO = f"https://github.com/opencv/opencv_zoo/raw/{ZOO_COMMIT}/models"
URLS = {
    "object_detection_yolox_2022nov.onnx": f"{ZOO}/object_detection_yolox/object_detection_yolox_2022nov.onnx",
    "face_detection_yunet_2023mar.onnx": f"{ZOO}/face_detection_yunet/face_detection_yunet_2023mar.onnx",
    "face_recognition_sface_2021dec.onnx": f"{ZOO}/face_recognition_sface/face_recognition_sface_2021dec.onnx",
}
SHA256 = {
    "object_detection_yolox_2022nov.onnx": "c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063",
    "face_detection_yunet_2023mar.onnx": "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
    "face_recognition_sface_2021dec.onnx": "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79",
}


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_models(cfg: DetectionConfig) -> dict[str, Path]:
    d = Path(cfg.model_dir)
    d.mkdir(parents=True, exist_ok=True)
    paths = {}
    for key, name in (("object", cfg.object_model), ("face_detect", cfg.face_detect_model),
                      ("face_recognize", cfg.face_recognize_model)):
        p = d / name
        if not p.exists() or p.stat().st_size < 10_000:
            url = URLS.get(name)
            if not url:
                raise FileNotFoundError(f"Model {p} missing and no download URL known")
            log.info("Downloading %s ...", name)
            tmp = p.with_suffix(".part")
            try:
                with requests.get(url, stream=True, timeout=(10, 120), allow_redirects=True) as response:
                    response.raise_for_status()
                    if response.url.split(":", 1)[0].lower() != "https":
                        raise RuntimeError("Model download redirected to a non-HTTPS URL")
                    with tmp.open("wb") as output:
                        for chunk in response.iter_content(chunk_size=1024 * 1024):
                            if chunk:
                                output.write(chunk)
                if tmp.stat().st_size < 10_000:  # got an error page instead of a model
                    raise RuntimeError(f"Download of {name} was unexpectedly small")
                expected = SHA256.get(name)
                if expected and sha256_of(tmp) != expected:
                    raise RuntimeError(f"Download of {name} doesn't match its known SHA-256 - refusing to use it")
                tmp.replace(p)
            except Exception:
                tmp.unlink(missing_ok=True)
                raise
        paths[key] = p
    return paths


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    for k, v in ensure_models(DetectionConfig()).items():
        print(k, v)
