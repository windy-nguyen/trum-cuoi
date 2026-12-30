"""Step 7 Engine: Offline Image Background Removal (AI ONNX + Instant Color Flood) & Batch Resize/Compress."""

from __future__ import annotations

import base64
import io
import json
import subprocess
import sys
import tempfile
from collections import deque
from pathlib import Path
from typing import Any, Callable, Optional

from PIL import Image, ImageChops, ImageFilter, ImageOps

from core.env_check import CREATE_NO_WINDOW, NO_CUTTER, EnvInfo
from tools.ai_cleaner_engine import read_picture
from tools.export_file import free_name, output_name, own_stems
from tools.later import Later

np = Later("numpy")

RESIZE_PRESETS: list[dict[str, Any]] = [
    {"id": "yt_thumb", "label": "YouTube Thumbnail (1280×720)", "w": 1280, "h": 720},
    {"id": "fhd", "label": "Full HD 16:9 (1920×1080)", "w": 1920, "h": 1080},
    {"id": "square_1k", "label": "Avatar Vuông (1024×1024)", "w": 1024, "h": 1024},
    {"id": "tiktok", "label": "TikTok / Reels 9:16 (1080×1920)", "w": 1080, "h": 1920},
    {"id": "roblox", "label": "Roblox Icon / Decal (512×512)", "w": 512, "h": 512},
    {"id": "custom", "label": "Tùy chỉnh kích thước", "w": 1024, "h": 1024},
]


def _pil_png_data_url(im: Image.Image, max_dim: int = 1000) -> str:
    p = im.copy()
    if max(p.size) > max_dim:
        p.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    p.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def remove_bg_uniform_color(
    src_path: str | Path,
    dest_path: str | Path,
    tolerance: int = 26,
    feather: float = 1.2,
) -> Path:
    """Fast edge-connected background removal for solid/studio/white/black/green-screen backgrounds."""
    with Image.open(src_path) as raw:
        im = ImageOps.exif_transpose(raw).convert("RGBA")
        arr = np.asarray(im, dtype=np.float32)
        h, w, _ = arr.shape
        rgb = arr[..., :3]

        # Sample average color from the 4 border corners (8x8 patches)
        corners = [
            rgb[:8, :8].reshape(-1, 3),
            rgb[:8, max(0, w - 8) :].reshape(-1, 3),
            rgb[max(0, h - 8) :, :8].reshape(-1, 3),
            rgb[max(0, h - 8) :, max(0, w - 8) :].reshape(-1, 3),
        ]
        # Pick the median corner color so an object touching 1 corner doesn't skew background estimate
        medians = np.array([np.median(c, axis=0) for c in corners])
        bg_color = np.median(medians, axis=0)

        dist = np.sqrt(np.sum((rgb - bg_color) ** 2, axis=-1))
        tol = max(4.0, float(tolerance)) * 1.732  # scale 0..100 into RGB Euclidean space
        candidate = dist <= tol

        # Edge-connected flood fill so interior pixels matching BG color stay preserved!
        visited = np.zeros((h, w), dtype=bool)
        q: deque[tuple[int, int]] = deque()
        for x in range(w):
            if candidate[0, x]:
                visited[0, x] = True
                q.append((0, x))
            if candidate[h - 1, x] and not visited[h - 1, x]:
                visited[h - 1, x] = True
                q.append((h - 1, x))
        for y in range(1, h - 1):
            if candidate[y, 0] and not visited[y, 0]:
                visited[y, 0] = True
                q.append((y, 0))
            if candidate[y, w - 1] and not visited[y, w - 1]:
                visited[y, w - 1] = True
                q.append((y, w - 1))

        while q:
            cy, cx = q.popleft()
            if cy > 0 and candidate[cy - 1, cx] and not visited[cy - 1, cx]:
                visited[cy - 1, cx] = True
                q.append((cy - 1, cx))
            if cy + 1 < h and candidate[cy + 1, cx] and not visited[cy + 1, cx]:
                visited[cy + 1, cx] = True
                q.append((cy + 1, cx))
            if cx > 0 and candidate[cy, cx - 1] and not visited[cy, cx - 1]:
                visited[cy, cx - 1] = True
                q.append((cy, cx - 1))
            if cx + 1 < w and candidate[cy, cx + 1] and not visited[cy, cx + 1]:
                visited[cy, cx + 1] = True
                q.append((cy, cx + 1))

        fg_alpha = (~visited).astype(np.float32)
        # Soft ramp along the edge only: eyes or teeth in the colour of the background stay whole
        near = np.asarray(Image.fromarray(visited).convert("L").filter(ImageFilter.MaxFilter(5))) > 0
        soft_band = (~visited) & near & (dist <= tol * 1.45)
        if soft_band.any():
            ramp = np.clip((dist[soft_band] - tol) / max(tol * 0.45, 1.0), 0.0, 1.0)
            fg_alpha[soft_band] = ramp

        alpha_u8 = np.clip(fg_alpha * 255.0, 0, 255).astype(np.uint8)
        alpha_img = Image.fromarray(alpha_u8, mode="L")
        if feather > 0:
            alpha_img = alpha_img.filter(ImageFilter.GaussianBlur(radius=float(feather)))

        out = im.copy()
        out.putalpha(ImageChops.multiply(alpha_img, im.getchannel("A")))  # what was see-through before stays so
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        out.save(dest, format="PNG", optimize=True)
        return dest


def _locate_onnx_rembg_script() -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    cand = base / "tools" / "onnx_rembg_cli.py"
    if cand.exists():
        return cand
    return Path(__file__).resolve().with_name("onnx_rembg_cli.py")


