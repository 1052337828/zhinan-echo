"""Generate and cache static PPTX previews with LibreOffice Impress."""

import logging
import os
import shutil
import signal
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from lxml import etree

logger = logging.getLogger("zhinan.slides")
_convert_lock = Lock()
_MAX_EXPANDED_BYTES = 256 * 1024 * 1024
_MAX_PDF_BYTES = 100 * 1024 * 1024
_TIMEOUT_SECONDS = 45
_PPTX_FILTER = "pptx:Impress MS PowerPoint 2007 XML"
_OLE_HEADER = bytes.fromhex("D0CF11E0A1B11AE1")
_PDF_FILTER = 'pdf:impress_pdf_Export:{"ExportHiddenSlides":{"type":"boolean","value":"true"}}'
_RELS_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_OFFICE_PROFILE = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
 <item oor:path="/org.openoffice.Office.Common/Security/Scripting">
  <prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop>
 </item>
</oor:items>
"""


class SlidePreviewError(Exception):
    pass


def preview_path(source: Path) -> Path:
    return source.with_name(f"{source.name}.layout-v1.pdf")


def _copy_presentation(source: Path, target: Path) -> None:
    """Remove external references before the renderer opens the presentation."""
    with ZipFile(source) as deck, ZipFile(target, "w", compression=ZIP_DEFLATED) as clean:
        parts = deck.infolist()
        if sum(part.file_size for part in parts) > _MAX_EXPANDED_BYTES:
            raise SlidePreviewError("课件解压后过大，暂时无法生成预览")
        if "ppt/presentation.xml" not in deck.namelist():
            raise SlidePreviewError("无法读取这份 PPTX 课件")
        for part in parts:
            if not part.filename.endswith(".rels"):
                with deck.open(part) as src, clean.open(part.filename, "w") as dst:
                    shutil.copyfileobj(src, dst)
                continue
            original = deck.read(part)
            relationships = etree.fromstring(original, parser=etree.XMLParser(resolve_entities=False, no_network=True))
            modified = False
            for rel in list(relationships):
                if rel.tag == f"{{{_RELS_NS}}}Relationship" and (
                    rel.get("TargetMode", "").lower() == "external"
                    or rel.get("Type", "").endswith("/vbaProject")
                ):
                    relationships.remove(rel)
                    modified = True
            clean.writestr(part.filename, etree.tostring(relationships, encoding="utf-8", xml_declaration=True)
                           if modified else original)


def _office_convert(executable: str, folder: Path, presentation: Path,
                    export_filter: str, extension: str) -> Path:
    profile = folder / "profile"
    user_profile = profile / "user"
    user_profile.mkdir(parents=True)
    (user_profile / "registrymodifications.xcu").write_text(_OFFICE_PROFILE, encoding="utf-8")
    # Do not pass database, signing, or model credentials to the renderer.
    env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "LANG", "LC_ALL") if key in os.environ}
    env.update(HOME=str(folder), TMPDIR=str(folder), TEMP=str(folder), TMP=str(folder))
    args = [executable, f"-env:UserInstallation={profile.as_uri()}", "--headless", "--norestore",
            "--convert-to", export_filter, "--outdir", str(folder), str(presentation)]
    with subprocess.Popen(args, cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, start_new_session=os.name == "posix") as process:
        try:
            status = process.wait(timeout=_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            if os.name == "posix":
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            else:
                process.kill()
            raise SlidePreviewError("课件排版预览超时，请稍后重试") from None
    result = presentation.with_suffix(extension)
    if status or not result.is_file() or result.stat().st_size == 0:
        raise SlidePreviewError("暂时无法转换这份课件")
    return result


@contextmanager
def _renderer():
    executable = shutil.which("soffice") or shutil.which("libreoffice")
    if not executable:
        raise SlidePreviewError("服务器尚未安装 LibreOffice Impress")
    if not _convert_lock.acquire(timeout=4):
        raise SlidePreviewError("其他课件正在转换，请稍后重试")
    try:
        yield executable
    finally:
        _convert_lock.release()


def _copy_legacy_presentation(source: Path, target: Path) -> None:
    with source.open("rb") as stream:
        if stream.read(len(_OLE_HEADER)) != _OLE_HEADER:
            raise SlidePreviewError("文件不是可读取的旧版 PPT")
        stream.seek(0)
        with target.open("wb") as destination:
            shutil.copyfileobj(stream, destination)


@contextmanager
def legacy_ppt_as_pptx(path: str):
    """Convert a binary PowerPoint deck in a temporary directory for text extraction."""
    with tempfile.TemporaryDirectory(prefix="echo-legacy-ppt-") as temp:
        folder = Path(temp)
        source = folder / "slides.ppt"
        try:
            _copy_legacy_presentation(Path(path), source)
            with _renderer() as executable:
                modern = _office_convert(executable, folder, source, _PPTX_FILTER, ".pptx")
        except OSError as exc:
            raise SlidePreviewError("旧版 PPT 转换失败") from exc
        yield str(modern)


def render_slide_preview(path: str) -> Path:
    source = Path(path).resolve()
    cached = preview_path(source)
    modified_at = source.stat().st_mtime_ns
    if cached.is_file() and cached.stat().st_mtime_ns >= modified_at:
        return cached

    try:
        with _renderer() as executable:
            if cached.is_file() and cached.stat().st_mtime_ns >= modified_at:
                return cached
            # Keep temporary and final files on the same filesystem for atomic publication.
            with tempfile.TemporaryDirectory(prefix=".slide-preview-", dir=source.parent) as temporary:
                folder = Path(temporary)
                presentation = folder / f"slides{source.suffix.lower()}"
                if presentation.suffix == ".ppt":
                    _copy_legacy_presentation(source, presentation)
                else:
                    _copy_presentation(source, presentation)
                pdf = _office_convert(executable, folder, presentation, _PDF_FILTER, ".pdf")
                with pdf.open("rb") as stream:
                    if pdf.stat().st_size > _MAX_PDF_BYTES or stream.read(5) != b"%PDF-":
                        raise SlidePreviewError("课件预览转换失败")
                if source.stat().st_mtime_ns != modified_at:
                    raise SlidePreviewError("课件已更新，请重新打开预览")
                pdf.replace(cached)
        return cached
    except (BadZipFile, OSError, RuntimeError, etree.XMLSyntaxError) as exc:
        logger.warning("幻灯片预览转换失败: %s", type(exc).__name__)
        raise SlidePreviewError("暂时无法生成这份课件的版式预览") from exc
