"""Camera discovery: address limits, WS-Discovery, RTSP path probing, ONVIF, config append, web API."""
import base64
import hashlib
import re
import socket
import socketserver
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from homewatch import discovery
from homewatch.config import CameraConfig, load_config, save_config
from homewatch.desktop import ensure_config
from tests.test_web import client, csrf, login  # noqa: F401 - fixture reuse


@pytest.fixture
def allow_loopback(monkeypatch):
    """The fake cameras listen on 127.0.0.1, which the real rules refuse."""
    real = discovery.check_private_host

    def check(host):
        return "127.0.0.1" if host.strip("[]") == "127.0.0.1" else real(host)

    monkeypatch.setattr(discovery, "check_private_host", check)


# --------------------------------------------------------------------------- address rules

@pytest.mark.parametrize("host", ["192.168.1.20", "10.0.0.5", "172.16.3.4", "169.254.10.10", "fd00::5"])
def test_private_hosts_allowed(host):
    assert discovery.check_private_host(host)


@pytest.mark.parametrize("host", ["8.8.8.8", "127.0.0.1", "0.0.0.0", "239.255.255.250", "example.com", ""])
def test_other_hosts_refused(host):
    with pytest.raises(discovery.NotAllowed):
        discovery.check_private_host(host)


def test_network_rules():
    assert discovery.check_private_network("192.168.1.0/24").num_addresses == 256
    assert discovery.check_private_network("192.168.1.77/22").num_addresses == 1024
    for bad in ("8.8.8.0/24", "10.0.0.0/8", "127.0.0.0/24", "fd00::/120"):
        with pytest.raises(discovery.NotAllowed):
            discovery.check_private_network(bad)


# --------------------------------------------------------------------------- WS-Discovery

PROBE_MATCH = b"""<?xml version="1.0" encoding="UTF-8"?>
<SOAP-ENV:Envelope xmlns:SOAP-ENV="http://www.w3.org/2003/05/soap-envelope" xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery">
<SOAP-ENV:Body><d:ProbeMatches><d:ProbeMatch>
<d:Scopes>onvif://www.onvif.org/type/video_encoder onvif://www.onvif.org/name/Reolink onvif://www.onvif.org/hardware/RLC-510A onvif://www.onvif.org/location/Front%20Door</d:Scopes>
<d:XAddrs>http://192.168.1.50:8000/onvif/device_service http://8.8.8.8/evil</d:XAddrs>
</d:ProbeMatch></d:ProbeMatches></SOAP-ENV:Body></SOAP-ENV:Envelope>"""


class FakeUdp:
    def __init__(self, replies):
        self.replies, self.sent = list(replies), []

    def setsockopt(self, *a):
        pass

    def settimeout(self, t):
        pass

    def sendto(self, data, addr):
        self.sent.append((data, addr))

    def recvfrom(self, n):
        if self.replies:
            return self.replies.pop(0)
        raise socket.timeout

    def close(self):
        pass


def test_ws_discover_parses_cameras_and_drops_public_addresses():
    fake = FakeUdp([(PROBE_MATCH, ("192.168.1.50", 3702)), (PROBE_MATCH, ("192.168.1.50", 3702)),
                    (PROBE_MATCH, ("8.8.4.4", 3702)), (b"junk", ("192.168.1.60", 3702))])
    found = discovery.ws_discover(timeout=0.5, sock_factory=lambda: fake)
    assert b"NetworkVideoTransmitter" in fake.sent[0][0]
    assert fake.sent[0][1] == ("239.255.255.250", 3702)
    assert found == [{"ip": "192.168.1.50", "xaddrs": ["http://192.168.1.50:8000/onvif/device_service"],
                      "name": "Reolink", "hardware": "RLC-510A", "location": "Front Door"}]


# --------------------------------------------------------------------------- fake RTSP camera

class FakeRtsp(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, paths, user="admin", password="s3cret pw", scheme="digest", close_after_401=False):
        self.paths, self.user, self.password, self.scheme = paths, user, password, scheme
        self.close_after_401, self.requests = close_after_401, []
        super().__init__(("127.0.0.1", 0), RtspHandler)


