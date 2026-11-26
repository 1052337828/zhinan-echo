"""Pydantic 请求/响应模型。校验失败时给出中文提示（前端会把 msg 直接显示给用户）。"""
import re
from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, Field, StrictBool, StrictInt, StrictStr, field_validator
from pydantic_core import PydanticCustomError

# 用户名：字母、数字、下划线、中文
USERNAME_RE = re.compile(r"^[A-Za-z0-9_\u4e00-\u9fff]{2,32}$")
# 邮箱只做最基本的 x@y 形状检查（真正要发邮件时再由邮件服务把关）
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+$")


def _reject(message: str):
    """抛出一个 msg 就是中文提示的校验错误（直接 raise ValueError 会带英文前缀 "Value error, "）。"""
    raise PydanticCustomError("value_error", message)


def is_valid_email(value: str) -> bool:
    return len(value) <= 128 and bool(EMAIL_RE.match(value))


# ----------------------------- 认证 -----------------------------
class RegisterIn(BaseModel):
    username: StrictStr
    password: StrictStr
    nickname: Optional[StrictStr] = ""       # 前端可能传 null
    email: Optional[StrictStr] = ""

    @field_validator("nickname", "email", mode="before")
    @classmethod
    def _none_to_empty(cls, v):
        return "" if v is None else v

    @field_validator("username")
    @classmethod
    def _username(cls, v: str) -> str:
        if not USERNAME_RE.match(v):
            _reject("用户名需为 2–32 个字符，只能包含字母、数字、下划线或中文")
        return v

    @field_validator("password")
    @classmethod
    def _password(cls, v: str) -> str:
        if not 8 <= len(v) <= 64:
            _reject("密码长度需为 8–64 位")
        return v

    @field_validator("nickname")
    @classmethod
    def _nickname(cls, v: str) -> str:
        if len(v) > 32:
            _reject("昵称最多 32 个字符")
        return v

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        v = v.strip()
        if v and not is_valid_email(v):
            _reject("邮箱格式不正确")
        return v


class LoginIn(BaseModel):
    username: StrictStr
    password: StrictStr

    @field_validator("username")
    @classmethod
    def _username(cls, v: str) -> str:
        if len(v) > 64:
            _reject("用户名过长")
        return v

    @field_validator("password")
    @classmethod
    def _password(cls, v: str) -> str:
        if len(v) > 128:
            _reject("密码过长")
        return v


class TokenOut(BaseModel):
    token: str
    nickname: str
    llm_enabled: bool
    embedding_enabled: bool


# ----------------------------- 对话 -----------------------------
class ChatIn(BaseModel):
    session_id: Optional[int] = None
    message: str = Field(min_length=1, max_length=8000)


class Card(BaseModel):
    type: str                                   # ddl_list / ddl_added / files / review_plan / notice
    data: dict[str, Any] = {}


class MessageOut(BaseModel):
    session_id: int
    user_message_id: int
    assistant_message_id: int
    reply: str
    cards: list[dict] = []
    intent: str = ""


# ----------------------------- DDL / 资料 / 复习 -----------------------------
class DDLIn(BaseModel):
    title: str
    detail: str = ""
    due_at: datetime
    course_id: Optional[int] = None
    priority: str = "medium"


class DDLOut(BaseModel):
    id: int
    title: str
    detail: str
    due_at: datetime
    course_id: Optional[int]
    course_name: str = ""
    priority: str
    status: str
    source: str
    created_at: datetime

    model_config = {"from_attributes": True}


class DDLExtractIn(BaseModel):
    text: str = Field(min_length=2, max_length=20000)


class FileRenameIn(BaseModel):
    course_id: Optional[int] = None
    tags: Optional[dict] = None


class ReviewPlanIn(BaseModel):
    course_id: int
    course_name: str = ""
    exam_date: str                             # YYYY-MM-DD
    hours_per_day: float = 2.0


class ReviewTaskDoneIn(BaseModel):
    done: bool


# ----------------------------- 课程与通知 -----------------------------
class CourseIn(BaseModel):
    name: StrictStr
    color: str = "#7B4B9A"


class CoursePatchIn(BaseModel):
    name: Optional[StrictStr] = None
    color: Optional[StrictStr] = None


class CourseMergeIn(BaseModel):
    target_course_id: StrictInt


class NotificationReadIn(BaseModel):
    id: Optional[StrictInt] = None             # 标记单条
    all: StrictBool = False                    # 标记全部


# ----------------------------- 用户资料与设置 -----------------------------
class ProfileIn(BaseModel):
    nickname: Optional[StrictStr] = None
    email: Optional[StrictStr] = None          # 传空字符串表示清空
    avatar: Optional[StrictStr] = None


class PasswordIn(BaseModel):
    old_password: StrictStr
    new_password: StrictStr


class TestLlmIn(BaseModel):
    """测试用户自己的模型配置：没传的项依次用指定配置档 / 已保存的 / 系统默认的。"""

    provider_id: StrictStr = ""
    llm_api_base: StrictStr = ""
    llm_api_key: StrictStr = ""
    llm_model: StrictStr = ""

    @field_validator("provider_id")
    @classmethod
    def _pid(cls, v: str) -> str:
        if len(v) > 64:
            _reject("服务商标识过长")
        return v

    @field_validator("llm_api_base")
    @classmethod
    def _base(cls, v: str) -> str:
        if len(v) > 512:
            _reject("接口地址过长")
        return v

    @field_validator("llm_api_key")
    @classmethod
    def _key(cls, v: str) -> str:
        if len(v) > 256:
            _reject("API Key 过长")
        return v

    @field_validator("llm_model")
    @classmethod
    def _model(cls, v: str) -> str:
        if len(v) > 64:
            _reject("模型名最多 64 个字符")
        return v


class ProviderUpsertIn(BaseModel):
    """新增或更新一个模型服务商配置档（类似 ZCode / DeepSeek harness 的多 Provider 管理）。"""

    id: StrictStr = ""
    name: StrictStr = Field(min_length=1, max_length=40)
    api_base: StrictStr = Field(min_length=8, max_length=512)
    api_key: StrictStr = Field(default="", max_length=256)
    models: list[StrictStr] = Field(default_factory=list)
    vision_model: StrictStr = Field(default="", max_length=64)
    activate: StrictBool = True


class ProviderActivateIn(BaseModel):
    """切换当前生效的模型服务商与模型（provider_id 为空字符串表示切回系统默认）。"""

    provider_id: StrictStr = Field(default="", max_length=64)
    model: StrictStr = Field(default="", max_length=64)


class FetchModelsIn(BaseModel):
    """调用 OpenAI 兼容的 GET /models 自动拉取该服务商的可用模型列表。"""

    provider_id: StrictStr = Field(default="", max_length=64)
    api_base: StrictStr = Field(default="", max_length=512)
    api_key: StrictStr = Field(default="", max_length=256)


class TestWebhookIn(BaseModel):
    """测试手机/群机器人 Webhook 推送地址：留空则使用已保存的地址。"""

    webhook_url: StrictStr = ""

    @field_validator("webhook_url")
    @classmethod
    def _url(cls, v: str) -> str:
        if len(v) > 512:
            _reject("推送地址过长（最多 512 个字符）")
        return v


class DeleteAccountIn(BaseModel):
    password: StrictStr

    @field_validator("password")
    @classmethod
    def _password(cls, v: str) -> str:
        if not 1 <= len(v) <= 128:
            _reject("请输入密码")
        return v
