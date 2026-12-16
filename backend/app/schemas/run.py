"""运行观测相关的请求校验模型."""

from typing import Literal

from pydantic import BaseModel, Field


class FeedbackRequest(BaseModel):
    """提交或修改单次运行反馈的请求体."""

    rating: Literal[1, -1] = Field(description="1=有用(点赞),-1=没用(点踩)")
    comment: str | None = Field(default=None, max_length=500, description="可选备注说明")
