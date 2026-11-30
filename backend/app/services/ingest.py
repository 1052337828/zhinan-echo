"""资料入库管线：解析全文 → 自动打标签（课程 / 类型 / 关键词 / 学期）→ 分块 → 向量化入库。

两件事上讲究「诚实」：
1. 取不到正文（扫描件、没装 OCR 的图片、旧版 .doc/.ppt）就直接说读不出来，
   不再用文件名和元数据拼一段占位文本充数——那样资料库里全是「看着已归档、其实搜不到」的空壳；
2. 建档之后分块 / 向量化出错，就把已经写的行、分块、向量全部撤回，不留半成品。
解析、分块这类纯 CPU 的活儿放线程池，不卡事件循环。
"""
import asyncio
import json
import logging
import os
import re
import time
import weakref
from collections import Counter
from datetime import datetime

from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from ..config import settings
from ..models import Chunk, Course, DocumentFile, User
from .embedder import embedder, tokenize_for_local
from .llm import llm, llm_available, user_llm_options
from .parser import SUPPORTED_EXT, chunk_document, parse_file
from .vector_store import vector_store

logger = logging.getLogger("zhinan.ingest")

DOC_TYPES = ("课件", "试题", "笔记", "论文", "资料")
MIN_BODY_CHARS = 10        # 少于这么多非空白字符就不算「取到了正文」
MAX_COURSE_NAME = 40
MAX_KEYWORDS = 8
NO_BODY_MSG = (
    "没有解析出正文。"
    "可以尝试重新导出带文字层的文件后上传。"
)

# 资料类型的线索。顺序有讲究：更具体的放前面。文件名里的线索最可靠，其次才是正文开头。
DOC_TYPE_HINTS = [
    ("课件", ("课件", "讲义", "lecture", "slide", "第[一二三四五六七八九十百\\d]+讲", "ppt", "教材")),
    ("试题", ("试题", "试卷", "考试", "习题", "作业", "exam", "quiz", "homework", "模拟", "样卷", "例题", "真题")),
    ("笔记", ("笔记", "note", "总结", "攻略", "复习", "知识点", "提纲", "答案")),
    ("论文", ("论文", "paper", "journal", "conference", "arxiv", "开题", "文献综述")),
]

# 通用课程关键词（用户课程库里对不上名称时才用）：(关键词, 课程名)
GENERIC_COURSES = (
    ("计算机组成原理", "计算机组成原理"), ("组成原理", "计算机组成原理"), ("计组", "计算机组成原理"),
    ("算法设计与分析", "算法设计与分析"), ("数据结构", "数据结构"),
    ("面向对象程序设计", "面向对象程序设计"), ("面向对象", "面向对象程序设计"),
    ("操作系统", "操作系统"), ("计算机网络", "计算机网络"), ("计网", "计算机网络"),
    ("数字逻辑", "数字逻辑"), ("数电", "数字电子技术"),
    ("模拟电子线路", "模拟电子线路"), ("模拟电子技术", "模拟电子技术"), ("模电", "模拟电子线路"),
    ("数据库系统", "数据库系统"), ("数据库", "数据库"),
    ("概率论与数理统计", "概率论与数理统计"), ("概率统计", "概率论与数理统计"), ("概率论", "概率论"),
    ("高等数学", "高等数学"), ("高数", "高等数学"),
    ("线性代数", "线性代数"), ("线代", "线性代数"),
    ("大学物理", "大学物理"), ("离散数学", "离散数学"),
    ("编译原理", "编译原理"), ("软件工程", "软件工程"),
    ("机器学习", "机器学习"), ("深度学习", "深度学习"), ("人工智能", "人工智能"),
    ("大学英语", "大学英语"), ("英语", "英语"),
    ("思想政治", "思想政治"), ("政治", "政治"), ("思政", "思政"), ("毛概", "毛概"),
    ("计算机导论", "计算机导论"),
)
# 长关键词优先，这样「面向对象程序设计」不会被「面向对象」抢先命中
GENERIC_COURSES = tuple(sorted(GENERIC_COURSES, key=lambda t: -len(t[0])))

