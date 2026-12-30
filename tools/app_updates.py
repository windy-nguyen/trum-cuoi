"""Step 4: newer versions of installed programs (through Microsoft's winget) and of the app's own video downloader. The app itself is renewed in core/self_update.py.

winget has no answer made for programs, only a table in the language of Windows. So the table is read by where
its columns stand, never by what its headings say. Nothing here asks for administrator rights: an installer
that needs them brings up Windows' question itself.
"""

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import json
import os
import queue
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.request
import uuid
from ctypes import wintypes
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlsplit

try:
    from tools.elevated import CREATE_NO_WINDOW, REFUSED
except ImportError:
    from elevated import CREATE_NO_WINDOW, REFUSED

_NO_WINGET = "Máy này chưa có công cụ cài phần mềm của Microsoft. Mở Microsoft Store, cài “App Installer” rồi mở lại app."
_LIST_LIMIT = 120.0  # seconds: 11 are usual, the first time winget fetches its list
_FINISH_LIMIT = 180.0  # how long a maker's installer may go on after the user pressed stop


def _stopped(stop: Optional[threading.Event]) -> bool:
    return stop is not None and stop.is_set()


# ----- What the user should know before an update -----

_LEAVE_GAME = "Thoát game và phần mềm này trước."
_AFTER_EXPORT = "Đợi app xuất video xong rồi hãy cập nhật."
_SELF_UPDATING = "Thường tự cập nhật, không cần vội."

# The beginning of the id counts: 'Gyan.FFmpeg' is also 'Gyan.FFmpeg.Essentials'
_NOTES: tuple[tuple[str, str], ...] = (
    ("Python.Python.3.10", "Đợi Bước 5, 7 và 8 chạy xong rồi hãy cập nhật."),
    ("Gyan.FFmpeg", _AFTER_EXPORT),
    ("BtbN.FFmpeg", _AFTER_EXPORT),
    ("yt-dlp.FFmpeg", _AFTER_EXPORT),
    ("BlenderFoundation.Blender", "Lưu file đang làm và đóng Blender trước."),
    ("OBSProject.OBSStudio", "Đóng OBS trước, đừng cập nhật lúc đang quay."),
    ("Git.Git", "Đóng Git Bash trước."),
    ("Microsoft.VCRedist.", "Có thể cần khởi động lại máy."),
    ("FACEITLTD.", _LEAVE_GAME),
    ("RiotGames.", _LEAVE_GAME),
    ("RockstarGames.", _LEAVE_GAME),
    ("Guru3D.", _LEAVE_GAME),
    ("Nvidia.GeForceExperience", _LEAVE_GAME),
)


def app_note(pkg_id: str) -> str:
    """A caution for the few programs whose update can get in the user's way, "" for all others."""
    pkg_id = (pkg_id or "").lower()
    return next((note for start, note in _NOTES if pkg_id.startswith(start.lower())), "")


# ----- The list of newer versions -----

_ESCAPES = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")  # colours, and progress for the terminal
# Two or more parts with dots between them, or an id of the Microsoft Store. The … is where winget cut off an id that was too long
_PART = r"[^\s.\\/:*?\"<>|…\x00-\x1f]+"
_PACKAGE_ID = re.compile(rf"(?!-){_PART}(?:\.{_PART})+|[0-9A-Z]{{12,16}}")
_SOURCE_FAILED = re.compile(r"\b(?:winget|msstore)\W*$")  # 'Failed in attempting to update the source: winget', in any language
_EXPLICIT = re.compile(r"expl[ií]cit|explizit|esplicit|明示|명시|явн|显式|明確", re.IGNORECASE)
_BITS = r"(?:x64|x86|x86_64|amd64|arm64|win64|win32|64[- ]?bit|32[- ]?bit)\b"
# A row by its words alone: name, id, installed version, newer version, source
_ROW = re.compile(r"(\S.*?)\s+(\S+)\s+((?:[<>] )?\S+)\s+(\S*\d\S*)(?:\s+([^\s\d]\S*))?")


def _screen_lines(text: str) -> list[str]:
    """The lines as a console would show them: older versions of winget turn a little wheel (\\r, \\b) in front of the table."""
    lines: list[str] = []
    for raw in _ESCAPES.sub("", text).replace("\r\n", "\n").split("\n"):
        shown: list[str] = []
        at = 0
        for char in raw:
            if char == "\r":
                at = 0
            elif char == "\b":
                at = max(0, at - 1)
            elif char >= " " and char != "\ufeff":
                shown[at : at + 1] = [char]
                at += 1
        lines.append("".join(shown).rstrip())
    return lines


def _places(line: str) -> list[str]:
    """One entry for each place on the screen: a Chinese, Japanese or Korean letter takes two, an accent on a letter none."""
    places: list[str] = []
    for char in line:
        if places and unicodedata.category(char) in ("Mn", "Me", "Cf"):
            places[-1] += char
        else:
            places.append(char)
            if unicodedata.east_asian_width(char) in "WF":
                places.append("")
    return places


