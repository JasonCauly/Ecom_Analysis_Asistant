from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from app.common.response import Response
from app.dependencies.auth import get_current_user
from app.models.user import User
from app.schemas.chat import ChatRequest, ConfirmRequest
from app.services import chat_service, confirmation_service

router = APIRouter(prefix="/chat", tags=["AI对话"])


@router.post(
    "/stream",
    summary="流式分析电商数据",
    description="读取当前问题与近期历史,返回阶段进度,流式回答,结果表格,动作计划与待确认信息.",
)
def chat_stream(
    body: ChatRequest, current_user: Annotated[User, Depends(get_current_user)]
):
    """流式问答,返回标准的 SSE 输出."""
    return StreamingResponse(
        chat_service.stream_chat(
            question=body.question,
            history=body.history,
            user_id=current_user.id,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post(
    "/actions/confirm",
    summary="确认或取消待执行动作",
    description="根据 thread_id 校验当前登录用户归属与待确认状态,恢复原图线程执行整组动作或整组跳过.",
)
def confirm_actions(
    body: ConfirmRequest, current_user: Annotated[User, Depends(get_current_user)]
):
    """恢复高风险动作计划的人工确认节点."""
    result = confirmation_service.resume_actions(
        body.thread_id, body.approved, current_user.id
    )
    return Response.success(data=result)
