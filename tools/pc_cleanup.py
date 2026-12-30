"""Step 13: how full and how healthy the drives are, and what can be cleared away safely.

Removing the wrong thing is the worst fault this module can have, so when in doubt a thing stays:
- only a few folders are looked at, all named by Windows itself, and nothing that lies behind a link is ever touched;
- a file goes through the very handle with which it was examined. Nobody else has the file open at that moment, so it is
  not in use, and it cannot change between the last look and the removal;
- driver packages are left to Windows' own pnputil, without /force, so that Windows refuses what it still needs.
"""

from __future__ import annotations

import contextlib
import ctypes
import heapq
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
import uuid
import winreg
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterator, Optional

try:
    from tools.elevated import ElevatedResult, is_admin, ps_quote, run_elevated
except ImportError:
    from elevated import ElevatedResult, is_admin, ps_quote, run_elevated

CREATE_NO_WINDOW = 0x08000000
KEEP_DAYS = 7
_IN_USE = "file đang được dùng nên giữ lại."

# id: name, what it is and what happens when it is gone, whether Windows asks for administrator rights
GROUPS: dict[str, tuple[str, str, bool]] = {
    "old_drivers": ("Driver cũ", "Bản ngay trước bản đang dùng vẫn được giữ để bạn quay lại khi cần.", True),
    "shader_cache": ("Bộ nhớ đệm đồ họa", "Game tự tạo lại khi cần, lần mở đầu tiên sẽ chậm hơn một chút.", False),
    "app_cache": ("Bộ nhớ đệm trình duyệt và phần mềm", "Ảnh và trang web lưu tạm, tự tải lại khi cần. Mật khẩu, lịch sử, đăng nhập vẫn còn.", False),
    "temp": ("File tạm", "Phần mềm bỏ quên hơn 7 ngày; ảnh, video và tài liệu luôn được giữ lại.", False),
    "crash_reports": ("Báo cáo lỗi cũ", "Bản ghi Windows để lại khi phần mềm bị lỗi, đã hơn 7 ngày.", False),
    "recycle_bin": ("Thùng rác", "File bạn đã xóa. Dọn rồi là mất hẳn, không lấy lại được nữa.", False),
}
SHOWN = 200  # so many files of a group are shown one by one, the biggest first


def _stopped(stop: Optional[threading.Event]) -> bool:
    return stop is not None and stop.is_set()


def _size(size: int) -> str:
    """15784004813 -> '14,7 GB', counted the way Explorer counts."""
    for unit, name in ((1 << 40, "TB"), (1 << 30, "GB"), (1 << 20, "MB")):
        if size >= unit:
            value = size / unit
            return (f"{value:.1f}".replace(".", ",") if value < (10 if name == "MB" else 100) else f"{value:.0f}") + f" {name}"
    return f"{-(-size // 1024)} KB"


def _number(count: int) -> str:
    return f"{count:,}".replace(",", ".")


def _run(command: list[str], seconds: float, stop: Optional[threading.Event] = None) -> bytes:
    """What a program prints; nothing if it fails, takes too long or the user presses stop."""
    try:
        proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
    except OSError:
        return b""
    end = time.monotonic() + seconds
    while True:
        try:
            out, _ = proc.communicate(timeout=0.2)
            return out if proc.returncode == 0 else b""
        except subprocess.TimeoutExpired:
            if time.monotonic() > end or _stopped(stop):
                proc.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.communicate(timeout=1)
                return b""


kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
kernel32.CreateFileW.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
kernel32.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
kernel32.SetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
kernel32.GetFinalPathNameByHandleW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]

_NO_HANDLE = ctypes.c_void_p(-1).value
_READ_DATA, _WRITE_DATA, _READ_ATTRIBUTES, _WRITE_ATTRIBUTES, _DELETE = 0x1, 0x2, 0x80, 0x100, 0x10000
_READ_ONLY, _FOLDER, _NORMAL, _LINK = 0x1, 0x10, 0x80, 0x400
_AS_IT_IS = 0x02000000 | 0x00200000  # open folders as well, and a link itself instead of what it points to
_ANY_AGE = 1 << 62


class _Times(ctypes.Structure):  # FILE_BASIC_INFO
    _fields_ = [("created", ctypes.c_int64), ("read", ctypes.c_int64), ("written", ctypes.c_int64), ("changed", ctypes.c_int64),
                ("attributes", wintypes.DWORD)]


class _Room(ctypes.Structure):  # FILE_STANDARD_INFO
    _fields_ = [("on_disk", ctypes.c_int64), ("size", ctypes.c_int64), ("names", wintypes.DWORD), ("leaving", ctypes.c_byte), ("folder", ctypes.c_byte)]


def _ask(handle: int, times: _Times, room: _Room) -> bool:
    return bool(kernel32.GetFileInformationByHandleEx(handle, 0, ctypes.byref(times), ctypes.sizeof(times))
                and kernel32.GetFileInformationByHandleEx(handle, 1, ctypes.byref(room), ctypes.sizeof(room)))


def _lies_at(handle: int, path: str) -> bool:
    """Is this really the file of that name, or did a link on the way lead somewhere else?"""
    real = ctypes.create_unicode_buffer(2 * len(path) + 2)  # an emoji takes two places
    return 0 < kernel32.GetFinalPathNameByHandleW(handle, real, len(real), 0) < len(real) and real.value.lower() == path.lower()


def _drop(handle: int, times: _Times, rehearse: bool = False) -> bool:
    """Remove what this handle has open. Windows says no if a program still runs from it or has it mapped into memory.
    A rehearsal takes it back at once: the file stays, and the answer tells whether it could go."""
    if times.attributes & _READ_ONLY:
        open_up = _Times(attributes=times.attributes & ~_READ_ONLY or _NORMAL)
        if not kernel32.SetFileInformationByHandle(handle, 0, ctypes.byref(open_up), ctypes.sizeof(open_up)):
            return False
    yes, no = ctypes.c_byte(1), ctypes.c_byte(0)
    free = bool(kernel32.SetFileInformationByHandle(handle, 4, ctypes.byref(yes), 1))
    if free and rehearse:
        kernel32.SetFileInformationByHandle(handle, 4, ctypes.byref(no), 1)
    if times.attributes & _READ_ONLY and (rehearse or not free):  # it stays, so everything becomes as it was
        kernel32.SetFileInformationByHandle(handle, 0, ctypes.byref(times), ctypes.sizeof(times))
    return free


# Two looks at the same file at once would each find the other's handle and take the file for one in use.
_TURNS = [threading.Lock() for _ in range(64)]


def _turn(path: str) -> threading.Lock:
    return _TURNS[hash(path.lower()) % len(_TURNS)]