# 「学习资料」顶层目录名 → 规范课程名。只是兜底：用户课程库里有对得上的名字就用 TA 的。
FOLDER_COURSE_MAP = {
    "C++": "C++ 程序设计",
    "大学物理下": "大学物理（下）",
    "数据库": "数据库系统",
    "数据结构": "数据结构",
    "概率与统计": "概率论与数理统计",
    "模拟电子线路": "模拟电子线路（模电）",
    "电路": "电路分析",
    "离散数学": "离散数学",
    "算法设计与分析": "算法设计与分析",
    "计算机导论": "计算机导论",
    "计算机网络": "计算机网络",
    "计算机逻辑基础": "数字逻辑与计算机组成",
    "面向对象编程": "面向对象程序设计",
}

# 不像课程名的目录：文件夹上传时的「作业 / 课件 / 下载」这类目录不拿来当课程名
_GENERIC_DIR = re.compile(
    r"^(?:课件|讲义|slides?|ppt|期末试卷|试卷|试题|习题|作业|答案|复习|资料|教材|笔记|notes?|实验|labs?"
    r"|其他|其它|misc|新建文件夹(?:\s*\(\d+\))?|下载|downloads?|桌面|desktop|文档|documents?"
    r"|第[一二三四五六七八九十\d]+[章节讲单元部分篇]|\d{4}(?:[-_.]\d{1,2}){0,2})$", re.I)


def guess_course_from_path(file_path: str, course_names: list[str] | None = None) -> str | None:
    """从路径里认课程：「学习资料/<课程>/…」的第一层目录，或者上传时的相对目录（文件夹上传）。

    这是最可靠的线索。目录名对得上用户自己的课程就用 TA 的叫法；对不上才退回到写死的目录名映射表。
    """
    folder = _course_folder(file_path)
    if not folder:
        return None
    hit = snap_course(folder, course_names or [])
    return hit or FOLDER_COURSE_MAP.get(folder, folder)


def _course_folder(file_path: str) -> str | None:
    """路径里最能代表课程的那一层目录名。

    绝对路径只认「学习资料」后面的目录（服务器上的存储路径不算）；相对路径取第一层（文件夹上传时
    浏览器给的相对目录）。像「作业 / 下载」这种一看就是分类而不是课程的目录直接跳过。
    """
    if not file_path:
        return None
    norm = os.path.normpath(str(file_path).replace("\\", "/"))
    parts = [p for p in norm.split(os.sep) if p not in ("", ".", "..")]
    if os.path.isabs(norm):
        if "学习资料" not in parts:
            return None
        rest = parts[parts.index("学习资料") + 1:]
    else:
        rest = parts[:-1]          # 最后一段是文件名
    for part in rest:
        if part and not _GENERIC_DIR.match(part):
            return part
    return None


def course_aliases(name: str) -> list[str]:
    """课程名的常见简称，用来在文件名 / 正文开头里认课：括号里的备注（模拟电子线路（模电）→ 模电）、
    英文缩写（C++ 程序设计 → C++）、「高等数学 / 线性代数」这类四字学科名的缩写（→ 高数 / 线代）。"""
    out = [name]
    for inner in re.findall(r"[（(]([^（）()]{2,8})[）)]", name):
        if not re.search(r"\d", inner):
            out.append(inner)
    for word in re.findall(r"[A-Za-z][A-Za-z+#.]{2,15}", name):
        out.append(word)
    if len(name) == 4 and name.endswith("学"):
        out.append(name[0] + name[2])
    return [a for a in dict.fromkeys(a.strip() for a in out) if a]


