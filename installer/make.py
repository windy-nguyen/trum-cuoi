"""Puts TrumCuoi-Setup.exe together: the installer (Setup.cs), the app, and the helper programs that another PC does not have.

    python installer/make.py <TrumCuoi.exe> <TrumCuoi-Setup.exe>

The helpers are the ones in use on this PC. They are pressed together with LZMS, which every Windows since 8 can undo itself;
ffmpeg and ffprobe are nearly the same file, so they are woven into each other and the second one costs next to nothing.
"""

from __future__ import annotations

import ctypes
import hashlib
import mmap
import os
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from importlib import metadata
from pathlib import Path

from packaging.requirements import Requirement

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))

from core import VERSION
from core.env_check import detect_environment

MB = 1 << 20
BLOCK = 64 * MB  # the most that LZMS looks back over
WEAVE = MB
CSC = Path(os.environ["SystemRoot"]) / r"Microsoft.NET\Framework64\v4.0.30319\csc.exe"

cabinet = ctypes.WinDLL("cabinet", use_last_error=True)
cabinet.CreateCompressor.argtypes = [wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
cabinet.SetCompressorInformation.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t]
cabinet.Compress.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
cabinet.CloseCompressor.argtypes = [ctypes.c_void_p]


def press(plain: bytes) -> bytes:
    tool, used, block = ctypes.c_void_p(), ctypes.c_size_t(), wintypes.DWORD(BLOCK)
    out = ctypes.create_string_buffer(len(plain) + 65536)
    good = (cabinet.CreateCompressor(5, None, ctypes.byref(tool)) and cabinet.SetCompressorInformation(tool, 1, ctypes.byref(block), 4)
            and cabinet.Compress(tool, plain, len(plain), out, len(out), ctypes.byref(used)))
    if not good:
        raise ctypes.WinError(ctypes.get_last_error())
    cabinet.CloseCompressor(tool)
    return out.raw[: used.value]


def number_of(program: Path) -> str:
    """'2026.12.12.0' from the file, "" if it carries none."""
    version, at, length = ctypes.WinDLL("version"), ctypes.c_void_p(), wintypes.UINT()
    version.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p]
    size = version.GetFileVersionInfoSizeW(str(program), None)
    box = ctypes.create_string_buffer(size or 1)
    if not (size and version.GetFileVersionInfoW(str(program), 0, size, box) and version.VerQueryValueW(box, "\\", ctypes.byref(at), ctypes.byref(length))):
        return ""
    high, low = (wintypes.DWORD * 4).from_address(at.value)[2:]
    return f"{high >> 16}.{high & 0xFFFF}.{low >> 16}.{low & 0xFFFF}" if high else ""


