"""Step 8 add-on: AI voice-over (lồng tiếng).

Subtitle lines -> spoken sentences (Edge neural voice, Google voice as fallback) -> each
sentence fitted to its time slot -> loudness matched to the clip -> original sound ducked
exactly while someone speaks -> MP4 (optionally with the subtitles burned in).
"""

from __future__ import annotations

import json
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import wave
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from core.env_check import CREATE_NO_WINDOW, NO_FFMPEG, EnvInfo
from tools.export_file import drop, ffmpeg_problem, put_in_place, read_messages, temp_name
from tools.media_info import probe_video_size
from tools.subtitle_style import subtitles_filter, write_ass
from tools.video_cleaner_engine import _kill_proc_tree
from tools.vietsub_engine import parse_srt_or_vtt

SAMPLE_RATE = 24000            # both TTS services deliver 24 kHz mono
BYTES_PER_SEC = SAMPLE_RATE * 2
MIN_GAP_SEC = 0.06             # breathing room between two voiced sentences

# Sentence building: subtitle lines that belong to one spoken sentence are read in one go.
GROUP_MAX_GAP = 0.45
GROUP_MAX_SPAN = 10.0
GROUP_MAX_CHARS = 220
JOIN_AHEAD_SEC = 0.5           # ...but only while the voice is still busy when the next line comes up

# Speed limits. Edge speaks faster natively (cleaner than stretching); the rest is time-stretch.
EDGE_MAX_NATIVE_RATE = 1.35
MAX_SPEED = {"edge": 1.5, "google": 1.6}
GOOGLE_BASE_TEMPO = 1.15       # the Google voice is slow-paced; everyone speeds it up a little
GOOGLE_CHUNK_CHARS = 180       # translate_tts refuses requests longer than ~200 characters

# The last words must be heard before the picture ends. If they do not fit, the last few sentences
# may begin a little before their subtitle, and as a last resort they are read faster still.
TAIL_SENTENCES = 4
TAIL_MAX_EARLY = 1.5
TAIL_MAX_SPEED = 2.0

# Ducking: a silent "key" track holds a constant level while anyone speaks; a compressor
# keyed on it lowers the original sound by an exact amount and lets it come back in pauses.
DUCK_THRESHOLD = 0.002
DUCK_RATIO = 20.0
DUCK_HOLD_SEC = 1.2            # pauses shorter than this stay ducked (no pumping)
KEY_RATE = 8000

LOUDNESS_PROBE_SEC = 1200      # measure at most the first 20 minutes of the original

_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
_SENT_END = re.compile(r"[.!?…。！？][\"'”’)\]]*$")

ProgressCb = Optional[Callable[[float, str], None]]
ProcCb = Optional[Callable[[Optional[subprocess.Popen]], None]]


@dataclass(frozen=True)
class VoiceSpec:
    provider: str   # "edge" | "google"
    voice_id: str   # Edge voice name, or Google language code
    label: str      # name shown to the user
    lang: str       # normalized language key (vi, en, zh...)


# (female, male) Edge neural voices per target language: (voice id, display name)
EDGE_VOICES: dict[str, tuple[tuple[str, str], tuple[str, str]]] = {
    "vi": (("vi-VN-HoaiMyNeural", "Hoài My"), ("vi-VN-NamMinhNeural", "Nam Minh")),
    "en": (("en-US-AriaNeural", "Aria"), ("en-US-GuyNeural", "Guy")),
    "zh": (("zh-CN-XiaoxiaoNeural", "Xiaoxiao"), ("zh-CN-YunxiNeural", "Yunxi")),
    "ja": (("ja-JP-NanamiNeural", "Nanami"), ("ja-JP-KeitaNeural", "Keita")),
    "ko": (("ko-KR-SunHiNeural", "SunHi"), ("ko-KR-InJoonNeural", "InJoon")),
    "fr": (("fr-FR-DeniseNeural", "Denise"), ("fr-FR-HenriNeural", "Henri")),
    "de": (("de-DE-KatjaNeural", "Katja"), ("de-DE-ConradNeural", "Conrad")),
    "ru": (("ru-RU-SvetlanaNeural", "Svetlana"), ("ru-RU-DmitryNeural", "Dmitry")),
    "th": (("th-TH-PremwadeeNeural", "Premwadee"), ("th-TH-NiwatNeural", "Niwat")),
}
GOOGLE_LANGS = {"vi": "vi", "en": "en", "zh": "zh-CN", "ja": "ja", "ko": "ko", "fr": "fr", "de": "de", "ru": "ru", "th": "th"}
# Rough reading speed (characters per second) used only to pre-pick an Edge speaking rate.
CHARS_PER_SEC = {"vi": 19.0, "en": 17.0, "zh": 6.0, "ja": 9.0, "ko": 8.0, "fr": 17.0, "de": 16.0, "ru": 16.0, "th": 15.0}

_PREVIEW_TEXT = {
    "vi": "Xin chào, đây là giọng đọc sẽ lồng tiếng cho video của bạn.",
    "en": "Hello, this is the voice that will dub your video.",
    "zh": "你好，这是将为你的视频配音的声音。",
    "ja": "こんにちは、これはあなたの動画を吹き替える声です。",
    "ko": "안녕하세요, 영상 더빙에 사용될 목소리입니다.",
}


def _lang_key(lang: str) -> str:
    key = (lang or "vi").lower().split("-")[0]
    return key if key in EDGE_VOICES else "vi"


