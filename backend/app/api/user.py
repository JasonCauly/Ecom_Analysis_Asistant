"""个人信息维护,密码修改与管理员用户管理接口."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.common.response import Response
from app.database import get_db
from app.dependencies.auth import get_current_admin, get_current_user
from app.models.user import User
from app.schemas.user import (
    PasswordUpdateRequest,
    UserCreateRequest,
    UserUpdateRequest,
)
from app.services import user_service

router = APIRouter(prefix="/user", tags=["用户信息接口"])


@router.get(
    "/me",
    summary="获取当前登录用户信息",
    description="根据登录令牌返回当前用户的资料与角色信息.",
)
def get_user_info(current_user: Annotated[User, Depends(get_current_user)]):
    """获取当前登录用户信息."""
    return Response.success(data=user_service.get_user_info(current_user))


@router.put(
    "/me",
    summary="更新当前用户信息",
    description="仅更新当前登录用户的昵称,邮箱,手机号和头像,忽略角色与状态字段.",
)
def update_user_info(
    data: UserUpdateRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
):
    """更新当前登录用户资料."""
    res = user_service.update_user_info(db, current_user, data)
    return Response.success(data=res)


@router.put(
    "/password",
    summary="修改当前用户密码",
    description="校验原密码后按 6~64 位规则设置新密码并写入新格式哈希.",
)
def update_password(
    data: PasswordUpdateRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
):
    """修改当前登录用户的登录密码."""
    user_service.update_password(db, current_user, data)
    return Response.success()


@router.get(
    "/list",
    summary="分页查询用户列表",
    description="仅管理员可访问;按账号或名称模糊搜索,分页参数限制 page>=1 且 page_size<=100.",
)
def get_user_list(
    _admin: Annotated[User, Depends(get_current_admin)],
    db: Annotated[Session, Depends(get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 10,
    keywords: str | None = None,
):
    """分页查询系统用户列表."""
    res = user_service.get_user_page_list(db, page, page_size, keywords)
    return Response.success(data=res)


@router.post(
    "",
    summary="管理员新增用户",
    description="仅管理员可访问;账号唯一,名称留空时默认沿用账号名.",
)
def create_user(
    data: UserCreateRequest,
    _admin: Annotated[User, Depends(get_current_admin)],
    db: Annotated[Session, Depends(get_db)],
):
    """由管理员创建新用户."""
    res = user_service.create_user(db, data)
    return Response.success(data=res)


@router.put(
    "/{user_id}",
    summary="管理员编辑用户",
    description="仅管理员可访问;校验正整数用户 ID 后更新指定用户资料与状态.",
)
def update_user(
    user_id: Annotated[int, Path(gt=0)],
    data: UserUpdateRequest,
    _admin: Annotated[User, Depends(get_current_admin)],
    db: Annotated[Session, Depends(get_db)],
):
    """由管理员更新指定用户信息."""
    res = user_service.update_user(db, user_id, data)
    return Response.success(data=res)


@router.delete(
    "/{user_id}",
    summary="管理员删除用户",
    description="仅管理员可访问;校验正整数用户 ID,不允许删除当前登录账号本身.",
)
def delete_user(
    user_id: Annotated[int, Path(gt=0)],
    current_admin: Annotated[User, Depends(get_current_admin)],
    db: Annotated[Session, Depends(get_db)],
):
    """由管理员删除指定用户."""
    user_service.delete_user(db, user_id, current_admin)
    return Response.success()
