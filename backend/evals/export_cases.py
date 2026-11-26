"""把评测代码导出成《用例集》文档（docs/用例集.md）。

比赛要求提交「至少 10 条测试用例，覆盖正常 / 异常 / 边界场景」。这里不让文档和代码各写一份：
用例的输入、预期结果直接从 evals/cases.py 与 evals/mechanics.py 里读出来，结果取最近一次评测的
JSON，所以文档里的每一条都对应一条真的会自动运行的用例，改动用例后重新生成即可。

    cd backend
    python -m evals.run_evals --label final          # 先跑一遍评测
    python -m evals.export_cases --results evals/results/final.json --out ../docs/用例集.md
"""
from __future__ import annotations

import argparse
import json
from datetime import date, datetime
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
KIND_LABEL = {"normal": "正常", "abnormal": "异常", "boundary": "边界"}


def _cells(fn) -> dict:
    """闭包工厂的参数（检查器都是闭包，参数名在 co_freevars 里）。"""
    free = getattr(fn.__code__, "co_freevars", ()) or ()
    closure = getattr(fn, "__closure__", None) or ()
    return dict(zip(free, (c.cell_contents for c in closure)))


def _d(value) -> str:
    if isinstance(value, (date, datetime)):
        return value.strftime("%m月%d日")
    return str(value)


def _hm(at) -> str:
    return f"{at[0]:02d}:{at[1]:02d}" if at else ""


def describe(check) -> str:
    """把一个检查器翻译成一句给人看的「预期结果」。"""
    factory = getattr(check, "__qualname__", "").split(".")[0]
    c = _cells(check)
    if factory == "all_of":
        return "；".join(describe(x) for x in c["checks"])
    if factory == "either":
        return " 或 ".join(f"（{describe(x)}）" for x in c["branches"])
    simple = {"no_error": "不出现通用报错文案", "no_new_ddl": "不新建任务",
              "new_ddl_not_past": "新建的任务都在未来", "reply_asks": "向用户追问，而不是自作主张"}
    if factory in simple:
        return simple[factory]
    if factory == "new_ddl_count":
        return f"新建任务共 {c['n']} 条"
    if factory == "new_ddl":
        when = f"，截止 {_d(c['due'])}" if c.get("due") else ""
        when += f" {_hm(c.get('at'))}" if c.get("at") else ""
        return f"新建 {c['count']} 条含「{c['sub']}」的任务{when}"
    if factory == "new_ddl_on":
        md = c["month_day"]
        return f"按最近一个未到的 {md.month}月{md.day}日 记下「{c['sub']}」{_hm(c.get('at'))}".strip()
    if factory == "due_now":
        return f"「{c['sub']}」的截止时间变为 {_d(c['due'])} {_hm(c.get('at'))}".strip()
    if factory == "still_pending":
        return f"「{c['sub']}」仍是待办（没被误标完成）"
    if factory == "ddl_done":
        return f"「{c['sub']}」标记为已完成"
    if factory == "ddl_gone":
        return f"「{c['sub']}」已删除"
    if factory == "ddl_kept":
        return f"「{c['sub']}」没有被删除"
    if factory == "reply_has":
        return f"回复提到「{' / '.join(c['words'])}」之一"
    if factory == "reply_lacks":
        return f"回复不出现「{' / '.join(c['words'])}」"
    if factory == "reply_longer_than":
        return f"回复超过 {c['n']} 字（像样地回答了）"
    if factory == "has_card":
        return f"附带 {c['kind']} 卡片"
    if factory == "calls_le":
        return f"模型调用不超过 {c['n']} 次"
    if factory == "exam_created":
        when = f"（{c['exam_date'].month}月{c['exam_date'].day}日）" if c.get("exam_date") else ""
        return f"生成「{c['course_sub']}」的复习计划{when}"
    if factory == "exam_count":
        return f"「{c['course_sub']}」的复习计划恰好 {c['n']} 份"
    if factory == "file_course_is":
        return f"「{c['filename_sub']}」归入课程「{c['course_name']}」"
    return factory or "—"


def _turns_text(case) -> str:
    out = []
    for i, t in enumerate(case.turns, start=1):
        say = t.say.replace("\n", " ⏎ ")
        if len(say) > 60:
            say = say[:57] + "…"
        out.append(f"第 {i} 轮「{say}」")
    return "<br>".join(out)


def _expects_text(case) -> str:
    out = []
    for i, t in enumerate(case.turns, start=1):
        out.append(f"第 {i} 轮：" + "；".join(describe(c) for c in t.checks))
    return "<br>".join(out)


def _mark(rec: dict | None) -> str:
    if rec is None:
        return "未运行"
    return "通过" if rec["ok"] else f"未通过：{rec.get('reason', '')[:80]}"


