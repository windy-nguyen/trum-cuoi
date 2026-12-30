"""Step 3 Engine: Versatile Offline File Converter.

Supports:
- PDF  -> DOCX (pdf2docx), PPTX (high-DPI visual slides OR editable text+image slides),
          PNG, JPG, TXT, PDF split, PDF merge
- DOCX -> PDF (Vietnamese UTF-8 via PyMuPDF Story + Windows Arial), MD, TXT
- PPTX -> PDF, TXT
- TXT/MD -> DOCX, PDF
- Image -> PNG, JPG, WebP, BMP, ICO, PDF (single/merged), PPTX (single/merged)
- Video/Audio -> MP4, MOV, MKV, WebM, GIF, MP3, WAV, M4A, OGG, FLAC (via ffmpeg)
"""

from __future__ import annotations

import html
import io
import itertools
import os
import re
import subprocess
import sys
import tempfile
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from PIL import Image, ImageOps, ImageSequence

from core.env_check import CREATE_NO_WINDOW, NO_FFMPEG, EnvInfo
from tools.ai_cleaner_engine import read_picture
from tools.export_file import ffmpeg_problem, free_name, output_name
from tools.later import Later
from tools.vietsub_engine import read_subtitle_text


# These three take 40 MB, and most of the time nobody converts anything
fitz, docx, pptx = Later("pymupdf"), Later("docx"), Later("pptx")

CATEGORY_EXTENSIONS: dict[str, set[str]] = {
    "pdf": {".pdf"},
    "word": {".docx"},
    "pptx": {".pptx"},
    "text": {".txt", ".md", ".srt", ".csv", ".json"},
    "image": {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".ico"},
    "video": {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".flv"},
    "audio": {".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac"},
}

ALL_SUPPORTED_EXTENSIONS: set[str] = set().union(*CATEGORY_EXTENSIONS.values())

TARGET_FORMATS_BY_CATEGORY: dict[str, list[dict[str, str]]] = {
    "pdf": [
        {"id": "docx", "label": "Word (.docx)", "desc": "Giữ bố cục, bảng biểu & chữ tiếng Việt"},
        {"id": "pptx", "label": "PowerPoint (.pptx)", "desc": "Xuất slide thuyết trình (Ảnh nét hoặc Sửa chữ)"},
        {"id": "png", "label": "Ảnh PNG", "desc": "Xuất từng trang PDF thành ảnh PNG sắc nét"},
        {"id": "jpg", "label": "Ảnh JPG", "desc": "Xuất từng trang PDF thành ảnh JPG gọn nhẹ"},
        {"id": "txt", "label": "Văn bản (.txt)", "desc": "Trích toàn bộ chữ UTF-8 từ PDF"},
        {"id": "pdf_split", "label": "Cắt trang (.pdf)", "desc": "Tách đúng khoảng trang chọn thành PDF mới"},
    ],
    "word": [
        {"id": "pdf", "label": "PDF (.pdf)", "desc": "Xuất PDF chuẩn A4 tiếng Việt không cần MS Word"},
        {"id": "md", "label": "Markdown (.md)", "desc": "Chuyển tiêu đề, bảng & nội dung sang Markdown"},
        {"id": "txt", "label": "Văn bản (.txt)", "desc": "Trích xuất văn bản thuần sạch sẽ"},
    ],
    "pptx": [
        {"id": "pdf", "label": "PDF (.pdf)", "desc": "Xuất nội dung & ảnh từng slide ra PDF ngang 16:9"},
        {"id": "txt", "label": "Văn bản (.txt)", "desc": "Trích toàn bộ chữ + ghi chú (Speaker Notes) từng slide"},
    ],
    "text": [
        {"id": "docx", "label": "Word (.docx)", "desc": "Tạo file Word đẹp từ văn bản / Markdown"},
        {"id": "pdf", "label": "PDF (.pdf)", "desc": "Xuất PDF chuẩn A4 hiển thị tiếng Việt sắc nét"},
    ],
    "image": [
        {"id": "pdf", "label": "PDF (.pdf)", "desc": "Đóng gói 1 hoặc nhiều ảnh thành file PDF"},
        {"id": "pptx", "label": "PowerPoint (.pptx)", "desc": "Mỗi ảnh thành 1 slide thuyết trình 16:9"},
        {"id": "png", "label": "PNG", "desc": "Ảnh không nén mất dữ liệu"},
        {"id": "jpg", "label": "JPG", "desc": "Ảnh dung lượng gọn nhẹ"},
        {"id": "webp", "label": "WebP", "desc": "Ảnh web hiện đại dung lượng nhỏ"},
        {"id": "bmp", "label": "BMP", "desc": "Ảnh bitmap không nén"},
        {"id": "ico", "label": "Icon (.ico)", "desc": "Tạo icon Windows đa độ phân giải (16–256px)"},
    ],
    "video": [
        {"id": "mp4", "label": "MP4 (H.264)", "desc": "Chuẩn tương thích mọi thiết bị"},
        {"id": "gif", "label": "Ảnh động GIF", "desc": "Chuyển clip sang GIF màu mượt"},
        {"id": "mp3", "label": "Âm thanh MP3", "desc": "Tách âm thanh MP3 192kbps"},
        {"id": "wav", "label": "Âm thanh WAV", "desc": "Tách âm thanh WAV không nén"},
        {"id": "m4a", "label": "Âm thanh M4A", "desc": "Tách âm thanh AAC gọn nhẹ"},
        {"id": "mov", "label": "MOV", "desc": "Định dạng QuickTime / dựng phim"},
        {"id": "mkv", "label": "MKV", "desc": "Container đa luồng"},
        {"id": "webm", "label": "WebM", "desc": "Video tối ưu cho web"},
    ],
    "audio": [
        {"id": "mp3", "label": "MP3 (192k)", "desc": "Âm thanh phổ biến nhất"},
        {"id": "wav", "label": "WAV", "desc": "Âm thanh không nén cho dựng phim/game"},
        {"id": "m4a", "label": "M4A (AAC)", "desc": "Gọn nhẹ, chất lượng cao"},
        {"id": "ogg", "label": "OGG", "desc": "Âm thanh tối ưu cho Roblox / web"},
        {"id": "flac", "label": "FLAC", "desc": "Âm thanh Lossless"},
    ],
}


