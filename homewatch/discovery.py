"""Find cameras on the local network and work out their RTSP video addresses.

* ONVIF WS-Discovery (UDP multicast) lists ONVIF cameras and their service addresses.
* A TCP port scan of a private subnet finds devices with RTSP / ONVIF ports open.
* With the camera's own login, ONVIF GetStreamUri returns the exact RTSP address;
  for non-ONVIF cameras a short list of well-known RTSP paths is tried.

Safety rules: only private / link-local addresses are scanned or contacted (so the
server can't be used to probe the internet), subnets are capped at 1024 addresses,
and no passwords are ever guessed - only the login the user types is used.
"""
from __future__ import annotations

import base64
import hashlib
import html
import ipaddress
import logging
import os
import re
import socket
import struct
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import requests

log = logging.getLogger(__name__)

RTSP_PORTS = (554, 8554, 10554)
ONVIF_PORTS = (80, 8000, 8080, 8899, 2020)
MAX_HOSTS = 1024
WSD_ADDR = ("239.255.255.250", 3702)

# Well-known RTSP paths, main stream first, grouped by maker.
COMMON_PATHS = [
    ("Hikvision", "/Streaming/Channels/101"), ("Hikvision", "/Streaming/Channels/102"),
    ("Dahua / Amcrest", "/cam/realmonitor?channel=1&subtype=0"),
    ("Dahua / Amcrest", "/cam/realmonitor?channel=1&subtype=1"),
    ("Reolink", "/h264Preview_01_main"), ("Reolink", "/h264Preview_01_sub"),
    ("Reolink", "/Preview_01_main"), ("Reolink", "/Preview_01_sub"),
    ("TP-Link Tapo", "/stream1"), ("TP-Link Tapo", "/stream2"),
    ("Uniview", "/unicast/c1/s0/live"), ("Uniview", "/unicast/c1/s1/live"),
    ("Axis", "/axis-media/media.amp"),
    ("Foscam", "/videoMain"), ("Foscam", "/videoSub"),
    ("Hanwha / Wisenet", "/profile2/media.smp"),
    ("Generic", "/live/ch00_0"), ("Generic", "/live/ch00_1"),
    ("Generic", "/11"), ("Generic", "/12"),
    ("Generic", "/onvif1"), ("Generic", "/live"), ("Generic", "/live.sdp"),
    ("Generic", "/media/video1"), ("Generic", "/h264"), ("Generic", "/"),
]


class NotAllowed(ValueError):
    """The address isn't on a private network, so it won't be contacted."""


def host_problem(host: str) -> str:
    """Why this host may not be contacted ("" if it's a private/link-local IP address)."""
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return "That isn't an IP address, e.g. 192.168.1.50."
    if ip.is_loopback or ip.is_unspecified or ip.is_multicast:
        return "That isn't a camera address."
    if not (ip.is_private or ip.is_link_local):
        return "HomeWatch only contacts addresses on your private home network."
    return ""


def check_private_host(host: str) -> str:
    """Return the normalised host, or raise NotAllowed."""
    problem = host_problem(host)
    if problem:
        raise NotAllowed(problem)
    return str(ipaddress.ip_address(host.strip("[]")))


def network_problem(cidr: str) -> str:
    """Why this subnet may not be scanned ("" if it's fine)."""
    try:
        net = ipaddress.ip_network(cidr.strip(), strict=False)
    except ValueError:
        return "Enter a network like 192.168.1.0/24."
    if net.version != 4:
        return "Only IPv4 networks can be scanned."
    if not (net.is_private or net.is_link_local) or net.is_loopback:
        return "HomeWatch only scans your private home network."
    if net.num_addresses > MAX_HOSTS:
        return f"That network is too big - scan at most {MAX_HOSTS} addresses (a /22)."
    return ""


