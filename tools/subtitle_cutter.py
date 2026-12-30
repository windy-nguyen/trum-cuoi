"""Subtitle cutter: turns long Whisper segments into short YouTube-style cues.

Whisper hands back whole paragraphs (one segment can hold 10-30 seconds of speech), which
covers half the picture when it is shown as a subtitle. This module rebuilds sentences from
the word timestamps and cuts a text - the original speech, its translation, or both side by
side - into cues of one or two short lines that end at natural places and follow the voice.

    segments (+ words) -> build_sentences() -> [translated elsewhere, sentence by sentence]
                       -> cut_original() / cut_translation() / cut_bilingual() -> cues

Standard library only, no I/O: it runs inside the packed app and is easy to test.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field, replace
from typing import Any, Optional, Sequence

from tools.subtitle_lexicon import COMPOUNDS, MAX_COMPOUND_SYLLABLES, MAX_PHRASE_SYLLABLES, NO_END, START_OK

# ===== Styles =====


@dataclass(frozen=True)
class CutStyle:
    lines: int  # most lines in one cue
    width: int  # most columns in one line (a Chinese/Japanese/Korean character takes two)
    max_sec: float  # longer cues are split if the words allow it
    calm_sec: float = 1.0  # shorter cues are avoided: when someone talks fast, the rows fill up instead
    cue_cost: float = 3.2  # what one more cue costs: higher = fewer, fuller cues
    fullness: float = 0.0  # what filling the second row costs


# youtube: 1-2 short lines | short: one line at a time | big: a few words at a time (Step 9) | full: whole sentences, no cutting
CUT_STYLES = ("youtube", "short", "big", "full")
DEFAULT_CUT_STYLE = "youtube"

# YouTube's own captions: 2 rows of 40 columns. On a tall clip it keeps the 40 columns and shrinks
# the letters; here the letters stay readable and the rows hold 30, which is the same width.
# The costs give cues like people make them: in Vietnamese 43 characters on average, nine out of
# ten stay for 2 seconds or more.
_STYLES: dict[tuple[str, str], CutStyle] = {
    ("youtube", "landscape"): CutStyle(lines=2, width=40, max_sec=6.0, calm_sec=2.0, cue_cost=1.0, fullness=2.0),
    ("youtube", "portrait"): CutStyle(lines=2, width=30, max_sec=5.0, calm_sec=2.0, cue_cost=1.0, fullness=2.0),
    ("short", "landscape"): CutStyle(lines=1, width=38, max_sec=4.0),
    ("short", "portrait"): CutStyle(lines=1, width=24, max_sec=3.0),
    ("big", "portrait"): CutStyle(lines=1, width=17, max_sec=1.8, calm_sec=0.6, cue_cost=2.0),
}
# Two languages on screen: one line each when the picture is wide, two short ones when it is tall
_BILINGUAL: dict[str, CutStyle] = {
    "landscape": CutStyle(lines=1, width=48, max_sec=5.0),
    "portrait": CutStyle(lines=2, width=30, max_sec=4.0, calm_sec=2.0, cue_cost=1.0, fullness=2.0),
}
CJK_WIDTH = 32  # 16 Chinese, Japanese or Korean characters in a row


def normalize_style(style: Any) -> str:
    return style if style in CUT_STYLES else DEFAULT_CUT_STYLE


def layout_for(width: int, height: int) -> str:
    """'portrait' for clips that are clearly taller than wide (phones, Shorts, TikTok)."""
    return "portrait" if height > width * 1.1 > 0 else "landscape"


# ===== Sentences =====

CUE_PAUSE = 0.9  # no cue runs across a silence this long
MID_PHRASE_PAUSE = 2.0  # ... unless the phrase is not finished ("with | the")
MID_WORD_PAUSE = 4.0  # ... or not even the word: then Whisper's times are wrong
COMMA_PAUSE = 5.0  # a sentence goes on after "..., (breath)", so it is translated in one piece
SENTENCE_MAX_CHARS = 260  # Whisper sometimes writes no full stop at all for minutes

_TERMINAL = ".!?…。！？｡"
_SOFT = ",;:，；：、､"
_DASHES = ("-", "–", "—")
_CLOSERS = "\"'”’»)]}」』）】》〉"
_OPENERS = "\"'“‘«([{「『（【《〈¿¡"
_ABBREVIATIONS = frozenset(
    "mr. mrs. ms. dr. st. vs. etc. e.g. i.e. no. jr. sr. prof. tp. ts. ths. gs. pgs. bs. ks. q. p. tx. tt.".split()
)


@dataclass
class Word:
    """One spoken word; `space` tells whether a blank goes before it (never in Chinese/Japanese)."""

    text: str
    start: float
    end: float
    space: bool = True
    opens: bool = False  # first word of a Whisper segment or a file cue: they begin at natural places


@dataclass
class Sentence:
    words: list[Word]
    ready_made: bool = False  # a cue of an existing .srt/.vtt: its own times are kept
    text: str = field(default="")
    unmarked_end: bool = False  # it is complete, although Whisper wrote no full stop

    def __post_init__(self) -> None:
        if not self.text:
            self.text = join_words(self.words)

    @property
    def start(self) -> float:
        return self.words[0].start

    @property
    def end(self) -> float:
        return self.words[-1].end


def join_words(words: Sequence[Word]) -> str:
    out: list[str] = []
    for i, w in enumerate(words):
        if i and w.space:
            out.append(" ")
        out.append(w.text)
    return "".join(out)


def join_rows(rows: Sequence[str]) -> str:
    """The rows of one cue as running text: a blank between them, except in Chinese/Japanese."""
    out = ""
    for row in (r.strip() for r in rows):
        if out and row and not (_is_unspaced(row[0]) and (_is_unspaced(out[-1]) or not out[-1].isascii())):
            out += " "
        out += row
    return out


def _is_unspaced(ch: str) -> bool:
    """Scripts written without blanks between words: Chinese, Japanese, Thai, Lao, Khmer, Burmese."""
    c = ord(ch)
    return (
        0x3040 <= c <= 0x30FF
        or 0x31F0 <= c <= 0x31FF
        or 0x3400 <= c <= 0x4DBF
        or 0x4E00 <= c <= 0x9FFF
        or 0xF900 <= c <= 0xFAFF
        or 0xFF66 <= c <= 0xFF9D
        or 0x20000 <= c <= 0x3FFFF
        or 0x0E00 <= c <= 0x0EFF
        or 0x1000 <= c <= 0x109F
        or 0x1780 <= c <= 0x17FF
    )


def _glues_to_previous(ch: str) -> bool:
    """Marks and signs that can never open a line in an unspaced script."""
    return (
        unicodedata.combining(ch) != 0
        or unicodedata.category(ch) in ("Mn", "Mc")
        or ch in _TERMINAL
        or ch in _SOFT
        or ch in _CLOSERS
        or ch in "ーぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮヵヶ々ゝゞヽヾ・％%～〜"
        or ch in "\u0e30\u0e32\u0e33\u0e45\u0e46\u0e2f\u0eb0\u0eb2\u0eb3\u0ec6"
    )


def _split_unspaced(chunk: str) -> list[str]:
    """'ChatGPT是什么？' -> ['ChatGPT', '是', '什', '么？'] (a Latin word stays whole)."""
    pieces: list[str] = []
    glue_next = False
    for ch in chunk:
        if pieces and (glue_next or _glues_to_previous(ch)):
            pieces[-1] += ch
        elif pieces and not _is_unspaced(ch) and not _is_unspaced(pieces[-1][-1]) and pieces[-1][-1] not in _TERMINAL + _SOFT:
            pieces[-1] += ch
        else:
            pieces.append(ch)
        glue_next = ch in _OPENERS or "\u0e40" <= ch <= "\u0e44" or "\u0ec0" <= ch <= "\u0ec4"
    return pieces


def split_text(text: str) -> list[tuple[str, bool]]:
    """Text -> [(piece, blank_before)]: the smallest units a line may be broken between."""
    pieces: list[tuple[str, bool]] = []
    pending = ""  # an opening dash or bracket waits for the word it belongs to
    for chunk in unicodedata.normalize("NFC", text or "").split():
        if not any(ch.isalnum() for ch in chunk):
            after_sentence = not pieces or _ending(pieces[-1][0]) == "end"
            if (chunk in _DASHES and after_sentence) or chunk in (">>", ">>>") or all(ch in _OPENERS for ch in chunk) and not pieces:
                pending = f"{pending} {chunk}".strip()
                continue
            if pieces:
                pieces[-1] = (f"{pieces[-1][0]} {chunk}", pieces[-1][1])
                continue
        if pending:
            chunk, pending = f"{pending} {chunk}", ""
        if any(_is_unspaced(ch) for ch in chunk):
            for n, part in enumerate(_split_unspaced(chunk)):
                pieces.append((part, n == 0))
        else:
            pieces.append((chunk, True))
    if pending:
        pieces.append((pending, True))
    return pieces


def _ending(piece: str) -> str:
    """How a piece ends: 'end' (sentence over), 'soft' (comma...) or ''."""
    bare = piece.rstrip(_CLOSERS + " ")
    if not bare:
        return ""
    last = bare[-1]
    if last in _TERMINAL:
        bare = bare.lstrip(_OPENERS)
        # "Dr.", "U.S.", "J. Smith" - but "Vâng ạ." and "you and I." are sentences
        if last == "." and (bare.lower() in _ABBREVIATIONS or re.fullmatch(r"(?:[A-Za-z]\.){2,}|[A-HJ-Z]\.", bare)):
            return ""
        return "end"
    if last in _SOFT or last in _DASHES and len(bare) > 1 and bare[-2] == " ":
        return "soft"
    return ""


def _starts_sentence(piece: str) -> bool:
    """False when the next word is lower case: 'Node.' + 'js' is not two sentences."""
    for ch in piece:
        if ch.isalpha():
            return not ch.islower()
        if ch.isdigit():
            return True
    return True


def spread_words(text: str, start: float, end: float) -> list[Word]:
    """Words of a line whose own times are unknown: share its duration by length."""
    pieces = split_text(text)
    if not pieces:
        return []
    sizes = [max(1, len(re.sub(r"\W", "", p))) for p, _ in pieces]
    breaths = [{"end": 9, "soft": 4}.get(_ending(p), 0) for p, _ in pieces]  # a pause, in letters
    breaths[-1] = 0
    total = sum(sizes) + sum(breaths)
    span = max(0.0, end - start)
    words: list[Word] = []
    done = 0
    for (piece, space), size, breath in zip(pieces, sizes, breaths):
        a = start + span * done / total
        words.append(Word(piece, a, start + span * (done + size) / total, space))
        done += size + breath
    return words


def _segment_words(seg: dict[str, Any]) -> list[Word]:
    """Whisper's words of one segment, joined into the units split_text() would give."""
    start, end = float(seg.get("start") or 0.0), float(seg.get("end") or 0.0)
    raw = seg.get("words") or []
    if not raw:
        return spread_words(str(seg.get("text") or ""), start, end)
    words: list[Word] = []
    for item in raw:
        try:
            a, b, text = float(item[0]), float(item[1]), unicodedata.normalize("NFC", str(item[2]))
        except (TypeError, ValueError, IndexError, KeyError):
            continue
        core = text.strip()
        if not core:
            continue
        spoken = any(ch.isalnum() for ch in core)
        joins = bool(words) and (
            not spoken
            or not text[:1].isspace()
            and not (_is_unspaced(core[0]) or _is_unspaced(words[-1].text[-1]))
        )
        if joins:
            words[-1].text += (" " if text[:1].isspace() else "") + core
            words[-1].end = max(words[-1].end, b)
        else:
            words.append(Word(core, a, max(a, b), text[:1].isspace() or not words))
    # A word cannot last seconds: Whisper stretches the first/last one across a silence
    for i, w in enumerate(words):
        longest = 0.6 + 0.12 * len(w.text)
        if w.end - w.start > longest:
            if i == 0 or w.start - words[i - 1].end > 0.1:
                w.start = w.end - longest
            else:
                w.end = w.start + longest
    return words