def _is_row(cells: list[str]) -> bool:
    """A real row has an id, which no sentence below the table has at that place. A cut off id cannot be used, so it is none."""
    name, pkg_id, current, version, source = cells
    return bool(
        name and current and re.search(r"\d", version) and not re.match(r"[<>v]?\s*\d", source)
        and _PACKAGE_ID.fullmatch(pkg_id) and re.search(r"[^\W\d_]", pkg_id)  # without a letter it is a version
    )


def _begins(row: list[str], at: int) -> bool:
    return len(row) > at and row[at].strip() != "" and row[at - 1] == " "


def _read_table(head: str, lines: list[str]) -> list[list[str]]:
    """[name, id, installed version, newer version, source] of each row."""
    rows = [(line, _places(line)) for line in lines if line]
    heads = _places(head)
    fit = {at: sum(_begins(row, at) for _, row in rows) for at in range(1, len(heads)) if _begins(heads, at)}
    # A heading may hold a space itself ('사용 가능'): where most rows do not begin a cell, there is no column
    starts = [at for at, count in fit.items() if count * 2 > max(fit.values())]
    layouts = [starts[-count:] for count in (4, 3) if len(starts) >= count]  # with and without the column of the source

    found: list[list[str]] = []
    for line, row in rows:
        tries = [
            ["".join(row[a:b]).strip() for a, b in zip([0, *cuts], [*cuts, None])]
            for cuts in layouts
            if all(_begins(row, at) for at in cuts)
        ]
        by_words = _ROW.fullmatch(line)  # for a row that is out of line: winget measures some signs differently
        if by_words:
            tries.append([cell or "" for cell in by_words.groups()])
        cells = next((cells for cells in ([*cells, ""][:5] for cells in tries) if _is_row(cells)), None)
        if cells:
            found.append(cells)
    return found


def _numbers(version: str) -> Optional[tuple[int, ...]]:
    """'v1.2.0' -> (1, 2). None for a version with letters in it, which cannot be compared for sure."""
    if not re.fullmatch(r"v?\d+(?:[.-]\d+)*", version, re.IGNORECASE):
        return None
    numbers = [int(number) for number in re.findall(r"\d+", version)]
    while numbers and not numbers[-1]:
        numbers.pop()
    return tuple(numbers)


def _is_newer(version: str, current: str) -> bool:
    """winget also lists programs that only write the same version differently ('1.2' and '1.2.0'). In doubt it is believed."""
    known = current.lstrip("<> ")
    if known.lower() == "unknown":  # nothing to compare with, and winget refuses to update these
        return False
    new, old = _numbers(version), _numbers(known)
    if new is None or old is None:
        return version.lower() != known.lower()
    return new >= old if current.startswith("<") else new > old  # '< 3.10.8': older than the oldest that winget knows


def _plain_name(name: str, pkg_id: str, current: str) -> str:
    """The name without version and kind of Windows: '7-Zip 26.02 (x64)' -> '7-Zip'.

    What tells two packages of one maker apart stays, and that is what the id also says: 'Python.Python.3.10', '….2015+.x64'.
    """
    short = name
    if name.endswith("…"):  # older versions of winget cut long names
        short = re.sub(r"\s*\([^()]*…$|\s+[-–]\s+[\d.]*…$", "", name)
    short = re.sub(rf"\s*\({_BITS}[^()]*\)|\s+{_BITS}$", "", short, flags=re.IGNORECASE)

    known = current.lstrip("<> ")
    series = re.search(r"\.(\d+(?:\.\d+)*)(?=\.|$)", pkg_id)
    keep = series[1] if series and f"{known}.".startswith(f"{series[1]}.") else ""
    all_words, words = short.split(), []
    for word in all_words:
        number = re.match(r"v?(\d+(?:\.\d+)+)", word, re.IGNORECASE)
        same = number and (f"{known}.".startswith(f"{number[1]}.") or f"{number[1]}.".startswith(f"{known}."))
        if not (word == known or same or (number and word is all_words[-1])):
            words.append(word)
            continue
        while words and words[-1].lower().strip(".:") in ("-", "–", "v", "ver", "version", "release", ""):
            words.pop()
        if keep and keep not in words:
            words.append(keep)
    short = " ".join(words).strip(" -–") or name

    kind = re.search(r"[._-](x64|x86|arm64)$", pkg_id, re.IGNORECASE)
    return f"{short} ({kind[1]})" if kind and kind[1].lower() not in short.lower() else short