def remove_bg_ai_onnx(
    src_path: str | Path,
    dest_path: str | Path,
    env: EnvInfo,
    feather: float = 0.6,
    on_status: Optional[Callable[[str], None]] = None,
) -> Path:
    """Run AI Silueta ONNX background removal via a Python outside the EXE (zero EXE bloat)."""
    if not env.has_onnxruntime:
        raise RuntimeError(f"{NO_CUTTER} Hoặc dùng Nền một màu.")
    script = _locate_onnx_rembg_script()
    if not script.exists():
        raise RuntimeError(f"App thiếu file để tách nền tự động: {script}")

    proc = subprocess.Popen(
        env.python(script, "--input", str(src_path), "--output", str(dest_path), "--feather", str(feather)),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        creationflags=CREATE_NO_WINDOW,
    )
    err_msg = ""
    assert proc.stdout is not None
    for raw in proc.stdout:
        line = raw.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("event") == "status" and on_status:
            on_status(str(ev.get("text") or ""))
        elif ev.get("event") == "error":
            err_msg = str(ev.get("error") or "")

    stderr_txt = proc.stderr.read() if proc.stderr else ""
    rc = proc.wait()
    if rc != 0 or err_msg or not Path(dest_path).exists():
        raise RuntimeError(err_msg or stderr_txt.strip() or f"Tách nền không thành công (mã {rc}).")
    return Path(dest_path)


def remove_bg_preview_or_save(
    src_path: str | Path,
    env: EnvInfo,
    mode: str = "ai",       # "ai" | "uniform"
    tolerance: int = 26,
    feather: float = 0.8,
    dest_path: Optional[str | Path] = None,
    on_status: Optional[Callable[[str], None]] = None,
) -> dict[str, Any]:
    tmp_file: Optional[Path] = None
    if dest_path is None:
        tmp_dir = Path(tempfile.mkdtemp(prefix="rembg_prev_"))
        target = tmp_dir / "preview.png"
        tmp_file = target
    else:
        target = Path(dest_path)

    try:
        if mode == "uniform":
            out_p = remove_bg_uniform_color(src_path, target, tolerance=tolerance, feather=feather)
        else:
            out_p = remove_bg_ai_onnx(src_path, target, env=env, feather=feather, on_status=on_status)

        with Image.open(out_p) as res_im:
            preview_url = _pil_png_data_url(res_im, max_dim=1100)
            w, h = res_im.size
        size_b = out_p.stat().st_size
        return {
            "ok": True,
            "preview_url": preview_url,
            "width": w,
            "height": h,
            "output_path": "" if tmp_file else str(out_p),
            "output_name": "" if tmp_file else out_p.name,
            "size_bytes": size_b,
        }
    finally:
        if tmp_file:
            tmp_file.unlink(missing_ok=True)
            try:
                tmp_file.parent.rmdir()
            except Exception:
                pass


def picture_problem(exc: Exception) -> str:
    """What went wrong with a picture, in words for the user."""
    return "không đọc được, file có thể đã hỏng" if any(w in str(exc) for w in ("cannot identify image", "truncated", "broken")) else str(exc)


def batch_resize_images(
    src_paths: list[str | Path],
    out_dir: str | Path,
    width: int = 1280,
    height: int = 720,
    fit_mode: str = "cover",   # "cover" | "contain" | "width_only" | "exact"
    out_format: str = "same",  # "same" | "png" | "jpg" | "webp"
    quality: int = 90,
) -> dict[str, Any]:
    out_root = Path(out_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    tw = max(16, min(8192, int(width)))
    th = max(16, min(8192, int(height)))
    q = max(40, min(100, int(quality)))

    results: list[dict[str, Any]] = []
    errors: list[str] = []

    for p_raw, stem in zip(src_paths, own_stems([str(p) for p in src_paths])):
        src = Path(p_raw)
        try:
            with Image.open(src) as raw:
                im = read_picture(raw)
                if fit_mode == "cover":
                    out_im = ImageOps.fit(im, (tw, th), method=Image.Resampling.LANCZOS)
                elif fit_mode == "contain":
                    out_im = ImageOps.contain(im, (tw, th), method=Image.Resampling.LANCZOS)
                elif fit_mode == "width_only":
                    new_h = max(1, int(round(im.height * (tw / max(im.width, 1)))))
                    out_im = im.resize((tw, new_h), Image.Resampling.LANCZOS)
                else:
                    out_im = im.resize((tw, th), Image.Resampling.LANCZOS)

                fmt = out_format.lower()
                if fmt == "same":
                    ext = src.suffix.lower().lstrip(".")
                    fmt = "jpg" if ext in ("jpg", "jpeg") else ("webp" if ext == "webp" else "png")

                dest = free_name(out_root / output_name(stem, f"_{out_im.width}x{out_im.height}.{fmt}"))
                if fmt == "jpg":
                    if out_im.mode in ("RGBA", "LA"):
                        bg = Image.new("RGB", out_im.size, (255, 255, 255))
                        rgba = out_im.convert("RGBA")
                        bg.paste(rgba, mask=rgba.getchannel("A"))
                        out_im = bg
                    else:
                        out_im = out_im.convert("RGB")
                    out_im.save(dest, format="JPEG", quality=q, subsampling=0, optimize=True)
                elif fmt == "webp":
                    out_im.save(dest, format="WEBP", quality=q, method=4)
                else:
                    out_im.save(dest, format="PNG", optimize=True)

                results.append(
                    {
                        "name": dest.name,
                        "output_path": str(dest),
                        "width": out_im.width,
                        "height": out_im.height,
                        "size_bytes": dest.stat().st_size,
                    }
                )
        except Exception as exc:
            errors.append(f"{src.name}: {picture_problem(exc)}")

    return {"ok": len(results) > 0, "count": len(results), "files": results, "errors": errors, "output_dir": str(out_root)}
