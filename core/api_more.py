"""What the page can call for the home page and for Steps 9 to 13: short videos, text to speech, sound, new file names, room on the drives and in RAM."""

from __future__ import annotations

import base64
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import fields, replace
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import webview
from PIL import Image, ImageGrab
from webview.dom import _dnd_state

from core.config import DEFAULT_CONFIG
from core.env_check import CREATE_NO_WINDOW, NO_EARS, NO_FFMPEG
from core.system_care import BUSY
from core.window_look import paint_title
from tools.disk_room_engine import DiskRoom, is_system_folder
from tools.export_file import cannot_write, free_name, output_name, own_stems
from tools.file_converter_engine import ALL_SUPPORTED_EXTENSIONS
from tools.pc_cleanup import _size, clean_junk, list_drives, scan_junk
from tools import ram_settings
from tools.pc_check import look_at_disks, look_at_machine, measure
from tools.ram_engine import RamRoom, icon_of, totals
from tools.read_aloud_engine import read_aloud, script_of
from tools.rename_engine import RenameOptions, new_names, rename
from tools.short_video_engine import ShortOptions, caption_cues, make_short, preview_short, with_corrections
from tools.sound_engine import SOUND_TYPES, SoundOptions, facts, improve, preview, result_kind
from tools.subtitle_cutter import Sentence, build_sentences
from tools.video_cleaner_engine import VIDEO_EXTENSIONS, _kill_proc_tree, inspect_video_metadata
from tools.vietsub_engine import translate_segments
from tools.whisper_engine import WhisperRunner


_KINDS = {  # what a file is for the page, which knows the steps that can take it. The first that fits counts
    "image": {".png", ".jpg", ".jpeg", ".webp", ".bmp"},
    "video": VIDEO_EXTENSIONS,
    "sound": SOUND_TYPES & ALL_SUPPORTED_EXTENSIONS,
    "rare_sound": SOUND_TYPES,  # rare: not for the converter
    "text": {".txt", ".md"},
    "subtitle": {".srt"},
    "rare_subtitle": {".vtt"},
    "data": {".csv", ".json"},
    "convert": ALL_SUPPORTED_EXTENSIONS,  # only for the converter: PDF, Word, TIFF...
}


def file_facts(path: str) -> dict[str, str]:
    kind = "folder" if os.path.isdir(path) else next((name for name, types in _KINDS.items() if Path(path).suffix.lower() in types), "other")
    return {"path": path, "name": Path(path).name or path, "kind": kind}


def from_page(kind: type, values: dict[str, Any]) -> Any:
    """The options of an engine from what the page sent: only names it knows, in the type of their default."""
    known = {f.name: type(f.default) for f in fields(kind)}
    return kind(**{name: known[name](value) for name, value in values.items() if name in known and value is not None})


def _seldom(tell: Callable[[str, float], None]) -> Callable[[str, float], None]:
    """Fast disks report thousands of times a second: the page hears it only now and then."""
    last = [0.0]

    def now_and_then(what: str, share: float) -> None:
        if time.monotonic() - last[0] > 0.15:
            last[0] = time.monotonic()
            tell(what, share)

    return now_and_then


class Job:
    """Work in the background: tells the page how far it is, and can be stopped."""

    def __init__(self, emit: Callable[[dict[str, Any]], None], step: int) -> None:
        self._emit, self._step = emit, step
        self.stop = threading.Event()
        self.proc: Optional[subprocess.Popen] = None
        self.runner: Optional[WhisperRunner] = None

    def tell(self, percent: Optional[float], text: str) -> None:
        """percent None: it cannot be said how far it is."""
        self._emit({"type": "step_job", "step": self._step, "running": True, "progress": percent, "text": text})

    def part(self, begin: float, end: float) -> Callable[[float, str], None]:
        """tell() for something that is only a part of the work."""
        return lambda percent, text: self.tell(begin + (end - begin) * max(0.0, min(100.0, percent)) / 100, text)

    def on_proc(self, proc: Optional[subprocess.Popen]) -> None:
        self.proc = proc
        if proc is not None and self.stop.is_set():
            _kill_proc_tree(proc)

    def cancel(self) -> None:
        self.stop.set()
        if self.runner is not None:
            self.runner.stop()
        if self.proc is not None:
            _kill_proc_tree(self.proc)


