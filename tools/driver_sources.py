"""Newer drivers for the devices of this PC, looked up at official sources and without Windows Update.

Two sources are asked, both as plain web pages:
  - NVIDIA for its graphics cards: the lookup behind the download page of nvidia.com.
  - The Microsoft Update Catalog for everything else: a public web site where makers such as Intel and Realtek
    hand in their signed drivers. The Windows Update function of the PC is neither used nor needed.

A package is offered only if Windows itself would take it in place of the present driver: it names the device at
least as exactly (hardware ids, then compatible ids), and it is newer (the date first, then the version).

Left out on purpose:
  - devices that run fine with a driver that came with Windows, and devices that are switched off;
  - virtual and software devices (ROOT, SWD, SWC, children of HID, buses made by games, mouse and remote tools): they
    belong to a program, and that program brings their driver;
  - firmware, where a failed update can ruin the device, and storage controllers (SCSIAdapter, HDC), where a failed
    one can keep Windows from starting;
  - NVIDIA's sound and USB-C devices: they come with the graphics package.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import ctypes
import gzip
import hashlib
import html
import http.client
import json
import platform
import queue
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import winreg
import xml.etree.ElementTree as ET
import zlib
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable, Iterable, Optional

Device = dict[str, Any]
Log = Callable[[str], None]

# ---------------------------------------------------------------------------------- the devices of this PC

_DEVICE, _DRIVER = "a45c254e-df1c-4efd-8020-67d146a850e0", "a8b865dd-2e3d-4094-ad97-e593a70c75d6"
_PROPERTIES = {
    "description": (_DEVICE, 2), "hardware_ids": (_DEVICE, 3), "compatible_ids": (_DEVICE, 4), "class": (_DEVICE, 9), "friendly": (_DEVICE, 14),
    "date": (_DRIVER, 2), "version": (_DRIVER, 3), "inf": (_DRIVER, 5), "matching_id": (_DRIVER, 8), "provider": (_DRIVER, 9),
    "problem": ("4340a6c5-93fa-4706-972c-7b648008a5a7", 3), "bus_name": ("540b947e-8b40-45bc-a8a2-6a0b894cbda2", 4),
}
_MAKERS_INF = re.compile(r"oem\d+\.inf", re.IGNORECASE)  # Windows gives this name to every package that did not come with it
# Codes that say nothing against the driver: off (22, 29), unplugged (45, 47), waiting for a restart (14, 21, 38), ...
_NOT_THE_DRIVER = {0, 14, 21, 22, 29, 38, 42, 44, 45, 46, 47, 51, 53, 54}
_DRIVER_GONE = {1, 18, 28, 31, 32, 37, 39, 40, 52}  # there is none, or Windows cannot load it


class _PropertyKey(ctypes.Structure):
    _fields_ = [("group", ctypes.c_ubyte * 16), ("number", wintypes.ULONG)]


def _property(cfgmgr: Any, node: wintypes.DWORD, key: _PropertyKey) -> Any:
    kind, size = wintypes.ULONG(), wintypes.ULONG()
    read = cfgmgr.CM_Get_DevNode_PropertyW
    if read(node, ctypes.byref(key), ctypes.byref(kind), None, ctypes.byref(size), 0) != 0x1A:  # "the buffer is too small": there is a value
        return None
    buffer = (ctypes.c_ubyte * size.value)()
    if read(node, ctypes.byref(key), ctypes.byref(kind), buffer, ctypes.byref(size), 0):
        return None
    raw = bytes(buffer)
    if kind.value in (0x12, 0x19):  # text
        return raw.decode("utf-16-le", "replace").rstrip("\0")
    if kind.value == 0x2012:  # list of texts
        return [text for text in raw.decode("utf-16-le", "replace").split("\0") if text]
    if kind.value == 0x10:  # time, counted from 1601
        with contextlib.suppress(OverflowError):  # an impossible one: the other devices still count
            return (datetime(1601, 1, 1) + timedelta(microseconds=int.from_bytes(raw, "little") // 10)).strftime("%Y-%m-%d")
        return None
    return int.from_bytes(raw, "little")


def _scan() -> list[Device]:
    cfgmgr = ctypes.WinDLL("cfgmgr32")
    cfgmgr.CM_Get_DevNode_PropertyW.argtypes = [wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.ULONG]
    present, length = 0x100, wintypes.ULONG()
    if cfgmgr.CM_Get_Device_ID_List_SizeW(ctypes.byref(length), None, present):
        raise OSError("CM_Get_Device_ID_List_Size")
    room = length.value + 4096  # something may be plugged in between the two calls
    names = ctypes.create_unicode_buffer(room)
    if cfgmgr.CM_Get_Device_ID_ListW(None, names, room, present):
        raise OSError("CM_Get_Device_ID_List")
    keys = {name: _PropertyKey((ctypes.c_ubyte * 16)(*uuid.UUID(group).bytes_le), number) for name, (group, number) in _PROPERTIES.items()}
    devices = []
    for instance in names[:room].split("\0"):
        node = wintypes.DWORD()
        if not instance or cfgmgr.CM_Locate_DevNodeW(ctypes.byref(node), instance, 0):
            continue
        got = {name: _property(cfgmgr, node, key) for name, key in keys.items()}
        device = {
            "instance_id": instance,
            "name": (got["friendly"] or got["description"] or got["bus_name"] or "").strip(),
            "class": got["class"] or "",
            "provider": got["provider"] or "",
            "version": got["version"] or "",
            "date": got["date"] or "",
            "inf": got["inf"] or "",
            "matching_id": got["matching_id"] or "",
            "hardware_ids": got["hardware_ids"] or [],
            "compatible_ids": got["compatible_ids"] or [],
            "problem": got["problem"] or 0,
        }
        if device["class"].lower() == "display" and re.match(r"PCI\\CC_03", device["matching_id"], re.IGNORECASE):
            device["problem"] = device["problem"] or 28  # Windows' basic picture: it works, but the card has no driver of its own
        if _MAKERS_INF.fullmatch(device["inf"]) or _faulty(device):
            devices.append(device)
    return devices


def _faulty(device: Device) -> bool:
    return device["problem"] not in _NOT_THE_DRIVER


def _bare(device: Device) -> bool:
    """No driver that a new one would have to beat."""
    return _faulty(device) and (device["problem"] in _DRIVER_GONE or not _MAKERS_INF.fullmatch(device["inf"]))


# ---------------------------------------------------------------------------------- which Windows a package is for


@dataclass(frozen=True)
class _Windows:
    build: int
    release: str  # "25H2"
    arch: str  # "AMD64"
    mobile: bool  # a notebook: NVIDIA has packages of its own for them


_BUILDS = {
    "1507": 10240, "1511": 10586, "1607": 14393, "anniversary": 14393, "1703": 15063, "creators": 15063, "1709": 16299, "fall creators": 16299,
    "1803": 17134, "1809": 17763, "1903": 18362, "1909": 18363, "vibranium": 19041, "2004": 19041, "20h2": 19042, "21h1": 19043,
    "21h2": 22000, "22h2": 22621, "23h2": 22631, "24h2": 26100, "25h2": 26200, "26h1": 28000,
}
_BUILDS_OF_10 = {"21h2": 19044, "22h2": 19045}  # the same names were used for both systems
_LABELS = ["26H1", "25H2", "24H2", "22H2", "21H2", "Vibranium", "1903", "1809", "1803"]  # the words that the catalogue really uses


def _this_windows() -> _Windows:
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as key:
        build = int(winreg.QueryValueEx(key, "CurrentBuildNumber")[0])
        release = ""
        with contextlib.suppress(OSError):  # Windows 10 has it only since 20H2
            release = str(winreg.QueryValueEx(key, "DisplayVersion")[0]).upper()
    arch = platform.machine()
    with contextlib.suppress(OSError):  # an x64 program on an ARM64 PC is told AMD64, the registry says how it is
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment") as key:
            arch = str(winreg.QueryValueEx(key, "PROCESSOR_ARCHITECTURE")[0])
    mobile = False
    with contextlib.suppress(OSError, AttributeError):
        mobile = ctypes.WinDLL("powrprof").PowerDeterminePlatformRoleEx(2) in (2, 8)
    return _Windows(build, release, arch.upper(), mobile)


def _fits_windows(products: str, windows: _Windows) -> bool:
    """'Windows 11 Client, version 24H2 and later, Servicing Drivers, ...': is one of these for this PC?"""
    for label in re.findall(r"Windows(?:(?!Windows).)*?and later", products, re.IGNORECASE):
        if re.search(r"Server|\bS\b", label):  # servers, and the edition "Windows 10 S"
            continue
        if re.match(r"Windows [78]", label):  # "Windows 8.1 and later drivers"
            return True
        ten = re.match(r"Windows 10\b", label, re.IGNORECASE)
        name = re.search(r"\d\dh\d|\b\d{4}\b|vibranium|anniversary|fall creators|creators", label.lower())
        word = name.group(0) if name else "1507" if ten else "21h2"  # "Windows 10 and later drivers"
        first = (_BUILDS_OF_10.get(word) if ten else None) or _BUILDS.get(word)
        if first is None:  # a name that this table does not know yet: fine if this Windows is not older
            first = 0 if re.fullmatch(r"\d\dh\d", word) and word <= windows.release.lower() else windows.build + 1
        if first <= windows.build:
            return True
    return False


def _labels(windows: _Windows) -> tuple[str, list[str]]:
    """The catalogue's word for this Windows, and the words for later ones."""
    for place, word in enumerate(_LABELS):
        if _BUILDS[word.lower()] <= windows.build:
            return word, _LABELS[:place]
    return "", _LABELS


