"""报告与预警按创建用户查询,统计并维护已读状态."""

from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.common.exceptions import BusinessException
from app.models.alert_notification import AlertNotification
from app.models.diagnosis_report import DiagnosisReport
from app.models.product import Product


def list_records(
    db: Session,
    user_id: int,
    kind: str,
    page: int,
    page_size: int,
    keywords: str | None = None,
) -> dict[str, Any]:
    """分页查询当前用户触发的诊断报告或预警通知列表."""
    model = DiagnosisReport if kind == "reports" else AlertNotification
    # 外连接保留不关联单品的跨商品报告；created_by 条件同时约束列表和总数。
    query = (
        select(model, Product.name.label("product_name"))
        .outerjoin(Product, model.product_id == Product.id)
        .where(model.created_by == user_id)
    )
    keyword = (keywords or "").strip()
    # 空白关键词查询本人全部记录；有关键词时匹配正文与商品名称。
    if keyword:
        pattern = f"%{keyword}%"
        if kind == "reports":
            fields = [model.question, model.summary, Product.name]
        else:
            fields = [model.title, model.content, Product.name]
        query = query.where(or_(*(field.ilike(pattern) for field in fields)))

    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.execute(
        query.order_by(model.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    items: list[dict[str, Any]] = []
    for record, product_name in rows:
        create_time = (
            record.create_time.strftime("%Y-%m-%d %H:%M:%S")
            if record.create_time
            else None
        )
        if kind == "reports":
            items.append(
                {
                    "id": record.id,
                    "question": record.question,
                    "summary": record.summary,
                    "route": record.route,
                    "risk_level": record.risk_level,
                    "evidence_count": record.evidence_count,
                    "product_id": record.product_id,
                    "product_name": product_name,
                    "create_time": create_time,
                }
            )
        else:
            items.append(
                {
                    "id": record.id,
                    "title": record.title,
                    "content": record.content,
                    "level": record.level,
                    "product_id": record.product_id,
                    "product_name": product_name,
                    "is_read": record.is_read,
                    "create_time": create_time,
                }
            )
    return {"list": items, "total": total}


def get_alert_summary(db: Session, user_id: int) -> dict[str, int]:
    """统计当前用户全部预警的总数与未读数(不受搜索和分页条件影响)."""
    owner_filter = AlertNotification.created_by == user_id
    total = (
        db.scalar(
            select(func.count()).select_from(AlertNotification).where(owner_filter)
        )
        or 0
    )
    unread = (
        db.scalar(
            select(func.count())
            .select_from(AlertNotification)
            .where(owner_filter, AlertNotification.is_read == 0)
        )
        or 0
    )
    return {"total": total, "unread": unread}


def mark_alert_read(db: Session, user_id: int, alert_id: int) -> dict[str, int]:
    """将当前用户的单条预警标为已读;不存在或非本人记录统一返回 404."""
    alert = db.scalar(
        select(AlertNotification).where(
            AlertNotification.id == alert_id,
            AlertNotification.created_by == user_id,
        )
    )
    # 不区分「记录不存在」和「属于他人」，避免泄露其他用户的预警 ID。
    if alert is None:
        raise BusinessException("预警不存在或无权访问", code=404)
    try:
        alert.is_read = 1
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"id": alert.id, "is_read": alert.is_read}


def mark_all_alerts_read(db: Session, user_id: int) -> dict[str, int]:
    """将当前用户全部未读预警标为已读,不影响其他用户的数据."""
    try:
        result = db.execute(
            update(AlertNotification)
            .where(
                AlertNotification.created_by == user_id,
                AlertNotification.is_read == 0,
            )
            .values(is_read=1)
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"updated": result.rowcount}