def _split_runaway(words: list[Word]) -> list[list[Word]]:
    """Cut a sentence that never ends: at its longest breath, or at a comma."""
    size = len(join_words(words))
    if size <= SENTENCE_MAX_CHARS or len(words) < 4:
        return [words]
    best, best_score = len(words) // 2, float("-inf")
    done = 0
    costs = _word_costs(words)
    for i in range(len(words) - 1):
        done += len(words[i].text) + 1
        balance = abs(done / size - 0.5) * 2.0  # 0 in the middle, 1 at the ends
        if balance > 0.75:
            continue
        pause = max(0.0, words[i + 1].start - words[i].end)
        score = min(pause, 1.0) * 3.0 - costs[i] * 0.6 - balance * 1.5
        if score > best_score:
            best, best_score = i + 1, score
    return _split_runaway(words[:best]) + _split_runaway(words[best:])


def _tidy_lines(segments: Sequence[dict[str, Any]], own_cues: bool = False) -> tuple[list[dict[str, Any]], bool]:
    """Cues of a subtitle file in running order, and whether they are automatic captions.

    YouTube's automatic captions roll: a cue stays while the next one comes up, or shows the row
    before it once more. Such cues overlap or repeat text and break off anywhere.
    """
    cues: list[dict[str, Any]] = []
    for seg in sorted(segments, key=lambda seg: float(seg.get("start") or 0.0)):
        text = " ".join(str(seg.get("text") or "").split())
        start, end = float(seg.get("start") or 0.0), float(seg.get("end") or 0.0)
        if not text:
            continue
        length = cues[-1]["end"] - cues[-1]["start"] if cues else 0.0
        later = start - cues[-1]["start"] if cues else 0.0
        if cues and later < max(0.05, min(1.0, 0.5 * length)) and min(end - start, length) > 0.05:
            # Two cues at the same moment (a sign and a voice, two people talking at once). A short call
            # into a long line comes first: at the end of it, it would be seconds late.
            calls = later >= 0.05 and end < cues[-1]["end"] - 1.0 and len(text) < len(cues[-1]["text"])
            cues[-1]["text"] = f"{text} {cues[-1]['text']}" if calls else f"{cues[-1]['text']} {text}"
            cues[-1]["end"] = max(cues[-1]["end"], end)
        else:
            cues.append({"start": start, "end": max(start, end), "text": text})

    def repeated(before: str, after: str) -> int:
        shown, words = before.split(), after.split()
        return next((k for k in range(min(len(shown), len(words)), 0, -1) if shown[-k:] == words[:k]), 0)

    def rolls(x: dict[str, Any], y: dict[str, Any]) -> bool:
        spoken = min(x["end"] - x["start"], y["end"] - y["start"]) > 0.12 * len(y["text"].split())
        return repeated(x["text"], y["text"]) > 0 and not (x["text"] == y["text"] and spoken)

    pairs = [] if own_cues else list(zip(cues, cues[1:]))  # what the app has cut itself never rolls
    if len(pairs) >= 3 and sum(rolls(x, y) for x, y in pairs) > len(pairs) * 0.5:
        fresh, before = [], ""
        for cue in cues:
            text = " ".join(cue["text"].split()[repeated(before, cue["text"]) :])
            before = cue["text"]
            if text:
                fresh.append({**cue, "text": text})
            elif fresh and cue["start"] - fresh[-1]["end"] < 0.05:
                fresh[-1]["end"] = max(fresh[-1]["end"], cue["end"])  # still on screen
        cues, rolling = fresh, True
    else:
        rolling = len(pairs) >= 3 and sum(y["start"] < x["end"] - 0.2 for x, y in pairs) > len(pairs) * 0.5
    if len(cues) >= 8 and sum(c["end"] - c["start"] < 0.7 and len(c["text"]) <= 14 and c["text"].count(" ") < 2 for c in cues) > 0.8 * len(cues):
        rolling = True  # word by word, as phone apps write them
    for cue, nxt in zip(cues, cues[1:]):
        cue["end"] = min(cue["end"], nxt["start"])
    return cues, rolling


