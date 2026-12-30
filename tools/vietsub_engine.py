"""Step 8 Engine: Vietnamese Translator, Auto-Vietsub (Whisper + Aligned Batch Translate),
Bilingual SRT Generator, Hardsub/Softsub Burner & Always-On Clipboard Quick Translator.
"""

from __future__ import annotations

import contextlib
import ctypes
import html
import json
import re
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable, Optional

from core.env_check import CREATE_NO_WINDOW, NO_EARS, NO_FFMPEG, EnvInfo
from tools.export_file import drop, ffmpeg_problem, put_in_place, read_messages, temp_name
from tools.media_info import probe_video_size
from tools.subtitle_cutter import (
    DEFAULT_CUT_STYLE,
    Sentence,
    build_sentences,
    cut_bilingual,
    cut_original,
    cut_translation,
    join_rows,
    normalize_style,
)
from tools.subtitle_style import subtitles_filter, write_ass
from tools.video_cleaner_engine import _kill_proc_tree
from tools.whisper_engine import segments_to_srt


def _resolve_live_worker_script() -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / "tools" / "live_vietsub_worker.py"


def list_audio_loopback_devices(env: EnvInfo) -> dict[str, Any]:
    """Enumerate Windows WASAPI loopback playback devices via system Python."""
    if not env.has_live_audio:
        return {"ok": False, "error": NO_EARS, "devices": []}
    script = _resolve_live_worker_script()
    if not script.exists():
        return {"ok": False, "error": f"Thiếu {script.name}", "devices": []}
    try:
        cp = subprocess.run(
            env.python(script, "--list-devices"),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            creationflags=CREATE_NO_WINDOW,
        )
        raw = (cp.stdout or "").strip()
        if raw:
            return json.loads(raw.splitlines()[-1])
        return {"ok": False, "error": (cp.stderr or "").strip() or "Không đọc được thiết bị âm thanh.", "devices": []}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "devices": []}


