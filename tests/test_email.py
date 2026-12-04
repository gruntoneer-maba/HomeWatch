"""Email alerts: message building, sending through a real (local) SMTP server, cooldowns, settings."""
import base64
import email
import re
import socketserver
import threading
import time

import pytest

from homewatch import mailer
from homewatch.config import CameraConfig, EmailConfig


class FakeSmtp(socketserver.ThreadingTCPServer):
    """Just enough SMTP: EHLO, AUTH PLAIN, MAIL, RCPT, DATA, QUIT. Keeps what it receives."""
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, user="hw@example.com", password="app-pass"):
        self.user, self.password, self.messages = user, password, []
        super().__init__(("127.0.0.1", 0), SmtpHandler)


class SmtpHandler(socketserver.StreamRequestHandler):
    def say(self, line):
        self.wfile.write((line + "\r\n").encode())

    def handle(self):
        srv: FakeSmtp = self.server
        self.say("220 fake ESMTP")
        rcpt, sender = [], None
        while True:
            line = self.rfile.readline().decode().rstrip("\r\n")
            if not line:
                return
            cmd = line.upper()
            if cmd.startswith("EHLO") or cmd.startswith("HELO"):
                self.wfile.write(b"250-fake\r\n250 AUTH PLAIN\r\n")
            elif cmd.startswith("AUTH PLAIN"):
                _, user, pw = base64.b64decode(line.split()[2]).decode().split("\0")
                self.say("235 ok" if (user, pw) == (srv.user, srv.password) else "535 5.7.8 bad credentials")
            elif cmd.startswith("MAIL FROM"):
                sender = line
                self.say("250 ok")
            elif cmd.startswith("RCPT TO"):
                rcpt.append(re.search(r"<(.+)>", line).group(1))
                self.say("250 ok")
            elif cmd == "DATA":
                self.say("354 go")
                body = []
                while True:
                    d = self.rfile.readline().decode()
                    if d.rstrip("\r\n") == ".":
                        break
                    body.append(d)
                srv.messages.append({"from": sender, "to": rcpt[:], "msg": email.message_from_string("".join(body))})
                self.say("250 queued")
            elif cmd == "QUIT":
                self.say("221 bye")
                return
            else:
                self.say("250 ok")


@pytest.fixture
def smtp():
    srv = FakeSmtp()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def _cfg(srv, **kw):
    base = dict(enabled=True, host="127.0.0.1", port=srv.server_address[1], security="none",
                username="hw@example.com", password="app-pass", recipients=["me@example.com", "you@example.ie"],
                alerts=["unknown_face", "known_person"], cooldown_minutes=10, link_base="http://192.168.1.20:8080")
    base.update(kw)
    return EmailConfig(**base)


CAM = CameraConfig(name="Front Door", url="")


def test_message_with_picture_and_link():
    cfg = EmailConfig(username="hw@example.com", recipients=["me@example.com"], link_base="http://hw.lan:8080/")
    msg = mailer.build_message(cfg, "unknown_face", CAM, {"event_id": 42, "time": time.time()}, b"\xff\xd8jpeg")
    assert msg["Subject"] == "[HomeWatch] Unknown person at Front Door" and msg["From"] == "hw@example.com"
    text = msg.get_body(("plain",)).get_content()
    assert "http://hw.lan:8080/events/42" in text
    html = msg.get_body(("html",)).get_content()
    assert 'src="cid:snapshot"' in html and "events/42" in html
    imgs = [p for p in msg.walk() if p.get_content_type() == "image/jpeg"]
    assert len(imgs) == 1 and imgs[0]["Content-ID"] == "<snapshot>"
    no_pic = mailer.build_message(EmailConfig(attach_picture=False, recipients=["a@b.ie"]), "event_start", CAM,
                                  {"labels": ["car", "person"]}, b"x")
    assert no_pic["Subject"] == "[HomeWatch] Car, person at Front Door"
    assert not [p for p in no_pic.walk() if p.get_content_type() == "image/jpeg"]


def test_no_header_injection_from_names():
    evil = CameraConfig(name="Gate\r\nBcc: victim@example.com", url="")
    msg = mailer.build_message(EmailConfig(recipients=["a@b.ie"]), "known_person", evil, {"person": "Ana\nX"}, None)
    assert "\n" not in msg["Subject"] and msg["Bcc"] is None


def test_sends_through_smtp(smtp):
    cfg = _cfg(smtp)
    mailer.send(cfg, mailer.build_message(cfg, "known_person", CAM, {"person": "Ana", "event_id": 3}, b"\xff\xd8x"))
    got = smtp.messages[0]
    assert got["to"] == ["me@example.com", "you@example.ie"]
    assert got["msg"]["Subject"] == "[HomeWatch] Ana at Front Door"


def test_wrong_password_explained(smtp):
    cfg = _cfg(smtp, password="wrong")
    with pytest.raises(Exception) as e:
        mailer.send(cfg, mailer.build_message(cfg, "test", CAM, {}, None))
    assert "app password" in mailer.explain(e.value, cfg)
    unreachable = _cfg(smtp, port=1)
    with pytest.raises(OSError) as e:
        mailer.send(unreachable, mailer.build_message(unreachable, "test", CAM, {}, None), timeout=2)
    assert "Couldn't reach 127.0.0.1 on port 1" in mailer.explain(e.value, unreachable)