def _capital_starts(words: Sequence[Word]) -> set[int]:
    """Words that begin a sentence although no full stop stands before them.

    Now and then Whisper stops writing punctuation for minutes, but goes on to open its segments
    with a capital letter. One capital says nothing (a name, a German noun), a run of them does.
    """
    marks = [
        (i, w.text.lstrip(_OPENERS)[:1].isupper() and w.text.split("'")[0] != "I")
        for i, w in enumerate(words)
        if i and w.opens and not _ending(words[i - 1].text)
    ]
    found = set()
    for k, (i, capital) in enumerate(marks):
        near = [c for _, c in marks[max(0, k - 4) : k + 5]]
        if capital and len(near) >= 4 and sum(near) >= 0.6 * len(near):
            found.add(i)
    return found


def _opens_line_of_its_own(text: str) -> bool:
    """'- a second speaker', '♪ song', '[door slams]': never the rest of the cue before it."""
    return text[:1] in "-–—♪♫#[(（【*" or text.startswith(">>")


def build_sentences(segments: Sequence[dict[str, Any]], join_lines: bool = False, own_cues: bool = False) -> list[Sentence]:
    """Whisper segments, or the cues of an .srt/.vtt, -> sentences with timed words.

    A cue of a file that holds whole sentences is kept as it is, with its own times. Sentences
    spread over several cues are put together, so they can be translated in one piece. Files
    that use no full stops (songs, many Chinese subtitles) stay line by line; automatic captions
    have none either but are fragments. join_lines=True puts everything together again.
    """
    has_words = any(seg.get("words") for seg in segments)
    lines, rolling = (segments, False) if has_words else _tidy_lines(segments, own_cues)
    stream: list[Word] = []
    first: list[int] = []  # where each line begins in the stream
    for seg in lines:
        first.append(len(stream))
        words = _segment_words(seg)
        if words and not rolling:
            words[0].opens = True
        for w in words:
            if stream and w.start < stream[-1].end:  # keep time running forward
                if w.start > stream[-1].start:
                    stream[-1].end = w.start
                else:
                    w.start = stream[-1].end
                    w.end = max(w.start, w.end)
            stream.append(w)
    if not stream:
        return []

    costs = _word_costs(stream, breaths=False)
    fresh = _capital_starts(stream) if has_words else set()
    over: list[bool] = []  # is a sentence over after this word?
    for i, w in enumerate(stream[:-1]):
        nxt = stream[i + 1]
        pause = nxt.start - w.end
        ending = _ending(w.text)
        if ending == "end" and (_starts_sentence(nxt.text) or pause >= 0.35) or i + 1 in fresh:
            over.append(True)
        else:
            over.append(pause >= (COMMA_PAUSE if ending else _silence_limit(costs[i])))
    over.append(True)

    kept: dict[int, int] = {}  # cues that stay as they are: first word -> word after the last
    if not has_words:
        spans = [(a, b) for a, b in zip(first, [*first[1:], len(stream)]) if a < b]
        lasts = [stream[b - 1].text.rstrip(_CLOSERS + " ") for _, b in spans]
        full_stops = sum(_ending(x) == "end" and x[-1] in ".。｡" and not x.endswith("..") for x in lasts)
        unmarked = sum(not _ending(x) for x in lasts)
        for a, b in spans:
            if not (join_lines or rolling) and full_stops < 0.2 * (full_stops + unmarked) or _opens_line_of_its_own(stream[a].text):
                over[b - 1] = True
                if a:
                    over[a - 1] = True
        if not join_lines:
            kept = {a: b for a, b in spans if (a == 0 or over[a - 1]) and over[b - 1]}

    sentences: list[Sentence] = []
    i = 0
    while i < len(stream):
        if i in kept:
            sentences.append(Sentence(stream[i : kept[i]], ready_made=True))
            i = kept[i]
            continue
        j = over.index(True, i) + 1
        parts = _split_runaway(stream[i:j])
        sentences.extend(Sentence(part) for part in parts)
        sentences[-1].unmarked_end = j in fresh
        i = j
    return sentences


# ===== Where a text may be broken =====


def _silence_limit(break_cost: float) -> float:
    return CUE_PAUSE if break_cost < 5.0 else MID_PHRASE_PAUSE if break_cost < 7.5 else MID_WORD_PAUSE


