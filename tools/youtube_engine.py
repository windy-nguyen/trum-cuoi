from __future__ import annotations

import contextlib
import ctypes
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import weakref
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import parse_qs, urlparse

from core.env_check import CREATE_NO_WINDOW, EnvInfo
from tools.media_info import probe_video_size

if os.name == "nt":
    _kernel32 = ctypes.WinDLL("kernel32")
    _kernel32.CreateJobObjectW.restype = ctypes.c_void_p
    _kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    _kernel32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    _kernel32.CloseHandle.argtypes = [ctypes.c_void_p]


PICTURE = "jpg"


@dataclass
class DownloadOptions:
    output_dir: str
    quality: str = "1080p"
    subtitle_mode: str = "none"
    embed_subs: bool = False
    prefer_original_audio: bool = True
    include_playlist: bool = False
    cookies_file: str = ""


@dataclass
class QueueItem:
    url: str
    options: DownloadOptions
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    video_id: str = ""
    title: str = ""
    uploader: str = ""
    duration_text: str = "--:--"
    thumbnail_url: str = ""
    status: str = "pending"
    progress: float = 0.0
    speed: str = ""
    eta: str = ""
    output_path: str = ""
    subtitle_paths: list[str] = field(default_factory=list)
    subtitle_warning: str = ""
    error_message: str = ""
    part: int = 0
    extra_args: list[str] = field(default_factory=list)
    source_url: str = ""
    page_info: dict = field(default_factory=dict, repr=False)
    use_cookies: bool = False

    def display_title(self) -> str:
        return self.title.strip() if self.title.strip() else self.url

    def mode_summary(self) -> str:
        q_short = {
            "best": "Best MP4",
            "1080p": "1080p MP4",
            "720p": "720p MP4",
            "480p": "480p MP4",
            "mp3": "MP3",
            PICTURE: "Ảnh",
        }.get(self.options.quality, self.options.quality)
        sub_short = {
            "none": "",
            "vi": " + Sub VI",
            "en": " + Sub EN",
            "vi_en": " + Sub VI/EN",
        }.get(self.options.subtitle_mode, "")
        return f"{q_short}{sub_short}"

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "video_id": self.video_id,
            "url": self.url,
            "title": self.display_title(),
            "uploader": self.uploader,
            "duration_text": self.duration_text,
            "thumbnail_url": self.thumbnail_url,
            "quality": self.options.quality,
            "subtitle_mode": self.options.subtitle_mode,
            "embed_subs": self.options.embed_subs,
            "output_dir": self.options.output_dir,
            "mode_summary": self.mode_summary(),
            "status": self.status,
            "progress": round(self.progress, 1),
            "speed": self.speed,
            "eta": self.eta,
            "output_path": self.output_path,
            "output_name": Path(self.output_path).name if self.output_path else "",
            "subtitle_paths": list(self.subtitle_paths),
            "subtitle_warning": self.subtitle_warning,
            "error_message": self.error_message,
        }


def format_duration(seconds: Optional[float | int]) -> str:
    if seconds is None:
        return "--:--"
    try:
        total = int(round(float(seconds)))
    except (TypeError, ValueError):
        return "--:--"
    if total < 0:
        return "--:--"
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


_LINK_RE = re.compile(r"https?://[^\s<>\"“”‘’«»「」『』【】《》（），。！？、；]+", re.I)
_BARE_LINK_RE = re.compile(
    r"^(?:[a-z0-9-]+\.)+(?:com|net|org|vn|tv|co|io|me|be|gg|cc|cn|jp|kr|tw|ru|uk|us|fr|de|it|in|ly|gl|ms|to|fm|xyz"
    r"|app|live|video|watch|site|link|info|news|online|social)/\S",
    re.I,
)
_LINK_GAP_RE = re.compile(r"\s+|(?<=[\w/,;|?&#%).…!~-])(?=https?://)|(?<===)(?=https?://)|(?<=[,;|][\"'])(?=https?://)", re.I)
_PADDED_END_RE = re.compile(r"([?&][^=&?\s]*=[^&?\s]+=)(?=https?://)", re.I)
_AGAIN_RE = re.compile(r"(?<!\S)(\S{8,2000}?)\1+(?!\S)")


def parse_urls_from_text(raw_text: str) -> list[str]:
    found: dict[str, str] = {}
    for url in _links_in(raw_text):
        found.setdefault(link_key(url), url)
    return list(found.values())


def count_links(raw_text: str) -> int:
    return len(_links_in(raw_text))


