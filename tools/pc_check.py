"""Step 4, the view "Kiểm tra máy": what is in this PC, how old and how healthy its disks are, and how fast each drive is.

Everything is asked from Windows itself, without administrator rights, and nothing is changed. Only the speed test writes: one file on
the drive, which Windows deletes by itself as soon as it is closed, also if the app is ended meanwhile.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import re
import struct
import tempfile
import time
import uuid
import winreg
from collections import defaultdict
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_user32 = ctypes.WinDLL("user32")
_kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
_kernel32.CreateFileW.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]
_kernel32.ReadFile.argtypes = _kernel32.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]
_kernel32.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_longlong, ctypes.c_void_p, wintypes.DWORD]
_kernel32.VirtualAlloc.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD]
_kernel32.VirtualAlloc.restype = ctypes.c_void_p
_kernel32.VirtualFree.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD]
_kernel32.GetTickCount64.restype = ctypes.c_uint64

MB = 1 << 20
_NOBODY = wintypes.HANDLE(-1).value


@contextlib.contextmanager
def _opened(path: str, access: int = 0, how: int = 3, flags: int = 0, share: int = 3) -> Iterator[Any]:
    handle = _kernel32.CreateFileW(path, access, share, None, how, flags, None)
    if handle == _NOBODY:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield handle
    finally:
        _kernel32.CloseHandle(handle)


def _ask(handle: Any, code: int, question: bytes = b"", room: int = 4096) -> bytes:
    """The answer of a device, b"" if it does not know this question."""
    answer, length = ctypes.create_string_buffer(room), wintypes.DWORD()
    done = _kernel32.DeviceIoControl(handle, code, question, len(question), answer, room, ctypes.byref(length), None)
    return answer.raw[: length.value] if done else b""


# ===== Into which slot something is plugged =====

_setup, _config = ctypes.WinDLL("setupapi", use_last_error=True), ctypes.WinDLL("cfgmgr32")
_setup.SetupDiGetClassDevsW.restype = ctypes.c_void_p
_setup.SetupDiEnumDeviceInterfaces.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]
_setup.SetupDiGetDeviceInterfaceDetailW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]
_setup.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]


class _Device(ctypes.Structure):  # SP_DEVINFO_DATA and SP_DEVICE_INTERFACE_DATA have the same shape
    _fields_ = [("cb", wintypes.DWORD), ("kind", ctypes.c_ubyte * 16), ("node", wintypes.DWORD), ("rest", ctypes.c_void_p)]


_DISKS, _SCREEN_CARDS = "53f56307-b6bf-11d0-94f2-00a0c91efb8b", "5b45201d-f2f2-4f3b-85bb-30ff1f953599"
_DEVICE, _PCI = "a45c254e-df1c-4efd-8020-67d146a850e0", "3ab22e31-8264-4b4e-9af5-a8d2d8e33e62"


def _plugged(kind: str) -> Iterator[tuple[int, str]]:
    """(node in the tree of devices, path to open it) of everything of this kind."""
    guid = uuid.UUID(kind).bytes_le
    devices = _setup.SetupDiGetClassDevsW(guid, None, None, 0x12)
    try:
        for i in range(64):
            door, device = _Device(cb=ctypes.sizeof(_Device)), _Device(cb=ctypes.sizeof(_Device))
            if not _setup.SetupDiEnumDeviceInterfaces(devices, None, guid, i, ctypes.byref(door)):
                return
            box = ctypes.create_string_buffer(struct.pack("<I", 8), 2048)
            if _setup.SetupDiGetDeviceInterfaceDetailW(devices, ctypes.byref(door), box, 2048, None, ctypes.byref(device)):
                yield device.node, box.raw[4:].decode("utf-16-le", "replace").split("\0")[0]
    finally:
        _setup.SetupDiDestroyDeviceInfoList(devices)


def _property(node: int, group: str, number: int) -> Optional[int]:
    kind, size, box = wintypes.DWORD(), wintypes.DWORD(4), ctypes.create_string_buffer(4)
    key = uuid.UUID(group).bytes_le + struct.pack("<I", number)
    failed = _config.CM_Get_DevNode_PropertyW(wintypes.DWORD(node), key, ctypes.byref(kind), box, ctypes.byref(size), 0)
    return None if failed or kind.value != 7 else int.from_bytes(box.raw, "little")


def _above(node: int) -> Iterator[int]:
    up = wintypes.DWORD()
    while not _config.CM_Get_Parent(ctypes.byref(up), wintypes.DWORD(node), 0):
        node = up.value
        yield node


def _pci_slot(node: int, what: str) -> str:
    """'Khe M.2 nối thẳng CPU · PCIe 4.0 ×4' for a device on PCI Express."""
    chain = []  # (node, bus, device, function), from the device itself up to the processor
    for one in (node, *_above(node)):
        bus, address = _property(one, _DEVICE, 23), _property(one, _DEVICE, 30)
        if bus is None or address is None:
            break
        chain.append((one, bus, address >> 16, address & 0xFFFF))
    if not chain:
        return what
    # Some mainboards say how their slots are called. Many only repeat the names of a sample board (J6B2): those help nobody
    names = {(r[15], r[16] >> 3, r[16] & 7): text(4) for r, text in _firmware().get(9, []) if len(r) >= 17 and re.match(r"(?i)(m\.?2|pci|ssd|nvme)", text(4))}
    name = next((names[place[1:]] for place in chain if place[1:] in names), "")
    bridges = [place for place in chain[1:] if place[1:] != (0, 0, 0)]
    way = ""
    if bridges and not name:
        _, bus, device, _ = bridges[-1]
        maker = str(_value(r"HARDWARE\DESCRIPTION\System\CentralProcessor\0", "VendorIdentifier") or "")
        if maker == "GenuineIntel" and bus == 0:
            way = "nối thẳng CPU" if device in (1, 6) else "qua chipset" if device >= 26 else ""
        elif maker == "AuthenticAMD":  # the chipset stands in between as a row of bridges
            way = "nối thẳng CPU" if len(bridges) == 1 else "qua chipset"
    speed, lanes = _property(node, _PCI, 11), _property(node, _PCI, 10)  # the present speed says little: a resting card slows down
    now = _property(node, _PCI, 9)
    if speed and now and what == "Khe M.2":
        speed = now
    return " · ".join(filter(None, [name or f"{what} {way}".strip(), f"PCIe {speed}.0 ×{lanes}" if speed and lanes else ""]))


def _disk_slots() -> dict[int, str]:
    """Number of the disk -> where it is plugged in."""
    out: dict[int, str] = {}
    for node, path in _plugged(_DISKS):
        with contextlib.suppress(OSError), _opened(path) as handle:
            who, place, about = _ask(handle, 0x2D1080), _ask(handle, 0x41018), _ask(handle, _PROPERTY, struct.pack("<3I", 0, 0, 0))
            if len(who) < 8 or len(about) < 32:
                continue
            number, bus = struct.unpack_from("<I", who, 4)[0], struct.unpack_from("<I", about, 28)[0]
            if bus == 17:
                out[number] = _pci_slot(next(_above(node), node), "Khe M.2")
            elif bus in (3, 11) and len(place) >= 8:
                out[number] = f"Cổng SATA thứ {place[5] + 1}"
            elif bus == 7:
                out[number] = "Cổng USB"
    return out


# ===== Disks =====

_PROPERTY = 0x2D1400  # IOCTL_STORAGE_QUERY_PROPERTY
_BUS = {1: "SCSI", 3: "ATA", 7: "USB", 8: "RAID", 10: "SAS", 11: "SATA", 12: "Thẻ SD", 13: "Thẻ MMC", 14: "Ổ ảo", 15: "Ổ ảo", 16: "Storage Spaces", 17: "NVMe", 19: "UFS"}


def _from_protocol(handle: Any, protocol: int, kind: int, value: int, size: int) -> bytes:
    question = struct.pack("<2I10I", 50, 0, protocol, kind, value, 0, 40, size, 0, 0, 0, 0) + bytes(size)
    return _ask(handle, _PROPERTY, question, len(question))[48:]


def _nvme(handle: Any) -> dict[str, Any]:
    log = _from_protocol(handle, 3, 2, 2, 512)
    if len(log) < 512 or not any(log[:200]):
        return {}
    number = lambda at: int.from_bytes(log[at : at + 16], "little")
    return {
        "hours": number(128), "starts": number(112), "cut": number(144), "errors": number(160),
        "read": number(32) * 512_000, "written": number(48) * 512_000,
        "heat": int.from_bytes(log[1:3], "little") - 273, "left": max(0, 100 - log[5]),
        "alarm": bool(log[0]) or log[3] < log[4],
    }


def _smart(handle: Any, spins: bool, name: str) -> dict[str, Any]:
    """The table that SATA disks keep about themselves: number, value (100 = as new) and a count for each entry."""
    said = _ask(handle, 0x2D1100, room=516)  # IOCTL_STORAGE_PREDICT_FAILURE
    rows = {said[at]: (said[at + 3], int.from_bytes(said[at + 5 : at + 11], "little")) for at in range(6, 6 + 30 * 12, 12) if len(said) >= 516 and said[at]}
    if not rows:
        return {}
    count = lambda *numbers: next((rows[n][1] & 0xFFFFFFFF for n in numbers if n in rows), None)
    out: dict[str, Any] = {
        "hours": count(9), "starts": count(12), "cut": count(192) if spins else count(174), "heat": (count(194, 190) or 0) & 0xFF or None,
        "lost": count(5) or 0, "weak": max(count(197) or 0, count(198) or 0), "errors": count(187) or 0, "alarm": any(said[:4]),
    }
    if not spins:  # how much life a SATA SSD has left stands under another number with every maker
        out["left"] = next((rows[n][0] for n in (231, 202, 177, 233, 169, 173) if n in rows and rows[n][0] <= 100), None)
    if 241 in rows and name.upper().startswith(("SAMSUNG", "ST", "WDC", "WD ")):  # the others count in units of their own
        out["written"] = (rows[241][1]) * 512
    return out


def _verdict(disk: dict[str, Any]) -> tuple[str, str]:
    """('ok' | 'warn' | 'bad' | '', what the user should know)."""
    if "hours" not in disk:
        return "", "Ổ này không cho đọc số liệu sức khỏe."
    copy = "Chép dữ liệu quan trọng sang ổ khác ngay."
    if disk.get("alarm"):
        return "bad", f"Ổ tự báo sắp hỏng. {copy}"
    if disk.get("weak"):
        return "bad", f"Có {disk['weak']:,} chỗ trên đĩa đọc không được. {copy}".replace(",", ".")
    if disk.get("left") is not None and disk["left"] <= 5:
        return "bad", f"SSD gần hết độ bền. {copy}"
    if disk.get("lost"):
        return "warn", f"Đã có {disk['lost']:,} chỗ hỏng được thay bằng chỗ dự phòng. Nên có bản sao dữ liệu.".replace(",", ".")
    if disk.get("errors"):
        return "warn", f"Đã có {disk['errors']:,} lần đọc lỗi. Nên có bản sao dữ liệu.".replace(",", ".")
    if disk.get("left") is not None and disk["left"] <= 20:
        return "warn", "SSD đã mòn nhiều, tính dần chuyện thay ổ."
    if (disk.get("heat") or 0) >= (55 if disk["spins"] else 70):
        return "warn", "Ổ đang nóng. Kiểm tra quạt và chỗ thoát gió."
    return "ok", ""


_HDD_LASTS = 5 * 8760  # hours: a usual figure for hard disks, which unlike SSDs do not count how worn they are


def _remains(disk: dict[str, Any]) -> Optional[float]:
    """How many more hours the disk can be expected to run, if it goes on being used as up to now. None: it cannot be said."""
    hours, left = disk.get("hours"), disk.get("left")
    if hours is None or disk["state"] == "bad":
        return None
    if disk["spins"]:
        return max(0, _HDD_LASTS - hours)
    if left is None:
        return None
    return hours * left / (100 - left) if left < 100 and hours >= 200 else 10 * 8760


def _disk(number: int) -> Optional[dict[str, Any]]:
    try:
        opened = _opened(rf"\\.\PhysicalDrive{number}")
        with opened as handle:
            about = _ask(handle, _PROPERTY, struct.pack("<3I", 0, 0, 0))
            if len(about) < 32:
                return None
            word = lambda at: about[at:].split(b"\0")[0].decode("ascii", "replace").strip() if at else ""
            maker, model = (word(at) for at in struct.unpack_from("<2I", about, 12))
            bus = struct.unpack_from("<I", about, 28)[0]
            seek, shape = _ask(handle, _PROPERTY, struct.pack("<3I", 7, 0, 0)), _ask(handle, 0x700A0)
            disk: dict[str, Any] = {
                "number": number, "name": " ".join([maker, model]).strip() or f"Ổ {number}", "bus": _BUS.get(bus, ""),
                "size": struct.unpack_from("<Q", shape, 24)[0] if len(shape) >= 32 else 0,
                "spins": bus in (3, 7, 10, 11) and len(seek) >= 9 and bool(seek[8]), "turns": 0,
            }
            if bus == 17:
                disk |= _nvme(handle)
            else:
                disk |= _smart(handle, disk["spins"], disk["name"])
                card = _from_protocol(handle, 2, 1, 0, 512)
                if len(card) >= 512:
                    words = struct.unpack("<256H", card[:512])
                    speed = {1: "1,5", 2: "3", 3: "6"}.get(words[77] >> 1 & 7)
                    disk["bus"] += f" {speed} Gb/s" if speed else ""
                    disk["turns"] = words[217] if 1025 <= words[217] < 0xFFFF else 0
    except OSError:
        return None
    disk["state"], disk["note"] = _verdict(disk)
    disk["remains"] = _remains(disk)
    return disk


def _volumes() -> list[dict[str, Any]]:
    """Every drive letter, also of sticks and of drives on the network."""
    found, letters = [], _kernel32.GetLogicalDrives()
    for i in range(26):
        root = f"{chr(65 + i)}:\\"
        kind = _kernel32.GetDriveTypeW(root) if letters >> i & 1 else 0
        if kind not in (2, 3, 4, 6):  # stick, disk, network, RAM
            continue
        label, system = ctypes.create_unicode_buffer(261), ctypes.create_unicode_buffer(261)
        free, total = ctypes.c_uint64(), ctypes.c_uint64()
        if not _kernel32.GetDiskFreeSpaceExW(root, None, ctypes.byref(total), ctypes.byref(free)):
            continue  # a card reader without a card, a drive on the network that is away
        _kernel32.GetVolumeInformationW(root, label, 261, None, None, None, system, 261)
        disks: list[int] = []
        if kind != 4:
            with contextlib.suppress(OSError), _opened(rf"\\.\{root[:2]}") as handle:
                extents = _ask(handle, 0x560000)
                disks = [struct.unpack_from("<I", extents, 8 + 24 * n)[0] for n in range(struct.unpack_from("<I", extents)[0])] if len(extents) >= 32 else []
        found.append({"root": root, "label": label.value, "system": system.value, "size": total.value, "free": free.value, "net": kind == 4, "disks": disks})
    return found


def look_at_disks() -> dict[str, Any]:
    """The disks with the drives on them, and the drives that lie on none of them (network, virtual)."""
    disks = [disk for number in range(32) if (disk := _disk(number))]
    volumes, slots = _volumes(), _disk_slots()
    for disk in disks:
        disk["slot"] = slots.get(disk["number"], "")
        disk["volumes"] = [v for v in volumes if disk["number"] in v["disks"]]
    known = {disk["number"] for disk in disks}
    return {"disks": disks, "others": [v for v in volumes if not known & set(v["disks"])]}


# ===== How fast a drive is =====

_TEST, _BLOCK, _SECONDS = 1024 * MB, 8 * MB, 4.0  # at most so much, in pieces of this size, for at most so long each way


def measure(root: str, stopped: Callable[[], bool], tell: Callable[[str, float], None]) -> dict[str, float]:
    """Write a file, read it back, then read small pieces here and there: MB a second each. The memory of Windows is passed by."""
    folder = tempfile.gettempdir() if Path(tempfile.gettempdir()).drive.upper() == root[:2].upper() else root
    free = ctypes.c_uint64()
    _kernel32.GetDiskFreeSpaceExW(root, ctypes.byref(free), None, None)
    size = min(_TEST, (free.value - 512 * MB) // _BLOCK * _BLOCK) if free.value > 512 * MB else 0
    if size < 64 * MB:
        raise RuntimeError("ổ gần đầy, cần trống ít nhất 600 MB để đo")
    memory = _kernel32.VirtualAlloc(None, _BLOCK, 0x3000, 4)  # such reads and writes need memory that begins at a page
    if not memory:
        raise RuntimeError("máy đang thiếu RAM")
    count = wintypes.DWORD()

    def run(work: Callable[..., int], handle: Any, piece: int, places: Iterator[int], name: str, seconds: float) -> tuple[int, float]:
        done, begun = 0, time.perf_counter()
        for at in places:
            if stopped():
                raise InterruptedError
            _kernel32.SetFilePointerEx(handle, at, None, 0)
            if not work(handle, memory, piece, ctypes.byref(count), None) or count.value != piece:
                raise ctypes.WinError(ctypes.get_last_error() or 1117)
            done += piece
            gone = time.perf_counter() - begun
            tell(name, min(1.0, max(gone / seconds, done / size)))
            if gone > seconds:
                break
        return done, done / MB / max(1e-6, time.perf_counter() - begun)

    try:
        ctypes.memmove(memory, os.urandom(_BLOCK), _BLOCK)  # some disks squeeze zeros together and would look too fast
        name = os.path.join(folder, f"TrumCuoi_do_{os.getpid()}.tmp")
        with _opened(name, 0xC0000000, 1, 0x20000000 | 0x80000000 | 0x04000000, 7) as handle:  # past the memory of Windows, really written, gone when closed
            _kernel32.SetFilePointerEx(handle, size, None, 0)
            _kernel32.SetEndOfFile(wintypes.HANDLE(handle))  # the room is set aside before the clock runs
            written, write = run(_kernel32.WriteFile, handle, _BLOCK, iter(range(0, size, _BLOCK)), "ghi", _SECONDS)
            _, read = run(_kernel32.ReadFile, handle, _BLOCK, iter(range(0, written, _BLOCK)), "đọc", _SECONDS)
            spots = (int.from_bytes(os.urandom(6), "little") % (written // 4096) * 4096 for _ in range(1 << 30))
            _, small = run(_kernel32.ReadFile, handle, 4096, spots, "đọc file nhỏ", 1.0)
        return {"write": write, "read": read, "small": small}
    except InterruptedError:
        raise
    except OSError as exc:
        code = getattr(exc, "winerror", 0)
        raise RuntimeError({5: "Windows không cho ghi vào ổ này", 19: "ổ đang khóa ghi", 112: "ổ đã đầy", 21: "ổ không trả lời"}.get(code, f"ổ báo lỗi {code}")) from exc
    finally:
        _kernel32.VirtualFree(memory, 0, 0x8000)


# ===== The rest of the PC =====


def _value(path: str, name: str, hive: int = winreg.HKEY_LOCAL_MACHINE) -> Any:
    try:
        with winreg.OpenKey(hive, path) as key:
            return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return None


def _subkeys(path: str) -> list[str]:
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
            return [winreg.EnumKey(key, i) for i in range(winreg.QueryInfoKey(key)[0])]
    except OSError:
        return []


def _firmware() -> dict[int, list[tuple[bytes, Callable[[int], str]]]]:
    """What the mainboard says about itself (SMBIOS): kind -> [(record, text of the field at this place)]."""
    provider = 0x52534D42  # "RSMB"
    size = _kernel32.GetSystemFirmwareTable(provider, 0, None, 0)
    box = ctypes.create_string_buffer(size or 1)
    _kernel32.GetSystemFirmwareTable(provider, 0, box, size)
    data, at = box.raw[8:], 0
    found: dict[int, list[tuple[bytes, Callable[[int], str]]]] = defaultdict(list)
    while at + 4 <= len(data) and data[at] != 127:
        record = data[at : at + data[at + 1]]
        end = data.find(b"\0\0", at + data[at + 1])
        if end < 0 or len(record) < 4:
            break
        words = data[at + data[at + 1] : end].split(b"\0")

        def text(place: int, record: bytes = record, words: list[bytes] = words) -> str:
            n = record[place] if place < len(record) else 0
            said = words[n - 1].decode("utf-8", "replace").strip() if 0 < n <= len(words) else ""
            return "" if said.lower() in ("default string", "to be filled by o.e.m.", "not specified", "unknown", "none", "n/a", "system product name", "system manufacturer") else said

        found[data[at]].append((record, text))
        at = end + 2
    return found


_MEMORY = {0x18: "DDR3", 0x1A: "DDR4", 0x1B: "LPDDR", 0x1C: "LPDDR2", 0x1D: "LPDDR3", 0x1E: "LPDDR4", 0x22: "DDR5", 0x23: "LPDDR5"}


def _sticks(records: list[tuple[bytes, Callable[[int], str]]]) -> tuple[list[dict[str, Any]], list[str]]:
    """The memory sticks, and the names of the empty slots."""
    sticks, empty = [], []
    for record, text in records:
        number = lambda at, size=2: int.from_bytes(record[at : at + size], "little") if at + size <= len(record) else 0
        size = number(12)
        slot = re.sub(r"(?i)^controller\d+-", "", text(16))
        if not size or size == 0xFFFF:
            empty.append(slot)
            continue
        size = number(28, 4) << 20 if size == 0x7FFF else (size & 0x7FFF) << (10 if size & 0x8000 else 20)
        rated, now = number(21), number(32) or number(21)
        sticks.append({"slot": slot, "size": size, "kind": _MEMORY.get(record[18], ""), "rated": rated, "now": now, "maker": text(23), "part": text(26)})
    return sticks, empty


def _date(text: str) -> str:
    """'06/25/2025' (as mainboards write it) or '6-25-2025' (as drivers do) -> '25/06/2025'"""
    with contextlib.suppress(ValueError):
        month, day, year = (int(part) for part in text.replace("-", "/").split("/"))
        return f"{day:02}/{month:02}/{year}"
    return text


class _Display(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("name", wintypes.WCHAR * 32), ("text", wintypes.WCHAR * 128), ("flags", wintypes.DWORD), ("id", wintypes.WCHAR * 128), ("key", wintypes.WCHAR * 128)]


class _Mode(ctypes.Structure):
    _fields_ = [("name", wintypes.WCHAR * 32), ("version", wintypes.WORD * 2), ("size", wintypes.WORD), ("extra", wintypes.WORD), ("fields", wintypes.DWORD), ("place", ctypes.c_byte * 16),
                ("print", ctypes.c_short * 5), ("form", wintypes.WCHAR * 32), ("log", wintypes.WORD), ("bits", wintypes.DWORD), ("width", wintypes.DWORD), ("height", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("hertz", wintypes.DWORD), ("rest", wintypes.DWORD * 8)]


def _displays(name: Optional[str]) -> Iterator[_Display]:
    for i in range(32):
        found = _Display(cb=ctypes.sizeof(_Display))
        if not _user32.EnumDisplayDevicesW(name, i, ctypes.byref(found), 0):
            return
        yield found


def _screens_and_cards() -> tuple[list[str], list[str]]:
    cards, screens = [], []
    for card in _displays(None):
        if card.text and card.text not in cards and card.id.upper().startswith("PCI\\"):
            cards.append(card.text)
        if not card.flags & 1:  # no part of the desktop
            continue
        mode = _Mode(size=ctypes.sizeof(_Mode))
        if not _user32.EnumDisplaySettingsW(card.name, -1, ctypes.byref(mode)):
            continue
        screen = next(iter(_displays(card.name)), None)
        name, inches = "", 0.0
        kind = screen.id.split("\\")[1] if screen and screen.id.count("\\") >= 2 else ""
        driver = screen.id.split("\\", 2)[2] if kind else ""
        base = rf"SYSTEM\CurrentControlSet\Enum\DISPLAY\{kind}"
        for one in _subkeys(base) if kind else []:
            card_of = _value(rf"{base}\{one}\Device Parameters", "EDID")  # the screen's own description
            if card_of and len(card_of) >= 128 and _value(rf"{base}\{one}", "Driver") == driver:
                inches = (card_of[21] ** 2 + card_of[22] ** 2) ** 0.5 / 2.54
                name = next((card_of[at + 5 : at + 18].split(b"\n")[0].decode("ascii", "replace").strip() for at in range(54, 126, 18) if card_of[at : at + 4] == b"\0\0\0\xfc"), "")
                break
        size = f"{inches:.0f} inch" if inches > 5 else ""
        screens.append(" · ".join(filter(None, [name or "Màn hình", size, f"{mode.width}×{mode.height}", f"{mode.hertz} Hz"])))
    return cards, screens


def _cards(names: list[str]) -> list[str]:
    base, out = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}", []
    for name in names:
        for one in _subkeys(base):
            path = rf"{base}\{one}"
            if one.isdigit() and _value(path, "DriverDesc") == name:
                memory = _value(path, "HardwareInformation.qwMemorySize") or 0
                version = str(_value(path, "DriverVersion") or "")
                if "nvidia" in name.lower():  # its own number is in the last five digits: 32.0.16.2147 -> 621.47
                    digits = version.replace(".", "")[-5:]
                    version = f"{digits[:3]}.{digits[3:]}"
                room = f"{memory / 1024**3:.0f} GB" if isinstance(memory, int) and memory >= 1 << 29 else ""
                out.append(" · ".join(filter(None, [name, room, f"driver {version}" if version else "", _date(str(_value(path, "DriverDate") or ""))])))
                break
        else:
            out.append(name)
    return out


class _Adapter(ctypes.Structure):
    pass


_Adapter._fields_ = [
    ("length", wintypes.ULONG), ("index", wintypes.DWORD), ("next", ctypes.POINTER(_Adapter)), ("name", ctypes.c_char_p), ("unicast", ctypes.c_void_p), ("anycast", ctypes.c_void_p),
    ("multicast", ctypes.c_void_p), ("dns", ctypes.c_void_p), ("suffix", wintypes.LPWSTR), ("about", wintypes.LPWSTR), ("friendly", wintypes.LPWSTR), ("mac", ctypes.c_byte * 8),
    ("mac_length", wintypes.DWORD), ("flags", wintypes.DWORD), ("mtu", wintypes.DWORD), ("kind", wintypes.DWORD), ("state", ctypes.c_int), ("index6", wintypes.DWORD),
    ("zones", wintypes.DWORD * 16), ("prefix", ctypes.c_void_p), ("up", ctypes.c_uint64), ("down", ctypes.c_uint64),
]


def _networks() -> list[str]:
    base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e972-e325-11ce-bfc1-08002be10318}"
    real = {_value(rf"{base}\{one}", "NetCfgInstanceId") for one in _subkeys(base) if one.isdigit() and (_value(rf"{base}\{one}", "Characteristics") or 0) & 4}  # a device, not a program
    size = wintypes.ULONG(64 << 10)
    ask = ctypes.WinDLL("iphlpapi").GetAdaptersAddresses
    for _ in range(3):
        box = ctypes.create_string_buffer(size.value)
        code = ask(0, 0xE, None, box, ctypes.byref(size))
        if code != 111:  # 111: more room is needed
            break
    out, one = [], ctypes.cast(box, ctypes.POINTER(_Adapter)) if code == 0 else None
    while one:
        card = one.contents
        if card.name.decode() in real and card.kind in (6, 71):
            speed = card.down / 1e6
            state = "chưa nối" if card.state != 1 else f"{speed / 1000:g} Gb/s".replace(".", ",") if speed >= 1000 else f"{speed:.0f} Mb/s"
            out.append((card.state != 1, f"{card.about} · {'Wi-Fi' if card.kind == 71 else 'dây mạng'} · {state}"))
        one = card.next
    return [text for _, text in sorted(out)]


def _tpm() -> str:
    with contextlib.suppress(OSError, AttributeError):
        info = (wintypes.DWORD * 4)()
        if ctypes.WinDLL("tbs").Tbsi_GetDeviceInfo(16, info) == 0:
            return {1: "TPM 1.2", 2: "TPM 2.0"}.get(info[1], "TPM")
        return "không có TPM"
    return ""


def _span(seconds: float) -> str:
    minutes = int(seconds // 60)
    days, hours = minutes // 1440, minutes // 60 % 24
    return f"{days} ngày {hours} giờ" if days else f"{hours} giờ {minutes % 60} phút"


def look_at_machine() -> list[dict[str, Any]]:
    """[{name, lines}] for the page: every part of the PC with what is worth knowing about it."""
    table = _firmware()
    first = lambda kind: (table.get(kind) or [(b"", lambda _: "")])[0]
    number = lambda record, at, size=2: int.from_bytes(record[at : at + size], "little") if at + size <= len(record) else 0
    out: list[dict[str, Any]] = []

    def part(name: str, *lines: str) -> None:
        told = [line for line in lines if line]
        if told:
            out.append({"name": name, "lines": told})

    now = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
    build = str(_value(now, "CurrentBuild") or "")
    windows = str(_value(now, "ProductName") or "Windows")
    if build.isdigit() and int(build) >= 22000:
        windows = windows.replace("Windows 10", "Windows 11")
    installed = _value(now, "InstallDate")
    part("Windows", f"{windows} {_value(now, 'DisplayVersion') or ''}".strip() + f" · bản {build}.{_value(now, 'UBR') or 0}",
         f"Cài ngày {datetime.fromtimestamp(installed):%d/%m/%Y}" if installed else "", f"Đang chạy liên tục {_span(_kernel32.GetTickCount64() / 1000)}")

    _, made = first(1)
    laptop = (first(3)[0][5:6] or b"\0")[0] & 0x7F in (8, 9, 10, 14, 30, 31, 32)
    _, board = first(2)
    mainboard = " ".join(filter(None, [board(4), board(5)]))
    if made(5) not in mainboard:  # a PC that was put together has no name of its own
        part("Laptop" if laptop else "Máy", f"{made(4)} {made(5)}".strip())

    chip, chip_text = first(4)
    cores, threads = (number(chip, 42) or chip[35], number(chip, 46) or chip[37]) if len(chip) >= 48 else (chip[35], chip[37]) if len(chip) >= 38 else (0, os.cpu_count() or 0)
    cpu = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
    name = str(_value(cpu, "ProcessorNameString") or chip_text(16)).replace("(R)", "").replace("(TM)", "")
    base = (_value(cpu, "~MHz") or 0) / 1000
    part("Bộ xử lý", " ".join(name.split()), " · ".join(filter(None, [f"{cores} nhân" if cores else "", f"{threads} luồng", f"xung gốc {base:.1f} GHz".replace(".", ",") if base else ""])))

    sticks, empty = _sticks(table.get(17, []))
    if sticks:
        kinds = " + ".join(dict.fromkeys(s["kind"] for s in sticks if s["kind"]))
        slow = any(s["now"] < s["rated"] for s in sticks)
        part("RAM", f"{sum(s['size'] for s in sticks) / 1024**3:.0f} GB {kinds} · cắm {len(sticks)}/{len(sticks) + len(empty)} khe",
             *(" · ".join(filter(None, [s["slot"], f"{s['size'] / 1024**3:.0f} GB", f"{s['now']} MT/s" if s["now"] else "", " ".join(filter(None, [s["maker"], s["part"]]))])) for s in sticks),
             f"Khe còn trống: {', '.join(empty)}" if any(empty) else "",
             f"RAM đang chạy chậm hơn mức của nó ({min(s['now'] for s in sticks)}/{max(s['rated'] for s in sticks)} MT/s). Bật XMP/EXPO trong BIOS để chạy đủ tốc độ." if slow else "")

    names, screens = _screens_and_cards()
    cards = _cards(names)
    part("Card đồ họa", *cards, *(_pci_slot(node, "Khe PCIe") for node, _ in _plugged(_SCREEN_CARDS) if len(cards) == 1 and _property(node, _PCI, 10)))
    part("Màn hình", *screens)
    part("Bo mạch chủ", mainboard)
    _, bios = first(0)
    secure = _value(r"SYSTEM\CurrentControlSet\Control\SecureBoot\State", "UEFISecureBootEnabled")
    part("BIOS", " · ".join(filter(None, [bios(5), _date(bios(8))])), " · ".join(filter(None, ["" if secure is None else f"Secure Boot {'bật' if secure else 'tắt'}", _tpm()])))
    part("Mạng", *_networks())
    return out