def _examine(path: str, limit: int, folder: bool = False, peek: bool = False, remove: bool = False, rehearse: bool = False) -> tuple[str, int]:
    """Look at one file or folder through a handle that nobody shares, and remove it through the same handle if asked to.

    Gives ("fits", the bytes on disk that it frees) or the reason why it stays: "used", "touched" (since the folder was
    listed), "young", "work" (a person's, by its first bytes), "gone", "barred" (no rights, a link, ...).
    """
    # The right to write is asked for because Windows refuses it while a program runs from the file.
    access = _DELETE | _READ_ATTRIBUTES | _WRITE_ATTRIBUTES | (0 if folder else _WRITE_DATA) | (_READ_DATA if peek else 0)
    with _turn(path):
        handle = kernel32.CreateFileW(path, access, 0, None, 3, _AS_IT_IS, None)
        if handle == _NO_HANDLE and not folder and ctypes.get_last_error() == 5:  # perhaps only read-only
            handle = kernel32.CreateFileW(path, access & ~_WRITE_DATA, 0, None, 3, _AS_IT_IS, None)
        if handle == _NO_HANDLE:
            error = ctypes.get_last_error()
            return ("used" if error in (32, 33) else "gone" if error in (2, 3) else "barred"), 0
        try:
            times, room = _Times(), _Room()
            if not _ask(handle, times, room) or times.attributes & _LINK or bool(times.attributes & _FOLDER) != folder or not _lies_at(handle, path):
                return "barred", 0
            if max(times.created, times.written) >= limit:
                return "touched", 0
            if times.changed >= limit:
                return "young", 0
            if peek:
                head, got = ctypes.create_string_buffer(16), wintypes.DWORD()
                if not kernel32.ReadFile(handle, head, 16, ctypes.byref(got), None) or _WORK_HEADS.match(head.raw[: got.value]):
                    return "work", 0
                if path.lower().endswith("dmp") and head.raw[:4] not in (b"MDMP", b"PAGE"):  # no crash report, but perhaps an exported database
                    return "work", 0
            if (remove or rehearse) and not _drop(handle, times, rehearse):
                return "used", 0
            return "fits", room.on_disk if room.names == 1 and not folder else 0  # a second name elsewhere keeps the data
        finally:
            kernel32.CloseHandle(handle)


def _limit(name: str) -> int:
    """What was touched after this moment stays; in Windows' own count of time. Copies that come back by themselves may be young."""
    return int((time.time() - (0 if name == "app_cache" else KEEP_DAYS * 86400) + 11644473600) * 10_000_000)


def _moment(facts: os.stat_result) -> int:
    """When a file in a listing was last made or written."""
    return max(facts.st_mtime_ns, facts.st_ctime_ns) // 100 + 116444736000000000


def _root(base: str, *parts: str) -> str:
    """A folder to look into, or "" if it is missing, too close to the drive's root, or reached through a link."""
    path = os.path.join(base, *parts) if base else ""
    if not re.fullmatch(r"[A-Za-z]:(\\[^\\/:*?\"<>|]+){2,}", path) or {".", ".."} & set(path.split("\\")):
        return ""
    path = "\\\\?\\" + path  # names longer than 260 letters, and names that end in a dot or a space
    handle = kernel32.CreateFileW(path, _READ_ATTRIBUTES, 7, None, 3, _AS_IT_IS, None)
    if handle == _NO_HANDLE:
        return ""
    try:
        times, room = _Times(), _Room()
        fine = _ask(handle, times, room) and times.attributes & _FOLDER and not times.attributes & _LINK and _lies_at(handle, path)
        return path if fine else ""
    finally:
        kernel32.CloseHandle(handle)


def _entries(folder: str) -> list[os.DirEntry]:
    if not folder:
        return []
    try:
        with os.scandir(folder) as entries:
            return list(entries)
    except OSError:
        return []


def _all_in(folder: str, limit: int, stop: Optional[threading.Event], names: Optional[re.Pattern[str]] = None) -> Optional[tuple[dict[str, int], list[str]]]:
    """Every file in a folder with its last moment, and the folders with the deepest first. None if anything in it speaks
    against removing it: a link, a part that cannot be read, something touched after `limit`, a name that `names` finds."""
    files: dict[str, int] = {}
    folders, waiting = [folder], [folder]
    while waiting:
        here = waiting.pop()
        try:
            with _turn(here), os.scandir(here) as entries:
                for entry in entries:
                    facts = entry.stat(follow_symlinks=False)
                    name = unicodedata.normalize("NFC", entry.name)  # a Mac writes 'bản nháp' with its marks apart
                    if facts.st_file_attributes & _LINK or _moment(facts) >= limit or (names and names.search(name)) or _stopped(stop):
                        return None
                    if facts.st_file_attributes & _READ_ONLY and entry.name.lower().endswith(_PROGRAMS):
                        return None  # with a read-only program there is no way to tell beforehand whether it is running
                    if facts.st_file_attributes & _FOLDER:
                        folders.append(entry.path)
                        waiting.append(entry.path)
                    else:
                        files[entry.path] = _moment(facts)
        except OSError:
            return None
    return files, folders[::-1]


@dataclass
class _Lot:
    """Files that go together or not at all."""

    line: str  # under which line it is shown
    files: list[str]
    folders: list[str] = field(default_factory=list)
    peek: bool = False  # look into the files whose ending tells nothing
    running: int = 0  # their program is open: they stay, and this is how big they are
    sizes: list[int] = field(default_factory=list)  # of the files, once they were weighed


@dataclass
class _Tally:
    freed: int = 0
    removed: int = 0
    kept: int = 0
    reason: str = ""
    failed: bool = False
    lines: dict[str, list[int]] = field(default_factory=dict)  # line: how many, how big
    files: list[tuple[int, str]] = field(default_factory=list)
    running: dict[str, int] = field(default_factory=dict)  # programs that must be closed first, and what that would free


# What a program running from a folder holds on to. It goes first: if Windows refuses it, the rest of the folder stays whole.
_PROGRAMS = (".exe", ".dll", ".pyd", ".node", ".sys", ".ocx", ".tmp")
# Endings that tell enough. A file with any other ending is looked into before it goes.
_PLAIN = (".dll", ".exe", ".pyd", ".node", ".js", ".mjs", ".css", ".map", ".wasm", ".woff", ".woff2", ".riv", ".json")


def _step(lot: _Lot, path: str, limit: int, **more: bool) -> tuple[str, int]:
    return _examine(path, limit, peek=lot.peek and not path.lower().endswith(_PLAIN), **more)


def _weigh(lot: _Lot, limit: int, stop: Optional[threading.Event], rehearse: bool = False) -> tuple[str, int]:
    """Does everything in it fit the rules at this moment, and what does it take on disk?

    Right before a removal it is rehearsed: a file that a program holds in memory only, without a handle, shows in no other way.
    """
    lot.sizes.clear()
    for folder in lot.folders:
        state, _ = ("stopped", 0) if _stopped(stop) else _examine(folder, limit, folder=True)
        if state != "fits":
            return state, 0
    for path in lot.files:
        state, size = ("stopped", 0) if _stopped(stop) else _step(lot, path, limit, rehearse=rehearse)
        if state != "fits":
            return state, 0
        lot.sizes.append(size)
    return "fits", sum(lot.sizes)


def _clear(lot: _Lot, limit: int, stop: Optional[threading.Event], tally: _Tally) -> str:
    files = sorted(lot.files, key=lambda name: not name.lower().endswith(_PROGRAMS))
    end = float("inf")
    for number, path in enumerate(files + lot.folders):
        if _stopped(stop):  # what goes together and was begun is still finished, if that takes no more than half a second
            end = min(end, time.monotonic() + (0.5 if number else 0))
            if time.monotonic() >= end:
                return "stopped"
        if number >= len(files):
            _examine(path, _ANY_AGE, folder=True, remove=True)  # not empty any more: Windows leaves it
            continue
        state, size = _step(lot, path, limit, remove=True)
        if state == "fits":
            tally.freed += size
            tally.removed += 1
        elif state != "gone":
            return state
    return "fits"