def check_private_network(cidr: str) -> ipaddress.IPv4Network:
    problem = network_problem(cidr)
    if problem:
        raise NotAllowed(problem)
    return ipaddress.ip_network(cidr.strip(), strict=False)


def local_subnets() -> list[str]:
    """Best guess at this machine's LAN subnets (as /24s), for the scan box's default."""
    found = []
    for probe in ("10.255.255.255", "192.168.255.255", "172.31.255.255"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((probe, 9))  # no packet is sent for UDP connect
                ip = s.getsockname()[0]
        except OSError:
            continue
        try:
            net = check_private_network(f"{ip}/24")
        except (NotAllowed, ValueError):
            continue
        if str(net) not in found:
            found.append(str(net))
    return found


# --------------------------------------------------------------------------- WS-Discovery

def _tag(xml: str, name: str) -> list[str]:
    """Text of every <prefix:name> element (namespace prefix ignored), unescaped."""
    pat = rf"<(?:[\w.-]+:)?{name}(?:\s[^>]*)?>(.*?)</(?:[\w.-]+:)?{name}>"
    return [html.unescape(m.strip()) for m in re.findall(pat, xml, re.S)]


def parse_scopes(scopes: str) -> dict:
    info = {}
    for scope in scopes.split():
        m = re.match(r"onvif://www\.onvif\.org/(name|hardware|location|mac)/(.+)", scope, re.I)
        if m:
            info.setdefault(m.group(1).lower(), unquote(m.group(2)).replace("_", " "))
    return info


def probe_message(message_id: str) -> bytes:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope" xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing" xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" xmlns:dn="http://www.onvif.org/ver10/network/wsdl">
<e:Header><w:MessageID>uuid:{message_id}</w:MessageID><w:To e:mustUnderstand="true">urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To><w:Action e:mustUnderstand="true">http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action></e:Header>
<e:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></e:Body></e:Envelope>""".encode()


def parse_probe_match(data: bytes, sender: str) -> dict | None:
    text = data.decode("utf-8", "replace")
    if "ProbeMatch" not in text:
        return None
    xaddrs = []
    for block in _tag(text, "XAddrs"):
        for addr in block.split():
            host = urlsplit(addr).hostname or ""
            try:
                check_private_host(host)
            except NotAllowed:
                continue
            xaddrs.append(addr)
    scopes = parse_scopes(" ".join(_tag(text, "Scopes")))
    return {"ip": sender, "xaddrs": xaddrs, **scopes}


def ws_discover(timeout: float = 3.0, sock_factory=None, target=WSD_ADDR) -> list[dict]:
    """Ask ONVIF cameras on the LAN to announce themselves."""
    sock = (sock_factory or (lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)))()
    found: dict[str, dict] = {}
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, struct.pack("b", 2))
        sock.settimeout(0.3)
        msg = probe_message(str(uuid.uuid4()))
        for _ in range(2):  # UDP can drop a packet; cameras ignore duplicate probes
            sock.sendto(msg, target)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                data, (sender, _port) = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                check_private_host(sender)
            except NotAllowed:
                continue
            match = parse_probe_match(data, sender)
            if match and sender not in found:
                found[sender] = match
    finally:
        sock.close()
    return sorted(found.values(), key=lambda d: ipaddress.ip_address(d["ip"]))


# --------------------------------------------------------------------------- port scan

def _port_open(host: str, port: int, timeout: float) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def scan_subnet(cidr: str, ports=RTSP_PORTS + ONVIF_PORTS, timeout: float = 0.4,
                workers: int = 128) -> list[dict]:
    """TCP-connect scan of a private subnet; returns hosts with an RTSP port open."""
    net = check_private_network(cidr)
    hosts = [str(h) for h in (net.hosts() if net.num_addresses > 2 else net)]
    jobs = [(h, p) for h in hosts for p in ports]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda hp: (hp, _port_open(hp[0], hp[1], timeout)), jobs))
    open_ports: dict[str, list[int]] = {}
    for (h, p), ok in results:
        if ok:
            open_ports.setdefault(h, []).append(p)
    out = []
    for h, ps in open_ports.items():
        rtsp = [p for p in ps if p in RTSP_PORTS]
        if rtsp:
            out.append({"ip": h, "rtsp_ports": rtsp, "http_ports": [p for p in ps if p in ONVIF_PORTS]})
    return sorted(out, key=lambda d: ipaddress.ip_address(d["ip"]))


# --------------------------------------------------------------------------- RTSP

@dataclass
class RtspResult:
    status: int            # RTSP status code, or 0 if no answer
    error: str = ""


def _recv_headers(sock: socket.socket, limit: int = 32768) -> str:
    buf = b""
    while b"\r\n\r\n" not in buf and len(buf) < limit:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf += chunk
    return buf.decode("latin-1")


def _md5(text: str) -> str:
    # RTSP Digest authentication (RFC 2069/2617) is defined with MD5, so a camera can only
    # check the login this way. Nothing is stored: the hash is sent once to the camera.
    return hashlib.md5(text.encode(), usedforsecurity=False).hexdigest()


def _auth_header(challenges: list[str], user: str, password: str, method: str, uri: str) -> str | None:
    digest = next((c for c in challenges if c.lower().startswith("digest")), None)
    if digest:
        params = dict(re.findall(r'(\w+)="?([^",]*)"?', digest[6:]))
        realm, nonce = params.get("realm", ""), params.get("nonce", "")
        ha1, ha2 = _md5(f"{user}:{realm}:{password}"), _md5(f"{method}:{uri}")
        if "auth" in params.get("qop", "").split(","):
            cnonce, nc = uuid.uuid4().hex[:16], "00000001"
            resp = _md5(f"{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}")
            return (f'Digest username="{user}", realm="{realm}", nonce="{nonce}", uri="{uri}", '
                    f'response="{resp}", qop=auth, nc={nc}, cnonce="{cnonce}"')
        resp = _md5(f"{ha1}:{nonce}:{ha2}")
        return f'Digest username="{user}", realm="{realm}", nonce="{nonce}", uri="{uri}", response="{resp}"'
    if any(c.lower().startswith("basic") for c in challenges):
        return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
    return None


def rtsp_describe(host: str, port: int, path: str, user: str = "", password: str = "",
                  timeout: float = 3.0) -> RtspResult:
    """Send RTSP DESCRIBE (with the given login if asked for one); 200 means the stream exists."""
    check_private_host(host)
    uri = f"rtsp://{host}:{port}{path}"
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            req = f"DESCRIBE {uri} RTSP/1.0\r\nCSeq: {{}}\r\nAccept: application/sdp\r\nUser-Agent: HomeWatch\r\n"
            sock.sendall((req.format(1) + "\r\n").encode())
            head = _recv_headers(sock)
            status = _status(head)
            if status == 401 and user:
                challenges = re.findall(r"(?im)^WWW-Authenticate:\s*(.+?)\s*$", head)
                auth = _auth_header(challenges, user, password, "DESCRIBE", uri)
                if auth:
                    retry = (req.format(2) + f"Authorization: {auth}\r\n\r\n").encode()
                    try:
                        sock.sendall(retry)
                        status = _status(_recv_headers(sock))
                    except OSError:
                        status = 0
                    if status == 0:  # some cameras close the connection after a 401
                        with socket.create_connection((host, port), timeout=timeout) as again:
                            again.settimeout(timeout)
                            again.sendall(retry)
                            status = _status(_recv_headers(again))
            return RtspResult(status)
    except OSError as e:
        return RtspResult(0, type(e).__name__)


def _status(head: str) -> int:
    m = re.match(r"RTSP/1\.\d (\d{3})", head)
    return int(m.group(1)) if m else 0


def with_credentials(url: str, user: str, password: str) -> str:
    """rtsp://host/path -> rtsp://user:pass@host/path (login URL-encoded)."""
    if not user:
        return url
    parts = urlsplit(url)
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    # no password: "user@host", so a saved default password can be added on the server later
    netloc = f"{quote(user, safe='')}:{quote(password, safe='')}@{host}" if password else f"{quote(user, safe='')}@{host}"
    if parts.port:
        netloc += f":{parts.port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def find_rtsp_paths(host: str, port: int, user: str, password: str, timeout: float = 3.0,
                    want: int = 2, paths=COMMON_PATHS) -> dict:
    """Try well-known paths. Stops at `want` working ones, or as soon as the login is refused."""
    check_private_host(host)
    found, tried = [], 0
    for maker, path in paths:
        tried += 1
        res = rtsp_describe(host, port, path, user, password, timeout)
        if res.status == 200:
            found.append({"maker": maker, "path": path,
                          "url": with_credentials(f"rtsp://{host}:{port}{path}", user, password)})
            if len(found) >= want:
                break
        elif res.status == 401:
            # A path that exists but rejects the login: stop, don't hammer the camera.
            return {"found": found, "tried": tried,
                    "error": "The camera rejected this username or password." if user else
                             "The camera needs its username and password."}
        elif res.status == 0 and tried == 1:
            return {"found": [], "tried": tried, "error": f"No answer on port {port} ({res.error})."}
    return {"found": found, "tried": tried, "error": "" if found else "No known stream path answered."}


