"""复习规划：知识树提取（LLM / 章节降级）+ 间隔重复排期 + 进度驱动的滚动重排。

排期模型（schedule_plan 与 reschedule_after_progress 共用同一套规则 _arrange）：
- 每个知识点只排一次「学习」，之后在学完的第 1、3 天各回顾一次；离考试足够远时再加第 7 天的回顾。
- 负载单位：新学 1 个知识点记 1，回顾 1 个知识点记 1/3。
  每日上限 = hours_per_day × POINTS_PER_HOUR（假设 1 小时能新学 6 个知识点，回顾用时约为新学的三分之一）。
- 考试当天只留一条「考前回顾」；考前一天轻负载（额度减半）；新知识点尽量在考前两天学完，给回顾留时间。
- 离考试超过 21 天时不提前太早开始：新知识点压缩进考前最后约 21 天（知识点少则更短）。
  开始学习之前的日子只排一条轻量的「预热」任务，保证今天到考试每天都有任务、计划始终以考试为终点。
- 实在放不下（知识点多、时间少）时允许超载，但绝不丢知识点。
"""
import json
import logging
import math
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy.orm import Session

from ..models import DDL, DocumentFile, Exam, ReviewTask, User
from .llm import llm, llm_available, user_llm_options

logger = logging.getLogger("zhinan.review")

POINTS_PER_HOUR = 6          # 假设：1 小时能新学 6 个知识点
REVIEW_WEIGHT = 1 / 3        # 回顾 1 个知识点相当于新学的 1/3
REVIEW_GAPS = (1, 3, 7)      # 学完后的第 1、3、7 天回顾
LEARN_WINDOW = 21            # 离考试很远时，新知识点只排进考前最后约 21 天
MIN_HOURS, MAX_HOURS, DEFAULT_HOURS = 0.5, 8.0, 2.0
MAX_HORIZON = 366            # 一次最多为 366 天建任务，防止异常日期（比如手滑选到几年后）生成成千上万行

WRAPUP_CHAPTER, WARMUP_CHAPTER, BUFFER_CHAPTER = "考前回顾", "预热", "缓冲"
_FILLERS = (WRAPUP_CHAPTER, WARMUP_CHAPTER, BUFFER_CHAPTER)
WRAPUP = {"chapter": WRAPUP_CHAPTER, "section": "查漏补缺",
          "point": "错题与薄弱知识点回顾、公式速记卡自测"}
BUFFER = {"chapter": BUFFER_CHAPTER, "section": "机动时间",
          "point": "补上没完成的任务，或回顾之前不熟的知识点"}
# 预热日轮换使用的轻任务：按章节轮流，避免一整段计划只有同一句话
_WARMUPS = (
    ("浏览课件", "浏览《{ch}》的课件，把内容串一遍（不用抠细节）"),
    ("感受考法", "翻一翻《{ch}》的例题和课后题，了解会怎么考"),
    ("合书回忆", "合上书回忆《{ch}》的主线，想不起来的地方做上记号"),
)


# ---------------- 通用小工具 ----------------

def _now() -> datetime:
    """统一取本地时间（部署环境即北京时间）；测试里替换它就能模拟「过了几天」。"""
    return datetime.now()


def _as_date(value) -> date:
    """考试时间可能带时分（对话里解析出来的），排期只看日期。"""
    return value.date() if isinstance(value, datetime) else value


def today() -> date:
    """今天的日期（本地时间）。路由里的「今天」都从这里取，和排期用的是同一个时钟。"""
    return _now().date()


def _midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day)


def _ceil(value: float) -> int:
    return math.ceil(value - 1e-9)        # 抵消浮点误差，7/3*3 不至于被当成 8


def clamp_hours(value) -> float:
    """把 hours_per_day 收敛到 [0.5, 8]；缺失、NaN、无穷或类型不对都用默认的 2 小时。"""
    try:
        hours = float(value)
    except (TypeError, ValueError):
        return DEFAULT_HOURS
    if not math.isfinite(hours):
        return DEFAULT_HOURS
    return min(max(hours, MIN_HOURS), MAX_HOURS)


