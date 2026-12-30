"""Step 13 engine: where the room on a drive went, folder by folder; which files lie there twice; what may go into the Recycle Bin."""

from __future__ import annotations

import ctypes
import hashlib
import heapq
import os
import re
import shutil
import stat
import struct
import sys
import threading
from collections import defaultdict
from ctypes import wintypes
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from tools.pc_cleanup import kernel32, known_folder

Progress = Callable[[Optional[float], str], None]

SMALLEST = 100 * 1024  # smaller files are counted, but not kept one by one
ROWS = 300
_AWAY = 0x1000 | 0x40000 | 0x400000  # offline, or in the cloud only: reading it would download it
_THREADS = 6  # more do not make it faster

# ---------------------------------------------------------------- what is what

_WINDOWS = "Của Windows, xóa là hỏng máy"
_PROGRAMS = "Của phần mềm đã cài, muốn bỏ thì gỡ trong Cài đặt của Windows"
_SYSTEM = {  # what lies right on a drive and must stay, with everything in it
    **dict.fromkeys(("windows", "recovery", "boot", "efi", "perflogs", "$winreagent", "$sysreset", "documents and settings", "msocache",
                     "bootmgr", "bootnxt", "dumpstack.log", "dumpstack.log.tmp"), _WINDOWS),
    **dict.fromkeys(("program files", "program files (x86)", "programdata"), _PROGRAMS),
    "windows.old": "Bản Windows cũ, dọn bằng Dọn dẹp ổ đĩa của Windows",
    "system volume information": "Điểm khôi phục của Windows",
    "$recycle.bin": "Thùng rác, dọn ở mục File rác",
    "pagefile.sys": "Bộ nhớ ảo của Windows",
    "swapfile.sys": "Bộ nhớ ảo của Windows",
    "hiberfil.sys": "Windows dùng để ngủ đông và khởi động nhanh",
}
# Well-known places: what they are, and whether they hold only copies that come back by themselves
_KNOWN = [(re.compile(pattern, re.IGNORECASE), text, junk) for pattern, text, junk in (
    (r"\\AppData\\Local\\(NVIDIA\\(DX|GL)Cache|D3DSCache|AMD\\\w+Cache|Intel\\ShaderCache)$", "Bộ nhớ đệm đồ họa, game tự tạo lại", True),
    (r"\\AppData\\Local\\Roblox\\rbx-storage$", "Bộ nhớ đệm của Roblox, tự tải lại", True),
    (r"\\AppData\\Local\\(pip\\cache|npm-cache|Yarn\\Cache|uv\\cache)$|\\\.cache\\(uv|pip)$|\\\.nuget\\packages$|\\\.gradle\\caches$",
     "Gói cài đặt đã tải, tự tải lại khi cần", True),
    (r"\\AppData\\.+\\(Cache|Code Cache|GPUCache|GrShaderCache|ShaderCache|Dawn\w*Cache|CachedData|INetCache)$", "Bộ nhớ đệm, phần mềm tự tạo lại", True),
    (r"\\AppData\\Local\\CrashDumps$", "Bản ghi lỗi của phần mềm", True),
    (r"\\AppData\\Local\\Temp$", "File tạm, phần mềm đang mở có thể còn dùng", False),
    (r"\\AppData\\.+\\User Data$", "Dữ liệu trình duyệt, xóa là mất mật khẩu và lịch sử", False),
    (r"\\AppData\\(Local|LocalLow|Roaming)\\[^\\]+$", "Dữ liệu của phần mềm, xóa là mất cài đặt", False),
    (r"\\\.cache\\huggingface$", "Mô hình AI đã tải, Bước 5, 8 và 9 cần dùng", False),
    (r"\\node_modules$", "Thư viện của dự án code, cài lại được", False),
    (r"\\(steamapps|SteamLibrary|Epic Games|Riot Games|Garena|XboxGames)$", "Game đã cài, muốn bỏ thì gỡ trong phần mềm của game", False),
)]
_HOME = ("5E6C858F-0E22-4760-9AFE-EA3317B67173", "B4BFCC3A-DB2C-424C-B029-7FE99A87C641", "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
         "374DE290-123F-4565-9164-39C4925E467B", "33E28130-4E1E-4676-835A-98395C3BC3BB", "18989B1D-99B5-455B-841C-AB7C74E4DDFC",
         "4BD8D571-6D19-48D3-BE97-422220080E43", "F1B32785-6FBA-4FCF-9D55-7B8E7F157091", "A520A1A4-1780-4FF6-BD18-167343C5AF16",
         "3EB685DB-65F9-4CF6-A03A-E3EF65729F3D")  # profile, desktop, documents, downloads, pictures, videos, music, AppData\Local, LocalLow, Roaming