# --------------------------------------------------------------------------- NVR channels

# Address patterns for recorders (NVRs/DVRs) that give every channel its own RTSP path.
# {ch} = channel number, {ch2} = two digits. Main stream first, then sub-stream.
NVR_PATTERNS = [
    ("Dahua / Amcrest / Lorex", "/cam/realmonitor?channel={ch}&subtype=0", "/cam/realmonitor?channel={ch}&subtype=1"),
    ("Hikvision / Annke / HiLook", "/Streaming/Channels/{ch}01", "/Streaming/Channels/{ch}02"),
    ("Reolink", "/h264Preview_{ch2}_main", "/h264Preview_{ch2}_sub"),
    ("Uniview", "/unicast/c{ch}/s0/live", "/unicast/c{ch}/s1/live"),
]
MAX_CHANNELS = 64


def _channel_path(template: str, ch: int) -> str:
    return template.format(ch=ch, ch2=f"{ch:02d}")


def find_nvr_channels(host: str, port: int, user: str, password: str, channels: int = 16,
                      stream: str = "sub", timeout: float = 3.0, workers: int = 4,
                      patterns=NVR_PATTERNS) -> dict:
    """Probe channels 1..channels of a recorder. Works out the maker from channel 1, then asks for
    each channel's main and/or sub-stream, a few at a time so the recorder isn't flooded."""
    from concurrent.futures import ThreadPoolExecutor

    check_private_host(host)
    channels = max(1, min(MAX_CHANNELS, int(channels)))
    which = {"main": (1,), "sub": (2,), "both": (1, 2)}.get(stream, (2,))
    chosen = None
    for pattern in patterns:  # which maker is it? channel 1 main or sub answers
        for idx in (1, 2):
            res = rtsp_describe(host, port, _channel_path(pattern[idx], 1), user, password, timeout)
            if res.status == 401:
                return {"found": [], "maker": "", "error": "The recorder rejected this username or password." if user
                        else "The recorder needs its username and password."}
            if res.status == 0 and pattern is patterns[0] and idx == 1:
                return {"found": [], "maker": "", "error": f"No answer on port {port} ({res.error})."}
            if res.status == 200:
                chosen = pattern
                break
        if chosen:
            break
    if not chosen:
        return {"found": [], "maker": "", "error": "This doesn't answer like a known recorder (Dahua, Hikvision, "
                                                   "Reolink, Uniview). Try Find video address instead."}

    jobs = [(ch, idx) for ch in range(1, channels + 1) for idx in which]

    def probe(job):
        ch, idx = job
        path = _channel_path(chosen[idx], ch)
        return ch, idx, path, rtsp_describe(host, port, path, user, password, timeout).status

    found = []
    with ThreadPoolExecutor(max_workers=max(1, min(workers, 8))) as pool:
        for ch, idx, path, status in pool.map(probe, jobs):
            if status == 200:
                found.append({"channel": ch, "stream": "main" if idx == 1 else "sub", "path": path,
                              "maker": chosen[0],
                              "url": with_credentials(f"rtsp://{host}:{port}{path}", user, password)})
    return {"found": found, "maker": chosen[0], "channels": channels,
            "error": "" if found else "The recorder answered but no channel had video."}