def is_learn(item) -> bool:
    """是不是「基础知识点」（要新学一次的那种）。回顾项，以及考前回顾 / 预热 / 缓冲这类提示项都不算。"""
    if not isinstance(item, dict) or item.get("review") or not str(item.get("point") or "").strip():
        return False
    return item.get("chapter") not in _FILLERS


def _key(item: dict) -> tuple:
    """知识点的身份：同名知识点可能出现在不同章节，所以带上章节。"""
    return (str(item.get("chapter") or ""), str(item.get("section") or ""), str(item.get("point") or ""))


def _first_open(start: int, end: int, blocked) -> int | None:
    for d in range(start, end + 1):
        if d not in blocked:
            return d
    return None


def _plan_span(exam_day: date, today: date) -> tuple[date, int]:
    """计划覆盖的日期范围：返回（第一天, 到考试的天数）。考试已过按「今天考」处理。"""
    horizon = max((exam_day - today).days, 0)
    if horizon > MAX_HORIZON:
        return exam_day - timedelta(days=MAX_HORIZON), MAX_HORIZON
    return today, horizon


# ---------------- 知识树 ----------------

async def build_knowledge_tree(db: Session, user_id: int, course_id: int, course_name: str,
                               *, llm_opts: dict | None = None) -> list[dict]:
    """从课程资料提取知识树 [{chapter, sections:[{name, points:[...]}]}]。

    有模型可用（系统 Key 或用户在设置里填的 Key）就让模型总结；没配置或调用失败时，
    退回到用资料解析出的章节标题拼一棵两级树，保证「生成复习计划」永远走得通。
    """
    files = db.query(DocumentFile).filter_by(user_id=user_id, course_id=course_id) \
        .order_by(DocumentFile.id).all()
    opts, available = _llm_config(db, user_id, llm_opts)
    if available:
        tree = []
        try:
            result = await llm.chat_json(_tree_prompt(course_name, files), **opts)
        except Exception:  # noqa: BLE001  模型接口的任何异常都不能让「生成复习计划」失败
            logger.exception("生成知识树时模型调用出错，改用章节降级")
            result = None
        if isinstance(result, dict):
            tree = _normalize_tree(result.get("tree"))
        if flatten_points(tree):
            return tree
    return fallback_tree(files, course_name)


def _llm_config(db: Session, user_id: int, llm_opts: dict | None) -> tuple[dict, bool]:
    """生成知识树该用的模型配置：调用方显式传入的 > 用户设置页里填的 > 系统默认（空 dict）。"""
    user = db.get(User, user_id)
    opts = llm_opts if llm_opts is not None else user_llm_options(user)
    clean = {k: v for k, v in opts.items() if k in ("api_key", "api_base", "model") and v} \
        if isinstance(opts, dict) else {}
    return clean, bool(clean.get("api_key")) or llm_available(user)


def _tree_prompt(course_name: str, files: list) -> str:
    titles = [str(o.get("title") or "").strip() for f in files for o in f.outline_list()]
    outline_text = "\n".join(t for t in titles if t)[:3000] or "（暂无资料，请按这门课的通用考查重点来总结）"
    sample = "".join(f"【{f.filename}】\n{(f.content or '')[:800]}\n" for f in files[:3])
    return (
        f"课程：{course_name}\n该课程资料目录中的章节结构：\n{outline_text}\n\n资料摘录：\n{sample}\n\n"
        "请基于以上资料总结这门课的知识树，用于考前复习。要求：\n"
        "1. 覆盖全部章节，重点章节细分更多知识点；\n"
        "2. 知识点要具体、面向考试，写到「要会什么」的粒度"
        "（例如「二叉树的三种遍历并手推遍历序列」），不要只写章节名；\n"
        "3. 每条只写一个可单独完成的任务，尽量不超过 25 字，避免用分号串联多个考点。总知识点数量控制在 15-40 个。\n"
        '输出 JSON：{"tree":[{"chapter":"第1章 绪论","sections":'
        '[{"name":"基本概念","points":["知识点1","知识点2"]}]}]}'
    )


