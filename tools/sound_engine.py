"""Step 11 engine: cleaner, clearer and evenly loud sound for clips and recordings, with music under the voice.

The picture of a video is copied as it is, only its sound is made anew.
"""

from __future__ import annotations

import base64
import re
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional, Sequence

from core.env_check import CREATE_NO_WINDOW, EnvInfo
from tools.dub_engine import ProcCb, ProgressCb, measure_lufs, run_ffmpeg
from tools.export_file import drop, ffmpeg_problem, put_in_place, temp_name
from tools.later import Later

np = Later("numpy")

SOUND_TYPES = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".opus", ".flac", ".wma"}
LOUDNESS = -14.0       # LUFS: what YouTube, TikTok and Spotify play at
PREVIEW_SEC = 12.0

_START = "aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:channel_layouts=stereo"
_DENOISE = {1: 12, 2: 20, 3: 32}  # how many dB the noise goes down
_SAMPLE = 28800                   # 0.6 s of nothing but noise, from which the filter learns
_LATE = 1198                      # the noise filter holds the sound back by so many samples
_CLEAR = (
    "equalizer=f=220:t=q:w=1:g=-2.5,equalizer=f=3200:t=q:w=1.2:g=4,treble=f=8500:g=2,"
    "acompressor=threshold=0.08:ratio=3:attack=8:release=180:makeup=1.6"
)
_EVEN_FRAMES = "asetnsamples=4096:p=0"  # the FLAC encoder fails if the first frame is a tiny one
_LIMIT = f"alimiter=limit=0.89:attack=3:release=60:level=0,{_EVEN_FRAMES}"
# Codec by type of file; a video of another type becomes .mkv, a sound file of another type .mp3
_VIDEO_CODEC = {ending: ["-c:a", "aac", "-b:a", "192k"] for ending in (".mp4", ".mov", ".m4v", ".mkv")} | {".webm": ["-c:a", "libopus", "-b:a", "160k"]}
_SOUND_CODEC = {
    ".mp3": ["-c:a", "libmp3lame", "-b:a", "256k"], ".wav": ["-c:a", "pcm_s16le"], ".flac": ["-c:a", "flac"],
    ".m4a": ["-c:a", "aac", "-b:a", "224k"], ".ogg": ["-c:a", "libvorbis", "-q:a", "6"], ".opus": ["-c:a", "libopus", "-b:a", "160k"],
}


@dataclass
class SoundOptions:
    denoise: int = 0          # 0 = off, 1 to 3
    clear: bool = False       # voice: less rumble, more edge
    even: bool = True         # the same loudness for every file
    music: str = ""           # a sound file that plays underneath, again and again until the end
    music_level: int = 50     # %
    duck: bool = True         # the music steps back while somebody speaks
    sound_only: bool = False  # of a video only the sound, as .mp3


def result_kind(src: Path, opts: SoundOptions) -> tuple[str, list[str]]:
    """(ending of the new file, how its sound is written)."""
    kind = src.suffix.lower()
    if kind in SOUND_TYPES:
        kind = kind if kind in _SOUND_CODEC else ".m4a" if kind == ".aac" else ".mp3"
        return kind, _SOUND_CODEC[kind]
    if opts.sound_only:
        return ".mp3", _SOUND_CODEC[".mp3"]
    kind = kind if kind in _VIDEO_CODEC else ".mkv"
    return kind, _VIDEO_CODEC[kind]


