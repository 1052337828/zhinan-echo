"""导出中心：iCal(DDL / 复习计划 → 手机日历) / CSV+Markdown(资料目录、DDL 清单) / 打印版复习清单 / 全量备份。"""
import csv
import html
import io
import json
import logging
import os
import re
import tempfile
import unicodedata
import zipfile
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote

from sqlalchemy.orm import Session

from ..config import settings
from ..models import (ChatMessage, ChatSession, Course, DDL, DocumentFile, Exam, Notification,
                      ReviewTask, User)

logger = logging.getLogger("zhinan.exporter")

CRLF = "\r\n"
PRODID = "-//ZhinanEcho//Echo//CN"
_WEEKDAYS = "一二三四五六日"
_PRIORITY_LABELS = {"high": "高", "medium": "中", "low": "低"}
_FILE_STATUS = {"ready": "已解析", "parsing": "解析中", "failed": "解析失败"}
# 订阅日历只保留最近这些天里的考试和复习日：更早的早就没有意义，留着只会把日历塞满
FEED_HISTORY_DAYS = 30


# ---------------- iCal 基础 ----------------

def _ics_escape(s: str) -> str:
    """RFC 5545 文本值转义：反斜杠、分号、逗号、换行（换行转义后一行里就不会再有真正的换行）。"""
    text = str(s or "")
    for raw, escaped in (("\\", "\\\\"), (";", "\\;"), (",", "\\,"), ("\r\n", "\\n"), ("\r", "\\n"), ("\n", "\\n")):
        text = text.replace(raw, escaped)
    return text


def _fold(line: str, limit: int = 75) -> list[str]:
    """RFC 5545 折行：每行最多 75 个字节（UTF-8），续行以一个空格开头，而且不能把一个汉字从字节中间切开。"""
    data = line.encode("utf-8")
    if len(data) <= limit:
        return [line]
    out: list[str] = []
    start, room = 0, limit                                   # 第一行可以用满 limit 个字节，续行要留 1 个给空格
    while start < len(data):
        end = min(start + room, len(data))
        while end > start and end < len(data) and (data[end] & 0xC0) == 0x80:   # 切在了多字节字符中间：退到字符开头
            end -= 1
        piece = data[start:end].decode("utf-8")
        out.append((" " + piece) if out else piece)
        start, room = end, limit - 1
    return out


def _ics_utc(dt: datetime) -> str:
    """库里的时间是不带时区的本地时间：补上本地时区再换成 UTC，写成 RFC 5545 的 ...Z。"""
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _calendar(name: str, events: list[list[str]], extra: list[str] | None = None) -> str:
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:{PRODID}", "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
             f"X-WR-CALNAME:{_ics_escape(name)}"]
    lines += extra or []
    for event in events:
        lines += event
    lines.append("END:VCALENDAR")
    return CRLF.join(piece for line in lines for piece in _fold(line)) + CRLF


def _alarm(text: str, trigger: str) -> list[str]:
    return ["BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{_ics_escape(text)}", f"TRIGGER:{trigger}", "END:VALARM"]


def _all_day_event(uid: str, day: date, summary: str, description: str, stamp: str,
                   alarms: list[tuple[str, str]], status: str = "CONFIRMED") -> list[str]:
    """全天事件：从 day 的 0 点到次日 0 点（RFC 5545 的 DTEND 不含当天）。"""
    lines = ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{stamp}",
             f"DTSTART;VALUE=DATE:{day:%Y%m%d}", f"DTEND;VALUE=DATE:{day + timedelta(days=1):%Y%m%d}",
             f"SUMMARY:{_ics_escape(summary)}"]
    if description:
        lines.append(f"DESCRIPTION:{_ics_escape(description)}")
    lines.append(f"STATUS:{status}")
    for trigger, text in alarms:
        lines += _alarm(text, trigger)
    lines.append("END:VEVENT")
    return lines


