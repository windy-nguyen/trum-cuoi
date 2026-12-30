"""Standalone subprocess CLI worker for faster-whisper (runs under system Python with GPU CUDA).

Auto-registers pip-installed nvidia/cublas/bin & nvidia/cudnn/bin DLL directories on Windows
so RTX CUDA acceleration works cleanly out of the box, with automatic CPU fallback.
"""

from __future__ import annotations

import argparse
import json
import os
import site
import sys
from pathlib import Path


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _register_nvidia_cuda_dlls() -> None:
    """Register pip-installed NVIDIA cuBLAS / cuDNN / cuNVRT bin folders on Windows."""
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


def _has_cublas() -> bool:
    """NVIDIA's own library, without which a card cannot be used. It is not part of every Python."""
    return any(next(Path(folder).glob("cublas64_*.dll"), None) for folder in os.environ.get("PATH", "").split(";") if folder)


def _segment_event(index: int, seg, offset: float) -> dict:
    return {
        "event": "segment",
        "index": index,
        "start": round(float(seg.start) + offset, 3),
        "end": round(float(seg.end) + offset, 3),
        "text": (seg.text or "").strip(),
        # [start, end, text]; the text keeps Whisper's leading space, which marks a new word
        "words": [[round(float(w.start) + offset, 3), round(float(w.end) + offset, 3), w.word] for w in (seg.words or [])],
    }


def _sound_starts_at(src: Path) -> float:
    """Seconds from the start of the clip to its first sound. Whisper counts from the first sound.

    Raises ValueError with a sentence for the user when there is nothing to listen to.
    """
    import av  # comes with faster-whisper

    try:
        clip = av.open(str(src), metadata_errors="ignore")
    except Exception as exc:
        raise ValueError("File này bị hỏng, tải chưa xong hoặc không phải video/âm thanh.") from exc
    with clip:
        if not clip.streams.audio:
            raise ValueError("Clip này không có tiếng nên không bóc băng được.")
        sound = clip.streams.audio[0]
        first = float((sound.start_time or 0) * sound.time_base) if sound.time_base else 0.0
        return max(0.0, first - (clip.start_time or 0) / av.time_base)


def _hear(src: Path):
    """The sound as Whisper wants it. A damaged piece is left out and the rest still counts; faster-whisper's own reader ends there."""
    import av
    import numpy as np

    parts, to_16k = [], av.AudioResampler(format="s16", layout="mono", rate=16000)
    with av.open(str(src), metadata_errors="ignore") as clip:
        for packet in clip.demux(audio=0):
            try:
                frames = packet.decode()
            except av.error.InvalidDataError:
                continue
            for frame in frames:
                frame.pts = None
                parts += to_16k.resample(frame)
        parts += to_16k.resample(None)
    heard = [part.to_ndarray().reshape(-1) for part in parts] or [np.zeros(16000, np.int16)]
    return np.concatenate(heard).astype(np.float32) / 32768.0


def _transcribe_with_device(
    src: Path,
    model_name: str,
    lang_arg: str | None,
    task: str,
    device: str,
    offset: float,
) -> int:
    from faster_whisper import WhisperModel

    compute_type = "float16" if device == "cuda" else "int8"
    emit({"event": "status", "text": f"Đang chuẩn bị bộ nghe ({model_name}, {'card đồ họa' if device == 'cuda' else 'CPU'})…"})
    model = WhisperModel(model_name, device=device, compute_type=compute_type)

    emit({"event": "status", "text": "Đang nghe lời nói…"})
    segments, info = model.transcribe(
        _hear(src),
        language=lang_arg,
        task=task,
        vad_filter=True,
        beam_size=5,
        word_timestamps=True,  # lets the subtitle cutter time short cues to the exact word
    )

    # Pull first segment before emitting info so any lazy cuBLAS/cuDNN init error triggers clean CPU fallback
    seg_iter = iter(segments)
    first_seg = next(seg_iter, None)

    emit(
        {
            "event": "info",
            "language": info.language or "",
            "duration": round(float(info.duration or 0.0), 2),
            "device": device,
        }
    )

    count = 0
    if first_seg is not None:
        count += 1
        emit(_segment_event(count, first_seg, offset))
    for seg in seg_iter:
        count += 1
        emit(_segment_event(count, seg, offset))
    emit({"event": "done"})
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--model", default="small")
    parser.add_argument("--language", default="auto")
    parser.add_argument("--task", default="transcribe")
    parser.add_argument("--device", default="auto")
    args = parser.parse_args()

    src = Path(args.input)
    if not src.exists():
        emit({"event": "error", "error": f"Không tìm thấy file: {src}"})
        return 1

    _register_nvidia_cuda_dlls()

    try:
        import ctranslate2
        import faster_whisper  # noqa: F401
    except Exception as exc:
        emit({"event": "error", "error": f"Máy chưa có bộ nghe faster-whisper: {exc}"})
        return 2

    try:
        offset = _sound_starts_at(src)
    except ValueError as exc:
        emit({"event": "error", "error": str(exc)})
        return 1

    device = args.device
    if device == "auto":
        try:
            device = "cuda" if ctranslate2.get_cuda_device_count() > 0 and _has_cublas() else "cpu"
        except Exception:
            device = "cpu"

    lang_arg = None if args.language in ("", "auto", None) else args.language

    try:
        return _transcribe_with_device(src, args.model, lang_arg, args.task, device, offset)
    except Exception as exc:
        if device == "cuda":
            emit({"event": "status", "text": f"Card đồ họa báo lỗi, chuyển sang CPU ({exc})"})
            try:
                return _transcribe_with_device(src, args.model, lang_arg, args.task, "cpu", offset)
            except Exception as exc2:
                emit({"event": "error", "error": str(exc2)})
                return 3
        emit({"event": "error", "error": str(exc)})
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
