"""受控动作事务执行器:仅允许白名单内的三种动作,支持动作幂等键并禁止改动交易与商品售价库存."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.common.exceptions import BusinessException
from app.models.alert_notification import AlertNotification
from app.models.diagnosis_report import DiagnosisReport
from app.models.product import Product

# 白名单：只有这三类动作允许落库，严禁改价格、库存、上下架和订单状态。
ALLOWED_ACTION_TYPES = {
    "write_report",
    "send_alert",
    "mark_pending_review",
}

# 多轮改写节点结合历史补全后可能超过 1000 字，入库前按表字段上限截断。
QUESTION_MAX_LEN = 1000
ACTION_KEY_MAX_LEN = 128


def _build_action_key(
    action: dict[str, Any], context: dict[str, Any], index: int
) -> str | None:
    """按运行线程与动作位次生成确定性幂等键;未传入运行标识时返回 None 兼容旧调用."""
    explicit_key = action.get("action_key")
    if explicit_key:
        return str(explicit_key)[:ACTION_KEY_MAX_LEN]
    # 优先使用 thread_id 作为幂等作用域，缺省时退回 run_id 保证同一次运行内键确定。
    scope = context.get("thread_id") or (
        f"run-{context['run_id']}" if context.get("run_id") is not None else None
    )
    if not scope:
        return None
    product_part = action.get("product_id") or 0
    return f"{scope}:{index}:{action['type']}:{product_part}"[:ACTION_KEY_MAX_LEN]


def _flush_idempotent_record(
    db: Session,
    record: DiagnosisReport | AlertNotification,
    model: type[DiagnosisReport] | type[AlertNotification],
    action_key: str | None,
) -> tuple[int, bool]:
    """写入并 flush 单条幂等记录;返回 (记录 ID, 是否命中幂等复用)."""
    # 未传幂等键时按旧行为直接写入，保持兼容。
    if not action_key:
        db.add(record)
        db.flush()
        return record.id, False

    existing = db.scalar(select(model).where(model.action_key == action_key))
    if existing is not None:
        return existing.id, True

    # Python 标准库 sqlite3 默认不在 SELECT 前显式 BEGIN，直接 SAVEPOINT 会提前提交外层事务；
    # MySQL InnoDB 则正常开启外层事务，可用 SAVEPOINT 隔离并发唯一键冲突而不破坏外层回滚。
    if db.get_bind().dialect.name == "sqlite":
        db.add(record)
        db.flush()
        return record.id, False

    try:
        with db.begin_nested():
            db.add(record)
            db.flush()
        return record.id, False
    except IntegrityError:
        # 用锁定当前读穿透 MySQL REPEATABLE READ 快照，读取并发事务刚提交的同键记录。
        existing = db.scalar(
            select(model).where(model.action_key == action_key).with_for_update()
        )
        if existing is not None:
            return existing.id, True
        raise


def execute_actions(
    db: Session, actions: list[dict[str, Any]], context: dict[str, Any]
) -> list[dict[str, Any]]:
    """在同一数据库事务中按白名单顺序执行整组动作;支持幂等去重,任意非法或业务失败整组回滚."""
    results: list[dict[str, Any]] = []
    try:
        for index, action in enumerate(actions):
            action_type = action.get("type")
            # 遇到白名单之外的动作立刻抛错，由外层 except 回滚整组写入。
            if action_type not in ALLOWED_ACTION_TYPES:
                raise BusinessException(f"不允许的动作类型:{action_type}", code=400)
            action_key = _build_action_key(action, context, index)
            if action_type == "write_report":
                results.append(_write_report(db, action, context, action_key))
            elif action_type == "send_alert":
                results.append(_send_alert(db, action, context, action_key))
            else:
                results.append(_mark_pending_review(db, action))
        # 所有动作全部 flush 成功后再统一提交，保证整组动作原子生效。
        db.commit()
        return results
    except Exception:
        db.rollback()
        raise


def _write_report(
    db: Session,
    action: dict[str, Any],
    context: dict[str, Any],
    action_key: str | None,
) -> dict[str, Any]:
    """幂等写入诊断报告(仅 flush 拿自增主键,不单独 commit);命中已有幂等键时直接复用."""
    # 截断超长改写问题并组装诊断报告记录，由上层 execute_actions 统一提交事务。
    question = context.get("question", "")[:QUESTION_MAX_LEN]
    report = DiagnosisReport(
        question=question,
        summary=action.get("summary") or "根据查询证据生成的诊断报告",
        route=context.get("route"),
        risk_level=context.get("risk_level", "low"),
        evidence_count=action.get("evidence_count", 0),
        product_id=action.get("product_id"),
        created_by=context.get("user_id"),
        run_id=context.get("run_id"),
        action_key=action_key,
    )
    # 走幂等 flush：首次写入拿新主键，崩溃重试命中同键时直接返回原报告 ID。
    report_id, deduplicated = _flush_idempotent_record(
        db, report, DiagnosisReport, action_key
    )
    result: dict[str, Any] = {"type": "write_report", "ok": True, "report_id": report_id}
    if deduplicated:
        result["deduplicated"] = True
    return result


def _send_alert(
    db: Session,
    action: dict[str, Any],
    context: dict[str, Any],
    action_key: str | None,
) -> dict[str, Any]:
    """幂等写入站内预警通知(仅 flush 拿自增主键,不单独 commit);命中已有幂等键时直接复用."""
    # 组装站内预警通知记录并绑定发起人与运行 ID，用于后续本人权限隔离。
    alert = AlertNotification(
        title=action["title"],
        content=action["content"],
        level=action["level"],
        product_id=action.get("product_id"),
        created_by=context.get("user_id"),
        run_id=context.get("run_id"),
        action_key=action_key,
    )
    # 走幂等 flush 避免重复发预警，命中复用时透出 deduplicated 标记。
    alert_id, deduplicated = _flush_idempotent_record(
        db, alert, AlertNotification, action_key
    )
    result: dict[str, Any] = {"type": "send_alert", "ok": True, "alert_id": alert_id}
    if deduplicated:
        result["deduplicated"] = True
    return result


def _mark_pending_review(db: Session, action: dict[str, Any]) -> dict[str, Any]:
    """仅将商品复核状态改为 pending_review(天然幂等),不改动价格,库存或上下架."""
    product_id = action.get("product_id")
    # 缺少目标商品 ID 时终止整组动作，报告和预警也不能单独落库。
    if not product_id:
        raise BusinessException("标记待复核需要指定商品 ID", code=400)

    product = db.scalar(select(Product).where(Product.id == product_id))
    # 目标商品不存在时同样触发整组回滚，避免留下半成品数据。
    if product is None:
        raise BusinessException(f"商品不存在:{product_id}", code=404)

    product.review_status = "pending_review"
    db.flush()
    return {
        "type": "mark_pending_review",
        "ok": True,
        "product_id": product.id,
        "review_status": product.review_status,
    }