def _go_through(lots: Iterator[_Lot], limit: int, stop: Optional[threading.Event], tell: Optional[Callable[[int], None]] = None) -> _Tally:
    """Weigh every lot; with `tell` also remove it. So looking and clearing can never follow different rules."""
    tally = _Tally()

    def weigh(lot: _Lot) -> tuple[_Lot, tuple[str, int]]:
        return lot, _weigh(lot, limit, stop, rehearse=bool(tell) and len(lot.files) > 1)

    with ThreadPoolExecutor(6) as pool:  # for the look only: a removal follows its own weighing at once
        for lot, (state, size) in (map if tell else pool.map)(weigh, lots):
            if _stopped(stop):
                break
            if lot.running:
                tally.running[lot.line] = tally.running.get(lot.line, 0) + lot.running
            elif state == "fits" and size:  # what frees nothing is not worth any risk
                if tell:
                    state = _clear(lot, limit, stop, tally)
                    tell(tally.freed)
                else:
                    tally.freed += size
                    tally.removed += len(lot.files)
                    line = tally.lines.setdefault(lot.line, [0, 0])
                    line[0] += len(lot.files)
                    line[1] += size
                    tally.files = heapq.nlargest(SHOWN, [*tally.files, *heapq.nlargest(SHOWN, zip(lot.sizes, lot.files))])
            if state in ("used", "touched"):
                tally.kept += 1
    return tally


_SHADERS = [
    ("Card NVIDIA, game và phần mềm dùng DirectX", r"NVIDIA\DXCache"),
    ("Card NVIDIA, phần mềm dùng OpenGL", r"NVIDIA\GLCache"),
    ("Windows, game và phần mềm dùng DirectX", "D3DSCache"),
    *(("Card AMD", rf"AMD\{name}") for name in ("DxCache", "DxcCache", "Dx9Cache", "VkCache", "GLCache", "OglCache")),
    ("Card Intel", r"Intel\ShaderCache"),
]


def _shader_lots(places: Places, limit: int, stop: Optional[threading.Event]) -> Iterator[_Lot]:
    for line, name in _SHADERS:
        root = _root(places.local, name)
        found = _all_in(root, _ANY_AGE, stop) if root else None
        parts: dict[str, dict[str, int]] = {}
        for path, moment in found[0].items() if found else ():  # name.bin is of no use without its list name.toc, and the other way round
            folder, file = os.path.split(path)
            parts.setdefault(os.path.join(folder, file.split(".")[0]).lower(), {})[path] = moment
        for files in parts.values():
            if max(files.values()) < limit:
                yield _Lot(line, list(files))


# What Chromium keeps only to be faster: in browsers and in every program built on it (Discord, VS Code, Steam, ...).
# Passwords, history and sign-ins lie next to these folders under other names, and those are never looked into.
_CACHES = {"cache", "code cache", "gpucache", "dawncache", "dawngraphitecache", "dawnwebgpucache", "graphitedawncache", "grshadercache", "shadercache",
           "media cache", "cacheddata", "cachedextensionvsixs", "component_crx_cache", "extensions_crx_cache"}
# Other programs: name, folder below AppData\Local, files next to it that belong to it
_COPIES = [
    ("Roblox", r"Roblox\rbx-storage", ("rbx-storage.db", "rbx-storage.db-shm", "rbx-storage.db-wal", "rbx-storage.id")),
    ("Bộ cài Python đã tải (pip)", r"pip\cache", ()),
    ("Bộ cài Node.js đã tải (npm)", r"npm-cache\_cacache", ()),
]
_NO_NAMES = {"user data", "default", "cefcache", "ebwebview", "webview2", "htmlcache", "localcache", "packages", "roaming", "local", "browser"}


def _is_folder(entry: os.DirEntry) -> bool:
    return entry.stat(follow_symlinks=False).st_file_attributes & (_LINK | _FOLDER) == _FOLDER


def _chromium_homes(folder: str, depth: int) -> Iterator[str]:
    """Where the programs built on Chromium keep their things: each has a file 'Local State' there."""
    entries = _entries(folder)
    if any(entry.name == "Local State" for entry in entries):
        yield folder
    elif depth:
        for entry in entries:
            if _is_folder(entry) and entry.name.lower() != "temp":
                yield from _chromium_homes(entry.path, depth - 1)


def _program_name(home: str, base: str) -> str:
    """'Google Chrome' for ...\\Google\\Chrome\\User Data."""
    parts = [re.sub(r"_[a-z0-9]{13}$|\.exe$|[ -](Corporation|Data)$", "", part) for part in home[len(base):].split("\\") if part and part.lower() not in _NO_NAMES]
    name = parts[1] if len(parts) > 1 and parts[1].lower().startswith(parts[0].lower()) else " ".join(parts[:2])
    return "VS Code" if name == "Code" else name[:1].upper() + name[1:]


def _cache_lots(places: Places, limit: int, stop: Optional[threading.Event]) -> Iterator[_Lot]:
    def lot(line: str, folders: list[str], beside: list[str], is_open: bool) -> Iterator[_Lot]:
        """All caches of a program go together or not at all: half of one could confuse it."""
        if is_open:
            size = sum(_weight(folder, stop) for folder in folders)
            if size >= 50 << 20:
                yield _Lot(line, [], running=size)
            return
        found = [part for part in (_all_in(folder, limit, stop) for folder in folders) if part]
        files = [path for part in found for path in part[0]]
        if files:
            yield _Lot(line, files + beside, [folder for part in found for folder in part[1]])

    for base, depth in ((_root(places.local), 5), (_root(places.roaming), 3)):
        for home in _chromium_homes(base, depth) if base else ():
            if _stopped(stop):
                return
            here = _entries(home)
            profiles = [e.path for e in here if _is_folder(e) and re.fullmatch(r"Default|Guest Profile|Profile \d+", e.name)]
            profiles += [e.path for e in _entries(home + r"\Partitions") if _is_folder(e)]
            folders = [e.path for entries in (here, *map(_entries, profiles)) for e in entries if _is_folder(e) and e.name.lower() in _CACHES]
            yield from lot(_program_name(home, base), folders, [], os.path.exists(home + r"\lockfile"))  # it is there while the program runs
    for entry in _entries(_root(places.local, r"Mozilla\Firefox\Profiles")):
        lock = _root(places.roaming, r"Mozilla\Firefox\Profiles", entry.name)
        folders = [folder for folder in (_root(places.local, r"Mozilla\Firefox\Profiles", entry.name, name) for name in ("cache2", "startupCache")) if folder]
        yield from lot("Firefox", folders, [], bool(lock) and _examine(lock + r"\parent.lock", _ANY_AGE)[0] == "used")
    for line, name, beside in _COPIES:
        folder = _root(places.local, name)
        if folder:
            up = os.path.dirname(folder)
            files = [path for path in (os.path.join(up, file) for file in beside) if os.path.exists(path)]
            yield from lot(line, [folder], files, any(_examine(path, _ANY_AGE)[0] == "used" for path in files))


def _crash_lots(places: Places, limit: int, stop: Optional[threading.Event]) -> Iterator[_Lot]:
    for entry in _entries(_root(places.local, "CrashDumps")):
        facts, dump = entry.stat(follow_symlinks=False), re.fullmatch(r"(.+?)(\.\d+)?\.dmp", entry.name, re.IGNORECASE)
        if dump and not facts.st_file_attributes & (_LINK | _FOLDER) and _moment(facts) < limit:
            yield _Lot(dump[1], [entry.path])
    for base in (places.local, places.program_data):
        for name in ("ReportArchive", "ReportQueue"):
            for entry in _entries(_root(base, r"Microsoft\Windows\WER", name)):
                facts = entry.stat(follow_symlinks=False)
                if facts.st_file_attributes & (_LINK | _FOLDER) == _FOLDER and _moment(facts) < limit:
                    found = _all_in(entry.path, limit, stop)
                    if found:
                        program = entry.name.split("_")  # AppCrash_blender.exe_5c1f..._...
                        yield _Lot(program[1] if len(program) > 2 and program[1] else "Windows", list(found[0]), found[1])


