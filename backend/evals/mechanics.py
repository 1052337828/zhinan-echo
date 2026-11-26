"""机制测试（确定性、零 API 消耗）。

用「脚本化假模型」驱动真实的 agent 图：脚本规定模型每一轮返回什么（工具调用、正文，
或抛异常），然后检查图的行为是否符合预期。因为不依赖真实模型，这些测试每次结果都一样，
适合验证循环结构、中断恢复、会话记忆、工具权限这些“管道”本身。

每个测试是一个 async 函数，接收 H（测试脚手架），返回 None 表示通过，否则返回失败原因。
"""
from __future__ import annotations

import json
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage

FUTURE = (datetime.now() + timedelta(days=12)).replace(hour=22, minute=0, second=0, microsecond=0)
FUTURE_ISO = FUTURE.strftime("%Y-%m-%d %H:%M")


class ScriptedModel:
    """按脚本依次返回预设消息的假模型，并记录每次收到的完整输入。"""

    def __init__(self, script):
        self.script = list(script)
        self.inputs = []

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages, **kwargs):
        self.inputs.append(list(messages))
        item = self.script.pop(0) if self.script else AIMessage(content="")
        if isinstance(item, BaseException):
            raise item
        return item

    async def astream(self, messages, **kwargs):
        msg = await self.ainvoke(messages, **kwargs)
        if getattr(msg, "tool_calls", None):     # 和真实接口一样：工具调用也通过 chunk 流出来
            yield AIMessageChunk(content="", tool_call_chunks=[
                {"name": tc["name"], "args": json.dumps(tc["args"], ensure_ascii=False),
                 "id": tc["id"], "index": i} for i, tc in enumerate(msg.tool_calls)])
        text = msg.content if isinstance(msg.content, str) else ""
        for i in range(0, len(text), 3):
            yield AIMessageChunk(content=text[i:i + 3])


def _tc(name, args, call_id="call_1"):
    return {"name": name, "args": args, "id": call_id, "type": "tool_call"}


def _ai_tool(*calls):
    return AIMessage(content="", tool_calls=list(calls))


def _pairing_ok(messages) -> str | None:
    """每条带 tool_calls 的 AI 消息，后面必须紧跟为每个 call id 回应的 ToolMessage。"""
    i = 0
    while i < len(messages):
        m = messages[i]
        ids = [tc["id"] for tc in getattr(m, "tool_calls", []) or []]
        if ids:
            got = [t.tool_call_id for t in messages[i + 1:i + 1 + len(ids)] if isinstance(t, ToolMessage)]
            if got != ids:
                return f"第 {i} 条消息的工具调用与 ToolMessage 未配对：{ids} vs {got}"
            i += 1 + len(ids)
        else:
            i += 1
    return None


def _tool_texts(model, call_index=1) -> list[str]:
    """第 call_index 次模型输入里的全部 ToolMessage 文本。"""
    return [m.content for m in model.inputs[call_index] if isinstance(m, ToolMessage)]


# ───────────────────────── 循环结构 ─────────────────────────

async def loop_two_calls_per_tool_turn(H):
    res, model, _ = await H.run("记一下高数作业", [_ai_tool(_tc("add_ddl", {"title": "高数作业", "due_at": FUTURE_ISO})),
                                              AIMessage(content="记好啦")])
    if model is None or len(model.inputs) != 2:
        return f"走了工具的一轮应恰好 2 次模型调用，实际 {len(model.inputs) if model else 0}"
    if res["reply"] != "记好啦":
        return f"最终回复应是模型的最后一次输出，实际：{res['reply'][:40]!r}"
    if not any(c["type"] == "ddl_added" for c in res["cards"]):
        return "工具产生的卡片丢失"
    if not H.find_ddl("高数作业"):
        return "任务未写入数据库"


async def loop_chat_turn_one_call(H):
    res, model, _ = await H.run("你好呀", [AIMessage(content="你好！")])
    if model is None or len(model.inputs) != 1:
        return f"不调工具的一轮应恰好 1 次模型调用，实际 {len(model.inputs) if model else 0}"
    return None if res["reply"] == "你好！" else f"回复被改写：{res['reply'][:40]!r}"


async def loop_final_call_failure_keeps_tool_result(H):
    """模型在工具执行后失败时，不能把已经建好的任务报告成“出了点小问题”。"""
    res, model, _ = await H.run("记一下高数作业", [_ai_tool(_tc("add_ddl", {"title": "高数作业", "due_at": FUTURE_ISO})),
                                              RuntimeError("模拟模型故障")])
    if not H.find_ddl("高数作业"):
        return "任务未写入数据库"
    if "已记录" not in res["reply"]:
        return f"应回退为工具自己的回复，实际：{res['reply'][:50]!r}"
    if not any(c["type"] == "ddl_added" for c in res["cards"]):
        return "工具产生的卡片丢失"
    return None


async def loop_model_failure_falls_back_to_rule(H):
    """模型一上来就失败（超时 / 限流 / Key 失效）：这一轮改走规则模式，事照样办，并如实告诉用户。"""
    res, model, events = await H.run(f"记一下高数作业 {FUTURE_ISO} 截止", [RuntimeError("模拟模型故障")])
    if "已记录" not in res["reply"] or "简化模式" not in res["reply"]:
        return f"应降级到规则模式并说明，实际：{res['reply'][:60]!r}"
    d = H.find_ddl("高数作业")
    if d is None or d.due_at != FUTURE:
        return f"降级后任务没有按规则记对：{d and d.due_at}"
    kinds = [e["type"] for e in events]
    if "cards" not in kinds or not any(c["type"] == "ddl_added" for c in res["cards"]):
        return f"降级这一轮也应产生卡片事件：{kinds}"
    return None