def snap_course(text: str, course_names: list[str]) -> str | None:
    """text 对应这位用户的哪门已有课程：先比全名，再比简称，最后比唯一的包含关系。

    这样用户课程库里叫「数据结构与算法」时，文件名里写「数据结构」也能对上同一门课，
    不会另起一个「数据结构」课程把资料库拆散。
    """
    text = (text or "").strip().lower()
    if not text:
        return None
    names = list(dict.fromkeys((n or "").strip() for n in course_names if n))
    for name in sorted(names, key=len, reverse=True):
        if name.lower() in text:
            return name
    aliases = sorted(((a, n) for n in names for a in course_aliases(n)), key=lambda t: -len(t[0]))
    for alias, name in aliases:
        if alias.lower() in text:
            return name
    hits = {n for n in names if len(text) >= 2 and (text in n.lower() or n.lower() in text)}
    return hits.pop() if len(hits) == 1 else None


def guess_course_from_name(filename: str, content: str = "", course_names: list[str] | None = None) -> str | None:
    """先在文件名、再在正文开头里认课：用户已有的课程名（含简称）优先，对不上才用通用课程关键词。"""
    for scope in (filename, content[:400]):
        low = (scope or "").lower()
        if course_names:
            hit = snap_course(low, course_names)
            if hit:
                return hit
        for kw, name in GENERIC_COURSES:
            if kw.lower() in low:
                return name
    return None


# 学期：「2025-2026-1」「2025-2026学年第二学期」/「2026春」「2026年秋季学期」/「秋季学期」
_TERM_RE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})\s*[-–/至到]\s*((?:19|20)\d{2})\s*(?:学年)?\s*[-_第]?\s*([12一二])\s*(?:学期)?"
    r"(?![章节讲周次册卷版课单元部分])")
_SEASON_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*(?:[-_/.\s年]|学年)?\s*([春秋])(?:季|季学期|学期)?")
_SEASON_ONLY_RE = re.compile(r"(?<![\u4e00-\u9fff])([春秋])季学期")


def guess_semester(text: str) -> str | None:
    """文件名里写着明显的学期就记下来：「2026春」「2025-2026-1」「秋季学期」这类。"""
    text = text or ""
    m = _TERM_RE.search(text)
    if m:
        n = "2" if m.group(3) == "二" else m.group(3)
        return f"{m.group(1)}-{m.group(2)}-{n}"
    m = _SEASON_RE.search(text)
    if m:
        return f"{m.group(1)}{m.group(2)}"
    m = _SEASON_ONLY_RE.search(text)
    if m:
        return f"{m.group(1)}季学期"
    return None


def guess_doc_type(filename: str, content: str = "") -> str:
    """资料类型只认五种：课件 / 试题 / 笔记 / 论文 / 资料。文件名里的线索最可靠，其次才是正文开头几行
    （课件正文里也常出现「总结」「例题」，单看正文很容易认错）。"""
    for scope in (filename, content[:600]):
        for dtype, pats in DOC_TYPE_HINTS:
            if any(re.search(p, scope, re.I) for p in pats):
                return dtype
    return "课件" if os.path.splitext(filename)[1].lower() in (".ppt", ".pptx") else "资料"


def extract_keywords(content: str, top_n: int = 8) -> list[str]:
    """规则关键词抽取（停用词过滤 + bigram 频次）。"""
    stop = set("的了和是在有对与及或我们把你们这个那个以及其中可以需要进行使用如下表示因此如果".split())
    bigrams = [t for t in tokenize_for_local(content[:5000]) if t not in stop and len(t) == 2]
    return [w for w, _ in Counter(bigrams).most_common(top_n)]


