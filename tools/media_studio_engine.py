"""Step 6 Engine: Video Trimmer, Target-MB Compressor, Multi-Clip Merger & Frame Extractor."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from core.env_check import CREATE_NO_WINDOW, NO_FFMPEG, EnvInfo
from tools.export_file import ffmpeg_problem, read_messages
from tools.media_info import probe_video_size
from tools.video_cleaner_engine import _kill_proc_tree, inspect_video_metadata


def _utf8_env() -> dict[str, str]:
    e = os.environ.copy()
    e["PYTHONIOENCODING"] = "utf-8"
    e["PYTHONUTF8"] = "1"
    return e


# Sound and picture that every player and phone takes
_H264 = ["-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart"]
_ENCODE_AGAIN = 180  # seconds: a longer piece is copied even if it cannot begin exactly where it should


def _fit(side: int) -> str:
    """At most `side` on the short side, so a tall clip stays as sharp as a wide one. H.264 needs even numbers."""
    size = f"'if(gt(iw,ih),-2,min({side},iw))':'if(gt(iw,ih),min({side},ih),-2)'" if side else "iw:ih"
    return f"scale={size},crop=trunc(iw/2)*2:trunc(ih/2)*2"


class MediaStudioWorker:
    """Runs ffmpeg cut/compress/merge/frame jobs with live progress and clean cancellation."""

    def __init__(self, env: EnvInfo) -> None:
        self.env = env
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._proc: Optional[subprocess.Popen] = None
        self._running = False

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            proc = self._proc
        if proc is not None:
            _kill_proc_tree(proc)

    def _ffmpeg(self, *args: Any) -> list[str]:
        if not self.env.ffmpeg_path:
            raise RuntimeError(NO_FFMPEG)
        return [self.env.ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error", "-progress", "pipe:1", "-nostats", *map(str, args)]

    def _ask(self, src: str | Path, *args: str) -> dict[str, Any]:
        """What ffprobe says about a clip; {} if it says nothing."""
        res = subprocess.run([self.env.ffprobe_path or "ffprobe", "-v", "error", *args, "-of", "json", str(src)], capture_output=True, creationflags=CREATE_NO_WINDOW)
        try:
            return json.loads(res.stdout or b"{}")
        except ValueError:
            return {}

    def _run_ffmpeg_progress(
        self,
        cmd: list[str],
        expected_duration: float,
        on_progress: Optional[Callable[[float, str], None]] = None,
    ) -> tuple[int, str]:
        with self._lock:
            self._running = True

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
            self._proc = proc
        messages = read_messages(proc)

        cur_speed = ""
        last_emit = 0.0
        assert proc.stdout is not None
        for line in proc.stdout:
            if self._stop.is_set():
                _kill_proc_tree(proc)
                break
            s = line.strip()
            if s.startswith("speed="):
                v = s.split("=", 1)[1].strip()
                if v and v != "N/A":
                    cur_speed = v
            elif s.startswith("out_time_us=") and expected_duration > 0:
                try:
                    us = int(s.split("=", 1)[1].strip())
                    pct = max(0.0, min(99.5, (us / 1_000_000.0) / expected_duration * 100.0))
                    now = time.monotonic()
                    if on_progress and (now - last_emit) >= 0.12:
                        last_emit = now
                        on_progress(pct, cur_speed)
                except ValueError:
                    pass
            elif s == "progress=end" and on_progress:
                on_progress(100.0, cur_speed)

        rc = proc.wait()
        with self._lock:
            self._proc = None
            self._running = False
        return rc, messages()

    def cut_or_compress(
        self,
        src_path: str | Path,
        dest_path: str | Path,
        start_sec: float,
        end_sec: float,
        total_duration: float,
        mode: str = "copy",        # "copy" | "target_mb" | "crf"
        target_mb: float = 10.0,
        crf: int = 24,
        max_height: int = 0,       # 0 = keep original, or 1080 / 720 / 480
        on_progress: Optional[Callable[[float, str], None]] = None,
    ) -> dict[str, Any]:
        src = Path(src_path)
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)

        self._stop.clear()
        s_sec = max(0.0, float(start_sec))
        e_sec = float(end_sec) if end_sec and end_sec > s_sec else float(total_duration)
        clip_dur = max(0.2, e_sec - s_sec)
        note = ""
        if mode == "copy" and s_sec:
            # A copy can only begin at a key picture. ffmpeg hides what comes before the wanted moment, but Windows' own players show it
            found = self._ask(src, "-select_streams", "v:0", "-read_intervals", f"{s_sec}%+#1", "-show_entries", "packet=pts_time:stream=codec_name,pix_fmt")
            starts = [float(p["pts_time"]) for p in found.get("packets") or [] if p.get("pts_time")]
            stream = (found.get("streams") or [{}])[0]
            if starts and s_sec - starts[0] > 0.05:
                if clip_dur <= _ENCODE_AGAIN and (stream.get("codec_name"), stream.get("pix_fmt")) == ("h264", "yuv420p"):  # else colours could change
                    mode, crf = "crf", 18
                else:
                    note = "Vài phần mềm sẽ phát sớm hơn vài giây vì đây là cắt nhanh. Cần đúng từng giây thì chọn Nén theo chất lượng."

        cmd = self._ffmpeg("-ss", f"{s_sec:.3f}", "-i", src, "-t", f"{clip_dur:.3f}")
        side = int(max_height or 0)
        if mode == "copy":
            cmd += ["-c", "copy", "-movflags", "+faststart"]
        elif mode == "target_mb":
            total_kbps = (max(1.0, float(target_mb)) * 8192.0 * 0.92) / clip_dur
            audio_kbps = 96 if total_kbps < 700 else 128
            video_kbps = max(160, int(total_kbps - audio_kbps))
            if video_kbps < 900 and not side:  # with so little to spend a smaller picture stays sharper
                side = 720
            cmd += ["-vf", _fit(side), *_H264, "-b:v", f"{video_kbps}k", "-maxrate", f"{int(video_kbps * 1.25)}k", "-bufsize", f"{int(video_kbps * 2)}k", "-b:a", f"{audio_kbps}k"]
        else:
            cmd += ["-vf", _fit(side), *_H264, "-crf", str(max(16, min(35, int(crf)))), "-b:a", "128k"]

        cmd.append(str(dest))
        t0 = time.perf_counter()
        rc, err = self._run_ffmpeg_progress(cmd, clip_dur, on_progress)
        if self._stop.is_set():
            dest.unlink(missing_ok=True)
            return {"ok": False, "cancelled": True, "error": "Đã dừng."}
        if rc != 0 or not dest.exists():
            dest.unlink(missing_ok=True)
            if mode == "copy" and "not currently supported in container" in err:
                raise RuntimeError("Loại clip này không cắt nhanh được. Chọn Nén theo chất lượng rồi bấm lại nhé.")
            raise RuntimeError(ffmpeg_problem(err, rc))
        return {
            "ok": True,
            "output_path": str(dest),
            "output_name": dest.name,
            "size_bytes": dest.stat().st_size,
            "elapsed_ms": int(round((time.perf_counter() - t0) * 1000)),
            "note": note,
        }

    def _kind(self, src: str | Path) -> str:
        """What must be the same in clips that are joined without encoding: size, speed and codec alone are not enough."""
        entries = "stream=codec_type,codec_name,profile,width,height,pix_fmt,time_base,sample_rate,channels:stream_side_data=rotation"
        streams = self._ask(src, "-show_entries", entries).get("streams") or []
        return json.dumps([s for s in streams if s.get("codec_type") in ("video", "audio")], sort_keys=True)

    def merge_clips(
        self,
        clip_paths: list[str | Path],
        dest_path: str | Path,
        fast_copy: bool = False,
        on_progress: Optional[Callable[[float, str], None]] = None,
    ) -> dict[str, Any]:
        if len(clip_paths) < 2:
            raise ValueError("Cần ít nhất 2 clip để ghép.")

        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        self._stop.clear()
        infos = []
        for p in clip_paths:  # about a second each
            if self._stop.is_set():
                return {"ok": False, "cancelled": True, "error": "Đã dừng ghép clip."}
            infos.append(inspect_video_metadata(p, self.env))
        total_dur = sum(float(i.get("duration") or 0.0) for i in infos)
        t0 = time.perf_counter()
        note = ""
        if fast_copy and len({self._kind(p) for p in clip_paths}) > 1:
            fast_copy, note = False, "Các clip khác loại nhau nên app ghép kỹ thay vì ghép nhanh."

        if fast_copy:
            with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as tf:
                for p in clip_paths:
                    safe = str(Path(p).resolve()).replace("'", "'\\''")
                    tf.write(f"file '{safe}'\n")
                list_path = Path(tf.name)
            try:
                cmd = self._ffmpeg("-f", "concat", "-safe", "0", "-i", list_path, "-c", "copy", "-movflags", "+faststart", dest)
                rc, err = self._run_ffmpeg_progress(cmd, total_dur, on_progress)
            finally:
                list_path.unlink(missing_ok=True)
        else:
            # Universal normalized merge (handles mismatched resolutions, FPS, or silent clips!)
            shown_w, shown_h = probe_video_size(str(clip_paths[0]), self.env)
            w, h = max(2, int(shown_w) & ~1), max(2, int(shown_h) & ~1)
            rate = min(60, max(round(float(i.get("fps") or 30)) for i in infos))
            any_audio = any(i.get("has_audio") for i in infos)
            cmd = self._ffmpeg(*(arg for p in clip_paths for arg in ("-i", p)))

            fc_parts: list[str] = []
            concat_inputs: list[str] = []
            for idx, info in enumerate(infos):
                fc_parts.append(
                    f"[{idx}:v]scale='trunc(iw*if(sar,sar,1)/2)*2':ih,setsar=1,scale={w}:{h}:force_original_aspect_ratio=decrease,"
                    f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black,setsar=1,fps={rate},format=yuv420p[v{idx}]"
                )
                if any_audio:
                    if info.get("has_audio"):
                        fc_parts.append(f"[{idx}:a]aresample=44100,aformat=channel_layouts=stereo[a{idx}]")
                    else:
                        dur_s = max(0.1, float(info.get("duration") or 1.0))
                        fc_parts.append(f"anullsrc=r=44100:cl=stereo:d={dur_s:.3f}[a{idx}]")
                    concat_inputs.append(f"[v{idx}][a{idx}]")
                else:
                    concat_inputs.append(f"[v{idx}]")

            out = ["[vout]", "[aout]"] if any_audio else ["[vout]"]
            fc_parts.append(f"{''.join(concat_inputs)}concat=n={len(infos)}:v=1:a={len(out) - 1}{''.join(out)}")
            cmd += ["-filter_complex", ";".join(fc_parts), *(arg for label in out for arg in ("-map", label)), *_H264, "-crf", "20", "-b:a", "192k", str(dest)]
            rc, err = self._run_ffmpeg_progress(cmd, total_dur, on_progress)

        if self._stop.is_set():
            dest.unlink(missing_ok=True)
            return {"ok": False, "cancelled": True, "error": "Đã dừng ghép clip."}
        if rc != 0 or not dest.exists():
            dest.unlink(missing_ok=True)
            if fast_copy and "not currently supported in container" in err:
                raise RuntimeError("Các clip này không ghép nhanh được. Tắt Ghép nhanh rồi bấm lại nhé.")
            raise RuntimeError(ffmpeg_problem(err, rc))
        return {
            "ok": True,
            "output_path": str(dest),
            "output_name": dest.name,
            "size_bytes": dest.stat().st_size,
            "elapsed_ms": int(round((time.perf_counter() - t0) * 1000)),
            "note": note,
        }

    def extract_frames(
        self,
        src_path: str | Path,
        out_folder: str | Path,
        start_sec: float,
        end_sec: float,
        total_duration: float,
        fps: float = 1.0,         # 0 = single frame at start_sec
        img_format: str = "png",  # "png" | "jpg"
        on_progress: Optional[Callable[[float, str], None]] = None,
    ) -> dict[str, Any]:
        src = Path(src_path)
        folder = Path(out_folder)
        folder.mkdir(parents=True, exist_ok=True)
        ext = "jpg" if img_format == "jpg" else "png"
        sharp = ["-q:v", "2"] if ext == "jpg" else []
        self._stop.clear()

        s_sec = max(0.0, float(start_sec))
        if fps <= 0:
            dest_file = folder / f"{src.stem}_t{int(round(s_sec * 1000))}ms.{ext}"
            dest_file.unlink(missing_ok=True)
            for back in (0.0, 0.5, 3.0):  # at the very end there may be no picture any more: then the last one, as the preview shows it
                rc, err = self._run_ffmpeg_progress(self._ffmpeg("-ss", f"{max(0.0, s_sec - back):.3f}", "-i", src, "-frames:v", "1", *sharp, "-update", "1", dest_file), 0)
                if dest_file.exists():
                    return {"ok": True, "output_path": str(dest_file), "count": 1, "is_single": True}
            raise RuntimeError(ffmpeg_problem(err, rc))

        e_sec = float(end_sec) if end_sec and end_sec > s_sec else float(total_duration)
        clip_dur = max(0.2, e_sec - s_sec)
        pattern = str(folder).replace("%", "%%") + os.sep + f"frame_%04d.{ext}"
        every = f"fps={max(0.1, min(30.0, float(fps)))}:round=up"  # the first picture at the very start
        cmd = self._ffmpeg("-ss", f"{s_sec:.3f}", "-i", src, "-t", f"{clip_dur:.3f}", "-vf", every, *sharp, pattern)

        rc, err = self._run_ffmpeg_progress(cmd, clip_dur, on_progress)
        if self._stop.is_set():
            return {"ok": False, "cancelled": True, "error": "Đã dừng tách ảnh."}
        if rc != 0:
            raise RuntimeError(ffmpeg_problem(err, rc))
        files = sorted(folder.glob(f"frame_*.{ext}"))
        return {"ok": True, "output_path": str(folder), "count": len(files), "is_single": False}
