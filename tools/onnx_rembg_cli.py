"""Standalone CLI helper for AI Offline Background Removal using onnxruntime + Silueta (U2-Net).

Runs under system Python (using already-installed onnxruntime) so the exe stays lean.
Automatically downloads the open-source 43 MB silueta.onnx model once on first run to:
  %LOCALAPPDATA%\\TienIchTongHop\\models\\silueta.onnx
"""

from __future__ import annotations

import argparse
import json
import os
import site
import ssl
import sys
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageFilter, ImageOps

try:  # Windows itself checks the certificates of web pages: Python knows only those that this PC has met before
    import truststore

    ssl._create_default_https_context = lambda: truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
except ImportError:
    pass

MODEL_URL = "https://github.com/danielgatis/rembg/releases/download/v0.0.0/silueta.onnx"
MODEL_NAME = "silueta.onnx"


def _register_nvidia_dlls() -> None:
    if os.name != "nt":
        return
    added = []
    for sp in site.getsitepackages():
        root = Path(sp) / "nvidia"
        if root.exists():
            for bd in root.glob("*/bin"):
                if bd.is_dir():
                    added.append(str(bd))
                    try:
                        os.add_dll_directory(str(bd))
                    except Exception:
                        pass
    if added:
        os.environ["PATH"] = ";".join(added) + ";" + os.environ.get("PATH", "")


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def ensure_model() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "TienIchTongHop" / "models"
    base.mkdir(parents=True, exist_ok=True)
    model_path = base / MODEL_NAME
    if model_path.exists() and model_path.stat().st_size > 20_000_000:
        return model_path

    emit({"event": "status", "text": "Lần đầu dùng: đang tải bộ tách nền (43 MB)…"})
    tmp = model_path.with_suffix(".downloading")
    req = urllib.request.Request(MODEL_URL, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=120) as resp, tmp.open("wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        last_pct = -5
        while True:
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            out.write(chunk)
            done += len(chunk)
            if total > 0:
                pct = int(done * 100 / total)
                if pct >= last_pct + 5:
                    last_pct = pct
                    emit({"event": "status", "text": f"Đang tải bộ tách nền: {pct}%"})
    tmp.replace(model_path)
    return model_path


def run_silueta(src_path: Path, dest_path: Path, feather: float = 0.8) -> None:
    _register_nvidia_dlls()
    import onnxruntime as ort

    model_path = ensure_model()
    emit({"event": "status", "text": "Đang tách nền…"})

    providers = ["CPUExecutionProvider"]
    avail = ort.get_available_providers()
    if "CUDAExecutionProvider" in avail:
        providers = ["CUDAExecutionProvider", "CPUExecutionProvider"]

    sess = ort.InferenceSession(str(model_path), providers=providers)
    inp_name = sess.get_inputs()[0].name

    with Image.open(src_path) as raw:
        whole = ImageOps.exif_transpose(raw).convert("RGBA")
        im = whole.convert("RGB")
        orig_w, orig_h = im.size
        resized = im.resize((320, 320), Image.Resampling.LANCZOS)
        arr = np.asarray(resized, dtype=np.float32) / 255.0
        mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
        std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
        norm = (arr - mean) / std
        tensor = norm.transpose(2, 0, 1)[None, ...]

        pred = sess.run(None, {inp_name: tensor})[0]
        mask = pred[0, 0]
        mn, mx = float(mask.min()), float(mask.max())
        if mx > mn:
            mask = (mask - mn) / (mx - mn)
        else:
            mask = np.zeros_like(mask)

        mask_img = Image.fromarray(np.clip(mask * 255.0, 0, 255).astype(np.uint8), mode="L")
        mask_img = mask_img.resize((orig_w, orig_h), Image.Resampling.LANCZOS)
        if feather > 0:
            mask_img = mask_img.filter(ImageFilter.GaussianBlur(radius=feather))

        whole.putalpha(ImageChops.multiply(mask_img, whole.getchannel("A")))  # what was see-through before stays so
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        whole.save(dest_path, format="PNG", optimize=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--feather", type=float, default=0.6)
    args = ap.parse_args()
    try:
        run_silueta(Path(args.input), Path(args.output), feather=args.feather)
        emit({"event": "done", "output": args.output})
        return 0
    except Exception as exc:
        emit({"event": "error", "error": str(exc)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