class LiveVietsubRunner:
    """Manages real-time WASAPI loopback + GPU faster-whisper live Vietsub worker process."""

    def __init__(self, env: EnvInfo) -> None:
        self.env = env
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._running = False
        self._paused = False

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    @property
    def is_paused(self) -> bool:
        with self._lock:
            return self._paused

    def start(
        self,
        *,
        model: str = "base",
        src_lang: str = "auto",
        dst_lang: str = "vi",
        device_index: int = -1,
        update_sec: float = 0.50,
        chunk_sec: float = 4.5,
        silence_sec: float = 0.50,
        on_event: Optional[Callable[[dict[str, Any]], None]] = None,
        on_exit: Optional[Callable[[int, str], None]] = None,
    ) -> dict[str, Any]:
        with self._lock:
            if self._running:
                return {"ok": False, "error": "Phụ đề trên web đang bật rồi."}
        if not (self.env.has_whisper and self.env.has_live_audio):
            return {"ok": False, "error": NO_EARS}
        script = _resolve_live_worker_script()
        if not script.exists():
            return {"ok": False, "error": f"Thiếu worker script: {script}"}

        try:
            proc = subprocess.Popen(
                self.env.python(
                    script, "--model", model or "base", "--src-lang", src_lang or "auto", "--dst-lang", dst_lang or "vi", "--device", str(int(device_index)),
                    "--update-sec", str(float(update_sec)), "--chunk-sec", str(float(chunk_sec)), "--silence-sec", str(float(silence_sec)),
                ),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception as exc:
            return {"ok": False, "error": f"Không bật được phụ đề trên web: {exc}"}

        with self._lock:
            self._proc = proc
            self._running = True
            self._paused = False

        def _reader() -> None:
            err_msg = ""
            rc = 0
            try:
                assert proc.stdout is not None
                for raw in proc.stdout:
                    s = raw.strip()
                    if not s or not s.startswith("{"):
                        continue
                    try:
                        ev = json.loads(s)
                    except json.JSONDecodeError:
                        continue
                    if ev.get("event") == "error":
                        err_msg = str(ev.get("error") or "")
                    if on_event:
                        on_event(ev)
                stderr_txt = proc.stderr.read().strip() if proc.stderr else ""
                rc = proc.wait()
                if not err_msg and rc != 0 and stderr_txt:
                    err_msg = stderr_txt.splitlines()[-1]
            except Exception as exc:
                err_msg = str(exc)
            finally:
                with self._lock:
                    self._proc = None
                    self._running = False
                    self._paused = False
                if on_exit:
                    on_exit(rc, err_msg)

        threading.Thread(target=_reader, daemon=True).start()
        return {"ok": True}

    def send_cmd(self, cmd: str) -> bool:
        with self._lock:
            proc = self._proc
            if cmd.upper() == "PAUSE":
                self._paused = True
            elif cmd.upper() == "RESUME":
                self._paused = False
        if proc is None or proc.stdin is None:
            return False
        try:
            proc.stdin.write(cmd.strip() + "\n")
            proc.stdin.flush()
            return True
        except Exception:
            return False

    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            self._running = False
            self._paused = False
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.write("STOP\n")
                proc.stdin.flush()
        except Exception:
            pass
        try:
            proc.wait(timeout=1.6)
        except Exception:
            _kill_proc_tree(proc)


def _gtx_request(text: str, src_lang: str = "auto", dst_lang: str = "vi", timeout: int = 15) -> tuple[str, str]:
    """Call Google Translate public GTX endpoint cleanly using standard library urllib."""
    params = {
        "client": "gtx",
        "sl": "auto" if src_lang in ("", "nn") else src_lang,  # Whisper says "nn" for noise, and Google refuses it
        "tl": dst_lang or "vi",
        "dt": "t",
    }
    url = "https://translate.googleapis.com/translate_a/single?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(
        url,
        data=urllib.parse.urlencode({"q": text}).encode(),  # in the address there is no room for a long text
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    translated = "".join(seg[0] for seg in (data[0] or []) if seg and seg[0])
    detected = str(data[2]) if len(data) > 2 and data[2] else src_lang
    return translated, detected


class TranslateError(RuntimeError):
    """The translation service did not answer. The text must not pass as translated."""


def _gtx_patient(
    text: str,
    src_lang: str,
    dst_lang: str,
    stop_event: Optional[threading.Event] = None,
    waits: tuple[float, ...] = (1.5, 4.0, 10.0),
) -> tuple[str, str]:
    """_gtx_request that waits and asks again: Google refuses for a while when it is asked too often."""
    for wait in (*waits, None):
        try:
            return _gtx_request(text, src_lang=src_lang, dst_lang=dst_lang)
        except urllib.error.HTTPError as exc:
            if exc.code in (400, 413, 414):  # this text is too long for one request: waiting does not help
                raise
            if exc.code == 429:
                problem = "Google Dịch đang tạm chặn vì bị gọi quá nhiều (lỗi 429). Đợi một lúc rồi bấm dịch lại."
            else:
                problem = f"Google Dịch đang lỗi (mã {exc.code}). Đợi một lúc rồi bấm dịch lại."
        except Exception as exc:
            problem = f"Không kết nối được Google Dịch ({exc}). Kiểm tra mạng rồi bấm dịch lại."
        if wait is None:
            raise TranslateError(problem)
        if stop_event is None:
            time.sleep(wait)
        elif stop_event.wait(wait):
            raise InterruptedError("Đã dừng dịch.")
    raise AssertionError("unreachable")


def translate_text(
    text: str,
    src_lang: str = "auto",
    dst_lang: str = "vi",
    stop_event: Optional[threading.Event] = None,
) -> dict[str, Any]:
    """Translate arbitrary-length UTF-8 text safely in chunks preserving paragraphs."""
    raw = (text or "").replace("\r\n", "\n")
    if not raw.strip():
        return {"ok": True, "translated": "", "detected_lang": src_lang}

    # Chunk safely at <= 3200 chars along line boundaries
    chunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for line in raw.split("\n"):
        if cur_len + len(line) + 1 > 3200 and cur:
            chunks.append("\n".join(cur))
            cur = [line]
            cur_len = len(line)
        else:
            cur.append(line)
            cur_len += len(line) + 1
    if cur:
        chunks.append("\n".join(cur))

    out_chunks: list[str] = []
    detected = src_lang
    for idx, ch in enumerate(chunks):
        if stop_event and stop_event.is_set():
            raise InterruptedError("Đã dừng dịch.")
        if not ch.strip():
            out_chunks.append(ch)
            continue
        tr, det = _gtx_patient(ch, src_lang, dst_lang, stop_event, waits=(0.45, 0.9))
        lead, tail = len(ch) - len(ch.lstrip("\n")), len(ch) - len(ch.rstrip("\n"))  # Google drops the empty lines at the edges
        out_chunks.append("\n" * lead + tr.strip("\n") + "\n" * tail)
        if idx == 0 and det:
            detected = det

    return {"ok": True, "translated": "\n".join(out_chunks), "detected_lang": detected}


_TIME = r"(?:(\d{1,3}):)?(\d{1,2}):(\d{1,2}(?:[.,]\d{1,3})?)"
_TIME_LINE = re.compile(rf"\s*{_TIME}\s*-+>\s*{_TIME}(?:\s|$)")
# Formatting tags of .srt/.vtt. Anything else in <...> is text ("List<String>", "a < b").
_CUE_TAG = re.compile(r"</?(?:[ibus]|font|c|v|lang|ruby|rt)(?:[.\s][^<>]*)?>|<(?:\d+:)?\d\d:\d\d\.\d{3}>|\{\\[^{}]*\}", re.IGNORECASE)
_ENTITY = re.compile(r"&(?:#\d{1,7}|#[xX][0-9a-fA-F]{1,6}|[a-zA-Z]{2,8});")
_NO_LETTER = {"\u00a0": " ", "\u200e": "", "\u200f": ""}  # &nbsp; and the two direction marks
# Google Translate and Word spoil the time lines: "00: 00: 01,000 -> ...", "–>", "→", full-width digits.
# Read like this only when a file has no proper time line at all.
_LOOSE_TIME = r"(?:(\d{1,3})\s*:\s*)?(\d{1,2})\s*:\s*(\d{1,2}(?:\s*[.,]\s*\d{1,3})?)"
_LOOSE_LINE = re.compile(rf"\s*{_LOOSE_TIME}\s*(?:[-‐‑–—=]+\s*[>›»]|[→⇒➔]|([-–—]+))\s*{_LOOSE_TIME}(?:\s|$)")
# Two clock times in one row of text: a time line that was typed wrong
_TWO_CLOCKS = re.compile(r"\s*\d{1,3}\s*:\s*\d{2}\s*:\s*\d{2}\S*[^\w]{1,8}\d{1,3}\s*:\s*\d{2}\s*:\s*\d{2}")


def _seconds(hours: Optional[str], minutes: str, seconds: str) -> float:
    return round(int(hours or 0) * 3600 + int(minutes) * 60 + float(re.sub(r"\s", "", seconds).replace(",", ".")), 3)


def _time_marks(lines: list[str]) -> list[tuple[int, float, float]]:
    """(line number, start, end) of every time line."""
    strict = ((i, _TIME_LINE.match(ln)) for i, ln in enumerate(lines))
    marks = [(i, _seconds(*m.group(1, 2, 3)), _seconds(*m.group(4, 5, 6))) for i, m in strict if m]
    if marks:
        return marks
    loose = ((i, _LOOSE_LINE.match(unicodedata.normalize("NFKC", ln))) for i, ln in enumerate(lines))
    return [
        (i, _seconds(*m.group(1, 2, 3)), _seconds(*m.group(5, 6, 7)))
        for i, m in loose
        if m and (not m.group(4) or m.group(1) and m.group(5))  # "10:20 - 12:30" may be anything
    ]


# Letters that every text of the language is full of
_COMMON_LETTERS = {
    "gb18030": "的一是不了我在有他这来你们说到要就会着没看好自去之过后也子得里么家对为她天还可吗什怎吧回",
    "big5": "的一是不了我在有他這來你們說到要就會著沒看好自去之過後也子得裡麼家對為她天還可嗎什怎吧回",
    "shift_jis": "のにはをたがでてとしれさあるいなもこんまらかりっだよく、。",
    "cp949": "이다는을가에고의도로지하서은한나요어네아사해그",
    "cp1258": "àáảãạăắằẳẵặâấầẩẫậđèéẻẽẹêếềểễệìíỉĩịòóỏõọôốồổỗộơớờởỡợùúủũụưứừửữựỳýỷỹỵ",
}


def read_subtitle_text(path: str | Path) -> str:
    """The text of an .srt/.vtt however it was saved: UTF-8, Windows "Unicode", or an older code page."""
    raw = Path(path).read_bytes()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", "replace")
    if b"\0" in raw[:200]:
        return raw.decode("utf-16-be" if raw[:1] == b"\0" else "utf-16-le", "replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    best, text = 0.12, ""
    for name, common in _COMMON_LETTERS.items():
        try:
            guess = unicodedata.normalize("NFC", raw.decode(name))
        except UnicodeDecodeError:
            continue
        foreign = [ch for ch in guess.lower() if ord(ch) > 127]
        score = sum(ch in common for ch in foreign) / max(1, len(foreign))
        if score > best:
            best, text = score, guess
    long = b"".join(re.findall(rb"[\xa1-\xff]{5,}", raw))  # Vietnamese never has five such letters in a row, Russian and Thai do
    if len(long) > 0.3 * sum(byte > 127 for byte in raw) and text in ("", unicodedata.normalize("NFC", raw.decode("cp1258", "ignore"))):
        return raw.decode("cp874" if sum(byte < 0xC0 for byte in long) > 0.2 * len(long) else "cp1251", "replace")
    if text:
        return text
    broken = raw.decode("utf-8-sig", "replace")  # a UTF-8 file with a few damaged letters
    return broken if broken.count("\ufffd") <= max(3, len(broken) // 500) else raw.decode("cp1252", "replace")


def _unescape(m: re.Match[str]) -> str:
    char = html.unescape(m.group())
    return _NO_LETTER.get(char, char)


def parse_srt_or_vtt(content: str, keep_rows: bool = False) -> list[dict[str, Any]]:
    """Parse .srt or .vtt text into normalized segment dicts [{index, start, end, text}].

    The cues are found by their time lines, so a file edited by hand still reads right when a
    blank line is missing, or stands inside a cue. The rows of a cue are joined into one line of
    text unless keep_rows is set.
    """
    lines = (content or "").replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    is_vtt = next((ln for ln in lines if ln.strip()), "").strip().upper().startswith("WEBVTT")
    marks = _time_marks(lines)
    numbered = any(ln.strip().isdigit() for ln in lines[: marks[0][0]]) if marks else False

    segments: list[dict[str, Any]] = []
    for k, (at, start, end) in enumerate(marks):
        last = k + 1 == len(marks)
        body = [ln.strip() for ln in lines[at + 1 : len(lines) if last else marks[k + 1][0]]]
        while numbered and not last and body and not body[-1]:
            body.pop()  # empty rows between the number of the next cue and its time line
        if not last and body and (body[-1].isdigit() or is_vtt and len(body) > 1 and not body[-2]):
            body.pop()  # the number (.srt) or name (.vtt) of the next cue
        if is_vtt:  # a comment or style block after a blank line is not part of the cue
            blocks = (i for i in range(1, len(body)) if not body[i - 1] and re.match(r"(NOTE|STYLE|REGION)\b", body[i]))
            body = body[: next(blocks, len(body))]
        rows = []
        for row in body:
            row = _ENTITY.sub(_unescape, _CUE_TAG.sub("", row))
            if row.strip() and "-->" not in row:
                rows.append(row.strip())
        if rows:
            segments.append(
                {
                    "index": len(segments) + 1,
                    "start": start,
                    "end": end,
                    "text": "\n".join(rows) if keep_rows else join_rows(rows),
                }
            )
    return segments


def wrong_time_line(srt_text: str) -> str:
    """What to tell the user about a time line that was typed wrong; "" when all of them can be used."""
    cues = parse_srt_or_vtt(srt_text, keep_rows=True)
    if not cues:
        return "Phụ đề không còn dòng thời gian nào (dạng 00:00:01,000 --> 00:00:03,000) nên chưa ghép vào video được."
    lines = srt_text.splitlines()
    if any(_TIME_LINE.match(line) for line in lines):  # else all of them are read loosely
        for line in lines:
            if "-->" in line and re.search(r"[\doO]\s*:\s*[\doO]", line) and not _TIME_LINE.match(line):
                return f"Dòng thời gian “{line.strip()[:60]}” bị sai. Đúng dạng là 00:00:04,000 --> 00:00:06,000. Sửa lại rồi bấm lần nữa."
    for cue in cues:
        if cue["end"] <= cue["start"]:
            at = segments_to_srt([{**cue, "text": "x"}]).splitlines()[1]
            return f"Dòng thời gian “{at}” bị sai: giờ kết thúc phải sau giờ bắt đầu. Sửa lại rồi bấm lần nữa."
        for row in cue["text"].split("\n"):
            if _TWO_CLOCKS.match(row):
                return f"Dòng thời gian “{row[:60]}” bị sai. Đúng dạng là 00:00:04,000 --> 00:00:06,000. Sửa lại rồi bấm lần nữa."
    return ""


_TAGGED = re.compile(r"[\[【［]\s*[#＃]\s*(\d+)\s*[\]】］]\s*(.*)")  # in Japanese and Korean Google writes other brackets
# Lines translated since the app started. After a refusal half way through a long video the
# next try goes on from there instead of asking for everything again.
_translated: dict[tuple[str, str, str], tuple[str, str]] = {}


def _translate_lines(
    lines: list[str],
    src_lang: str,
    dst_lang: str,
    on_progress: Optional[Callable[[float, str], None]] = None,
    stop_event: Optional[threading.Event] = None,
) -> tuple[list[str], str]:
    """Batch-translate lines with strict [#N] index alignment + per-line fallback.

    Raises TranslateError when the service refuses: a line is never handed back untranslated.
    """
    total = len(lines)

    def _known(k: int) -> Optional[tuple[str, str]]:
        return _translated.get((src_lang, dst_lang, lines[k]))

    def _keep(k: int, text: str, lang: str) -> None:
        _translated[(src_lang, dst_lang, lines[k])] = (text.strip() or lines[k], lang)

    # Pack lines into batches of ~1400 chars / max 18 lines for fast, accurate translation
    batches: list[list[int]] = []
    chars = 0
    for k in range(total):
        if _known(k):
            continue
        size = len(lines[k]) + 12
        if not batches or chars + size > 1400 or len(batches[-1]) >= 18:
            batches.append([])
            chars = 0
        batches[-1].append(k)
        chars += size

    for indices in batches:
        if stop_event and stop_event.is_set():
            raise InterruptedError("Đã dừng dịch phụ đề.")
        try:
            parsed: dict[int, str] = {}
            lang = src_lang
            try:
                block, lang = _gtx_patient("\n".join(f"[#{k}] {lines[k]}" for k in indices), src_lang, dst_lang, stop_event)
                rows = [row.strip() for row in block.splitlines() if row.strip()]
                for at, row in enumerate(rows):
                    m = _TAGGED.match(row)
                    if m:
                        parsed[int(m.group(1))] = m.group(2).strip()
                    elif len(rows) == len(indices):  # the tag was left out, the row is still in its place
                        parsed.setdefault(indices[at], row)
            except urllib.error.HTTPError:
                pass  # too long in one go: line by line
            for k in indices:
                if parsed.get(k):
                    _keep(k, parsed[k], lang)
                else:
                    _keep(k, *_gtx_patient(lines[k], src_lang, dst_lang, stop_event))
        except (TranslateError, urllib.error.HTTPError) as exc:
            done = sum(_known(k) is not None for k in range(total))
            raise TranslateError(f"Mới dịch được {done}/{total} câu. {exc}") from exc
        if on_progress:
            done = sum(_known(k) is not None for k in range(total))
            on_progress(done / total * 100.0, f"Đang dịch: {done}/{total} câu")

    known = [_translated[(src_lang, dst_lang, line)] for line in lines]
    return [text for text, _ in known], next((lang for _, lang in known if lang and lang != "auto"), src_lang)


@dataclass
class SubtitleSource:
    """Sentences with word times plus their translation: enough to cut the subtitles again at any time."""

    sentences: list[Sentence]
    texts: list[str]
    detected_lang: str


def build_tracks(
    source: SubtitleSource,
    cut_style: str = DEFAULT_CUT_STYLE,
    bilingual_order: str = "vi_top",
    layout: str = "landscape",
) -> dict[str, Any]:
    """Cut one translated source into every subtitle track the UI offers."""
    sentences, texts = source.sentences, source.texts
    style = normalize_style(cut_style)
    vi_cues = cut_translation(sentences, texts, style, layout)
    bi_cues = cut_bilingual(sentences, texts, style, layout, translation_on_top=bilingual_order != "orig_top")
    return {
        "ok": True,
        "detected_lang": source.detected_lang,
        "count": len(vi_cues),
        "sentences": len(sentences),
        "cut_style": style,
        "vi_srt": segments_to_srt(vi_cues),
        "bilingual_srt": segments_to_srt(bi_cues),
        "vi_txt": "\n".join(t for t in texts if t.strip()),  # plain text reads best as whole sentences
        "orig_srt": segments_to_srt(cut_original(sentences, style, layout)),
    }


def with_edits(source: SubtitleSource, shown: str, typed: str) -> Optional[SubtitleSource]:
    """`source` with the words the user typed into `shown`, a translated track cut from it.

    None when the typed track has times of its own or does not belong to `shown`: then it can only be used as it stands.
    """
    def letters(text: str) -> str:
        return "".join(text.split())

    typed_at: dict[tuple[float, float], str] = {}
    for cue in parse_srt_or_vtt(typed):
        at = cue["start"], cue["end"]
        typed_at[at] = f"{typed_at[at]} {cue['text']}" if at in typed_at else cue["text"]
    cues = parse_srt_or_vtt(shown)
    if not typed_at or not typed_at.keys() <= {(c["start"], c["end"]) for c in cues}:
        return None

    where = [(k, i) for k, text in enumerate(source.texts) for i, ch in enumerate(text) if not ch.isspace()]
    if letters("".join(source.texts)) != letters("".join(c["text"] for c in cues)):
        return None
    rows: list[list[tuple[int, int, str]]] = [[] for _ in source.texts]  # per sentence: [from, to, text now]
    done = 0
    for cue in cues:
        size = len(letters(cue["text"]))
        parts: list[list[int]] = []  # sentence, from, to
        for k, i in where[done : done + size]:
            if parts and parts[-1][0] == k:
                parts[-1][2] = i + 1
            else:
                parts.append([k, i, i + 1])
        done += size
        now = typed_at.get((cue["start"], cue["end"]), "")
        if letters(now) == letters(cue["text"]):
            texts = [source.texts[k][a:b] for k, a, b in parts]
        else:
            texts = _share_out(now, [source.texts[k][a:b] for k, a, b in parts])
        for (k, a, b), text in zip(parts, texts):
            rows[k].append((a, b, text))
    kept = []
    for sentence, text, pieces in zip(source.sentences, source.texts, rows):
        out, last = "", 0
        for a, b, piece in pieces:
            out += (" " if out and piece and a > last else "") + piece
            last = b
        if out.strip():
            kept.append((sentence, out))
    return SubtitleSource([s for s, _ in kept], [t for _, t in kept], source.detected_lang) if kept else None


def _share_out(text: str, parts: list[str]) -> list[str]:
    """Split a cue the user changed where the sentences in it met before."""
    out = []
    for part, rest in zip(parts[:-1], (parts[k + 1 :] for k in range(len(parts) - 1))):
        words, before, after = text.split(), part.split(), " ".join(rest).split()
        diff = SequenceMatcher(None, before + after, words, autojunk=False)
        cut = next((j1 + (len(before) - i1) if tag == "equal" else j2 for tag, i1, i2, j1, j2 in diff.get_opcodes() if i1 < len(before) <= i2), len(words))
        out.append(" ".join(words[:cut]))
        text = " ".join(words[cut:])
    return [*out, text]


def line_by_line(source: Optional[SubtitleSource]) -> bool:
    """Do the subtitles come from a file whose lines stay as they are (songs, most Chinese files)?"""
    return source is not None and sum(s.ready_made for s in source.sentences) > 0.5 * len(source.sentences)


def recut_srt(srt_text: str, cut_style: str = DEFAULT_CUT_STYLE, layout: str = "landscape", join_lines: bool = True) -> str:
    """Cut an .srt text again (one the user has edited by hand, for instance)."""
    sentences = build_sentences(parse_srt_or_vtt(srt_text), join_lines=join_lines, own_cues=True)
    return segments_to_srt(cut_original(sentences, cut_style, layout))


# Letters that only Vietnamese has (é, à, ô ... are in French and Portuguese too)
_ONLY_VIETNAMESE = re.compile(r"[đơưảạằắẳẵặầấẩẫậẻẽẹềếểễệỉịỏọồốổỗộờớởỡợủụừứửữựỳỷỹỵ]")


def is_vietnamese(texts: list[str]) -> bool:
    """About every second Vietnamese word has such a letter; no other language comes near."""
    words = unicodedata.normalize("NFC", " ".join(texts)).lower().split()
    return sum(bool(_ONLY_VIETNAMESE.search(w)) for w in words) >= 0.3 * max(1, len(words))


def translate_segments(
    segments: list[dict[str, Any]],
    src_lang: str = "auto",
    dst_lang: str = "vi",
    bilingual_order: str = "vi_top",  # "vi_top" | "orig_top"
    on_progress: Optional[Callable[[float, str], None]] = None,
    stop_event: Optional[threading.Event] = None,
    cut_style: str = DEFAULT_CUT_STYLE,  # "youtube" | "short" | "full"
    layout: str = "landscape",  # "landscape" | "portrait"
) -> tuple[dict[str, Any], Optional[SubtitleSource]]:
    """Translate whole sentences, then cut the result into short cues. Returns (tracks, source)."""
    sentences = build_sentences(segments)
    if not sentences:
        return {"ok": False, "error": "Không có câu phụ đề nào để dịch."}, None

    originals = [s.text for s in sentences]
    src_base, dst_base = src_lang.lower().split("-")[0], dst_lang.lower().split("-")[0]
    if src_base == "auto" and dst_base == "vi" and is_vietnamese(originals):
        src_base = src_lang = "vi"
    if src_base == dst_base != "zh":  # already in the target language (zh: Traditional -> Simplified still matters)
        texts, detected = originals, src_lang
    else:
        texts, detected = _translate_lines(originals, src_lang, dst_lang, on_progress, stop_event)
    source = SubtitleSource(sentences, texts, detected)
    return build_tracks(source, cut_style, bilingual_order, layout), source


def _probe_duration(video_path: str | Path, env: EnvInfo) -> float:
    """Fast ffprobe duration lookup in seconds (returns 0.0 on failure)."""
    if not env.ffprobe_path:
        return 0.0
    try:
        cp = subprocess.run(
            [
                env.ffprobe_path,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(video_path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            creationflags=CREATE_NO_WINDOW,
        )
        val = (cp.stdout or "").strip()
        return float(val) if val else 0.0
    except Exception:
        return 0.0


def _sound_args(video_path: str | Path, env: EnvInfo) -> list[str]:
    """Copy the sound as it is when an MP4 with it plays everywhere, else turn it into AAC."""
    codec = ""
    if env.ffprobe_path:
        cp = subprocess.run(
            [env.ffprobe_path, "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(video_path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=CREATE_NO_WINDOW,
        )
        codec = (cp.stdout or "").strip().split("\n")[0].strip(" ,\r")
    return ["-c:a", "copy"] if codec in ("", "aac", "mp3", "ac3", "eac3", "alac") else ["-c:a", "aac", "-b:a", "192k"]


def burn_vietsub_video(
    video_path: str | Path,
    srt_path: str | Path,
    dest_path: str | Path,
    env: EnvInfo,
    duration: float = 0.0,
    mode: str = "hardsub",    # "hardsub" | "soft"
    sub_scale: int = 100,     # text size, % of YouTube's default
    box_style: bool = True,   # True = YouTube's translucent dark box behind each line
    on_progress: Optional[Callable[[float, str], None]] = None,
    stop_event: Optional[threading.Event] = None,
    on_proc: Optional[Callable[[Optional[subprocess.Popen]], None]] = None,
) -> Path:
    """Embed or burn Vietnamese UTF-8 subtitles cleanly onto MP4 with live progress."""
    if not env.ffmpeg_path:
        raise RuntimeError(NO_FFMPEG)
    src = Path(video_path)
    srt = Path(srt_path)
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = temp_name(dest)
    if duration <= 0:
        duration = _probe_duration(src, env)

    cmd = [
        env.ffmpeg_path,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-progress",
        "pipe:1",
        "-nostats",
        "-i",
        str(src),
    ]

    tmp_ass: Optional[Path] = None
    cues = parse_srt_or_vtt(srt.read_text(encoding="utf-8", errors="replace"), keep_rows=True)
    if not cues:
        raise RuntimeError(wrong_time_line(""))
    if mode == "soft":
        tmp_ass = Path(tempfile.gettempdir()) / f"vietsub_{uuid.uuid4().hex[:10]}.srt"
        tmp_ass.write_text(segments_to_srt(cues), encoding="utf-8")
        cmd.extend([
            "-i", str(tmp_ass),
            "-map", "0:v", "-map", "0:a?", "-map", "1:0",
            "-c:v", "copy", *_sound_args(src, env), "-c:s", "mov_text",
            "-metadata:s:s:0", "language=vie",
            "-movflags", "+faststart",
            str(part),
        ])
    else:
        tmp_ass = Path(tempfile.gettempdir()) / f"vietsub_{uuid.uuid4().hex[:10]}.ass"
        width, height = probe_video_size(src, env)
        write_ass(cues, tmp_ass, width, height, sub_scale / 100.0, box_style)
        cmd.extend([
            "-vf", subtitles_filter(tmp_ass, width, height),
            "-c:v", "libx264", "-preset", "fast", "-crf", "19", "-pix_fmt", "yuv420p",
            *_sound_args(src, env),
            "-movflags", "+faststart",
            str(part),
        ])

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=CREATE_NO_WINDOW,
        )
        if on_proc:
            on_proc(proc)
        last_messages = read_messages(proc)

        cur_speed = ""
        last_emit = 0.0
        assert proc.stdout is not None
        for raw in proc.stdout:
            if stop_event and stop_event.is_set():
                _kill_proc_tree(proc)
                break
            s = raw.strip()
            if s.startswith("speed="):
                v = s.split("=", 1)[1].strip()
                if v and v != "N/A":
                    cur_speed = v
            elif s.startswith("out_time_us=") and duration > 0:
                try:
                    us = int(s.split("=", 1)[1].strip())
                    pct = max(0.0, min(99.5, (us / 1_000_000.0) / duration * 100.0))
                    now = time.monotonic()
                    if on_progress and (now - last_emit) >= 0.12:
                        last_emit = now
                        on_progress(pct, cur_speed)
                except ValueError:
                    pass
            elif s == "progress=end" and on_progress:
                on_progress(100.0, cur_speed)

        rc = proc.wait()
        err = last_messages()
        if on_proc:
            on_proc(None)

        if stop_event and stop_event.is_set():
            raise InterruptedError("Đã dừng xuất video.")
        if rc != 0 or not part.exists():
            raise RuntimeError(ffmpeg_problem(err, rc))
        return put_in_place(part, dest)
    finally:
        drop(part)
        if tmp_ass is not None:
            drop(tmp_ass)


class ClipboardTranslateMonitor:
    """Watches Windows Clipboard when toggled ON and translates copied text instantly into Vietnamese."""

    def __init__(
        self,
        read_clipboard_fn: Callable[[], str],
        on_result: Callable[[dict[str, Any]], None],
    ) -> None:
        self._read_clip = read_clipboard_fn
        self._on_result = on_result
        self._lock = threading.Lock()
        self._enabled = False
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_text = ""
        self._auto_vi_to_en = True

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    @property
    def auto_vi_to_en(self) -> bool:
        with self._lock:
            return self._auto_vi_to_en

    def mark_seen(self, text: str) -> None:
        """Prevent app-initiated clipboard writes from triggering a self-translation loop."""
        with self._lock:
            self._last_text = (text or "").strip()

    def set_enabled(self, enabled: bool, auto_vi_to_en: bool = True) -> bool:
        with self._lock:
            self._auto_vi_to_en = bool(auto_vi_to_en)
            if enabled == self._enabled:
                return self._enabled
            self._enabled = bool(enabled)

        if enabled:
            # Capture current clipboard so enabling does not immediately translate stale content
            try:
                self._last_text = (self._read_clip() or "").strip()
            except Exception:
                self._last_text = ""
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()
        else:
            self._stop.set()
        return self.enabled

    def stop(self) -> None:
        with self._lock:
            self._enabled = False
        self._stop.set()

    def _looks_translatable(self, txt: str) -> bool:
        if len(txt) < 2 or len(txt) > 20000:
            return False
        # Skip raw URLs, Windows file paths, or pure numbers
        if re.match(r"^(https?://|[A-Za-z]:\\|\\\\)", txt):
            return False
        if not re.search(r"[A-Za-z\u00C0-\u1EF9\u3040-\u30FF\u4E00-\u9FFF\uAC00-\uD7AF]", txt):
            return False
        return True

    def _loop(self) -> None:
        copies = ctypes.windll.user32.GetClipboardSequenceNumber  # counts how often something was copied
        failed = ("", -1)
        while not self._stop.is_set():
            time.sleep(0.45)
            if not self.enabled:
                break
            try:
                cur = (self._read_clip() or "").strip()
            except Exception:
                continue
            if not cur or cur == self._last_text or (cur, copies()) == failed:
                continue
            self._last_text = cur
            if not self._looks_translatable(cur):
                continue

            det, dst = "auto", "vi"
            try:
                res = translate_text(cur, src_lang="auto", dst_lang="vi", stop_event=self._stop)
                det = (res.get("detected_lang") or "auto").lower()
                translated = res.get("translated") or ""
                # Smart two-way: if user copies Vietnamese and auto_vi_to_en is ON, translate VI -> EN!
                if det.startswith("vi") and self._auto_vi_to_en:
                    res2 = translate_text(cur, src_lang="vi", dst_lang="en", stop_event=self._stop)
                    translated = res2.get("translated") or translated
                    dst = "en"
            except InterruptedError:
                break
            except Exception as exc:
                translated = f"Chưa dịch được. {exc}"
                self._last_text, failed = "", (cur, copies())  # copying the same text once more tries again
            with contextlib.suppress(Exception):  # the window is being closed
                self._on_result({"ts": datetime.now().strftime("%H:%M:%S"), "src_lang": det, "dst_lang": dst, "original": cur, "translated": translated})
