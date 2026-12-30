"""Step 13: what holds the RAM, giving back what lies idle, and closing programs. Settings of Windows are in ram_settings.py.

A program goes on running and loses nothing when its pages go: it gets back what it needs, a moment later than usual.
"""

from __future__ import annotations

import base64
import ctypes
import os
import threading
import time
import winreg
from collections import Counter, defaultdict
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any, Optional

ntdll = ctypes.WinDLL("ntdll")
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32")
dwmapi = ctypes.WinDLL("dwmapi")
version = ctypes.WinDLL("version")
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.K32EmptyWorkingSet.argtypes = [wintypes.HANDLE]
kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE, *[ctypes.POINTER(ctypes.c_uint64)] * 4]
for _name in ("IsWindowVisible", "IsWindowEnabled", "IsHungAppWindow", "GetWindowTextLengthW"):
    getattr(user32, _name).argtypes = [wintypes.HWND]
user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.FindWindowExW.restype = wintypes.HWND
user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetWindow.restype = wintypes.HWND
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PrivateExtractIconsW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.POINTER(wintypes.HICON), ctypes.POINTER(wintypes.UINT), wintypes.UINT, wintypes.UINT]
user32.DestroyIcon.argtypes = [wintypes.HICON]
version.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]
_EachWindow = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

_LOOK, _TRIM, _END = 0x1000, 0x0100, 0x0001  # rights: PROCESS_QUERY_LIMITED_INFORMATION, _SET_QUOTA, _TERMINATE
_PAGE = 4096
# What these start is a program of its own
_STARTERS = {"system", "smss.exe", "wininit.exe", "winlogon.exe", "services.exe", "svchost.exe", "userinit.exe", "sihost.exe", "explorer.exe"}
_SHELLS = {"cmd.exe", "powershell.exe"}  # lie in Windows' folder, but the user started them
_CONSOLES = ("conhost.exe", "openconsole.exe")  # the second one comes with Windows Terminal
_SYSTEM = "windows"  # the key of everything that belongs to Windows
# Games end themselves when another program reaches for their memory, and so do their guards
_HANDS_OFF = ("robloxplayer", "fivem", "anticheat", "battleye", "faceit", *(f"\\{folder}" for folder in (
    "riot ", "steamapps\\", "epic games\\", "xboxgames\\", "garena\\", "hoyoplay\\", "ea games\\", "ubisoft\\", "overwatch\\", "world of warcraft\\")))

QUIET = 10.0  # a process counts as idle after so many seconds of doing next to nothing. After 3 s a third of the pages came back at once
WORTH = 2 << 20  # less than that in one process is not worth the trouble
SMALL = 50 << 20  # programs below that are shown as one line


class _Process(ctypes.Structure):  # SYSTEM_PROCESS_INFORMATION
    _fields_ = [
        ("next", wintypes.ULONG), ("threads", wintypes.ULONG), ("own", ctypes.c_int64), ("faults", wintypes.ULONG), ("most_threads", wintypes.ULONG),
        ("cycles", ctypes.c_uint64), ("born", ctypes.c_int64), ("user", ctypes.c_int64), ("kernel", ctypes.c_int64),
        ("name_length", wintypes.USHORT), ("name_room", wintypes.USHORT), ("name", ctypes.c_void_p),
        ("priority", wintypes.LONG), ("pid", ctypes.c_size_t), ("parent", ctypes.c_size_t), ("handles", wintypes.ULONG), ("session", wintypes.ULONG),
        ("key", ctypes.c_size_t), ("most_space", ctypes.c_size_t), ("space", ctypes.c_size_t), ("page_faults", wintypes.ULONG),
        *[(f"pages_{i}", ctypes.c_size_t) for i in range(8)], ("promised", ctypes.c_size_t),
    ]


class _ImageName(ctypes.Structure):  # SYSTEM_PROCESS_ID_INFORMATION
    _fields_ = [("pid", ctypes.c_size_t), ("length", wintypes.USHORT), ("room", wintypes.USHORT), ("text", ctypes.c_void_p)]


