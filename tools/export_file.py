from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Callable


def output_name(stem: str, ending: str, most: int = 180) -> str:
    room = 2 * (most - len(ending))
    raw = stem.encode("utf-16-le", "surrogatepass")
    if len(raw) > room:
        stem = raw[:room].decode("utf-16-le", "ignore").rstrip(" .")
    return stem + ending


def free_name(dest: Path, folder: bool = False) -> Path:
    ending = "" if folder else dest.suffix
    stem, target, number = dest.name.removesuffix(ending), dest, 2
    while target.exists():
        target = dest.with_name(output_name(stem, f" ({number}){ending}"))
        number += 1
    return target


def save_text(dest: Path, text: str) -> Path:
    data = text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8", "replace")
    dest.parent.mkdir(parents=True, exist_ok=True)
    target, number = dest, 2
    while target.exists() and target.read_bytes() != data:
        target = dest.with_name(output_name(dest.stem, f" ({number}){dest.suffix}"))
        number += 1
    target.write_bytes(data)
    return target


def own_stems(paths: list[str]) -> list[str]:
    names: list[str] = []
    for path in paths:
        stem = name = Path(path).stem
        number = 2
        while name.lower() in (used.lower() for used in names):
            name = f"{stem} ({number})"
            number += 1
        names.append(name)
    return names


def temp_name(dest: Path) -> Path:
    return dest.with_name(f"dang-xuat-{uuid.uuid4().hex[:8]}{dest.suffix}")


def put_in_place(part: Path, dest: Path) -> Path:
    target, number, give_up = dest, 2, time.monotonic() + 10
    while True:
        try:
            os.replace(part, target)
            return target
        except PermissionError:
            if target.exists() and number < 30:
                target = dest.with_name(output_name(dest.stem, f" ({number}){dest.suffix}"))
                number += 1
            elif time.monotonic() < give_up:
                time.sleep(0.25)
            else:
                shutil.copyfile(part, target)
                return target


def drop(part: Path) -> None:
    with contextlib.suppress(OSError):
        part.unlink()


def read_messages(proc: subprocess.Popen) -> Callable[[], str]:
    lines: list[str] = []

    def _read() -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            lines.append(line.rstrip())
            del lines[:-40]

    thread = threading.Thread(target=_read, daemon=True)
    thread.start()

    def _last() -> str:
        thread.join(5)
        return "\n".join(line for line in lines if line.strip())

    return _last


_PROBLEMS: list[tuple[str, str]] = [
    (r"does not contain any stream", "Clip này không có tiếng nên không lấy được âm thanh."),
    (r"No space left|not enough space", "Ổ đĩa đã đầy. Xóa bớt file hoặc đổi thư mục lưu."),
    (r"moov atom not found|Error opening input|Invalid data found", "File này bị hỏng hoặc tải chưa xong. Hãy tải lại."),
    (r"Could not find tag for codec|not currently supported in container", "Clip này không gắn mềm được vào MP4. Dùng Ghi cứng vào video nhé."),
    (r"Error opening output|Permission denied|Read-only file system", "Không ghi được vào thư mục lưu. Hãy chọn thư mục khác."),
]


def ffmpeg_problem(messages: str, code: int) -> str:
    last = next((line for line in reversed(messages.splitlines()) if line.strip()), "").strip()[:200]
    for pattern, meaning in _PROBLEMS:
        if re.search(pattern, messages, re.IGNORECASE):
            return meaning
    return f"Không xuất được file này ({last or f'mã lỗi {code}'})."


def cannot_write(folder: Path, exc: OSError) -> str:
    name = Path(str(exc.filename or "")).name
    if isinstance(exc, PermissionError) and name and name != folder.name:
        return f"Không ghi được file {name}: file đang mở ở chương trình khác hoặc thư mục bị khóa. Đóng file đó rồi bấm lại, hoặc chọn thư mục lưu khác."
    return f"Không ghi được vào thư mục lưu {folder}. Cắm lại ổ đĩa hoặc chọn thư mục lưu khác rồi bấm lại. ({exc.strerror or exc})"