def resolve_voices(lang: str, choice: str) -> tuple[VoiceSpec, Optional[VoiceSpec]]:
    """Map the UI choice (female | male | google) to (primary voice, fallback voice)."""
    key = _lang_key(lang)
    google = VoiceSpec("google", GOOGLE_LANGS[key], "Chị Google" if key == "vi" else "Google", key)
    if choice == "google":
        return google, None
    female, male = EDGE_VOICES[key]
    voice_id, name = male if choice == "male" else female
    return VoiceSpec("edge", voice_id, name, key), google


def voice_choices() -> dict[str, list[dict[str, str]]]:
    """Voice menu per target language, for the UI."""
    out: dict[str, list[dict[str, str]]] = {}
    for key, (female, male) in EDGE_VOICES.items():
        out[key] = [
            {"id": "female", "label": f"Nữ — {female[1]}"},
            {"id": "male", "label": f"Nam — {male[1]}"},
            {"id": "google", "label": "Nữ — Chị Google" if key == "vi" else "Google"},
        ]
    return out


def _check_stop(stop_event: Optional[threading.Event]) -> None:
    if stop_event and stop_event.is_set():
        raise InterruptedError("Đã dừng lồng tiếng.")


def _pause(stop_event: Optional[threading.Event], seconds: float) -> None:
    if stop_event:
        stop_event.wait(seconds)
    else:
        time.sleep(seconds)


# ---------------------------------------------------------------- text -> spoken sentences


# (cười), (nhạc nổi lên), (sighs): sounds that are described, not words that are spoken
_SOUND_CUE = re.compile(
    r"\b(?:tiếng|nhạc|cười|khóc|vỗ tay|cổ vũ|thở|hét|gào|gầm|rên|ho|hắt hơi|hắng giọng|im lặng|thì thầm|lầm bầm|huýt|chuông|còi|gõ cửa"
    r"|ầm ầm|rít|hú|sủa|hót|sấm|động cơ|nói bằng"
    r"|music|song|applause|silence|inaudible|indistinct|speaking|phone|door|bell"
    r"|(?:laugh|sigh|gasp|cough|chuckl|scream|whisper|cheer|groan|sob|sniff|pant|grunt|bark|ring|beep|yell|shout|giggl|clear|cry|cries)\w*)\b"
    r"|笑|哭|音乐|音樂|音楽|掌声|掌聲|拍手",
    re.IGNORECASE,
)


def _read_brackets(m: re.Match[str]) -> str:
    """(...): a side remark inside a sentence is read, "(tiếng cửa mở)" is left out.

    Subtitles for the deaf put sounds on a line of their own or in front of a sentence, where a remark hardly ever stands.
    """
    inner = m.group(1).strip()
    before, after = m.string[: m.start()].rstrip(" -–—"), m.string[m.end() :].strip(" .!?…")
    words, sound = len(inner.split()), bool(_SOUND_CUE.search(inner))
    in_sentence = before and before[-1] not in ".!?…"
    if not inner or words <= 5 and (sound or not in_sentence) or words <= 12 and sound and not in_sentence:
        return " "
    if not before and not after or m.string[: m.start()][-1:].isalnum():  # the whole line, or "f(x)", "anh(chị)"
        return f" {inner} "
    return f"\0 {inner}\0 "  # \0: a comma, where the text has no mark of its own


_NO_COMMA_NEEDED = re.compile(r"^\0|\0 (?=[,.;:!?…]|$)|(?<=[,.;:!?…])\0")


def _speakable(text: str) -> str:
    """Flatten a subtitle line and drop what has nothing to read aloud (♪, [Music], emoji, link tails)."""
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    t = re.sub(r"[\[【][^\]】]{0,80}[\]】]", " ", t)  # [Nhạc]
    t = re.sub(r"[(（]([^()（）]*)[)）]", _read_brackets, t)
    t = re.sub(r"https?://(?:www\.)?([^/\s]+)\S*", r"\1", t)  # of a link only the name of the site
    t = "".join(ch for ch in t if ord(ch) < 0x2190 or ch not in "\ufe0f\u200d" and unicodedata.category(ch) not in ("So", "Sk", "Co"))
    t = re.sub(r"\s+", " ", re.sub(r"\s*(?:\0\s*)+", "\0 ", t))
    t = _NO_COMMA_NEEDED.sub("", t).replace("\0", ",").replace(" ,", ",").lstrip(" ,-–—").rstrip(" -–—")
    return t if re.search(r"[^\W_]", t) else ""


def build_units(segments: list[dict[str, Any]], lang: str = "vi") -> list[dict[str, Any]]:
    """Subtitle lines -> spoken sentences. Lines that run on without a pause or a full stop
    are joined so the voice reads them as one sentence instead of choppy fragments. A line that
    comes up when the voice has long finished the one before starts at its own time: film
    subtitles without full stops would else be spoken seconds before they are seen."""
    pace = CHARS_PER_SEC.get(_lang_key(lang), 17.0)
    lines: list[dict[str, Any]] = []
    for seg in segments:
        text = _speakable(seg.get("text") or "")
        if text:
            start = float(seg.get("start") or 0.0)
            lines.append({"start": start, "end": max(start, float(seg.get("end") or 0.0)), "text": text})
    lines.sort(key=lambda ln: ln["start"])

    units: list[dict[str, Any]] = []
    for ln in lines:
        if units:
            u = units[-1]
            if (
                ln["start"] - u["end"] <= GROUP_MAX_GAP
                and not _SENT_END.search(u["text"])
                and ln["end"] - u["start"] <= GROUP_MAX_SPAN
                and len(u["text"]) + 1 + len(ln["text"]) <= GROUP_MAX_CHARS
                and u["start"] + 0.25 + len(u["text"]) / pace >= ln["start"] - JOIN_AHEAD_SEC
            ):
                u["text"] = f"{u['text']} {ln['text']}"
                u["end"] = max(u["end"], ln["end"])
                u["spans"].append((ln["start"], ln["end"]))
                continue
        units.append({"index": len(units), "start": ln["start"], "end": ln["end"], "text": ln["text"], "spans": [(ln["start"], ln["end"])], "native_rate": 1.0})
    return units


