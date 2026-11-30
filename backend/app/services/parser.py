"""文档解析：PDF / DOCX / PPTX / TXT / Markdown / 图片(OCR可选) / 旧版 DOC / PPT。

解析产出全文 + 章节结构 outline（用于复习知识树与引用定位），再按章节分块。

诚实原则：取不到正文就让 ParsedDoc.text 为空，并在 note 里写明原因，由入库环节如实告诉用户。
以前的做法是用「文件名 + 大小 + 路径」拼一段占位文本冒充正文：资料库里写着「已解析归档」，
实际什么都搜不到，占位文本还会进检索索引、被当成引用来源。资料库越大，这种空壳越误导人。
"""
import json
import logging
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from ..config import settings
from . import paddle_ocr

logger = logging.getLogger("zhinan.parser")

SUPPORTED_EXT = {".pdf", ".doc", ".docx", ".ppt", ".pptx",
                 ".txt", ".md", ".markdown", ".text",
                 ".jpg", ".jpeg", ".png"}


@dataclass
class ParsedDoc:
    text: str = ""
    outline: list[dict] = field(default_factory=list)   # [{title, page, section}]
    pages: dict[int, str] = field(default_factory=dict)  # page -> text
    ocr_used: bool = False
    note: str = ""      # 没取到正文时给用户看的原因；取到了正文就为空

    def page_of(self, offset: int) -> int:
        """根据全文偏移定位页码。"""
        acc = 0
        for page in sorted(self.pages):
            acc += len(self.pages[page])
            if offset < acc:
                return page
        return max(self.pages) if self.pages else 1


def parse_pdf(path: str) -> ParsedDoc:
    import pymupdf  # PyMuPDF 新包名
    outline_flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    doc = ParsedDoc()
    has_images = False
    try:
        with pymupdf.open(path) as pdf:
            if pdf.needs_pass:
                return ParsedDoc(note="这份 PDF 设了打开密码")
            total_pages = len(pdf)
            empty_image_pages: list[int] = []
            # 第一遍：先对全部页提取文字层与标题（极快），避免一页纯插图/封面误触发整本 PDF OCR
            for i, page in enumerate(pdf, start=1):
                txt = page.get_text("text").strip()
                if not txt:
                    page_has_img = bool(page.get_images())
                    has_images = has_images or page_has_img
                    if page_has_img:
                        empty_image_pages.append(i)
                doc.pages[i] = txt
                # 用字号识别标题行
                for block in page.get_text("dict", flags=outline_flags)["blocks"]:
                    for line in block.get("lines", []):
                        sizes = [s["size"] for s in line.get("spans", []) if s["text"].strip()]
                        if not sizes:
                            continue
                        line_text = "".join(s["text"] for s in line["spans"]).strip()
                        if _looks_like_heading(line_text) and max(sizes) >= 14 and len(line_text) <= 40:
                            doc.outline.append({"title": line_text, "page": i, "section": line_text})

            # 仅当整份 PDF 缺乏有效文字层（疑似扫描件）时，才对无文字页执行 OCR
            raw_non_ws = sum(len(re.sub(r"\s+", "", t)) for t in doc.pages.values())
            needs_ocr = (
                (raw_non_ws == 0 or (total_pages > 1 and raw_non_ws / total_pages < 10))
                and _ocr_available()
            )
            if needs_ocr:
                target_pages = empty_image_pages or [i for i in range(1, total_pages + 1) if not doc.pages.get(i)]
                for i in target_pages[:20]:
                    try:
                        doc.pages[i] = _run_ocr_page(pdf[i - 1])
                        doc.ocr_used = True
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("PDF 第 %s 页 OCR 失败：%s: %s", i, type(exc).__name__, exc)
                        break
    except Exception as exc:  # noqa: BLE001
        logger.warning("PDF 打不开，读不出正文：%s → %s: %s",
                       os.path.basename(path), type(exc).__name__, exc)
        return ParsedDoc(note="PDF 打不开，可能已经损坏或不是标准的 PDF 文件")

    doc.text = "\n".join(doc.pages.get(i, "") for i in sorted(doc.pages))
    non_ws = len(re.sub(r"\s+", "", doc.text))
    if non_ws == 0 or (len(doc.pages) > 1 and non_ws / len(doc.pages) < 10):
        # 纯图片页、或者每页只有页码这类零星文字：按「没有正文」处理，不拿几行页码充数
        doc.text = ""
        return ParsedDoc(note=_pdf_note(doc, non_ws, has_images))
    return doc