def python(work: Path) -> dict[str, Path]:
    """A small Python for the helpers of the app that listen, cut out pictures and speak (tools/*_cli.py, live_vietsub_worker.py).

    The Python of this PC without what they do not use. The file ._pth cuts it off from any other Python on the PC.
    """
    home, found = Path(sys.base_prefix), {}
    parts = work / "python"
    parts.mkdir()
    paths = parts / "python310._pth"
    paths.write_text("python310.zip\nDLLs\nLib\\site-packages\nimport site\n", encoding="ascii")
    library = parts / "python310.zip"
    with zipfile.ZipFile(library, "w") as pack:  # ready to run, one file instead of a thousand
        for source in (home / "Lib").rglob("*.py"):
            name = source.relative_to(home / "Lib").as_posix()
            if not re.match(r"site-packages/|test/|idlelib/|tkinter/|turtle|ensurepip/|lib2to3/|venv/|pydoc_data/|.*/tests?/", name):
                py_compile.compile(str(source), str(parts / "one.pyc"), dfile=name, optimize=0, invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
                pack.writestr(zipfile.ZipInfo(f"{name}c"), (parts / "one.pyc").read_bytes())  # without the time: the same Python gives the same file, and an update leaves it alone
    for file in (paths, library, home / "python.exe", home / "python3.dll", home / "python310.dll", home / "vcruntime140.dll", home / "vcruntime140_1.dll"):
        found[file.name] = file
    found |= {f"DLLs\\{file.name}": file for file in (home / "DLLs").iterdir() if file.suffix in (".pyd", ".dll") and not re.match(r"_tkinter|tcl|tk|_test|_ctypes_test|sqlite3|_sqlite3|_msi", file.name)}
    # Microsoft's own library, which a new PC does not have
    found |= {name: Path(os.environ["SystemRoot"]) / "System32" / name for name in ("msvcp140.dll", "msvcp140_1.dll")}

    todo, seen = ["faster-whisper", "onnxruntime", "edge-tts", "PyAudioWPatch", "Pillow", "truststore"], {"sympy", "coloredlogs"}  # these two only serve tools of onnxruntime
    while todo:
        name = todo.pop()
        if (key := re.sub(r"[-_.]+", "-", name).lower()) in seen:
            continue
        seen.add(key)
        package = metadata.distribution(name)
        for file in package.files:
            path = Path(package.locate_file(file))
            if file.parts[0] != ".." and path.is_file() and not re.search(r"(^|/)(tests?|__pycache__|include|f2py)/|\.(pyi|pyc|h|lib|pxd|pyx|c)$|_avif", file.as_posix()):
                found[f"Lib\\site-packages\\{file}".replace("/", "\\")] = path
        todo += [need.name for need in map(Requirement, package.requires or []) if not need.marker or need.marker.evaluate({"extra": ""})]
    return {f"bin\\python\\{name}": path for name, path in found.items()}


def helpers(work: Path) -> dict[str, Path]:
    """What stands in the folder bin of the installed app."""
    env = detect_environment()
    ffmpeg, ffprobe, node = (Path(os.path.realpath(found or "")) for found in (env.ffmpeg_path, env.ffprobe_path, shutil.which("node")))
    said = lambda *line: subprocess.run([str(part) for part in line], capture_output=True, text=True, check=True).stdout.split()
    source = re.search(r"https://github\.com/FFmpeg/\S+", (ffmpeg.parents[1] / "README.txt").read_text(encoding="utf-8"))[0]
    licences = work / "GIAY-PHEP.txt"
    licences.write_text(
        "Trùm Cuối dùng nguyên bản các chương trình sau của người khác:\n\n"
        f"- FFmpeg {said(ffmpeg, '-version')[2]} (ffmpeg.exe, ffprobe.exe): GNU GPL v3. Mã nguồn: {source}\n"
        f"- yt-dlp {env.yt_dlp_version} (yt-dlp.exe): The Unlicense, có kèm phần theo GNU GPL v3. Mã nguồn: https://github.com/yt-dlp/yt-dlp\n"
        f"- Node.js {said(node, '--version')[0]} (node.exe): giấy phép MIT và các giấy phép kèm theo. Mã nguồn: https://github.com/nodejs/node\n"
        "- PyMuPDF (nằm trong TrumCuoi.exe): GNU AGPL v3. Mã nguồn: https://github.com/pymupdf/PyMuPDF\n"
        + "".join(f"\n\n{'=' * 30} {name} {'=' * 30}\n\n{(folder / 'LICENSE').read_text(encoding='utf-8')}" for name, folder in (("FFmpeg", ffmpeg.parents[1]), ("Node.js", node.parent))),
        encoding="utf-8-sig")
    return {"bin\\GIAY-PHEP.txt": licences, "bin\\yt-dlp.exe": ROOT / "bin" / "yt-dlp.exe", "bin\\ffmpeg.exe": ffmpeg, "bin\\ffprobe.exe": ffprobe, "bin\\node.exe": node, **python(work)}


def program(work: Path) -> bytes:
    """Setup.cs as a program, with the version of the app."""
    about = work / "version.cs"
    numbers = ".".join(f"{VERSION}.0.0".split(".")[:4])
    about.write_text(f'using System.Reflection;\n[assembly: AssemblyVersion("{numbers}")]\n[assembly: AssemblyFileVersion("{numbers}")]\n[assembly: AssemblyInformationalVersion("{VERSION}")]\n', encoding="utf-8")
    done = work / "Setup.exe"
    said = subprocess.run([str(CSC), "/nologo", "/target:winexe", "/optimize+", "/warn:4", "/codepage:65001", f"/out:{done}", f"/win32icon:{ROOT / 'assets' / 'app.ico'}", f"/win32manifest:{HERE / 'Setup.manifest'}",
                           f"/resource:{HERE / 'hero.png'},hero.png", f"/resource:{ROOT / 'assets' / 'app.ico'},app.ico", str(HERE / "Setup.cs"), str(about)], capture_output=True, text=True)
    if said.returncode or said.stdout.strip():
        sys.exit(said.stdout or said.stderr)
    return done.read_bytes()


def look_into(path: Path) -> bytes | mmap.mmap:
    """The bytes of a file. A big one does not take the RAM for all of them."""
    with open(path, "rb") as file:
        return mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) if path.stat().st_size > MB else file.read()


