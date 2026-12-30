"""Step 4: what is in this PC, backup and restore of its drivers (pnputil), and the installer of programs (winget).

Uses ONLY official Microsoft/vendor mechanisms — never downloads untrusted 3rd-party driver packs.
"""

from __future__ import annotations

import json
import re
import os
import subprocess
import threading
import time
import webbrowser
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Optional

from core.env_check import CREATE_NO_WINDOW, EnvInfo
from tools.elevated import NOT_BEGUN, ElevatedResult, is_admin, ps_quote, run_elevated

CM_ERROR_DESCRIPTIONS: dict[int, str] = {
    1: "Thiết bị chưa được cấu hình đúng",
    3: "Driver thiết bị bị lỗi hoặc thiếu bộ nhớ",
    10: "Thiết bị không thể khởi động (Code 10)",
    12: "Thiếu tài nguyên phần cứng (Code 12)",
    14: "Cần khởi động lại máy (Code 14)",
    18: "Cần cài lại driver cho thiết bị (Code 18)",
    22: "Thiết bị đang bị tắt (Disabled)",
    28: "Chưa cài đặt Driver cho thiết bị này (Code 28)",
    31: "Windows không thể nạp driver cần thiết (Code 31)",
    38: "Cần khởi động lại máy (Code 38)",
    39: "Driver bị hỏng hoặc thiếu file (Code 39)",
    43: "Thiết bị báo lỗi và đã bị Windows dừng (Code 43)",
    47: "Đã ngắt an toàn, rút ra cắm lại để dùng tiếp (Code 47)",
    52: "Driver không có chữ ký số hợp lệ (Code 52)",
}

CURATED_WINGET_APPS: list[dict[str, str]] = [
    {
        "id": "Microsoft.VCRedist.2015+.x64",
        "name": "Visual C++ 2015–2022 (64-bit)",
        "category": "Runtime",
        "desc": "Bắt buộc cho hầu hết game, Blender, phần mềm Windows",
    },
    {
        "id": "Microsoft.VCRedist.2015+.x86",
        "name": "Visual C++ 2015–2022 (32-bit)",
        "category": "Runtime",
        "desc": "Thư viện bổ trợ cho ứng dụng 32-bit & launcher game",
    },
    {
        "id": "Microsoft.DotNet.DesktopRuntime.8",
        "name": ".NET Desktop Runtime 8",
        "category": "Runtime",
        "desc": "Nền tảng chạy các app Windows hiện đại",
    },
    {
        "id": "Microsoft.DirectX",
        "name": "DirectX End-User Runtime",
        "category": "Runtime",
        "desc": "Thư viện đồ họa DirectX cho game & dựng hình 3D",
    },
    {
        "id": "7zip.7zip",
        "name": "7-Zip",
        "category": "Tiện ích",
        "desc": "Giải nén ZIP, RAR, 7z",
    },
    {
        "id": "VideoLAN.VLC",
        "name": "VLC Media Player",
        "category": "Media",
        "desc": "Xem mọi định dạng video & phụ đề .srt",
    },
    {
        "id": "Gyan.FFmpeg",
        "name": "FFmpeg",
        "category": "Media",
        "desc": "Xử lý video và âm thanh, app này cần có",
    },
    {
        "id": "voidtools.Everything",
        "name": "Everything Search",
        "category": "Tiện ích",
        "desc": "Tìm file trên ổ cứng rất nhanh",
    },
    {
        "id": "Notepad++.Notepad++",
        "name": "Notepad++",
        "category": "Tiện ích",
        "desc": "Trình mở & sửa văn bản/code nhẹ, cực nhanh",
    },
    {
        "id": "Git.Git",
        "name": "Git for Windows",
        "category": "Dev",
        "desc": "Quản lý mã nguồn & đồng bộ dự án",
    },
    {
        "id": "OBSProject.OBSStudio",
        "name": "OBS Studio",
        "category": "Media",
        "desc": "Quay màn hình và phát trực tiếp",
    },
]

VENDOR_DRIVER_URLS: dict[str, tuple[str, str]] = {
    "nvidia": ("Trang tải Driver NVIDIA chính hãng", "https://www.nvidia.com/Download/index.aspx"),
    "amd": ("Trang tải Driver AMD Adrenalin chính hãng", "https://www.amd.com/en/support/download/drivers.html"),
    "intel": ("Trang tải Driver Intel chính hãng", "https://www.intel.com/content/www/us/en/download-center/home.html"),
}