async def loop_model_failure_chitchat_no_side_effects(H):
    res, _, _ = await H.run("你好", [RuntimeError("模拟模型故障")])
    if not res["reply"] or "出了点小问题" in res["reply"]:
        return f"应给出正常回复而不是报错，实际：{res['reply'][:60]!r}"
    return "不应产生任何副作用" if H.new_ddls() else None


async def loop_fallback_flag_reset_next_turn(H):
    """降级标记不能留到下一轮：下一轮模型恢复后必须正常走模型，而不是又被送去规则模式。"""
    sid = 70110
    await H.run("记一下高数作业 " + FUTURE_ISO, [RuntimeError("模拟模型故障")], session_id=sid)
    res, model, _ = await H.run("谢谢", None, session_id=sid, model=ScriptedModel([AIMessage(content="不客气！")]))
    if model is None or len(model.inputs) != 1:
        return f"第二轮应正常调用模型 1 次，实际 {len(model.inputs) if model else 0}"
    return None if res["reply"] == "不客气！" else f"第二轮回复不对：{res['reply'][:40]!r}"


async def loop_model_failure_while_answering(H):
    """用户在回答智能体的提问时模型挂了：不能把这句回答当成一句新话去走规则模式。"""
    sid = 70111
    await H.run("记一下高数作业", [_ai_tool(_tc("ask_user", {"question": "高数作业几号截止呢？"}))], session_id=sid)
    res, _, _ = await H.run(f"{FUTURE_ISO}", [RuntimeError("模拟模型故障")], session_id=sid)
    if H.new_ddls():
        return "模型不可用时应如实说明，不能靠规则模式擅自创建"
    if "没能接着处理" not in res["reply"]:
        return f"应如实说明没处理用户的回答，实际：{res['reply'][:60]!r}"
    # 模型恢复后，同一个会话仍可继续：这句回答还在等待状态里，下一次回答要能接上
    res2, model2, _ = await H.run(FUTURE_ISO, [_ai_tool(_tc("add_ddl", {"title": "高数作业", "due_at": FUTURE_ISO})),
                                               AIMessage(content="记好了")], session_id=sid)
    return None if H.find_ddl("高数作业") else f"恢复后应能接着完成任务：{res2['reply'][:60]!r}"


async def loop_turn_budget_exhausted(H):
    """一轮对话超过总时限：不再调用模型，如实停下。"""
    from app.config import settings
    saved = settings.agent_turn_budget_seconds
    settings.agent_turn_budget_seconds = -1
    try:
        res, model, _ = await H.run("你好", [AIMessage(content="不该被调用")])
    finally:
        settings.agent_turn_budget_seconds = saved
    if model is not None and model.inputs:
        return "超过时限后不应再调用模型"
    return None if res["reply"] and "出了点小问题" not in res["reply"] else f"应给出友好的停止说明：{res['reply'][:60]!r}"


async def loop_bad_args_fed_back_to_model(H):
    """模型给出无法解析的参数时，错误要回传给模型让它自行纠正，而不是直接崩溃。"""
    res, model, _ = await H.run("记一下高数作业", [_ai_tool(_tc("add_ddl", {"title": "高数作业", "due_at": "下周吧"})),
                                              AIMessage(content="我没听清时间，几号截止呢？")])
    if model is None or len(model.inputs) != 2:
        return f"应回到模型重新决策，实际模型调用 {len(model.inputs) if model else 0} 次"
    texts = _tool_texts(model)
    if not texts or "没有执行成功" not in texts[0] or "due_at" not in texts[0]:
        return f"ToolMessage 应说明是哪个参数出了问题，实际：{texts}"
    if H.new_ddls():
        return "非法参数不应建出任务"
    return None if res["reply"] == "我没听清时间，几号截止呢？" else f"回复不对：{res['reply'][:40]!r}"


async def loop_runaway_terminates(H):
    """模型反复调同一个工具时，图必须在上限内停下来并给出回复，而不是抛异常。"""
    script = [_ai_tool(_tc("query_ddls", {}, f"call_{i}")) for i in range(40)]
    res, model, _ = await H.run("我有哪些待办", script)
    if not res.get("reply"):
        return "没有返回回复"
    if model and len(model.inputs) > 12:
        return f"模型调用 {len(model.inputs)} 次，超出上限"
    return None


async def loop_think_tags_stripped(H):
    res, _, events = await H.run("你好", [AIMessage(content="<think>内部思考</think>你好呀！")])
    if "<think>" in res["reply"] or "内部思考" in res["reply"]:
        return f"回复里混入了思考原文：{res['reply'][:50]!r}"
    return None if res["reply"].strip() == "你好呀！" else f"正文被破坏：{res['reply']!r}"


# ───────────────────────── 中断与人确认 ─────────────────────────