def _estimate_edge_rates(units: list[dict[str, Any]], lang: str, video_duration: float) -> None:
    """Pre-pick a native speaking rate for sentences that will not fit their slot at normal speed."""
    cps = CHARS_PER_SEC.get(lang, 17.0)
    for i, u in enumerate(units):
        slot_end = units[i + 1]["start"] if i + 1 < len(units) else video_duration
        rate = 1.0
        if slot_end > 0:
            room = slot_end - u["start"] - MIN_GAP_SEC
            expected = 0.25 + len(u["text"]) / cps
            rate = expected / room if room > 0.3 else EDGE_MAX_NATIVE_RATE
        u["native_rate"] = round(min(EDGE_MAX_NATIVE_RATE, max(1.0, rate)) * 20) / 20  # 5 % steps


# ---------------------------------------------------------------- speech synthesis


@dataclass
class Voicing:
    """What one voice has made of the sentences."""

    clips: dict[int, list[Path]] = field(default_factory=dict)  # sentence index -> MP3 piece(s)
    unsayable: set[int] = field(default_factory=set)            # the voice has no sound for these (another script)
    problem: str = ""                                           # not empty: do not trust this run

    def complete(self, total: int) -> bool:
        """Everything voiced, apart from a stray line in another script and, in long clips, about 2.5 %."""
        if self.problem or len(self.clips) < 0.8 * total and len(self.unsayable) > 1:
            return False
        return bool(self.clips) and total - len(self.clips) - len(self.unsayable) <= total // 40


def _locate_tts_worker() -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    cand = base / "tools" / "dub_tts_cli.py"
    if cand.exists():
        return cand
    return Path(__file__).resolve().with_name("dub_tts_cli.py")


def _synthesize_edge(
    env: EnvInfo,
    units: list[dict[str, Any]],
    spec: VoiceSpec,
    work_dir: Path,
    max_attempts: int,
    on_progress: ProgressCb,
    stop_event: Optional[threading.Event],
    on_proc: ProcCb,
) -> Voicing:
    if not env.has_edge_voices:
        return Voicing(problem="máy này chưa có giọng đó, cài bằng TrumCuoi-Setup.exe thì có")
    worker = _locate_tts_worker()
    if not worker.exists():
        return Voicing(problem=f"thiếu file worker {worker.name}")

    out_dir = work_dir / "edge"
    job_file = work_dir / "edge_lines.json"
    jobs = [
        {"index": u["index"], "text": u["text"], "rate": f"{round((u.get('native_rate', 1.0) - 1.0) * 100):+d}%", "pitch": f"{u.get('pitch', 0):+d}Hz"}
        for u in units
    ]
    job_file.write_text(json.dumps(jobs, ensure_ascii=False), encoding="utf-8")
    proc = subprocess.Popen(
        env.python(worker, "--input", str(job_file), "--out-dir", str(out_dir), "--voice", spec.voice_id, "--max-attempts", str(max_attempts), "--strict"),
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
        bufsize=1, creationflags=CREATE_NO_WINDOW,
    )
    if on_proc:
        on_proc(proc)

    clips: dict[int, list[Path]] = {}
    unsayable: set[int] = set()
    problem = ""
    assert proc.stdout is not None
    for raw in proc.stdout:
        if stop_event and stop_event.is_set():
            _kill_proc_tree(proc)
            break
        line = raw.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind = ev.get("event")
        if kind == "segment":
            clips[int(ev["index"])] = [Path(ev["path"])]
        elif kind == "skip" and ev.get("unsayable"):
            unsayable.add(int(ev["index"]))
        elif kind == "error":
            problem = str(ev.get("error") or "lỗi giọng đọc Edge")
        if on_progress and kind == "segment":
            on_progress(len(clips) / len(units) * 100.0, f"Đang đọc giọng {spec.label}: {len(clips)}/{len(units)} câu...")
    rc = proc.wait()
    if on_proc:
        on_proc(None)
    _check_stop(stop_event)
    if not problem and rc not in (0, 3):
        problem = f"worker giọng Edge thoát với mã {rc}"
    return Voicing(clips, unsayable, problem)


def split_text(text: str, limit: int) -> list[str]:
    """Split a long sentence into pieces of at most `limit` characters at punctuation, else at spaces."""
    text = text.strip()
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    cur = ""
    for piece in re.split(r"(?<=[.!?…;:,，。！？；：])\s+", text):
        while len(piece) > limit:
            cut = piece.rfind(" ", 0, limit + 1)
            if cut <= 0:
                cut = limit
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(piece[:cut].strip())
            piece = piece[cut:].strip()
        if not piece:
            continue
        if cur and len(cur) + 1 + len(piece) > limit:
            chunks.append(cur)
            cur = piece
        else:
            cur = f"{cur} {piece}".strip()
    if cur:
        chunks.append(cur)
    return [c for c in chunks if re.search(r"\w", c, re.UNICODE)]