def _run_ps_json(script: str, timeout: int = 25) -> Any:
    full = "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; " + script
    res = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", full],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=CREATE_NO_WINDOW,
    )
    out = (res.stdout or "").strip()
    if not out:
        return None
    return json.loads(out)


def scan_system_hardware() -> dict[str, Any]:
    """Scan OS, CPU, RAM, Mainboard, GPUs, Network, Audio & missing/broken driver devices."""
    ps_script = r"""
$os = Get-CimInstance Win32_OperatingSystem | Select-Object Caption, Version, OSArchitecture
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1 Name, NumberOfCores, NumberOfLogicalProcessors
$cs = Get-CimInstance Win32_ComputerSystem | Select-Object Manufacturer, Model, TotalPhysicalMemory
$mb = Get-CimInstance Win32_BaseBoard | Select-Object -First 1 Manufacturer, Product
$gpus = @(Get-CimInstance Win32_VideoController | ForEach-Object {
    $dt = ""
    if ($_.DriverDate) { try { $dt = $_.DriverDate.ToString("yyyy-MM-dd") } catch {} }
    [PSCustomObject]@{
        name = $_.Name
        driver_version = $_.DriverVersion
        driver_date = $dt
        status = $_.Status
        error_code = [int]$_.ConfigManagerErrorCode
        ram_gb = if ($_.AdapterRAM) { [math]::Round([double]$_.AdapterRAM / 1GB, 1) } else { 0 }
    }
})
$nets = @(Get-CimInstance Win32_NetworkAdapter | Where-Object { $_.PhysicalAdapter -eq $true } | ForEach-Object {
    [PSCustomObject]@{
        name = $_.Name
        manufacturer = $_.Manufacturer
        status = $_.Status
        error_code = [int]$_.ConfigManagerErrorCode
    }
})
$asked = $true
$problems = @(try { Get-CimInstance Win32_PnPEntity -ErrorAction Stop } catch { $asked = $false }) | Where-Object { $_ -and $_.ConfigManagerErrorCode -ne 0 -and $_.ConfigManagerErrorCode -ne 22 } | ForEach-Object {
    [PSCustomObject]@{
        name = $_.Name
        pnp_class = $_.PNPClass
        device_id = $_.DeviceID
        error_code = [int]$_.ConfigManagerErrorCode
    }
}
$driverCount = @(Get-CimInstance Win32_PnPSignedDriver | Where-Object { $_.InfName } | Select-Object -ExpandProperty InfName -Unique).Count
[PSCustomObject]@{
    os = $os
    cpu = $cpu
    cs = $cs
    mb = $mb
    gpus = $gpus
    nets = $nets
    problems = @($problems | Where-Object { $_ })
    problems_known = $asked
    driver_count = $driverCount
} | ConvertTo-Json -Depth 4 -Compress
"""
    raw = _run_ps_json(ps_script, timeout=30)
    if not raw or not raw.get("os"):
        raise RuntimeError("Windows không trả lời câu hỏi về máy này.")
    os_info = raw.get("os") or {}
    cpu_info = raw.get("cpu") or {}
    cs_info = raw.get("cs") or {}
    mb_info = raw.get("mb") or {}

    gpus = raw.get("gpus") or []
    if isinstance(gpus, dict):
        gpus = [gpus]
    nets = raw.get("nets") or []
    if isinstance(nets, dict):
        nets = [nets]
    problems = raw.get("problems") or []
    if isinstance(problems, dict):
        problems = [problems]

    vendor_links: list[dict[str, str]] = []
    seen_v: set[str] = set()
    for g in gpus:
        gl = str(g.get("name") or "").lower()
        for vk, (vlabel, vurl) in VENDOR_DRIVER_URLS.items():
            if (vk in gl or (vk == "amd" and "radeon" in gl)) and vk not in seen_v:
                seen_v.add(vk)
                vendor_links.append({"vendor": vk.upper(), "label": vlabel, "url": vurl})

    for p in problems:
        code = int(p.get("error_code") or 0)
        p["error_desc"] = CM_ERROR_DESCRIPTIONS.get(code, f"Lỗi thiết bị (Code {code})")

    ram_bytes = float(cs_info.get("TotalPhysicalMemory") or 0)
    ram_gb = round(ram_bytes / (1024 ** 3), 1) if ram_bytes else 0.0

    return {
        "is_admin": is_admin(),
        "os_name": str(os_info.get("Caption") or "Windows").strip(),
        "os_version": str(os_info.get("Version") or ""),
        "cpu_name": str(cpu_info.get("Name") or "").strip(),
        "cpu_cores": f"{cpu_info.get('NumberOfCores', '?')} nhân / {cpu_info.get('NumberOfLogicalProcessors', '?')} luồng",
        "ram_gb": ram_gb,
        "mainboard": f"{mb_info.get('Manufacturer', '')} {mb_info.get('Product', '')}".strip(),
        "gpus": gpus,
        "nets": nets,
        "problems": problems,
        "problem_count": len(problems),
        "problems_known": bool(raw.get("problems_known")),
        "driver_count": int(raw.get("driver_count") or 0),
        "vendor_links": vendor_links,
    }