def test_cooldown_and_choices(smtp):
    sent = []
    alerts = mailer.EmailAlerts(_cfg(smtp), sender=lambda cfg, msg: sent.append(msg["Subject"]))
    try:
        assert alerts.offer(CAM, "unknown_face", {}, None)
        assert not alerts.offer(CAM, "unknown_face", {}, None)            # inside the 10-minute cooldown
        assert alerts.offer(CAM, "known_person", {"person": "Ana"}, None)  # different alert type
        assert alerts.offer(CameraConfig(name="Garage", url=""), "unknown_face", {}, None)  # different camera
        assert not alerts.offer(CAM, "event_start", {"labels": ["car"]}, None)  # not chosen
        for _ in range(50):
            if len(sent) == 3:
                break
            time.sleep(0.05)
        assert sorted(sent) == ["[HomeWatch] Ana at Front Door", "[HomeWatch] Unknown person at Front Door",
                                "[HomeWatch] Unknown person at Garage"]
        alerts.cfg = _cfg(smtp, enabled=False)
        assert not alerts.offer(CameraConfig(name="Shed", url=""), "unknown_face", {}, None)
    finally:
        alerts.close()


def test_recipient_parsing():
    good, bad = mailer.parse_recipients("me@example.com, you@example.ie;me@example.com  nope, x@y")
    assert good == ["me@example.com", "you@example.ie"] and bad == ["nope", "x@y"]


def test_providers_are_complete():
    for key, (name, host, port, security, note) in mailer.PROVIDERS.items():
        assert security in mailer.SECURITY and 1 <= port <= 65535 and note
        assert host or key == "custom"
    assert mailer.PROVIDERS["gmail"][1:4] == ("smtp.gmail.com", 587, "starttls")


# --------------------------------------------------------------------------- through HomeWatch

def test_camera_alert_reaches_email_but_not_when_camera_alerts_off(cfg, smtp, frames):
    from homewatch.app import HomeWatch
    from tests.conftest import FakeDetector, FakeFaceEngine
    from tests.test_pipeline import run_scenario

    cfg.email = _cfg(smtp)
    hw = HomeWatch(cfg, detector=FakeDetector(), face_engine=FakeFaceEngine(), source_factory=lambda u: None)
    try:
        run_scenario(hw, frames)
        for _ in range(100):
            if smtp.messages:
                break
            time.sleep(0.05)
        assert [m["msg"]["Subject"] for m in smtp.messages] == ["[HomeWatch] Unknown person at Front Door"]
        assert any(p.get_content_type() == "image/jpeg" for p in smtp.messages[0]["msg"].walk())
        hw.cfg.cameras[0].notify = False
        hw.notifier.email._last.clear()
        run_scenario(hw, frames)
        time.sleep(0.5)
        assert len(smtp.messages) == 1
    finally:
        hw.notifier.close()


def test_email_settings_page(smtp, tmp_path):
    import html

    from tests.test_settings import IdleSource  # noqa: F401
    from homewatch.config import load_config, save_config
    from homewatch.app import HomeWatch
    from homewatch.web import create_app
    from tests.conftest import FakeDetector, FakeFaceEngine
    from homewatch.config import Config

    c = Config(data_dir=str(tmp_path / "data"))
    c.web.password, c.web.secret_key = "testpassword", "x" * 32
    path = save_config(c, tmp_path / "config.yaml")
    hw = HomeWatch(load_config(path), detector=FakeDetector(), face_engine=FakeFaceEngine(), source_factory=lambda u: None)
    client = create_app(hw).test_client()
    client.post("/login", data={"username": "admin", "password": "testpassword"})
    t = re.search(r'name="csrf" value="(\w+)"', client.get("/settings/email").text).group(1)
    page = client.get("/settings/email").text
    assert "Gmail / Google Workspace" in page and "smtp.gmail.com" in page

    def post(url, **data):
        r = client.post(url, data={"csrf": t, **data}, follow_redirects=True)
        return html.unescape(r.text)

    assert "don't look like email addresses: nope" in post("/settings/email", recipients="me@example.com, nope")
    r = post("/settings/email", enabled="on", provider="custom", host="127.0.0.1", port=str(smtp.server_address[1]),
             security="none", username="hw@example.com", password="app-pass", recipients="me@example.com",
             alerts=["unknown_face", "event_start"], attach_picture="on", cooldown_minutes="5")
    assert "Email settings saved" in r and "app-pass" not in r
    em = load_config(path).email
    assert (em.enabled, em.host, em.alerts, em.cooldown_minutes, em.password) == (
        True, "127.0.0.1", ["unknown_face", "event_start"], 5, "app-pass")
    assert hw.notifier.email.cfg.host == "127.0.0.1"                       # applied without a restart
    post("/settings/email", enabled="on", provider="custom", host="127.0.0.1", port=str(smtp.server_address[1]),
         security="none", username="hw@example.com", password="", recipients="me@example.com", alerts=["unknown_face"])
    assert load_config(path).email.password == "app-pass"                  # blank keeps it
    assert "Test email sent to me@example.com" in post("/settings/email/test")
    assert smtp.messages[-1]["msg"]["Subject"] == "[HomeWatch] HomeWatch test email"
    assert "must start with http" in post("/settings/email", host="x.example", link_base="ftp://x")
    assert "app-pass" not in client.get("/settings/system/config.json").text
    hw.notifier.close()


def test_address_check_is_fast_and_strict():
    import time as _t

    for good in ("me@example.com", "first.last+cctv@sub.example.ie"):
        assert mailer.valid_address(good), good
    for bad in ("me@", "@x.ie", "me@x", "me@x..ie", "a@b@c.ie", "me @x.ie", "me@x.ie\r\nBcc: y@z.ie", "<me@x.ie>"):
        assert not mailer.valid_address(bad), bad
    start = _t.perf_counter()
    mailer.valid_address("!@!." + "!." * 100_000)          # the pattern CodeQL warned about
    assert _t.perf_counter() - start < 0.5
