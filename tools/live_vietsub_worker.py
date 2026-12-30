"""Ultra-Fast Real-Time Streaming Web Video Vietsub Worker v2.0.

Key latency breakthroughs vs batch chunking:
1. Rolling-window incremental GPU CUDA faster-whisper inference every ~0.45-0.65s
   (words appear live as the person speaks instead of waiting 3.2s silently!).
2. Persistent HTTP/1.1 Keep-Alive connection to translate.googleapis.com (~50-100ms warm
   vs ~600-900ms cold TLS handshake per sentence) running on a separate non-blocking thread.
3. Adaptive noise floor speech detection (handles loud street vlogs & livestreams cleanly)
   + quiet-dip utterance boundary splitting so words are never chopped in half.
"""

from __future__ import annotations

import argparse
import collections
import http.client
import json
import os
import queue
import re
import signal
import site
import ssl
import subprocess
import sys
import threading
import time
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import numpy as np

try:  # Windows itself checks the certificates of web pages: Python knows only those that this PC has met before
    import truststore

    ssl._create_default_https_context = lambda: truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
except ImportError:
    pass

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

_EMIT_LOCK = threading.Lock()


def emit(obj: dict[str, Any]) -> None:
    with _EMIT_LOCK:
        try:
            sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
            sys.stdout.flush()
        except Exception:
            pass


def _register_nvidia_cuda_dlls() -> None:
    if os.name != "nt":
        return
    roots: list[Path] = []
    for sp in site.getsitepackages():
        roots.append(Path(sp) / "nvidia")
    try:
        roots.append(Path(site.getusersitepackages()) / "nvidia")
    except Exception:
        pass
    added: list[str] = []
    for root in roots:
        if not root.exists():
            continue
        for bin_dir in root.glob("*/bin"):
            if bin_dir.is_dir():
                bstr = str(bin_dir)
                added.append(bstr)
                try:
                    os.add_dll_directory(bstr)
                except Exception:
                    pass
    if added:
        os.environ["PATH"] = ";".join(added) + ";" + os.environ.get("PATH", "")


def _list_loopback_devices() -> dict[str, Any]:
    try:
        import pyaudiowpatch as pyaudio
    except Exception as exc:
        return {"ok": False, "error": f"Máy thiếu thư viện nghe tiếng loa (pyaudiowpatch): {exc}", "devices": []}

    p = pyaudio.PyAudio()
    try:
        wasapi_info = p.get_host_api_info_by_type(pyaudio.paWASAPI)
        default_out = p.get_device_info_by_index(wasapi_info["defaultOutputDevice"])
        default_name = str(default_out.get("name") or "")
        devices: list[dict[str, Any]] = [
            {
                "index": -1,
                "name": f"Tự động ({default_name})" if default_name else "Tự động (Loa/Tai nghe mặc định)",
                "is_default": True,
                "sample_rate": int(default_out.get("defaultSampleRate") or 48000),
                "channels": int(default_out.get("maxOutputChannels") or 2),
            }
        ]
        for lb in p.get_loopback_device_info_generator():
            nm = str(lb.get("name") or "")
            devices.append(
                {
                    "index": int(lb["index"]),
                    "name": nm,
                    "is_default": bool(default_name and default_name in nm),
                    "sample_rate": int(lb.get("defaultSampleRate") or 48000),
                    "channels": int(lb.get("maxInputChannels") or 2),
                }
            )
        return {"ok": True, "devices": devices}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "devices": []}
    finally:
        p.terminate()


