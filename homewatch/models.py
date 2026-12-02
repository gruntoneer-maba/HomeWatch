"""Download the ONNX models (all from the OpenCV model zoo, Apache-2.0 licensed)."""
from __future__ import annotations

import logging
from pathlib import Path

import requests

from .config import DetectionConfig

log = logging.getLogger(__name__)

ZOO = "https://github.com/opencv/opencv_zoo/raw/main/models"
URLS = {
    "object_detection_yolox_2022nov.onnx": f"{ZOO}/object_detection_yolox/object_detection_yolox_2022nov.onnx",
    "face_detection_yunet_2023mar.onnx": f"{ZOO}/face_detection_yunet/face_detection_yunet_2023mar.onnx",
    "face_recognition_sface_2021dec.onnx": f"{ZOO}/face_recognition_sface/face_recognition_sface_2021dec.onnx",
}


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
                tmp.rename(p)
            except Exception:
                tmp.unlink(missing_ok=True)
                raise
        paths[key] = p
    return paths


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    for k, v in ensure_models(DetectionConfig()).items():
        print(k, v)
