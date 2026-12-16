from typing import Any, Literal, TypedDict

from app.schemas.chat import ChatMessage

AnalysisAction = Literal["sql", "semantic_product", "semantic_review", "clarify"]


class QueryResult(TypedDict):
    """供调用方展示的表格数据."""

    sql: str
    columns: list[str]
    rows: list[dict[str, Any]]
    truncated: bool


class AgentState(TypedDict, total=False):
    """声明一轮查询与动作决策中由各节点逐步补齐的状态字典."""

    # 进入图之前提供；user_id 用于归属校验，thread_id 与 run_id 用于生成动作幂等键和追溯运行记录。
    question: str
    history: list[ChatMessage]
    user_id: int
    thread_id: str
    run_id: int | None

    # 问题理解节点写入动作；需要查询时还会更新 question。
    action: AnalysisAction
    needs_review_supplement: bool
    sql_question: str
    supplement_question: str

    # 查询节点写入，结果整理节点读取。
    sql: str
    rows: list[dict[str, Any]]
    truncated: bool

    sql_reviews: list[dict[str, Any]]
    target_product_ids: list[int]
    semantic_rows: list[dict[str, Any]]

    # 按评价 ID 去重、带来源标记的评价证据列表。
    evidence: list[dict[str, Any]]

    # 结果整理节点写入，调用方读取。
    result: QueryResult

    # 澄清时保存补充提示，查询结束时保存结果摘要。
    summary: str

    # 报告决策阶段写入：动作计划、人工确认结果、实际执行记录与阶段提示。
    plan: dict[str, Any]
    human_approved: bool
    actions_executed: list[dict[str, Any]]
    status_message: str