def _read_upgrades(text: str) -> tuple[list[dict], bool, bool]:
    """(programs, is there a table that could not be read, could winget not refresh its list) from what winget printed."""
    lines = _screen_lines(text)
    rules = [at for at, line in enumerate(lines) if at and re.fullmatch(r"-{5,}", line.strip())]
    old_list = any(_SOURCE_FAILED.search(line) for line in lines[: rules[0] - 1 if rules else None])
    rows: list[tuple[list[str], bool]] = []
    for number, rule in enumerate(rules):
        below = lines[rule + 1 : rules[number + 1] - 1 if number + 1 < len(rules) else None]
        # The second table holds what 'winget upgrade --all' passes over. We name one package at a time, so these can be updated too.
        explicit = number > 0 or (rule > 1 and bool(_EXPLICIT.search(lines[rule - 2])))
        rows += [(cells, explicit) for cells in _read_table(lines[rule - 1], below)]

    apps: dict[str, dict] = {}
    full_names: dict[str, str] = {}
    for (name, pkg_id, current, version, _), explicit in rows:
        if pkg_id.lower() in apps or not _is_newer(version, current):
            continue
        note = app_note(pkg_id) or (_SELF_UPDATING if explicit else "")
        apps[pkg_id.lower()] = {"id": pkg_id, "name": _plain_name(name, pkg_id, current), "current": current, "version": version, "note": note}
        full_names[pkg_id.lower()] = name
    short_names = [app["name"] for app in apps.values()]
    for key, app in apps.items():  # two that look alike now get their full names back
        if short_names.count(app["name"]) > 1:
            full = full_names[key]
            app["name"] = full if list(full_names.values()).count(full) == 1 else f"{full} ({app['id']})"
    return list(apps.values()), bool(rules) and not rows, old_list


