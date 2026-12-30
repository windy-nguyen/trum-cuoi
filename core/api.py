"""Python <-> WebView2 JavaScript API bridge."""

from __future__ import annotations

import base64
import contextlib
import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from PIL import Image, ImageGrab
import webview

from core import VERSION
from core.api_more import MoreSteps
from core.config import AppConfig
from core.download_list import load_list, save_list
from core.env_check import NO_DOWNLOADER, NO_EARS, NO_FFMPEG, EnvInfo, detect_environment
from core.self_update import SelfUpdate
from core.system_care import BUSY, SystemCare
from core.window_look import BAR, free_screen, paint_title, set_icon
from tools.driver_install import way_back
from tools.dub_engine import dub_video, synthesize_preview, voice_choices
from tools.export_file import cannot_write, free_name, output_name, own_stems, save_text
from tools.media_info import probe_video_size
from tools.ai_cleaner_engine import (
    TextCleanOptions,
    clean_ai_text,
    inspect_image_metadata,
    load_image_for_editor,
    process_image_file,
)
from tools.file_converter_engine import (
    ALL_SUPPORTED_EXTENSIONS,
    TARGET_FORMATS_BY_CATEGORY,
    ConvertItem,
    ConvertOptions,
    convert_single_item,
    inspect_convert_file,
    merge_images_to_pdf,
    merge_images_to_pptx,
    merge_pdfs,
)
from tools.image_studio_engine import (
    picture_problem,
    RESIZE_PRESETS,
    batch_resize_images,
    remove_bg_preview_or_save,
)
from tools.media_studio_engine import MediaStudioWorker
from tools.sys_driver_engine import (
    backup_all_drivers,
    open_external_url,
    restore_drivers_from_folder,
    scan_system_hardware,
)
from tools.video_cleaner_engine import (
    VIDEO_EXTENSIONS,
    VideoCleanWorker,
    _kill_proc_tree,
    extract_video_frame_data_url,
    inspect_video_metadata,
    preview_video_frame_cleaned,
)
from tools.whisper_engine import (
    WhisperRunner,
    embed_srt_into_video,
    segments_to_srt,
    segments_to_vtt,
)
from tools.subtitle_cutter import Sentence, build_sentences, cut_original, layout_for, normalize_style, speech_lines
from tools.vietsub_engine import (
    ClipboardTranslateMonitor,
    LiveVietsubRunner,
    SubtitleSource,
    build_tracks,
    burn_vietsub_video,
    line_by_line,
    list_audio_loopback_devices,
    parse_srt_or_vtt,
    read_subtitle_text,
    recut_srt,
    translate_segments,
    translate_text,
    with_edits,
    wrong_time_line,
)
from tools.youtube_engine import (
    PICTURE,
    DownloadOptions,
    DownloadWorker,
    QueueItem,
    YouTubeBlocked,
    has_playlist_param,
    is_youtube_url,
    count_links,
    link_key,
    parse_urls_from_text,
    probe_url,
    stop_looking,
    youtube_turns,
)

def _folder_problem(folder: Path) -> str:
    """Make the folder for the results. Empty if that works, else a sentence for the user."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        return ""
    except OSError as exc:
        return cannot_write(folder, exc)


STEP8_BUSY = "Đang làm việc khác, đợi xong hoặc bấm Dừng."
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002


def _win_clipboard_get() -> str:
    if os.name != "nt":
        return ""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_int
    user32.GetClipboardData.argtypes = [ctypes.c_uint]
    user32.GetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.argtypes = []
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]

    if not user32.OpenClipboard(None):
        return ""
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return ""
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def _win_clipboard_set(text: str) -> bool:
    if os.name != "nt":
        return False
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_int
    user32.EmptyClipboard.argtypes = []
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.argtypes = []
    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]

    data = text.encode("utf-16-le") + b"\x00\x00"
    if not user32.OpenClipboard(None):
        return False
    try:
        user32.EmptyClipboard()
        hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not hmem:
            return False
        ptr = kernel32.GlobalLock(hmem)
        if not ptr:
            return False
        ctypes.memmove(ptr, data, len(data))
        kernel32.GlobalUnlock(hmem)
        user32.SetClipboardData(CF_UNICODETEXT, hmem)
        return True
    finally:
        user32.CloseClipboard()


def _sub_scale(payload: dict[str, Any]) -> int:
    """Size of burned-in subtitles in % of YouTube's default."""
    try:
        return max(50, min(250, int(payload.get("sub_scale") or 100)))
    except (TypeError, ValueError):
        return 100


def _cue_times(srt_text: str) -> set[tuple[float, float]]:
    return {(cue["start"], cue["end"]) for cue in parse_srt_or_vtt(srt_text)}


def _how_many(items: list[QueueItem]) -> str:
    """'2 video và 4 ảnh'"""
    pictures = sum(it.options.quality == PICTURE for it in items)
    return " và ".join(f"{n} {name}" for n, name in ((len(items) - pictures, "video"), (pictures, "ảnh")) if n)


def _same_kind(there: DownloadOptions, wanted: DownloadOptions) -> bool:
    """Would the download give the same files? A picture is one whatever was chosen."""
    if there.quality == PICTURE:
        return True
    return there.quality == wanted.quality and (there.quality == "mp3" or (there.subtitle_mode, there.embed_subs) == (wanted.subtitle_mode, wanted.embed_subs))


def _same_clip(one: QueueItem, other: QueueItem) -> bool:
    return (one.video_id, one.part) == (other.video_id, other.part) and link_key(one.url) == link_key(other.url) and _same_kind(one.options, other.options)


def _show_in_folder(path: Path) -> bool:
    """Open the folder with the file marked in it, or only the folder if the file is gone."""
    try:
        if path.exists():
            # One string, quotes around the path alone: with "/select,G:\\a b.mp4" quoted as a whole Explorer opens Documents
            subprocess.Popen(f'explorer /select,"{os.path.normpath(path)}"')
            return True
        if path.parent.exists():
            os.startfile(str(path.parent))
            return True
    except OSError:
        pass
    return False