async def auto_tags(filename: str, content: str, outline: list[dict], stored_path: str = "",
                    *, db: Session | None = None, user_id: int | None = None,
                    use_llm: bool = True) -> dict:
    """给一份资料打标签：课程 / 类型 / 关键词 / 章节 / 学期。

    课程名的可靠程度：用户自己整理的目录名 > LLM（候选就是 TA 课程库里的名字）> 规则。
    规则先在文件名和正文开头里找用户已有的课程名（含常见简称），对不上才用通用课程关键词——
    以前提示词里写死了某一位同学的 16 门课，换个用户就全错了。
    """
    course_names = []
    if db is not None and user_id is not None:
        course_names = [c.name for c in db.query(Course).filter_by(user_id=user_id).order_by(Course.id).all()]
    folder = _course_folder(stored_path) if stored_path else None
    path_snapped = snap_course(folder, course_names) if folder else None
    path_course = guess_course_from_path(stored_path, course_names) if stored_path else None
    rule_course = guess_course_from_name(filename, content, course_names)
    llm_course = None
    llm_type = llm_keywords = llm_sections = None
    user = db.get(User, user_id) if (use_llm and db is not None and user_id is not None) else None
    if user is not None and llm_available(user) and content.strip():
        result = await _llm_tags(filename, content, outline, course_names, folder, user)
        if result:
            # 模型给的值逐项校验：空的、不合规的不采信，留给规则结果
            if result.get("course"):
                llm_course = snap_course(result["course"], course_names) or result["course"]
            rule_type = guess_doc_type(filename, content)
            llm_type = result.get("type") or None
            if llm_type == "资料" and rule_type != "资料":
                llm_type = None       # 模型只会说「资料」时，信文件名里的线索
            llm_keywords = result.get("keywords") or None
            llm_sections = result.get("sections") or None
    tags = {
        "course": path_snapped or llm_course or path_course or rule_course or "",
        "type": llm_type or guess_doc_type(filename, content),
        "keywords": llm_keywords or extract_keywords(content),
        "sections": llm_sections or [o.get("title", "") for o in outline[:12] if o.get("title")],
    }
    semester = guess_semester(filename + " " + content[:200])
    if semester:
        tags["semester"] = semester
    return tags


async def _llm_tags(filename: str, content: str, outline: list[dict], course_names: list[str],
                    folder: str | None, user: User) -> dict | None:
    """用这位用户自己的模型配置打标签。候选课程名就是 TA 课程库里的名字；模型的输出逐项校验。"""
    names = "、".join(course_names) if course_names else "（还没有课程）"
    prompt = (
        "请为下面的学习资料生成归档标签。\n"
        f"这位用户课程库里的课程：{names}。课程请从中选最贴切的一门并原样填写；都不合适就写「其他(自填)」。\n"
        f"文件名：{filename}\n"
        f"章节结构：{json.dumps([o.get('title') for o in outline[:15]], ensure_ascii=False)}\n"
        f"内容开头：{content[:1200]}\n"
        '输出 JSON：{"course":"课程名","type":"课件|试题|笔记|论文|资料","keywords":["关键词1","关键词2"],'
        '"sections":["章节1","章节2"]}'
    )
    opts = user_llm_options(user)
    if folder:
        prompt += f"（这份资料来自目录「{folder}」，课程更可能是这个目录对应的那门）\n"
    try:
        result = await llm.chat_json(prompt, model=opts.pop("model", None) or settings.llm_fast_model, **opts)
    except Exception:  # noqa: BLE001
        logger.exception("自动打标签时模型调用出错，改用规则结果：%s", filename)
        return None
    if not isinstance(result, dict):
        return None
    course = str(result.get("course") or "").strip()
    if course.lower() in ("其他", "其他(自填)", "无", "未知", "不确定", "null", "none", ""):
        course = ""
    return {
        "course": course[:MAX_COURSE_NAME],
        "type": _norm_doc_type(result.get("type")),
        "keywords": _clean_keywords(result.get("keywords")),
        "sections": _clean_sections(result.get("sections")),
    }


def _norm_doc_type(value) -> str:
    """资料类型只认五种。模型给了「期末试卷」「作业答案」这类说法，就按线索归到最接近的一种。"""
    if isinstance(value, str) and value.strip() in DOC_TYPES:
        return value.strip()
    return guess_doc_type(str(value or ""))


def _clean_keywords(value, limit: int = MAX_KEYWORDS) -> list[str]:
    if isinstance(value, str):
        value = re.split(r"[,，、;；\s]+", value)
    if not isinstance(value, (list, tuple)):
        return []
    out: list[str] = []
    for k in value:
        if not isinstance(k, str):
            continue
        k = k.strip()[:16]
        if k and k not in out:
            out.append(k)
        if len(out) >= limit:
            break
    return out


