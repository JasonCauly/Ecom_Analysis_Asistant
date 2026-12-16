"""用户资料维护,密码修改与管理员账号管理服务."""

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.common.exceptions import BusinessException
from app.common.response import PageResponse
from app.models.user import User
from app.schemas.user import (
    PasswordUpdateRequest,
    UserCreateRequest,
    UserResponse,
    UserUpdateRequest,
)
from app.utils.password import hash_password, verify_password


def get_user_info(user: User) -> UserResponse:
    """将当前用户 ORM 对象转换为对外响应模型."""
    return UserResponse.model_validate(user)


def update_user_info(db: Session, user: User, data: UserUpdateRequest) -> UserResponse:
    """更新当前用户个人资料,排除 role 和 status 防止自行提权."""
    user_dict = data.model_dump(exclude_none=True, exclude={"role", "status"})
    try:
        for field, value in user_dict.items():
            setattr(user, field, value)
        db.commit()
        db.refresh(user)
    except Exception:
        db.rollback()
        raise
    return UserResponse.model_validate(user)


def update_password(db: Session, user: User, data: PasswordUpdateRequest) -> None:
    """校验原密码后写入新密码哈希,失败时回滚事务."""
    if not verify_password(data.old_password, user.password):
        raise BusinessException(message="原密码错误", code=400)
    if data.old_password == data.new_password:
        raise BusinessException(message="新密码不能跟原密码相同", code=400)
    try:
        user.password = hash_password(data.new_password)
        db.commit()
    except Exception:
        db.rollback()
        raise


def get_user_page_list(
    db: Session, page: int, page_size: int, keywords: str | None = None
) -> PageResponse:
    """分页模糊查询用户列表."""
    query = db.query(User)
    keyword = (keywords or "").strip()
    if keyword:
        pattern = f"%{keyword}%"
        query = query.filter(
            or_(User.username.ilike(pattern), User.name.ilike(pattern))
        )
    total = query.count()
    items = (
        query.order_by(User.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return PageResponse(
        list=[UserResponse.model_validate(item) for item in items], total=total
    )


def create_user(db: Session, data: UserCreateRequest) -> UserResponse:
    """管理员新增用户;名称留空时回退为账号名,满足数据库非空约束."""
    exist = db.query(User).filter(User.username == data.username).first()
    if exist:
        raise BusinessException(message="账号已存在", code=400)

    user = User(
        username=data.username,
        password=hash_password(data.password),
        # users.name 为非空列，省略或仅填空白时与注册接口一致，默认沿用账号名。
        name=(data.name or "").strip() or data.username,
        role=data.role,
        email=data.email,
        phone=data.phone,
        avatar=data.avatar,
        status=data.status,
    )
    try:
        db.add(user)
        db.commit()
        db.refresh(user)
    except Exception:
        db.rollback()
        raise
    return UserResponse.model_validate(user)


def update_user(db: Session, user_id: int, data: UserUpdateRequest) -> UserResponse:
    """管理员编辑指定用户资料."""
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise BusinessException(message="用户不存在", code=404)
    payload = data.model_dump(exclude_none=True)
    try:
        for field, value in payload.items():
            setattr(user, field, value)
        db.commit()
        db.refresh(user)
    except Exception:
        db.rollback()
        raise
    return UserResponse.model_validate(user)


def delete_user(db: Session, user_id: int, current_user: User) -> None:
    """管理员删除指定用户,禁止删除当前登录账号本身."""
    if user_id == current_user.id:
        raise BusinessException(message="不能删除当前登录的账号", code=400)
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise BusinessException(message="用户不存在", code=404)
    try:
        db.delete(user)
        db.commit()
    except Exception:
        db.rollback()
        raise