@dataclass
class ConvertOptions:
    output_dir: str
    target_format: str
    page_range: str = ""
    dpi: int = 180
    pptx_mode: str = "image"  # "image" (exact layout) | "editable" (text+image shapes)
    merge_multi: bool = False  # Merge multiple PDFs -> 1 PDF, or multiple images -> 1 PDF/PPTX


@dataclass
class ConvertItem:
    path: str
    name: str
    ext: str
    category: str
    size_bytes: int = 0
    detail_text: str = ""
    page_count: int = 0
    is_scanned: bool = False
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    target_format: str = ""
    status: str = "pending"  # pending | converting | done | error | cancelled
    progress: float = 0.0
    output_path: str = ""
    output_name: str = ""
    note: str = ""
    error_message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "path": self.path,
            "name": self.name,
            "ext": self.ext,
            "category": self.category,
            "size_bytes": self.size_bytes,
            "detail_text": self.detail_text,
            "page_count": self.page_count,
            "is_scanned": self.is_scanned,
            "target_format": self.target_format,
            "status": self.status,
            "progress": round(self.progress, 1),
            "output_path": self.output_path,
            "output_name": self.output_name,
            "note": self.note,
            "error_message": self.error_message,
        }


def detect_category(path: str | Path) -> str:
    ext = Path(path).suffix.lower()
    for cat, exts in CATEGORY_EXTENSIONS.items():
        if ext in exts:
            return cat
    return "unknown"


def inspect_convert_file(file_path: str | Path) -> ConvertItem:
    """Inspect a file quickly to build a rich ConvertItem for the Step 3 queue."""
    p = Path(file_path)
    if not p.is_file():
        raise FileNotFoundError(f"Không tìm thấy file: {p}")

    ext = p.suffix.lower()
    cat = detect_category(p)
    if cat == "unknown":
        raise ValueError(f"Định dạng '{ext or '(không có đuôi)'}' chưa được hỗ trợ.")

    size_bytes = p.stat().st_size
    detail = ext.lstrip(".").upper()
    page_count = 0
    is_scanned = False

    if cat == "pdf":
        with fitz.open(str(p)) as doc:
            page_count = len(doc)
            sample_pages = min(page_count, 5)
            text_chars = sum(len(doc[i].get_text("text").strip()) for i in range(sample_pages))
            is_scanned = page_count > 0 and text_chars < 20
            scan_tag = " • PDF ảnh scan" if is_scanned else ""
            detail = f"{page_count} trang{scan_tag}"
    elif cat == "word":
        d = docx.Document(str(p))
        detail = f"{len(d.paragraphs)} đoạn • {len(d.tables)} bảng"
    elif cat == "pptx":
        prs = pptx.Presentation(str(p))
        page_count = len(prs.slides)
        detail = f"{page_count} slide"
    elif cat == "image":
        with Image.open(p) as im:
            detail = f"{im.size[0]}×{im.size[1]} • {im.format or ext.lstrip('.').upper()}"
    elif cat == "text":
        txt = _read_text(p)
        detail = f"{len(txt.splitlines())} dòng • {len(txt):,} ký tự".replace(",", ".")

    default_target = TARGET_FORMATS_BY_CATEGORY[cat][0]["id"]
    return ConvertItem(
        path=str(p),
        name=p.name,
        ext=ext,
        category=cat,
        size_bytes=size_bytes,
        detail_text=detail,
        page_count=page_count,
        is_scanned=is_scanned,
        target_format=default_target,
    )


def parse_page_range(spec: str, total_pages: int) -> list[int]:
    """Parse 1-based page range string like '1-5, 8, 10-12' into 0-based page indices."""
    if total_pages <= 0:
        return []
    cleaned = (spec or "").strip().lower()
    if not cleaned or cleaned in ("all", "tat ca", "tất cả", "*"):
        return list(range(total_pages))

    indices: list[int] = []
    seen: set[int] = set()
    for part in re.split(r"[,;]+", cleaned):
        token = part.strip()
        if not token:
            continue
        if "-" in token:
            pieces = token.split("-", 1)
            try:
                start = int(pieces[0].strip()) if pieces[0].strip() else 1
                end = int(pieces[1].strip()) if pieces[1].strip() else total_pages
            except ValueError:
                raise ValueError(f"Khoảng trang không hợp lệ: '{token}' (ví dụ đúng: 1-5, 8)")
            if start > end:
                start, end = end, start
            for pg in range(max(1, start), min(total_pages, end) + 1):
                idx = pg - 1
                if idx not in seen:
                    seen.add(idx)
                    indices.append(idx)
        else:
            try:
                pg = int(token)
            except ValueError:
                raise ValueError(f"Số trang không hợp lệ: '{token}'")
            if 1 <= pg <= total_pages:
                idx = pg - 1
                if idx not in seen:
                    seen.add(idx)
                    indices.append(idx)

    if not indices:
        raise ValueError(f"Không có trang nào khớp trong phạm vi 1–{total_pages}.")
    return indices


def _read_text(src: Path) -> str:
    """However it was saved: UTF-8, Notepad's "Unicode" or ANSI. Without the signs that no document can hold."""
    text = read_subtitle_text(src).lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)


