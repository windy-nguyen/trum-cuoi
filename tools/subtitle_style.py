"""YouTube-player look for burned-in subtitles.

White text without an outline; every row sits on its own translucent near-black box, the rows
are stacked and centred at the bottom. The cues are written to an .ass file that ffmpeg draws
with libass. Sizes and colours are those of YouTube's own player style sheet.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any, Sequence

from tools.subtitle_cutter import break_lines, text_width

FONT_NAME = "Arial"  # on every Windows machine, and in YouTube's own font list
FONT_FILE = "arial.ttf"
# libass measures a font from the top of its tallest letter to the bottom of its lowest one,
# CSS (YouTube) by its em square: for Arial the first is 2288/2048 of the second.
ASS_PER_EM = 2288 / 2048
MEASURE_SIZE = 2048  # widths taken at this size and scaled down match libass to a pixel or two


def text_em(width: int, height: int, scale: float = 1.0) -> float:
    """Letter size in pixels. 100% is YouTube's default: 16 px in a 640x360 player."""
    return 16.0 * max(min(width, height) / 360.0, width / 640.0) * scale


@lru_cache(maxsize=1)
def _font() -> Any:
    try:
        from PIL import ImageFont

        return ImageFont.truetype(FONT_FILE, MEASURE_SIZE)
    except (ImportError, OSError):
        return None


def measure(text: str, em: float) -> float:
    """Width of a row in pixels."""
    font = _font()
    if font is None or not all(ord(ch) < 0x2E80 for ch in text):  # Arial has no Chinese/Japanese/Korean
        return text_width(text) * em * 0.54
    return font.getlength(text) * em / MEASURE_SIZE


def _fit_rows(text: str, em: float, room: float) -> list[str]:
    """Rows of a cue; a row that is wider than the picture is broken again."""
    rows: list[str] = []
    for row in (" ".join(r.split()) for r in unicodedata.normalize("NFC", text).split("\n")):
        if not row:
            continue
        columns = text_width(row)
        parts = [row]
        while max(measure(p, em) for p in parts) > room and columns > 8:
            columns = min(columns - 1, int(columns * room / max(measure(p, em) for p in parts)))
            parts = break_lines(row, max(8, columns)).split("\n")
        for part in parts:
            while measure(part, em) > room and len(part) > 1:  # a link: no blank to break it at
                cut = next(k for k in range(len(part) - 1, 0, -1) if k == 1 or measure(part[:k], em) <= room)
                rows.append(part[:cut])
                part = part[cut:]
            rows.append(part)
    return rows


def _on_screen(cues: Sequence[dict[str, Any]]) -> list[tuple[float, float, list[str]]]:
    """What is shown when. Cues of a file may overlap in time: they are stacked, the newest at the bottom."""
    queue = sorted(
        ((float(c["start"]), float(c["end"]), c["rows"]) for c in cues if c["rows"] and c["end"] > c["start"]), key=lambda c: c[0]
    )
    times = sorted({t for a, b, _ in queue for t in (a, b)})
    shown: list[tuple[float, float, list[str]]] = []
    active: list[tuple[float, float, list[str]]] = []
    k = 0
    for a, b in zip(times, times[1:]):
        while k < len(queue) and queue[k][0] <= a:
            active.append(queue[k])
            k += 1
        active = [cue for cue in active if cue[1] > a]
        if active:
            shown.append((a, b, [row for cue in active for row in cue[2]]))
    return shown


def ass_time(seconds: float) -> str:
    cs = max(0, int(round(seconds * 100)))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def ass_escape(text: str) -> str:
    # A word joiner keeps libass from reading "\n" or "\h" inside the text as a command
    return text.replace("\\", "\\\u2060").replace("{", "\\{").replace("}", "\\}")


def _font_for(row: str) -> str:
    """Arial has no Chinese, Japanese or Korean. Left alone, libass takes each missing letter from whichever font has
    it, so one row mixes a bold and a thin one. These three are on every Windows 10 and 11."""
    if any(0x3040 <= ord(ch) <= 0x30FF for ch in row):
        return "Yu Gothic UI"
    if any(0xAC00 <= ord(ch) <= 0xD7AF for ch in row):
        return "Malgun Gothic"
    if any(0x2E80 <= ord(ch) <= 0x9FFF or 0xF900 <= ord(ch) <= 0xFAFF for ch in row):
        return "Microsoft YaHei"
    return FONT_NAME