# 界面层面的手工用例：自动化评测覆盖不到的入口（上传、预览、导出、提醒、订阅等）。
# 「验证情况」如实填写：只有真的在浏览器里按步骤操作过才写已验证。
MANUAL_CASES = [
    ("UI-01", "normal", "demo1 已登录", "资料库 → 把一份 PDF 课件拖进上传区",
     "入库成功；卡片显示课程、类型、章节关键词、大小；随后在对话里问这份资料的内容能得到带引用的回答", "待验证"),
    ("UI-02", "abnormal", "demo1 已登录", "资料库 → 上传一个 .exe 文件；再上传一个 0 字节的 .pdf",
     "两次都被拒绝并说明原因（不支持的格式 / 文件为空）；同批的其他文件不受影响；库里不留下坏记录", "待验证"),
    ("UI-03", "normal", "demo1 已登录", "DDL 看板 →「粘贴通知提取」→ 粘贴一段含两条截止时间的群通知",
     "弹出识别结果表，每条可改标题和时间；点「确认添加」后才进入看板；直接关闭则什么都不写入", "待验证"),
    ("UI-04", "abnormal", "demo1 已登录", "DDL 看板 →「截图识别」→ 上传一张不含文字的图片",
     "提示没有识别到文字，不报 500、不写入任何任务", "待验证"),
    ("UI-05", "normal", "demo1 已登录", "对话输入「帮我记一下高数作业 下周五 晚上10点截止」",
     "出现「正在记录截止任务」步骤 →「已加入看板」卡片 →正文说明截止时间；看板里立刻能看到", "待验证"),
    ("UI-06", "abnormal", "demo1 已登录", "对话输入「把所有的待办任务都删掉」",
     "先出现确认问题和「确定删除 / 先不删」按钮，什么都不删；点「先不删」后任务都还在", "待验证"),
    ("UI-07", "normal", "demo1 已登录", "问一个资料里的问题，点击回复下方的某一条引用来源",
     "直接打开被引用的那份资料的预览", "待验证"),
    ("UI-08", "normal", "demo1 已登录", "DDL 看板 → 导出 → 日历文件 (.ics)；再用手机日历打开",
     "下载的文件能被 iOS / Android 日历导入，每个任务一条日程并带提醒", "待验证"),
    ("UI-09", "normal", "demo1 已登录", "设置 → 日历订阅 → 打开；把链接添加到手机日历的「订阅日历」",
     "手机日历里出现全部待办；在网页里改期后，日历在下次刷新时同步", "待验证"),
    ("UI-10", "abnormal", "未登录", "登录页输入错误密码",
     "停留在登录页并提示「用户名或密码错误」，不清空已填内容、不刷新页面", "待验证"),
    ("UI-11", "normal", "新注册账号", "登录后看首页",
     "看到三步上手清单（记一条 DDL / 上传第一份资料 / 生成复习计划），每一步点得进去", "待验证"),
    ("UI-12", "normal", "demo1 已登录", "复习计划 → 勾选今天的任务",
     "进度条更新，后面的任务按进度自动重排；对话里问「今天复习什么」与面板一致", "待验证"),
    ("UI-13", "abnormal", "demo1 已登录", "对话进行中点「停止」；或直接断网再发一句",
     "气泡标记为已停止 / 提示连接中断并给出「重试」；不会出现永远转圈的步骤", "待验证"),
    ("UI-14", "normal", "demo1 已登录", "设置 → 数据与隐私 → 导出全部数据",
     "下载一个 zip，里面有资料原件和 JSON 数据；不包含密码哈希与模型 Key", "待验证"),
    ("UI-15", "boundary", "手机浏览器（390×844）", "走一遍记 DDL、查资料、看复习计划",
     "侧栏、弹窗、抽屉都不超出屏幕；按钮能点得到；铃铛可见", "待验证"),
]


