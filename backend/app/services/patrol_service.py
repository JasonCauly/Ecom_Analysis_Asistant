"""一键巡检服务:消费对话结构化事件流,并通过 MySQL 命名锁按用户跨实例串行复用待确认巡检."""

from collections.abc import Iterator
from contextlib import contextmanager
import logging
from threading import Lock
from typing import Any

from sqlalchemy import select, text

from app.agent import graph
from app.common.exceptions import BusinessException
from app.database import SessionLocal
from app.models.run import AgentRun
from app.services import chat_service, confirmation_service

logger = logging.getLogger(__name__)

# 固定巡检问题：查询全店低分评价明细，确保包含 review_id 以触发动作规划与高风险确认。
PATROL_QUESTION = "列出全店所有商品评分不超过 2 分的评价,返回评价 ID,商品 ID,评分和正文"

# MySQL 命名锁等待上限（秒），超时直接返回 409 避免长时间占用请求线程。
PATROL_LOCK_TIMEOUT_SECONDS = 15

# SQLite 离线单测环境不支持 MySQL GET_LOCK，退化为进程内按用户粒度的互斥锁。
_locks_guard = Lock()
_local_patrol_locks: dict[int, Lock] = {}


def _get_local_user_lock(user_id: int) -> Lock:
    """获取本地单测兜底使用的用户级互斥锁."""
    with _locks_guard:
        if user_id not in _local_patrol_locks:
            _local_patrol_locks[user_id] = Lock()
        return _local_patrol_locks[user_id]


@contextmanager
def _user_patrol_lock(user_id: int) -> Iterator[None]:
    """MySQL 下用命名咨询锁跨实例串行化同用户巡检(断连自动释放),非 MySQL 退化为本地锁."""
    db_engine = getattr(SessionLocal, "kw", {}).get("bind")
    if db_engine is None or db_engine.dialect.name != "mysql":
        with _get_local_user_lock(user_id):
            yield
        return

    lock_name = f"ecom_patrol_user_{user_id}"
    # 使用独立非事务连接持有命名锁，不占用业务表行锁，进程崩溃断连时由 MySQL 自动释放。
    with db_engine.connect() as conn:
        acquired = conn.execute(
            text("SELECT GET_LOCK(:lock_name, :timeout)"),
            {"lock_name": lock_name, "timeout": PATROL_LOCK_TIMEOUT_SECONDS},
        ).scalar()
        if acquired != 1:
            raise BusinessException("当前巡检正在执行中,请稍候刷新", code=409)
        try:
            yield
        finally:
            try:
                conn.execute(
                    text("SELECT RELEASE_LOCK(:lock_name)"),
                    {"lock_name": lock_name},
                )
            except Exception:
                # 释放失败时废弃该底层连接，避免带锁的会话被归还连接池导致后续巡检一直超时。
                conn.invalidate()
                logger.warning(
                    "释放巡检命名锁失败并已废弃连接 lock_name=%s", lock_name, exc_info=True
                )


def _find_pending_patrol(user_id: int) -> dict[str, Any] | None:
    """查找当前用户最近仍停在确认闸门(含超时可恢复 confirming)的同名巡检,存活时直接复用现场."""
    with SessionLocal() as db:
        runs = db.scalars(
            select(AgentRun)
            .where(
                AgentRun.user_id == user_id,
                AgentRun.question == PATROL_QUESTION,
                AgentRun.status.in_(("awaiting_confirm", "confirming")),
            )
            .order_by(AgentRun.id.desc())
            .limit(20)
        ).all()
        stale_confirming_ids = {
            run.id
            for run in runs
            if run.status == "confirming"
            and confirmation_service.is_stale_confirming_run(db, run.thread_id)
        }

    analysis_graph = graph.get_analysis_graph()
    for run in runs:
        # 仍在活跃处理中的巡检确认不新建重复巡检，提示稍候刷新。
        if run.status == "confirming" and run.id not in stale_confirming_ids:
            raise BusinessException("已有巡检确认正在处理中,请稍候刷新", code=409)
        pending = confirmation_service.get_pending_confirmation(
            run.thread_id,
            user_id,
            include_in_progress=(run.id in stale_confirming_ids),
        )
        if pending is None:
            continue
        snap = analysis_graph.get_state({"configurable": {"thread_id": run.thread_id}})
        plan = snap.values["plan"]
        return {
            "run_id": run.id,
            "thread_id": run.thread_id,
            "route": run.route,
            "question": run.question,
            "answer": run.answer_preview or "",
            "result": snap.values.get("result"),
            "plan": plan,
            "confirmation": pending,
            "actions_executed": [],
            "action_message": "计划等待人工确认,尚未写入数据库",
            "error": run.error_message,
            "reused": True,
        }
    return None


def run_patrol(user_id: int) -> dict[str, Any]:
    """执行一键巡检:已有可恢复巡检直接复用,否则沿用对话事件流完成分析与挂起."""
    with _user_patrol_lock(user_id):
        existing = _find_pending_patrol(user_id)
        if existing is not None:
            return existing

        answer_parts: list[str] = []
        outcome: dict[str, Any] = {
            "run_id": None,
            "thread_id": None,
            "route": None,
            "question": PATROL_QUESTION,
            "answer": "",
            "result": None,
            "plan": None,
            "confirmation": None,
            "actions_executed": [],
            "action_message": "",
            "error": None,
            "reused": False,
        }
        # 直接消费结构化 (event_name, payload) 事件流，不绕道序列化和反序列化 SSE 文本。
        for event_name, payload in chat_service.iter_chat_events(
            question=PATROL_QUESTION, history=[], user_id=user_id
        ):
            if event_name == "status" and payload.get("run_id") is not None:
                outcome["run_id"] = payload["run_id"]
            elif event_name == "action_state":
                outcome.update(payload)
            elif event_name == "token":
                answer_parts.append(payload.get("content", ""))
            elif event_name == "done":
                outcome.update(payload)
            elif event_name == "error":
                outcome["error"] = payload.get("message") or "巡检执行失败"
                # confirmation 允许被显式清空为 None（例如用户已在另一页面完成确认或取消）。
                if "confirmation" in payload:
                    outcome["confirmation"] = payload["confirmation"]
                for key in ("run_id", "thread_id", "route", "result", "plan"):
                    if payload.get(key) is not None:
                        outcome[key] = payload[key]

        outcome["answer"] = "".join(answer_parts)
        return outcome