def _pdf_note(doc: ParsedDoc, non_ws: int, has_images: bool) -> str:
    """PDF 没有正文时，给出最贴近的原因。"""
    if doc.ocr_used:
        return "OCR 没有从这份 PDF 里识别出文字"
    if non_ws == 0 and not has_images:
        return "这份 PDF 里没有可复制的文字"
    reason = "每一页只有页码之类的零星文字，多半是扫描件" if non_ws else "没有文字层，多半是扫描件（每页都是图片）"
    if not _ocr_available():
        reason += "；服务器没有安装 OCR 引擎，读不出图片里的文字"
    return reason


def _parse_docx_xml_fallback(path: str) -> ParsedDoc | None:
    """当 WPS 生成的 .docx 含有悬空关系（如缺失 userCustomization/customUI.xml）导致 python-docx 报错时，
    直接从压缩包的 word/document.xml 提取段落正文。"""
    import zipfile
    import xml.etree.ElementTree as ET
    try:
        with zipfile.ZipFile(path) as zf:
            if "word/document.xml" not in zf.namelist():
                return None
            root = ET.fromstring(zf.read("word/document.xml"))
    except Exception:  # noqa: BLE001
        return None
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    lines: list[str] = []
    for para in root.iter(f"{ns}p"):
        text = "".join(t.text or "" for t in para.iter(f"{ns}t")).strip()
        if text:
            lines.append(text)
    if not lines:
        return None
    doc = ParsedDoc(text="\n".join(lines), pages={1: "\n".join(lines)})
    return doc


def parse_docx(path: str) -> ParsedDoc:
    doc = ParsedDoc()
    try:
        from docx import Document
        d = Document(path)
    except KeyError as exc:
        # 常见于 WPS 导出的 docx（_rels 引用了不存在的 customUI.xml）：降级直读 word/document.xml
        logger.warning("DOCX 关系表异常，改用 XML 兜底读取：%s → %s", os.path.basename(path), exc)
        fallback = _parse_docx_xml_fallback(path)
        if fallback is not None:
            return fallback
        return ParsedDoc(note="Word 文档打不开，可能已经损坏、不是标准的 .docx，或者设了密码")
    except Exception as exc:  # noqa: BLE001
        logger.warning("DOCX 打不开：%s → %s: %s", os.path.basename(path), type(exc).__name__, exc)
        return ParsedDoc(note="Word 文档打不开，可能已经损坏、不是标准的 .docx，或者设了密码")
    lines: list[str] = []
    for para in d.paragraphs:
        style = (para.style.name or "").lower()
        text = para.text.strip()
        if not text:
            continue
        if "heading" in style or "标题" in style:
            doc.outline.append({"title": text, "page": 1, "section": text})
        lines.append(text)
    # 表格里的字也算正文：课表、成绩单、试卷的得分点经常只出现在表格里
    for table in d.tables:
        for row in table.rows:
            cells, seen = [], []
            for cell in row.cells:
                tc = getattr(cell, "_tc", None)
                if tc is not None and any(tc is s for s in seen):
                    continue            # 合并单元格会在同一行里重复出现
                seen.append(tc)
                if cell.text.strip():
                    cells.append(cell.text.strip())
            if cells:
                lines.append("\t".join(cells))
    doc.text = "\n".join(lines)
    if not doc.text.strip():
        return ParsedDoc(note="Word 文档里没有可复制的文字（可能只有图片）")
    doc.pages[1] = doc.text
    return doc


def parse_pptx(path: str) -> ParsedDoc:
    doc = ParsedDoc()
    try:
        from pptx import Presentation
        prs = Presentation(path)
    except Exception as exc:  # noqa: BLE001
        logger.warning("PPTX 打不开：%s → %s: %s", os.path.basename(path), type(exc).__name__, exc)
        return ParsedDoc(note="PPT 打不开，可能已经损坏、不是标准的 .pptx，或者设了密码")
    for i, slide in enumerate(prs.slides, start=1):
        lines = _slide_texts(slide.shapes)
        try:
            # 演讲者备注：一页只有几个词的幻灯片，讲稿往往才是有用的内容
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
                note = slide.notes_slide.notes_text_frame.text.strip()
                if note:
                    lines.append(note)
        except Exception:  # noqa: BLE001
            pass
        if lines:
            doc.outline.append({"title": lines[0], "page": i, "section": lines[0]})
        doc.pages[i] = "\n".join(lines)
    doc.text = "\n".join(doc.pages.get(i, "") for i in sorted(doc.pages))
    if not doc.text.strip():
        return ParsedDoc(note="PPT 里没有可复制的文字（可能只有图片）")
    return doc


def _slide_texts(shapes) -> list[str]:
    """一页幻灯片上的全部文字：文本框、表格，组合形状里的也要递归取出来。"""
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    lines: list[str] = []
    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            lines.extend(_slide_texts(shape.shapes))
            continue
        if getattr(shape, "has_text_frame", False):
            for para in shape.text_frame.paragraphs:
                t = "".join(run.text for run in para.runs).strip()
                if t:
                    lines.append(t)
        if getattr(shape, "has_table", False):
            for row in shape.table.rows:
                cells = [c.text.strip() for c in row.cells]
                if any(cells):
                    lines.append("\t".join(cells))
    return lines


