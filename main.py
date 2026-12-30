"""Trùm Cuối (Native Windows Desktop App via EdgeWebView2).

Supports running both as a Python script and as a single-file PyInstaller EXE.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import ssl
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

IS_FROZEN = bool(getattr(sys, "frozen", False))
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
APP_DIR = Path(sys.executable).resolve().parent if IS_FROZEN else Path(__file__).resolve().parent

if str(RESOURCE_DIR) not in sys.path:
    sys.path.insert(0, str(RESOURCE_DIR))

import truststore
import webview

# Windows itself checks the certificates of web pages: Python knows only those that this PC has met before
ssl._create_default_https_context = lambda: truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
from core.api import DesktopApi
from core.config import AppConfig
from core.self_update import give_sign, put_back
from core.window_look import BAR, free_screen, paint_title, set_icon

WINDOW_TITLE = "Trùm Cuối"


def _resolve_config_path() -> Path:
    """Keep config.json next to the EXE when writable, else under %LOCALAPPDATA%."""
    preferred = APP_DIR / "config.json"
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        probe = APP_DIR / ".write_check.tmp"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        text = preferred.read_text(encoding="utf-8", errors="replace") if preferred.exists() else ""
        if text.strip("\0 \r\n\t") and not re.search(r'"youtube"\s*:\s*\{', text):  # an empty one is ours, damaged by a power cut
            raise FileExistsError("this one belongs to another program")  # TrumCuoi.exe may lie among the downloads
        return preferred
    except Exception:
        fallback_dir = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "TienIchTongHop"  # its name in the first versions: the settings and models lie there
        fallback_dir.mkdir(parents=True, exist_ok=True)
        return fallback_dir / "config.json"


def _can_show_pages() -> bool:
    """The app is a page in Microsoft's WebView2. Windows 11 has it; on a Windows 10 that lacks it say so, instead of showing an empty window."""
    from webview.platforms.winforms import is_chromium

    if not is_chromium:
        text = "Máy này thiếu WebView2 của Microsoft nên Trùm Cuối chưa mở được.\n\nBấm OK để tải về từ trang của Microsoft (miễn phí). Cài xong thì mở lại Trùm Cuối."
        if ctypes.windll.user32.MessageBoxW(None, text, WINDOW_TITLE, 0x41) == 1:  # OK and Cancel, with the sign for information
            os.startfile("https://go.microsoft.com/fwlink/p/?LinkId=2124703")
    return is_chromium


def _take_over(pid: int) -> None:
    """This is the new version after an update. The one before it is still open: ask its window to close, and wait until it has saved everything."""
    kernel32, user32 = ctypes.WinDLL("kernel32"), ctypes.windll.user32
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    process = kernel32.OpenProcess(0x100000, False, pid)  # only to wait for it

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def close(hwnd: int, _: int) -> bool:
        owner, title = wintypes.DWORD(), ctypes.create_unicode_buffer(50)
        user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(owner))
        user32.GetWindowTextW(wintypes.HWND(hwnd), title, 50)
        if owner.value == pid and title.value == WINDOW_TITLE:
            user32.PostMessageW(wintypes.HWND(hwnd), 0x10, 0, 0)  # WM_CLOSE
        return True

    if process:
        give_sign(pid)
        user32.EnumWindows(close, 0)
        kernel32.WaitForSingleObject(process, 30_000)


def _already_open() -> bool:
    """A second window would write its older list and settings over those of the first: bring that one to the front instead."""
    kernel32, user32 = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.windll.user32
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    for _ in range(60):
        mutex = kernel32.CreateMutexW(None, False, "TrumCuoi")  # held until the app ends
        if ctypes.get_last_error() != 183:  # ERROR_ALREADY_EXISTS
            return False
        kernel32.CloseHandle(mutex)
        hwnd = user32.FindWindowW(None, WINDOW_TITLE)
        if hwnd:
            user32.ShowWindow(hwnd, 9)  # also when it is minimised
            user32.SetForegroundWindow(hwnd)
            break
        time.sleep(0.25)  # the first one is still closing, or its window is just coming up
    return True


def main() -> None:
    given = dict(arg.split("=", 1) for arg in sys.argv[1:] if "=" in arg)
    after = int(given.get("--after", 0))  # the process of the version before this one
    if after:
        DesktopApi(config=AppConfig(_resolve_config_path()))  # a trial with the settings of this PC. If it fails, that version is still there and goes on
        _take_over(after)
    if "--self-test" not in sys.argv and _already_open() or not _can_show_pages():
        return
    try:
        _open_window(given)
    except Exception:
        if after:
            put_back(Path(sys.executable))
        raise