_EN_START = frozenset(
    "and but or so because that which who whom whose when where while if unless until although though since "
    "to for with without in on at from into onto over under between among through during before after about "
    "as than like of by then what how why".split()
)
_EN_NO_END = frozenset(
    "a an the of to in on at for from with by as and or but so because if that which who my your his her its our "
    "their this these those is are was were be been being am i we he she they you it not no very can could will "
    "would shall should may might must do does did have has had just more most than about into one two every "
    "each some any all even only also whether both such per via mr. mrs. dr. what when where how why while though "
    "although unless until there here let's let please three four five six seven eight nine ten eleven twelve "
    "fifteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand million billion".split()
)
# "it's | good", "we'll | see": a shortened verb belongs to what follows
_EN_SHORT_VERB = re.compile(r"[a-z]+(?:n['’]t|['’](?:s|re|m|ve|ll|d))")
# Small Vietnamese words that lean on the word before them: "cái | này", "đẹp | lắm"
_VI_NO_START = frozenset(
    "này kia ấy nọ nào gì nhau nữa đấy đâu vậy hết cả xong thôi lắm luôn quá nhất khác ra lên xuống nhé nha nhá nhỉ hả ạ à "
    "nhỏ to lớn cũ nóng lạnh đẹp xấu dài ngắn rộng hẹp nặng nhẹ mạnh yếu nhanh chậm cao thấp sâu xa "
    "dày mỏng cứng mềm sạch bẩn ngon rẻ đắt giàu nghèo trẻ già tươi khô ướt online live kỹ rõ nổi".split()
)
# They can end a line, but it is better if they do not (people do so about as often as anywhere)
_VI_WEAK_END = frozenset("là bị được về đến vào nhiều muốn tự".split())
# They open a noun phrase or a predicate: a fair place to break, though not as good as a new clause
_VI_FAIR_START = frozenset(
    "của những các một mỗi mọi từng vài nhiều đã đang sẽ có không chưa được bị cũng vẫn đều chỉ rất phải cần hãy đừng".split()
)
# "tôi | muốn": a pronoun that is the subject needs its verb. It is one when it opens the clause or
# follows one of these words; after others ("của bạn", "cho tôi") it ends its phrase.
_VI_PRONOUNS = frozenset("tôi tui bạn nó họ mình anh em chị cô chú ông bà ta chúng mày tao tớ cậu con".split())
_VI_BEFORE_SUBJECT = frozenset(
    "rằng mà khi nếu vì để và nhưng thì nên gì do bởi lúc là hoặc hay dù tuy muốn giúp khiến bảo nhờ mời khuyên lần nào thấy biết nghĩ nói tin mong hiểu "
    "nhớ hỏi kể".split()
)
# With one of these after it a pronoun is the subject: "mình | không muốn", "các bạn | vào trang chủ" ...
_VI_PREDICATE = frozenset(
    "không chẳng chưa sẽ đã đang cũng vẫn đều chỉ phải nên cần muốn có được bị mới lại còn hay thường vừa sắp từng định dám rất tự luôn cứ "
    "thấy nghĩ biết vào tới đến về qua ra lên cho theo để với ở".split()
)
_VI_GOVERNS_PRONOUN = frozenset("của với cho về bằng như từ cùng yêu thương gọi".split())  # ... but not after one of these
# Numbers in words: "hai | muỗng canh", "ba mươi | giây"; and what a number belongs to: "đúng | sáu tháng", "chương | một"
_VI_NUMBERS = frozenset("hai ba bốn năm sáu bảy tám chín mười mươi mốt lăm trăm nghìn ngàn triệu tỷ chục vạn phẩy".split())
_VI_BEFORE_NUMBER = frozenset(
    "đúng hơn kém gần khoảng tầm chừng cỡ độ đủ đầy mất thứ số tới đến lên suốt chương chiêu bước hiệp tập phần tầng cấp quận hạng vòng lớp "
    "bài tháng ngày mùng mồng lần đời kỳ".split()
)
# Single syllables that can close a phrase. Any other one mostly needs the next word: "tắt | điện thoại"
_VI_CLOSES = frozenset(
    "này kia đó ấy đây đấy nọ rồi thôi luôn nữa không được đâu hết cả nha nhé ạ à mình tôi bạn em anh chị họ nó ta là thì mà rằng ra lên xuống vào".split()
)
_JA_PARTICLES = frozenset("はがをにでともへやのてばしよねか")


_AROUND_WORD = _TERMINAL + _SOFT + _CLOSERS + _OPENERS + "-–— "
_OTHER_TONE_PLACE = dict(zip("oà oá oả oã oạ oè oé oẻ oẽ oẹ uỳ uý uỷ uỹ uỵ".split(), "òa óa ỏa õa ọa òe óe ỏe õe ọe ùy úy ủy ũy ụy".split()))
_I_OR_Y = re.compile("(?:[hklmst]|qu)[iìíỉĩị]")


def fold_spelling(word: str) -> str:
    """Vietnamese has two accepted spellings for some words: hoà/hòa, kĩ/kỹ. The word lists use the second."""
    if word[-2:] in _OTHER_TONE_PLACE and word[0] != "q":
        return word[:-2] + _OTHER_TONE_PLACE[word[-2:]]
    if _I_OR_Y.fullmatch(word):
        return word[:-1] + "yỳýỷỹỵ"["iìíỉĩị".index(word[-1])]
    return word


def _bare(piece: str) -> str:
    return fold_spelling(piece.strip(_AROUND_WORD).lower())


def _script(ch: str) -> str:
    c = ord(ch)
    if 0x3040 <= c <= 0x309F:
        return "hira"
    if 0x30A0 <= c <= 0x30FF or 0xFF66 <= c <= 0xFF9D:
        return "kata"
    if _is_unspaced(ch):
        return "han" if c >= 0x3400 else "thai"
    return "other"


def _unspaced_cost(prev: str, nxt: str) -> float:
    """Chinese/Japanese/Thai: no blanks to go by, so use the change of script and particles."""
    a, b = _script(prev[-1]), _script(nxt[0])
    if a == "thai" or b == "thai":
        return 6.0
    if a == b == "kata":
        return 8.0
    if a == "hira" and b != "hira":
        return 2.4 if prev[-1] in _JA_PARTICLES else 3.0
    if a == "han" and b == "hira":
        return 7.0
    if a == b == "hira":
        return 5.5
    if a != b:
        return 3.0
    if prev in "的了吗呢吧和与":
        return 3.0
    return 4.0


def _phrase_length(bare: Sequence[str], ends: Sequence[str], i: int, phrases: frozenset[str]) -> int:
    """Syllables of the longest listed phrase that begins at piece i (0: none)."""
    found, text = 0, ""
    for k in range(i, min(len(bare), i + MAX_PHRASE_SYLLABLES)):
        text = f"{text} {bare[k]}" if text else bare[k]
        if text in phrases:
            found = k - i + 1
        if ends[k]:
            break
    return found


def _phrase_ends_at(bare: Sequence[str], ends: Sequence[str], i: int, phrases: frozenset[str], tail: bool = False) -> bool:
    """tail: piece i is the end of a longer listed word, so it does not count alone ("hoàn thành" is not "thành")."""
    text = ""
    for k in range(i, max(-1, i - MAX_PHRASE_SYLLABLES), -1):
        if k < i and ends[k]:
            break
        text = f"{bare[k]} {text}" if text else bare[k]
        if text in phrases and not (tail and k == i):
            return True
    return False


def _inside_words(bare: Sequence[str], ends: Sequence[str]) -> list[float]:
    """Extra cost of breaking after each piece where that splits a listed word ("công | nghệ").

    Listed words can overlap by chance: "hoạt động" + "động kinh" + "kinh doanh". What counts is how
    the text is covered best; where two ways are as good as each other, neither is sure (2.5).
    """
    n = len(bare)
    words: list[tuple[int, int, int]] = []  # first piece, piece after the last, score
    for i in range(n - 1):
        text = bare[i]
        for j in range(i + 1, min(n, i + MAX_COMPOUND_SYLLABLES)):
            if ends[j - 1]:
                break
            text += " " + bare[j]
            if text in COMPOUNDS:
                words.append((i, j + 1, 10 * (j + 1 - i) - 1))  # one long word beats two short ones
    left, right = [0] * (n + 1), [0] * (n + 1)  # best cover of the pieces before / from here on
    k = 0
    by_end = sorted(words, key=lambda w: w[1])
    for p in range(1, n + 1):
        left[p] = left[p - 1]
        while k < len(by_end) and by_end[k][1] == p:
            left[p] = max(left[p], left[by_end[k][0]] + by_end[k][2])
            k += 1
    k = len(words) - 1
    for p in range(n - 1, -1, -1):
        right[p] = right[p + 1]
        while k >= 0 and words[k][0] == p:
            right[p] = max(right[p], right[words[k][1]] + words[k][2])
            k -= 1
    extra = [0.0] * n
    for a, b, score in words:
        if left[a] + score + right[b] == right[0]:
            for p in range(a + 1, b):
                extra[p - 1] = 2.5 if left[p] + right[p] == right[0] else 5.0
    return extra


