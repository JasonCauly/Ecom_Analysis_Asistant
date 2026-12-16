"""诊断报告表模型:保存分析生成的建议性诊断报告,不改动交易数据."""

from sqlalchemy import ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class DiagnosisReport(Base):
    """诊断报告记录."""

    __tablename__ = "diagnosis_reports"
    __table_args__ = (
        # 幂等键唯一约束：允许历史数据为 NULL，有值时防止崩溃重放写出双份报告。
        UniqueConstraint("action_key", name="uq_diagnosis_reports_action_key"),
        {"comment": "诊断报告表"},
    )

    question: Mapped[str] = mapped_column(
        String(1000), nullable=False, comment="用户问题"
    )
    summary: Mapped[str] = mapped_column(Text, nullable=False, comment="诊断摘要")
    route: Mapped[str | None] = mapped_column(String(20), comment="查询方式")
    risk_level: Mapped[str] = mapped_column(
        String(20), nullable=False, default="low", comment="风险等级 low/high"
    )
    evidence_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, comment="评价证据条数"
    )
    product_id: Mapped[int | None] = mapped_column(
        ForeignKey("products.id"), nullable=True, comment="关联商品 ID"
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