# ---------------------------------------------------------------------------------- does it fit, and is it newer?

_TRICK = "1990"  # Intel dates its chipset files 1968, so that they give way to every other driver: only the version counts then


def _number(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", version))


def _newer(date: str, version: str, than_date: str, than_version: str) -> bool:
    """Newer in Windows' own order: the date first, then the version.

    One thing is stricter: within one numbering (same first number) the version must be higher too. Some old packages carry
    a later date, and nobody wants to go back from 10.1.37.7 to 10.1.37.5. Another first number means another numbering:
    AMD's 2.0.0.26 came after its 5.12.0.44.
    """
    new, old = _number(version), _number(than_version)
    if old and new[:1] == old[:1] and new <= old:
        return False
    return (date, new) > (than_date, old)


def _takes(device: Device, ids: Iterable[str]) -> str:
    """The id by which a package that names these ids gets the device; "" if Windows would rather keep the present driver."""
    own = device["hardware_ids"] + device["compatible_ids"]
    named = {identifier.lower() for identifier in ids}
    best = next((place for place, identifier in enumerate(own) if identifier.lower() in named), None)
    if best is None or not _telling(own[best]):
        return ""
    if not _bare(device):
        present = next((place for place, identifier in enumerate(own) if identifier.lower() == device["matching_id"].lower()), 0)
        if best > present:
            return ""
    return own[best]


def _telling(identifier: str) -> bool:
    """It names this very model, not just a kind of device such as "some USB controller"."""
    if re.search(r"\\(?:VEN_)?(?:PNP|MSFT)", identifier, re.IGNORECASE):
        return False
    return bool(re.search(r"(?:DEV|PID)_[0-9A-F]{4}|^ACPI\\[A-Z]{3,4}[0-9A-F]{4}$|^(?:MONITOR|USBPRINT)\\.", identifier, re.IGNORECASE))


def _general_id(device: Device) -> str:
    """The id that says most to a person who searches the web: maker and model, no board and no revision."""
    own = device["hardware_ids"] + device["compatible_ids"]
    plain = [i for i in own if _telling(i) and not re.search(r"SUBSYS_|REV_|CC_", i, re.IGNORECASE)]
    return (plain or own or [device["instance_id"]])[0]


# ---------------------------------------------------------------------------------- asking a web site

_PATIENCE = 20.0  # seconds for one request
_LONGEST = 55.0  # seconds for the whole search
_AT_ONCE = 4
_PAUSE = 1.5  # after a failed request


class _NoAnswer(Exception):
    """The source ("nvidia" or "catalog") is not there, or it does not want to answer."""


class _Busy(_NoAnswer):
    """The source says that it was asked too often in the last minutes."""


class _Unreadable(Exception):
    """The source answered, but not in the form this module knows."""


class _Stopped(Exception):
    """The user pressed stop, or the time is up."""


def _request(url: str, data: Optional[bytes], head: bool, over: Callable[[], bool]) -> tuple[bytes, Any]:
    request = urllib.request.Request(url, data=data, headers={"User-Agent": "Mozilla/5.0", "Accept-Encoding": "gzip"}, method="HEAD" if head else None)
    end, body = time.monotonic() + _PATIENCE, b""
    with urllib.request.urlopen(request, timeout=_PATIENCE) as answer:
        while not head and (piece := answer.read1(65536)):
            body += piece
            if time.monotonic() > end or over():
                raise TimeoutError
        if answer.length:  # the line was cut in the middle of the page
            raise EOFError
        if answer.headers.get("Content-Encoding") == "gzip" and body:
            body = gzip.decompress(body)
        return body, answer.headers


class _Net:
    """What all requests of one search share: when it is over, and which site stays silent."""

    def __init__(self, stop: Optional[threading.Event]) -> None:
        self._stop, self._closed, self._end = stop, threading.Event(), time.monotonic() + _LONGEST
        self._failed: dict[str, int] = {}
        self._answered: set[str] = set()
        self._turns = threading.BoundedSemaphore(_AT_ONCE)  # so many requests at a time, however many threads there are

    def stopped(self) -> bool:
        return self._stop is not None and self._stop.is_set()

    def over(self) -> bool:
        return self._closed.is_set() or self.stopped() or time.monotonic() > self._end

    def close(self) -> None:
        self._closed.set()

    def ask(self, url: str, data: Optional[bytes] = None, head: bool = False) -> tuple[bytes, Any]:
        site, source = urllib.parse.urlsplit(url).netloc, "catalog" if url.startswith(_CATALOG) else "nvidia"
        for attempt in (1, 2):
            if self.over():
                raise _Stopped
            if site not in self._answered and self._failed.get(site, 0) >= 3:  # it is dead: do not wait 20 seconds for each device
                break
            try:
                with self._turns:
                    if self.over():
                        raise _Stopped
                    answer = _request(url, data, head, self.over)
                self._answered.add(site)
                return answer
            except urllib.error.HTTPError as exc:
                self._failed[site] = self._failed.get(site, 0) + 1
                if exc.code in (401, 403):  # it does not want programs: leave it alone
                    self._failed[site] = 99
                    self._answered.discard(site)
                if 400 <= exc.code < 500 and exc.code not in (408, 429):
                    break
            except (OSError, http.client.HTTPException, EOFError, zlib.error, ValueError):
                self._failed[site] = self._failed.get(site, 0) + 1
            wait = time.monotonic() + _PAUSE
            while attempt == 1 and time.monotonic() < wait and not self.over():
                time.sleep(0.05)
        raise _NoAnswer(source)

    def page(self, url: str, data: Optional[bytes] = None) -> str:
        return self.ask(url, data)[0].decode("utf-8", "replace")

    def size(self, url: str) -> int:
        """Bytes of a file, asked without fetching it; 0 if the site does not say."""
        with contextlib.suppress(_NoAnswer, ValueError):
            return int(self.ask(url, head=True)[1].get("Content-Length") or 0)
        return 0


def _file_name(address: str) -> str:
    return re.sub(r"[^\w.-]", "_", address.rsplit("/", 1)[-1])


def _on(url: str, *domains: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    server = parts.netloc.lower()
    return parts.scheme == "https" and bool(re.fullmatch(r"[a-z0-9.-]+", server)) and any(server.endswith("." + domain) for domain in domains)


# ---------------------------------------------------------------------------------- the Microsoft Update Catalog

_CATALOG = "https://www.catalog.update.microsoft.com/"
_MOST = 1000  # a question with more hits is answered with some thousand of them, and the newest need not be among those
_LENGTH = 100  # the site cuts a longer question, without a word about it
_PER_GROUP = 12  # devices with one and the same present package that are asked about: some boards have sixty parts of one chipset
_MOST_IDS = 300  # a details page shows no more hardware ids than these
_KEEP = 1800.0  # seconds for which an answer is used again: after a hundred questions or so the site wants a rest of some minutes
_REST = 120.0  # seconds without a question once it has said so
_kept: dict[tuple[str, Optional[bytes]], tuple[float, Any]] = {}
_resting: dict[str, float] = {}  # address of the site -> until when
_CLASSES = {name.lower(): name for name in (
    "1394", "AudioProcessingObject", "Battery", "Biometric", "Bluetooth", "Camera", "ComputeAccelerator", "Display", "Extension", "Firmware", "HDC",
    "HIDClass", "Image", "Keyboard", "MEDIA", "Modem", "Monitor", "Mouse", "MTD", "Net", "Ports", "Printer", "Processor", "Proximity", "SCSIAdapter",
    "SecurityAccelerator", "SecurityDevices", "Sensor", "SmartCardReader", "SoftwareComponent", "SoftwareDevice", "System", "USB", "USBDevice", "WPD",
)}
_CAMERAS = {"camera", "image"}  # they were given a class of their own in 2018
_MADE_FOR_BOARDS = {"display", "net", "media"}  # companies hand in packages of their own for these, one for each of their boards
_NO_BASE_DRIVER = {"extension", "softwarecomponent", "softwaredevice", "audioprocessingobject", "firmware", "scsiadapter", "hdc"}


def _text(piece: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", piece))).strip()


def _day(text: str) -> Optional[datetime]:
    try:
        return datetime.strptime(text, "%m/%d/%Y")
    except ValueError:
        return None


def _read_results(page: str) -> tuple[list[dict[str, Any]], int]:
    """The rows of a result page, and how many hits there are in all."""
    if "ctl00_catalogBody_noResultText" in page:
        return [], 0
    total = re.search(r'id="ctl00_catalogBody_searchDuration"[^>]*>[^<]*?\bof\s+(\d+)', page)
    rows = []
    for update_id, body in re.findall(r'<tr id="([0-9a-fA-F-]{36})_R\d+"[^>]*>(.*?)</tr>', page, re.DOTALL):
        cells = [_text(cell) for cell in re.findall(r'<td[^>]*id="[^"]*_C[1-6]_R\d+"[^>]*>(.*?)</td>', body, re.DOTALL)]
        size = re.search(r'_originalSize"[^>]*>\s*(\d+)', body)
        day = _day(cells[3]) if len(cells) == 6 else None
        if day is None or size is None:
            continue
        # Entries that were handed in before 2023 say "n/a" in this column: the version then ends the title
        version = re.fullmatch(r"\d+(?:\.\d+)+", cells[4]) or re.search(r"\d+(?:\.\d+)+(?=\)?$)", cells[0])
        rows.append({
            "id": update_id, "title": cells[0], "products": cells[1], "kind": cells[2], "size": int(size.group(1)),
            # The list counts the days in America: the driver's own date is the day after
            "date": (day + timedelta(days=1)).strftime("%Y-%m-%d"), "version": version.group(0) if version else "",
        })
    if not rows or total is None:
        raise _Unreadable("catalog")
    return rows, int(total.group(1))


def _class_in(sentence: str) -> str:
    """The class in "Intel - System - 1.2", "Intel System Driver Update (1.2)" or "Intel System driver update released in ..."."""
    word = re.search(r"\s-\s([^-]+?)\s-\s[\d.]+$", sentence) or re.search(r"(\S+)\s+driver update\b", sentence, re.IGNORECASE)
    return _CLASSES.get(word.group(1).lower(), "") if word else ""


def _read_details(page: str) -> Optional[dict[str, Any]]:
    """What a package is and which hardware it names. None for an entry that the site still lists but has withdrawn."""

    def field(name: str) -> str:
        found = re.search(rf'id="ScopedViewHandler_{name}"[^>]*>(.*?)</span>', page, re.DOTALL)
        return _text(found.group(1)) if found else ""

    def block(name: str) -> str:
        found = re.search(rf'id="{name}"[^>]*>.*?</span>(.*?)</div>', page, re.DOTALL)
        return _text(found.group(1)) if found else ""

    if not field("titleText"):
        if "could not be found" in page:
            return None
        raise _Unreadable("catalog")
    listed = re.search(r'id="driverhwIDs"[^>]*>(.*?)(?:id="ScopedViewHandler|$)', page, re.DOTALL)
    day = _day(field("versionDate"))
    package = {
        "title": field("titleText"), "arch": block("archDiv"), "products": block("productsDiv"), "provider": field("driverProvider") or field("manufacturer"),
        "class": _class_in(field("desc")) or _class_in(field("titleText")), "version": field("version"),
        "models": [_people_name(model) for model in field("driverModel").split(",")], "date": day.strftime("%Y-%m-%d") if day else "",
        "ids": [_text(entry) for entry in re.findall(r"<div[^>]*>([^<]+)</div>", listed.group(1))] if listed else [],
    }
    if not all(package[name] for name in ("arch", "products", "version", "date", "ids")):
        raise _Unreadable("catalog")
    return package


def _right_class(device: Device, kind: str) -> bool:
    """A package of another class adds to a driver (Extension, SoftwareComponent) but does not replace it."""
    own, kind = device["class"].lower(), kind.lower()
    if kind in _NO_BASE_DRIVER:
        return False
    return _bare(device) or kind == own or {kind, own} == _CAMERAS


def _read_file(page: str, arch: str, size: int) -> Optional[dict[str, Any]]:
    """The .cab file of a package, from the site's download window. `size` is that of the whole package."""
    files: dict[str, dict[str, str]] = {}
    for number, name, value in re.findall(r"downloadInformation\[0\]\.files\[(\d+)\]\.(\w+)\s*=\s*'([^']*)'", page):
        files.setdefault(number, {})[name] = value
    if not files or not all(file.get("url") for file in files.values()):
        raise _Unreadable("catalog")
    for file in files.values():
        # download.windowsupdate.com has no certificate for its own name; the same file lies on the catalogue's own server
        url = re.sub(r"^https://download\.windowsupdate\.com/", "https://catalog.s.download.windowsupdate.com/", re.sub(r"^http:", "https:", file["url"]))
        if arch.lower() not in (file.get("architectures") or arch).lower() or not url.lower().endswith(".cab"):
            continue
        if _on(url, "download.windowsupdate.com", "delivery.mp.microsoft.com"):  # the servers that driver_install.py loads from
            digest = b""
            with contextlib.suppress(binascii.Error, ValueError):
                digest = base64.b64decode(file.get("sha256", ""), validate=True)
            name = _file_name(file.get("fileName") or "")
            return {"url": url, "file_name": name if name.lower().endswith(".cab") else _file_name(url), "sha256": digest.hex() if len(digest) == 32 else "",
                    "size": size if len(files) == 1 else 0}
    return None


def _identifiers(device: Device, exact: bool) -> list[str]:
    """The ids to ask for, the most exact first. The site also finds a longer id by its beginning.

    So PCI\\VEN_10EC&DEV_8125 finds everything, but PCI\\VEN_10EC&DEV_8125&REV_05 not PCI\\VEN_10EC&DEV_8125&SUBSYS_7D421462&REV_05.
    """
    own, present = device["hardware_ids"] + device["compatible_ids"], device["matching_id"]
    board = [i for i in own if re.search(r"SUBSYS_(?!0{8})\w+$", i, re.IGNORECASE)][:1]
    if not _bare(device) and _telling(present):
        return [*board, present] if "SUBSYS_" not in present.upper() and (exact or "REV_" in present.upper()) else [present]
    asked = []
    for identifier in own:
        if not _bare(device) and identifier.lower() == present.lower():  # it names a kind of device only, as all that comes after it
            break
        without_revision = re.sub(r"^(PCI\\VEN_\w+&DEV_\w+)&REV_", r"\1", identifier, flags=re.IGNORECASE)
        if _telling(identifier) and not re.search(r"SUBSYS_|REV_|CC_", without_revision, re.IGNORECASE):
            asked.append(identifier)
    return [*board, *asked][:3]


def _question(words: Iterable[str]) -> str:
    """As many of the words as the site reads. The important ones stand first."""
    text = ""
    for word in words:
        if len(text) + 1 + len(word) <= _LENGTH:
            text = f"{text} {word}".strip()
    return text


def _questions(identifier: str, device: Device, windows: _Windows, exact: bool) -> list[list[tuple[list[str], bool]]]:
    """What to ask for one id: steps that are taken until one of them finds a package. A step is a list of questions, each
    with its words and whether every hit is sure to name just this id.

    Of more than 1000 hits the site shows some 1000: the newest of these come first, but the very newest need not be among
    them. So the questions are narrow: with the word for this Windows, or without ("-26H1") those for later ones.
    """
    word, later = _labels(windows)
    forms = [([f'"{identifier}"'], bool(re.search(r"REV_|^ACPI", identifier, re.IGNORECASE)))]
    chip = re.fullmatch(r"(PCI|HDAUDIO)\\(?:FUNC_\w+&)?VEN_\w+&DEV_\w+", identifier, re.IGNORECASE)
    if chip and exact:
        # It is also the start of the longer ids of all boards with this chip, and those can fill page after page. So ask for the
        # packages that name one more id right after it, and for those that name no board at all
        forms = [([f'"{identifier} {chip.group(1)}"'], True), ([f'"{identifier}"', "-SUBSYS_*"], False)]
    # Every entry says "Realtek Net driver update released in ...", so the class is a word to look for too
    known = not _bare(device) and device["class"].lower() in _CLASSES and device["class"].lower() not in _CAMERAS
    kind, others = ([device["class"]], []) if known else ([], ["-Extension", "-SoftwareComponent"])

    def step(*labels: str) -> list[tuple[list[str], bool]]:
        return [([*form, *kind, *labels, *others], sure) for form, sure in forms]

    without = [f"-{name}" for name in later]
    if not word:
        return [step(*without)]
    narrow = [step(word), step(f"-{word}", *without)]
    # A chip that sits in thousands of PCs has thousands of hits; a certain board, revision or USB device only a few
    return narrow if chip or identifier.upper().startswith("ACPI") else [step(*without), *narrow]


def _catalog(net: _Net, address: str, read: Callable[[str], Any], data: Optional[bytes] = None) -> Any:
    """What `read` finds on a page of the catalogue."""
    key, now = (_CATALOG + address, data), time.monotonic()
    kept = _kept.get(key)  # one look only: a second search may clear old answers at this very moment
    if kept and now - kept[0] < _KEEP:
        return kept[1]
    if read is _read_results and now < _resting.get(_CATALOG, 0):
        raise _Busy("catalog")
    page = net.page(_CATALOG + address, data)
    if "ctl00_catalogBody_searchThrottled" in page:  # "Too many search requests. Please wait a few minutes and try again."
        _resting[_CATALOG] = now + _REST
        raise _Busy("catalog")
    if re.search(r"Error number: *8DDD|errorPageDisplayedError", page):  # its own "something went wrong"
        raise _NoAnswer("catalog")
    answer = read(page)
    for old in [other for other, (when, _) in list(_kept.items()) if now - when > _KEEP]:
        _kept.pop(old, None)
    _kept[key] = now, answer
    return answer


def _this_year() -> int:
    return time.localtime().tm_year


def _results(net: _Net, words: list[str], old: list[str], late: bool) -> tuple[list[dict[str, Any]], int]:
    """The first page of rows, the newest first, and the number of hits. `old` holds years or versions to leave out, or the only year to show.

    With too many hits the last two years are asked for on their own: every entry says "released in July 2026".
    """

    def look(*all_words: str) -> tuple[list[dict[str, Any]], int]:
        return _catalog(net, f"Search.aspx?q={urllib.parse.quote(_question(all_words), safe='')}&scol=DateComputed&sdir=desc", _read_results)

    rows, total = look(*words, *old)
    if late and total >= _MOST:
        for year in (_this_year(), _this_year() - 1):
            rows = look(*words, str(year))[0] + rows
    return rows, total


def _newest_fit(net: _Net, rows: list[dict[str, Any]], device: Device, windows: _Windows, date: str, version: str,
                sure: str) -> tuple[Optional[dict[str, Any]], int]:
    """The newest of these packages that is newer than `date` and `version` and that Windows would take for the device, and
    how many pages were opened for that.

    A package is listed once for every company that uses it, and each entry names only the hardware of that company. So
    up to three entries of a package are opened, and no more than six pages for one question. `sure` is an id that all of
    them name even if their page does not show it.
    """
    opened: dict[tuple[str, int], int] = {}
    strange = 0
    for row in sorted({row["id"]: row for row in rows}.values(), key=lambda row: (row["date"], _number(row["version"])), reverse=True):
        kind, package = _class_in(row["title"]), (row["version"], row["size"])
        if not row["kind"].startswith("Drivers") or "Firmware" in row["kind"] or not _fits_windows(row["products"], windows):
            continue
        if (kind and not _right_class(device, kind)) or not _newer(row["date"], row["version"], date, version) or opened.get(package, 0) >= 3:
            continue
        if sum(opened.values()) >= 6:
            break
        opened[package] = opened.get(package, 0) + 1
        try:
            found = _catalog(net, f"ScopedViewInline.aspx?updateid={row['id']}", _read_details)
        except _Unreadable:  # one odd entry among good ones is no reason to give up
            strange += 1
            continue
        if found is None:
            continue
        if sure and len(found["ids"]) >= _MOST_IDS:
            found = {**found, "ids": [*found["ids"], sure]}
        if not _takes(device, found["ids"]) or not _right_class(device, found["class"]) or not _fits_windows(found["products"], windows):
            continue
        if windows.arch in re.split(r"[^A-Z0-9]+", found["arch"].upper()) and _newer(found["date"], found["version"], date, version):
            return {**found, "update_id": row["id"], "size": row["size"]}, sum(opened.values())
    if strange and strange == sum(opened.values()):
        raise _Unreadable("catalog")
    return None, sum(opened.values())


def _leave_out(date: str, version: str) -> list[str]:
    """Words that keep older packages out of the list: the years before this one, or for Intel's 1968 the version itself."""
    if date > _TRICK:
        return [f"-{year}" for year in range(int(date[:4]) - 1, 2014, -1)]
    return [f"-{version}"] if date and version else []


def _search_id(net: _Net, identifier: str, device: Device, windows: _Windows, exact: bool, seen: set[str]) -> tuple[Optional[dict[str, Any]], int]:
    """The newest package that is found by this id, and how many pages were opened in vain. `seen` gets the versions that are not newer."""
    date, version = ("", "") if _bare(device) else (device["date"], device["version"])
    steps, in_vain, best = _questions(identifier, device, windows, exact), 0, None
    old = _leave_out(date, version)
    try:
        for number, step in enumerate(steps):
            if best and date > _TRICK:  # not every package is listed under each Windows: does this step know a still newer one?
                old = [date[:4]] if date[:4] == str(_this_year()) else _leave_out(date, version)
            for words, sure in step:
                for _ in range(4):
                    rows, total = _results(net, words, old, late=not "" < date < _TRICK)
                    seen.update(row["version"] for row in rows if not _newer(row["date"], row["version"], device["date"], device["version"]))
                    found, opened = _newest_fit(net, rows, device, windows, date, version, identifier if sure else "")
                    if found:
                        best, date, version = found, found["date"], found["version"]
                    else:
                        in_vain += opened
                    if not "" < date < _TRICK or total <= len(rows):
                        break
                    # Intel's chipset files all carry one date, so a higher version can hide on the pages behind: go on without what was seen
                    old += [f"-{shown}" for shown in sorted({row["version"] for row in rows} - {""}) if f"-{shown}" not in old]
            if number == 0 and len(steps) == 3 and (best or total < _MOST and (total <= len(rows) or rows[-1]["date"] < date)):
                break  # that was everything there is, or the pages behind are older than the present driver
    except (_NoAnswer, _Unreadable):
        if not best:  # what was found stays, even if the site does not answer the last question any more
            raise
    return best, 0 if best else in_vain


def _search_catalog(net: _Net, device: Device, windows: _Windows, seen: set[str]) -> Optional[dict[str, Any]]:
    """The package that Windows would take in place of the present driver, or None."""
    exact = _bare(device) or device["class"].lower() in _MADE_FOR_BOARDS
    while True:
        in_vain = 0
        for identifier in _identifiers(device, exact):  # like Windows: a package for this very board goes before a newer one for the chip
            found, opened = _search_id(net, identifier, device, windows, exact, seen)
            if found:
                return found
            in_vain += opened
        if exact or not in_vain:
            return None
        exact = True  # there is something newer, but the entries on top are for the boards of others: ask more exactly


def _anything_newer(net: _Net, device: Device, windows: _Windows, seen: set[str]) -> bool:
    """A quick look: does the list show anything newer than the present driver? `seen` are versions that are known to be not newer."""
    one_date = "" < device["date"] < _TRICK
    old = _leave_out(device["date"], device["version"])
    old += [f"-{version}" for version in sorted(seen - {"", device["version"]})] if one_date else []
    for identifier in _identifiers(device, False):
        # The last step without the word for this Windows: every entry that is not for a later one
        words = [word for word in _questions(identifier, device, windows, False)[-1][0][0] if word != f"-{_labels(windows)[0]}"]
        for _ in range(4):
            rows, total = _results(net, words, old, late=not one_date)
            if any(_fits_windows(row["products"], windows) and _newer(row["date"], row["version"], device["date"], device["version"]) for row in rows):
                return True
            fresh = [f"-{version}" for version in sorted({row["version"] for row in rows} - {""}) if f"-{version}" not in old]
            if not one_date or not fresh or total <= len(rows):  # the newest come first: only among files of one date can a newer one follow
                break
            old += fresh
    return False


def _worth_asking(net: _Net, devices: list[Device], windows: _Windows, seen: set[str]) -> tuple[list[Device], Optional[Exception]]:
    """Those of the devices for which the catalogue lists anything newer at all, and what went wrong on the way.

    One package can serve all the parts of a chipset, and a new one may name only some of them. For most a single question is
    enough, and they are asked side by side.
    """
    if not devices or _bare(devices[0]):
        return devices, None
    answers: queue.SimpleQueue[tuple[str, Any]] = queue.SimpleQueue()

    def look(identifier: str, device: Device) -> None:
        try:
            answers.put((identifier, _anything_newer(net, device, windows, set(seen))))
        except Exception as exc:
            answers.put((identifier, exc))

    one_of_each = {device["matching_id"].lower(): device for device in devices}
    for pair in one_of_each.items():
        threading.Thread(target=look, args=pair, daemon=True).start()
    said = dict(answers.get() for _ in one_of_each)
    return ([device for device in devices if said[device["matching_id"].lower()] is True],
            next((answer for answer in said.values() if isinstance(answer, Exception)), None))


def _ask_catalog(net: _Net, devices: list[Device], windows: _Windows) -> Iterable[dict[str, Any]]:
    """One row for each new package. The devices share one present package, but a new one may name only some of them."""
    left, seen = list(devices), set()
    yield from _rows_for(net, devices[:1], left, windows, seen)
    others, trouble = _worth_asking(net, [d for d in devices[1:_PER_GROUP] if d in left], windows, seen)
    yield from _rows_for(net, others, left, windows, seen)
    if trouble:
        raise trouble


def _rows_for(net: _Net, devices: list[Device], left: list[Device], windows: _Windows, seen: set[str]) -> Iterable[dict[str, Any]]:
    """The new packages for these devices, one after the other. `left` are the devices that still wait for one."""
    for device in devices:
        found = _search_catalog(net, device, windows, seen) if device in left else None
        if found is None:
            continue
        served = [d for d in left if _takes(d, found["ids"]) and (_bare(d) or _newer(found["date"], found["version"], d["date"], d["version"]))]
        wanted = [{"size": 0, "languages": "", "uidInfo": found["update_id"], "updateID": found["update_id"]}]
        body = urllib.parse.urlencode({"updateIDs": json.dumps(wanted)}).encode("ascii")
        file = _catalog(net, "DownloadDialog.aspx", lambda page: _read_file(page, windows.arch, found["size"]), body)
        if file:
            file = {**file, "size": file["size"] or net.size(file["url"])}
            yield _row("catalog", served, found["version"], found["date"], **file, how="inf", maker=found["provider"], name=_name_of(served, found),
                       page=f"{_CATALOG}ScopedViewInline.aspx?updateid={found['update_id']}", match_ids=[_takes(d, found["ids"]) for d in served],
                       device_class=found["class"] if _bare(served[0]) or not served[0]["class"] else served[0]["class"])
        left[:] = [d for d in left if d not in served]


# ---------------------------------------------------------------------------------- NVIDIA

_NVIDIA_LISTS = "https://www.nvidia.com/Download/API/lookupValueSearch.aspx?TypeID="
_NVIDIA_LOOKUP = "https://gfwsl.geforce.com/services_toolkit/services/com/nvidia/services/AjaxDriverService.php"


def _nvidia_number(windows_version: str) -> str:
    """32.0.16.2147 is what NVIDIA calls 621.47: the last five digits."""
    parts = windows_version.split(".")
    digits = (parts[-2] + parts[-1].zfill(4))[-5:] if len(parts) == 4 else ""
    return f"{digits[:3]}.{digits[3:]}" if len(digits) == 5 and digits.isdigit() else ""


def _nvidia_windows_form(number: str, present: str) -> str:
    digits, start = number.replace(".", ""), ".".join(present.split(".")[:2]) if present.count(".") == 3 else "32.0"
    return f"{start}.1{digits[0]}.{int(digits[1:])}" if len(digits) == 5 else ""


def _nvidia_list(net: _Net, number: int) -> list[tuple[str, str, str]]:
    """(id, name, id of the series or kind it belongs to) of the products (3) or series (2)."""
    try:
        entries = [(e.findtext("Value") or "", e.findtext("Name") or "", e.get("ParentID") or "")
                   for e in ET.fromstring(net.ask(f"{_NVIDIA_LISTS}{number}")[0]).iter("LookupValue")]
    except ET.ParseError as exc:
        raise _Unreadable("nvidia") from exc
    if not entries:
        raise _Unreadable("nvidia")
    return entries


def _nvidia_plain(name: str) -> str:
    name = re.sub(r"\((?:R|TM)\)|[®™]", " ", name, flags=re.IGNORECASE).lower()
    return " ".join(re.sub(r"\bnvidia\b|\bwith max-q design\b|\bgeneration\b|\bedition\b", " ", name).split())


def _nvidia_product(net: _Net, name: str, mobile: bool) -> str:
    """NVIDIA's number for a card. The same name can stand for a card, a notebook chip and a server card, each with its own package."""
    products, wanted, notebook = _nvidia_list(net, 3), _nvidia_plain(name), mobile or "max-q" in name.lower()
    for form in (wanted, " ".join(re.sub(r"\b\d+gb\b", " ", wanted).split())):  # "GTX 1060 6GB" is listed as "GTX 1060"
        hits = [(number, series) for number, product, series in products if _nvidia_plain(product) == form]
        if len(hits) > 1:
            series = {number: (title.lower(), kind) for number, title, kind in _nvidia_list(net, 2)}

            def how_far_off(hit: tuple[str, str]) -> tuple[bool, bool, bool]:
                title, kind = series.get(hit[1], ("", ""))
                return kind == "7", ("notebook" in title) != notebook, "embedded" in title  # 7 = Data Center / Tesla

            hits.sort(key=how_far_off)
        if hits:
            return hits[0][0]
    return ""


def _ask_nvidia(net: _Net, devices: list[Device], windows: _Windows) -> Iterable[dict[str, Any]]:
    card = devices[0]
    named = windows.arch == "AMD64" and re.search("nvidia|geforce|quadro|titan", card["name"], re.IGNORECASE)
    number = _nvidia_product(net, card["name"], windows.mobile) if named else ""
    if not number:  # a card without a driver has no name yet, and some are not in NVIDIA's list
        for row in _ask_catalog(net, devices, windows):
            new, present = row["version"], row["current"]
            yield {**row, "version": _nvidia_number(new) or new, "current": _nvidia_number(present) or present,
                   "windows_version": new, "current_windows_version": present}
        return
    query = {"func": "DriverManualLookup", "pfid": number, "osID": 135 if windows.build >= 22000 else 57, "languageCode": 1033, "beta": 0, "isWHQL": 1,
             "dltype": -1, "dch": 1, "upCRD": 0, "qnf": 0, "sort1": 0, "numberOfResults": 3}
    try:
        answer = json.loads(net.page(f"{_NVIDIA_LOOKUP}?{urllib.parse.urlencode(query)}"), strict=False)
        offers = [{k: urllib.parse.unquote(v) for k, v in entry["downloadInfo"].items() if isinstance(v, str)} for entry in answer["IDS"]]
        success = str(answer["Success"])
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise _Unreadable("nvidia") from exc
    offers = [offer for offer in offers if offer.get("Success") == "1" and offer.get("IsBeta") != "1"]
    if success == "0":  # nothing for this card on this Windows
        return
    if not offers or not all(re.fullmatch(r"\d{3}\.\d\d", offer.get("Version", "")) and offer.get("DownloadURL") for offer in offers):
        raise _Unreadable("nvidia")
    newest = max(offers, key=lambda offer: _number(offer["Version"]))
    present, url = "" if _bare(card) else _nvidia_number(card["version"]), newest["DownloadURL"]
    if (present and _number(newest["Version"]) <= _number(present)) or not _on(url, "nvidia.com") or not url.lower().endswith(".exe"):
        return
    try:
        date = datetime.strptime(newest.get("ReleaseDateTime", ""), "%a %b %d, %Y").strftime("%Y-%m-%d")
    except ValueError:
        date = ""
    about = newest.get("DetailsURL", "")
    row = _row("nvidia", devices, newest["Version"], date, url=url, file_name=_file_name(url), sha256="", how="exe", size=net.size(url),
               page=about if _on(about, "nvidia.com") else "https://www.nvidia.com/Download/index.aspx", maker="NVIDIA",
               match_ids=[_general_id(d) for d in devices], name=_people_name(card["name"]), device_class="Display")
    yield {**row, "current": present, "current_windows_version": card["version"] if present else "",
           "windows_version": _nvidia_windows_form(newest["Version"], card["version"])}


# ---------------------------------------------------------------------------------- what the user sees

_KNOWN_AS = {  # what Windows calls a device before it has a driver
    "": "Thiết bị chưa rõ tên", "unknown device": "Thiết bị chưa rõ tên", "pci device": "Thiết bị trên bo mạch chủ",
    "base system device": "Thiết bị trên bo mạch chủ", "sm bus controller": "Thiết bị trên bo mạch chủ",
    "pci simple communications controller": "Thiết bị trên bo mạch chủ",
    "pci encryption/decryption controller": "Thiết bị trên bo mạch chủ",
    "pci data acquisition and signal processing controller": "Thiết bị trên bo mạch chủ", "ethernet controller": "Card mạng dây",
    "network controller": "Card mạng Wi-Fi", "multimedia audio controller": "Thiết bị âm thanh", "multimedia controller": "Thiết bị âm thanh",
    "audio device on high definition audio bus": "Thiết bị âm thanh", "video controller": "Card đồ họa",
    "video controller (vga compatible)": "Card đồ họa", "3d video controller": "Card đồ họa", "microsoft basic display adapter": "Card đồ họa",
    "universal serial bus (usb) controller": "Bộ điều khiển cổng USB", "bluetooth device": "Thiết bị Bluetooth",
}
_SHORT = {"advanced micro devices": "AMD", "intel": "Intel", "realtek": "Realtek", "nvidia": "NVIDIA", "mediatek": "MediaTek", "qualcomm": "Qualcomm"}


def _people_name(name: str) -> str:
    """Intel(R) PCI Express Root Port #1 - 7AB8  ->  Intel PCI Express Root Port"""
    name = re.sub(r"\((?:R|TM)\)|[®™]", " ", name, flags=re.IGNORECASE)
    name = re.sub(r"\s+-\s+(?:[A-Z]{3,4})?[0-9A-F]{4}\s*$", "", name)
    return " ".join(re.sub(r"\s*#\d+\s*$", "", name).split())


def _device_name(device: Device) -> str:
    name = _people_name(device["name"])
    return _KNOWN_AS.get(name.lower(), name)


def _name_of(devices: list[Device], package: dict[str, Any]) -> str:
    """The most telling name. A device without a driver has none yet, but its package knows it."""
    device, models, ids = devices[0], package["models"], [identifier.lower() for identifier in package["ids"]]
    if not _bare(device):
        return max((_device_name(d) for d in devices), key=len)
    if len(models) == len(ids):  # one name for each id, in the same order
        models = [models[ids.index(_takes(device, ids).lower())]]
    if len(models) == 1 and models[0]:
        return models[0]
    unnamed = _people_name(device["name"]).lower() in _KNOWN_AS
    return f"{_device_name(device)} ({_maker(package['provider'])})" if unnamed else _device_name(device)


def _maker(name: str) -> str:
    for start, short in _SHORT.items():
        if name.lower().startswith(start):
            return short
    ends = r"[\s,]+(?:corporation|corp|inc|ltd|limited|co|company|llc|gmbh|semiconductor|technology|technologies)\b\.?"
    return re.sub(ends, "", name, flags=re.IGNORECASE).strip(" ,.")


def _key(kind: str, version: str, instances: list[str]) -> str:
    """The same devices and the same version give the same key in every search."""
    return f"{kind}-{hashlib.sha1(chr(10).join([version, *sorted(instances)]).encode('utf-8', 'replace')).hexdigest()[:12]}"


def _row(source: str, devices: list[Device], version: str, date: str, **rest: Any) -> dict[str, Any]:
    first = devices[0]
    bare = _bare(first)
    rest["maker"] = _maker(rest["maker"])
    return {
        "count": len(devices),
        "kind": "missing" if _faulty(first) else "update",
        "current": "" if bare else first["version"],
        "current_date": "" if bare or first["date"] < _TRICK else first["date"],
        "version": version,
        "date": "" if date < _TRICK else date,  # Intel's 1968 would only puzzle people
        "source": source,
        "devices": [d["instance_id"] for d in devices],
        **rest,
    }


def _missing_row(devices: list[Device], silent: set[str]) -> dict[str, Any]:
    """`silent` are the devices whose source gave no answer: for them nothing is known yet."""
    first, instances = devices[0], [d["instance_id"] for d in devices]
    return {"key": _key("missing", "", instances), "name": _device_name(first), "problem": first["problem"], "devices": instances,
            "hardware_id": _general_id(first), "asked": silent.isdisjoint(instances)}


# ---------------------------------------------------------------------------------- the search

_REAL_BUSES = {"PCI", "USB", "ACPI", "HDAUDIO", "INTELAUDIO", "SOUNDWIRE", "SD", "PCMCIA", "1394", "DISPLAY", "USBPRINT"}
_LEFT_OUT = {"firmware", "scsiadapter", "hdc"}


@dataclass(eq=False)
class _Group:
    """Devices that are asked about together: those with the same present package, or the same model without a driver."""

    source: str
    devices: list[Device]


def _is_nvidia(device: Device) -> bool:
    return any(re.search(r"VEN_10DE|VID_0955", i, re.IGNORECASE) for i in [device["instance_id"], *device["hardware_ids"]])


def _sort_out(devices: list[Device]) -> tuple[list[_Group], list[Device]]:
    """The groups to ask about, and the devices without a working driver that nobody can be asked about."""
    groups: dict[tuple[str, str], _Group] = {}
    nowhere = []
    for device in devices:
        if device["instance_id"].split("\\")[0].upper() not in _REAL_BUSES or device["problem"] == 22:
            continue
        picture = device["class"].lower() == "display" or any("CC_03" in i.upper() for i in device["compatible_ids"] + device["hardware_ids"])
        if _is_nvidia(device) and not picture:
            continue
        if device["class"].lower() in _LEFT_OUT or not _identifiers(device, True):
            if _faulty(device):
                nowhere.append(device)
            continue
        if not _faulty(device) and device["provider"].lower().startswith("microsoft"):
            continue
        source = "nvidia" if _is_nvidia(device) else "catalog"
        same = _general_id(device) if _bare(device) else device["inf"].lower() + ("*" if _faulty(device) else "")
        if source == "nvidia":
            same += device["name"]
        groups.setdefault((source, same), _Group(source, [])).devices.append(device)
    return sorted(groups.values(), key=lambda group: group.source != "nvidia"), nowhere


def _names(devices: list[Device]) -> str:
    names = list(dict.fromkeys(_device_name(d) for d in devices))
    return ", ".join(names[:3]) + (f" và {len(names) - 3} thiết bị khác" if len(names) > 3 else "")


def _notes(failed: list[tuple[Exception, _Group]], slow: list[_Group], helped: set[str]) -> list[str]:
    """What people should know about the sources that did not answer. `helped` are the devices that have a new driver all the same."""

    def open_ones(group: _Group) -> list[Device]:
        return [device for device in group.devices if device["instance_id"] not in helped]

    notes = []
    for source, site in (("nvidia", "Trang của NVIDIA"), ("catalog", "Trang driver của Microsoft")):
        about: dict[type, list[Device]] = {}
        for problem, group in failed:
            if source == (str(problem) if isinstance(problem, (_NoAnswer, _Unreadable)) else group.source):
                about.setdefault(type(problem) if isinstance(problem, _NoAnswer) else _Unreadable, []).extend(open_ones(group))
        if _Unreadable in about:
            notes.append(f"{site} đã đổi cách trình bày nên app chưa đọc được. Hãy cập nhật app khi có bản mới.")
        if about.get(_NoAnswer):
            notes.append(f"{site} chưa trả lời nên chưa biết có bản mới cho: {_names(about[_NoAnswer])}. Lát nữa bấm Dò lại nhé.")
        if about.get(_Busy):
            notes.append(f"{site} vừa được hỏi quá nhiều nên đang tạm nghỉ, chưa biết có bản mới cho: {_names(about[_Busy])}. "
                         "Đợi vài phút rồi bấm Dò lại nhé.")
    if late := [device for group in slow for device in open_ones(group)]:
        notes.append(f"Mạng đang chậm nên chưa kịp hỏi về: {_names(late)}. Lát nữa bấm Dò lại nhé.")
    return notes


def _find(devices: list[Device], windows: _Windows, stop: Optional[threading.Event] = None, on_log: Optional[Log] = None) -> dict[str, Any]:
    def say(line: str) -> None:
        with contextlib.suppress(Exception):  # the window may be closed already: that is no reason to fail
            if on_log:
                on_log(line)

    groups, nowhere = _sort_out(devices)
    net, waiting = _Net(stop), queue.SimpleQueue()
    news: queue.SimpleQueue[tuple[_Group, Any]] = queue.SimpleQueue()  # rows while they are found, then None or what went wrong
    for group in groups:
        waiting.put(group)

    def work() -> None:
        while not net.over():
            try:
                group = waiting.get_nowait()
            except queue.Empty:
                return
            end: Any = None
            try:
                for row in (_ask_nvidia if group.source == "nvidia" else _ask_catalog)(net, group.devices, windows):
                    news.put((group, row))
            except _Stopped:
                return
            except Exception as exc:  # an odd answer about one device must not end the search for the others
                end = exc
            news.put((group, end))

    if groups:
        say(f"▶ [Bước 4] Đang tìm driver mới cho {sum(len(group.devices) for group in groups)} thiết bị…")
    # Threads of their own, not a pool: Python waits for the threads of a pool when the app is closed
    for _ in range(min(_AT_ONCE, len(groups))):
        threading.Thread(target=work, daemon=True).start()
    updates: dict[str, dict[str, Any]] = {}
    open_groups = list(groups)
    failed: list[tuple[Exception, _Group]] = []
    while open_groups and not net.over():
        try:
            group, row = news.get(timeout=0.1)
        except queue.Empty:
            continue
        if isinstance(row, dict):
            if row["url"] in updates:  # the same package for devices of another group
                whole = updates[row["url"]]
                whole["devices"] += row["devices"]
                whole["match_ids"] += [i for i in row["match_ids"] if i not in whole["match_ids"]]
                whole["count"] = len(whole["devices"])
                whole["kind"] = min(whole["kind"], row["kind"])  # "missing" before "update"
            else:
                updates[row["url"]] = {**row, "match_ids": list(dict.fromkeys(row["match_ids"]))}
                present = f"máy đang dùng {row['current']}" if row["current"] else "thiết bị này chưa có driver"
                say(f"  {row['name']}: có bản {row['version']}, {present}.")
            continue
        open_groups.remove(group)
        if row is not None:
            failed.append((row, group))
    net.close()
    failed.sort(key=lambda pair: groups.index(pair[1]))  # in the order of the devices, not of the answers

    helped = {instance for row in updates.values() for instance in row["devices"]}
    silent = {device["instance_id"] for group in [*open_groups, *(group for _, group in failed)] for device in group.devices}
    lost: dict[str, list[Device]] = {}
    for device in [d for group in groups for d in group.devices] + nowhere:
        if _faulty(device) and device["instance_id"] not in helped:
            lost.setdefault(_general_id(device), []).append(device)
    notes, error = [] if net.stopped() else _notes(failed, open_groups, helped), ""
    if net.stopped():
        error = "Đã dừng tìm driver mới."
    elif groups and len(failed) + len(open_groups) == len(groups) and not updates:
        no_net = all(type(problem) is _NoAnswer for problem, _ in failed)
        error = "Chưa hỏi được trang driver nào. Kiểm tra lại mạng rồi bấm Dò lại nhé." if no_net else " ".join(notes)
    for line in [error] if error else notes:
        say(f"✖ [Bước 4] {line}")
    if not error:
        say(f"✔ [Bước 4] Tìm xong: có {len(updates)} driver mới." if updates else "✔ [Bước 4] Tìm xong: chưa thấy driver nào mới hơn.")
    rows = [{"key": _key(row["source"], row["version"], row["devices"]), **row} for row in updates.values()]
    return {
        "ok": not error,
        "updates": sorted(rows, key=lambda row: (row["kind"] != "missing", row["source"] != "nvidia", row["name"].lower())),
        "missing": [_missing_row(devices, silent) for devices in lost.values()],
        "checked": sum(len(group.devices) for group in groups if group not in open_groups),
        "notes": notes,
        "error": error,
    }


def find_new_drivers(stop: Optional[threading.Event] = None, on_log: Optional[Log] = None) -> dict[str, Any]:
    """Look for newer drivers at NVIDIA and in the Microsoft Update Catalog. Installs and changes nothing.

    ok       False if nothing could be asked at all or the user pressed stop; "error" then says why
    updates  one row for each package; a device without a working driver has kind "missing", all others "update"
    missing  devices without a working driver for which nothing was found
    checked  how many devices were asked about
    notes    sentences about a source that did not answer
    """
    try:
        devices, windows = _scan(), _this_windows()
    except (OSError, AttributeError, ValueError):
        return {"ok": False, "updates": [], "missing": [], "checked": 0, "notes": [],
                "error": "Không đọc được danh sách thiết bị của máy này. Khởi động lại máy rồi thử lại nhé."}
    return _find(devices, windows, stop, on_log)