def _is_subject(bare: Sequence[str], ends: Sequence[str], i: int) -> bool:
    if bare[i] == "chúng" or bare[i] not in _VI_PRONOUNS:
        return False
    before = bare[i - 1] if i else ""
    if (
        i + 1 < len(bare)
        and not ends[i]
        and bare[i + 1] in _VI_PREDICATE
        and before not in _VI_GOVERNS_PRONOUN
        and before not in ("chúng", "các", "tụi", "bọn")
    ):
        return True
    first = i - 1 if i and bare[i - 1] in ("chúng", "các", "tụi", "bọn") and not ends[i - 1] else i
    return first == 0 or ends[first - 1] != "" or bare[first - 1] in _VI_BEFORE_SUBJECT


def _stub_cost(width: int) -> float:
    """A word or two cut off from the rest of its clause: "..., hay |", "nó | cho thấy"."""
    return 2.0 if width <= 5 else 1.0 if width <= 8 else 0.0


def _break_costs(pieces: Sequence[tuple[str, bool]]) -> list[float]:
    """Cost of breaking after each piece: 0 = the sentence is over ... 9 = in the middle of a word."""
    n = len(pieces)
    bare = [_bare(p) for p, _ in pieces]
    ends = [_ending(p) for p, _ in pieces]
    costs = [3.0] * n
    inside = _inside_words(bare, ends)
    for i in range(n - 1):
        prev, nxt = pieces[i][0], pieces[i + 1][0]
        if ends[i] == "end":
            costs[i] = 0.0 if _starts_sentence(nxt) else 1.0
            continue
        if ends[i] == "soft":
            costs[i] = 0.9
            continue
        if not pieces[i + 1][1] and (_is_unspaced(nxt[0]) or _is_unspaced(prev[-1])):
            costs[i] = _unspaced_cost(prev, nxt)
            continue
        a, b = bare[i], bare[i + 1]
        tail = i > 0 and inside[i - 1] >= 5.0 and a not in ("là", "thì", "mà", "không", "chưa", "cũng", "mấy")
        cost = 3.0
        if prev[-1:] in _CLOSERS or nxt[:1] in _OPENERS:
            cost = 1.8
        opens = _phrase_length(bare, ends, i + 1, START_OK)
        if opens > 1:
            cost = min(cost, 1.3)
        elif b in _VI_FAIR_START and not ends[i + 1]:  # "... hiểu | không?" is a question tag, not a predicate
            cost = min(cost, 2.3)
        elif opens or b in _EN_START:
            cost = min(cost, 1.6)
        elif b in _VI_NO_START:
            cost += 2.0
        if (
            a in _EN_NO_END
            or _EN_SHORT_VERB.fullmatch(a)
            or _phrase_ends_at(bare, ends, i, NO_END, tail)
            or _is_subject(bare, ends, i)
        ):
            cost += 3.0
        elif a in _VI_WEAK_END and not tail:
            cost += 1.0
        if a[-1:].isdigit() or (b[:1].isdigit() and not a[-1:].isdigit()):
            cost += 2.0  # "5 | triệu", "năm | 2024"
        if prev[:1].isupper() and nxt[:1].isupper() and (i > 0 and ends[i - 1] != "end"):
            cost += 4.0  # a name: "Hà | Nội"
        elif nxt[:1].isupper() and prev[:1].islower() and cost >= 3.0:
            cost += 1.5  # what it is and its name: "huyện | Hòa Vang"
        if (
            3.0 <= cost < 6.0
            and a.isalpha()
            and prev[:1].islower()
            and a not in _VI_CLOSES
            and not inside[i]
            and not (i > 0 and inside[i - 1] >= 2.5)
            and not (opens or b in _VI_FAIR_START or b in _EN_START)
        ):
            cost += 1.0  # a single syllable before its object: "tắt | điện thoại"
        if b == "của" and i + 2 < n and not ends[i + 1] and bare[i + 2] in _VI_PRONOUNS:
            cost = max(cost, 4.5)  # "cuộc đời | của chúng"
        number = a in _VI_NUMBERS and (not tail or bare[i - 1] in _VI_NUMBERS or bare[i - 1] == "một")
        if number and b in _VI_NUMBERS:
            cost = 8.0  # "một trăm | nghìn"
        elif b == "rưỡi" or number and not (
            opens or b in _VI_FAIR_START or b in _EN_START or b in _VI_PRONOUNS and b != "con"
        ):
            cost += 3.0  # "hai | muỗng canh", "một tiếng | rưỡi"
        elif (b in _VI_NUMBERS or b == "một") and a in _VI_BEFORE_NUMBER and not tail and cost < 6.0:
            cost += 3.0  # "đúng | sáu tháng"
        costs[i] = cost
    # Never inside a word of several syllables
    for k, extra in enumerate(inside):
        if extra:
            costs[k] = max(costs[k], 3.0) + extra
    # Nor so that a word or two dangle
    since = until = 0
    for i in range(n - 1):
        since = text_width(pieces[i][0]) + (0 if i == 0 or ends[i - 1] else since + 1)
        if not ends[i]:
            costs[i] += _stub_cost(since)
    for i in range(n - 2, -1, -1):
        until = text_width(pieces[i + 1][0]) + (0 if i == n - 2 or ends[i + 1] else until + 1)
        if not ends[i]:
            closes = until <= 8 and "end" in ends[i + 1 : i + 4]  # "... của mình | không?"
            costs[i] += 3.0 if closes else _stub_cost(until)
    if n:
        costs[-1] = 0.0
    return costs


def _word_costs(words: Sequence[Word], breaths: bool = True) -> list[float]:
    """The same for spoken words, which also tell where Whisper began a new line or the speaker paused.

    breaths=False when it is the pause itself that is being judged: "nhiều ... cái" is no end of a phrase.
    """
    costs = _break_costs([(w.text, w.space) for w in words])
    since = 0
    for i, w in enumerate(words[1:]):
        since = text_width(words[i].text) + (since + 1 if i and not _ending(words[i - 1].text) else 0)
        if 1.2 < costs[i] < 7.5:  # nothing makes the middle of a word a good place
            hint = (3.0 if w.text[:1].isupper() else 1.5) if w.opens else 0.0
            if breaths and w.start - words[i].end >= 0.3 and not _stub_cost(since):
                hint = max(hint, 2.0)
            costs[i] = max(1.2, costs[i] - hint)
    return costs


# ===== Cutting =====