def _ddl_event(d: DDL, stamp: str, with_detail: bool = True) -> list[str]:
    """一条 DDL → 一个日历事件。UID 固定为 zhinan-ddl-<id>@echo：改了时间或标题后重新订阅，日历里是同一条被更新。"""
    course = d.course.name if d.course else ""
    title = d.title or ""
    summary = f"⏰ {title}" + (f" · {course}" if course else "")
    # 只写了日期的截止时间按「当天 23:59」存：这种是全天事件，其余按具体时刻算一个 30 分钟的事件
    all_day = (d.due_at.hour, d.due_at.minute) == (23, 59)
    lines = ["BEGIN:VEVENT", f"UID:zhinan-ddl-{d.id}@echo", f"DTSTAMP:{stamp}",
             f"LAST-MODIFIED:{_ics_utc(d.created_at) if d.created_at else stamp}"]
    if all_day:
        lines += [f"DTSTART;VALUE=DATE:{d.due_at:%Y%m%d}",
                  f"DTEND;VALUE=DATE:{d.due_at + timedelta(days=1):%Y%m%d}"]
        alarms = [("-P1D", f"明天截止：{title}")]
    else:
        lines += [f"DTSTART:{d.due_at:%Y%m%dT%H%M%S}",            # 浮动时间：按设备所在的本地时区理解
                  f"DTEND:{d.due_at + timedelta(minutes=30):%Y%m%dT%H%M%S}"]
        alarms = [("-P1D", f"明天截止：{title}"), ("-PT1H", f"1小时后截止：{title}")]
    lines.append(f"SUMMARY:{_ics_escape(summary)}")
    if with_detail:
        note = (d.detail or "").strip()
        description = "\n".join(part for part in (f"课程：{course}" if course else "", note) if part)
        lines.append(f"DESCRIPTION:{_ics_escape(description)}")
    lines.append(f"STATUS:{'COMPLETED' if d.status == 'done' else 'CONFIRMED'}")
    for trigger, text in alarms:
        lines += _alarm(text, trigger)
    lines.append("END:VEVENT")
    return lines


def export_ddl_ics(ddls: list[DDL], name: str = "知南·Echo DDL", with_detail: bool = True) -> str:
    """DDL → iCal 文件。with_detail=False 时只留标题和课程（给不需要备注的订阅日历用）。"""
    stamp = _ics_utc(datetime.now())
    return _calendar(name, [_ddl_event(d, stamp, with_detail) for d in ddls])


def _topic_text(topic) -> str:
    if not isinstance(topic, dict):
        return str(topic or "")
    return " · ".join(str(topic.get(k) or "").strip() for k in ("chapter", "section", "point")
                     if str(topic.get(k) or "").strip())


def export_review_ics(exam: Exam, tasks: list[ReviewTask]) -> str:
    """复习计划 → iCal：每个有知识点的日子一个全天事件，外加考试当天的全天事件（提前两天提醒）。"""
    stamp = _ics_utc(datetime.now())
    course = exam.course_name or "复习"
    events = []
    for t in sorted(tasks, key=lambda x: x.order_index):
        topics = t.topics_list()
        if not topics:
            continue
        listing = "\n".join(f"{i}. {_topic_text(tp)}" for i, tp in enumerate(topics, start=1))
        events.append(_all_day_event(f"zhinan-review-{t.id}@echo", t.day.date(),
                                     f"复习 · {course} · {len(topics)} 个知识点", listing, stamp, [],
                                     "COMPLETED" if t.done else "CONFIRMED"))
    events.append(_all_day_event(f"zhinan-exam-{exam.id}@echo", exam.exam_date.date(), f"考试 · {course}",
                                 "", stamp, [("-P2D", f"后天考试：{course}")]))
    return _calendar(f"{course} 复习计划", events)


def export_feed_ics(ddls: list[DDL], exams: list[Exam], tasks: list[ReviewTask]) -> str:
    """订阅日历的内容：待办 DDL、考试、还没完成的复习日。

    这个地址靠一个保密链接访问，而且会长期留在用户的手机日历里：只放任务名、课程名和时间，
    不放备注、知识点等正文。
    """
    stamp = _ics_utc(datetime.now())
    since = datetime.now().date() - timedelta(days=FEED_HISTORY_DAYS)
    events = [_ddl_event(d, stamp, with_detail=False) for d in ddls]
    by_exam: dict[int, list[ReviewTask]] = {}
    for t in tasks:
        by_exam.setdefault(t.exam_id, []).append(t)
    for exam in exams:
        course = exam.course_name or "复习"
        days = sorted((t for t in by_exam.get(exam.id, []) if not t.done and t.topics_list()
                       and t.day.date() >= since), key=lambda x: x.order_index)
        for t in days:
            events.append(_all_day_event(f"zhinan-review-{t.id}@echo", t.day.date(),
                                         f"复习 · {course} · {len(t.topics_list())} 个知识点", "", stamp, []))
        if exam.exam_date.date() >= since:
            events.append(_all_day_event(f"zhinan-exam-{exam.id}@echo", exam.exam_date.date(), f"考试 · {course}",
                                         "", stamp, [("-P2D", f"后天考试：{course}")]))
    return _calendar("知南·Echo", events, ["X-PUBLISHED-TTL:PT6H"])