_GUID = r"\{?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\}?"
# How Python names a temporary thing: eight random letters, digits and '_'. 'tmpbackup' or 'tmp_anh2' may be a person's.
_PYTHON = r"(?-i:tmp(?!_)(?=[a-z0-9_]*[0-9_][a-z])[a-z0-9_]{8})"
# A name with spaces or with letters beyond plain English ('Luận văn cuối kỳ.tmp') holds words of a person: it stays, whatever its ending.
_MACHINE_FILES = re.compile(
    r"[!-~]*\.(tmp|log|etl|dmp|mdmp|hdmp)"
    r"|~DF[0-9A-F]+"
    r"|tmp-\d+-\w+"  # Node
    rf"|{_PYTHON}|{_GUID}", re.IGNORECASE | re.DOTALL)
# Names that only a program gives, whatever their ending says.
_MACHINE_ALWAYS = re.compile(
    rf"{_GUID}\.tmp\.(js|mjs|css|map|wasm|node|woff2?|riv)"  # pieces that a browser or an app in web technique unpacked
    r"|vietsub_[0-9a-f]{10}\.(ass|srt)"  # this app, when it was cut off in the middle of its work
    r"|setup log \d{4}-\d\d-\d\d #\d{3}\.txt", re.IGNORECASE)  # Inno Setup
# Left out on purpose, because a person has opened or saved what lies in them: 7zO..., Rar$..., Temp1_....zip, codex-..., vscode-...
_MACHINE_FOLDERS = re.compile(
    r"[!-~]*\.tmp"  # is-4F2K1.tmp, nsx81C4.tmp, 3B5.tmp: installers
    r"|_MEI\d+"  # PyInstaller
    r"|(longtieng|longtieng_thu|videongan|docchu|amthanh|rembg_prev|tienich_gif)_[a-z0-9_]{8}"  # this app
    r"|tmp-\d+-\w+"
    r"|(?-i:\.tmp[A-Za-z0-9]{6})"  # Rust
    r"|scoped_dir\d+_\d+|(chrome|msedge|edge)\w*_(BITS|url_fetcher)_\d+_\d+"
    rf"|{_PYTHON}|{_GUID}", re.IGNORECASE | re.DOTALL)

# Endings of what people make, save or keep. In doubt an ending belongs in this list.
_WORK_ENDINGS = r"""
    blend\d* max ma mb c4d hip\w* ztl zpr zbr spp sbs sbsar fbx obj mtl stl dae gltf glb 3ds 3mf 3dm usd[acz]? abc ply ste?p ige?s
    skp dwg dxf rvt rfa ifc sldprt sldasm slddrw f3d ipt iam x3d vox bvh vrm pm[xd] vmd unity unitypackage prefab asset uasset umap uproject
    tscn tres godot rbxlx? rbxmx? mview gcode
    png jpe?g jpe jfif gif bmp dib webp tiff? hei[cf] avif svg ico icns cur tga dds exr hdr psd psb ai eps xcf kra ora clip sai2? procreate
    afphoto afdesign afpub cdr indd sketch fig raw cr[23] nef arw dng orf rw2 raf jp2 jxl aseprite pxd
    mp4 m4v mov mkv webm avi wmv flv f4v mpe?g m2ts mts ts 3gp vob ogv mxf rm rmvb prproj aep aet drp veg kdenlive camproj fcpxml imovie\w*
    srt ass ssa vtt sub idx lrc sbv
    mp3 wav flac m4a m4b aac ogg oga opus wma aiff? aif amr midi? flp als cpr ptx rpp aup3? au band logicx? mscz musicxml sf2 sfz
    docx? docm dotx? xlsx? xlsm xlsb xltx? csv tsv pptx? pptm ppsx? potx? od[tspg] rtf pdf txt md markdown rst tex bib epub mobi azw3? djvu xps oxps
    one onepkg pub vsdx? mpp msg eml mbox pst ost ics vcf pages numbers key keynote html? mhtml? webarchive url wps et dps hwp
    asd wbk xlk bak bkp backup old orig sav save saves autosave rec
    mdb accdb sqlite3? dbf kdbx? pfx p12 pem crt cer ppk ovpn gpg asc wallet
    zip rar 7z tar gz tgz bz2 tbz2? xz txz zst lz4 lzma cab iso img dmg jar apk aab xapk ipa vhdx? vmdk vdi ova qcow2 torrent
    py pyw pyx ipynb js mjs cjs jsx tsx vue svelte luau? cs csproj vbproj vcxproj sln cpp cxx cc c h hpp hxx java kts? swift go rs rb php pl
    sh bash ps1 psm1 bat cmd vbs ahk sql r rmd m mm asm s ino pas dpr dart scala ex exs elm hs clj lisp css scss sass less aspx? jsp gradle toml ya?ml
    glsl hlsl shader cg patch diff gitignore env
    wmf emf pdn pcx ppm dpx dcm srw pef x3f xd drawio excalidraw xmind mmap fla swf
    divx 3g2 asf dv m2v y4m braw r3d ogm amv mod tod wtv qt mlt aaf omf edl otio mogrt wlmp
    mka ape wv tta ac3 dts m4r caf gp[345x]? sib mus ptb sf3
    lwo wrl dwf dgn 3dxml catpart catproduct prt x_t sat jt kicad\w* sch pcb brd
    wri wpd fb2 prc lit lyx sty cls ris enl nbib nb mat npy npz h5 hdf5 parquet feather rds rdata dta safetensors gguf ckpt onnx
    wim esd swm cb[rz7t] tib gho vbk nrg mdf daa ace arj lzh lha r\d\d z\d\d
"""
_WORK_NAMES = re.compile(r"\.(?:" + "|".join(_WORK_ENDINGS.split()) + r")(?![a-z0-9])"  # also 'plan.docx~RF3a2b.tmp'
                         r"|auto.?sav|recover|backup|unsaved|draft|ban.?nhap|sao.?luu|khoi.?phuc|bản.?nháp|sao.?lưu|khôi.?phục", re.IGNORECASE)
# The first bytes of pictures, sound, video, documents, 3D and archives, for files whose ending does not say what they are.
_WORK_HEADS = re.compile(
    rb"BLENDER|\x28\xb5\x2f\xfd"  # Blender, plain and packed
    rb"|\x89PNG|\xff\xd8\xff|GIF8|BM|II\*\x00|II\+\x00|MM\x00\*|8BPS|gimp xcf|\x00\x00\x01\x00|v/1\x01|#\?RADIANCE|DDS |<svg"
    rb"|....(?:ftyp|moov|mdat|wide|jP  )|RIFF|RF64|FORM|\x1a\x45\xdf\xa3|OggS|fLaC|ID3|\xff[\xe2-\xfb]|MThd|FLV|\x00\x00\x01[\xb3\xba]|0&\xb2u|\.snd"
    rb"|%PDF|%!PS|\{\\rtf|\xd0\xcf\x11\xe0|AC10|<!DOCTYPE|<html|From |\x00\x01\x00\x00Standard "
    rb"|PK\x03\x04|PK\x05\x06|Rar!|7z\xbc\xaf|\x1f\x8b|BZh|\xfd7zXZ|MSCF|\x04\x22\x4d\x18"
    rb"|Kaydara|glTF|<roblox|solid |ply\n|# Blender|# Wavefront|HIERARCHY|FLhd", re.DOTALL | re.IGNORECASE)


def _own_folders() -> list[str]:
    """Where this app itself lives and works: its unpacked parts lie in the temp folder, too."""
    own = [getattr(sys, "_MEIPASS", ""), os.path.dirname(sys.executable), os.getcwd()]
    return ["\\\\?\\" + os.path.realpath(path).lower() + "\\" for path in own if path]