def text_width(text: str) -> int:
    """Columns a text takes: accents 0, Latin/Vietnamese 1, Chinese/Japanese/Korean 2."""
    total = 0
    for ch in text:
        if unicodedata.combining(ch):
            continue
        total += 2 if unicodedata.east_asian_width(ch) in "WF" else 1
    return total


@dataclass
class _Unit:
    """A piece of the text to cut, with the time it is spoken and the source words it covers."""

    text: str
    space: bool
    start: float
    end: float
    cost: float  # of breaking after it
    ending: str
    src: tuple[int, int] = (0, 0)  # range in the flat list of source words
    silence: float = CUE_PAUSE  # a pause this long after it ends the cue
    own_times: bool = False  # from an existing subtitle file: do not stretch it on screen
    unmarked_end: bool = False  # the sentence is over, but no full stop says so: change rows here


def _row_break_cost(cost: float) -> float:
    """A row break is less of a cut than a new cue - except in the middle of a word."""
    return 0.6 * cost + max(0.0, cost - 5.0) * 1.5


class _Cutter:
    """Shortest-path cut of one stretch of speech (no long silence inside)."""

    def __init__(
        self,
        units: list[_Unit],
        style: CutStyle,
        second: Optional["_Ruler"] = None,  # the original words, for bilingual cues
        second_costs: Sequence[float] = (),
    ) -> None:
        self.units = units
        self.style = style
        self.second = second
        self.second_costs = second_costs
        self.ruler = _Ruler([(u.text, u.space) for u in units])

    def _line_cost(self, i: int, j: int) -> Optional[float]:
        """Extra cost of showing units i..j as a cue; None when it does not fit."""
        width = self.ruler.width(i, j)
        limit = self.style.width
        if j - i == 1:
            return 0.0  # also for one endless word (a link): nothing to break
        unmarked = sum(u.unmarked_end for u in self.units[i : j - 1])
        if width <= limit and not unmarked:
            return 0.0
        if self.style.lines < 2:
            return 4.0 * unmarked if width <= limit else None
        best: Optional[float] = None
        for k in range(j - 1, i, -1):
            bottom = self.ruler.width(k, j)
            if bottom > limit:
                break
            top = self.ruler.width(i, k)
            if top > limit:
                continue
            last = self.units[k - 1]
            cost = _row_break_cost(last.cost) + 1.2 * abs(top - bottom) / limit + 4.0 * (unmarked - last.unmarked_end)
            if best is None or cost < best:
                best = cost
        return best

    def _cue_cost(self, i: int, j: int) -> Optional[float]:
        units, style = self.units, self.style
        fit = self._line_cost(i, j)
        if fit is None:
            return None
        after = units[j - 1].cost
        cost = style.cue_cost + fit + after + max(0.0, after - 5.0) * 4.0  # a word torn over two cues is the worst
        last = j == len(units)

        if self.second is not None:
            a, b = units[i].src[0], units[j - 1].src[1]
            over = self.second.width(a, b) - style.width * style.lines
            if over > 0 and j - i > 1:
                if over > style.width:
                    return None
                cost += 4.0 + over * 0.3
            if b <= a:
                cost += 6.0  # a cue without its counterpart in the other language
            elif not last:
                cost += 0.6 * self.second_costs[b - 1]

        width = self.ruler.width(i, j)
        full = width / style.width - 1.0  # 0 = one full row, 1 = two
        cost += style.fullness * (max(0.0, full) + 3.0 * max(0.0, full - 0.5))
        if width < 14 and not (i == 0 and last):
            cost += (14 - width) * 0.25
        seconds = units[j - 1].end - units[i].start
        if seconds > style.max_sec and j - i > 1:
            cost += (seconds - style.max_sec) * 2.5
        if not last:
            shown = max(0.05, min(units[j].start, units[j - 1].end + LINGER_SEC) - units[i].start)
            cost += max(0.0, style.calm_sec - shown) * 2.0 + max(0.0, 1.0 - shown) * 6.0
            cost += min(4.0, max(0.0, width / shown - 25.0) * 0.1)  # too fast to read

        over = i == 0 or units[i - 1].cost == 0.0 or units[i - 1].unmarked_end
        tail_from = clause_from = i
        for k in range(i, j - 1):
            silence = units[k + 1].start - units[k].end
            if silence > 0.35:
                early = self.ruler.width(i, k + 1) <= 6  # "hay ... cách làm": show the phrase a little early
                cost += min(6.0, silence * (2.5 if early else 5.0))
            if units[k].ending == "end" and units[k].cost == 0.0 or units[k].unmarked_end:
                cost += 1.8
                if tail_from == i and not over:
                    # "không? Bạn có thể ...": the last words of a sentence at the head of the next cue
                    cost += max(0.0, 3.5 - self.ruler.width(i, k + 1) * 0.12)
                tail_from = k + 1
            if units[k].ending or units[k].unmarked_end:
                clause_from = k + 1
        if clause_from > i and not units[j - 1].ending and not last:
            # "..., nhiều cái được |": a clause has just begun and is broken off; better to stop at the comma
            cost += max(0.0, after - 0.9) * max(0.0, 1.0 - self.ruler.width(clause_from, j) / 24.0)
            if tail_from > i:  # "... xong rồi. Tôi |": the same with a whole sentence
                cost += max(0.0, 4.5 - self.ruler.width(tail_from, j) * 0.15)
        return cost

    def _fits_whole(self) -> bool:
        n, room = len(self.units), self.style.width * self.style.lines
        if self._line_cost(0, n) is None or self.ruler.width(0, n) > room:
            return False
        return self.second is None or self.second.width(self.units[0].src[0], self.units[-1].src[1]) <= room

    def run(self) -> list[tuple[int, int]]:
        n = len(self.units)
        if self.units[0].own_times and self._fits_whole():
            return [(0, n)]  # somebody made this cue: leave it alone
        best: list[float] = [0.0] + [float("inf")] * n
        back = [0] * (n + 1)
        room = self.style.width * self.style.lines
        for i in range(n):
            if best[i] == float("inf"):
                continue
            for j in range(i + 1, n + 1):
                if j - i > 1 and self.ruler.width(i, j) > room:
                    break
                cost = self._cue_cost(i, j)
                if cost is not None and best[i] + cost < best[j]:
                    best[j] = best[i] + cost
                    back[j] = i
        spans: list[tuple[int, int]] = []
        j = n
        while j > 0:
            spans.append((back[j], j))
            j = back[j]
        return spans[::-1]


class _Ruler:
    """Width of any run of pieces in O(1)."""

    def __init__(self, pieces: Sequence[tuple[str, bool]]) -> None:
        self._space = [1 if space else 0 for _, space in pieces]
        self._sum = [0]
        for (text, _), blank in zip(pieces, self._space):
            self._sum.append(self._sum[-1] + blank + text_width(text))

    def width(self, i: int, j: int) -> int:
        return self._sum[j] - self._sum[i] - self._space[i] if j > i else 0


def break_lines(text: str, width: int, lines: int = 2) -> str:
    """Put line breaks into one cue: balanced lines, broken at natural places."""
    pieces = split_text(text)
    return _set_rows(pieces, _break_costs(pieces), width, lines)