def _downmix_and_resample_16k(pcm_bytes: bytes, channels: int, src_rate: int) -> np.ndarray:
    arr = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) * (1.0 / 32768.0)
    if arr.size == 0:
        return np.empty(0, dtype=np.float32)
    if channels > 1:
        usable = (arr.size // channels) * channels
        mono = arr[:usable].reshape(-1, channels).mean(axis=1)
    else:
        mono = arr
    if src_rate == 16000:
        return mono.astype(np.float32, copy=False)
    if src_rate == 48000:
        usable = (mono.size // 3) * 3
        if usable == 0:
            return np.empty(0, dtype=np.float32)
        return mono[:usable].reshape(-1, 3).mean(axis=1).astype(np.float32, copy=False)
    target_len = max(1, int(round(mono.size * 16000.0 / float(src_rate))))
    x_old = np.linspace(0.0, 1.0, mono.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, target_len, endpoint=False)
    return np.interp(x_new, x_old, mono).astype(np.float32)


class _KeepAliveTranslator:
    """Dual-socket persistent HTTP/1.1 Keep-Alive translator (~40-100ms warm) with LRU cache."""

    def __init__(self, pool_size: int = 2) -> None:
        self._cache_lock = threading.Lock()
        self._pool: queue.Queue[http.client.HTTPSConnection] = queue.Queue(maxsize=pool_size)
        self._pool_size = pool_size
        self._cache: collections.OrderedDict[tuple[str, str, str], tuple[str, str]] = collections.OrderedDict()
        self._headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept": "application/json",
            "Connection": "keep-alive",
        }

    def _new_conn(self) -> http.client.HTTPSConnection:
        return http.client.HTTPSConnection("translate.googleapis.com", timeout=6)

    def _acquire(self) -> http.client.HTTPSConnection:
        try:
            return self._pool.get_nowait()
        except queue.Empty:
            return self._new_conn()

    def _release(self, conn: http.client.HTTPSConnection) -> None:
        try:
            self._pool.put_nowait(conn)
        except queue.Full:
            try:
                conn.close()
            except Exception:
                pass

    def warmup(self) -> None:
        """Pre-establish TLS 1.3 handshakes on pool sockets in parallel while Whisper loads."""
        def _warm_one() -> None:
            conn = self._new_conn()
            try:
                path = "/translate_a/single?client=gtx&sl=en&tl=vi&dt=t&q=hi"
                conn.request("GET", path, headers=self._headers)
                resp = conn.getresponse()
                resp.read()
                if resp.status == 200:
                    self._release(conn)
                    return
            except Exception:
                pass
            try:
                conn.close()
            except Exception:
                pass

        threads = [threading.Thread(target=_warm_one, daemon=True) for _ in range(self._pool_size)]
        for t in threads:
            t.start()

    def translate(self, text: str, src_lang: str = "auto", dst_lang: str = "vi") -> tuple[str, str]:
        clean = (text or "").strip()
        if not clean:
            return "", src_lang
        key = (src_lang or "auto", dst_lang or "vi", clean)
        with self._cache_lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                return cached

        path = "/translate_a/single?" + urllib.parse.urlencode(
            {"client": "gtx", "sl": src_lang or "auto", "tl": dst_lang or "vi", "dt": "t", "q": clean}
        )
        last_err: Optional[Exception] = None
        for _ in range(2):
            conn = self._acquire()
            try:
                conn.request("GET", path, headers=self._headers)
                resp = conn.getresponse()
                raw = resp.read()
                if resp.status != 200:
                    try:
                        conn.close()
                    except Exception:
                        pass
                    last_err = RuntimeError(f"HTTP {resp.status}")
                    continue
                self._release(conn)
                data = json.loads(raw.decode("utf-8"))
                tr = "".join(seg[0] for seg in (data[0] or []) if seg and seg[0]).strip()
                det = str(data[2]) if len(data) > 2 and data[2] else src_lang
                with self._cache_lock:
                    self._cache[key] = (tr, det)
                    if len(self._cache) > 300:
                        self._cache.popitem(last=False)
                return tr, det
            except Exception as exc:
                last_err = exc
                try:
                    conn.close()
                except Exception:
                    pass
        raise RuntimeError(str(last_err or "Translate error"))

    def close(self) -> None:
        while True:
            try:
                c = self._pool.get_nowait()
                c.close()
            except queue.Empty:
                break
            except Exception:
                pass


_HALLUCINATIONS = {
    "thank you",
    "thank you.",
    "thank you!",
    "thanks for watching",
    "thanks for watching.",
    "thanks for watching!",
    "thank you for watching",
    "thank you for watching.",
    "please subscribe",
    "subscribe",
    "you",
    "bye",
    "bye.",
    "music",
    "applause",
    "...",
    "..",
    ".",
    "uh",
    "um",
    "hmm",
    "ご視聴ありがとうございました",
    "ご視聴ありがとうございました。",
    "字幕",
    "시청해주셔서 감사합니다",
    "시청해 주셔서 감사합니다",
    "감사합니다",
    "谢谢观看",
    "感谢观看",
}


def _is_hallucination(text: str) -> bool:
    clean = re.sub(r"[\s\u266a\u266b\u2669\u266c\[\]\(\)]+", " ", text or "").strip()
    if len(clean) < 2:
        return True
    low = clean.lower()
    if low in _HALLUCINATIONS:
        return True
    if low.startswith("subtitles by ") or low.startswith("transcribed by ") or "amara.org" in low:
        return True
    # Catch pathological Whisper word-repeat loops like "the the the the the"
    words = low.split()
    if len(words) >= 5 and len(set(words)) == 1:
        return True
    return False


def _has_cublas() -> bool:
    """NVIDIA's own library, without which a card cannot be used. It is not part of every Python."""
    return any(next(Path(folder).glob("cublas64_*.dll"), None) for folder in os.environ.get("PATH", "").split(";") if folder)


def _load_whisper_model(model_name: str):
    _register_nvidia_cuda_dlls()
    import ctranslate2
    from faster_whisper import WhisperModel

    has_cuda = False
    try:
        has_cuda = ctranslate2.get_cuda_device_count() > 0 and _has_cublas()
    except Exception:
        has_cuda = False

    order = [("cuda", "float16"), ("cpu", "int8")] if has_cuda else [("cpu", "int8")]
    last_err: Optional[Exception] = None
    for dev, ctype in order:
        try:
            emit({"event": "status", "text": "Đang chuẩn bị bộ nghe…"})
            model = WhisperModel(model_name, device=dev, compute_type=ctype)
            # Warmup CUDA kernels with 0.25s silence so first real speech runs at peak speed
            dummy = np.zeros(4000, dtype=np.float32)
            segs, _ = model.transcribe(dummy, beam_size=1, vad_filter=False, without_timestamps=True)
            for _ in segs:
                pass
            return model, dev, ctype
        except Exception as exc:
            last_err = exc
            if dev == "cuda":
                emit({"event": "status", "text": f"Card đồ họa báo lỗi, chuyển sang CPU ({exc})"})
    raise RuntimeError(f"Không mở được bộ nghe: {last_err}")


def _resolve_loopback_device(p, requested_index: int) -> dict[str, Any]:
    import pyaudiowpatch as pyaudio

    if requested_index >= 0:
        info = p.get_device_info_by_index(requested_index)
        if info.get("isLoopbackDevice"):
            return info
        for lb in p.get_loopback_device_info_generator():
            if info["name"] in lb["name"]:
                return lb
        return info

    wasapi_info = p.get_host_api_info_by_type(pyaudio.paWASAPI)
    default_out = p.get_device_info_by_index(wasapi_info["defaultOutputDevice"])
    for lb in p.get_loopback_device_info_generator():
        if default_out["name"] in lb["name"]:
            return lb
    return p.get_default_wasapi_loopback()


def _run_live(args: argparse.Namespace) -> int:
    stop_event = threading.Event()
    paused_event = threading.Event()

    def _sig_handler(_signum, _frame):
        stop_event.set()

    signal.signal(signal.SIGTERM, _sig_handler)
    signal.signal(signal.SIGINT, _sig_handler)

    def _stdin_loop() -> None:
        try:
            for line in sys.stdin:
                cmd = line.strip()
                if not cmd:
                    continue
                up = cmd.upper()
                if up == "STOP":
                    stop_event.set()
                    break
                elif up == "PAUSE":
                    paused_event.set()
                    emit({"event": "paused", "paused": True})
                elif up == "RESUME":
                    paused_event.clear()
                    emit({"event": "paused", "paused": False})
                elif cmd.startswith("DST:"):
                    args.dst_lang = cmd.split(":", 1)[1].strip() or "vi"
                elif cmd.startswith("SRC:"):
                    args.src_lang = cmd.split(":", 1)[1].strip() or "auto"
        except Exception:
            pass
        finally:
            stop_event.set()

    if not args.test_file:
        threading.Thread(target=_stdin_loop, daemon=True).start()

    translator = _KeepAliveTranslator()
    # Warm up HTTPS TLS handshake IN PARALLEL while Whisper loads on GPU!
    threading.Thread(target=translator.warmup, daemon=True).start()

    model, dev_used, ctype_used = _load_whisper_model(args.model)

    # Separate ASR queue (GPU) & Translate queue (Keep-Alive HTTPS) -> ZERO pipeline blocking!
    # Jobs: (utterance_id, is_final, audio_16k, t_start, t_end)
    asr_q: queue.Queue[tuple[int, bool, np.ndarray, float, float]] = queue.Queue(maxsize=6)
    # Trans jobs: (utterance_id, is_final, orig_text, det_lang, t_start, t_end, whisper_ms)
    trans_q: queue.Queue[tuple[int, bool, str, str, float, float, int]] = queue.Queue(maxsize=12)

    final_count = {"n": 0}
    last_partial_by_id: dict[int, str] = {}
    last_final_text = {"text": "", "t": 0.0}
    context_prompt = {"words": "", "lang": ""}
    # Signal from ASR thread when a clean complete sentence ends naturally (for snappy early commit!)
    sentence_done_uid = {"uid": -1}
    session_t0 = time.monotonic()

    # Thread 1: Dedicated Keep-Alive Translator consumer (40-100ms per call, never blocks GPU!)
    def _trans_worker() -> None:
        while not stop_event.is_set() or (args.test_file and not trans_q.empty()):
            try:
                job = trans_q.get(timeout=0.15)
            except queue.Empty:
                if args.test_file and stop_event.is_set():
                    break
                continue

            # If multiple partials queued for the SAME utterance, skip stale ones and keep newest/final!
            uid, is_final, orig_text, det_lang, t_start, t_end, whisper_ms = job
            while not is_final:
                try:
                    nxt = trans_q.get_nowait()
                    if nxt[0] == uid:
                        uid, is_final, orig_text, det_lang, t_start, t_end, whisper_ms = nxt
                    else:
                        # Different utterance: put back? Just process current then next via local swap
                        # Simpler: only coalesce when peeking same uid isn't needed; process nxt after
                        trans_q.put(nxt)
                        break
                except queue.Empty:
                    break

            if paused_event.is_set() and not args.test_file:
                continue

            t_tr0 = time.perf_counter()
            dst_lang = args.dst_lang or "vi"
            vi_text = orig_text
            if not det_lang.startswith(dst_lang.lower().split("-")[0]):
                try:
                    tr, g_det = translator.translate(
                        orig_text,
                        src_lang="auto" if det_lang == "nn" else det_lang,  # Whisper says "nn" for noise, and Google refuses it
                        dst_lang=dst_lang,
                    )
                    if tr:
                        vi_text = tr
                    if g_det:
                        det_lang = g_det.lower()
                except Exception:
                    pass
            trans_ms = int(round((time.perf_counter() - t_tr0) * 1000))

            if is_final:
                final_count["n"] += 1
                last_partial_by_id.pop(uid, None)
            emit(
                {
                    "event": "sub",
                    "id": uid,
                    "partial": not is_final,
                    "t_start": round(t_start, 2),
                    "t_end": round(t_end, 2),
                    "ts": datetime.now().strftime("%H:%M:%S"),
                    "src_lang": det_lang,
                    "dst_lang": dst_lang,
                    "orig": orig_text,
                    "vi": vi_text,
                    "whisper_ms": whisper_ms,
                    "trans_ms": trans_ms,
                    "latency_ms": whisper_ms + trans_ms,
                }
            )

    # Thread 2: Dedicated GPU RTX CUDA faster-whisper consumer
    def _asr_worker() -> None:
        while not stop_event.is_set() or (args.test_file and not asr_q.empty()):
            try:
                uid, is_final, audio_16k, t_start, t_end = asr_q.get(timeout=0.15)
            except queue.Empty:
                if args.test_file and stop_event.is_set():
                    break
                continue

            # Drain any older stale partial jobs so GPU always works on the freshest audio!
            while not is_final and not asr_q.empty():
                try:
                    nxt = asr_q.get_nowait()
                    if nxt[1] or nxt[0] == uid:
                        uid, is_final, audio_16k, t_start, t_end = nxt
                    else:
                        asr_q.put(nxt)
                        break
                except queue.Empty:
                    break

            if paused_event.is_set() and not args.test_file:
                continue

            t0 = time.perf_counter()
            src_arg = None if (not args.src_lang or args.src_lang == "auto") else (
                "zh" if args.src_lang.lower().startswith("zh") else args.src_lang
            )
            prompt = context_prompt["words"] if (src_arg is not None and context_prompt["words"]) else None
            try:
                segs, info = model.transcribe(
                    audio_16k,
                    language=src_arg,
                    task="transcribe",
                    beam_size=1,
                    best_of=1,
                    vad_filter=False,
                    without_timestamps=True,
                    condition_on_previous_text=False,
                    no_speech_threshold=0.65,
                    log_prob_threshold=-1.05,
                    initial_prompt=prompt,
                )
                parts: list[str] = []
                for s in segs:
                    if getattr(s, "no_speech_prob", 0.0) > 0.72:
                        continue
                    txt = (s.text or "").strip()
                    if txt:
                        parts.append(txt)
                orig_text = " ".join(parts).strip()
            except Exception as exc:
                emit({"event": "warn", "text": f"Whisper lỗi nhẹ: {exc}"})
                continue

            whisper_ms = int(round((time.perf_counter() - t0) * 1000))
            if not orig_text or _is_hallucination(orig_text):
                continue

            # Skip redundant partial updates when text didn't change
            det_lang = str(getattr(info, "language", "") or args.src_lang or "auto").lower()
            det_prob = float(getattr(info, "language_probability", 0.0) or 0.0)
            if not is_final:
                if last_partial_by_id.get(uid) == orig_text:
                    continue
                last_partial_by_id[uid] = orig_text
                # If speaker clearly finished a full sentence (>= 4 words + end punctuation) after >= 2.2s, signal clean early commit!
                audio_dur = audio_16k.size / 16000.0
                if audio_dur >= 2.2 and len(orig_text.split()) >= 4 and orig_text[-1] in ".?!。！？":
                    sentence_done_uid["uid"] = uid
            else:
                now_m = time.monotonic()
                if orig_text.lower() == last_final_text["text"].lower() and (now_m - last_final_text["t"]) < 3.0:
                    continue
                last_final_text["text"] = orig_text
                last_final_text["t"] = now_m
                w_list = orig_text.split()
                if det_prob >= 0.78 or src_arg is not None:
                    context_prompt["words"] = " ".join(w_list[-10:])
                    context_prompt["lang"] = det_lang

            if trans_q.full():
                try:
                    trans_q.get_nowait()
                except queue.Empty:
                    pass
            trans_q.put((uid, is_final, orig_text, det_lang, t_start, t_end, whisper_ms))

    asr_thread = threading.Thread(target=_asr_worker, daemon=True)
    trans_thread = threading.Thread(target=_trans_worker, daemon=True)
    asr_thread.start()
    trans_thread.start()

    # Helper to submit partial or final audio to GPU ASR queue
    def _submit_asr(uid: int, is_final: bool, frames_list: list[np.ndarray], t_start: float, t_end: float) -> None:
        if not frames_list:
            return
        audio = np.concatenate(frames_list)
        if audio.size < int(16000 * 0.42):
            return
        if asr_q.full():
            try:
                asr_q.get_nowait()
            except queue.Empty:
                pass
        asr_q.put((uid, is_final, audio, t_start, t_end))

    # Rolling Utterance State Machine (shared between Test-File mode and Live WASAPI mode!)
    utterance_id = 1
    buf: list[np.ndarray] = []
    buf_rms: list[float] = []
    pre_roll: collections.deque[np.ndarray] = collections.deque(maxlen=3)
    has_speech = False
    silence_dur = 0.0
    chunk_start = 0.0
    last_partial_audio_t = 0.0
    noise_floor = float(args.threshold) * 0.55

    def _step_audio_frame(chunk: Optional[np.ndarray], dt: float, cur_rel: float) -> None:
        nonlocal utterance_id, buf, buf_rms, has_speech, silence_dur, chunk_start, last_partial_audio_t, noise_floor

        rms = float(np.sqrt(np.mean(chunk * chunk))) if (chunk is not None and chunk.size) else 0.0

        # Smooth adaptive noise floor (updates slowly on quieter frames so street noise adapts!)
        if rms > 0.0002:
            if rms < noise_floor:
                noise_floor = noise_floor * 0.85 + rms * 0.15
            elif rms < noise_floor * 1.8:
                noise_floor = noise_floor * 0.985 + rms * 0.015
            noise_floor = max(0.003, min(0.032, noise_floor))

        speech_thresh = max(float(args.threshold), noise_floor * 1.95)
        is_voiced = chunk is not None and rms >= speech_thresh

        if is_voiced:
            if not has_speech:
                buf = list(pre_roll)
                buf_rms = [noise_floor] * len(buf)
                chunk_start = max(0.0, cur_rel - len(buf) * dt)
                last_partial_audio_t = cur_rel
                has_speech = True
            buf.append(chunk)  # type: ignore[arg-type]
            buf_rms.append(rms)
            silence_dur = 0.0
        else:
            if has_speech:
                if chunk is not None:
                    buf.append(chunk)
                    buf_rms.append(rms)
                silence_dur += dt
            elif chunk is not None:
                pre_roll.append(chunk)

        if not has_speech:
            return

        buf_dur = sum(x.size for x in buf) / 16000.0

        # Commit 1: Natural speech pause OR clean complete sentence end -> finalize snappily!
        early_sentence = sentence_done_uid["uid"] == utterance_id and buf_dur >= 2.3 and silence_dur >= 0.16
        if (silence_dur >= args.silence_sec and buf_dur >= 0.55) or early_sentence:
            sentence_done_uid["uid"] = -1
            _submit_asr(utterance_id, True, buf, chunk_start, cur_rel)
            utterance_id += 1
            buf = []
            buf_rms = []
            has_speech = False
            silence_dur = 0.0
            return

        # Commit 2: Continuous rapid speech hit max utterance length -> split at quietest dip in last 1.0s!
        if buf_dur >= args.chunk_sec:
            split_idx = len(buf)
            if len(buf) >= 12:
                search_from = max(5, len(buf) - 12)
                quiet_i = min(range(search_from, len(buf)), key=lambda idx: buf_rms[idx])
                if quiet_i < len(buf) - 1:
                    split_idx = quiet_i + 1
            to_commit = buf[:split_idx]
            leftover = buf[split_idx:]
            leftover_rms = buf_rms[split_idx:]
            _submit_asr(utterance_id, True, to_commit, chunk_start, cur_rel)
            utterance_id += 1
            buf = leftover
            buf_rms = leftover_rms
            has_speech = len(buf) > 0
            chunk_start = cur_rel - (sum(x.size for x in buf) / 16000.0)
            last_partial_audio_t = cur_rel
            silence_dur = 0.0
            return

        # Live Incremental Partial Update: fire every ~update_sec while speaker is STILL talking!
        if buf_dur >= 0.52 and (cur_rel - last_partial_audio_t) >= args.update_sec:
            last_partial_audio_t = cur_rel
            _submit_asr(utterance_id, False, list(buf), chunk_start, cur_rel)

    # --- Deterministic Test-File Mode (feeds file through the EXACT live rolling state machine) ---
    if args.test_file:
        ffmpeg_exe = args.ffmpeg or "ffmpeg"
        emit({"event": "ready", "device": dev_used, "compute_type": ctype_used, "model": args.model, "device_name": f"TestFile: {Path(args.test_file).name}"})
        proc = subprocess.Popen(
            [ffmpeg_exe, "-hide_banner", "-loglevel", "error", "-i", args.test_file, "-ac", "1", "-ar", "16000", "-f", "s16le", "pipe:1"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert proc.stdout is not None
        frame_bytes = 1280 * 2  # 80ms at 16kHz Int16
        cur_sec = 0.0
        while True:
            raw = proc.stdout.read(frame_bytes)
            if not raw:
                break
            ch_arr = _downmix_and_resample_16k(raw, 1, 16000)
            dt = ch_arr.size / 16000.0
            cur_sec += dt
            _step_audio_frame(ch_arr, dt, cur_sec)
            if args.realtime_sim:
                time.sleep(dt * 0.5)
        if has_speech and buf:
            _submit_asr(utterance_id, True, buf, chunk_start, cur_sec)
        proc.wait()
        stop_event.set()
        asr_thread.join(timeout=20)
        trans_thread.join(timeout=20)
        translator.close()
        emit({"event": "stopped", "count": final_count["n"]})
        return 0

    # --- Live Windows WASAPI Loopback Streaming Mode ---
    import pyaudiowpatch as pyaudio

    p = pyaudio.PyAudio()
    try:
        target = _resolve_loopback_device(p, int(args.device))
        rate = int(target["defaultSampleRate"])
        ch = int(target["maxInputChannels"])
        dev_name = str(target["name"])
        raw_q: queue.Queue[bytes] = queue.Queue(maxsize=100)

        def _audio_cb(in_data, frame_count, time_info, status_flags):
            if not stop_event.is_set() and not paused_event.is_set():
                try:
                    raw_q.put_nowait(in_data)
                except queue.Full:
                    pass
            return (None, pyaudio.paContinue)

        frames_per_buf = max(256, int(rate * 0.08))  # 80ms ultra-responsive blocks
        stream = p.open(
            format=pyaudio.paInt16,
            channels=ch,
            rate=rate,
            input=True,
            input_device_index=int(target["index"]),
            frames_per_buffer=frames_per_buf,
            stream_callback=_audio_cb,
        )
        stream.start_stream()

        emit(
            {
                "event": "ready",
                "device": dev_used,
                "compute_type": ctype_used,
                "model": args.model,
                "device_name": dev_name,
                "sample_rate": rate,
                "channels": ch,
            }
        )

        last_level_emit = 0.0
        while not stop_event.is_set():
            try:
                pcm = raw_q.get(timeout=0.09)
                ch_arr = _downmix_and_resample_16k(pcm, ch, rate)
                dt = ch_arr.size / 16000.0
                rms_vis = float(np.sqrt(np.mean(ch_arr * ch_arr))) if ch_arr.size else 0.0
            except queue.Empty:
                ch_arr = None
                dt = 0.09
                rms_vis = 0.0

            now_m = time.monotonic()
            if now_m - last_level_emit >= 0.20:
                last_level_emit = now_m
                emit({"event": "level", "rms": round(min(1.0, rms_vis * 6.0), 3)})

            if paused_event.is_set():
                buf.clear()
                buf_rms.clear()
                has_speech = False
                silence_dur = 0.0
                continue

            _step_audio_frame(ch_arr, dt, now_m - session_t0)

        try:
            stream.stop_stream()
            stream.close()
        except Exception:
            pass
    finally:
        p.terminate()

    asr_thread.join(timeout=2.5)
    trans_thread.join(timeout=2.5)
    translator.close()
    emit({"event": "stopped", "count": final_count["n"]})
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Ultra-Fast Rolling Live WASAPI + GPU Whisper Vietsub Worker")
    parser.add_argument("--list-devices", action="store_true")
    parser.add_argument("--model", default="base")
    parser.add_argument("--src-lang", default="auto")
    parser.add_argument("--dst-lang", default="vi")
    parser.add_argument("--device", type=int, default=-1)
    parser.add_argument("--update-sec", type=float, default=0.50)
    parser.add_argument("--chunk-sec", type=float, default=4.5)
    parser.add_argument("--silence-sec", type=float, default=0.50)
    parser.add_argument("--threshold", type=float, default=0.007)
    parser.add_argument("--test-file", default="")
    parser.add_argument("--realtime-sim", action="store_true")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    args = parser.parse_args()

    if args.list_devices:
        print(json.dumps(_list_loopback_devices(), ensure_ascii=False))
        return 0

    try:
        return _run_live(args)
    except Exception as exc:
        emit({"event": "error", "error": str(exc)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
