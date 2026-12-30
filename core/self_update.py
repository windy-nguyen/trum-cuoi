from __future__ import annotations

import contextlib
import ctypes
import os
import re
import subprocess
import stat
import sys
import threading
import time
import uuid
import winreg
from ctypes import wintypes
from pathlib import Path
from typing import Any, Callable

from core import PUBLISHED, VERSION
from tools.app_updates import clear, download, in_use, newest_release
from tools.video_cleaner_engine import _kill_proc_tree

NAME = "TrumCuoi.exe"
EVERY = 6 * 3600
AGAIN = 20 * 60
COME_UP = 120
_WHOLE = b"MEI\x0c\x0b\x0a\x0b\x0e"
_INSTALLED = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\TrumCuoi"

_version, _kernel32 = ctypes.WinDLL("version"), ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.ReplaceFileW.argtypes = [wintypes.LPCWSTR] * 3 + [wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]
_kernel32.CreateEventW.restype = _kernel32.OpenEventW.restype = ctypes.c_void_p
_version.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p]


def _numbers(version: str) -> tuple[int, ...]:
    numbers = [int(number) for number in re.findall(r"\d+", version)]
    while numbers and not numbers[-1]:
        numbers.pop()
    return tuple(numbers)


def version_of(program: Path) -> str:
    name = str(program)
    size = _version.GetFileVersionInfoSizeW(name, None)
    box, at, length = ctypes.create_string_buffer(size or 1), ctypes.c_void_p(), wintypes.UINT()
    if not (size and _version.GetFileVersionInfoW(name, 0, size, box) and _version.VerQueryValueW(box, "\\", ctypes.byref(at), ctypes.byref(length))):
        return ""
    with contextlib.suppress(OSError), open(program, "rb") as file:
        file.seek(-min(65536, program.stat().st_size), os.SEEK_END)
        if _WHOLE in file.read() and not in_use(program):
            high, low = (wintypes.DWORD * 4).from_address(at.value)[2:]
            return ".".join(map(str, (high >> 16, high & 0xFFFF, low >> 16)[: 3 if low >> 16 else 2]))
    return ""


def _patiently(work: Callable[[], None], seconds: float) -> None:
    end = time.monotonic() + seconds
    while True:
        try:
            return work()
        except OSError:
            if time.monotonic() > end:
                raise
            time.sleep(0.25)


def give_sign(old: int) -> None:
    _kernel32.CreateEventW(None, True, True, f"TrumCuoi.{old}")


def _has_sign() -> bool:
    return bool(_kernel32.OpenEventW(0x100000, False, f"TrumCuoi.{os.getpid()}"))


def put_back(app: Path) -> None:
    folder = app.with_name("ban_moi")
    old = next(folder.glob("cu-*.exe"), None)
    if old:
        os.replace(app, folder / f"hong-{uuid.uuid4().hex[:8]}.exe")
        os.replace(old, app)
        subprocess.Popen([str(app), f"--failed={VERSION}"], cwd=app.parent, env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})
        os._exit(1)


