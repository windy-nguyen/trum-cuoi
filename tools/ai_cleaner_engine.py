"""Step 2 Engine: AI Text Watermark/Format Cleaner & Image Metadata/Watermark Removal.

Pure Pillow + NumPy implementation (fast, self-contained, zero OpenCV 126 MB bloat).
"""

from __future__ import annotations

import base64
import io
import json
import re
import struct
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from PIL import Image, ImageCms, ImageFilter, ImageOps

from tools.export_file import free_name
from tools.later import Later

np = Later("numpy")

# ============================================================================
# PART A — TEXT AI WATERMARK & FORMATTING CLEANER
# ============================================================================

INVISIBLE_CHAR_NAMES: dict[int, str] = {
    0x00AD: "Soft Hyphen (SHY)",
    0x034F: "Combining Grapheme Joiner (CGJ)",
    0x061C: "Arabic Letter Mark",
    0x115F: "Hangul Choseong Filler",
    0x1160: "Hangul Jungseong Filler",
    0x17B4: "Khmer Vowel Inherent Aq",
    0x17B5: "Khmer Vowel Inherent Aa",
    0x180E: "Mongolian Vowel Separator",
    0x200B: "Zero Width Space (ZWSP)",
    0x200C: "Zero Width Non-Joiner (ZWNJ)",
    0x200D: "Zero Width Joiner (ZWJ)",
    0x200E: "Left-to-Right Mark (LRM)",
    0x200F: "Right-to-Left Mark (RLM)",
    0x202A: "Left-to-Right Embedding",
    0x202B: "Right-to-Left Embedding",
    0x202C: "Pop Directional Formatting",
    0x202D: "Left-to-Right Override",
    0x202E: "Right-to-Left Override",
    0x2060: "Word Joiner (WJ)",
    0x2061: "Function Application (Invisible)",
    0x2062: "Invisible Times",
    0x2063: "Invisible Separator",
    0x2064: "Invisible Plus",
    0x2066: "Left-to-Right Isolate",
    0x2067: "Right-to-Left Isolate",
    0x2068: "First Strong Isolate",
    0x2069: "Pop Directional Isolate",
    0x3164: "Hangul Filler",
    0xFEFF: "Zero Width No-Break Space / BOM",
    0xFFA0: "Halfwidth Hangul Filler",
}

SPECIAL_SPACE_NAMES: dict[int, str] = {
    0x00A0: "Non-Breaking Space (NBSP)",
    0x1680: "Ogham Space Mark",
    0x2000: "En Quad Space",
    0x2001: "Em Quad Space",
    0x2002: "En Space",
    0x2003: "Em Space",
    0x2004: "Three-Per-Em Space",
    0x2005: "Four-Per-Em Space",
    0x2006: "Six-Per-Em Space",
    0x2007: "Figure Space",
    0x2008: "Punctuation Space",
    0x2009: "Thin Space",
    0x200A: "Hair Space",
    0x202F: "Narrow No-Break Space (NNBSP)",
    0x205F: "Medium Mathematical Space",
    0x3000: "Ideographic Full-Width Space",
}

# Cyrillic & Greek confusable lookalikes sometimes injected as text watermarks
HOMOGLYPH_MAP: dict[str, str] = {
    "\u0410": "A", "\u0430": "a",  # Cyrillic A/a
    "\u0412": "B",                 # Cyrillic Ve
    "\u0421": "C", "\u0441": "c",  # Cyrillic Es
    "\u0415": "E", "\u0435": "e",  # Cyrillic Ie
    "\u041d": "H",                 # Cyrillic En
    "\u0406": "I", "\u0456": "i",  # Cyrillic dotted I
    "\u0408": "J", "\u0458": "j",  # Cyrillic Je
    "\u041a": "K",                 # Cyrillic Ka
    "\u041c": "M",                 # Cyrillic Em
    "\u041e": "O", "\u043e": "o",  # Cyrillic O
    "\u0420": "P", "\u0440": "p",  # Cyrillic Er
    "\u0405": "S", "\u0455": "s",  # Cyrillic Dze
    "\u0422": "T",                 # Cyrillic Te
    "\u0425": "X", "\u0445": "x",  # Cyrillic Ha
    "\u0423": "Y", "\u0443": "y",  # Cyrillic U/y
    "\u0391": "A", "\u0392": "B", "\u0395": "E", "\u0396": "Z",
    "\u0397": "H", "\u0399": "I", "\u039a": "K", "\u039c": "M",
    "\u039d": "N", "\u039f": "O", "\u03a1": "P", "\u03a4": "T",
    "\u03a5": "Y", "\u03a7": "X", "\u03bf": "o",
}

TYPOGRAPHY_REPLACEMENTS: list[tuple[str, str, str]] = [
    ("\u201c", '"', "Smart Quote Left (“)"),
    ("\u201d", '"', "Smart Quote Right (”)"),
    ("\u201e", '"', "Low Double Quote („)"),
    ("\u00ab", '"', "Guillemet Left («)"),
    ("\u00bb", '"', "Guillemet Right (»)"),
    ("\u2018", "'", "Smart Single Quote Left (‘)"),
    ("\u2019", "'", "Smart Single Quote Right (’)"),
    ("\u201a", "'", "Low Single Quote (‚)"),
    ("\u2032", "'", "Prime (′)"),
    ("\u2033", '"', "Double Prime (″)"),
    ("\u2026", "...", "Ellipsis (…)"),
    ("\u2212", "-", "Unicode Minus (−)"),
]


@dataclass
class TextCleanOptions:
    remove_invisible: bool = True
    normalize_spaces: bool = True
    fix_homoglyphs: bool = True
    normalize_typography: bool = True
    strip_markdown: bool = False
    clean_whitespace: bool = True