class _Lists(ctypes.Structure):  # SYSTEM_MEMORY_LIST_INFORMATION, in pages
    _fields_ = [
        ("zeroed", ctypes.c_size_t), ("free", ctypes.c_size_t), ("modified", ctypes.c_size_t), ("no_write", ctypes.c_size_t), ("bad", ctypes.c_size_t),
        ("standby", ctypes.c_size_t * 8), ("reused", ctypes.c_size_t * 8), ("for_pagefile", ctypes.c_size_t),
    ]


class _Totals(ctypes.Structure):  # PERFORMANCE_INFORMATION, in pages
    _fields_ = [("size", wintypes.DWORD)] + [(name, ctypes.c_size_t) for name in (
        "commit", "limit", "most_commit", "total", "available", "cache", "kernel", "paged", "nonpaged", "page")] + [
        (name, wintypes.DWORD) for name in ("handles", "processes", "threads")]


@dataclass
class Process:
    pid: int
    parent: int
    born: int
    name: str
    own: int  # bytes of RAM that only this process uses, as Task Manager shows them
    promised: int  # bytes that Windows has promised it, in RAM or on the drive (commit)
    cycles: int  # work done so far
    session: int


def processes() -> dict[int, Process]:
    """All processes, in one look and without opening any of them."""
    size = 1 << 20
    while True:
        box = ctypes.create_string_buffer(size)
        needed = wintypes.ULONG()
        if ntdll.NtQuerySystemInformation(5, box, size, ctypes.byref(needed)) & 0xFFFFFFFF != 0xC0000004:  # STATUS_INFO_LENGTH_MISMATCH
            break
        size = needed.value + (1 << 18)  # more may start in the meantime
    found, at = {}, ctypes.addressof(box)
    while True:
        p = _Process.from_address(at)
        if p.pid:
            name = ctypes.wstring_at(p.name, p.name_length // 2) if p.name else ""
            found[p.pid] = Process(p.pid, p.parent, p.born, name, p.own, p.promised, p.cycles, p.session)
        if not p.next:
            return found
        at += p.next


def totals() -> dict[str, int]:
    """The figures of Task Manager, in bytes."""
    t, lists = _Totals(size=ctypes.sizeof(_Totals)), _Lists()
    kernel32.K32GetPerformanceInfo(ctypes.byref(t), t.size)
    ntdll.NtQuerySystemInformation(80, ctypes.byref(lists), ctypes.sizeof(lists), None)
    pages = {"total": t.total, "used": t.total - t.available, "cached": sum(lists.standby), "commit": t.commit, "limit": t.limit}
    return {name: count * _PAGE for name, count in pages.items()}


def _path(pid: int) -> str:
    """The file it runs from, the way the kernel writes it: \\Device\\HarddiskVolume3\\Windows\\explorer.exe. The process is not opened."""
    text = ctypes.create_unicode_buffer(2048)
    ask = _ImageName(pid, 0, 4096, ctypes.addressof(text))
    return text.value if ntdll.NtQuerySystemInformation(88, ctypes.byref(ask), ctypes.sizeof(ask), None) == 0 else ""


def _windows_folder() -> str:
    drive, _, folder = os.environ.get("SystemRoot", r"C:\Windows").partition("\\")
    device = ctypes.create_unicode_buffer(300)
    kernel32.QueryDosDeviceW(drive, device, 300)
    return f"{device.value}\\{folder}\\".lower()


def _title(path: str) -> str:
    """What the maker calls the program, else the name of its file."""
    path = rf"\\?\GLOBALROOT{path}"
    size = version.GetFileVersionInfoSizeW(path, None)
    box, at, length = ctypes.create_string_buffer(size or 1), ctypes.c_void_p(), wintypes.UINT()
    if size and version.GetFileVersionInfoW(path, 0, size, box) and version.VerQueryValueW(box, r"\VarFileInfo\Translation", ctypes.byref(at), ctypes.byref(length)) and length.value >= 4:
        language, table = (wintypes.WORD * 2).from_address(at.value)
        if version.VerQueryValueW(box, rf"\StringFileInfo\{language:04x}{table:04x}\FileDescription", ctypes.byref(at), ctypes.byref(length)) and length.value > 1:
            return ctypes.wstring_at(at.value).strip()
    return os.path.splitext(os.path.basename(path))[0]


def icon_of(path: str) -> str:
    """The icon of a program as a data URL; "" = it has none. path: as _path() gives it."""
    import clr

    clr.AddReference("System.Drawing")
    from System import IntPtr
    from System.Drawing import Icon
    from System.Drawing.Imaging import ImageFormat
    from System.IO import MemoryStream

    icon, number = wintypes.HICON(), wintypes.UINT()
    if user32.PrivateExtractIconsW(rf"\\?\GLOBALROOT{path}", 0, 64, 64, ctypes.byref(icon), ctypes.byref(number), 1, 0) != 1 or not icon:
        return ""
    try:
        png = MemoryStream()
        Icon.FromHandle(IntPtr(icon.value)).ToBitmap().Save(png, ImageFormat.Png)
        return "data:image/png;base64," + base64.b64encode(bytes(png.ToArray())).decode()
    finally:
        user32.DestroyIcon(icon)


def _windows() -> dict[int, list[int]]:
    """Process -> its windows on the taskbar."""
    found: dict[int, list[int]] = defaultdict(list)

    def each(hwnd: int, _: int) -> bool:
        if user32.IsWindowVisible(hwnd) and not user32.GetWindow(hwnd, 4) and not user32.GetWindowLongW(hwnd, -20) & 0x80:  # GW_OWNER, WS_EX_TOOLWINDOW
            hidden, pid = wintypes.DWORD(), wintypes.DWORD()
            dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(hidden), 4)  # DWMWA_CLOAKED. 2: it lies on another virtual desktop
            if hidden.value in (0, 2) and user32.GetWindowTextLengthW(hwnd):
                inner = user32.FindWindowExW(hwnd, None, "Windows.UI.Core.CoreWindow", None)  # a Store app stands in a frame of Windows
                user32.GetWindowThreadProcessId(inner or hwnd, ctypes.byref(pid))
                found[pid.value].append(hwnd)
        return True

    user32.EnumWindows(_EachWindow(each), 0)
    return found