class RtspHandler(socketserver.StreamRequestHandler):
    def handle(self):
        srv: FakeRtsp = self.server
        while True:
            lines = []
            while True:
                line = self.rfile.readline()
                if not line:
                    return
                if line in (b"\r\n", b"\n"):
                    break
                lines.append(line.decode().rstrip())
            method, uri, _ = lines[0].split(" ", 2)
            headers = dict(l.split(": ", 1) for l in lines[1:])
            srv.requests.append(uri)
            path = re.sub(r"^rtsp://[^/]+", "", uri) or "/"
            cseq = headers.get("CSeq", "0")
            if path not in srv.paths:
                self.wfile.write(f"RTSP/1.0 404 Not Found\r\nCSeq: {cseq}\r\n\r\n".encode())
                continue
            if not self._authorised(headers.get("Authorization", ""), method, uri):
                challenge = ('Digest realm="cam", nonce="abc123"' if srv.scheme == "digest"
                             else 'Basic realm="cam"')
                self.wfile.write(f"RTSP/1.0 401 Unauthorized\r\nCSeq: {cseq}\r\n"
                                 f"WWW-Authenticate: {challenge}\r\n\r\n".encode())
                if srv.close_after_401:
                    return
                continue
            self.wfile.write(f"RTSP/1.0 200 OK\r\nCSeq: {cseq}\r\nContent-Length: 0\r\n\r\n".encode())

    def _authorised(self, auth, method, uri):
        srv: FakeRtsp = self.server
        if srv.scheme == "basic":
            return auth == "Basic " + base64.b64encode(f"{srv.user}:{srv.password}".encode()).decode()
        p = dict(re.findall(r'(\w+)="?([^",]*)"?', auth[6:])) if auth.startswith("Digest") else {}
        md5 = lambda s: hashlib.md5(s.encode()).hexdigest()  # noqa: E731
        want = md5(f"{md5(f'{srv.user}:cam:{srv.password}')}:abc123:{md5(f'{method}:{uri}')}")
        return p.get("username") == srv.user and p.get("response") == want


@pytest.fixture
def rtsp_cam(allow_loopback):
    servers = []

    def make(**kw):
        srv = FakeRtsp(**kw)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return srv

    yield make
    for s in servers:
        s.shutdown()
        s.server_close()


@pytest.mark.parametrize("scheme,close", [("digest", False), ("digest", True), ("basic", False)])
def test_find_rtsp_paths_with_login(rtsp_cam, scheme, close):
    cam = rtsp_cam(paths={"/stream1", "/stream2"}, scheme=scheme, close_after_401=close)
    port = cam.server_address[1]
    res = discovery.find_rtsp_paths("127.0.0.1", port, "admin", "s3cret pw", timeout=2)
    assert res["error"] == ""
    assert [f["path"] for f in res["found"]] == ["/stream1", "/stream2"]
    assert res["found"][0]["url"] == f"rtsp://admin:s3cret%20pw@127.0.0.1:{port}/stream1"
    assert res["found"][0]["maker"] == "TP-Link Tapo"


def test_find_rtsp_paths_stops_at_wrong_password(rtsp_cam):
    cam = rtsp_cam(paths={"/Streaming/Channels/102", "/stream1"})
    res = discovery.find_rtsp_paths("127.0.0.1", cam.server_address[1], "admin", "wrong", timeout=2)
    assert res["found"] == [] and "rejected" in res["error"]
    assert len(cam.requests) <= 2 * 2  # stopped at the first path that wanted a login


def test_find_rtsp_paths_no_answer(allow_loopback):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    res = discovery.find_rtsp_paths("127.0.0.1", port, "admin", "pw", timeout=1)
    assert res["found"] == [] and res["tried"] == 1 and "No answer" in res["error"]


def test_rtsp_probe_refuses_public_hosts():
    with pytest.raises(discovery.NotAllowed):
        discovery.rtsp_describe("8.8.8.8", 554, "/")


def test_with_credentials_encodes_login():
    assert discovery.with_credentials("rtsp://192.168.1.5:554/a?b=1", "ad@min", "p:w/d") == \
        "rtsp://ad%40min:p%3Aw%2Fd@192.168.1.5:554/a?b=1"
    assert discovery.with_credentials("rtsp://192.168.1.5/a", "", "") == "rtsp://192.168.1.5/a"


