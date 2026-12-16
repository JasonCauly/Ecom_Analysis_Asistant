"""基于 SQLAlchemy 的 LangGraph 持久化检查点,支持跨重启恢复并兼容 MySQL 与 SQLite 单测."""

from collections.abc import Callable, Iterator, Sequence
import random
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    WRITES_IDX_MAP,
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    get_checkpoint_id,
    get_serializable_checkpoint_metadata,
)
from langgraph.checkpoint.serde.base import SerializerProtocol
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.database import SessionLocal
from app.models.checkpoint import AgentCheckpoint, AgentCheckpointWrite

# 显式放行 AgentState 中的 Pydantic 历史消息模型，消除 langgraph-checkpoint 4.x 严格反序列化告警。
ALLOWED_MSGPACK_MODULES: tuple[tuple[str, str], ...] = (
    ("app.schemas.chat", "ChatMessage"),
)


def _build_list_query(
    config: RunnableConfig | None,
    before: RunnableConfig | None,
    limit: int | None,
    has_filter: bool,
):
    """按 thread_id,命名空间,检查点 ID 与 before 游标拼装倒序查询."""
    query = select(AgentCheckpoint)
    if config:
        # 仅拼接调用方显式传入的过滤键，兼容按线程查历史与按精确 checkpoint_id 回溯。
        configurable = config.get("configurable", {})
        if "thread_id" in configurable:
            query = query.where(
                AgentCheckpoint.thread_id == str(configurable["thread_id"])
            )
        if configurable.get("checkpoint_ns") is not None:
            query = query.where(
                AgentCheckpoint.checkpoint_ns == configurable["checkpoint_ns"]
            )
        if checkpoint_id := get_checkpoint_id(config):
            query = query.where(AgentCheckpoint.checkpoint_id == checkpoint_id)
    # 支持游标分页：只取严格早于 before 检查点 ID 的历史快照。
    if before is not None and (before_id := get_checkpoint_id(before)):
        query = query.where(AgentCheckpoint.checkpoint_id < before_id)
    query = query.order_by(AgentCheckpoint.checkpoint_id.desc())
    # 未指定 metadata 过滤条件时直接下推 LIMIT 减少扫描。
    return query.limit(limit) if (limit is not None and not has_filter) else query