# ---------------- 下载响应头 ----------------

def _ascii_name(filename: str) -> str:
    """把文件名里能转成 ASCII 的部分留下来（保留扩展名），其余换成下划线。"""
    stem, ext = os.path.splitext(filename)
    stem = unicodedata.normalize("NFKD", stem).encode("ascii", "ignore").decode()
    stem = re.sub(r"[^A-Za-z0-9._ -]+", "_", stem).strip(" ._") or "download"
    return stem[:80] + (ext if ext.isascii() else "")


def attachment_headers(filename: str, inline: bool = False, fallback: str = "") -> dict:
    """下载 / 内联显示要带的 Content-Disposition。

    响应头只能用 latin-1 编码：把中文文件名直接拼进去，Starlette 编码时会抛异常，整个响应变成 500。
    所以 filename= 放一个纯 ASCII 的兜底名（给只认它的旧客户端），中文原名按 RFC 5987 写进 filename*。
    纯 ASCII 的文件名不需要两份，只写 filename=。
    """
    filename = os.path.basename(str(filename or "").replace("\\", "/")) or "download"
    ascii_name = fallback or _ascii_name(filename)
    disposition = "inline" if inline else "attachment"
    if ascii_name == filename:
        return {"Content-Disposition": f'{disposition}; filename="{ascii_name}"'}
    return {"Content-Disposition": f'{disposition}; filename="{ascii_name}"; ' + "filename*=UTF-8''" + quote(filename, safe="")}


# ---------------- CSV / Markdown ----------------

def _csv_safe(value) -> str:
    """防公式注入：以 = + - @ 或制表符、回车开头的单元格前面加一个单引号，表格软件会把它当纯文本。"""
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