def parse_plain(path: str) -> ParsedDoc:
    doc = ParsedDoc()
    with open(path, "rb") as f:
        raw = f.read()
    text = None
    # Windows 记事本导出的中文 TXT 多半是 GBK；带 BOM 的才是 UTF-16
    if not raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        for enc in ("utf-8-sig", "gb18030"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
    if text is None:
        text = raw.decode("utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8",
                          errors="ignore")
    doc.text = text
    for m in re.finditer(r"^#{1,4}\s+(.+)$", text, re.M):
        doc.outline.append({"title": m.group(1).strip(), "page": 1, "section": m.group(1).strip()})
    doc.pages[1] = doc.text
    if not doc.text.strip():
        return ParsedDoc(note="文本文件是空的，或者只有空白")
    return doc


def parse_image(path: str) -> ParsedDoc:
    if not _ocr_available():
        return ParsedDoc(note="图片里的文字需要 OCR 识别，服务器没有安装 OCR 引擎")
    doc = ParsedDoc()
    try:
        doc.pages[1] = _run_ocr_image(path).strip()
    except Exception as exc:  # noqa: BLE001
        logger.warning("图片 OCR 失败：%s → %s: %s", os.path.basename(path), type(exc).__name__, exc)
        return ParsedDoc(note="图片识别（OCR）失败，没有取到文字")
    doc.text = doc.pages[1]
    doc.ocr_used = True
    if not doc.text.strip():
        return ParsedDoc(note="OCR 没有从图片里识别出文字")
    return doc


# -------------------- 旧版 Office 格式 --------------------
def _office_to_temp(path: str, target_ext: str) -> str:
    """用本机 Microsoft Office（通过 pywin32/win32com）把旧版 .doc/.ppt 另存为 docx/pptx。
    成功返回临时文件路径；失败抛出 ValueError（只写进日志，不回给用户）。"""
    ext = os.path.splitext(path)[1].lower()
    if target_ext == ".docx" and ext != ".doc":
        raise ValueError(f"仅支持 .doc 转 .docx：{ext}")
    if target_ext == ".pptx" and ext != ".ppt":
        raise ValueError(f"仅支持 .ppt 转 .pptx：{ext}")
    try:
        import win32com.client  # type: ignore
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"未安装 pywin32：{type(exc).__name__}") from exc
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=target_ext)
    tmp.close()
    try:
        if target_ext == ".docx":
            word = win32com.client.DispatchEx("Word.Application")
            word.Visible = False
            try:
                d = word.Documents.Open(os.path.abspath(path))
                d.SaveAs(tmp.name, FileFormat=16)  # 16 = wdFormatDocumentDefault (.docx)
                d.Close(False)
            finally:
                word.Quit()
        else:
            ppt = win32com.client.DispatchEx("PowerPoint.Application")
            try:
                pres = ppt.Presentations.Open(os.path.abspath(path), WithWindow=False)
                pres.SaveAs(tmp.name, 24)      # 24 = ppSaveAsOpenXMLPresentation (.pptx)
                pres.Close()
            finally:
                try:
                    ppt.Quit()
                except Exception:  # noqa: BLE001
                    pass
    except Exception as exc:  # noqa: BLE001
        try:
            os.unlink(tmp.name)
        except OSError:
            pass
        raise ValueError(f"本机 Office 转换失败：{type(exc).__name__}") from exc
    return tmp.name


def parse_doc(path: str) -> ParsedDoc:
    """旧版 .doc：能转就转（仅 Windows + Office），转不了就如实说读不出，不再拼占位文本。"""
    tmp_path: str | None = None
    try:
        tmp_path = _office_to_temp(path, ".docx")
        return parse_docx(tmp_path)
    except ValueError as first:
        logger.info(".doc 转换没有成功：%s", first)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    return ParsedDoc(note="旧版 .doc 格式读不出正文：需要 Microsoft Office 转存（服务器不是 Windows 或没装 Office），"
                         "请先另存为 .docx 再上传")


def parse_ppt(path: str) -> ParsedDoc:
    """旧版 PPT 先用 LibreOffice 转换，Windows 上也可使用本机 PowerPoint。"""
    from .slides import SlidePreviewError, legacy_ppt_as_pptx

    try:
        with legacy_ppt_as_pptx(path) as modern:
            return parse_pptx(modern)
    except SlidePreviewError as exc:
        logger.info("LibreOffice 转换旧版 PPT 未完成：%s", exc)
        if os.name != "nt":
            return ParsedDoc(note=f"旧版 PPT 转换未完成：{exc}。也可另存为 PPTX 后上传")
    tmp_path: str | None = None
    try:
        tmp_path = _office_to_temp(path, ".pptx")
        return parse_pptx(tmp_path)
    except ValueError as first:
        logger.info(".ppt 转换没有成功：%s", first)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    return ParsedDoc(note="旧版 .ppt 格式读不出正文：需要 Microsoft Office 转存（服务器不是 Windows 或没装 Office），"
                         "请先另存为 .pptx 再上传")


