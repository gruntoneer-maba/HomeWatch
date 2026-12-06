"""The graphics cards in this computer, and which one does which job.

On Windows the cards are listed through DXGI, the same numbering that DirectML (object
detection) and FFmpeg's D3D11VA (video decoding) use. With two cards, HomeWatch can unpack
camera video on one and run detection on the other, so neither gets overloaded: a busy card
whose driver runs out of memory can crash every program using it.
"""
from __future__ import annotations

import logging
import os

log = logging.getLogger(__name__)

AUTO = "auto"
VENDORS = {0x8086: "Intel", 0x1002: "AMD", 0x10DE: "NVIDIA", 0x1414: "Microsoft"}


def list_adapters() -> list[dict]:
    """[{index, name, vendor, memory}] for each real graphics card; [] if not on Windows."""
    if os.name != "nt":
        return []
    try:
        return _dxgi_adapters()
    except Exception as e:  # noqa: BLE001 - never stop HomeWatch over this
        log.warning("Couldn't list the graphics cards: %s", e)
        return []


def _dxgi_adapters() -> list[dict]:  # pragma: no cover - Windows only
    import ctypes
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("d1", wintypes.DWORD), ("d2", wintypes.WORD), ("d3", wintypes.WORD), ("d4", ctypes.c_ubyte * 8)]

    class LUID(ctypes.Structure):
        _fields_ = [("low", wintypes.DWORD), ("high", wintypes.LONG)]

    class DESC1(ctypes.Structure):
        _fields_ = [("Description", wintypes.WCHAR * 128), ("VendorId", wintypes.UINT), ("DeviceId", wintypes.UINT),
                    ("SubSysId", wintypes.UINT), ("Revision", wintypes.UINT),
                    ("DedicatedVideoMemory", ctypes.c_size_t), ("DedicatedSystemMemory", ctypes.c_size_t),
                    ("SharedSystemMemory", ctypes.c_size_t), ("AdapterLuid", LUID), ("Flags", wintypes.UINT)]

    # IID_IDXGIFactory1 {770aae78-f26f-4dba-a829-253c83d1b387}
    iid = GUID(0x770AAE78, 0xF26F, 0x4DBA, (ctypes.c_ubyte * 8)(0xA8, 0x29, 0x25, 0x3C, 0x83, 0xD1, 0xB3, 0x87))
    factory = ctypes.c_void_p()
    hr = ctypes.windll.dxgi.CreateDXGIFactory1(ctypes.byref(iid), ctypes.byref(factory))
    if hr != 0:
        raise OSError(f"CreateDXGIFactory1 failed ({hr & 0xFFFFFFFF:#x})")

    def method(obj, index, *argtypes):
        vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)(vtbl[index])

    release = 2               # IUnknown::Release
    enum_adapters1 = 12       # IDXGIFactory1::EnumAdapters1
    get_desc1 = 10            # IDXGIAdapter1::GetDesc1
    out = []
    try:
        i = 0
        while i < 16:
            adapter = ctypes.c_void_p()
            hr = method(factory, enum_adapters1, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p))(
                factory, i, ctypes.byref(adapter))
            if hr != 0:          # DXGI_ERROR_NOT_FOUND: no more cards
                break
            try:
                d = DESC1()
                if method(adapter, get_desc1, ctypes.POINTER(DESC1))(adapter, ctypes.byref(d)) == 0 \
                        and not d.Flags & 2:          # DXGI_ADAPTER_FLAG_SOFTWARE (Basic Render Driver)
                    out.append({"index": i, "name": d.Description.strip(),
                                "vendor": VENDORS.get(d.VendorId, f"{d.VendorId:#06x}"),
                                "memory": int(d.DedicatedVideoMemory)})
            finally:
                method(adapter, release)(adapter)
            i += 1
    finally:
        method(factory, release)(factory)
    return out


def find(adapters: list[dict], name: str) -> dict | None:
    """The card saved in the settings (by name, so it survives card order changes)."""
    if not name or name == AUTO:
        return None
    for a in adapters:
        if a["name"] == name:
            return a
    return None


def _integrated(a: dict) -> bool:
    return a["vendor"] == "Intel" and a["memory"] < 1 << 30


def choose(adapters: list[dict], decode_pref: str = AUTO, detect_pref: str = AUTO) -> tuple[dict | None, dict | None]:
    """(card for unpacking video, card for detection). None means "let the software pick".

    Automatic: with an Intel built-in chip next to another card, video goes to the Intel chip
    (Quick Sync is very good at it) and detection to the other card."""
    decode, detect = find(adapters, decode_pref), find(adapters, detect_pref)
    if len(adapters) >= 2:
        onboard = [a for a in adapters if _integrated(a)]
        others = sorted((a for a in adapters if not _integrated(a)), key=lambda a: -a["memory"])
        if detect is None and detect_pref == AUTO and others:
            detect = others[0]
        if decode is None and decode_pref == AUTO and onboard and others:
            decode = onboard[0]
    return decode, detect


def describe(a: dict | None) -> str:
    if not a:
        return "Chosen by Windows"
    gb = a["memory"] / (1 << 30)
    return f"{a['name']} ({gb:.0f} GB)" if gb >= 1 else a["name"]
