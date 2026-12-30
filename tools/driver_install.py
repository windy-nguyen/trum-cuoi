"""Step 4: fetch the chosen drivers, look at them closely, install them after one question, and say what came of it.

Packages from Microsoft's driver catalogue (.cab with an .inf in it) go to Windows' own pnputil. NVIDIA's package is a
program of its own, which the user follows by hand. What counts at the end is the version that the device runs, not
what a program printed. Windows keeps the package that was in use before, so the user can go back (way_back).
"""

from __future__ import annotations

import contextlib
import ctypes
import datetime
import errno
import glob
import hashlib
import os
import queue
import re
import shutil
import ssl
import stat
import struct
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from ctypes import wintypes
from pathlib import Path, PureWindowsPath
from typing import Callable, Iterator, NamedTuple, Optional
from urllib.parse import urlsplit

try:
    from tools.elevated import CREATE_NO_WINDOW, ERROR_CANCELLED, REFUSED, ElevatedResult, ShellProcess, is_admin, ps_quote, run_elevated
except ImportError:
    from elevated import CREATE_NO_WINDOW, ERROR_CANCELLED, REFUSED, ElevatedResult, ShellProcess, is_admin, ps_quote, run_elevated

_SYSTEM32 = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
PNPUTIL = os.path.join(_SYSTEM32, "pnputil.exe")
# https only. An entry with a scheme ("http://127.0.0.1:8123") stands for exactly that server; only the tests have one.
ALLOWED_HOSTS = ("*.download.windowsupdate.com", "*.delivery.mp.microsoft.com", "*.nvidia.com")  # as driver_sources.py lets them through

MB = 1024 * 1024
SPARE = 200 * MB  # room that is left over for Windows itself
LINE_TIMEOUT = 20  # seconds without a byte: the line counts as broken
PAUSE = 1.5  # seconds before the next try, longer each time
SETTLE = 10  # seconds that a device gets to show its new version
NVIDIA_PATIENCE = 3600
_RESTART = (3010, 1641)  # pnputil: done, but the PC has to restart
_CHANGED = -1  # not pnputil's: the files are no longer the ones that were looked at
_WORK = "tai-driver-"  # our sub-folders begin with this, so that the next run finds a kept NVIDIA file

NVIDIA = "NVIDIA Corporation"  # the name in its signature

FOREIGN = "Link tải không nằm trên máy chủ của Microsoft hoặc NVIDIA nên app không tải."
DAMAGED = "File tải về không khớp với file gốc của hãng nên app không cài. Bấm lại để tải lần nữa."
NOT_A_PACKAGE = "File tải về không phải gói driver hoặc đã bị hỏng. Bấm lại để tải lần nữa."
UNSIGNED = "Gói này không có chữ ký hợp lệ của Microsoft nên app không cài."
NVIDIA_CLOSED = "Bộ cài của NVIDIA đã đóng mà driver chưa đổi. App giữ sẵn file, bấm lại là mở được ngay, không phải tải lại."
AWAY = "Không thấy thiết bị này trên máy nữa nên chưa biết driver đã vào chưa. Cắm lại hoặc khởi động lại máy, rồi bấm Dò lại nhé."
NVIDIA_OPEN = "Bộ cài của NVIDIA vẫn mở, bạn cứ làm tiếp ở đó nhé."


class Problem(Exception):
    """Something that goes wrong in real life. Its text is the sentence for the user."""


class Stopped(Exception):
    """The user pressed stop."""


class InUse(NamedTuple):
    version: str  # "2540.8.7.0"
    date: str  # "2025-10-03"
    restart: bool = False  # Windows waits for a restart to finish this device


class Part(NamedTuple):
    inf: Path
    inf_print: str  # SHA-256: the task with administrator rights compares it again, right before it installs
    cat: Path
    cat_print: str


class Package(NamedTuple):
    row: dict
    version: str
    targets: list[str]  # the devices it is newer for
    parts: list[Part]  # the driver itself comes last, after the pieces that belong to it


# ---------------------------------------------------------------- what Windows knows


class _PropertyKey(ctypes.Structure):
    _fields_ = [("group", ctypes.c_ubyte * 16), ("number", wintypes.ULONG)]


_DRIVER_KEYS = "a8b865dd-2e3d-4094-ad97-e593a70c75d6"
_DEVICE_KEYS = "540b947e-8b40-45bc-a8a2-6a0b894cbda2"


def drivers_in_use(devices: list[str]) -> dict[str, InUse]:
    """DEVPKEY_Device_DriverVersion, _DriverDate and _IsRebootRequired of these devices; one that is not there is left out.

    The same values as Get-PnpDeviceProperty gives, asked for directly: that needs 5 ms for 60 devices, PowerShell 17 s.
    """
    manager = ctypes.WinDLL("cfgmgr32")

    def value(node: wintypes.DWORD, group: str, number: int) -> bytes:
        key = _PropertyKey(number=number)
        key.group[:] = uuid.UUID(group).bytes_le
        kind, size, data = wintypes.ULONG(), wintypes.ULONG(1024), ctypes.create_string_buffer(1024)
        problem = manager.CM_Get_DevNode_PropertyW(node, ctypes.byref(key), ctypes.byref(kind), data, ctypes.byref(size), 0)
        return b"" if problem else data.raw[: size.value]

    found: dict[str, InUse] = {}
    for device in devices:
        node = wintypes.DWORD()
        if manager.CM_Locate_DevNodeW(ctypes.byref(node), ctypes.c_wchar_p(device), 0):
            continue
        version = value(node, _DRIVER_KEYS, 3).decode("utf-16-le", "replace").rstrip("\0")
        days = int.from_bytes(value(node, _DRIVER_KEYS, 2), "little") // 864_000_000_000  # it counts 100 ns since 1601
        date = (datetime.date(1601, 1, 1) + datetime.timedelta(days=days)).isoformat() if days else ""
        found[device] = InUse(version, date, value(node, _DEVICE_KEYS, 16) == b"\xff")
    return found