async def interrupt_pauses_then_resumes(H):
    sid = 70001
    ask = _ai_tool(_tc("ask_user", {"question": "高数作业几号截止呢？"}))
    res1, model, _ = await H.run("记一下高数作业", [ask,
                                             _ai_tool(_tc("add_ddl", {"title": "高数作业", "due_at": FUTURE_ISO})),
                                             AIMessage(content="记好了")], session_id=sid)
    if H.new_ddls():
        return "用户还没回答，不应先建任务"
    if "几号截止" not in res1["reply"]:
        return f"应把问题返回给用户，实际：{res1['reply'][:50]!r}"
    if not any(c["type"] == "confirm" for c in res1["cards"]):
        return "缺少 confirm 卡片（前端据此显示确认按钮）"
    if model is None or len(model.inputs) != 1:
        return f"暂停前应只有 1 次模型调用，实际 {len(model.inputs) if model else 0}"

    res2, model2, _ = await H.run("下周三", None, session_id=sid, model=model)
    if not H.find_ddl("高数作业"):
        return "用户回答后应继续完成任务"
    if len(model2.inputs) != 3:
        return f"恢复后不应重跑暂停前的步骤，总调用应为 3，实际 {len(model2.inputs)}"
    texts = _tool_texts(model2, 1)
    if not texts or "下周三" not in texts[0]:
        return f"用户的回答应作为工具结果回传给模型，实际：{texts}"
    if res2["reply"] != "记好了":
        return f"恢复后的最终回复不对：{res2['reply'][:40]!r}"
    return None


async def interrupt_user_answer_feeds_model(H):
    sid = 70002
    await H.run("记一下高数作业", [_ai_tool(_tc("ask_user", {"question": "几号截止？"}))], session_id=sid)
    res, model, _ = await H.run("8月20号", None, session_id=sid,
                               model=ScriptedModel([AIMessage(content="好的")]))
    texts = _tool_texts(model, 0)
    if not texts or "8月20号" not in texts[0]:
        return f"ask_user 的工具结果应包含用户原话，实际：{texts}"
    return None


async def interrupt_sibling_tools_not_executed(H):
    """同一轮里 ask_user 与写操作工具并列时，写操作必须等用户回答后再决定。"""
    sid = 70003
    await H.run("记一下并查一下", [_ai_tool(_tc("query_ddls", {}, "c1"), _tc("add_ddl", {"title": "高数作业", "due_at": FUTURE_ISO}, "c2"),
                                      _tc("ask_user", {"question": "确认建这条吗？"}, "c3"))], session_id=sid)
    if H.new_ddls():
        return "等待用户确认期间不应执行写操作"
    return None


# ───────────────────────── 会话记忆 ─────────────────────────

async def memory_second_turn_sees_first(H):
    sid = 70004
    await H.run("第一节说了什么", [AIMessage(content="第一轮回复")], session_id=sid)
    _, model, _ = await H.run("第二节", None, session_id=sid, model=ScriptedModel([AIMessage(content="第二轮回复")]))
    texts = [m.content for m in model.inputs[0] if isinstance(m.content, str)]
    if "第一节说了什么" not in texts or "第一轮回复" not in texts:
        return f"第二轮的模型输入缺少第一轮内容：{texts}"
    return None


async def memory_isolated_between_sessions(H):
    await H.run("秘密暗号是香蕉", [AIMessage(content="第一轮回复")], session_id=70005)
    _, model, _ = await H.run("你好", None, session_id=70006, model=ScriptedModel([AIMessage(content="好")]))
    texts = " ".join(m.content for m in model.inputs[0] if isinstance(m.content, str))
    return None if "香蕉" not in texts else "不同会话之间发生了记忆串线"


async def memory_seeded_from_db_history(H):
    """没有检查点记录的会话（例如升级前建的），应能用传入的历史消息补上记忆。"""
    _, model, _ = await H.run("接着说", [AIMessage(content="好")], session_id=70007,
                        history=[{"role": "user", "content": "旧会话里聊过线性代数"},
                                 {"role": "assistant", "content": "好的"}])
    texts = " ".join(m.content for m in model.inputs[0] if isinstance(m.content, str))
    return None if "线性代数" in texts else "未用历史消息补记忆"


# ───────────────────────── 提示词与上下文 ─────────────────────────

async def prompt_has_current_date(H):
    _, model, _ = await H.run("你好", [AIMessage(content="好")])
    system = model.inputs[0][0].content
    wd = "一二三四五六日"[datetime.now().weekday()]
    now = datetime.now()
    if f"{now.year}年{now.month}月{now.day}日" not in system or f"星期{wd}" not in system:
        return f"系统提示词缺少当前日期与星期：{system[-80:]!r}"
    return None


async def prompt_has_course_list(H):
    H.seed_course("数据结构")
    _, model, _ = await H.run("你好", [AIMessage(content="好")])
    system = model.inputs[0][0].content
    return None if "数据结构" in system else "系统提示词缺少用户课程列表"


async def prompt_tool_message_not_raw_json(H):
    _, model, _ = await H.run("记一下高数作业", [_ai_tool(_tc("add_ddl", {"title": "高数作业", "due_at": FUTURE_ISO})),
                                          AIMessage(content="好")])
    texts = _tool_texts(model)
    if not texts:
        return "没有 ToolMessage"
    if '"cards"' in texts[0] or '"reply"' in texts[0]:
        return "给模型的工具结果不应是含卡片的原始 JSON（浪费 token 且诱导照搬）"
    return None