def _windows_font_css() -> tuple[str, Optional[fitz.Archive]]:
    """Provide embedded Vietnamese-safe Windows font CSS + PyMuPDF Archive for Story PDF export."""
    fonts_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    reg = "arial.ttf" if (fonts_dir / "arial.ttf").exists() else ("segoeui.ttf" if (fonts_dir / "segoeui.ttf").exists() else "")
    bold = "arialbd.ttf" if (fonts_dir / "arialbd.ttf").exists() else ("segoeuib.ttf" if (fonts_dir / "segoeuib.ttf").exists() else "")
    ital = "ariali.ttf" if (fonts_dir / "ariali.ttf").exists() else ("segoeuii.ttf" if (fonts_dir / "segoeuii.ttf").exists() else "")

    rules: list[str] = []
    archive: Optional[fitz.Archive] = None
    if reg:
        archive = fitz.Archive(str(fonts_dir))
        rules.append(f"@font-face {{ font-family: 'VNFont'; src: url('{reg}'); font-weight: normal; font-style: normal; }}")
        if bold:
            rules.append(f"@font-face {{ font-family: 'VNFont'; src: url('{bold}'); font-weight: bold; font-style: normal; }}")
        if ital:
            rules.append(f"@font-face {{ font-family: 'VNFont'; src: url('{ital}'); font-weight: normal; font-style: italic; }}")

    family = "'VNFont', sans-serif" if rules else "sans-serif"
    css = (
        "\n".join(rules)
        + f"""
        body {{ font-family: {family}; font-size: 11pt; line-height: 1.55; color: #1a1d24; }}
        h1 {{ font-size: 18pt; margin: 14pt 0 8pt; color: #0f172a; }}
        h2 {{ font-size: 15pt; margin: 12pt 0 6pt; color: #1e293b; }}
        h3 {{ font-size: 13pt; margin: 10pt 0 5pt; color: #334155; }}
        p {{ margin: 0 0 7pt; }}
        ul, ol {{ margin: 4pt 0 8pt 18pt; }}
        table {{ border-collapse: collapse; width: 100%; margin: 8pt 0 10pt; font-size: 10pt; }}
        th, td {{ border: 0.7pt solid #cbd5e1; padding: 5pt 7pt; text-align: left; vertical-align: top; }}
        th {{ background: #f1f5f9; font-weight: bold; }}
        pre, code {{ font-family: monospace; background: #f8fafc; padding: 2pt 4pt; }}
        """
    )
    return css, archive


def _finish_pdf(pdf: fitz.Document, dest: Path) -> None:
    """Save it with only the letters that are used. Text copied out of it gets real blanks and hyphens."""
    for xref in range(1, pdf.xref_length()):
        kind, ref = pdf.xref_get_key(xref, "ToUnicode")
        if kind == "xref":
            table = int(ref.split()[0])
            letters = re.sub(rb"<00ad>(?=\s*\n)", b"<002d>", pdf.xref_stream(table))
            pdf.update_stream(table, re.sub(rb"<00a0>(?=\s*\n)", b"<0020>", letters))
    pdf.subset_fonts()
    pdf.save(str(dest), garbage=3, deflate=True)


def _render_html_to_pdf(body_html: str, dest: Path, landscape: bool = False, pictures: Optional[dict[str, bytes]] = None) -> Path:
    """Render UTF-8 HTML (with full Vietnamese support) into a multi-page PDF via PyMuPDF Story."""
    css, archive = _windows_font_css()
    if pictures:
        archive = archive or fitz.Archive()
        for name, data in pictures.items():
            archive.add(data, name)
    story = fitz.Story(html=f"<html><body>{body_html}</body></html>", user_css=css, archive=archive)
    mediabox = fitz.paper_rect("a4-l") if landscape else fitz.paper_rect("a4")
    pages = io.BytesIO()
    writer = fitz.DocumentWriter(pages)
    try:
        more = True
        while more:
            dev = writer.begin_page(mediabox)
            more, _filled = story.place(mediabox + (42, 42, -42, -42))
            story.draw(dev)
            writer.end_page()
    finally:
        writer.close()
    with fitz.open("pdf", pages.getvalue()) as pdf:
        _finish_pdf(pdf, dest)
    return dest


# ============================================================================
# PDF CONVERTERS
# ============================================================================

def _join_words(self: Any, _delete_hyphen: bool = False) -> None:
    """In place of pdf2docx's own, which puts the blank between two lines only for plain English letters."""
    word = lambda c: c.isalnum() and (ord(c) < 0xE00 or 0x1E00 <= ord(c) < 0x2E80)
    for line, after in zip(self._instances, self._instances[1:]):
        end, begin = getattr(line.spans[-1], "chars", None), getattr(after.spans[0], "chars", None)
        if end and begin and end[-1].c and begin[0].c:
            last, first = end[-1].c[-1], begin[0].c[0]
            if (word(last) or last in ".,;:!?)…”\"'%") and (word(first) or first in "(“\"'"):
                end[-1].c += " "


def word_maker() -> Any:
    """The Converter of pdf2docx, with our own parts in it."""
    from tools import little_cv2

    sys.modules["cv2"] = little_cv2
    from pdf2docx import Converter
    from pdf2docx.text.Lines import Lines

    Lines.adjust_last_word = _join_words
    return Converter


def _pdf_to_docx(
    src: Path,
    dest: Path,
    opts: ConvertOptions,
    on_progress: Optional[Callable[[float], None]] = None,
) -> tuple[Path, str]:
    with fitz.open(str(src)) as doc:
        total = len(doc)
        pages = parse_page_range(opts.page_range, total)
        text_chars = sum(len(doc[i].get_text("text").strip()) for i in pages[:5])
        is_scanned = len(pages) > 0 and text_chars < 20

    if on_progress:
        on_progress(15.0)

    note = ""
    if not is_scanned:
        try:
            cv = word_maker()(str(src))
            try:
                cv.convert(str(dest), pages=pages)
            finally:
                cv.close()
            if on_progress:
                on_progress(100.0)
            return dest, f"{len(pages)} trang (giữ bố cục & chữ sửa được)"
        except Exception:
            note = "Các trang được đưa vào dưới dạng ảnh vì PDF này quá phức tạp"

    # Fallback / Scanned PDF: embed crisp rendered pages cleanly into Word
    word_doc = docx.Document()
    with fitz.open(str(src)) as doc:
        for idx, pno in enumerate(pages, start=1):
            pix = doc[pno].get_pixmap(dpi=max(120, min(240, opts.dpi)))
            size = doc[pno].rect
            fit = min(1.0, 22 * 72 / max(size.width, size.height))  # Word has no page above 22 inches
            w, h = size.width / 72 * fit, size.height / 72 * fit
            section = word_doc.sections[0] if idx == 1 else word_doc.add_section()  # begins a new page by itself
            section.page_width, section.page_height = docx.shared.Inches(w), docx.shared.Inches(h)
            section.top_margin = section.bottom_margin = section.left_margin = section.right_margin = docx.shared.Inches(0.2)
            picture = io.BytesIO(pix.tobytes("png"))
            word_doc.add_paragraph().add_run().add_picture(picture, width=docx.shared.Inches(w * min(1 - 0.4 / w, 1 - 0.6 / h)))
            if on_progress:
                on_progress(15.0 + (idx / len(pages)) * 82.0)

    word_doc.save(str(dest))
    if on_progress:
        on_progress(100.0)
    return dest, note or f"{len(pages)} trang, giữ nguyên hình vì là bản scan"