class SelfUpdate:
    def __init__(self, app: Path, emit: Callable[[dict[str, Any]], None], log: Callable[[str], None], at_work: Callable[[], bool]) -> None:
        self._app, self._folder = app, app.with_name("ban_moi")
        self._emit, self._log, self._at_work = emit, log, at_work
        self._one = threading.Lock()
        self._leaving = False
        self._bad = ""
        self._had = ""
        self.ready = ""
        self.updated = False
        self.failed = ""

    def start(self) -> None:
        threading.Thread(target=self._watch, daemon=True).start()

    def refuse(self, version: str) -> str:
        self._bad, self.ready = version, ""
        self.failed = f"Bản {version} không chạy được trên máy này. App vẫn dùng bản {VERSION}."
        return self.failed

    def _watch(self) -> None:
        self._tell_windows()
        due = 0.0
        while True:
            time.sleep(5)
            if not self._leaving:
                self._tidy()
                self._see()
                if time.monotonic() >= due:
                    good = self.look()["ok"]
                    due = time.monotonic() + (EVERY if good else AGAIN)
            time.sleep(10)

    def _see(self) -> None:
        there = version_of(self._folder / NAME)
        ready = there if _numbers(there) > _numbers(VERSION) and _numbers(there) != _numbers(self._bad) else ""
        if ready != self.ready:
            self.ready = ready
            self._emit({"type": "update", "ready": ready})

    def look(self) -> dict[str, Any]:
        if not getattr(sys, "frozen", False):
            return {"ok": True, "text": "App đang chạy từ mã nguồn."}
        with self._one:
            self._see()
            found = newest_release(PUBLISHED, NAME, r"v?\d+\.\d+(?:\.\d+)?") if PUBLISHED else {}
            if PUBLISHED and not found and not self.ready:
                return {"ok": False, "text": "Chưa hỏi được bản mới. Kiểm tra mạng rồi thử lại nhé."}
            version = found.get("version", "").lstrip("v")
            if self._bad and _numbers(version) == _numbers(self._bad):
                return {"ok": True, "text": self.failed or "Bản mới nhất không dùng được trên máy này."}
            if self._had and _numbers(version) == _numbers(self._had) and not self.ready:
                return {"ok": False, "text": f"Bản {version} tải về rồi nhưng chưa dùng được, có thể phần mềm diệt virus đang chặn. Cho phép nó rồi mở lại app nhé."}
            if _numbers(version) > _numbers(self.ready or VERSION):
                self._log(f"▶ Đang tải bản {version} của app ({found['size'] / 1e6:.0f} MB)…")
                trouble = self._fetch(found, version)
                self._emit({"type": "update", "ready": self.ready})
                if trouble:
                    self._log(f"✖ {trouble}")
                    return {"ok": False, "text": trouble}
            if self.ready:
                return {"ok": True, "text": f"Có bản {self.ready} rồi, bấm Cập nhật là dùng được."}
            return {"ok": True, "text": "Bạn đang dùng bản mới nhất." if PUBLISHED else f"Chưa thấy bản nào mới hơn bản {VERSION}."}

    def _fetch(self, found: dict[str, Any], version: str) -> str:
        part = self._folder / f"{NAME}.part"
        try:
            self._folder.mkdir(exist_ok=True)
            trouble = download(found["url"], part, found["size"], found["sha256"], None,
                               lambda percent: self._emit({"type": "update", "ready": self.ready, "coming": version, "percent": percent}))
            if trouble:
                return trouble
            self._had = version
            _patiently(lambda: os.replace(part, self._folder / NAME), 10)
            for _ in range(40):
                self._see()
                if self.ready and _numbers(self.ready) == _numbers(version):
                    return ""
                time.sleep(0.5)
            return f"Bản {version} tải về rồi nhưng chưa dùng được, có thể phần mềm diệt virus đang chặn. Cho phép nó rồi mở lại app nhé."
        except OSError as exc:
            self._log(f"  {exc}")
            return "Ổ đĩa đã đầy. Xóa bớt file rồi thử lại nhé." if exc.errno == 28 or getattr(exc, "winerror", 0) == 112 else f"Không ghi được vào thư mục {self._folder}."
        finally:
            clear(part)
            with contextlib.suppress(OSError):
                self._folder.rmdir()

    def apply(self) -> dict[str, Any]:
        if self._leaving:
            return {"ok": True}
        if self._at_work():
            return {"ok": False, "error": "App đang làm dở việc. Đợi xong hoặc bấm Dừng, rồi cập nhật nhé."}
        self._see()
        if not self.ready or not getattr(sys, "frozen", False):
            return {"ok": False, "error": "Bản mới không còn ở đó. Bấm Kiểm tra bản mới nhé."}
        version, self._leaving = self.ready, True
        aside, again = self._folder / f"cu-{uuid.uuid4().hex[:8]}.exe", {"ok": False, "error": "Chưa đổi bản được, có thể phần mềm khác đang giữ file. Đợi chút rồi bấm lại nhé."}
        try:
            _patiently(lambda: self._change_places(aside), 5)
        except OSError as exc:
            self._log(f"✖ {exc}")
            if aside.exists():
                self._go_back(aside, NAME)
            self._leaving = False
            return again
        try:
            _kernel32.SetDllDirectoryW(None)
            new = subprocess.Popen([str(self._app), f"--after={os.getpid()}"], cwd=self._app.parent, env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})
        except OSError as exc:
            self._log(f"✖ {exc}")
            self._go_back(aside, NAME)
            return again
        finally:
            _kernel32.SetDllDirectoryW(getattr(sys, "_MEIPASS", None))
        threading.Thread(target=self._guard, args=(new, version, aside), daemon=True).start()
        return {"ok": True}

    def _change_places(self, aside: Path) -> None:
        if not _kernel32.ReplaceFileW(str(self._app), str(self._folder / NAME), str(aside), 0, None, None):
            raise ctypes.WinError(ctypes.get_last_error())
        with contextlib.suppress(OSError):
            os.remove(f"{self._app}:Zone.Identifier")

    def _guard(self, new: subprocess.Popen, version: str, aside: Path) -> None:
        with contextlib.suppress(subprocess.TimeoutExpired):
            new.wait(COME_UP)
        if _has_sign():
            return
        _kill_proc_tree(new)
        told = self.refuse(version)
        self._go_back(aside, f"hong-{uuid.uuid4().hex[:8]}.exe")
        self._emit({"type": "update", "ready": "", "failed": told})

    def _go_back(self, aside: Path, to: str) -> None:
        def back() -> None:
            if self._app.exists():
                os.replace(self._app, self._folder / to)
            os.replace(aside, self._app)

        with contextlib.suppress(OSError):
            _patiently(back, 10)
        self._leaving = False

    def may_close(self) -> bool:
        return not self._leaving or _has_sign()

    def _tidy(self) -> None:
        for old in [*self._folder.glob("cu-*.exe"), *self._folder.glob("hong-*.exe")]:
            with contextlib.suppress(OSError):
                os.chmod(old, stat.S_IWRITE)
                old.unlink()
                self._folder.rmdir()

    def _tell_windows(self) -> None:
        with contextlib.suppress(OSError), winreg.OpenKey(winreg.HKEY_CURRENT_USER, _INSTALLED, access=winreg.KEY_READ | winreg.KEY_WRITE) as key:
            if os.path.normcase(winreg.QueryValueEx(key, "InstallLocation")[0]) == os.path.normcase(self._app.parent):
                winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, VERSION)
