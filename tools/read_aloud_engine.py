"""Step 10 engine: a written text becomes a sound file, read by the voices that also dub videos in Step 8."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import threading
import unicodedata
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional

from core.env_check import CREATE_NO_WINDOW, NO_FFMPEG, EnvInfo
from tools.ai_cleaner_engine import TextCleanOptions, clean_ai_text
from tools.dub_engine import (
    BYTES_PER_SEC, GOOGLE_BASE_TEMPO, SAMPLE_RATE, ProcCb, ProgressCb, decode_clip, measure_lufs, resolve_voices, split_text, voice_units,
)
from tools.export_file import drop, ffmpeg_problem, put_in_place, temp_name
from tools.subtitle_cutter import build_sentences, cut_original
from tools.whisper_engine import segments_to_srt

PIECE_CHARS = 240        # read in one go: a sentence or two, so that the voice keeps its melody
PAUSE_SENTENCE = 0.22    # between two pieces of a paragraph
PAUSE_PARAGRAPH = 0.6
LOUDNESS = -16.0         # LUFS, loud enough for a phone

# "Nam: Chào bạn" at the start of a line: another voice reads that line
_SPEAKER = re.compile(r"^\s*(nam|nữ|google)\s*[:：]\s*(?=\S)", re.IGNORECASE)
_SPEAKERS = {"nam": "male", "nữ": "female", "google": "google"}


def script_of(text: str, voice: str) -> list[dict[str, Any]]:
    """The text in pieces to be read: {text, voice, last: is it the end of a paragraph?}."""
    plain = clean_ai_text(unicodedata.normalize("NFC", text), TextCleanOptions(normalize_typography=False, strip_markdown=True))["cleaned_text"]
    pieces: list[dict[str, Any]] = []
    for line in plain.split("\n"):
        speaker = _SPEAKER.match(line)
        if speaker:
            line = line[speaker.end():]
        line = "".join(ch if ch not in "\ufe0f\u200d" and unicodedata.category(ch) not in ("So", "Sk", "Co") else " " for ch in line)
        if not re.search(r"[^\W_]", line):
            continue
        parts = split_text(" ".join(line.split()), PIECE_CHARS)
        for k, part in enumerate(parts):
            pieces.append({"text": part, "voice": _SPEAKERS[speaker.group(1).lower()] if speaker else voice, "last": k == len(parts) - 1})
    return pieces


def read_aloud(
    env: EnvInfo,
    text: str,
    dest: Path,
    lang: str = "vi",
    voice: str = "female",      # female | male | google
    speed: float = 1.0,
    pitch: int = 0,             # Hz, the Microsoft voices only
    subtitles: bool = False,
    on_progress: ProgressCb = None,
    stop_event: Optional[threading.Event] = None,
    on_proc: ProcCb = None,
) -> dict[str, Any]:
    """Read the text into dest (.mp3 or .wav). Returns {path, srt_path, seconds, lost, note}."""
    pieces = script_of(text, voice)
    if not pieces:
        raise RuntimeError("Chưa có chữ nào để đọc.")
    if not env.has_ffmpeg:
        raise RuntimeError(NO_FFMPEG)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = temp_name(dest)
    work = Path(tempfile.mkdtemp(prefix="docchu_"))
    note = ""
    try:
        sounds: dict[int, bytes] = {}
        done = 0
        for choice in dict.fromkeys(p["voice"] for p in pieces):
            units = [{"index": i, "text": p["text"], "native_rate": speed, "pitch": pitch} for i, p in enumerate(pieces) if p["voice"] == choice]
            folder = work / choice
            folder.mkdir()
            share = len(units) / len(pieces)
            tell = (lambda pct, msg, base=done, share=share: on_progress((base + pct * share) * 0.85, msg.rstrip("."))) if on_progress else None
            made, used, problem = voice_units(env, units, *resolve_voices(lang, choice), folder, tell, stop_event, on_proc)
            if problem:
                note = f"Chưa dùng được giọng đã chọn nên app đọc bằng giọng {used.label}."
            tempo = GOOGLE_BASE_TEMPO * speed if used.provider == "google" else 1.0
            with ThreadPoolExecutor(max_workers=4) as pool:
                clips = pool.map(lambda u: decode_clip(env, made.clips.get(u["index"], []), tempo), units)
                sounds.update((u["index"], pcm) for u, pcm in zip(units, clips) if pcm)
            done += 100 * share
        if stop_event and stop_event.is_set():
            raise InterruptedError("Đã dừng.")
        if not sounds:
            raise RuntimeError("Giọng này không đọc được đoạn chữ của bạn. Kiểm tra lại ngôn ngữ của giọng đọc.")

        whole = work / "doc.wav"
        spoken: list[dict[str, Any]] = []
        with wave.open(str(whole), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(SAMPLE_RATE)
            at = 0.0
            for i, piece in enumerate(pieces):
                if i not in sounds:
                    continue
                out.writeframes(sounds[i])
                length = len(sounds[i]) / BYTES_PER_SEC
                spoken.append({"start": at, "end": at + length, "text": piece["text"]})
                pause = int((PAUSE_PARAGRAPH if piece["last"] else PAUSE_SENTENCE) / speed * SAMPLE_RATE)
                out.writeframes(b"\x00\x00" * pause)
                at += length + pause / SAMPLE_RATE

        if on_progress:
            on_progress(92.0, "Đang ghi file")
        loud = measure_lufs(env, whole, stop_event, on_proc)
        gain = 0.0 if loud is None else max(-6.0, min(15.0, LOUDNESS - loud))
        codec = ["-c:a", "pcm_s16le"] if dest.suffix.lower() == ".wav" else ["-c:a", "libmp3lame", "-b:a", "192k"]
        cp = subprocess.run(
            [env.ffmpeg_path, "-y", "-v", "error", "-i", str(whole), "-af", f"volume={gain:.2f}dB,alimiter=limit=0.9:level=0,aresample=44100", *codec, str(part)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=CREATE_NO_WINDOW,
        )
        if cp.returncode != 0 or not part.exists():
            raise RuntimeError(ffmpeg_problem(cp.stderr, cp.returncode))
        path = put_in_place(part, dest)
        srt_path = ""
        if subtitles:
            srt = path.with_suffix(".srt")
            srt.write_text(segments_to_srt(cut_original(build_sentences(spoken))), encoding="utf-8")
            srt_path = str(srt)
        return {"path": str(path), "srt_path": srt_path, "seconds": at, "lost": len(pieces) - len(sounds), "note": note}
    finally:
        drop(part)
        shutil.rmtree(work, ignore_errors=True)
