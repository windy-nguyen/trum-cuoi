"""Step 4 behind the window: looks for newer drivers and programs by itself, installs what the user picked.

Looking changes nothing on the PC and runs by itself: soon after the start and every few hours while the app is open.
Whatever does change something is a task: only the user starts one, and one runs at a time.
"""

from __future__ import annotations

import queue
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from core.config import AppConfig
from core.env_check import EnvInfo
from tools.app_updates import DONE, find_app_updates, find_downloader_update, install_downloader, update_app
from tools.driver_install import drivers_in_use, install_drivers
from tools.driver_sources import find_new_drivers
from tools.sys_driver_engine import get_winget_catalog_with_status

DOWNLOADER = "@yt-dlp"  # the app's own video downloader in the list of programs
FIRST_LOOK = 8  # seconds after the start: the window comes first
EVERY = 6 * 3600
AGAIN = 20 * 60  # a look that failed, for example without a network, is made again after this time
BUSY = "Đang làm việc khác, đợi xong đã."
_SHOWN = ("key", "name", "count", "maker", "kind", "current", "version", "date", "size", "source", "how", "page", "devices")


class SystemCare:
    def __init__(
        self,
        config: AppConfig,
        emit: Callable[[dict[str, Any]], None],
        log: Callable[[str], None],
        env: Callable[[], EnvInfo],
        app_dir: Path,
        downloading: Callable[[], bool],
        renew_env: Callable[[], Any],
    ) -> None:
        self._config, self._log, self._env = config, log, env
        self._out: queue.SimpleQueue[Any] = queue.SimpleQueue()
        self._emit = self._out.put
        threading.Thread(target=self._send, args=(emit,), daemon=True).start()
        self._app_dir, self._downloading, self._renew_env = app_dir, downloading, renew_env
        self._lock = threading.Lock()
        self._quit = threading.Event()
        self.stopping = threading.Event()
        self._task = ""
        self._work: Optional[threading.Thread] = None
        self._watching = False
        self._looking: set[str] = set()
        self._looked: dict[str, float] = {}  # when a part was looked at with success
        self._installed: set[str] = set()  # Windows may show the old version of these until the next restart
        self._rows: dict[str, dict[str, Any]] = {}  # the driver rows as their finder gave them
        self._downloader: dict[str, Any] = {}
        self._found: dict[str, dict[str, Any]] = {
            "drivers": {"at": "", "updates": [], "notes": [], "error": ""},
            "apps": {"at": "", "updates": [], "apps": [], "note": "", "error": ""},
        }

    # ===== What the page shows =====

    @property
    def busy(self) -> bool:
        return bool(self._task)

    def state(self) -> dict[str, Any]:
        return {"auto": self._auto, **{part: self._part(part) for part in self._found}}

    def _part(self, part: str) -> dict[str, Any]:
        data = {**self._found[part], "checking": part in self._looking}
        if part == "drivers":
            skip = self._names("skip")
            data["updates"] = [{k: r.get(k) for k in _SHOWN} for r in data["updates"] if _name(r) not in skip]
            data["skipped"] = sum(_name(r) in skip for r in self._found[part]["updates"])
        return data

    def _show(self, part: str) -> None:
        self._out.put(part)

    def _send(self, emit: Callable[[dict[str, Any]], None]) -> None:
        """Tell the page, in order and with what is true at that moment. While the window closes the page stands still: only this thread waits then."""
        while True:
            event = self._out.get()
            try:
                emit({"type": "care", "part": event, "data": self._part(event)} if isinstance(event, str) else event)
            except Exception as exc:
                self._log(f"✖ [Bước 4] {type(exc).__name__}: {exc}")

    @property
    def _auto(self) -> bool:
        return bool(self._config.get_nested("sys_driver", "auto_check", True))

    def _names(self, key: str) -> list[str]:
        value = self._config.get_nested("sys_driver", key, [])
        return [str(x) for x in value] if isinstance(value, list) else []

    def set_auto(self, on: bool) -> None:
        self._config.set_nested("sys_driver", "auto_check", bool(on))

    def skip(self, key: str) -> None:
        """Do not offer this version of the driver again. The next version shows up as usual."""
        row = self._rows.get(key)
        if row:
            self._config.set_nested("sys_driver", "skip", list(dict.fromkeys([*self._names("skip"), _name(row)]))[-200:])
            self._show("drivers")

    def unskip(self) -> None:
        self._config.set_nested("sys_driver", "skip", [])
        self._show("drivers")

    # ===== Looking =====

    def start(self) -> None:
        with self._lock:
            if self._watching or "--self-test" in sys.argv:
                return
            self._watching = True
        threading.Thread(target=self._watch, daemon=True).start()

    def _watch(self) -> None:
        due = time.monotonic() + FIRST_LOOK
        while not self._quit.wait(max(1.0, min(60.0, due - time.monotonic()))):
            if time.monotonic() < due or not self._auto or self._task:
                continue
            for part in ("drivers", "apps"):  # one after the other, so that the PC hardly notices
                if not self._task and time.monotonic() - self._looked.get(part, float("-inf")) > EVERY - 60:
                    self.look(part, by_itself=True)
            due = time.monotonic() + AGAIN

    def look(self, part: str, by_itself: bool = False) -> bool:
        """Look again. Waits for the end when the watch asks, else goes on in the background."""
        if part not in self._found:
            return False
        with self._lock:
            if part in self._looking:
                return False
            self._looking.add(part)
        self._show(part)
        if by_itself:
            self._look(part, True)
            return True
        try:
            threading.Thread(target=self._look, args=(part, False), daemon=True).start()
        except RuntimeError:  # the PC has no memory left for one more thread
            with self._lock:
                self._looking.discard(part)
            self._show(part)
            return False
        return True

    def _look(self, part: str, by_itself: bool) -> None:
        try:
            found = getattr(self, f"_look_{part}")()
            if not found.get("error"):
                found["at"] = time.strftime("%H:%M")
                self._looked[part] = time.monotonic() - (EVERY - 3600 if found.get("silent") else 0)  # a source gave no answer: again in an hour
            self._found[part] = {**self._found[part], "error": "", **found}
        except Exception as exc:
            self._log(f"✖ [Bước 4] {type(exc).__name__}: {exc}")
            self._found[part] = {**self._found[part], "error": "Không dò được. Xem Nhật ký để biết lý do."}
        finally:
            with self._lock:
                self._looking.discard(part)
        self._show(part)
        if by_itself and not self._quit.is_set():
            self._tell_news(part)

    def _look_drivers(self) -> dict[str, Any]:
        found = find_new_drivers(stop=self._quit, on_log=self._log)
        if not found.get("ok"):
            return {"error": found.get("error") or "Không dò được driver mới."}
        now = drivers_in_use([d for r in found["updates"] for d in r["devices"]])
        held = [r for r in found["updates"] if any(d in now and now[d].restart for d in r["devices"])]  # these show their old version until then
        rows = [r for r in found["updates"] if r not in held and _name(r) not in self._installed]
        self._rows = {r["key"]: r for r in rows}
        notes = list(found.get("notes") or [])
        silent = bool(notes)
        if held:
            names = ", ".join(dict.fromkeys(_plain(r["name"]) for r in held))
            notes.append(f"Windows đang chờ khởi động lại máy để đổi xong driver của: {names}.")
        nothing = [device for row in found.get("missing") or [] if row.get("asked") for device in row["devices"]]
        return {"updates": rows, "notes": notes, "missing": nothing, "silent": silent}

    def _look_apps(self) -> dict[str, Any]:
        env = self._env()

        def ask(work: Callable[[], Any], silent: Any) -> Any:
            try:
                return work()
            except Exception as exc:
                self._log(f"✖ [Bước 4] {type(exc).__name__}: {exc}")
                return silent

        answers: dict[str, Any] = {}
        have = env.yt_dlp_version if env.yt_dlp_path and Path(env.yt_dlp_path).is_file() else None  # a virus scanner may have taken it away
        own_look = threading.Thread(target=lambda: answers.update(ask(lambda: find_downloader_update(have), {})), daemon=True)
        own_look.start()
        # One question to winget after the other: of two that start in the same moment one fails
        apps = ask(lambda: get_winget_catalog_with_status(env), [])
        updates = ask(lambda: find_app_updates(env.winget_path, stop=self._quit), {})
        own_look.join()

        known = self._found["apps"]["updates"]  # what gets no answer this time stays as it was
        rows = updates["apps"] if updates.get("ok") else [a for a in known if a["id"] != DOWNLOADER]
        own = [a for a in known if a["id"] == DOWNLOADER] if not answers.get("ok") else []
        if answers.get("ok") and answers.get("new"):
            self._downloader = answers
            own = [{"id": DOWNLOADER, "name": "Bộ tải video của app (yt-dlp)", "current": answers.get("current") or "",
                    "version": answers["version"], "note": "Giúp Bước 1 ít lỗi" if answers.get("current") else "Máy chưa có, Bước 1 cần nó để tải video"}]
        if own:
            rows = [*own, *(a for a in rows if a["id"] != "yt-dlp.yt-dlp")]
        apps = apps or self._found["apps"]["apps"]
        remarks = (updates.get("note"), "" if answers.get("ok") else "Chưa hỏi được bản mới của bộ tải video.", "" if apps or not env.winget_path else "Chưa xem được máy đã có phần mềm nào. Bấm Dò lại để thử lần nữa.")
        found = {"updates": rows, "apps": apps, "note": " ".join(filter(None, remarks)), "silent": not answers.get("ok")}
        if not updates.get("ok"):
            found["error"] = updates.get("error") or "Chưa hỏi được phần mềm nào có bản mới."
        return found

    def _tell_news(self, part: str) -> None:
        """Say it once when something new was found, not at every start."""
        skip = self._names("skip")
        rows = [r for r in self._found[part]["updates"] if (_name(r) not in skip if part == "drivers" else r.get("id") == DOWNLOADER)]
        seen = self._names("seen")
        if any(_name(r) not in seen for r in rows):
            news = f"Có {len(rows)} driver mới" if part == "drivers" else "Bộ tải video của app có bản mới" if rows[0]["current"] else "Máy chưa có bộ tải video"
            text = f"{news}. Vào mục Driver & phần mềm để cài."  # its number 4 is hidden behind the badge at that moment
            self._emit({"type": "care_news", "text": text})
            keep = [s for s in seen if s.startswith(DOWNLOADER) == (part == "drivers")]
            self._config.set_nested("sys_driver", "seen", keep + [_name(r) for r in rows])

    # ===== Tasks =====

    def forget_installed(self) -> None:
        """The user puts an old driver back: what this session has installed may be offered again."""
        self._installed.clear()

    def stop(self) -> None:
        self.stopping.set()

    def shutdown(self) -> None:
        with self._lock:
            self._quit.set()
            self.stopping.set()
        if self._work is not None and self._work.is_alive():
            self._work.join(3)  # it ends its download and clears up behind itself

    def begin(self, task: str) -> bool:
        with self._lock:
            if self._task or self._quit.is_set():
                return False
            self._task = task
            self.stopping.clear()
        return True

    def end(self) -> None:
        self._task = ""

    def _run(self, task: str, first: str, work: Callable[[], tuple[bool, str]]) -> dict[str, Any]:
        """Do the work in the background; the line above the page says how it goes and how it ended."""
        if not self.begin(task):
            return {"ok": False, "error": BUSY}

        def run() -> None:
            self._say(first)
            good, text = False, "Không làm được. Xem Nhật ký để biết lý do."
            try:
                good, text = work()
            except Exception as exc:
                self._log(f"✖ [Bước 4] {type(exc).__name__}: {exc}")
            finally:
                self.end()
                text = _plain(text)
                self._emit({"type": "sys_task_state", "task": task, "running": False, "text": text, "ok": good})
                self._emit({"type": "status", "text": text, "busy": False})
                self._emit({"type": "toast", "text": text, "level": "ok" if good else "warn"})

        self._work = threading.Thread(target=run, daemon=True)
        return self.go(self._work)

    def go(self, thread: threading.Thread) -> dict[str, Any]:
        """Start the thread of a task that has begun."""
        try:
            thread.start()
        except RuntimeError as exc:
            self.end()
            self._log(f"✖ [Bước 4] {exc}")
            return {"ok": False, "error": "Máy đang hết bộ nhớ. Đóng bớt phần mềm rồi thử lại nhé."}
        return {"ok": True}

    def _say(self, text: str, percent: Any = None) -> None:
        self._emit({"type": "status", "text": _plain(text), "busy": True})
        self._emit({"type": "sys_task_state", "task": self._task, "running": True, "text": _plain(text), "percent": percent})

    def _row(self, key: str, state: str, percent: Any = None, text: str = "") -> None:
        self._emit({"type": "care_row", "part": self._task, "key": key, "state": state, "percent": percent, "text": text})

    def install_drivers(self, keys: list[str], folder: Path) -> dict[str, Any]:
        chosen = {k: self._rows[k] for k in dict.fromkeys(keys or []) if k in self._rows}
        if not chosen:
            return {"ok": False, "error": "Chọn ít nhất một driver."}

        def on_progress(p: dict[str, Any]) -> None:
            key, state, percent, text = p.get("key"), p.get("state") or "", p.get("percent"), p.get("text") or ""
            if key:
                self._row(key, state, percent, text)
            if text and state not in ("done", "failed", "stopped") and not (key and state == "wait"):  # "" says what to do in NVIDIA's window
                self._say(text, percent)

        def work() -> tuple[bool, str]:
            out = install_drivers(list(chosen.values()), folder, self.stopping, on_progress, on_log=self._log)
            for key, why in (out.get("failed") or {}).items():
                self._row(key, "failed", text=why)
            done = chosen.keys() & set(out.get("installed") or [])
            for key in done:
                self._row(key, "done")
                self._installed.add(_name(chosen[key]))
            self._found["drivers"]["updates"] = [r for r in self._found["drivers"]["updates"] if r["key"] not in done]
            return bool(out.get("ok")), out.get("message") or ""

        return self._run("drivers", f"Đang chuẩn bị cài {len(chosen)} driver…", work)

    def install_apps(self, ids: list[str]) -> dict[str, Any]:
        """New versions, programs that are not there yet, and the app's own downloader, in one go."""
        ids = [i for i in dict.fromkeys(str(x).strip() for x in ids or []) if i]
        if not ids:
            return {"ok": False, "error": "Chọn ít nhất một phần mềm."}
        names = {a["id"]: a["name"] for a in [*self._found["apps"]["apps"], *self._found["apps"]["updates"]]}
        newer = {a["id"] for a in self._found["apps"]["updates"]}

        def one(pid: str, place: str) -> tuple[bool, str]:
            env = self._env()

            def percent(value: Any) -> None:
                self._row(pid, "install" if value is None else "download", value)
                self._say(f"Đang {'cài' if value is None else 'tải'} {names.get(pid, pid)}{place}…", value)

            if pid == DOWNLOADER:
                if self._downloading():
                    return False, "Bước 1 đang tải video. Đợi tải xong rồi cập nhật."
                return install_downloader(self._downloader, self._downloader_dir(), self.stopping, on_progress=percent, on_log=self._log)
            return update_app(pid, env.winget_path or "", self.stopping, on_log=self._log, on_progress=percent, new=pid not in newer)

        def work() -> tuple[bool, str]:
            done = failed = 0
            restart = text = ""
            for n, pid in enumerate(ids, 1):
                if self.stopping.is_set():
                    break
                place = f" ({n}/{len(ids)})" if len(ids) > 1 else ""
                name = names.get(pid, pid)
                self._log(f"▶ [Bước 4] Đang cài {name}{place}")
                self._say(f"Đang cài {name}{place}…")
                self._row(pid, "install")
                try:
                    good, text = one(pid, place)
                except Exception as exc:  # what goes wrong with one program stays with it
                    self._log(f"✖ [Bước 4] {type(exc).__name__}: {exc}")
                    good, text = False, "Không làm được. Xem Nhật ký để biết lý do."
                stopped = not good and self.stopping.is_set()  # stopped by hand is no fault
                done += good
                failed += not good and not stopped
                self._log(f"{'✔' if good else '✖'} [Bước 4] {name}: {text}")
                self._row(pid, "done" if good else "stopped" if stopped else "failed", text=text)
                if good:
                    restart = text.removeprefix(DONE).strip() if text.startswith(DONE) and text != DONE else restart
                    self._found["apps"]["updates"] = [a for a in self._found["apps"]["updates"] if a["id"] != pid]
                    self._found["apps"]["apps"] = [{**a, "installed": True} if a["id"] == pid else a for a in self._found["apps"]["apps"]]
                elif stopped and not text.startswith("Đã dừng"):
                    restart = text  # the maker's installer goes on alone: that has to be said
            if done:
                self._renew_env()  # the other steps use yt-dlp and FFmpeg: these may lie somewhere else now
            if len(ids) == 1 and not done and text:
                return False, f"{name}: {text}"
            what = f"{done} trên {len(ids)} phần mềm" if done < len(ids) or len(ids) > 1 else names.get(ids[0], ids[0])
            left = done + failed < len(ids)
            told = f"{'Đã dừng, mới cài' if left else 'Đã cài'} {what}{f', {failed} lỗi' if failed else ''}."
            return not failed and not left, f"{told} {restart}".strip()

        return self._run("apps", "Đang chuẩn bị cài…", work)

    def _downloader_dir(self) -> Path:
        """One that lies next to the app is found before the one in bin, so that one is replaced."""
        used = self._env().yt_dlp_path
        return self._app_dir if used and Path(used).resolve().parent == self._app_dir else self._app_dir / "bin"


def _plain(text: str) -> str:
    return text.replace("(R)", "").replace("(TM)", "")


def _name(row: dict[str, Any]) -> str:
    """This version of this driver or program. A driver goes by its file: the row's key changes with the port that a device is plugged into."""
    return f"{str(row.get('url') or '').rpartition('/')[2] or row.get('key') or row.get('id')}|{row.get('version')}"