def _is_emoji_codepoint(cp: int) -> bool:
    return (
        0x1F300 <= cp <= 0x1FAFF
        or 0x2600 <= cp <= 0x27BF
        or 0x1F1E6 <= cp <= 0x1F1FF
    )


def _is_invisible_watermark_cp(cp: int) -> bool:
    if cp in INVISIBLE_CHAR_NAMES:
        return True
    if 0xE0000 <= cp <= 0xE007F:  # Unicode Tag Block (invisible watermark/prompt encoding)
        return True
    if 0xFE00 <= cp <= 0xFE0F or 0xE0100 <= cp <= 0xE01EF:  # Variation selectors
        return True
    return False


def _describe_invisible_cp(cp: int) -> str:
    if cp in INVISIBLE_CHAR_NAMES:
        return INVISIBLE_CHAR_NAMES[cp]
    if 0xE0000 <= cp <= 0xE007F:
        return "Unicode Tag Character (Ẩn)"
    if 0xFE00 <= cp <= 0xFE0F or 0xE0100 <= cp <= 0xE01EF:
        return "Variation Selector"
    return unicodedata.name(chr(cp), f"U+{cp:04X}")


def _strip_markdown_formatting(text: str) -> tuple[str, int]:
    """Remove common AI Markdown syntax cleanly while preserving readable structure."""
    changes = 0

    def _sub(pattern: str, repl: str, src: str, flags: int = 0) -> str:
        nonlocal changes
        new_src, n = re.subn(pattern, repl, src, flags=flags)
        changes += n
        return new_src

    out = text
    # Code fences ```lang\n...\n``` -> keep inner text
    out = _sub(r"```[a-zA-Z0-9_+-]*\n?", "", out)
    # Headings ### Title -> Title
    out = _sub(r"^[ \t]{0,3}#{1,6}[ \t]+", "", out, flags=re.MULTILINE)
    # Horizontal rules --- / *** / ___
    out = _sub(r"^[ \t]*(?:[-*_][ \t]*){3,}$", "", out, flags=re.MULTILINE)
    # Blockquotes > text -> text
    out = _sub(r"^[ \t]*>[ \t]?", "", out, flags=re.MULTILINE)
    # Markdown links [label](url) -> label (url); a picture leaves its label
    out = _sub(r"!\[([^\]]*)\]\([^)]+\)", r"\1", out)
    out = _sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", out)
    # Bold / italic / strikethrough / inline code
    out = _sub(r"\*\*\*([^\*\n]+?)\*\*\*", r"\1", out)
    out = _sub(r"\*\*([^\*\n]+?)\*\*", r"\1", out)
    out = _sub(r"__([^_\n]+?)__", r"\1", out)
    out = _sub(r"(?<!\w)\*(?=\S)([^\*\n]+?)(?<=\S)\*(?!\w)", r"\1", out)  # not in 5 * 3 * 2
    out = _sub(r"(?<!\w)_([^_\n]+?)_(?!\w)", r"\1", out)
    out = _sub(r"~~([^~\n]+?)~~", r"\1", out)
    out = _sub(r"`([^`\n]+?)`", r"\1", out)
    # Normalize fancy AI bullets (•, ▪, ◦, ‣, *, +) at start of lines to "- "
    out = _sub(r"^([ \t]*)[•▪▫◦‣●○■□✦✧★☆➤➢→*+][ \t]+", r"\1- ", out, flags=re.MULTILINE)
    return out, changes


def _fake_letters(src: str) -> set[int]:
    """Where a Cyrillic or Greek letter stands in for a Latin one: in a word with Latin letters, or if nothing here is really Russian or Greek."""
    real = any("\u0370" <= ch <= "\u04ff" and ch not in HOMOGLYPH_MAP for ch in src)
    words = (m for m in re.finditer(r"[^\W\d_]+", src) if not real or re.search(r"[A-Za-z\u00c0-\u024f\u1e00-\u1eff]", m[0]))
    return {i for word in words for i in range(word.start(), word.end()) if src[i] in HOMOGLYPH_MAP}


def _is_json(text: str) -> bool:
    try:
        return isinstance(json.loads(text), (dict, list))
    except ValueError:
        return False