def _links_in(raw_text: str) -> list[str]:
    urls: list[str] = []
    for line in raw_text.splitlines():
        token = line.strip().strip('"').strip("'")
        if not token or re.match(r"#\s*https?://", token):
            continue
        token = _AGAIN_RE.sub(lambda m: f"{m[1]} " * (len(m[0]) // len(m[1])), token)
        for part in _LINK_GAP_RE.split(_PADDED_END_RE.sub(r"\1 ", token)):
            found = _LINK_RE.search(part)
            if found:
                cleaned = found.group()
            elif _BARE_LINK_RE.match(part.strip("\"'")):
                cleaned = "https://" + part.strip("\"'")
            else:
                continue
            urls.append(cleaned.rstrip(".,;:!?*|'\"…" + ("" if "(" in cleaned else ")")))
    return urls


_TRACKING = re.compile(r"utm_\w+|fbclid|gclid|igshid?|mibextid|_rdr|_[rt]|share_\w+|is_from_webapp|sender_device|web_id|spm_id_from|vd_source|xsec_\w+|ref|ref_src|feature|si", re.I)


def link_key(url: str) -> str:
    parsed = urlparse(url)
    host = re.sub(r"^(?:www|m|mobile|web|music)\.", "", (parsed.hostname or "").lower())
    path, query = parsed.path.rstrip("/"), parse_qs(parsed.query, keep_blank_values=True)
    clip = youtube_id(url)
    if clip:
        return f"youtube {clip}" + (f" {query['list'][0]}" if has_playlist_param(url) else "")
    if host.endswith("tiktok.com") and (found := re.search(r"/(?:video|photo)/(\d+)", path)):
        return f"tiktok {found[1]}"
    if host.endswith("instagram.com") and (found := re.search(r"/(?:p|reels?|tv)/([\w-]+)", path)):
        return f"instagram {found[1]}"
    if host in ("x.com", "twitter.com") and (found := re.search(r"/status/(\d+)", path)):
        return f"x {found[1]}"
    rest = sorted((name, value) for name, value in query.items() if not _TRACKING.fullmatch(name))
    return f"{host}{path} {rest} {parsed.fragment if parsed.fragment[:1] in ('/', '!') else ''}"


def is_youtube_url(url: str) -> bool:
    host = "." + (urlparse(url).hostname or "").lower()
    return host.endswith((".youtube.com", ".youtu.be", ".youtube-nocookie.com"))


_MAX_COOKIES_BYTES = 5 * 1024 * 1024
_YOUTUBE_COOKIE_DOMAIN_RE = re.compile(
    r"(?:^|\.)(?:youtube\.com|youtu\.be|youtube-nocookie\.com|google\.com(?:\.[a-z]{2})?)$",
    re.I,
)


def validate_cookies_file(path_str: str) -> tuple[bool, str]:
    raw_path = (path_str or "").strip()
    if not raw_path:
        return True, ""
    path = Path(raw_path)
    try:
        if not path.is_file():
            return False, f"Không tìm thấy file cookies: {path.name}"
        size = path.stat().st_size
        if size == 0:
            return False, "File cookies.txt đang trống."
        if size > _MAX_COOKIES_BYTES:
            return False, "File cookies.txt quá lớn (tối đa 5 MB). Hãy xuất riêng cookies từ tab YouTube."
        text = path.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff")
    except OSError:
        return False, f"Không đọc được file cookies: {path.name}"

    stripped = text.lstrip()
    if stripped.startswith(("[", "{")):
        return False, "File này có vẻ là JSON. Hãy xuất đúng định dạng Netscape cookies.txt."

    valid_lines = 0
    has_yt_or_google = False
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("#HttpOnly_"):
            s = s[len("#HttpOnly_"):]
        elif s.startswith("#"):
            continue
        parts = s.split("\t")
        if len(parts) < 7:
            continue
        valid_lines += 1
        domain = parts[0].strip().lstrip(".")
        if _YOUTUBE_COOKIE_DOMAIN_RE.search(domain):
            has_yt_or_google = True

    if valid_lines == 0:
        return False, "File không đúng định dạng Netscape cookies.txt (7 cột cách nhau bởi phím Tab)."
    if not has_yt_or_google:
        return False, "File cookies.txt không có cookie của YouTube hoặc Google. Hãy xuất lại khi đang mở tab YouTube đã đăng nhập."
    return True, ""


def cookies_args(url: str, cookies_file: str, log_cb: Optional[Callable[[str], None]] = None) -> list[str]:
    cf = (cookies_file or "").strip()
    if not cf or not is_youtube_url(url):
        return []
    ok, err = validate_cookies_file(cf)
    if not ok:
        if log_cb:
            log_cb(f"  ⚠ Bỏ qua file cookies YouTube ({Path(cf).name}): {err}")
        return []
    return ["--cookies", cf]


_NEEDS_LOGIN = re.compile(r"not a bot|confirm your age|age.?restricted|inappropriate|not be comfortable", re.I)
_LIMIT_SECONDS = 30 * 60
_limit = {"until": 0.0}
COOKIES_REFUSED = "Đã dùng file cookies nhưng YouTube vẫn không cho tải. Cookies có thể đã hết hạn: xuất file mới rồi chọn lại trong Tùy chọn."


def youtube_limited() -> bool:
    return time.monotonic() < _limit["until"]


def needs_login(url: str, error: str) -> bool:
    if is_youtube_block(url, error):
        _limit["until"] = time.monotonic() + _LIMIT_SECONDS
    return is_youtube_url(url) and bool(_NEEDS_LOGIN.search(error))


def youtube_id(url: str) -> str:
    found = re.search(r"(?:[?&]v=|youtu\.be/|/(?:shorts|live|embed)/)([\w-]{11})(?![\w-])", url) if is_youtube_url(url) else None
    return found[1] if found else ""


_LOCKED = (("netflix.com", "Netflix"), ("disneyplus.com", "Disney+"), ("primevideo.com", "Prime Video"), ("max.com", "HBO Max"), ("hbomax.com", "HBO Max"), ("tv.apple.com", "Apple TV"), ("hulu.com", "Hulu"))


def locked_site(url: str) -> str:
    host = "." + (urlparse(url).hostname or "").lower()
    return next((name for site, name in _LOCKED if host.endswith("." + site)), "")


def is_pure_playlist_url(url: str) -> bool:
    parsed = urlparse(url)
    path = (parsed.path or "").lower()
    qs = parse_qs(parsed.query)
    return "/playlist" in path and "list" in qs


def has_playlist_param(url: str) -> bool:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    name = qs.get("list", [""])[0]
    return bool(name) and not (name.startswith("RD") and not name.startswith("RDCLAK"))


SHORT_SIDE: dict[str, int] = {"1080p": 1080, "720p": 720, "480p": 480}


def build_format_selector(quality: str, prefer_original_audio: bool = True) -> str:
    want = "[format_note*=original]" if prefer_original_audio else "[language^=vi]"
    if quality == "mp3":
        return f"bestaudio{want}/bestaudio/best"

    max_h = SHORT_SIDE.get(quality)
    sizes = [f"[aspect_ratio<1][width<={max_h}]", f"[height<={max_h}]"] if max_h else [""]

    choices: list[str] = []
    for size in sizes:
        choices += [
            f"bestvideo{size}[ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]{want}",
            f"bestvideo{size}[ext=mp4]+bestaudio[ext=m4a]{want}",
            f"bestvideo{size}+bestaudio{want}",
            f"bestvideo{size}[ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]",
            f"bestvideo{size}[ext=mp4]+bestaudio[ext=m4a]",
            f"bestvideo{size}+bestaudio",
            f"best{size}",
        ]
    return "/".join([*choices, "bestvideo*+bestaudio", "best"])


def format_args(url: str, quality: str, prefer_original_audio: bool = True) -> list[str]:
    if quality == "mp3" and re.search(r"^https?://(?:[\w-]+\.)*tiktok\.com/", url, re.I):
        return ["-f", "best/bestaudio"]
    if is_youtube_url(url):
        return ["-f", build_format_selector(quality, prefer_original_audio), "-S", "lang,res,channels:2"]
    if quality == "mp3":
        return ["-f", build_format_selector(quality, prefer_original_audio)]
    side = SHORT_SIDE.get(quality)
    choice = "bestvideo*+bestaudio/best"
    if side == 480:
        choice = f"bestvideo*[format_id!=hd]+bestaudio/best[format_id!=hd]/{choice}"
    return ["-f", choice, "-S", f"res{f'~{side}' if side else ''},vcodec:h264,acodec:aac"]


NO_VIDEO = "Không thấy video nào ở link này. Mở đúng trang của clip rồi copy lại link."
_ERROR_LINE = re.compile(r"ERROR:|\[PYI-\d+:ERROR\]")

_ERROR_HINTS: list[tuple[str, str]] = [
    (r"\[PYI-\d+:ERROR\]", "Bộ tải không khởi động được: ổ C: đầy hoặc thư mục tạm của Windows không ghi được. Dọn bớt ổ C: rồi thử lại."),
    (r"No space left|Errno 28|not enough space", "Ổ đĩa đã đầy. Xóa bớt file hoặc đổi thư mục lưu."),
    (r"Permission denied|WinError (?:5|32)\b|Errno 13|for writing|unable to rename|unable to create", "Không ghi được file vào thư mục lưu. Đóng file đang mở hoặc đổi thư mục lưu."),
    (r"unable to obtain file audio codec", "Clip này không có tiếng nên không làm được MP3."),
    (r"ffmpeg|ffprobe|Postprocessing|Conversion failed", "Tải xong nhưng ghép file bị lỗi (FFmpeg). Thử lại; nếu vẫn lỗi thì cài lại FFmpeg ở Bước 4."),
    (r"not a bot", "YouTube nghi mạng này là robot nên đòi đăng nhập. Bạn có thể để YouTube nghỉ một lúc rồi thử lại, hoặc gắn file cookies.txt (xuất từ tab YouTube đã đăng nhập) trong mục Tùy chọn."),
    (r"rate.?limit|Too Many Requests|HTTP Error 429", "Trang này tạm chặn vì tải quá nhiều. Đợi vài phút rồi thử lại."),
    (r"confirm your age|age.?restricted|inappropriate|not be comfortable|NSFW", "Clip giới hạn độ tuổi, phải đăng nhập mới xem được. Clip YouTube thì gắn file cookies.txt trong Tùy chọn rồi bấm Thử lại."),
    (r"members.only|Join this channel|\bVIP\b|subscri(?:ber|ption)|premium|purchase|paywall", "Clip chỉ dành cho hội viên hoặc tài khoản trả phí nên app không tải được."),
    (r"your country|your location|your region|geo.?restrict|geo.?block", "Clip bị chặn ở khu vực của bạn."),
    (r"\bDRM\b", "Clip có khóa bản quyền (DRM) nên không tải được."),
    (r"protected by a password|video.password", "Clip có đặt mật khẩu nên app không tải được."),
    (r"Premieres in|live event will begin|has not started|is upcoming", "Clip chưa phát. Đợi phát xong rồi tải lại."),
    (r"no video in this post|No video could be found|No video formats found|No valid video URL|does not contain (?:a |any )?video", "Bài này không có video."),
    (r"list took too long", "Đọc link này quá lâu chưa xong: trang trả lời chậm, hoặc kênh/danh sách quá dài. Thử lại, hoặc dán link từng clip."),
    (r"IP address is blocked", "Clip đã bị xóa, hoặc trang không cho mạng của bạn xem clip này."),
    (r"\[facebook[^\]]*\].*(?:Cannot parse data|No video found)", "Facebook không cho xem clip này khi chưa đăng nhập: bài riêng tư, trong nhóm kín, không có video hoặc đã bị xóa."),
    (r"empty media response", "Instagram không cho xem bài này khi chưa đăng nhập: bài riêng tư, giới hạn độ tuổi hoặc đã bị gỡ."),
    (r"impersonat|TLS fingerprint|Cloudflare|anti-bot", "Trang này chặn phần mềm tải video nên app chưa tải được."),
    (r"cookies|\blog(?:ged)?.?in\b|\bsign.?in\b|registered users|private|authenticat|not granting access|permission to view", "Clip riêng tư hoặc phải đăng nhập mới xem được nên app không tải được."),
    (r"getaddrinfo|resolve host|name resolution|WinError 1006[01]|Connection refused|Network is unreachable", "Máy không vào được trang này: mất mạng, hoặc nhà mạng đang chặn trang."),
    (r"timed? ?out|Connection (?:reset|aborted|broken)|WinError 1005[34]|IncompleteRead|EOF occurred|Remote end closed|more expected|any data blocks", "Mạng bị ngắt giữa chừng hoặc trang trả lời quá chậm. Thử lại nhé."),
    (r"HTTP Error (?:400|5\d\d)", "Trang đang báo lỗi hoặc link bị sai. Thử lại sau ít phút."),
    (r"HTTP Error 40[13]", "Trang này chặn phần mềm tải video. Thử lại một lần; nếu vẫn vậy thì app chưa tải được trang này."),
    (r"HTTP Error (?:404|410)|unavailable|video is not available|not available, status|has been removed|been deleted|does(?:n't| not) exist|no longer available|not found", "Clip không còn nữa hoặc link bị sai."),
    (r"Requested format is not available", "Trang không đưa ra file video nào: bài chỉ có ảnh, hoặc trang đang tạm chặn. Thử lại sau ít phút."),
    (r"(?:is not|isn't) available", "Clip không còn nữa hoặc link bị sai."),
    (r"Unsupported URL|is not a valid URL", NO_VIDEO),
    (r"please report this issue|expected string or bytes", "Trang này vừa đổi cách phát video nên bộ tải chưa đọc được."),
    (r"object has no attribute|object is not", "Bộ tải chưa đọc được trang này: clip không còn nữa, hoặc trang vừa đổi cách phát video."),
]


class YouTubeBlocked(RuntimeError):
    pass


def is_youtube_block(url: str, error: str) -> bool:
    return is_youtube_url(url) and bool(re.search(r"not a bot", error, re.I))


class _Turns:
    PAUSE, AT_ONCE = 8.0, 4

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self, stopped: Callable[[], bool]) -> None:
        with self._lock:
            now = time.monotonic()
            turn = max(now, self._next - self.PAUSE * (self.AT_ONCE - 1))
            self._next = max(now, self._next) + self.PAUSE
        while time.monotonic() < turn and not stopped():
            time.sleep(0.1)


youtube_turns = _Turns()


def explain_error(raw: str) -> str:
    text = re.sub(r"^ERROR:\s*", "", raw.strip())
    detail = re.split(r"; please report this issue|\. Use --|\.? See +https?:|; see +https?:| \(caused by", text)[0].strip()[:200]
    said = re.sub(r"^\[(?!facebook)[^\]]+\] \S+: ", "", re.sub(r"https?://\S+", "", text))
    for pattern, meaning in _ERROR_HINTS:
        if re.search(pattern, said, re.I):
            return f"{meaning} ({detail})" if detail and not detail.startswith("[trang]") else meaning
    return detail or "Không thể lấy thông tin từ đường link này."


_PAGE_FIRST = re.compile(
    r"^https?://(?:[\w-]+\.)*(?:(?:ies)?douyin\.com|xiaohongshu\.com|xhslink\.com|rednote\.com"
    r"|kuaishou\.com|gifshow\.com|chenzhongtech\.com|threads\.(?:com|net)|instagram\.com/(?:[\w.]+/)?p|tuoitre\.vn|theguardian\.com|rumble\.com/shorts)/",
    re.I,
)
_PAGE_SCHEME = "trang:"


def _page_reader(url: str) -> list[str]:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return ["--plugin-dirs", str(base / "tools" / "site_readers"), _PAGE_SCHEME + url]


def _other_ways_in(url: str, error: str) -> list[list[str]]:
    clip = re.search(r"\[facebook[^\]]*\] (\d{8,}): (?:Cannot parse data|No video found)", error)
    if clip:
        return [] if "/watch/?v=" in url else [[f"https://www.facebook.com/watch/?v={clip.group(1)}"]]
    if _PAGE_FIRST.match(url):
        unlike = "instagram.com/" in url and not re.search(r"\[Instagram\]|registered users", error)
        return [[url]] if unlike or "tuoitre.vn/" in url or "no such option" in error else []
    if "facebook" in error or is_youtube_url(url):
        return []
    if "Unsupported URL" in error:
        return [_page_reader(url)]
    if re.search(r"please report this issue|expected string or bytes", error):
        return [_page_reader(url), ["--force-generic-extractor", url]]
    return []


def _unpack_folder() -> str:
    folder = Path(tempfile.gettempdir())
    if not str(folder).isascii():
        folder = Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "TrumCuoi_tam"
        folder.mkdir(exist_ok=True)
    return str(folder)


def _utf8_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["TMP"] = env["TEMP"] = _unpack_folder()
    return env


_COOKIE_COPY = "tienich_cookies_"


def _drop(path: str | Path) -> None:
    with contextlib.suppress(OSError):
        os.unlink(path)


def drop_cookie_copies() -> None:
    for path in Path(tempfile.gettempdir()).glob(f"{_COOKIE_COPY}*.txt"):
        _drop(path)


def _with_cookie_copy(cmd: list[str]) -> tuple[list[str], str]:
    if "--cookies" not in cmd:
        return cmd, ""
    at = cmd.index("--cookies")
    handle, copy = tempfile.mkstemp(prefix=_COOKIE_COPY, suffix=".txt")
    os.close(handle)
    try:
        shutil.copyfile(cmd[at + 1], copy)
    except OSError:
        _drop(copy)
        return [*cmd[:at], *cmd[at + 2:]], ""
    return [*cmd[: at + 1], copy, *cmd[at + 2:]], copy


def _drop_when_over(proc: subprocess.Popen, copy: str) -> None:
    proc.wait()
    _drop(copy)


def _start(cmd: list[str], **how) -> subprocess.Popen:
    cmd, copy = _with_cookie_copy(cmd)
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_utf8_env(),
            creationflags=CREATE_NO_WINDOW,
            **how,
        )
    except OSError as exc:
        if copy:
            _drop(copy)
        raise RuntimeError(
            f"Không mở được bộ tải yt-dlp: có thể phần mềm diệt virus đã chặn hoặc xóa nó. Vào Bước 4, mục Phần mềm để cài lại bộ tải. ({exc})"
        ) from exc
    if os.name == "nt":
        job = _kernel32.CreateJobObjectW(None, None)
        if job:
            weakref.finalize(proc, _kernel32.CloseHandle, job)
            if _kernel32.AssignProcessToJobObject(job, int(proc._handle)):
                proc.job = job
    if copy:
        threading.Thread(target=_drop_when_over, args=(proc, copy), daemon=True).start()
    return proc