def facts(env: EnvInfo, src: Path) -> tuple[float, bool]:
    """(seconds, has it sound?)"""
    cp = subprocess.run(
        [env.ffprobe_path, "-v", "error", "-show_entries", "format=duration:stream=codec_type", "-of", "default=nw=1:nk=1", str(src)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, creationflags=CREATE_NO_WINDOW,
    )
    words = cp.stdout.split()
    if not words:
        raise RuntimeError("Không đọc được file này. File hỏng hoặc tải chưa xong.")
    seconds = [float(w) for w in words if re.fullmatch(r"\d+(\.\d+)?", w)]
    return (seconds[0] if seconds else 0.0), "audio" in words


@lru_cache(maxsize=8)
def _noise(ffmpeg: str, src: str, _stamp: float) -> Optional[tuple[float, float]]:
    """Where nobody speaks for 0.6 s (in the first five minutes), and how loud the noise is there in dB. None = nowhere."""
    cp = subprocess.run(
        [ffmpeg, "-v", "error", "-t", "300", "-i", src, "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "48000", "-f", "s16le", "pipe:1"],
        capture_output=True, creationflags=CREATE_NO_WINDOW,
    )
    tenths = np.frombuffer(cp.stdout[: len(cp.stdout) // 9600 * 9600], np.int16).reshape(-1, 4800)
    if len(tenths) < 10:
        return None
    level = np.array([20 * np.log10(np.sqrt(np.mean(np.square(t, dtype=np.float32))) / 32768 + 1e-6) for t in tenths])
    spans = np.lib.stride_tricks.sliding_window_view(level, _SAMPLE // 4800)
    top = spans.max(axis=1)
    # Steady, not the dead silence of an edited clip, and well below the voice: else it would learn to remove the voice
    fits = (top - spans.min(axis=1) < 8) & (top > -75) & (top < np.percentile(level, 95) - 8)
    if not fits.any():
        return None
    best = int(np.argmin(np.where(fits, top, 0.0)))
    return best / 10, float(top[best])


def _clean(
    env: EnvInfo, src: Path, part: Sequence[str], opts: SoundOptions, dest: Path, seconds: float,
    on_progress: ProgressCb, stop_event: Optional[threading.Event], on_proc: ProcCb,
) -> str:
    """The sound of src (or the part of it that the input options `part` name), without noise and clearer. Returns a note."""
    noise = _noise(env.ffmpeg_path, str(src), src.stat().st_mtime) if opts.denoise in _DENOISE else None
    chain = f"[0:a:0]{_START}"
    if noise:
        chain = (
            f"[1:a:0]{_START},apad=whole_len={_SAMPLE},atrim=end_sample={_SAMPLE}[noise];{chain}[all];[noise][all]concat=v=0:a=1,"
            "asendcmd=c='0 afftdn sn start;0.55 afftdn sn stop',highpass=f=75,"
            f"afftdn=nr={_DENOISE[opts.denoise]}:nf={max(-80.0, min(-20.0, noise[1] + 8)):.1f},"
            f"atrim=start_sample={_SAMPLE + _LATE},asetpts=PTS-STARTPTS"
        )
    elif opts.denoise in _DENOISE:
        chain += ",highpass=f=75"
    if opts.clear:
        chain += f",{_CLEAR}"
    cmd = [
        env.ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error", "-progress", "pipe:1", "-nostats", *part, "-i", str(src),
        *(["-ss", f"{noise[0]:.2f}", "-t", "0.8", "-i", str(src)] if noise else []),
        "-filter_complex", f"{chain},{_EVEN_FRAMES}[out]", "-map", "[out]", "-c:a", "flac", "-sample_fmt", "s16", str(dest),
    ]
    rc, err = run_ffmpeg(cmd, seconds, on_progress, stop_event, on_proc, "Đang lọc tiếng")
    if rc != 0 and not (stop_event and stop_event.is_set()):
        raise RuntimeError(ffmpeg_problem(err, rc))
    return "" if noise or not opts.denoise else "Tiếng nói hay nhạc kín cả file, không có đoạn nghỉ nào để app học tiếng ồn, nên chỉ bớt được tiếng ù."


def _gain(loud: Optional[float], goal: float) -> str:
    return f"volume={0.0 if loud is None else max(-24.0, min(24.0, goal - loud)):.2f}dB"


def _mix(
    env: EnvInfo, src: Path, part: Sequence[str], opts: SoundOptions, work: Path, seconds: float, has_sound: bool,
    on_progress: ProgressCb = None, stop_event: Optional[threading.Event] = None, on_proc: ProcCb = None,
) -> tuple[list[str], str]:
    """(ffmpeg arguments that make the new sound as [out]; input 0 is src, a note for the user)."""
    args, note, voice = [*part, "-i", str(src)], "", ""
    if has_sound:
        clean = work / "giong.flac"
        note = _clean(env, src, part, opts, clean, seconds, on_progress, stop_event, on_proc)
        args += ["-i", str(clean)]
        voice = "[1:a:0]" + (_gain(measure_lufs(env, clean, stop_event, on_proc), LOUDNESS) if opts.even or opts.music else "anull")
    if not opts.music:
        return [*args, "-filter_complex", f"{voice},{_LIMIT}[out]", "-map", "[out]"], note

    level = LOUDNESS - (28 - 0.24 * max(0, min(100, opts.music_level)) if voice else 2)
    music = f"[{2 if voice else 1}:a:0]{_START},{_gain(measure_lufs(env, Path(opts.music), stop_event, on_proc), level)}"
    if seconds > 5:
        music += f",afade=t=out:st={seconds - 2.5:.2f}:d=2.5"
    if not voice:
        graph = f"{music},{_LIMIT}[out]"
    elif opts.duck:
        graph = (
            f"{voice},apad,asplit[voice][key];{music}[bed];[bed][key]sidechaincompress=threshold=0.02:ratio=2.5:attack=60:release=900:knee=4[low];"
            f"[voice][low]amix=inputs=2:duration=shortest:normalize=0,{_LIMIT}[out]"
        )
    else:
        graph = f"{voice},apad[voice];{music}[bed];[voice][bed]amix=inputs=2:duration=shortest:normalize=0,{_LIMIT}[out]"
    return [*args, "-stream_loop", "-1", "-i", opts.music, "-filter_complex", graph, "-map", "[out]", "-t", f"{seconds:.3f}"], note


def improve(
    env: EnvInfo,
    src: Path,
    dest: Path,
    opts: SoundOptions,
    on_progress: ProgressCb = None,
    stop_event: Optional[threading.Event] = None,
    on_proc: ProcCb = None,
) -> dict[str, Any]:
    """Write src with its new sound to dest, whose ending comes from result_kind(). Returns {path, note}."""
    seconds, has_sound = facts(env, src)
    if not has_sound and not opts.music:
        raise RuntimeError("File này không có tiếng.")
    half = lambda base: (lambda pct, msg: on_progress(base + pct / 2, msg)) if on_progress else None
    part = temp_name(dest)
    kind, codec = result_kind(src, opts)
    video = src.suffix.lower() not in SOUND_TYPES and not opts.sound_only
    try:
        with tempfile.TemporaryDirectory(prefix="amthanh_", ignore_cleanup_errors=True) as work:
            mix, note = _mix(env, src, (), opts, Path(work), seconds, has_sound, half(0.0), stop_event, on_proc)
            # The cover of a song is a picture too; subtitles fit where they came from
            keep = ["-map", "0:v?", "-c:v", "copy"] if video or kind in (".mp3", ".m4a", ".flac") and not opts.sound_only else []
            if video and kind == src.suffix.lower():
                keep += ["-map", "0:s?", "-c:s", "copy"]
            if kind in (".mp4", ".mov", ".m4v", ".m4a"):
                keep += ["-movflags", "+faststart"]
            cmd = [env.ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error", "-progress", "pipe:1", "-nostats", *mix, *codec, *keep, str(part)]
            rc, err = (0, "") if stop_event and stop_event.is_set() else run_ffmpeg(cmd, seconds, half(50.0), stop_event, on_proc, "Đang ghi file mới")
        if stop_event and stop_event.is_set():
            raise InterruptedError("Đã dừng.")
        if rc != 0 or not part.exists():
            raise RuntimeError(ffmpeg_problem(err, rc))
        return {"path": str(put_in_place(part, dest)), "note": note}
    finally:
        drop(part)


def preview(env: EnvInfo, src: Path, at: float, opts: SoundOptions) -> dict[str, str]:
    """The same few seconds before and after, to compare."""
    place = ("-ss", f"{at:.2f}", "-t", f"{PREVIEW_SEC}")

    def listen(args: Sequence[str]) -> str:
        cp = subprocess.run(
            [env.ffmpeg_path, "-v", "error", *args, "-c:a", "libmp3lame", "-b:a", "192k", "-f", "mp3", "pipe:1"], capture_output=True, creationflags=CREATE_NO_WINDOW
        )
        if not cp.stdout:
            raise RuntimeError(ffmpeg_problem(cp.stderr.decode("utf-8", "replace"), cp.returncode))
        return "data:audio/mpeg;base64," + base64.b64encode(cp.stdout).decode("ascii")

    seconds, has_sound = facts(env, src)
    if not has_sound and not opts.music:
        raise RuntimeError("File này không có tiếng.")
    seconds = min(PREVIEW_SEC, max(0.5, seconds - at)) if seconds else PREVIEW_SEC
    with tempfile.TemporaryDirectory(prefix="amthanh_", ignore_cleanup_errors=True) as work:
        mix, note = _mix(env, src, place, opts, Path(work), seconds, has_sound)
        return {"before": listen([*place, "-i", str(src), "-map", "0:a:0", "-vn"]) if has_sound else "", "after": listen(mix), "note": note}