PARSERS = {
    ".pdf": parse_pdf,
    ".docx": parse_docx, ".doc": parse_doc,
    ".pptx": parse_pptx, ".ppt": parse_ppt,
    ".txt": parse_plain, ".md": parse_plain, ".markdown": parse_plain,
    ".text": parse_plain,
    ".jpg": parse_image, ".jpeg": parse_image, ".png": parse_image,
}


def parse_file(path: str) -> ParsedDoc:
    """解析一份文件。取不到正文不抛异常：text 为空、note 写明原因，交给入库环节如实反馈。"""
    ext = os.path.splitext(path)[1].lower()
    parser = PARSERS.get(ext)
    if parser is None:
        raise ValueError(f"暂不支持的文件格式：{ext or '(无扩展名)'}")
    return parser(path)


# ---------------- 分块 ----------------

def chunk_document(parsed: ParsedDoc, max_len: int = 600, overlap: int = 80) -> list[dict]:
    """按章节切块：无章节结构时按滑动窗口。每块 {text, page, section}。

    第一个标题之前的开篇内容（封面说明、前言、导言）也要切进来——以前直接丢掉了。
    """
    chunks: list[dict] = []
    positions = []
    search_from = 0
    for item in parsed.outline:
        idx = parsed.text.find(item["title"], search_from)
        if idx < 0:
            continue
        positions.append((idx, item["section"]))
        search_from = idx + 1
    if not positions or positions[0][0] > 0:
        positions.insert(0, (0, ""))     # 第一个标题前面的内容单独成段
    positions.append((len(parsed.text), None))
    for i in range(len(positions) - 1):
        start, section = positions[i]
        end = positions[i + 1][0]
        seg = parsed.text[start:end].strip()
        if not seg:
            continue
        cursor = 0
        for piece in _split_long(seg, max_len, overlap):
            # 块在原文里的位置决定页码：引用里的「第 N 页」要能对上原文
            at = seg.find(piece, cursor)
            if at >= 0:
                cursor = at
            chunks.append({"text": piece, "section": section or "", "page": parsed.page_of(start + max(at, 0))})
    return chunks


def _split_long(text: str, max_len: int, overlap: int) -> list[str]:
    text = text.strip()
    if len(text) <= max_len:
        return [text]
    pieces, start = [], 0
    while start < len(text):
        end = min(start + max_len, len(text))
        # 尽量在句号/换行处断开
        if end < len(text):
            for punct in ("。", "\n", "；", "！", "？", ". "):
                cut = text.rfind(punct, start + max_len // 2, end)
                if cut > 0:
                    end = cut + 1
                    break
        pieces.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return [p for p in pieces if p]


# ---------------- OCR ----------------
def _ocr_available() -> bool:
    if settings.ocr_python:
        return os.path.isfile(settings.ocr_python) and os.access(settings.ocr_python, os.X_OK)
    return paddle_ocr.available()


def _run_ocr_page(page) -> str:
    pix = page.get_pixmap(dpi=150)
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
        pix.save(f.name)
        try:
            return _run_ocr_image(f.name)
        finally:
            os.unlink(f.name)


def _ocr_subprocess_env() -> dict[str, str]:
    keep = ("PATH", "HOME", "USER", "LANG", "LC_ALL", "TMPDIR", "TEMP", "TMP",
            "SYSTEMROOT", "WINDIR", "PADDLEOCR_HOME", "XDG_CACHE_HOME")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env.setdefault("OMP_NUM_THREADS", "2")
    env.setdefault("OPENBLAS_NUM_THREADS", "2")
    return env


def _run_ocr_image(path: str) -> str:
    if not settings.ocr_python:
        return paddle_ocr.read_text(path)
    worker = Path(__file__).with_name("paddle_ocr.py")
    result = subprocess.run(
        [settings.ocr_python, str(worker), path],
        check=True,
        capture_output=True,
        encoding="utf-8",
        env=_ocr_subprocess_env(),
        timeout=60,
    )
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    if not lines:
        return ""
    return json.loads(lines[-1])


def _looks_like_heading(text: str) -> bool:
    return bool(re.match(r"^(第?[一二三四五六七八九十百\d]+[章节讲单元部分篇]|\d+(\.\d+)*\s+\S+|[一二三四五六七八九十]+[、.．]\S+)", text))
