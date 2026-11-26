"""导出中心：iCal / CSV / Markdown / 打印版复习清单 / 全量备份。"""
import os
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from ..database import get_db
from ..models import DDL, DocumentFile, Exam, ReviewTask, User
from ..security import get_current_user
from ..services.exporter import (attachment_headers, build_backup_zip, export_ddl_csv, export_ddl_ics,
                                 export_ddl_markdown, export_files_csv, export_files_markdown,
                                 export_review_ics, export_review_markdown, render_review_html)
from ..services.tickets import get_user_flexible

router = APIRouter(prefix="/api/export", tags=["export"])

Status = Literal["pending", "done", "all"]


def _text(content: str, media_type: str, filename: str, fallback: str = "") -> PlainTextResponse:
    return PlainTextResponse(content, media_type=media_type, headers=attachment_headers(filename, fallback=fallback))


def _ddls(db: Session, user_id: int, status: str) -> list[DDL]:
    q = db.query(DDL).filter(DDL.user_id == user_id)
    if status != "all":
        q = q.filter(DDL.status == status)
    return q.order_by(DDL.due_at).all()


def _files(db: Session, user_id: int) -> list[DocumentFile]:
    return db.query(DocumentFile).filter_by(user_id=user_id).order_by(DocumentFile.created_at.desc()).all()


def _owned_plan(db: Session, user: User, exam_id: int) -> tuple[Exam, list[ReviewTask]]:
    """别人的计划和根本不存在的计划都按「不存在」回答，不透露这份计划在不在。"""
    exam = db.get(Exam, exam_id)
    if exam is None or exam.user_id != user.id:
        raise HTTPException(404, "计划不存在")
    tasks = db.query(ReviewTask).filter_by(exam_id=exam.id).order_by(ReviewTask.order_index).all()
    return exam, tasks


@router.get("/ddl.ics")
def ddl_ics(status: Status = "pending", user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _text(export_ddl_ics(_ddls(db, user.id, status)), "text/calendar; charset=utf-8", "zhinan-echo-ddl.ics")


@router.get("/ddl.csv")
def ddl_csv(status: Status = "pending", user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    # 开头的 BOM 是给 Excel 看的：没有它，Excel 会把 UTF-8 的中文读成乱码
    return _text("\ufeff" + export_ddl_csv(_ddls(db, user.id, status)), "text/csv; charset=utf-8",
                 "zhinan-echo-ddl.csv")


@router.get("/ddl.md")
def ddl_md(status: Status = "pending", user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _text(export_ddl_markdown(_ddls(db, user.id, status)), "text/markdown; charset=utf-8",
                 "zhinan-echo-ddl.md")


@router.get("/files.csv")
def files_csv(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _text("\ufeff" + export_files_csv(_files(db, user.id)), "text/csv; charset=utf-8",
                 "zhinan-echo-files.csv")


@router.get("/files.md")
def files_md(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _text(export_files_markdown(_files(db, user.id)), "text/markdown; charset=utf-8",
                 "zhinan-echo-files.md")


@router.get("/review-{exam_id}.ics")
def review_ics(exam_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    exam, tasks = _owned_plan(db, user, exam_id)
    return _text(export_review_ics(exam, tasks), "text/calendar; charset=utf-8",
                 f"{exam.course_name}-复习计划.ics", "zhinan-echo-review.ics")


@router.get("/review-{exam_id}.md")
def review_md(exam_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    exam, tasks = _owned_plan(db, user, exam_id)
    return _text(export_review_markdown(exam, tasks), "text/markdown; charset=utf-8",
                 f"{exam.course_name}-复习计划.md", "zhinan-echo-review.md")


@router.get("/review-print")
def review_print(exam_id: int, user: User = Depends(get_user_flexible), db: Session = Depends(get_db)):
    """打印版复习清单：前端在新标签页里用票据链接打开（带不了 Authorization 头），所以两种登录方式都接受。

    页面里的课程名、知识点都来自用户可改的数据，渲染时逐个转义；CSP sandbox 让页面即使被塞进脚本也碰不到登录态。
    """
    exam, tasks = _owned_plan(db, user, exam_id)
    return HTMLResponse(render_review_html(exam, tasks), headers={
        "Content-Security-Policy": "sandbox allow-scripts allow-modals",   # 页面自己要能调 window.print()
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    })


def _remove_file(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


@router.get("/backup.zip")
def backup_zip(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """全部学习数据打包带走。zip 先写在临时文件里，发完之后在后台删掉。"""
    path = build_backup_zip(db, user)
    return FileResponse(path, media_type="application/zip",
                        headers=attachment_headers(f"zhinan-echo-backup-{datetime.now():%Y%m%d}.zip"),
                        background=BackgroundTask(_remove_file, path))
