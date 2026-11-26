"""Assemble the offline Windows x64 distribution from verified upstream runtimes."""
import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

DESKTOP = Path(__file__).resolve().parent
REPO = DESKTOP.parent
ELECTRON = "45.5.0"
PYTHON = "3.13.17"
ELECTRON_ZIP = f"electron-v{ELECTRON}-win32-x64.zip"
PYTHON_ZIP = f"python-{PYTHON}-embed-amd64.zip"
APP_EXE = "知南·Echo.exe"
# SHA-256 entries from the Electron release checksums and the CPython release page.
RELEASES = {
    ELECTRON_ZIP: (
        f"https://github.com/electron/electron/releases/download/v{ELECTRON}/{ELECTRON_ZIP}",
        "20155c8b8aa5b1f575f3757bdf21490e0bac2f19a65a26ce9ba99bcf9f2c69bd",
    ),
    PYTHON_ZIP: (
        f"https://www.python.org/ftp/python/{PYTHON}/{PYTHON_ZIP}",
        "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38",
    ),
}


def run(args: list, cwd: Path | None = None) -> None:
    subprocess.run([str(a) for a in args], cwd=cwd, check=True)


def sha256(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def fetch(name: str, cache: Path) -> Path:
    url, digest = RELEASES[name]
    cache.mkdir(parents=True, exist_ok=True)
    archive = cache / name
    if archive.is_file() and sha256(archive) == digest:
        return archive
    with tempfile.TemporaryDirectory(dir=cache) as work:
        partial = Path(work) / name
        run(["curl", "--fail", "--location", "--silent", "--show-error",
             "--retry", "2", "--max-time", "300", "-o", partial, url])
        if sha256(partial) != digest:
            raise RuntimeError(f"{name} 的 SHA-256 校验失败")
        partial.replace(archive)
    return archive


def unpack(archive: Path, destination: Path) -> None:
    destination.mkdir()
    with ZipFile(archive) as package:
        for entry in package.infolist():
            target = (destination / entry.filename).resolve()
            if not target.is_relative_to(destination):
                raise RuntimeError(f"归档中的路径无效：{entry.filename}")
        package.extractall(destination)


def assert_amd64(path: Path) -> None:
    with path.open("rb") as source:
        header = source.read(64)
        if len(header) != 64 or header[:2] != b"MZ":
            raise RuntimeError(f"不是 PE 可执行文件：{path.name}")
        source.seek(struct.unpack_from("<I", header, 0x3C)[0])
        pe_header = source.read(6)
        if pe_header != b"PE\0\0\x64\x86":
            raise RuntimeError(f"{path.name} 不是 Windows x64 文件")


def build_frontend() -> None:
    root = REPO / "frontend"
    npm = ["cmd.exe", "/d", "/c", "npm"] if os.name == "nt" else ["npm"]
    version = subprocess.check_output(["node", "--version"], text=True).strip().lstrip("v")
    if tuple(map(int, version.split(".")[:2])) < (22, 13):
        raise RuntimeError("构建前端需要 Node.js 22.13 或更新版本")
    run(npm + ["ci"], root)
    run(npm + ["run", "build"], root)


def assemble(work: Path, cache: Path) -> Path:
    stage = work / "ZhinanEcho"
    unpack(fetch(ELECTRON_ZIP, cache), stage)
    (stage / "electron.exe").rename(stage / APP_EXE)
    resources = stage / "resources"
    default_app = resources / "default_app.asar"
    default_app.unlink(missing_ok=True)
    app_dir = resources / "app"
    app_dir.mkdir()
    for name in ("package.json", "main.cjs", "startup.html"):
        shutil.copy2(DESKTOP / name, app_dir / name)
    shutil.copytree(DESKTOP / "assets", app_dir / "assets")

    backend = resources / "echo-backend"
    backend.mkdir()
    runtime = backend / "python"
    unpack(fetch(PYTHON_ZIP, cache), runtime)
    (runtime / "python313._pth").write_text(
        "python313.zip\n.\n../site-packages\n../backend\nimport site\n", encoding="ascii",
    )
    run(["uv", "pip", "install", "--python-version", "3.13", "--python-platform", "x86_64-pc-windows-msvc",
         "--only-binary=:all:", "--require-hashes", "--link-mode", "copy", "--no-deps",
         "--target", backend / "site-packages", "--requirements", DESKTOP / "requirements-win-x64.lock"])
    # Windows searches alongside python.exe before loading DLLs needed by extension modules.
    # Ship the app-local Visual C++ runtime so PDF parsing works on a clean machine.
    for name in ("msvcp140.dll", "msvcp140_1.dll"):
        shutil.copy2(backend / "site-packages" / name, runtime / name)
    # A build includes application sources and assets only. Config and data stay on the user's machine.
    shutil.copytree(REPO / "backend" / "app", backend / "backend" / "app",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".env*"))
    shutil.copy2(REPO / "backend" / "desktop_server.py", backend / "backend" / "desktop_server.py")
    shutil.copytree(REPO / "frontend" / "dist", backend / "frontend" / "dist")
    shutil.copy2(REPO / "LICENSE", stage / "LICENSE-ZhinanEcho.txt")
    shutil.copy2(DESKTOP / "使用说明.txt", stage / "使用说明.txt")
    shutil.copy2(REPO / "docs" / "第三方组件与模型说明.md", stage / "第三方组件与模型说明.md")
    return stage


