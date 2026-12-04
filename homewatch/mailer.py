"""Email alerts over SMTP, with ready-made settings for common email services.

Sending runs on its own thread with its own queue, so a slow or unreachable mail server
never holds up the cameras, MQTT or the webhook. A cooldown per camera and alert type
keeps a busy driveway from filling the inbox.
"""
from __future__ import annotations

import logging
import queue
import re
import smtplib
import ssl
import threading
import time
from datetime import datetime
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from .config import CameraConfig, EmailConfig

log = logging.getLogger(__name__)

# key: (name shown, host, port, security, note shown under the form)
PROVIDERS: dict[str, tuple[str, str, int, str, str]] = {
    "gmail": ("Gmail / Google Workspace", "smtp.gmail.com", 587, "starttls",
              "Use an app password, not your normal password: Google Account > Security > "
              "2-Step Verification > App passwords. The username is your full Gmail address."),
    "outlook": ("Outlook.com / Hotmail", "smtp-mail.outlook.com", 587, "starttls",
                "The username is your full Outlook address. If the sign-in is refused, Microsoft may "
                "have switched off password sign-in for apps on your account: try another service."),
    "office365": ("Microsoft 365 (work or school)", "smtp.office365.com", 587, "starttls",
                  "Your admin must allow \"Authenticated SMTP\" for the mailbox you send from."),
    "yahoo": ("Yahoo Mail", "smtp.mail.yahoo.com", 465, "ssl",
              "Create an app password in Yahoo Account Security and use it here."),
    "icloud": ("iCloud Mail", "smtp.mail.me.com", 587, "starttls",
               "Use an app-specific password from appleid.apple.com. The username is your iCloud address."),
    "zoho": ("Zoho Mail", "smtp.zoho.com", 465, "ssl",
             "Accounts in the EU use smtp.zoho.eu as the server."),
    "sendgrid": ("SendGrid", "smtp.sendgrid.net", 587, "starttls",
                 "The username is the word apikey and the password is your SendGrid API key."),
    "mailgun": ("Mailgun", "smtp.mailgun.org", 587, "starttls",
                "Use the SMTP login from your Mailgun domain. EU domains use smtp.eu.mailgun.org."),
    "brevo": ("Brevo (Sendinblue)", "smtp-relay.brevo.com", 587, "starttls",
              "Use the SMTP login and key from Brevo's SMTP & API page."),
    "ses": ("Amazon SES", "email-smtp.eu-west-1.amazonaws.com", 587, "starttls",
            "Use SES SMTP credentials (not your AWS keys). Change eu-west-1 to your SES region."),
    "custom": ("Other / my own mail server", "", 587, "starttls",
               "Ask your email provider for its SMTP server, port and security setting."),
}
SECURITY = ("starttls", "ssl", "none")
KINDS = {
    "unknown_face": "Unknown person seen",
    "known_person": "Someone you know arrives",
    "event_start": "Anything detected (person, car, animal...)",
}
_BAD_CHARS = set(" \t\r\n<>,;\"'()[]\\")


def valid_address(addr: str) -> bool:
    """name@domain.tld, checked with plain string tests (no regular expression to slow down)."""
    addr = addr or ""
    if not 3 <= len(addr) <= 254 or addr.count("@") != 1 or any(c in _BAD_CHARS for c in addr):
        return False
    local, domain = addr.split("@")
    labels = domain.split(".")
    return bool(local) and len(labels) >= 2 and all(labels) and not local.startswith(".")


def parse_recipients(text: str) -> tuple[list[str], list[str]]:
    """'a@x.ie, b@y.com' -> (good, bad)."""
    parts = [p.strip() for p in re.split(r"[,\s;]+", text or "") if p.strip()]
    good, bad = [], []
    for p in parts:
        (good if valid_address(p) else bad).append(p)
    return list(dict.fromkeys(good))[:10], bad


def _one_line(text: str, limit: int = 120) -> str:
    return " ".join(str(text).split())[:limit]


def describe(kind: str, cam: CameraConfig, payload: dict) -> tuple[str, str]:
    """Subject and one-line summary for an alert."""
    where = _one_line(cam.name, 60)
    if kind == "unknown_face":
        what = "Unknown person"
    elif kind == "known_person":
        what = _one_line(payload.get("person") or "Someone you know", 60)
    elif kind == "test":
        return "HomeWatch test email", "This is a test email from HomeWatch. Email alerts are working."
    else:
        labels = payload.get("labels") or []
        what = (", ".join(labels[:3]) or "Movement").capitalize()
    when = datetime.fromtimestamp(payload.get("time") or time.time()).strftime("%H:%M on %d %b")
    return f"{what} at {where}", f"{what} at {where}, {when}."


