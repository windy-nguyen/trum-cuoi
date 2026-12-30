"""Step 12 engine: new names for many files at once."""

from __future__ import annotations

import contextlib
import os
import re
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from tools.export_file import free_name, output_name


@dataclass
class RenameOptions:
    tidy: bool = True         # without "17K views ·", [id], #hashtags and emoji
    no_accents: bool = False
    find: str = ""
    replace: str = ""
    before: str = ""
    after: str = ""
    number: bool = False      # 01, 02, … in the order of the list


# "17K views · 194 reactions ｜ " in front of what Facebook calls the title
_COUNTS = re.compile(
    r"^(?:[\d.,]+\s*(?:K|M|B|N|Tr|triệu|nghìn)?\s*(?:views?|reactions?|likes?|comments?|shares?|plays?|"
    r"lượt xem|lượt thích|lượt chia sẻ|bình luận|cảm xúc|chia sẻ)\s*[·•|｜]\s*)+",
    re.IGNORECASE,
)
_ID = re.compile(r"\s*\[(\d{8,}|[\w-]{11})\](?=(?:\.[a-z]{2,3})?\s*$)", re.ASCII)  # also in "clip [id].vi.srt"
_SMILEY = re.compile(r"[:：;；]\s?-?[()DP](?!\w)")
# What downloaders write for the signs that Windows does not allow in a name
_STAND_INS = str.maketrans({"｜": " - ", "|": " - ", "：": " - ", "⧸": "-", "⧹": "-", "？": "", "＊": "", "＂": "", "＜": "", "＞": ""})
_FORBIDDEN = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = re.compile(r"(?:con|prn|aux|nul|com\d|lpt\d)(?:\..*)?", re.IGNORECASE)


def _tidy(stem: str) -> str:
    found = _ID.search(stem)
    # An id has digits or letters of both sizes in a jumble; "[performance]" is a word that belongs to the title
    if found and not re.fullmatch(r"[A-Z]?[a-z]+|[A-Z]+", found[1]):
        stem = stem[: found.start()] + stem[found.end():]
    stem = re.sub(r"#\w+", " ", _SMILEY.sub(" ", _COUNTS.sub("", stem)))
    stem = "".join(" " if unicodedata.category(ch) in ("So", "Sk", "Cs", "Co", "Cf") or ch == "\ufe0f" else ch for ch in stem)
    stem = " ".join(stem.translate(_STAND_INS).split())
    stem = re.sub(r"(?:\s+-)+\s+(?:-\s+)*", " - ", f" {stem} ")
    return stem.lstrip(" -,;·•").rstrip(" -_.,;·•")


def _plain_letters(text: str) -> str:
    text = unicodedata.normalize("NFD", text.replace("đ", "d").replace("Đ", "D"))
    return unicodedata.normalize("NFC", "".join(ch for ch in text if unicodedata.category(ch) != "Mn"))


def new_names(paths: Sequence[str], opts: RenameOptions) -> list[str]:
    """The new file name for every path. A name that would end up empty stays as it was."""
    width = max(2, len(str(len(paths))))
    names: list[str] = []
    for position, path in enumerate(paths, 1):
        file = Path(path)
        stem = unicodedata.normalize("NFC", file.stem)
        if opts.tidy:
            stem = _tidy(stem) or stem
        if opts.find:
            stem = re.sub(re.escape(unicodedata.normalize("NFC", opts.find)), lambda _: opts.replace, stem, flags=re.IGNORECASE)
        if opts.no_accents:
            stem = _plain_letters(stem)
        if stem.strip(" .") or opts.number or opts.before.strip() or opts.after.strip():
            stem = f"{opts.before}{stem}{opts.after}"
            if opts.number:
                stem = f"{position:0{width}d} - {stem}" if stem.strip(" .") else f"{position:0{width}d}"
        stem = _FORBIDDEN.sub("", stem).strip().rstrip(".") or file.stem
        names.append(output_name(f"_{stem}" if _RESERVED.fullmatch(stem) else stem, file.suffix, 255))
    return _apart(paths, names)


def _apart(paths: Sequence[str], names: list[str]) -> list[str]:
    """A name that is taken, on the disk or in this list, becomes 'name (2)'."""
    place = lambda path, name: os.path.normcase(os.path.join(os.path.dirname(path), name))
    changing = [name != os.path.basename(path) for path, name in zip(paths, names)]
    leaving = {os.path.normcase(path) for path, change in zip(paths, changing) if change}  # these names become free
    taken = {os.path.normcase(path) for path, change in zip(paths, changing) if not change}
    for i, path in enumerate(paths):
        if changing[i]:
            name, count = names[i], 1
            while (spot := place(path, name)) in taken or spot not in leaving and os.path.exists(spot):
                count += 1
                name = f"{Path(names[i]).stem} ({count}){Path(names[i]).suffix}"
            names[i] = name
            taken.add(spot)
    return names


def rename(pairs: Sequence[tuple[str, str]]) -> dict[str, Any]:
    """Give every path its new name. Nothing is overwritten: a name that is taken becomes 'name (2)'.

    Returns {done: [(old path, new path)], failed: [(old path, why)]}.
    """
    todo = [(Path(old), name) for old, name in pairs if name and name != Path(old).name]
    waiting: list[tuple[Path, Path, str]] = []
    done: list[tuple[str, str]] = []
    failed: list[tuple[str, str]] = []
    # Two steps, so that files can swap names or move up by one number
    for old, name in todo:
        between = old.with_name(f"doi-ten-{uuid.uuid4().hex[:8]}{old.suffix}")
        try:
            os.rename(old, between)
            waiting.append((old, between, name))
        except OSError as exc:
            failed.append((str(old), _why(exc)))
    for old, between, name in waiting:
        try:
            target = free_name(old.with_name(name))
            os.rename(between, target)
            done.append((str(old), str(target)))
        except OSError as exc:
            with contextlib.suppress(OSError):
                between = between.rename(free_name(old))
            failed.append((str(between), _why(exc)))
    return {"done": done, "failed": failed}


def _why(exc: OSError) -> str:
    if isinstance(exc, FileNotFoundError):
        return "File không còn ở chỗ cũ"
    if getattr(exc, "winerror", 0) in (32, 33):
        return "File đang mở ở chương trình khác"
    return "Windows không cho đổi tên file này"
