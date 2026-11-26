"""中文自然语言日期时间解析（规则优先，LLM 兜底在 agent 层调用）。

规则模式靠它理解截止时间；LLM 模式下模型已经把日期换算好了，用不到这里。
但 LLM 一旦不可用，对话会降级到规则模式，所以这里的覆盖面决定了「兜底还能办多少事」。

支持格式示例：
    2026年8月16号 / 2026-08-16 / 8月16日 / 8-16 / 8/16 / 8.16
    今天 / 明天 / 后天 / 大后天 / 3天后
    周五 / 本周五 / 下周三 / 下下周一 / 周末 / 下周末
    月底 / 下个月15号 / 国庆 / 元旦
    下午3点 / 下午三点 / 晚上8点半 / 14:30 / 早上9点 / 凌晨2点 / 中午12点
    8月16号下午2点 / 明天晚上8点半 / 16号交
默认缺省时间为 23:59。

日历上不存在的日期（2 月 30 日、11 月 31 日）不会被悄悄换成别的日子，
而是由 invalid_date() 指出来，让调用方去向用户确认。
"""
import calendar
import re
from datetime import datetime, timedelta

CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8,
          "九": 9, "十": 10, "十一": 11, "十二": 12, "两": 2, "廿": 20, "卅": 30}
CN_WEEK = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}

# 固定日期的节日：说法 → (月, 日)。「X 前」按前一天算。
FESTIVALS = [("元旦", 1, 1), ("劳动节", 5, 1), ("五一", 5, 1), ("国庆节", 10, 1),
             ("国庆", 10, 1), ("圣诞节", 12, 25), ("圣诞", 12, 25), ("平安夜", 12, 24)]

_FULL_YEAR = re.compile(r"(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*[号日]?")
_FULL_ISO = re.compile(r"(?<!\d)(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)")
_MONTH_DAY = re.compile(r"(?<![\d.])(\d{1,2})\s*月\s*(\d{1,2})\s*[号日]?")
# 8-16 / 8/16 / 8.16：前后都不能再接数字或「第3-5章」这类序号
_SLASH_DAY = re.compile(r"(?<![\d.第章课周次题页人组\-])(\d{1,2})\s*[/.\-]\s*(\d{1,2})(?![\d.\-章课周次题页人组号个])")
# 只有「16号」：后面不能是「3号楼」「3日内」这些
_DAY_ONLY = re.compile(r"(?<![\d.])(\d{1,2})\s*[号日](?![\d年号期楼栋教室条个位本内科常晚子])")
_NEXT_MONTH_DAY = re.compile(r"下个?月\s*(\d{1,2})\s*[号日]?")
_WEEKDAY = re.compile(r"(?<![上以])\s*(下下|下|本|这)?\s*(?:周|星期)\s*([一二三四五六日天])")
_WEEK_SPAN = re.compile(r"(下下|下|本|这)?\s*(?:周|星期)(?:之?内|以内|前|之前|以前)")


def _cn_to_int(s: str) -> int | None:
    s = s.strip()
    if s.isdigit():
        return int(s)
    if s in CN_NUM:
        return CN_NUM[s]
    # 十 / 十五 / 二十五
    if s.startswith("十"):
        rest = s[1:]
        return 10 + (CN_NUM.get(rest, 0) if rest else 0)
    if "十" in s:
        a, _, b = s.partition("十")
        return CN_NUM.get(a, 1) * 10 + (CN_NUM.get(b, 0) if b else 0)
    return None


def _safe_date(year: int, month: int, day: int) -> datetime | None:
    """日历上不存在就返回 None，不抛异常。"""
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    if day > calendar.monthrange(year, month)[1]:
        return None
    return datetime(year, month, day)


def _next_occurrence(year: int, month: int, day: int, floor: datetime) -> datetime | None:
    """取 year 年起最近一个不早于 floor 的同月同日（2 月 29 日最多往后找 8 年）。"""
    for y in range(year, year + 9):
        cand = _safe_date(y, month, day)
        if cand is not None and cand >= floor:
            return cand
    return None