def _clean_sections(value) -> list[str]:
    """章节名取模型给的；模型没给就用解析出来的 outline。"""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    return [str(s).strip()[:60] for s in value if str(s).strip()][:12]


def get_or_create_course(db: Session, user_id: int, name: str) -> Course | None:
    name = (name or "").strip()[:MAX_COURSE_NAME]
    if not name:
        return None
    course = db.query(Course).filter_by(user_id=user_id, name=name).first()
    if course is None:
        course = Course(user_id=user_id, name=name)
        db.add(course)
        db.flush()
    return course


async def ingest_file(db: Session, user_id: int, stored_path: str, filename: str, *,
                      forced_course_name: str | None = None,
                      forced_doc_type: str | None = None,
                      original_source_path: str | None = None,
                      use_llm: bool = True) -> DocumentFile:
    """完整入库管线。抛出 ValueError 表示这份资料没有入库，原因是可以直接给用户看的一句话；
    落盘的文件由调用方清理。

    取不到正文就不建档：扫描版 PDF、没装 OCR 的图片、旧版 .doc/.ppt 都如实报错，
    不再生成「看着已归档、其实搜不到」的占位条目。建档之后如果分块或向量化出错，
    会把已经写的行、分块、向量全部撤回。
    """
    try:
        parsed = await run_in_threadpool(parse_file, stored_path)
    except ValueError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("解析失败: %s", filename)
        raise ValueError("文档解析失败，可能是文件已经损坏或加了密码保护") from exc

    content = (parsed.text or "").strip()
    if len(re.sub(r"\s+", "", content)) < MIN_BODY_CHARS:
        raise ValueError(NO_BODY_MSG + (f"（{parsed.note}）" if parsed.note else ""))

    tags = await auto_tags(filename, content, parsed.outline,
                           original_source_path or "", db=db, user_id=user_id, use_llm=use_llm)
    if forced_course_name:
        tags["course"] = str(forced_course_name).strip()[:MAX_COURSE_NAME]
    if forced_doc_type and tags.get("type") in (None, "", "资料"):
        tags["type"] = _norm_doc_type(forced_doc_type)
    tags["course"] = (tags.get("course") or "").strip()[:MAX_COURSE_NAME]
    course = get_or_create_course(db, user_id, tags["course"])

    f = DocumentFile(
        user_id=user_id, course_id=course.id if course else None,
        filename=filename, file_type=os.path.splitext(filename)[1].lower().lstrip("."),
        size=os.path.getsize(stored_path), stored_path=stored_path,
        content=content, outline=json.dumps(parsed.outline, ensure_ascii=False),
        tags=json.dumps(tags, ensure_ascii=False), status="ready",
    )
    db.add(f)
    file_id = None
    try:
        db.flush()
        file_id = f.id
        chunks = await run_in_threadpool(chunk_document, parsed)
        vectors, backend = await embedder.embed_with_backend([c["text"] for c in chunks])
        await ensure_vector_backend(db, user_id, backend)
        await run_in_threadpool(_index_chunks, db, f, chunks, vectors, backend)
        db.commit()
    except Exception:
        db.rollback()
        if file_id is not None:
            vector_store.remove_file(user_id, file_id)
        logger.exception("分块 / 向量化失败，这份资料已整体回滚: %s", filename)
        raise ValueError("入库失败：建立索引时出错，请稍后再试") from None
    return f