class _ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("number", wintypes.DWORD), ("heap", ctypes.c_size_t),
        ("module", wintypes.DWORD), ("threads", wintypes.DWORD), ("parent", wintypes.DWORD), ("priority", wintypes.LONG),
        ("flags", wintypes.DWORD), ("name", wintypes.WCHAR * 260),
    ]


def processes() -> list[tuple[int, int, str]]:
    """(number, number of its parent, program name) of all that runs. Needs no rights, also for programs that have more.

    A program that has ended stays listed while somebody holds on to it; it has no threads any more.
    """
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    for name in ("Process32FirstW", "Process32NextW"):
        getattr(kernel32, name).argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]
    picture = kernel32.CreateToolhelp32Snapshot(0x2, 0)
    entry, found = _ProcessEntry(dwSize=ctypes.sizeof(_ProcessEntry)), []
    more = kernel32.Process32FirstW(picture, ctypes.byref(entry))
    while more:
        if entry.threads:
            found.append((entry.number, entry.parent, entry.name))
        more = kernel32.Process32NextW(picture, ctypes.byref(entry))
    kernel32.CloseHandle(picture)
    return found


def free_space(path: Path) -> int:
    return shutil.disk_usage(path).free


# ---------------------------------------------------------------- signatures


class _Guid(ctypes.Structure):
    _fields_ = [("raw", ctypes.c_ubyte * 16)]


class _TrustFile(ctypes.Structure):
    _fields_ = [("cbStruct", wintypes.DWORD), ("path", wintypes.LPCWSTR), ("handle", wintypes.HANDLE), ("known", ctypes.c_void_p)]


class _TrustData(ctypes.Structure):
    _fields_ = [
        ("cbStruct", wintypes.DWORD), ("policy", ctypes.c_void_p), ("sip", ctypes.c_void_p), ("ui", wintypes.DWORD),
        ("revocation", wintypes.DWORD), ("choice", wintypes.DWORD), ("file", ctypes.POINTER(_TrustFile)), ("action", wintypes.DWORD),
        ("state", wintypes.HANDLE), ("url", ctypes.c_void_p), ("flags", wintypes.DWORD), ("context", wintypes.DWORD), ("settings", ctypes.c_void_p),
    ]


class _ProviderCert(ctypes.Structure):
    _fields_ = [("cbStruct", wintypes.DWORD), ("certificate", ctypes.c_void_p)]


class _InfSigner(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("catalog", wintypes.WCHAR * 260), ("signer", wintypes.WCHAR * 260),
                ("version", wintypes.WCHAR * 260), ("score", wintypes.DWORD)]


def signer_of(path: Path, handle: Optional[int] = None) -> str:
    """Who signed the file, or "" when the signature is missing, wrong or not trusted.

    For an .inf Windows looks into the .cat that the .inf names: that one must be signed and must list this very .inf.
    """
    if path.suffix.lower() == ".inf":
        setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
        setupapi.SetupVerifyInfFileW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(_InfSigner)]
        about = _InfSigner(cbSize=ctypes.sizeof(_InfSigner))
        return about.signer if setupapi.SetupVerifyInfFileW(str(path), None, ctypes.byref(about)) else ""

    trust, crypt = ctypes.WinDLL("wintrust", use_last_error=True), ctypes.WinDLL("crypt32", use_last_error=True)
    trust.WinVerifyTrust.argtypes = [wintypes.HWND, ctypes.POINTER(_Guid), ctypes.POINTER(_TrustData)]
    trust.WinVerifyTrust.restype = ctypes.c_long
    trust.WTHelperProvDataFromStateData.argtypes = [wintypes.HANDLE]
    trust.WTHelperProvDataFromStateData.restype = ctypes.c_void_p
    trust.WTHelperGetProvSignerFromChain.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    trust.WTHelperGetProvSignerFromChain.restype = ctypes.c_void_p
    trust.WTHelperGetProvCertFromChain.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    trust.WTHelperGetProvCertFromChain.restype = ctypes.POINTER(_ProviderCert)
    crypt.CertGetNameStringW.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.LPWSTR, wintypes.DWORD]

    verify = _Guid.from_buffer_copy(uuid.UUID("00AAC56B-CD44-11D0-8CC2-00C04FC295EE").bytes_le)  # WINTRUST_ACTION_GENERIC_VERIFY_V2
    about_file = _TrustFile(ctypes.sizeof(_TrustFile), str(path), handle, None)
    data = _TrustData(cbStruct=ctypes.sizeof(_TrustData), ui=2, choice=1, file=ctypes.pointer(about_file), action=1, flags=0x1000)  # no window, no network
    try:
        if trust.WinVerifyTrust(None, ctypes.byref(verify), ctypes.byref(data)):
            return ""
        first = trust.WTHelperGetProvSignerFromChain(trust.WTHelperProvDataFromStateData(data.state), 0, False, 0)
        owner = trust.WTHelperGetProvCertFromChain(first, 0) if first else None
        name = ctypes.create_unicode_buffer(300)
        if owner:
            crypt.CertGetNameStringW(owner.contents.certificate, 4, 0, None, name, 300)
        return name.value
    finally:
        data.action = 2  # let go of what the first call has kept
        trust.WinVerifyTrust(None, ctypes.byref(verify), ctypes.byref(data))