def _open_window(given: dict[str, str]) -> None:
    self_test_flag, self_test_out = "--self-test" in sys.argv, given.get("--self-test-out", "").strip()
    config = AppConfig(_resolve_config_path())
    api = DesktopApi(config=config)
    threading.Thread(target=api.recheck_env, daemon=True).start()  # takes some seconds, the window comes first
    api._update.updated = "--after" in given
    if "--failed" in given:
        api._update.refuse(given["--failed"])

    ui_entry = RESOURCE_DIR / "ui" / "index.html"
    icon_path = RESOURCE_DIR / "assets" / "app.ico"
    mood = api._mood()
    left, top, right, bottom = free_screen()
    width, height = min(1240, right - left), min(800, bottom - top)  # the main buttons stand at the very bottom: they must not lie under the taskbar

    window = webview.create_window(
        WINDOW_TITLE,
        url=ui_entry.as_uri() + ("#night" if mood == "night" else ""),
        js_api=api,
        width=width,
        height=height,
        x=left + (right - left - width) // 2,  # else it stands where Windows likes, and its foot may hang below the screen
        y=top + (bottom - top - height) // 2,
        min_size=(min(980, width), min(650, height)),
        background_color=BAR[mood],
        text_select=True,
        hidden=self_test_flag,
    )
    api.attach_window(window)

    def _on_shown() -> None:
        paint_title(window, mood)
        set_icon(window, icon_path)

    def _on_closing() -> bool:
        if not api._update.may_close():
            return False
        api.shutdown()
        return True

    window.events.shown += _on_shown
    window.events.closing += _on_closing

    if self_test_flag:
        def _run_self_test() -> None:
            time.sleep(0.7)
            result = {
                "frozen": IS_FROZEN,
                "resource_dir": str(RESOURCE_DIR),
                "ui_exists": ui_entry.exists(),
                "icon_exists": icon_path.exists(),
                "env": api._env.to_dict(),
                "dom_ok": False,
            }
            try:
                raw = window.evaluate_js(
                    "JSON.stringify({title: document.querySelector('#page-step1_youtube h1')?.textContent || '', "
                    "step2Title: document.querySelector('#page-step2_ai_cleaner h1')?.textContent || '', "
                    "step3Title: document.querySelector('#page-step3_converter h1')?.textContent || '', "
                    "navItems: document.querySelectorAll('#sidebarNav .nav-item').length, "
                    "tiles: document.querySelectorAll('#homeTiles .tile').length, "
                    "toys: document.querySelectorAll('.toy').length, "
                    "drawings: [...document.querySelectorAll('use')].filter((u) => !document.querySelector(u.getAttribute('href'))).length, "
                    "voices: document.querySelectorAll('#raVoices .choice').length, "
                    "yt: document.querySelector('#envYtDlp .env-val')?.textContent || '', "
                    "ff: document.querySelector('#envFfmpeg .env-val')?.textContent || '', "
                    "js: document.querySelector('#envJs .env-val')?.textContent || '', "
                    "styled: getComputedStyle(document.querySelector('#page-home .hero')).display})"
                )
                result["dom"] = json.loads(raw) if raw else {}
                # Verify Step 2 live text cleaner + Step 3 docx/pptx/pymupdf/pdf2docx templates inside frozen EXE
                text_check = api.clean_ai_text_api("Test\u200b AI\u202f—\u201cOK\u201d h\u0435llo", {"strip_markdown": True})
                result["step2_text_ok"] = (
                    text_check["cleaned_text"] == 'Test AI - "OK" hello'
                    and text_check["stats"]["invisible"] == 1
                    and text_check["stats"]["spaces"] == 1
                    and text_check["stats"]["homoglyphs"] == 1
                )
                import pymupdf as _fitz
                from docx import Document as _Doc
                from pptx import Presentation as _Prs
                from tools.file_converter_engine import word_maker as _word_maker

                _d = _Doc()
                _d.add_paragraph("Tiếng Việt OK")
                _p = _Prs()
                _p.slides.add_slide(_p.slide_layouts[6])
                _pdf = _fitz.open()
                _pdf.new_page()
                _pdf.close()
                result["step3_engines_ok"] = bool(_word_maker())
                from tools.vietsub_engine import parse_srt_or_vtt as _parse_srt

                _segs = _parse_srt("1\n00:00:00,000 --> 00:00:02,500\nHello world\n")
                result["step8_vietsub_ok"] = (
                    len(_segs) == 1
                    and _segs[0]["text"] == "Hello world"
                    and (RESOURCE_DIR / "ui" / "mini_translate.html").exists()
                    and (RESOURCE_DIR / "ui" / "live_overlay.html").exists()
                    and (RESOURCE_DIR / "tools" / "live_vietsub_worker.py").exists()
                    and (RESOURCE_DIR / "Vietsub_Browser_Extension" / "manifest.json").exists()
                )
                # Step 8 AI voice-over: worker bundled, sentence builder works, UI controls present
                from tools.dub_engine import build_units as _dub_units, voice_choices as _dub_voices

                _units = _dub_units([
                    {"start": 0.0, "end": 1.0, "text": "Xin chào các bạn,"},
                    {"start": 1.1, "end": 2.0, "text": "hôm nay trời đẹp."},
                    {"start": 2.0, "end": 3.0, "text": "[Nhạc]"},
                ])
                _dub_dom = window.evaluate_js(
                    "JSON.stringify({btn: !!document.getElementById('btnVsDub'), "
                    "voices: document.querySelectorAll('#selVsDubVoice option').length})"
                )
                _dub_dom = json.loads(_dub_dom) if _dub_dom else {}
                result["step8_dub_ok"] = (
                    (RESOURCE_DIR / "tools" / "dub_tts_cli.py").exists()
                    and len(_units) == 1
                    and _units[0]["text"] == "Xin chào các bạn, hôm nay trời đẹp."
                    and len(_dub_voices().get("vi", [])) == 3
                    and bool(_dub_dom.get("btn"))
                    and _dub_dom.get("voices") == 3
                )
                # YouTube-style subtitles: sentence cutter, word list, letter widths from arial.ttf, box per row
                import tempfile as _tempfile
                from tools.subtitle_cutter import build_sentences as _sentences, cut_original as _cut
                from tools.subtitle_style import measure as _measure, write_ass as _write_ass

                _said = "Môi trường làm việc của chúng tôi rất tốt để bạn tin rằng mọi người sẽ làm đúng công việc của mình."
                _words = [[i * 0.3, i * 0.3 + 0.28, f" {w}"] for i, w in enumerate(_said.split())]
                _cues = _cut(_sentences([{"start": 0.0, "end": 7.0, "text": _said, "words": _words}]))
                _ass = _write_ass(_cues, Path(_tempfile.gettempdir()) / "tienich_selftest.ass", 1920, 1080)
                _drawn = _ass.read_text(encoding="utf-8")
                _ass.unlink(missing_ok=True)
                _rows = [row for cue in _cues for row in cue["text"].split("\n")]
                result["subtitle_cut_ok"] = (
                    len(_cues) >= 2
                    and max(map(len, _rows)) <= 40
                    and " ".join(_rows) == _said
                    and _drawn.count("Dialogue:") == len(_rows)
                    and 0.99 < _measure("Xin chào các bạn", 100.0) / 767.2 < 1.01
                )
                # Step 1: the extra page reader is bundled and yt-dlp takes it (an address where nobody answers)
                import subprocess as _subprocess
                from core.env_check import CREATE_NO_WINDOW as _NO_WINDOW
                from tools.youtube_engine import _page_reader

                result["step1_sites_ok"] = not api._env.yt_dlp_path or "[trang]" in _subprocess.run(
                    [api._env.yt_dlp_path, "--simulate", *_page_reader("http://127.0.0.1:9/clip")],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, creationflags=_NO_WINDOW,
                ).stderr
                # Steps 9 to 13: their pages are filled, names are tidied, a folder and the RAM are read
                from tools.disk_room_engine import DiskRoom as _DiskRoom
                from tools.ram_engine import RamRoom as _RamRoom
                from tools.rename_engine import RenameOptions as _RenameOptions, new_names as _new_names

                _room = _DiskRoom(str(RESOURCE_DIR / "ui"))
                _room.scan(lambda *_: None, threading.Event())
                result["steps9_13_ok"] = (
                    result["dom"].get("voices") == 3
                    and _room.root.files > 10
                    and any(program["ram"] > 0 for program in _RamRoom().look()["apps"])
                    and api.ram_tweaks()[0]["id"] == "compression"
                    and _new_names([r"C:\17K views · 9 reactions ｜ Mẹo hay [1234567890123].mp4"], _RenameOptions()) == ["Mẹo hay.mp4"]
                )
                result["dom_ok"] = (
                    bool(result["dom"].get("title"))
                    and result["dom"].get("navItems") == 14
                    and result["dom"].get("tiles") == 13
                    and result["dom"].get("toys") > 10
                    and result["dom"].get("drawings") == 0  # none that is not there
                    and result["dom"].get("styled") == "flex"
                    and result["step1_sites_ok"]
                    and result["step2_text_ok"]
                    and result["step3_engines_ok"]
                    and result["step8_vietsub_ok"]
                    and result["step8_dub_ok"]
                    and result["subtitle_cut_ok"]
                    and result["steps9_13_ok"]
                )
            except Exception as exc:
                result["error"] = str(exc)
            if self_test_out:
                Path(self_test_out).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            window.destroy()

        window.events.loaded += _run_self_test

    webview.start(gui="edgechromium", debug=False)


if __name__ == "__main__":
    main()