def write_ass(
    cues: Sequence[dict[str, Any]],
    dest: str | Path,
    width: int,
    height: int,
    scale: float = 1.0,
    box: bool = True,
) -> Path:
    """Write the cues as an .ass file made for a picture of width x height pixels."""
    if width <= 0 or height <= 0:
        width, height = 1280, 720  # size unknown: libass scales the whole layout to the picture
    em = text_em(width, height, max(0.5, min(2.5, scale)))
    # Even numbers: colours are stored for blocks of 2x2 pixels, so odd edges get a faint coloured line
    size = max(12, 2 * round(em * ASS_PER_EM / 2))
    em = size / ASS_PER_EM
    pad_x, pad_y = max(2, round(em * 0.25)), max(1, round((em * 1.172 - size) / 2))
    pitch = size + 2 * pad_y  # height of a box, and the distance between two rows
    # YouTube: 2% from the edge, moved up while the player's buttons show. A burned-in subtitle cannot
    # move, so it stays clear of them: of a player's bar, and of the texts TikTok and Shorts put there.
    clear = 0.22 if height > width * 1.6 else 0.05
    bottom = 2 * round(height * (1 - clear) / 2)
    if box:
        # BorderStyle 4 = a box behind the text in the "shadow" colour (alpha 40 = 75% solid). It is as
        # wide as the widest row of its event, hence one event per row.
        look = f"&H00FFFFFF,&H00FFFFFF,&HFF000000,&H40080808,0,0,0,0,100,100,0,0,4,0,{pad_y}"
    else:
        look = f"&H00FFFFFF,&H00FFFFFF,&H00000000,&H60000000,0,0,0,0,100,100,0,0,1,{max(1.0, em * 0.075):.1f},{em * 0.03:.1f}"
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding",
        f"Style: Default,{FONT_NAME},{size},{look},2,0,0,{height - bottom},-1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    room = width * 0.96 - 2 * pad_x
    for start, end, rows in _on_screen([{**cue, "rows": _fit_rows(str(cue.get("text") or ""), em, room)} for cue in cues]):
        event = f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Default,,0,0,0,,"
        fit = min(1.0, bottom / (len(rows) * pitch))  # more rows than the picture is high: smaller letters for this cue
        letters, above, step, smaller = size, pad_y, pitch, ""
        if fit < 1.0:
            letters, above = 2 * int(size * fit / 2), max(1, int(pad_y * fit))
            step, smaller = letters + 2 * above, f"\\fs{letters}\\yshad{above}"
        if box:
            for i, row in enumerate(rows):
                y = bottom - above - (len(rows) - 1 - i) * step
                font = _font_for(row)
                lines.append(
                    f"{event}{{\\pos({width // 2},{y})\\xshad{pad_x}{smaller}"
                    + (f"\\fn{font}" if font != FONT_NAME else "") + f"}}{ass_escape(row)}"
                )
        else:
            styled = [f"{{\\fn{_font_for(row)}{f'{chr(92)}fs{letters}' if smaller else ''}}}{ass_escape(row)}" for row in rows]
            plain = not smaller and all(_font_for(row) == FONT_NAME for row in rows)
            lines.append(event + "\\N".join(map(ass_escape, rows) if plain else styled))
    out = Path(dest)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def subtitles_filter(ass_path: str | Path, width: int = 0, height: int = 0) -> str:
    """ffmpeg filter that burns the file in, for -vf or inside -filter_complex.

    The steps before it change nothing on an ordinary clip. They square oblong pixels, even out odd
    sizes and bring full-range phone video to the usual range, so that white is really white.
    """
    path = re.sub(r"([\\':])", r"\\\1", str(ass_path).replace("\\", "/"))  # special inside an option
    path = re.sub(r"([\\'\[\],;])", r"\\\1", path)  # special inside a filter graph
    prepare = f"scale={width}:{height}:out_range=tv,setsar=1,format=yuv420p," if width > 0 and height > 0 else ""
    return f"{prepare}ass=filename={path}"
