"""Environment tool detection (yt-dlp, ffmpeg, ffprobe, node/deno)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# The installer brings all of these along, TrumCuoi.exe alone has none
NO_DOWNLOADER, NO_FFMPEG, NO_EARS, NO_CUTTER = (
    f"Máy này chưa có {what}. Cài Trùm Cuối bằng file TrumCuoi-Setup.exe là có đủ."
    for what in ("bộ tải video", "bộ xử lý video (ffmpeg)", "bộ nghe lời nói", "bộ tách nền tự động")
)


@dataclass
class EnvInfo:
    yt_dlp_path: Optional[str] = None
    yt_dlp_version: Optional[str] = None
    ffmpeg_path: Optional[str] = None
    ffmpeg_version: Optional[str] = None
    ffprobe_path: Optional[str] = None
    js_runtime_name: Optional[str] = None  # "deno" or "node"
    js_runtime_path: Optional[str] = None
    python_path: Optional[str] = None
    winget_path: Optional[str] = None
    has_whisper: bool = False
    has_onnxruntime: bool = False
    has_live_audio: bool = False
    has_edge_voices: bool = False
    cuda_devices: int = 0

    def python(self, script: Path, *args: str) -> list[str]:
        """The command for one of the app's helpers in tools/, which talk in UTF-8."""
        return [self.python_path or "", "-u", "-X", "utf8", str(script), *args]

    @property
    def has_yt_dlp(self) -> bool:
        return bool(self.yt_dlp_path)

    @property
    def has_ffmpeg(self) -> bool:
        return bool(self.ffmpeg_path)

    @property
    def has_js_runtime(self) -> bool:
        return bool(self.js_runtime_name and self.js_runtime_path)

    def js_runtime_args(self) -> list[str]:
        if self.js_runtime_name and self.js_runtime_path:
            return ["--js-runtimes", f"{self.js_runtime_name}:{self.js_runtime_path}"]
        return []

    def ffmpeg_location_args(self) -> list[str]:
        if self.ffmpeg_path:
            return ["--ffmpeg-location", str(Path(self.ffmpeg_path).parent)]
        return []

    def to_dict(self) -> dict[str, object]:
        return {
            "has_yt_dlp": self.has_yt_dlp,
            "yt_dlp_version": self.yt_dlp_version or "",
            "yt_dlp_path": self.yt_dlp_path or "",
            "has_ffmpeg": self.has_ffmpeg,
            "ffmpeg_version": self.ffmpeg_version or "",
            "ffmpeg_path": self.ffmpeg_path or "",
            "has_js_runtime": self.has_js_runtime,
            "js_runtime_name": self.js_runtime_name or "",
            "js_runtime_path": self.js_runtime_path or "",
            "python_path": self.python_path or "",
            "has_whisper": self.has_whisper,
            "has_onnxruntime": self.has_onnxruntime,
            "has_live_audio": self.has_live_audio,
            "has_edge_voices": self.has_edge_voices,
            "cuda_devices": self.cuda_devices,
            "no": {"ears": NO_EARS, "cutter": NO_CUTTER, "ffmpeg": NO_FFMPEG},
        }


def _find_exe(name: str, extra_candidates: list[Path] | None = None) -> Optional[str]:
    """What came with the app first: an old one on the PC may lack what the app needs."""
    exe_dir = Path(sys.executable).resolve().parent
    own = [folder / f"{name}.exe" for folder in (exe_dir, exe_dir / "bin")]
    found = next((str(path) for path in own if path.is_file()), None) or shutil.which(name)
    return found or next((str(path) for path in extra_candidates or [] if path.exists()), None)


def _run_version(cmd: list[str], timeout: int = 6) -> Optional[str]:
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        out = (res.stdout or res.stderr or "").strip()
        if out:
            return out.splitlines()[0].strip()
    except Exception:
        pass
    return None


_PARTS = """
from importlib.util import find_spec
parts = [int(find_spec(name) is not None) for name in ("faster_whisper", "onnxruntime", "pyaudiowpatch", "edge_tts")]
try:
    import ctranslate2
    cards = ctranslate2.get_cuda_device_count() if find_spec("nvidia") else 0  # without NVIDIA's own packages it cannot be used
except Exception:
    cards = 0
print(*parts, cards)
"""


