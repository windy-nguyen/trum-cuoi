from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import deque
from pathlib import Path

FIRST_AUDIO_TIMEOUT = 6.0
STREAM_TIMEOUT = 25.0
HEDGE_DELAY = 2.0
MAX_PARALLEL_PER_LINE = 2
UNSAYABLE_AFTER = 2
HEALTH_WINDOW = 16
HEALTH_MIN_ATTEMPTS = 12
HEALTH_MIN_RATE = 0.25


class VoiceUnhealthy(Exception):
    pass


class Stats:
    def __init__(self) -> None:
        self.finished = 0
        self.succeeded = 0
        self._recent: deque = deque(maxlen=HEALTH_WINDOW)

    def record(self, ok: bool) -> None:
        self.finished += 1
        self.succeeded += 1 if ok else 0
        self._recent.append(1 if ok else 0)

    def unhealthy(self) -> bool:
        n = len(self._recent)
        return n >= HEALTH_MIN_ATTEMPTS and (sum(self._recent) / n) < HEALTH_MIN_RATE


def _emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


class _Unsayable(Exception):
    pass


def _is_unsayable(exc: Exception) -> bool:
    return type(exc).__name__ == "NoAudioReceived" and hasattr(exc, "close_code")


async def _attempt(edge_tts, text: str, voice: str, rate: str, pitch: str) -> bytes:
    loop = asyncio.get_running_loop()
    buf = bytearray()
    first_audio = loop.create_future()

    async def _run() -> None:
        async for chunk in edge_tts.Communicate(text, voice, rate=rate, pitch=pitch).stream():
            if chunk["type"] == "audio":
                buf.extend(chunk["data"])
                if not first_audio.done():
                    first_audio.set_result(True)

    task = asyncio.ensure_future(_run())
    try:
        done, _ = await asyncio.wait({task, first_audio}, timeout=FIRST_AUDIO_TIMEOUT, return_when=asyncio.FIRST_COMPLETED)
        if not done:
            return b""
        await asyncio.wait_for(task, timeout=STREAM_TIMEOUT)
        return bytes(buf) if len(buf) > 400 else b""
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        if _is_unsayable(exc):
            raise _Unsayable() from None
        return b""
    finally:
        if not task.done():
            task.cancel()
        if not first_audio.done():
            first_audio.cancel()


async def _speak_line(edge_tts, item: dict, voice: str, max_attempts: int, stats: Stats, strict: bool) -> bytes:
    text = str(item["text"])
    rate, pitch = str(item.get("rate") or "+0%"), str(item.get("pitch") or "+0Hz")
    running: set = set()
    started = 0
    parallel = 1
    empty_answers = 0
    try:
        while True:
            while len(running) < parallel and started < max_attempts:
                running.add(asyncio.ensure_future(_attempt(edge_tts, text, voice, rate, pitch)))
                started += 1
            if not running:
                return b""
            can_hedge = parallel < MAX_PARALLEL_PER_LINE and started < max_attempts
            done, running = await asyncio.wait(running, timeout=HEDGE_DELAY if can_hedge else None, return_when=asyncio.FIRST_COMPLETED)
            if not done:
                parallel += 1
                continue
            for t in done:
                try:
                    data = t.result()
                except _Unsayable:
                    empty_answers += 1
                    if empty_answers >= UNSAYABLE_AFTER:
                        raise
                    continue
                stats.record(bool(data))
                if data:
                    return data
            if strict and stats.unhealthy():
                raise VoiceUnhealthy()
            await asyncio.sleep(0.25)
    finally:
        for t in running:
            t.cancel()


async def _main_async(args: argparse.Namespace) -> int:
    try:
        import edge_tts
    except ImportError:
        _emit({"event": "error", "kind": "missing_dep", "error": "Chưa cài edge-tts. Mở CMD và chạy: pip install edge-tts"})
        return 2

    items = json.loads(Path(args.input).read_text(encoding="utf-8"))
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stats = Stats()
    sem = asyncio.Semaphore(max(1, args.jobs))
    ok_count = 0

    async def _one(item: dict, announce_skip: bool) -> bool:
        nonlocal ok_count
        idx = int(item["index"])
        try:
            async with sem:
                data = await _speak_line(edge_tts, item, args.voice, args.max_attempts, stats, args.strict)
        except _Unsayable:
            _emit({"event": "skip", "index": idx, "unsayable": True})
            return True
        if data:
            dest = out_dir / f"seg_{idx:05d}.mp3"
            dest.write_bytes(data)
            ok_count += 1
            _emit({"event": "segment", "index": idx, "path": str(dest)})
            return True
        if announce_skip:
            _emit({"event": "skip", "index": idx})
        return False

    async def _round(batch: list[dict], announce_skip: bool) -> list[dict]:
        tasks = [asyncio.ensure_future(_one(it, announce_skip)) for it in batch]
        try:
            results = await asyncio.gather(*tasks)
        except VoiceUnhealthy:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        return [it for it, ok in zip(batch, results) if not ok]

    try:
        failed = await _round(items, announce_skip=False)
        if failed:
            await asyncio.sleep(1.5)
            failed = await _round(failed, announce_skip=True)
    except VoiceUnhealthy:
        _emit({
            "event": "error",
            "kind": "unhealthy",
            "error": f"Máy chủ Microsoft không phản hồi cho giọng {args.voice} ({stats.succeeded}/{stats.finished} lần thử thành công).",
        })
        return 4

    _emit({"event": "done", "ok": ok_count, "total": len(items)})
    return 0 if ok_count else 3


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True, help='JSON file: [{"index": N, "text": "...", "rate": "+10%", "pitch": "+0Hz"}, ...]')
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--voice", default="vi-VN-HoaiMyNeural")
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--max-attempts", type=int, default=12)
    ap.add_argument("--strict", action="store_true", help="stop early when the voice looks down")
    args = ap.parse_args()
    try:
        return asyncio.run(_main_async(args))
    except Exception as exc:
        _emit({"event": "error", "kind": "crash", "error": f"{type(exc).__name__}: {exc}"})
        return 1


if __name__ == "__main__":
    sys.exit(main())