def invalid_date(text: str, now: datetime | None = None) -> str | None:
    """文本里写了日历上不存在的日期时，返回那段说法（如「2月30日」），否则返回 None。"""
    now = now or datetime.now()
    for pat, has_year in ((_FULL_YEAR, True), (_FULL_ISO, True), (_MONTH_DAY, False)):
        m = pat.search(text)
        if not m:
            continue
        year = int(m.group(1)) if has_year else now.year
        month, day = (int(m.group(2)), int(m.group(3))) if has_year else (int(m.group(1)), int(m.group(2)))
        if _safe_date(year, month, day) is None or _safe_date(year + 1, month, day) is None:
            return m.group(0).strip()
    return None


def _resolve_date(text: str, now: datetime) -> tuple[datetime, str] | None:
    """返回 (日期 datetime, 命中的原文)。只解析日期部分。"""
    floor = now - timedelta(days=2)        # 刚过去两天内的日子原样返回，由上层按「已过期」处理
    start_of_today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    monday = start_of_today - timedelta(days=now.weekday())

    # 1) 最具体的说法优先：「下个月 15 号」不能被当成「这个月 15 号」
    m = re.search(r"下个?月\s*(?:底|末)", text)
    if m:
        first_next = datetime(now.year, now.month, 28) + timedelta(days=4)
        return first_next.replace(day=calendar.monthrange(first_next.year, first_next.month)[1]), m.group(0)
    m = _NEXT_MONTH_DAY.search(text)
    if m:
        first_next = datetime(now.year, now.month, 28) + timedelta(days=4)
        got = _safe_date(first_next.year, first_next.month, int(m.group(1)))
        return (got, m.group(0)) if got else None
    if re.search(r"下个?月", text):
        return None                        # 只说「下个月交」：不猜，让上层去问几号

    # 2) 带年份的完整日期
    m = _FULL_YEAR.search(text) or _FULL_ISO.search(text)
    if m:
        got = _safe_date(*map(int, m.groups()))
        return (got, m.group(0).strip()) if got else None

    # 3) 月日 / 16号：取最近一个还没到的
    m = _MONTH_DAY.search(text) or _SLASH_DAY.search(text)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        if not (1 <= month <= 12 and 1 <= day <= 31):
            return None
        got = _next_occurrence(now.year, month, day, floor)
        return (got, m.group(0).strip()) if got else None
    m = _DAY_ONLY.search(text)
    if m:
        day = int(m.group(1))
        got = _safe_date(now.year, now.month, day)
        if got is None or got < floor:                      # 本月没有这一天，或已经过了：看下个月
            first_next = datetime(now.year, now.month, 28) + timedelta(days=4)
            got = _safe_date(first_next.year, first_next.month, day)
        return (got, m.group(0)) if got else None

    # 4) 节日（「国庆前」按前一天算）
    for name, month, day in FESTIVALS:
        if name in text:
            before = bool(re.search(re.escape(name) + r"\s*(?:之?前|以前)", text))
            for year in (now.year, now.year + 1):
                got = _safe_date(year, month, day)
                got = got - timedelta(days=1) if got and before else got
                if got is not None and got >= floor:
                    return got, name
            return None

    # 5) 相对天数
    m = re.search(r"(\d{1,3})\s*天[后後]", text)
    if m:
        return start_of_today + timedelta(days=int(m.group(1))), m.group(0)
    for word, delta in (("大后天", 3), ("后天", 2), ("明天", 1), ("今天", 0), ("今晚", 0)):
        if word in text:
            return start_of_today + timedelta(days=delta), word

    # 6) 星期：下周X 一定是下一周的 X；单独说「周五」是最近的一个周五
    m = _WEEKDAY.search(text)
    if m:
        wd = CN_WEEK[m.group(2)]
        prefix = m.group(1) or ""
        if prefix == "下下":
            target = monday + timedelta(days=14 + wd)
        elif prefix == "下":
            target = monday + timedelta(days=7 + wd)
        elif prefix:
            target = monday + timedelta(days=wd)             # 本周X 已经过去就顺延到下周
            if target < start_of_today - timedelta(days=2):
                target += timedelta(days=7)
        else:
            target = start_of_today + timedelta(days=(wd - now.weekday()) % 7)
        return target, m.group(0).strip()
    for word, weeks in (("下周末", 1), ("本周末", 0), ("这个周末", 0), ("周末", 0)):
        if word in text:
            sat = monday + timedelta(days=5 + 7 * weeks)
            if weeks == 0 and sat < start_of_today:
                sat += timedelta(days=7)                     # 周日说「周末」指下一个周六
            return sat, word

    # 7) 月底；「本周内 / 下周之前」按那一周的周日算
    if "月底" in text or "月末" in text:
        last = calendar.monthrange(now.year, now.month)[1]
        return start_of_today.replace(day=last), "月底" if "月底" in text else "月末"
    m = _WEEK_SPAN.search(text)
    if m:
        weeks = {"下下": 2, "下": 1}.get(m.group(1) or "", 0)
        return monday + timedelta(days=6 + 7 * weeks), m.group(0).strip()
    return None