_APP = os.path.normcase(os.path.realpath(sys.executable))
_APP_TOOLS = os.path.join(os.path.dirname(_APP), "bin", "")


def _keep() -> list[str]:
    """Folders that must not go themselves, only what lies in them: those of the user and the one of this app."""
    app = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve()
    folders = [*map(known_folder, _HOME), str(app.parent if getattr(sys, "frozen", False) else app.parents[1])]
    local = known_folder(_HOME[7])
    return [os.path.normcase(folder) for folder in (*folders, local and local + r"\Temp", local and local + r"\Microsoft") if folder]


def is_system_folder(folder: Path) -> bool:
    """A folder that belongs to Windows or to installed programs."""
    parts = folder.resolve().parts[1:]
    return bool(parts) and parts[0].lower() in _SYSTEM


def why_not(path: str, keep: list[str]) -> str:
    """Why something must not go into the bin, or ""."""
    parts = path.split("\\")
    if len(parts) < 2 or not parts[1]:
        return "Cả ổ đĩa"
    if reason := _SYSTEM.get(parts[1].lower()):
        return reason
    lower = os.path.normcase(path)
    if any(folder == lower or folder.startswith(lower + "\\") for folder in keep):
        return "Thư mục gốc, mở ra rồi chọn thứ bên trong"
    if lower == _APP or f"{lower}\\".startswith(_APP_TOOLS):
        return "App này đang cần dùng"
    return ""


def what_is(path: str) -> tuple[str, bool]:
    """What a well-known place is, and whether it holds only copies that come back by themselves."""
    return next(((text, junk) for pattern, text, junk in _KNOWN if pattern.search(path)), ("", False))


# ---------------------------------------------------------------- reading a drive

kernel32.GetCompressedFileSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
kernel32.GetCompressedFileSizeW.restype = wintypes.DWORD
# FILE_ID_BOTH_DIR_INFO: where the next one begins, last written, size, size on disk, attributes, length of the name, kind of link, number of the file
_ENTRY = struct.Struct("<I20xq8xqqIII28xQ")