async def prompt_message_pairing(H):
    _, model, _ = await H.run("记一下高数作业", [_ai_tool(_tc("add_ddl", {"title": "高数作业", "due_at": FUTURE_ISO})),
                                          AIMessage(content="好")])
    for i, msgs in enumerate(model.inputs):
        err = _pairing_ok(msgs[1:])   # 跳过 SystemMessage
        if err:
            return f"第 {i + 1} 次模型输入：{err}"
    return None


# ───────────────────────── 流式事件 ─────────────────────────

async def stream_step_and_token_events(H):
    res, _, events = await H.run("记一下高数作业", [_ai_tool(_tc("add_ddl", {"title": "高数作业", "due_at": FUTURE_ISO})),
                                              AIMessage(content="记好了，加油")])
    kinds = [e["type"] for e in events]
    for want in ("step", "cards", "token"):
        if want not in kinds:
            return f"缺少 {want} 事件，实际事件序列：{kinds}"
    steps = [e for e in events if e["type"] == "step"]
    if not steps or steps[0].get("phase") != "start" or steps[-1].get("phase") != "end" or steps[0].get("name") != "add_ddl":
        return f"步骤事件不完整：{steps}"
    first_token = kinds.index("token")
    if first_token < len([e for e in events if e["type"] == "step"]) - 1:
        return "正文 token 出现在工具执行完成之前"
    streamed = "".join(e["text"] for e in events if e["type"] == "token")
    return None if streamed == "记好了，加油" else f"流式拼接结果与回复不一致：{streamed!r}"


async def stream_step_label_is_human_readable(H):
    _, _, events = await H.run("记一下高数作业", [_ai_tool(_tc("add_ddl", {"title": "高数作业", "due_at": FUTURE_ISO})),
                                          AIMessage(content="好")])
    steps = [e for e in events if e["type"] == "step" and e.get("phase") == "start"]
    if not steps:
        return "没有步骤开始事件"
    return None if steps[0].get("label") and steps[0]["label"] != "add_ddl" else f"步骤缺少可读标签：{steps}"


# ───────────────────────── 工具行为 ─────────────────────────

async def tool_add_ddl_typed_args(H):
    t = H.tool("add_ddl")
    if t is None:
        return "缺少 add_ddl 工具"
    res = await t.ainvoke({"title": "高数作业", "due_at": FUTURE.strftime("%Y-%m-%dT%H:%M:%S"), "priority": "normal"})
    d = H.find_ddl("高数作业")
    if d is None:
        return f"未创建任务：{res}"
    if d.due_at != FUTURE:
        return f"截止时间 {d.due_at} 与参数不一致 {FUTURE}"
    return None if d.priority == "medium" else f"枚举外的优先级应归一化为 medium，实际 {d.priority}"


async def tool_add_ddl_missing_date_asks(H):
    t = H.tool("add_ddl")
    if t is None:
        return "缺少 add_ddl 工具"
    res = await t.ainvoke({"title": "高数作业", "due_at": None})
    if H.find_ddl("高数作业"):
        return "没有日期时不应创建任务"
    return None if "截止" in res["reply"] else f"应追问截止时间，实际：{res['reply'][:50]!r}"


async def tool_add_ddl_explicit_past_year_rejected(H):
    """用户明确写了过去的年份：不创建、说明已经过去；下一次的同月同日太远（超过一个学期）时不再乱建议。"""
    t = H.tool("add_ddl")
    if t is None:
        return "缺少 add_ddl 工具"
    past = datetime.now() - timedelta(days=400)
    H.runtime["user_text"] = f"记一下高数作业{past.year}年{past.month}月{past.day}号截止"
    res = await t.ainvoke({"title": "高数作业", "due_at": past.strftime("%Y-%m-%d %H:%M")})
    if H.find_ddl("高数作业"):
        return "用户明确写了过去的年份，不应直接创建"
    if "已经过去" not in res["reply"]:
        return f"应指出时间已过，实际：{res['reply'][:80]!r}"
    suggest = past.replace(year=past.year + 1)
    while suggest < datetime.now():
        suggest = suggest.replace(year=suggest.year + 1)
    too_far = (suggest - datetime.now()).days > 200
    if too_far and str(suggest.year) in res["reply"]:
        return f"下一次同月同日在 {too_far} 天之外，不应建议这个日期：{res['reply'][:80]!r}"
    if not too_far and str(suggest.year) not in res["reply"]:
        return f"下一次同月同日不远时应给出建议年份：{res['reply'][:80]!r}"
    return None


async def tool_add_ddl_yearless_past_rolls_forward(H):
    """用户说「X月X号」而今年的这一天已过、但下一次就在一个学期以内：按下一次记，并在回复里说明年份。"""
    t = H.tool("add_ddl")
    if t is None:
        return "缺少 add_ddl 工具"
    target = datetime.now() - timedelta(days=200)          # 下一次同月同日大约在 165 天后
    this_year = target.replace(hour=22, minute=0, second=0, microsecond=0)
    H.runtime["user_text"] = f"记一下高数作业{target.month}月{target.day}号晚上10点截止"
    res = await t.ainvoke({"title": "高数作业", "due_at": this_year.strftime("%Y-%m-%d %H:%M")})
    d = H.find_ddl("高数作业")
    if d is None:
        return f"未创建任务：{res['reply'][:60]!r}"
    want = this_year.replace(year=this_year.year + 1)
    if d.due_at != want:
        return f"应顺延到 {want}，实际 {d.due_at}"
    return None if str(want.year) in res["reply"] else f"回复应说明所按的年份：{res['reply'][:80]!r}"