def _csv_text(header: list[str], rows: list[list]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(header)
    for row in rows:
        writer.writerow([_csv_safe(cell) for cell in row])
    return buf.getvalue()


def _course_name(obj) -> str:
    return obj.course.name if getattr(obj, "course", None) else ""


def export_ddl_csv(ddls: list[DDL]) -> str:
    rows = [[d.title, _course_name(d), d.due_at.strftime("%Y-%m-%d %H:%M"),
             _PRIORITY_LABELS.get(d.priority, d.priority), "已完成" if d.status == "done" else "待办", d.detail or ""]
            for d in ddls]
    return _csv_text(["标题", "课程", "截止时间", "优先级", "状态", "备注"], rows)


def _left_phrase(due: datetime, now: datetime) -> str:
    days = (due.date() - now.date()).days
    if days < 0:
        return f"已过期 {-days} 天"
    return "今天截止" if days == 0 else f"还有 {days} 天"


def export_ddl_markdown(ddls: list[DDL]) -> str:
    now = datetime.now()
    todo = sorted((d for d in ddls if d.status == "pending"), key=lambda x: x.due_at)
    done = sorted((d for d in ddls if d.status != "pending"), key=lambda x: x.due_at)
    lines = ["# 我的 DDL 清单", "",
             f"> 导出时间：{now:%Y-%m-%d %H:%M}　共 {len(ddls)} 条（待办 {len(todo)}，已完成 {len(done)}）", ""]
    for label, group in (("待办", todo), ("已完成", done)):
        if not group:
            continue
        lines += [f"## {label}（{len(group)}）", ""]
        for d in group:
            course = f"（{_course_name(d)}）" if _course_name(d) else ""
            when = f"{d.due_at:%m月%d日} 周{_WEEKDAYS[d.due_at.weekday()]} {d.due_at:%H:%M}（{_left_phrase(d.due_at, now)}）"
            lines.append(f"- **{d.title}**{course}　⏰ {when}　优先级：{_PRIORITY_LABELS.get(d.priority, d.priority)}")
        lines.append("")
    return "\n".join(lines)


def export_files_csv(files: list[DocumentFile]) -> str:
    rows = []
    for f in files:
        tags = f.tags_dict()
        rows.append([
            f.filename,
            _course_name(f) or "未分类",
            tags.get("type", ""),
            round(f.size / 1024, 1),
            len(f.outline_list()),
            "、".join(tags.get("keywords", [])),
            _FILE_STATUS.get(f.status, f.status or ""),
            f.created_at.strftime("%Y-%m-%d %H:%M") if f.created_at else "",
        ])
    return _csv_text(["文件名", "课程", "类型", "大小(KB)", "章节数", "关键词", "解析状态", "入库时间"], rows)


def export_files_markdown(files: list[DocumentFile]) -> str:
    lines = ["# 我的资料目录", "", f"> 导出时间：{datetime.now():%Y-%m-%d %H:%M}，共 {len(files)} 份资料", ""]
    by_course: dict[str, list] = {}
    for f in files:
        by_course.setdefault(_course_name(f) or "未分类", []).append(f)
    for course, fs in by_course.items():
        lines.append(f"## {course}")
        lines.append("")
        for f in fs:
            tags = f.tags_dict()
            status = _FILE_STATUS.get(f.status, f.status or "")
            status_text = f"，{status}" if status else ""
            lines.append(f"- **{f.filename}**（{tags.get('type', '资料')}，{round(f.size / 1024, 1)}KB{status_text}）")
            if tags.get("sections"):
                lines.append(f"  - 章节：{'、'.join(tags['sections'][:8])}")
            if tags.get("keywords"):
                lines.append(f"  - 关键词：{'、'.join(tags['keywords'][:8])}")
        lines.append("")
    return "\n".join(lines)


def export_review_markdown(exam: Exam, tasks: list[ReviewTask]) -> str:
    lines = [
        f"# {exam.course_name} 复习计划",
        "",
        f"> 考试日期：{exam.exam_date:%Y-%m-%d} 周{_WEEKDAYS[exam.exam_date.weekday()]}　"
        f"导出时间：{datetime.now():%Y-%m-%d %H:%M}",
        "",
    ]
    total = sum(len(t.topics_list()) for t in tasks)
    done = sum(len(t.topics_list()) for t in tasks if t.done)
    lines.append(f"**进度：{done}/{total} 知识点（{round(done * 100 / total, 1) if total else 0}%）**")
    lines.append("")
    for t in sorted(tasks, key=lambda x: x.order_index):
        mark = "[x]" if t.done else "[ ]"
        lines.append(f"## {mark} {t.day:%m月%d日} 周{_WEEKDAYS[t.day.weekday()]}（第{t.order_index + 1}天）")
        for topic in t.topics_list():
            lines.append(f"- {_topic_text(topic)}")
        lines.append("")
    return "\n".join(lines)


# ---------------- 打印版复习清单 ----------------

_PRINT_CSS = """
* { box-sizing: border-box; }
body { margin: 0 auto; padding: 36px 28px 56px; max-width: 860px; color: #2b2530; background: #fff;
  font-family: "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif;
  font-size: 15px; line-height: 1.75; -webkit-print-color-adjust: exact; print-color-adjust: exact; }
header { border-bottom: 2px solid #7B4B9A; padding-bottom: 14px; margin-bottom: 20px; break-inside: avoid; }
.brand { margin: 0 0 4px; color: #7B4B9A; font-size: 13px; letter-spacing: 2px; }
h1 { margin: 0 0 6px; font-size: 26px; color: #5a3a75; }
h2 { margin: 0 0 8px; font-size: 17px; color: #5a3a75; break-after: avoid; page-break-after: avoid; }
.meta { margin: 0 0 10px; color: #6f6779; font-size: 14px; }
.bar { height: 8px; border-radius: 99px; background: #efe8f5; overflow: hidden; }
.bar span { display: block; height: 100%; background: #7B4B9A; border-radius: 99px; }
.tree { background: #faf7fd; border: 1px solid #e6dcef; border-radius: 10px; padding: 12px 18px; margin-bottom: 20px; }
.tree ol { margin: 4px 0 0; padding-left: 20px; }
.tree li { margin: 2px 0; }
.day { border: 1px solid #e6dcef; border-radius: 10px; padding: 12px 16px; margin-bottom: 14px;
  break-inside: avoid; page-break-inside: avoid; }
.day > h2 { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 10px; }
.day ul { list-style: none; margin: 0; padding: 0; }
.day li { padding: 4px 0; border-top: 1px dashed #efe8f5; }
.tag { color: #6f6779; font-size: 13px; font-weight: normal; }
.cb { display: inline-block; width: 13px; height: 13px; border: 1.6px solid #6b5b7a; border-radius: 3px;
  background: #fff; margin-right: 8px; vertical-align: -2px; flex: none; }
.done .cb { background: #7B4B9A; border-color: #7B4B9A; }
.done li { color: #8a8392; text-decoration: line-through; }
.empty, .note { margin: 6px 0 0; color: #6f6779; font-size: 14px; }
footer { margin-top: 24px; color: #9a93a3; font-size: 12px; text-align: center; }
@page { size: A4; margin: 14mm 14mm 16mm; }
@media print { body { padding: 0; max-width: none; font-size: 12.5px; } .day { padding: 10px 14px; } }
"""


def _e(value) -> str:
    """进 HTML 之前一律转义：课程名、知识点、备注都是用户可以改的文本。"""
    return html.escape(str(value if value is not None else ""), quote=True)


def render_review_html(exam: Exam, tasks: list[ReviewTask]) -> str:
    """打印版复习清单：顶部是知识树概览和进度，之后每天一节，每个知识点前面一个方框，打印出来可以直接打勾。"""
    tasks = sorted(tasks, key=lambda x: x.order_index)
    course = exam.course_name or "复习"
    total = sum(len(t.topics_list()) for t in tasks)
    done = sum(len(t.topics_list()) for t in tasks if t.done)
    percent = round(done * 100 / total, 1) if total else 0
    exam_day = exam.exam_date
    days_to_exam = (exam_day.date() - datetime.now().date()).days

    tree = []
    for chapter in exam.tree():
        if not isinstance(chapter, dict):
            tree.append(f"<li>{_e(chapter)}</li>")
            continue
        sections = []
        for section in chapter.get("sections") or []:
            if not isinstance(section, dict):
                continue
            name = str(section.get("name") or "").strip()
            points = [str(p).strip() for p in (section.get("points") or []) if str(p or "").strip()]
            sections.append(f"{name}（{'、'.join(points)}）" if name and points else (name or "、".join(points)))
        body = "；".join(s for s in sections if s)
        tree.append(f"<li><b>{_e(chapter.get('chapter') or '')}</b>{_e('：' + body) if body else ''}</li>")

    days = []
    for t in tasks:
        topics = t.topics_list()
        label = f"{t.day.month}月{t.day.day}日 周{_WEEKDAYS[t.day.weekday()]}"
        items = "".join(f'<li><span class="cb"></span>{_e(_topic_text(tp))}</li>' for tp in topics)
        extra = f'<p class="note">{_e(t.note)}</p>' if t.note else ""
        days.append(
            f'<section class="day{" done" if t.done else ""}">'
            f'<h2><span class="cb"></span>{_e(label)}'
            f'<span class="tag">第 {t.order_index + 1} 天 · {len(topics)} 个知识点</span></h2>'
            + (f"<ul>{items}</ul>" if items else '<p class="empty">这一天没有安排知识点</p>')
            + extra + "</section>")

    exam_label = f"考试日期：{exam_day:%Y-%m-%d} 周{_WEEKDAYS[exam_day.weekday()]}"
    if days_to_exam > 0:
        exam_label += f"（还有 {days_to_exam} 天）"
    return (
        "<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<title>{_e(course)} 复习计划 · {_e(settings.app_name)}</title>"
        f"<style>{_PRINT_CSS}</style></head><body>"
        "<header>"
        f"<p class=\"brand\">{_e(settings.app_name)}</p>"
        f"<h1>{_e(course)} 复习计划</h1>"
        f"<p class=\"meta\">{_e(exam_label)}　·　共 {len(tasks)} 天　·　{total} 个知识点　·　已完成 {done} / {total}</p>"
        f"<div class=\"bar\"><span style=\"width:{percent}%\"></span></div>"
        "</header>"
        "<section class=\"tree\"><h2>知识树概览</h2>"
        + (f"<ol>{''.join(tree)}</ol>" if tree else "<p class=\"empty\">这份计划还没有知识树。</p>")
        + "</section>"
        "<main>" + "".join(days) + "</main>"
        f"<footer>由 {_e(settings.app_name)} 生成 · 打印或另存为 PDF 后，可以直接在纸上打勾</footer>"
        "<script>window.print && setTimeout(function () { window.print(); }, 500);</script>"
        "</body></html>")


# ---------------- 全量备份 ----------------

def _iso(dt: datetime | None) -> str | None:
    return dt.strftime("%Y-%m-%d %H:%M:%S") if dt else None


def _json_field(raw: str | None, default):
    """库里以 JSON 字符串存放的字段：能解析就按数组 / 对象导出，解析不了就原样按字符串导出。"""
    try:
        return json.loads(raw) if raw else default
    except (TypeError, ValueError):
        return raw


def _backup_filename(f: DocumentFile) -> str:
    """压缩包里的文件名：<资料编号>_<原文件名>。去掉路径和压缩软件 / Windows 不认的字符。"""
    name = os.path.basename((f.filename or "").replace("\\", "/"))
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name).strip(" .") or "file"
    stem, ext = os.path.splitext(name)
    return f"{f.id}_{stem[:80]}{ext[:16]}"