@contextlib.contextmanager
def _held(path: Path) -> Iterator[int]:
    """Keep the file open so that no other program can change or replace it between the look and the use."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.CreateFileW(str(path), 0x80000000, 0x1, None, 3, 0x80, None)  # reading, others may only read as well
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield handle
    finally:
        kernel32.CloseHandle(handle)


# ---------------------------------------------------------------- loading


def _permitted(url: str, hosts: tuple[str, ...]) -> str:
    """The address to use: https where the catalogue gives http. Any other server than the allowed ones is refused."""
    for address in (url, re.sub(r"(?i)^http:", "https:", url)):
        with contextlib.suppress(ValueError):
            parts = urlsplit(address)
            host = parts.netloc.lower()
            if f"{parts.scheme}://{host}" in hosts:
                return address
            named = any(host == name or (name.startswith("*.") and host.endswith(name[1:])) for name in hosts)
            if parts.scheme == "https" and named and re.fullmatch(r"[a-z0-9.-]+", host):
                return address
    raise Problem(FOREIGN)


class _Redirects(urllib.request.HTTPRedirectHandler):
    def __init__(self, hosts: tuple[str, ...]) -> None:
        self.hosts = hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001 - the signature is urllib's
        return super().redirect_request(req, fp, code, msg, headers, _permitted(newurl, self.hosts))


def _read_web(url: str, headers: dict[str, str], hosts: tuple[str, ...], out: queue.Queue, gone: threading.Event) -> None:
    """Hand over the answer's head, its bytes, and b"" at the end; or the exception.

    Runs in a thread of its own: a silent server can hold a call for long, and stop has to work at once. It never
    touches the file, so whoever stops can delete that right away.
    """
    def put(item: object) -> None:
        while not gone.is_set():
            with contextlib.suppress(queue.Full):
                return out.put(item, timeout=0.5)

    try:
        opener = urllib.request.build_opener(_Redirects(hosts))
        with opener.open(urllib.request.Request(url, headers=headers), timeout=LINE_TIMEOUT) as answer:
            put((answer.status, answer.headers, answer.length or 0))
            while not gone.is_set():
                data = answer.read(65536)
                put(data)
                if not data:
                    break
    except Exception as exc:  # noqa: BLE001 - whatever it is, the caller waits for an answer
        put(exc)


def _line_problem(exc: Optional[Exception], have: int) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        return f"Máy chủ không cho tải file này (mã {exc.code}). Lát nữa bấm Dò lại rồi thử lại nhé."
    if isinstance(getattr(exc, "reason", exc), ssl.SSLCertVerificationError):
        return "Không xác nhận được máy chủ tải. Xem lại ngày giờ của máy rồi bấm lại."
    if have:
        return "Mạng bị ngắt giữa chừng nên chưa tải xong. Kiểm tra mạng rồi bấm lại."
    return "Không kết nối được tới máy chủ tải. Kiểm tra mạng rồi bấm lại."


def _load(url: str, part: Path, hosts: tuple[str, ...], stop: threading.Event, on_bytes: Callable[[int, int], None]) -> tuple[int, str]:
    """Load the file and give its length and SHA-256. A broken line is taken up where it broke, up to three tries."""
    url = _permitted(url, hosts)
    have, total, tag, tries, digest = 0, 0, "", 0, hashlib.sha256()
    with open(part, "wb") as f:
        while True:
            tries, start, problem = tries + 1, have, None
            headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "Accept-Encoding": "identity"}
            if have:
                headers["Range"] = f"bytes={have}-"
                if tag:
                    headers["If-Range"] = tag  # the rest only if it is still the same file
            out: queue.Queue = queue.Queue(32)
            gone = threading.Event()
            threading.Thread(target=_read_web, args=(url, headers, hosts, out, gone), daemon=True).start()
            try:
                while True:
                    try:
                        item = out.get(timeout=0.2)
                    except queue.Empty:
                        item = None
                    if stop.is_set():
                        raise Stopped
                    if item is None:
                        continue
                    if isinstance(item, Exception):
                        problem = item
                        break
                    if isinstance(item, tuple):
                        status, about, length = item
                        if have and not (status == 206 and str(about.get("Content-Range")).startswith(f"bytes {have}-")):
                            have, digest = 0, hashlib.sha256()  # this server sends the file from its beginning
                            f.seek(0)
                            f.truncate()
                        total = have + length if length else 0
                        tag = about.get("ETag") or ""
                        tag = about.get("Last-Modified") or "" if not tag or tag.startswith("W/") else tag
                        continue
                    if not item:
                        break
                    f.write(item)
                    digest.update(item)
                    have += len(item)
                    on_bytes(have, total)
            finally:
                gone.set()
            if problem is None and have >= total:
                return have, digest.hexdigest()
            if isinstance(problem, Problem):
                raise problem
            if isinstance(problem, urllib.error.HTTPError):
                if problem.code == 416:  # the file there has become shorter
                    have, digest = 0, hashlib.sha256()
                    f.seek(0)
                    f.truncate()
                elif problem.code < 500 and problem.code not in (408, 429):
                    raise Problem(_line_problem(problem, have))
            if have - start > 32 * MB:
                tries = 0  # a poor line that still brings a good piece each time gets there in the end
            if tries >= 3:
                raise Problem(_line_problem(problem, have))
            if stop.wait(PAUSE * tries):
                raise Stopped


def _put_in_place(part: Path, dest: Path, stop: threading.Event) -> None:
    """A virus scanner may hold a new file for a moment."""
    end = time.monotonic() + 10
    while True:
        try:
            return os.replace(part, dest)
        except PermissionError:
            if time.monotonic() > end:
                raise
            if stop.wait(0.25):
                raise Stopped from None


# ---------------------------------------------------------------- the package


def _files_in_cab(cab: Path) -> dict[str, int]:
    """Names and sizes from the header, known before anything is unpacked. A name that leads out of the folder is refused."""
    found: dict[str, int] = {}
    try:
        with open(cab, "rb") as f:
            head = f.read(36)
            if head[:4] != b"MSCF":
                raise Problem(NOT_A_PACKAGE)
            start, count = struct.unpack_from("<I", head, 16)[0], struct.unpack_from("<H", head, 28)[0]
            f.seek(start)
            data, at = f.read(count * 273), 0
        for _ in range(count):
            size, marks = struct.unpack_from("<I10xH", data, at)
            end = data.index(b"\0", at + 16)
            found[data[at + 16:end].decode("utf-8" if marks & 0x80 else "mbcs", "replace")] = size
            at = end + 1
    except (struct.error, ValueError):
        raise Problem(NOT_A_PACKAGE) from None
    for name in found:
        if ":" in name or name.startswith(("\\", "/")) or ".." in PureWindowsPath(name).parts:
            raise Problem("Gói tải về có file muốn nằm ngoài thư mục của nó nên app không mở.")
    return found


def _unpack(cab: Path, into: Path, stop: threading.Event) -> None:
    files = _files_in_cab(cab)
    _need_room(into.parent, sum(files.values()))
    into.mkdir()
    # Started inside the folder, with short names: expand.exe reads "Tải về" in a path as "T?i v?" and finds nothing.
    child = subprocess.Popen([os.path.join(_SYSTEM32, "expand.exe"), "-F:*", cab.name, into.name], cwd=into.parent, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
    while child.poll() is None:
        if stop.wait(0.05):
            child.kill()
            child.wait()
            raise Stopped
    # expand.exe also ends with 0 when it has left something out, so the files themselves are looked at.
    if child.returncode or any(not (into / name).is_file() or (into / name).stat().st_size != size for name, size in files.items()):
        raise Problem(NOT_A_PACKAGE)


def _items(value: str) -> list[str]:
    return [item.strip().strip('"').strip() for item in re.findall(r'(?:[^",]+|"[^"]*"?)+', value)]


def read_inf(path: Path) -> dict:
    """What matters in a driver's .inf: {"class", "date": "2026-08-01", "version", "catalog", "ids": hardware ids in capitals}."""
    raw = path.read_bytes()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = raw.decode("utf-16", "replace")
    elif raw[:3] == b"\xef\xbb\xbf":
        text = raw.decode("utf-8-sig", "replace")
    else:
        text = raw.decode("utf-16-le" if raw[1:2] == b"\0" else "mbcs", "replace")

    sections: dict[str, list[tuple[str, str]]] = {}
    current: list[tuple[str, str]] = []
    before = ""
    for line in text.splitlines():
        line = before + re.match(r'(?:[^";]+|"[^"]*(?:"|$))*', line).group(0).strip()  # without the remark behind ;
        before = ""
        if line.startswith("[") and "]" in line:
            current = sections.setdefault(line[1:line.index("]")].strip().lower(), [])
        elif line.endswith("\\"):
            before = line[:-1]  # the line goes on in the next one
        elif line:
            key, _, value = line.partition("=")
            current.append((key.strip().strip('"'), value.strip()))

    strings = {key.lower(): value.strip('"') for key, value in sections.get("strings", [])}

    def plain(value: str) -> str:
        return re.sub(r"%([^%]+)%", lambda found: strings.get(found[1].lower(), found[0]), value).strip().strip('"').strip()

    version = {key.lower(): plain(value) for key, value in sections.get("version", [])}
    ids: set[str] = set()
    for key, value in sections.get("manufacturer", []):  # %Intel% = Intel, NTamd64.10.0  ->  [Intel], [Intel.NTamd64.10.0]
        name, *systems = map(plain, _items(value) or [key])
        for section in (name, *(f"{name}.{system}" for system in systems if not re.match("(?i)nt(x86|arm|ia64)", system))):  # not for other processors
            for _, model in sections.get(section.lower(), []):  # %Device% = Install section, id, id…
                ids.update(plain(item).upper() for item in _items(model)[1:])
    day = re.match(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})\s*(?:,\s*([\d.]+))?", version.get("driverver", ""))
    return {
        "class": version.get("class", ""),
        "date": f"{day[3]}-{int(day[1]):02d}-{int(day[2]):02d}" if day else "",
        "version": (day[4] or "") if day else "",
        "catalog": version.get("catalogfile.ntamd64") or version.get("catalogfile.nt") or version.get("catalogfile", ""),
        "ids": ids - {""},
    }