def _google_fetch(text: str, lang_code: str, timeout: float = 12.0) -> bytes:
    params = {"ie": "UTF-8", "client": "tw-ob", "tl": lang_code, "q": text, "textlen": len(text), "total": 1, "idx": 0}
    req = urllib.request.Request(
        "https://translate.google.com/translate_tts?" + urllib.parse.urlencode(params),
        headers={"User-Agent": _USER_AGENT, "Referer": "https://translate.google.com/"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        reply = resp.read()
    if reply.lstrip().startswith(b"<"):  # the login page of a Wi-Fi network, not sound
        raise OSError("a web page came back instead of sound")
    return reply


def _google_problem(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        return "Google đang tạm chặn máy này vì gọi quá nhiều" if exc.code == 429 else f"Google trả về lỗi {exc.code}"
    if isinstance(exc, (OSError, TimeoutError)):  # URLError is an OSError
        return "không vào được mạng"
    return f"{type(exc).__name__}: {exc}"


def _synthesize_google(
    units: list[dict[str, Any]],
    spec: VoiceSpec,
    work_dir: Path,
    on_progress: ProgressCb,
    stop_event: Optional[threading.Event],
) -> Voicing:
    out_dir = work_dir / "google"
    out_dir.mkdir(parents=True, exist_ok=True)
    result = Voicing()
    lock = threading.Lock()
    lost = 0  # sentences that failed in every try
    reason = ""

    def _over() -> bool:
        # More sentences lost than Voicing.complete() allows: whatever becomes of the rest, this run has failed
        return bool(stop_event and stop_event.is_set()) or lost > len(units) // 40

    def _fetch(chunk: str) -> Optional[bytes]:
        """The MP3; b"" when Google answers but has nothing to say; None when it did not work."""
        nonlocal reason
        empty = 0
        for attempt in range(5):
            if attempt:
                _pause(stop_event, 4.0 if "chặn" in reason else 0.6 * attempt)
            if _over():
                return None
            try:
                data = _google_fetch(chunk, spec.voice_id)
                if len(data) > 400:
                    return data
                empty += 1
                if empty == 2:
                    return b""
            except Exception as exc:
                if getattr(exc, "code", 0) == 400:  # a text it cannot read
                    empty += 1
                    if empty == 2:
                        return b""
                    continue
                reason = _google_problem(exc)
        return b"" if empty else None

    def _job(u: dict[str, Any]) -> None:
        nonlocal lost
        paths: list[Path] = []
        for k, chunk in enumerate(split_text(u["text"], GOOGLE_CHUNK_CHARS)):
            data = _fetch(chunk)
            if data is None:
                with lock:
                    lost += 1
                return
            if data:
                paths.append(out_dir / f"seg_{u['index']:05d}_{k}.mp3")
                paths[-1].write_bytes(data)
        with lock:
            if paths:
                result.clips[u["index"]] = paths
            else:
                result.unsayable.add(u["index"])
            done = len(result.clips)
        if on_progress and paths:
            on_progress(done / len(units) * 100.0, f"Đang đọc giọng {spec.label}: {done}/{len(units)} câu...")

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(_job, units))
    _check_stop(stop_event)
    if not result.clips or lost > len(units) // 40:
        result.problem = reason or "Google không trả về tiếng nào"
    return result


def voice_units(
    env: EnvInfo,
    units: list[dict[str, Any]],
    primary: VoiceSpec,
    fallback: Optional[VoiceSpec],
    work_dir: Path,
    on_progress: ProgressCb,
    stop_event: Optional[threading.Event],
    on_proc: ProcCb,
    max_attempts: int = 12,
) -> tuple[Voicing, VoiceSpec, str]:
    """Voice every sentence with ONE voice. If the chosen voice cannot do (nearly) all of them,
    the whole job is redone with the fallback so the dub never switches voice half-way.
    Returns (what was voiced, voice actually used, reason for the switch or "")."""

    def _run(spec: VoiceSpec) -> Voicing:
        if spec.provider == "edge":
            return _synthesize_edge(env, units, spec, work_dir, max_attempts, on_progress, stop_event, on_proc)
        return _synthesize_google(units, spec, work_dir, on_progress, stop_event)

    def _why(spec: VoiceSpec, made: Voicing) -> str:
        return (made.problem or f"giọng {spec.label} bỏ sót {len(units) - len(made.clips)}/{len(units)} câu").rstrip(". ")

    made = _run(primary)
    if made.complete(len(units)):
        return made, primary, ""
    reason = _why(primary, made)
    if fallback is not None:
        if on_progress:
            on_progress(0.0, f"Chưa dùng được giọng {primary.label}, chuyển sang {fallback.label}…")
        made = _run(fallback)
        if made.complete(len(units)):
            return made, fallback, reason
        reason = f"{reason}; {_why(fallback, made)}"
    advice = "Đợi một lúc rồi thử lại" if "chặn" in reason else "Kiểm tra mạng rồi thử lại"
    raise RuntimeError(f"Chưa tạo được giọng đọc: {reason}. {advice}.")


# ---------------------------------------------------------------- audio assembly


def _probe(env: EnvInfo, path: Path) -> tuple[float, bool]:
    """Return (duration_seconds, has_audio_stream). Raises when it is no playable video."""
    if not env.ffprobe_path:
        return 0.0, True
    try:
        cp = subprocess.run(
            [env.ffprobe_path, "-v", "error", "-show_entries", "format=duration:stream=codec_type", "-of", "json", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, creationflags=CREATE_NO_WINDOW,
        )
        data = json.loads(cp.stdout or "{}")
        dur = float((data.get("format") or {}).get("duration") or 0.0)
        kinds = {str(st.get("codec_type")) for st in data.get("streams") or []}
    except Exception:
        return 0.0, True
    if not kinds:
        raise RuntimeError("File video bị hỏng hoặc tải chưa xong. Hãy tải lại clip.")
    if "video" not in kinds:
        raise RuntimeError("File này chỉ có tiếng, không có hình nên không lồng tiếng thành video được.")
    return dur, "audio" in kinds


def decode_clip(env: EnvInfo, paths: list[Path], base_tempo: float) -> bytes:
    """MP3 piece(s) of one sentence -> mono 24 kHz s16le PCM with the silent edges trimmed off."""
    trim = "silenceremove=start_periods=1:start_threshold=-48dB"
    chain = f"{trim},areverse,{trim},areverse"
    if base_tempo > 1.01:
        chain += f",atempo={base_tempo:.3f}"
    parts: list[bytes] = []
    for p in paths:
        cp = subprocess.run(
            [env.ffmpeg_path, "-v", "error", "-i", str(p), "-af", chain, "-f", "s16le", "-ac", "1", "-ar", str(SAMPLE_RATE), "pipe:1"],
            capture_output=True, creationflags=CREATE_NO_WINDOW,
        )
        data = cp.stdout or b""
        data = data[: len(data) - (len(data) % 2)]
        if data:
            parts.append(data)
    return (b"\x00" * (int(0.10 * SAMPLE_RATE) * 2)).join(parts)


def _speed_up_pcm(env: EnvInfo, pcm: bytes, tempo: float) -> bytes:
    cp = subprocess.run(
        [env.ffmpeg_path, "-v", "error", "-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", "1", "-i", "pipe:0",
         "-af", f"atempo={tempo:.4f}", "-f", "s16le", "-ac", "1", "-ar", str(SAMPLE_RATE), "pipe:1"],
        input=pcm, capture_output=True, creationflags=CREATE_NO_WINDOW,
    )
    data = cp.stdout or b""
    return data[: len(data) - (len(data) % 2)] or pcm


def _plan_track(
    units: list[dict[str, Any]],
    lengths: list[float],   # seconds of each sentence as it was synthesized
    speeds: list[float],    # speed already in it
    max_speed: float,
    video_duration: float,
) -> list[tuple[float, float]]:
    """(start, tempo) per sentence. A sentence longer than its slot is sped up (within the voice's
    limit); what still overflows pushes the next one later and is won back in pauses."""
    plan: list[tuple[float, float]] = []
    cursor = -MIN_GAP_SEC  # end of the previous sentence
    for i, (u, length, speed) in enumerate(zip(units, lengths, speeds)):
        start = max(0.0, u["start"], cursor + MIN_GAP_SEC)
        slot_end = units[i + 1]["start"] if i + 1 < len(units) else video_duration
        tempo = 1.0
        if slot_end > 0:
            tempo = min(max(1.0, max_speed / speed), length / max(slot_end - start - MIN_GAP_SEC, 0.3))
            tempo = tempo if tempo > 1.03 else 1.0
        plan.append((start, tempo))
        cursor = start + length / tempo
    if video_duration <= 0 or not plan or cursor <= video_duration:
        return plan

    # The clip is over before the voice is. Go back from the end: read faster, begin earlier.
    first = max(0, len(plan) - TAIL_SENTENCES)
    for limit in (max_speed, TAIL_MAX_SPEED):
        trial = list(plan)
        end = video_duration - MIN_GAP_SEC
        for i in range(len(plan) - 1, first - 1, -1):
            start, tempo = trial[i]
            if start + lengths[i] / tempo <= end + 0.01:
                return trial  # from here back everything stays as it was
            fastest = max(tempo, limit / speeds[i], 1.0)
            begin = min(start, max(end - lengths[i] / fastest, units[i]["start"] - TAIL_MAX_EARLY, 0.0))
            trial[i] = (begin, min(fastest, max(1.0, lengths[i] / max(0.1, end - begin))))
            if begin + lengths[i] / trial[i][1] > end + 0.01:
                break  # does not fit at this speed
            end = begin - MIN_GAP_SEC
        else:
            if first == 0 or trial[first - 1][0] + lengths[first - 1] / trial[first - 1][1] <= end + 0.01:
                return trial

    # Not even that is enough: some of the last sentence is cut. Lose as little as possible.
    def _hurry(count: int) -> tuple[list[tuple[float, float]], float]:
        """The last `count` sentences one after the other, as early and as fast as allowed."""
        kept = plan[: len(plan) - count]
        cursor = kept[-1][0] + lengths[len(kept) - 1] / kept[-1][1] if kept else -MIN_GAP_SEC
        for i in range(len(kept), len(plan)):
            start = max(0.0, cursor + MIN_GAP_SEC, min(plan[i][0], units[i]["start"] - TAIL_MAX_EARLY))
            tempo = max(plan[i][1], TAIL_MAX_SPEED / speeds[i], 1.0)
            kept.append((start, tempo))
            cursor = start + lengths[i] / tempo
        return kept, cursor

    options = [_hurry(count) for count in range(1, min(TAIL_SENTENCES, len(plan)) + 1)]
    best = min(end for _, end in options)
    return next(kept for kept, end in options if end <= best + 0.05)


def _render_track(
    env: EnvInfo,
    units: list[dict[str, Any]],
    clips: dict[int, list[Path]],
    spec: VoiceSpec,
    video_duration: float,
    dest_wav: Path,
    on_progress: ProgressCb,
    stop_event: Optional[threading.Event],
) -> dict[str, Any]:
    """Lay every sentence on the timeline."""
    base_tempo = GOOGLE_BASE_TEMPO if spec.provider == "google" else 1.0
    voiced = [u for u in units if u["index"] in clips]

    def _for_each(work: Callable[[int], bytes], done: float, label: str) -> list[bytes]:
        """One small ffmpeg job per sentence, four at a time. Half of this stage's progress."""
        made: list[bytes] = []
        for pcm in pool.map(lambda i: b"" if stop_event and stop_event.is_set() else work(i), range(len(voiced))):
            _check_stop(stop_event)
            made.append(pcm)
            if on_progress and (len(made) % 8 == 0 or len(made) == len(voiced)):
                on_progress(done + 50.0 * len(made) / len(voiced), f"{label}: {len(made)}/{len(voiced)} câu...")
        return made

    with ThreadPoolExecutor(max_workers=4) as pool:
        pcms = _for_each(lambda i: decode_clip(env, clips[voiced[i]["index"]], base_tempo), 0.0, "Đang chuẩn bị giọng đọc")
        voiced, pcms = [u for u, pcm in zip(voiced, pcms) if pcm], [pcm for pcm in pcms if pcm]
        speeds = [base_tempo if spec.provider == "google" else float(u.get("native_rate", 1.0)) for u in voiced]
        plan = _plan_track(voiced, [len(pcm) / BYTES_PER_SEC for pcm in pcms], speeds, MAX_SPEED[spec.provider], video_duration)
        pcms = _for_each(
            lambda i: _speed_up_pcm(env, pcms[i], plan[i][1]) if plan[i][1] > 1.001 else pcms[i], 50.0, "Đang canh khớp thời gian"
        )

    placed: list[tuple[float, float, dict[str, Any]]] = []
    sped_up = 0
    fastest = 1.0
    max_drift = 0.0
    written = 0  # bytes
    with wave.open(str(dest_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        for u, pcm, speed, (start, tempo) in zip(voiced, pcms, speeds, plan):
            speed *= max(1.0, tempo)
            if speed > base_tempo * 1.04:  # faster than this voice's normal pace
                sped_up += 1
            fastest = max(fastest, speed)
            max_drift = max(max_drift, start - u["start"])
            start_byte = int(start * SAMPLE_RATE) * 2
            if start_byte > written:
                wf.writeframes(b"\x00" * (start_byte - written))
                written = start_byte
            begin = written / BYTES_PER_SEC
            wf.writeframes(pcm)
            written += len(pcm)
            placed.append((begin, written / BYTES_PER_SEC, u))
    track_seconds = written / BYTES_PER_SEC
    return {
        "placed": placed,
        "voiced": len(placed),
        "sped_up": sped_up,
        "fastest": round(fastest, 2),
        "max_drift": round(max_drift, 2),
        "track_seconds": round(track_seconds, 2),
        "cut_off": round(max(0.0, track_seconds - video_duration), 1) if video_duration > 0 else 0.0,
    }


def measure_lufs(
    env: EnvInfo,
    src: Path,
    stop_event: Optional[threading.Event],
    on_proc: ProcCb,
) -> Optional[float]:
    """Integrated loudness (EBU R128, gated so silence does not count). None when unmeasurable."""
    proc = subprocess.Popen(
        [env.ffmpeg_path, "-hide_banner", "-nostats", "-t", str(LOUDNESS_PROBE_SEC), "-i", str(src), "-map", "0:a:0", "-vn",
         "-af", "ebur128=framelog=verbose", "-f", "null", "-"],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
        creationflags=CREATE_NO_WINDOW,
    )
    if on_proc:
        on_proc(proc)
    _, err = proc.communicate()
    if on_proc:
        on_proc(None)
    _check_stop(stop_event)
    found = re.findall(r"\bI:\s*(-?\d+(?:\.\d+)?)\s*LUFS", err or "")
    if not found:
        return None
    value = float(found[-1])
    return value if value > -60.0 else None


def _duck_spans(placed: list[tuple[float, float, dict[str, Any]]]) -> list[tuple[float, float]]:
    """Times when someone is speaking: the dubbed sentence itself and the original line under it."""
    spans: list[tuple[float, float]] = []
    for start, end, u in placed:
        spans.append((start - 0.15, end + 0.25))
        spans.extend((s - 0.20, e + 0.30) for s, e in u["spans"])
    spans.sort()
    merged: list[tuple[float, float]] = []
    for s, e in spans:
        s = max(0.0, s)
        if merged and s - merged[-1][1] <= DUCK_HOLD_SEC:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def _write_duck_key(dest: Path, spans: list[tuple[float, float]], total_seconds: float, level: float) -> None:
    """Control track for the ducking compressor: a constant level inside the spans, silence outside."""
    on = struct.pack("<h", max(1, min(32767, int(round(level * 32767)))))
    with wave.open(str(dest), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(KEY_RATE)
        pos = 0
        for s, e in spans:
            a, b = max(pos, int(s * KEY_RATE)), int(e * KEY_RATE)
            if b <= a:
                continue
            if a > pos:
                wf.writeframes(b"\x00\x00" * (a - pos))
            wf.writeframes(on * (b - a))
            pos = b
        tail = int(total_seconds * KEY_RATE) - pos
        wf.writeframes(b"\x00\x00" * max(tail, KEY_RATE // 4))


def _duck_key_level(target_gain: float) -> float:
    """Key level that makes the compressor settle at exactly `target_gain` (hard knee, peak detection)."""
    g = max(0.01, min(1.0, target_gain))
    return min(0.95, DUCK_THRESHOLD / (g ** (1.0 / (1.0 - 1.0 / DUCK_RATIO))))


def _subtitle_filter(env: EnvInfo, video: Path, srt_src: Path, work_dir: Path, sub_scale: int, box_style: bool) -> str:
    cues = parse_srt_or_vtt(srt_src.read_text(encoding="utf-8", errors="replace"), keep_rows=True)
    width, height = probe_video_size(video, env)
    ass = write_ass(cues, work_dir / "sub.ass", width, height, sub_scale / 100.0, box_style)
    return subtitles_filter(ass, width, height)


def run_ffmpeg(
    cmd: list[str],
    duration: float,
    on_progress: ProgressCb,
    stop_event: Optional[threading.Event],
    on_proc: ProcCb,
    label: str = "Đang ghép tiếng lồng vào video",
) -> tuple[int, str]:
    """Run ffmpeg and tell how far it is. Returns (exit code, its last messages)."""
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
        bufsize=1, creationflags=CREATE_NO_WINDOW,
    )
    if on_proc:
        on_proc(proc)
    last_messages = read_messages(proc)
    last_emit = 0.0
    assert proc.stdout is not None
    for raw in proc.stdout:
        if stop_event and stop_event.is_set():
            _kill_proc_tree(proc)
            break
        s = raw.strip()
        if s.startswith("out_time_us=") and duration > 0 and on_progress:
            try:
                pct = max(0.0, min(99.5, int(s.split("=", 1)[1]) / 1_000_000.0 / duration * 100.0))
            except ValueError:
                continue
            now = time.monotonic()
            if now - last_emit >= 0.15:
                last_emit = now
                on_progress(pct, f"{label}: {pct:.0f}%")
    rc = proc.wait()
    err = last_messages()
    if on_proc:
        on_proc(None)
    return rc, err


def _mux(
    env: EnvInfo,
    video: Path,
    dub_wav: Path,
    key_wav: Optional[Path],
    dest: Path,
    duration: float,
    has_audio: bool,
    orig_volume: float,
    dub_gain_db: float,
    subtitle_vf: str,
    on_progress: ProgressCb,
    stop_event: Optional[threading.Event],
    on_proc: ProcCb,
) -> None:
    keep_bg = has_audio and orig_volume > 0.005
    fmt = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"
    # The sound of a clip may start late, have a hole or end early: put it on the clock of the
    # picture and fill it up with silence, else everything after the gap would move forward
    original = "[0:a:0]aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:channel_layouts=stereo,apad"
    parts = [f"[1:a]{fmt},volume={dub_gain_db:.2f}dB,apad[dub]"]
    inputs = ["-i", str(video), "-i", str(dub_wav)]
    if keep_bg and key_wav is not None and orig_volume < 0.995:
        inputs += ["-i", str(key_wav)]
        parts.append(f"{original}[bg0]")
        parts.append("[2:a]aresample=48000,apad[key]")
        parts.append(
            f"[bg0][key]sidechaincompress=threshold={DUCK_THRESHOLD}:ratio={DUCK_RATIO:.0f}:attack=120:release=1200:"
            "knee=1:detection=peak:link=maximum:makeup=1[bg]"
        )
    elif keep_bg:
        parts.append(f"{original},volume={orig_volume:.3f}[bg]")
    if keep_bg:
        parts.append("[bg][dub]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,alimiter=limit=0.95:level=0[aout]")
    else:
        parts.append("[dub]alimiter=limit=0.95:level=0[aout]")
    video_map = "0:v:0"
    if subtitle_vf:
        parts.append(f"[0:v:0]{subtitle_vf}[vout]")
        video_map = "[vout]"
    graph = ";".join(parts)
    reencode = ["-c:v", "libx264", "-preset", "fast", "-crf", "19", "-pix_fmt", "yuv420p"]

    def _cmd(video_codec: list[str]) -> list[str]:
        cmd = [
            env.ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error", "-progress", "pipe:1", "-nostats",
            *inputs, "-filter_complex", graph, "-map", video_map, "-map", "[aout]",
            *video_codec, "-c:a", "aac", "-b:a", "192k", "-ac", "2",
        ]
        cmd += ["-t", f"{duration:.3f}"] if duration > 0 else ["-shortest"]
        return cmd + ["-movflags", "+faststart", str(dest)]

    rc, err = run_ffmpeg(_cmd(reencode if subtitle_vf else ["-c:v", "copy"]), duration, on_progress, stop_event, on_proc)
    _check_stop(stop_event)
    if (rc != 0 or not dest.exists()) and not subtitle_vf:
        # Picture codec that MP4 cannot hold as-is (some WebM/MKV/AVI) -> re-encode the picture once.
        drop(dest)
        rc, err2 = run_ffmpeg(_cmd(reencode), duration, on_progress, stop_event, on_proc)
        err = err2 or err
        _check_stop(stop_event)
    if rc != 0 or not dest.exists():
        raise RuntimeError(ffmpeg_problem(err, rc))


# ---------------------------------------------------------------- public API


def dub_video(
    video_path: str | Path,
    segments: list[dict[str, Any]],
    dest_path: str | Path,
    env: EnvInfo,
    lang: str = "vi",
    voice_choice: str = "female",      # female | male | google
    orig_volume: float = 0.15,         # level of the original sound while the dub speaks (0 = remove it)
    duck: bool = True,                 # True: original returns to full level in pauses; False: stays low throughout
    subtitle_path: Optional[str | Path] = None,
    sub_scale: int = 100,
    box_style: bool = True,
    on_progress: ProgressCb = None,
    stop_event: Optional[threading.Event] = None,
    on_proc: ProcCb = None,
) -> dict[str, Any]:
    """Voice the subtitle lines and mix them over the clip. Returns a stats dict (see keys below)."""
    if not env.ffmpeg_path:
        raise RuntimeError(NO_FFMPEG)
    src = Path(video_path)
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    orig_volume = max(0.0, min(1.0, float(orig_volume)))

    units = build_units(segments, lang)
    if not units:
        raise RuntimeError("Phụ đề không có câu thoại nào để lồng tiếng.")
    primary, fallback = resolve_voices(lang, voice_choice)
    part = temp_name(dest)

    def _stage(lo: float, hi: float) -> ProgressCb:
        if not on_progress:
            return None
        return lambda pct, msg: on_progress(lo + (hi - lo) * pct / 100.0, msg)

    work_dir = Path(tempfile.mkdtemp(prefix="longtieng_"))
    try:
        duration, has_audio = _probe(env, src)
        after_end = 0
        if duration > 0:  # nobody can hear what begins when the picture is over
            heard = [u for u in units if u["start"] < duration - 0.2]
            after_end = len(units) - len(heard)
            units = heard
            if not units:
                raise RuntimeError("Phụ đề không khớp với video này: mọi câu đều nằm sau khi video hết.")
        if primary.provider == "edge":
            _estimate_edge_rates(units, primary.lang, duration)
        made, used, switch_reason = voice_units(env, units, primary, fallback, work_dir, _stage(2, 60), stop_event, on_proc)

        dub_wav = work_dir / "dub.wav"
        stats = _render_track(env, units, made.clips, used, duration, dub_wav, _stage(60, 72), stop_event)
        placed = stats.pop("placed")
        if not placed:
            raise RuntimeError("Không dựng được track lồng tiếng.")

        # Loudness: bring the voice to the level of the clip it sits in (never louder than -14 LUFS).
        if on_progress:
            on_progress(73.0, "Đang cân âm lượng giọng lồng với tiếng gốc...")
        keep_bg = has_audio and orig_volume > 0.005
        orig_lufs = measure_lufs(env, src, stop_event, on_proc) if keep_bg else None
        dub_lufs = measure_lufs(env, dub_wav, stop_event, on_proc)
        target = -16.0 if orig_lufs is None else max(-22.0, min(-14.0, orig_lufs + 1.5))
        dub_gain_db = 0.0 if dub_lufs is None else max(-6.0, min(15.0, target - dub_lufs))

        key_wav: Optional[Path] = None
        if duck and keep_bg and orig_volume < 0.995:
            key_wav = work_dir / "key.wav"
            total = max(duration, stats["track_seconds"]) + 1.0
            _write_duck_key(key_wav, _duck_spans(placed), total, _duck_key_level(orig_volume))

        subtitle_vf = _subtitle_filter(env, src, Path(subtitle_path), work_dir, sub_scale, box_style) if subtitle_path else ""
        _mux(env, src, dub_wav, key_wav, part, duration, has_audio, orig_volume, dub_gain_db, subtitle_vf,
             _stage(76, 100), stop_event, on_proc)
        dest = put_in_place(part, dest)

        stats.update({
            "path": str(dest),
            "total": len(units),
            "skipped": len(units) - stats["voiced"] - len(made.unsayable),
            "unsayable": [u["text"] for u in units if u["index"] in made.unsayable],
            "after_end": after_end,
            "voice": used.label,
            "requested_voice": primary.label,
            "fallback": used != primary,
            "fallback_reason": switch_reason,
            "dub_gain_db": round(dub_gain_db, 1),
            "orig_lufs": orig_lufs,
            "ducked": key_wav is not None,
        })
        return stats
    finally:
        drop(part)
        shutil.rmtree(work_dir, ignore_errors=True)


def synthesize_preview(
    env: EnvInfo,
    lang: str = "vi",
    voice_choice: str = "female",
    stop_event: Optional[threading.Event] = None,
) -> dict[str, Any]:
    """One short sample sentence in the chosen voice. Returns {mp3: bytes, voice, fallback, fallback_reason}."""
    primary, fallback = resolve_voices(lang, voice_choice)
    text = _PREVIEW_TEXT.get(primary.lang, _PREVIEW_TEXT["en"])
    units = [{"index": 0, "start": 0.0, "end": 0.0, "text": text, "spans": [], "native_rate": 1.0}]
    work_dir = Path(tempfile.mkdtemp(prefix="longtieng_thu_"))
    try:
        made, used, reason = voice_units(env, units, primary, fallback, work_dir, None, stop_event, None, max_attempts=3)
        return {
            "mp3": made.clips[0][0].read_bytes(),
            "voice": used.label,
            "requested_voice": primary.label,
            "fallback": used != primary,
            "fallback_reason": reason,
        }
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
