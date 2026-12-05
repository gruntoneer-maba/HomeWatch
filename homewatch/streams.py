"""Main and sub streams of the common camera brands.

Most cameras send two streams: a full-quality main stream and a small sub stream. HomeWatch
works best watching the small one and recording the big one (copied, never decoded).
"""
from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

# (main stream pattern, sub stream replacement), (sub stream pattern, main stream replacement)
_PAIRS = [
    (r"([?&]subtype=)0\b", r"\g<1>1", r"([?&]subtype=)1\b", r"\g<1>0"),              # Dahua, Amcrest, Lorex
    (r"(/Streaming/Channels/\d*?)01\b", r"\g<1>02", r"(/Streaming/Channels/\d*?)02\b", r"\g<1>01"),  # Hikvision
    (r"(?i)_main\b", "_sub", r"(?i)_sub\b", "_main"),                                   # Reolink
    (r"(?i)/main/", "/sub/", r"(?i)/sub/", "/main/"),                                   # older Hikvision, others
    (r"(?i)/stream1\b", "/stream2", r"(?i)/stream2\b", "/stream1"),                     # TP-Link Tapo
    (r"(?i)av0_0\b", "av0_1", r"(?i)av0_1\b", "av0_0"),                                 # many generic cameras
]


def sub_stream_for(url: str) -> str | None:
    """The sub stream that goes with a main stream address, if the brand's pattern is known."""
    for main, to_sub, _sub, _to_main in _PAIRS:
        if re.search(main, url):
            return re.sub(main, to_sub, url, count=1)
    return None


def main_stream_for(url: str) -> str | None:
    """The main stream that goes with a sub stream address, if the brand's pattern is known."""
    for _main, _to_sub, sub, to_main in _PAIRS:
        if re.search(sub, url):
            return re.sub(sub, to_main, url, count=1)
    return None


def stream_answers(url: str, timeout: float = 4.0) -> bool:
    """True if the camera says this RTSP stream exists (a quick DESCRIBE, no video decoded)."""
    from .discovery import rtsp_describe

    p = urlsplit(url)
    if p.scheme.lower() != "rtsp" or not p.hostname:
        return False
    path = p.path + (f"?{p.query}" if p.query else "")
    try:
        return rtsp_describe(p.hostname, p.port or 554, path, unquote(p.username or ""),
                             unquote(p.password or ""), timeout=timeout).status == 200
    except Exception:  # noqa: BLE001 - not a private address, bad port, no answer...
        return False
