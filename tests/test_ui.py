"""Dashboard, timeline, events tools and the stores behind them."""
import time
from datetime import datetime

import pytest

from homewatch.events import EventStore, category
from tests.test_web import client, csrf, login  # noqa: F401 - fixture reuse


def test_category():
    assert category(["dog", "person"]) == "person"
    assert category(["car"]) == "vehicle" and category(["cat"]) == "animal" and category(["umbrella"]) == "other"


def _recent(hw, labels=("person",), unknown=1):
    eid = hw.store.start("Front Door", time.time() - 120)
    hw.store.update(eid, labels=set(labels), unknown_faces=unknown, ended=time.time() - 100)
    return eid


def test_dashboard(client):
    login(client)
    _recent(client.hw)
    html = client.get("/").text
    for text in ("Cameras online", "Events today", "Activity", "Latest events", "Seen today", "What was detected"):
        assert text in html
    assert client.get("/?range=7d").status_code == 200


def test_stats_and_timeline_api(client):
    login(client)
    eid = _recent(client.hw)
    client.hw.store.update(eid, clip="clips/front_door/x.mp4", snapshot=f"{eid}.jpg")
    ev = client.hw.store.get(eid)
    st = client.get("/api/stats?hours=24").json
    assert st["total"] >= 1 and st["unknown_events"] >= 1
    day = datetime.fromtimestamp(ev["started"]).strftime("%Y-%m-%d")
    tl = client.get(f"/api/timeline?date={day}").json
    assert tl["day_end"] - tl["day_start"] in (82800, 86400, 90000)   # DST days are 23 or 25 hours
    assert "Front Door" in tl["cameras"]
    e = next(x for x in tl["events"] if x["id"] == ev["id"])
    assert e["category"] == "person" and e["clip"] and e["snapshot"]
    assert client.get("/api/timeline?date=2001-01-01").json["events"] == []
    for odd in ("1970-01-01", "1900-05-05", "nonsense"):            # far-away or bad dates show today
        assert client.get(f"/api/timeline?date={odd}").status_code == 200
        assert client.get(f"/events?date={odd}").status_code == 200
    assert client.get("/timeline").status_code == 200


def test_activity_feed(client):
    login(client)
    assert client.get("/api/activity?after=0").json["events"] == []      # no flood on first load
    first = client.hw.store.latest_id()
    eid = client.hw.store.start("Front Door")
    j = client.get(f"/api/activity?after={first}").json
    assert [e["id"] for e in j["events"]] == [eid] and "front_door" in j["status"]


def test_star_delete_and_neighbours(client, frames):
    from tests.test_pipeline import run_scenario

    run_scenario(client.hw, frames)
    login(client)
    t = csrf(client)
    older, newer = [e["id"] for e in client.hw.store.search(oldest_first=True)[:2]]
    assert client.hw.store.neighbours(newer) == (older, None)
    r = client.post(f"/events/{older}/star", data={"csrf": t}, headers={"Accept": "application/json"})
    assert r.json == {"starred": True}
    assert [e["id"] for e in client.hw.store.search(starred_only=True)] == [older]
    # starred events survive retention
    assert client.hw.store.delete_older_than(time.time() + 10) and client.hw.store.get(older)
    clip = client.hw.cfg.clip_file(client.hw.store.get(older)["clip"])
    assert clip.exists()
    r = client.post(f"/events/{older}/delete", data={"csrf": t, "next": "neighbour"})
    assert r.status_code == 302 and not clip.exists() and client.hw.store.get(older) is None


def test_bulk_delete_and_filters(client, frames):
    from tests.test_pipeline import run_scenario

    run_scenario(client.hw, frames)
    login(client)
    t = csrf(client)
    ids = [str(e["id"]) for e in client.hw.store.search()]
    _recent(client.hw)
    ids = [str(e["id"]) for e in client.hw.store.search()]
    assert "Today" in client.get("/events").text
    r = client.post("/events/delete-many", data={"csrf": t, "ids": ids + ["x"]}, follow_redirects=True)
    assert f"Deleted {len(ids)} events" in r.text and client.hw.store.count() == 0
    assert "No events match" in client.get("/events?label=person").text


def test_clip_download_name(client):
    login(client)
    ev = client.hw.store.search()[0]
    r = client.get(f"/media/clip/{ev['id']}?download=1")
    assert r.status_code == 200 and "Front_Door_" in r.headers["Content-Disposition"]


def test_storage_limit_removes_oldest_unstarred(client, frames):
    from tests.test_pipeline import run_scenario

    hw = client.hw
    run_scenario(hw, frames)
    run_scenario(hw, frames)
    evs = hw.store.search(oldest_first=True)
    assert len(evs) == 3
    hw.store.set_starred(evs[0]["id"], True)
    sizes = [hw.cfg.clip_file(e["clip"]).stat().st_size for e in evs]
    hw.cfg.events.retention_days = 100000                        # only the size limit applies
    hw.cfg.events.max_storage_gb = (sizes[0] + sizes[2] + 10) / 1024 ** 3
    hw.cleanup()
    left = [e["id"] for e in hw.store.search(oldest_first=True)]
    assert left == [evs[0]["id"], evs[2]["id"]]                   # starred kept, oldest unstarred gone
    info = hw.storage(max_age=0)
    assert info["limit_bytes"] > 0 and info["clips_bytes"] <= info["limit_bytes"]


def test_old_databases_get_the_starred_column(tmp_path):
    import sqlite3

    db = tmp_path / "old.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, camera TEXT NOT NULL, started REAL NOT NULL,"
                  " ended REAL, labels TEXT DEFAULT '[]', people TEXT DEFAULT '[]', unknown_faces INTEGER DEFAULT 0,"
                  " max_confidence REAL DEFAULT 0, clip TEXT, snapshot TEXT)")
        c.execute("INSERT INTO events (camera, started) VALUES ('A', 1)")
    s = EventStore(db)
    assert s.get(1)["starred"] == 0
    s.set_starred(1, True)
    assert s.search(starred_only=True)[0]["id"] == 1


@pytest.mark.parametrize("theme", ["light", "auto"])
def test_theme_setting_reaches_pages(client, theme):
    login(client)
    client.hw.cfg.ui.theme = theme
    assert f'data-theme-pref="{theme}"' in client.get("/").text