def build_message(cfg: EmailConfig, kind: str, cam: CameraConfig, payload: dict,
                  picture: bytes | None) -> EmailMessage:
    subject, summary = describe(kind, cam, payload)
    msg = EmailMessage()
    msg["Subject"] = f"[HomeWatch] {subject}"
    msg["From"] = cfg.sender or cfg.username
    msg["To"] = ", ".join(cfg.recipients)
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="homewatch.local")
    link = ""
    if cfg.link_base and payload.get("event_id"):
        link = f"{cfg.link_base.rstrip('/')}/events/{int(payload['event_id'])}"
    text = summary + (f"\n\nSee the event: {link}" if link else "") + \
        "\n\nYou get this because email alerts are switched on in HomeWatch (Settings > Email alerts)."
    msg.set_content(text)
    from html import escape

    img = '<p><img src="cid:snapshot" alt="Event picture" style="max-width:100%;border-radius:6px"></p>' \
        if picture and cfg.attach_picture else ""
    btn = f'<p><a href="{escape(link)}">See the event in HomeWatch</a></p>' if link else ""
    msg.add_alternative(
        f'<div style="font-family:Segoe UI,Arial,sans-serif;font-size:15px;color:#1b1e22">'
        f"<p><b>{escape(summary)}</b></p>{img}{btn}"
        f'<p style="color:#6b7280;font-size:12px">Sent by HomeWatch. Change or stop these emails under '
        f"Settings &gt; Email alerts.</p></div>", subtype="html")
    if picture and cfg.attach_picture:
        msg.get_payload()[1].add_related(picture, maintype="image", subtype="jpeg", cid="<snapshot>",
                                         filename="event.jpg")
    return msg


def send(cfg: EmailConfig, msg: EmailMessage, timeout: float = 20) -> None:
    """Deliver one message. Raises on failure (with the password never in the text)."""
    context = ssl.create_default_context()
    if cfg.security == "ssl":
        server = smtplib.SMTP_SSL(cfg.host, cfg.port, timeout=timeout, context=context)
    else:
        server = smtplib.SMTP(cfg.host, cfg.port, timeout=timeout)
    try:
        server.ehlo()
        if cfg.security == "starttls":
            server.starttls(context=context)
            server.ehlo()
        if cfg.username:
            server.login(cfg.username, cfg.password)
        server.send_message(msg)
    finally:
        try:
            server.quit()
        except Exception:  # noqa: BLE001
            server.close()


def explain(err: Exception, cfg: EmailConfig) -> str:
    """A failure in words someone can act on."""
    text = str(err)
    if cfg.password:
        text = text.replace(cfg.password, "<password>")
    if isinstance(err, smtplib.SMTPAuthenticationError):
        return "The mail server refused the username or password. Many services need an app password here."
    if isinstance(err, smtplib.SMTPRecipientsRefused):
        return "The mail server refused the recipient address."
    if isinstance(err, smtplib.SMTPSenderRefused):
        return "The mail server won't send from this address. Use the address you sign in with."
    if isinstance(err, smtplib.SMTPNotSupportedError):
        return f"The server doesn't support this security setting on port {cfg.port}. Try the other one."
    if isinstance(err, ssl.SSLError):
        return f"The secure connection failed. Try the other security setting for port {cfg.port}. ({text})"
    if isinstance(err, smtplib.SMTPException):
        return f"The mail server said no: {text}"
    if isinstance(err, OSError):  # refused, timed out, no route, unknown host
        return f"Couldn't reach {cfg.host} on port {cfg.port}. Check the server, port and security setting. ({text})"
    return f"{type(err).__name__}: {text}"


class EmailAlerts:
    """Queue of alerts to email, with a cooldown per camera and alert type."""

    def __init__(self, cfg: EmailConfig, sender=send):
        self.cfg = cfg
        self._send = sender
        self.q: queue.Queue = queue.Queue(maxsize=50)
        self._last: dict[tuple[str, str], float] = {}
        self._stop = threading.Event()
        self.last_error = ""
        self.sent = 0
        self._t = threading.Thread(target=self._run, name="email", daemon=True)
        self._t.start()

    def wants(self, kind: str) -> bool:
        return self.cfg.enabled and bool(self.cfg.recipients) and kind in (self.cfg.alerts or [])

    def offer(self, cam: CameraConfig, kind: str, payload: dict, picture: bytes | None) -> bool:
        """Queue an email if this kind is wanted and the camera's cooldown has passed."""
        if not self.wants(kind):
            return False
        key, now = (cam.slug, kind), time.time()
        if now - self._last.get(key, 0) < self.cfg.cooldown_minutes * 60:
            return False
        self._last[key] = now
        try:
            self.q.put_nowait((cam, kind, payload, picture))
            return True
        except queue.Full:
            log.warning("Too many emails waiting - dropping one for %s", cam.name)
            return False

    def _run(self):
        while not self._stop.is_set():
            try:
                cam, kind, payload, picture = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self._send(self.cfg, build_message(self.cfg, kind, cam, payload, picture))
                self.sent += 1
                self.last_error = ""
            except Exception as e:  # noqa: BLE001 - never let email kill the thread
                self.last_error = explain(e, self.cfg)
                log.warning("Email alert failed: %s", self.last_error)

    def close(self):
        self._stop.set()
        self._t.join(timeout=2)