def _numbers(version: str) -> tuple[int, ...]:
    return tuple((*map(int, re.findall(r"\d+", version)), 0, 0, 0, 0)[:4])


def _newer(info: dict, used: InUse) -> bool:
    """Windows' own order: the later date wins, then the higher version."""
    mine, theirs = _numbers(info["version"]), _numbers(used.version)
    if info["date"] and used.date:
        return (info["date"], mine) > (used.date, theirs)
    return mine > theirs


def _fingerprint(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest().upper()


def _examine(folder: Path, row: dict, used: dict[str, InUse], signer: Callable[..., str]) -> Package:
    """Find the row's driver in the unpacked package and look at it before anybody is asked for rights."""
    def sealed(inf: Path, catalog: str) -> Optional[Part]:
        cat = inf.with_name(PureWindowsPath(catalog).name) if catalog else inf
        if cat == inf or not cat.is_file():
            return None
        with _held(inf), _held(cat):
            return Part(inf, _fingerprint(inf), cat, _fingerprint(cat)) if signer(inf).startswith("Microsoft Windows") else None

    kind, wanted = str(row.get("device_class") or "").lower(), {str(item).upper() for item in row.get("match_ids") or []}
    kind = "" if kind == "unknown" else kind  # a device that never had a driver
    kinds = {"camera", "image"} if kind in ("camera", "image") else {kind}  # cameras got a class of their own in 2018
    fault = (0, "Gói tải về không có driver bên trong.")  # of several .inf the one that came furthest gives the reason
    drivers: list[tuple] = []
    pieces: list[Part] = []
    for inf in sorted(folder.rglob("*.inf")):
        info = read_inf(inf)
        targets = [device for device in row.get("devices") or [] if row.get("kind") != "update"
                   or _newer(info, used.get(device) or InUse(str(row.get("current") or ""), ""))]
        if info["class"].lower() in ("extension", "softwarecomponent") and kind != info["class"].lower():
            piece = sealed(inf, info["catalog"])
            pieces += [piece] if piece else []
        elif kind and info["class"].lower() not in kinds:
            fault = max(fault, (1, "Gói tải về là driver của loại thiết bị khác nên app không cài."))
        elif not wanted & info["ids"]:
            fault = max(fault, (2, "Gói tải về không dành cho thiết bị này nên app không cài."))
        elif not (part := sealed(inf, info["catalog"])):
            fault = max(fault, (3, UNSIGNED))
        elif not targets:
            fault = max(fault, (4, "Bản tải về không mới hơn driver đang dùng nên app bỏ qua."))
        else:
            drivers.append((info["date"], _numbers(info["version"]), part, info["version"], targets))
    if not drivers:
        raise Problem(fault[1])
    drivers.sort(key=lambda driver: driver[:2])  # the newest comes last; one package can hold an .inf for each of several devices
    *_, version, targets = drivers[-1]
    return Package(row, version, targets, [*pieces, *(driver[2] for driver in drivers)])


# ---------------------------------------------------------------- room and folders


def _amount(size: int) -> str:
    return f"{size / MB / 1024:.1f} GB".replace(".", ",") if size >= 1000 * MB else f"{max(size, 0) // MB} MB"


def _drive(path: Path) -> str:
    return os.path.splitdrive(os.path.realpath(path))[0].upper()


def _need_room(path: Path, size: int) -> None:
    free = free_space(path)
    if free < size + SPARE:
        raise Problem(f"Ổ {_drive(path)} chỉ còn trống {_amount(free)}, cần khoảng {_amount(size + SPARE)}. Dọn bớt file rồi bấm lại nhé.")


def _workplace(folder: Path) -> Path:
    """A new sub-folder of `folder`, or of the temp folder when that one cannot be written or lies too deep.

    Windows' own tools end at paths of 260 characters, and the files inside a package need their share of them.
    """
    problem: Optional[OSError] = None
    temp = Path(tempfile.gettempdir())
    for base in (folder, temp) if len(os.path.abspath(folder)) <= 160 else (temp,):
        try:
            base.mkdir(parents=True, exist_ok=True)
            base = Path(os.path.realpath(base))  # the task with administrator rights does not see a mapped drive letter
            if str(base).startswith("\\\\"):
                continue
            place = base / f"{_WORK}{uuid.uuid4().hex[:8]}"
            place.mkdir()
            (place / "thu").write_bytes(b"")  # Windows' ransomware protection lets a folder be made, but no file in it
            (place / "thu").unlink()
            return place
        except OSError as exc:
            problem = exc
    raise problem or OSError(errno.EACCES, "Không có thư mục nào ghi được")


def _tidy(place: Path, wanted: set[str]) -> None:
    """Clear away what earlier runs left: files half loaded when the app was closed, and NVIDIA's packages nobody will use any more.

    Only folders that carry our own kind of name, and none of the last day: a second window of the app may be at work in it.
    """
    for old in place.parent.glob(f"{_WORK}*"):
        with contextlib.suppress(OSError):
            if old == place or not re.fullmatch(rf"{_WORK}[0-9a-f]{{8}}", old.name) or os.path.realpath(old) != str(old):
                continue
            items = list(old.iterdir())
            days = (time.time() - max(item.stat().st_mtime for item in (old, *items))) / 86400
            whole = any(item.suffix.lower() == ".exe" for item in items)
            if not wanted & {item.name for item in items} and days > (30 if whole and not wanted else 1):
                _remove(old)


def _remove(path: Path) -> None:
    """Delete one of our own files or folders. Files from a package may be write-protected."""
    def again(function: Callable, name: str, _: object) -> None:
        with contextlib.suppress(OSError):
            os.chmod(name, stat.S_IWRITE)
            function(name)

    if path.is_dir():
        shutil.rmtree(path, onerror=again)
    else:
        with contextlib.suppress(OSError):
            path.unlink()


def _file_problem(exc: OSError) -> str:
    if exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) in (39, 112):
        return "Ổ đĩa đã đầy. Xóa bớt file rồi bấm lại nhé."
    if isinstance(exc, (PermissionError, FileNotFoundError)):
        return "Không đọc ghi được file tải về, có thể phần mềm diệt virus đang giữ. Đợi một chút rồi bấm lại nhé."
    return f"Không đọc ghi được file tải về (mã {getattr(exc, 'winerror', None) or exc.errno})."


