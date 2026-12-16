"""运行观测模型:记录每次对话运行,步骤明细与用户反馈."""

from decimal import Decimal

from sqlalchemy import ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class AgentRun(Base):
    """一次对话分析的运行总览记录."""

    __tablename__ = "agent_runs"
    __table_args__ = {"comment": "Agent 运行记录表"}

    # 与 LangGraph 检查点的线程 ID 一一对应，高风险任务确认后据此找到同一条运行记录。
    thread_id: Mapped[str] = mapped_column(
        String(64), nullable=False, unique=True, comment="LangGraph 线程 ID"
    )
    question: Mapped[str] = mapped_column(
        String(1000), nullable=False, comment="用户原始问题"
    )
    # 非空外键绑定提问用户，历史列表和详情查询都按该字段做本人隔离。
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id"), nullable=False, index=True, comment="提问用户 ID"
    )
    # 早期节点就报错时还来不及判定路由，因此允许为空，看板统计时会归入「未判定」。
    route: Mapped[str | None] = mapped_column(
        String(30),
        nullable=True,
        comment="查询方式:sql / semantic_product / semantic_review / clarify",
    )
    # 状态按 running -> awaiting_confirm -> confirming -> success / cancelled / error 流转。
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="running",
        comment="运行状态:running / awaiting_confirm / confirming / success / cancelled / error",
    )
    # 只统计程序实际执行时间，不计入用户看到确认卡片后的等待思考时间。
    elapsed_ms: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="Agent 执行总耗时(毫秒,不含人工等待时间)"
    )
    error_message: Mapped[str | None] = mapped_column(
        String(500), nullable=True, comment="用户可见的失败提示"
    )
    answer_preview: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="回答摘要(前 500 字)"
    )


class AgentRunStep(Base):
    """一次运行中的单个执行步骤明细."""

    __tablename__ = "agent_run_steps"
    __table_args__ = (
        # 联合唯一约束配合父表行锁，防止并发追加步骤时出现相同步序。
        UniqueConstraint("run_id", "step_order", name="uq_run_step_order"),
        {"comment": "Agent 运行步骤明细表"},
    )

    run_id: Mapped[int] = mapped_column(
        ForeignKey("agent_runs.id"), nullable=False, index=True, comment="所属运行 ID"
    )
    step_order: Mapped[int] = mapped_column(
        Integer, nullable=False, comment="步骤序号,从 1 开始递增"
    )
    step_name: Mapped[str] = mapped_column(
        String(50), nullable=False, comment="节点或阶段名,如 structured_query / answering"
    )
    summary: Mapped[str] = mapped_column(
        String(500), nullable=False, comment="步骤摘要说明"
    )
    # 用 1/0 标记单步成败，前端详情抽屉据此渲染成功或失败标签。
    success: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, comment="执行结果:1成功 0失败"
    )
    # 挂起等待类标记步骤（如 confirm_gate 暂停）没有实际计算耗时，因此允许为空。
    elapsed_ms: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="本步耗时(毫秒)"
    )
    # 存 SQL 语句、动作结果等扩展 JSON，方便历史抽屉展开核对。
    detail: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="可选结构化明细 JSON(如 SQL 或动作结果)"
    )


class AgentFeedback(Base):
    """用户对单次运行回答的有用 / 没用反馈."""

    __tablename__ = "agent_feedbacks"
    __table_args__ = (
        # 联合唯一约束保证同一用户对同一条运行记录最多只存一条评价，重复提交走更新。
        UniqueConstraint("run_id", "user_id", name="uq_feedback_run_user"),
        {"comment": "Agent 回答反馈表"},
    )

    run_id: Mapped[int] = mapped_column(
        ForeignKey("agent_runs.id"), nullable=False, index=True, comment="关联运行 ID"
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id"), nullable=False, comment="反馈用户 ID"
    )
    # 1 表示有用、-1 表示没用，接口层和业务层都会校验取值范围。
    rating: Mapped[int] = mapped_column(
        Integer, nullable=False, comment="反馈评分:1有用 / -1没用"
    )
    comment: Mapped[str | None] = mapped_column(
        String(500), nullable=True, comment="可选备注说明"
    )


class AgentRunUsage(Base):
    """单次模型调用的 Token 用量与估算成本明细."""

    __tablename__ = "agent_run_usages"
    __table_args__ = (
        # 与增量建表脚本保持一致，加速近 N 天 Token 消耗趋势查询的时间范围筛选。
        Index("idx_agent_run_usages_create_time", "create_time"),
        {"comment": "Agent 模型调用 Token 与成本明细表"},
    )

    # 允许为空以兼容离线索引构建或视觉描述任务；对话运行均关联到对应 agent_runs.id。
    run_id: Mapped[int | None] = mapped_column(
        ForeignKey("agent_runs.id"), nullable=True, index=True, comment="关联运行 ID"
    )
    step_name: Mapped[str] = mapped_column(
        String(50), nullable=False, default="", comment="触发调用的节点或阶段名"
    )
    call_type: Mapped[str] = mapped_column(
        String(20), nullable=False, comment="调用类别:llm / embedding / rerank / vision"
    )
    model_name: Mapped[str] = mapped_column(
        String(100), nullable=False, default="", comment="实际请求的模型名称"
    )
    prompt_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, comment="输入 Token 数"
    )
    completion_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, comment="输出 Token 数"
    )
    total_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, comment="总 Token 数"
    )
    estimated_cost: Mapped[Decimal] = mapped_column(
        Numeric(12, 6), nullable=False, default=Decimal("0.000000"), comment="估算费用(元)"
    )
    # 1 表示上游返回了真实 usage，0 表示接口未返回用量而降级记 0。
    usage_available: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, comment="用量可用标记:1真实返回 0缺失降级"
    )