# --------------------------------------------------------------------------- fake ONVIF camera

class OnvifHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        srv = self.server
        if "GetSystemDateAndTime" in body:
            return self._send("<tt:UTCDateTime><tt:Date><tt:Year>2026</tt:Year><tt:Month>12</tt:Month>"
                              "<tt:Day>3</tt:Day></tt:Date><tt:Time><tt:Hour>18</tt:Hour><tt:Minute>0</tt:Minute>"
                              "<tt:Second>0</tt:Second></tt:Time></tt:UTCDateTime>")
        if not self._authorised(body):
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b"<s:Fault><s:Subcode><s:Value>ter:NotAuthorized</s:Value></s:Subcode></s:Fault>")
            return
        port = srv.server_address[1]
        if "GetCapabilities" in body:
            return self._send(f"<tt:Media><tt:XAddr>http://127.0.0.1:{port}/onvif/media</tt:XAddr></tt:Media>")
        if "GetProfiles" in body:
            assert self.path == "/onvif/media"
            return self._send('<trt:Profiles token="main" fixed="true"><tt:Name>MainStream</tt:Name>'
                              "<tt:Resolution><tt:Width>2560</tt:Width><tt:Height>1440</tt:Height></tt:Resolution>"
                              '</trt:Profiles><trt:Profiles token="sub"><tt:Name>SubStream</tt:Name>'
                              "<tt:Resolution><tt:Width>640</tt:Width><tt:Height>360</tt:Height></tt:Resolution>"
                              "</trt:Profiles>")
        if "GetStreamUri" in body:
            token = re.search(r"<trt:ProfileToken>(.*?)<", body).group(1)
            return self._send(f"<trt:MediaUri><tt:Uri>rtsp://127.0.0.1:554/{token}</tt:Uri></trt:MediaUri>")
        self.send_response(500)
        self.end_headers()

    def _authorised(self, body):
        srv = self.server
        def field(tag):
            m = re.search(rf"<{tag}\b[^>]{{0,300}}>([^<]{{0,300}})</{tag}>", body)
            return m.group(1) if m else ""
        if field("Username") != srv.user:
            return False
        nonce = base64.b64decode(field("Nonce"))
        want = base64.b64encode(hashlib.sha1(nonce + field("Created").encode() + srv.password.encode()).digest()).decode()
        return field("Password") == want

    def _send(self, inner):
        data = f'<s:Envelope xmlns:s="x"><s:Body>{inner}</s:Body></s:Envelope>'.encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/soap+xml")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def onvif_cam(allow_loopback):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), OnvifHandler)
    srv.user, srv.password = "admin", "cam-pass"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/onvif/device_service"
    srv.shutdown()
    srv.server_close()


def test_onvif_stream_uris(onvif_cam):
    res = discovery.onvif_streams(onvif_cam, "admin", "cam-pass")
    assert res["error"] == ""
    assert [(s["profile"], s["width"], s["url"]) for s in res["found"]] == [
        ("MainStream", "2560", "rtsp://admin:cam-pass@127.0.0.1:554/main"),
        ("SubStream", "640", "rtsp://admin:cam-pass@127.0.0.1:554/sub")]


def test_onvif_wrong_password(onvif_cam):
    res = discovery.onvif_streams(onvif_cam, "admin", "nope")
    assert res["found"] == [] and "rejected" in res["error"]


def test_onvif_refuses_public_address():
    res = discovery.onvif_streams("http://8.8.8.8/onvif/device_service", "a", "b")
    assert res["found"] == [] and "private" in res["error"]


# --------------------------------------------------------------------------- config append

def _cam(name="Garage", url="rtsp://admin:p%40ss@192.168.1.60:554/stream1"):
    return CameraConfig(name=name, url=url)


def _add_and_save(path, cam):
    """What Add camera does: start it, then save the settings like the Settings pages."""
    cfg = load_config(path)
    cfg.cameras.append(cam)
    save_config(cfg)