def _picture_of(doc: fitz.Document, xref: int) -> bytes:
    """A picture of a PDF as PNG: every kind of picture, with its transparency."""
    pix = fitz.Pixmap(doc, xref)
    if pix.colorspace is None or pix.colorspace.n != 3:
        pix = fitz.Pixmap(fitz.csRGB, pix)
    if pix.alpha:
        pix = fitz.Pixmap(pix, 0)
    kind, mask = doc.xref_get_key(xref, "SMask")
    return (fitz.Pixmap(pix, fitz.Pixmap(doc, int(mask.split()[0]))) if kind == "xref" else pix).tobytes("png")


def _pdf_to_pptx(
    src: Path,
    dest: Path,
    opts: ConvertOptions,
    on_progress: Optional[Callable[[float], None]] = None,
) -> tuple[Path, str]:
    with fitz.open(str(src)) as doc:
        pages = parse_page_range(opts.page_range, len(doc))
        first_rect = doc[pages[0]].rect
        aspect = first_rect.width / max(first_rect.height, 1.0)

        prs = pptx.Presentation()
        # Match PDF page aspect ratio cleanly (standard 13.333" width for landscape or 10" height for portrait)
        if aspect >= 1.0:
            slide_w_in = 13.333
            slide_h_in = max(4.5, min(13.333, slide_w_in / aspect))
        else:
            slide_h_in = 10.0
            slide_w_in = max(4.5, min(13.333, slide_h_in * aspect))
        prs.slide_width = pptx.util.Inches(slide_w_in)
        prs.slide_height = pptx.util.Inches(slide_h_in)
        blank_layout = prs.slide_layouts[6]

        for idx, pno in enumerate(pages, start=1):
            page = doc[pno]
            slide = prs.slides.add_slide(blank_layout)
            if opts.pptx_mode == "editable":
                page.remove_rotation()
            # All slides have the size of the first page: another page is made to fit, in the middle
            k = min(slide_w_in / max(page.rect.width, 1.0), slide_h_in / max(page.rect.height, 1.0))
            left, top = (slide_w_in - page.rect.width * k) / 2, (slide_h_in - page.rect.height * k) / 2

            if opts.pptx_mode == "editable":

                # 1. Place embedded images from the PDF page
                for img_info in page.get_image_info(xrefs=True):
                    xref = img_info.get("xref")
                    bbox = img_info.get("bbox")
                    if not xref or not bbox:
                        continue
                    x0, y0, x1, y1 = bbox
                    try:
                        slide.shapes.add_picture(
                            io.BytesIO(_picture_of(doc, xref)),
                            pptx.util.Inches(max(0.0, left + x0 * k)),
                            pptx.util.Inches(max(0.0, top + y0 * k)),
                            width=pptx.util.Inches(max(0.1, (x1 - x0) * k)),
                            height=pptx.util.Inches(max(0.1, (y1 - y0) * k)),
                        )
                    except Exception:
                        pass  # one damaged picture does not take the page with it

                # 2. Place editable text boxes preserving font size, bold/italic, color
                text_dict = page.get_text("dict")
                for block in text_dict.get("blocks", []):
                    if block.get("type") != 0:
                        continue
                    lines = block.get("lines") or []
                    if not lines:
                        continue
                    x0, y0, x1, y1 = block["bbox"]
                    bw = max(0.4, (x1 - x0) * k + 0.12)
                    bh = max(0.25, (y1 - y0) * k + 0.08)
                    tb = slide.shapes.add_textbox(
                        pptx.util.Inches(max(0.0, left + x0 * k)),
                        pptx.util.Inches(max(0.0, top + y0 * k)),
                        pptx.util.Inches(min(slide_w_in, bw)),
                        pptx.util.Inches(min(slide_h_in, bh)),
                    )
                    tf = tb.text_frame
                    tf.word_wrap = True
                    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0

                    first_para = True
                    for ln in lines:
                        spans = ln.get("spans") or []
                        if not spans:
                            continue
                        para = tf.paragraphs[0] if first_para else tf.add_paragraph()
                        first_para = False
                        for sp in spans:
                            txt = sp.get("text", "")
                            if not txt:
                                continue
                            run = para.add_run()
                            run.text = txt
                            font_sz = float(sp.get("size") or 12.0) * k * 72.0
                            run.font.size = pptx.util.Pt(max(7.0, min(72.0, font_sz)))
                            run.font.name = "Arial"
                            flags = int(sp.get("flags") or 0)
                            run.font.bold = bool(flags & 16)
                            run.font.italic = bool(flags & 2)
                            col = int(sp.get("color") or 0)
                            run.font.color.rgb = pptx.dml.color.RGBColor((col >> 16) & 0xFF, (col >> 8) & 0xFF, col & 0xFF)
            else:
                # Visual exact-layout mode: high-DPI crisp slide image
                pix = page.get_pixmap(dpi=max(120, min(300, opts.dpi)), alpha=False)
                img_bytes = io.BytesIO(pix.tobytes("png"))
                slide.shapes.add_picture(
                    img_bytes,
                    pptx.util.Inches(left),
                    pptx.util.Inches(top),
                    width=pptx.util.Inches(page.rect.width * k),
                    height=pptx.util.Inches(page.rect.height * k),
                )

            if on_progress:
                on_progress((idx / len(pages)) * 95.0)

        prs.save(str(dest))
    if on_progress:
        on_progress(100.0)
    mode_lbl = "slide sửa được chữ" if opts.pptx_mode == "editable" else f"slide giữ bố cục {opts.dpi} DPI"
    return dest, f"{len(pages)} slide ({mode_lbl})"