class MoreSteps:
    """The part of DesktopApi for these steps; that class brings _env, _config, _window, _lock, _care, _emit and _on_log."""

    def _init_more(self) -> None:
        self._jobs: dict[int, Job] = {}
        self._heard: tuple[Any, list[Sentence], Optional[list[str]]] = (None, [], None)  # Step 9: the words of the clip
        self._renamed: list[tuple[str, str]] = []  # Step 12: the last run, to undo it
        self._room: Optional[DiskRoom] = None  # Step 13: the drive or folder that was looked at last
        self._ram = RamRoom()
        self._ram.programs()  # a first look, so that the page knows at once what has stood idle since
        self._closing = threading.Event()
        _dnd_state["num_listeners"] = 1  # else pywebview does not note the paths of dropped files

    def _run_job(self, step: int, text: str, work: Callable[[Job], dict[str, Any]]) -> dict[str, Any]:
        """Do the work of a step in the background, one at a time. work returns what the page gets at the end."""
        with self._lock:
            if step in self._jobs:
                return {"ok": False, "error": "Đang làm dở việc trước, đợi xong hoặc bấm Dừng."}
            job = self._jobs[step] = Job(self._emit, step)

        def run() -> None:
            job.tell(0, text)
            try:
                end = {"ok": True, **work(job)}
            except Exception as exc:
                stopped = job.stop.is_set() or isinstance(exc, InterruptedError)
                end = {"ok": False, "text": "Đã dừng." if stopped else str(exc)}
            with self._lock:
                del self._jobs[step]
            self._on_log(f"{'✔' if end['ok'] else '✖'} [Bước {step}] {end['text']}")
            self._emit({"type": "step_job", "step": step, "running": False, **end})

        threading.Thread(target=run, daemon=True).start()
        return {"ok": True}

    def step_stop(self, step: int) -> bool:
        with self._lock:
            job = self._jobs.get(int(step))
        if job is not None:
            job.cancel()
        return job is not None

    def _stop_more(self) -> None:
        self._closing.set()
        for step in list(self._jobs):
            self.step_stop(step)

    # ===== Home page =====

    def _mood(self) -> str:
        return "night" if self._config.get_nested("look", "mood") == "night" else "day"

    def set_look(self, mood: str, colour: str) -> bool:
        """Day or night, and the colour of the open page: the title bar goes on in it."""
        if mood not in ("day", "night") or not re.fullmatch(r"#[0-9a-f]{6}", colour):
            return False
        if mood != self._mood():
            self._config.set_nested("look", "mood", mood)
            self._emit_mini({"type": "look", "mood": mood})
            if self._mini_window is not None:
                paint_title(self._mini_window, mood)
        if self._window is not None:
            paint_title(self._window, mood, colour)
        return True

    def files_dropped(self) -> list[dict[str, str]]:
        """The files that were dropped on the window. The page has just handed them to pywebview, which notes their paths."""
        paths, _dnd_state["paths"] = [path for _, path in _dnd_state["paths"]], []
        return [file_facts(os.path.normpath(path)) for path in paths if os.path.exists(path)]

    def home_pick(self) -> list[dict[str, str]]:
        return [file_facts(path) for path in self._ask("OPEN", allow_multiple=True, file_types=("Tất cả file (*.*)",))]

    def home_paste(self) -> dict[str, Any]:
        """What was copied: files, a picture (it becomes a file), or text."""
        try:
            clip = ImageGrab.grabclipboard()
        except Exception:
            clip = None  # another program is using the clipboard
        text = self.read_clipboard().strip()
        if isinstance(clip, Image.Image) and not text:  # Excel puts a picture of the cells beside their text
            return {"files": [file_facts(info["path"]) for info in self.paste_image_from_clipboard().get("files", [])], "text": ""}
        names = [str(name) for name in clip] if isinstance(clip, list) else [line.strip().strip("\"'") for line in text.splitlines()[:200]]
        return {"files": [file_facts(os.path.normpath(name)) for name in names if os.path.isabs(name) and os.path.exists(name)], "text": text}

    def pc_state(self) -> dict[str, Any]:
        """How full the RAM and the drive of Windows are."""
        ram, drive = totals(), os.environ.get("SystemDrive", "C:")
        room = shutil.disk_usage(drive + "\\")
        return {"ram": ram["used"] / ram["total"], "free": room.free, "total": room.total, "drive": drive.rstrip(":")}

    # ===== Files, folders, settings =====

    def _ask(self, kind: str, **options: Any) -> list[str]:
        """The dialog of Windows for files (OPEN) or a folder (FOLDER). [] = cancelled."""
        if self._window is None:
            return []
        dialog = getattr(getattr(webview, "FileDialog", None), kind, {"OPEN": 10, "FOLDER": 20}[kind])
        return [os.path.normpath(str(path)) for path in self._window.create_file_dialog(dialog, **options) or ()]

    def choose_folder(self, section: str) -> str:
        """Another folder for what a step makes; it is remembered."""
        key = "backup_dir" if section == "sys_driver" else "output_dir"
        now = str(self._config.get_nested(section, key, ""))
        chosen = self._ask("FOLDER", directory=now if Path(now).is_dir() else "")
        if not chosen:
            return ""
        self._config.set_nested(section, key, chosen[0])
        if section == "youtube":  # it counts for the clips that wait, too
            with self._lock:
                for item in self._items:
                    if item.status == "pending":
                        item.options = replace(item.options, output_dir=chosen[0])
            self._save_list()
        return chosen[0]

    def _copied_files(self, kinds: Iterable[str] = ()) -> list[str]:
        """Files copied in Explorer, or their paths copied as text."""
        try:
            clip = ImageGrab.grabclipboard()
        except Exception:
            clip = None  # another program is using the clipboard
        names = clip if isinstance(clip, list) else self.read_clipboard().splitlines()
        paths = (str(name).strip().strip("\"'") for name in names)
        return [p for p in paths if os.path.isfile(p) and (not kinds or Path(p).suffix.lower() in kinds)]

    def save_step_options(self, section: str, values: dict[str, Any]) -> bool:
        """Remember the settings of a step. Only names that core/config.py knows, in their own type."""
        known = DEFAULT_CONFIG.get(section) or {}
        for name, value in values.items():
            if name in known and name != "output_dir":
                self._config.set_nested(section, name, type(known[name])(value), autosave=False)
        self._config.save()
        return True

    def _out_dir(self, section: str) -> Path:
        folder = Path(str(self._config.get_nested(section, "output_dir")))
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise RuntimeError(cannot_write(folder, exc)) from exc
        return folder

    # ===== Step 9: short videos =====

    def short_preview(self, path: str, at: float, options: dict[str, Any], words: bool, lines: list[str]) -> dict[str, Any]:
        """One picture of the new video. lines: what is said, as the page shows it; [] = not known yet."""
        try:
            opts = from_page(ShortOptions, options)
            known = lines and self._heard[0] and self._heard[0][0] == str(Path(path))
            return {"ok": True, "picture": preview_short(self._env, path, float(at), opts, bool(words), self._cues(lines) if known else None)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _listen(self, job: Job, src: Path, opts: ShortOptions, length: float, words: str, model: str, until: float) -> bool:
        """What is said in the chosen part, kept in _heard. False if nobody speaks. until: percent of the job when done."""
        key = (str(src), src.stat().st_mtime, opts.start, length, words, model)
        if self._heard[0] == key:
            return bool(self._heard[1])
        with tempfile.TemporaryDirectory(prefix="videongan_", ignore_cleanup_errors=True) as work:
            sound = Path(work) / "loi.wav"
            cut = subprocess.run(
                [self._env.ffmpeg_path, "-v", "error", "-ss", f"{opts.start:.3f}", "-t", f"{length:.3f}", "-i", str(src),
                 "-map", "0:a:0", "-af", "aresample=16000:async=1:first_pts=0", "-ac", "1", str(sound)],
                capture_output=True, creationflags=CREATE_NO_WINDOW,
            )
            heard: dict[str, Any] = {"ok": True, "segments": []}
            if cut.returncode == 0:
                job.runner = WhisperRunner(env=self._env)
                tell = job.part(0, until * 0.8)

                def on_event(event: dict[str, Any]) -> None:
                    if event.get("event") == "status":
                        tell(5, str(event.get("text") or ""))
                    elif event.get("event") == "segment":
                        tell(10 + 90 * float(event.get("end") or 0) / max(1.0, length), "Đang chép lại lời nói")

                heard = job.runner.run(sound, model_name=model, on_event=on_event)
        if job.stop.is_set():
            raise InterruptedError
        if not heard.get("ok"):
            raise RuntimeError(heard.get("error") or "Không nghe được lời nói trong clip.")
        sentences, texts = build_sentences(heard["segments"]), None
        if sentences and words == "vi":
            result, source = translate_segments(
                heard["segments"], (heard.get("info") or {}).get("language") or "auto", "vi",
                on_progress=job.part(until * 0.8, until), stop_event=job.stop,
            )
            if source is None or not result.get("ok"):
                raise RuntimeError(result.get("error") or "Chưa dịch được lời nói. Kiểm tra lại mạng rồi thử lại.")
            sentences, texts = source.sentences, list(source.texts)
        self._heard = (key, sentences, texts)
        return bool(sentences)

    def _said(self) -> list[dict[str, Any]]:
        _, sentences, texts = self._heard
        return [{"at": s.start, "text": text} for s, text in zip(sentences, texts or [s.text for s in sentences])]

    def _cues(self, lines: list[str]) -> list[dict[str, Any]]:
        """The words for the picture, with the corrections of the user."""
        _, sentences, texts = self._heard
        shown = lines if len(lines) == len(sentences) else texts
        return caption_cues(sentences if shown is None else with_corrections(sentences, shown))

    def short_start(self, path: str, options: dict[str, Any], words: str, model: str, lines: list[str], only_listen: bool) -> dict[str, Any]:
        """Make the video, or only write down what is said. words: off | same | vi; lines: the words as the user corrected them."""
        src = Path(path)
        if not src.is_file():
            return {"ok": False, "error": "Không thấy file video này nữa. Bạn chọn lại giúp app."}
        if words != "off" and not self._env.has_whisper:
            return {"ok": False, "error": f"{NO_EARS} Hoặc chọn Không ở mục Chữ chạy theo lời nói."}

        def work(job: Job) -> dict[str, Any]:
            opts = from_page(ShortOptions, options)
            total = float(inspect_video_metadata(src, self._env).get("duration") or 0.0)
            end = min(opts.end or total, total or opts.end)
            length = (end if end > opts.start else total) - opts.start
            if length < 0.5:
                raise RuntimeError("Đoạn đã chọn ngắn quá. Bạn chọn lại điểm đầu và điểm cuối.")
            spoken = words != "off" and self._listen(job, src, opts, length, words, model, 100.0 if only_listen else 50.0)
            silent = " Clip không có lời nói nên không có chữ chạy." if words != "off" and not spoken else ""
            if only_listen:
                return {"text": silent.strip() or f"Đã chép xong {len(self._heard[1])} câu. Bạn xem và sửa chữ sai trước khi xuất.", "lines": self._said()}
            cues = self._cues(lines) if spoken else []
            dest = free_name(self._out_dir("short_video") / output_name(src.stem, "_short.mp4"))
            made = make_short(self._env, src, dest, opts, length, cues, job.part(50.0 if spoken else 0.0, 100.0), job.stop, job.on_proc)
            gone = f", bỏ {made['cut_seconds']:.0f} giây im lặng" if made["cut_seconds"] >= 1 else ""
            result = {"file": made["path"], "text": f"Đã xuất {Path(made['path']).name}: {made['seconds']:.0f} giây{gone}.{silent}"}
            return {**result, "lines": self._said()} if spoken and not lines else result

        return self._run_job(9, "Đang nghe lời nói…" if words != "off" else "Đang dựng video…", work)

    # ===== Step 10: text to speech =====

    def voice_preview(self, text: str, options: dict[str, Any]) -> dict[str, Any]:
        """The first sentences, read aloud."""
        try:
            start = script_of(text, "female")[:1]
            sample = text.strip()[:400].rsplit("\n", 1)[0] if start and len(start[0]["text"]) < 40 else start[0]["text"] if start else "Xin chào, đây là giọng đọc của mình."
            with tempfile.TemporaryDirectory(prefix="docchu_", ignore_cleanup_errors=True) as work:
                made = read_aloud(self._env, sample, Path(work) / "thu.mp3", **self._voice_args(options))
                sound = base64.b64encode(Path(made["path"]).read_bytes()).decode("ascii")
            return {"ok": True, "sound": f"data:audio/mpeg;base64,{sound}", "note": made["note"]}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    @staticmethod
    def _voice_args(options: dict[str, Any]) -> dict[str, Any]:
        return {
            "lang": str(options.get("lang") or "vi"), "voice": str(options.get("voice") or "female"),
            "speed": max(0.5, min(2.0, float(options.get("speed") or 1.0))), "pitch": max(-50, min(50, int(options.get("pitch") or 0))),
        }

    def voice_start(self, text: str, options: dict[str, Any], name: str) -> dict[str, Any]:
        """name: of the file the text came from, or empty."""
        script = script_of(text, "female")
        if not script:
            return {"ok": False, "error": "Chưa có chữ nào để đọc."}

        def work(job: Job) -> dict[str, Any]:
            stem = Path(name).stem if name else " ".join(script[0]["text"].split()[:9])
            stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", stem).strip(" .,!") or "giong_noi"
            dest = free_name(self._out_dir("read_aloud") / output_name(stem, ".wav" if options.get("format") == "wav" else ".mp3"))
            made = read_aloud(
                self._env, text, dest, **self._voice_args(options), subtitles=bool(options.get("subtitles")),
                on_progress=job.tell, stop_event=job.stop, on_proc=job.on_proc,
            )
            minutes, seconds = divmod(round(made["seconds"]), 60)
            lost = f" {made['lost']} đoạn không đọc được." if made["lost"] else ""
            return {"file": made["path"], "text": f"Đã tạo {Path(made['path']).name}, dài {minutes}:{seconds:02d}.{lost} {made['note']}".strip()}

        return self._run_job(10, "Đang chuẩn bị giọng đọc…", work)

    # ===== Step 11: sound =====

    def sound_files(self, how: str, paths: Optional[list[str]] = None) -> dict[str, Any]:
        """how: pick | paste | last (from Step 1) | music (one file, for underneath). paths: files that were dropped."""
        kinds = SOUND_TYPES if how == "music" else SOUND_TYPES | VIDEO_EXTENSIONS
        if not self._env.has_ffmpeg:
            return {"ok": False, "error": NO_FFMPEG}
        if paths:
            pass
        elif how == "paste":
            paths = self._copied_files(kinds)
            if not paths:
                return {"ok": False, "error": "Chưa có file video hay file tiếng nào được copy."}
        elif how == "last":
            paths = [self._last_download] if os.path.isfile(self._last_download or "") else []
            if not paths:
                return {"ok": False, "error": "Chưa có video nào tải ở Bước 1, hoặc file đã bị chuyển đi."}
        else:
            pattern = ";".join(f"*{kind}" for kind in sorted(kinds))
            label = "File nhạc" if how == "music" else "Video và âm thanh"
            paths = self._ask("OPEN", allow_multiple=how != "music", file_types=(f"{label} ({pattern})", "Tất cả file (*.*)"))

        def look(path: str) -> dict[str, Any]:
            try:
                seconds, has_sound = facts(self._env, Path(path))
                return {"path": path, "name": Path(path).name, "size": os.path.getsize(path), "seconds": seconds, "has_sound": has_sound}
            except Exception:
                return {"name": Path(path).name}

        with ThreadPoolExecutor(max_workers=4) as pool:
            files = list(pool.map(look, paths))
        unread = [f["name"] for f in files if "path" not in f]
        return {"ok": True, "files": [f for f in files if "path" in f], "error": f"Không đọc được {', '.join(unread)}." if unread else ""}

    def sound_preview(self, path: str, at: float, options: dict[str, Any]) -> dict[str, Any]:
        try:
            return {"ok": True, **preview(self._env, Path(path), float(at), from_page(SoundOptions, options))}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def sound_start(self, paths: list[str], options: dict[str, Any]) -> dict[str, Any]:
        opts = from_page(SoundOptions, options)
        if opts.music and not os.path.isfile(opts.music):
            return {"ok": False, "error": "Không thấy file nhạc nền nữa. Bạn chọn lại giúp app."}

        def work(job: Job) -> dict[str, Any]:
            folder, made, faults = self._out_dir("sound"), [], 0
            for i, (path, stem) in enumerate(zip(paths, own_stems(paths))):
                src, share = Path(path), 100 / len(paths)
                tell = job.part(i * share, (i + 1) * share)
                self._emit({"type": "sound_row", "path": path, "state": "running", "text": "Đang làm"})
                try:
                    dest = free_name(folder / output_name(stem, f"_sound{result_kind(src, opts)[0]}"))
                    done = improve(self._env, src, dest, opts, lambda p, text: tell(p, f"{src.name}: {text}"), job.stop, job.on_proc)
                    made.append(done["path"])
                    self._emit({"type": "sound_row", "path": path, "state": "done", "text": done["note"] or "Đã xong", "file": done["path"]})
                except Exception as exc:
                    if job.stop.is_set():
                        self._emit({"type": "sound_row", "path": path, "state": "", "text": ""})
                        raise
                    faults += 1
                    self._on_log(f"✖ [Bước 11] {src.name}: {exc}")
                    self._emit({"type": "sound_row", "path": path, "state": "failed", "text": str(exc)})
            if not made:
                raise RuntimeError("Không chỉnh được file nào. Lý do ghi ngay dưới tên file.")
            text = f"Đã xuất {Path(made[0]).name}" if len(made) == 1 else f"Đã xuất {len(made)} file"
            return {"file": made[-1], "text": text + (f", {faults} file bị lỗi." if faults else ".")}

        return self._run_job(11, "Đang chuẩn bị…", work)

    # ===== Step 12: new names =====

    def tidy_pick(self, how: str, paths: Optional[list[str]] = None) -> dict[str, Any]:
        """how: files | folder | paste. paths: files and folders that were dropped. A folder stands for the files in it."""
        if how == "paste" and not paths:
            paths = self._copied_files()
            if not paths:
                return {"ok": False, "error": "Chưa có file nào được copy."}
        chosen = paths or (self._ask("OPEN", allow_multiple=True, file_types=("Tất cả file (*.*)",)) if how == "files" else self._ask("FOLDER"))
        hidden = 0x2 | 0x4  # hidden or system
        inside = [[e.path for e in os.scandir(p) if e.is_file() and not e.stat().st_file_attributes & hidden] if os.path.isdir(p) else [p] for p in chosen]
        paths = [path for files in inside for path in files]
        if chosen and not paths:
            return {"ok": False, "error": "Thư mục này không có file nào."}
        if any(is_system_folder(Path(p).parent) for p in paths):
            return {"ok": False, "error": "Đây là file của Windows hoặc của phần mềm, đổi tên sẽ làm hỏng máy."}
        in_order = lambda path: [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", path)]
        return {"ok": True, "paths": sorted(paths, key=in_order)}

    def tidy_names(self, paths: list[str], options: dict[str, Any]) -> list[str]:
        return new_names(paths, from_page(RenameOptions, options))

    def tidy_rename(self, paths: list[str], options: dict[str, Any]) -> dict[str, Any]:
        result = self._rename(list(zip(paths, self.tidy_names(paths, options))))
        if result["done"]:
            self._renamed = result["done"]
        return result

    def tidy_undo(self) -> dict[str, Any]:
        back, self._renamed = [(new, Path(old).name) for old, new in self._renamed], []
        return self._rename(back)

    def _rename(self, pairs: list[tuple[str, str]]) -> dict[str, Any]:
        threading.current_thread().name += " (_worker)"  # for _at_work
        result = rename(pairs)
        moved = {os.path.normcase(old): new for old, new in result["done"]}
        with self._lock:  # the list of Step 1 goes on finding its videos
            for item in self._items:
                item.output_path = moved.get(os.path.normcase(item.output_path or ""), item.output_path)
        self._last_download = moved.get(os.path.normcase(self._last_download or ""), self._last_download)
        if moved:
            self._emit_queue_sync()
        self._on_log(f"✔ [Bước 12] Đã đổi tên {len(moved)} file" + (f", {len(result['failed'])} file không đổi được" if result["failed"] else ""))
        return {"ok": bool(moved), **result}

    # ===== Step 13: room on the drives =====

    def step4_check(self) -> dict[str, Any]:
        """What is in this PC, and its disks with their age and health."""
        try:
            return {"ok": True, "machine": look_at_machine(), **look_at_disks()}
        except Exception as exc:
            self._on_log(f"✖ [Bước 4] {exc}")
            return {"ok": False, "error": "Không đọc được thông tin máy. Bấm Xem lại nhé."}

    def step4_speed(self) -> dict[str, Any]:
        """Measure how fast every drive is, one after the other."""

        def work(job: Job) -> dict[str, Any]:
            found = look_at_disks()
            roots = [v["root"] for v in [*(v for disk in found["disks"] for v in disk["volumes"]), *found["others"]]]
            good = 0
            for i, root in enumerate(roots):
                tell = job.part(i * 100 / len(roots), (i + 1) * 100 / len(roots))
                base = {"ghi": 0, "đọc": 45, "đọc file nhỏ": 90}
                say = lambda what, share: tell(base[what] + share * (10 if base[what] == 90 else 45), f"Ổ {root[:2]} đang thử {what}… ({i + 1}/{len(roots)})")
                self._emit({"type": "pc_speed", "root": root, "speed": {"state": "running"}})
                try:
                    speed = measure(root, job.stop.is_set, _seldom(say))
                    good += 1
                    self._on_log(f"[Bước 4] Ổ {root[:2]} đọc {speed['read']:.0f} MB/s, ghi {speed['write']:.0f} MB/s, file nhỏ {speed['small']:.1f} MB/s")
                except RuntimeError as exc:
                    speed = {"error": str(exc)}
                    self._on_log(f"✖ [Bước 4] Ổ {root[:2]}: {exc}")
                self._emit({"type": "pc_speed", "root": root, "speed": speed})
            if not good:
                raise RuntimeError("Không đo được ổ nào. Lý do ghi cạnh từng ổ.")
            return {"text": f"Đã đo {good} ổ." if good == len(roots) else f"Đã đo {good}/{len(roots)} ổ. Lý do ghi cạnh ổ chưa đo được."}

        return self._run_job(4, "Đang chuẩn bị đo…", work)

    def disk_drives(self) -> list[dict[str, Any]]:
        return list_drives()

    def disk_junk(self) -> list[dict[str, Any]]:
        """What could be cleared away now. Only looks."""
        return scan_junk(stop=self._closing)

    def disk_clean(self, ids: list[str]) -> dict[str, Any]:
        """Clear these groups of junk away for good."""

        def work(job: Job) -> dict[str, Any]:
            def on_progress(row: dict[str, Any]) -> None:
                self._emit({"type": "junk_row", **row})
                job.tell(None, row["text"])

            if not self._care.begin("clean"):  # never while a driver is being installed
                raise RuntimeError(BUSY)
            try:
                out = clean_junk(ids, job.stop, on_progress=on_progress, on_log=self._on_log)
            finally:
                self._care.end()
            return {"ok": out["ok"], "text": out["message"], "cleaned": True}

        return self._run_job(13, "Đang dọn…", work)

    def disk_scan(self, folder: str) -> dict[str, Any]:
        """Look through a drive or folder. "" = ask for one."""
        folder = folder or (self._ask("FOLDER") or [""])[0]
        if not folder:
            return {"ok": False}
        if not os.path.isdir(folder):
            return {"ok": False, "error": f"Không thấy {folder} nữa. Cắm lại ổ đĩa rồi bấm lại."}

        def work(job: Job) -> dict[str, Any]:
            room = DiskRoom(folder)
            room.scan(job.tell, job.stop)
            self._room = room
            text = f"Đã xem {room.root.files:,} file trong {folder}.".replace(",", ".")
            return {"text": text, "room": {**room.rows(room.root.path), "unseen": room.unseen()}, "big": room.biggest()}

        return self._run_job(13, f"Đang xem {folder}", work)

    def disk_open(self, folder: str) -> dict[str, Any]:
        """What lies in a folder of the last scan."""
        return self._room.rows(folder) if self._room else {"rows": []}

    def disk_twins(self) -> dict[str, Any]:
        """Files that lie twice in the place of the last scan."""
        room = self._room
        if room is None:
            return {"ok": False, "error": "Bạn chọn một ổ đĩa để xem trước đã."}

        def work(job: Job) -> dict[str, Any]:
            twins = room.find_twins(job.tell, job.stop)
            return {"text": f"Có {len(twins)} nhóm file trùng nhau." if twins else "Không có file nào bị trùng.", "twins": twins[:300]}

        return self._run_job(13, "Đang tìm file trùng…", work)

    def disk_trash(self, paths: list[str]) -> dict[str, Any]:
        """Move files and folders of the last scan to the Recycle Bin."""
        room = self._room
        paths = [path for path in paths if not any(path.startswith(up.rstrip("\\") + "\\") for up in paths)]  # they go with their folder
        problem = room.refusal(paths) if room and paths else "Chưa chọn mục nào."
        if problem:
            return {"ok": False, "error": problem}

        def work(job: Job) -> dict[str, Any]:
            gone, failed = [], []
            for i, path in enumerate(paths):
                if job.stop.is_set():
                    break
                job.tell(100 * i / len(paths), f"Đang đưa vào Thùng rác: {Path(path).name}")
                fault = room.throw_away(path)
                failed.append(f"{Path(path).name} {fault}") if fault else gone.append(path)
            text = f"Đã đưa {len(gone)} mục vào Thùng rác. Dọn Thùng rác thì ổ mới trống thêm." if gone else "Chưa xóa được mục nào."
            return {"ok": bool(gone), "text": text + (f" {len(failed)} mục chưa xóa được: {failed[0]}." if failed else ""), "gone": gone}

        return self._run_job(13, "Đang đưa vào Thùng rác…", work)

    # ===== Step 13: RAM =====

    def ram_look(self) -> dict[str, Any]:
        """How full it is, what idle programs could give back, and which programs hold the most."""
        return self._ram.look()

    def ram_icon(self, key: str) -> str:
        """The picture of a program from ram_look(), whose key is its file; "" = none."""
        try:
            return icon_of(key) if key.endswith(".exe") else ""
        except Exception:
            return ""

    def ram_free(self) -> dict[str, Any]:
        """Take back what programs in the background hold without using it."""

        def work(job: Job) -> dict[str, Any]:
            count, size = self._ram.give_back()
            job.tell(None, "Windows đang cất phần vừa lấy lại…")
            self._ram.write_down()
            return {"text": f"Đã lấy lại {_size(size)} RAM từ {count} tiến trình đứng yên."}

        return self._run_job(13, "Đang làm nhẹ RAM…", work)

    def ram_close(self, key: str, force: bool) -> dict[str, Any]:
        problem = self._ram.close(key, bool(force))
        return {"ok": not problem, "error": problem}

    def ram_tweaks(self) -> list[dict[str, Any]]:
        """Settings of Windows that take load off the RAM for good. do: what the button says that sets it right; back: it can be put back."""
        saved = self._config.get_nested("ram", "before", {})
        now, files, mine = ram_settings.compression(), ram_settings.page_files(), saved.get("compression", {})
        ours = bool(mine) and ram_settings.switched_on_here()  # else this is another Windows
        restart, written = "Khởi động lại máy là có tác dụng.", _size(ram_settings.written_out())
        if now["on"] and now["later"]:
            desc = f"Đang ép {_size(now['stored'])} xuống còn {_size(now['pressed'])}." if now["stored"] else "Đang bật, chưa có gì phải ép."
            desc += f" Từ lúc mở máy phải ghi {written} từ RAM ra ổ đĩa."
        elif now["on"] or now["later"]:
            desc = f"Đã {'bật' if now['later'] else 'tắt'}. {restart}"
        else:
            desc = f"Ép nhỏ phần ít dùng ngay trong RAM. Windows 11 vốn bật sẵn, bản Windows trên máy bạn lại tắt đi, nên từ lúc mở máy phải ghi {written} từ RAM ra ổ đĩa."
        rows = [{"id": "compression", "name": "Nén RAM", "desc": desc, "do": "" if now["later"] else "Bật", "back": now["later"] and ours}]

        mine = saved.get("page_files", {})
        if mine and files == mine["now"]:
            state = "Đang có tác dụng." if ram_settings.is_used(mine["path"]) else restart
            rows.append({"id": "page_files", "name": "Bộ nhớ ảo", "desc": f"Đã thêm {mine['what']}. {state}", "do": "", "back": True})
        elif times := ram_settings.ran_out():
            more = ram_settings.more_page_file(list_drives())
            help_ = f"Mượn thêm {more['what']} để đỡ bị." if more else "App chỉ thêm được trên một ổ SSD khác còn trống hơn 36 GB."
            rows.append({"id": "page_files", "name": "Thêm bộ nhớ ảo", "desc": f"Windows báo hết bộ nhớ {times} lần trong 30 ngày qua, lúc đó app dễ tự tắt. {help_}", "do": "Thêm" if more else "", "back": False})
        return rows

    def ram_tweak(self, name: str, back: bool) -> dict[str, Any]:
        """Change one of these settings, or put it back as it was before the app changed it."""

        def work(job: Job) -> dict[str, Any]:
            if not self._care.begin("ram"):  # never while a driver is being installed
                raise RuntimeError(BUSY)
            try:
                return {"text": (self._press if name == "compression" else self._more_page_file)(bool(back), job.stop), "tweaked": True}
            finally:
                self._care.end()

        return self._run_job(13, "Đang đợi bạn cho phép ở cửa sổ của Windows…", work)

    def _keep_before(self, name: str, how: Any) -> None:
        """How a setting was. It is kept before the change, so that there is a way back whatever happens; None: nothing to put back."""
        saved = {key: value for key, value in self._config.get_nested("ram", "before", {}).items() if key != name}
        self._config.set_nested("ram", "before", saved if how is None else {**saved, name: how})

    def _press(self, back: bool, stop: threading.Event) -> str:
        mine, found = self._config.get_nested("ram", "before", {}).get("compression", {}), ram_settings.compression_settings()
        first = mine["was"] if mine and ram_settings.switched_on_here() else found
        self._keep_before("compression", {"was": first})
        problem = ram_settings.compression_back(first, stop) if back else ram_settings.compression_on(stop)
        now, left = ram_settings.compression(), ram_settings.compression_settings()
        self._keep_before("compression", None if left == first else {"was": first})
        if not (left == first if back else now["later"]):
            raise RuntimeError(problem or "Windows chưa nhận thay đổi này.")
        if back:
            return "Đã trả lại như cũ." + (" Khởi động lại máy thì nén RAM mới tắt hẳn." if now["on"] else "")
        return "Đã bật nén RAM, có tác dụng ngay. Số RAM đang dùng có thể chưa giảm, nhưng máy sẽ ít phải ghi ra ổ đĩa." if now["on"] else "Đã bật nén RAM. Khởi động lại máy là có tác dụng."

    def _more_page_file(self, back: bool, stop: threading.Event) -> str:
        files, mine = ram_settings.page_files(), self._config.get_nested("ram", "before", {}).get("page_files", {})
        ours = files == mine.get("now")
        if ours and not back:
            return f"Đã thêm {mine['what']} rồi."
        if back:
            if not ours:
                raise RuntimeError("Bộ nhớ ảo đã được đổi ở chỗ khác, nên app không đụng vào nữa.")
            wanted, problem = mine["was"], ram_settings.set_page_files(mine["was"], stop)
        else:
            mine = ram_settings.more_page_file(list_drives())
            if mine is None:
                raise RuntimeError("Không ổ SSD nào còn đủ chỗ.")
            self._keep_before("page_files", {"was": files, "now": mine["lines"], "path": mine["path"], "what": mine["what"]})
            wanted, problem = mine["lines"], ram_settings.set_page_files(mine["lines"], stop)
        done = ram_settings.page_files() == wanted
        if done == back:
            self._keep_before("page_files", None)
        if not done:
            raise RuntimeError(problem or "Windows chưa nhận thay đổi này.")
        return "Đã trả lại như cũ. Khởi động lại máy là xong." if back else f"Đã thêm {mine['what']}. Khởi động lại máy là có tác dụng."
