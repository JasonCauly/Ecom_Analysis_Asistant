"""运行历史,步骤详情,用户反馈与观测看板统计接口."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.common.response import Response
from app.database import get_db
from app.dependencies.auth import get_current_user
from app.models.user import User
from app.schemas.run import FeedbackRequest
from app.services import confirmation_service, run_service

router = APIRouter(prefix="/runs", tags=["运行记录与统计"])


@router.get(
    "/stats",
    summary="查询观测看板统计数据",
    description="返回成功率,平均耗时,用户反馈,路由分布,阶段耗时与近 N 天运行量;非管理员强制仅统计本人运行.",
)
def get_stats(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    only_mine: Annotated[bool, Query(description="是否只统计本人运行")] = True,
    trend_days: Annotated[int, Query(ge=7, le=90, description="运行量趋势天数")] = 14,
):
    """返回观测看板统计指标与图表数据."""
    # 普通用户就算手动把参数改成 only_mine=false，后端也强制只统计本人数据。
    if current_user.role != "admin":
        only_mine = True
    data = run_service.get_stats(
        db,
        user_id=current_user.id,
        only_mine=only_mine,
        trend_days=trend_days,
    )
    return Response.success(data=data)


@router.get(
    "",
    summary="分页查询本人运行历史",
    description="仅分页返回当前登录用户本人的对话运行记录,按最新记录倒序排列.",
)
def list_runs(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=50)] = 10,
):
    """分页返回当前登录用户的运行历史."""
    # 始终使用登录态里的 current_user.id，不接收前端传 user_id，防止查看他人列表。
    data = run_service.list_runs(db, current_user.id, page, page_size)
    return Response.success(data=data)


@router.get(
    "/{run_id}",
    summary="查询本人运行详情与步骤",
    description="返回本人指定运行的回答摘要,步骤明细,反馈以及持久化检查点中仍可恢复的待确认动作;不存在或他人记录统一返回 404.",
)
def get_run(
    run_id: Annotated[int, Path(gt=0)],
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
):
    """返回本人单次运行的步骤详情与可用确认入口."""
    # 服务层把 run_id 和 user_id 合并在同一条查询中，他人记录或不存在均抛出 404。
    data = run_service.get_run_detail(db, run_id, current_user.id)
    # 只有 awaiting_confirm 或超时崩溃遗留的 confirming，才去持久化检查点里读待确认卡片；
    # 后端重启后检查点仍可恢复；若遇升级前无检查点的历史记录则返回 None 并隐藏按钮。
    if data["status"] == "awaiting_confirm":
        data["pending_confirmation"] = confirmation_service.get_pending_confirmation(
            data["thread_id"], current_user.id
        )
    elif data["status"] == "confirming" and confirmation_service.is_stale_confirming_run(
        db, data["thread_id"]
    ):
        data["pending_confirmation"] = confirmation_service.get_pending_confirmation(
            data["thread_id"], current_user.id, include_in_progress=True
        )
    else:
        data["pending_confirmation"] = None
    return Response.success(data=data)


@router.post(
    "/{run_id}/feedback",
    summary="提交或修改本人运行反馈",
    description="对本人指定运行记录提交有用(1)或没用(-1)评价,重复提交覆盖为最新评价;不存在或他人记录统一返回 404.",
)
def post_feedback(
    run_id: Annotated[int, Path(gt=0)],
    body: FeedbackRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
):
    """保存当前用户对本人运行的点赞或点踩反馈."""
    # 同一用户重复评价同一条运行时只更新原记录，不新增多条反馈。
    data = run_service.submit_feedback(
        db,
        run_id=run_id,
        user_id=current_user.id,
        rating=body.rating,
        comment=body.comment,
    )
    return Response.success(data=data)