def main(app: Path, target: Path) -> None:
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        files = {"TrumCuoi.exe": app, **helpers(work)}
        names, data = list(files), {name: look_into(path) for name, path in files.items()}
        listed = [f"file\t{name}\t{len(data[name])}\t{hashlib.sha256(data[name]).hexdigest()}\t{number_of(files[name])}" for name in names]

        # Pieces (file, from, to) that fill one block after the other. What had been packed before stays as it is, in small blocks
        cut = lambda name, step=WEAVE: [(name, at, min(at + step, len(data[name]))) for at in range(0, len(data[name]), step)]
        packed_before = ["TrumCuoi.exe", "bin\\yt-dlp.exe"]
        twins = sorted(cut("bin\\ffmpeg.exe") + cut("bin\\ffprobe.exe"), key=lambda piece: piece[1])
        others = sorted((name for name in names if name not in {*packed_before, "bin\\ffmpeg.exe", "bin\\ffprobe.exe"}), key=lambda name: (Path(name).suffix, name))  # alike next to alike
        blocks: list[tuple[bool, list[tuple[str, int, int]]]] = [(False, [piece]) for name in packed_before for piece in cut(name, 8 * MB)]
        room = 0
        for piece in [*twins, *(piece for name in others for piece in cut(name))]:
            size = piece[2] - piece[1]
            if size > room:
                blocks.append((True, []))
                room = BLOCK
            blocks[-1][1].append(piece)
            room -= size

        def packed(block: tuple[bool, list[tuple[str, int, int]]]) -> bytes:
            plain = b"".join(data[name][a:b] for name, a, b in block[1])
            return min(plain, press(plain), key=len) if block[0] else plain

        own, part = program(work), target.with_suffix(".part")  # the last good one stays until this one is whole
        with ThreadPoolExecutor(2) as pool, open(part, "wb") as out:
            out.write(own)
            for block, body in zip(blocks, pool.map(packed, blocks)):
                out.write(body)
                listed.append(f"block\t{len(body)}\t{sum(b - a for _, a, b in block[1])}")
                listed += [f"piece\t{names.index(name)}\t{b - a}" for name, a, b in block[1]]
            index = "\n".join(listed).encode("utf-8")
            out.write(index + len(own).to_bytes(8, "little") + len(index).to_bytes(8, "little") + b"TRUMCUOI")
        os.replace(part, target)
        print(f"{target}: {target.stat().st_size / 1e6:.0f} MB, {sum(map(len, data.values())) / 1e6:.0f} MB when installed")
        for file in data.values():
            if isinstance(file, mmap.mmap):
                file.close()


if __name__ == "__main__":
    if os.environ.get("PYTHONHASHSEED") != "0":  # else the words of a set stand in another order in the compiled files every time
        sys.exit(subprocess.run([sys.executable, *sys.argv], env={**os.environ, "PYTHONHASHSEED": "0"}).returncode)
    main(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
