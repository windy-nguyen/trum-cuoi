"""Persistent JSON configuration."""

from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path
from typing import Any

from tools.pc_cleanup import known_folder

# Where the results go until the user picks other folders: into Videos, which OneDrive leaves alone
_RESULTS = Path(known_folder("18989B1D-99B5-455B-841C-AB7C74E4DDFC") or Path.home() / "Videos") / "TrumCuoi"

DEFAULT_CONFIG: dict[str, Any] = {
    "look": {
        "mood": "day",               # day | night
    },
    "youtube": {
        "output_dir": str(_RESULTS / "YouTube_Downloads"),
        "quality": "1080p",
        "subtitle_mode": "none",  # none | vi | en | vi_en
        "include_playlist": False,
        "prefer_original_audio": True,
        "embed_subs": False,
    },
    "ai_cleaner": {
        "output_dir": str(_RESULTS / "AI_Cleaned"),
        "text_options": {
            "remove_invisible": True,
            "normalize_spaces": True,
            "fix_homoglyphs": True,
            "normalize_typography": True,
            "strip_markdown": False,
            "clean_whitespace": True,
        },
        "image_options": {
            "inpaint_mode": "texture",
            "out_format": "same",
            "refine_logo": False,
            "pixel_hygiene": False,
            "corner_preset": "none",
            "corner_size_pct": 0.14,
        },
        "video_options": {
            "removal_mode": "delogo",
            "corner_preset": "none",
            "corner_w_pct": 0.20,
            "corner_h_pct": 0.11,
            "crop_pct": 0.10,
            "force_reencode": False,
        },
    },
    "converter": {
        "output_dir": str(_RESULTS / "Converted_Files"),
        "dpi": 180,
        "pptx_mode": "image",
        "page_range": "",
        "merge_multi": False,
    },
    "sys_driver": {
        "backup_dir": str(_RESULTS / "Driver_Backup"),
        "auto_check": True,          # look for new drivers and programs by itself
        "skip": [],                  # driver versions the user does not want
        "seen": [],                  # what the user has been told about already
    },
    "whisper": {
        "output_dir": str(_RESULTS / "Subtitles_AI"),
        "model": "small",
        "language": "auto",
        "task": "transcribe",
        "cut_style": "youtube",      # youtube (1-2 short lines) | short (1 line) | full (whole sentences)
    },
    "media_studio": {
        "output_dir": str(_RESULTS / "Media_Studio"),
    },
    "image_studio": {
        "output_dir": str(_RESULTS / "Image_Studio"),
    },
    "vietsub": {
        "output_dir": str(_RESULTS / "Vietsub_Output"),
        "whisper_model": "small",
        "src_lang": "auto",
        "dst_lang": "vi",
        "bilingual_order": "vi_top",
        "cut_style": "youtube",      # youtube (1-2 short lines) | short (1 line) | full (whole sentences)
        "sub_scale": 100,            # burned-in text size, % of YouTube's default
        "box_style": True,
        "auto_vi_to_en": True,
        "dub_voice": "female",       # female | male | google
        "dub_orig_volume": 15,       # % of the original sound left while the dub speaks (0 = remove)
        "dub_duck": True,            # original returns to full level in pauses
        "dub_with_sub": False,       # also burn the subtitles into the dubbed video
        "live_model": "base",
        "live_src_lang": "auto",
        "live_dst_lang": "vi",
        "live_speed": "balanced",
        "live_bilingual": True,
        "live_font_size": 24,
        "live_opacity": 0.88,
    },
    "short_video": {
        "output_dir": str(_RESULTS / "Short_Videos"),
        "frame": "9:16",             # 9:16 | 4:5 | 1:1 | keep
        "look": "blur",              # blur | fill | black
        "cut": "normal",             # silent gaps: off | soft | normal | hard
        "speed": 1.0,
        "words": "same",             # off | same | vi
        "colour": "yellow",          # yellow | green | pink
        "model": "small",
    },
    "read_aloud": {
        "output_dir": str(_RESULTS / "Voice_Audio"),
        "lang": "vi",
        "voice": "female",           # female | male | google
        "speed": 1.0,
        "pitch": 0,
        "format": "mp3",             # mp3 | wav
        "subtitles": False,
    },
    "sound": {
        "output_dir": str(_RESULTS / "Sound_Studio"),
        "denoise": 2,                # 0 to 3
        "clear": True,
        "even": True,
        "music_level": 50,
        "duck": True,
    },
    "ram": {
        "before": {},                # how the settings of Windows were before Step 13 changed them
    },
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = _deep_merge(result[k], v)
        else:
            result[k] = v
    return result


class AppConfig:
    """Thread-safe-enough JSON settings store for desktop utility."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: dict[str, Any] = copy.deepcopy(DEFAULT_CONFIG)
        self._save_lock = threading.Lock()
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self.data = _deep_merge(DEFAULT_CONFIG, raw)
        except Exception:
            self.data = copy.deepcopy(DEFAULT_CONFIG)

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self._save_lock:  # two calls from the page at once must not write into each other
                part = self.path.with_name(self.path.name + ".tmp")
                part.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
                os.replace(part, self.path)
        except Exception:
            pass

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def set(self, key: str, value: Any, autosave: bool = True) -> None:
        self.data[key] = value
        if autosave:
            self.save()

    def get_section(self, section: str) -> dict[str, Any]:
        val = self.data.setdefault(section, {})
        if not isinstance(val, dict):
            val = {}
            self.data[section] = val
        return val

    def get_nested(self, section: str, key: str, default: Any = None) -> Any:
        return self.get_section(section).get(key, default)

    def set_nested(self, section: str, key: str, value: Any, autosave: bool = True) -> None:
        self.get_section(section)[key] = value
        if autosave:
            self.save()
