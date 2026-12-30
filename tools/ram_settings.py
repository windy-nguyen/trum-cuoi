from __future__ import annotations

import ctypes
import re
import subprocess
import threading
import winreg
from ctypes import wintypes
from typing import Any, Optional

from tools.elevated import CREATE_NO_WINDOW, NOT_BEGUN, ps_quote, run_elevated

ntdll = ctypes.WinDLL("ntdll")
kernel32 = ctypes.WinDLL("kernel32")
kernel32.GetModuleHandleW.restype = ctypes.c_void_p
kernel32.FormatMessageW.argtypes = [wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.LPWSTR, wintypes.DWORD, ctypes.c_void_p]

_SERVICE = r"SYSTEM\CurrentControlSet\Services\SysMain"
_CHOICES = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Superfetch"
_MEMORY = r"SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management"
_COMPRESSION = 0x200
_GB = 1 << 30


def _read(path: str, name: str) -> Any:
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
            return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return None


def _place(path: str) -> str:
    return "-LiteralPath " + ps_quote("HKLM:\\" + path)


def _change(script: str, stop: threading.Event) -> str:
    result = run_elevated(f"$ErrorActionPreference = 'Stop'\n{script}", timeout=120, stop=stop)
    if result.ok or result.refused or result.code == NOT_BEGUN:
        return "" if result.ok else result.output
    return "Windows đang bận nên chưa đổi xong. Đợi một lúc rồi xem lại." if result.timed_out else f"Windows không cho đổi: {result.output or result.code}"


class _Ask(ctypes.Structure):
    _fields_ = [("version", wintypes.ULONG), ("kind", wintypes.ULONG), ("answer", ctypes.c_void_p), ("size", wintypes.ULONG)]


class _Pressed(ctypes.Structure):
    _fields_ = [("version", wintypes.ULONG), ("pid", wintypes.ULONG)] + [(name, ctypes.c_uint64) for name in ("room", "stored", "pressed", "unique")]


def compression() -> dict[str, Any]:
    start, yes, no = (value or 0 for value in compression_settings().values())
    later = start == 2 and (yes & no != 0 or not no & _COMPRESSION)
    answer = _Pressed(version=3)
    ask = _Ask(1, 22, ctypes.addressof(answer), ctypes.sizeof(answer))
    status = ntdll.NtQuerySystemInformation(109, ctypes.byref(ask), ctypes.sizeof(ask), None) & 0xFFFFFFFF
    on = {0: True, 0xC00001A9: False}.get(status, later)
    return {"on": on, "later": later, "stored": answer.stored, "pressed": answer.pressed}


def written_out() -> int:
    figures = (wintypes.ULONG * 128)()
    ntdll.NtQuerySystemInformation(2, ctypes.byref(figures), ctypes.sizeof(figures), None)
    return figures[24] * 4096


def compression_settings() -> dict[str, Optional[int]]:
    return {"Start": _read(_SERVICE, "Start"), "AdminEnable": _read(_CHOICES, "AdminEnable"), "AdminDisable": _read(_CHOICES, "AdminDisable")}


def switched_on_here() -> bool:
    return bool((_read(_CHOICES, "AdminEnable") or 0) & _COMPRESSION)


def compression_on(stop: threading.Event) -> str:
    problem = _change("Enable-MMAgent -MemoryCompression -ErrorAction Stop", stop)
    for _ in range(20 if compression()["later"] else 0):
        if compression()["on"] or stop.wait(1):
            break
    return problem


def compression_back(before: dict[str, Optional[int]], stop: threading.Event) -> str:
    kind = {2: "Automatic", 3: "Manual"}.get(before.get("Start") or 4, "Disabled")
    lines = [f"Set-Service SysMain -StartupType {kind}"]
    for name in ("AdminEnable", "AdminDisable"):
        value = before.get(name)
        lines.append(f"Remove-ItemProperty {_place(_CHOICES)} -Name {name}" if value is None else f"Set-ItemProperty {_place(_CHOICES)} -Name {name} -Value {int(value)} -Type DWord")
    return _change("\n".join([*lines, "Restart-Service SysMain -Force" if kind == "Automatic" else "Stop-Service SysMain -Force"]), stop)


def ran_out(days: int = 30) -> int:
    text = ctypes.create_unicode_buffer(2000)
    kernel32.FormatMessageW(0x800 | 0x200, kernel32.GetModuleHandleW("ntdll.dll"), 0xC000012D, 0, text, 2000, None)
    title = re.match(r"\{(.+?)\}", text.value)
    query = f"*[System[Provider[@Name='Application Popup'] and (EventID=26) and TimeCreated[timediff(@SystemTime) <= {days * 86_400_000}]]]"
    try:
        found = subprocess.run(["wevtutil", "qe", "System", f"/q:{query}", "/c:300", "/f:xml", "/uni:true"], capture_output=True, timeout=10, creationflags=CREATE_NO_WINDOW).stdout
    except (OSError, subprocess.TimeoutExpired):
        return 0
    return found.decode("utf-16", "replace").count(title.group(1)) if title else 0


def page_files() -> list[str]:
    return list(_read(_MEMORY, "PagingFiles") or [])


def is_used(page_file: str) -> bool:
    return any(str(used).lower().endswith(page_file.lower()) for used in _read(_MEMORY, "ExistingPageFiles") or [])


def _built_in_ssd(letter: str) -> bool:
    kernel32.CreateFileW.restype = wintypes.HANDLE
    drive = wintypes.HANDLE(kernel32.CreateFileW(f"\\\\.\\{letter}", 0, 3, None, 3, 0, None))
    device, head = ctypes.create_string_buffer(1024), ctypes.create_string_buffer(1024)
    known = [kernel32.DeviceIoControl(drive, 0x2D1400, (wintypes.DWORD * 3)(what), 12, answer, 1024, ctypes.byref(wintypes.DWORD()), None)
             for what, answer in ((0, device), (7, head))]
    kernel32.CloseHandle(drive)
    return all(known) and wintypes.DWORD.from_buffer(device, 28).value != 7 and not head.raw[8]


def more_page_file(drives: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    in_use = [str(path)[4:] for path in _read(_MEMORY, "ExistingPageFiles") or []]
    taken = {path[:2].upper() for path in [*page_files(), *in_use[:1]]}
    good = [d for d in drives if d["health"] in ("good", "") and d["letter"] not in taken and d["free"] > 36 * _GB and _built_in_ssd(d["letter"])]
    if not good:
        return None
    drive = max(good, key=lambda d: (not d["system"], d["free"]))
    size, path = min(32, (drive["free"] - 20 * _GB) // _GB), f"{drive['letter'].lower()}\\pagefile.sys"
    lines = [f"{in_use[0].lower() if in_use else 'c:' + chr(92) + 'pagefile.sys'} 0 0" if line.startswith("?") else line for line in page_files()]
    return {"what": f"tối đa {size} GB trên ổ {drive['letter']}", "path": path, "lines": [*lines, f"{path} {size * 512} {size * 1024}"]}


def set_page_files(lines: list[str], stop: threading.Event) -> str:
    script = f"New-ItemProperty {_place(_MEMORY)} -Name PagingFiles -PropertyType MultiString -Force -Value @({', '.join(map(ps_quote, lines))}) | Out-Null"
    return _change(script, stop)