def _set_rows(
    pieces: Sequence[tuple[str, bool]], costs: Sequence[float], width: int, lines: int, turns: Sequence[int] = ()
) -> str:
    """The pieces as rows of text. `turns`: pieces that should begin a row (a new speaker or sentence)."""
    n = len(pieces)
    ruler = _Ruler(pieces)

    def rows(cuts: Sequence[int]) -> str:
        return "\n".join(
            "".join((" " if k > i and pieces[k][1] else "") + pieces[k][0] for k in range(i, j)) for i, j in zip(cuts, cuts[1:])
        )

    def speaker(i: int) -> bool:
        text = pieces[i][0]
        return text[:2] in ("- ", "– ", "— ", ">>") or text[:1] in _DASHES and text[1:2].isalpha() and _ending(pieces[i - 1][0]) == "end"

    turns = [0, *(i for i in range(1, n) if i in turns or speaker(i)), n]
    if 2 < len(turns) <= lines + 1 and all(ruler.width(a, b) <= width for a, b in zip(turns, turns[1:])):
        return rows(turns)
    if n < 2 or ruler.width(0, n) <= width:
        return rows([0, n])
    if ruler.width(0, n) > 8 * width:  # a whole page in one cue: just fill the rows
        cuts = [0]
        for i in range(1, n):
            if ruler.width(cuts[-1], i + 1) > width:
                cuts.append(i)
        return rows([*cuts, n])
    best: Optional[tuple[float, list[int]]] = None
    count = 2
    while best is None or count <= lines:  # more rows than wanted only if the text cannot fit otherwise
        found = _lay_out(ruler, costs, n, count, width)
        if found is not None and (best is None or found[0] + 2.0 * count < best[0]):
            best = (found[0] + 2.0 * count, found[1])
        count += 1
    return rows(best[1])


def _lay_out(ruler: _Ruler, costs: Sequence[float], n: int, rows: int, width: int) -> Optional[tuple[float, list[int]]]:
    """Cheapest way to set n pieces in exactly `rows` rows: (cost, row boundaries)."""
    target = ruler.width(0, n) / rows
    # table[j] = cheapest layout of the first j pieces in the rows so far
    table: list[Optional[tuple[float, list[int]]]] = [(0.0, [0])] + [None] * n
    for row in range(1, rows + 1):
        nxt: list[Optional[tuple[float, list[int]]]] = [None] * (n + 1)
        for j in range(row, n + 1 if row == rows else n):
            for i in range(j - 1, row - 2, -1):
                w = ruler.width(i, j)
                if w > width and j - i > 1:
                    break
                if table[i] is None:
                    continue
                cost = table[i][0] + 1.3 * abs(w - target) / width + (0.8 * costs[j - 1] if j < n else 0.0)
                if nxt[j] is None or cost < nxt[j][0]:
                    nxt[j] = (cost, [*table[i][1], j])
        table = nxt
    return table[n]


# ===== Timing =====

CHAIN_GAP = 0.9  # neighbours closer than this touch, so the subtitle does not blink
LINGER_SEC = 0.8  # stay a moment after the last word when nothing follows
MAX_LINGER_SEC = 1.5  # ... longer if the text needs it, but not for ever
READ_CHARS_PER_SEC = 18.0
MIN_CUE_SEC = 1.0
BLINK_SEC = 0.7  # nobody reads a cue shorter than this


def _finish_times(cues: list[dict[str, Any]], languages: int = 1) -> list[dict[str, Any]]:
    """Close tiny gaps and leave enough time to read, without ever running into the next cue."""
    for k, cue in enumerate(cues):
        nxt = cues[k + 1]["start"] if k + 1 < len(cues) else float("inf")
        if not cue.pop("own_times", False):
            if nxt - cue["end"] < CHAIN_GAP:
                cue["end"] = max(cue["start"], nxt)
            else:
                need = max(MIN_CUE_SEC, text_width(cue["text"]) / languages / READ_CHARS_PER_SEC)
                stay = max(cue["end"] + LINGER_SEC, cue["start"] + need)
                cue["end"] = min(nxt - 0.08, stay, cue["end"] + MAX_LINGER_SEC)
    # A blink nobody can read keeps the screen a moment longer, at the cost of a longer neighbour
    for k, cue in enumerate(cues):
        need = BLINK_SEC - (cue["end"] - cue["start"])
        if need > 0 and k + 1 < len(cues) and cues[k + 1]["start"] - cue["end"] < 0.01:
            after = cues[k + 1]
            give = min(need, 0.3, max(0.0, after["end"] - after["start"] - BLINK_SEC))
            cue["end"] += give
            after["start"] = cue["end"]
            need -= give
        if need > 0 and k and cue["start"] - cues[k - 1]["end"] < 0.01:
            give = min(need, 0.15, max(0.0, cues[k - 1]["end"] - cues[k - 1]["start"] - BLINK_SEC))
            cue["start"] -= give
            cues[k - 1]["end"] = cue["start"]
    for k, cue in enumerate(cues):
        cue["index"] = k + 1
        cue["start"], cue["end"] = round(cue["start"], 3), round(max(cue["end"], cue["start"] + 0.05), 3)
    return cues


def _align(pieces: Sequence[tuple[str, bool]], costs: Sequence[float], words: Sequence[Word]) -> list[int]:
    """For each boundary between target pieces: the source word that starts there.

    A translation has no times of its own. Its boundaries are matched, in order, to the
    boundaries between the spoken words at the same relative position. Breaths and punctuation
    of the original attract the natural breaks of the translation and repel the bad ones.
    """
    m, n = len(pieces), len(words)
    if m < 2 or n < 1:
        return []
    src_len = [max(1, len(re.sub(r"\W", "", w.text))) for w in words]
    dst_len = [max(1, len(re.sub(r"\W", "", p))) for p, _ in pieces]
    scale = sum(src_len) / sum(dst_len)
    at = [0.0]
    for size in src_len:
        at.append(at[-1] + size)
    attract = [0.0] * (n + 1)
    resist = [0.0] + [1.5 * c for c in _word_costs(words)]
    for k in range(1, n):
        pause = max(0.0, words[k].start - words[k - 1].end)
        attract[k] = min(1.0, pause / 0.8) * 16.0 + (6.0 if _ending(words[k - 1].text) else 3.0 if words[k].opens else 0.0)

    # row[k] = cheapest way to put the boundaries so far, the latest one at source boundary k.
    # Only the first boundary to arrive at k takes the breath that lies there.
    prev = [0.0] + [float("inf")] * n
    trail: list[list[int]] = []
    pos = 0.0
    for j in range(m - 1):
        pos += dst_len[j] * scale
        affinity = max(-0.5, 1.0 - costs[j] / 4.0)  # full stop 1 ... middle of a word -0.5
        row = [0.0] * (n + 1)
        came = [0] * (n + 1)
        low, low_k = float("inf"), 0
        for k in range(n + 1):
            arrive = low - affinity * attract[k]
            if prev[k] <= arrive:
                best, came[k] = prev[k], k
            else:
                best, came[k] = arrive, low_k
            row[k] = best + abs(pos - at[k]) + resist[k]
            if prev[k] < low:
                low, low_k = prev[k], k
        prev = row
        trail.append(came)
    k = min(range(n + 1), key=lambda x: prev[x])
    out = [k]
    for came in reversed(trail[1:]):
        k = came[k]
        out.append(k)
    return out[::-1]