def _console(pid: int) -> int:
    """The conhost.exe that a command writes to; 0: it is no command, or cannot be asked."""
    host, handle = ctypes.c_size_t(), kernel32.OpenProcess(_LOOK, False, pid)
    if handle:
        ntdll.NtQueryInformationProcess(wintypes.HANDLE(handle), 49, ctypes.byref(host), ctypes.sizeof(host), None)  # ProcessConsoleHostProcess
        kernel32.CloseHandle(handle)
    return host.value & ~3


def _speed() -> int:
    """Cycles of one core in a second."""
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
        return winreg.QueryValueEx(key, "~MHz")[0] * 1_000_000


@dataclass
class Program:
    """What the user opened, with everything that it started."""

    key: str
    title: str
    members: list[Process]
    windows: list[int]  # on the taskbar
    front: bool = False  # one of the two that the user has worked with last
    locked: str = ""  # why it cannot be closed from here
    hung: bool = False  # none of its windows has answered for a while

    @property
    def ram(self) -> int:
        return sum(p.own for p in self.members)

    @property
    def held(self) -> str:
        """Why it must not be ended by force. It may be asked to close."""
        if self.locked or self.windows and not self.hung:
            return self.locked or "App đang mở, có thể có phần chưa lưu."
        return "Có lệnh đang chạy ở bên trong. Bạn thoát ở chính app đó." if any(p.name.lower() in _CONSOLES for p in self.members) else ""