def _read(path: str, room: Any) -> Iterator[tuple[str, int, int, int, int, int]]:
    """Everything in one folder: name, time, size, size on disk, attributes, number (the same for two names of one file).

    Windows hands it out in big pieces with everything in it, which is faster than asking for one file after the other.
    """
    handle = kernel32.CreateFileW("\\\\?\\" + path, 1, 7, None, 3, 0x02000000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        while kernel32.GetFileInformationByHandleEx(handle, 10, room, len(room)):
            at = ahead = 0
            while at == 0 or ahead:
                ahead, written, size, on_disk, marks, length, link, number = _ENTRY.unpack_from(room, at)
                name = room[at + 104: at + 104 + length].decode("utf-16-le", "surrogatepass")
                # what only points to another place is left out
                if name not in (".", "..") and not (marks & stat.FILE_ATTRIBUTE_REPARSE_POINT and link & 0x20000000):
                    yield name, written, size, on_disk, marks, number
                at += ahead or 1
        known = ctypes.get_last_error() == 18  # no more files
    finally:
        kernel32.CloseHandle(handle)
    if not known:  # a kind of drive that does not know this question
        for entry in os.scandir(path):
            info = entry.stat(follow_symlinks=False)
            if not info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                yield entry.name, info.st_mtime_ns // 100 + 116444736000000000, info.st_size, info.st_size, info.st_file_attributes, 0


def _packed_size(path: str) -> int:
    """The room of a file that Windows has packed: the listing says 0 for it."""
    high = wintypes.DWORD()
    low = kernel32.GetCompressedFileSizeW("\\\\?\\" + path, ctypes.byref(high))
    return 0 if low == 0xFFFFFFFF else (high.value << 32) + low


def _day(written: int) -> float:
    return max(0.0, written / 10_000_000 - 11644473600)


class _Folder:
    __slots__ = ("name", "up", "size", "files", "time", "below", "mine")

    def __init__(self, name: str, up: Optional[_Folder]) -> None:
        self.name, self.up = name, up
        self.size = self.files = self.time = 0
        self.below: list[_Folder] = []
        # Twins are looked for only here: elsewhere a program needs every one of its files
        self.mine = up is None or up.mine and name.lower() not in _NOT_MINE and not (up.up is None and name.lower() in _SYSTEM)

    @property
    def path(self) -> str:
        return self.name if self.up is None else f"{self.up.path.rstrip(chr(92))}\\{self.name}"

    def change(self, size: int, files: int) -> None:
        folder: Optional[_Folder] = self
        while folder is not None:
            folder.size, folder.files, folder = folder.size + size, folder.files + files, folder.up


_NOT_MINE = {"appdata", "node_modules", ".git", ".venv", "venv", "site-packages", "steamapps"}
_COPY = re.compile(r"\(\d+\)$|- copy\b|\bcopy\b|bản sao", re.IGNORECASE)


class DiskRoom:
    """What lies in a folder or on a drive, as it was when it was looked at."""

    def __init__(self, folder: str) -> None:
        self.root = _Folder(os.path.normpath(folder), None)
        self.closed = 0  # folders that Windows does not let us look into
        self.twins: list[list[str]] = []
        self._files: list[tuple[int, int, str, _Folder, int]] = []  # the bigger ones: size, time, name, folder, attributes
        self._keep = _keep()

    # ----- looking -----

    def scan(self, on_progress: Progress, stop: threading.Event) -> None:
        drive = len(self.root.name) <= 3
        used = shutil.disk_usage(self.root.name).used or 1
        turn, waiting, order, seen = threading.Condition(), [self.root], [], set()
        working = files = size = 0

        def look() -> None:
            nonlocal working, files, size
            room = ctypes.create_string_buffer(1 << 16)
            while True:
                with turn:
                    while not waiting and working:
                        turn.wait()
                    if not waiting or stop.is_set():
                        turn.notify_all()
                        return
                    folder = waiting.pop()
                    working += 1
                try:
                    self._look_into(folder, room, seen)
                except OSError:
                    self.closed += 1
                with turn:
                    working -= 1
                    order.append(folder)
                    waiting.extend(folder.below)
                    files, size = files + folder.files, size + folder.size
                    if len(order) % 4000 == 0:
                        seen_files = f"{files:,}".replace(",", ".")
                        on_progress(min(99.0, size / used * 100) if drive else None, f"Đã xem {seen_files} file, {size / 2**30:.0f} GB")
                    turn.notify_all()

        threads = [threading.Thread(target=look, daemon=True) for _ in range(_THREADS)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        if stop.is_set():
            raise InterruptedError
        for folder in reversed(order):  # a folder always comes after the one it lies in
            if folder.up is not None:
                folder.up.size += folder.size
                folder.up.files += folder.files
                folder.up.time = max(folder.up.time, folder.time)

    def _look_into(self, folder: _Folder, room: Any, seen: set[int]) -> None:
        path = folder.path.rstrip("\\")
        for name, written, size, on_disk, marks, number in _read(folder.path, room):
            if marks & stat.FILE_ATTRIBUTE_DIRECTORY:
                if not marks & 0x40000:  # its content is in the cloud only
                    folder.below.append(_Folder(name, folder))
                continue
            folder.files += 1
            folder.time = max(folder.time, written)
            if number:
                if number in seen:  # a second name of a file that is counted already takes no room
                    continue
                seen.add(number)
            if not on_disk and size > 1024 and not marks & (_AWAY | 0x200):
                on_disk = _packed_size(f"{path}\\{name}")
            folder.size += on_disk
            if size >= SMALLEST:
                self._files.append((size, written, name, folder, marks))

    # ----- what the page shows -----

    def _row(self, path: str, size: int, written: int, files: int = -1) -> dict[str, Any]:
        """files -1: it is a file itself."""
        note, junk = what_is(path)
        lock = why_not(path, self._keep)
        return {"path": path, "name": path.rpartition("\\")[2], "folder": files >= 0, "files": max(files, 0), "size": size, "time": _day(written),
                "note": lock if lock and len(path.split("\\")) <= 2 else note, "junk": junk and not lock, "lock": lock}

    def _find(self, path: str) -> Optional[_Folder]:
        folder = self.root
        base = folder.name.rstrip("\\")
        if os.path.normcase(path.rstrip("\\")) == os.path.normcase(base):
            return folder
        for name in path[len(base) + 1:].split("\\"):
            folder = next((below for below in folder.below if below.name == name), None)
            if folder is None:
                return None
        return folder

    def rows(self, path: str) -> dict[str, Any]:
        """What lies in one folder, the heaviest first: {path, size, files, rows, more: [how many, how big] that are not shown}."""
        folder = self._find(path)
        if folder is None:
            return {"path": path, "size": 0, "files": 0, "rows": [], "more": [0, 0]}
        here = folder.path.rstrip("\\")
        rows = [(below.size, below.time, below.name, below.files) for below in folder.below]
        try:
            room = ctypes.create_string_buffer(1 << 16)
            rows += [(on_disk or min(size, 1024) or 0, written, name, -1) for name, written, size, on_disk, marks, _ in _read(folder.path, room)
                     if not marks & stat.FILE_ATTRIBUTE_DIRECTORY]
        except OSError:
            pass
        rows.sort(key=lambda row: -row[0])
        shown = [self._row(f"{here}\\{name}", size, written, files) for size, written, name, files in rows[:ROWS]]
        rest = rows[ROWS:]
        return {"path": folder.path, "size": folder.size, "files": folder.files, "rows": shown, "more": [len(rest), sum(row[0] for row in rest)]}

    def unseen(self) -> int:
        """What the drive holds beyond all that could be looked at: restore points, folders of other users, the lists of the drive itself."""
        return max(0, shutil.disk_usage(self.root.name).used - self.root.size) if len(self.root.name) <= 3 else 0

    def biggest(self) -> list[dict[str, Any]]:
        return [self._row(f"{folder.path.rstrip(chr(92))}\\{name}", size, written) for size, written, name, folder, _ in heapq.nlargest(200, self._files, key=lambda f: f[0])]

    # ----- the same file twice -----

    def find_twins(self, on_progress: Progress, stop: threading.Event) -> list[list[dict[str, Any]]]:
        """Files with the same content, by the room that the spare ones take. The first of a group is the one to keep:
        not named "(1)" or "copy", then the oldest."""
        by_size: dict[int, list[tuple[int, str]]] = defaultdict(list)
        for size, written, name, folder, marks in self._files:
            if folder.mine and not marks & _AWAY:
                by_size[size].append((written, f"{folder.path.rstrip(chr(92))}\\{name}"))
        alike: dict[tuple[int, str], list[tuple[int, str]]] = defaultdict(list)
        groups = [(size, files) for size, files in by_size.items() if len(files) > 1]
        for done, (size, files) in enumerate(groups):
            if done % 50 == 0:
                on_progress(10 * done / len(groups), "Đang tìm file giống nhau")
            for file in files:
                if stop.is_set():
                    raise InterruptedError
                alike[size, _fingerprint(file[1], size, False, stop, lambda _: None)].append(file)
        candidates = [(size, files) for (size, mark), files in alike.items() if mark and len(files) > 1]
        to_read, read = sum(size * len(files) for size, files in candidates) or 1, 0

        def reading(length: int) -> None:
            nonlocal read
            read += length
            on_progress(10 + 89 * min(1.0, read / to_read), "Đang so từng file")

        twins = []
        for size, files in candidates:
            same: dict[str, list[tuple[int, str]]] = defaultdict(list)
            for file in files:
                same[_fingerprint(file[1], size, True, stop, reading)].append(file)
            if stop.is_set():
                raise InterruptedError
            for mark, group in same.items():
                if mark and len(group) > 1:
                    group.sort(key=lambda f: (bool(_COPY.search(Path(f[1]).stem)), f[0], len(f[1])))
                    twins.append([self._row(path, size, written) for written, path in group])
        twins.sort(key=lambda group: -group[0]["size"] * (len(group) - 1))
        self.twins = [[row["path"] for row in group] for group in twins]
        return twins

    # ----- clearing -----

    def refusal(self, paths: list[str]) -> str:
        """Why these must not go into the bin, or ""."""
        base = os.path.normcase(self.root.path.rstrip("\\")) + "\\"
        chosen = [os.path.normcase(path) for path in paths]
        for path in paths:
            if not os.path.normcase(path).startswith(base):
                return "Mục này không nằm trong chỗ vừa xem. Bạn xem lại ổ đĩa rồi chọn."
            if reason := why_not(path, self._keep):
                return f"Không xóa được {path}: {reason}."
        goes = lambda file: any(file == path or file.startswith(path + "\\") for path in chosen)
        if any(len(group) > 1 and any(map(goes, group)) and not any(os.path.isfile(file) and not goes(file) for file in group)
               for group in ([os.path.normcase(file) for file in group] for group in self.twins)):
            return "Nhóm file trùng nào cũng phải giữ lại ít nhất một file."
        return ""

    def throw_away(self, path: str) -> str:
        """Into the Recycle Bin with it. Returns "" or why it did not work."""
        folder = self._find(path)
        size = folder.size if folder else os.path.getsize(path) if os.path.isfile(path) else 0
        problem = to_recycle_bin(path)
        if problem:
            return problem
        lower = os.path.normcase(path)
        up = folder.up if folder else self._find(path.rpartition("\\")[0] + ("\\" if path.count("\\") == 1 else ""))
        if up is not None:
            up.change(-min(size, up.size), -(folder.files if folder else 1))
            up.below = [below for below in up.below if below is not folder]
        gone = lambda file: file == lower or file.startswith(lower + "\\")
        self._files = [f for f in self._files if not gone(os.path.normcase(f"{f[3].path.rstrip(chr(92))}\\{f[2]}"))]
        self.twins = [[file for file in group if not gone(os.path.normcase(file))] for group in self.twins]
        return ""


def _fingerprint(path: str, size: int, whole: bool, stop: threading.Event, on_read: Callable[[int], None]) -> str:
    """Of the first and last 64 KB, or of the whole file. "" = could not be read."""
    digest = hashlib.blake2b(digest_size=20)
    try:
        with open("\\\\?\\" + path, "rb", buffering=0) as file:
            if not whole:
                digest.update(file.read(65536))
                file.seek(max(0, size - 65536))
                digest.update(file.read(65536))
                return digest.hexdigest()
            while chunk := file.read(1 << 20):
                if stop.is_set():
                    return ""
                digest.update(chunk)
                on_read(len(chunk))
    except OSError:
        return ""
    return digest.hexdigest()


class _FileOperation(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR), ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_uint16),
        ("fAnyOperationsAborted", wintypes.BOOL), ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


def to_recycle_bin(path: str) -> str:
    """Move a file or folder to the Recycle Bin. Returns "" or why it did not work; nothing is ever deleted for good."""
    if kernel32.GetDriveTypeW(os.path.splitdrive(path)[0] + "\\") != 3:  # DRIVE_FIXED
        return "ổ này không có Thùng rác nên app không xóa"
    # FO_DELETE; no questions except when it does not fit into the bin
    flags = 0x0040 | 0x0010 | 0x0004 | 0x0400 | 0x4000  # ALLOWUNDO, NOCONFIRMATION, SILENT, NOERRORUI, WANTNUKEWARNING
    job = _FileOperation(None, 3, os.path.normpath(path) + "\0", None, flags, False, None, None)
    result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(job))
    if os.path.exists(path):
        return "đang mở ở chương trình khác hoặc Windows không cho xóa"
    return "" if result == 0 and not job.fAnyOperationsAborted else "Windows không nói rõ đã xóa hay chưa"