async def tool_add_ddl_yearless_far_past_asks(H):
    """今年的这一天才过去一个多月（下一次要等一年）：不自作主张顺延，先问用户。"""
    t = H.tool("add_ddl")
    if t is None:
        return "缺少 add_ddl 工具"
    target = datetime.now() - timedelta(days=40)
    this_year = target.replace(hour=22, minute=0, second=0, microsecond=0)
    H.runtime["user_text"] = f"记一下高数作业{target.month}月{target.day}号晚上10点截止"
    res = await t.ainvoke({"title": "高数作业", "due_at": this_year.strftime("%Y-%m-%d %H:%M")})
    if H.find_ddl("高数作业"):
        return "下一次同月同日在一年之后，不应直接顺延创建"
    return None if "已经过去" in res["reply"] else f"应说明已过去，实际：{res['reply'][:80]!r}"


async def tool_add_ddl_invalid_date_fed_back(H):
    """模型给出日历上不存在的日期：回传给模型，并提醒它去问用户而不是自己换日子。"""
    res, model, _ = await H.run("记一下高数作业 2月30号交",
                                [_ai_tool(_tc("add_ddl", {"title": "高数作业", "due_at": "2027-02-30 10:00"})),
                                 _ai_tool(_tc("ask_user", {"question": "2月没有30号，是哪一天呢？"}))])
    texts = _tool_texts(model)
    if not texts or "没有执行成功" not in texts[0] or "ask_user" not in texts[0]:
        return f"应把无效日期交回模型并提醒用 ask_user 确认，实际：{texts}"
    return "不应创建任务" if H.new_ddls() else None


async def tool_update_ddl(H):
    t = H.tool("update_ddl")
    if t is None:
        return "缺少 update_ddl 工具（用户说「改成周五」时需要它）"
    add = H.tool("add_ddl")
    await add.ainvoke({"title": "高数作业", "due_at": FUTURE_ISO})
    later = (FUTURE + timedelta(days=2)).strftime("%Y-%m-%d %H:%M")
    await t.ainvoke({"task_keyword": "高数作业", "due_at": later})
    d = H.find_ddl("高数作业")
    if len(H.new_ddls()) != 1:
        return "改期不应新建任务"
    return None if d.due_at == FUTURE + timedelta(days=2) else f"截止时间未更新：{d.due_at}"


async def tool_update_ddl_ambiguous_matches_nothing(H):
    H.seed_ddl("概率论作业", 3)
    H.seed_ddl("概率论实验", 9)
    t = H.tool("update_ddl")
    if t is None:
        return "缺少 update_ddl 工具"
    res = await t.ainvoke({"task_keyword": "概率论", "due_at": FUTURE_ISO})
    changed = [d for d in H.all_ddls() if d.due_at == FUTURE]
    if changed:
        return "匹配到多条时不应擅自修改其中一条"
    return None if "哪" in res["reply"] or "确认" in res["reply"] else f"应请用户指明是哪一条：{res['reply'][:60]!r}"


async def tool_list_is_clean(H):
    names = {t.name for t in H.tools()}
    problems = []
    if "upload_file_to_library" in names:
        problems.append("应移除 upload_file_to_library（模型无法提供真实文件的 base64）")
    for want in ("ask_user", "update_ddl", "delete_ddl", "set_file_tags", "mark_review_task"):
        if want not in names:
            problems.append(f"缺少 {want}")
    if "toggle_review_task_reschedule" in names:
        problems.append("toggle_review_task_reschedule 应改名为 mark_review_task（名字要说明它做什么）")
    for t in H.tools():
        if not t.description or len(t.description.strip()) < 10:
            problems.append(f"工具 {t.name} 缺少说明")
    return "；".join(problems) or None


async def tool_path_outside_allowlist_rejected(H):
    t = H.tool("ingest_file_by_path")
    if t is None:
        return "缺少 ingest_file_by_path 工具"
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "服务器上的私有笔记.md"
        p.write_text("# 私有\n\n一些不应被导入的内容。", encoding="utf-8")
        before = H.file_count()
        res = await t.ainvoke({"file_path": str(p)})
    if H.file_count() != before:
        return "白名单目录之外的文件被导入了资料库"
    return None if "导入目录" in res["reply"] or "上传" in res["reply"] else f"应说明只能导入白名单目录：{res['reply'][:60]!r}"


async def tool_path_inside_allowlist_ingested(H):
    t = H.tool("ingest_file_by_path")
    if t is None:
        return "缺少 ingest_file_by_path 工具"
    imports = Path(H.data_dir) / "imports"
    imports.mkdir(parents=True, exist_ok=True)
    p = imports / "导入测试笔记.md"
    p.write_text("# 导入测试\n\n这是一段足够长的正文，用来验证白名单目录内的文件可以正常解析入库并建立索引。\n", encoding="utf-8")
    before = H.file_count()
    res = await t.ainvoke({"file_path": str(p)})
    if H.file_count() != before + 1:
        return f"白名单目录内的文件未能导入：{res['reply'][:60]!r}"
    res2 = await t.ainvoke({"file_path": str(p)})
    if H.file_count() != before + 1:
        return "重复导入同一文件产生了重复条目"
    return None


# ───────────────────────── 任务定位、删改与上下文清单 ─────────────────────────

