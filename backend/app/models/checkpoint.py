"""LangGraph 检查点持久化 ORM 模型:使用两张标准表兼容 MySQL 与 SQLite 离线单测."""

from sqlalchemy import Integer, LargeBinary, String
from sqlalchemy.dialects.mysql import LONGBLOB
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

# MySQL 侧使用 LONGBLOB（最大 4GB）避免默认 BLOB 64KB 上限截断状态，SQLite 仍使用 BLOB。
CheckpointBlob = LargeBinary().with_variant(LONGBLOB, "mysql")


class AgentCheckpoint(Base):
    """保存 LangGraph 各步状态快照(复合主键,不继承单自增主键)."""

    __tablename__ = "agent_checkpoints"
    __table_args__ = {"comment": "LangGraph 检查点主表"}

    # 覆盖 Base 的自增 id，使用 LangGraph 标准的复合主键定位线程快照。
    id = None  # type: ignore[assignment]

    thread_id: Mapped[str] = mapped_column(
        String(64), primary_key=True, comment="LangGraph 线程 ID"
    )
    checkpoint_ns: Mapped[str] = mapped_column(
        String(128), primary_key=True, default="", comment="子图命名空间,主图为空串"
    )
    checkpoint_id: Mapped[str] = mapped_column(
        String(64), primary_key=True, comment="单调递增检查点 ID"
    )
    parent_checkpoint_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="父检查点 ID"
    )
    checkpoint_type: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="检查点序列化类型标识"
    )
    checkpoint_blob: Mapped[bytes] = mapped_column(
        CheckpointBlob, nullable=False, comment="序列化后的完整检查点字节流"
    )
    metadata_type: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="元数据序列化类型标识"
    )
    metadata_blob: Mapped[bytes] = mapped_column(
        CheckpointBlob, nullable=False, comment="序列化后的检查点元数据字节流"
    )


class AgentCheckpointWrite(Base):
    """保存 LangGraph 节点中间写入与 interrupt() 挂起记录."""

    __tablename__ = "agent_checkpoint_writes"
    __table_args__ = {"comment": "LangGraph 检查点中间写入表"}

    id = None  # type: ignore[assignment]

    thread_id: Mapped[str] = mapped_column(
        String(64), primary_key=True, comment="LangGraph 线程 ID"
    )
    checkpoint_ns: Mapped[str] = mapped_column(
        String(128), primary_key=True, default="", comment="子图命名空间"
    )
    checkpoint_id: Mapped[str] = mapped_column(
        String(64), primary_key=True, comment="关联检查点 ID"
    )
    task_id: Mapped[str] = mapped_column(
        String(64), primary_key=True, comment="LangGraph 任务 ID"
    )
    idx: Mapped[int] = mapped_column(
        Integer, primary_key=True, comment="写入序号(特殊通道如 __interrupt__ 为负数)"
    )
    channel: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="写入目标通道名"
    )
    task_path: Mapped[str] = mapped_column(
        String(255), nullable=False, default="", comment="任务路径,用于确定性回放排序"
    )
    value_type: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="值序列化类型标识"
    )
    value_blob: Mapped[bytes] = mapped_column(
        CheckpointBlob, nullable=False, comment="序列化后的写入值字节流"
    )
