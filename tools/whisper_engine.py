"""Step 5 Engine: Offline AI Speech-to-Text & Subtitle Generator (Whisper GPU/CPU)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Optional

from core.env_check import CREATE_NO_WINDOW, NO_EARS, NO_FFMPEG, EnvInfo
from tools.export_file import drop, ffmpeg_problem, put_in_place, temp_name
from tools.video_cleaner_engine import _kill_proc_tree


def _fmt_srt_ts(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000)))
    h, rem = divmod(ms_total, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _fmt_vtt_ts(seconds: float) -> str:
    return _fmt_srt_ts(seconds).replace(",", ".")


def segments_to_srt(segments: list[dict[str, Any]]) -> str:
    blocks: list[str] = []
    for idx, seg in enumerate(segments, start=1):
        start = _fmt_srt_ts(float(seg.get("start", 0.0)))
        end = _fmt_srt_ts(float(seg.get("end", 0.0)))
        text = str(seg.get("text") or "").strip()
        if text:
            blocks.append(f"{idx}\n{start} --> {end}\n{text}")
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def segments_to_vtt(segments: list[dict[str, Any]]) -> str:
    blocks = ["WEBVTT"]
    for seg in segments:
        start = _fmt_vtt_ts(float(seg.get("start", 0.0)))
        end = _fmt_vtt_ts(float(seg.get("end", 0.0)))
        text = str(seg.get("text") or "").strip()
        if text:
            blocks.append(f"{start} --> {end}\n{text}")
    return "\n\n".join(blocks) + "\n"


def segments_to_txt(segments: list[dict[str, Any]]) -> str:
    return "\n".join(str(seg.get("text") or "").strip() for seg in segments if str(seg.get("text") or "").strip())


def _locate_worker_script() -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    cand = base / "tools" / "whisper_worker_cli.py"
    if cand.exists():
        return cand
    return Path(__file__).resolve().with_name("whisper_worker_cli.py")


class WhisperRunner:
    """Streams real-time transcription segments from system Python faster-whisper."""

    def __init__(self, env: EnvInfo) -> None:
        self.env = env
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._proc: Optional[subprocess.Popen] = None
        self._running = False

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            proc = self._proc
        if proc is not None:
            _kill_proc_tree(proc)

    def run(
        self,
        media_path: str | Path,
        model_name: str = "small",
        language: str = "auto",
        task: str = "transcribe",
        device: str = "auto",
        on_event: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> dict[str, Any]:
        if not self.env.has_whisper:
            raise RuntimeError(NO_EARS)
        worker_script = _locate_worker_script()
        if not worker_script.exists():
            raise RuntimeError(f"Thiếu file worker: {worker_script}")

        with self._lock:
            self._running = True
            self._stop_event.clear()

        cmd = self.env.python(worker_script, "--input", str(media_path), "--model", model_name, "--language", language, "--task", task, "--device", device)

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env={**os.environ, "HF_HUB_DISABLE_SYMLINKS_WARNING": "1"},
            creationflags=CREATE_NO_WINDOW,
        )
        with self._lock:
            self._proc = proc

        segments: list[dict[str, Any]] = []
        meta_info: dict[str, Any] = {}
        err_msg = ""

        assert proc.stdout is not None
        for raw in proc.stdout:
            if self._stop_event.is_set():
                _kill_proc_tree(proc)
                break
            line = raw.strip()
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            etype = ev.get("event")
            if etype == "info":
                meta_info = ev
            elif etype == "segment":
                if ev.get("index") == 1:
                    segments.clear()  # the graphics card gave up half way: the worker starts over on the CPU
                segments.append(ev)
            elif etype == "error":
                err_msg = str(ev.get("error") or "Lỗi Whisper")
            if on_event:
                on_event(ev)

        stderr_txt = proc.stderr.read() if proc.stderr else ""
        rc = proc.wait()

        with self._lock:
            self._proc = None
            self._running = False

        if self._stop_event.is_set():
            return {"ok": False, "cancelled": True, "segments": segments, "error": "Đã dừng."}
        if rc != 0 or err_msg:
            return {"ok": False, "segments": segments, "error": err_msg or stderr_txt.strip() or f"Whisper mã lỗi {rc}"}

        return {
            "ok": True,
            "segments": segments,
            "info": meta_info,
            "srt": segments_to_srt(segments),
            "vtt": segments_to_vtt(segments),
            "txt": segments_to_txt(segments),
        }


def embed_srt_into_video(
    video_path: str | Path,
    srt_path: str | Path,
    dest_path: str | Path,
    env: EnvInfo,
    on_proc: Optional[Callable[[Optional[subprocess.Popen]], None]] = None,
) -> Path:
    """Add an .srt to an MP4 as a subtitle track the player can switch on and off."""
    if not env.ffmpeg_path:
        raise RuntimeError(NO_FFMPEG)
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = temp_name(dest)
    cmd = [
        env.ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(video_path),
        "-i", str(srt_path),
        "-map", "0:v", "-map", "0:a?", "-map", "1:0",
        "-c", "copy", "-c:s", "mov_text",
        "-movflags", "+faststart",
        str(part),
    ]
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
        if on_proc:
            on_proc(proc)
        _, messages = proc.communicate()
        if proc.returncode != 0 or not part.exists():
            raise RuntimeError(ffmpeg_problem(messages, proc.returncode))
        return put_in_place(part, dest)
    finally:
        drop(part)
