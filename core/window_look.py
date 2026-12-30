from __future__ import annotations

import ctypes
from pathlib import Path

import webview

BAR = {"day": "#F3EFFF", "night": "#16151D"}
TEXT = {"day": "#241B3F", "night": "#F7F5FF"}

_user32, _dwmapi = ctypes.windll.user32, ctypes.windll.dwmapi
_user32.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
_user32.LoadImageW.restype = ctypes.c_void_p
_user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_void_p]
_dwmapi.DwmSetWindowAttribute.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]


def free_screen() -> tuple[int, int, int, int]:
    room = (ctypes.c_long * 4)()
    _user32.SystemParametersInfoW(0x30, 0, room, 0)
    scale = _user32.GetDpiForSystem() / 96
    return tuple(int(edge / scale) for edge in room)


def _handle(window: webview.Window) -> int:
    native = getattr(window, "native", None)
    return int(native.Handle.ToInt64()) if hasattr(native, "Handle") else 0


def paint_title(window: webview.Window, mood: str, colour: str = "") -> None:
    hwnd = _handle(window)
    if not hwnd:
        return
    bgr = lambda rgb: int(rgb[5:7] + rgb[3:5] + rgb[1:3], 16)
    for what, value in ((20, int(mood == "night")), (35, bgr(colour or BAR[mood])), (36, bgr(TEXT[mood]))):
        number = ctypes.c_int(value)
        _dwmapi.DwmSetWindowAttribute(hwnd, what, ctypes.byref(number), ctypes.sizeof(number))


def set_icon(window: webview.Window, icon: Path) -> None:
    hwnd = _handle(window)
    if not hwnd:
        return
    for which, metric in ((1, 11), (0, 49)):
        size = _user32.GetSystemMetrics(metric)
        handle = _user32.LoadImageW(None, str(icon), 1, size, size, 0x10)
        if handle:
            _user32.SendMessageW(hwnd, 0x80, which, handle)
