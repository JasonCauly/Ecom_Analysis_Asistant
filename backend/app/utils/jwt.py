"""JWT 访问令牌签发与解析:统一按 UTC 计算过期时间."""

from datetime import datetime, timedelta, timezone

import jwt

from app.config import settings


def create_access_token(user_id: int) -> str:
    """签发带 UTC 过期时间的 JWT 访问令牌."""
    # PyJWT 校验 exp 时按 UTC 时间戳比较，使用 timezone.utc 避免本地时区偏移。
    expire = datetime.now(timezone.utc) + timedelta(hours=settings.JWT_EXPIRE_HOURS)
    payload = {"user_id": user_id, "exp": expire}
    return jwt.encode(
        payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM
    )


def decode_access_token(token: str) -> dict:
    """解析并验签 JWT 令牌,返回载荷字典."""
    return jwt.decode(
        token, settings.JWT_SECRET_KEY, algorithms=[settings.JWT_ALGORITHM]
    )