def _temp_lots(places: Places, limit: int, stop: Optional[threading.Event]) -> Iterator[_Lot]:
    own, starts = _own_folders(), places.starts()
    for base in (places.local, places.windows):
        for entry in _entries(_root(base, "Temp")):
            name, facts = entry.name, entry.stat(follow_symlinks=False)
            if _stopped(stop):
                return
            if facts.st_file_attributes & _LINK or _moment(facts) >= limit or name.lower() in starts:
                continue
            if not facts.st_file_attributes & _FOLDER:
                if _MACHINE_ALWAYS.fullmatch(name):
                    yield _Lot("Nhật ký cài đặt" if name.lower().endswith(".txt") else "Mảnh trang web và phần mềm đã bung ra", [entry.path])
                elif _MACHINE_FILES.fullmatch(name) and not _WORK_NAMES.search(name):
                    ending = os.path.splitext(name)[1].lower()
                    line = {".log": "Nhật ký của phần mềm (.log)", ".etl": "Nhật ký của Windows (.etl)"}.get(ending)
                    line = line or ("Bản ghi lỗi (.dmp)" if ending.endswith("dmp") else "File tạm (.tmp)")
                    yield _Lot(line, [entry.path], peek=True)
            elif _MACHINE_FOLDERS.fullmatch(name) and not _WORK_NAMES.search(name) and not any(path.startswith(entry.path.lower() + "\\") for path in own):
                if name.upper().startswith("_MEI"):
                    # A program that was cut off leaves all its parts behind: pictures and archives of its own among them.
                    # They came in one go. Anything that came later could be somebody's, and then the folder stays.
                    unpacked = facts.st_ctime_ns // 100 + 116444736000000000 + 180 * 10_000_000
                    found = _all_in(entry.path, min(limit, unpacked), stop)
                    if found and entry.path + r"\base_library.zip" in found[0]:
                        yield _Lot("Phần mềm đã tự bung ra để chạy", list(found[0]), found[1])
                else:
                    found = _all_in(entry.path, limit, stop, _WORK_NAMES)
                    if found:
                        yield _Lot("Thư mục tạm của phần mềm", list(found[0]), found[1], peek=True)


_PRINTERS = ("{4d36e979-e325-11ce-bfc1-08002be10318}", "{1ed2bbf9-11f0-4084-b21f-ad83a8e6dcdc}")  # used by the spooler, not by a device
_DEVICE_KINDS = {
    "{4d36e968-e325-11ce-bfc1-08002be10318}": "card đồ họa",
    "{4d36e96c-e325-11ce-bfc1-08002be10318}": "âm thanh",
    "{4d36e972-e325-11ce-bfc1-08002be10318}": "mạng",
    "{e0cbf06c-cd8b-4647-bb8a-263b43f0f974}": "Bluetooth",
}


@dataclass(frozen=True)
class Package:
    """A driver package in Windows' store."""

    oem: str  # oem13.inf: a mere number, which Windows gives anew once it is free
    original: str
    maker: str
    kind: str  # its device class
    extension: str
    stamp: str  # '09/04/2026 32.0.16.1692', month first, as Windows writes it
    used: bool = False  # a device runs with it, plugged in or not
    noted: bool = False  # Windows still points to it: the way back for a device, or a service that starts from its folder
    beaten_by: frozenset[str] = frozenset()  # packages that Windows prefers to it for a device
    folder: str = ""
    bytes: int = 0

    @property
    def family(self) -> tuple[str, ...]:
        return tuple(text.lower() for text in (self.original, self.maker, self.kind, self.extension))

    @property
    def age(self) -> Optional[tuple[tuple[int, ...], tuple[int, int, int]]]:
        """Version and date, or None if they cannot be read."""
        found = re.fullmatch(r"(\d\d)/(\d\d)/(\d{4}) (\d+(?:\.\d+)+)", self.stamp)
        return (tuple(map(int, found[4].split("."))), (int(found[3]), int(found[1]), int(found[2]))) if found else None

    def replaces(self, other: Package) -> bool:
        """The same driver, newer by its version and not older by its date."""
        return bool(self.family == other.family and self.age and other.age and self.age[0] > other.age[0] and self.age[1] >= other.age[1])

    def title(self) -> str:
        """For people: 'Driver card đồ họa NVIDIA 616.92 (04/09/2026)'."""
        version, (year, month, day) = self.age or ((0,), (0, 0, 0))
        shown = ".".join(map(str, version))
        what = _DEVICE_KINDS.get(self.kind, "")
        if self.maker.lower().startswith("nvidia") and what == "card đồ họa" and len(version) == 4:
            digits = f"{version[2]}{version[3]:04}"[-5:]  # 32.0.16.1692 is what NVIDIA calls 616.92
            shown = f"{digits[:3]}.{digits[3:]}"
        return f"Driver {what + ' ' if what else ''}{self.maker} {shown} ({day:02}/{month:02}/{year})"


def _read_packages(drivers: bytes, devices: bytes) -> tuple[list[Package], list[str]]:
    """From pnputil's two lists: the packages, and the devices that run with one of them.

    Both lists also hold the devices that are not plugged in now. An older Windows does not know these lists and prints its
    help instead: then this raises ValueError, and no package is offered.
    """
    try:
        by_package, by_device = (ET.fromstring(raw.decode("utf-8-sig", "replace")) for raw in (drivers, devices))
    except ET.ParseError as exc:
        raise ValueError("pnputil") from exc
    used: set[str] = set()
    beaten: dict[str, set[str]] = {}
    for device in by_device.iter("Device"):
        won, lost = {(device.findtext("DriverName") or "").strip().lower()}, set()
        for match in device.iterfind("MatchingDrivers/DriverName"):
            status = match.findtext("Status") or ""
            (won if "Installed" in status else lost).add((match.get("DriverName") or "").lower())
        used |= won
        for name in lost:
            beaten.setdefault(name, set()).update(won)
    packages, instances = [], []
    for driver in by_package.iter("Driver"):
        name = (driver.get("DriverName") or "").strip().lower()
        ids = [device.get("InstanceId") or "" for device in driver.iter("Device")]
        instances += ids
        if re.fullmatch(r"oem\d+\.inf", name):
            original, maker, kind, extension, stamp = (
                (driver.findtext(tag) or "").strip() for tag in ("OriginalName", "ProviderName", "ClassGuid", "ExtensionId", "DriverVersion"))
            packages.append(Package(name, original, maker, kind.lower(), extension, stamp, used=bool(ids) or name in used,
                                    beaten_by=frozenset(beaten.get(name, ()))))
    if not used - {""}:
        raise ValueError("pnputil: no device at all")
    return packages, instances


class _PropertyKey(ctypes.Structure):
    _fields_ = [("group", ctypes.c_byte * 16), ("number", wintypes.ULONG)]


def _way_back(instances: list[str]) -> set[str]:
    """The packages to which 'Roll Back Driver' would return: Windows notes them with each device, under a key without a name."""
    cfg = ctypes.WinDLL("cfgmgr32")
    cfg.CM_Locate_DevNodeW.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.LPCWSTR, wintypes.ULONG]
    cfg.CM_Get_DevNode_PropertyW.argtypes = [wintypes.DWORD, ctypes.POINTER(_PropertyKey), ctypes.POINTER(wintypes.ULONG), ctypes.c_void_p,
                                             ctypes.POINTER(wintypes.ULONG), wintypes.ULONG]
    key = _PropertyKey((ctypes.c_byte * 16).from_buffer_copy(uuid.UUID("83da6326-97a6-4088-9453-a1923f573b29").bytes_le), 4)
    found = set()
    for instance in instances:
        node, kind, text = wintypes.DWORD(), wintypes.ULONG(), ctypes.create_unicode_buffer(1024)
        room = wintypes.ULONG(ctypes.sizeof(text))
        if cfg.CM_Locate_DevNodeW(ctypes.byref(node), instance, 1):  # 1: also a device that is not plugged in
            continue
        if not cfg.CM_Get_DevNode_PropertyW(node, ctypes.byref(key), ctypes.byref(kind), text, ctypes.byref(room), 0):
            found.add(text.value.split(":")[0].strip().lower())
    return found