def find_app_updates(winget_path: str | None, stop: Optional[threading.Event] = None) -> dict:
    """The installed programs that winget has a newer version of. It only looks, nothing is changed.

    'note' next to 'apps' is "" or a remark about the whole list: winget goes on with its old one when it cannot fetch a new one.
    """

    def answer(ok: bool, error: str = "", apps: Optional[list[dict]] = None, note: str = "") -> dict:
        return {"ok": ok, "apps": apps or [], "error": error, "note": note}

    if not winget_path:
        return answer(False, _NO_WINGET)
    try:
        proc = subprocess.Popen(
            [winget_path, "upgrade", "--accept-source-agreements", "--disable-interactivity"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=CREATE_NO_WINDOW,
        )
    except OSError:
        return answer(False, _NO_WINGET)
    end = time.monotonic() + _LIST_LIMIT
    while True:
        try:
            printed = proc.communicate(timeout=0.2)[0]
            break
        except subprocess.TimeoutExpired:
            if _stopped(stop) or time.monotonic() > end:
                proc.kill()  # it only reads
                return answer(False, "Đã dừng." if _stopped(stop) else "Kho phần mềm của Microsoft chưa trả lời. Đợi ít phút rồi thử lại nhé.")

    apps, unread, old_list = _read_upgrades(printed.decode("utf-8", "replace"))
    code = proc.returncode & 0xFFFFFFFF
    if unread or (code == 0 and not printed.strip()):
        return answer(False, "Chưa đọc được danh sách bản mới. Thử lại sau nhé.")
    if not apps and code not in (0, 0x8A150014, 0x8A15002B):  # these two: nothing found, nothing newer
        reason = _reason(code) or f"Kho phần mềm của Microsoft đang trục trặc (mã 0x{code:08X}). Thử lại sau ít phút nhé."
        return answer(False, "Chưa hỏi được bản mới của phần mềm. Kiểm tra mạng rồi thử lại nhé." if reason == _NO_NETWORK else reason)
    return answer(True, apps=apps, note="Chưa làm mới được danh sách nên có thể còn sót bản mới." if old_list else "")


# ----- Updating one program -----

DONE = "Đã cài xong."  # with True, any other text than this one means: restart the PC
_DONE_RESTART = "Đã cài xong. Khởi động lại máy để dùng bản mới."
_DONE_RESTARTING = "Đã cài xong. Máy sắp tự khởi động lại, hãy lưu việc đang làm."
_IS_OPEN = "Phần mềm này đang mở. Đóng nó lại rồi thử lại nhé."
_ANOTHER_INSTALL = "Máy đang cài phần mềm khác. Đợi xong rồi thử lại nhé."
_NEEDS_RIGHTS = "Phần mềm này cần quyền quản trị mới cài được. Mở app bằng quyền quản trị rồi thử lại nhé."
_NO_NETWORK = "Chưa tải được file cài. Kiểm tra mạng rồi thử lại nhé."
_DISK_FULL = "Ổ đĩa đã đầy. Xóa bớt file rồi thử lại nhé."
_UNSAFE = "Windows chặn file cài đặt này vì thấy không an toàn."
_BLOCKED = "Quy định trên máy này không cho cài phần mềm này."
_CANCELLED = "Việc cài bị hủy giữa chừng. Thử lại, và bấm đồng ý khi Windows hỏi quyền nhé."

# https://github.com/microsoft/winget-cli/blob/master/doc/windows/package-manager/winget/returnCodes.md
_WINGET_CODES: dict[int, str] = {
    code: reason
    for reason, codes in (
        ("Không có bản mới nào hợp với máy này.", (0x8A15002B, 0x8A15004F, 0x8A150050, 0x8A150061, 0x8A15010D, 0x8A15010E)),
        (_IS_OPEN, (0x8A150101, 0x8A150103, 0x8A150111)),
        (_ANOTHER_INSTALL, (0x8A150102,)),
        ("Cần khởi động lại máy trước, rồi thử lại nhé.", (0x8A15010A,)),
        (_CANCELLED, (0x8A15010C,)),
        (_NO_NETWORK, (0x8A150008, 0x8A15002E, 0x8A15006B, 0x8A150086, 0x8A150107)),
        ("File tải về không khớp mã kiểm tra nên chưa cài, để giữ an toàn cho máy. Đợi vài ngày rồi thử lại nhé.", (0x8A150011,)),
        (_UNSAFE, (0x8A15002D, 0x8A150060)),
        (_DISK_FULL, (0x8A150105,)),
        ("Máy đang thiếu bộ nhớ. Đóng bớt phần mềm rồi thử lại nhé.", (0x8A150106,)),
        ("Chưa cài được phần mềm đi kèm mà nó cần.", (0x8A15004C, 0x8A150104, 0x8A150110)),
        ("Quy định trên máy này đang chặn việc cài phần mềm.", (0x8A15003A,)),
        (_BLOCKED, (0x8A15001B, 0x8A15001C, 0x8A15010F)),
        ("Không có bản nào chạy được trên máy này.", (0x8A150010, 0x8A150113)),
        ("Bản mới có cách cài khác bản đang dùng. Gỡ bản cũ rồi cài lại nhé.", (0x8A150054, 0x8A15008E, 0x8A150114)),
        ("Phần mềm này đang được ghim ở bản cũ nên không cập nhật.", (0x8A150068,)),
        ("Không tìm thấy phần mềm này trên máy hoặc trong kho của Microsoft.", (0x8A150014, 0x8A150017)),
        ("Máy có hơn một bản của phần mềm này nên chưa rõ cần cập nhật bản nào.", (0x8A150016,)),
        (_NEEDS_RIGHTS, (0x8A150019,)),
        ("Phần mềm này không cho cài bằng quyền quản trị. Mở app theo cách thường rồi thử lại nhé.", (0x8A150056, 0x8A15007D)),
        ("Chưa mở được danh sách phần mềm. Kiểm tra mạng rồi thử lại sau ít phút nhé.",
         (0x8A15000A, 0x8A15000B, 0x8A15000F, 0x8A150015, 0x8A150039, 0x8A15003B, 0x8A15003F, 0x8A150044, 0x8A150045, 0x8A15004B, 0x8A15005E)),
        ("Máy chủ của Microsoft đang bận. Thử lại sau ít phút nhé.", (0x8A15006D,)),
        ("Công cụ cài phần mềm của Microsoft đã cũ. Mở Microsoft Store, cập nhật “App Installer” rồi thử lại nhé.",
         (0x8A150002, 0x8A150007, 0x8A150059)),
        ("Đã dừng giữa chừng, chưa cài xong.", (0x8A150005, 0x8A15006A, 0x80004004)),
    )
    for code in codes
}
# Windows' own numbers. winget passes them on as 0x8007...., and makers' installers end with them
_WINDOWS_CODES: dict[int, str] = {
    32: _IS_OPEN, 112: _DISK_FULL, 225: _UNSAFE, 740: _NEEDS_RIGHTS, 1223: REFUSED, 1602: _CANCELLED, 1618: _ANOTHER_INSTALL, 1625: _BLOCKED,
    15618: _IS_OPEN,  # 0x80073D02: a packaged (Store) program that is running
}
_INSTALLER_FAILED = (0x8A150006, 0x8A150049, 0x8A150108, 0x8A150112, 0x8A150115)  # the maker's own number is then in the text
_INSTALLER_CODE = re.compile(r"[:：]\s*['\"]?(\d{1,10})['\"]?$")
# An update that waits for a restart ends with code 0 like any other. Only this line tells, in the languages that winget speaks
_RESTART_LINE = re.compile(
    r"Restart your PC to finish|Starten Sie den PC neu|Reinicie el equipo para finalizar|Redémarrez votre PC pour terminer"
    r"|Riavvia il PC per completare|Reiniciar seu PC para terminar|Перезапустите компьютер|PC を再起動して|PC를 다시 시작하여|重启电脑以完成|重新啟動您的電腦以完成"
)


_THERE_ALREADY = (0x8A15002B, 0x8A150061)  # to 'winget install': the PC has this program, and no newer one is known


def _reason(code: int) -> str:
    """Why winget ended with this code, "" for one that says nothing to the user."""
    if code >> 16 == 0x8007:
        windows = code & 0xFFFF
        return _NO_NETWORK if 12000 <= windows < 12200 else _WINDOWS_CODES.get(windows, "")
    if code >> 16 == 0x8019:  # the maker's web server said no
        return "Trang của hãng chưa cho tải bản này. Thử lại sau nhé."
    return _WINGET_CODES.get(code, "")


def _outcome(code: int, lines: list[str]) -> tuple[bool, str]:
    """What the end of winget means for the user."""
    code &= 0xFFFFFFFF  # Microsoft's list has these with a minus, Python without
    if code == 0x8A15010B:
        return True, _DONE_RESTARTING
    if code == 0x8A150109 or (code == 0 and any(_RESTART_LINE.search(line) for line in lines)):
        return True, _DONE_RESTART
    if code == 0:
        return True, DONE
    if code in _INSTALLER_FAILED:
        said = next(filter(None, (_INSTALLER_CODE.search(line) for line in reversed(lines))), None)
        number = int(said[1]) if said else 0
        if number >> 16 == 0x8007:
            number &= 0xFFFF
        if number in (1641, 3010):  # installed, only the restart is missing
            return True, _DONE_RESTARTING if number == 1641 else _DONE_RESTART
        failed = f"Trình cài đặt của hãng báo lỗi{f' (mã {number})' if number else ''}. Đóng phần mềm đó, khởi động lại máy rồi thử lại nhé."
        return False, _WINDOWS_CODES.get(number, failed)
    return False, _reason(code) or f"Chưa cài được phần mềm này (mã 0x{code:08X}). Xem Nhật ký để biết thêm."


# 'Downloading https://...' looks like this in every language. 'License Url: https://...' has a colon and is something else
_LOADING = re.compile(r"[^\s:：]\s+https?://\S+$")


def _starts_install(lines: list[str]) -> bool:
    """Is the last line the one that announces the installation? Until then winget has only searched, downloaded and checked."""
    return "..." in lines[-1] or "…" in lines[-1] or (len(lines) > 2 and _LOADING.search(lines[-3]) is not None)


# Older versions of winget also draw these into a pipe. They are no lines of text: taken for some, they looked like the beginning of the
# installation, and stop let the update go on. How much has arrived, when the server does not say how much there is: '1.50 MB'
_COUNT = re.compile(r"\d+(?:[.,]\d+)? ?(?:[KMGT]?B|%|unknowns)")
# The little wheel, and behind it what winget waits for: '   - Waiting for another install/uninstall to complete...'
_WHEEL = re.compile(r" {3}[-\\|/] ")


def _percent(piece: str) -> Optional[int]:
    """'██▒▒  1.50 MB / 6.00 MB' -> 25. Only older versions of winget draw this into a pipe."""
    if "█" not in piece and "▒" not in piece:
        return None
    sizes = re.search(r"(\d+(?:[.,]\d+)?) ([KMGT]?)B / +(\d+(?:[.,]\d+)?) ([KMGT]?)B", piece)  # '50.0 MB /  350 MB' has two spaces
    if sizes:
        done, whole = (float(sizes[at].replace(",", ".")) * 1024 ** " KMGT".index(sizes[at + 1] or " ") for at in (1, 3))
        return min(100, int(100 * done / whole)) if whole else None
    share = re.search(r"(\d{1,3})%", piece)
    return min(100, int(share[1])) if share else None


def update_app(
    pkg_id: str,
    winget_path: str,
    stop_event: threading.Event,
    on_log: Optional[Callable[[str], None]] = None,
    on_progress: Optional[Callable[[Optional[int]], None]] = None,
    new: bool = False,
) -> tuple[bool, str]:
    """Bring one program to its newest version, or install one that the PC does not have yet (`new`).

    (True, DONE), or True with a text about the restart that it still needs.

    Stop ends winget at once while it searches or downloads. A running installer is not broken off, that would leave half a program:
    then the answer comes when it is done, or after _FINISH_LIMIT, and the installer goes on alone.
    """
    log = on_log or (lambda line: None)
    progress = on_progress or (lambda percent: None)
    if not isinstance(pkg_id, str) or not _PACKAGE_ID.fullmatch(pkg_id):
        return False, "Mã của phần mềm này không hợp lệ nên app không cài."
    if not winget_path:
        return False, _NO_WINGET
    try:
        proc = subprocess.Popen(
            [winget_path, "install" if new else "upgrade", "--id", pkg_id, "--exact", "--silent", "--accept-package-agreements", "--accept-source-agreements",
             "--disable-interactivity"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=CREATE_NO_WINDOW,
        )
    except OSError:
        return False, _NO_WINGET

    pieces: queue.Queue[Optional[str]] = queue.Queue()

    def _read() -> None:
        rest = b""
        with contextlib.suppress(OSError, ValueError):
            while chunk := proc.stdout.read1(4096):
                *whole, rest = re.split(rb"[\r\n]+", rest + chunk)
                for piece in whole:
                    pieces.put(piece.decode("utf-8", "replace"))
        pieces.put(rest.decode("utf-8", "replace"))
        pieces.put(None)

    reader = threading.Thread(target=_read, daemon=True)
    reader.start()
    progress(None)
    lines: list[str] = []
    waiting = ""
    shown: Optional[int] = None
    installing = False
    leave_at: Optional[float] = None
    while True:
        try:
            piece = pieces.get(timeout=0.2)
            if piece is None:
                break
        except queue.Empty:
            if proc.poll() is not None:
                reader.join(1)  # for its last lines. A program that it started may hold the line open much longer, that one does not count
                if pieces.empty():
                    break
                continue
            piece = ""
        percent = _percent(piece)
        plain = _ESCAPES.sub("", piece)
        text = plain.strip(" \b-\\|/█▒░")
        if percent is not None:
            if percent != shown:
                shown = percent
                progress(percent)
        elif _WHEEL.match(plain):
            if text and text != waiting:  # it comes four times a second
                waiting = text
                log(f"  [winget] {text}")
        elif text and not _COUNT.fullmatch(text):
            lines.append(text)
            log(f"  [winget] {text}")
            if _LOADING.search(text):  # also after a first installation: of something that the program needs
                installing = False
            elif not installing and _starts_install(lines):
                installing = True
                shown = None
                progress(None)
                log("▶ [Bước 4] Đang cài bản mới. Nếu Windows hỏi quyền thì bấm đồng ý.")
        if not _stopped(stop_event) or not pieces.empty():
            continue
        if not installing:
            proc.kill()
            return False, "Đã dừng, chưa cài phần mềm này."
        if leave_at is None:
            leave_at = time.monotonic() + _FINISH_LIMIT
            log("▶ [Bước 4] Phần mềm đang cài dở, ngắt lúc này dễ làm hỏng nó. App đợi cài xong rồi dừng.")
        elif time.monotonic() > leave_at:
            return False, "Trình cài đặt của hãng chưa xong nên app để nó tự chạy nốt. Đừng tắt máy vội nhé."

    code = proc.wait() & 0xFFFFFFFF
    if new and code in _THERE_ALREADY:
        return True, DONE
    return _outcome(code, lines)


# ----- The app's own video downloader: yt-dlp.exe of its makers -----

_EXE = "yt-dlp.exe"
_MAKER = "yt-dlp/yt-dlp"
_FIRST_START = 90.0  # seconds: the first start is slow, a virus scanner reads all of it
_RUNNING = "Bộ tải đang chạy, đợi tải xong rồi cập nhật."
_NOT_UPDATED = "Đã dừng, chưa cập nhật bộ tải."

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
]
_kernel32.CreateFileW.restype = wintypes.HANDLE
_kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
_kernel32.CreateJobObjectW.restype = wintypes.HANDLE
_kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
_kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]