def clean_ai_text(raw_text: str, opts: Optional[TextCleanOptions] = None) -> dict[str, Any]:
    """Inspect and clean AI invisible watermarks, typography, homoglyphs, and Markdown."""
    opts = opts or TextCleanOptions()
    src = raw_text.replace("\r\n", "\n").replace("\r", "\n")

    hidden_counts: Counter[tuple[str, str, str]] = Counter()
    total_hidden = 0
    total_spaces = 0
    total_homoglyphs = 0
    total_typography = 0
    total_markdown = 0

    # Build annotated preview segments (cap length for UI responsiveness)
    annotated: list[dict[str, str]] = []
    out_chars: list[str] = []
    n = len(src)
    fakes = _fake_letters(src)

    for idx, ch in enumerate(src):
        cp = ord(ch)
        prev_cp = ord(src[idx - 1]) if idx > 0 else 0
        next_cp = ord(src[idx + 1]) if idx + 1 < n else 0

        # 1. Invisible watermark characters
        if _is_invisible_watermark_cp(cp):
            # Preserve legitimate ZWJ/VS16 strictly attached to emojis
            is_emoji_joiner = (
                (cp == 0x200D and (_is_emoji_codepoint(prev_cp) or _is_emoji_codepoint(next_cp)))
                or (cp == 0xFE0F and (_is_emoji_codepoint(prev_cp) or next_cp == 0x20E3 or prev_cp in (0xA9, 0xAE) or 0x203C <= prev_cp <= 0x3299))
            )
            if not is_emoji_joiner:
                code_str = f"U+{cp:04X}"
                name = _describe_invisible_cp(cp)
                hidden_counts[(code_str, name, "invisible")] += 1
                total_hidden += 1
                if idx < 12000:
                    annotated.append({"t": "mark", "k": "invisible", "v": code_str, "n": name})
                if opts.remove_invisible:
                    continue
                out_chars.append(ch)
                continue

        # 2. Non-standard spaces (U+202F NNBSP, U+00A0 NBSP, thin space, etc.)
        if cp in SPECIAL_SPACE_NAMES:
            code_str = f"U+{cp:04X}"
            name = SPECIAL_SPACE_NAMES[cp]
            hidden_counts[(code_str, name, "space")] += 1
            total_spaces += 1
            if idx < 12000:
                annotated.append({"t": "mark", "k": "space", "v": code_str, "n": name})
            out_chars.append(" " if opts.normalize_spaces else ch)
            continue

        # 3. Homoglyph lookalikes (Cyrillic/Greek masquerading as Latin)
        if idx in fakes:
            code_str = f"U+{cp:04X}"
            replacement = HOMOGLYPH_MAP[ch]
            name = f"Ký tự giả dạng '{replacement}'"
            hidden_counts[(code_str, name, "homoglyph")] += 1
            total_homoglyphs += 1
            if idx < 12000:
                annotated.append({"t": "mark", "k": "homoglyph", "v": f"{ch}→{replacement}", "n": f"{code_str} {name}"})
            out_chars.append(replacement if opts.fix_homoglyphs else ch)
            continue

        if idx < 12000:
            if annotated and annotated[-1]["t"] == "text":
                annotated[-1]["v"] += ch
            else:
                annotated.append({"t": "text", "v": ch})
        out_chars.append(ch)

    cleaned = "".join(out_chars)

    # 4. AI Typography normalization (smart quotes, em-dash, en-dash, ellipsis)
    if opts.normalize_typography:
        json_text = _is_json(src)  # in there " ends a text
        for old_ch, new_ch, label in TYPOGRAPHY_REPLACEMENTS:
            c = 0 if new_ch == '"' and json_text else cleaned.count(old_ch)
            if c:
                cleaned = cleaned.replace(old_ch, new_ch)
                total_typography += c
                hidden_counts[(f"U+{ord(old_ch):04X}", label, "typography")] += c

        # Em-dash (—) and En-dash (–) / Figure dash (‒)
        em_cnt, en_cnt = cleaned.count("\u2014"), cleaned.count("\u2013") + cleaned.count("\u2012")
        cleaned = re.sub(r"^[ \t]*[\u2012-\u2014][ \t]*", "- ", cleaned, flags=re.MULTILINE)  # somebody speaks
        if em_cnt:
            cleaned = re.sub(r"[ \t]*\u2014[ \t]*", " - ", cleaned)
            total_typography += em_cnt
            hidden_counts[("U+2014", "Em-Dash AI (—)", "typography")] += em_cnt

        if en_cnt:
            # Keep tight dash between digits (e.g. 2024–2026 -> 2024-2026), spaced elsewhere
            cleaned = re.sub(r"(?<=\d)[\u2013\u2012](?=\d)", "-", cleaned)
            cleaned = re.sub(r"[ \t]*[\u2013\u2012][ \t]*", " - ", cleaned)
            total_typography += en_cnt
            hidden_counts[("U+2013", "En-Dash (–)", "typography")] += en_cnt
    else:
        # Still count em-dashes / smart quotes for report visibility
        for old_ch, _new_ch, label in TYPOGRAPHY_REPLACEMENTS:
            c = cleaned.count(old_ch)
            if c:
                hidden_counts[(f"U+{ord(old_ch):04X}", label, "typography")] += c
        for dash_cp, dash_label in ((0x2014, "Em-Dash AI (—)"), (0x2013, "En-Dash (–)")):
            c = cleaned.count(chr(dash_cp))
            if c:
                hidden_counts[(f"U+{dash_cp:04X}", dash_label, "typography")] += c

    # 5. Strip Markdown formatting (optional)
    if opts.strip_markdown:
        cleaned, total_markdown = _strip_markdown_formatting(cleaned)

    # 6. Clean whitespace & normalize Vietnamese Unicode to NFC
    if opts.clean_whitespace:
        cleaned = unicodedata.normalize("NFC", cleaned)
        cleaned = re.sub(r"[ \t]+$", "", cleaned, flags=re.MULTILINE)
        cleaned = re.sub(r"(?<=\S) {2,}", " ", cleaned)  # tabs are the cells of a table
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
        cleaned = cleaned.strip()

    details = [
        {"code": code, "name": name, "category": cat, "count": cnt}
        for (code, name, cat), cnt in hidden_counts.most_common()
    ]

    return {
        "cleaned_text": cleaned,
        "stats": {
            "invisible": total_hidden,
            "spaces": total_spaces,
            "homoglyphs": total_homoglyphs,
            "typography": total_typography,
            "markdown": total_markdown,
        },
        "details": details,
        "annotated": annotated,
        "annotated_truncated": len(src) > 12000,
    }


# ============================================================================
# PART B — IMAGE AI METADATA INSPECTOR & WATERMARK REMOVAL ENGINE
# ============================================================================