def _service_paths() -> str:
    """The programs of all Windows services, in one text."""
    paths = []
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Services") as services:
        for number in range(winreg.QueryInfoKey(services)[0]):
            with contextlib.suppress(OSError), winreg.OpenKey(services, winreg.EnumKey(services, number)) as service:
                paths.append(str(winreg.QueryValueEx(service, "ImagePath")[0]))
    return "\n".join(paths).lower()


def _starts() -> str:
    """What Windows starts by itself, in one text: some people's programs live in the temp folder, run straight from an archive."""
    commands = []
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            for name in ("Run", "RunOnce"):
                key = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\{name}"
                with contextlib.suppress(OSError), winreg.OpenKey(root, key, 0, winreg.KEY_READ | view) as entries:
                    commands += [str(winreg.EnumValue(entries, number)[1]) for number in range(winreg.QueryInfoKey(entries)[1])]
    return "\n".join(commands).lower() + "\n" + _service_paths()


def _store_folder(oem: str) -> str:
    where = ctypes.WinDLL("setupapi").SetupGetInfDriverStoreLocationW
    where.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    path, need = ctypes.create_unicode_buffer(1024), wintypes.DWORD()
    return os.path.dirname(path.value) if where(oem, None, None, path, 1024, ctypes.byref(need)) else ""


def _weight(folder: str, stop: Optional[threading.Event]) -> int:
    """How big the files in a folder are, by its listing alone."""
    size, waiting = 0, [folder]
    while waiting and not _stopped(stop):
        for entry in _entries(waiting.pop()):
            if _is_folder(entry):
                waiting.append(entry.path)
            else:
                size += entry.stat(follow_symlinks=False).st_size
    return size


class _BinFacts(ctypes.Structure):  # SHQUERYRBINFO
    _fields_ = [("length", wintypes.DWORD), ("size", ctypes.c_int64), ("count", ctypes.c_int64)]


def _bin_facts() -> tuple[int, int]:
    """How much lies in the Recycle Bin on all drives, and how many things."""
    facts = _BinFacts(ctypes.sizeof(_BinFacts))
    return (0, 0) if ctypes.WinDLL("shell32").SHQueryRecycleBinW(None, ctypes.byref(facts)) else (facts.size, facts.count)


def _own_number() -> str:
    """Under which number Windows knows this user: each has a folder of that name in the Recycle Bin."""
    home = os.path.normcase(known_folder("5E6C858F-0E22-4760-9AFE-EA3317B67173"))
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList") as profiles:
        for number in (winreg.EnumKey(profiles, n) for n in range(winreg.QueryInfoKey(profiles)[0])):
            with winreg.OpenKey(profiles, number) as profile:
                if os.path.normcase(winreg.ExpandEnvironmentStrings(winreg.QueryValueEx(profile, "ProfileImagePath")[0])) == home:
                    return number
    return ""


def _binned() -> list[tuple[int, str]]:
    """What lies in the Recycle Bin: the size, and where it was before. Windows notes that in a file $I... next to each $R..."""
    found, own = [], _own_number()
    letters = kernel32.GetLogicalDrives()
    for letter in (chr(65 + number) for number in range(26) if own and letters >> number & 1):
        entries = _entries(rf"{letter}:\$Recycle.Bin\{own}") if kernel32.GetDriveTypeW(f"{letter}:\\") == 3 else []
        there = {entry.name for entry in entries}
        for entry in entries:
            if entry.name.startswith("$I") and "$R" + entry.name[2:] in there:  # a note can outlive its file
                with contextlib.suppress(OSError), open(entry.path, "rb") as note:
                    data = note.read(4096)
                    begin = 28 if data[:1] == b"\x02" else 24  # Windows 10 also notes how long the path is
                    found.append((int.from_bytes(data[8:16], "little"), data[begin:].decode("utf-16-le", "replace").split("\0")[0]))
    return found


def _empty_bin() -> _Tally:
    size, count = _bin_facts()
    if count:
        ctypes.WinDLL("shell32").SHEmptyRecycleBinW(None, None, 1 | 2 | 4)  # no question, no window, no sound: the user was asked here
    left, still = _bin_facts()
    tally = _Tally(max(0, size - left), max(0, count - still), still)
    if still:
        tally.reason = f"Còn {_number(still)} mục trong Thùng rác Windows chưa cho xóa."
        tally.failed = still == count
    return tally


def _on_disk(folder: str, stop: Optional[threading.Event] = None) -> int:
    """What a folder takes on disk. Files that have a second name elsewhere are left out: removing one name frees nothing."""
    total = 0
    for place, _, names in os.walk("\\\\?\\" + folder):
        if _stopped(stop):
            break
        for name in names:
            handle = kernel32.CreateFileW(os.path.join(place, name), _READ_ATTRIBUTES, 7, None, 3, _AS_IT_IS, None)
            if handle != _NO_HANDLE:
                times, room = _Times(), _Room()
                total += room.on_disk if _ask(handle, times, room) and room.names == 1 else 0
                kernel32.CloseHandle(handle)
    return total


def _windows_packages(pnputil: str, stop: Optional[threading.Event] = None) -> list[Package]:
    """The driver store as it is now. Looks only; needs no rights."""
    drivers = _run([pnputil, "/enum-drivers", "/devices", "/format", "xml"], 30, stop)
    devices = _run([pnputil, "/enum-devices", "/drivers", "/format", "xml"], 30, stop) if drivers else b""
    packages, instances = _read_packages(drivers, devices)
    back, services = _way_back(instances), _service_paths()
    full = []
    for package in packages:
        folder = _store_folder(package.oem) if not package.used else ""
        noted = package.oem in back or bool(folder) and os.path.basename(folder).lower() in services
        full.append(replace(package, folder=folder, noted=noted))
    return full


def _replaced(packages: list[Package]) -> list[tuple[Package, Package]]:
    """The packages that may go, each with the one in use that has replaced it."""
    pairs = []
    before = set()  # for every package in use the last one before it: there the way back in Device Manager leads
    for present in (package for package in packages if package.used):
        older = [package for package in packages if not package.used and present.replaces(package)]
        for group in (older, [package for package in older if present.oem in package.beaten_by]):
            before |= {max(group, key=lambda package: package.age or ((), ())).oem} if group else set()
    for old in packages:
        newer = [package for package in packages if package.used and package.replaces(old) and package.oem in old.beaten_by]
        if newer and not old.used and not old.noted and old.oem not in before and old.kind not in _PRINTERS:
            pairs.append((old, newer[0]))
    return pairs


@dataclass(frozen=True)
class Places:
    """Everything that is looked at. The app takes what Windows says; tests bring folders and stand-ins of their own."""

    local: str = ""  # C:\Users\...\AppData\Local
    roaming: str = ""
    program_data: str = ""
    windows: str = ""
    pnputil: str = ""
    packages: Callable[..., list[Package]] = _windows_packages
    elevated: Callable[..., ElevatedResult] = run_elevated
    starts: Callable[[], str] = _starts