def _allowed(url: str) -> bool:
    """GitHub and the hosts that it hands out its files from, always encrypted."""
    link = urlsplit(url)
    host = (link.hostname or "").lower()
    return link.scheme == "https" and (host in ("github.com", "api.github.com") or host.endswith(".githubusercontent.com"))


class _Guard(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only to an allowed place, and asks there in the same way (urllib would turn HEAD into GET)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _allowed(newurl):
            raise urllib.error.URLError("redirect to a foreign host")
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            new.method = req.get_method()
        return new


def _open(url: str, method: str = "GET", timeout: float = 12):
    if not _allowed(url):
        raise urllib.error.URLError("foreign host")
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}, method=method)
    return urllib.request.build_opener(_Guard).open(request, timeout=timeout)


def _dated(version: str) -> tuple[int, ...]:
    """'2026.12.24.232900' -> numbers that compare rightly: this nightly is newer than 2026.12.24 and older than 2026.12.25."""
    found = re.match(r"\d{4}\.\d{1,2}\.\d{1,2}(?:\.\d+)?", version)
    return tuple(int(number) for number in found[0].split(".")) if found else ()


def _address(repo: str, version: str, file: str) -> str:
    return f"https://github.com/{repo}/releases/download/{version}/{file}"


def _listed_hash(repo: str, version: str, file: str) -> str:
    with _open(_address(repo, version, "SHA2-256SUMS")) as reply:
        text = reply.read(100_000).decode("ascii", "replace")
    listed = re.search(rf"^([0-9a-f]{{64}}) [ *]{re.escape(file)}\s*$", text, re.MULTILINE | re.IGNORECASE)
    return listed[1] if listed else ""


