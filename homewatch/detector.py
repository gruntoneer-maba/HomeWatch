"""Object detection with YOLOX (Apache-2.0) via OpenCV DNN - no PyTorch needed."""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Protocol

import cv2
import numpy as np

log = logging.getLogger(__name__)

COCO_CLASSES = [
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat",
    "traffic light", "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat", "dog",
    "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe", "backpack", "umbrella",
    "handbag", "tie", "suitcase", "frisbee", "skis", "snowboard", "sports ball", "kite",
    "baseball bat", "baseball glove", "skateboard", "surfboard", "tennis racket", "bottle",
    "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple", "sandwich", "orange",
    "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair", "couch", "potted plant",
    "bed", "dining table", "toilet", "tv", "laptop", "mouse", "remote", "keyboard", "cell phone",
    "microwave", "oven", "toaster", "sink", "refrigerator", "book", "clock", "vase", "scissors",
    "teddy bear", "hair drier", "toothbrush",
]


@dataclass
class Detection:
    label: str
    confidence: float
    box: tuple[int, int, int, int]  # x1, y1, x2, y2 in frame pixels

    @property
    def center(self) -> tuple[float, float]:
        x1, y1, x2, y2 = self.box
        return (x1 + x2) / 2, (y1 + y2) / 2


class ObjectDetector(Protocol):
    def detect(self, frame: np.ndarray, min_confidence: float) -> list[Detection]: ...


def letterbox(img: np.ndarray, size: int = 640) -> tuple[np.ndarray, float]:
    h, w = img.shape[:2]
    r = min(size / h, size / w)
    resized = cv2.resize(img, (int(w * r), int(h * r)), interpolation=cv2.INTER_LINEAR)
    out = np.full((size, size, 3), 114, dtype=np.uint8)
    out[: resized.shape[0], : resized.shape[1]] = resized
    return out, r


def _grids(size: int, strides=(8, 16, 32)) -> tuple[np.ndarray, np.ndarray]:
    grids, exp = [], []
    for s in strides:
        n = size // s
        xv, yv = np.meshgrid(np.arange(n), np.arange(n))
        g = np.stack((xv, yv), 2).reshape(-1, 2)
        grids.append(g)
        exp.append(np.full((g.shape[0], 1), s))
    return np.concatenate(grids).astype(np.float32), np.concatenate(exp).astype(np.float32)


def decode_yolox(raw: np.ndarray, scale: float, size: int, min_confidence: float,
                 nms_threshold: float = 0.45) -> list[Detection]:
    """Turn raw YOLOX output (N x 85) into boxes in original-image pixels."""
    out = raw.reshape(-1, raw.shape[-1]).astype(np.float32).copy()
    grids, strides = _grids(size)
    if out.shape[0] != grids.shape[0]:
        raise ValueError(f"Unexpected YOLOX output shape {raw.shape}")
    out[:, :2] = (out[:, :2] + grids) * strides
    out[:, 2:4] = np.exp(out[:, 2:4]) * strides

    cls_scores = out[:, 5:] * out[:, 4:5]
    cls_ids = cls_scores.argmax(1)
    scores = cls_scores[np.arange(len(cls_ids)), cls_ids]
    keep = scores >= min_confidence
    if not keep.any():
        return []
    out, cls_ids, scores = out[keep], cls_ids[keep], scores[keep]

    cx, cy, w, h = (out[:, i] / scale for i in range(4))
    boxes_xywh = np.stack([cx - w / 2, cy - h / 2, w, h], 1)
    # class-aware NMS: offset boxes per class so different classes don't suppress each other
    offset = cls_ids[:, None].astype(np.float32) * 10000
    nms_boxes = boxes_xywh.copy()
    nms_boxes[:, :2] += offset
    idx = cv2.dnn.NMSBoxes(nms_boxes.tolist(), scores.tolist(), min_confidence, nms_threshold)
    dets = []
    for i in np.array(idx).flatten():
        x, y, bw, bh = boxes_xywh[i]
        label = COCO_CLASSES[cls_ids[i]] if cls_ids[i] < len(COCO_CLASSES) else str(cls_ids[i])
        dets.append(Detection(label, float(scores[i]),
                              (int(max(x, 0)), int(max(y, 0)), int(x + bw), int(y + bh))))
    return dets


class YoloxDetector:
    def __init__(self, model_path: str, input_size: int = 640, use_cuda: bool = False):
        self.size = input_size
        self.net = cv2.dnn.readNet(model_path)
        if use_cuda:
            self.net.setPreferableBackend(cv2.dnn.DNN_BACKEND_CUDA)
            self.net.setPreferableTarget(cv2.dnn.DNN_TARGET_CUDA)

    def detect(self, frame: np.ndarray, min_confidence: float = 0.5) -> list[Detection]:
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        img, scale = letterbox(rgb, self.size)
        blob = np.transpose(img, (2, 0, 1))[None].astype(np.float32)
        self.net.setInput(blob)
        raw = self.net.forward()
        dets = decode_yolox(raw, scale, self.size, min_confidence)
        h, w = frame.shape[:2]
        return [Detection(d.label, d.confidence,
                          (d.box[0], d.box[1], min(d.box[2], w - 1), min(d.box[3], h - 1)))
                for d in dets]