RAW_MARKER_PATTERNS: list[tuple[bytes, str]] = [
    (b"c2pa", "C2PA Content Credentials"),
    (b"jumb", "JUMBF Provenance Box"),
    (b"trainedAlgorithmicMedia", "AI Algorithmic Media Tag"),
    (b"compositeWithTrainedAlgorithmicMedia", "AI Composite Tag"),
    (b"http://ns.adobe.com/xap/1.0/", "XMP Metadata"),
    (b"DigitalSourceType", "IPTC DigitalSourceType"),
    (b"Stable Diffusion", "Stable Diffusion Signature"),
    (b"ComfyUI", "ComfyUI Workflow"),
    (b"Midjourney", "Midjourney Signature"),
    (b"DALL-E", "DALL-E Signature"),
    (b"Firefly", "Adobe Firefly Signature"),
    (b"Google AI", "Google AI Signature"),
    (b"Made with Google AI", "Google AI Credit"),
    (b"Kling", "Kling AI Signature"),
]


def _read_cbor_text_after_key(blob: bytes, key: str) -> str:
    """Read an exact CBOR UTF-8 text value immediately following a CBOR text key."""
    kb = key.encode("utf-8")
    if len(kb) < 24:
        key_bytes = bytes([0x60 + len(kb)]) + kb
    else:
        key_bytes = bytes([0x78, len(kb)]) + kb
    idx = blob.find(key_bytes)
    if idx < 0:
        return ""
    pos = idx + len(key_bytes)
    if pos >= len(blob):
        return ""
    hdr = blob[pos]
    if 0x60 <= hdr <= 0x77:
        slen = hdr - 0x60
        start = pos + 1
    elif hdr == 0x78 and pos + 1 < len(blob):
        slen = blob[pos + 1]
        start = pos + 2
    else:
        return ""
    if start + slen <= len(blob):
        return blob[start : start + slen].decode("utf-8", errors="ignore").strip()
    return ""


