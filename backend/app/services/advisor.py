"""学业顾问服务：DDL ↔ 资料智能关联、今日学业简报、DDL 扎堆过载冲突预警。

设计原因：
- 解决「提醒到了也不知道看哪份课件」的割裂痛点：为每条 DDL 按课程与章节关键词匹配最相关的资料。
- 为首页和智能体提供纯确定性、零额外模型调用的「今日学业简报与过载预警」，让智能体不止被动响应，
  还能主动识别哪一天任务扎堆并建议提前分摊。
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime, timedelta

from sqlalchemy.orm import Session

from ..models import DDL, DocumentFile, Exam, ReviewTask
from .dateparse import relative_days_phrase
from .review import is_learn

_WEEKDAYS = "一二三四五六日"
_TOKEN_RE = re.compile(r"第[0-9一二三四五六七八九十百]+[章讲节次]|[A-Za-z0-9]{2,}|[\u4e00-\u9fff]{2,}")
_STOP_WORDS = {
    "作业", "报告", "实验", "实验报告", "提交", "截止", "期末", "期中", "考试", "复习", "笔记",
    "课件", "试题", "资料", "课程", "帮我", "记一下", "任务", "小测", "论文", "设计", "专题", "课前",
}


def _keywords(text: str) -> set[str]:
    """提取标题/文件名里的关键信号（含「第N章」、英文术语、中文二字组）。"""
    raw = str(text or "")
    for sw in _STOP_WORDS:
        if len(sw) >= 2:
            raw = raw.replace(sw, " ")
    out: set[str] = set()
    for tok in _TOKEN_RE.findall(raw):
        low = tok.lower()
        if low in _STOP_WORDS:
            continue
        out.add(low)
        if re.fullmatch(r"[\u4e00-\u9fff]{3,}", tok):
            for i in range(len(tok) - 1):
                bi = tok[i:i + 2]
                if bi not in _STOP_WORDS:
                    out.add(bi)
    return out


def related_files_for_ddl(
    db: Session,
    user_id: int,
    ddl: DDL,
    *,
    files: list[DocumentFile] | None = None,
    limit: int = 3,
) -> list[dict]:
    """为单条 DDL 推荐最相关的资料（同课程强过滤 + 章节/知识点关键词精准排序）。"""
    pool = files if files is not None else db.query(DocumentFile).filter_by(user_id=user_id).all()
    if not pool:
        return []
    course_name = (ddl.course.name if ddl.course else "").strip()
    ddl_full_text = f"{course_name} {ddl.title or ''} {ddl.detail or ''}"
    # 收集该用户所有课程名，用于识别未绑定 course_id 的旧 DDL 实际归属哪门课，防止跨课错配
    known_courses = {
        (f.course.name or "").strip()
        for f in pool
        if f.course and (f.course.name or "").strip()
    }
    inferred_courses = {c for c in known_courses if c in ddl_full_text}
    if course_name:
        inferred_courses.add(course_name)

    raw_query = f"{ddl.title or ''} {ddl.detail or ''}"
    # 去掉课程名本身，避免「数据结构」压过「哈夫曼树」「图论」等真正区分章节的关键词
    for cname in inferred_courses:
        raw_query = raw_query.replace(cname, " ")
    title_kw = _keywords(raw_query)
    scored: list[tuple[float, DocumentFile, str]] = []

    for f in pool:
        # 两条记录都明确归属了不同课程时，绝不跨课错配（如操作系统作业不关联算法/数据库文件）
        if ddl.course_id is not None and f.course_id is not None and ddl.course_id != f.course_id:
            continue
        f_course = (f.course.name if f.course else "").strip()
        # 即使 DDL 的 course_id 为空，只要标题里明确写了其他课程名（如「数据结构」）且不含本文件课程名（如「操作系统」），也不跨课错配
        if f_course and inferred_courses and f_course not in inferred_courses:
            continue

        score = 0.0
        reasons: list[str] = []
        same_course = (
            (ddl.course_id is not None and f.course_id == ddl.course_id)
            or (bool(f_course) and f_course in inferred_courses)
        )
        if same_course:
            score += 4.0
            reasons.append("同课程")

        tags = f.tags_dict()
        outline_titles = " ".join(str(o.get("title") or "") for o in f.outline_list())
        # 同课程时可参考正文前 1200 字细排章节；未明确同课程时只看文件名、标签和大纲，避免正文里偶发词导致跨课误匹配
        hay_parts = [
            f.filename or "",
            " ".join(str(k) for k in (tags.get("keywords") or [])),
            " ".join(str(s) for s in (tags.get("sections") or [])),
            outline_titles,
        ]
        if same_course:
            hay_parts.append((f.content or "")[:1200])
        hay_kw = _keywords(" ".join(hay_parts))
        overlap = title_kw & hay_kw
        if overlap:
            score += min(len(overlap) * 2.2, 8.0)
            sample = sorted(overlap, key=len, reverse=True)[0]
            reasons.append(f"匹配「{sample}」")

        min_score = 3.5 if same_course else 4.4
        if score >= min_score:
            scored.append((score, f, " · ".join(reasons)))

    scored.sort(key=lambda x: (-x[0], -(x[1].created_at.timestamp() if x[1].created_at else 0)))
    return [
        {
            "id": f.id,
            "filename": f.filename,
            "file_type": f.file_type,
            "course": f.course.name if f.course else "未分类",
            "reason": reason,
        }
        for _, f, reason in scored[:limit]
    ]


def build_daily_briefing(db: Session, user_id: int, now: datetime | None = None) -> dict:
    """生成「今日学业简报 + 未来 7 天过载冲突预警 + 优先行动建议」。"""
    now = now or datetime.now()
    today: date = now.date()
    horizon_end = today + timedelta(days=7)

    pending = (
        db.query(DDL)
        .filter(DDL.user_id == user_id, DDL.status == "pending")
        .order_by(DDL.due_at)
        .all()
    )
    all_files = db.query(DocumentFile).filter_by(user_id=user_id).all()

    overdue: list[DDL] = []
    due_today: list[DDL] = []
    within_24h: list[DDL] = []
    by_day: dict[date, list[DDL]] = defaultdict(list)

    for d in pending:
        if not isinstance(d.due_at, datetime):
            continue
        if d.due_at < now:
            overdue.append(d)
            continue
        day = d.due_at.date()
        if day == today:
            due_today.append(d)
        if d.due_at - now <= timedelta(hours=24):
            within_24h.append(d)
        if today <= day <= horizon_end:
            by_day[day].append(d)

    # 今日复习任务汇总
    today_start = datetime(today.year, today.month, today.day)
    rv_tasks = (
        db.query(ReviewTask)
        .filter(
            ReviewTask.user_id == user_id,
            ReviewTask.day >= today_start,
            ReviewTask.day < today_start + timedelta(days=1),
        )
        .all()
    )
    exams_by_id = {e.id: e for e in db.query(Exam).filter_by(user_id=user_id).all()}
    review_pending_courses: list[dict] = []
    review_learn_total = 0
    for t in rv_tasks:
        if t.done:
            continue
        ex = exams_by_id.get(t.exam_id)
        topics = [it for it in t.topics_list() if isinstance(it, dict)]
        learn_n = sum(1 for it in topics if is_learn(it))
        rev_n = sum(1 for it in topics if it.get("review"))
        review_learn_total += learn_n + rev_n
        review_pending_courses.append({
            "exam_id": t.exam_id,
            "course_name": ex.course_name if ex else "复习",
            "learn_count": learn_n,
            "review_count": rev_n,
            "is_warmup": learn_n == 0 and rev_n == 0 and bool(topics),
        })

    # 过载冲突预警：未来 7 天内，单日 ≥ 2 条 DDL 或高优考试 + 其他任务同时压在一天
    overloads: list[dict] = []
    for day in sorted(by_day):
        items = by_day[day]
        has_high = any(d.priority == "high" for d in items)
        if len(items) >= 2:
            days_away = (day - today).days
            lead = "今天" if days_away == 0 else (f"提前 {min(days_away, 2)} 天" if days_away > 1 else "今晚优先")
            first_non_high = next((d for d in items if d.priority != "high"), items[0])
            overloads.append({
                "date": day.isoformat(),
                "label": f"{day.month}月{day.day}日（周{_WEEKDAYS[day.weekday()]}）",
                "count": len(items),
                "severity": "urgent" if (days_away <= 2 or has_high or len(items) >= 3) else "warning",
                "titles": [d.title for d in items[:4]],
                "suggestion": (
                    f"{day.month}月{day.day}日（周{_WEEKDAYS[day.weekday()]}）集中了 {len(items)} 项截止任务"
                    f"（{'、'.join(d.title for d in items[:3])}），建议{lead}先完成「{first_non_high.title}」避免撞车。"
                ),
            })

    # 行动建议 Top 3（每条附带关联课件，真正闭环「提醒 + 资料直达」）
    actions: list[dict] = []
    for d in (overdue[:1] + within_24h[:2]):
        if any(a.get("ddl_id") == d.id for a in actions):
            continue
        rel = related_files_for_ddl(db, user_id, d, files=all_files, limit=2)
        tag = "已过期" if d.due_at < now else relative_days_phrase(d.due_at, now)
        actions.append({
            "kind": "ddl",
            "ddl_id": d.id,
            "urgency": "urgent" if d.due_at < now or d.priority == "high" else "warning",
            "title": d.title,
            "meta": f"{d.due_at:%m-%d %H:%M} · {tag}",
            "related_files": rel,
            "action_view": "ddl",
        })
        if len(actions) >= 3:
            break

    if len(actions) < 3 and review_pending_courses:
        rv = review_pending_courses[0]
        desc = "轻度预热/机动安排" if rv["is_warmup"] else f"{rv['learn_count']} 个知识点 · {rv['review_count']} 次回顾"
        actions.append({
            "kind": "review",
            "urgency": "info",
            "title": f"完成「{rv['course_name']}」今日复习",
            "meta": desc,
            "related_files": [],
            "action_view": "review",
        })

    if not actions and pending:
        nxt = pending[0]
        rel = related_files_for_ddl(db, user_id, nxt, files=all_files, limit=2)
        actions.append({
            "kind": "ddl",
            "ddl_id": nxt.id,
            "urgency": "info",
            "title": f"提前推进「{nxt.title}」",
            "meta": f"{nxt.due_at:%m-%d %H:%M} · {relative_days_phrase(nxt.due_at, now)}",
            "related_files": rel,
            "action_view": "ddl",
        })

    # 拼装一段清晰可读的简报文本（供对话工具直接展示）
    lines = [f"**今日学业简报**（{today:%m月%d日} 周{_WEEKDAYS[today.weekday()]}）"]
    lines.append(
        f"· 待办概览：已过期 {len(overdue)} 项 · 今日截止 {len(due_today)} 项 · "
        f"未来 7 天共 {sum(len(v) for v in by_day.values())} 项"
    )
    if review_pending_courses:
        rv_str = "、".join(r["course_name"] for r in review_pending_courses[:3])
        lines.append(f"· 今日复习：{rv_str}（待完成 {len(review_pending_courses)} 门）")
    else:
        lines.append("· 今日复习：今日暂无待完成的复习安排")

    if overloads:
        lines.append("\n**节奏过载预警**：")
        for ov in overloads[:2]:
            lines.append(f"  - {ov['suggestion']}")

    if actions:
        lines.append("\n**建议优先处理**：")
        for i, a in enumerate(actions, start=1):
            extra = ""
            if a.get("related_files"):
                extra = f"（关联资料：《{a['related_files'][0]['filename']}》）"
            lines.append(f"  {i}. {a['title']}（{a['meta']}）{extra}")

    return {
        "date": today.isoformat(),
        "weekday": f"周{_WEEKDAYS[today.weekday()]}",
        "overdue_count": len(overdue),
        "today_ddl_count": len(due_today),
        "week_ddl_count": sum(len(v) for v in by_day.values()),
        "review_pending_count": len(review_pending_courses),
        "review_learn_total": review_learn_total,
        "overloads": overloads,
        "actions": actions,
        "summary_text": "\n".join(lines),
    }