def _pdf_to_images(
    src: Path,
    out_dir: Path,
    fmt: str,
    opts: ConvertOptions,
    on_progress: Optional[Callable[[float], None]] = None,
) -> tuple[Path, str]:
    ext = "jpg" if fmt == "jpg" else "png"
    with fitz.open(str(src)) as doc:
        pages = parse_page_range(opts.page_range, len(doc))
        if len(pages) == 1:
            dest = free_name(out_dir / output_name(src.stem, f"_p{pages[0] + 1}.{ext}"))
            pix = doc[pages[0]].get_pixmap(dpi=max(100, min(300, opts.dpi)), alpha=False)
            if ext == "jpg":
                Image.frombytes("RGB", [pix.width, pix.height], pix.samples).save(dest, format="JPEG", quality=93)
            else:
                pix.save(str(dest))
            if on_progress:
                on_progress(100.0)
            return dest, f"1 ảnh {ext.upper()} ({opts.dpi} DPI)"

        folder = free_name(out_dir / output_name(src.stem, f"_{ext.upper()}"), folder=True)
        folder.mkdir(parents=True, exist_ok=True)
        first_out: Optional[Path] = None
        for idx, pno in enumerate(pages, start=1):
            p_out = folder / f"trang_{pno + 1:03d}.{ext}"
            pix = doc[pno].get_pixmap(dpi=max(100, min(300, opts.dpi)), alpha=False)
            if ext == "jpg":
                Image.frombytes("RGB", [pix.width, pix.height], pix.samples).save(p_out, format="JPEG", quality=93)
            else:
                pix.save(str(p_out))
            if first_out is None:
                first_out = p_out
            if on_progress:
                on_progress((idx / len(pages)) * 100.0)
        return folder, f"{len(pages)} ảnh {ext.upper()} trong thư mục {folder.name}"


def _pdf_to_txt(src: Path, dest: Path, opts: ConvertOptions) -> tuple[Path, str]:
    parts: list[str] = []
    with fitz.open(str(src)) as doc:
        pages = parse_page_range(opts.page_range, len(doc))
        for pno in pages:
            txt = doc[pno].get_text("text").strip()
            parts.append(f"=== Trang {pno + 1} ===\n{txt}" if txt else "")
    if not any(parts):
        raise ValueError("PDF này là bản scan (chỉ có hình), không có chữ để lấy ra.")
    dest.write_text("\n\n".join(filter(None, parts)), encoding="utf-8")
    return dest, f"Chữ của {len(pages)} trang"


def _pdf_split(src: Path, dest: Path, opts: ConvertOptions) -> tuple[Path, str]:
    with fitz.open(str(src)) as src_doc:
        pages = parse_page_range(opts.page_range, len(src_doc))
        out_doc = fitz.open()
        try:
            for pno in pages:
                out_doc.insert_pdf(src_doc, from_page=pno, to_page=pno)
            out_doc.save(str(dest), garbage=4, deflate=True)
        finally:
            out_doc.close()
    return dest, f"Đã cắt {len(pages)} trang thành PDF mới"


def merge_pdfs(paths: list[str | Path], out_dir: Path, name: str = "Gop_PDF.pdf", page_range: str = "") -> tuple[Path, str]:
    """page_range counts for every file."""
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = free_name(out_dir / name)
    total = 0
    with fitz.open() as merged:
        for p in paths:
            try:
                with fitz.open(str(p)) as src:
                    pages = parse_page_range(page_range, len(src))
                    for pno in pages:
                        merged.insert_pdf(src, from_page=pno, to_page=pno)
            except Exception as exc:
                raise ValueError(f"{Path(p).name}: {exc if isinstance(exc, ValueError) else 'không mở được, file hỏng hoặc có mật khẩu.'}") from exc
            total += len(pages)
        merged.save(str(dest), garbage=4, deflate=True)
    return dest, f"Gộp {len(paths)} file ({total} trang)"


# ============================================================================
# WORD / PPTX / TEXT CONVERTERS
# ============================================================================

_HEADINGS = {"heading 1": 1, "title": 1, "heading 2": 2, "heading 3": 3}


def _heading(para: Any) -> int:
    style = (para.style.name or "").lower() if para.style else ""
    return next((level for name, level in _HEADINGS.items() if name in style), 0)


