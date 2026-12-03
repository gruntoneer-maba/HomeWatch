import numpy as np
import pytest

from homewatch.config import CameraConfig, Config
from homewatch.detector import Detection
from homewatch.faces import Face


def make_frame(person=False, who=0, w=640, h=360):
    """Grey background; optional white 'person' box with a coloured 'face' patch.
    `who` picks the face colour so the fake face engine can tell people apart."""
    img = np.full((h, w, 3), 60, np.uint8)
    img[300:, :] = 90  # 'ground'
    if person:
        img[100:330, 280:360] = 245
        img[110:150, 300:340] = (who * 60 % 255, 120, 200)
    return img


class FakeDetector:
    def detect(self, frame, min_confidence=0.5):
        if frame[200, 320].mean() > 200:
            return [Detection("person", 0.91, (280, 100, 360, 330))]
        return []


class FakeFaceEngine:
    def find_faces(self, frame, min_size=40):
        if frame[200, 320].mean() <= 200 and frame[130, 320].mean() <= 200:
            # also accept enrolment photos: a face patch anywhere bright-ish
            if frame.shape[0] < 150:
                pass
            else:
                return []
        v = frame[130, 320].astype(np.float32) if frame.shape[0] > 130 else frame[0, 0].astype(np.float32)
        emb = np.zeros(128, np.float32)
        emb[int(v[0]) % 128] = 1.0
        return [Face((300, 110, 340, 150), 0.95, emb, np.full((112, 112, 3), int(v[0]), np.uint8))]


@pytest.fixture
def cfg(tmp_path):
    c = Config(data_dir=str(tmp_path / "data"))
    c.cameras = [CameraConfig(name="Front Door", url="fake", record_fps=10, analysis_fps=10)]
    c.events.pre_roll_seconds = 1
    c.events.post_roll_seconds = 2
    c.web.password = "testpassword"
    c.web.secret_key = "x" * 32
    return c


@pytest.fixture
def frames():
    return make_frame


@pytest.fixture(autouse=True)
def _no_windows_dialogs(monkeypatch):
    """The desktop launcher shows Windows message boxes; in tests nobody can click OK."""
    monkeypatch.setenv("HOMEWATCH_NO_DIALOG", "1")
