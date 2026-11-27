"""LangGraph 智能体状态定义。"""
from typing import Annotated, Any, TypedDict

from langgraph.graph.message import add_messages


class AgentState(TypedDict, total=False):
    user_id: int
    username: str
    message: str                        # 用户这一轮的原话
    attachment_context: str            # 文件名和 OCR 文本，仅用于本轮模型判断
    history: list[dict[str, str]]       # 数据库里的历史对话 [{role, content}]（规则模式、补记忆时用）
    courses: list[dict]                 # 用户课程 [{id, name}]
    intent: str
    entities: dict[str, Any]            # 意图相关的槽位（课程/标题/日期等）
    reply: str
    cards: list[dict]
    # LLM 模式的消息流：Human / AI / Tool。用 add_messages 归约，新消息是「追加」而不是「覆盖」，
    # 这样配合 checkpointer，下一轮对话自动接上一轮。
    messages: Annotated[list[Any], add_messages]
    tool_replies: list[str]             # 本轮工具自己生成的回复，模型收尾失败时用它兜底
    tools_used: list[str]               # 本轮调用过的工具名
    fallback: bool                      # 模型不可用：这一轮改走规则模式
    stop: bool                          # 提前结束这一轮（超时、模型中途失败），不再调用模型
    pending_ask: dict[str, Any] | None  # 智能体正在等用户回答：{question, options, calls}（对应那次 ask_user 的工具调用）
    resume: bool                        # 这句话是对上一个问题的回答：从「模型决策」处接着走