def _drop_unpacked(pid: int) -> None:
    for folder in Path(_unpack_folder()).glob(f"_MEI{pid:08x}*"):
        for _ in range(20):
            shutil.rmtree(folder, ignore_errors=True)
            if not folder.exists():
                break
            time.sleep(0.1)


def _kill_process_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    job = getattr(proc, "job", None)
    try:
        if job and _kernel32.TerminateJobObject(job, 1):
            proc.wait(5)
        elif os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=5,
                creationflags=CREATE_NO_WINDOW,
            )
        else:
            proc.terminate()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    _drop_unpacked(proc.pid)


_LOOKING: set[subprocess.Popen] = set()


def stop_looking() -> None:
    for proc in list(_LOOKING):
        _kill_process_tree(proc)


def probe_url(
    url: str,
    env: EnvInfo,
    options: DownloadOptions,
    log_cb: Optional[Callable[[str], None]] = None,
) -> list[QueueItem]:
    if not env.yt_dlp_path:
        raise RuntimeError("Không tìm thấy yt-dlp trên máy.")

    if site := locked_site(url):
        raise RuntimeError(f"Phim trên {site} bị khóa bản quyền nên app không tải được. Muốn xem lúc không có mạng thì bấm nút Tải xuống trong app {site}.")

    expand = is_pure_playlist_url(url) or (options.include_playlist and has_playlist_param(url))
    cmd = [
        env.yt_dlp_path,
        *env.js_runtime_args(),
        "--flat-playlist",
        "--dump-json",
        "--no-warnings",
        "--encoding",
        "utf-8",
    ]
    if not expand:
        cmd.append("--no-playlist")

    if log_cb:
        mode = "danh sách phát" if expand else "video"
        log_cb(f"Đang kiểm tra thông tin {mode}: {url}")

    login = cookies_args(url, options.cookies_file, log_cb) if youtube_limited() else []

    def look(target: list[str]) -> tuple[list[dict], str]:
        proc = _start([*cmd, *login, *target], stderr=subprocess.PIPE)
        _LOOKING.add(proc)
        try:
            out, err = proc.communicate(timeout=90)
        except subprocess.TimeoutExpired:
            _kill_process_tree(proc)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.communicate(timeout=5)
            return [], "The list took too long"
        finally:
            _LOOKING.discard(proc)
        found: list[dict] = []
        for line in out.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                found.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        if proc.returncode == 0:
            return found, ""
        lines = [x.strip() for x in err.splitlines() if x.strip()]
        errors = [x for x in lines if _ERROR_LINE.match(x)]
        return found, (errors or lines or ["Không thể lấy thông tin từ đường link này."])[-1]

    way = _page_reader(url) if _PAGE_FIRST.match(url) else [url]
    infos, error = look(way)
    if not infos and not login and needs_login(url, error):
        login = cookies_args(url, options.cookies_file, log_cb)
        if login:
            if log_cb:
                log_cb("  YouTube đòi đăng nhập, thử lại bằng file cookies…")
            infos, error = look(way)
    if not infos and error:
        for way in _other_ways_in(url, error):
            infos, latest = look(way)
            if infos:
                break
            if "no such option" in error:
                error = latest

    items: list[QueueItem] = []
    for info in infos:
        vid_id = info.get("id") or ""
        entry_url = info.get("webpage_url") or info.get("url") or url
        if not re.match(r"^https?://", entry_url, re.I):
            youtube = "youtube" in str(info.get("ie_key") or info.get("extractor") or "").lower()
            entry_url = f"https://www.youtube.com/watch?v={vid_id}" if youtube and vid_id else url
        in_post = info.get("playlist_index") and entry_url in (url, info.get("playlist_webpage_url"))

        title = str(info.get("title") or info.get("fulltitle") or entry_url).encode("utf-8", "ignore").decode()
        uploader = str(info.get("uploader") or info.get("channel") or "").encode("utf-8", "ignore").decode()
        dur_str = format_duration(info["duration"]) if info.get("duration") else info.get("duration_string") or "--:--"
        thumb = info.get("thumbnail") or ""
        if not thumb and isinstance(info.get("thumbnails"), list) and info["thumbnails"]:
            thumbs = [t for t in info["thumbnails"] if isinstance(t, dict) and t.get("url")]
            if thumbs:
                preferred = [t for t in thumbs if 300 <= (t.get("width") or 0) <= 640]
                thumb = (preferred[-1] if preferred else thumbs[-1])["url"]
        if not thumb and is_youtube_url(entry_url) and re.match(r"^[A-Za-z0-9_-]{11}$", vid_id):
            thumb = f"https://i.ytimg.com/vi/{vid_id}/mqdefault.jpg"

        picture = info.get("format_id") == "picture"
        item_opts = DownloadOptions(
            output_dir=options.output_dir,
            quality=PICTURE if picture else options.quality,
            subtitle_mode="none" if picture else options.subtitle_mode,
            embed_subs=options.embed_subs,
            prefer_original_audio=options.prefer_original_audio,
            include_playlist=False,
            cookies_file=options.cookies_file if is_youtube_url(entry_url) else "",
        )
        own_reader = way[-1].startswith(_PAGE_SCHEME) and not is_youtube_url(entry_url)
        marked: list[str] = []
        if info.get("extractor_key") in ("Generic", "HTML5MediaEmbed"):
            mark = f"{zlib.crc32(entry_url.encode('utf-8', 'ignore')):08x}-"
            vid_id, marked = mark + vid_id, ["--replace-in-metadata", "id", "^", mark]
        items.append(
            QueueItem(
                url=entry_url,
                options=item_opts,
                video_id=vid_id,
                title=title,
                uploader=uploader,
                duration_text=dur_str,
                thumbnail_url=thumb,
                part=int(info["playlist_index"]) if in_post else 0,
                extra_args=[*(way[:-1] if own_reader or not way[-1].startswith(_PAGE_SCHEME) else []), *marked],
                source_url=way[-1] if own_reader else "",
                page_info=info if own_reader else {},
                use_cookies=bool(login) and is_youtube_url(entry_url),
            )
        )

    if not items and login and needs_login(url, error):
        raise (YouTubeBlocked if is_youtube_block(url, error) else RuntimeError)(COOKIES_REFUSED)
    if not items:
        raise (YouTubeBlocked if is_youtube_block(url, error) else RuntimeError)(explain_error(error) if error else NO_VIDEO)

    return items


