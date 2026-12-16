from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool


class ChatMessage(BaseModel):
    """前端提交的一条历史消息."""

    role: Literal["user", "assistant"] = Field(description="消息来源")
    content: str = Field(max_length=2000, description="历史文本")


class ChatRequest(BaseModel):
    """当前问题与近期历史消息."""

    question: str = Field(min_length=1, max_length=1000, description="用户问题")
    history: list[ChatMessage] = Field(
        default_factory=list, max_length=10, description="最近对话"
    )


class ConfirmRequest(BaseModel):
    """人工确认或取消待执行动作的请求体."""

    # 校验 32 位小写十六进制格式；线程是否存在与归属由确认服务核对。
    thread_id: str = Field(pattern="^[0-9a-f]{32}$", description="待恢复的图线程 ID")
    approved: StrictBool = Field(description="是否批准执行整组动作")


class QuestionDecision(BaseModel):
    """可查询的问题或需要用户补充的信息."""

    model_config = ConfigDict(str_strip_whitespace=True)

    action: Literal[
        "sql", "semantic_product", "semantic_review", "clarify"
    ] = Field(description="查询方式或澄清")
    text: str = Field(min_length=1, description="完整问题或澄清提示")
    needs_review_supplement: bool = Field(
        default=False, strict=True, description="是否需要按同款商品补充检索评价"
    )
    sql_question: str = ""
    supplement_question: str = ""