def _newest_by_api(repo: str, file: str) -> tuple[str, str, int]:
    with _open(f"https://api.github.com/repos/{repo}/releases/latest") as reply:
        release = json.load(reply)
    version = release["tag_name"]
    asset = next(asset for asset in release["assets"] if asset["name"] == file)
    return version, (asset.get("digest") or "").removeprefix("sha256:") or _listed_hash(repo, version, file), int(asset["size"])


def _newest_by_page(repo: str, file: str) -> tuple[str, str, int]:
    """Without the API, which only answers 60 questions an hour: 'latest' leads to the page of the newest version."""
    with _open(f"https://github.com/{repo}/releases/latest", "HEAD") as reply:
        version = reply.geturl().rsplit("/", 1)[-1]
    with _open(_address(repo, version, file), "HEAD") as reply:
        size = int(reply.headers["Content-Length"])
    return version, _listed_hash(repo, version, file), size


def newest_release(repo: str, file: str, version_form: str) -> dict:
    """The newest version that GitHub has of a file: version, url, sha256 and size. Empty if no good answer came."""
    for ask in (_newest_by_api, _newest_by_page):
        try:
            version, sha256, size = ask(repo, file)
            good = re.fullmatch(version_form, version) and re.fullmatch(r"[0-9a-fA-F]{64}", sha256) and size > 0
        except Exception:  # no network, too many questions, an answer that looks different: the other way may still work
            continue
        if good:
            return {"version": version, "url": _address(repo, version, file), "sha256": sha256.lower(), "size": size}
    return {}


