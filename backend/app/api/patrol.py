"""首页一键巡检接口:用户身份始终来自登录态,巡检问题固定由服务端控制."""

from typing import Annotated

from fastapi import APIRouter, Depends

from app.common.response import Response
from app.dependencies.auth import get_current_user
from app.models.user import User
from app.services import patrol_service

router = APIRouter(prefix="/patrol", tags=["一键巡检"])


@router.post(
    "/run",
    summary="执行全店低分评价一键巡检",
    description="复用主对话分析图执行固定低分巡检;若当前用户已有未处理的巡检待确认计划,则直接复用原运行记录而不重复执行.",
)
def run_patrol(current_user: Annotated[User, Depends(get_current_user)]):
    """触发或复用当前用户的一键巡检任务."""
    return Response.success(data=patrol_service.run_patrol(current_user.id))