PATIENCE = 3 * 3600  # seconds: a backup can hold 20 GB of graphics drivers, and a slow USB stick takes 10 MB of them a second
WANTS_RESTART = (3010, 1641)  # pnputil: done, but the PC has to restart
NOTHING_NEWER = 259  # pnputil: no device needs this package, or it runs one that is as new
_DISK = {39: "Ổ đĩa đã đầy.", 112: "Ổ đĩa đã đầy.", 5: "Windows không cho ghi vào thư mục đó.", 19: "Ổ đĩa đang bị khóa ghi.", 3: "Không thấy thư mục đó nữa."}


def _why_not(out: ElevatedResult, what: str) -> dict[str, Any]:
    if out.refused:
        return {"ok": False, "error": out.output}
    if out.timed_out:
        return {"ok": False, "error": f"Sau {PATIENCE // 3600} giờ Windows vẫn chưa làm xong nên app không chờ nữa. Cứ để máy chạy, lát nữa xem lại."}
    if out.code == NOT_BEGUN:
        return {"ok": False, "error": f"{what}. {out.output}"}
    return {"ok": False, "error": f"{what}. {_DISK.get(out.code, 'Xem Nhật ký để biết lý do.')}"}


def _for_task(folder: Path) -> str:
    """The folder's name for the task with administrator rights: that one sees no mapped drive letter, and a backslash right
    before the closing quote would swallow it."""
    name = os.path.realpath(folder)
    return name + "." if name.endswith("\\") and " " in name else name


def _worth_reading(output: str) -> list[str]:
    """What went well is the same line for every package, so that one is counted; the log gets the rest: faults and totals."""
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    usual, times = Counter(lines).most_common(1)[0] if lines else ("", 0)
    if times < 3:
        return lines[-25:]
    rest = [line for line, after in zip(lines, [*lines[1:], ""]) if usual not in (line, after)]  # a package's name stands before its line
    return [f"{times} × {usual}", *rest[-40:]]


def backup_all_drivers(dest_dir: str | Path, log_cb: Optional[Callable[[str], None]] = None) -> dict[str, Any]:
    """Export all installed 3rd-party Windows drivers cleanly using Microsoft pnputil."""
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    if log_cb:
        log_cb(f"▶ [Bước 4] Đang sao lưu toàn bộ Driver vào: {dest}")

    out = run_elevated(f"& pnputil.exe /export-driver * {ps_quote(_for_task(dest))}\n$script:TaskCode = $LASTEXITCODE", timeout=PATIENCE)
    for line in _worth_reading(out.output) if log_cb else []:
        log_cb(f"  {line}")
    # The folder may hold an older backup, so its files prove nothing. pnputil ends with two numbers: all packages, and those written
    counts = [int(number) for number in re.findall(r"^[^\d\n]+[ \t:：](\d+)[ \t]*$", out.output, re.MULTILINE)[-2:]]
    total, done = counts if len(counts) == 2 else (0, 0)
    if out.ok and not total:  # a Windows that ends its report in another way
        total = done = len(list(dest.rglob("*.inf")))
    if out.refused or out.timed_out or not done:
        return _why_not(out, "Không sao lưu được driver")
    if done < total:
        return {**_why_not(out, f"Mới sao lưu được {done} trên {total} gói driver"), "inf_count": done}
    return {
        "ok": True,
        "dest_dir": str(dest),
        "inf_count": done,
        "message": f"Đã sao lưu {done} gói driver vào {dest}",
    }


