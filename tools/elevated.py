"""Run a PowerShell task with administrator rights: one Windows question, live lines, a clear end.

The app itself runs without these rights. Only the task that needs them asks, and the user can say no.
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

CREATE_NO_WINDOW = 0x08000000
REFUSED = "Bạn chưa cho phép quyền quản trị nên chưa làm được."
NOT_BEGUN = -1  # the code when the task's own files could not be written; the output says so in a sentence for the user
_POWERSHELL = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), r"System32\WindowsPowerShell\v1.0\powershell.exe")

# Everything the task prints goes to a log that the app reads along. Test-Stopped tells the task that the user pressed stop
# or closed the app, which they can do while Windows is still asking. Nothing at all happens then.
# Commands and programs come from Windows' own folders only: any program of this user can put others on the usual search paths.
_FRAME = r"""
$env:PSModulePath = "$PSHOME\Modules"
$env:PATH = [Environment]::SystemDirectory
$ErrorActionPreference = 'Continue'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$OutputEncoding = [Text.Encoding]::UTF8
$box = @BOX@
$log = New-Object IO.StreamWriter((Join-Path $box 'log.txt'), $false, (New-Object Text.UTF8Encoding($false)))
$log.AutoFlush = $true
function Test-Gone {  # the number alone is not enough: Windows gives the number of a program that ended to the next one
  $app = Get-Process -Id @APP@ -ErrorAction SilentlyContinue
  if (-not $app) { return $true }
  try { return [Math]::Abs($app.StartTime.ToFileTimeUtc() - @BORN@) -gt 20000000 } catch { return $false }
}
function Test-Stopped { (Test-Path -LiteralPath (Join-Path $box 'stop')) -or (Test-Gone) }
$code = 1
try {
  if (-not (Test-Stopped)) {
    & {
@BODY@
    } *>&1 | ForEach-Object { try { $log.WriteLine([string]$_) } catch { } }  # a full disk must not break off the work
    $code = if ($null -ne $script:TaskCode) { $script:TaskCode } else { 0 }
  }
} catch {
  $code = 1
  try { $log.WriteLine($_.Exception.Message) } catch { }
} finally {
  try { $log.Close() } catch { }
  try { [IO.File]::WriteAllText((Join-Path $box 'code.txt'), [string]$code) } catch { }
  if ((Test-Path -LiteralPath (Join-Path $box 'left')) -or (Test-Gone)) {
    foreach ($name in 'log.txt', 'code.txt', 'stop', 'left', 'task.ps1') { [IO.File]::Delete((Join-Path $box $name)) }
    [IO.Directory]::Delete($box)
  }
}
exit $code
"""

# The script lies in a folder that any program of this user can write to. So the start command carries its
# fingerprint, and what is run are the very bytes that were compared with it.
_LOADER = (
    "$ProgressPreference='SilentlyContinue';$b=[IO.File]::ReadAllBytes(@FILE@);"
    "$h=[BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($b)).Replace('-','');"
    "if($h -ne '@HASH@'){exit 87};"
    "& ([ScriptBlock]::Create([Text.Encoding]::UTF8.GetString($b)))"
)


@dataclass
class ElevatedResult:
    ok: bool  # it ran to its end with code 0
    code: int
    output: str
    refused: bool = False  # the user said no to Windows' question
    timed_out: bool = False


def ps_quote(value: object) -> str:
    """A PowerShell string literal in which nothing is read as a command."""
    return "'" + re.sub("(['\u2018\u2019\u201a\u201b])", r"\1\1", str(value)) + "'"  # PowerShell ends a string at each of these marks


def _born() -> int:
    """When this program started, the way Windows counts it."""
    kernel32, times = ctypes.WinDLL("kernel32"), [wintypes.FILETIME() for _ in range(4)]
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4]
    kernel32.GetProcessTimes(kernel32.GetCurrentProcess(), *times)
    return times[0].dwHighDateTime << 32 | times[0].dwLowDateTime


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


class _ShellExecuteInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND), ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR), ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD), ("hIcon", wintypes.HANDLE), ("hProcess", wintypes.HANDLE),
    ]


class ShellProcess:
    """A program started the way Explorer does it, which is what brings up Windows' question about rights."""

    def __init__(self, file: str, parameters: str = "", verb: str = "runas", show: bool = False) -> None:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self._kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        self._kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        info = _ShellExecuteInfo(cbSize=ctypes.sizeof(_ShellExecuteInfo), fMask=0x40 | 0x400 | 0x8000, lpVerb=verb, lpFile=file,
                                 lpParameters=parameters or None, nShow=1 if show else 0)
        com = ctypes.windll.ole32.CoInitializeEx(None, 0x2 | 0x4)
        try:
            shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_ShellExecuteInfo)]
            shell32.ShellExecuteExW.restype = wintypes.BOOL
            if not shell32.ShellExecuteExW(ctypes.byref(info)):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            if com in (0, 1):
                ctypes.windll.ole32.CoUninitialize()
        self._handle: Optional[int] = info.hProcess
        self.known = bool(info.hProcess)  # without it Windows does not tell how the program ends

    def wait(self, seconds: float) -> Optional[int]:
        """The exit code, or None while the program is still running."""
        if not self._handle:
            return 0
        if self._kernel32.WaitForSingleObject(self._handle, int(seconds * 1000)) == 0x102:
            return None
        code = wintypes.DWORD()
        self._kernel32.GetExitCodeProcess(self._handle, ctypes.byref(code))
        self.close()
        return ctypes.c_int32(code.value).value

    def close(self) -> None:
        if self._handle:
            self._kernel32.CloseHandle(self._handle)
            self._handle = None


