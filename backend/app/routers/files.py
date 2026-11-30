"""资料库路由：批量上传（大小上限、查重、解析 + 自动标签 + 向量化）、列表筛选、改标签、删除、预览、下载。

安全上的几个要点：
- 预览 / 下载可以用「短时票据」认证（iframe、img、新标签页带不了 Authorization 头），
  票据只认人；这份文件是不是这个人的，仍然在每个接口里校验。
- 预览的内容类型只按白名单设置，绝不返回 text/html；其余类型一律当作附件下载。
- 上传时边写边计数，超过上限立刻停止并删除临时文件；解析在线程池里做，不阻塞事件循环。
- 文件名里认出的截止时间只作为提示返回（ddl_hint），由用户确认后再进看板。
"""
import json
import os
import re
import uuid
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..config import settings
from ..database import get_db
from ..models import Chunk, Course, DocumentFile, User
from ..security import get_current_user
from ..services.ingest import filename_ddl_hint, get_or_create_course, ingest_file, reindex_file
from ..services.parser import SUPPORTED_EXT
from ..services.slides import SlidePreviewError, preview_path, render_slide_preview
from ..services.tickets import get_user_flexible
from ..services.vector_store import vector_store

router = APIRouter(prefix="/api/files", tags=["files"])

MAX_FILES_PER_REQUEST = 30
DOC_TYPES = ("课件", "试题", "笔记", "论文", "资料")

# 预览允许内嵌显示的类型 → 内容类型。别的类型不内嵌（防止上传的文件被当成网页执行）
_PREVIEW_MIME = {
    "pdf": "application/pdf",
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
    "txt": "text/plain; charset=utf-8", "text": "text/plain; charset=utf-8",
    "md": "text/plain; charset=utf-8", "markdown": "text/plain; charset=utf-8",
}
_SAFE_HEADERS = {"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=300"}


def _ext_of(filename: str) -> str:
    return os.path.splitext(filename or "")[1].lower().lstrip(".")


def _file_out(f: DocumentFile, outline_limit: int = 60) -> dict:
    tags = f.tags_dict()
    outline = [o.get("title", "") for o in f.outline_list()]
    return {
        "id": f.id, "filename": f.filename, "file_type": f.file_type,
        "size": f.size or 0, "size_kb": round((f.size or 0) / 1024, 1),
        "course_id": f.course_id,
        "course": f.course.name if f.course else "未分类",
        "tags": {"course": tags.get("course", ""), "type": tags.get("type", ""),
                 "keywords": tags.get("keywords", []), "sections": tags.get("sections", [])},
        # 下面三个是给旧的前端代码留的扁平字段
        "type": tags.get("type", ""), "keywords": tags.get("keywords", []),
        "sections": tags.get("sections", []),
        "outline": outline[:outline_limit],
        "chunk_count": f.chunk_count, "status": f.status or "ready", "error": f.error or "",
        "created_at": f.created_at.isoformat() if f.created_at else "",
        "content_preview": (f.content[:500] + "…") if len(f.content or "") > 500 else (f.content or ""),
        "has_file": bool(f.stored_path and os.path.exists(f.stored_path)),
    }


def _owned_course(db: Session, user: User, course_id: Optional[int]) -> Optional[Course]:
    """course_id 必须是这个用户自己的课程；给了别人的课程 id 视为不存在。"""
    if course_id is None:
        return None
    course = db.get(Course, course_id)
    if course is None or course.user_id != user.id:
        raise HTTPException(status_code=404, detail="课程不存在")
    return course


# ───────────────────────── 上传 ─────────────────────────

async def _save_upload(f: UploadFile, user: User) -> tuple[str | None, str]:
    """把上传的文件写到用户的目录里，边写边计数。返回 (路径, 错误说明)；出错时没有留下文件。"""
    ext = os.path.splitext(f.filename or "")[1].lower()
    if ext not in SUPPORTED_EXT:
        return None, f"暂不支持的格式 {ext or '(无扩展名)'}，支持 PDF / Word / PPT / TXT / Markdown / 图片"
    dest_dir = os.path.join(settings.data_dir, "uploads", str(user.id))
    os.makedirs(dest_dir, exist_ok=True)
    stored = os.path.join(dest_dir, f"{uuid.uuid4().hex}{ext}")
    limit = settings.max_upload_mb * 1024 * 1024
    size = 0
    try:
        with open(stored, "wb") as out:
            while True:
                chunk = await f.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > limit:
                    await f.close()
                    os.unlink(stored)
                    return None, f"文件超过 {settings.max_upload_mb}MB 限制"
                out.write(chunk)
        if size == 0:
            os.unlink(stored)
            return None, "文件内容为空，无法解析"
    except Exception:  # noqa: BLE001
        if os.path.exists(stored):
            os.unlink(stored)
        raise
    finally:
        await f.close()
    return stored, ""


