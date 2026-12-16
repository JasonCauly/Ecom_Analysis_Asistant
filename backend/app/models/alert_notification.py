"""站内预警通知表模型:只写本地记录,不对接外部短信或邮件."""

from sqlalchemy import ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class AlertNotification(Base):
    """站内预警通知记录."""

    __tablename__ = "alert_notifications"
    __table_args__ = (
        # 幂等键唯一约束：允许历史数据为 NULL，有值时防止崩溃重放写出双份预警。
        UniqueConstraint("action_key", name="uq_alert_notifications_action_key"),
        {"comment": "预警通知表"},
    )

    title: Mapped[str] = mapped_column(String(100), nullable=False, comment="预警标题")
    content: Mapped[str] = mapped_column(Text, nullable=False, comment="预警内容")
    level: Mapped[str] = mapped_column(
        String(20), nullable=False, default="warning", comment="预警等级 warning/critical"
    )
    product_id: Mapped[int | None] = mapped_column(
        ForeignKey("products.id"), nullable=True, comment="关联商品 ID"
    )
    is_read: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, comment="已读状态:0未读 1已读"
    )
    created_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"), nullable=True, comment="触发用户 ID"
    )
    run_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, index=True, comment="来源运行 ID"
    )
    action_key: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="动作幂等键(同运行同动作唯一)"
    )
