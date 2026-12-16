"""密码哈希与验证:对新密码做 SHA-256 预处理突破 bcrypt 72 字节上限,同时兼容旧格式账号."""

import base64
import hashlib

import bcrypt

# 带前缀的新格式支持长中文密码；历史账号仍沿用无前缀原生 bcrypt 校验。
HASH_PREFIX = "{bcrypt-sha256-v1}"


def _prepare_password(password: str) -> bytes:
    """将完整 UTF-8 密码转为固定 44 字节 ASCII 摘要,避免超出 bcrypt 72 字节上限."""
    digest = hashlib.sha256(password.encode("utf-8")).digest()
    return base64.b64encode(digest)


def hash_password(password: str) -> str:
    """预处理完整密码后再加盐哈希,并附带格式前缀以便后续兼容校验."""
    hashed = bcrypt.hashpw(_prepare_password(password), bcrypt.gensalt())
    return HASH_PREFIX + hashed.decode("ascii")


def verify_password(password: str, hashed_password: str) -> bool:
    """按存储格式校验密码;新格式走预处理,旧格式直接校验并拦截超 72 字节输入."""
    try:
        if hashed_password.startswith(HASH_PREFIX):
            # 新格式：去掉自定义前缀后，对明文做同样的 SHA-256 + Base64 预处理再交给 bcrypt。
            candidate = _prepare_password(password)
            stored = hashed_password[len(HASH_PREFIX) :]
        else:
            # 历史旧账号：直接按原生 bcrypt 校验，保证老数据免迁移可正常登录。
            candidate = password.encode("utf-8")
            stored = hashed_password
            # 原生 bcrypt 无法校验超过 72 字节的明文，直接判定密码不匹配而不抛 500。
            if len(candidate) > 72:
                return False
        return bcrypt.checkpw(candidate, stored.encode("ascii"))
    except (ValueError, UnicodeError):
        # 数据库中哈希损坏或包含非 ASCII 字符时统一按校验失败处理，不向外暴露 500。
        return False