def known_folder(name: str) -> str:
    """A folder as Windows itself knows it; "" if it does not say."""
    shell, ole = ctypes.WinDLL("shell32"), ctypes.WinDLL("ole32")
    shell.SHGetKnownFolderPath.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
    ole.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    path = ctypes.c_void_p()
    try:
        failed = shell.SHGetKnownFolderPath(uuid.UUID(name).bytes_le, 0, None, ctypes.byref(path))
        return "" if failed or not path.value else ctypes.wstring_at(path.value)
    finally:
        ole.CoTaskMemFree(path)


def _windows_places() -> Places:
    windows = known_folder("F38BF404-1D43-42F2-9305-67DE0B28FC23")
    return Places(local=known_folder("F1B32785-6FBA-4FCF-9D55-7B8E7F157091"), roaming=known_folder("3EB685DB-65F9-4CF6-A03A-E3EF65729F3D"),
                  program_data=known_folder("62AB5D82-FDC1-4DC3-A9DD-070D1D495D97"),
                  windows=windows, pnputil=os.path.join(windows, r"System32\pnputil.exe") if windows else "")


_LOTS: dict[str, Callable[..., Iterator[_Lot]]] = {
    "shader_cache": _shader_lots, "app_cache": _cache_lots, "temp": _temp_lots, "crash_reports": _crash_lots}


def _old_packages(places: Places, stop: Optional[threading.Event]) -> list[tuple[Package, Package]]:
    try:
        pairs = _replaced(places.packages(places.pnputil, stop))
    except ValueError:  # a Windows that cannot say it in full
        return []
    sized = [(replace(old, bytes=_on_disk(old.folder, stop)), present) for old, present in pairs if old.folder]
    return [pair for pair in sized if pair[0].bytes]


def _look(name: str, places: Places, stop: Optional[threading.Event]) -> Optional[dict[str, Any]]:
    """One group as the window shows it, or None if there is nothing in it to clear."""
    title, about, admin = GROUPS[name]
    try:
        if name == "old_drivers":
            pairs = _old_packages(places, stop)
            tally = _Tally(sum(old.bytes for old, _ in pairs), len(pairs))
            items = [f"{old.title()}: {_size(old.bytes)}" for old, _ in sorted(pairs, key=lambda pair: -pair[0].bytes)]
        elif name == "recycle_bin":
            tally, items = _Tally(*_bin_facts()), []
            tally.files = heapq.nlargest(SHOWN, _binned()) if tally.removed else []
        else:
            limit = _limit(name)
            tally = _go_through(_LOTS[name](places, limit, stop), limit, stop)
            lines = sorted(tally.lines.items(), key=lambda line: -line[1][1])
            items = [f"{line}: {_number(count)} file, {_size(size)}" for line, (count, size) in lines]
            items += [f"{line}: {_size(size)}, đang mở nên chưa dọn được" for line, size in sorted(tally.running.items(), key=lambda line: -line[1])]
    except Exception:  # a group that cannot be looked at must not hide the others
        return None
    if not tally.freed and not tally.running:
        return None
    files = [[path.removeprefix("\\\\?\\"), size] for size, path in tally.files]
    return {"id": name, "name": title, "desc": about, "bytes": tally.freed, "count": tally.removed, "admin": admin, "items": items,
            "files": files, "running": [line for line in tally.running]}


def scan_junk(stop: Optional[threading.Event] = None, *, places: Optional[Places] = None) -> list[dict[str, Any]]:
    """What could be cleared away now, the biggest group first. Changes nothing. Empty if it was stopped."""
    places = places or _windows_places()
    with ThreadPoolExecutor(len(GROUPS)) as pool:
        groups = [group for group in pool.map(lambda name: _look(name, places, stop), GROUPS) if group]
    return [] if _stopped(stop) else sorted(groups, key=lambda group: -group["bytes"])


# Windows is asked once more right before each removal: the number may have been given to another package since, a device may
# have come to use it, or the driver that replaced it may no longer be in use.
_REMOVE_OLD = r"""
$pnputil = @PNPUTIL@
function Remove-Replaced($oem, $original, $maker, $stamp, $newOem, $newStamp) {
  if (Test-Stopped) { "@ $oem stopped"; return }
  "@ $oem working"
  $all = @()
  try { $all = @(([xml]((& $pnputil /enum-drivers /devices /format xml) -join "`n")).PnpUtil.Driver) } catch { }
  $same = @($all | Where-Object { $_.OriginalName -eq $original -and $_.ProviderName -eq $maker })
  $old = @($same | Where-Object { $_.DriverName -eq $oem -and $_.DriverVersion -eq $stamp -and -not $_.Devices })
  $new = @($same | Where-Object { $_.DriverName -eq $newOem -and $_.DriverVersion -eq $newStamp -and $_.Devices })
  if ($old.Count -ne 1 -or $new.Count -ne 1) { "@ $oem changed"; return }
  if (Test-Stopped) { "@ $oem stopped"; return }
  $said = @(& $pnputil /delete-driver $oem)
  $code = $LASTEXITCODE
  if ($code -ne 0) { $said }
  "@ $oem $code"
}
"""


def _clean_drivers(places: Places, stop: Optional[threading.Event], tell: Callable[..., None], log: Callable[[str], None]) -> _Tally:
    """Windows' own tool removes the packages, all in one task, so that the user is asked for permission only once."""
    tally = _Tally()
    pairs = _old_packages(places, stop)
    if not pairs or _stopped(stop):
        return tally
    olds = {old.oem: old for old, _ in pairs}
    called = {oem: "d" + old.title()[1:] for oem, old in olds.items()}  # 'driver card đồ họa ...', inside a sentence
    ends: dict[str, str] = {}

    def follow(line: str) -> None:
        said = re.fullmatch(r"@ (oem\d+\.inf) (-?\w+)", line)
        if not said or said[1] not in olds:
            log(f"  {line}")
            return
        ends[said[1]] = said[2]
        gone = sum(olds[oem].bytes for oem, end in ends.items() if end in ("0", "3010"))
        tell(gone, f"Đang gỡ {called[said[1]]}" if said[2] == "working" else "")

    calls = [" ".join(map(ps_quote, (old.oem, old.original, old.maker, old.stamp, new.oem, new.stamp))) for old, new in pairs]
    body = _REMOVE_OLD.replace("@PNPUTIL@", ps_quote(places.pnputil)) + "".join(f"Remove-Replaced {call}\n" for call in calls)
    tell(0, "Đang gỡ driver cũ" if is_admin() else "Windows sẽ hỏi quyền quản trị, bạn bấm Có (Yes) nhé")
    result = places.elevated(body, timeout=60 + 180 * len(pairs), stop=stop, on_line=follow)
    if result.refused:
        return _Tally(failed=True, kept=len(pairs), reason="Bạn chưa cho phép quyền quản trị nên driver cũ vẫn còn nguyên.")
    later = False
    for oem, old in olds.items():
        end = ends.get(oem, "")
        if end in ("0", "3010"):
            left = _on_disk(old.folder)
            tally.freed += max(0, old.bytes - left)
            tally.removed += 1
            later = later or left > 0
            log(f"✔ [Bước 13] Đã gỡ {called[oem]}")
        elif not _stopped(stop) or end not in ("stopped", ""):  # it did not just come to a stop before its turn
            tally.kept += 1
            why = {"changed": "vừa có thay đổi nên không đụng tới", "working": "Windows chưa gỡ xong", "": "chưa đến lượt"}.get(
                end, f"Windows chưa cho gỡ (mã {end})")
            log(f"  Giữ lại {called[oem]}: {why}")
    if later:
        tally.reason = "Khởi động lại máy thì phần còn lại của driver cũ mới được xóa hẳn."
    elif tally.kept and not _stopped(stop):
        tally.failed = not tally.removed
        tally.reason = ("Windows gỡ driver lâu quá nên app không chờ nữa, bạn xem lại sau vài phút nhé." if result.timed_out
                        else f"Còn {tally.kept} bản driver cũ Windows chưa cho gỡ nên được giữ lại." if ends
                        else "Windows chưa chạy được việc gỡ driver, bạn thử lại sau nhé.")
        if not ends:
            log(f"  {result.output[-300:] or result.code}")
    return tally