def _normalize_tree(raw) -> list[dict]:
    """模型返回的结构不一定严格：逐层校验，只保留能用的章 / 节 / 知识点（统一成字符串）。"""
    tree: list[dict] = []
    for ch in raw if isinstance(raw, list) else []:
        if not isinstance(ch, dict):
            continue
        chapter = str(ch.get("chapter") or "").strip()
        sections = []
        for sec in ch.get("sections") or []:
            if isinstance(sec, str):
                sec = {"points": [sec]}
            if not isinstance(sec, dict):
                continue
            points = []
            for p in sec.get("points") or []:
                text = (p.get("point") or p.get("name")) if isinstance(p, dict) else p
                text = str(text or "").strip()
                if text:
                    points.append(text)
            if points:
                sections.append({"name": str(sec.get("name") or "").strip(), "points": points})
        if chapter and sections:
            tree.append({"chapter": chapter, "sections": sections})
    return tree


_CHAPTER_RE = re.compile(
    r"^第\s*[0-9０-９一二三四五六七八九十百]+\s*[章讲篇部单元课]|^(?:chapter|unit|part|lecture)\s*\d", re.I)
_SKIP_TITLE_RE = re.compile(
    r"^(?:(?:本章|本节|本讲|本课|本单元|课后)?(?:目\s*录|习\s*题|练\s*习|作\s*业|小\s*结|总\s*结|复\s*习|思\s*考\s*题?|附\s*录|"
    r"参考文献|参\s*考|索\s*引)|contents?|谢\s*谢|thanks?|thank you|q\s*&\s*a|questions?|answers?|the\s+end|end)"
    r"[\s:：!！.。？?]*$", re.I)
MAX_FALLBACK_POINTS = 60     # 降级时知识点直接取自标题，太多（PPT 每页一个标题）就相邻合并，避免一份计划几百条
_GENERIC_SECTIONS = (       # 资料里没有可用标题时，按「读 → 做 → 测」给这份资料排三条通用任务
    ("通读梳理", ("通读全文，梳理主线与基本概念",)),
    ("习题与自测", ("例题与习题动手做一遍，标出错题", "合上资料自测，回看没记住的部分")),
)


def stub_tree(course_name: str) -> list[dict]:
    """没有任何可用资料时的兜底清单。"""
    return [{"chapter": f"{course_name or '这门课'} 综合复习",
             "sections": [{"name": "通读全部资料", "points": ["课件通读", "错题回顾", "重点记忆"]}]}]


def _clean_titles(titles) -> list[str]:
    """去掉空标题、过长的「标题」（多半是正文）、目录 / 致谢这类无关项和重复项。"""
    out, seen = [], set()
    for raw in titles:
        title = re.sub(r"\s+", " ", str(raw or "")).strip(" •·▪◦-#")
        if not title or len(title) > 40 or title in seen or _SKIP_TITLE_RE.match(title):
            continue
        seen.add(title)
        out.append(title)
    return out


def _sections(points: list[str]) -> list[dict]:
    """把一章里的知识点每 3~4 个分成一节，节名取首尾知识点。"""
    n_sec = min(len(points), max(1, math.ceil(len(points) / 4)))
    size = math.ceil(len(points) / n_sec)
    sections = []
    for i in range(0, len(points), size):
        group = points[i:i + size]
        head = [p.split(" / ")[0] for p in group]          # 合并过的知识点只拿第一个标题起名
        if len(group) == 1:
            name = head[0]
        elif len(head[0]) + len(head[-1]) <= 24:
            name = f"{head[0]} ~ {head[-1]}"
        else:
            name = f"{head[0]} 等{len(group)}项"
        sections.append({"name": name, "points": group})
    return sections