def backup_data(db: Session, user: User) -> tuple[dict, list[tuple[str, str]]]:
    """data.json 的内容，以及要打包的原始文件 [(服务器上的路径, 压缩包内的路径)]。

    不导出密码哈希，也不导出用户设置（里面有模型 API Key 和日历订阅令牌）。
    """
    user_id = user.id
    courses = db.query(Course).filter_by(user_id=user_id).order_by(Course.id).all()
    course_names = {c.id: c.name for c in courses}
    files = db.query(DocumentFile).filter_by(user_id=user_id).order_by(DocumentFile.id).all()
    ddls = db.query(DDL).filter_by(user_id=user_id).order_by(DDL.id).all()
    exams = db.query(Exam).filter_by(user_id=user_id).order_by(Exam.id).all()
    sessions = db.query(ChatSession).filter_by(user_id=user_id).order_by(ChatSession.id).all()
    messages = db.query(ChatMessage).filter_by(user_id=user_id).order_by(ChatMessage.id).all()
    notes = db.query(Notification).filter_by(user_id=user_id).order_by(Notification.id).all()
    tasks = db.query(ReviewTask).filter(ReviewTask.user_id == user_id,
                                        ReviewTask.exam_id.in_([e.id for e in exams] or [0])).order_by(ReviewTask.id).all()

    data_root = os.path.realpath(settings.data_dir)
    payloads: list[tuple[str, str]] = []
    file_entries = []
    for f in files:
        entry = {
            "id": f.id, "filename": f.filename, "file_type": f.file_type, "size": f.size,
            "course_id": f.course_id, "course": course_names.get(f.course_id, ""),
            "tags": _json_field(f.tags, {}), "outline": _json_field(f.outline, []),
            "chunk_count": f.chunk_count, "status": f.status, "error": f.error or "",
            "created_at": _iso(f.created_at), "backup_path": None,
        }
        path = os.path.realpath(f.stored_path) if f.stored_path else ""
        # 只打包数据目录里的文件：库里的路径万一被改过，也不能把服务器上别的文件带走
        if path.startswith(data_root + os.sep) and os.path.isfile(path):
            entry["backup_path"] = f"files/{_backup_filename(f)}"
            payloads.append((path, entry["backup_path"]))
        file_entries.append(entry)

    data = {
        "app": settings.app_name, "schema_version": 1, "exported_at": _iso(datetime.now()),
        "user": {"username": user.username, "nickname": user.nickname, "email": user.email,
                 "created_at": _iso(user.created_at)},
        "courses": [{"id": c.id, "name": c.name, "color": c.color, "created_at": _iso(c.created_at)}
                    for c in courses],
        "files": file_entries,
        "ddls": [{"id": d.id, "title": d.title, "detail": d.detail, "due_at": _iso(d.due_at),
                  "course_id": d.course_id, "course": course_names.get(d.course_id, ""), "priority": d.priority,
                  "status": d.status, "source": d.source, "created_at": _iso(d.created_at)} for d in ddls],
        "exams": [{"id": e.id, "course_id": e.course_id, "course_name": e.course_name,
                   "exam_date": _iso(e.exam_date), "knowledge_tree": _json_field(e.knowledge_tree, []),
                   "created_at": _iso(e.created_at)} for e in exams],
        "review_tasks": [{"id": t.id, "exam_id": t.exam_id, "day": _iso(t.day), "topics": _json_field(t.topics, []),
                          "done": bool(t.done), "note": t.note, "order_index": t.order_index} for t in tasks],
        "chat_sessions": [{"id": s.id, "title": s.title, "created_at": _iso(s.created_at),
                           "updated_at": _iso(s.updated_at)} for s in sessions],
        "chat_messages": [{"id": m.id, "session_id": m.session_id, "role": m.role, "content": m.content,
                           "cards": _json_field(m.cards, []), "intent": m.intent, "created_at": _iso(m.created_at)}
                          for m in messages],
        "notifications": [{"id": n.id, "ddl_id": n.ddl_id, "level": n.level, "title": n.title, "body": n.body,
                           "read": bool(n.read), "created_at": _iso(n.created_at)} for n in notes],
    }
    return data, payloads