def _resolve_time(text: str) -> tuple[int, int] | None:
    """返回 (hour, minute)；未解析到时间返回 None（默认 23:59 由调用方处理）。"""
    m = re.search(r"(\d{1,2})\s*[:：点时]\s*(\d{1,2})\s*分?", text)
    if m:
        hour, minute = int(m.group(1)), int(m.group(2))
        if hour == 24 and minute == 0:
            return 23, 59                    # 「24:00」是当天的最后一刻
        return (hour, minute) if hour <= 23 and minute <= 59 else None
    m = re.search(r"(\d{1,2})\s*(?:点|:|：|时)\s*半", text)
    if m:
        hour = int(m.group(1))
        return (hour, 30) if hour <= 23 else None
    m = re.search(r"(\d{1,2})\s*(?:点|:|：|时)(?![\d半])", text)
    if m:
        hour = int(m.group(1))
        return (23, 59) if hour == 24 else ((hour, 0) if hour <= 23 else None)
    # 中文数字的时刻：「下午三点」「两点半」；「早点交」「晚点交」里的「点」不算
    m = re.search(r"(?<![早晚一那这哪有点])\s*([一二两三四五六七八九十]{1,3})\s*点\s*(半)?", text)
    if m:
        hour = _cn_to_int(m.group(1))
        if hour and hour <= 23:
            return hour, 30 if m.group(2) else 0
    if "中午" in text or "正午" in text:
        return 12, 0
    if "傍晚" in text:
        return 18, 0
    if "晚上" in text or "今晚" in text or "夜里" in text:
        return 20, 0
    if "下午" in text:
        return 14, 0
    if "上午" in text or "早上" in text or "早晨" in text:
        return 9, 0
    return None


def parse_datetime(text: str, now: datetime | None = None) -> tuple[datetime, str, bool] | None:
    """解析文本中的日期时间。

    返回 (datetime, 命中原文, 是否解析到具体时间)；
    解析不到日期时返回 None。只有时间没有日期时不做推断（让上层去问日期）。
    """
    now = now or datetime.now()
    time_hit = _resolve_time(text)
    if any(w in text for w in ("中午", "下午", "傍晚", "晚上", "夜里")) and time_hit and time_hit[0] < 12:
        time_hit = (time_hit[0] + 12, time_hit[1])            # 下午3点 → 15:00
    if any(w in text for w in ("晚上", "夜里", "半夜", "午夜")) and time_hit and time_hit[0] == 12:
        time_hit = (23, 59)                                   # 「晚上12点」是当天的最后一刻，不是中午

    date_hit = _resolve_date(text, now)
    if date_hit is None:
        return None
    dt, matched = date_hit
    hour, minute = time_hit if time_hit else (23, 59)
    result = dt.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return result, matched, time_hit is not None


def relative_days_phrase(due: datetime, now: datetime | None = None) -> str:
    """生成「3天后」「明天」「今天」等友好描述。"""
    now = now or datetime.now()
    days = (due.date() - now.date()).days
    if due < now:
        if days < 0:
            return f"已过{abs(days)}天"
        hours = (now - due).total_seconds() / 3600      # 当天已经过了时刻：说「已过期几小时」而不是「今天」
        return f"已过期{int(hours) + 1}小时" if hours >= 1 else "已过期不到 1 小时"
    if days == 0:
        return "今天"
    if days == 1:
        return "明天"
    if days == 2:
        return "后天"
    if days < 30:
        return f"{days}天后"
    return f"{days // 30}个月{days % 30}天后"