def find_downloader_update(current: str | None) -> dict:
    """The newest stable yt-dlp. `current` is the version in use, None if there is no downloader yet."""
    have = (current or "").strip()
    # A second stable release on one day is called 2021.03.24.1, a nightly one ends with a time: 2026.12.24.232900
    newest = newest_release(_MAKER, _EXE, r"\d{4}\.\d{1,2}\.\d{1,2}(?:\.\d{1,2})?")
    if newest:
        return {"ok": True, "current": have, "new": _dated(newest["version"]) > _dated(have), "error": "", **newest}
    return {"ok": False, "current": have, "version": "", "new": False, "url": "", "sha256": "", "size": 0,
            "error": "Chưa hỏi được bản mới của bộ tải. Kiểm tra mạng rồi thử lại sau ít phút nhé."}


def in_use(path: Path) -> bool:
    """A program that runs cannot be written to. The file is only opened for that and closed again, nothing is written."""
    handle = _kernel32.CreateFileW(str(path), 0x40000000, 7, None, 3, 0, None)  # to write, shared with all, must exist
    if handle != wintypes.HANDLE(-1).value:
        _kernel32.CloseHandle(handle)
        return False
    return ctypes.get_last_error() == 32  # sharing violation


def clear(path: Path) -> None:
    """Delete a file or folder of our own. What has just ended (or a virus scanner) can hold it for a moment longer."""
    for _ in range(20):
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            with contextlib.suppress(OSError):
                path.unlink()
        if not os.path.exists(path):  # unlike path.exists() this one never raises
            return
        time.sleep(0.15)


def download(url: str, part: Path, size: int, sha256: str, stop: Optional[threading.Event], progress: Callable[[int], None]) -> str:
    """Fetch the file into `part`. The answer is "", or the sentence that says why there is no good file.

    A thread of its own reads the network: a connection that stands still must not hold up the stop button.
    """
    arrived: queue.Queue = queue.Queue()
    enough = threading.Event()

    def _read() -> None:
        try:
            with _open(url, timeout=30) as reply:
                chunk = b"-"
                while chunk and not enough.is_set():
                    chunk = reply.read(1 << 15)
                    arrived.put(chunk)
        except Exception as exc:
            arrived.put(exc)

    threading.Thread(target=_read, daemon=True).start()
    digest, done, shown = hashlib.sha256(), 0, -1
    try:
        with open(part, "wb") as file:
            while done <= size:
                if _stopped(stop):
                    return "Đã dừng, chưa cập nhật."
                try:
                    chunk = arrived.get(timeout=0.2)
                except queue.Empty:
                    continue
                if isinstance(chunk, Exception):
                    return "Chưa tải được bản mới. Kiểm tra mạng rồi thử lại nhé."
                if not chunk:
                    break
                file.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if done * 100 // size != shown and done <= size:
                    shown = done * 100 // size
                    progress(shown)
    finally:
        enough.set()
    if done < size:
        return "File tải về chưa trọn vẹn nên app đã bỏ đi. Thử lại nhé."
    if done > size or digest.hexdigest() != sha256:
        return "File tải về không khớp mã kiểm tra nên app đã bỏ đi, để giữ an toàn cho máy. Thử lại sau nhé."
    return ""