# ---------------------------------------------------------------- installing

# Between the look at the files and the user's yes, another program could swap them. So they are held open, compared
# with their fingerprints, and only then installed. All other files of a package are listed in its .cat, which Windows checks.
_ADD_ONE = r"""
function Add-One([int]$n, [string]$inf, [string]$infPrint, [string]$cat, [string]$catPrint) {
  if (Test-Stopped) { return }
  "@@$n start"
  $held = @()
  try {
    foreach ($pair in @(@($inf, $infPrint), @($cat, $catPrint))) {
      $file = [IO.File]::Open($pair[0], 'Open', 'Read', 'Read')
      $held += $file
      $print = [BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($file)).Replace('-', '')
      if ($print -ne $pair[1]) { "@@$n changed"; return }
    }
    & @PNPUTIL@ /add-driver $inf /install
    "@@$n code $LASTEXITCODE"
  } catch { $_.Exception.Message } finally { $held | ForEach-Object { $_.Close() } }
}
"""


def _refusal(code: Optional[int], version: str) -> str:
    """Why the device does not run the new driver, by pnputil's exit code."""
    if code is None:
        return "Windows chưa làm được bước cài này. Bấm lại để thử lần nữa."
    if code == _CHANGED:
        return "File driver bị đổi trong lúc chờ bạn đồng ý nên app không cài. Bấm lại để tải lần nữa."
    if code == 0:
        return f"Windows đã nhận driver nhưng thiết bị {f'vẫn chạy bản {version}' if version else 'chưa dùng'}. Khởi động lại máy rồi bấm Dò lại nhé."
    if code == 259:
        return "Windows giữ lại driver đang dùng vì thấy hợp với thiết bị này hơn." if version else "Windows thấy driver này không hợp với thiết bị nên không dùng."
    if code == 5:
        return "Windows không cho cài driver này. Phần mềm diệt virus hoặc quy định của máy có thể đang chặn."
    if code in (0xE0000248, 0xE0000249, 1275):
        return "Windows trên máy này đang chặn driver này nên không cài được."
    if code in (577, 0xE000022F, 0xE000024B, 0x80096010, 0x80092003, 0x80092004) or 0xE000023F <= code <= 0xE0000245 or 0x800B0100 <= code <= 0x800B01FF:
        return "Windows không chấp nhận chữ ký của driver này nên không cài."
    return f"Windows không cài được driver này (mã {code if code < 0x10000 else f'0x{code:08X}'})."