def detect_environment() -> EnvInfo:
    """Detect required CLI tools on Windows with sensible fallback paths."""
    exe_dir = Path(sys.executable).resolve().parent
    local_app = Path(os.environ.get("LOCALAPPDATA", ""))
    program_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))

    py_script_dirs = [
        exe_dir / "Scripts",
        Path(r"C:\Program Files\Python310\Scripts"),
        Path(r"C:\Program Files\Python311\Scripts"),
        Path(r"C:\Program Files\Python312\Scripts"),
        local_app / "Programs" / "Python" / "Python310" / "Scripts",
        local_app / "Programs" / "Python" / "Python311" / "Scripts",
        local_app / "Programs" / "Python" / "Python312" / "Scripts",
    ]

    # A yt-dlp.exe put next to the app wins over the one installed in Python, which cannot be
    # updated any more on Python 3.10. A damaged one is passed over. Its first start is slow (it unpacks itself).
    app_dir = Path(__file__).resolve().parent.parent
    yt_dlp_path = yt_ver = None
    for own in dict.fromkeys(d / "yt-dlp.exe" for d in (exe_dir, exe_dir / "bin", app_dir, app_dir / "bin")):
        ver = _run_version([str(own), "--version"], timeout=90) if own.is_file() else None
        if ver and re.match(r"\d{4}\.\d", ver):
            yt_dlp_path, yt_ver = str(own), ver
            break
    others = [*(d / "yt-dlp.exe" for d in py_script_dirs), local_app / "Microsoft" / "WinGet" / "Links" / "yt-dlp.exe"]
    yt_dlp_path = yt_dlp_path or shutil.which("yt-dlp") or next((str(path) for path in others if path.exists()), None)
    ffmpeg_path = _find_exe(
        "ffmpeg",
        [
            local_app / "Microsoft" / "WinGet" / "Links" / "ffmpeg.exe",
            *sorted(local_app.glob("Microsoft/WinGet/Packages/Gyan.FFmpeg*/*/bin/ffmpeg.exe"), reverse=True),  # where winget may make no link
        ],
    )
    ffprobe_path = _find_exe(
        "ffprobe",
        [
            local_app / "Microsoft" / "WinGet" / "Links" / "ffprobe.exe",
            *sorted(local_app.glob("Microsoft/WinGet/Packages/Gyan.FFmpeg*/*/bin/ffprobe.exe"), reverse=True),  # where winget may make no link
        ],
    )

    deno_path = _find_exe(
        "deno",
        [
            Path.home() / ".deno" / "bin" / "deno.exe",
            local_app / "Microsoft" / "WinGet" / "Links" / "deno.exe",
        ],
    )
    node_path = _find_exe(
        "node",
        [
            program_files / "nodejs" / "node.exe",
            local_app / "Programs" / "nodejs" / "node.exe",
        ],
    )

    # yt-dlp looks for a Deno of its own accord
    js_name, js_path = ("node", node_path) if node_path else ("deno", deno_path) if deno_path else (None, None)

    if yt_dlp_path and not yt_ver:
        yt_ver = _run_version([yt_dlp_path, "--version"])
    ff_ver_line = _run_version([ffmpeg_path, "-version"]) if ffmpeg_path else None
    ff_ver = None
    if ff_ver_line:
        parts = ff_ver_line.split()
        ff_ver = parts[2] if len(parts) >= 3 and parts[0].lower() == "ffmpeg" else ff_ver_line[:24]

    winget_path = _find_exe(
        "winget",
        [local_app / "Microsoft" / "WindowsApps" / "winget.exe"],
    )

    # A Python with the packages that listen, cut out pictures and speak. The one of the PC comes first, it may be able to use the
    # graphics card; else the one that came with the app. What Windows itself calls python.exe only opens its store and gives no answer
    python_path, parts = None, [0] * 5
    if getattr(sys, "frozen", False):
        pythons = [shutil.which("python"), *(d.parent / "python.exe" for d in py_script_dirs[1:]), exe_dir / "bin" / "python" / "python.exe"]
    else:
        pythons = [Path(sys.executable).with_name("python.exe")]
    for python in dict.fromkeys(str(path) for path in pythons if path and Path(path).exists()):
        said = re.fullmatch(r"(\d) (\d) (\d) (\d) (\d+)", _run_version([python, "-c", _PARTS], timeout=90) or "")
        found = [int(number) for number in said.groups()] if said else []
        if found and (python_path is None or sum(found[:4]) > sum(parts[:4])):
            python_path, parts = python, found
        if all(parts[:4]):
            break
    has_whisper, has_onnx, has_live_audio, has_edge_voices = map(bool, parts[:4])

    return EnvInfo(
        yt_dlp_path=yt_dlp_path,
        yt_dlp_version=yt_ver,
        ffmpeg_path=ffmpeg_path,
        ffmpeg_version=ff_ver,
        ffprobe_path=ffprobe_path,
        js_runtime_name=js_name,
        js_runtime_path=js_path,
        python_path=python_path,
        winget_path=winget_path,
        has_whisper=has_whisper,
        has_onnxruntime=has_onnx,
        has_live_audio=has_live_audio,
        has_edge_voices=has_edge_voices,
        cuda_devices=parts[4],
    )