def _units_for(sentence: Sentence, text: str, base: int) -> list[_Unit]:
    """Pieces of `text` (the sentence itself or its translation) with the time they are spoken."""
    words = sentence.words
    if text == sentence.text:
        pieces = [(w.text, w.space) for w in words]
        starts = list(range(len(words) + 1))
    else:
        pieces = split_text(text)
        if not pieces:
            return []
        starts = [0, *_align(pieces, _break_costs(pieces), words), len(words)]
    spoken = text == sentence.text
    costs = _word_costs(words) if spoken else _break_costs(pieces)
    limits = [_silence_limit(c) for c in (_word_costs(words, breaths=False) if spoken else costs)]
    units: list[_Unit] = []
    for i, (piece, space) in enumerate(pieces):
        a, b = starts[i], starts[i + 1]
        begin = words[a].start if a < len(words) else words[-1].end
        finish = words[b - 1].end if b > a else begin
        units.append(
            _Unit(
                piece, space, begin, max(begin, finish), costs[i], _ending(piece), (base + a, base + b), limits[i], sentence.ready_made
            )
        )
    if units[-1].ending != "end" and not sentence.ready_made:
        units[-1].cost = 1.2  # cut by a breath or by length, not by a full stop
        units[-1].unmarked_end = sentence.unmarked_end
    return units


def _stretches(sentences: Sequence[Sentence], texts: Sequence[str]) -> tuple[list[list[_Unit]], list[Word]]:
    """Units grouped into stretches of speech without a long silence, plus all source words."""
    flat: list[Word] = []
    groups: list[list[_Unit]] = []
    after_ready_made = True
    for sentence, text in zip(sentences, texts):
        units = _units_for(sentence, text, len(flat))
        flat.extend(sentence.words)
        if not units:
            continue
        units[0].space = not _is_unspaced(units[0].text[0])
        for n, unit in enumerate(units):
            last = groups[-1][-1] if groups else None
            if (
                last is None
                or n == 0 and (after_ready_made or sentence.ready_made)
                or not sentence.ready_made and unit.start - last.end >= last.silence
            ):
                groups.append([])
            groups[-1].append(unit)
        after_ready_made = sentence.ready_made
    return groups, flat


def _join_units(units: Sequence[_Unit]) -> str:
    return "".join((" " if k and u.space else "") + u.text for k, u in enumerate(units))


def _unit_rows(units: Sequence[_Unit], rules: CutStyle) -> str:
    turns = [k + 1 for k, u in enumerate(units[:-1]) if u.unmarked_end]
    return _set_rows([(u.text, u.space) for u in units], [u.cost for u in units], rules.width, rules.lines, turns)


def _whole_sentences(sentences: Sequence[Sentence], texts: Sequence[str]) -> list[dict[str, Any]]:
    return _finish_times(
        [
            {"start": s.start, "end": s.end, "text": t, "own_times": s.ready_made}
            for s, t in zip(sentences, texts)
            if t.strip()
        ]
    )


def _rules(style: str, layout: str, lines: Sequence[str]) -> CutStyle:
    rules = _STYLES[(style, "portrait" if layout == "portrait" else "landscape")]
    sample = "".join(lines[:200])
    letters = sum(ch.isalpha() for ch in sample)
    wide = sum(unicodedata.east_asian_width(ch) in "WF" for ch in sample if ch.isalpha())
    return replace(rules, width=min(rules.width, CJK_WIDTH)) if wide * 2 > letters else rules


def _clean(sentences: Sequence[Sentence], texts: Optional[Sequence[str]]) -> list[str]:
    if texts is None:
        return [s.text for s in sentences]
    return [" ".join(str(t or "").split()) or s.text for s, t in zip(sentences, texts)]


def cut_translation(
    sentences: Sequence[Sentence],
    texts: Optional[Sequence[str]],
    style: str = DEFAULT_CUT_STYLE,
    layout: str = "landscape",
) -> list[dict[str, Any]]:
    """Cues for `texts` (one per sentence), timed by the original words. texts=None: the original."""
    lines = _clean(sentences, texts)
    if normalize_style(style) == "full":
        return _whole_sentences(sentences, lines)
    rules = _rules(normalize_style(style), layout, lines)
    groups, _ = _stretches(sentences, lines)
    cues: list[dict[str, Any]] = []
    for units in groups:
        for i, j in _Cutter(units, rules).run():
            cues.append(
                {
                    "start": units[i].start,
                    "end": units[j - 1].end,
                    "text": _unit_rows(units[i:j], rules),
                    "own_times": units[i].own_times and j == len(units),
                }
            )
    return _finish_times(cues)


def cut_original(
    sentences: Sequence[Sentence], style: str = DEFAULT_CUT_STYLE, layout: str = "landscape"
) -> list[dict[str, Any]]:
    """Cues for the original speech."""
    return cut_translation(sentences, None, style, layout)


def speech_lines(sentences: Sequence[Sentence], texts: Optional[Sequence[str]] = None) -> list[dict[str, Any]]:
    """Phrases for the dubbing voice: exact speaking times, and never two sentences in one line."""
    rules = _STYLES[("youtube", "landscape")]
    out: list[dict[str, Any]] = []
    for sentence, text in zip(sentences, _clean(sentences, texts)):
        for units in _stretches([sentence], [text])[0]:
            for i, j in _Cutter(units, rules).run():
                out.append({"start": units[i].start, "end": units[j - 1].end, "text": _join_units(units[i:j])})
    return out


def cut_bilingual(
    sentences: Sequence[Sentence],
    texts: Sequence[str],
    style: str = DEFAULT_CUT_STYLE,
    layout: str = "landscape",
    translation_on_top: bool = True,
) -> list[dict[str, Any]]:
    """Cues with the translation and the matching original words, one line each where they fit."""
    lines = _clean(sentences, texts)
    if normalize_style(style) == "full":
        cues = _whole_sentences(sentences, lines)
        originals = [s.text for s, t in zip(sentences, lines) if t.strip()]
        for cue, orig in zip(cues, originals):
            cue["text"] = _stack(cue["text"], orig, translation_on_top)
        return cues
    portrait = layout == "portrait"
    rules = _BILINGUAL["portrait" if portrait else "landscape"]
    if style == "short":
        rules = _STYLES[("short", "portrait" if portrait else "landscape")]
    groups, flat = _stretches(sentences, lines)
    ruler, second_costs = _Ruler([(w.text, w.space) for w in flat]), _word_costs(flat)
    cues = []
    for units in groups:
        for i, j in _Cutter(units, rules, ruler, second_costs).run():
            a, b = units[i].src[0], units[j - 1].src[1]
            orig = join_words(flat[a:b])
            cues.append(
                {
                    "start": units[i].start,
                    "end": units[j - 1].end,
                    "text": _stack(
                        _unit_rows(units[i:j], rules),
                        break_lines(orig, rules.width, rules.lines) if orig else "",
                        translation_on_top,
                    ),
                    "own_times": units[i].own_times and j == len(units),
                }
            )
    return _finish_times(cues, languages=2)


def _stack(translation: str, original: str, translation_on_top: bool) -> str:
    rows = [translation, original] if translation_on_top else [original, translation]
    return "\n".join(r for r in rows if r)
