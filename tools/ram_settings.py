"""Step 13: settings of Windows that take load off the RAM for good. All can be put back; each asks for administrator rights once.

Most "RAM tweaks" one can read about do nothing: Windows 11 does not even read their values any more. Two things help:
memory compression, which some tuned editions of Windows switch off, and page files that are big enough.
"""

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

_SERVICE = r"SYSTEM\CurrentControlSet\Services\SysMain"  # it starts the compression, nothing else does
_CHOICES = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Superfetch"
_MEMORY = r"SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management"
_COMPRESSION = 0x200  # its bit in AdminEnable and AdminDisable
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
    """Returns what went wrong. A part may be done all the same: what counts is how the settings are afterwards."""
    result = run_elevated(f"$ErrorActionPreference = 'Stop'\n{script}", timeout=120, stop=stop)
    if result.ok or result.refused or result.code == NOT_BEGUN:
        return "" if result.ok else result.output
    return "Windows đang bận nên chưa đổi xong. Đợi một lúc rồi xem lại." if result.timed_out else f"Windows không cho đổi: {result.output or result.code}"


# ===== Memory compression: Windows presses idle pages together in RAM instead of writing them to the drive =====


class _Ask(ctypes.Structure):  # SYSTEM_STORE_INFORMATION
    _fields_ = [("version", wintypes.ULONG), ("kind", wintypes.ULONG), ("answer", ctypes.c_void_p), ("size", wintypes.ULONG)]


class _Pressed(ctypes.Structure):  # SM_MEM_COMPRESSION_INFO_REQUEST
    _fields_ = [("version", wintypes.ULONG), ("pid", wintypes.ULONG)] + [(name, ctypes.c_uint64) for name in ("room", "stored", "pressed", "unique")]


def compression() -> dict[str, Any]:
    """on: it works now. later: it will after the next restart. stored: bytes that lie in there, pressed: what is left of them."""
    start, yes, no = (value or 0 for value in compression_settings().values())
    later = start == 2 and (yes & no != 0 or not no & _COMPRESSION)
    answer = _Pressed(version=3)
    ask = _Ask(1, 22, ctypes.addressof(answer), ctypes.sizeof(answer))
    status = ntdll.NtQuerySystemInformation(109, ctypes.byref(ask), ctypes.sizeof(ask), None) & 0xFFFFFFFF
    on = {0: True, 0xC00001A9: False}.get(status, later)  # any other answer says nothing about it
    return {"on": on, "later": later, "stored": answer.stored, "pressed": answer.pressed}


def written_out() -> int:
    """Bytes that Windows has written from RAM to the page files since it started."""
    figures = (wintypes.ULONG * 128)()  # SYSTEM_PERFORMANCE_INFORMATION
    ntdll.NtQuerySystemInformation(2, ctypes.byref(figures), ctypes.sizeof(figures), None)
    return figures[24] * 4096  # DirtyPagesWriteCount


def compression_settings() -> dict[str, Optional[int]]:
    """What Windows goes by when it starts; None: there is no such value."""
    return {"Start": _read(_SERVICE, "Start"), "AdminEnable": _read(_CHOICES, "AdminEnable"), "AdminDisable": _read(_CHOICES, "AdminDisable")}


def switched_on_here() -> bool:
    """Only the command below sets this bit. A Windows that nobody has changed presses without it."""
    return bool((_read(_CHOICES, "AdminEnable") or 0) & _COMPRESSION)


def compression_on(stop: threading.Event) -> str:
    """Clears the "switched off" bit, lets SysMain start with Windows and starts it."""
    problem = _change("Enable-MMAgent -MemoryCompression -ErrorAction Stop", stop)  # it lies in a module, which does not see the preference
    for _ in range(20 if compression()["later"] else 0):  # the service may need longer than the command waits for it
        if compression()["on"] or stop.wait(1):
            break
    return problem


def compression_back(before: dict[str, Optional[int]], stop: threading.Event) -> str:
    """Everything as it was before compression_on. What is pressed together already stays so until the next restart."""
    kind = {2: "Automatic", 3: "Manual"}.get(before.get("Start") or 4, "Disabled")
    lines = [f"Set-Service SysMain -StartupType {kind}"]
    for name in ("AdminEnable", "AdminDisable"):
        value = before.get(name)
        lines.append(f"Remove-ItemProperty {_place(_CHOICES)} -Name {name}" if value is None else f"Set-ItemProperty {_place(_CHOICES)} -Name {name} -Value {int(value)} -Type DWord")
    return _change("\n".join([*lines, "Restart-Service SysMain -Force" if kind == "Automatic" else "Stop-Service SysMain -Force"]), stop)