def clean_junk(
    ids: list[str],
    stop_event: Optional[threading.Event],
    on_progress: Optional[Callable[[dict[str, Any]], None]] = None,
    on_log: Optional[Callable[[str], None]] = None,
    *,
    places: Optional[Places] = None,
) -> dict[str, Any]:
    """Look again and remove what fits the rules at that moment. `ok` is False only if nothing that was asked for could be done."""

    def log(line: str) -> None:
        if on_log:
            with contextlib.suppress(Exception):  # a window that is being closed must not break off a removal
                on_log(line)

    groups: dict[str, dict[str, Any]] = {}
    failed: list[str] = []
    wanted = [name for name in GROUPS if name in (ids or ())]  # the drivers come first: Windows' question while the user is still there
    if not wanted:
        return {"ok": False, "freed": 0, "groups": {}, "stopped": False, "message": "Bạn chưa chọn mục nào để dọn."}
    places = places or _windows_places()
    free = _free_space(places.local)
    for name in wanted:
        title = GROUPS[name][0]
        told = 0.0

        def tell(freed: int, text: str = "", state: str = "working", always: bool = True) -> None:
            nonlocal told
            if on_progress and (always or time.monotonic() - told > 0.25):
                told = time.monotonic()
                with contextlib.suppress(Exception):
                    on_progress({"id": name, "state": state, "freed": freed, "text": text or f"Đang dọn, đã trống thêm {_size(freed)}"})

        if _stopped(stop_event):
            groups[name] = {"freed": 0, "removed": 0, "kept": 0, "reason": ""}
            tell(0, "Đã dừng", "stopped")
            continue
        log(f"▶ [Bước 13] Đang dọn: {title}")
        tell(0, "Đang xem lại trước khi dọn")
        try:
            if name == "old_drivers":
                tally = _clean_drivers(places, stop_event, tell, log)
            elif name == "recycle_bin":
                tally = _empty_bin()
            else:
                limit = _limit(name)
                tally = _go_through(_LOTS[name](places, limit, stop_event), limit, stop_event, lambda freed: tell(freed, always=False))
        except Exception as exc:
            log(f"✖ [Bước 13] {title}: {exc}")
            tally = _Tally(failed=True, reason=f"Chưa dọn được {title.lower()}, bạn thử lại sau nhé.")
        if tally.kept and name not in ("old_drivers", "recycle_bin"):
            tally.reason = f"{_number(tally.kept)} {_IN_USE}"
        groups[name] = {"freed": tally.freed, "removed": tally.removed, "kept": tally.kept, "reason": tally.reason}
        if tally.failed:
            failed.append(name)
        state = "failed" if tally.failed else "stopped" if _stopped(stop_event) else "done"
        done = (f"Đã dọn {_size(tally.freed)}" if tally.freed else "Không còn gì để dọn" if state == "done"
                else "Đã dừng" if state == "stopped" else tally.reason)
        tell(tally.freed, done, state)
        log(f"{'✖' if tally.failed else '✔'} [Bước 13] {title}: {done.rstrip('.')}." + (f" {tally.reason}" if tally.reason and tally.reason != done else ""))

    freed = sum(group["freed"] for group in groups.values())
    stopped = _stopped(stop_event)
    if freed:  # other programs write at the same time, so this difference is for the log only
        log(f"✔ [Bước 13] Tổng cộng đã dọn {_size(freed)}. Chỗ trống của ổ đĩa tăng {_size(max(0, _free_space(places.local) - free))}.")
    return {"ok": not failed or len(failed) < len(wanted), "freed": freed, "groups": groups, "stopped": stopped, "message": _message(groups, freed, stopped)}


def _free_space(folder: str) -> int:
    try:
        return shutil.disk_usage(folder).free
    except OSError:
        return 0


def _message(groups: dict[str, dict[str, Any]], freed: int, stopped: bool) -> str:
    """One or two short sentences: what was cleared, and why something stayed."""
    parts = ["Đã dừng."] if stopped else []
    kept = sum(group["kept"] for group in groups.values() if group["reason"].endswith(_IN_USE))
    others = [group["reason"] for group in groups.values() if group["reason"] and not group["reason"].endswith(_IN_USE)]
    if freed:
        parts.append(f"Đã dọn {_size(freed)}.")
    elif not (stopped or kept or others):
        parts.append("Không còn gì để dọn.")
    if kept:
        parts.append(f"{_number(kept)} {_IN_USE}")
    return " ".join(parts + others)


_DISKS = r"""
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$from = @{ Namespace = 'root/Microsoft/Windows/Storage'; ErrorAction = 'Stop' }
$disks = @{}
Get-CimInstance @from -ClassName MSFT_PhysicalDisk | ForEach-Object { $disks[[string]$_.DeviceId] = @([int]$_.MediaType, [int]$_.HealthStatus) }
$out = @{}
Get-CimInstance @from -ClassName MSFT_Partition | Where-Object { [int]$_.DriveLetter } |
  ForEach-Object { $out[[string]$_.DriveLetter] = $disks[[string]$_.DiskNumber] }
$out | ConvertTo-Json -Compress
"""


def _disk_states(windows: str) -> dict[str, tuple[str, str]]:
    """Letter: kind and health of the disk behind it, as far as Windows tells within ten seconds."""
    out = _run([os.path.join(windows, r"System32\WindowsPowerShell\v1.0\powershell.exe"), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                "-Command", _DISKS], 10)
    try:
        found = json.loads(out.decode("utf-8-sig", "replace"))
        return {letter.upper(): ({3: "HDD", 4: "SSD"}.get(facts[0], ""), {0: "good", 1: "warning", 2: "bad"}.get(facts[1], ""))
                for letter, facts in found.items() if facts}
    except (ValueError, AttributeError, TypeError, IndexError):
        return {}


def list_drives() -> list[dict[str, Any]]:
    """The fixed drives by letter. The sizes always come; kind and health only if Windows answers in time."""
    windows = known_folder("F38BF404-1D43-42F2-9305-67DE0B28FC23")
    drives = []
    letters = kernel32.GetLogicalDrives()
    for number in range(26):
        letter = f"{chr(65 + number)}:"
        if not letters >> number & 1 or kernel32.GetDriveTypeW(letter + "\\") != 3:
            continue
        target = ctypes.create_unicode_buffer(1024)
        if kernel32.QueryDosDeviceW(letter, target, 1024) and target.value.startswith("\\??\\"):
            continue  # another name for a folder (subst), not a drive
        try:
            usage = shutil.disk_usage(letter + "\\")
        except OSError:  # locked by BitLocker, or just gone
            continue
        label = ctypes.create_unicode_buffer(300)
        kernel32.GetVolumeInformationW(letter + "\\", label, 300, None, None, None, None, 0)
        drives.append({"letter": letter, "label": label.value, "kind": "", "total": usage.total, "free": usage.free, "health": "",
                       "system": windows[:2].upper() == letter})
    states = _disk_states(windows) if windows else {}
    for drive in drives:
        drive["kind"], drive["health"] = states.get(drive["letter"][0], ("", ""))
    return drives
