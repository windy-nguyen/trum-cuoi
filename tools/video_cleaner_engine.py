"""Step 2 Video Engine: AI Video Metadata/C2PA Inspector, Frame Scrubber, Delogo/Blur/Crop & Clean Export."""

from __future__ import annotations

import base64
import io
import json
import os
import re
import struct
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from PIL import Image

from core.env_check import CREATE_NO_WINDOW, NO_FFMPEG, EnvInfo
from tools.ai_cleaner_engine import RAW_MARKER_PATTERNS, _parse_c2pa_summary
from tools.export_file import drop, ffmpeg_problem, free_name, put_in_place, read_messages, temp_name
from tools.media_info import lies_on_its_side

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".flv"}


def _utf8_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def _kill_proc_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=2,  # on a busy PC it can hang; what follows ends the program at once
                creationflags=CREATE_NO_WINDOW,
            )
        else:
            proc.terminate()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _format_time(seconds: float) -> str:
    if not seconds or seconds < 0:
        return "0:00"
    total = int(round(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def _read_container_metadata_bytes(path: Path, max_bytes: int = 2 * 1024 * 1024) -> bytes:
    """Read container/metadata boxes from video files while skipping compressed MP4/MOV `mdat` payloads.

    Skipping `mdat` prevents random H.264/HEVC bitstream bytes from triggering false-positive
    AI provenance string hits while still capturing all ftyp/moov/meta/udta/uuid/C2PA boxes.
    """
    ext = path.suffix.lower()
    size = path.stat().st_size
    if ext in (".mp4", ".mov", ".m4v") and size >= 16:
        chunks: list[bytes] = []
        collected = 0
        try:
            with path.open("rb") as f:
                pos = 0
                while pos + 8 <= size and collected < max_bytes:
                    f.seek(pos)
                    hdr = f.read(8)
                    if len(hdr) < 8:
                        break
                    box_size, box_type = struct.unpack(">I4s", hdr)
                    hdr_len = 8
                    if box_size == 1:
                        ext_hdr = f.read(8)
                        if len(ext_hdr) < 8:
                            break
                        box_size = struct.unpack(">Q", ext_hdr)[0]
                        hdr_len = 16
                    elif box_size == 0:
                        box_size = size - pos
                    if box_size < hdr_len or pos + box_size > size:
                        break
                    if box_type != b"mdat":
                        read_len = min(box_size, max_bytes - collected)
                        f.seek(pos)
                        chunks.append(f.read(read_len))
                        collected += read_len
                    pos += box_size
            if chunks:
                return b"\n".join(chunks)
        except Exception:
            pass

    # Fallback for MKV / WebM / AVI: read head + tail headers (smaller 128KB window)
    chunk_size = 128 * 1024
    if size <= chunk_size * 2:
        return path.read_bytes()
    with path.open("rb") as f:
        head = f.read(chunk_size)
        f.seek(max(0, size - chunk_size))
        tail = f.read(chunk_size)
    return head + b"\n" + tail


def inspect_video_metadata(video_path: str | Path, env: EnvInfo) -> dict[str, Any]:
    """Inspect video streams, duration, container metadata, and C2PA/AI provenance boxes."""
    p = Path(video_path)
    if not p.exists():
        raise FileNotFoundError(f"Không tìm thấy video: {p}")

    ffprobe = env.ffprobe_path
    if not ffprobe and env.ffmpeg_path:
        cand = Path(env.ffmpeg_path).with_name("ffprobe.exe")
        if cand.exists():
            ffprobe = str(cand)
    if not ffprobe:
        raise RuntimeError(NO_FFMPEG)

    cmd = [
        ffprobe,
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(p),
    ]
    res = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        env=_utf8_env(),
        creationflags=CREATE_NO_WINDOW,
    )
    if res.returncode != 0 or not res.stdout.strip():
        raise RuntimeError(f"Không đọc được thông tin video: {p.name}")

    data = json.loads(res.stdout)
    fmt_info = data.get("format") or {}
    streams = data.get("streams") or []

    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not v_stream:
        raise RuntimeError("File này không có hình, chỉ có tiếng.")

    width = int(v_stream.get("width") or 0)
    height = int(v_stream.get("height") or 0)
    if lies_on_its_side(v_stream):  # ffmpeg turns the picture upright, so the regions are measured there too
        width, height = height, width
    v_codec = str(v_stream.get("codec_name") or "unknown").upper()
    a_codec = str(a_stream.get("codec_name") or "none").upper() if a_stream else "Không âm thanh"

    fps_raw = str(v_stream.get("r_frame_rate") or v_stream.get("avg_frame_rate") or "30/1")
    fps = 30.0
    if "/" in fps_raw:
        try:
            num, den = fps_raw.split("/", 1)
            fps = round(float(num) / max(float(den), 1.0), 2)
        except Exception:
            fps = 30.0

    try:
        duration = float(fmt_info.get("duration") or v_stream.get("duration") or 0.0)
    except (TypeError, ValueError):
        duration = 0.0

    tags: list[dict[str, str]] = []
    seen: set[str] = set()

    def _add_tag(source: str, key: str, value: str) -> None:
        sig = f"{source}:{key.lower()}"
        if sig in seen:
            return
        seen.add(sig)
        v_clean = str(value).replace("\x00", "").strip()
        if not v_clean:
            return
        if len(v_clean) > 140:
            v_clean = v_clean[:137] + "..."
        tags.append({"source": source, "key": key, "value": v_clean})

    # Format-level tags
    ignore_keys = {"major_brand", "minor_version", "compatible_brands"}
    for k, v in (fmt_info.get("tags") or {}).items():
        if str(k).lower() in ignore_keys:
            continue
        _add_tag("Container", str(k), str(v))

    # Stream-level tags (skip plain 'und' language and default generic handler names)
    for st in streams:
        st_type = "Video" if st.get("codec_type") == "video" else ("Audio" if st.get("codec_type") == "audio" else "Stream")
        for k, v in (st.get("tags") or {}).items():
            kl = str(k).lower()
            vs = str(v).strip()
            if kl == "language" and vs.lower() in ("und", "eng", "vie"):
                continue
            if kl == "vendor_id" and vs in ("[0][0][0][0]", ""):
                continue
            if kl == "handler_name" and vs in ("VideoHandler", "SoundHandler", "Core Media Video", "Core Media Audio"):
                continue
            _add_tag(st_type, str(k), vs)

    # Scan container metadata boxes (excluding compressed mdat) for C2PA / JUMBF / AI generator markers
    sample_bytes = _read_container_metadata_bytes(p)
    c2pa_info = _parse_c2pa_summary(sample_bytes)
    if c2pa_info:
        if c2pa_info.get("agent") or c2pa_info.get("model"):
            ag = c2pa_info.get("agent", "")
            md = c2pa_info.get("model", "")
            val = f"{ag} ({md})" if ag and md else (ag or md)
            _add_tag("C2PA", "AI / Công cụ tạo", val)
        if c2pa_info.get("issuer"):
            _add_tag("C2PA", "Dịch vụ ký số", c2pa_info["issuer"])
        if c2pa_info.get("source_type"):
            _add_tag("C2PA", "DigitalSourceType", c2pa_info["source_type"])
        if c2pa_info.get("created_at"):
            _add_tag("C2PA", "Thời gian tạo", c2pa_info["created_at"])
        if c2pa_info.get("has_unbound_watermark"):
            _add_tag("C2PA", "Watermark ẩn (action)", "c2pa.watermarked.unbound")

    lower_bytes = sample_bytes.lower()
    extra_video_markers = [
        (b"sora", "OpenAI Sora Signature"),
        (b"kling", "Kling AI Signature"),
        (b"runway", "Runway Signature"),
        (b"hailuo", "Hailuo / MiniMax Signature"),
        (b"luma", "Luma Dream Machine Signature"),
        (b"capcut", "CapCut Editor Signature"),
        (b"google veo", "Google Veo Signature"),
        (b"veo-", "Google Veo Signature"),
    ]
    for needle, label in list(RAW_MARKER_PATTERNS) + extra_video_markers:
        # Guard short strings like b"sora" / b"luma" / b"veo-" against binary false positives
        if len(needle) <= 4:
            if not re.search(rb"(?<![a-z0-9])" + re.escape(needle) + rb"(?![a-z0-9])", lower_bytes):
                continue
        elif needle.lower() not in lower_bytes:
            continue
        _add_tag("AI/Provenance", label, "Phát hiện trong cấu trúc file")

    return {
        "path": str(p),
        "name": p.name,
        "width": width,
        "height": height,
        "fps": fps,
        "duration": round(duration, 2),
        "duration_text": _format_time(duration),
        "v_codec": v_codec,
        "a_codec": a_codec,
        "has_audio": a_stream is not None,
        "size_bytes": p.stat().st_size,
        "metadata_count": len(tags),
        "metadata_tags": tags,
        "c2pa_summary": c2pa_info,
    }


def frame_data_url(video_path: str | Path, env: EnvInfo, time_sec: float, filter_args: list[str]) -> str:
    if not env.ffmpeg_path:
        raise RuntimeError(NO_FFMPEG)
    wanted = max(0.0, float(time_sec))
    error = ""
    # Nothing is left to show at the very end of a clip (the sound may even go on longer): take the picture shortly before
    for at in dict.fromkeys((wanted, max(0.0, wanted - 0.5), max(0.0, wanted - 3.0), 0.0)):
        res = subprocess.run(
            [env.ffmpeg_path, "-hide_banner", "-loglevel", "error", "-ss", f"{at:.3f}", "-i", str(video_path), *filter_args,
             "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "pipe:1"],
            capture_output=True,
            timeout=20,
            creationflags=CREATE_NO_WINDOW,
        )
        if res.returncode == 0 and res.stdout:
            break
        error = error or res.stderr.decode("utf-8", errors="replace").strip()
    else:
        raise RuntimeError(error or "Không trích được khung hình xem trước từ video.")

    with Image.open(io.BytesIO(res.stdout)) as im:
        preview = im.convert("RGB")
        if max(preview.size) > 1280:
            preview.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        preview.save(buf, format="JPEG", quality=91)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/jpeg;base64,{b64}"


def extract_video_frame_data_url(video_path: str | Path, env: EnvInfo, time_sec: float = 0.0) -> str:
    """One frame of the clip as a JPEG data URL."""
    return frame_data_url(video_path, env, time_sec, [])


def normalize_video_boxes(
    boxes: list[dict[str, float]],
    width: int,
    height: int,
    corner_preset: str = "none",
    corner_w_pct: float = 0.20,
    corner_h_pct: float = 0.11,
) -> list[dict[str, int]]:
    """Convert normalized [0..1] UI boxes or corner preset into clamped safe pixel rectangles."""
    px_boxes: list[dict[str, int]] = []

    if boxes:
        for b in boxes:
            x = int(round(float(b.get("x", 0.0)) * width))
            y = int(round(float(b.get("y", 0.0)) * height))
            w = int(round(float(b.get("w", 0.0)) * width))
            h = int(round(float(b.get("h", 0.0)) * height))
            if w < 6 or h < 6:
                continue
            # ffmpeg delogo requires box strictly inside frame with >=1px border (x>=1, y>=1, x+w<=W-1, y+h<=H-1)
            x = max(1, min(width - 8, x))
            y = max(1, min(height - 8, y))
            w = max(6, min(width - 1 - x, w))
            h = max(6, min(height - 1 - y, h))
            px_boxes.append({"x": x, "y": y, "w": w, "h": h})
    elif corner_preset in ("bottom_right", "bottom_left", "top_right", "top_left"):
        pw = max(0.05, min(0.50, float(corner_w_pct)))
        ph = max(0.04, min(0.35, float(corner_h_pct)))
        w = max(16, min(width - 2, int(round(width * pw))))
        h = max(16, min(height - 2, int(round(height * ph))))
        if corner_preset == "bottom_right":
            x, y = max(1, width - 1 - w), max(1, height - 1 - h)
        elif corner_preset == "bottom_left":
            x, y = 1, max(1, height - 1 - h)
        elif corner_preset == "top_right":
            x, y = max(1, width - 1 - w), 1
        else:
            x, y = 1, 1
        px_boxes.append({"x": x, "y": y, "w": w, "h": h})

    return px_boxes


def build_video_filter(
    px_boxes: list[dict[str, int]],
    height: int,
    removal_mode: str = "delogo",  # "delogo" | "blur" | "crop_bottom" | "crop_top"
    crop_pct: float = 0.10,
) -> tuple[Optional[str], bool]:
    """Build ffmpeg -vf or -filter_complex string. Returns (filter_str, is_complex)."""
    if removal_mode == "crop_bottom":
        cut = max(8, int(round(height * max(0.04, min(0.30, float(crop_pct))))))
        new_h = max(32, (height - cut) & ~1)
        return f"crop=iw:{new_h}:0:0", False

    if removal_mode == "crop_top":
        cut = max(8, int(round(height * max(0.04, min(0.30, float(crop_pct))))))
        new_h = max(32, (height - cut) & ~1)
        y_off = height - new_h
        return f"crop=iw:{new_h}:0:{y_off}", False

    if not px_boxes:
        return None, False

    if removal_mode == "blur":
        # Smooth frosted boxblur overlay for each selected rectangle
        parts: list[str] = []
        cur = "[0:v]"
        for i, b in enumerate(px_boxes):
            side = min(b["w"], b["h"])
            rad = min(max(6, min(20, side // 4)), side // 2 - 1)  # boxblur refuses a radius of half the side
            parts.append(f"{cur}split=2[base{i}][src{i}]")
            parts.append(f"[src{i}]format=yuv444p,crop={b['w']}:{b['h']}:{b['x']}:{b['y']},boxblur={rad}:2[blur{i}]")
            nxt = "[vout]" if i == len(px_boxes) - 1 else f"[tmp{i}]"
            parts.append(f"[base{i}][blur{i}]overlay={b['x']}:{b['y']}{nxt}")
            cur = nxt
        return ";".join(parts), True

    # Default: delogo chain (fast bilinear interpolation across watermark boundary)
    chain = [f"delogo=x={b['x']}:y={b['y']}:w={b['w']}:h={b['h']}" for b in px_boxes]
    return ",".join(chain), False


def preview_video_frame_cleaned(
    video_path: str | Path,
    env: EnvInfo,
    width: int,
    height: int,
    time_sec: float,
    boxes: list[dict[str, float]],
    corner_preset: str = "none",
    corner_w_pct: float = 0.20,
    corner_h_pct: float = 0.11,
    removal_mode: str = "delogo",
    crop_pct: float = 0.10,
) -> str:
    """Render 1 filtered preview frame in ~150ms for instant Before/After comparison."""
    px_boxes = normalize_video_boxes(boxes, width, height, corner_preset, corner_w_pct, corner_h_pct)
    flt, is_complex = build_video_filter(px_boxes, height, removal_mode, crop_pct)
    if is_complex:
        return frame_data_url(video_path, env, time_sec, ["-filter_complex", flt, "-map", "[vout]"])
    return frame_data_url(video_path, env, time_sec, ["-vf", flt] if flt else [])


class VideoCleanWorker:
    """Background ffmpeg worker with real-time progress streaming and clean cancellation."""

    def __init__(self, env: EnvInfo) -> None:
        self.env = env
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._active_proc: Optional[subprocess.Popen] = None
        self._running = False

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            proc = self._active_proc
        if proc is not None:
            _kill_proc_tree(proc)

    def run_single(
        self,
        src_path: str | Path,
        dest_path: str | Path,
        width: int,
        height: int,
        duration: float,
        has_audio: bool,
        boxes: list[dict[str, float]],
        corner_preset: str = "none",
        corner_w_pct: float = 0.20,
        corner_h_pct: float = 0.11,
        removal_mode: str = "delogo",
        crop_pct: float = 0.10,
        force_reencode: bool = False,
        on_progress: Optional[Callable[[float, str], None]] = None,
    ) -> dict[str, Any]:
        """Run ffmpeg cleanly to strip all metadata/C2PA + optionally remove visible watermark."""
        if not self.env.ffmpeg_path:
            raise RuntimeError(NO_FFMPEG)

        src = Path(src_path)
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.suffix.lower() not in (".mp4", ".mov", ".mkv", ".webm"):
            dest = dest.with_suffix(".mp4")

        px_boxes = normalize_video_boxes(boxes, width, height, corner_preset, corner_w_pct, corner_h_pct)
        flt, is_complex = build_video_filter(px_boxes, height, removal_mode, crop_pct)
        needs_reencode = bool(flt) or bool(force_reencode)
        if needs_reencode:  # H.264 takes even sides only: an odd clip loses one row or column
            even = "crop=trunc(iw/2)*2:trunc(ih/2)*2"
            flt = flt.replace("[vout]", f",{even}[vout]") if is_complex else f"{flt},{even}" if flt else even

        cmd: list[str] = [
            self.env.ffmpeg_path,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-progress",
            "pipe:1",
            "-nostats",
            "-i",
            str(src),
            "-map_metadata",
            "-1",
            "-map_chapters",
            "-1",
            "-fflags",
            "+bitexact",
        ]

        if flt:
            if is_complex:
                cmd.extend(["-filter_complex", flt, "-map", "[vout]"])
                if has_audio:
                    cmd.extend(["-map", "0:a?"])
            else:
                cmd.extend(["-map", "0:v:0"])
                if has_audio:
                    cmd.extend(["-map", "0:a?"])
                cmd.extend(["-vf", flt])
        else:
            cmd.extend(["-map", "0:v:0"])
            if has_audio:
                cmd.extend(["-map", "0:a?"])

        if needs_reencode:
            cmd.extend(
                [
                    "-c:v",
                    "libx264",
                    "-preset",
                    "fast",
                    "-crf",
                    "18",
                    "-pix_fmt",
                    "yuv420p",
                    "-x264-params",
                    "no-info=1",
                    "-flags:v",
                    "+bitexact",
                    "-metadata",
                    "encoder=",
                    "-metadata:s:v:0",
                    "encoder=",
                ]
            )
            if has_audio:
                cmd.extend(["-c:a", "aac", "-b:a", "192k", "-flags:a", "+bitexact", "-metadata:s:a:0", "encoder="])
        else:
            # Ultra-fast zero-loss remux stripping all container metadata & C2PA boxes
            cmd.extend(["-c", "copy", "-metadata", "encoder="])

        if dest.suffix.lower() in (".mp4", ".mov"):
            cmd.extend(["-movflags", "+faststart"])

        part = temp_name(dest)  # the cleaned clip of an earlier run stays until this one is complete
        cmd.append(str(part))

        with self._lock:
            self._running = True
            self._stop_event.clear()

        t0 = time.perf_counter()
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=_utf8_env(),
            creationflags=CREATE_NO_WINDOW,
        )
        with self._lock:
            self._active_proc = proc
        messages = read_messages(proc)

        cur_speed = ""
        last_emit = 0.0
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            if self._stop_event.is_set():
                _kill_proc_tree(proc)
                break
            line = raw_line.strip()
            if line.startswith("speed="):
                val = line.split("=", 1)[1].strip()
                if val and val != "N/A":
                    cur_speed = val
            elif line.startswith("out_time_us=") and duration > 0:
                try:
                    us = int(line.split("=", 1)[1].strip())
                    pct = max(0.0, min(99.5, (us / 1_000_000.0) / duration * 100.0))
                    now = time.monotonic()
                    if on_progress and (now - last_emit) >= 0.12:
                        last_emit = now
                        on_progress(pct, cur_speed)
                except ValueError:
                    pass
            elif line == "progress=end" and on_progress:
                on_progress(100.0, cur_speed)

        rc = proc.wait()

        with self._lock:
            self._active_proc = None
            self._running = False

        if self._stop_event.is_set():
            drop(part)
            return {"ok": False, "cancelled": True, "error": "Đã dừng."}

        if rc != 0 or not part.exists():
            drop(part)
            said = messages()
            if not needs_reencode and re.search(r"Could not find tag for codec|not currently supported in container", said):
                # An MP4 cannot hold the picture or sound of this clip (WebM, old AVI) as it is
                return self.run_single(src, dest, width, height, duration, has_audio, [], force_reencode=True, on_progress=on_progress)
            raise RuntimeError(ffmpeg_problem(said, rc))
        dest = put_in_place(part, free_name(dest))

        after_meta = inspect_video_metadata(dest, self.env)
        elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
        return {
            "ok": True,
            "output_path": str(dest),
            "output_name": dest.name,
            "size_bytes": dest.stat().st_size,
            "after_metadata_count": after_meta["metadata_count"],
            "reencoded": needs_reencode,
            "elapsed_ms": elapsed_ms,
        }