PROVIDERS = {
    "directml": "DmlExecutionProvider",   # any DirectX 12 GPU on Windows (NVIDIA, AMD, Intel)
    "cuda": "CUDAExecutionProvider",      # NVIDIA + CUDA/cuDNN runtime installed
    "cpu": "CPUExecutionProvider",
}


class OrtYoloxDetector:
    """YOLOX on ONNX Runtime - lets the GPU do the work (DirectML on Windows, CUDA on Linux)."""

    def __init__(self, model_path: str, device: str = "auto", input_size: int = 640, gpu_index: int | None = None):
        import onnxruntime as ort

        self.size = input_size
        available = ort.get_available_providers()
        if device not in PROVIDERS and device != "auto":
            log.warning("Unknown detection device %r - using auto", device)
            device = "auto"
        if device == "auto":
            wanted = [p for p in (PROVIDERS["cuda"], PROVIDERS["directml"]) if p in available]
        else:
            wanted = [PROVIDERS[device]] if PROVIDERS[device] in available else []
            if not wanted and device != "cpu":
                log.warning("Device %r not available in this ONNX Runtime (%s) - using CPU",
                            device, ", ".join(available))
        self._ort = ort
        self.model_path = model_path
        self.gpu_index = gpu_index    # DXGI card number for DirectML; None = Windows' choice
        # DirectML can't run one session from several threads at once (every camera has its own
        # thread), so inferences take turns. On the CPU this costs little: ONNX Runtime already
        # uses all cores for each one.
        self._lock = threading.Lock()
        try:
            self._open(wanted)
            self._warm_up()
        except Exception as e:  # noqa: BLE001 - e.g. a GPU driver problem: run on the processor instead
            if not wanted:
                raise
            log.warning("Graphics card couldn't run object detection (%s) - using the processor", e)
            self._open([])
            self._warm_up()
        self.provider = self.sess.get_providers()[0]
        self.device = device_label(self.provider)   # shown on the dashboard and Settings > Detection
        log.info("Object detection running on %s", self.device)

    def _open(self, providers: list[str]):
        ort = self._ort
        opts = ort.SessionOptions()
        chosen: list = list(providers)
        if PROVIDERS["directml"] in providers:
            # DirectML requires these settings
            opts.enable_mem_pattern = False
            opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            if self.gpu_index is not None:
                chosen[providers.index(PROVIDERS["directml"])] = (PROVIDERS["directml"],
                                                                   {"device_id": str(self.gpu_index)})
        self.sess = ort.InferenceSession(self.model_path, opts, providers=chosen + [PROVIDERS["cpu"]])
        self.input_name = self.sess.get_inputs()[0].name

    def _warm_up(self):
        """One inference on a blank picture, so a broken GPU or model shows up now, not on every frame."""
        self.detect(np.zeros((360, 640, 3), np.uint8), 0.99)

    def detect(self, frame: np.ndarray, min_confidence: float = 0.5) -> list[Detection]:
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        img, scale = letterbox(rgb, self.size)
        blob = np.ascontiguousarray(np.transpose(img, (2, 0, 1))[None].astype(np.float32))
        with self._lock:
            try:
                raw = self.sess.run(None, {self.input_name: blob})[0]
            except Exception as e:  # noqa: BLE001
                if self.sess.get_providers()[0] == PROVIDERS["cpu"]:
                    raise
                # e.g. the graphics driver reset: carry on with the processor rather than lose detection
                log.warning("Graphics card stopped running object detection (%s) - switching to the processor", e)
                self._open([])
                self.provider = self.sess.get_providers()[0]
                self.device = device_label(self.provider)
                raw = self.sess.run(None, {self.input_name: blob})[0]
        h, w = frame.shape[:2]
        return [Detection(d.label, d.confidence,
                          (d.box[0], d.box[1], min(d.box[2], w - 1), min(d.box[3], h - 1)))
                for d in decode_yolox(raw, scale, self.size, min_confidence)]


def make_detector(model_path: str, device: str = "auto", gpu_index: int | None = None):
    """Prefer ONNX Runtime (GPU capable); fall back to OpenCV DNN if it isn't installed."""
    try:
        import onnxruntime  # noqa: F401
        return OrtYoloxDetector(model_path, device, gpu_index=gpu_index)
    except ImportError:
        log.info("onnxruntime not installed - using OpenCV DNN on the processor")
    except Exception:  # noqa: BLE001
        log.exception("ONNX Runtime couldn't run the detection model - using OpenCV DNN instead")
    det = YoloxDetector(model_path, use_cuda=(device == "cuda"))
    det.device = "OpenCV (CPU)"
    return det


def device_label(provider: str) -> str:
    return {"DmlExecutionProvider": "GPU (DirectML)", "CUDAExecutionProvider": "GPU (CUDA)",
            "CPUExecutionProvider": "CPU"}.get(provider, provider)


def in_zone(det: Detection, zone: list[list[float]] | None, shape: tuple[int, int]) -> bool:
    """True if the bottom-centre of the box (where the object 'stands') is inside the zone."""
    if not zone:
        return True
    h, w = shape[:2]
    poly = np.array([[p[0] * w, p[1] * h] for p in zone], dtype=np.float32)
    x1, _, x2, y2 = det.box
    return cv2.pointPolygonTest(poly, ((x1 + x2) / 2, float(y2)), False) >= 0
