from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, fields
from pathlib import Path

from tools.youtube_engine import DownloadOptions, QueueItem

_KEEP = 200
_NOT_KEPT = {"options", "progress", "speed", "eta", "source_url", "page_info", "use_cookies"}
_OUR_FILE = re.compile(r"(.+) \[[^\[\]]+\]\.(mp4|mkv|webm|mp3|m4a)", re.IGNORECASE)


def save_list(path: Path, items: list[QueueItem], last_file: str) -> None:
    too_many = len(items) - _KEEP
    kept: list[dict] = []
    for item in reversed(items):
        if too_many > 0 and item.status == "done":
            too_many -= 1
            continue
        card = {f.name: getattr(item, f.name) for f in fields(item) if f.name not in _NOT_KEPT}
        if item.source_url and item.status != "done":
            card["title"] = ""
        opt_dict = asdict(item.options)
        opt_dict.pop("cookies_file", None)
        kept.append({**card, "options": opt_dict})
    part = path.with_name(path.name + ".tmp")
    part.write_text(json.dumps({"last_file": last_file, "items": kept[::-1]}, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(part, path)


def load_list(path: Path, folder: Path) -> tuple[list[QueueItem], str]:
    if not path.exists():
        return _clips_in(folder)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        rows, last_file = data["items"], str(data.get("last_file") or "")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return [], ""
    known = {f.name for f in fields(QueueItem)} - _NOT_KEPT
    options = {f.name for f in fields(DownloadOptions)}
    items: list[QueueItem] = []
    for row in rows if isinstance(rows, list) else []:
        try:
            item = QueueItem(
                options=DownloadOptions(**{k: v for k, v in row["options"].items() if k in options}),
                **{k: v for k, v in row.items() if k in known},
            )
        except (KeyError, TypeError, AttributeError):
            continue
        if item.status not in ("done", "error"):
            item.status = "cancelled"
        items.append(item)
    return items, last_file


def _clips_in(folder: Path) -> tuple[list[QueueItem], str]:
    found: list[tuple[float, Path, str]] = []
    try:
        for entry in os.scandir(folder):
            name = _OUR_FILE.fullmatch(entry.name)
            if name and entry.is_file():
                found.append((entry.stat().st_mtime, Path(entry.path), name[1]))
    except OSError:
        pass
    found.sort(reverse=True)
    items = [
        QueueItem(
            url="",
            options=DownloadOptions(output_dir=str(folder), quality="mp3" if path.suffix.lower() in (".mp3", ".m4a") else ""),
            title=title,
            status="done",
            output_path=str(path),
        )
        for _, path, title in found[:_KEEP]
    ]
    return items, items[0].output_path if items else ""
