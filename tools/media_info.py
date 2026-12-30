"""What ffprobe says about a video file."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from core.env_check import CREATE_NO_WINDOW, EnvInfo


def lies_on_its_side(stream: dict) -> bool:
    """Phone clips are often stored turned by 90 degrees: width and height change places when they are shown."""
    turn = next((d["rotation"] for d in stream.get("side_data_list") or [] if "rotation" in d), None)
    if turn is None:
        turn = (stream.get("tags") or {}).get("rotate") or 0
    return round(abs(float(turn))) % 180 == 90


def probe_video_size(path: str | Path, env: EnvInfo) -> tuple[int, int]:
    """Even width and height of the picture as it is shown; (0, 0) if it cannot be read.

    Some recordings have oblong pixels.
    """
    if not env.ffprobe_path:
        return 0, 0
    try:
        cp = subprocess.run(
            [
                env.ffprobe_path, "-v", "error", "-select_streams", "V:0", "-show_entries",
                "stream=width,height,sample_aspect_ratio:stream_side_data=rotation:stream_tags=rotate",
                "-of", "json", str(path),
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, creationflags=CREATE_NO_WINDOW,
        )
        stream = (json.loads(cp.stdout or "{}").get("streams") or [{}])[0]
        width, height = int(stream.get("width") or 0), int(stream.get("height") or 0)
        across, down = (int(n) for n in str(stream.get("sample_aspect_ratio") or "1:1").split(":"))
        if across > 0 and down > 0:
            width = round(width * across / down)
        if lies_on_its_side(stream):
            width, height = height, width
        return width // 2 * 2, height // 2 * 2
    except Exception:
        return 0, 0
