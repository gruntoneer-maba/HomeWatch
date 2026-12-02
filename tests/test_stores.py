import os
import time

import numpy as np

from homewatch.config import load_config
from homewatch.events import EventStore
from homewatch.faces import Face, FaceDB


def _face(i):
    e = np.zeros(128, np.float32); e[i] = 1
    return Face((0, 0, 10, 10), 1.0, e, np.zeros((112, 112, 3), np.uint8))


def test_facedb(tmp_path):
    db = FaceDB(tmp_path / "f.db", tmp_path / "imgs", threshold=0.4)
    assert db.identify(_face(3)).name is None
    fid = db.add("Mihai", _face(3))
    db.add("Ana", _face(7))
    assert db.identify(_face(3)).name == "Mihai"
    assert db.identify(_face(9)).name is None
    assert set(db.people()) == {"Mihai", "Ana"}
    assert (tmp_path / "imgs" / f"{fid}.jpg").exists()
    db.delete_person("Mihai")
    assert db.identify(_face(3)).name is None
    # persistence
    assert set(FaceDB(tmp_path / "f.db", tmp_path / "imgs").people()) == {"Ana"}


def test_event_search(tmp_path):
    s = EventStore(tmp_path / "e.db")
    a = s.start("Front", time.time() - 100)
    s.update(a, labels={"person", "dog"}, people={"Mihai"}, unknown_faces=0)
    b = s.start("Drive")
    s.update(b, labels={"car"}, unknown_faces=2)
    s.add_unknown_face(b, "x.jpg")
    assert [e["id"] for e in s.search()] == [b, a]
    assert [e["id"] for e in s.search(label="dog")] == [a]
    assert [e["id"] for e in s.search(person="Mihai")] == [a]
    assert [e["id"] for e in s.search(unknown_only=True)] == [b]
    assert [e["id"] for e in s.search(camera="Drive")] == [b]
    assert s.distinct("labels") == ["car", "dog", "person"]
    removed = s.delete_older_than(time.time() - 50)
    assert [r["id"] for r in removed] == [a]
    assert s.get(a) is None


def test_config_env(tmp_path, monkeypatch):
    monkeypatch.setenv("CAM_PW", "s3cret")
    p = tmp_path / "c.yaml"
    p.write_text("cameras:\n  - name: Back Garden\n    url: rtsp://u:${CAM_PW}@1.2.3.4/x\n"
                 "web:\n  password: ${NOPE:-fallbackpw}\n")
    c = load_config(p)
    assert c.cameras[0].url == "rtsp://u:s3cret@1.2.3.4/x"
    assert c.cameras[0].slug == "back_garden"
    assert c.web.password == "fallbackpw"


def test_config_rejects_typos(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("cameras:\n  - name: A\n    url: x\n    min_confidance: 0.3\n")
    try:
        load_config(p)
    except ValueError as e:
        assert "min_confidance" in str(e)
    else:
        raise AssertionError("typo accepted")