def _readme(data: dict) -> str:
    return f"""{settings.app_name} 数据备份
==================
导出时间：{data['exported_at']}
账号：{data['user']['username']}

这是一个普通的 zip 压缩包，解压后有两样东西：

1. data.json —— 你在 {settings.app_name} 里的全部学习数据（UTF-8 编码的 JSON，用任何文本编辑器都能打开）
2. files/     —— 你上传过的原始文件，文件名格式是「资料编号_原文件名」，编号对应 data.json 里 files[].id

data.json 的结构：
  user            账号基本信息：用户名、昵称、邮箱、注册时间
  courses         课程：          [{{id, name, color, created_at}}]
  files           资料：          [{{id, filename, file_type, size, course_id, course, tags, outline, status, created_at, backup_path}}]
                  backup_path 是原始文件在压缩包里的位置；为 null 表示原始文件已经不在服务器上，只剩元数据
  ddls            截止任务：      [{{id, title, detail, due_at, course_id, course, priority, status, source, created_at}}]
  exams           复习计划（一场考试一条）：[{{id, course_name, exam_date, knowledge_tree, created_at}}]
  review_tasks    每日复习任务：  [{{id, exam_id, day, topics, done, note, order_index}}]
  chat_sessions   对话：          [{{id, title, created_at, updated_at}}]
  chat_messages   对话消息：      [{{id, session_id, role, content, cards, intent, created_at}}]
  notifications   站内通知：      [{{id, ddl_id, level, title, body, read, created_at}}]

怎么看：
  · 用文本编辑器或浏览器打开 data.json，就能看到全部内容
  · files/ 里的文件和你当初上传的一模一样，直接双击打开
  · tags、outline、knowledge_tree、topics、cards 这几个字段本身是 JSON 数组或对象

不包含的内容：
  · 登录密码（服务器只保存不可逆的密码哈希，哈希本身也不在这里）
  · 个人设置里的模型 API Key、推送 Webhook 地址、日历订阅链接等（属于敏感信息，请自行妥善保管）

这份备份用于长期留存和自己查看；{settings.app_name} 目前还没有提供「从备份恢复」的功能。
"""


def build_backup_zip(db: Session, user: User) -> str:
    """把用户的学习数据打成一个 zip，返回临时文件路径（调用方发完之后负责删掉）。"""
    data, payloads = backup_data(db, user)
    fd, path = tempfile.mkstemp(prefix="zhinan-echo-backup-", suffix=".zip")
    os.close(fd)
    try:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("data.json", json.dumps(data, ensure_ascii=False, indent=2))
            archive.writestr("README.txt", _readme(data))
            for src, name in payloads:
                archive.write(src, name)
    except BaseException:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
    return path