def _ask_version(program: Path, stop: Optional[threading.Event]) -> Optional[str]:
    """The first line that it prints for --version, "" if it does not run properly, None if the user stopped it."""
    box = Path(tempfile.mkdtemp(prefix="tienich_botai_"))  # it unpacks itself into TEMP, and leaves that there when it is ended
    job = _kernel32.CreateJobObjectW(None, None)
    try:
        proc = subprocess.Popen(
            [str(program), "--version"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env={**os.environ, "TEMP": str(box), "TMP": str(box)}, creationflags=CREATE_NO_WINDOW,
        )
        # It starts a second process: the job ends both, and nothing else
        in_job = _kernel32.AssignProcessToJobObject(job, int(proc._handle))
        end = time.monotonic() + _FIRST_START
        while True:
            try:
                said = proc.communicate(timeout=0.2)[0].decode("utf-8", "replace").split("\n")
                return said[0].strip() if proc.returncode == 0 else ""
            except subprocess.TimeoutExpired:
                if _stopped(stop) or time.monotonic() > end:
                    if not in_job or not _kernel32.TerminateJobObject(job, 1):
                        proc.kill()
                    return None if _stopped(stop) else ""
    except OSError:  # damaged, or held back by a virus scanner
        return ""
    finally:
        _kernel32.CloseHandle(job)
        clear(box)


def install_downloader(
    info: dict,
    bin_dir: Path,
    stop_event: threading.Event,
    on_progress: Optional[Callable[[int], None]] = None,
    on_log: Optional[Callable[[str], None]] = None,
) -> tuple[bool, str]:
    """Put the yt-dlp.exe that find_downloader_update found into `bin_dir`. The old one stays until the new one has proved to work."""
    log = on_log or (lambda line: None)
    progress = on_progress or (lambda percent: None)
    dest = Path(bin_dir) / _EXE
    info = info if isinstance(info, dict) else {}  # it comes back from the window, and may be missing
    version, url, sha256, size = (str(info.get(key) or "") for key in ("version", "url", "sha256", "size"))
    known = re.fullmatch(r"[\d.]+", version) and url == _address(_MAKER, version, _EXE)
    if not (known and re.fullmatch(r"[0-9a-f]{64}", sha256) and re.fullmatch(r"[1-9]\d{0,9}", size)):
        return False, "Chưa rõ bản mới của bộ tải. Bấm Dò lại rồi cập nhật nhé."

    give_up = time.monotonic() + 2  # the app itself asks it for its version now and then, that is over in a moment
    while in_use(dest):
        if _stopped(stop_event) or time.monotonic() > give_up:
            return False, _NOT_UPDATED if _stopped(stop_event) else _RUNNING
        time.sleep(0.2)

    made: list[Path] = []
    part = dest.with_name(f"yt-dlp-{uuid.uuid4().hex[:8]}.part")
    try:
        made += [folder for folder in (dest.parent, *dest.parent.parents) if not os.path.exists(folder)]
        dest.parent.mkdir(parents=True, exist_ok=True)
        for left in dest.parent.glob(f"yt-dlp-{'[0-9a-f]' * 8}.part"):  # from an app that was closed in the middle
            with contextlib.suppress(OSError):
                if time.time() - left.stat().st_mtime > 3600:
                    left.unlink()
        log(f"▶ [Bước 4] Đang tải bản {version} của bộ tải video ({int(size) / 1e6:.0f} MB)…")
        trouble = download(url, part, int(size), sha256, stop_event, progress)
        if trouble:
            return False, trouble
        log("▶ [Bước 4] Đang chạy thử bản mới, lần đầu hơi lâu…")
        said = _ask_version(part, stop_event)
        if said is None:
            return False, _NOT_UPDATED
        if not said:
            return False, "Bản vừa tải không chạy được nên app không dùng. Có thể phần mềm diệt virus đang chặn nó."
        if said != version:
            log(f"  yt-dlp: {said}")
            return False, f"File vừa tải không phải bản {version} nên app không dùng. Thử lại sau nhé."

        had_one, give_up = dest.exists(), time.monotonic() + 5
        while True:
            try:
                os.replace(part, dest)
                return True, f"Đã cập nhật bộ tải lên bản {version}." if had_one else f"Đã cài bộ tải bản {version}."
            except PermissionError:  # the new file may be held by a virus scanner, the old one by a download that has just begun
                if _stopped(stop_event):
                    return False, _NOT_UPDATED
                if time.monotonic() > give_up:
                    if in_use(dest):
                        return False, _RUNNING
                    raise
                with contextlib.suppress(OSError):
                    os.chmod(dest, stat.S_IWRITE)  # an old file marked 'read-only', as copied from a disc, cannot be replaced either
                time.sleep(0.2)
    except OSError as exc:
        log(f"  {exc}")
        if exc.errno == 28 or getattr(exc, "winerror", None) == 112:
            return False, _DISK_FULL
        return False, f"Không ghi được vào thư mục {dest.parent}. Mở app bằng quyền quản trị, hoặc chuyển app sang thư mục khác rồi thử lại nhé."
    finally:
        clear(part)
        for folder in made:  # only goes if it stayed empty
            with contextlib.suppress(OSError):
                folder.rmdir()