@router.post("/upload")
async def upload(files: list[UploadFile] = File(...), course_id: Optional[int] = Form(None),
                 course_name: Optional[str] = Form(None),
                 allow_duplicate: int = Form(0), user: User = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    """批量上传：解析 → 自动标签 → 分块 → 向量化，逐个文件返回结果。

    同名同大小的文件默认视为重复（allow_duplicate=1 时强制收录）。
    解析不出正文的文件不收录，并在 error 里说明原因——不留下「假成功」的记录。
    """
    return await upload_documents(db, user, files, course_id, course_name, allow_duplicate)


async def upload_documents(db: Session, user: User, files: list[UploadFile],
                           course_id: int | None = None, course_name: str | None = None,
                           allow_duplicate: int = 0):
    if len(files) > MAX_FILES_PER_REQUEST:
        raise HTTPException(status_code=413, detail=f"一次最多上传 {MAX_FILES_PER_REQUEST} 个文件")
    course = _owned_course(db, user, course_id)
    forced_name = course.name if course else ((course_name or "").strip()[:40] or None)
    results = []
    for f in files:
        stored = None
        filename = os.path.basename(f.filename or "未命名")
        try:
            stored, err = await _save_upload(f, user)
            if err:
                results.append({"filename": filename, "ok": False, "error": err, "size_kb": 0})
                continue
            size = os.path.getsize(stored)
            if not allow_duplicate:
                dup = db.query(DocumentFile).filter_by(user_id=user.id, filename=filename, size=size).first()
                if dup is not None:
                    os.unlink(stored)
                    where = dup.course.name if dup.course else "未分类"
                    results.append({"filename": filename, "ok": False, "size_kb": round(size / 1024, 1),
                                    "error": f"资料库里已经有这份文件了（{where}）"})
                    continue
            doc = await ingest_file(db, user.id, stored, filename,
                                    forced_course_name=forced_name)
            out = _file_out(doc)
            result = {"filename": filename, "ok": True, "file": out, "size_kb": out["size_kb"],
                      "status": out["status"], "error": "", "tags": out["tags"],
                      "message": "已解析全文，并自动打好了标签"}
            hint_title, hint_due = filename_ddl_hint(filename)
            if hint_due:
                # 只作为提示：由用户在界面上确认后再加入看板，同时透传课程归属避免变成未分类
                result["ddl_hint"] = {
                    "title": hint_title or filename,
                    "due_at": hint_due.isoformat(),
                    "course_id": out["course_id"],
                    "course": out["course"] if out["course_id"] else "",
                }
            results.append(result)
        except ValueError as exc:
            # 解析不了（空文件、扫描版、旧版 Office…）：ingest_file 没有留下任何记录
            if stored and os.path.exists(stored):
                os.unlink(stored)
            results.append({"filename": filename, "ok": False, "error": str(exc)[:200], "size_kb": 0})
        except Exception:  # noqa: BLE001
            import logging
            logging.getLogger("zhinan.files").exception("资料入库失败：%s", filename)
            db.rollback()
            if stored and os.path.exists(stored):
                os.unlink(stored)
            results.append({"filename": filename, "ok": False, "size_kb": 0,
                            "error": "入库时出了点问题，请稍后重试或换一个文件"})
    return {"results": results,
            "succeeded": sum(1 for r in results if r["ok"]),
            "failed": sum(1 for r in results if not r["ok"])}


class NoteCreateIn(BaseModel):
    title: str = Field(..., min_length=1, max_length=100)
    content: str = Field(..., min_length=1, max_length=200000)
    course_id: Optional[int] = None
    course_name: str = Field(default="", max_length=40)
    doc_type: str = Field(default="笔记", max_length=12)


_INVALID_FNAME_RE = re.compile(r'[\\/:*?"<>|\r\n\t]+')


def _safe_note_filename(title: str) -> str:
    clean = _INVALID_FNAME_RE.sub("-", (title or "").strip())
    clean = re.sub(r"\s+", " ", clean).strip(" ._-")
    if clean.lower().endswith(".markdown"):
        clean = clean[:-9].strip(" ._-")
    elif clean.lower().endswith(".md"):
        clean = clean[:-3].strip(" ._-")
    clean = (clean or "学习笔记")[:72]
    return f"{clean}.md"


@router.post("/note", status_code=201)
async def create_note(body: NoteCreateIn, user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    """站内新建 Markdown 笔记（或将助教精讲回复一键存为课程笔记），落盘并完整解析入库。"""
    doc_type = (body.doc_type or "笔记").strip()
    if doc_type not in DOC_TYPES:
        raise HTTPException(status_code=400, detail=f"资料类型只能是：{' / '.join(DOC_TYPES)}")
    raw_content = (body.content or "").strip()
    if not raw_content:
        raise HTTPException(status_code=400, detail="笔记内容不能为空")
    course = _owned_course(db, user, body.course_id)
    forced_name = course.name if course else ((body.course_name or "").strip()[:40] or None)
    clean_title = (body.title or "").strip()[:80]
    filename = _safe_note_filename(clean_title)
    md_text = raw_content if raw_content.startswith("# ") else f"# {clean_title}\n\n{raw_content}\n"

    dest_dir = os.path.join(settings.data_dir, "uploads", str(user.id))
    os.makedirs(dest_dir, exist_ok=True)
    stored = os.path.join(dest_dir, f"{uuid.uuid4().hex}.md")
    try:
        with open(stored, "w", encoding="utf-8") as out:
            out.write(md_text)
        doc = await ingest_file(
            db, user.id, stored, filename,
            forced_course_name=forced_name,
            forced_doc_type=doc_type,
        )
    except ValueError as exc:
        if os.path.exists(stored):
            os.unlink(stored)
        raise HTTPException(status_code=400, detail=str(exc)[:200]) from exc
    except Exception as exc:  # noqa: BLE001
        import logging
        logging.getLogger("zhinan.files").exception("保存笔记入库失败：%s", filename)
        db.rollback()
        if os.path.exists(stored):
            os.unlink(stored)
        raise HTTPException(status_code=500, detail="保存笔记时出了点问题，请稍后重试") from exc
    return {"ok": True, "file": _file_out(doc)}


# ───────────────────────── 列表 ─────────────────────────

def _haystack(f: DocumentFile) -> str:
    tags = f.tags_dict()
    return " ".join([f.filename or "", tags.get("course") or "", " ".join(tags.get("keywords") or []),
                     " ".join(tags.get("sections") or []),
                     " ".join(o.get("title", "") for o in f.outline_list())]).lower()


@router.get("")
def list_files(course_id: Optional[int] = None, q: str = "", type: str = "", status: str = "",
               user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """资料列表。可按课程、关键词（文件名 / 章节 / 关键词标签）、类型、解析状态筛选。

    summary 永远按这个用户的全部资料统计，不随筛选变化（筛选项和计数要稳定）。
    """
    everything = db.query(DocumentFile).filter_by(user_id=user.id).order_by(DocumentFile.created_at.desc()).all()
    kw, typ, st = q.strip().lower(), type.strip(), status.strip()
    items = []
    for f in everything:
        if course_id and f.course_id != course_id:
            continue
        tags = f.tags_dict()
        if typ and (tags.get("type") or "") != typ:
            continue
        if st and (f.status or "ready") != st:
            continue
        if kw and kw not in _haystack(f):
            continue
        items.append(f)

    courses: dict[str, int] = {}
    types: dict[str, int] = {}
    statuses: dict[str, int] = {}
    for f in everything:
        name = f.course.name if f.course else "未分类"
        courses[name] = courses.get(name, 0) + 1
        t = f.tags_dict().get("type") or "资料"
        types[t] = types.get(t, 0) + 1
        s = f.status or "ready"
        statuses[s] = statuses.get(s, 0) + 1
    return {
        "items": [_file_out(f, 8) for f in items], "total": len(items),
        "summary": {
            "total": len(everything),
            "courses": [{"id": c.id, "name": c.name, "count": courses.get(c.name, 0)}
                        for c in db.query(Course).filter_by(user_id=user.id).all() if courses.get(c.name)],
            "types": [{"name": k, "count": v} for k, v in sorted(types.items(), key=lambda x: -x[1])],
            "statuses": [{"name": k, "count": v} for k, v in statuses.items()],
        },
    }


def _get_owned_file(file_id: int, user: User, db: Session) -> DocumentFile:
    f = db.get(DocumentFile, file_id)
    if f is None or f.user_id != user.id:
        raise HTTPException(status_code=404, detail="文件不存在")
    if not f.stored_path or not os.path.exists(f.stored_path):
        raise HTTPException(status_code=404, detail="原始文件不存在（可能已被清理）")
    return f


# ───────────────────────── 预览 / 下载 ─────────────────────────

@router.get("/{file_id}/preview")
def preview_file(file_id: int, user: User = Depends(get_user_flexible), db: Session = Depends(get_db)):
    """在线预览：PDF、图片、纯文本内嵌显示；其他类型当作附件下载（不在浏览器里渲染）。

    可以带 Authorization 头，也可以用 ?u=&t= 票据（iframe / img 里用）。
    """
    f = _get_owned_file(file_id, user, db)
    mime = _PREVIEW_MIME.get(_ext_of(f.filename))
    headers = dict(_SAFE_HEADERS)
    if mime is None:
        return FileResponse(f.stored_path, media_type="application/octet-stream",
                            filename=f.filename, headers=headers)
    return FileResponse(f.stored_path, media_type=mime, content_disposition_type="inline", headers=headers)


@router.get("/{file_id}/slide-preview")
def slide_preview(file_id: int, user: User = Depends(get_user_flexible), db: Session = Depends(get_db)):
    """Render the original slide layout while preserving download and text preview."""
    f = _get_owned_file(file_id, user, db)
    if _ext_of(f.filename) not in ("ppt", "pptx"):
        raise HTTPException(415, "这项预览仅支持 PPT 和 PPTX 课件")
    try:
        pdf = render_slide_preview(f.stored_path)
    except SlidePreviewError as exc:
        raise HTTPException(503, str(exc)) from exc
    return FileResponse(pdf, media_type="application/pdf", content_disposition_type="inline", headers=_SAFE_HEADERS)


@router.get("/{file_id}/download")
def download_file(file_id: int, user: User = Depends(get_user_flexible), db: Session = Depends(get_db)):
    """下载原始文件（FileResponse 会对非 ASCII 文件名使用 RFC 5987 的 filename* 编码）。"""
    f = _get_owned_file(file_id, user, db)
    return FileResponse(f.stored_path, media_type="application/octet-stream", filename=f.filename,
                        headers=_SAFE_HEADERS)


@router.get("/{file_id}")
def file_detail(file_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    f = db.get(DocumentFile, file_id)
    if f is None or f.user_id != user.id:
        raise HTTPException(status_code=404, detail="文件不存在")
    out = _file_out(f)
    out["content"] = f.content
    return out


# ───────────────────────── 改标签 / 删除 ─────────────────────────

class FilePatchIn(BaseModel):
    course_id: Optional[int] = None
    course_name: str = Field(default="", max_length=40)
    doc_type: str = Field(default="", max_length=12)
    keywords: Optional[list[str]] = None
    reparse: bool = False


@router.patch("/{file_id}")
async def update_file(file_id: int, body: FilePatchIn, user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    """改一份资料的标签：课程（选已有课程或新建）、类型、关键词。换了课程会重建索引。"""
    f = db.get(DocumentFile, file_id)
    if f is None or f.user_id != user.id:
        raise HTTPException(status_code=404, detail="文件不存在")
    tags = f.tags_dict()
    course_changed = False
    if body.course_name.strip():
        course = get_or_create_course(db, user.id, body.course_name.strip())
        f.course_id = course.id if course else None
        tags["course"] = course.name if course else ""
        course_changed = True
    elif "course_id" in body.model_fields_set:
        course = _owned_course(db, user, body.course_id)
        f.course_id = course.id if course else None
        tags["course"] = course.name if course else ""
        course_changed = True
    if body.doc_type:
        if body.doc_type not in DOC_TYPES:
            raise HTTPException(status_code=400, detail=f"资料类型只能是：{' / '.join(DOC_TYPES)}")
        tags["type"] = body.doc_type
    if body.keywords is not None:
        clean = [str(k).strip()[:16] for k in body.keywords if str(k).strip()][:10]
        tags["keywords"] = clean
    f.tags = json.dumps(tags, ensure_ascii=False)
    db.commit()
    if course_changed or body.reparse:
        try:
            await reindex_file(db, f)
        except Exception:  # noqa: BLE001
            import logging
            logging.getLogger("zhinan.files").exception("改标签后重建索引失败 file_id=%s", file_id)
            raise HTTPException(status_code=500, detail="标签已保存，但重建索引没有成功；检索可能还按原来的课程归类")
    return _file_out(f)


@router.delete("/{file_id}")
def delete_file(file_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    f = db.get(DocumentFile, file_id)
    if f is None or f.user_id != user.id:
        raise HTTPException(status_code=404, detail="文件不存在")
    db.query(Chunk).filter_by(file_id=f.id).delete(synchronize_session=False)
    vector_store.remove_file(user.id, f.id)
    if f.stored_path and os.path.exists(f.stored_path):
        os.unlink(f.stored_path)
    if f.stored_path and _ext_of(f.filename) in ("ppt", "pptx"):
        preview_path(Path(f.stored_path)).unlink(missing_ok=True)
    db.delete(f)
    db.commit()
    return {"ok": True}