def _parse_c2pa_summary(raw_bytes: bytes) -> Optional[dict[str, Any]]:
    """Extract human-readable C2PA / Content Credentials claims (AI model, issuer, timestamp, actions)."""
    low = raw_bytes.lower()
    if b"c2pa" not in low and b"cabx" not in low and b"jumb" not in low:
        return None

    c2pa_blob = b""
    chunk_label = ""
    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        pos = 8
        while pos + 12 <= len(raw_bytes):
            length = struct.unpack(">I", raw_bytes[pos : pos + 4])[0]
            ctype = raw_bytes[pos + 4 : pos + 8]
            cdata = raw_bytes[pos + 8 : pos + 8 + length]
            if ctype in (b"caBX", b"iTXt", b"tEXt") and b"c2pa" in cdata.lower():
                c2pa_blob += cdata
                if ctype == b"caBX":
                    chunk_label = f"caBX ({length / 1024:.1f} KB)"
            pos += 12 + length
    if not c2pa_blob:
        idx = low.find(b"c2pa")
        if idx >= 0:
            c2pa_blob = raw_bytes[max(0, idx - 64) : min(len(raw_bytes), idx + 65536)]
            chunk_label = f"JUMBF ({len(c2pa_blob) / 1024:.1f} KB)"

    if not c2pa_blob:
        return None

    ascii_strings = [s.decode("ascii", errors="ignore") for s in re.findall(rb"[ -~]{4,}", c2pa_blob)]
    joined = "\n".join(ascii_strings)

    summary: dict[str, Any] = {
        "chunk": chunk_label or "C2PA JUMBF",
        "agent": "",
        "model": "",
        "issuer": "",
        "source_type": "",
        "created_at": "",
        "has_unbound_watermark": "c2pa.watermarked.unbound" in joined,
        "spec_version": "",
    }

    # Exact CBOR text decoding for softwareAgent {name, version}
    sa_pos = c2pa_blob.find(b"softwareAgent")
    sa_slice = c2pa_blob[sa_pos : sa_pos + 256] if sa_pos >= 0 else c2pa_blob
    agent_val = _read_cbor_text_after_key(sa_slice, "name")
    model_val = _read_cbor_text_after_key(sa_slice, "version")
    if agent_val:
        summary["agent"] = agent_val
    if model_val:
        summary["model"] = model_val
    if not summary["agent"]:
        for known_agent in ("ChatGPT", "Adobe Photoshop", "Adobe Firefly", "Google", "Midjourney", "Bing", "DALL-E", "Canva", "Kling"):
            if known_agent.lower() in joined.lower():
                summary["agent"] = known_agent
                break

    # Claim generator / Organization issuer
    cg_pos = c2pa_blob.find(b"claim_generator_info")
    if cg_pos >= 0:
        cg_name = _read_cbor_text_after_key(c2pa_blob[cg_pos : cg_pos + 256], "name")
        if cg_name:
            summary["issuer"] = cg_name
    if not summary["issuer"]:
        for cand in (
            "OpenAI Media Service API",
            "OpenAI OpCo, LLC",
            "Google LLC",
            "Adobe Inc.",
            "Microsoft Corporation",
            "Midjourney",
            "Truepic",
        ):
            if cand in joined:
                summary["issuer"] = cand
                break

    # Digital source type (IPTC)
    m_dst = re.search(r"digitalsourcetype/([A-Za-z0-9_-]+)", joined, re.I)
    if m_dst:
        summary["source_type"] = m_dst.group(1)

    # C2PA spec version
    spec_v = _read_cbor_text_after_key(c2pa_blob, "specVersion")
    if spec_v:
        summary["spec_version"] = spec_v

    # Creation timestamp (ISO 8601 UTC -> local time)
    m_ts = re.search(r"(20\d{2}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.\d+)?Z", joined)
    if m_ts:
        try:
            dt_utc = datetime.strptime(m_ts.group(1), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
            dt_local = dt_utc.astimezone()
            tz_off = dt_local.strftime("%z")
            tz_fmt = f"{tz_off[:3]}:{tz_off[3:]}" if len(tz_off) == 5 else tz_off
            summary["created_at"] = f"{dt_local.strftime('%Y-%m-%d %H:%M:%S')} (UTC{tz_fmt})"
        except Exception:
            summary["created_at"] = m_ts.group(0)

    return summary


def inspect_image_metadata(image_path: str | Path) -> dict[str, Any]:
    """Inspect image dimensions, format, and all AI/EXIF/XMP/PNG/C2PA metadata headers."""
    p = Path(image_path)
    if not p.exists():
        raise FileNotFoundError(f"Không tìm thấy ảnh: {p}")

    raw_bytes = p.read_bytes()
    tags: list[dict[str, str]] = []
    seen_keys: set[str] = set()

    def _add_tag(source: str, key: str, value: str) -> None:
        sig = f"{source}:{key}"
        if sig in seen_keys:
            return
        seen_keys.add(sig)
        v_clean = str(value).replace("\x00", "").strip()
        if len(v_clean) > 140:
            v_clean = v_clean[:137] + "..."
        tags.append({"source": source, "key": key, "value": v_clean})

    with Image.open(io.BytesIO(raw_bytes)) as img:
        width, height = img.size
        fmt = img.format or p.suffix.lstrip(".").upper()
        mode = img.mode

        # PNG / WebP / JPEG info dictionary
        for k, v in (img.info or {}).items():
            kl = str(k).lower()
            if kl in (
                "jfif",
                "jfif_version",
                "jfif_unit",
                "jfif_density",
                "dpi",
                "gamma",
                "chromaticity",
                "srgb",
                "transparency",
                "icc_profile",
                "exif",
                "loop",
                "background",
            ):
                continue
            if isinstance(v, bytes):
                preview = v[:120].decode("utf-8", errors="ignore") or f"<{len(v)} bytes>"
            else:
                preview = str(v)
            _add_tag("Header", str(k), preview)

        # EXIF tags
        try:
            exif = img.getexif()
            if exif:
                from PIL.ExifTags import TAGS

                for tag_id, val in exif.items():
                    name = str(TAGS.get(tag_id, f"EXIF_{tag_id}"))
                    if isinstance(val, bytes):
                        val_str = val[:100].decode("utf-8", errors="ignore") or f"<{len(val)} bytes>"
                    else:
                        val_str = str(val)
                    _add_tag("EXIF", name, val_str)
        except Exception:
            pass

    # Deep C2PA extraction
    c2pa_info = _parse_c2pa_summary(raw_bytes)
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
        if c2pa_info.get("chunk"):
            _add_tag("C2PA", "Khối dữ liệu ẩn", c2pa_info["chunk"])

    # Scan raw bytes for other C2PA / JUMBF / XMP / AI generator markers
    lower_bytes = raw_bytes.lower()
    for needle, label in RAW_MARKER_PATTERNS:
        if needle.lower() in lower_bytes:
            _add_tag("AI/Provenance", label, "Phát hiện trong cấu trúc file")

    return {
        "path": str(p),
        "name": p.name,
        "width": width,
        "height": height,
        "format": fmt,
        "mode": mode,
        "size_bytes": len(raw_bytes),
        "metadata_count": len(tags),
        "metadata_tags": tags,
        "c2pa_summary": c2pa_info,
    }


def _pil_to_data_url(img: Image.Image, max_dim: int = 1280) -> str:
    """Encode PIL Image as compact PNG/JPEG data URL for snappy WebView preview."""
    preview = img
    if max(img.size) > max_dim:
        preview = img.copy()
        preview.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    if preview.mode in ("RGBA", "LA"):
        preview.save(buf, format="PNG", optimize=False)
        mime = "image/png"
    else:
        preview.convert("RGB").save(buf, format="JPEG", quality=92)
        mime = "image/jpeg"
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def _plain_colours(img: Image.Image) -> Image.Image:
    """Upright, 8 bits, transparency as a channel, colours in sRGB: the clean copy carries no notes on how to read it."""
    img = ImageOps.exif_transpose(img)
    profile = img.info.get("icc_profile")
    if img.mode.startswith("I"):  # 16 bits: Pillow's own conversion would turn everything above 255 white
        arr = np.asarray(img).astype(np.float64)
        img = Image.fromarray(np.clip(arr / 257.0 if arr.max() > 255 else arr, 0, 255).round().astype(np.uint8), mode="L")
    elif "transparency" in img.info or img.mode == "PA":
        img = img.convert("RGBA")
    if profile:
        try:
            source = ImageCms.ImageCmsProfile(io.BytesIO(profile))
            if "srgb" not in ImageCms.getProfileDescription(source).lower():
                alpha = img.getchannel("A") if img.mode in ("RGBA", "LA") else None
                flat = img.convert({"RGBA": "RGB", "LA": "L", "P": "RGB"}.get(img.mode, img.mode))
                img = ImageCms.profileToProfile(flat, source, ImageCms.createProfile("sRGB"), outputMode="RGB")
                if alpha is not None:
                    img.putalpha(alpha)
        except (ImageCms.PyCMSError, OSError, ValueError):
            pass  # a damaged profile: the colours stay as they are
    return img


def read_picture(raw: Image.Image) -> Image.Image:
    """The same for a picture that is resized or saved as another type: it comes as L, LA, RGB or RGBA."""
    img = _plain_colours(raw)
    if img.mode == "F":  # measured values: from 0 to 1 in most files
        arr = np.asarray(img)
        img = Image.fromarray(np.clip(arr * (255.0 if arr.max() <= 1 else 1 / 257 if arr.max() > 255 else 1.0), 0, 255).round().astype(np.uint8), mode="L")
    return img if img.mode in ("L", "LA", "RGB", "RGBA") else img.convert("RGB")


def load_image_for_editor(image_path: str | Path) -> dict[str, Any]:
    """Load an image, inspect its metadata, and return an oriented preview data URL."""
    info = inspect_image_metadata(image_path)
    with Image.open(image_path) as raw_img:
        oriented = _plain_colours(raw_img)
        info["width"], info["height"] = oriented.size
        info["preview_url"] = _pil_to_data_url(oriented, max_dim=1400)
    return info


def _dilate_mask(mask_bool: np.ndarray, radius: int) -> np.ndarray:
    if radius <= 0:
        return mask_bool
    pil_m = Image.fromarray((mask_bool.astype(np.uint8) * 255), mode="L")
    k = radius * 2 + 1
    pil_m = pil_m.filter(ImageFilter.MaxFilter(size=k))
    return np.asarray(pil_m) > 127


def _feather_mask(mask_bool: np.ndarray, radius: float = 2.2) -> np.ndarray:
    pil_m = Image.fromarray((mask_bool.astype(np.uint8) * 255), mode="L")
    blurred = pil_m.filter(ImageFilter.GaussianBlur(radius=radius))
    alpha = np.asarray(blurred, dtype=np.float32) / 255.0
    # Guarantee full opacity inside the original core mask
    return np.maximum(alpha, mask_bool.astype(np.float32))


def _pyramid_harmonic_inpaint(rgb: np.ndarray, mask_bool: np.ndarray) -> np.ndarray:
    """Multi-scale coarse-to-fine harmonic PDE inpainting in vectorized NumPy."""
    work = rgb.astype(np.float32)

    # Build pyramid down to coarse resolution
    levels: list[tuple[np.ndarray, np.ndarray]] = [(work, mask_bool)]
    cur_img, cur_m = work, mask_bool
    while min(cur_img.shape[0], cur_img.shape[1]) > 12 and cur_m.any():
        nh = max(4, cur_img.shape[0] // 2)
        nw = max(4, cur_img.shape[1] // 2)
        # Downsample known pixels cleanly (normalized convolution)
        known = (~cur_m).astype(np.float32)[..., None]
        # Simple 2x2 box pooling (trim odd edge if needed)
        eh, ew = nh * 2, nw * 2
        sub_img = cur_img[:eh, :ew] * known[:eh, :ew]
        sub_k = known[:eh, :ew]
        pooled_img = sub_img.reshape(nh, 2, nw, 2, 3).sum(axis=(1, 3))
        pooled_k = sub_k.reshape(nh, 2, nw, 2, 1).sum(axis=(1, 3))
        next_m = pooled_k[..., 0] < 0.5
        next_img = np.where(pooled_k > 0.0, pooled_img / np.maximum(pooled_k, 1e-6), 0.0)
        levels.append((next_img, next_m))
        cur_img, cur_m = next_img, next_m
        if next_m.sum() <= 2:
            break

    # Initialize coarsest level masked pixels with mean of known pixels
    coarsest_img, coarsest_m = levels[-1]
    if coarsest_m.any():
        known_pixels = coarsest_img[~coarsest_m]
        fill_color = known_pixels.mean(axis=0) if len(known_pixels) > 0 else np.array([128.0, 128.0, 128.0], dtype=np.float32)
        coarsest_img = coarsest_img.copy()
        coarsest_img[coarsest_m] = fill_color

    def _relax(arr: np.ndarray, m: np.ndarray, iters: int) -> np.ndarray:
        if not m.any():
            return arr
        out = arr.copy()
        ys, xs = np.where(m)
        hh, ww = m.shape
        y_up = np.maximum(ys - 1, 0)
        y_dn = np.minimum(ys + 1, hh - 1)
        x_lt = np.maximum(xs - 1, 0)
        x_rt = np.minimum(xs + 1, ww - 1)
        # 8-neighbor isotropic discrete Laplacian kernel (4-cardinal weight 0.2, 4-diagonal weight 0.05)
        for _ in range(iters):
            avg = (
                0.20 * (out[y_up, xs] + out[y_dn, xs] + out[ys, x_lt] + out[ys, x_rt])
                + 0.05 * (out[y_up, x_lt] + out[y_up, x_rt] + out[y_dn, x_lt] + out[y_dn, x_rt])
            )
            out[ys, xs] = avg
        return out

    # Coarse-to-fine reconstruction
    reconstructed = _relax(coarsest_img, coarsest_m, iters=60)
    for lvl_idx in range(len(levels) - 2, -1, -1):
        target_img, target_m = levels[lvl_idx]
        th, tw = target_m.shape
        up_pil = Image.fromarray(np.clip(reconstructed, 0, 255).astype(np.uint8), mode="RGB").resize(
            (tw, th), Image.Resampling.BILINEAR
        )
        up_arr = np.asarray(up_pil, dtype=np.float32)
        merged = target_img.copy()
        merged[target_m] = up_arr[target_m]
        # More relaxation iterations at coarser levels, crisp convergence at full res
        iters = 35 if lvl_idx == 0 else 45
        reconstructed = _relax(merged, target_m, iters=iters)

    return np.clip(reconstructed, 0, 255).astype(np.float32)


def _synthesize_texture_detail(orig_rgb: np.ndarray, harmonic_rgb: np.ndarray, mask_bool: np.ndarray) -> np.ndarray:
    """Frequency-separated detail transfer from best-matching clean neighbor shift."""
    h, w, _ = orig_rgb.shape
    ys, xs = np.where(mask_bool)
    if len(ys) == 0:
        return harmonic_rgb

    y0, y1 = int(ys.min()), int(ys.max()) + 1
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    mh, mw = y1 - y0, x1 - x0

    # Extract high-frequency detail of original image (orig - smooth)
    orig_u8 = np.clip(orig_rgb, 0, 255).astype(np.uint8)
    low_u8 = np.asarray(Image.fromarray(orig_u8, mode="RGB").filter(ImageFilter.GaussianBlur(radius=3.0)), dtype=np.float32)
    high_freq = orig_rgb.astype(np.float32) - low_u8

    # Ring collar around the mask to score candidate source offsets
    ring = _dilate_mask(mask_bool, 6) & (~mask_bool)
    ry, rx = np.where(ring)
    if len(ry) < 8:
        return harmonic_rgb

    # Try clean shifts in 8 directions around the mask bounding box
    step_y = mh + 4
    step_x = mw + 4
    candidates = [
        (0, -step_x),
        (0, step_x),
        (-step_y, 0),
        (step_y, 0),
        (-step_y, -step_x),
        (-step_y, step_x),
        (step_y, -step_x),
        (step_y, step_x),
    ]

    best_shift: Optional[tuple[int, int]] = None
    best_score = float("inf")
    orig_f = orig_rgb.astype(np.float32)

    for dy, dx in candidates:
        sy = ys + dy
        sx = xs + dx
        # Ensure entire shifted patch lies cleanly inside image and outside mask
        if sy.min() < 0 or sy.max() >= h or sx.min() < 0 or sx.max() >= w:
            continue
        if mask_bool[sy, sx].any():
            continue
        # Score boundary color compatibility using collar pixels
        sry = np.clip(ry + dy, 0, h - 1)
        srx = np.clip(rx + dx, 0, w - 1)
        valid_r = ~mask_bool[sry, srx]
        if valid_r.sum() < 6:
            continue
        diff = orig_f[ry[valid_r], rx[valid_r]] - orig_f[sry[valid_r], srx[valid_r]]
        score = float(np.mean(diff * diff))
        if score < best_score:
            best_score = score
            best_shift = (dy, dx)

    out = harmonic_rgb.copy()
    if best_shift is not None:
        dy, dx = best_shift
        # Blend shifted high-frequency texture onto smooth harmonic base
        out[ys, xs] = np.clip(harmonic_rgb[ys, xs] + 0.85 * high_freq[ys + dy, xs + dx], 0, 255)
    else:
        # Fallback: match subtle Gaussian film grain from border ring
        ring_std = float(np.std(high_freq[ry, rx]))
        if ring_std > 0.5:
            rng = np.random.default_rng(42)
            noise = rng.normal(0.0, min(ring_std * 0.65, 8.0), size=(len(ys), 3)).astype(np.float32)
            out[ys, xs] = np.clip(harmonic_rgb[ys, xs] + noise, 0, 255)
    return out


def _refine_bright_corner_mask(rgb: np.ndarray, box_mask: np.ndarray) -> np.ndarray:
    """Optionally tighten a corner box mask onto high-contrast / bright logo pixels."""
    ys, xs = np.where(box_mask)
    if len(ys) < 16:
        return box_mask
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    patch = rgb[y0:y1, x0:x1].astype(np.float32)
    gray = 0.299 * patch[..., 0] + 0.587 * patch[..., 1] + 0.114 * patch[..., 2]
    # Compare against blurred local background inside the box
    bg = np.asarray(
        Image.fromarray(np.clip(gray, 0, 255).astype(np.uint8), mode="L").filter(ImageFilter.GaussianBlur(radius=9)),
        dtype=np.float32,
    )
    diff = np.abs(gray - bg)
    thresh = max(14.0, float(np.percentile(diff, 84)))
    detected = diff >= thresh
    if detected.sum() < 12 or detected.sum() > (detected.size * 0.85):
        return box_mask  # Fallback to full box if logo fills box or faint
    refined_local = _dilate_mask(detected, 3)
    out = np.zeros_like(box_mask, dtype=bool)
    out[y0:y1, x0:x1] = refined_local & box_mask[y0:y1, x0:x1]
    return out


def build_corner_mask(width: int, height: int, corner: str, pct_w: float = 0.14, pct_h: float = 0.11) -> np.ndarray:
    """Create a boolean mask targeting one of the 4 common AI logo corners."""
    mask = np.zeros((height, width), dtype=bool)
    bw = max(24, int(round(width * pct_w)))
    bh = max(24, int(round(height * pct_h)))
    if corner == "bottom_right":
        mask[height - bh : height, width - bw : width] = True
    elif corner == "bottom_left":
        mask[height - bh : height, 0:bw] = True
    elif corner == "top_right":
        mask[0:bh, width - bw : width] = True
    elif corner == "top_left":
        mask[0:bh, 0:bw] = True
    return mask


def decode_mask_data_url(mask_data_url: str, target_size: tuple[int, int]) -> np.ndarray:
    """Decode a PNG data URL painted on the HTML canvas into a full-resolution boolean mask."""
    if not mask_data_url or "," not in mask_data_url:
        return np.zeros((target_size[1], target_size[0]), dtype=bool)
    raw = base64.b64decode(mask_data_url.split(",", 1)[1])
    with Image.open(io.BytesIO(raw)) as m_img:
        # Use alpha channel or luminance where user painted non-zero strokes
        rgba = m_img.convert("RGBA").resize(target_size, Image.Resampling.NEAREST)
        arr = np.asarray(rgba)
        return (arr[..., 3] > 20) & ((arr[..., 0] > 20) | (arr[..., 1] > 20) | (arr[..., 2] > 20))


def clean_image_pil(
    src_img: Image.Image,
    mask_bool: Optional[np.ndarray] = None,
    inpaint_mode: str = "texture",  # "smooth" | "texture"
    refine_logo: bool = False,
    pixel_hygiene: bool = False,
) -> Image.Image:
    """Return a brand-new metadata-free PIL Image with optional region inpainting."""
    oriented = ImageOps.exif_transpose(src_img)
    has_alpha = oriented.mode in ("RGBA", "LA")
    alpha_band = oriented.getchannel("A") if has_alpha else None
    rgb_img = oriented.convert("RGB")
    rgb = np.asarray(rgb_img, dtype=np.uint8).copy()
    h, w, _ = rgb.shape

    if mask_bool is not None and mask_bool.shape == (h, w) and mask_bool.any():
        work_mask = _refine_bright_corner_mask(rgb, mask_bool) if refine_logo else mask_bool
        dilated = _dilate_mask(work_mask, 2)

        ys, xs = np.where(dilated)
        y0, y1 = int(ys.min()), int(ys.max()) + 1
        x0, x1 = int(xs.min()), int(xs.max()) + 1
        pad = max(48, int(max(y1 - y0, x1 - x0) * 1.4))
        ry0 = max(0, y0 - pad)
        ry1 = min(h, y1 + pad)
        rx0 = max(0, x0 - pad)
        rx1 = min(w, x1 + pad)

        roi_rgb = rgb[ry0:ry1, rx0:rx1]
        roi_mask = dilated[ry0:ry1, rx0:rx1]

        harmonic = _pyramid_harmonic_inpaint(roi_rgb, roi_mask)
        if inpaint_mode == "texture":
            filled = _synthesize_texture_detail(roi_rgb, harmonic, roi_mask)
        else:
            filled = harmonic

        # Smooth feathered blend across expanded boundary so edges vanish naturally
        alpha_f = _feather_mask(roi_mask, radius=2.2)[..., None]
        blended = roi_rgb.astype(np.float32) * (1.0 - alpha_f) + filled * alpha_f
        rgb[ry0:ry1, rx0:rx1] = np.clip(np.round(blended), 0, 255).astype(np.uint8)

    if pixel_hygiene:
        # Gentle imperceptible pixel normalization (re-quantize clean sRGB without visible shift)
        rng = np.random.default_rng()
        dither = rng.integers(-1, 2, size=rgb.shape, dtype=np.int16)
        rgb = np.clip(rgb.astype(np.int16) + dither, 0, 255).astype(np.uint8)

    # Construct brand-new PIL Image with ZERO metadata / EXIF / XMP / C2PA chunks
    clean = Image.fromarray(rgb, mode="RGB")
    if alpha_band is not None:
        clean.putalpha(alpha_band.copy())
    return clean


def save_clean_image(clean_img: Image.Image, dest_path: str | Path, out_format: str = "same") -> Path:
    """Save clean image with zero EXIF/XMP/PNG text/C2PA metadata."""
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fmt = out_format.lower()
    if fmt == "same":
        ext = dest.suffix.lower().lstrip(".")
        fmt = "jpg" if ext in ("jpg", "jpeg") else ("webp" if ext == "webp" else "png")

    if fmt in ("jpg", "jpeg"):
        dest = free_name(dest.with_suffix(".jpg"))
        clean_img.convert("RGB").save(dest, format="JPEG", quality=95, subsampling=0, optimize=True)
    elif fmt == "webp":
        dest = free_name(dest.with_suffix(".webp"))
        clean_img.save(dest, format="WEBP", quality=95, method=4)
    else:
        dest = free_name(dest.with_suffix(".png"))
        clean_img.save(dest, format="PNG", optimize=True)
    return dest


def process_image_file(
    image_path: str | Path,
    mask_data_url: str = "",
    corner_preset: str = "none",
    corner_size_pct: float = 0.14,
    inpaint_mode: str = "texture",
    refine_logo: bool = False,
    pixel_hygiene: bool = False,
    output_path: Optional[str | Path] = None,
    out_format: str = "same",
    return_preview: bool = True,
) -> dict[str, Any]:
    """Process an image (strip metadata + optional watermark removal), optionally saving to disk."""
    src_path = Path(image_path)
    with Image.open(src_path) as raw_img:
        oriented = _plain_colours(raw_img)
        w, h = oriented.size

        mask_bool: Optional[np.ndarray] = None
        if mask_data_url:
            mask_bool = decode_mask_data_url(mask_data_url, (w, h))
        elif corner_preset in ("bottom_right", "bottom_left", "top_right", "top_left"):
            pct = max(0.05, min(0.35, float(corner_size_pct)))
            mask_bool = build_corner_mask(w, h, corner_preset, pct_w=pct, pct_h=pct * 0.82)

        cleaned = clean_image_pil(
            oriented,
            mask_bool=mask_bool,
            inpaint_mode=inpaint_mode,
            refine_logo=refine_logo,
            pixel_hygiene=pixel_hygiene,
        )

    result: dict[str, Any] = {
        "width": cleaned.size[0],
        "height": cleaned.size[1],
    }

    if return_preview:
        result["preview_url"] = _pil_to_data_url(cleaned, max_dim=1400)

    if output_path is not None:
        saved_p = save_clean_image(cleaned, output_path, out_format=out_format)
        after_info = inspect_image_metadata(saved_p)
        result["output_path"] = str(saved_p)
        result["output_name"] = saved_p.name
        result["after_metadata_count"] = after_info["metadata_count"]
        result["size_bytes"] = after_info["size_bytes"]

    return result
