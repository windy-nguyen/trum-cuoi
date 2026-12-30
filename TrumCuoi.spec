# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for Trùm Cuối (Single-file Windows EXE)."""

import sys

from PyInstaller.utils.hooks import collect_all, collect_data_files
from PyInstaller.utils.win32.versioninfo import FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo

sys.path.insert(0, SPECPATH)
from core import VERSION

numbers = tuple(int(n) for n in f"{VERSION}.0.0".split(".")[:4])
# The name that Task Manager and the properties of the file show, and the version that an update goes by
about = VSVersionInfo(
    ffi=FixedFileInfo(filevers=numbers, prodvers=numbers),
    kids=[
        StringFileInfo([StringTable("042A04B0", [StringStruct("FileDescription", "Trùm Cuối"), StringStruct("ProductName", "Trùm Cuối"), StringStruct("FileVersion", VERSION), StringStruct("ProductVersion", VERSION), StringStruct("OriginalFilename", "TrumCuoi.exe")])]),
        VarFileInfo([VarStruct("Translation", [0x042A, 1200])]),
    ],
)

datas = [
    ("ui", "ui"),
    ("assets/app.ico", "assets"),
    ("tools/whisper_worker_cli.py", "tools"),
    ("tools/onnx_rembg_cli.py", "tools"),
    ("tools/live_vietsub_worker.py", "tools"),
    ("tools/dub_tts_cli.py", "tools"),
    ("tools/site_readers", "tools/site_readers"),
    ("Vietsub_Browser_Extension", "Vietsub_Browser_Extension"),
]
binaries = []
hiddenimports = [
    "bottle",
    "proxy_tools",
    "cffi",
    "_cffi_backend",
    "clr",
    "pythonnet",
    "clr_loader",
    "webview.platforms.edgechromium",
    "webview.platforms.winforms",
    "PIL.Image",
    "PIL.ImageFilter",
    "PIL.ImageOps",
    "PIL.ImageGrab",
    "PIL.ExifTags",
    "numpy",
    "pymupdf",
    "fitz",
    "docx",
    "pptx",
    "lxml",
    "lxml.etree",
    "lxml._elementpath",
    "pdf2docx",
    "fontTools",
]

for pkg in ("webview", "pythonnet", "clr_loader"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

# Critical: python-docx and python-pptx load default XML templates at runtime
for pkg in ("docx", "pptx", "pdf2docx", "pymupdf"):
    datas += [(file, place) for file, place in collect_data_files(pkg) if "mupdf-devel" not in place]  # those are for writing programs in C

excludes = [
    "cv2",  # tools/little_cv2.py stands in for it
    "tkinter",
    "_tkinter",
    "scipy",
    "skimage",
    "matplotlib",
    "pandas",
    "sympy",
    "pypdf",
    "xlsxwriter",
    "yt_dlp",
    "faster_whisper",
    "ctranslate2",
    "onnxruntime",
    "av",
    "soundfile",
    "huggingface_hub",
    "tokenizers",
    "nvidia",
    "PyQt5",
    "PyQt6",
    "PySide2",
    "PySide6",
    "pytest",
    "unittest",
]

a = Analysis(
    ["main.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=1,
)

# Strip unused 25+ MB opencv_videoio_ffmpeg DLL (pdf2docx only uses cv2 image/contour ops)
a.binaries = [b for b in a.binaries if "opencv_videoio_ffmpeg" not in b[0].lower()]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="TrumCuoi",
    version=about,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon="assets/app.ico",
)