async def ensure_vector_backend(db: Session, user_id: int, backend: str) -> tuple[str, str]:
    """这位用户的向量库现在是不是全部由 backend 产出的？不是就整体重建一次。

    API 向量是语义向量，本地是词面哈希向量，两种放到一起比相似度没有意义。换过嵌入模型、API 中途失败
    退回本地、向量库文件损坏，都会让库里混进另一种向量。每次检索 / 入库前都对一下：
    不一致就从资料正文整体重建（API 重建只要几次调用），重建失败就整体退回本地。
    """
    want = (backend, embedder.model_name(backend))
    async with _vector_lock(user_id):
        have = vector_store.describe(user_id)
        if have[0] is None or have == want:
            return want
        if want[0] == "api" and time.monotonic() < _api_retry_at.get(user_id, 0.0):
            # 刚才重建失败过：这段时间内不再反复试 API，直接用本地的，免得每次检索都白跑一趟
            await rebuild_vectors(db, user_id, "local")
            return ("local", "local-hash")
        logger.warning("用户 %s 的向量库是 %s 产出的，要换成 %s：从资料正文整体重建一次",
                       user_id, have[0], want[0])
        try:
            await rebuild_vectors(db, user_id, want[0])
            return want
        except Exception:  # noqa: BLE001
            logger.exception("用户 %s 的向量重建为 %s 失败，整体退回本地哈希向量", user_id, want[0])
            if want[0] == "api":
                _api_retry_at[user_id] = time.monotonic() + _API_RETRY_COOLDOWN
            await rebuild_vectors(db, user_id, "local")
            return ("local", "local-hash")


_vector_locks: dict[int, tuple[object, asyncio.Lock]] = {}


def _vector_lock(user_id: int) -> asyncio.Lock:
    """同一个用户的「对后端 / 重建」串行执行，免得两个请求同时各重建一遍。"""
    loop = asyncio.get_running_loop()
    entry = _vector_locks.get(user_id)
    if entry is None or entry[0]() is not loop:
        entry = _vector_locks[user_id] = (weakref.ref(loop), asyncio.Lock())
    return entry[1]


_api_retry_at: dict[int, float] = {}
_API_RETRY_COOLDOWN = 600.0     # API 重建失败后，这段时间内不再反复试


async def rebuild_vectors(db: Session, user_id: int, backend: str) -> None:
    """从资料正文重算这位用户全部分块的向量，整体覆盖向量库（换后端 / 向量库损坏时用）。"""
    rows = await run_in_threadpool(_chunk_rows, db, user_id)
    vectors, used = await embedder.embed_with_backend([r[3] for r in rows], backend=backend)
    await run_in_threadpool(
        vector_store.replace_all, user_id,
        [{"chunk_id": r[0], "file_id": r[1], "course_id": r[2], "vector": v} for r, v in zip(rows, vectors)],
        used, embedder.model_name(used))
    logger.info("用户 %s 的 %s 个分块已用 %s 重建向量", user_id, len(rows), used)


def _chunk_rows(db: Session, user_id: int) -> list[tuple[int, int, int | None, str]]:
    """数据库里这位用户的全部 (chunk_id, file_id, course_id, 正文)。"""
    return [(r.id, r.file_id, r.course_id, r.text) for r in
            db.query(Chunk.id, Chunk.file_id, Chunk.course_id, Chunk.text)
              .filter(Chunk.user_id == user_id).order_by(Chunk.file_id, Chunk.chunk_index).all()]


def _index_chunks(db: Session, f: DocumentFile, chunks: list[dict], vectors: list[list[float]],
                  backend: str) -> None:
    """写分块行（flush 拿到 id）→ 把向量整体写进向量库。在调用方的 try/except 里，出错整体回滚。"""
    rows = [Chunk(user_id=f.user_id, file_id=f.id, chunk_index=i, text=c["text"], page=c["page"],
                  section=c["section"], bm25_tokens="\u0001".join(tokenize_for_local(c["text"])))
            for i, c in enumerate(chunks)]
    db.add_all(rows)
    db.flush()
    vector_store.replace_file(f.user_id, f.id, [
        {"chunk_id": r.id, "file_id": f.id, "course_id": f.course_id, "vector": v}
        for r, v in zip(rows, vectors)], backend=backend, model=embedder.model_name(backend))
    f.chunk_count = len(rows)


