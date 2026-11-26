"""规则模式日期解析的单元测试：各种说法、边界值、日历上不存在的日期。

运行：cd backend && python -m pytest tests -q
"""
from datetime import datetime

from app.services.dateparse import invalid_date, parse_datetime, relative_days_phrase

# 基准时间：2026-11-26 是星期四
NOW = datetime(2026, 11, 26, 10, 0, 0)


def parsed(text):
    hit = parse_datetime(text, NOW)
    return hit[0] if hit else None


def test_full_dates():
    assert parsed("2027年1月10号交") == datetime(2027, 1, 10, 23, 59)
    assert parsed("2027-01-10 18:00 截止") == datetime(2027, 1, 10, 18, 0)
    assert parsed("2026/12/25") == datetime(2026, 12, 25, 23, 59)


def test_month_day_without_year_takes_next_occurrence():
    assert parsed("12月5号晚上10点截止") == datetime(2026, 12, 5, 22, 0)
    assert parsed("记一下高数作业1月10号截止") == datetime(2027, 1, 10, 23, 59)
    assert parsed("结课论文 5.20 交") == datetime(2027, 5, 20, 23, 59)
    assert parsed("11-30 之前提交") == datetime(2026, 11, 30, 23, 59)


def test_day_only_rolls_to_next_month():
    assert parsed("16号交实验报告") == datetime(2026, 12, 16, 23, 59)
    assert parsed("28号交实验报告") == datetime(2026, 11, 28, 23, 59)
    assert parsed("31号交") == datetime(2026, 12, 31, 23, 59)       # 11 月没有 31 号


def test_invalid_calendar_dates_are_not_guessed():
    for text in ("2月30日交", "11月31号交作业", "2027年2月29日截止", "13月5号交", "0月0日"):
        assert parse_datetime(text, NOW) is None, text
    assert invalid_date("帮我记一下作业2月30日交", NOW) == "2月30日"
    assert invalid_date("11月31号交作业", NOW) == "11月31号"
    assert invalid_date("12月5号交作业", NOW) is None


def test_relative_days():
    assert parsed("今天下午3点交") == datetime(2026, 11, 26, 15, 0)
    assert parsed("明天下午3点交英语作文") == datetime(2026, 11, 27, 15, 0)
    assert parsed("后天交") == datetime(2026, 11, 28, 23, 59)
    assert parsed("大后天交") == datetime(2026, 11, 29, 23, 59)
    assert parsed("3天后交") == datetime(2026, 11, 29, 23, 59)


def test_weekdays():
    assert parsed("周五要交实验报告") == datetime(2026, 11, 27, 23, 59)      # 最近的一个周五
    assert parsed("周三交") == datetime(2026, 12, 2, 23, 59)                 # 本周三已过，顺延
    assert parsed("星期一交") == datetime(2026, 11, 30, 23, 59)
    assert parsed("下周三考离散") == datetime(2026, 12, 2, 23, 59)
    assert parsed("下周五交") == datetime(2026, 12, 4, 23, 59)
    assert parsed("下下周一交") == datetime(2026, 12, 7, 23, 59)
    assert parsed("本周五交") == datetime(2026, 11, 27, 23, 59)
    assert parsed("周日交") == datetime(2026, 11, 29, 23, 59)
    assert parse_datetime("上周五交", NOW) is None                            # 过去的星期不解析


def test_weekend_and_week_span():
    assert parsed("周末交") == datetime(2026, 11, 28, 23, 59)
    assert parsed("下周末交") == datetime(2026, 12, 5, 23, 59)
    assert parsed("这个周末交") == datetime(2026, 11, 28, 23, 59)
    assert parsed("本周内交") == datetime(2026, 11, 29, 23, 59)
    assert parsed("下周之前交") == datetime(2026, 12, 6, 23, 59)
    assert parse_datetime("周末交", datetime(2026, 11, 29, 9, 0)) == (
        datetime(2026, 12, 5, 23, 59), "周末", False)                         # 周日说「周末」指下一个周六


def test_month_end_next_month_festivals():
    assert parsed("月底截止") == datetime(2026, 11, 30, 23, 59)
    assert parsed("下个月15号交") == datetime(2026, 12, 15, 23, 59)
    assert parsed("下个月底交") == datetime(2026, 12, 31, 23, 59)
    assert parse_datetime("下个月交", NOW) is None                            # 不猜，交给上层去问
    assert parsed("元旦前交") == datetime(2026, 12, 31, 23, 59)
    assert parsed("国庆交") == datetime(2027, 10, 1, 23, 59)
    assert parsed("圣诞节交") == datetime(2026, 12, 25, 23, 59)


def test_times():
    assert parsed("12月1日下午三点交") == datetime(2026, 12, 1, 15, 0)
    assert parsed("12月1日晚上8点半交") == datetime(2026, 12, 1, 20, 30)
    assert parsed("12月1日14:30交") == datetime(2026, 12, 1, 14, 30)
    assert parsed("12月1日早上9点交") == datetime(2026, 12, 1, 9, 0)
    assert parsed("12月1日凌晨2点交") == datetime(2026, 12, 1, 2, 0)
    assert parsed("12月1日中午12点交") == datetime(2026, 12, 1, 12, 0)
    assert parsed("12月1日晚上12点交") == datetime(2026, 12, 1, 23, 59)
    assert parsed("12月1日24:00交") == datetime(2026, 12, 1, 23, 59)
    assert parsed("12月1日10点20分交") == datetime(2026, 12, 1, 10, 20)
    assert parsed("12月1日下午交") == datetime(2026, 12, 1, 14, 0)


def test_false_positives():
    assert parsed("明天早点交实验报告") == datetime(2026, 11, 27, 23, 59)     # 「早点」不是凌晨 1 点
    assert parsed("第3-5章作业周五交") == datetime(2026, 11, 27, 23, 59)       # 章节范围不是 3 月 5 日
    assert parse_datetime("在3号楼交", NOW) is None
    assert parse_datetime("3日内交", NOW) is None
    assert parse_datetime("晚上10点前交", NOW) is None                         # 只有时间没有日期：不猜


def test_feb_29():
    assert parsed("2月29日交") == datetime(2028, 2, 29, 23, 59)


def test_relative_phrase():
    now = datetime(2026, 11, 26, 10, 0)
    assert relative_days_phrase(datetime(2026, 11, 26, 22, 0), now) == "今天"
    assert relative_days_phrase(datetime(2026, 11, 27, 22, 0), now) == "明天"
    assert relative_days_phrase(datetime(2026, 11, 28, 22, 0), now) == "后天"
    assert relative_days_phrase(datetime(2026, 11, 30, 22, 0), now) == "4天后"
    assert relative_days_phrase(datetime(2026, 11, 20, 22, 0), now) == "已过6天"


def test_never_crashes_on_noise():
    import random
    random.seed(7)
    pieces = ["下下周", "月", "号", "点", "半", "-", ".", "/", "年", "日", "周", "星期", "12", "0", "31", "99",
              "24", ":", "凌晨", "晚上", "前", "后", "第", "章", "周末", "月底"]
    for _ in range(3000):
        text = "".join(random.choice(pieces) for _ in range(random.randint(1, 9)))
        hit = parse_datetime(text, NOW)            # 不抛异常即可；解析成什么都不做要求
        assert hit is None or isinstance(hit[0], datetime)
        invalid_date(text, NOW)