def test_add_camera_to_windows_config(tmp_path):
    path, _ = ensure_config(tmp_path, tmp_path / "models")
    _add_and_save(path, _cam())
    _add_and_save(path, _cam("Back Garden", "rtsp://192.168.1.61/stream2"))
    cfg = load_config(path)
    assert [c.name for c in cfg.cameras] == ["Garage", "Back Garden"]
    assert cfg.cameras[0].url == "rtsp://admin:p%40ss@192.168.1.60:554/stream1"
    assert "# Add your cameras below" in (tmp_path / "config.yaml.bak").read_text(encoding="utf-8")


def test_add_camera_after_settings_page_saved(tmp_path):
    """The bug from the field: once Settings had saved the file, Add camera couldn't."""
    path, _ = ensure_config(tmp_path, tmp_path / "models")
    _add_and_save(path, _cam("Shed HD", "rtsp://192.168.1.62/stream1"))   # file now in saved layout
    assert "\n- name: Shed HD" in path.read_text(encoding="utf-8")
    _add_and_save(path, _cam())
    assert [c.name for c in load_config(path).cameras] == ["Shed HD", "Garage"]


def test_add_camera_to_example_config_keeps_env_secrets(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text(open("config.example.yaml", encoding="utf-8").read(), encoding="utf-8")
    monkeypatch.setenv("HOMEWATCH_PASSWORD", "long-enough")
    monkeypatch.setenv("FRONT_CAM_PASSWORD", "front-secret")
    _add_and_save(path, _cam())
    cfg = load_config(path)
    assert [c.name for c in cfg.cameras] == ["Front Door", "Driveway", "Garage"]
    assert cfg.cameras[1].face_recognition is False and cfg.mqtt.enabled is True
    assert "front-secret" not in path.read_text(encoding="utf-8")


# --------------------------------------------------------------------------- web API

class IdleSource:
    """A camera that never sends a frame."""

    def read(self):
        import time
        time.sleep(0.05)
        return 0, None

    def close(self):
        pass


def _post(client, url, body):
    return client.post(url, json=body, headers={"X-CSRF-Token": csrf(client)})


def test_discover_api(client, monkeypatch):
    login(client)
    monkeypatch.setattr(discovery, "ws_discover", lambda timeout: [
        {"ip": "192.168.1.50", "xaddrs": ["http://192.168.1.50/onvif/device_service"], "name": "Reolink"}])
    monkeypatch.setattr(discovery, "scan_subnet", lambda subnet: [
        {"ip": "192.168.1.50", "rtsp_ports": [554], "http_ports": [80]},
        {"ip": "192.168.1.9", "rtsp_ports": [554], "http_ports": []}])
    r = _post(client, "/api/discover", {"subnet": "192.168.1.0/24"})
    assert r.status_code == 200
    cams = r.json["cameras"]
    assert [c["ip"] for c in cams] == ["192.168.1.9", "192.168.1.50"]
    assert cams[1]["onvif"] and cams[1]["rtsp_ports"] == [554] and not cams[0]["onvif"]
    assert _post(client, "/api/discover", {"subnet": "8.8.8.0/24"}).status_code == 400


def test_discover_needs_login_and_csrf(client):
    assert client.post("/api/discover", json={}).status_code == 400            # no CSRF token
    with client.session_transaction() as s:
        s["csrf"] = "t" * 32
    r = client.post("/api/discover", json={}, headers={"X-CSRF-Token": "t" * 32})
    assert r.status_code == 401                                                 # not signed in
    assert client.get("/cameras/find").status_code == 302


def test_streams_api_falls_back_to_rtsp_paths(client, monkeypatch):
    login(client)
    monkeypatch.setattr(discovery, "onvif_streams", lambda *a: {"found": [], "error": "ONVIF request failed."})
    monkeypatch.setattr(discovery, "find_rtsp_paths", lambda ip, port, u, p: {
        "found": [{"maker": "Hikvision", "path": "/Streaming/Channels/101", "url": f"rtsp://{u}:{p}@{ip}:{port}/x"}],
        "tried": 1, "error": ""})
    r = _post(client, "/api/discover/streams", {"ip": "192.168.1.50", "xaddr": "http://192.168.1.50/onvif",
                                                 "rtsp_port": 554, "user": "admin", "password": "pw"})
    assert r.json["method"] == "RTSP paths" and r.json["found"][0]["url"] == "rtsp://admin:pw@192.168.1.50:554/x"
    assert _post(client, "/api/discover/streams", {"ip": "8.8.8.8"}).status_code == 400


def test_add_camera_saves_and_starts(client, tmp_path):
    login(client)
    path, _ = ensure_config(tmp_path, tmp_path / "models")
    client.hw.cfg.source = str(path)
    client.hw.source_factory = lambda url: IdleSource()
    r = _post(client, "/cameras/add", {"name": "Garage", "url": "rtsp://admin:pw@192.168.1.60:554/stream1"})
    assert r.status_code == 200 and r.json["saved"] and r.json["slug"] == "garage"
    assert "garage" in client.hw.workers
    assert [c.name for c in load_config(path).cameras] == ["Front Door", "Garage"]   # the file matches what runs
    assert "Garage" in client.get("/").text
    dup = _post(client, "/cameras/add", {"name": "Garage", "url": "rtsp://192.168.1.61/x"})
    assert dup.status_code == 400
    assert _post(client, "/cameras/add", {"name": "Evil", "url": "rtsp://8.8.8.8/x"}).status_code == 400
    assert _post(client, "/cameras/add", {"name": "File", "url": "file:///etc/passwd"}).status_code == 400
    for w in client.hw.workers.values():
        w.stop()


def test_find_page_renders(client):
    login(client)
    r = client.get("/cameras/find")
    assert r.status_code == 200 and "Find cameras and recorders on your network" in r.text


# --------------------------------------------------------------------------- recorders (NVR / DVR)

def _dahua_paths(channels, streams=(0, 1)):
    return {f"/cam/realmonitor?channel={c}&subtype={s}" for c in channels for s in streams}


def test_nvr_channels_found_with_gaps(rtsp_cam):
    srv = rtsp_cam(paths=_dahua_paths([1, 2, 5, 9]))
    port = srv.server_address[1]
    res = discovery.find_nvr_channels("127.0.0.1", port, "admin", "s3cret pw", channels=12, stream="sub")
    assert res["maker"].startswith("Dahua") and res["error"] == ""
    assert [c["channel"] for c in res["found"]] == [1, 2, 5, 9]                 # gaps don't stop the search
    assert all(c["stream"] == "sub" and "subtype=1" in c["path"] for c in res["found"])
    assert res["found"][2]["url"] == f"rtsp://admin:s3cret%20pw@127.0.0.1:{port}/cam/realmonitor?channel=5&subtype=1"
    both = discovery.find_nvr_channels("127.0.0.1", port, "admin", "s3cret pw", channels=2, stream="both")
    assert [(c["channel"], c["stream"]) for c in both["found"]] == [(1, "main"), (1, "sub"), (2, "main"), (2, "sub")]


def test_nvr_channels_other_makers(rtsp_cam):
    srv = rtsp_cam(paths={f"/Streaming/Channels/{c}02" for c in (1, 3)} | {"/Streaming/Channels/101"})
    res = discovery.find_nvr_channels("127.0.0.1", srv.server_address[1], "admin", "s3cret pw", channels=4)
    assert res["maker"].startswith("Hikvision") and [c["channel"] for c in res["found"]] == [1, 3]
    srv2 = rtsp_cam(paths={"/h264Preview_01_sub", "/h264Preview_12_sub"})
    res = discovery.find_nvr_channels("127.0.0.1", srv2.server_address[1], "admin", "s3cret pw", channels=16)
    assert res["maker"] == "Reolink" and [c["path"] for c in res["found"]] == ["/h264Preview_01_sub", "/h264Preview_12_sub"]


def test_nvr_wrong_login_and_unknown_device(rtsp_cam):
    srv = rtsp_cam(paths=_dahua_paths([1]))
    res = discovery.find_nvr_channels("127.0.0.1", srv.server_address[1], "admin", "wrong", channels=8)
    assert res["found"] == [] and "rejected" in res["error"]
    assert len(srv.requests) <= 3                                               # stops at once, no flood
    srv2 = rtsp_cam(paths={"/something/else"})
    assert "known recorder" in discovery.find_nvr_channels("127.0.0.1", srv2.server_address[1], "a", "b")["error"]
    with pytest.raises(discovery.NotAllowed):
        discovery.find_nvr_channels("8.8.8.8", 554, "a", "b")


def _default_login(client, user="admin", password="s3cret pw"):
    client.hw.cfg.discovery.username, client.hw.cfg.discovery.password = user, password


def test_default_login_used_and_kept_on_the_server(client, rtsp_cam, monkeypatch):
    login(client)
    _default_login(client)
    srv = rtsp_cam(paths=_dahua_paths([1, 2]))
    port = srv.server_address[1]
    monkeypatch.setattr(discovery, "host_problem", lambda ip: "")
    r = _post(client, "/api/discover/channels", {"ip": "127.0.0.1", "rtsp_port": port, "channels": 4, "stream": "sub"})
    assert r.status_code == 200, r.json
    urls = [c["url"] for c in r.json["found"]]
    assert urls == [f"rtsp://admin@127.0.0.1:{port}/cam/realmonitor?channel={c}&subtype=1" for c in (1, 2)]
    assert "s3cret" not in r.get_data(as_text=True)                             # never sent to the page
    # typed login wins and comes back as typed
    r = _post(client, "/api/discover/channels", {"ip": "127.0.0.1", "rtsp_port": port, "channels": 1,
                                                 "user": "admin", "password": "s3cret pw"})
    assert r.json["found"][0]["url"].startswith("rtsp://admin:s3cret%20pw@")
    # adding with the password-less address: the server fills in the saved password
    monkeypatch.setattr(discovery, "host_problem", lambda ip: "" if ip == "127.0.0.1" else "no")
    client.hw.source_factory = lambda url: IdleSource()
    r = _post(client, "/cameras/add-many", {"cameras": [{"name": "NVR ch1", "url": urls[0]},
                                                         {"name": "NVR ch2", "url": urls[1]},
                                                         {"name": "Front Door", "url": urls[1]}]})
    assert [x["ok"] for x in r.json["results"]] == [True, True, False]
    assert "already a camera" in r.json["results"][2]["error"]
    added = {c.name: c.url for c in client.hw.cfg.cameras}
    assert added["NVR ch1"] == f"rtsp://admin:s3cret%20pw@127.0.0.1:{port}/cam/realmonitor?channel=1&subtype=1"
    for w in client.hw.workers.values():
        w.stop()


def test_default_login_for_streams_api(client, monkeypatch):
    login(client)
    _default_login(client, "viewer", "def-pass")
    seen = {}

    def fake_paths(ip, port, u, p):
        seen.update(u=u, p=p)
        return {"found": [{"maker": "Hikvision", "path": "/x", "url": f"rtsp://{u}:{p}@{ip}:{port}/x"}], "tried": 1, "error": ""}

    monkeypatch.setattr(discovery, "find_rtsp_paths", fake_paths)
    r = _post(client, "/api/discover/streams", {"ip": "192.168.1.50", "rtsp_port": 554})
    assert seen == {"u": "viewer", "p": "def-pass"} and r.json["used_default"]
    assert r.json["found"][0]["url"] == "rtsp://viewer@192.168.1.50:554/x"
    assert "def-pass" not in r.get_data(as_text=True)
    html = client.get("/cameras/find").text
    assert "default camera login (viewer)" in html and "def-pass" not in html


def test_nvr_api_limits(client):
    login(client)
    assert _post(client, "/api/discover/channels", {"ip": "8.8.8.8"}).status_code == 400
    assert _post(client, "/api/discover/channels", {"ip": "192.168.1.5", "channels": 500}).status_code == 400
    assert _post(client, "/api/discover/channels", {"ip": "192.168.1.5", "stream": "x"}).status_code == 400
    assert _post(client, "/cameras/add-many", {"cameras": []}).status_code == 400
    assert _post(client, "/cameras/add-many", {"cameras": [{"name": "X", "url": "rtsp://8.8.8.8/x"}]}).json["results"][0]["ok"] is False