def fallback_tree(files, course_name: str) -> list[dict]:
    """没有模型可用时的知识树：直接用资料解析出的章节标题拼两级树（章 → 节 → 知识点）。

    标题里自带「第 N 章 / 第 N 讲」就按它分章，其余标题是章下的知识点；否则一份资料算一章。
    """
    chapters: list[dict] = []                  # [{chapter, points: [..] | None, sections?: [..]}]
    for f in files:
        stem = os.path.splitext(f.filename or "资料")[0] or "资料"
        titles = _clean_titles(o.get("title") for o in f.outline_list())
        # 解析失败的资料只有一个「文件名（课程-类型）」占位标题，它不是章节
        titles = [t for t in titles if not t.startswith(f"{f.filename}（")]
        if not titles:
            if (f.content or "").strip():
                chapters.append({"chapter": stem, "points": None,
                                 "sections": [{"name": n, "points": list(pts)} for n, pts in _GENERIC_SECTIONS]})
            continue
        marks = [t for t in titles if _CHAPTER_RE.match(t)]
        if marks and len(marks) * 2 <= len(titles):
            current, before = None, []         # before：第一个章标题之前的内容，归到资料本身
            for t in titles:
                if t in marks:
                    current = {"chapter": t, "points": []}
                    chapters.append(current)
                elif current is None:
                    before.append(t)
                else:
                    current["points"].append(t)
            if before:
                chapters.insert(len(chapters) - len(marks), {"chapter": stem, "points": before})
        else:
            chapters.append({"chapter": stem, "points": titles})

    total = sum(len(c["points"]) for c in chapters if c["points"])
    bundle = max(1, math.ceil(total / MAX_FALLBACK_POINTS))
    tree = []
    for c in chapters:
        points = c["points"]
        if points is None:
            tree.append({"chapter": c["chapter"], "sections": c["sections"]})
        elif points:
            merged = [" / ".join(points[i:i + bundle]) for i in range(0, len(points), bundle)]
            merged = [p if len(p) <= 40 else p[:39] + "…" for p in merged]
            tree.append({"chapter": c["chapter"], "sections": _sections(merged)})
        else:                                  # 只识别出章标题、章下没有小标题：本章至少留一个知识点
            tree.append({"chapter": c["chapter"], "sections": [{"name": "本章要点", "points": [c["chapter"]]}]})
    return tree or stub_tree(course_name)


def flatten_points(tree: list) -> list[dict]:
    """知识树展平为 [{chapter, section, point}]（同一章节里重复的知识点只留一个）。"""
    flat, seen = [], set()
    for ch in tree if isinstance(tree, list) else []:
        if not isinstance(ch, dict):
            continue
        chapter = str(ch.get("chapter") or "")
        for sec in ch.get("sections") or []:
            if isinstance(sec, str):
                sec = {"name": "", "points": [sec]}
            if not isinstance(sec, dict):
                continue
            for pt in sec.get("points") or []:
                point = str(pt or "").strip()
                item = {"chapter": chapter, "section": str(sec.get("name") or ""), "point": point}
                if point and _key(item) not in seen:
                    seen.add(_key(item))
                    flat.append(item)
    return flat


def selectable_points(tree: list) -> list[dict]:
    """Expand compound points into separately selectable tasks while retaining their source section."""
    items = []
    seen = set()
    for point in flatten_points(tree):
        parts = [part.strip() for part in re.split(r"[；;](?=\s*[^；;])", point["point"]) if part.strip()]
        for text in parts:
            item = {**point, "point": text}
            key = _key(item)
            if key not in seen:
                seen.add(key)
                items.append(item)
    return items


# ---------------- 排期 ----------------