ERROR_CANCELLED = 1223  # the user said no


def _no_room(exc: OSError) -> str:
    return f"Không ghi được vào thư mục tạm {tempfile.gettempdir()} ({exc.strerror or exc}). Có thể ổ đĩa đã đầy."


def run_elevated(
    body: str,
    timeout: float = 600,
    stop: Optional[threading.Event] = None,
    on_line: Optional[Callable[[str], None]] = None,
    verb: str = "runas",
) -> ElevatedResult:
    """Run `body` (PowerShell) with administrator rights and wait for it.

    In the body: what is printed reaches `on_line` at once; `$script:TaskCode = 5` sets the exit code; `Test-Stopped`
    is true once `stop` is set or the app is gone. The task cannot be killed from here (it has more rights than the app), so a long
    task asks Test-Stopped between its steps.
    """
    try:
        box = Path(tempfile.mkdtemp(prefix="tienich_quyen_"))
    except OSError as exc:
        return ElevatedResult(False, NOT_BEGUN, _no_room(exc))
    lines: list[str] = []
    read = 0
    left_alone = False
    process: Optional[ShellProcess] = None

    def follow(last: bool = False) -> None:
        nonlocal read
        try:
            with open(box / "log.txt", "rb") as f:
                f.seek(read)
                new = f.read()
        except OSError:
            return
        if not last:
            new = new[: new.rfind(b"\n") + 1]  # the rest of a half written line comes with the next look
        read += len(new)
        for line in new.decode("utf-8", "replace").splitlines():
            line = line.strip("\ufeff\r ")
            if line:
                lines.append(line)
                if on_line:
                    on_line(line)

    try:
        script = _FRAME.replace("@BOX@", ps_quote(box)).replace("@APP@", str(os.getpid())).replace("@BORN@", str(_born())).replace("@BODY@", body).encode("utf-8")
        try:
            (box / "task.ps1").write_bytes(script)
        except OSError as exc:
            return ElevatedResult(False, NOT_BEGUN, _no_room(exc))
        loader = _LOADER.replace("@FILE@", ps_quote(box / "task.ps1")).replace("@HASH@", hashlib.sha256(script).hexdigest().upper())
        options = ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-EncodedCommand",
                   base64.b64encode(loader.encode("utf-16-le")).decode("ascii")]
        if is_admin():
            child = subprocess.Popen([_POWERSHELL, *options], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)

            def wait(seconds: float) -> Optional[int]:
                try:
                    return child.wait(seconds)
                except subprocess.TimeoutExpired:
                    return None
        else:
            try:
                process = ShellProcess(_POWERSHELL, " ".join(options), verb=verb)
                wait = process.wait
            except OSError as exc:
                if exc.winerror == ERROR_CANCELLED:
                    return ElevatedResult(False, ERROR_CANCELLED, REFUSED, refused=True)
                return ElevatedResult(False, exc.winerror or 1, str(exc))

        end = time.monotonic() + timeout
        code: Optional[int] = None
        while code is None:
            if stop is not None and stop.is_set() and not (box / "stop").exists():
                (box / "stop").write_bytes(b"")
            code = wait(0.25)
            follow()
            if code is None and time.monotonic() > end:
                for name in ("left", "stop"):  # it ends by itself after the step it is at, and clears up behind itself
                    (box / name).write_bytes(b"")
                left_alone = True
                return ElevatedResult(False, 1460, "\n".join(lines), timed_out=True)
        follow(last=True)
        try:
            code = int((box / "code.txt").read_text(encoding="utf-8").strip())
        except (OSError, ValueError):  # it was ended before its last line, or the disk is full: then the program's own code is the answer
            code = code if process is None or process.known else 1
        return ElevatedResult(code == 0, code, "\n".join(lines))
    finally:
        if not left_alone:
            shutil.rmtree(box, ignore_errors=True)