async def prompt_has_ddl_list(H):
    H.seed_ddl("高等数学作业", 12)
    _, model, _ = await H.run("你好", [AIMessage(content="好")])
    system = model.inputs[0][0].content
    if "待办任务" not in system or "高等数学作业" not in system:
        return f"系统提示词缺少待办任务清单：{system[-100:]!r}"
    if f"{FUTURE:%Y-%m-%d} 23:59" not in system:
        return f"待办清单缺少截止时间：{system[-100:]!r}"
    return None


async def tool_complete_ddl_resolves_reference(H):
    """「高数作业做完了」要落到「高等数学作业」上，而不是字面更像的「高等数学实验报告」。"""
    H.seed_ddl("高等数学作业", 3)
    H.seed_ddl("高等数学实验报告", 9)
    H.seed_ddl("操作系统实验报告", 5)
    t = H.tool("complete_ddl")
    await t.ainvoke({"task_keyword": "高数作业做完了"})
    done = [d.title for d in H.all_ddls() if d.status == "done"]
    if done != ["高等数学作业"]:
        return f"应只完成「高等数学作业」，实际完成：{done}"
    # 还剩两份「实验报告」：说「实验报告做完了」必须先问是哪一份，不能替用户挑
    res = await t.ainvoke({"task_keyword": "实验报告做完了"})
    if len([d for d in H.all_ddls() if d.status == "done"]) != 1 or "哪一项" not in res["reply"]:
        return f"两份实验报告都对得上时应先问清楚：{res['reply'][:60]!r}"
    await t.ainvoke({"task_keyword": "高等数学实验报告"})
    await t.ainvoke({"task_keyword": "实验报告做完了"})
    done = sorted(d.title for d in H.all_ddls() if d.status == "done")
    return None if done == ["操作系统实验报告", "高等数学作业", "高等数学实验报告"] else f"只剩一份时应能唯一定位，实际完成：{done}"


async def tool_update_ddl_by_id_shift_and_time(H):
    add, upd = H.tool("add_ddl"), H.tool("update_ddl")
    await add.ainvoke({"title": "高数作业", "due_at": FUTURE_ISO})
    d = H.find_ddl("高数作业")
    await upd.ainvoke({"task_id": d.id, "shift_days": 1})
    if H.find_ddl("高数作业").due_at != FUTURE + timedelta(days=1):
        return f"「推迟一天」没有生效：{H.find_ddl('高数作业').due_at}"
    await upd.ainvoke({"task_id": d.id, "due_time": "09:30"})
    got = H.find_ddl("高数作业").due_at
    ok = (got.hour, got.minute) == (9, 30) and got.date() == (FUTURE + timedelta(days=1)).date()
    return None if ok else f"「改到 9 点半」没有生效：{got}"


async def tool_delete_requires_confirmation(H):
    add, dele = H.tool("add_ddl"), H.tool("delete_ddl")
    await add.ainvoke({"title": "高数作业", "due_at": FUTURE_ISO})
    res = await dele.ainvoke({"task_keyword": "高数作业"})
    if not H.find_ddl("高数作业"):
        return "未经确认就删除了任务"
    if "删除" not in res["reply"] or not res.get("ask"):
        return f"应说明将删除什么，并要求模型先向用户确认：{res}"
    res = await dele.ainvoke({"task_keyword": "高数作业", "confirmed": True})
    if H.find_ddl("高数作业"):
        return "确认后应删除任务"
    await add.ainvoke({"title": "数据结构作业", "due_at": FUTURE_ISO})
    await dele.ainvoke({"task_keyword": "物理实验", "confirmed": True})
    return None if H.find_ddl("数据结构作业") else "关键词对不上任何任务时，不能把别的任务当成删除对象"


async def tool_ask_hint_reaches_model(H):
    """工具有歧义时，这个要求要传到模型那里，让它去 ask_user，而不是自己挑一个。"""
    H.seed_ddl("概率论作业", 3)
    H.seed_ddl("概率论实验", 9)
    before = sorted(d.due_at for d in H.all_ddls())
    _, model, _ = await H.run("概率论那个推迟一天",
                              [_ai_tool(_tc("update_ddl", {"task_keyword": "概率论", "shift_days": 1})),
                               AIMessage(content="你指的是概率论作业还是概率论实验？")])
    texts = _tool_texts(model)
    if not texts or "ask_user" not in texts[0]:
        return f"ToolMessage 应提示模型调用 ask_user，实际：{texts}"
    return None if sorted(d.due_at for d in H.all_ddls()) == before else "有歧义时不应修改任何任务"


async def tool_query_ddls_time_ranges(H):
    from app.agent import tools as T
    H.seed_ddl("两天后的作业", 2)
    H.seed_ddl("二十天后的作业", 20)
    H.seed_ddl("三天前过期", -3)
    names = lambda msg: [i["title"] for i in T.query_ddls(H.db, H.user, msg)]      # noqa: E731
    if names("本周有哪些要交的") != ["三天前过期", "两天后的作业"]:
        return f"「本周」应只含本周内的任务（外加已过期的提醒），实际：{names('本周有哪些要交的')}"
    if names("今天有什么要交的") != ["三天前过期"]:
        return f"「今天」应包含已过期未处理的任务，实际：{names('今天有什么要交的')}"
    if names("最近三天内有哪些") != ["两天后的作业"]:
        return f"「最近三天」不应包含已过期的任务，实际：{names('最近三天内有哪些')}"
    return None if names("我最近的待办都有什么") == ["三天前过期", "两天后的作业", "二十天后的作业"] else "「全部」应列出所有待办"