def name_template(out_dir: Path, video_id: str = "", tag: str = "") -> str:
    extra = len(tag) + len(" [].f1234567890123456v.mp4.part-Frag1234.part") + (min(60, len(video_id)) or 20)
    room = 258 - len(str(out_dir)) - extra
    return str(Path(str(out_dir).replace("%", "%%")) / f"%(title).{max(40, min(160, room))}B [%(id).60s]{tag}.%(ext)s")


def _files_of_clip(item: QueueItem) -> dict[Path, tuple[int, int]]:
    found: dict[Path, tuple[int, int]] = {}
    if item.video_id:
        for path in Path(item.options.output_dir).glob(f"*{glob_escape(f'[{item.video_id[:60]}]')}*"):
            with contextlib.suppress(OSError):
                found[path] = _stamp(path)
    return found


def _stamp(path: Path) -> tuple[int, int]:
    known = path.stat()
    return known.st_size, known.st_mtime_ns


def _other_size(have: tuple[int, int], want: tuple[int, int]) -> bool:
    a, b = min(have), min(want)
    return a > 0 and b > 0 and abs(a - b) > 0.08 * max(a, b)


def source_args(item: QueueItem, info_file: str = "") -> list[str]:
    part = ["--playlist-items", str(item.part)] if item.part else []
    return [*item.extra_args, *part, *(["--abort-on-error", "--load-info-json", info_file] if info_file else [item.source_url or item.url])]