# --------------------------------------------------------------------------- ONVIF

SOAP_ENV = ('<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
            'xmlns:tds="http://www.onvif.org/ver10/device/wsdl" '
            'xmlns:trt="http://www.onvif.org/ver10/media/wsdl" '
            'xmlns:tt="http://www.onvif.org/ver10/schema">{header}<s:Body>{body}</s:Body></s:Envelope>')


@dataclass
class OnvifClient:
    xaddr: str
    user: str = ""
    password: str = ""
    timeout: float = 5.0
    clock_offset: float = 0.0
    session: requests.Session = field(default_factory=requests.Session)

    def __post_init__(self):
        parts = urlsplit(self.xaddr)
        if parts.scheme not in ("http", "https"):
            raise NotAllowed("ONVIF address must be http(s)")
        check_private_host(parts.hostname or "")

    def _security(self) -> str:
        if not self.user:
            return ""
        nonce = os.urandom(16)
        # WS-Security UsernameToken PasswordDigest (used by every ONVIF camera) is defined as
        # Base64(SHA-1(nonce + created + password)). It's sent once to the camera, never stored.
        created = datetime.fromtimestamp(time.time() + self.clock_offset, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        digest = base64.b64encode(hashlib.sha1(nonce + created.encode() + self.password.encode(),
                                               usedforsecurity=False).digest()).decode()
        return ('<s:Header><Security s:mustUnderstand="1" xmlns="http://docs.oasis-open.org/wss/2004/01/'
                'oasis-200401-wss-wssecurity-secext-1.0.xsd"><UsernameToken>'
                f"<Username>{html.escape(self.user)}</Username>"
                '<Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-'
                f'profile-1.0#PasswordDigest">{digest}</Password>'
                '<Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-'
                f'security-1.0#Base64Binary">{base64.b64encode(nonce).decode()}</Nonce>'
                '<Created xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-'
                f'1.0.xsd">{created}</Created></UsernameToken></Security></s:Header>')

    def call(self, url: str, body: str, auth: bool = True) -> str:
        parts = urlsplit(url)
        check_private_host(parts.hostname or "")
        env = SOAP_ENV.format(header=self._security() if auth else "", body=body)
        r = self.session.post(url, data=env.encode(), timeout=self.timeout, allow_redirects=False,
                              headers={"Content-Type": "application/soap+xml; charset=utf-8"})
        text = r.text
        if r.status_code in (400, 401, 500) and re.search(r"NotAuthorized|Sender not Authorized|"
                                                          r"FailedAuthentication", text, re.I):
            raise PermissionError("The camera rejected this username or password.")
        if r.status_code == 401:
            raise PermissionError("The camera needs its username and password.")
        if r.status_code != 200:
            raise RuntimeError(f"Camera answered HTTP {r.status_code}")
        return text

    def sync_clock(self) -> None:
        """WS-Security logins fail if the camera's clock differs a lot from ours."""
        try:
            text = self.call(self.xaddr, "<tds:GetSystemDateAndTime/>", auth=False)
        except Exception:  # noqa: BLE001 - optional; many cameras still work without it
            return
        utc = text.split("UTCDateTime", 1)[-1]
        vals = {k: _tag(utc, k) for k in ("Year", "Month", "Day", "Hour", "Minute", "Second")}
        try:
            cam = datetime(*(int(vals[k][0]) for k in ("Year", "Month", "Day", "Hour", "Minute", "Second")),
                           tzinfo=timezone.utc)
            self.clock_offset = cam.timestamp() - time.time()
        except (IndexError, ValueError):
            pass

    def media_xaddr(self) -> str:
        text = self.call(self.xaddr, '<tds:GetCapabilities><tds:Category>Media</tds:Category></tds:GetCapabilities>')
        media = text.split("Media", 1)[-1]
        addrs = _tag(media, "XAddr")
        return addrs[0] if addrs else self.xaddr

    def stream_uris(self) -> list[dict]:
        self.sync_clock()
        media = self.media_xaddr()
        profiles_xml = self.call(media, "<trt:GetProfiles/>")
        out = []
        for m in re.finditer(r'<(?:[\w.-]+:)?Profiles\b([^>]*)>(.*?)</(?:[\w.-]+:)?Profiles>', profiles_xml, re.S):
            attrs, inner = m.group(1), m.group(2)
            tok = re.search(r'token="([^"]+)"', attrs)
            if not tok:
                continue
            token = html.unescape(tok.group(1))
            name = (_tag(inner, "Name") or [token])[0]
            width, height = (_tag(inner, "Width") or [""])[0], (_tag(inner, "Height") or [""])[0]
            body = ('<trt:GetStreamUri><trt:StreamSetup><tt:Stream>RTP-Unicast</tt:Stream><tt:Transport>'
                    '<tt:Protocol>RTSP</tt:Protocol></tt:Transport></trt:StreamSetup>'
                    f'<trt:ProfileToken>{html.escape(token)}</trt:ProfileToken></trt:GetStreamUri>')
            uris = _tag(self.call(media, body), "Uri")
            if uris and uris[0].lower().startswith("rtsp://"):
                out.append({"profile": name, "width": width, "height": height,
                            "url": with_credentials(uris[0], self.user, self.password)})
        return out


def onvif_streams(xaddr: str, user: str, password: str, timeout: float = 5.0) -> dict:
    try:
        streams = OnvifClient(xaddr, user, password, timeout).stream_uris()
        return {"found": streams, "error": "" if streams else "The camera didn't list any RTSP streams."}
    except NotAllowed:
        return {"found": [], "error": "HomeWatch only contacts addresses on your private home network."}
    except PermissionError as e:
        return {"found": [], "error": "The camera rejected this username or password."
                if "rejected" in str(e) else "The camera needs its username and password."}
    except (requests.RequestException, RuntimeError) as e:
        return {"found": [], "error": f"ONVIF request failed ({type(e).__name__})."}


def onvif_xaddr_for(ip: str, port: int = 80) -> str:
    return f"http://{check_private_host(ip)}:{port}/onvif/device_service"


# --------------------------------------------------------------------------- preview

def grab_frame_jpeg(url: str, timeout_ms: int = 8000, width: int = 640) -> bytes | None:
    """Open the stream, read one frame and return it as a small JPEG (None if it fails)."""
    import cv2

    host = urlsplit(url).hostname or ""
    check_private_host(host)
    if not url.lower().startswith("rtsp://"):
        raise NotAllowed("Only rtsp:// addresses can be tested")
    cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG,
                           [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, timeout_ms, cv2.CAP_PROP_READ_TIMEOUT_MSEC, timeout_ms])
    try:
        if not cap.isOpened():
            return None
        ok, frame = cap.read()
        if not ok or frame is None:
            return None
        h, w = frame.shape[:2]
        if w > width:
            frame = cv2.resize(frame, (width, int(h * width / w)))
        ok, jpg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
        return jpg.tobytes() if ok else None
    finally:
        cap.release()