async def tool_export_returns_download_card(H):
    res = await H.tool("export_data").ainvoke({})
    cards = res.get("cards") or []
    if not cards or cards[0].get("type") != "export" or not cards[0]["data"].get("items"):
        return f"导出工具应返回带下载项的卡片：{res}"
    return None if any("ddl.ics" in it["path"] for it in cards[0]["data"]["items"]) else "导出卡片缺少日历文件"


# ───────────────────────── 规则模式（没配 Key / 模型不可用时的兜底） ─────────────────────────

async def rule_add_asks_then_date_answer_completes(H):
    res1, _, _ = await H.run_rule("帮我记一下高数作业要交了")
    if H.new_ddls() or "截止时间" not in res1["reply"]:
        return f"缺日期应追问而不创建：{res1['reply'][:60]!r}"
    history = [{"role": "user", "content": "帮我记一下高数作业要交了"}, {"role": "assistant", "content": res1["reply"]}]
    res2, _, _ = await H.run_rule(f"{FUTURE.month}月{FUTURE.day}号晚上10点", history=history)
    d = H.find_ddl("高数作业")
    if d is None or d.due_at != FUTURE:
        return f"用户补了日期后应接着记上（{FUTURE}），实际：{d and d.due_at} / {res2['reply'][:60]!r}"
    return None


async def rule_follow_up_invalid_date(H):
    history = [{"role": "user", "content": "帮我记一下高数作业要交了"},
               {"role": "assistant", "content": "它是几月几号、几点截止呢？"}]
    res, _, _ = await H.run_rule("2月30号", history=history)
    if H.new_ddls():
        return "日历上不存在的日期不应创建任务"
    return None if "不存在" in res["reply"] else f"应指出这个日期不存在：{res['reply'][:60]!r}"


async def rule_done_with_chips(H):
    H.seed_ddl("高等数学作业", 3)
    H.seed_ddl("高等数学实验报告", 9)
    res, _, _ = await H.run_rule("高数的那个我做完了")
    if any(d.status != "pending" for d in H.all_ddls()):
        return "指代不清时不应擅自完成"
    confirm = next((c for c in res["cards"] if c.get("type") == "confirm"), None)
    if not confirm or "高等数学作业" not in confirm["data"]["options"]:
        return f"应给出可点的候选答案：{res['cards']}"
    history = [{"role": "user", "content": "高数的那个我做完了"}, {"role": "assistant", "content": res["reply"]}]
    await H.run_rule("高等数学作业", history=history)
    done = [d.title for d in H.all_ddls() if d.status == "done"]
    return None if done == ["高等数学作业"] else f"点了候选答案后应只完成那一项，实际：{done}"


async def rule_delete_needs_confirmation(H):
    H.seed_ddl("操作系统实验报告", 4)
    res, _, _ = await H.run_rule("把操作系统实验报告删了")
    if not H.all_ddls():
        return "未经确认不应删除"
    history = [{"role": "user", "content": "把操作系统实验报告删了"}, {"role": "assistant", "content": res["reply"]}]
    await H.run_rule("先不删", history=history)
    if not H.all_ddls():
        return "用户说「先不删」却删了"
    await H.run_rule("确定删除", history=history)
    return None if not H.all_ddls() else "用户确认后应删除"


async def rule_update_postpone(H):
    H.seed_ddl("高数作业", 5)
    await H.run_rule("高数作业推迟一天")
    got = H.all_ddls()[0].due_at
    want = (datetime.now() + timedelta(days=6)).date()
    return None if got.date() == want else f"「推迟一天」应改到 {want}，实际 {got}"


async def rule_events_have_steps(H):
    H.seed_ddl("线性代数小测", 3)
    _, _, events = await H.run_rule("我最近的待办都有什么")
    kinds = [e["type"] for e in events]
    return None if "step" in kinds and "cards" in kinds else f"规则模式也应推送步骤与卡片事件：{kinds}"


async def rule_dynamic_help_text(H):
    """帮助文案里的示例日期必须是动态生成的：写死的日期过一阵就成了「已经过去」。"""
    from app.agent import tools as T
    text = T.help_text()
    now = datetime.now()
    import re as _re
    for m in _re.finditer(r"(\d{1,2})月(\d{1,2})日", text):
        try:
            sample = datetime(now.year, int(m.group(1)), int(m.group(2)))
        except ValueError:
            return f"帮助文案里有不存在的日期：{m.group(0)}"
        if sample < now:
            return f"帮助文案里的示例日期已经过去：{m.group(0)}"
    res, _, _ = await H.run_rule("你能做什么")
    return None if res["reply"] == text else "问「你能做什么」应返回帮助文案"


