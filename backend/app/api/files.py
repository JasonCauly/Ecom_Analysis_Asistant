"""站内文件上传接口:校验后缀白名单并在落盘后按真实字节数复核大小上限."""

import os
import time
import uuid
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, UploadFile

from app.common.exceptions import BusinessException
from app.common.response import Response
from app.config import ALLOWED_EXTENSIONS, MAX_FILE_SIZE, UPLOAD_DIR
from app.dependencies.auth import get_current_user
from app.models.user import User
from app.multimodal.image_caption import detect_image_mime
from app.schemas.file import FileResponse

router = APIRouter(prefix="/files", tags=["文件管理"])

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}


@router.post(
    "/upload",
    summary="上传文件到站内目录",
    description="需要登录;按扩展名白名单校验后缀,并在流式落盘后复核真实字节数,超限立即删除文件.",
)
def upload(
    _user: Annotated[User, Depends(get_current_user)],
    file: UploadFile = File(...),
):
    """将合法文件流式写入 UPLOAD_DIR 并返回站内访问地址."""
    if not file.filename:
        raise BusinessException(message="文件名不能为空", code=400)

    original_name = os.path.basename(file.filename)
    ext = Path(original_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise BusinessException(message=f"不支持的文件后缀:{ext}", code=400)

    # 先按客户端声明的大小做快速拦截；流式上传时 file.size 可能为 None，落盘后仍须复核。
    if file.size is not None and file.size > MAX_FILE_SIZE:
        raise BusinessException(
            message=f"文件不能超过 {MAX_FILE_SIZE // 1024 // 1024}MB", code=400
        )

    disk_name = f"{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}{ext}"
    save_path = UPLOAD_DIR / disk_name

    # 按 1 MB 分块边写边累计真实字节数，防止缺少 file.size 时写爆磁盘或留下半截文件。
    written = 0
    head = bytearray()
    magic_checked = False
    try:
        with open(save_path, "wb") as target:
            while True:
                chunk = file.file.read(1024 * 1024)
                if not chunk:
                    break
                # 收集前 12 字节核验图片真实文件头魔数，既兼容短分块，也拦截文本伪装图片。
                if ext in IMAGE_EXTENSIONS and not magic_checked:
                    head.extend(chunk[: 12 - len(head)])
                    if len(head) >= 12:
                        if detect_image_mime(bytes(head)) is None:
                            target.close()
                            save_path.unlink(missing_ok=True)
                            raise BusinessException(message="上传文件不是有效的图片内容", code=400)
                        magic_checked = True
                written += len(chunk)
                if written > MAX_FILE_SIZE:
                    # Windows 下必须先关闭文件句柄再 unlink，否则会因文件占用删不掉。
                    target.close()
                    save_path.unlink(missing_ok=True)
                    raise BusinessException(
                        message=f"文件不能超过 {MAX_FILE_SIZE // 1024 // 1024}MB",
                        code=400,
                    )
                target.write(chunk)
        # 拒绝零字节文件，以及不足 12 字节但未命中合法图片魔数的残缺图片。
        if written == 0:
            save_path.unlink(missing_ok=True)
            raise BusinessException(message="上传文件不能为空", code=400)
        if ext in IMAGE_EXTENSIONS and not magic_checked and detect_image_mime(bytes(head)) is None:
            save_path.unlink(missing_ok=True)
            raise BusinessException(message="上传文件不是有效的图片内容", code=400)
    except BusinessException:
        raise
    except Exception:
        # 读流中断或磁盘写入异常时同样清理残留文件，避免上传目录堆积坏文件。
        save_path.unlink(missing_ok=True)
        raise

    return Response.success(
        data=FileResponse(
            original_name=original_name,
            disk_name=disk_name,
            size=written,
            url=f"/uploads/{disk_name}",
        )
    )