class DesktopApi(MoreSteps):
    """Exposed methods callable from UI JavaScript via `window.pywebview.api`."""

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._tools, self._tools_known = EnvInfo(), threading.Event()  # recheck_env fills it: the workers hold on to this one
        self._window: Optional[webview.Window] = None
        self._ui_ready = False

        self._lock = threading.Lock()
        self._list_file = config.path.with_name("danh_sach_tai.json")
        self._list_lock = threading.Lock()
        self._items, self._last_download = load_list(
            self._list_file, Path(config.get_nested("youtube", "output_dir"))
        )
        self._items_by_id: dict[str, QueueItem] = {it.id: it for it in self._items}
        self._from_before = set(self._items_by_id)  # cards of earlier sessions: new ones stand above them
        self._probing_count = 0
        self._stop_count = 0  # how often "Dừng" was pressed
        self._on_the_way = 0  # groups of links being read whose clips are to be downloaded at once
        self._this_run: set[str] = set()  # the cards that this download run has worked on
        self._last_progress_emit: dict[str, float] = {}

        self._worker = DownloadWorker(
            env=self._tools,
            on_item_update=self._on_item_update,
            on_log=self._on_log,
            on_item_done=self._on_item_done,
            on_all_finished=self._on_all_finished,
        )
        self._video_worker = VideoCleanWorker(env=self._tools)
        self._video_batch_stop = threading.Event()

        # Step 3: Multi-format File Converter state
        self._conv_lock = threading.Lock()
        self._conv_items: list[ConvertItem] = []
        self._conv_by_id: dict[str, ConvertItem] = {}
        self._conv_running = False
        self._conv_stop = threading.Event()
        self._conv_proc: Optional[subprocess.Popen] = None

        # Step 4-7 workers
        self._care = SystemCare(
            config=self._config,
            emit=self._emit,
            log=self._on_log,
            env=lambda: self._env,
            app_dir=Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent,
            downloading=lambda: self._worker.is_running,
            renew_env=self.recheck_env,
        )
        self._whisper_runner = WhisperRunner(env=self._tools)
        self._media_worker = MediaStudioWorker(env=self._tools)

        # Step 8: Vietnamese Translator, Auto-Vietsub & Floating Clipboard Translator
        self._resource_dir = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
        self._vietsub_lock = threading.Lock()
        self._vietsub_running = False
        self._vietsub_stop = threading.Event()
        self._vietsub_proc: Optional[subprocess.Popen] = None
        self._vietsub_whisper = WhisperRunner(env=self._tools)
        self._dub_preview_cache: dict[tuple[str, str], dict[str, Any]] = {}
        # Last transcript / translation with its word times: lets the UI change the cutting style
        # at once, without listening to the video or translating again.
        self._whisper_cut: tuple[list[Sentence], str] = ([], "landscape")
        self._vietsub_cut: tuple[Optional[SubtitleSource], str] = (None, "landscape")
        self._vietsub_shown: list[tuple[SubtitleSource, str]] = []  # translated tracks on the page, with their sentences
        self._layout_seen: tuple[Any, str] = (None, "landscape")
        self._whisper_busy = False
        self._step5_lock = threading.Lock()
        self._embed_stop = threading.Event()
        self._embedding: dict[str, Optional[subprocess.Popen]] = {}  # Step 5 exports being written
        self._clip_history: list[dict[str, Any]] = []
        self._mini_window: Optional[webview.Window] = None
        self._mini_ready = False
        self._clip_monitor = ClipboardTranslateMonitor(self.read_clipboard, self._on_clip_translated)

        # Step 8 Live Web Video Vietsub (WASAPI Loopback + GPU Whisper + Cinema Overlay)
        self._live_runner = LiveVietsubRunner(env=self._tools)
        self._live_overlay: Optional[webview.Window] = None
        self._live_overlay_ready = False
        self._live_overlay_hwnd = 0
        self._live_subs: list[dict[str, Any]] = []
        self._live_status_text = "Sẵn sàng"
        self._live_clickthrough = False

        self._init_more()  # Steps 9 to 12
        self._update = SelfUpdate(Path(sys.executable).resolve(), self._emit, self._on_log, self._at_work)

    @property
    def _env(self) -> EnvInfo:
        """The helper programs. They are looked for while the window opens: whoever asks before that is done waits."""
        self._tools_known.wait()
        return self._tools

    def attach_window(self, window: webview.Window) -> None:
        self._window = window

    def _emit_mini(self, payload: dict[str, Any]) -> None:
        win = self._mini_window
        if win is None or not self._mini_ready:
            return
        try:
            encoded = json.dumps(payload, ensure_ascii=False)
            win.evaluate_js(f"window.__onMiniEvent && window.__onMiniEvent({encoded});")
        except Exception:
            pass

    def _emit_live_overlay(self, payload: dict[str, Any]) -> None:
        win = self._live_overlay
        if win is None or not self._live_overlay_ready:
            return
        try:
            encoded = json.dumps(payload, ensure_ascii=False)
            win.evaluate_js(f"window.__onLiveEvent && window.__onLiveEvent({encoded});")
        except Exception:
            pass

    def _emit(self, payload: dict[str, Any]) -> None:
        win = self._window
        if win is None or not self._ui_ready:
            return
        try:
            encoded = json.dumps(payload, ensure_ascii=False)
            win.evaluate_js(f"window.__onAppEvent && window.__onAppEvent({encoded});")
        except Exception:
            pass

    def _save_list(self) -> None:
        with self._list_lock:
            with self._lock:
                items = list(self._items)
            try:
                save_list(self._list_file, items, self._last_download)
            except (OSError, ValueError) as exc:
                self._on_log(f"✖ Không lưu được danh sách tải: {exc}")

    def _emit_queue_sync(self) -> None:
        self._save_list()
        with self._lock:
            items_data = [it.to_dict() for it in self._items]
        self._emit(
            {
                "type": "queue_sync",
                "items": items_data,
                "is_downloading": self._worker.is_running,
            }
        )

    # ===== App Bootstrap & Environment =====

    def get_initial_state(self) -> dict[str, Any]:
        self._ui_ready = True
        self._care.start()
        if getattr(sys, "frozen", False) and "--self-test" not in sys.argv:
            self._update.start()
        if self._update.updated and self._config.path.with_name("Vietsub_Browser_Extension").exists():
            self._put_extension()  # the browser takes the new one when it starts again
        with self._lock:
            items_data = [it.to_dict() for it in self._items]
        with self._conv_lock:
            conv_data = [it.to_dict() for it in self._conv_items]
        return {
            "version": VERSION,
            "update": {"ready": self._update.ready, "done": self._update.updated, "failed": self._update.failed},
            "env": self._tools.to_dict() if self._tools_known.is_set() else None,  # else it comes as an event
            "options": self._config.get_section("youtube"),
            "cleaner": self._config.get_section("ai_cleaner"),
            "converter": self._config.get_section("converter"),
            "converter_formats": TARGET_FORMATS_BY_CATEGORY,
            "convert_items": conv_data,
            "is_converting": self._conv_running,
            "sys_driver": self._config.get_section("sys_driver"),
            "care": self._care.state(),
            "whisper": self._config.get_section("whisper"),
            "media_studio": self._config.get_section("media_studio"),
            "image_studio": self._config.get_section("image_studio"),
            "resize_presets": RESIZE_PRESETS,
            "vietsub": self._config.get_section("vietsub"),
            "short_video": self._config.get_section("short_video"),
            "read_aloud": self._config.get_section("read_aloud"),
            "sound": self._config.get_section("sound"),
            "dub_voices": voice_choices(),
            "clip_translate_enabled": self._clip_monitor.enabled,
            "clip_history": list(self._clip_history),
            "live_running": self._live_runner.is_running,
            "live_paused": self._live_runner.is_paused,
            "live_subs": list(self._live_subs),
            "items": items_data,
            "is_downloading": self._worker.is_running,
        }

    def recheck_env(self) -> dict[str, Any]:
        try:
            vars(self._tools).update(vars(detect_environment()))
        finally:
            self._tools_known.set()
        data = self._tools.to_dict()
        self._emit({"type": "env", "env": data})
        return data

    def look_for_update(self) -> dict[str, Any]:
        return self._update.look()

    def apply_update(self) -> dict[str, Any]:
        return self._update.apply()

    def _at_work(self) -> bool:
        """Is something being made right now? What the steps do in the background runs in threads that carry the names of these functions.

        A call that works while the page waits for it gives its thread such a name itself.
        """
        return bool(self._probing_count or self._worker.is_running or self._live_runner.is_running or self._care.busy or self._jobs) or any(
            thread.name.endswith(("(_w)", "(_worker)", "(_batch_worker)")) for thread in threading.enumerate()
        )

    def save_youtube_options(self, options: dict[str, Any]) -> bool:
        if not isinstance(options, dict):
            return False
        allowed = (  # the folder is kept by choose_folder
            "quality",
            "subtitle_mode",
            "include_playlist",
            "prefer_original_audio",
            "embed_subs",
        )
        for key in allowed:
            if key in options:
                self._config.set_nested("youtube", key, options[key], autosave=False)
        self._config.save()
        return True

    def read_clipboard(self) -> str:
        try:
            return _win_clipboard_get()
        except Exception:
            return ""

    def write_clipboard(self, text: str) -> bool:
        try:
            s = str(text)
            self._clip_monitor.mark_seen(s)
            return _win_clipboard_set(s)
        except Exception:
            return False

    # ===== Native Folder & File Actions =====

    def open_output_dir(self, path_str: str = "") -> bool:
        target = Path(path_str or self._config.get_nested("youtube", "output_dir"))
        try:
            target.mkdir(parents=True, exist_ok=True)
            os.startfile(str(target))
            return True
        except Exception as exc:
            self._on_log(f"✖ Không mở được thư mục {target}: {exc}")
            self._emit({"type": "toast", "text": "Không mở được thư mục này.", "level": "err"})
            return False

    def open_item_file(self, item_id: str) -> bool:
        with self._lock:
            item = self._items_by_id.get(item_id)
        return bool(item) and self.open_file_path(item.output_path)

    def reveal_item_file(self, item_id: str) -> bool:
        with self._lock:
            item = self._items_by_id.get(item_id)
        return bool(item) and self.reveal_file_path(item.output_path)

    def copy_item_url(self, item_id: str) -> bool:
        with self._lock:
            item = self._items_by_id.get(item_id)
        if not item:
            return False
        return self.write_clipboard(item.url)

    def open_file_path(self, filepath: str) -> bool:
        if not filepath or not Path(filepath).exists():
            self._emit({"type": "toast", "text": "File không còn ở chỗ cũ, có thể đã bị đổi tên hoặc chuyển đi.", "level": "warn"})
            return False
        try:
            os.startfile(filepath)
            return True
        except Exception as exc:
            self._emit({"type": "toast", "text": "Không mở được file này.", "level": "err"})
            return False

    def reveal_file_path(self, filepath: str) -> bool:
        if filepath and _show_in_folder(Path(filepath)):
            return True
        self._emit({"type": "toast", "text": "File không còn ở chỗ cũ, có thể đã bị đổi tên hoặc chuyển đi.", "level": "warn"})
        return False

    # ===== Step 2: AI Watermark & Format Cleaner (Text & Image) =====

    def save_cleaner_options(self, section_key: str, data: dict[str, Any]) -> bool:
        if section_key not in ("text_options", "image_options", "video_options") or not isinstance(data, dict):
            return False
        self._config.set_nested("ai_cleaner", section_key, data, autosave=True)
        return True

    def clean_ai_text_api(self, raw_text: str, opts_dict: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        od = opts_dict or {}
        opts = TextCleanOptions(
            remove_invisible=bool(od.get("remove_invisible", True)),
            normalize_spaces=bool(od.get("normalize_spaces", True)),
            fix_homoglyphs=bool(od.get("fix_homoglyphs", True)),
            normalize_typography=bool(od.get("normalize_typography", True)),
            strip_markdown=bool(od.get("strip_markdown", False)),
            clean_whitespace=bool(od.get("clean_whitespace", True)),
        )
        return clean_ai_text(raw_text or "", opts)

    def load_text_file(self, path: str = "") -> dict[str, Any]:
        """path: a file that was dropped; without it Windows asks for one. The same goes for `paths` in the functions below."""
        chosen = path or next(iter(self._ask("OPEN", file_types=("Văn bản (*.txt;*.md;*.srt;*.csv;*.json)", "Tất cả file (*.*)"))), "")
        if not chosen:
            return {"ok": False}
        p = Path(chosen)
        try:
            content = read_subtitle_text(p)  # also what Notepad saved as "Unicode" or ANSI
            self._on_log(f"[Bước 2 - Chữ] Đã mở file: {p.name}")
            return {"ok": True, "path": str(p), "name": p.name, "content": content}
        except FileNotFoundError:
            return {"ok": False, "error": f"Không thấy {p.name} nữa. File đã bị chuyển đi hoặc đổi tên."}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def save_text_file(self, content: str, suggested_name: str = "van_ban_sach.txt") -> dict[str, Any]:
        if self._window is None:
            return {"ok": False}
        out_dir = self._config.get_nested("ai_cleaner", "output_dir")
        with contextlib.suppress(OSError):  # without it the window begins in another folder
            Path(out_dir).mkdir(parents=True, exist_ok=True)
        dialog_type = getattr(getattr(webview, "FileDialog", None), "SAVE", getattr(webview, "SAVE_DIALOG", 30))
        res = self._window.create_file_dialog(
            dialog_type,
            directory=out_dir,
            save_filename=suggested_name or "van_ban_sach.txt",
            file_types=("Văn bản (*.txt)", "Markdown (*.md)", "Tất cả (*.*)"),
        )
        if not res:
            return {"ok": False}
        target = Path(str(res[0]) if isinstance(res, (list, tuple)) else str(res))
        try:
            target.write_text(content or "", encoding="utf-8-sig" if target.suffix.lower() == ".csv" else "utf-8", errors="replace")  # Excel needs the mark
            self._on_log(f"✔ [Bước 2 - Chữ] Đã lưu văn bản sạch: {target}")
            return {"ok": True, "path": str(target), "name": target.name}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def pick_images(self, paths: Optional[list[str]] = None) -> dict[str, Any]:
        paths = paths or self._ask("OPEN", allow_multiple=True, file_types=("Hình ảnh (*.png;*.jpg;*.jpeg;*.webp;*.bmp)", "Tất cả file (*.*)"))
        loaded = self._read_files(paths, load_image_for_editor, inspect_image_metadata)
        if loaded:
            self._on_log(f"Đã mở {len(loaded)} ảnh.")
        return {"ok": bool(loaded), "files": loaded}

    def _read_files(
        self,
        paths: list[str],
        first: Callable[[str], dict[str, Any]],
        others: Callable[[str], dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """The first file that can be read comes with a picture of it, the others only with their facts."""
        loaded: list[dict[str, Any]] = []
        unread: list[str] = []
        for path in paths:
            try:
                loaded.append((others if loaded else first)(path))
            except Exception as exc:
                unread.append(Path(path).name)
                self._on_log(f"✖ Không đọc được {path}: {exc}")
        if unread:
            self._emit({"type": "toast", "text": f"Không đọc được {', '.join(unread)}. File có thể bị hỏng.", "level": "err"})
        return loaded

    def paste_image_from_clipboard(self) -> dict[str, Any]:
        """Paste image bitmap, copied Explorer image file(s), or copied image file path(s)."""
        img_exts = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
        loaded: list[dict[str, Any]] = []

        try:
            clip = ImageGrab.grabclipboard()
        except Exception:
            clip = None

        # Case 1: Image bitmap directly in clipboard (Copy Image / Win+Shift+S)
        if isinstance(clip, Image.Image):
            clip_dir = Path(tempfile.gettempdir()) / "tienich_clipboard"
            clip_dir.mkdir(parents=True, exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            tmp_path = clip_dir / f"clipboard_{ts}.png"
            clip.save(tmp_path, format="PNG")
            info = load_image_for_editor(tmp_path)
            info["from_clipboard_bitmap"] = True
            loaded.append(info)
            self._on_log(f"Đã dán ảnh vừa copy ({info['width']}×{info['height']}).")
            return {"ok": True, "source": "bitmap", "files": loaded}

        # Case 2: Copied file(s) from Windows Explorer (Ctrl+C on files)
        candidate_paths: list[Path] = []
        if isinstance(clip, list):
            for entry in clip:
                p = Path(str(entry))
                if p.is_file() and p.suffix.lower() in img_exts:
                    candidate_paths.append(p)

        # Case 3: Plain text path(s) in clipboard (e.g. Windows "Copy as path")
        if not candidate_paths:
            txt = self.read_clipboard().strip()
            if txt:
                for line in txt.splitlines():
                    cleaned = line.strip().strip('"').strip("'")
                    if not cleaned:
                        continue
                    p = Path(cleaned)
                    if p.is_file() and p.suffix.lower() in img_exts:
                        candidate_paths.append(p)

        if candidate_paths:
            loaded = self._read_files([str(p) for p in candidate_paths], load_image_for_editor, inspect_image_metadata)
            if loaded:
                self._on_log(f"Đã dán {len(loaded)} ảnh.")
            return {"ok": bool(loaded), "source": "files", "files": loaded}

        return {"ok": False, "error": "Chưa có ảnh nào được copy. Copy ảnh, file ảnh hoặc chụp màn hình (Win + Shift + S) rồi dán lại."}

    def load_image_info(self, image_path: str) -> dict[str, Any]:
        try:
            info = load_image_for_editor(image_path)
            return {"ok": True, "image": info}
        except FileNotFoundError:
            return {"ok": False, "error": "Không tìm thấy file ảnh này nữa."}
        except Exception as exc:
            self._on_log(f"✖ Không đọc được {image_path}: {exc}")
            return {"ok": False, "error": f"Không đọc được {Path(image_path).name}. File có thể bị hỏng."}

    def preview_clean_image(self, payload: dict[str, Any]) -> dict[str, Any]:
        src = str(payload.get("path") or "")
        if not src or not Path(src).exists():
            return {"ok": False, "error": "Không tìm thấy file ảnh này nữa."}
        t0 = time.perf_counter()
        try:
            res = process_image_file(
                image_path=src,
                mask_data_url=str(payload.get("mask_data_url") or ""),
                corner_preset=str(payload.get("corner_preset") or "none"),
                corner_size_pct=float(payload.get("corner_size_pct", 0.14)),
                inpaint_mode=str(payload.get("inpaint_mode") or "texture"),
                refine_logo=bool(payload.get("refine_logo", False)),
                pixel_hygiene=bool(payload.get("pixel_hygiene", False)),
                output_path=None,
                return_preview=True,
            )
            res["elapsed_ms"] = int(round((time.perf_counter() - t0) * 1000))
            res["ok"] = True
            return res
        except Exception as exc:
            self._on_log(f"✖ [Bước 2 - Ảnh] Lỗi xử lý xem trước: {exc}")
            return {"ok": False, "error": f"Không đọc được {Path(src).name}. File có thể bị hỏng."}

    def save_cleaned_image(self, payload: dict[str, Any]) -> dict[str, Any]:
        threading.current_thread().name += " (_worker)"  # for _at_work
        src = str(payload.get("path") or "")
        if not src or not Path(src).exists():
            return {"ok": False, "error": "Không tìm thấy file ảnh này nữa."}
        src_p = Path(src)
        out_dir = Path(str(payload.get("output_dir") or self._config.get_nested("ai_cleaner", "output_dir")))
        problem = _folder_problem(out_dir)
        if problem:
            return {"ok": False, "error": problem}
        out_fmt = str(payload.get("out_format") or "same")

        dest = out_dir / output_name(src_p.stem, f"_clean{src_p.suffix}")
        try:
            res = process_image_file(
                image_path=src_p,
                mask_data_url=str(payload.get("mask_data_url") or ""),
                corner_preset=str(payload.get("corner_preset") or "none"),
                corner_size_pct=float(payload.get("corner_size_pct", 0.14)),
                inpaint_mode=str(payload.get("inpaint_mode") or "texture"),
                refine_logo=bool(payload.get("refine_logo", False)),
                pixel_hygiene=bool(payload.get("pixel_hygiene", False)),
                output_path=dest,
                out_format=out_fmt,
                return_preview=True,
            )
            res["ok"] = True
            self._on_log(
                f"✔ [Bước 2 - Ảnh] Đã xuất ảnh sạch: {res['output_path']} "
                f"(Metadata còn lại: {res['after_metadata_count']})"
            )
            self._emit({"type": "status", "text": f"Đã lưu {res['output_name']}", "busy": False})
            return res
        except Exception as exc:
            self._on_log(f"✖ [Bước 2 - Ảnh] Lỗi lưu ảnh: {exc}")
            return {"ok": False, "error": cannot_write(out_dir, exc) if isinstance(exc, OSError) and exc.errno else f"Không đọc được {src_p.name}. File có thể bị hỏng."}

    def batch_clean_images(self, paths: list[str], payload: dict[str, Any]) -> dict[str, Any]:
        valid_paths = [p for p in (paths or []) if p and Path(p).exists()]
        if not valid_paths:
            return {"ok": False, "error": "Không tìm thấy các file này nữa."}

        out_dir = Path(str(payload.get("output_dir") or self._config.get_nested("ai_cleaner", "output_dir")))
        problem = _folder_problem(out_dir)
        if problem:
            return {"ok": False, "error": problem}
        corner_preset = str(payload.get("corner_preset") or "none")
        corner_size_pct = float(payload.get("corner_size_pct", 0.14))
        inpaint_mode = str(payload.get("inpaint_mode") or "texture")
        refine_logo = bool(payload.get("refine_logo", False))
        pixel_hygiene = bool(payload.get("pixel_hygiene", False))
        out_fmt = str(payload.get("out_format") or "same")

        def _batch_worker() -> None:
            done_files: list[str] = []
            errors = 0
            total = len(valid_paths)
            self._emit({"type": "status", "text": f"Đang làm sạch {total} ảnh…", "busy": True})
            for idx, (p_str, stem) in enumerate(zip(valid_paths, own_stems(valid_paths)), start=1):
                src_p = Path(p_str)
                dest = out_dir / output_name(stem, f"_clean{src_p.suffix}")
                try:
                    res = process_image_file(
                        image_path=src_p,
                        mask_data_url=str(payload.get("mask_data_url") or "") if p_str == payload.get("mask_path") else "",
                        corner_preset=corner_preset,
                        corner_size_pct=corner_size_pct,
                        inpaint_mode=inpaint_mode,
                        refine_logo=refine_logo,
                        pixel_hygiene=pixel_hygiene,
                        output_path=dest,
                        out_format=out_fmt,
                        return_preview=False,
                    )
                    done_files.append(res["output_path"])
                    self._on_log(f"✔ [{idx}/{total}] Sạch: {res['output_name']} (meta: 0)")
                    self._emit(
                        {
                            "type": "batch_image_progress",
                            "current": idx,
                            "total": total,
                            "output_path": res["output_path"],
                        }
                    )
                except Exception as exc:
                    errors += 1
                    self._on_log(f"✖ [{idx}/{total}] Lỗi {src_p.name}: {exc}")

            summary = f"Đã làm sạch {len(done_files)}/{total} ảnh" + (f", {errors} ảnh lỗi. Xem Nhật ký." if errors else ".")
            self._emit({"type": "status", "text": summary, "busy": False})
            self._emit(
                {
                    "type": "batch_image_done",
                    "count": len(done_files),
                    "errors": errors,
                    "output_dir": str(out_dir),
                }
            )
            self._emit({"type": "toast", "text": summary, "level": "ok" if not errors else "warn"})

        threading.Thread(target=_batch_worker, daemon=True).start()
        return {"ok": True, "total": len(valid_paths)}

    # ===== Step 2C: AI Video / Clip Watermark & Metadata Cleaner =====

    def _load_video_with_frame(self, path_str: str) -> dict[str, Any]:
        info = inspect_video_metadata(path_str, self._env)
        dur = float(info.get("duration") or 0.0)
        init_t = round(min(dur * 0.15, max(0.0, dur - 0.1)), 2) if dur > 0.3 else 0.0
        info["preview_time"] = init_t
        info["preview_url"] = extract_video_frame_data_url(path_str, self._env, time_sec=init_t)
        return info

    def pick_videos(self, paths: Optional[list[str]] = None) -> dict[str, Any]:
        if not self._env.has_ffmpeg:
            return {"ok": False, "error": NO_FFMPEG}
        paths = paths or self._ask("OPEN", allow_multiple=True, file_types=("Video (*.mp4;*.mov;*.mkv;*.webm;*.avi;*.m4v)", "Tất cả file (*.*)"))
        loaded = self._read_files(paths, self._load_video_with_frame, lambda p: inspect_video_metadata(p, self._env))
        if loaded:
            self._on_log(f"Đã mở {len(loaded)} clip.")
        return {"ok": bool(loaded), "files": loaded}

    def paste_video_from_clipboard(self) -> dict[str, Any]:
        if not self._env.has_ffmpeg:
            return {"ok": False, "error": NO_FFMPEG}
        candidate_paths: list[Path] = []
        try:
            clip = ImageGrab.grabclipboard()
            if isinstance(clip, list):
                for entry in clip:
                    p = Path(str(entry))
                    if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS:
                        candidate_paths.append(p)
        except Exception:
            pass

        if not candidate_paths:
            txt = self.read_clipboard().strip()
            if txt:
                for line in txt.splitlines():
                    cleaned = line.strip().strip('"').strip("'")
                    if not cleaned:
                        continue
                    p = Path(cleaned)
                    if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS:
                        candidate_paths.append(p)

        if candidate_paths:
            loaded = self._read_files([str(p) for p in candidate_paths], self._load_video_with_frame, lambda p: inspect_video_metadata(p, self._env))
            if loaded:
                self._on_log(f"Đã dán {len(loaded)} clip.")
            return {"ok": bool(loaded), "files": loaded}
        return {"ok": False, "error": "Chưa có file video nào được copy. Bấm Ctrl + C trên file video rồi dán lại."}

    def load_video_info(self, video_path: str) -> dict[str, Any]:
        try:
            return {"ok": True, "video": self._load_video_with_frame(video_path)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def get_video_frame(self, video_path: str, time_sec: float) -> dict[str, Any]:
        try:
            url = extract_video_frame_data_url(video_path, self._env, time_sec=float(time_sec))
            return {"ok": True, "preview_url": url, "time_sec": float(time_sec)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def preview_clean_video_frame(self, payload: dict[str, Any]) -> dict[str, Any]:
        src = str(payload.get("path") or "")
        if not src or not Path(src).exists():
            return {"ok": False, "error": "Không tìm thấy file video này nữa."}
        t0 = time.perf_counter()
        try:
            url = preview_video_frame_cleaned(
                video_path=src,
                env=self._env,
                width=int(payload.get("width") or 0),
                height=int(payload.get("height") or 0),
                time_sec=float(payload.get("time_sec") or 0.0),
                boxes=list(payload.get("boxes") or []),
                corner_preset=str(payload.get("corner_preset") or "none"),
                corner_w_pct=float(payload.get("corner_w_pct", 0.20)),
                corner_h_pct=float(payload.get("corner_h_pct", 0.11)),
                removal_mode=str(payload.get("removal_mode") or "delogo"),
                crop_pct=float(payload.get("crop_pct", 0.10)),
            )
            return {"ok": True, "preview_url": url, "elapsed_ms": int(round((time.perf_counter() - t0) * 1000))}
        except Exception as exc:
            self._on_log(f"✖ [Bước 2 - Video] Lỗi xem trước khung hình: {exc}")
            return {"ok": False, "error": "Không tạo được bản xem trước ở chỗ này. Kéo sang chỗ khác, hoặc file video bị hỏng."}

    def export_clean_video(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self._video_worker.is_running:
            return {"ok": False, "error": "Đang làm một video khác, đợi xong hoặc bấm Dừng."}
        src = str(payload.get("path") or "")
        if not src or not Path(src).exists():
            return {"ok": False, "error": "Không tìm thấy file video này nữa."}

        src_p = Path(src)
        out_dir = Path(str(payload.get("output_dir") or self._config.get_nested("ai_cleaner", "output_dir")))
        problem = _folder_problem(out_dir)
        if problem:
            return {"ok": False, "error": problem}
        dest = out_dir / output_name(src_p.stem, "_clean.mp4")

        self._video_batch_stop.clear()

        def _worker() -> None:
            self._on_log(f"▶ [Bước 2 - Video] Bắt đầu xử lý: {src_p.name}")
            self._emit({"type": "video_clean_state", "running": True, "progress": 0, "text": f"Đang làm sạch {src_p.name}…"})
            self._emit({"type": "status", "text": f"Đang làm sạch {src_p.name}…", "busy": True})
            try:
                res = self._video_worker.run_single(
                    src_path=src_p,
                    dest_path=dest,
                    width=int(payload.get("width") or 0),
                    height=int(payload.get("height") or 0),
                    duration=float(payload.get("duration") or 0.0),
                    has_audio=bool(payload.get("has_audio", True)),
                    boxes=list(payload.get("boxes") or []),
                    corner_preset=str(payload.get("corner_preset") or "none"),
                    corner_w_pct=float(payload.get("corner_w_pct", 0.20)),
                    corner_h_pct=float(payload.get("corner_h_pct", 0.11)),
                    removal_mode=str(payload.get("removal_mode") or "delogo"),
                    crop_pct=float(payload.get("crop_pct", 0.10)),
                    force_reencode=bool(payload.get("force_reencode", False)),
                    on_progress=lambda pct, spd: self._emit(
                        {
                            "type": "video_clean_state",
                            "running": True,
                            "progress": round(pct, 1),
                            "speed": spd,
                            "text": f"Đang làm sạch {src_p.name}: {pct:.0f}%",
                        }
                    ),
                )
                if res.get("ok"):
                    mode_txt = "nén sạch + tẩy logo" if res.get("reencoded") else "siêu nhanh không giảm chất lượng"
                    self._on_log(
                        f"✔ [Bước 2 - Video] Hoàn tất ({mode_txt}, {res['elapsed_ms']}ms): {res['output_path']} "
                        f"(Metadata còn lại: {res['after_metadata_count']})"
                    )
                    self._emit(
                        {
                            "type": "video_clean_done",
                            "ok": True,
                            "output_path": res["output_path"],
                            "output_name": res["output_name"],
                            "after_metadata_count": res["after_metadata_count"],
                            "elapsed_ms": res["elapsed_ms"],
                        }
                    )
                    self._emit({"type": "status", "text": f"Đã lưu {res['output_name']}", "busy": False})
                    self._emit(
                        {
                            "type": "toast",
                            "text": f"Đã lưu {res['output_name']}",
                            "level": "ok",
                        }
                    )
                else:
                    msg = res.get("error") or "Đã dừng."
                    self._on_log(f"■ [Bước 2 - Video] {msg}")
                    self._emit({"type": "video_clean_done", "ok": False, "error": msg})
                    self._emit({"type": "status", "text": msg, "busy": False})
            except Exception as exc:
                self._on_log(f"✖ [Bước 2 - Video] Lỗi xuất video: {exc}")
                self._emit({"type": "video_clean_done", "ok": False, "error": str(exc)})
                self._emit({"type": "status", "text": "Không làm được video này.", "busy": False})
                self._emit({"type": "toast", "text": f"Không làm được video này: {exc}", "level": "err"})

        threading.Thread(target=_worker, daemon=True).start()
        return {"ok": True}

    def batch_clean_videos(self, paths: list[str], payload: dict[str, Any]) -> dict[str, Any]:
        if self._video_worker.is_running:
            return {"ok": False, "error": "Đang làm một video khác, đợi xong hoặc bấm Dừng."}
        valid = [p for p in (paths or []) if p and Path(p).exists()]
        if not valid:
            return {"ok": False, "error": "Không tìm thấy các file này nữa."}

        out_dir = Path(str(payload.get("output_dir") or self._config.get_nested("ai_cleaner", "output_dir")))
        problem = _folder_problem(out_dir)
        if problem:
            return {"ok": False, "error": problem}
        self._video_batch_stop.clear()

        def _worker() -> None:
            total = len(valid)
            done_cnt = 0
            errors = 0
            last_out = ""
            self._emit({"type": "video_clean_state", "running": True, "progress": 0, "text": f"Đang làm sạch {total} video…"})
            self._emit({"type": "status", "text": f"Đang làm sạch {total} video…", "busy": True})

            for idx, (p_str, stem) in enumerate(zip(valid, own_stems(valid)), start=1):
                if self._video_batch_stop.is_set():
                    break
                src_p = Path(p_str)
                dest = out_dir / output_name(stem, "_clean.mp4")
                try:
                    info = inspect_video_metadata(src_p, self._env)
                    if self._video_batch_stop.is_set():
                        break
                    res = self._video_worker.run_single(
                        src_path=src_p,
                        dest_path=dest,
                        width=info["width"],
                        height=info["height"],
                        duration=info["duration"],
                        has_audio=info["has_audio"],
                        boxes=list(payload.get("boxes") or []),
                        corner_preset=str(payload.get("corner_preset") or "none"),
                        corner_w_pct=float(payload.get("corner_w_pct", 0.20)),
                        corner_h_pct=float(payload.get("corner_h_pct", 0.11)),
                        removal_mode=str(payload.get("removal_mode") or "delogo"),
                        crop_pct=float(payload.get("crop_pct", 0.10)),
                        force_reencode=bool(payload.get("force_reencode", False)),
                        on_progress=lambda pct, spd, i=idx, name=src_p.name: self._emit(
                            {
                                "type": "video_clean_state",
                                "running": True,
                                "progress": round(((i - 1) + pct / 100.0) / total * 100.0, 1),
                                "speed": spd,
                                "text": f"Video {i}/{total}, {name}: {pct:.0f}%",
                            }
                        ),
                    )
                    if res.get("ok"):
                        done_cnt += 1
                        last_out = res["output_path"]
                        self._on_log(f"✔ [{idx}/{total}] Video sạch: {res['output_name']} (meta: 0)")
                    elif res.get("cancelled"):
                        break
                except Exception as exc:
                    errors += 1
                    self._on_log(f"✖ [{idx}/{total}] Lỗi {src_p.name}: {exc}")

            summary = f"Đã làm sạch {done_cnt}/{total} video" + (f", {errors} video lỗi. Xem Nhật ký." if errors else ".")
            self._emit({"type": "video_clean_done", "ok": done_cnt > 0, "text": summary, "output_path": last_out, "output_name": Path(last_out).name if last_out else ""})
            self._emit({"type": "status", "text": summary, "busy": False})
            self._emit({"type": "toast", "text": summary, "level": "ok" if not errors else "warn"})

        threading.Thread(target=_worker, daemon=True).start()
        return {"ok": True, "total": len(valid)}

    def stop_video_clean(self) -> bool:
        self._video_batch_stop.set()
        self._video_worker.stop()
        return True

    # ===== Step 3: Multi-Format File Converter =====

    def _emit_convert_sync(self) -> None:
        with self._conv_lock:
            items_data = [it.to_dict() for it in self._conv_items]
            running = self._conv_running
        self._emit({"type": "convert_sync", "items": items_data, "is_converting": running})

    def save_converter_options(self, data: dict[str, Any]) -> bool:
        if not isinstance(data, dict):
            return False
        for key in ("dpi", "pptx_mode", "page_range", "merge_multi"):  # the folder is kept by choose_folder
            if key in data:
                self._config.set_nested("converter", key, data[key], autosave=False)
        self._config.save()
        return True

    def _add_convert_paths(self, paths: list[str | Path]) -> dict[str, Any]:
        added = 0
        errors: list[str] = []
        for raw_p in paths:
            p = Path(str(raw_p))
            if not p.is_file():
                continue
            try:
                it = inspect_convert_file(p)
                if it.category in ("video", "audio") and not self._env.has_ffmpeg:
                    errors += [NO_FFMPEG] * (NO_FFMPEG not in errors)
                    continue
                with self._conv_lock:
                    self._conv_items.append(it)
                    self._conv_by_id[it.id] = it
                added += 1
            except Exception as exc:
                errors.append(f"{p.name}: " + ("file có mật khẩu, gỡ mật khẩu rồi thêm lại." if "encrypted" in str(exc) else "không mở được, file hỏng hoặc sai định dạng."))
                self._on_log(f"✖ [Bước 3] Không thể thêm {p.name}: {exc}")

        if added:
            self._on_log(f"[Bước 3] Đã thêm {added} file vào danh sách chuyển đổi.")
            self._emit_convert_sync()
        return {"ok": added > 0, "added": added, "errors": errors}

    def pick_convert_files(self, paths: Optional[list[str]] = None) -> dict[str, Any]:
        paths = paths or self._ask(
            "OPEN",
            allow_multiple=True,
            file_types=(
                "Tất cả file hỗ trợ (*.pdf;*.docx;*.pptx;*.txt;*.md;*.png;*.jpg;*.jpeg;*.webp;*.bmp;*.mp4;*.mov;*.mkv;*.webm;*.avi;*.mp3;*.wav;*.m4a;*.ogg;*.flac)",
                "Tài liệu PDF và Office (*.pdf;*.docx;*.pptx;*.txt;*.md)",
                "Hình ảnh (*.png;*.jpg;*.jpeg;*.webp;*.bmp;*.tif;*.ico)",
                "Video và âm thanh (*.mp4;*.mov;*.mkv;*.webm;*.avi;*.mp3;*.wav;*.m4a;*.ogg;*.flac)",
                "Tất cả (*.*)",
            ),
        )
        return self._add_convert_paths(paths)

    def paste_convert_files_from_clipboard(self) -> dict[str, Any]:
        paths: list[Path] = []
        try:
            clip = ImageGrab.grabclipboard()
            if isinstance(clip, list):
                for entry in clip:
                    p = Path(str(entry))
                    if p.is_file() and p.suffix.lower() in ALL_SUPPORTED_EXTENSIONS:
                        paths.append(p)
        except Exception:
            pass

        if not paths:
            txt = self.read_clipboard().strip()
            if txt:
                for line in txt.splitlines():
                    cleaned = line.strip().strip('"').strip("'")
                    if not cleaned:
                        continue
                    p = Path(cleaned)
                    if p.is_file() and p.suffix.lower() in ALL_SUPPORTED_EXTENSIONS:
                        paths.append(p)

        if not paths:
            return {
                "ok": False,
                "error": "Chưa có file nào được copy. Bấm Ctrl + C trên file rồi dán lại.",
            }
        return self._add_convert_paths(paths)

    def set_convert_target_all(self, target_fmt: str) -> bool:
        fmt = (target_fmt or "").strip().lower()
        changed = False
        with self._conv_lock:
            for it in self._conv_items:
                if it.status in ("converting",):
                    continue
                valid_ids = {t["id"] for t in TARGET_FORMATS_BY_CATEGORY.get(it.category, [])}
                if fmt in valid_ids:
                    it.target_format = fmt
                    if it.status in ("done", "error", "cancelled"):
                        it.status = "pending"
                        it.progress = 0.0
                        it.error_message = ""
                    changed = True
        if changed:
            self._emit_convert_sync()
        return changed

    def set_convert_target_item(self, item_id: str, target_fmt: str) -> bool:
        fmt = (target_fmt or "").strip().lower()
        with self._conv_lock:
            it = self._conv_by_id.get(item_id)
            if not it or it.status == "converting":
                return False
            valid_ids = {t["id"] for t in TARGET_FORMATS_BY_CATEGORY.get(it.category, [])}
            if fmt not in valid_ids:
                return False
            it.target_format = fmt
            if it.status in ("done", "error", "cancelled"):
                it.status = "pending"
                it.progress = 0.0
                it.error_message = ""
        self._emit_convert_sync()
        return True

    def remove_convert_item(self, item_id: str) -> bool:
        with self._conv_lock:
            it = self._conv_by_id.get(item_id)
            if not it or it.status == "converting":
                return False
            self._conv_items.remove(it)
            del self._conv_by_id[item_id]
        self._emit_convert_sync()
        return True

    def clear_convert_done(self) -> int:
        removed = 0
        with self._conv_lock:
            keep = []
            for it in self._conv_items:
                if it.status == "done":
                    del self._conv_by_id[it.id]
                    removed += 1
                else:
                    keep.append(it)
            self._conv_items = keep
        if removed:
            self._emit_convert_sync()
        return removed

    def clear_convert_all(self) -> bool:
        with self._conv_lock:
            if self._conv_running:
                return False
            self._conv_items.clear()
            self._conv_by_id.clear()
        self._emit_convert_sync()
        return True

    def retry_convert_failed(self) -> int:
        cnt = 0
        with self._conv_lock:
            for it in self._conv_items:
                if it.status in ("error", "cancelled"):
                    it.status = "pending"
                    it.progress = 0.0
                    it.error_message = ""
                    cnt += 1
        if cnt:
            self._emit_convert_sync()
        return cnt

    def start_convert_queue(self, opts_dict: dict[str, Any]) -> dict[str, Any]:
        problem = _folder_problem(Path(str((opts_dict or {}).get("output_dir") or self._config.get_nested("converter", "output_dir"))))
        if problem:
            return {"ok": False, "error": problem}
        with self._conv_lock:
            if self._conv_running:
                return {"ok": False, "error": "Đang chuyển đổi, đợi xong đã."}
            pending = [it for it in self._conv_items if it.status == "pending"]
            if not pending:
                return {"ok": False, "error": "Không có file nào đang chờ chuyển đổi."}
            self._conv_running = True
            self._conv_stop.clear()

        self.save_converter_options(opts_dict or {})
        out_dir = str((opts_dict or {}).get("output_dir") or self._config.get_nested("converter", "output_dir"))
        opts = ConvertOptions(
            output_dir=out_dir,
            target_format="",
            page_range=str((opts_dict or {}).get("page_range") or ""),
            dpi=int((opts_dict or {}).get("dpi") or 180),
            pptx_mode=str((opts_dict or {}).get("pptx_mode") or "image"),
            merge_multi=bool((opts_dict or {}).get("merge_multi", False)),
        )

        self._emit_convert_sync()
        self._emit({"type": "status", "text": f"Đang chuyển đổi {len(pending)} file…", "busy": True})

        def _set_proc(proc: Optional[subprocess.Popen]) -> None:
            with self._conv_lock:
                self._conv_proc = proc
            if proc is not None and self._conv_stop.is_set():  # "Dừng" came while ffmpeg was still starting
                _kill_proc_tree(proc)

        def _worker() -> None:
            done_cnt = 0
            err_cnt = 0
            try:
                # Special fast-path: merge multiple pending images into 1 PDF or 1 PPTX if merge_multi is enabled
                if opts.merge_multi and len(pending) >= 2:
                    all_img = all(it.category == "image" for it in pending)
                    first_target = pending[0].target_format
                    if all_img and first_target in ("pdf", "pptx") and all(it.target_format == first_target for it in pending):
                        for it in pending:
                            it.status = "converting"
                            it.progress = 25.0
                        self._emit_convert_sync()
                        try:
                            out_p, note = (
                                merge_images_to_pdf([it.path for it in pending], Path(opts.output_dir))
                                if first_target == "pdf"
                                else merge_images_to_pptx([it.path for it in pending], Path(opts.output_dir))
                            )
                            for it in pending:
                                it.status = "done"
                                it.progress = 100.0
                                it.output_path = str(out_p)
                                it.output_name = out_p.name
                                it.note = note
                            done_cnt = len(pending)
                            self._on_log(f"✔ [Bước 3] Đã gộp {len(pending)} ảnh → {out_p}")
                        except Exception as exc:
                            err_cnt = len(pending)
                            for it in pending:
                                it.status = "error"
                                it.error_message = str(exc)
                            self._on_log(f"✖ [Bước 3] Lỗi gộp ảnh: {exc}")
                        return

                for it in pending:
                    if self._conv_stop.is_set():
                        break
                    if it.id not in self._conv_by_id:  # taken off the list meanwhile
                        continue
                    it.status = "converting"
                    it.progress = 5.0
                    it.error_message = ""
                    it.note = ""
                    self._emit({"type": "convert_item_update", "item": it.to_dict(), "is_converting": True})
                    self._on_log(f"▶ [Bước 3] {it.name} → {it.target_format.upper()}")
                    self._emit({"type": "status", "text": f"Đang chuyển {it.name} sang {it.target_format.upper()}…", "busy": True})
                    try:
                        out_p, note = convert_single_item(
                            it,
                            opts,
                            self._env,
                            self._conv_stop,
                            _set_proc,
                            on_progress=lambda pct, cur=it: self._on_conv_progress(cur, pct),
                        )
                        it.status = "done"
                        it.progress = 100.0
                        it.output_path = str(out_p)
                        it.output_name = out_p.name
                        it.note = note
                        done_cnt += 1
                        self._on_log(f"✔ [Bước 3] Xong: {out_p}" + (f" ({note})" if note else ""))
                    except InterruptedError:
                        it.status = "cancelled"
                        it.progress = 0.0
                        self._on_log(f"■ [Bước 3] Đã dừng: {it.name}")
                    except Exception as exc:
                        it.status = "error"
                        it.progress = 0.0
                        it.error_message = str(exc) if Path(it.path).is_file() else "Không tìm thấy file này nữa."
                        err_cnt += 1
                        self._on_log(f"✖ [Bước 3] Lỗi {it.name}: {exc}")
                    self._emit({"type": "convert_item_update", "item": it.to_dict(), "is_converting": True})
            finally:
                with self._conv_lock:
                    self._conv_proc = None
                    self._conv_running = False
                self._emit_convert_sync()
                if self._conv_stop.is_set():
                    msg = f"Đã dừng, xong được {done_cnt} file."
                    self._emit({"type": "status", "text": msg, "busy": False})
                elif err_cnt > 0:
                    msg = f"Đã chuyển xong {done_cnt} file, {err_cnt} file lỗi."
                    self._emit({"type": "status", "text": msg, "busy": False})
                    self._emit({"type": "toast", "text": msg, "level": "warn"})
                else:
                    msg = f"Đã chuyển xong {done_cnt} file."
                    self._emit({"type": "status", "text": msg, "busy": False})
                    self._emit({"type": "toast", "text": msg, "level": "ok"})

        threading.Thread(target=_worker, daemon=True).start()
        return {"ok": True, "count": len(pending)}

    def _on_conv_progress(self, item: ConvertItem, pct: float) -> None:
        item.progress = max(0.0, min(100.0, pct))
        self._emit({"type": "convert_item_update", "item": item.to_dict(), "is_converting": True})

    def merge_convert_pdfs(self, out_dir_override: str = "", page_range: str = "") -> dict[str, Any]:
        threading.current_thread().name += " (_worker)"  # for _at_work
        with self._conv_lock:
            if self._conv_running:
                return {"ok": False, "error": "Đang chuyển đổi, đợi xong đã."}
            pdfs = [it for it in self._conv_items if it.category == "pdf"]
        if len(pdfs) < 2:
            return {"ok": False, "error": "Cần ít nhất 2 file PDF trong danh sách để gộp."}
        out_dir = Path(out_dir_override or self._config.get_nested("converter", "output_dir"))
        problem = _folder_problem(out_dir)
        if problem:
            return {"ok": False, "error": problem}
        try:
            out_p, note = merge_pdfs([p.path for p in pdfs], out_dir, page_range=page_range)
            self._on_log(f"✔ [Bước 3] Gộp PDF thành công: {out_p} ({note})")
            self._emit({"type": "toast", "text": f"Đã gộp thành {out_p.name} ({note})", "level": "ok"})
            return {"ok": True, "output_path": str(out_p), "output_name": out_p.name, "note": note}
        except Exception as exc:
            self._on_log(f"✖ [Bước 3] Lỗi gộp PDF: {exc}")
            return {"ok": False, "error": str(exc)}

    def stop_convert_queue(self) -> bool:
        self._conv_stop.set()
        with self._conv_lock:
            proc = self._conv_proc
        if proc is not None:
            _kill_proc_tree(proc)
        return True

    # ===== Step 4: Windows Driver Health, Backup/Restore & 1-Click Setup =====

    def step4_scan_hardware(self) -> dict[str, Any]:
        try:
            info = scan_system_hardware()
            self._on_log(
                f"[Bước 4] Đã quét phần cứng: {len(info['gpus'])} GPU, {info['driver_count']} driver, "
                + (f"{info['problem_count']} thiết bị lỗi/thiếu." if info["problems_known"] else "chưa xem được thiết bị nào lỗi.")
            )
            return {"ok": True, "data": info}
        except Exception as exc:
            self._on_log(f"✖ [Bước 4] {'Windows trả lời quá lâu.' if isinstance(exc, subprocess.TimeoutExpired) else exc}")
            return {"ok": False, "error": "Không xem được cấu hình máy. Bấm Dò lại để thử lần nữa."}

    def _driver_folder(self) -> str:
        return str(self._config.get_nested("sys_driver", "backup_dir"))

    def step4_backup_drivers(self, dest_dir: str = "") -> dict[str, Any]:
        target = dest_dir if dest_dir and isinstance(dest_dir, str) else self._driver_folder()
        if not self._care.begin("backup"):
            return {"ok": False, "error": BUSY}

        def _w() -> None:
            self._emit({"type": "sys_task_state", "running": True, "text": f"Đang sao lưu driver vào {target}…"})
            self._emit({"type": "status", "text": "Đang sao lưu driver…", "busy": True})
            res = self._driver_work(lambda: backup_all_drivers(target, log_cb=self._on_log), lambda exc: cannot_write(Path(target), exc))
            self._care.end()
            msg = res.get("message") if res.get("ok") else (res.get("error") or "Không sao lưu được.")
            self._emit({"type": "sys_task_state", "running": False, "text": msg, "ok": res.get("ok"), "path": target})
            self._emit({"type": "status", "text": msg, "busy": False})
            self._emit({"type": "toast", "text": msg, "level": "ok" if res.get("ok") else "err"})

        return self._care.go(threading.Thread(target=_w, daemon=True))

    def _driver_work(self, work: Callable[[], dict[str, Any]], trouble: Callable[[OSError], str]) -> dict[str, Any]:
        """Backup and restore end with an answer whatever happens (drive gone, Windows silent for minutes)."""
        try:
            return work()
        except subprocess.TimeoutExpired:
            self._on_log("✖ [Bước 4] Windows không trả lời.")
            return {"ok": False, "error": "Windows không trả lời. Thử lại sau ít phút."}
        except OSError as exc:
            self._on_log(f"✖ [Bước 4] {exc}")
            return {"ok": False, "error": trouble(exc)}
        except Exception as exc:
            self._on_log(f"✖ [Bước 4] {exc}")
            return {"ok": False, "error": "Không làm được. Xem Nhật ký để biết lý do."}

    def step4_restore_drivers(self) -> dict[str, Any]:
        kept = self._driver_folder()
        folder = "".join(self._ask("FOLDER", directory=kept if Path(kept).exists() else "")[:1])
        if not folder:
            return {"ok": False}
        if not self._care.begin("restore"):
            return {"ok": False, "error": BUSY}

        def _w() -> None:
            self._emit({"type": "sys_task_state", "task": "restore", "running": True, "text": f"Đang cài lại driver từ {folder}…"})
            self._emit({"type": "status", "text": "Đang cài lại driver…", "busy": True})
            def going(done: int, total: int) -> None:
                self._emit({"type": "sys_task_state", "task": "restore", "running": True, "text": f"Đang cài lại driver {done}/{total}…", "percent": round(100 * done / total)})

            out = self._driver_work(
                lambda: restore_drivers_from_folder(folder, log_cb=self._on_log, progress=going, stop=self._care.stopping),
                lambda exc: f"Không đọc được thư mục {folder}. Cắm lại ổ đĩa rồi bấm lại.",
            )
            self._care.forget_installed()
            self._care.end()
            self._care.look("drivers")
            msg = out.get("message") if out.get("ok") else (out.get("error") or "Không cài lại được.")
            self._emit({"type": "sys_task_state", "task": "restore", "running": False, "text": msg, "ok": out.get("ok")})
            self._emit({"type": "status", "text": msg, "busy": False})
            self._emit({"type": "toast", "text": msg, "level": "ok" if out.get("ok") else "err"})

        return self._care.go(threading.Thread(target=_w, daemon=True))

    def step4_look(self, part: str) -> bool:
        """Look again for new drivers ("drivers") or new versions of programs ("apps")."""
        return self._care.look(part)

    def step4_set_auto(self, on: bool) -> bool:
        self._care.set_auto(on)
        return True

    def step4_skip_driver(self, key: str) -> bool:
        self._care.skip(key)
        return True

    def step4_unskip_drivers(self) -> bool:
        self._care.unskip()
        return True

    def step4_install_drivers(self, keys: list[str]) -> dict[str, Any]:
        return self._care.install_drivers(keys, Path(self._driver_folder()))

    def step4_install_apps(self, ids: list[str]) -> dict[str, Any]:
        return self._care.install_apps(ids)

    def step4_stop(self) -> bool:
        self._care.stop()
        return True

    def step4_device_manager(self) -> bool:
        self._care.forget_installed()
        return way_back()

    def step4_open_url(self, url: str) -> bool:
        return open_external_url(url) if str(url).startswith("https://") else False

    # ===== Step 5: Offline Whisper AI Speech-to-Text & Subtitle Generator =====

    def step5_pick_media(self, paths: Optional[list[str]] = None) -> dict[str, Any]:
        paths = paths or self._ask("OPEN", file_types=("Video và âm thanh (*.mp4;*.mov;*.mkv;*.webm;*.mp3;*.wav;*.m4a;*.ogg;*.flac)", "Tất cả (*.*)"))
        if not paths:
            return {"ok": False}
        p = Path(paths[0])
        return {"ok": True, "path": str(p), "name": p.name, "size_bytes": p.stat().st_size}

    def step5_use_last_youtube(self) -> dict[str, Any]:
        last = self._last_download
        if last and Path(last).is_file():
            p = Path(last)
            return {"ok": True, "path": str(p), "name": p.name, "size_bytes": p.stat().st_size}
        return {"ok": False, "error": "Chưa có video nào tải ở Bước 1, hoặc file đã bị chuyển đi."}

    def step5_paste_media(self) -> dict[str, Any]:
        exts = VIDEO_EXTENSIONS | {".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac"}
        candidates: list[Path] = []
        try:
            clip = ImageGrab.grabclipboard()
            if isinstance(clip, list):
                candidates = [Path(str(x)) for x in clip if Path(str(x)).is_file() and Path(str(x)).suffix.lower() in exts]
        except Exception:
            pass
        if not candidates:
            txt = self.read_clipboard().strip()
            for line in txt.splitlines():
                p = Path(line.strip().strip('"').strip("'"))
                if p.is_file() and p.suffix.lower() in exts:
                    candidates.append(p)
        if candidates:
            p = candidates[0]
            return {"ok": True, "path": str(p), "name": p.name, "size_bytes": p.stat().st_size}
        return {"ok": False, "error": "Chưa có file video hay file tiếng nào được copy."}

    def _subtitle_layout(self, media_path: str) -> str:
        """Tall clips (phone, Shorts, TikTok) get shorter subtitle lines than wide ones."""
        if not media_path or not Path(media_path).is_file():
            return "landscape"
        known = (media_path, os.path.getmtime(media_path))
        if self._layout_seen[0] != known:  # looking takes a moment, and every re-cut asks
            self._layout_seen = (known, layout_for(*probe_video_size(media_path, self._env)))
        return self._layout_seen[1]

    def _cut_transcript(self, res: dict[str, Any], src: str, cut_style: str) -> list[dict[str, Any]]:
        """Short cues for a (possibly unfinished) transcript; keeps the sentences for step5_recut."""
        sentences = build_sentences(res.get("segments") or [])
        layout = self._subtitle_layout(src)
        self._whisper_cut = (sentences, layout)
        res["cues"] = cut_original(sentences, cut_style, layout)
        res["txt"] = "\n".join(s.text for s in sentences)
        return res["cues"]

    def step5_recut(self, cut_style: str) -> dict[str, Any]:
        """Cut the last transcript again in another style."""
        sentences, layout = self._whisper_cut
        self._config.set_nested("whisper", "cut_style", normalize_style(cut_style), autosave=True)
        if not sentences:
            return {"ok": False}
        return {"ok": True, "cues": cut_original(sentences, cut_style, layout)}

    def step5_start_transcribe(self, payload: dict[str, Any]) -> dict[str, Any]:
        src = str(payload.get("path") or "")
        if not src or not Path(src).is_file():
            return {"ok": False, "error": "Không thấy file này trong máy nữa. Chọn lại file rồi bấm Bắt đầu."}
        with self._step5_lock:
            if self._whisper_busy:
                return {"ok": False, "error": "Đang bóc băng một file rồi. Đợi xong hoặc bấm Dừng."}
            self._whisper_busy = True

        model = str(payload.get("model") or "small")
        lang = str(payload.get("language") or "auto")
        task = str(payload.get("task") or "transcribe")
        cut_style = normalize_style(payload.get("cut_style"))
        self._config.set_nested("whisper", "model", model, autosave=False)
        self._config.set_nested("whisper", "language", lang, autosave=False)
        self._config.set_nested("whisper", "cut_style", cut_style, autosave=False)
        self._config.set_nested("whisper", "task", task, autosave=True)
        if task == "translate" and "turbo" in model:
            model = "small"
            self._emit({"type": "toast", "text": "Bản Kỹ nhất (Turbo) không biết dịch nên lần này app dùng bản Vừa.", "level": "info"})

        def _w() -> None:
            self._on_log(f"▶ [Bước 5 - Whisper] Bắt đầu bóc băng: {Path(src).name} (model={model}, lang={lang})")
            self._emit({"type": "whisper_state", "running": True, "text": "Đang mở bộ nghe…"})
            self._emit({"type": "status", "text": f"Đang bóc băng {Path(src).name}…", "busy": True})
            try:
                self._env  # waits until the tools are known
                res = self._whisper_runner.run(
                    src,
                    model_name=model,
                    language=lang,
                    task=task,
                    on_event=lambda ev: self._emit(
                        {"type": "whisper_event", "ev": {k: v for k, v in ev.items() if k != "words"}}
                    ),
                )
                cues = self._cut_transcript(res, src, cut_style)
                if res.get("ok"):
                    res["srt"] = segments_to_srt(cues)
                    res["vtt"] = segments_to_vtt(cues)
                    if cues:
                        msg = f"Đã chép xong {len(cues)} phụ đề."
                    else:
                        msg = "Clip này không có lời nói (chỉ có nhạc hoặc tiếng động) nên không có phụ đề nào."
                    self._on_log(f"✔ [Bước 5 - Whisper] {msg}")
                    self._emit({"type": "whisper_done", "ok": True, "result": res, "text": msg})
                    self._emit({"type": "status", "text": msg if cues else "Clip này không có lời nói.", "busy": False})
                    self._emit({"type": "toast", "text": msg, "level": "ok" if cues else "warn"})
                else:
                    err = res.get("error") or "Đã dừng."
                    self._on_log(f"✖ [Bước 5 - Whisper] {err}")
                    self._emit({"type": "whisper_done", "ok": False, "error": err, "result": res})
                    self._emit({"type": "status", "text": err, "busy": False})
                    if not res.get("cancelled"):
                        self._emit({"type": "toast", "text": err, "level": "err"})
            except Exception as exc:
                self._on_log(f"✖ [Bước 5 - Whisper] {exc}")
                self._emit({"type": "whisper_done", "ok": False, "error": str(exc)})
                self._emit({"type": "status", "text": "Bóc băng bị lỗi. Xem Nhật ký để biết lý do.", "busy": False})
            finally:
                self._whisper_busy = False

        threading.Thread(target=_w, daemon=True).start()
        return {"ok": True}

    def step5_stop_transcribe(self) -> bool:
        self._whisper_runner.stop()
        return True

    def step5_stop_embed(self) -> bool:
        """Stop the exports that are being written."""
        self._embed_stop.set()
        with self._step5_lock:
            running = [proc for proc in self._embedding.values() if proc is not None]
        for proc in running:
            _kill_proc_tree(proc)
        return True

    def step5_save_output(self, content: str, ext: str, src_path: str = "", out_dir: str = "") -> dict[str, Any]:
        root = Path(out_dir or self._config.get_nested("whisper", "output_dir"))
        stem = Path(src_path).stem if src_path else "phu_de_ai"
        clean_ext = ext.lstrip(".").lower()
        try:
            dest = save_text(root / output_name(stem, f".{clean_ext}"), content or "")
        except OSError as exc:
            return {"ok": False, "error": cannot_write(root, exc)}
        self._on_log(f"✔ [Bước 5 - Whisper] Đã lưu: {dest}")
        return {"ok": True, "output_path": str(dest), "output_name": dest.name}

    def step5_embed_srt(self, video_path: str, srt_content: str, hardsub: bool = False, out_dir: str = "") -> dict[str, Any]:
        if not video_path or not Path(video_path).is_file():
            return {"ok": False, "error": "Không thấy video này trong máy nữa. Chọn lại video rồi bấm lần nữa."}
        if not (srt_content or "").strip():
            return {"ok": False, "error": "Chưa có phụ đề để ghép."}
        problem = wrong_time_line(srt_content)
        if problem:
            return {"ok": False, "error": problem}
        root = Path(out_dir or self._config.get_nested("whisper", "output_dir"))
        src_p = Path(video_path)
        suffix = "_hardsub.mp4" if hardsub else "_sub.mp4"
        dest_mp4 = free_name(root / output_name(src_p.stem, suffix))
        key = str(dest_mp4)
        with self._step5_lock:
            if key in self._embedding:
                return {"ok": False, "busy": True, "error": f"Đang xuất {dest_mp4.name} rồi, đợi xong đã nhé."}
            if not self._embedding:
                self._embed_stop.clear()
            self._embedding[key] = None
        try:
            srt_file = save_text(root / output_name(src_p.stem, ".srt"), srt_content)
        except OSError as exc:
            self._embedding.pop(key, None)
            return {"ok": False, "error": cannot_write(root, exc)}

        def _set_proc(proc: Optional[subprocess.Popen]) -> None:
            with self._step5_lock:
                self._embedding[key] = proc

        def _say(text: str, pct: float) -> None:
            self._emit({"type": "whisper_embed_state", "progress": round(pct, 1), "text": text})
            self._emit({"type": "status", "text": text, "busy": True})

        def _done(text: str, made: Optional[Path] = None) -> None:
            with self._step5_lock:
                self._embedding.pop(key, None)
                more = bool(self._embedding)
            self._emit({"type": "whisper_embed_done", "ok": made is not None, "output_path": str(made or ""), "text": text, "more": more})
            self._emit({"type": "status", "text": text, "busy": more})
            if made or not self._embed_stop.is_set():  # the user may be on another page by now
                self._emit({"type": "toast", "text": text, "level": "ok" if made else "err"})

        def _w() -> None:
            _say("Đang gắn phụ đề vào video…", -1)
            try:
                if hardsub:
                    out_p = burn_vietsub_video(
                        src_p, srt_file, dest_mp4, self._env,
                        on_progress=lambda pct, _spd: _say(f"Đang ghi phụ đề vào video: {pct:.0f}%", pct),
                        stop_event=self._embed_stop,
                        on_proc=_set_proc,
                    )
                else:
                    out_p = embed_srt_into_video(src_p, srt_file, dest_mp4, self._env, on_proc=_set_proc)
                self._on_log(f"✔ [Bước 5 - Whisper] Đã nhúng phụ đề: {out_p}")
                _done(f"Đã xuất {out_p.name}", out_p)
            except Exception as exc:
                if self._embed_stop.is_set():
                    _done("Đã dừng.")
                else:
                    self._on_log(f"✖ [Bước 5 - Whisper] Lỗi ghép phụ đề: {exc}")
                    _done(str(exc))
            finally:
                with self._step5_lock:
                    self._embedding.pop(key, None)

        threading.Thread(target=_w, daemon=True).start()
        return {"ok": True}

    # ===== Step 6: Media Studio (Cut / Target-MB Compress / Merge / Frames) =====

    def step6_cut_compress(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self._media_worker.is_running:
            return {"ok": False, "error": "Đang làm một video khác, đợi xong hoặc bấm Dừng."}
        src = str(payload.get("path") or "")
        if not src or not Path(src).is_file():
            return {"ok": False, "error": "Không thấy file video này nữa. Bạn chọn lại giúp app."}
        src_p = Path(src)
        out_dir = Path(str(payload.get("output_dir") or self._config.get_nested("media_studio", "output_dir")))
        mode = str(payload.get("mode") or "copy")
        tag = "cut" if mode == "copy" else (f"{int(float(payload.get('target_mb', 10)))}MB" if mode == "target_mb" else "compressed")
        problem = _folder_problem(out_dir)
        if problem:
            return {"ok": False, "error": problem}
        dest = free_name(out_dir / output_name(src_p.stem, f"_{tag}.mp4"))  # the part cut before this one stays

        def _w() -> None:
            self._emit({"type": "media_studio_state", "running": True, "progress": 0, "text": f"Đang xuất {src_p.name}…"})
            self._emit({"type": "status", "text": f"Đang xuất {src_p.name}…", "busy": True})
            try:
                res = self._media_worker.cut_or_compress(
                    src_p,
                    dest,
                    start_sec=float(payload.get("start_sec") or 0.0),
                    end_sec=float(payload.get("end_sec") or 0.0),
                    total_duration=float(payload.get("duration") or 0.0),
                    mode=mode,
                    target_mb=float(payload.get("target_mb") or 10.0),
                    crf=int(payload.get("crf") or 24),
                    max_height=int(payload.get("max_height") or 0),
                    on_progress=lambda pct, spd: self._emit(
                        {"type": "media_studio_state", "running": True, "progress": round(pct, 1), "text": f"Đang xuất: {pct:.0f}%"}
                    ),
                )
                if res.get("ok"):
                    sz = res["size_bytes"] / (1024 * 1024)
                    msg = f"Đã xuất {res['output_name']} ({sz:.1f} MB). {res['note']}".strip()
                    self._on_log(f"✔ [Bước 6] {msg}")
                    self._emit({"type": "media_studio_done", "ok": True, "output_path": res["output_path"], "text": msg})
                    self._emit({"type": "status", "text": msg, "busy": False})
                    self._emit({"type": "toast", "text": msg, "level": "ok"})
                else:
                    msg = res.get("error") or "Đã dừng."
                    self._emit({"type": "media_studio_done", "ok": False, "text": msg})
                    self._emit({"type": "status", "text": msg, "busy": False})
            except Exception as exc:
                self._on_log(f"✖ [Bước 6] Lỗi cắt/nén: {exc}")
                self._emit({"type": "media_studio_done", "ok": False, "text": str(exc)})
                self._emit({"type": "toast", "text": str(exc), "level": "err"})
                self._emit({"type": "status", "text": "Không xuất được video.", "busy": False})

        threading.Thread(target=_w, daemon=True).start()
        return {"ok": True}

    def step6_merge_clips(self, paths: list[str], fast_copy: bool = False, out_dir: str = "") -> dict[str, Any]:
        if self._media_worker.is_running:
            return {"ok": False, "error": "Đang làm một video khác, đợi xong hoặc bấm Dừng."}
        valid = [p for p in (paths or []) if p]
        if len(valid) < 2:
            return {"ok": False, "error": "Cần ít nhất 2 clip để ghép."}
        gone = [Path(p).name for p in valid if not Path(p).is_file()]
        if gone:
            return {"ok": False, "error": f"Không thấy {gone[0]} nữa, có thể đã bị đổi tên. Bỏ clip đó ra rồi chọn lại."}
        root = Path(out_dir or self._config.get_nested("media_studio", "output_dir"))
        problem = _folder_problem(root)
        if problem:
            return {"ok": False, "error": problem}
        dest = free_name(root / f"Ghep_{len(valid)}_clip_{datetime.now().strftime('%H%M%S')}.mp4")

        def _w() -> None:
            self._emit({"type": "media_studio_state", "running": True, "progress": 0, "text": f"Đang ghép {len(valid)} clip…"})
            self._emit({"type": "status", "text": f"Đang ghép {len(valid)} clip…", "busy": True})
            try:
                res = self._media_worker.merge_clips(
                    valid,
                    dest,
                    fast_copy=bool(fast_copy),
                    on_progress=lambda pct, spd: self._emit(
                        {"type": "media_studio_state", "running": True, "progress": round(pct, 1), "text": f"Đang ghép: {pct:.0f}%"}
                    ),
                )
                if res.get("ok"):
                    sz = res["size_bytes"] / (1024 * 1024)
                    msg = f"Đã ghép xong {res['output_name']} ({sz:.1f} MB). {res['note']}".strip()
                    self._on_log(f"✔ [Bước 6] {msg}")
                    self._emit({"type": "media_studio_done", "ok": True, "output_path": res["output_path"], "text": msg})
                    self._emit({"type": "status", "text": msg, "busy": False})
                    self._emit({"type": "toast", "text": msg, "level": "ok"})
                else:
                    msg = res.get("error") or "Đã dừng."
                    self._emit({"type": "media_studio_done", "ok": False, "text": msg})
            except Exception as exc:
                self._on_log(f"✖ [Bước 6] Lỗi ghép clip: {exc}")
                self._emit({"type": "media_studio_done", "ok": False, "text": str(exc)})
                self._emit({"type": "toast", "text": str(exc), "level": "err"})

        threading.Thread(target=_w, daemon=True).start()
        return {"ok": True}

    def step6_extract_frames(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self._media_worker.is_running:
            return {"ok": False, "error": "Đang làm một video khác, đợi xong hoặc bấm Dừng."}
        src = str(payload.get("path") or "")
        if not src or not Path(src).is_file():
            return {"ok": False, "error": "Không thấy file video này nữa. Bạn chọn lại giúp app."}
        src_p = Path(src)
        out_root = Path(str(payload.get("output_dir") or self._config.get_nested("media_studio", "output_dir")))
        fps = float(payload.get("fps") or 0.0)
        problem = _folder_problem(out_root)
        if problem:
            return {"ok": False, "error": problem}
        # Not among the pictures of an earlier run
        target_folder = out_root if fps <= 0 else free_name(out_root / f"{src_p.stem}_frames", folder=True)

        def _w() -> None:
            self._emit({"type": "media_studio_state", "running": True, "progress": 0, "text": "Đang tách ảnh…"})
            self._emit({"type": "status", "text": "Đang tách ảnh…", "busy": True})
            try:
                res = self._media_worker.extract_frames(
                    src_p,
                    target_folder,
                    start_sec=float(payload.get("start_sec") or 0.0),
                    end_sec=float(payload.get("end_sec") or 0.0),
                    total_duration=float(payload.get("duration") or 0.0),
                    fps=fps,
                    img_format=str(payload.get("img_format") or "png"),
                    on_progress=lambda pct, spd: self._emit(
                        {"type": "media_studio_state", "running": True, "progress": round(pct, 1), "text": f"Đang tách ảnh: {pct:.0f}%"}
                    ),
                )
                if res.get("ok"):
                    msg = f"Đã lưu {Path(res['output_path']).name}" if res.get("is_single") else f"Đã tách {res['count']} ảnh."
                    self._on_log(f"✔ [Bước 6] {msg} → {res['output_path']}")
                    self._emit({"type": "media_studio_done", "ok": True, "output_path": res["output_path"], "text": msg})
                    self._emit({"type": "toast", "text": msg, "level": "ok"})
                else:
                    self._emit({"type": "media_studio_done", "ok": False, "text": res.get("error", "Đã dừng.")})
            except Exception as exc:
                self._on_log(f"✖ [Bước 6] Lỗi tách frame: {exc}")
                self._emit({"type": "media_studio_done", "ok": False, "text": str(exc)})
                self._emit({"type": "toast", "text": str(exc), "level": "err"})

        threading.Thread(target=_w, daemon=True).start()
        return {"ok": True}

    def step6_stop(self) -> bool:
        self._media_worker.stop()
        return True

    # ===== Step 7: Image Studio (Offline AI Remove-BG & Batch Resize/Compress) =====

    def step7_rembg_preview(self, payload: dict[str, Any]) -> dict[str, Any]:
        src = str(payload.get("path") or "")
        if not src or not Path(src).is_file():
            return {"ok": False, "error": "Không còn thấy file ảnh này, có thể đã bị xóa hoặc đổi chỗ."}

        def _w() -> None:
            self._emit({"type": "rembg_state", "running": True, "text": "Đang tách nền…"})
            try:
                res = remove_bg_preview_or_save(
                    src,
                    self._env,
                    mode=str(payload.get("mode") or "ai"),
                    tolerance=int(payload.get("tolerance") or 26),
                    feather=float(payload.get("feather") or 0.8),
                    dest_path=None,
                    on_status=lambda t: self._emit({"type": "rembg_state", "running": True, "text": t}),
                )
                self._emit({"type": "rembg_done", "ok": True, "preview_url": res["preview_url"], "saved": False})
            except Exception as exc:
                self._on_log(f"✖ [Bước 7] Lỗi tách nền: {exc}")
                self._emit({"type": "rembg_done", "ok": False, "error": f"Không tách được nền: {picture_problem(exc)}"})

        threading.Thread(target=_w, daemon=True).start()
        return {"ok": True}

    def step7_rembg_save(self, payload: dict[str, Any]) -> dict[str, Any]:
        src = str(payload.get("path") or "")
        if not src or not Path(src).is_file():
            return {"ok": False, "error": "Không còn thấy file ảnh này, có thể đã bị xóa hoặc đổi chỗ."}
        src_p = Path(src)
        out_dir = Path(str(payload.get("output_dir") or self._config.get_nested("image_studio", "output_dir")))
        problem = _folder_problem(out_dir)
        if problem:
            return {"ok": False, "error": problem}
        dest = free_name(out_dir / output_name(src_p.stem, "_nobg.png"))

        def _w() -> None:
            self._emit({"type": "rembg_state", "running": True, "text": f"Đang tách nền và lưu {dest.name}…"})
            try:
                res = remove_bg_preview_or_save(
                    src_p,
                    self._env,
                    mode=str(payload.get("mode") or "ai"),
                    tolerance=int(payload.get("tolerance") or 26),
                    feather=float(payload.get("feather") or 0.8),
                    dest_path=dest,
                    on_status=lambda t: self._emit({"type": "rembg_state", "running": True, "text": t}),
                )
                self._on_log(f"✔ [Bước 7] Đã xuất ảnh tách nền: {res['output_path']}")
                self._emit(
                    {
                        "type": "rembg_done",
                        "ok": True,
                        "preview_url": res["preview_url"],
                        "saved": True,
                        "output_path": res["output_path"],
                        "output_name": res["output_name"],
                    }
                )
            except Exception as exc:
                self._on_log(f"✖ [Bước 7] Lỗi lưu ảnh tách nền: {exc}")
                self._emit({"type": "rembg_done", "ok": False, "error": f"Không tách được nền: {picture_problem(exc)}"})

        threading.Thread(target=_w, daemon=True).start()
        return {"ok": True}

    def step7_rembg_batch(self, paths: list[str], payload: dict[str, Any]) -> dict[str, Any]:
        valid = [p for p in (paths or []) if p and Path(p).is_file()]
        if not valid:
            return {"ok": False, "error": "Không còn thấy các file ảnh này."}
        out_dir = Path(str(payload.get("output_dir") or self._config.get_nested("image_studio", "output_dir")))
        problem = _folder_problem(out_dir)
        if problem:
            return {"ok": False, "error": problem}

        def _w() -> None:
            done_cnt = 0
            err_cnt = 0
            total = len(valid)
            for idx, (p_str, stem) in enumerate(zip(valid, own_stems(valid)), start=1):
                src_p = Path(p_str)
                dest = free_name(out_dir / output_name(stem, "_nobg.png"))
                self._emit({"type": "rembg_state", "running": True, "text": f"Đang tách nền {idx}/{total}: {src_p.name}"})
                try:
                    remove_bg_preview_or_save(
                        src_p,
                        self._env,
                        mode=str(payload.get("mode") or "ai"),
                        tolerance=int(payload.get("tolerance") or 26),
                        feather=float(payload.get("feather") or 0.8),
                        dest_path=dest,
                    )
                    done_cnt += 1
                    self._on_log(f"✔ [Bước 7] ({idx}/{total}) Tách nền xong: {dest.name}")
                except Exception as exc:
                    err_cnt += 1
                    self._on_log(f"✖ [Bước 7] ({idx}/{total}) Lỗi {src_p.name}: {exc}")
            msg = f"Đã tách nền {done_cnt}/{total} ảnh" + (f", {err_cnt} ảnh lỗi. Xem Nhật ký." if err_cnt else ".")
            self._emit({"type": "rembg_done", "ok": err_cnt == 0, "saved": True, "output_path": str(out_dir), "output_name": str(out_dir), "text": msg})

        threading.Thread(target=_w, daemon=True).start()
        return {"ok": True}

    def step7_batch_resize(self, paths: list[str], payload: dict[str, Any]) -> dict[str, Any]:
        threading.current_thread().name += " (_worker)"  # for _at_work
        valid = [p for p in (paths or []) if p and Path(p).is_file()]
        if not valid:
            return {"ok": False, "error": "Vui lòng chọn ít nhất 1 ảnh để đổi kích thước."}
        out_dir = str(payload.get("output_dir") or self._config.get_nested("image_studio", "output_dir"))
        problem = _folder_problem(Path(out_dir))
        if problem:
            return {"ok": False, "error": problem}
        res = batch_resize_images(
            valid,
            out_dir,
            width=int(payload.get("width") or 1280),
            height=int(payload.get("height") or 720),
            fit_mode=str(payload.get("fit_mode") or "cover"),
            out_format=str(payload.get("out_format") or "same"),
            quality=int(payload.get("quality") or 90),
        )
        if res.get("ok"):
            self._on_log(f"✔ [Bước 7] Đã đổi cỡ {res['count']} ảnh, lưu vào {res['output_dir']}")
        return res

    # ===== Step 8: Vietnamese Translator, Auto-Vietsub & Floating Clipboard Translator =====

    def _on_clip_translated(self, item: dict[str, Any]) -> None:
        with self._vietsub_lock:
            self._clip_history.insert(0, item)
            del self._clip_history[40:]
        payload = {"type": "clip_translate_item", "item": item}
        self._emit(payload)
        self._emit_mini(payload)
        snippet = (item.get("translated") or "").replace("\n", " ")[:72]
        self._on_log(f"⚡ [Bước 8 - Dịch nhanh] ({item.get('src_lang', '?').upper()} → {item.get('dst_lang', 'vi').upper()}): {snippet}")

    def step8_get_mini_state(self) -> dict[str, Any]:
        self._mini_ready = True
        with self._vietsub_lock:
            hist = list(self._clip_history)
        return {
            "enabled": self._clip_monitor.enabled,
            "auto_vi_to_en": bool(self._config.get_nested("vietsub", "auto_vi_to_en", True)),
            "history": hist,
        }

    def step8_translate_text(self, text: str, src_lang: str = "auto", dst_lang: str = "vi") -> dict[str, Any]:
        try:
            res = translate_text(text or "", src_lang=src_lang or "auto", dst_lang=dst_lang or "vi")
            return res
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def step8_load_srt_file(self, path: str = "") -> dict[str, Any]:
        chosen = path or next(iter(self._ask("OPEN", file_types=("Phụ đề (*.srt;*.vtt)", "Tất cả (*.*)"))), "")
        if not chosen:
            return {"ok": False}
        p = Path(chosen)
        try:
            segs = parse_srt_or_vtt(read_subtitle_text(p))
            if not segs:
                return {"ok": False, "error": "Không đọc được dòng phụ đề có mốc thời gian trong file này."}
            self._on_log(f"[Bước 8 - Vietsub] Đã nạp phụ đề {p.name} ({len(segs)} câu).")
            return {
                "ok": True,
                "path": str(p),
                "name": p.name,
                "size_bytes": p.stat().st_size,
                "segments": segs,
                "count": len(segs),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def step8_paste_media_or_srt(self) -> dict[str, Any]:
        media_exts = VIDEO_EXTENSIONS | {".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac"}
        sub_exts = {".srt", ".vtt"}
        candidates: list[Path] = []
        try:
            clip = ImageGrab.grabclipboard()
            if isinstance(clip, list):
                for x in clip:
                    p = Path(str(x))
                    if p.is_file() and p.suffix.lower() in (media_exts | sub_exts):
                        candidates.append(p)
        except Exception:
            pass
        if not candidates:
            txt = self.read_clipboard().strip()
            for line in txt.splitlines():
                p = Path(line.strip().strip('"').strip("'"))
                if p.is_file() and p.suffix.lower() in (media_exts | sub_exts):
                    candidates.append(p)
        if not candidates:
            return {"ok": False, "error": "Chưa có video, file tiếng hay file phụ đề nào được copy."}
        p = candidates[0]
        if p.suffix.lower() in sub_exts:
            segs = parse_srt_or_vtt(read_subtitle_text(p))
            if not segs:
                return {"ok": False, "error": f"File {p.name} không có phụ đề hợp lệ."}
            return {"ok": True, "kind": "srt", "path": str(p), "name": p.name, "size_bytes": p.stat().st_size, "segments": segs, "count": len(segs)}
        return {"ok": True, "kind": "media", "path": str(p), "name": p.name, "size_bytes": p.stat().st_size}

    def _begin_vietsub(self) -> bool:
        """Step 8 does one thing at a time."""
        with self._vietsub_lock:
            if self._vietsub_running:
                return False
            self._vietsub_running = True
        self._vietsub_stop.clear()
        return True

    def step8_translate_segments(self, payload: dict[str, Any]) -> dict[str, Any]:
        segments = list(payload.get("segments") or [])
        if not segments:
            return {"ok": False, "error": "Chưa có phụ đề nào để dịch."}
        if not self._begin_vietsub():
            return {"ok": False, "error": STEP8_BUSY}

        src_lang = str(payload.get("src_lang") or "auto")
        dst_lang = str(payload.get("dst_lang") or "vi")
        bilingual_order = str(payload.get("bilingual_order") or "vi_top")
        cut_style = normalize_style(payload.get("cut_style"))
        self._config.set_nested("vietsub", "src_lang", src_lang, autosave=False)
        self._config.set_nested("vietsub", "dst_lang", dst_lang, autosave=False)
        self._config.set_nested("vietsub", "cut_style", cut_style, autosave=False)
        self._config.set_nested("vietsub", "bilingual_order", bilingual_order, autosave=True)

        def _w() -> None:
            try:
                self._on_log(f"▶ [Bước 8 - Vietsub] Bắt đầu dịch phụ đề ({src_lang} → {dst_lang})...")
                self._emit({"type": "vietsub_state", "running": True, "progress": 5, "text": "Đang dịch phụ đề…"})
                self._emit({"type": "status", "text": "Đang dịch phụ đề…", "busy": True})

                layout = self._subtitle_layout(str(payload.get("video_path") or ""))
                res, source = translate_segments(
                    segments,
                    src_lang=src_lang,
                    dst_lang=dst_lang,
                    bilingual_order=bilingual_order,
                    on_progress=lambda pct, msg: self._emit({"type": "vietsub_state", "running": True, "progress": round(pct, 1), "text": msg}),
                    stop_event=self._vietsub_stop,
                    cut_style=cut_style,
                    layout=layout,
                )
                if res.get("ok"):
                    self._vietsub_cut, self._vietsub_shown = (source, layout), [(source, res["vi_srt"])]
                    msg = f"Đã dịch xong {res['sentences']} câu, cắt thành {res['count']} phụ đề ({str(res.get('detected_lang', '')).upper()} → {dst_lang.upper()})!"
                    self._on_log(f"✔ [Bước 8 - Vietsub] {msg}")
                    self._emit({"type": "vietsub_done", "ok": True, "result": res, "text": msg})
                    self._emit({"type": "status", "text": msg, "busy": False})
                    self._emit({"type": "toast", "text": msg, "level": "ok"})
                else:
                    err = res.get("error") or "Dịch phụ đề thất bại."
                    self._emit({"type": "vietsub_done", "ok": False, "error": err})
                    self._emit({"type": "status", "text": err, "busy": False})
            except InterruptedError as exc:
                self._emit({"type": "vietsub_done", "ok": False, "error": str(exc)})
                self._emit({"type": "status", "text": str(exc), "busy": False})
            except Exception as exc:
                self._on_log(f"✖ [Bước 8 - Vietsub] Lỗi dịch phụ đề: {exc}")
                self._emit({"type": "vietsub_done", "ok": False, "error": str(exc)})
                self._emit({"type": "status", "text": "Chưa dịch được phụ đề.", "busy": False})
                self._emit({"type": "toast", "text": str(exc), "level": "err"})
            finally:
                with self._vietsub_lock:
                    self._vietsub_running = False

        threading.Thread(target=_w, daemon=True).start()
        return {"ok": True}

    def step8_auto_vietsub_video(self, payload: dict[str, Any]) -> dict[str, Any]:
        src = str(payload.get("path") or "")
        if not src or not Path(src).is_file():
            return {"ok": False, "error": "Không thấy file này trong máy nữa. Chọn lại file rồi bấm Tạo Vietsub."}
        if not self._begin_vietsub():
            return {"ok": False, "error": STEP8_BUSY}

        model = str(payload.get("whisper_model") or "small")
        src_lang = str(payload.get("src_lang") or "auto")
        dst_lang = str(payload.get("dst_lang") or "vi")
        bilingual_order = str(payload.get("bilingual_order") or "vi_top")
        cut_style = normalize_style(payload.get("cut_style"))
        self._config.set_nested("vietsub", "whisper_model", model, autosave=False)
        self._config.set_nested("vietsub", "src_lang", src_lang, autosave=False)
        self._config.set_nested("vietsub", "dst_lang", dst_lang, autosave=False)
        self._config.set_nested("vietsub", "cut_style", cut_style, autosave=False)
        self._config.set_nested("vietsub", "bilingual_order", bilingual_order, autosave=True)

        # Normalize whisper language code (zh-CN -> zh)
        whisper_lang = "zh" if src_lang.lower().startswith("zh") else src_lang

        def _w() -> None:
            segments: list[dict[str, Any]] = []  # handed back when only the translation fails: no need to listen again
            try:
                self._on_log(f"▶ [Bước 8 - Auto Vietsub] Giai đoạn 1/2: Bóc băng GPU Whisper ({model}) cho {Path(src).name}...")
                self._emit({"type": "vietsub_state", "running": True, "progress": 8, "text": "Đang nghe lời nói trong clip…"})
                self._emit({"type": "status", "text": f"Đang nghe {Path(src).name}…", "busy": True})

                count, length = 0, 0.0

                def _on_whisper_ev(ev: dict[str, Any]) -> None:
                    nonlocal count, length
                    kind = ev.get("event")
                    if kind == "status" and ev.get("text"):
                        self._emit({"type": "vietsub_state", "running": True, "progress": 12, "text": str(ev["text"])})
                    elif kind == "info":
                        length = float(ev.get("duration") or 0.0)
                        self._emit({"type": "vietsub_state", "running": True, "progress": 18, "text": "Đang chép lại lời nói…"})
                    elif kind == "segment":
                        count += 1
                        pct = 20.0 + 35.0 * min(1.0, float(ev.get("end") or 0.0) / max(length, 1.0))
                        self._emit({"type": "vietsub_state", "running": True, "progress": round(pct, 1), "text": f"Đang chép lại lời nói: {count} câu"})

                self._env  # waits until the tools are known
                w_res = self._vietsub_whisper.run(
                    src,
                    model_name=model,
                    language=whisper_lang,
                    task="transcribe",
                    on_event=_on_whisper_ev,
                )
                if self._vietsub_stop.is_set() or not w_res.get("ok"):
                    err = w_res.get("error") or "Đã dừng."
                    self._emit({"type": "vietsub_done", "ok": False, "error": err})
                    self._emit({"type": "status", "text": err, "busy": False})
                    return

                segments = w_res.get("segments") or []
                if not segments:
                    msg = "Clip này không có lời nói (chỉ có nhạc hoặc tiếng động) nên không có gì để dịch. Muốn thêm lời của bạn: bấm Đổi file, chọn Mở phụ đề."
                    self._emit({"type": "vietsub_done", "ok": False, "error": msg})
                    self._emit({"type": "status", "text": "Clip này không có lời nói.", "busy": False})
                    return

                w_lang = (w_res.get("info") or {}).get("language") or src_lang
                w_dev = str((w_res.get("info") or {}).get("device") or "").upper()
                self._on_log(f"✔ [Bước 8 - Auto Vietsub] Xong giai đoạn 1/2: {len(segments)} đoạn ({w_lang} • {w_dev}). Chuyển sang dịch {dst_lang.upper()}...")
                self._emit({"type": "vietsub_state", "running": True, "progress": 58, "text": "Đang dịch…"})
                self._emit({"type": "status", "text": "Đang dịch phụ đề…", "busy": True})

                layout = self._subtitle_layout(src)
                t_res, source = translate_segments(
                    segments,
                    src_lang=w_lang if src_lang == "auto" else src_lang,
                    dst_lang=dst_lang,
                    bilingual_order=bilingual_order,
                    on_progress=lambda pct, txt: self._emit(
                        {"type": "vietsub_state", "running": True, "progress": round(58.0 + pct * 0.42, 1), "text": txt}
                    ),
                    stop_event=self._vietsub_stop,
                    cut_style=cut_style,
                    layout=layout,
                )
                if t_res.get("ok"):
                    self._vietsub_cut, self._vietsub_shown = (source, layout), [(source, t_res["vi_srt"])]
                    t_res["whisper_device"] = w_dev
                    t_res["whisper_lang"] = w_lang
                    msg = f"Đã tạo xong {t_res['count']} phụ đề."
                    self._on_log(f"✔ [Bước 8 - Auto Vietsub] {msg}")
                    self._emit({"type": "vietsub_done", "ok": True, "result": t_res, "text": msg})
                    self._emit({"type": "status", "text": msg, "busy": False})
                    self._emit({"type": "toast", "text": msg, "level": "ok"})
                else:
                    err = t_res.get("error") or "Dịch phụ đề thất bại."
                    self._emit({"type": "vietsub_done", "ok": False, "error": err, "segments": segments})
                    self._emit({"type": "status", "text": err, "busy": False})
            except InterruptedError as exc:
                self._emit({"type": "vietsub_done", "ok": False, "error": str(exc), "segments": segments})
                self._emit({"type": "status", "text": str(exc), "busy": False})
            except Exception as exc:
                self._on_log(f"✖ [Bước 8 - Auto Vietsub] {exc}")
                self._emit({"type": "vietsub_done", "ok": False, "error": str(exc), "segments": segments})
                self._emit({"type": "status", "text": "Chưa tạo được phụ đề.", "busy": False})
                self._emit({"type": "toast", "text": str(exc), "level": "err"})
            finally:
                with self._vietsub_lock:
                    self._vietsub_running = False

        threading.Thread(target=_w, daemon=True).start()
        return {"ok": True}

    def step8_recut(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Cut the current subtitles again (other style / other bilingual order) without re-translating."""
        cut_style = normalize_style(payload.get("cut_style"))
        bilingual_order = str(payload.get("bilingual_order") or "vi_top")
        self._config.set_nested("vietsub", "cut_style", cut_style, autosave=False)
        self._config.set_nested("vietsub", "bilingual_order", bilingual_order, autosave=True)
        source, layout = self._vietsub_cut
        if source is None:
            return {"ok": False, "error": "Chưa có phụ đề để cắt lại."}
        if payload.get("video_path"):
            layout = self._subtitle_layout(str(payload["video_path"]))
            self._vietsub_cut = (source, layout)
        try:
            edited = dict(payload.get("edited") or {})
            problem = wrong_time_line(str(edited["vi_srt"])) if str(edited.get("vi_srt") or "").strip() else ""
            if problem:  # cut like this, two cues would become one
                return {"ok": False, "error": problem}
            tracks = build_tracks(source, cut_style, bilingual_order, layout)
            shown, spoken = tracks["vi_srt"], source
            tracks["corrected"] = False
            corrected = self._corrected_source(str(edited.get("vi_srt") or ""))
            if corrected:  # same cues, other words: they belong into every track
                typed = str(edited.pop("vi_srt"))
                same_cut = _cue_times(typed) <= _cue_times(shown)
                tracks = {**build_tracks(corrected, cut_style, bilingual_order, layout), "orig_srt": tracks["orig_srt"], "corrected": True}
                shown, spoken = tracks["vi_srt"], corrected
                if same_cut:
                    tracks["vi_srt"] = typed  # with the rows as the user wants them
            # The next edits start from what the page shows now
            self._vietsub_shown = [(src, track) for src, track in self._vietsub_shown if track != shown][-20:] + [(spoken, shown)]
            # What the user typed by hand wins over the machine translation
            for key, text in edited.items():
                if key in ("vi_srt", "orig_srt") and str(text).strip():
                    tracks[key] = recut_srt(str(text), cut_style, layout, join_lines=not line_by_line(source))
                elif key in ("bilingual_srt", "vi_txt"):
                    tracks[key] = str(text)
            tracks["count"] = len(parse_srt_or_vtt(tracks["vi_srt"]))
            return tracks
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _corrected_source(self, typed: str) -> Optional[SubtitleSource]:
        """The sentences with what the user typed into the translated track. None if cues were moved."""
        source, _ = self._vietsub_cut
        if source is None or not typed.strip():
            return None
        return next((s for s in (with_edits(base, track, typed) for base, track in reversed(self._vietsub_shown)) if s), None)

    def step8_burn_video(self, payload: dict[str, Any]) -> dict[str, Any]:
        src_p, srt_content = Path(str(payload.get("video_path") or "")), str(payload.get("srt_content") or "")
        problem = (
            "Không thấy video này trong máy nữa. Chọn lại video rồi bấm lần nữa." if not src_p.is_file()
            else "Chưa có phụ đề để ghép." if not srt_content.strip()
            else wrong_time_line(srt_content)
        )
        if problem:
            return {"ok": False, "error": problem}

        mode = str(payload.get("mode") or "hardsub")
        sub_tag = str(payload.get("sub_tag") or "vietsub")
        sub_scale = _sub_scale(payload)
        box_style = bool(payload.get("box_style", True))
        out_dir = Path(str(payload.get("output_dir") or self._config.get_nested("vietsub", "output_dir")))
        self._config.set_nested("vietsub", "sub_scale", sub_scale, autosave=False)
        self._config.set_nested("vietsub", "box_style", box_style, autosave=True)

        if not self._begin_vietsub():
            return {"ok": False, "error": STEP8_BUSY}
        try:
            srt_dest = save_text(out_dir / output_name(src_p.stem, f"_{sub_tag}.srt"), srt_content)
        except OSError as exc:
            self._vietsub_running = False
            return {"ok": False, "error": cannot_write(out_dir, exc)}
        suffix = f"_{sub_tag}_hardsub.mp4" if mode == "hardsub" else f"_{sub_tag}_softsub.mp4"
        dest_mp4 = free_name(out_dir / output_name(src_p.stem, suffix))

        def _set_proc(proc: Optional[subprocess.Popen]) -> None:
            with self._vietsub_lock:
                self._vietsub_proc = proc

        def _w() -> None:
            try:
                lbl_mode = "ghi phụ đề vào video" if mode == "hardsub" else "gắn phụ đề vào video"
                self._on_log(f"▶ [Bước 8 - Xuất Video] Đang {lbl_mode} cho {src_p.name}...")
                self._emit({"type": "vietsub_burn_state", "running": True, "progress": 2, "text": f"Đang {lbl_mode}…"})
                self._emit({"type": "status", "text": f"Đang {lbl_mode}…", "busy": True})

                out_p = burn_vietsub_video(
                    video_path=src_p,
                    srt_path=srt_dest,
                    dest_path=dest_mp4,
                    env=self._env,
                    mode=mode,
                    sub_scale=sub_scale,
                    box_style=box_style,
                    on_progress=lambda pct, spd: self._emit(
                        {
                            "type": "vietsub_burn_state",
                            "running": True,
                            "progress": round(pct, 1),
                            "text": f"Đang {lbl_mode}: {pct:.0f}%{(' · ' + spd) if spd else ''}",
                        }
                    ),
                    stop_event=self._vietsub_stop,
                    on_proc=_set_proc,
                )
                sz = out_p.stat().st_size / (1024 * 1024)
                msg = f"Đã xuất {out_p.name} ({sz:.1f} MB)"
                self._on_log(f"✔ [Bước 8 - Xuất Video] {msg}")
                self._emit({"type": "vietsub_burn_done", "ok": True, "output_path": str(out_p), "text": msg})
                self._emit({"type": "status", "text": msg, "busy": False})
                self._emit({"type": "toast", "text": msg, "level": "ok"})
            except InterruptedError as exc:
                self._emit({"type": "vietsub_burn_done", "ok": False, "text": str(exc)})
                self._emit({"type": "status", "text": str(exc), "busy": False})
            except Exception as exc:
                self._on_log(f"✖ [Bước 8 - Xuất Video] {exc}")
                self._emit({"type": "vietsub_burn_done", "ok": False, "text": str(exc)})
                self._emit({"type": "status", "text": "Chưa xuất được video.", "busy": False})
                self._emit({"type": "toast", "text": str(exc), "level": "err"})
            finally:
                with self._vietsub_lock:
                    self._vietsub_proc = None
                    self._vietsub_running = False

        threading.Thread(target=_w, daemon=True).start()
        return {"ok": True}

    def _dub_lines(self, srt_content: str, edited: bool) -> list[dict[str, Any]]:
        """What the voice reads. The subtitles on screen are cut short and may hold the end of one
        sentence and the start of the next, so the voice gets the sentences behind them."""
        source, _ = self._vietsub_cut
        if source is None or edited:
            corrected = self._corrected_source(srt_content)
            if corrected:
                return speech_lines(corrected.sentences, corrected.texts)
            return speech_lines(build_sentences(parse_srt_or_vtt(srt_content), join_lines=not line_by_line(source), own_cues=True))
        return speech_lines(source.sentences, source.texts)

    def step8_dub_video(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Lồng tiếng AI: read the translated subtitles aloud and mix the voice over the clip."""
        def _reject(msg: str) -> dict[str, Any]:
            return {"ok": False, "error": msg}

        video_path = str(payload.get("video_path") or "")
        if not video_path or not Path(video_path).is_file():
            return _reject("Cần chọn file video gốc để lồng tiếng.")
        edited = bool(payload.get("edited"))
        problem = wrong_time_line(str(payload.get("srt_content") or "")) if edited else ""
        if problem:
            return _reject(problem)
        try:
            segments = self._dub_lines(str(payload.get("srt_content") or ""), edited)
        except Exception as exc:
            return _reject(f"Không đọc được phụ đề để lồng tiếng: {exc}")
        if not segments:
            return _reject("Chưa có phụ đề đã dịch để lồng tiếng.")

        dst_lang = str(payload.get("dst_lang") or "vi")
        voice = str(payload.get("voice") or "female")
        if voice not in ("female", "male", "google"):
            voice = "female"
        try:
            orig_pct = max(0, min(100, int(payload.get("orig_volume", 15))))
        except (TypeError, ValueError):
            orig_pct = 15
        duck = bool(payload.get("duck", True))
        with_sub = bool(payload.get("with_sub", False))
        sub_content = str(payload.get("sub_content") or payload.get("srt_content") or "") if with_sub else ""
        problem = wrong_time_line(sub_content) if with_sub else ""
        if problem:
            return _reject(problem)
        sub_tag = str(payload.get("sub_tag") or "vietsub")
        sub_scale = _sub_scale(payload)
        box_style = bool(payload.get("box_style", True))
        out_dir = Path(str(payload.get("output_dir") or self._config.get_nested("vietsub", "output_dir")))
        self._config.set_nested("vietsub", "sub_scale", sub_scale, autosave=False)
        self._config.set_nested("vietsub", "dub_voice", voice, autosave=False)
        self._config.set_nested("vietsub", "dub_orig_volume", orig_pct, autosave=False)
        self._config.set_nested("vietsub", "dub_duck", duck, autosave=False)
        self._config.set_nested("vietsub", "dub_with_sub", with_sub, autosave=True)

        if not self._begin_vietsub():
            return {"ok": False, "error": STEP8_BUSY}
        src_p = Path(video_path)
        srt_dest: Optional[Path] = None
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            if with_sub:
                srt_dest = save_text(out_dir / output_name(src_p.stem, f"_{sub_tag}.srt"), sub_content)
        except OSError as exc:
            self._vietsub_running = False
            return _reject(cannot_write(out_dir, exc))
        dest_mp4 = free_name(out_dir / output_name(src_p.stem, f"_longtieng_{sub_tag}.mp4" if with_sub else "_longtieng.mp4"))

        def _set_proc(proc: Optional[subprocess.Popen]) -> None:
            with self._vietsub_lock:
                self._vietsub_proc = proc

        def _w() -> None:
            try:
                self._on_log(f"▶ [Bước 8 - Lồng tiếng] Bắt đầu lồng tiếng {len(segments)} dòng phụ đề cho {src_p.name}...")
                self._emit({"type": "vietsub_burn_state", "running": True, "progress": 1, "text": "Đang chuẩn bị lồng tiếng…"})
                self._emit({"type": "status", "text": f"Đang lồng tiếng {src_p.name}…", "busy": True})

                st = dub_video(
                    video_path=src_p,
                    segments=segments,
                    dest_path=dest_mp4,
                    env=self._env,
                    lang=dst_lang,
                    voice_choice=voice,
                    orig_volume=orig_pct / 100.0,
                    duck=duck,
                    subtitle_path=srt_dest,
                    sub_scale=sub_scale,
                    box_style=box_style,
                    on_progress=lambda pct, txt: self._emit(
                        {"type": "vietsub_burn_state", "running": True, "progress": round(pct, 1), "text": txt}
                    ),
                    stop_event=self._vietsub_stop,
                    on_proc=_set_proc,
                )
                made = Path(st["path"])
                sz = made.stat().st_size / (1024 * 1024)
                msg = f"Đã lồng tiếng {st['voiced']} câu bằng giọng {st['voice']}: {made.name} ({sz:.1f} MB)"
                notes: list[str] = []
                if st["fallback"]:
                    why = str(st["fallback_reason"] or "").strip().rstrip(".")
                    notes.append(
                        f"không dùng được giọng {st['requested_voice']} nên đã tự đổi sang {st['voice']}"
                        + (f" ({why})" if why else "")
                    )
                if st["skipped"]:
                    notes.append(f"thiếu {st['skipped']} câu chưa đọc được")
                if st["unsayable"]:
                    notes.append(f"giọng này không đọc được {len(st['unsayable'])} câu (“{st['unsayable'][0][:40]}”)")
                if st["after_end"]:
                    notes.append(f"bỏ {st['after_end']} câu nằm sau khi video hết")
                if st["cut_off"]:
                    notes.append(f"video hết trước nên câu cuối bị cắt {st['cut_off']} giây")
                if st["max_drift"] >= 1.5:
                    notes.append(f"lời thoại dày nên có đoạn đọc trễ tới {st['max_drift']:.1f} giây")
                if notes:
                    msg += ". Lưu ý: " + "; ".join(notes) + "."
                self._on_log(f"✔ [Bước 8 - Lồng tiếng] {msg}")
                self._on_log(
                    f"   ↳ {st['sped_up']}/{st['voiced']} câu phải đọc nhanh hơn bình thường (nhanh nhất ×{st['fastest']}), "
                    f"lệch tối đa {st['max_drift']} giây, âm lượng giọng lồng {st['dub_gain_db']:+.1f} dB."
                )
                self._emit({"type": "vietsub_burn_done", "ok": True, "output_path": str(made), "text": msg})
                self._emit({"type": "status", "text": msg, "busy": False})
                self._emit({"type": "toast", "text": msg, "level": "warn" if notes else "ok"})
            except InterruptedError as exc:
                self._emit({"type": "vietsub_burn_done", "ok": False, "text": str(exc)})
                self._emit({"type": "status", "text": str(exc), "busy": False})
            except Exception as exc:
                self._on_log(f"✖ [Bước 8 - Lồng tiếng] {exc}")
                self._emit({"type": "vietsub_burn_done", "ok": False, "text": str(exc)})
                self._emit({"type": "status", "text": "Chưa lồng tiếng được.", "busy": False})
                self._emit({"type": "toast", "text": str(exc), "level": "err"})
            finally:
                with self._vietsub_lock:
                    self._vietsub_proc = None
                    self._vietsub_running = False

        threading.Thread(target=_w, daemon=True).start()
        return {"ok": True}

    def step8_dub_preview(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Short spoken sample of the chosen voice, as a data: URL the UI can play."""
        lang = str(payload.get("dst_lang") or "vi")
        voice = str(payload.get("voice") or "female")
        cached = self._dub_preview_cache.get((lang, voice))
        if cached is not None:
            return cached
        try:
            res = synthesize_preview(self._env, lang, voice)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        out = {
            "ok": True,
            "data_url": "data:audio/mpeg;base64," + base64.b64encode(res["mp3"]).decode("ascii"),
            "voice": res["voice"],
            "requested_voice": res["requested_voice"],
            "fallback": res["fallback"],
            "fallback_reason": str(res["fallback_reason"] or "").strip().rstrip("."),
        }
        if not res["fallback"]:  # a fallback sample is not cached: the real voice may be back next time
            self._dub_preview_cache[(lang, voice)] = out
        return out

    def step8_stop(self) -> bool:
        self._vietsub_stop.set()
        self._vietsub_whisper.stop()
        with self._vietsub_lock:
            proc = self._vietsub_proc
        if proc is not None:
            _kill_proc_tree(proc)
        return True

    def step8_save_file(
        self,
        content: str,
        ext: str,
        src_path: str = "",
        suffix: str = "_vi",
        out_dir: str = "",
    ) -> dict[str, Any]:
        root = Path(out_dir or self._config.get_nested("vietsub", "output_dir"))
        stem = Path(src_path).stem if src_path else "vietsub"
        clean_ext = ext.lstrip(".").lower()
        try:
            dest = save_text(root / output_name(stem, f"{suffix}.{clean_ext}"), content or "")
        except OSError as exc:
            return {"ok": False, "error": cannot_write(root, exc)}
        self._on_log(f"✔ [Bước 8 - Vietsub] Đã lưu: {dest}")
        return {"ok": True, "output_path": str(dest), "output_name": dest.name}

    def step8_toggle_clip_translate(self, enabled: bool, auto_vi_to_en: bool = True) -> dict[str, Any]:
        self._config.set_nested("vietsub", "auto_vi_to_en", bool(auto_vi_to_en), autosave=True)
        active = self._clip_monitor.set_enabled(bool(enabled), auto_vi_to_en=bool(auto_vi_to_en))
        state_ev = {
            "type": "clip_translate_state",
            "enabled": active,
            "auto_vi_to_en": bool(auto_vi_to_en),
        }
        self._emit(state_ev)
        self._emit_mini(state_ev)
        self._on_log(f"{'⚡ Đã BẬT' if active else '■ Đã TẮT'} Dịch Nhanh Clipboard (Ctrl+C → Tiếng Việt).")
        return {"ok": True, "enabled": active, "auto_vi_to_en": bool(auto_vi_to_en)}

    def step8_clear_clip_history(self) -> bool:
        with self._vietsub_lock:
            self._clip_history.clear()
        ev = {"type": "clip_translate_cleared"}
        self._emit(ev)
        self._emit_mini(ev)
        return True

    def step8_open_mini_window(self) -> dict[str, Any]:
        if self._mini_window is not None:
            try:
                self._mini_window.restore()
                self._mini_window.show()
                return {"ok": True}
            except Exception:
                self._mini_window = None
                self._mini_ready = False

        mini_entry = self._resource_dir / "ui" / "mini_translate.html"
        if not mini_entry.exists():
            return {"ok": False, "error": "Không tìm thấy giao diện cửa sổ nổi."}

        try:
            mood = self._mood()
            mini = webview.create_window(
                "Trùm Cuối: dịch nhanh",
                url=mini_entry.as_uri() + ("#night" if mood == "night" else ""),
                js_api=self,
                width=430,
                height=380,
                min_size=(340, 280),
                on_top=True,
                background_color=BAR[mood],
                text_select=True,
            )
            self._mini_window = mini
            self._mini_ready = False

            def _on_mini_shown() -> None:
                paint_title(mini, mood)
                set_icon(mini, self._resource_dir / "assets" / "app.ico")

            def _on_mini_closed() -> None:
                self._mini_window = None
                self._mini_ready = False

            mini.events.shown += _on_mini_shown
            mini.events.closed += _on_mini_closed
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # ===== Step 8D: Real-Time Live Web Video Vietsub + Frameless Cinema Subtitle Overlay =====

    def _apply_live_overlay_win32(self, opacity: float, clickthrough: bool) -> None:
        if sys.platform != "win32":
            return
        hwnd = self._live_overlay_hwnd
        if not hwnd and self._live_overlay is not None:
            try:
                native = getattr(self._live_overlay, "native", None)
                if native is not None and hasattr(native, "Handle"):
                    hwnd = int(native.Handle.ToInt64())
                    self._live_overlay_hwnd = hwnd
            except Exception:
                hwnd = 0
        if not hwnd:
            return
        try:
            u32 = ctypes.windll.user32
            GWL_EXSTYLE = -20
            WS_EX_LAYERED = 0x00080000
            WS_EX_TRANSPARENT = 0x00000020
            LWA_ALPHA = 0x00000002
            ex = u32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            ex |= WS_EX_LAYERED
            if clickthrough:
                ex |= WS_EX_TRANSPARENT
            else:
                ex &= ~WS_EX_TRANSPARENT
            u32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex)
            alpha = max(115, min(255, int(round(float(opacity) * 255))))
            u32.SetLayeredWindowAttributes(hwnd, 0, alpha, LWA_ALPHA)
            # Windows 11 rounded corners on frameless overlay
            dwmapi = ctypes.windll.dwmapi
            pref = ctypes.c_int(2)  # DWMWCP_ROUND
            dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))
        except Exception:
            pass

    def step8_list_audio_devices(self) -> dict[str, Any]:
        return list_audio_loopback_devices(self._env)

    def step8_get_live_overlay_state(self) -> dict[str, Any]:
        self._live_overlay_ready = True
        with self._vietsub_lock:
            last_sub = self._live_subs[-1] if self._live_subs else None
            prev_sub = self._live_subs[-2] if len(self._live_subs) >= 2 else None
        return {
            "running": self._live_runner.is_running,
            "paused": self._live_runner.is_paused,
            "status": self._live_status_text,
            "bilingual": bool(self._config.get_nested("vietsub", "live_bilingual", True)),
            "font_size": int(self._config.get_nested("vietsub", "live_font_size", 24)),
            "opacity": float(self._config.get_nested("vietsub", "live_opacity", 0.88)),
            "clickthrough": self._live_clickthrough,
            "prev_sub": prev_sub,
            "last_sub": last_sub,
        }

    def step8_open_live_overlay(self) -> dict[str, Any]:
        if self._live_overlay is not None:
            try:
                self._live_overlay.restore()
                self._live_overlay.show()
                return {"ok": True}
            except Exception:
                self._live_overlay = None
                self._live_overlay_ready = False
                self._live_overlay_hwnd = 0

        overlay_entry = self._resource_dir / "ui" / "live_overlay.html"
        if not overlay_entry.exists():
            return {"ok": False, "error": "Không tìm thấy giao diện thanh phụ đề nổi."}

        # At the bottom in the middle, just above the taskbar
        left, _, right, bottom = free_screen()
        bar_w, bar_h = min(940, max(560, right - left - 140)), 142
        pos_x, pos_y = left + (right - left - bar_w) // 2, bottom - bar_h - 24

        try:
            ov = webview.create_window(
                "Trùm Cuối: phụ đề",
                url=overlay_entry.as_uri(),
                js_api=self,
                width=bar_w,
                height=bar_h,
                x=pos_x,
                y=pos_y,
                min_size=(460, 96),
                frameless=True,
                easy_drag=False,
                on_top=True,
                resizable=True,
                background_color=BAR["night"],
                text_select=True,
            )
            self._live_overlay = ov
            self._live_overlay_ready = False
            self._live_overlay_hwnd = 0

            def _on_ov_shown() -> None:
                try:
                    native = getattr(ov, "native", None)
                    if native is not None and hasattr(native, "Handle"):
                        self._live_overlay_hwnd = int(native.Handle.ToInt64())
                except Exception:
                    pass
                op = float(self._config.get_nested("vietsub", "live_opacity", 0.88))
                self._apply_live_overlay_win32(op, self._live_clickthrough)

            def _on_ov_closed() -> None:
                self._live_overlay = None
                self._live_overlay_ready = False
                self._live_overlay_hwnd = 0
                if self._live_runner.is_running:
                    self._live_runner.stop()
                    self._live_status_text = "Đã tắt phụ đề trên web."
                    self._emit({"type": "live_vietsub_state", "running": False, "paused": False, "text": self._live_status_text})
                    self._emit({"type": "status", "text": self._live_status_text, "busy": False})

            ov.events.shown += _on_ov_shown
            ov.events.closed += _on_ov_closed
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def step8_start_live_vietsub(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self._live_runner.is_running:
            self.step8_open_live_overlay()
            return {"ok": True}

        model = str(payload.get("model") or "base")
        src_lang = str(payload.get("src_lang") or "auto")
        dst_lang = str(payload.get("dst_lang") or "vi")
        speed = str(payload.get("speed") or "balanced")
        device_index = int(payload.get("device_index", -1))
        bilingual = bool(payload.get("bilingual", True))
        font_size = int(payload.get("font_size", 24))
        opacity = float(payload.get("opacity", 0.88))

        self._config.set_nested("vietsub", "live_model", model, autosave=False)
        self._config.set_nested("vietsub", "live_src_lang", src_lang, autosave=False)
        self._config.set_nested("vietsub", "live_dst_lang", dst_lang, autosave=False)
        self._config.set_nested("vietsub", "live_speed", speed, autosave=False)
        self._config.set_nested("vietsub", "live_bilingual", bilingual, autosave=False)
        self._config.set_nested("vietsub", "live_font_size", font_size, autosave=False)
        self._config.set_nested("vietsub", "live_opacity", opacity, autosave=True)

        chunk_map = {
            "fast": (0.40, 3.8, 0.42),
            "balanced": (0.55, 4.6, 0.50),
            "accurate": (0.80, 5.6, 0.65),
        }
        update_sec, chunk_sec, silence_sec = chunk_map.get(speed, (0.55, 4.6, 0.50))

        if not (self._env.has_whisper and self._env.has_live_audio):
            return {"ok": False, "error": NO_EARS}
        # Open floating Cinema Subtitle Bar automatically
        if payload.get("open_overlay", True):
            self.step8_open_live_overlay()

        self._live_status_text = "Đang khởi động…"
        self._emit({"type": "live_vietsub_state", "running": True, "paused": False, "text": self._live_status_text})
        self._emit_live_overlay({"type": "live_vietsub_state", "running": True, "paused": False, "text": self._live_status_text})
        self._emit({"type": "status", "text": self._live_status_text, "busy": True})
        self._on_log(f"🔴 [Bước 8 - Live Vietsub] Bắt đầu nghe âm thanh hệ thống (model={model}, {src_lang}→{dst_lang}, speed={speed})...")

        with self._vietsub_lock:  # every session counts from 0: this one goes on after the last line of the one before
            before = max((float(sub["t_end"]) for sub in self._live_subs), default=0.0)

        def _on_ev(ev: dict[str, Any]) -> None:
            kind = ev.get("event")
            if kind == "status":
                self._live_status_text = str(ev.get("text") or "")
                msg = {"type": "live_vietsub_status", "text": self._live_status_text}
                self._emit(msg)
                self._emit_live_overlay(msg)
            elif kind == "ready":
                dev_tag = str(ev.get("device") or "").upper()
                audio_nm = str(ev.get("device_name") or "")
                self._live_status_text = f"Đang nghe {audio_nm}"
                msg = {
                    "type": "live_vietsub_ready",
                    "device": dev_tag,
                    "model": model,
                    "device_name": audio_nm,
                    "text": self._live_status_text,
                }
                self._emit(msg)
                self._emit_live_overlay(msg)
                self._emit({"type": "status", "text": "Phụ đề trên web đang bật", "busy": True})
                self._on_log(f"✔ [Bước 8 - Live Vietsub] Đã sẵn sàng trên {dev_tag} • Nguồn âm: {audio_nm}")
            elif kind == "level":
                lvl = {"type": "live_vietsub_level", "rms": float(ev.get("rms") or 0.0)}
                self._emit(lvl)
                self._emit_live_overlay(lvl)
            elif kind == "paused":
                p = bool(ev.get("paused"))
                msg = {"type": "live_vietsub_paused", "paused": p}
                self._emit(msg)
                self._emit_live_overlay(msg)
            elif kind == "sub":
                # Only commit finalized utterances into SRT history; stream ALL partials live!
                if not ev.get("partial", False):
                    with self._vietsub_lock:
                        self._live_subs.append({**ev, "t_start": float(ev.get("t_start") or 0) + before, "t_end": float(ev.get("t_end") or 0) + before})
                        del self._live_subs[:-20000]
                msg = {"type": "live_vietsub_sub", "sub": ev}
                self._emit(msg)
                self._emit_live_overlay(msg)
            elif kind == "error":
                err = str(ev.get("error") or "Phụ đề trên web bị lỗi.")
                self._on_log(f"✖ [Bước 8 - Live Vietsub] {err}")
                self._emit({"type": "toast", "text": err, "level": "err"})

        def _on_exit(rc: int, err: str) -> None:
            self._live_status_text = err if (rc != 0 and err) else "Đã tắt phụ đề trên web."
            st = {"type": "live_vietsub_state", "running": False, "paused": False, "text": self._live_status_text}
            self._emit(st)
            self._emit_live_overlay(st)
            self._emit({"type": "status", "text": self._live_status_text, "busy": False})
            self._on_log(f"■ [Bước 8 - Live Vietsub] {self._live_status_text}")

        res = self._live_runner.start(
            model=model,
            src_lang=src_lang,
            dst_lang=dst_lang,
            device_index=device_index,
            update_sec=update_sec,
            chunk_sec=chunk_sec,
            silence_sec=silence_sec,
            on_event=_on_ev,
            on_exit=_on_exit,
        )
        if not res.get("ok"):
            self._live_status_text = res.get("error") or "Không bật được phụ đề trên web."
            self._emit({"type": "live_vietsub_state", "running": False, "paused": False, "text": self._live_status_text})
            self._emit_live_overlay({"type": "live_vietsub_state", "running": False, "paused": False, "text": self._live_status_text})
            self._emit({"type": "status", "text": self._live_status_text, "busy": False})
        return res

    def step8_stop_live_vietsub(self, close_overlay: bool = False) -> bool:
        self._live_runner.stop()
        self._live_status_text = "Đã tắt phụ đề trên web."
        st = {"type": "live_vietsub_state", "running": False, "paused": False, "text": self._live_status_text}
        self._emit(st)
        self._emit_live_overlay(st)
        self._emit({"type": "status", "text": self._live_status_text, "busy": False})
        if close_overlay and self._live_overlay is not None:
            ov = self._live_overlay
            self._live_overlay = None
            self._live_overlay_ready = False
            self._live_overlay_hwnd = 0
            try:
                ov.destroy()
            except Exception:
                pass
        return True

    def step8_pause_live_vietsub(self, paused: bool) -> dict[str, Any]:
        cmd = "PAUSE" if paused else "RESUME"
        ok = self._live_runner.send_cmd(cmd)
        msg = {"type": "live_vietsub_paused", "paused": bool(paused)}
        self._emit(msg)
        self._emit_live_overlay(msg)
        return {"ok": ok, "paused": bool(paused)}

    def step8_update_live_style(self, payload: dict[str, Any]) -> dict[str, Any]:
        bilingual = bool(payload.get("bilingual", self._config.get_nested("vietsub", "live_bilingual", True)))
        font_size = max(14, min(40, int(payload.get("font_size", self._config.get_nested("vietsub", "live_font_size", 24)))))
        opacity = max(0.5, min(1.0, float(payload.get("opacity", self._config.get_nested("vietsub", "live_opacity", 0.88)))))
        clickthrough = bool(payload.get("clickthrough", self._live_clickthrough))

        self._live_clickthrough = clickthrough
        self._config.set_nested("vietsub", "live_bilingual", bilingual, autosave=False)
        self._config.set_nested("vietsub", "live_font_size", font_size, autosave=False)
        self._config.set_nested("vietsub", "live_opacity", opacity, autosave=True)
        self._apply_live_overlay_win32(opacity, clickthrough)

        ev = {
            "type": "live_vietsub_style",
            "bilingual": bilingual,
            "font_size": font_size,
            "opacity": opacity,
            "clickthrough": clickthrough,
        }
        self._emit(ev)
        self._emit_live_overlay(ev)
        return {"ok": True, **ev}

    def step8_clear_live_subs(self) -> bool:
        with self._vietsub_lock:
            self._live_subs.clear()
        ev = {"type": "live_vietsub_cleared"}
        self._emit(ev)
        self._emit_live_overlay(ev)
        return True

    def step8_save_live_srt(self, bilingual: bool = False, out_dir: str = "") -> dict[str, Any]:
        with self._vietsub_lock:
            subs = list(self._live_subs)
        if not subs:
            return {"ok": False, "error": "Chưa có câu phụ đề nào để lưu."}
        segs = []
        for idx, s in enumerate(subs, start=1):
            t0 = float(s.get("t_start") or 0.0)
            t1 = float(s.get("t_end") or (t0 + 2.5))
            vi = str(s.get("vi") or "").strip()
            orig = str(s.get("orig") or "").strip()
            txt = f"{vi}\n{orig}" if (bilingual and orig and orig != vi) else (vi or orig)
            segs.append({"index": idx, "start": t0, "end": max(t0 + 0.5, t1), "text": txt})
        srt_text = segments_to_srt(segs)
        root = Path(out_dir or self._config.get_nested("vietsub", "output_dir"))
        tag = "songngu" if bilingual else "vi"
        try:
            dest = save_text(root / f"Vietsub_Live_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{tag}.srt", srt_text)
        except OSError as exc:
            return {"ok": False, "error": cannot_write(root, exc)}
        self._on_log(f"✔ [Bước 8 - Live Vietsub] Đã lưu {len(segs)} câu ra {dest}")
        return {"ok": True, "output_path": str(dest), "output_name": dest.name, "count": len(segs)}

    def _put_extension(self) -> Path:
        """The browser loads the extension from a folder that stays: next to the settings. Not over the source, beside which TrumCuoi.spec lies."""
        folder = self._config.path.with_name("Vietsub_Browser_Extension")
        if not folder.with_name("TrumCuoi.spec").exists():
            with contextlib.suppress(OSError):
                shutil.copytree(self._resource_dir / folder.name, folder, dirs_exist_ok=True)
        return folder

    def step8_open_extension_folder(self) -> dict[str, Any]:
        """Ensure Vietsub_Browser_Extension exists, copy its path to clipboard, and open it."""
        ext_dir = self._put_extension()
        if not ext_dir.exists():
            return {"ok": False, "error": "Không tìm thấy thư mục Vietsub_Browser_Extension."}
        try:
            self.write_clipboard(str(ext_dir))
            os.startfile(str(ext_dir))
            # Also try opening chrome://extensions directly in Chrome so user installs in 3 seconds!
            chrome_candidates = [
                Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe",
                Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Google" / "Chrome" / "Application" / "chrome.exe",
                Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
            ]
            opened_browser = False
            for ch in chrome_candidates:
                if ch.exists():
                    subprocess.Popen([str(ch), "chrome://extensions/"])
                    opened_browser = True
                    break
            return {"ok": True, "path": str(ext_dir), "opened_chrome": opened_browser}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # ===== Step 1 Queue & Download Controls =====

    def tidy_links(self, raw_text: str) -> dict[str, Any]:
        """What was pasted into the box, each clip once. `same` tells how many links were left out."""
        urls = parse_urls_from_text(raw_text or "")
        same = count_links(raw_text or "") - len(urls)
        return {"text": "\n".join(urls) if same else raw_text, "same": same}

    def _is_here(self, item: QueueItem) -> bool:
        """In work, or finished with its file still in the folder of now."""
        if item.status == "done":
            folder = str(self._config.get_nested("youtube", "output_dir"))
            return os.path.isfile(item.output_path) and os.path.normcase(os.path.dirname(item.output_path)) == os.path.normcase(os.path.normpath(folder))
        return item.status not in ("error", "cancelled")

    def _leave_out_same(self, urls: list[str], opts: DownloadOptions) -> tuple[list[str], int, int]:
        """Links whose clip the list has already, as the same kind of file, are not read again: a finished card comes up,
        a failed one makes room for its new try.

        Returns what is left, and how many of the others are done and how many still to come.
        """
        left, done, coming = [], 0, 0
        gone: set[str] = set()
        up: list[QueueItem] = []
        with self._lock:
            for url in urls:
                there = [it for it in self._items if link_key(it.url) == link_key(url) and _same_kind(it.options, opts)]
                if not there or opts.include_playlist and has_playlist_param(url):
                    left.append(url)
                elif all(map(self._is_here, there)):
                    finished = all(it.status == "done" for it in there)
                    done, coming = done + finished, coming + (not finished)
                    up += there if finished else []
                else:
                    left.append(url)
                    gone |= {it.id for it in there if it.status in ("error", "cancelled")}
            self._from_before -= gone | {it.id for it in up}
            self._items = [it for it in self._items if it.id not in gone and it not in up]
            at = next((n for n, it in enumerate(self._items) if it.id in self._from_before), len(self._items))
            self._items[at:at] = up
            for one in gone:
                del self._items_by_id[one]
        if gone or up:
            self._emit_queue_sync()
        return left, done, coming

    def enqueue_urls(self, raw_text: str, opts_dict: dict[str, Any], auto_start: bool = True) -> dict[str, Any]:
        if not (self._env.has_yt_dlp and self._env.has_ffmpeg):  # yt-dlp needs ffmpeg to put picture and sound together
            return {"ok": False, "error": NO_FFMPEG if self._env.has_yt_dlp else NO_DOWNLOADER}

        urls = parse_urls_from_text(raw_text or "")
        if not urls:
            return {"ok": False, "error": "Trong ô không có link nào. Copy link rồi dán lại."}

        self.save_youtube_options(opts_dict or {})
        out_dir = str((opts_dict or {}).get("output_dir") or self._config.get_nested("youtube", "output_dir"))
        opts = DownloadOptions(
            output_dir=out_dir,
            quality=str((opts_dict or {}).get("quality", "1080p")),
            subtitle_mode=str((opts_dict or {}).get("subtitle_mode", "none")),
            embed_subs=bool((opts_dict or {}).get("embed_subs", False)),
            prefer_original_audio=bool((opts_dict or {}).get("prefer_original_audio", True)),
            include_playlist=bool((opts_dict or {}).get("include_playlist", False)),
        )

        urls, done, coming = self._leave_out_same(urls, opts)
        if done or coming:
            text = " ".join(filter(None, (f"{done} link đã tải rồi, file còn trong máy." if done else "", f"{coming} link đang có trong danh sách rồi." if coming else "")))
            self._on_log(f"✓ {text}")
            self._emit({"type": "toast", "text": text, "level": "ok"})
        if not urls:
            if auto_start:
                self.start_downloads()  # it may have been set aside for later
            return {"ok": True, "count": 0}

        cards = [QueueItem(url=url, options=opts, status="reading") for url in urls]
        with self._lock:
            self._probing_count += 1
            pc = self._probing_count
            stops = self._stop_count
        self._put_in_list(cards, None)

        self._emit(
            {
                "type": "probe_state",
                "probing_count": pc,
                "message": "Đang đọc link…" if len(urls) == 1 else f"Đang đọc {len(urls)} link…",
            }
        )
        self._emit({"type": "status", "text": "Đang đọc link…", "busy": True})

        threading.Thread(
            target=self._probe_thread,
            args=([(it.url, opts, it) for it in cards], bool(auto_start), stops),
            daemon=True,
        ).start()
        return {"ok": True, "count": len(urls)}

    def _probe_thread(self, links: list[tuple[str, DownloadOptions, Optional[QueueItem]]], auto_start: bool, stops: int) -> None:
        """Read links one by one. The third value is the card that a second try belongs to."""
        added: list[QueueItem] = []
        failed = 0
        known: dict[tuple[str, int], QueueItem] = {}  # a post is read once for all of its cards
        refused: dict[str, Exception] = {}
        blocked: Optional[YouTubeBlocked] = None
        same = 0
        with self._lock:
            self._on_the_way += auto_start

        def halted() -> bool:
            return auto_start and stops != self._stop_count

        for n, (url, opts, card) in enumerate(links, 1):
            if halted():
                break
            part = card.part if card else 0
            if n > 1:
                self._emit({"type": "probe_state", "probing_count": self._probing_count, "message": f"Đang đọc link {n}/{len(links)}…"})
            try:
                if url in refused:
                    raise refused[url]
                if blocked and is_youtube_url(url):
                    raise blocked
                if (url, part) in known:
                    found = [known.pop((url, part))]
                    found[0].options = opts  # not those of the card for which it was read
                else:
                    if is_youtube_url(url):
                        youtube_turns.wait(lambda: not self._ui_ready or halted())
                        if halted():
                            break
                    found = probe_url(url, self._env, opts, log_cb=self._on_log)
                    if part:
                        known |= {(url, it.part): it for it in found}
                        found = [known.pop((url, part), found[0])]
                put = self._put_in_list(found, card)
                if put is not None:
                    added += put
                    same += len(found) - len(put)
                    if auto_start and put and not halted():
                        self.start_downloads()  # the first ones need not wait for the last link
            except Exception as exc:
                if not self._ui_ready:  # the app is being closed: the card stays as it is, "Thử lại" reads it next time
                    return
                refused[url] = exc
                blocked = exc if isinstance(exc, YouTubeBlocked) else blocked
                self._on_log(f"✖ Không thể đọc link {url}: {exc}")
                # Keep the link in the list with the reason, a message at the edge of the window is gone too soon
                failed += len(self._put_in_list([QueueItem(url=url, options=opts, part=part, status="error", error_message=str(exc))], card) or ())

        with self._lock:
            self._probing_count = max(0, self._probing_count - 1)
            pc = self._probing_count
            self._on_the_way -= auto_start
            stopped = halted()
            if stopped:  # "Thử lại" reads the rest
                for _, _, card in links:
                    if card and card.status == "reading":
                        card.status = "cancelled"

        self._emit({"type": "probe_state", "probing_count": pc})
        if stopped:
            self._emit_queue_sync()
            if not pc and not self._worker.is_running:
                self._emit({"type": "status", "text": "Đã dừng tải.", "busy": False})
            return
        if added:
            text = f"Đã thêm {_how_many(added)} vào danh sách." + (f" {same} cái có trong danh sách rồi." if same else "")
            self._on_log(f"✓ {text}")
            self._emit({"type": "toast", "text": f"{text} {failed} link bị lỗi, xem lý do trong danh sách." if failed else text, "level": "warn" if failed else "ok"})
            if auto_start and (self.start_downloads() or self._worker.is_running):
                return
        elif failed:
            self._emit({"type": "toast", "text": "Không đọc được link, lý do ghi trong danh sách.", "level": "err"})
            text = "Không đọc được link vừa nhập."
        elif same:
            text = f"{same} link đang có trong danh sách rồi."
            self._emit({"type": "toast", "text": text, "level": "ok"})
        elif pc or self._worker.is_running:  # the card was taken out of the list meanwhile, and something else goes on
            return
        else:
            text = "Sẵn sàng"
        self._emit({"type": "status", "text": text, "busy": self._worker.is_running})

    def _put_in_list(self, items: list[QueueItem], card: Optional[QueueItem]) -> Optional[list[QueueItem]]:
        """Add what was read, in the place of `card` if there is one, and return it: None if that was removed meanwhile.

        A short link shows only now which clip it leads to. If the list has that already it is left out, and a card of it that had failed goes.
        """
        with self._lock:
            at = next((n for n, it in enumerate(self._items) if it.id in self._from_before), len(self._items))
            if card is not None:
                if self._items_by_id.pop(card.id, None) is None:
                    return None
                at = self._items.index(card)
                del self._items[at]
            twins = {it.id: [old for old in self._items if it.video_id and _same_clip(old, it)] for it in items}
            items = [it for it in items if not any(map(self._is_here, twins[it.id]))]
            for old in {old.id: old for it in items for old in twins[it.id] if old.status in ("error", "cancelled")}.values():
                at -= self._items.index(old) < at
                self._items.remove(old)
                del self._items_by_id[old.id]
                self._from_before.discard(old.id)
            self._items[at:at] = items
            self._items_by_id.update((it.id, it) for it in items)
        self._emit_queue_sync()
        return items

    def _get_next_pending(self) -> Optional[QueueItem]:
        with self._lock:
            for item in self._items:
                if item.status == "pending":
                    self._this_run.add(item.id)
                    return item
        return None

    def start_downloads(self) -> bool:
        if not self._env.has_yt_dlp or self._worker.is_running:
            return False
        if self._get_next_pending() is None:
            return False
        with self._lock:
            self._this_run.clear()
        started = self._worker.start(self._get_next_pending, lambda: self._on_the_way > 0)
        if started:
            self._emit_queue_sync()
            self._emit({"type": "status", "text": "Đang tải…", "busy": True})
        return started

    def stop_downloads(self) -> bool:
        with self._lock:
            self._stop_count += 1
        if not self._worker.is_running:
            return False
        self._on_log("■ Đang dừng tiến trình tải...")
        self._emit({"type": "status", "text": "Đang dừng…", "busy": False})
        self._worker.stop()
        return True

    def _try_again(self, wanted: Callable[[QueueItem], bool]) -> int:
        """'Thử lại': download the cards again, or read the link again if that had failed already."""
        folder = self._config.get_nested("youtube", "output_dir")
        with self._lock:
            cards = [it for it in self._items if wanted(it)]
            for it in cards:
                if "thư mục lưu" in it.error_message:  # that folder was the reason: take the one shown in the window now
                    it.options = replace(it.options, output_dir=folder)
                it.status = "pending" if it.title else "reading"
                it.progress = 0.0
                it.speed = ""
                it.eta = ""
                it.error_message = ""
            unread = [(it.url, it.options, it) for it in cards if it.status == "reading"]
            self._probing_count += bool(unread)
            pc = self._probing_count
            stops = self._stop_count
        if cards:
            self._emit_queue_sync()
        if unread:
            self._emit({"type": "probe_state", "probing_count": pc, "message": f"Đang đọc lại {len(unread)} link…"})
            threading.Thread(target=self._probe_thread, args=(unread, True, stops), daemon=True).start()
        if len(unread) < len(cards):
            self.start_downloads()
        return len(cards)

    def retry_failed(self) -> int:
        count = self._try_again(lambda it: it.status in ("error", "cancelled"))
        if count > 0:
            self._on_log(f"↺ Thử lại {count} mục lỗi/dừng.")
        return count

    def retry_item(self, item_id: str) -> bool:
        return self._try_again(lambda it: it.id == item_id and it.status not in ("downloading", "processing", "reading")) > 0

    def remove_item(self, item_id: str) -> bool:
        with self._lock:
            it = self._items_by_id.get(item_id)
            if not it or it.status in ("downloading", "processing"):
                return False
            self._items.remove(it)
            del self._items_by_id[item_id]
        self._emit_queue_sync()
        return True

    def clear_items(self, kind: str) -> None:
        """Take cards out of the list, the files stay. kind: done | error | pending."""
        gone = {"done": ("done",), "error": ("error", "cancelled"), "pending": ("pending",)}[kind]
        with self._lock:
            self._items = [it for it in self._items if it.status not in gone]
            self._items_by_id = {it.id: it for it in self._items}
        self._emit_queue_sync()

    # ===== Worker Callbacks =====

    def _on_item_update(self, item: QueueItem) -> None:
        now = time.monotonic()
        if item.status == "downloading":
            last = self._last_progress_emit.get(item.id, 0.0)
            if (now - last) < 0.12 and item.progress < 99.5:
                return
            self._last_progress_emit[item.id] = now
        self._emit(
            {
                "type": "item_update",
                "item": item.to_dict(),
                "is_downloading": self._worker.is_running,
            }
        )

    def _on_log(self, text: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self._emit({"type": "log", "ts": ts, "text": text})

    def _on_item_done(self, item: QueueItem) -> None:
        if item.output_path and item.options.quality != PICTURE:  # "Video vừa tải ở Bước 1" in the other steps
            self._last_download = item.output_path
        self._save_list()

    def _on_all_finished(self) -> None:
        self._emit_queue_sync()
        if not self._worker.was_stopped and self.start_downloads():  # a clip came in at the very last moment
            return
        with self._lock:
            ran = [x for x in self._items if x.id in self._this_run]
        done, bad = ([x for x in ran if x.status == status] for status in ("done", "error"))

        if self._worker.was_stopped:
            msg = "Đã dừng tải."
            self._emit({"type": "status", "text": msg, "busy": False})
        elif bad:
            msg = f"Tải xong {_how_many(done)}, {_how_many(bad)} bị lỗi." if done else f"Không tải được {_how_many(bad)}, lý do ghi trong danh sách."
            self._emit({"type": "status", "text": msg, "busy": False})
            self._emit({"type": "toast", "text": msg, "level": "warn"})
        elif done:
            msg = f"Đã tải xong {_how_many(done)}."
            self._emit({"type": "status", "text": msg, "busy": False})
            self._emit({"type": "toast", "text": msg, "level": "ok"})
        else:
            self._emit({"type": "status", "text": "Sẵn sàng", "busy": False})

    # ===== Clean Shutdown =====

    def shutdown(self) -> None:
        self._tools_known.set()  # whoever waits for the tools would keep the program from ending
        self._ui_ready = False
        self._mini_ready = False
        self._live_overlay_ready = False
        self._clip_monitor.stop()
        self._live_runner.stop()
        self._video_batch_stop.set()
        self._conv_stop.set()
        self._stop_more()
        self._care.shutdown()
        self._vietsub_stop.set()
        self._worker.stop()
        stop_looking()
        self._video_worker.stop()
        self._whisper_runner.stop()
        self._vietsub_whisper.stop()
        self._media_worker.stop()
        with self._conv_lock:
            proc = self._conv_proc
        if proc is not None:
            _kill_proc_tree(proc)
        with self._vietsub_lock:
            vproc = self._vietsub_proc
        if vproc is not None:
            _kill_proc_tree(vproc)
        self._embed_stop.set()
        with self._step5_lock:
            embedding = [proc for proc in self._embedding.values() if proc is not None]
        for proc in embedding:
            _kill_proc_tree(proc)
        for sub_win_attr in ("_mini_window", "_live_overlay"):
            sub_win = getattr(self, sub_win_attr, None)
            setattr(self, sub_win_attr, None)
            if sub_win is not None:
                try:
                    sub_win.destroy()
                except Exception:
                    pass
        shutil.rmtree(Path(tempfile.gettempdir()) / "tienich_clipboard", ignore_errors=True)  # pictures that were pasted into step 2
        self._config.save()
        if self._items:
            self._save_list()