def _size(row: dict) -> int:
    """0 when it is not known."""
    size = row.get("size")
    return int(size) if isinstance(size, (int, float)) else 0


def _fits(row: dict, size: int) -> bool:
    """NVIDIA's site calls its package "1.04 GB", so there it only has to be near; its signature covers the whole file."""
    return not _size(row) or abs(size - _size(row)) <= (_size(row) // 10 if row.get("how") == "exe" else 0)


def _nvidia_number(version: str) -> str:
    """'32.0.16.2147' and '621.47' are the same driver: NVIDIA's own number is the last five figures of Windows' one."""
    parts = re.findall(r"\d+", version)
    return f"{int(parts[2]) % 10}{int(parts[3]):04d}" if len(parts) == 4 else "".join(parts)


def _same_version(row: dict, wanted: str, version: str) -> bool:
    if row.get("how") == "exe":
        return bool(version) and _nvidia_number(version) == _nvidia_number(str(row.get("windows_version") or wanted))
    return bool(version) and _numbers(version) == _numbers(wanted)


def _package_runs(name: str, family: set[int]) -> bool:
    """Whether NVIDIA's package, or a setup.exe that came out of it, still runs.

    `family` keeps their numbers: a setup.exe names its parent also after that one has ended. Other programs that the
    setup starts (NVIDIA App stays open for good) do not count.
    """
    alive = False
    for number, parent, program in processes():
        if program.lower() == name.lower() or (program.lower() == "setup.exe" and parent in family):
            family.add(number)
            alive = True
    return alive


def _follow_nvidia(file: Path, stop: threading.Event) -> Optional[int]:
    """Start NVIDIA's own installer and wait for its end: the exit code, or None when the hour was over first.

    The package unpacks itself and then starts its setup.exe. Its program knows both ways, to wait for setup.exe and to
    leave at once, and which one it takes is up to the settings inside. So it is over when neither of them runs any more.
    """
    program = ShellProcess(str(file), verb="open", show=True)
    family: set[int] = set()
    code: Optional[int] = None
    end = time.monotonic() + NVIDIA_PATIENCE
    try:
        while True:
            alive = _package_runs(file.name, family)
            if code is not None and not alive:
                return code
            if stop.is_set():
                raise Stopped
            if time.monotonic() > end:
                return None
            if code is None:
                code = program.wait(0.5)
            else:
                time.sleep(0.5)
    finally:
        program.close()


def install_drivers(
    rows: list[dict],
    folder: Path,
    stop: threading.Event,
    on_progress: Callable[[dict], None],
    on_log: Optional[Callable[[str], None]] = None,
    *,
    hosts: tuple[str, ...] = ALLOWED_HOSTS,
    pnputil: str = PNPUTIL,
    run: Callable[..., ElevatedResult] = run_elevated,
    in_use: Callable[[list[str]], dict[str, InUse]] = drivers_in_use,
    signer: Callable[..., str] = signer_of,
) -> dict:
    """Load, check and install the chosen drivers. A row that fails is reported and left out, the others go on.

    Returns {"ok", "installed": [keys], "failed": {key: reason}, "stopped", "reboot", "message"}.
    The names after the star are there for the tests.
    """
    folder, rows = Path(folder), list({row["key"]: row for row in rows if row.get("key")}.values())
    log = on_log or (lambda line: None)
    installed: list[str] = []
    failed: dict[str, str] = {}
    reboot = nvidia_open = False
    last: list = ["", "", "", 0.0]

    def say(key: str, state: str, text: str, percent: Optional[int] = None) -> None:
        now = time.monotonic()
        if [key, state, text] == last[:3] or (percent is not None and [key, state] == last[:2] and now - last[3] < 0.25):
            return
        last[:] = [key, state, text, now]
        on_progress({"key": key, "state": state, "percent": percent, "text": text})

    def name_of(row: dict) -> str:
        return str(row.get("name") or "driver")

    def done(row: dict, restart: bool = False) -> None:
        nonlocal reboot
        reboot = reboot or restart
        installed.append(row["key"])
        text = f"Đã cài {name_of(row)}." + (" Khởi động lại máy để dùng bản mới." if restart else "")
        log(f"✔ [Bước 4] Đã cài {name_of(row)} {row.get('version')}")
        say(row["key"], "done", text, 100)

    def fail(row: dict, reason: str) -> None:
        failed[row["key"]] = reason
        log(f"✖ [Bước 4] {name_of(row)}: {reason}")
        say(row["key"], "failed", reason)

    @contextlib.contextmanager
    def guarded(row: dict) -> Iterator[None]:
        """What goes wrong with one row stays with that row."""
        if stop.is_set():
            raise Stopped
        try:
            yield
        except Problem as exc:
            fail(row, str(exc))
        except OSError as exc:
            log(f"  {type(exc).__name__}: {exc}")
            fail(row, _file_problem(exc))

    def runs_it(row: dict, now: dict[str, InUse]) -> bool:
        """Every device of the row that is there now runs the row's version."""
        wanted = str(row.get("windows_version") or row.get("version"))  # "version" may be NVIDIA's own number, also for a .cab
        return bool(now) and all(_same_version(row, wanted, state.version) for state in now.values())

    def fetch(row: dict, dest: Path) -> None:
        name = name_of(row)

        def loading(have: int, total: int) -> None:
            if max(have, total) > _size(row) and not _fits(row, max(have, total)):  # no use in loading all of it
                log(f"  Máy chủ gửi {max(have, total)} byte, phải là {_size(row)} byte")
                raise Problem(DAMAGED)
            _need_room(place, max(total - have, 0))  # the size may not have been known before, and others fill the disk as well
            total = total or _size(row)
            percent = min(100, have * 100 // total) if total else None
            say(row["key"], "download", f"Đang tải {name}…" + (f" {percent}%" if total else ""), percent)

        say(row["key"], "download", f"Đang tải {name}…", 0)
        part = dest.with_name(dest.name + ".part")
        size, digest = _load(str(row.get("url") or ""), part, hosts, stop, loading)
        if not _fits(row, size) or (row.get("sha256") and digest != str(row["sha256"]).lower()):
            log(f"  {size} byte, SHA-256 {digest}; phải là {_size(row)} byte, {row.get('sha256') or 'không rõ'}")
            raise Problem(DAMAGED)
        _put_in_place(part, dest, stop)

    def prepare(row: dict, number: int) -> Package:
        cab, unpacked = place / f"{number}.cab", place / str(number)
        fetch(row, cab)
        say(row["key"], "check", f"Đang kiểm tra {name_of(row)}…")
        _unpack(cab, unpacked, stop)
        _remove(cab)
        package = _examine(unpacked, row, before, signer)
        say(row["key"], "check", f"Đã kiểm tra {name_of(row)}, chờ cài.")
        return package

    def add_packages(packages: list[Package]) -> None:
        parts = [(package, part) for package in packages for part in package.parts]
        codes: dict[str, int] = {}
        restarts: set[str] = set()

        def on_line(line: str) -> None:
            mark = re.fullmatch(r"@@(\d+) (start|changed|code (-?\d+))", line)
            if not mark:
                return log(f"  {line}")
            package, part = parts[int(mark[1])]
            if mark[2] == "start":
                log(f"▶ [Bước 4] Đang cài {part.inf.name}")
                say(package.row["key"], "install", f"Đang cài {name_of(package.row)}…")
            else:
                code = _CHANGED if mark[2] == "changed" else int(mark[3]) & 0xFFFFFFFF
                if code in _RESTART:
                    restarts.add(package.row["key"])
                if part is package.parts[-1]:  # the driver itself, not one of its pieces
                    codes[package.row["key"]] = code

        if stop.is_set():
            raise Stopped
        say("", "install", "Đang cài driver…" if is_admin() else "Windows sẽ hỏi quyền. Bấm Có (Yes) để cài nhé.")
        lines = [f"Add-One {n} " + " ".join(map(ps_quote, part)) for n, (_, part) in enumerate(parts)]
        try:
            result = run(_ADD_ONE.replace("@PNPUTIL@", ps_quote(pnputil)) + "\n".join(lines), timeout=300 + 300 * len(parts), stop=stop, on_line=on_line)
        except OSError as exc:  # its own files did not fit on the disk
            for package in packages:
                fail(package.row, _file_problem(exc))
            return
        if result.refused:  # no means no: NVIDIA's installer does not come up with a second question
            for row in [package.row for package in packages] + [row for row, _ in programs]:
                fail(row, REFUSED)
            return
        if not codes:
            log(f"  Bước cài kết thúc với mã {result.code}. {result.output[-400:] if not result.ok else ''}")
        end = time.monotonic() + SETTLE
        for package in packages:
            row, code = package.row, codes.get(package.row["key"])
            while True:  # what the device runs now is what counts
                now = in_use(package.targets)
                new = [device for device in package.targets if device in now and _same_version(row, package.version, now[device].version)]
                complete = bool(new) and all(device in new for device in package.targets if device in now)
                if complete or code != 0 or time.monotonic() > end:  # also after a stop: this driver is in, and the row must say so
                    break
                time.sleep(0.5)
            waits = any(state.restart and not (device in before and before[device].restart) for device, state in now.items())
            if complete or code in _RESTART or (code == 0 and waits):
                done(row, restart=row["key"] in restarts or waits)
            elif code is None and result.timed_out:
                fail(row, "Windows cài quá lâu nên app không chờ nữa. Khởi động lại máy rồi bấm Dò lại nhé.")
            elif code is None and stop.is_set():
                continue  # its turn never came
            elif not now:
                fail(row, AWAY)
            elif new:
                fail(row, f"Mới có {len(new)} trên {len(package.targets)} thiết bị nhận driver này. Khởi động lại máy rồi bấm Dò lại nhé.")
            else:
                fail(row, _refusal(code, next((state.version for state in now.values()), "")))
        if result.timed_out:
            keep.append(place)  # the task still reads from it

    def nvidia_name(row: dict) -> str:
        name = PureWindowsPath(str(row.get("file_name") or urlsplit(str(row.get("url") or "")).path)).name
        if not re.fullmatch(r"[\w.() -]+\.exe", name):
            raise Problem(NOT_A_PACKAGE)
        return name

    def kept_file(row: dict) -> Optional[Path]:
        """NVIDIA's package from an earlier run in which its installer was closed, if it is still whole and signed."""
        for old in place.parent.glob(f"{_WORK}*/{glob.escape(nvidia_name(row))}"):
            if _fits(row, old.stat().st_size):
                say(row["key"], "check", f"Đang kiểm tra {name_of(row)}…")
                if signer(old) == NVIDIA:
                    log(f"▶ [Bước 4] Dùng lại file đã tải: {old}")
                    return old
        return None

    def nvidia_done(row: dict, file: Path, restart: bool = False) -> None:
        keep.remove(file)
        if file.parent != place:
            _remove(file)
            with contextlib.suppress(OSError):
                file.parent.rmdir()
        done(row, restart)

    def follow_nvidia(row: dict, file: Path) -> None:
        nonlocal nvidia_open
        devices = list(row.get("devices") or [])
        if runs_it(row, in_use(devices)):  # the installer that came up for another card has served this one as well
            return nvidia_done(row, file)
        say(row["key"], "check", f"Đang kiểm tra {name_of(row)}…")
        with _held(file) as handle:
            if signer(file, handle) != NVIDIA:
                keep.remove(file)
                raise Problem("File này không có chữ ký hợp lệ của NVIDIA nên app không mở.")
            if stop.is_set():
                raise Stopped
            log(f"▶ [Bước 4] Mở bộ cài của NVIDIA: {file.name}")
            say("", "wait", "Làm theo các bước của NVIDIA nhé." if is_admin() else "Bấm Có (Yes) khi Windows hỏi, rồi làm theo các bước của NVIDIA.")
            say(row["key"], "wait", "Làm tiếp trong cửa sổ của NVIDIA…")
            try:
                code = _follow_nvidia(file, stop)
            except Stopped:
                nvidia_open = True
                raise
            except OSError as exc:
                log(f"  {exc}")
                raise Problem(REFUSED if exc.winerror == ERROR_CANCELLED else f"Windows không mở được bộ cài của NVIDIA (mã {exc.winerror}).") from None
        log(f"  Bộ cài của NVIDIA kết thúc với mã {code}.")
        end = time.monotonic() + SETTLE
        while not (now := in_use(devices)) and time.monotonic() < end:  # the card is away while Windows starts its new driver
            time.sleep(0.5)
        waits = any(state.restart and not (device in before and before[device].restart) for device, state in now.items())
        if runs_it(row, now) or (code is not None and waits):
            nvidia_done(row, file, restart=waits or code == 1)  # NVIDIA's guide: 1 is "success, but reboot required"
        elif code is None:
            raise Problem("Đã chờ một giờ mà bộ cài của NVIDIA chưa xong. Làm xong trong cửa sổ đó rồi bấm Dò lại nhé.")
        else:
            raise Problem(NVIDIA_CLOSED if now else AWAY)

    if not rows:
        return {"ok": False, "installed": [], "failed": {}, "stopped": False, "reboot": False, "message": "Bạn chưa chọn driver nào."}
    log(f"▶ [Bước 4] Cài {len(rows)} driver")
    keep: list[Path] = []
    place: Optional[Path] = None
    new_folder = not os.path.exists(folder)
    try:
        before = in_use([device for row in rows for device in row.get("devices") or []])
        waiting = []
        for row in sorted(rows, key=lambda row: row.get("how") == "exe"):  # NVIDIA's own program comes last
            state = {device: before[device] for device in row.get("devices") or [] if device in before}
            if not state:
                fail(row, "Không thấy thiết bị của driver này trên máy. Bấm Dò lại rồi thử nhé.")
            elif runs_it(row, state):
                done(row, restart=any(one_device.restart for one_device in state.values()))  # finished after an earlier stop, or in NVIDIA's window
            else:
                waiting.append(row)
        try:
            place = _workplace(folder) if waiting else None
        except OSError as exc:
            for row in waiting:
                fail(row, _file_problem(exc))
            waiting = []
        if place:
            _tidy(place, {PureWindowsPath(str(row.get("file_name"))).name for row in waiting if row.get("how") == "exe"})

        system = Path(os.environ.get("SystemDrive", "C:") + "\\")
        unpacks = 0  # both kinds unpack to about three times their size; Windows copies a .cab's files twice on the way into its store
        packages: list[Package] = []
        programs: list[tuple[dict, Path]] = []
        for number, row in enumerate(waiting, 1):
            with guarded(row):
                size, is_program = _size(row), row.get("how") == "exe"
                kept = kept_file(row) if is_program else None
                here = 0 if kept else size if is_program else size * 4
                there = unpacks + size * (3 if is_program else 6)
                together = _drive(place) == _drive(system)
                _need_room(place, here + (there if together else 0))
                _need_room(system, there)
                if not kept:
                    say("", "download", f"Đang tải driver {number} trên {len(waiting)}…")
                if is_program:
                    if not kept:
                        kept = place / nvidia_name(row)
                        fetch(row, kept)
                        say(row["key"], "check", f"Đã tải xong {name_of(row)}, chờ cài.")
                    keep.append(kept)  # until its driver is in: nobody wants to load 1 GB twice
                    programs.append((row, kept))
                else:
                    packages.append(prepare(row, number))
                unpacks = there  # a package that failed needs none
        if packages:
            add_packages(packages)
        for row, file in programs:
            if row["key"] not in failed:
                with guarded(row):
                    follow_nvidia(row, file)
    except Stopped:
        pass
    finally:
        if place is not None and place not in keep:
            with contextlib.suppress(OSError):  # not empty when NVIDIA's file stays for the next time
                for item in list(place.iterdir()):
                    if item in keep:
                        log(f"  Giữ lại file đã tải xong cho lần sau: {item}")
                    else:
                        _remove(item)
                place.rmdir()
                if new_folder:
                    folder.rmdir()

    left = [row for row in rows if row["key"] not in installed and row["key"] not in failed]
    for row in left:
        say(row["key"], "stopped", f"Đã dừng chờ. {NVIDIA_OPEN}" if nvidia_open and row.get("how") == "exe" else f"Đã dừng, chưa cài {name_of(row)}.")
    count, reasons = len(installed), set(failed.values())
    if count == len(rows):
        message = f"Đã cài xong {count} driver."
    elif count:
        message = f"Đã cài {count} trên {len(rows)} driver."
    elif left or len(reasons) != 1:
        message = "Chưa cài driver nào." if left else "Chưa cài được driver nào. Xem lý do ở từng dòng."
    else:
        message = reasons.pop()
    message = ("Đã dừng. " if left else "") + message + (f" {NVIDIA_OPEN}" if nvidia_open else "") + (" Khởi động lại máy để dùng driver mới." if reboot else "")
    ok = count == len(rows)
    log(f"{'✔' if ok else '✖'} [Bước 4] {message}")
    say("", "done" if ok else "stopped" if left else "failed", message)
    return {"ok": ok, "installed": installed, "failed": failed, "stopped": bool(left), "reboot": reboot, "message": message}


def way_back() -> bool:
    """Open Device Manager, where a device's Driver tab has "Roll Back Driver"."""
    try:
        ShellProcess(os.path.join(_SYSTEM32, "mmc.exe"), "devmgmt.msc", show=True).close()  # with rights: without them it only shows, and cannot change
        return True
    except OSError:
        return False
