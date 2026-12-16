from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Engine, create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from app.config import settings

# pool_pre_ping 在借出连接前探活，避免长空闲连接被 MySQL wait_timeout 断开后报错。
engine = create_engine(settings.DATABASE_URL, pool_pre_ping=True)

# 数据库session会话的连接工厂
SessionLocal = sessionmaker(bind=engine, autoflush=False)

# 未配置时不建查询引擎，让已有业务页面仍能启动。
query_engine = (
    create_engine(settings.QUERY_DATABASE_URL, pool_pre_ping=True)
    if settings.QUERY_DATABASE_URL
    else None
)
# pool_pre_ping 在借出连接时检查可用性，不代表 SQL 的执行超时。
QuerySessionLocal = sessionmaker(bind=query_engine, autoflush=False)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _upgrade_action_table(
    conn: Any,
    inspector: Any,
    table_name: str,
    run_idx_name: str,
    action_uq_name: str,
    is_mysql: bool,
) -> None:
    """为单张既有动作表按需补齐 run_id,action_key 列与索引,按列元组判重避免重复建索引."""
    if not inspector.has_table(table_name):
        return
    columns = {col["name"] for col in inspector.get_columns(table_name)}
    indexes = inspector.get_indexes(table_name)
    uniques = inspector.get_unique_constraints(table_name)
    indexed_cols = {tuple(idx["column_names"]) for idx in indexes}
    unique_cols = {tuple(uq["column_names"]) for uq in uniques} | {
        tuple(idx["column_names"]) for idx in indexes if idx.get("unique")
    }

    run_col_ddl, key_col_ddl = (
        ("INT NULL COMMENT '来源运行 ID'", "VARCHAR(128) NULL COMMENT '动作幂等键(同运行同动作唯一)'")
        if is_mysql
        else ("INTEGER", "VARCHAR(128)")
    )
    ddl_checks = (
        ("run_id" not in columns, f"ALTER TABLE {table_name} ADD COLUMN run_id {run_col_ddl}"),
        ("action_key" not in columns, f"ALTER TABLE {table_name} ADD COLUMN action_key {key_col_ddl}"),
        (("run_id",) not in indexed_cols, f"CREATE INDEX {run_idx_name} ON {table_name} (run_id)"),
        (("action_key",) not in unique_cols, f"CREATE UNIQUE INDEX {action_uq_name} ON {table_name} (action_key)"),
    )
    for missing, sql_stmt in ddl_checks:
        if missing:
            conn.execute(text(sql_stmt))


def ensure_action_idempotency_schema(
    target_engine: Engine,
    metadata: Any = None,
) -> None:
    """在多实例安全锁内完成缺失建表(可选)及既有动作表 run_id,action_key 列与唯一索引补齐."""
    is_mysql = target_engine.dialect.name == "mysql"
    targets = (
        ("diagnosis_reports", "idx_diagnosis_reports_run_id", "uq_diagnosis_reports_action_key"),
        ("alert_notifications", "idx_alert_notifications_run_id", "uq_alert_notifications_action_key"),
    )

    def _apply_ddl(conn: Any) -> None:
        if metadata is not None:
            metadata.create_all(bind=conn)
        inspector = inspect(conn)
        for table_name, run_idx_name, action_uq_name in targets:
            _upgrade_action_table(
                conn, inspector, table_name, run_idx_name, action_uq_name, is_mysql
            )

    if not is_mysql:
        with target_engine.begin() as conn:
            _apply_ddl(conn)
        return

    # 多 worker 同时冷启动时用 MySQL 命名锁串行化首次建表与补列 DDL，避免并发建表/补列冲突。
    lock_name = "ecom_schema_upgrade_bonus01"
    with target_engine.connect() as conn:
        acquired = conn.execute(
            text("SELECT GET_LOCK(:lock_name, 30)"), {"lock_name": lock_name}
        ).scalar()
        if acquired != 1:
            raise RuntimeError("等待数据库表结构升级锁超时")
        try:
            _apply_ddl(conn)
            conn.commit()
        finally:
            try:
                conn.execute(
                    text("SELECT RELEASE_LOCK(:lock_name)"), {"lock_name": lock_name}
                )
            except Exception:
                conn.invalidate()


class Base(DeclarativeBase):
    id: Mapped[int] = mapped_column(
        primary_key=True, autoincrement=True, comment="主键ID", sort_order=-1
    )
    create_time: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.now, comment="创建时间"
    )
    update_time: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.now, onupdate=datetime.now, comment="更新时间"
    )