# ===== Virtual memory: RAM and page files together are all that Windows can promise to programs =====


def ran_out(days: int = 30) -> int:
    """How often Windows had nothing left to promise in the last days. Programs fail or end themselves then."""
    text = ctypes.create_unicode_buffer(2000)
    kernel32.FormatMessageW(0x800 | 0x200, kernel32.GetModuleHandleW("ntdll.dll"), 0xC000012D, 0, text, 2000, None)  # in the language of Windows
    title = re.match(r"\{(.+?)\}", text.value)
    query = f"*[System[Provider[@Name='Application Popup'] and (EventID=26) and TimeCreated[timediff(@SystemTime) <= {days * 86_400_000}]]]"
    try:
        found = subprocess.run(["wevtutil", "qe", "System", f"/q:{query}", "/c:300", "/f:xml", "/uni:true"], capture_output=True, timeout=10, creationflags=CREATE_NO_WINDOW).stdout
    except (OSError, subprocess.TimeoutExpired):
        return 0
    return found.decode("utf-16", "replace").count(title.group(1)) if title else 0


def page_files() -> list[str]:
    """One line for each: its path, its smallest and its biggest size in MB."""
    return list(_read(_MEMORY, "PagingFiles") or [])


def is_used(page_file: str) -> bool:
    """Has Windows opened it since the last start?"""
    return any(str(used).lower().endswith(page_file.lower()) for used in _read(_MEMORY, "ExistingPageFiles") or [])


def _built_in_ssd(letter: str) -> bool:
    """Asks the drive itself, which answers at once. Not one on USB: Windows would crash when somebody pulls it out."""
    kernel32.CreateFileW.restype = wintypes.HANDLE
    drive = wintypes.HANDLE(kernel32.CreateFileW(f"\\\\.\\{letter}", 0, 3, None, 3, 0, None))
    device, head = ctypes.create_string_buffer(1024), ctypes.create_string_buffer(1024)  # STORAGE_DEVICE_DESCRIPTOR, DEVICE_SEEK_PENALTY_DESCRIPTOR
    known = [kernel32.DeviceIoControl(drive, 0x2D1400, (wintypes.DWORD * 3)(what), 12, answer, 1024, ctypes.byref(wintypes.DWORD()), None)  # IOCTL_STORAGE_QUERY_PROPERTY
             for what, answer in ((0, device), (7, head))]
    kernel32.CloseHandle(drive)
    return all(known) and wintypes.DWORD.from_buffer(device, 28).value != 7 and not head.raw[8]  # BusTypeUsb; a head that has to move


def more_page_file(drives: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Another page file, on an SSD with 20 GB to spare, a second one first: what it is, its path, and the lines with it. None: no good place."""
    in_use = [str(path)[4:] for path in _read(_MEMORY, "ExistingPageFiles") or []]  # \??\C:\pagefile.sys
    taken = {path[:2].upper() for path in [*page_files(), *in_use[:1]]}  # one that was just taken off the list may come back at once
    good = [d for d in drives if d["health"] in ("good", "") and d["letter"] not in taken and d["free"] > 36 * _GB and _built_in_ssd(d["letter"])]
    if not good:
        return None
    drive = max(good, key=lambda d: (not d["system"], d["free"]))
    size, path = min(32, (drive["free"] - 20 * _GB) // _GB), f"{drive['letter'].lower()}\\pagefile.sys"
    # "?:" lets Windows choose the drive, and then it takes no second file: the first one stays where it is, in a size of its own choice
    lines = [f"{in_use[0].lower() if in_use else 'c:' + chr(92) + 'pagefile.sys'} 0 0" if line.startswith("?") else line for line in page_files()]
    return {"what": f"tối đa {size} GB trên ổ {drive['letter']}", "path": path, "lines": [*lines, f"{path} {size * 512} {size * 1024}"]}


def set_page_files(lines: list[str], stop: threading.Event) -> str:
    """Counts from the next start of Windows. It deletes a page file that is not in the list any more by itself."""
    script = f"New-ItemProperty {_place(_MEMORY)} -Name PagingFiles -PropertyType MultiString -Force -Value @({', '.join(map(ps_quote, lines))}) | Out-Null"
    return _change(script, stop)