class RamRoom:
    """Looks from time to time. What a process did between two looks tells whether it stands idle."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._first = self._at = 0.0  # the first and the last look
        self._work: dict[tuple[int, int], int] = {}  # process -> cycles it had used by then
        self._quiet: dict[tuple[int, int], float] = {}  # process -> since when it has done next to nothing
        self._paths: dict[tuple[int, int], str] = {}
        self._consoles: dict[tuple[int, int], int] = {}
        self._open: dict[tuple[int, int], bool] = {}  # does Windows let this app take its pages?
        self._titles: dict[str, str] = {}
        self._hung: dict[int, float] = {}  # window -> since when it does not answer
        self._system, self._speed, self._session = _windows_folder(), _speed(), processes()[os.getpid()].session  # another session is another user's

    def _idle(self, p: Process) -> float:
        """For how many seconds it has done next to nothing."""
        return self._at - self._quiet.get((p.pid, p.born), self._at)

    def programs(self) -> list[Program]:
        with self._lock:
            running, now = processes(), time.monotonic()
            hung = self._hung if now - self._at <= QUIET else {}  # what was before a pause says nothing
            if now - self._at >= 1:  # two looks in the same moment say nothing
                little = (now - self._at) * self._speed / 1000  # a thousandth of one core
                was, self._work = self._work, {(p.pid, p.born): p.cycles for p in running.values()}
                self._quiet = {i: self._quiet.get(i, now) if i in was and cycles - was[i] <= little else now for i, cycles in self._work.items()}
                self._paths, self._consoles, self._open = ({i: x for i, x in known.items() if i in self._work} for known in (self._paths, self._consoles, self._open))
                self._first, self._at = self._first or now, now
            windows = _windows()
            self._hung = {w: hung.get(w, now) for its in windows.values() for w in its if user32.IsHungAppWindow(w)}
            # They come from the front to the back. What always stays on top (WS_EX_TOPMOST) need not be what the user works with
            last_used = [pid for pid, its in windows.items() if pid != os.getpid() and not all(user32.GetWindowLongW(w, -20) & 0x8 for w in its)][:2]

            def starter(p: Process) -> Optional[Process]:
                up = running.get(p.parent)
                if up and up is not p and up.born <= p.born:  # else its number was given to a younger process
                    return up if up.session == p.session and up.name.lower() not in _STARTERS else None
                # Git Bash ends itself when it hands over to a command: the console still knows where that one belongs
                i = (p.pid, p.born)
                if i not in self._consoles:
                    self._consoles[i] = _console(p.pid) if p.session else 0
                return running.get(self._consoles[i])

            found: dict[str, Program] = {}
            for p in running.values():
                top, passed = p, {p.pid}
                while top.pid not in windows and (up := starter(top)) and up.pid not in passed:  # with a window it is a program of its own: a game that Steam started
                    top = up
                    passed.add(top.pid)
                program = self._program(found, top, windows)
                program.members.append(p)
                program.front |= p.pid in last_used
                if p.pid == os.getpid():
                    program.title, program.locked, program.front = "App này", "Bạn đang dùng app này.", True
            for program in found.values():
                # Not at once: on a PC short of RAM many programs pause. And a second copy that still answers may hold unsaved work
                program.hung = bool(program.windows) and all(now - self._hung.get(w, now) >= QUIET for w in program.windows)
                if not program.windows and program.key != _SYSTEM and not program.locked:
                    program.title = self._heaviest(program)  # a command that waits for others: it goes by what does the work
            return sorted(found.values(), key=lambda program: -program.ram)

    def _present(self) -> list[Program]:
        """The programs after a pause: of the time in between only the average is known, so see who is at work right now."""
        if time.monotonic() - self._at > QUIET:
            self.programs()
            time.sleep(1)
        return self.programs()

    def _heaviest(self, program: Program) -> str:
        ram: Counter[str] = Counter()
        for p in program.members:
            ram[p.name] += p.own
        name = ram.most_common(1)[0][0]
        return self._title_of(_path(next(p.pid for p in program.members if p.name == name))) or program.title

    def _title_of(self, path: str) -> str:
        if path and path.lower() not in self._titles:
            self._titles[path.lower()] = _title(path)
        return self._titles.get(path.lower(), "")

    def _program(self, found: dict[str, Program], top: Process, windows: dict[int, list[int]]) -> Program:
        i = (top.pid, top.born)
        if i not in self._paths:
            self._paths[i] = _path(top.pid)
        key = self._paths[i].lower()
        if top.name.lower() in _CONSOLES and top.session == self._session:  # what started these commands is gone
            program = found.setdefault("commands", Program("commands", "Lệnh đang chạy ngầm", [], [], locked="Đây là việc đang chạy dở của một app khác, tắt ngang sẽ hỏng việc."))
        elif top.session != self._session or not key or key.startswith(self._system) and top.name.lower() not in _SHELLS:
            program = found.setdefault(_SYSTEM, Program(_SYSTEM, "Windows", [], [], locked="Windows cần để chạy."))
        else:
            program = found.setdefault(key, Program(key, self._title_of(self._paths[i]), [], []))
        program.windows += [w for w in windows.get(top.pid, []) if w not in program.windows]
        return program

    # ===== What the page shows =====

    def look(self) -> dict[str, Any]:
        found, now = [program for program in self._present() if program.key != _SYSTEM], totals()
        idle, small = self._spare(found), [program for program in found if program.ram < SMALL]
        return {
            **now,
            "idle": sum(p.own for p in idle),
            "idle_count": len(idle),
            "sure": self._at - self._first >= QUIET,  # before that nobody can have been idle long enough
            "apps": [self._row(program) for program in found if program.ram >= SMALL],
            "rest": [len(small), sum(program.ram for program in small)],
            "system": now["used"] - sum(program.ram for program in found),  # Windows, drivers, and what several programs share
        }

    def _row(self, program: Program) -> dict[str, Any]:
        count = Counter(p.name for p in program.members)
        return {
            "key": program.key, "name": program.title, "ram": program.ram, "promised": sum(p.promised for p in program.members),
            "count": len(program.members), "parts": count.most_common(6), "locked": program.locked, "window": bool(program.windows), "held": program.held,
        }

    # ===== Giving back =====

    def _spare(self, found: list[Program]) -> list[Process]:
        """Processes whose pages can go without anybody noticing."""
        return [
            p for program in found if program.key != _SYSTEM and not program.front for p in program.members
            if p.own >= WORTH and self._idle(p) >= QUIET and not any(part in program.key + p.name.lower() for part in _HANDS_OFF) and self._lets_us(p)
        ]

    def _lets_us(self, p: Process) -> bool:
        """Windows refuses when the process runs with more rights than this app."""
        i = (p.pid, p.born)
        if i not in self._open:
            handle = kernel32.OpenProcess(_LOOK | _TRIM, False, p.pid)
            self._open[i] = bool(handle and kernel32.CloseHandle(handle))
        return self._open[i]

    def give_back(self) -> tuple[int, int]:
        """Take the pages of the processes that stand idle. Returns from how many, and how many bytes."""
        spare = self._spare(self._present())
        for p in spare:
            handle = kernel32.OpenProcess(_LOOK | _TRIM, False, p.pid)
            if handle:
                kernel32.K32EmptyWorkingSet(handle)
                kernel32.CloseHandle(handle)
        now = processes()
        left = [p.own - now[p.pid].own for p in spare if p.pid in now and now[p.pid].born == p.born]
        return sum(size > 0 for size in left), sum(size for size in left if size > 0)

    @staticmethod
    def write_down() -> None:
        """Pages with something new in them are free only when Windows has them on the drive. It takes its time over that, so ask
        for it now. Needs no rights; waits until it is done."""
        ntdll.NtSetSystemInformation(80, ctypes.byref(ctypes.c_int(3)), 4)  # SystemMemoryListInformation, MemoryFlushModifiedList

    # ===== Closing =====

    def close(self, key: str, force: bool) -> str:
        """Ask a program to close, as the X of its windows does, or end it with everything that it started. Returns what is in the way."""
        program = next((x for x in self.programs() if x.key == key), None)
        if program is None:
            return ""  # it is gone already
        if program.locked or force and program.held:
            return program.locked or program.held
        if force:
            done = [_end(p) for p in sorted(program.members, key=lambda p: p.born)]  # the oldest first: it cannot start the others again
        elif not program.windows:
            return ""  # they are closed already
        else:
            if not all(map(user32.IsWindowEnabled, program.windows)):
                return f"{program.title} đang mở một hộp thoại. Bạn trả lời nó trước đã."
            done = []
            for window in program.windows:
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
                user32.AllowSetForegroundWindow(pid)  # its question about unsaved work may come to the front
                done.append(user32.PostMessageW(window, 0x0010, 0, 0))  # WM_CLOSE
        return "" if any(done) else f"Windows không cho app này đóng {program.title}. Bạn đóng ở chính cửa sổ của nó."


def _end(p: Process) -> bool:
    handle = kernel32.OpenProcess(_LOOK | _END, False, p.pid)
    if not handle:
        return False
    times = [ctypes.c_uint64() for _ in range(4)]
    kernel32.GetProcessTimes(handle, *map(ctypes.byref, times))
    done = times[0].value == p.born and kernel32.TerminateProcess(handle, 1)  # the number may belong to another process by now
    kernel32.CloseHandle(handle)
    return bool(done)