def _roman(number: int) -> str:
    out = ""
    for value, sign in zip((1000, 900, 500, 400, 100, 90, 50, 40, 10, 9, 5, 4, 1), "M CM D CD C XC L XL X IX V IV I".split()):
        out, number = out + sign * (number // value), number % value
    return out


_COUNTED = {  # how Word writes the numbers of a list
    "lowerLetter": lambda n: chr(96 + (n - 1) % 26 + 1), "upperLetter": lambda n: chr(64 + (n - 1) % 26 + 1),
    "lowerRoman": lambda n: _roman(n).lower(), "upperRoman": _roman, "decimalZero": lambda n: f"{n:02d}", "none": lambda n: "",
}


def _list_marks(doc: Any) -> Callable[[Any], str]:
    """What Word itself writes in front of a paragraph and does not keep in its text: a dot, "1.", "Điều 2:", "2.1"."""
    find = lambda element, name: next(iter(element.iterchildren("{*}" + name)), None) if element is not None else None
    value = lambda element, name, default="": next((v for k, v in found.attrib.items() if k.endswith("}val")), default) if (found := find(element, name)) is not None else default
    own = lambda element, name: next((v for k, v in element.attrib.items() if k.endswith("}" + name)), "")
    try:
        numbering = doc.part.numbering_part.element
    except (KeyError, NotImplementedError):
        return lambda para: ""
    shapes = {own(shape, "abstractNumId"): {own(level, "ilvl"): level for level in shape.iterchildren("{*}lvl")} for shape in numbering.iterchildren("{*}abstractNum")}
    lists = {own(num, "numId"): value(num, "abstractNumId") for num in numbering.iterchildren("{*}num")}
    counts: dict[tuple[str, int], int] = {}

    def mark(para: Any) -> str:
        style, holders = para.style, [para._p]
        while style is not None:
            holders.append(style.element)
            style = style.base_style
        listed = next((n for n in (find(find(holder, "pPr"), "numPr") for holder in holders) if n is not None), None)
        shape = lists.get(value(listed, "numId"), "")
        at = int(value(listed, "ilvl", "0") or 0)
        level = shapes.get(shape, {}).get(str(at))
        if level is None:
            return ""
        if value(level, "numFmt") == "bullet":
            return "• "
        counts[shape, at] = counts.get((shape, at), int(value(level, "start", "1") or 1) - 1) + 1
        for key in [key for key in counts if key[0] == shape and key[1] > at]:
            del counts[key]  # a deeper level begins again

        def number(found: re.Match[str]) -> str:
            deep = int(found[1]) - 1
            return _COUNTED.get(value(shapes[shape].get(str(deep)), "numFmt"), str)(counts.get((shape, deep), 1))

        text = re.sub(r"%(\d)", number, value(level, "lvlText"))
        return f"{text} " if text else ""

    return mark


def _own_cells(row: Any) -> list[Any]:
    """The cells of a table row; a merged one comes once."""
    return list({cell._tc: cell for cell in row.cells}.values())


def _docx_to_pdf(src: Path, dest: Path) -> tuple[Path, str]:
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = docx.Document(str(src))
    pictures: dict[str, bytes] = {}
    mark = _list_marks(doc)

    def paragraph(para: Any) -> str:
        """With its number, links and pictures."""
        parts = [html.escape(mark(para))]
        for part in para.iter_inner_content():
            for run in getattr(part, "runs", [part]):
                text = html.escape(run.text)
                for on, tag in ((run.bold, "b"), (run.italic, "i"), (run.underline, "u")):
                    if on and text:
                        text = f"<{tag}>{text}</{tag}>".replace("\n", f"</{tag}>\n<{tag}>")
                parts.append(text.replace("\n", "<br/>"))
                for rid, width in zip(run._r.xpath(".//a:blip/@r:embed"), run._r.xpath(".//wp:extent/@cx")):
                    name = f"hinh{len(pictures)}"
                    pictures[name] = para.part.related_parts[rid].blob
                    parts.append(f'<img src="{name}" style="width:{min(510, int(width) / 12700):.0f}pt"/>')
        return "".join(parts)

    def table(tbl: Any) -> str:
        """Every paragraph of a row becomes a row of its own: a row higher than a page would lose its end."""
        rows = []
        for number, row in enumerate(tbl.rows):
            cells = [(cell.grid_span, "<br/>".join(map(paragraph, cell.paragraphs)).split("<br/>")) for cell in _own_cells(row)]
            tag, lines = "td" if number else "th", list(itertools.zip_longest(*(text for _, text in cells), fillvalue=""))
            for at, line in enumerate(lines):
                css = ("border-top:0;" if at else "") + ("border-bottom:0;" if at + 1 < len(lines) else "")
                rows.append("<tr>" + "".join(f'<{tag} colspan="{span}" style="{css}">{text}</{tag}>' for (span, _), text in zip(cells, line)) + "</tr>")
        return f"<table>{''.join(rows)}</table>"

    chunks = []
    for element in doc.element.body.iter("{*}p", "{*}tbl"):  # also inside the boxes of a form
        if any(up.tag.endswith(("}tbl", "}txbxContent")) for up in element.iterancestors()):
            continue
        if element.tag.endswith("}tbl"):
            chunks.append(table(Table(element, doc)))
            continue
        para = Paragraph(element, doc)
        text, level = paragraph(para), _heading(para)
        if text:
            tag, side = f"h{level}" if level else "p", {1: "center", 2: "right"}.get(para.alignment, "left")
            chunks.append(f'<{tag} style="text-align:{side}">{text}</{tag}>')
    page = doc.sections[0]
    wide = (page.page_width or 0) > (page.page_height or 0)
    _render_html_to_pdf("\n".join(chunks) or "<p>(Tài liệu trống)</p>", dest, landscape=wide, pictures=pictures)
    return dest, ""


def _docx_to_text_or_md(src: Path, dest: Path, as_md: bool) -> tuple[Path, str]:
    lines: list[str] = []
    doc = docx.Document(str(src))
    mark = _list_marks(doc)
    for block in doc.iter_inner_content():  # text and tables in the order of the document
        if hasattr(block, "rows"):
            rows = [[cell.text.strip().replace("\n", " ") for cell in _own_cells(row)] for row in block.rows]
            if as_md:
                width = max(map(len, rows), default=0)
                drawn = ["| " + " | ".join(row + [""] * (width - len(row))) + " |" for row in rows]
                drawn[1:1] = ["|" + " --- |" * width]
            else:
                drawn = ["\t".join(row) for row in rows]
            lines.append("\n".join(drawn))
        elif block.text.strip():
            level = _heading(block) if as_md else 0
            front = mark(block).replace("•", "-") if as_md else mark(block)
            lines.append(f"{'#' * level} {front}{block.text.strip()}".strip())
    dest.write_text("\n\n".join(lines), encoding="utf-8")
    return dest, ""


def _shapes(shapes: Any, sx: float = 1.0, sy: float = 1.0, dx: float = 0.0, dy: float = 0.0) -> Iterator[tuple[Any, fitz.Rect]]:
    """Every shape of a slide with its place in points, also those in a group (which has a scale of its own)."""
    for shape in shapes:
        if shape.shape_type == 6:
            at = shape._element.grpSpPr.xfrm
            x = y = 1.0
            ox, oy = dx, dy
            if at is not None and at.chExt is not None and at.chExt.cx and at.chExt.cy:
                x, y = at.ext.cx / at.chExt.cx, at.ext.cy / at.chExt.cy
                ox, oy = dx + sx * (at.off.x - at.chOff.x * x), dy + sy * (at.off.y - at.chOff.y * y)
            yield from _shapes(shape.shapes, sx * x, sy * y, ox, oy)
        elif shape.left is not None:
            corners = (dx + sx * shape.left, dy + sy * shape.top, dx + sx * (shape.left + shape.width), dy + sy * (shape.top + shape.height))
            yield shape, fitz.Rect(*(value / 12700 for value in corners))


def _pptx_to_txt(src: Path, dest: Path) -> tuple[Path, str]:
    prs = pptx.Presentation(str(src))
    out: list[str] = []
    for idx, slide in enumerate(prs.slides, start=1):
        block = [f"=== Slide {idx} ==="]
        for shape, _ in _shapes(slide.shapes):
            if shape.has_text_frame and shape.text_frame.text.strip():
                block.append(shape.text_frame.text.strip())
            if shape.has_table:
                for row in shape.table.rows:
                    block.append(" | ".join(c.text.strip().replace("\n", " ") for c in row.cells))
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                block.append(f"[Ghi chú]: {notes}")
        out.append("\n".join(block))
    dest.write_text("\n\n".join(out), encoding="utf-8")
    return dest, f"Chữ của {len(prs.slides)} slide"


def _pptx_to_pdf(src: Path, dest: Path) -> tuple[Path, str]:
    """A page as big as the slide, with every text, table and picture at its place."""
    prs = pptx.Presentation(str(src))
    css, archive = _windows_font_css()
    css += " p { margin: 0; line-height: 1.2; }"
    with fitz.open() as pdf:
        for slide in prs.slides:
            page = pdf.new_page(width=prs.slide_width / 12700, height=prs.slide_height / 12700)
            for shape, box in _shapes(slide.shapes):
                if box.is_empty:
                    continue
                if hasattr(shape, "image"):
                    try:
                        page.insert_image(box, stream=shape.image.blob, keep_proportion=False)
                    except Exception:
                        continue  # a kind of picture that a PDF cannot hold
                elif shape.has_table:
                    rows = "".join("<tr>" + "".join(f"<td>{html.escape(c.text)}</td>" for c in row.cells) + "</tr>" for row in shape.table.rows)
                    page.insert_htmlbox(box + (0, 0, 0, max(0.0, page.rect.y1 - box.y1)), f"<table>{rows}</table>", css=css, archive=archive)
                elif shape.has_text_frame and shape.text_frame.text.strip():
                    body = "".join(
                        f"<p style='font-size:{((p.runs and p.runs[0].font.size) or 228600) / 12700:.0f}pt'>{html.escape(p.text) or '&nbsp;'}</p>"
                        for p in shape.text_frame.paragraphs
                    )
                    page.insert_htmlbox(box, body, css=css, archive=archive)
        _finish_pdf(pdf, dest)
    return dest, f"{len(prs.slides)} slide"


def _is_rich(src: Path, text: str) -> bool:
    """Markdown. In a table, a program or subtitles every blank and empty line counts."""
    kind = src.suffix.lower()
    return kind in (".md", ".markdown") or kind == ".txt" and bool(re.search(r"^#{1,3} \S|\*\*[^*\n]+\*\*", text, re.MULTILINE))


def _text_to_docx(src: Path, dest: Path) -> tuple[Path, str]:
    raw = _read_text(src)
    rich = _is_rich(src, raw)
    doc = docx.Document()
    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Arial"
    normal_style.font.size = docx.shared.Pt(11)
    if not rich:
        normal_style.paragraph_format.space_after = docx.shared.Pt(0)

    for line in raw.split("\n"):
        s = line.strip()
        if not rich:
            doc.add_paragraph(line.rstrip())
            continue
        if not s:
            continue
        m_h = re.match(r"^(#{1,4})\s+(.+)$", s)
        if m_h:
            doc.add_heading(m_h.group(2).strip(), level=min(3, len(m_h.group(1))))
            continue
        item = re.match(r"^[-*•]\s+(.*)", s)
        p = doc.add_paragraph(style="List Bullet" if item else None)
        for seg in re.split(r"(\*\*[^*]+\*\*)", item[1] if item else s):
            if seg:
                bold = seg.startswith("**") and seg.endswith("**") and len(seg) > 4
                p.add_run(seg[2:-2] if bold else seg).bold = bold or None
    doc.save(str(dest))
    return dest, ""


def _text_to_pdf(src: Path, dest: Path) -> tuple[Path, str]:
    raw = _read_text(src)
    rich = _is_rich(src, raw)
    blocks: list[str] = []
    for line in raw.split("\n"):
        s = line.strip()
        if not rich:
            text = line.expandtabs(4).rstrip()
            indent = len(text) - len(text.lstrip())
            blocks.append(f"<p style='margin:0'>{'&nbsp;' * indent}{html.escape(text.lstrip()) or '&nbsp;'}</p>")
            continue
        if not s:
            continue
        m_h = re.match(r"^(#{1,3})\s+(.+)$", s)
        if m_h:
            lvl = len(m_h.group(1))
            blocks.append(f"<h{lvl}>{html.escape(m_h.group(2))}</h{lvl}>")
        else:
            blocks.append("<p>" + re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", html.escape(s)) + "</p>")
    _render_html_to_pdf("\n".join(blocks) or "<p>(Trống)</p>", dest, landscape=False)
    return dest, ""


# ============================================================================
# IMAGE CONVERTERS (Single & Multi-Image Merge to PDF / PPTX)
# ============================================================================

def _pictures(path: str | Path) -> list[Image.Image]:
    """The picture upright and in plain colours; a TIFF can hold several pages."""
    try:
        with Image.open(path) as raw:
            return [read_picture(page) for page in (ImageSequence.Iterator(raw) if raw.format == "TIFF" else [raw])]
    except Exception as exc:
        raise ValueError(f"{Path(path).name}: ảnh hỏng hoặc tải dở. Bỏ ảnh này ra rồi làm lại.") from exc


def _on_white(im: Image.Image) -> Image.Image:
    """For kinds of files that know no transparency."""
    if im.mode in ("RGBA", "LA"):
        im = im.convert("RGBA")
        im = Image.alpha_composite(Image.new("RGBA", im.size, "white"), im)
    return im.convert("RGB")


def _convert_single_image(src: Path, dest: Path, target_fmt: str) -> tuple[Path, str]:
    if target_fmt == "pdf":
        return merge_images_to_pdf([src], dest.parent, dest.name)
    if target_fmt == "pptx":
        return merge_images_to_pptx([src], dest.parent, dest.name)
    im = _pictures(src)[0]
    if target_fmt == "jpg":
        _on_white(im).save(dest, format="JPEG", quality=94, subsampling=0, optimize=True)
    elif target_fmt == "png":
        im.save(dest, format="PNG", optimize=True)
    elif target_fmt == "webp":
        im.save(dest, format="WEBP", quality=93, method=4)
    elif target_fmt == "bmp":
        _on_white(im).save(dest, format="BMP")
    elif target_fmt == "ico":
        sq = ImageOps.contain(im.convert("RGBA"), (256, 256), Image.Resampling.LANCZOS)
        canvas = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
        canvas.paste(sq, ((256 - sq.width) // 2, (256 - sq.height) // 2))
        canvas.save(dest, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    return dest, ""


def merge_images_to_pdf(paths: list[str | Path], out_dir: Path, name: str = "Anh_sang_PDF.pdf") -> tuple[Path, str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = free_name(out_dir / name)
    with fitz.open() as pdf:
        for im in (im for p in paths for im in _pictures(p)):
            buf = io.BytesIO()
            _on_white(im).save(buf, format="JPEG", quality=94)
            page = pdf.new_page(width=im.width * 0.75, height=im.height * 0.75)
            page.insert_image(page.rect, stream=buf.getvalue())
        pages = len(pdf)
        pdf.save(str(dest), deflate=True)
    return dest, f"{len(paths)} ảnh → PDF" if pages == len(paths) else f"{len(paths)} ảnh, {pages} trang → PDF"


def merge_images_to_pptx(paths: list[str | Path], out_dir: Path, name: str = "Anh_sang_PPTX.pptx") -> tuple[Path, str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = free_name(out_dir / name)
    prs = pptx.Presentation()
    slide_w, slide_h = 13.333, 7.5
    prs.slide_width = pptx.util.Inches(slide_w)
    prs.slide_height = pptx.util.Inches(slide_h)
    for im in (im for p in paths for im in _pictures(p)):
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        buf.seek(0)
        scale = min(slide_w / im.width, slide_h / im.height)
        w_in, h_in = im.width * scale, im.height * scale
        slide.shapes.add_picture(buf, pptx.util.Inches((slide_w - w_in) / 2), pptx.util.Inches((slide_h - h_in) / 2), width=pptx.util.Inches(w_in), height=pptx.util.Inches(h_in))
    prs.save(str(dest))
    return dest, f"{len(paths)} ảnh → {len(prs.slides)} slide PPTX"


# ============================================================================
# MEDIA (VIDEO / AUDIO) CONVERTER VIA FFMPEG
# ============================================================================

_H264 = ["-vf", "crop=trunc(iw/2)*2:trunc(ih/2)*2", "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k"]
_MEDIA = {
    "mp3": ["-vn", "-c:a", "libmp3lame", "-b:a", "192k"],
    "wav": ["-vn", "-c:a", "pcm_s16le"],
    "m4a": ["-vn", "-c:a", "aac", "-b:a", "192k"],
    "ogg": ["-vn", "-c:a", "libvorbis", "-q:a", "5"],
    "flac": ["-vn", "-c:a", "flac"],
    "mp4": [*_H264, "-movflags", "+faststart"],
    "mov": [*_H264, "-movflags", "+faststart"],
    "mkv": _H264,
    "webm": ["-c:v", "libvpx-vp9", "-crf", "30", "-b:v", "0", "-c:a", "libopus", "-b:a", "128k", "-af", "aformat=channel_layouts=7.1|5.1|stereo|mono"],
}


def _convert_media_ffmpeg(
    src: Path,
    dest: Path,
    target_fmt: str,
    env: EnvInfo,
    stop_event: threading.Event,
    on_proc: Callable[[Optional[subprocess.Popen]], None],
) -> tuple[Path, str]:
    if not env.ffmpeg_path:
        raise RuntimeError(NO_FFMPEG)
    head = [env.ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error", "-i", str(src)]

    def run(args: list[str], made: Path) -> None:
        proc = subprocess.Popen(
            [*args, str(made)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
        on_proc(proc)
        _, err = proc.communicate()
        on_proc(None)
        if stop_event.is_set():
            dest.unlink(missing_ok=True)
            raise InterruptedError("Đã dừng chuyển đổi.")
        if proc.returncode != 0 or not made.exists():
            dest.unlink(missing_ok=True)
            raise RuntimeError(ffmpeg_problem(err, proc.returncode))

    if target_fmt == "gif":
        with tempfile.TemporaryDirectory(prefix="tienich_gif_", ignore_cleanup_errors=True) as work:  # in one go ffmpeg would keep the whole clip in memory
            colours, small = Path(work) / "mau.png", "fps=12,scale='min(640,iw)':-1:flags=lanczos"
            run([*head, "-vf", f"{small},palettegen"], colours)
            run([*head, "-i", str(colours), "-lavfi", f"{small}[v];[v][1:v]paletteuse", "-loop", "0"], dest)
    elif target_fmt in _MEDIA:
        run([*head, *_MEDIA[target_fmt]], dest)
    else:
        raise ValueError(f"Không hỗ trợ định dạng media '{target_fmt}'.")
    return dest, ""


# ============================================================================
# ORCHESTRATOR WORKER
# ============================================================================

def convert_single_item(
    item: ConvertItem,
    opts: ConvertOptions,
    env: EnvInfo,
    stop_event: threading.Event,
    on_proc: Callable[[Optional[subprocess.Popen]], None],
    on_progress: Optional[Callable[[float], None]] = None,
) -> tuple[Path, str]:
    src = Path(item.path)
    out_dir = Path(opts.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = (item.target_format or opts.target_format).lower()

    ext_map = {"pdf_split": "pdf"}
    out_ext = ext_map.get(target, target)
    dest = free_name(out_dir / output_name(src.stem, f".{out_ext}"))

    if item.category == "pdf":
        if target == "docx":
            return _pdf_to_docx(src, dest, opts, on_progress)
        if target == "pptx":
            return _pdf_to_pptx(src, dest, opts, on_progress)
        if target in ("png", "jpg"):
            return _pdf_to_images(src, out_dir, target, opts, on_progress)
        if target == "txt":
            return _pdf_to_txt(src, dest, opts)
        if target == "pdf_split":
            dest_split = free_name(out_dir / output_name(src.stem, "_cat.pdf"))
            return _pdf_split(src, dest_split, opts)

    elif item.category == "word":
        if target == "pdf":
            return _docx_to_pdf(src, dest)
        if target == "md":
            return _docx_to_text_or_md(src, dest, as_md=True)
        if target == "txt":
            return _docx_to_text_or_md(src, dest, as_md=False)

    elif item.category == "pptx":
        if target == "pdf":
            return _pptx_to_pdf(src, dest)
        if target == "txt":
            return _pptx_to_txt(src, dest)

    elif item.category == "text":
        if target == "docx":
            return _text_to_docx(src, dest)
        if target == "pdf":
            return _text_to_pdf(src, dest)

    elif item.category == "image":
        return _convert_single_image(src, dest, target)

    elif item.category in ("video", "audio"):
        return _convert_media_ffmpeg(src, dest, target, env, stop_event, on_proc)

    raise ValueError(f"Chưa hỗ trợ chuyển từ {item.category} sang {target}.")