def restore_drivers_from_folder(
    src_dir: str | Path,
    log_cb: Optional[Callable[[str], None]] = None,
    progress: Optional[Callable[[int, int], None]] = None,
    stop: Optional[threading.Event] = None,
) -> dict[str, Any]:
    """Install backed-up .inf drivers with Microsoft's pnputil, one after the other: so it is known what became of each."""
    src = Path(src_dir)
    if not src.exists():
        return {"ok": False, "error": "Thư mục chứa driver không tồn tại."}
    # Only what a backup looks like (nv_dispi.inf_amd64_0123456789abcdef\\nv_dispi.inf): any other .inf in that folder was never installed here
    src = Path(_for_task(src))
    inf_files = [inf for inf in sorted(src.rglob("*.inf")) if inf.is_file() and re.fullmatch(r".+\.inf_\w+_[0-9a-f]{16}", inf.parent.name, re.IGNORECASE)]
    if not inf_files:
        return {"ok": False, "error": "Thư mục này không phải bản sao lưu driver. Chọn đúng thư mục mà app đã sao lưu vào."}

    total, codes, said = len(inf_files), [], []
    if log_cb:
        log_cb(f"▶ [Bước 4] Đang khôi phục {total} gói driver (.inf) từ: {src}")

    def heard(line: str) -> None:
        end = re.fullmatch(r"@@ (-?\d+) (\d+)", line)
        if end:
            codes.append(int(end[1]))
            if progress:
                progress(len(codes), total)
        elif log_cb:
            said.append(line)
            log_cb(f"  {line}")

    body = r"$n = 0" + "\nforeach ($inf in @(\n" + ",\n".join(ps_quote(inf) for inf in inf_files) + r"""
)) {
  if (Test-Stopped) { break }
  $n++
  $said = @(& pnputil.exe /add-driver $inf /install)
  $code = $LASTEXITCODE
  if ($code -notin 0, 259, 3010, 1641) {
    '{0} (0x{1:X})' -f $inf, $code
    $said | Where-Object { "$_".Trim() -and "$_" -notmatch '\d\s*$' } | Select-Object -Last 1 | ForEach-Object { "  $_" }  # why; the totals end with a number
  }
  "@@ $code $n"
}"""
    out = run_elevated(body, timeout=PATIENCE, stop=stop, on_line=heard)
    if stop is not None and stop.is_set() and not codes:
        return {"ok": False, "error": "Đã dừng."}
    if log_cb and not codes and not said and out.output:  # it did not even begin: here is why
        log_cb(f"  {out.output}")
    kept = codes.count(NOTHING_NEWER)
    gone_in = sum(code in (0, *WANTS_RESTART) for code in codes)
    turned_down = len(codes) - kept - gone_in
    if out.refused or out.timed_out or not (kept or gone_in):
        return _why_not(out, "Không cài lại được driver")
    text = f"Đã cài lại {gone_in} gói driver."
    if kept and gone_in:
        text += f" {kept} gói còn lại giữ nguyên vì máy đang có bản bằng hoặc mới hơn, hoặc không dùng tới."
    elif kept:  # who wants the older driver back is not helped by this
        text = "Driver đang dùng đều bằng hoặc mới hơn bản sao lưu nên Windows giữ nguyên. Muốn về bản cũ thì bấm Quay lại driver cũ."
    if turned_down:
        text += f" {turned_down} gói Windows không nhận, xem Nhật ký."
    if len(codes) < total:
        text += f" {total - len(codes)} gói chưa làm tới."
    if any(code in WANTS_RESTART for code in codes):
        text += " Khởi động lại máy để dùng driver vừa cài."
    good = not turned_down and len(codes) == total
    return {"ok": good, "inf_count": gone_in, "message": text, "error": "" if good else text}


def open_external_url(url: str) -> bool:
    try:
        webbrowser.open(url)
        return True
    except Exception:
        return False


def _installed_programs(winget_path: str) -> str:
    """What 'winget list' prints, in small letters. "" if it gives no answer, also not at the second try."""
    for attempt in (1, 2):
        try:
            res = subprocess.run(
                [winget_path, "list", "--accept-source-agreements"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, creationflags=CREATE_NO_WINDOW,
            )
        except (OSError, subprocess.TimeoutExpired):
            return ""
        if res.returncode == 0 and res.stdout:
            return res.stdout.lower()
        if attempt == 1:
            time.sleep(2)
    return ""


def get_winget_catalog_with_status(env: EnvInfo) -> list[dict[str, Any]]:
    """Return curated winget package list annotated with whether each app is already installed. Empty if winget does not say."""
    installed_blob = _installed_programs(env.winget_path) if env.winget_path else ""
    if not installed_blob:
        return []

    out: list[dict[str, Any]] = []
    for pkg in CURATED_WINGET_APPS:
        item = dict(pkg)
        pid_low = pkg["id"].lower()
        # Check exact winget ID or fallback exe detection for ffmpeg
        inst = pid_low in installed_blob
        if not inst and pkg["id"] == "Gyan.FFmpeg" and env.has_ffmpeg:
            inst = True
        item["installed"] = inst
        out.append(item)
    return out