async def reindex_file(db: Session, f: DocumentFile) -> None:
    """换课程后同步索引：分块、向量化，整体替换这份资料的旧索引——要么全部换新，要么保持原样。"""
    if not f.stored_path or not os.path.exists(f.stored_path):
        raise ValueError("原始文件不在服务器上，无法重建索引")
    try:
        parsed = await run_in_threadpool(parse_file, f.stored_path)
        chunks = await run_in_threadpool(chunk_document, parsed)
        vectors, backend = await embedder.embed_with_backend([c["text"] for c in chunks]) if chunks else ([], "local")
        await ensure_vector_backend(db, f.user_id, backend)
        db.query(Chunk).filter_by(file_id=f.id).delete()
        await run_in_threadpool(_index_chunks, db, f, chunks, vectors, backend)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("重建索引失败，保持原样 file_id=%s", f.id)
        raise ValueError("重建索引失败，请稍后再试") from None


# ---------------- 文件名 → 截止日期提示 ----------------
# 必须有「截止 / 交 / due」这类标记词紧跟在日期后面，免得把版本号 2.1、章节号 3-5 当成日期。
_DDL_RE = re.compile(
    r"(?<![\d.])(?:"
    r"(?:(?P<y>(?:19|20)\d{2})[年.\-/])?(?P<m>\d{1,2})[月.\-_](?P<d>\d{1,2})[日号]?"    # 年月日 / 月日
    r"|(?P<ymd>(?:19|20)\d{6})"                                                        # 年月日连写：20270105
    r"|(?P<md>\d{4})"                                                                  # 月日连写：0820
    r")(?!\d)"
    r"(?:\s*(?:(?P<ap>上午|早上|早晨|中午|下午|傍晚|晚上|凌晨)\s*)?(?P<h>\d{1,2})"
    r"(?:[:：](?P<mi>\d{2})|点(?:(?P<mi2>\d{1,2})分?|(?P<half>半))?)?)?"    # 可选的时刻
    r"\s*(?:[-_—]\s*)?(?:截止|之前|前|due|上交|提交|交)",
    re.I,
)


def filename_ddl_hint(filename: str, now: datetime | None = None) -> tuple[str | None, datetime | None]:
    """从文件名里认出「某月某日截止」。只返回提示，不写库——以前会悄悄建一条 DDL，
    而文件名里的日期多半是早就交过的作业，自动建提醒只会制造噪音。上传结果里的 ddl_hint
    交给前端，让用户确认后再建。

    返回 (标题, 截止时间)；认不出、日期无效（2 月 30 日）或已经过去的，一律返回 (None, None)。
    """
    now = now or datetime.now()
    m = _DDL_RE.search(filename or "")
    if not m:
        return None, None
    if m.group("ymd"):
        year, month, day = int(m.group("ymd")[:4]), int(m.group("ymd")[4:6]), int(m.group("ymd")[6:])
    elif m.group("md"):
        year, month, day = now.year, int(m.group("md")[:2]), int(m.group("md")[2:])
    else:
        year, month, day = int(m.group("y") or now.year), int(m.group("m")), int(m.group("d"))
    hour, minute = 23, 59
    if m.group("h"):
        hour, minute = int(m.group("h")), int(m.group("mi") or m.group("mi2") or 0)
        if minute > 59 or hour > 23:
            return None, None
        ap = m.group("ap") or ""
        if ap in ("下午", "晚上", "傍晚", "中午") and hour < 12:
            hour += 12
        elif ap in ("凌晨", "早上", "早晨", "上午") and hour == 12:
            hour = 0
    elif m.group("half"):
        hour, minute = 23, 30
    try:
        due = datetime(year, month, day, hour, minute)
    except ValueError:
        return None, None
    if due <= now:
        return None, None
    name = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", filename or "")      # 去掉扩展名
    title = (name[:m.start()] + name[m.end():]).strip(" -_—–:：,，、./\\")
    title = re.sub(r"\s{2,}", " ", title).strip(" -_—–:：,，、./\\")
    return (title or name[:30])[:30], due


SUPPORTED = SUPPORTED_EXT