def _warmup(chapters, index: int) -> dict:
    n = max(len(chapters), 1)
    name = chapters[index % n] if chapters else "这门课"
    section, template = _WARMUPS[(index // n) % len(_WARMUPS)]
    return {"chapter": WARMUP_CHAPTER, "section": section, "point": template.format(ch=name)}


def _arrange(pool: list[dict], horizon: int, hours: float, *, blocked=frozenset(),
             learned=(), chapters=(), warmup_done: int = 0) -> list[list[dict]]:
    """把待学知识点和已学知识点的回顾排进「今天（第 0 天）→ 考试（第 horizon 天）」，返回每天的任务项。

    pool：还要学的知识点（按知识树顺序）；blocked：已经完成、不能再加任务的日子；
    learned：[(学习日偏移, 知识点)]，学过了，只负责给它们排回顾。
    """
    h = horizon
    cap = max(1.0, hours * POINTS_PER_HOUR)
    days: list[list[dict]] = [[] for _ in range(h + 1)]
    if h < 0:
        return []

    # 1) 学习位：新知识点只排在「今天 ~ 考前两天」里没完成的日子上
    full = [d for d in range(max(h - 1, 0)) if d not in blocked]
    n = len(pool)
    pairs: list[tuple[int, dict]] = []         # (学习日, 知识点)
    placed: dict[int, int] = {}
    idx = 0
    slots: list[tuple[int, float]] = []        # (哪天, 额度权重)

    def place(learn_days: list, strict: bool) -> tuple[dict, list, int, list]:
        """把知识点按天均分到 learn_days 上，返回 ({哪天: 学几个}, [(学习日, 知识点)], 没排下的起点, 学习位)。

        strict=True：当天的回顾先占额度，装不下的新知识点顺延到后面（每天的总量不超上限、回顾一次不丢）；
        strict=False：新知识点优先，回顾放到后面按剩余额度裁剪（实在装不下时用，保证知识点不被挤到最后）。
        """
        slots_ = [(d, 1.0) for d in learn_days]
        overloaded = n > cap * len(slots_) + 1e-9
        if overloaded and h - 1 not in blocked:                   # 借满也放不下：允许超载，考前一天分担一半
            slots_.append((h - 1, 0.5))
        eff = _ceil(n / sum(w for _, w in slots_)) if overloaded else cap
        commits = [0.0] * (h + 1)              # 已经排下去的知识点，它们的回顾会落到各天的负载
        got: dict[int, int] = {}
        done: list[tuple[int, dict]] = []
        start = 0
        for i, (d, weight) in enumerate(slots_):
            share = _ceil((n - start) * weight / sum(x[1] for x in slots_[i:]))   # 按权重均分，前几天不扎堆
            room = max(1, int(eff * weight))
            net = math.floor(room - commits[d] + 1e-9)
            take = min(share, net) if strict else (share if net >= share else min(share, room))
            take = max(0, min(take, n - start))
            for p in pool[start:start + take]:
                done.append((d, p))
                for gap in REVIEW_GAPS:
                    r = d + gap
                    if r <= h - 1 and r not in blocked:
                        commits[r] += REVIEW_WEIGHT
            got[d] = take
            start += take
        return got, done, start, slots_

    if pool and full:
        window = min(LEARN_WINDOW, len(full))
        if len(full) > LEARN_WINDOW:           # 离考试还远：压缩到考前最后 ~21 天，知识点少就用更少的天
            window = max(1, min(window, n))
        window = max(window, min(len(full), _ceil(n / cap)))      # 按每日上限装不下：往前多借几天
        preferred = full[-window:]
        placed, pairs, idx, slots = place(preferred, strict=True)
        lo, hi = len(preferred) + 1, len(full)
        while idx < n and lo <= hi:           # 回顾把名额占满、学不完：往前多借几天（二分找最短的天数），开始得尽量晚
            mid = (lo + hi) // 2
            got, done, start, wide = place(full[-mid:], strict=True)
            if start >= n:
                placed, pairs, idx, slots = got, done, start, wide
                hi = mid - 1
            else:
                lo = mid + 1
        if idx < n:                           # 怎么都装不下：新知识点优先，回顾稍后按剩余额度裁剪
            placed, pairs, idx, slots = place(preferred, strict=False)
    for d, p in pairs:
        days[d].append(dict(p))
    if idx < n:                                # 一个学习位都没有，或极端超载：剩下的全放进最后可用的一天，绝不丢
        target = slots[-1][0] if slots else _first_open(0, h, blocked)
        if target is None:
            logger.warning("复习计划已没有可排任务的日期，%d 个知识点未能排入", n - idx)
            return days
        for p in pool[idx:]:
            days[target].append(dict(p))
            pairs.append((target, p))
        placed[target] = placed.get(target, 0) + (n - idx)

    # 2) 回顾：学完后的第 1、3、7 天；考试当天不排
    due: dict[int, list[tuple[int, dict]]] = {}
    for off, p in pairs + [(o, item) for o, item in learned if o <= h]:
        missed = False
        for gap in REVIEW_GAPS:
            r = off + gap
            if r > h - 1:
                break
            if r < 0:
                missed = True                  # 那几天没完成，回顾漏掉了
                continue
            if r in blocked:
                r = _first_open(r + 1, h - 1, blocked)   # 那天已经完成：顺延到下一个还没完成的日子
                if r is None:
                    continue
            due.setdefault(r, []).append((gap, {**p, "review": True}))
        if missed and 0 not in blocked and h >= 1:
            due.setdefault(0, []).append((0, {**p, "review": True}))     # 漏掉的回顾合并成今天补一次
    dropped = 0
    for r in sorted(due):
        room = (cap if r <= h - 2 else cap / 2) - placed.get(r, 0)       # 考前一天轻负载：只有一半额度
        for gap, item in sorted(due[r], key=lambda x: x[0]):             # 额度不够时先保间隔最近的回顾
            if REVIEW_WEIGHT > room + 1e-9:
                dropped += 1
                continue
            days[r].append(item)
            room -= REVIEW_WEIGHT
    if dropped:
        logger.info("复习安排比较满：%d 次回顾因超出每日上限没有排入", dropped)

    # 3) 考前回顾 + 填充空档（保证每天都有一个任务项）
    if h not in blocked:
        days[h].append(dict(WRAPUP))
    first = min(placed) if placed else None
    # 已经做完的预热不重复：接着它们的序号往下排（否则做完「第 1 章预热」后，第二天又是「第 1 章预热」）
    warmups = warmup_done
    for d in range(h):
        if days[d] or d in blocked:
            continue
        if first is not None and d < first:
            days[d].append(_warmup(chapters, warmups))     # 还没开始学：轻量预热
            warmups += 1
        else:
            days[d].append(dict(BUFFER))                   # 空档：留作机动
    return days


def schedule_plan(flat: list[dict], exam_date, start=None, hours_per_day: float = 2.0) -> list[list[dict]]:
    """把知识点排进「start → 考试」的每一天，返回 [[当天任务项], ...]（下标 0 是 start 当天）。

    没有知识点时返回 []。任务项是 {chapter, section, point}，回顾项多一个 review: True。
    考试离 start 超过 MAX_HORIZON 天时，只从考前 MAX_HORIZON 天开始排（见 _plan_span）。
    """
    pool = [p for p in flat if is_learn(p)]
    if not pool:
        return []
    today = _as_date(start) if start is not None else _now().date()
    _, horizon = _plan_span(_as_date(exam_date), today)
    chapters = [c for c in dict.fromkeys(str(p.get("chapter") or "") for p in pool) if c]
    return _arrange(pool, horizon, clamp_hours(hours_per_day), chapters=chapters)


def sync_exam_ddl(db: Session, user_id: int, course_id: int | None, course_name: str, exam_day: date) -> DDL | None:
    """生成复习计划时，若看板上还没有同一天同一门课的考试 DDL，自动同步补建一条（不重复）。"""
    title = f"{course_name or '课程'} 考试"
    day_start = _midnight(exam_day)
    day_end = day_start + timedelta(days=1)
    existing = (
        db.query(DDL)
        .filter(DDL.user_id == user_id, DDL.due_at >= day_start, DDL.due_at < day_end)
        .all()
    )
    for d in existing:
        same_course = course_id is not None and d.course_id == course_id
        same_name = bool(course_name) and course_name in (d.title or "")
        if (same_course or same_name) and any(k in (d.title or "") for k in ("考", "测")):
            return None
    due = datetime(exam_day.year, exam_day.month, exam_day.day, 9, 0)
    if due < _now():
        due = datetime(exam_day.year, exam_day.month, exam_day.day, 23, 59)
    ddl = DDL(
        user_id=user_id,
        course_id=course_id,
        title=title[:60],
        detail="由复习计划自动同步的考试日程",
        due_at=due,
        priority="high",
        source="review",
    )
    db.add(ddl)
    db.commit()
    return ddl


async def create_plan(db: Session, user_id: int, course_id: int, course_name: str,
                      exam_date: datetime, hours_per_day: float = 2.0, *,
                      llm_opts: dict | None = None, replace: bool = False,
                      sync_ddl: bool = False) -> Exam:
    """为一门课生成复习计划，返回 Exam（已提交）。

    这门课已经有计划时：replace=False 且考试日期相同 → 抛 ValueError("already exists")（路由转成 409）；
    replace=True → 删掉这门课已有的全部计划（连同每日任务）再重建。
    先提取知识树、后删旧计划：模型调用失败不会把原来的计划弄丢。
    """
    exam_day = _as_date(exam_date)
    existing = db.query(Exam).filter_by(user_id=user_id, course_id=course_id).all()
    if existing and not replace and any(_as_date(e.exam_date) == exam_day for e in existing):
        raise ValueError("already exists")

    tree = await build_knowledge_tree(db, user_id, course_id, course_name, llm_opts=llm_opts)
    flat = selectable_points(tree)
    if not flat:                               # 没提取出知识点：退回到通用复习清单
        tree = stub_tree(course_name)
        flat = selectable_points(tree)

    # 排期和建行都以同一次取到的「今天」为准，跨过午夜也不会错位
    today = _now().date()
    days = schedule_plan(flat, exam_day, start=today, hours_per_day=hours_per_day)
    start_day, _ = _plan_span(exam_day, today)
    if replace:
        for e in existing:                     # Exam.tasks 是级联删除，每日任务一起删
            db.delete(e)
    exam = Exam(user_id=user_id, course_id=course_id, course_name=course_name or "",
                exam_date=_midnight(exam_day), knowledge_tree=json.dumps(tree, ensure_ascii=False))
    db.add(exam)
    db.flush()
    for offset, items in enumerate(days):
        db.add(ReviewTask(
            user_id=user_id, exam_id=exam.id, day=_midnight(start_day + timedelta(days=offset)),
            topics=json.dumps(items, ensure_ascii=False), order_index=offset,
        ))
    db.commit()
    if sync_ddl:
        sync_exam_ddl(db, user_id, course_id, course_name, exam_day)
    return exam


def plan_progress(exam: Exam, tasks: list[ReviewTask]) -> dict:
    """计划进度。total_points / done_points 只数基础知识点（不含回顾和「考前回顾」这类提示项）：
    知识点所在的「学习日」被打了勾才算学会。"""
    learned: dict[tuple, bool] = {}
    reviews = 0
    for t in tasks:
        for item in t.topics_list():
            if not isinstance(item, dict):
                continue
            if item.get("review"):
                reviews += 1
            elif is_learn(item):
                k = _key(item)
                learned[k] = learned.get(k, False) or bool(t.done)     # 重排可能留下重复项：学会过就算学会
    total, done = len(learned), sum(learned.values())
    days_left = (_as_date(exam.exam_date) - _now().date()).days
    return {
        "total_points": total,
        "done_points": done,
        "percent": round(done * 100 / total, 1) if total else 0.0,
        "total_days": len(tasks),
        "done_days": sum(1 for t in tasks if t.done),
        "review_points": reviews,
        "days_left": max(days_left, 0),
    }


@dataclass(frozen=True)
class ReviewScheduleChange:
    day: date
    task: ReviewTask | None
    topics: list[dict] | None   # None 表示移除已有任务行


def review_schedule_changes(
    tasks: list[ReviewTask], exam_day: date, current_day: date, hours_per_day: float | None = None,
) -> tuple[list[ReviewScheduleChange], list[dict]]:
    """计算重排差异及未排入的知识点。已完成、手动编辑和历史日期保持原样。"""
    if not tasks or exam_day < current_day:
        return [], []
    start_day, horizon = _plan_span(exam_day, current_day)
    by_day: dict[date, list[ReviewTask]] = {}
    for t in tasks:
        by_day.setdefault(t.day.date(), []).append(t)

    blocked: set[int] = set()                  # 已完成或手动编辑的日期由现有任务占用
    learned: list[tuple[int, dict]] = []
    learned_keys: set[tuple] = set()
    pool: list[dict] = []
    seen: set[tuple] = set()
    for t in tasks:
        if not (t.done or t.customized):
            continue
        offset = (t.day.date() - start_day).days
        if offset >= 0:
            blocked.add(offset)
        for item in t.topics_list():
            if is_learn(item) and not item.get("custom"):
                learned.append((offset, item))
                learned_keys.add(_key(item))
    for t in tasks:                            # 没完成的行（含今天之前落下的）里的知识点都要重新排
        if t.done or t.customized:
            continue
        for item in t.topics_list():
            if not is_learn(item):
                continue
            k = _key(item)
            if k not in learned_keys and k not in seen:
                seen.add(k)
                pool.append(item)

    chapters = [c for c in dict.fromkeys(str(p.get("chapter") or "") for p in pool) if c]
    warmup_done = sum(1 for t in tasks if t.done and t.day.date() >= current_day
                      for item in t.topics_list() if item.get("chapter") == WARMUP_CHAPTER)
    days = _arrange(pool, horizon, clamp_hours(hours_per_day), blocked=blocked, learned=learned,
                    chapters=chapters, warmup_done=warmup_done)

    changes = []
    for offset, items in enumerate(days):
        day = start_day + timedelta(days=offset)
        row = by_day[day][0] if day in by_day else None
        if row is not None and (row.done or row.customized):
            continue
        if row is None or row.topics_list() != items:
            changes.append(ReviewScheduleChange(day, row, items))
    for task in tasks:
        day = task.day.date()
        if (not (task.done or task.customized) and day >= current_day
                and (day > exam_day or task is not by_day[day][0])):
            changes.append(ReviewScheduleChange(day, task, None))
    placed = {_key(item) for items in days for item in items if is_learn(item)}
    return changes, [item for item in pool if _key(item) not in placed]


def review_tasks(db: Session, exam: Exam, *, lock: bool = False) -> list[ReviewTask]:
    query = (db.query(ReviewTask).filter_by(exam_id=exam.id, user_id=exam.user_id)
             .order_by(ReviewTask.day, ReviewTask.id))
    return query.with_for_update().all() if lock else query.all()


def apply_review_schedule(db: Session, exam: Exam, changes: list[ReviewScheduleChange], anchor: date) -> None:
    for change in changes:
        if change.topics is None:
            db.delete(change.task)
            continue
        payload = json.dumps(change.topics, ensure_ascii=False)
        if change.task is None:
            db.add(ReviewTask(user_id=exam.user_id, exam_id=exam.id, day=_midnight(change.day),
                              topics=payload, order_index=(change.day - anchor).days))
        else:
            change.task.topics = payload


def reschedule_after_progress(db: Session, exam: Exam, *, hours_per_day: float | None = None) -> int:
    """把还没学的知识点从今天排到考试，复用已有日期行并返回改动的行数。"""
    tasks = review_tasks(db, exam)
    current_day = today()
    exam_day = _as_date(exam.exam_date)
    if not tasks or exam_day < current_day:
        return 0
    changes, _ = review_schedule_changes(tasks, exam_day, current_day, hours_per_day)
    apply_review_schedule(db, exam, changes, tasks[0].day.date())
    db.commit()
    return len(changes)