class MySQLCheckpointSaver(BaseCheckpointSaver[str]):
    """复用项目 SQLAlchemy SessionLocal 连接池持久化 LangGraph 检查点与中间写入."""

    def __init__(
        self,
        session_factory: sessionmaker[Session] = SessionLocal,
        *,
        serde: SerializerProtocol | None = None,
    ) -> None:
        """初始化反序列化白名单与数据库会话工厂."""
        default_serde = serde or JsonPlusSerializer(
            allowed_msgpack_modules=ALLOWED_MSGPACK_MODULES
        )
        super().__init__(serde=default_serde)
        self.session_factory = session_factory

    def get_next_version(self, current: str | None, channel: None) -> str:
        """生成单调递增的字符串版本号,格式与 LangGraph 内置 Saver 保持一致."""
        if current is None:
            current_v = 0
        elif isinstance(current, int):
            current_v = current
        else:
            current_v = int(str(current).split(".", 1)[0])
        return f"{current_v + 1:032}.{random.random():016}"

    def _run_with_integrity_retry(self, op: Callable[[Session], None]) -> None:
        """在短事务中执行写入;并发命中主键冲突时回滚并以更新语义重试一次."""
        with self.session_factory() as db:
            try:
                op(db)
            except IntegrityError:
                # 并发写入同一检查点主键时，先回滚再重跑一次让 _upsert 走更新分支。
                db.rollback()
                try:
                    op(db)
                except Exception:
                    db.rollback()
                    raise
            except Exception:
                db.rollback()
                raise

    def _build_tuple(self, db: Session, row: AgentCheckpoint) -> CheckpointTuple:
        """将主表记录与关联中间写入还原为 LangGraph 标准的 CheckpointTuple."""
        write_rows = db.scalars(
            select(AgentCheckpointWrite).where(
                AgentCheckpointWrite.thread_id == row.thread_id,
                AgentCheckpointWrite.checkpoint_ns == row.checkpoint_ns,
                AgentCheckpointWrite.checkpoint_id == row.checkpoint_id,
            )
        ).all()
        # 与 LangGraph writes_sort_key 等价的 (task_path, task_id, idx) 排序，兼容 4.2/4.3 全系版本。
        ordered_writes = sorted(
            write_rows, key=lambda item: (item.task_path, item.task_id, item.idx)
        )
        # 反序列化中间写入（含 interrupt 挂起载荷），还原为 (task_id, channel, value) 列表。
        pending_writes = [
            (
                item.task_id,
                item.channel,
                self.serde.loads_typed((item.value_type, item.value_blob)),
            )
            for item in ordered_writes
        ]
        # 组装当前快照与可选父快照的 RunnableConfig，供 LangGraph 构建状态链。
        cfg: RunnableConfig = {
            "configurable": {
                "thread_id": row.thread_id,
                "checkpoint_ns": row.checkpoint_ns,
                "checkpoint_id": row.checkpoint_id,
            }
        }
        # 若存在父检查点则补齐 parent_config，支持按时间线回溯历史状态。
        parent_cfg: RunnableConfig | None = (
            {
                "configurable": {
                    "thread_id": row.thread_id,
                    "checkpoint_ns": row.checkpoint_ns,
                    "checkpoint_id": row.parent_checkpoint_id,
                }
            }
            if row.parent_checkpoint_id
            else None
        )
        # 按记录的序列化类型还原完整 checkpoint 与 metadata 对象。
        return CheckpointTuple(
            config=cfg,
            checkpoint=self.serde.loads_typed((row.checkpoint_type, row.checkpoint_blob)),
            metadata=self.serde.loads_typed((row.metadata_type, row.metadata_blob)),
            parent_config=parent_cfg,
            pending_writes=pending_writes,
        )

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        """按 thread_id(及可选 checkpoint_id)读取最新或指定的检查点快照."""
        configurable = config["configurable"]
        thread_id = str(configurable["thread_id"])
        checkpoint_ns = configurable.get("checkpoint_ns", "")
        checkpoint_id = get_checkpoint_id(config)

        with self.session_factory() as db:
            query = select(AgentCheckpoint).where(
                AgentCheckpoint.thread_id == thread_id,
                AgentCheckpoint.checkpoint_ns == checkpoint_ns,
            )
            # 指定 checkpoint_id 时精确读取，否则按 ID 倒序取该线程最新一条快照。
            if checkpoint_id:
                query = query.where(AgentCheckpoint.checkpoint_id == checkpoint_id)
            else:
                query = query.order_by(AgentCheckpoint.checkpoint_id.desc()).limit(1)
            row = db.scalar(query)
            return self._build_tuple(db, row) if row is not None else None

    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        """按倒序列出符合条件的检查点;先释放数据库连接再向调用方产出结果."""
        if limit is not None and limit <= 0:
            return

        # 先在短会话内查完并做 metadata 内存过滤，退出 with 归还连接后再 yield。
        results: list[CheckpointTuple] = []
        with self.session_factory() as db:
            query = _build_list_query(config, before, limit, bool(filter))
            for row in db.scalars(query).all():
                item = self._build_tuple(db, row)
                if filter and any(item.metadata.get(k) != v for k, v in filter.items()):
                    continue
                results.append(item)
                if limit is not None and len(results) >= limit:
                    break
        yield from results

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        """持久化本步检查点与元数据,并发命中同主键冲突时自动回滚重试更新."""
        del new_versions  # 完整快照已包含当前 channel_values，无需额外拆分 blobs 表。
        configurable = config["configurable"]
        thread_id = str(configurable["thread_id"])
        checkpoint_ns = configurable.get("checkpoint_ns", "")
        parent_checkpoint_id = configurable.get("checkpoint_id")
        checkpoint_id = checkpoint["id"]

        # 提前在事务外完成二进制序列化，缩短数据库事务持锁时间。
        checkpoint_type, checkpoint_blob = self.serde.dumps_typed(checkpoint)
        metadata_type, metadata_blob = self.serde.dumps_typed(
            get_serializable_checkpoint_metadata(config, metadata)
        )

        def _upsert(db: Session) -> None:
            # 同一主键已存在时原位覆盖，否则新增检查点行。
            existing = db.get(AgentCheckpoint, (thread_id, checkpoint_ns, checkpoint_id))
            if existing is not None:
                existing.parent_checkpoint_id = parent_checkpoint_id
                existing.checkpoint_type = checkpoint_type
                existing.checkpoint_blob = checkpoint_blob
                existing.metadata_type = metadata_type
                existing.metadata_blob = metadata_blob
            else:
                # 首次写入新检查点快照与元数据载荷。
                db.add(
                    AgentCheckpoint(
                        thread_id=thread_id,
                        checkpoint_ns=checkpoint_ns,
                        checkpoint_id=checkpoint_id,
                        parent_checkpoint_id=parent_checkpoint_id,
                        checkpoint_type=checkpoint_type,
                        checkpoint_blob=checkpoint_blob,
                        metadata_type=metadata_type,
                        metadata_blob=metadata_blob,
                    )
                )
            # 提交本步检查点快照，冲突时由外层 _run_with_integrity_retry 回滚重试。
            db.commit()

        # 交由冲突重试封装落库，并返回包含新 checkpoint_id 的下游配置。
        self._run_with_integrity_retry(_upsert)
        return {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_id": checkpoint_id,
            }
        }

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        """持久化节点中间写入(含 interrupt() 挂起载荷),并发同键冲突时按规则幂等重试."""
        configurable = config["configurable"]
        thread_id = str(configurable["thread_id"])
        checkpoint_ns = configurable.get("checkpoint_ns", "")
        checkpoint_id = configurable["checkpoint_id"]
        # 特殊通道（如 error/interrupt）按 WRITES_IDX_MAP 映射为负索引，与普通写入区分。
        serialized = [
            (WRITES_IDX_MAP.get(channel, idx), channel, *self.serde.dumps_typed(value))
            for idx, (channel, value) in enumerate(writes)
        ]

        def _upsert_writes(db: Session) -> None:
            for mapped_idx, channel, value_type, value_blob in serialized:
                key = (thread_id, checkpoint_ns, checkpoint_id, task_id, mapped_idx)
                existing = db.get(AgentCheckpointWrite, key)
                # 普通通道写入（idx >= 0）保留首次成功写入；特殊通道（idx < 0）允许覆写。
                if existing is not None and mapped_idx >= 0:
                    continue
                if existing is not None:
                    existing.channel = channel
                    existing.task_path = task_path
                    existing.value_type = value_type
                    existing.value_blob = value_blob
                else:
                    # 尚无记录时插入新的中间写入行，供故障恢复时重放。
                    db.add(
                        AgentCheckpointWrite(
                            thread_id=thread_id,
                            checkpoint_ns=checkpoint_ns,
                            checkpoint_id=checkpoint_id,
                            task_id=task_id,
                            idx=mapped_idx,
                            channel=channel,
                            task_path=task_path,
                            value_type=value_type,
                            value_blob=value_blob,
                        )
                    )
            # 整批中间写入同事务提交，确保 interrupt 载荷与状态一致。
            db.commit()

        self._run_with_integrity_retry(_upsert_writes)

    def delete_thread(self, thread_id: str) -> None:
        """清理指定线程的全部检查点与中间写入,释放数据库存储."""
        tid = str(thread_id)
        with self.session_factory() as db:
            try:
                # 先删中间写入明细再删主检查点表，同事务提交避免残留孤儿记录。
                db.execute(
                    delete(AgentCheckpointWrite).where(
                        AgentCheckpointWrite.thread_id == tid
                    )
                )
                db.execute(
                    delete(AgentCheckpoint).where(AgentCheckpoint.thread_id == tid)
                )
                db.commit()
            except Exception:
                db.rollback()
                raise