def write_page_info(item: QueueItem) -> str:
    if not item.page_info:
        return ""
    path = Path(tempfile.gettempdir()) / f"tienich_{item.id}.info.json"
    try:
        path.write_text(json.dumps({**item.page_info, "webpage_url": item.source_url}), encoding="utf-8")
    except OSError:
        return ""
    return str(path)


def build_media_command(
    item: QueueItem,
    env: EnvInfo,
    info_file: str = "",
    tag: str = "",
    log_cb: Optional[Callable[[str], None]] = None,
) -> list[str]:
    if not env.yt_dlp_path:
        raise RuntimeError("Không tìm thấy yt-dlp trên máy.")

    opts = item.options
    out_dir = Path(opts.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_template = name_template(out_dir, item.video_id, tag)

    cmd: list[str] = [
        env.yt_dlp_path,
        *env.js_runtime_args(),
        *env.ffmpeg_location_args(),
        *(cookies_args(item.url, opts.cookies_file, log_cb) if item.use_cookies else []),
        "--no-playlist",
        "--no-color",
        "--newline",
        "--windows-filenames",
        *([] if is_youtube_url(item.url) else ["--fixup", "force"]),
        "--encoding",
        "utf-8",
        "--progress",
        "--progress-template",
        "download:PROG|%(progress._percent_str)s|%(progress._speed_str)s|%(progress._eta_str)s|%(progress.status)s",
        "--print",
        "before_dl:PICTURE|%(width)s|%(height)s",
        "--print",
        "after_move:FINALPATH|%(filepath)s",
        *format_args(item.url, opts.quality, opts.prefer_original_audio),
        "-o",
        out_template,
    ]

    if opts.quality == "mp3":
        cmd.extend(["-x", "--audio-format", "mp3", "--audio-quality", "192K"])
    else:
        cmd.extend(["--merge-output-format", "mp4"])
    if is_youtube_url(item.url):
        cmd.extend(["--sleep-requests", "0.75"])

    return [*cmd, *source_args(item, info_file)]


def _subtitle_lang_list(subtitle_mode: str) -> list[str]:
    if subtitle_mode == "vi":
        return ["vi"]
    if subtitle_mode == "en":
        return ["en"]
    if subtitle_mode == "vi_en":
        return ["vi", "en"]
    return []


def glob_escape(name: str) -> str:
    return glob.escape(name)


@dataclass
class _Outcome:
    code: int = 0
    error: str = ""
    path: str = ""
    picture: tuple[int, int] = (0, 0)


class DownloadWorker:
    def __init__(
        self,
        env: EnvInfo,
        on_item_update: Callable[[QueueItem], None],
        on_log: Callable[[str], None],
        on_item_done: Callable[[QueueItem], None],
        on_all_finished: Callable[[], None],
    ) -> None:
        self.env = env
        self.on_item_update = on_item_update
        self.on_log = on_log
        self.on_item_done = on_item_done
        self.on_all_finished = on_all_finished

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._active_proc: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._blocked = ""

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    @property
    def was_stopped(self) -> bool:
        return self._stop_event.is_set()

    def start(self, get_next_pending: Callable[[], Optional[QueueItem]], more_to_come: Callable[[], bool]) -> bool:
        with self._lock:
            if self._running:
                return False
            self._running = True
            self._stop_event.clear()
        self._blocked = ""

        self._thread = threading.Thread(
            target=self._run_loop,
            args=(get_next_pending, more_to_come),
            daemon=True,
        )
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            proc = self._active_proc
        if proc is not None:
            _kill_process_tree(proc)

    def _run_loop(self, get_next_pending: Callable[[], Optional[QueueItem]], more_to_come: Callable[[], bool]) -> None:
        try:
            while not self._stop_event.is_set():
                more = more_to_come()
                item = get_next_pending()
                if item is not None:
                    self._download_item(item)
                elif more:
                    self._stop_event.wait(0.2)
                else:
                    break
        finally:
            with self._lock:
                self._active_proc = None
                self._running = False
            self.on_all_finished()

    def _download_item(self, item: QueueItem) -> None:
        item.status = "downloading"
        item.progress = 0.0
        item.speed = ""
        item.eta = ""
        item.subtitle_paths = []
        item.subtitle_warning = ""
        item.error_message = ""
        self.on_item_update(item)
        self.on_log(f"▶ Bắt đầu tải: {item.display_title()} [{item.mode_summary()}]")

        info_file = ""
        try:
            if is_youtube_url(item.url):
                if self._blocked:
                    raise YouTubeBlocked(self._blocked)
                youtube_turns.wait(self._stop_event.is_set)
            info_file = write_page_info(item)
            outcome = _Outcome() if self._stop_event.is_set() else self._fetch_clip(item, info_file)
        except YouTubeBlocked as exc:
            item.status, item.error_message = "error", str(exc)
            self.on_item_update(item)
            return
        except Exception as exc:
            item.status = "error"
            item.error_message = str(exc)
            self.on_log(f"✖ Lỗi cấu hình: {exc}")
            self.on_item_update(item)
            return
        finally:
            if info_file:
                with contextlib.suppress(OSError):
                    Path(info_file).unlink()

        if self._stop_event.is_set():
            item.status = "cancelled"
            item.speed = ""
            item.eta = ""
            self.on_log(f"■ Đã dừng tải: {item.display_title()}")
            self.on_item_update(item)
            return

        if outcome.code != 0 or not outcome.path:
            item.status = "error"
            item.speed = ""
            item.eta = ""
            item.error_message = explain_error(outcome.error) if outcome.error else f"Không tải được clip này (mã lỗi {outcome.code}). Bấm Thử lại." if outcome.code else NO_VIDEO
            if item.use_cookies and needs_login(item.url, outcome.error) and cookies_args(item.url, item.options.cookies_file):
                item.error_message = COOKIES_REFUSED
            if is_youtube_block(item.url, outcome.error):
                self._blocked = item.error_message
            self.on_log(f"✖ Thất bại ({outcome.code}): {item.error_message}")
            self.on_item_update(item)
            return

        item.output_path = outcome.path
        if item.title == item.url:
            item.title = re.sub(r" \[[^\[\]]*\][^\[\]]*$", "", Path(outcome.path).stem)

        langs = _subtitle_lang_list(item.options.subtitle_mode)
        if langs and not item.source_url and not self._stop_event.is_set():
            item.status = "processing"
            item.speed = ""
            item.eta = ""
            self.on_item_update(item)
            try:
                self._fetch_subtitles_gracefully(item, langs)
            except RuntimeError as exc:
                item.subtitle_warning = "chưa tải được phụ đề"
                self.on_log(f"  ⚠ {exc}")

        elif langs and item.source_url:
            item.subtitle_warning = "trang này không có phụ đề để tải"

        if self._stop_event.is_set():
            item.status = "cancelled"
            self.on_log(f"■ Đã dừng tải: {item.display_title()}")
            self.on_item_update(item)
            return

        item.status = "done"
        item.progress = 100.0
        item.speed = ""
        item.eta = ""
        self.on_log(f"✔ Hoàn tất: {item.output_path or item.display_title()}")
        if item.subtitle_paths:
            sub_names = ", ".join(Path(p).name for p in item.subtitle_paths)
            self.on_log(f"  ↳ Phụ đề đi kèm: {sub_names}")
        self.on_item_update(item)
        self.on_item_done(item)

    def _fetch_clip(self, item: QueueItem, info_file: str) -> _Outcome:
        before = _files_of_clip(item)
        quality = item.options.quality

        def run(tag: str) -> _Outcome:
            item.use_cookies = item.use_cookies or youtube_limited()
            outcome = self._run_yt_dlp(item, info_file, tag)
            asked = outcome.code and not self._stop_event.is_set() and needs_login(item.url, outcome.error)
            if asked and not item.use_cookies and cookies_args(item.url, item.options.cookies_file, self.on_log):
                self.on_log("  YouTube đòi đăng nhập, thử lại bằng file cookies…")
                item.use_cookies = True
                outcome = self._run_yt_dlp(item, info_file, tag)
            if outcome.code and "Giving up after" in outcome.error and outcome.path and Path(outcome.path) not in before:
                with contextlib.suppress(OSError):
                    Path(outcome.path).unlink()
                outcome.path = ""
            return outcome

        if quality == "mp3":
            for half in [path for path in before if path.name.endswith(" mp3.mp3")]:
                with contextlib.suppress(OSError):
                    half.unlink()
                    del before[half]
            tag = "" if before and all(path.suffix.lower() in (".mp3", ".srt") for path in before) else " mp3"
            outcome = run(tag)
            if tag and outcome.path.endswith(f"{tag}.mp3"):
                plain = outcome.path.removesuffix(f"{tag}.mp3") + ".mp3"
                with contextlib.suppress(OSError):
                    os.replace(outcome.path, plain)
                    outcome.path = plain
            return outcome

        tag = "" if quality in ("1080p", PICTURE) or is_youtube_url(item.url) else f" {quality}"
        outcome = run(tag)
        made = Path(outcome.path)
        if outcome.code == 0 and made in before and before[made] == _stamp(made):
            width, height = outcome.picture
            if _other_size(probe_video_size(made, self.env), outcome.picture):
                self.on_log(f"  Thư mục đã có clip này ở cỡ khác, tải thêm bản {width}x{height}.")
                return run(f" {width}x{height}")
            self.on_log("  Clip này đã tải trước đó nên không tải lại.")
        return outcome

    def _launch(self, cmd: list[str]) -> subprocess.Popen:
        proc = _start(cmd, stderr=subprocess.STDOUT, bufsize=1)
        with self._lock:
            self._active_proc = proc
        if self._stop_event.is_set():
            _kill_process_tree(proc)
        return proc

    def _run_yt_dlp(self, item: QueueItem, info_file: str, tag: str = "") -> _Outcome:
        try:
            cmd = build_media_command(item, self.env, info_file, tag, log_cb=self.on_log)
        except OSError as exc:
            raise RuntimeError(
                f"Không mở được thư mục lưu {item.options.output_dir}. "
                f"Cắm lại ổ đĩa hoặc đổi thư mục lưu, rồi bấm Thử lại. ({exc})"
            ) from exc
        proc = self._launch(cmd)

        outcome = _Outcome()
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            if self._stop_event.is_set():
                _kill_process_tree(proc)
                break

            line = raw_line.strip()
            if not line:
                continue
            if outcome.error == "ERROR:" and line.startswith("[download] Got error: "):
                line = line.replace("[download] Got error:", "ERROR:", 1)

            if line.startswith("PROG|"):
                parts = line.split("|")
                if len(parts) >= 5:
                    pct_raw = parts[1].strip().rstrip("%")
                    speed = parts[2].strip()
                    eta = parts[3].strip()
                    p_status = parts[4].strip()
                    try:
                        pct = float(pct_raw)
                        item.progress = max(0.0, min(100.0, pct))
                    except ValueError:
                        pass
                    if speed and speed != "N/A":
                        item.speed = speed
                    if eta and eta != "N/A":
                        item.eta = eta
                    item.status = "processing" if p_status == "finished" else "downloading"
                    self.on_item_update(item)
                continue

            if line.startswith("FINALPATH|"):
                outcome.path = line.split("|", 1)[1].strip()
                continue

            if line.startswith("PICTURE|"):
                width, height = line.split("|")[1:3]
                outcome.picture = (int(width), int(height)) if width.isdecimal() and height.isdecimal() else (0, 0)
                continue

            if "Deprecated Feature: Support for Python version" in line:
                continue
            if "[jsc] Remote component challenge solver script" in line or "n challenge solving failed" in line:
                continue

            if line.startswith("[Merger]") or line.startswith("[ExtractAudio]"):
                item.status = "processing"
                item.speed = ""
                item.eta = ""
                self.on_item_update(item)
                self.on_log(f"  {line}")
            elif _ERROR_LINE.match(line):
                outcome.error = line
                self.on_log(f"  ✖ {line}")
            elif line.startswith("WARNING:"):
                self.on_log(f"  ⚠ {line}")
            elif line.startswith("[info]") or line.startswith("[download] Destination:"):
                self.on_log(f"  {line}")

        outcome.code = proc.wait()
        with self._lock:
            self._active_proc = None
        return outcome

    def _fetch_subtitles_gracefully(self, item: QueueItem, langs: list[str]) -> None:
        assert self.env.yt_dlp_path is not None
        out_dir = Path(item.options.output_dir)
        if item.output_path:
            out_base = Path(item.output_path).with_suffix("")
            out_template = str(out_base).replace("%", "%%") + ".%(ext)s"
        else:
            out_template = name_template(out_dir, item.video_id)

        failed_langs: list[str] = []
        hit_429 = False

        for lang in langs:
            if self._stop_event.is_set():
                return
            self.on_log(f"  [Phụ đề] Đang tải phụ đề '{lang}' (.srt)...")
            cmd = [
                self.env.yt_dlp_path,
                *self.env.js_runtime_args(),
                *self.env.ffmpeg_location_args(),
                *(cookies_args(item.url, item.options.cookies_file, self.on_log) if item.use_cookies else []),
                "--no-playlist",
                "--no-color",
                "--windows-filenames",
                "--encoding",
                "utf-8",
                "--skip-download",
                "--write-subs",
                "--write-auto-subs",
                "--sub-langs",
                lang,
                "--sub-format",
                "srt/vtt/best",
                "--convert-subs",
                "srt",
                "--sleep-subtitles",
                "2",
                "-o",
                out_template,
                *source_args(item),
            ]

            proc = self._launch(cmd)
            out_text, _ = proc.communicate()
            with self._lock:
                self._active_proc = None

            if self._stop_event.is_set():
                return

            if proc.returncode != 0:
                failed_langs.append(lang)
                if "429" in out_text:
                    hit_429 = True
                err_lines = [l.strip() for l in out_text.splitlines() if l.strip().startswith("ERROR:")]
                detail = err_lines[-1] if err_lines else f"mã lỗi {proc.returncode}"
                self.on_log(f"  ⚠ Không tải được phụ đề '{lang}': {detail}")

        if item.output_path:
            stem = Path(item.output_path).stem
            parent = Path(item.output_path).parent
            item.subtitle_paths = sorted(str(p) for p in parent.glob(f"{glob_escape(stem)}*.srt"))

        if failed_langs:
            lang_str = ", ".join(failed_langs)
            lang_names = " và ".join({"vi": "tiếng Việt", "en": "tiếng Anh"}.get(x, x) for x in failed_langs)
            if hit_429:
                item.subtitle_warning = f"chưa có phụ đề {lang_names}, YouTube đang tạm chặn"
                self.on_log(
                    f"  ⚠ YouTube tạm giới hạn tải phụ đề '{lang_str}' (HTTP 429). "
                    "File chính vẫn đã tải thành công! Muốn có phụ đề: đợi vài phút rồi thêm lại link này."
                )
            else:
                item.subtitle_warning = f"chưa tải được phụ đề {lang_names}"
        else:
            none = [x for x in langs if not any(re.search(rf"\.{x}[^.]*\.srt$", p) for p in item.subtitle_paths)]
            if none:
                item.subtitle_warning = "clip này không có phụ đề " + " và ".join({"vi": "tiếng Việt", "en": "tiếng Anh"}[x] for x in none)

        if (
            item.options.embed_subs
            and item.options.quality != "mp3"
            and item.output_path
            and item.subtitle_paths
            and self.env.ffmpeg_path
            and Path(item.output_path).exists()
        ):
            self._embed_subtitles_mp4(item)

    def _embed_subtitles_mp4(self, item: QueueItem) -> None:
        assert self.env.ffmpeg_path is not None
        src = Path(item.output_path)
        tmp_out = src.with_name(src.stem + ".subtmp.mp4")

        cmd = [self.env.ffmpeg_path, "-y", "-i", str(src)]
        for sp in item.subtitle_paths:
            cmd.extend(["-i", sp])
        cmd.extend(["-map", "0", "-map", "-0:s"])
        for i in range(len(item.subtitle_paths)):
            cmd.extend(["-map", str(i + 1)])
        cmd.extend(["-c", "copy", "-c:s", "mov_text"])
        for i, sp in enumerate(item.subtitle_paths):
            parts = Path(sp).stem.split(".")
            lang_code = parts[-1].lower() if len(parts) >= 2 else "und"
            iso_lang = {"vi": "vie", "en": "eng"}.get(lang_code[:2], "und")
            cmd.extend([f"-metadata:s:s:{i}", f"language={iso_lang}"])
        cmd.append(str(tmp_out))

        self.on_log("  [Phụ đề] Đang nhúng phụ đề .srt vào file MP4...")
        res = self._launch(cmd)
        res.communicate()
        with self._lock:
            self._active_proc = None
        if res.returncode == 0 and tmp_out.exists():
            try:
                tmp_out.replace(src)
                self.on_log("  ✔ Đã nhúng phụ đề vào file MP4.")
            except Exception as exc:
                item.subtitle_warning = "chưa gắn được phụ đề vào MP4 vì file đang mở"
                self.on_log(f"  ⚠ Không thể thay thế file sau khi nhúng phụ đề: {exc}")
                tmp_out.unlink(missing_ok=True)
        else:
            tmp_out.unlink(missing_ok=True)
            self.on_log("  ⚠ Không thể nhúng phụ đề vào MP4 (file .srt rời vẫn được giữ nguyên).")
