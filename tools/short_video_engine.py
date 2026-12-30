"""Step 9 engine: short videos for TikTok, Shorts and Reels.

One ffmpeg run does it all: the picture goes into a tall frame, libass draws the title and the words
as they are spoken, the silent gaps are taken out, and the rest plays a little faster if wished.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional, Sequence


from core.env_check import CREATE_NO_WINDOW, EnvInfo
from tools.dub_engine import ProcCb, ProgressCb, run_ffmpeg
from tools.export_file import drop, ffmpeg_problem, put_in_place, temp_name
from tools.later import Later
from tools.media_info import probe_video_size
from tools.subtitle_cutter import Sentence, break_lines, cut_translation, spread_words
from tools.subtitle_style import ass_escape, ass_time, subtitles_filter
from tools.video_cleaner_engine import frame_data_url

np = Later("numpy")

FRAMES = {"9:16": (1080, 1920), "4:5": (1080, 1350), "1:1": (1080, 1080)}  # "keep": the size of the clip itself
COLOURS = {"yellow": "&H0000E6FF", "green": "&H0060F05A", "pink": "&H00B469FF"}  # the word that is being spoken (BGR)
SAMPLE_WORDS = "Chữ chạy theo lời"

# How silent gaps are cut: (shortest gap, what stays before a word, what stays after one), in seconds
CUTS = {"soft": (1.0, 0.18, 0.28), "normal": (0.55, 0.10, 0.18), "hard": (0.32, 0.06, 0.10)}
TICK = 0.02  # the loudness is looked at 50 times a second


@dataclass
class ShortOptions:
    frame: str = "9:16"   # 9:16 | 4:5 | 1:1 | keep
    look: str = "blur"    # blur | fill | black: what is done with the room around a wide picture
    shift: float = 0.5    # fill: the part that stays, 0 = left or top, 1 = right or bottom
    start: float = 0.0
    end: float = 0.0      # 0 = to the end of the clip
    cut: str = "off"      # off | soft | normal | hard
    speed: float = 1.0
    title: str = ""
    colour: str = "yellow"


# ---------------------------------------------------------------- silent gaps


def spoken_parts(env: EnvInfo, src: str | Path, start: float, length: float, cut: str) -> list[tuple[float, float]]:
    """The parts of the clip in which there is something to hear, in seconds after `start`. [] = nothing to cut."""
    cp = subprocess.run(
        [env.ffmpeg_path, "-v", "error", "-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", str(src), "-map", "0:a:0", "-vn",
         "-af", "aresample=8000:async=1:first_pts=0,highpass=f=100", "-ac", "1", "-f", "s16le", "pipe:1"],
        capture_output=True, creationflags=CREATE_NO_WINDOW,
    )
    size = int(8000 * TICK)
    pcm = np.frombuffer(cp.stdout[: len(cp.stdout) // (2 * size) * 2 * size], np.int16).reshape(-1, size).astype(np.float32) / 32768
    if len(pcm) < 50:
        return []
    level = 20 * np.log10(np.sqrt((pcm**2).mean(axis=1)) + 1e-6)
    level = np.convolve(np.pad(level, 2, mode="edge"), np.ones(5) / 5, mode="valid")
    quiet, loud = max(-65.0, float(np.percentile(level, 10))), float(np.percentile(level, 95))
    # Between the noise of the room and the voice, and well below the voice: soft words must stay
    heard = level > min(quiet + 0.35 * (loud - quiet), loud - 20)

    gap, before, after = CUTS[cut]
    edges = np.flatnonzero(np.diff(np.concatenate(([0], heard.astype(np.int8), [0]))))
    parts: list[list[float]] = []
    for a, b in zip(edges[::2] * TICK, edges[1::2] * TICK):
        if b - a < 0.08:  # a click
            continue
        if parts and a - parts[-1][1] < gap:
            parts[-1][1] = b
        else:
            parts.append([a, b])
    kept: list[tuple[float, float]] = []
    for a, b in parts:
        a, b = max(0.0, a - before), min(length, b + after)
        if kept and a <= kept[-1][1]:
            kept[-1] = (kept[-1][0], b)
        else:
            kept.append((a, b))
    return [] if not kept or sum(b - a for a, b in kept) > length - 0.3 else kept


# ---------------------------------------------------------------- words on the picture


def with_corrections(sentences: Sequence[Sentence], lines: Sequence[str]) -> list[Sentence]:
    """What the user made of the words, one line per sentence. As many words as before keep their times; no words, no sentence."""
    fixed: list[Sentence] = []
    for sentence, line in zip(sentences, lines):
        words = line.split()
        if line.strip() == sentence.text:
            fixed.append(sentence)
        elif len(words) == len(sentence.words):
            fixed.append(replace(sentence, text="", words=[replace(old, text=new) for old, new in zip(sentence.words, words)]))
        elif words:
            fixed.append(replace(sentence, text="", words=spread_words(line, sentence.start, sentence.end)))
    return fixed


def caption_cues(sentences: Sequence[Sentence], texts: Optional[Sequence[str]] = None) -> list[dict[str, Any]]:
    """A few words at a time, each with the moment it is spoken. texts: a translation, one line per sentence."""
    cues = cut_translation(sentences, texts, "big", "portrait")
    moments: list[float] = []  # one per letter of what was said
    if texts is None:
        for word in (w for s in sentences for w in s.words):
            letters = len("".join(word.text.split()))
            moments += [word.start + (word.end - word.start) * k / letters for k in range(letters)]
        if len(moments) != sum(len("".join(c["text"].split())) for c in cues):
            moments = []
    done = 0
    for cue in cues:
        if moments:
            cue["words"] = []
            for word in cue["text"].split():
                cue["words"].append((word, moments[done]))
                done += len(word)
        else:
            cue["words"] = [(w.text, w.start) for w in spread_words(cue["text"], cue["start"], cue["end"])]
    return cues


@lru_cache(maxsize=1)
def _type_face() -> tuple[str, Any, float]:
    """(name for libass, font to measure with, size for libass per em). Both have every Vietnamese letter."""
    from PIL import ImageFont

    for name, file, per_em in (("Segoe UI Black", "seguibl.ttf", 2724 / 2048), ("Arial", "arialbd.ttf", 2288 / 2048)):
        try:
            return name, ImageFont.truetype(file, 256), per_em
        except OSError:
            continue
    return "Arial", None, 2288 / 2048


def _width(text: str, em: float) -> float:
    font = _type_face()[1]
    return (font.getlength(text) / 256 if font else len(text) * 0.62) * em


def _title_rows(title: str, em: float, room: float) -> list[str]:
    """The title in rows that fit; the user's own line breaks stay."""
    rows: list[str] = []
    for line in filter(None, (" ".join(part.split()) for part in title.splitlines())):
        for wanted in range(1, 7):
            columns = max(4, len(line) // wanted + (4 if wanted > 1 else 1))
            parts = break_lines(line, columns, wanted).split("\n")
            if max(_width(p, em) for p in parts) <= room:
                break
        rows += parts
    return rows


def write_words(
    dest: Path, size: tuple[int, int], picture: tuple[int, int], cues: Sequence[dict[str, Any]], title: str, colour: str, seconds: float
) -> Path:
    """The title and the spoken words as an .ass file. picture: where the clip begins and ends in the frame, from top."""
    w, h = size
    top, bottom = picture
    name, _, per_em = _type_face()
    em = min(w * 0.085, h * 0.075)
    room = w * 0.88
    # Below a wide clip, but clear of the texts and buttons that the apps put at the foot of a tall one
    middle = min(max(bottom + 0.06 * h, 0.62 * h), 0.72 * h) if h > w * 1.2 else 0.84 * h
    look = "&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1"
    lines = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {w}", f"PlayResY: {h}", "WrapStyle: 2", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, "
        "StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Word,{name},{em * per_em:.0f},{look},{em * 0.1:.1f},{em * 0.04:.1f},5,0,0,0,-1", "",
        "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    if title.strip():
        bar = top - 0.09 * h  # what is free above the clip, without the strip that the apps use themselves
        above = bar > 0.08 * h
        letters = min(w * 0.068, h * 0.06)
        while True:
            rows = _title_rows(title, letters, room)
            tall = len(rows) * letters * 1.2
            if letters < w * 0.03 or tall <= (bar if above else 0.3 * h) and all(_width(r, letters) <= room for r in rows):
                break
            letters *= 0.93
        y = 0.09 * h + bar / 2 if above else (0.10 if h > w else 0.05) * h + tall / 2
        for k, row in enumerate(rows):
            at = y - tall / 2 + (k + 0.5) * letters * 1.2
            tags = f"\\an5\\pos({w / 2:.0f},{at:.0f})\\fs{letters * per_em:.0f}\\bord{letters * 0.1:.1f}\\shad{letters * 0.04:.1f}"
            lines.append(f"Dialogue: 1,{ass_time(0)},{ass_time(seconds + 5)},Word,,0,0,0,,{{{tags}}}{ass_escape(row)}")

    lit = COLOURS.get(colour, COLOURS["yellow"])
    for cue in cues:
        words = [(ass_escape(text), max(cue["start"], moment)) for text, moment in cue["words"]]
        fit = min(1.0, room / max(1.0, _width(cue["text"], em)))
        smaller = f"\\fs{em * per_em * fit:.0f}" if fit < 1 else ""
        for k in range(len(words)):
            begin = cue["start"] if k == 0 else words[k][1]
            end = words[k + 1][1] if k + 1 < len(words) else cue["end"]
            if end - begin < 0.01:
                continue
            pop = "\\fscx88\\fscy88\\t(0,90,\\fscx100\\fscy100)" if k == 0 else ""
            text = " ".join(f"{{\\c{lit}&}}{t}{{\\c&H00FFFFFF&}}" if i == k else t for i, (t, _) in enumerate(words))
            lines.append(
                f"Dialogue: 0,{ass_time(begin)},{ass_time(end)},Word,,0,0,0,,{{\\pos({w / 2:.0f},{middle:.0f}){smaller}{pop}}}{text}"
            )
    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return dest


# ---------------------------------------------------------------- the picture in its frame


@lru_cache(maxsize=4)
def _size(ffprobe: str, src: str, _stamp: float) -> tuple[int, int]:
    return probe_video_size(src, EnvInfo(ffprobe_path=ffprobe))


def _frame(env: EnvInfo, src: str | Path, opts: ShortOptions) -> tuple[tuple[int, int], tuple[int, int]]:
    """(size of the new video, where the clip begins and ends in it from top to bottom)."""
    width, height = _size(env.ffprobe_path or "", str(src), Path(src).stat().st_mtime)
    if width <= 0 or height <= 0:
        raise RuntimeError("Không đọc được hình của video này. File hỏng hoặc tải chưa xong.")
    w, h = FRAMES.get(opts.frame, (width, height))
    if opts.look == "fill" or opts.frame not in FRAMES:
        return (w, h), (0, h)
    shown = min(h, round(w * height / width))
    return (w, h), ((h - shown) // 2, (h + shown) // 2)


def _picture_filter(opts: ShortOptions, size: tuple[int, int]) -> str:
    """From the clip as it is to the frame, without the words."""
    w, h = size
    square = "scale=trunc(iw*sar/2)*2:trunc(ih/2)*2:out_range=tv,setsar=1"
    if opts.frame not in FRAMES:
        return f"{square},scale={w}:{h},format=yuv420p"
    if opts.look == "fill":
        shift = max(0.0, min(1.0, opts.shift))
        return f"{square},scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}:(iw-ow)*{shift:.3f}:(ih-oh)*{shift:.3f},format=yuv420p"
    inside = f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2"
    if opts.look == "black":
        return f"{square},{inside},pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,format=yuv420p"
    small = f"{w // 16 * 2}:{h // 16 * 2}"  # blurred small and drawn large: looks the same and takes a tenth of the time
    return (
        f"{square},format=yuv420p,split[near][far];"
        f"[far]scale={small}:force_original_aspect_ratio=increase,crop={small},gblur=sigma=5,"
        f"scale={w}:{h}:flags=bicubic,eq=brightness=-0.07:saturation=1.15[back];"
        f"[near]{inside}[front];[back][front]overlay=(W-w)/2:(H-h)/2,setsar=1"
    )


def _frames_per_second(env: EnvInfo, src: str | Path) -> tuple[int, bool]:
    """(the usual rate next to that of the clip, has it sound?)"""
    cp = subprocess.run(
        [env.ffprobe_path, "-v", "error", "-show_entries", "stream=codec_type,avg_frame_rate,r_frame_rate", "-of", "csv=p=0", str(src)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, creationflags=CREATE_NO_WINDOW,
    )
    rate = 30.0
    for num, den in re.findall(r"^video.*?,(\d+)/([1-9]\d*)\s*$", cp.stdout, re.MULTILINE)[:1]:
        rate = int(num) / int(den) or 30.0
    # Each of these divides 48000: that is what keeps sound and picture together, see make_short()
    return next((n for n in (24, 25, 30, 50) if rate <= n + 0.6), 60), "audio" in cp.stdout


def preview_short(
    env: EnvInfo, src: str | Path, at: float, opts: ShortOptions, words: bool, cues: Optional[Sequence[dict[str, Any]]] = None
) -> str:
    """One picture of the new video as a data URL. words: with what is said then, or with sample words while cues are not known."""
    size, picture = _frame(env, src, opts)
    work = Path(tempfile.mkdtemp(prefix="videongan_"))
    try:
        if words and cues is None:
            parts = SAMPLE_WORDS.split()
            cues = [{"start": 0.0, "end": 9.0, "text": SAMPLE_WORDS, "words": [(t, 0.0 if k < 2 else 8.0) for k, t in enumerate(parts)]}]
        elif words:
            now = at - opts.start - 0.5  # the picture stands at 0.5 s of its own little video
            cues = [
                {"start": max(0.0, c["start"] - now), "end": c["end"] - now, "text": c["text"], "words": [(t, m - now) for t, m in c["words"]]}
                for c in cues if c["start"] <= now + 0.5 < c["end"]
            ]
        else:
            cues = []
        chain = _picture_filter(opts, size)
        if cues or opts.title.strip():
            chain += "," + subtitles_filter(write_words(work / "chu.ass", size, picture, cues, opts.title, opts.colour, 9.0))
        return frame_data_url(src, env, at, ["-filter_complex", f"[0:v:0]setpts=PTS-STARTPTS+0.5/TB,{chain},scale=-2:'min(960,ih)'"])
    finally:
        shutil.rmtree(work, ignore_errors=True)


def make_short(
    env: EnvInfo,
    src: str | Path,
    dest: Path,
    opts: ShortOptions,
    length: float,
    cues: Sequence[dict[str, Any]] = (),
    on_progress: ProgressCb = None,
    stop_event: Optional[threading.Event] = None,
    on_proc: ProcCb = None,
) -> dict[str, Any]:
    """Write the new video. length: seconds of the clip that are used, from opts.start on."""
    size, picture = _frame(env, src, opts)
    fps, has_sound = _frames_per_second(env, src)
    speed = max(0.5, min(3.0, opts.speed))
    part = temp_name(dest)
    work = Path(tempfile.mkdtemp(prefix="videongan_"))
    try:
        kept = spoken_parts(env, src, opts.start, length, opts.cut) if has_sound and opts.cut in CUTS else []
        # The sound is dealt out in pieces as long as one picture, so the same numbers are kept of both and they stay together
        spans = [(round(a * fps), round(b * fps) - 1) for a, b in kept]
        chosen = "+".join(f"between(n,{a},{b})" for a, b in spans if b >= a)
        seconds = sum(b - a + 1 for a, b in spans) / fps if chosen else length

        video = f"[0:v:0]fps={fps}:start_time=0,{_picture_filter(opts, size)}"
        if cues or opts.title.strip():
            video += "," + subtitles_filter(write_words(work / "chu.ass", size, picture, cues, opts.title, opts.colour, length))
        sound = f"[0:a:0]aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:channel_layouts=stereo,asetnsamples={48000 // fps}"
        if chosen:
            video += f",select='{chosen}',setpts=N/({fps}*TB)"
            sound += f",aselect='{chosen}',asetpts=N/SR/TB"
        if speed != 1.0:
            video += f",setpts=PTS/{speed},fps={fps}"
            sound += f",atempo={speed}"
        graph = f"{video}[v]" + (f";{sound}[a]" if has_sound else "")
        if len(graph) > 24000:  # an hour of talk has hundreds of gaps: more than Windows takes in a command
            script = work / "loc.txt"
            script.write_text(graph, encoding="utf-8")
            graph_args = ["-/filter_complex", str(script)]
        else:
            graph_args = ["-filter_complex", graph]
        cmd = [
            env.ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error", "-progress", "pipe:1", "-nostats",
            "-ss", f"{opts.start:.3f}", "-t", f"{length:.3f}", "-i", str(src), *graph_args,
            "-map", "[v]", *(["-map", "[a]", "-c:a", "aac", "-b:a", "192k"] if has_sound else []),
            "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(part),
        ]
        rc, err = run_ffmpeg(cmd, seconds / speed, on_progress, stop_event, on_proc, "Đang dựng video")
        if stop_event and stop_event.is_set():
            raise InterruptedError("Đã dừng.")
        if rc != 0 or not part.exists():
            raise RuntimeError(ffmpeg_problem(err, rc))
        return {"path": str(put_in_place(part, dest)), "seconds": seconds / speed, "cut_seconds": length - seconds, "gaps": max(0, len(spans) - 1)}
    finally:
        drop(part)
        shutil.rmtree(work, ignore_errors=True)