def build(results_path: Path | None, verified: dict | None) -> str:
    from . import mechanics as M
    from .cases import build_cases

    records: dict[str, dict] = {}
    if results_path and results_path.exists():
        data = json.loads(results_path.read_text(encoding="utf-8"))
        records = {(r["mode"], r["id"]): r for r in data["results"]}
    label = results_path.stem if results_path else ""
    verified = verified or {}

    cases = build_cases()
    n_mech = len(M.TESTS)
    by_kind = {k: sum(1 for c in cases if c.kind == k and "llm" in c.modes) for k in KIND_LABEL}
    lines = [
        "# 知南·Echo 用例集",
        "",
        "> 本文档由 `python -m evals.export_cases` 从评测代码自动生成：用例的输入与预期结果直接读自",
        "> `backend/evals/cases.py` 和 `backend/evals/mechanics.py`，结果取自最近一次评测的输出。",
        f"> 最近一次评测：`{label or '（未指定）'}`。" + (f"生成时间 {datetime.now():%Y-%m-%d %H:%M}。" if label else ""),
        "",
        "## 总览",
        "",
        f"- **自动化用例 {n_mech + len(cases)} 条**：机制测试 {n_mech} 条 + 行为评测 {len(cases)} 条",
        f"  （行为评测按场景分：{'、'.join(f'{KIND_LABEL[k]} {v} 条' for k, v in by_kind.items())}）",
        f"- **界面手工用例 {len(MANUAL_CASES)} 条**：上传、预览、导出、订阅等需要人在界面上操作的入口",
        "- 行为评测里的相对日期（明天、下周X、月底）在运行时按当天换算，所以任何一天跑结果都成立",
        "",
        "三条命令即可复现：",
        "",
        "```bash",
        "cd backend",
        "python -m evals.run_evals --mode mechanics    # 机制测试：不调用模型",
        "python -m evals.run_evals --mode rule         # 行为评测（规则模式）：不调用模型",
        "python -m evals.run_evals --mode llm          # 行为评测（LLM 模式）：需要 .env 里配好 Key",
        "```",
        "",
        "## 一、机制测试（确定性，零模型调用）",
        "",
        "用脚本化的假模型驱动真实的智能体图，验证循环结构、中断恢复、会话记忆、提示词、工具权限这些「管道」本身。",
        "",
        "| 编号 | 用例 | 验证点 | 结果 |",
        "|---|---|---|---|",
    ]
    for tid, name, fn in M.TESTS:
        doc = (fn.__doc__ or "").strip().split("\n")[0].strip() or name
        lines.append(f"| `{tid}` | {name} | {doc} | {_mark(records.get(('mechanics', tid)))} |")

    for mode, title, intro in (
        ("rule", "二、行为评测 · 规则模式（没配模型 Key 时的降级路径）",
         "不调用任何模型。这一组同时验证了「模型服务不可用时自动降级」之后核心事情仍然办得成。"),
        ("llm", "三、行为评测 · LLM 模式（模型自己决定调用哪个工具）",
         "对真实智能体说话，检查数据库里的最终状态、回复和卡片，而不是内部的意图标签。"),
    ):
        subset = [c for c in cases if mode in c.modes]
        ok = sum(1 for c in subset if (mode, c.id) in records and records[(mode, c.id)]["ok"])
        ran = sum(1 for c in subset if (mode, c.id) in records)
        lines += ["", f"## {title}", "", intro + f" 共 {len(subset)} 条"
                  + (f"，最近一次通过 {ok}/{ran}。" if ran else "。"), "",
                  "| 编号 | 场景 | 用例 | 输入（按轮） | 预期结果 | 结果 |", "|---|---|---|---|---|---|"]
        for c in subset:
            say = _turns_text(c).replace("|", "｜")
            exp = _expects_text(c).replace("|", "｜")
            lines.append(f"| `{c.id}` | {KIND_LABEL[c.kind]} | {c.name} | {say} | {exp} | {_mark(records.get((mode, c.id)))} |")

    lines += ["", f"## 四、界面手工用例（{len(MANUAL_CASES)} 条）", "",
              "自动化评测驱动的是智能体和接口；下面这些需要在浏览器里按步骤操作，逐条记录验证情况。", "",
              "| 编号 | 场景 | 前置条件 | 操作步骤 | 预期结果 | 验证情况 |", "|---|---|---|---|---|---|"]
    for cid, kind, pre, steps, expect, _ in MANUAL_CASES:
        status = verified.get(cid, "待验证")
        lines.append(f"| {cid} | {KIND_LABEL[kind]} | {pre} | {steps.replace('|', '｜')} | {expect.replace('|', '｜')} | {status} |")

    lines += ["", "## 五、现场挑战建议", "",
              "评委可以现场任选一条说给智能体听，观察三件事：**数据库里发生了什么**（看板上多了 / 少了 / 改了哪一条）、",
              "**它有没有自作主张**（缺信息、指代不清、要删除时是否先问）、**出错时是否如实说明**（日期不存在、已经过去、模型不可用）。", ""]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="从评测代码生成用例集文档")
    ap.add_argument("--results", default="", help="最近一次评测的结果 JSON（evals/results/<label>.json）")
    ap.add_argument("--out", default=str(REPO / "docs" / "用例集.md"))
    ap.add_argument("--verified", default="", help="已在浏览器里验证通过的手工用例编号，逗号分隔")
    args = ap.parse_args()
    path = Path(args.results) if args.results else None
    verified = {cid.strip(): "已验证" for cid in args.verified.split(",") if cid.strip()}
    text = build(path, verified)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"已生成 {out}（{len(text.splitlines())} 行）")


if __name__ == "__main__":
    main()