TESTS = [
    ("loop/two_calls_per_tool_turn", "走工具的一轮恰好两次模型调用", loop_two_calls_per_tool_turn),
    ("loop/chat_turn_one_call", "不调工具的一轮恰好一次模型调用", loop_chat_turn_one_call),
    ("loop/final_failure_keeps_tool_result", "模型收尾失败时保留工具结果", loop_final_call_failure_keeps_tool_result),
    ("loop/failure_falls_back_to_rule", "模型失败时降级到规则模式把事办成", loop_model_failure_falls_back_to_rule),
    ("loop/failure_chitchat_no_side_effects", "模型失败时的闲聊回复且无副作用", loop_model_failure_chitchat_no_side_effects),
    ("loop/fallback_flag_reset", "降级标记不会留到下一轮", loop_fallback_flag_reset_next_turn),
    ("loop/failure_while_answering", "回答追问时模型失败：如实说明、不擅自执行", loop_model_failure_while_answering),
    ("loop/turn_budget", "超过一轮的总时限就停下", loop_turn_budget_exhausted),
    ("loop/bad_args_fed_back", "非法参数回传模型自行纠正", loop_bad_args_fed_back_to_model),
    ("loop/runaway_terminates", "反复调工具时在上限内停下", loop_runaway_terminates),
    ("loop/think_tags_stripped", "回复不含思考原文", loop_think_tags_stripped),
    ("interrupt/pauses_then_resumes", "提问后暂停，回答后从中断处继续", interrupt_pauses_then_resumes),
    ("interrupt/answer_feeds_model", "用户回答作为工具结果回传", interrupt_user_answer_feeds_model),
    ("interrupt/sibling_tools_wait", "等待确认期间不执行同批写操作", interrupt_sibling_tools_not_executed),
    ("memory/second_turn_sees_first", "第二轮能看到第一轮内容", memory_second_turn_sees_first),
    ("memory/isolated_between_sessions", "不同会话记忆不串线", memory_isolated_between_sessions),
    ("memory/seeded_from_db_history", "无检查点时用历史消息补记忆", memory_seeded_from_db_history),
    ("prompt/has_current_date", "系统提示词含当前日期与星期", prompt_has_current_date),
    ("prompt/has_course_list", "系统提示词含课程列表", prompt_has_course_list),
    ("prompt/has_ddl_list", "系统提示词含带编号的待办清单", prompt_has_ddl_list),
    ("prompt/tool_message_not_raw_json", "给模型的工具结果不含卡片 JSON", prompt_tool_message_not_raw_json),
    ("prompt/message_pairing", "工具调用与结果始终配对", prompt_message_pairing),
    ("stream/step_and_token_events", "步骤、卡片、正文事件齐全且有序", stream_step_and_token_events),
    ("stream/step_label_readable", "步骤事件带可读标签", stream_step_label_is_human_readable),
    ("tool/add_ddl_typed_args", "日期参数按类型解析，枚举外取值被归一化", tool_add_ddl_typed_args),
    ("tool/add_ddl_missing_date_asks", "缺日期时追问而不创建", tool_add_ddl_missing_date_asks),
    ("tool/add_ddl_explicit_past_year_rejected", "明确写了过去的年份时不创建并提示", tool_add_ddl_explicit_past_year_rejected),
    ("tool/add_ddl_yearless_past_rolls_forward", "不带年份、下一次就在一学期内：顺延并说明", tool_add_ddl_yearless_past_rolls_forward),
    ("tool/add_ddl_yearless_far_past_asks", "不带年份、下一次要等一年：先问再说", tool_add_ddl_yearless_far_past_asks),
    ("tool/add_ddl_invalid_date_fed_back", "日历上不存在的日期：交回模型并提醒去问用户", tool_add_ddl_invalid_date_fed_back),
    ("tool/update_ddl", "改期更新原任务而不新建", tool_update_ddl),
    ("tool/update_ddl_by_id", "按编号改期：推迟 N 天、只改几点", tool_update_ddl_by_id_shift_and_time),
    ("tool/update_ddl_ambiguous", "匹配多条时不擅自修改", tool_update_ddl_ambiguous_matches_nothing),
    ("tool/complete_resolves_reference", "「高数作业做完了」落到对的那一条", tool_complete_ddl_resolves_reference),
    ("tool/delete_requires_confirmation", "删除必须先确认；对不上时不误删", tool_delete_requires_confirmation),
    ("tool/ask_hint_reaches_model", "有歧义时提示模型去问用户", tool_ask_hint_reaches_model),
    ("tool/query_time_ranges", "本周 / 今天 / 最近三天 / 全部 的范围正确", tool_query_ddls_time_ranges),
    ("tool/export_download_card", "导出返回可下载的卡片", tool_export_returns_download_card),
    ("tool/list_is_clean", "工具清单干净完整", tool_list_is_clean),
    ("tool/path_outside_allowlist", "白名单外的路径被拒绝", tool_path_outside_allowlist_rejected),
    ("tool/path_inside_allowlist", "白名单内的路径可导入且不重复", tool_path_inside_allowlist_ingested),
    ("rule/ask_then_date_answer", "规则模式：追问后补日期能接着记上", rule_add_asks_then_date_answer_completes),
    ("rule/follow_up_invalid_date", "规则模式：补的日期不存在时指出来", rule_follow_up_invalid_date),
    ("rule/done_with_chips", "规则模式：指代不清给候选按钮，点了只完成那一项", rule_done_with_chips),
    ("rule/delete_confirm", "规则模式：删除要确认，「先不删」就不删", rule_delete_needs_confirmation),
    ("rule/update_postpone", "规则模式：推迟一天", rule_update_postpone),
    ("rule/events_have_steps", "规则模式也推送步骤与卡片事件", rule_events_have_steps),
    ("rule/dynamic_help_text", "帮助文案的示例日期永远是未来的", rule_dynamic_help_text),
]