def verify(stage: Path) -> None:
    backend = stage / "resources" / "echo-backend"
    assert_amd64(stage / APP_EXE)
    assert_amd64(backend / "python" / "python.exe")
    site = backend / "site-packages"
    extensions = list(site.rglob("*.pyd"))
    if not extensions or not all((site / name).is_dir() for name in ("numpy", "pymupdf", "lxml", "langgraph", "pydantic_core")):
        raise RuntimeError("Windows Python 原生依赖不齐")
    for extension in extensions:
        assert_amd64(extension)
    front = backend / "frontend" / "dist"
    if not list((front / "assets").glob("pdf.worker.min-*.mjs")) or not (front / "index.html").is_file():
        raise RuntimeError("前端入口或 PDF worker 缺失")
    app_source = backend / "backend"
    candidates = [*app_source.rglob("*"), *(stage / "resources" / "app").rglob("*"), *front.rglob("*")]
    for file in candidates:
        if not file.is_file():
            continue
        if file.name.startswith(".env") or file.name == ".jwt_secret" or file.suffix in {".db", ".sqlite", ".log"}:
            raise RuntimeError(f"产物含本地配置或数据：{file.name}")
        if re.search(rb"\b(?:[a-f0-9]{32}\.[A-Za-z0-9]{16}|sk-[A-Za-z0-9_-]{24,})\b", file.read_bytes()):
            raise RuntimeError(f"产物有疑似凭据：{file.name}")
    print(f"已核对 Windows x64 应用、Python 和 {len(extensions)} 个原生扩展，以及前端资源。", flush=True)


def emit(stage: Path, output: Path, version: str) -> None:
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as folder:
        temp = Path(folder)
        zip_path = temp / f"ZhinanEcho-{version}-Windows-x64-Portable.zip"
        setup_path = temp / f"ZhinanEcho-{version}-Windows-x64-Setup.exe"
        run(["makensis", "-V2", f"-DOUTPUT={setup_path}", f"-DPAYLOAD={stage}",
             f"-DVERSION={version}", f"-DICON={DESKTOP / 'assets' / 'icon.ico'}", DESKTOP / "installer.nsi"])
        if setup_path.read_bytes()[:2] != b"MZ":
            raise RuntimeError("NSIS 没有生成有效的安装程序")
        with ZipFile(zip_path, "w", compression=ZIP_DEFLATED, compresslevel=5) as portable:
            for item in sorted(stage.rglob("*")):
                if item.is_file():
                    portable.write(item, item.relative_to(stage.parent).as_posix())
        with ZipFile(zip_path) as portable:
            if portable.testzip() is not None or f"ZhinanEcho/{APP_EXE}" not in portable.namelist():
                raise RuntimeError("免安装包完整性校验失败")
        for artifact in (setup_path, zip_path):
            target = output / artifact.name
            with artifact.open("rb") as source, target.open("xb") as dest:
                shutil.copyfileobj(source, dest)
            print(f"{target} ({target.stat().st_size / 1024**2:.1f} MiB), SHA256 {sha256(target)}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=REPO / "dist" / "windows")
    parser.add_argument("--cache", type=Path, default=Path.home() / ".cache" / "zhinan-echo-desktop")
    parser.add_argument("--use-existing-frontend", action="store_true", help="使用已通过检查的 frontend/dist")
    args = parser.parse_args()
    if not args.use_existing_frontend:
        build_frontend()
    version = json.loads((DESKTOP / "package.json").read_text(encoding="utf-8"))["version"]
    with tempfile.TemporaryDirectory(prefix="zhinan-windows-") as folder:
        stage = assemble(Path(folder).resolve(), args.cache.resolve())
        verify(stage)
        emit(stage, args.output.resolve(), version)


if __name__ == "__main__":
    main()
