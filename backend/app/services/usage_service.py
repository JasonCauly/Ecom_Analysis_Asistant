"""模型调用 Token 采集,成本估算与数据库聚合服务."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from threading import Lock
from typing import Any, TypedDict

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.models.run import AgentRun, AgentRunUsage

_ONE_MILLION = Decimal("1000000")
_COST_QUANT = Decimal("0.000001")
_STEP_NAME_MAX_LEN = 50
_CALL_TYPE_MAX_LEN = 20
_MODEL_NAME_MAX_LEN = 100


class UsageRecord(TypedDict):
    """单次模型调用的结构化用量与估算费用记录."""

    step_name: str  # 触发本次调用的图节点或阶段名，如 structured_query / answering
    call_type: str  # 调用类别：llm / embedding / rerank / vision
    model_name: str  # 实际请求的模型名称
    prompt_tokens: int  # 输入 Token 数（上游未返回时记 0）
    completion_tokens: int  # 输出 Token 数（向量与重排固定为 0）
    total_tokens: int  # 总 Token 数
    estimated_cost: str  # 估算费用（元，6 位十进制文本，便于跨 MCP JSON 传输）
    usage_available: int  # 1 表示上游返回了真实 usage，0 表示上游未返回降级记 0


class UsageCollector:
    """线程安全的单次运行用量收集器,可在 LangGraph 节点后台线程与主线程间安全汇总."""

    def __init__(self, target: list[UsageRecord] | None = None) -> None:
        self._lock = Lock()
        self._items: list[UsageRecord] = target if target is not None else []

    def append(self, record: UsageRecord) -> None:
        """线程安全地追加一条模型调用记录."""
        with self._lock:
            self._items.append(record)

    def drain(self) -> list[UsageRecord]:
        """原子取出并清空当前已收集的全部记录."""
        with self._lock:
            items = list(self._items)
            self._items.clear()
            return items


_usage_collector: ContextVar[UsageCollector | None] = ContextVar("usage_collector", default=None)
_current_step: ContextVar[str] = ContextVar("usage_step", default="")


@contextmanager
def bind_collector(collector: UsageCollector, step_name: str = "") -> Iterator[UsageCollector]:
    """在单次同步推进作用域内绑定共享收集器与阶段名,退出时自动恢复原上下文."""
    # 用 ContextVar 在当前线程/协程内隐式传递收集器，避免把 collector 参数透传给每层服务函数。
    col_token = _usage_collector.set(collector)
    step_token = _current_step.set(step_name)
    try:
        yield collector
    finally:
        # 无论是否抛异常都必须按 token 复位，避免污染复用线程池中的下一次请求。
        _usage_collector.reset(col_token)
        _current_step.reset(step_token)


@contextmanager
def collect_usages(step_name: str = "") -> Iterator[list[UsageRecord]]:
    """开启临时用量收集作用域,实时向返回列表追加记录并在退出时恢复外层上下文."""
    bucket: list[UsageRecord] = []
    with bind_collector(UsageCollector(bucket), step_name):
        yield bucket


def _non_negative_int(value: Any) -> int | None:
    """将非布尔非负整数规范为 int,非法值返回 None."""
    return value if type(value) is int and value >= 0 else None


def _read_field(usage: Any, name: str) -> Any:
    """兼容 dict 与 OpenAI SDK 对象读取用量字段."""
    return usage.get(name) if isinstance(usage, dict) else getattr(usage, name, None)


def extract_usage_counts(usage: Any) -> tuple[int, int, int, bool]:
    """统一提取 (prompt_tokens, completion_tokens, total_tokens, usage_available)."""
    if usage is None:
        return 0, 0, 0, False

    prompt = _non_negative_int(_read_field(usage, "prompt_tokens"))
    completion = _non_negative_int(_read_field(usage, "completion_tokens"))
    total = _non_negative_int(_read_field(usage, "total_tokens"))
    if prompt is None and completion is None and total is None:
        return 0, 0, 0, False
    # 部分重排或向量接口仅返回 total_tokens，此时按纯输入计入 prompt_tokens。
    if prompt is None and completion is None and total is not None:
        return total, 0, total, True

    prompt_val = prompt or 0
    completion_val = completion or 0
    total_val = total if total is not None else prompt_val + completion_val
    return prompt_val, completion_val, total_val, True


def estimate_cost(call_type: str, prompt_tokens: int, completion_tokens: int) -> Decimal:
    """按配置单价(元 / 百万 tokens)计算单次调用的十进制估算费用."""
    # 按调用类别映射输入/输出单价；向量与重排仅按输入计费，输出单价固定为 0。
    price_map = {
        "embedding": (settings.EMBEDDING_PRICE_PER_1M, 0.0),
        "rerank": (settings.RERANK_PRICE_PER_1M, 0.0),
        "vision": (settings.VISION_INPUT_PRICE_PER_1M, settings.VISION_OUTPUT_PRICE_PER_1M),
    }
    in_price, out_price = price_map.get(
        call_type, (settings.LLM_INPUT_PRICE_PER_1M, settings.LLM_OUTPUT_PRICE_PER_1M)
    )
    # 全程用 Decimal 做十进制运算并四舍五入到 6 位小数，避免二进制浮点累计误差。
    in_rate = Decimal(str(max(0.0, in_price)))
    out_rate = Decimal(str(max(0.0, out_price)))
    raw = (Decimal(prompt_tokens) * in_rate + Decimal(completion_tokens) * out_rate) / _ONE_MILLION
    return raw.quantize(_COST_QUANT, rounding=ROUND_HALF_UP)


def record_usage(
    *, call_type: str, model_name: str, usage: Any = None, step_name: str | None = None
) -> UsageRecord:
    """标准化单次模型调用的 Token 与费用;若存在活跃收集作用域则自动入队."""
    # 统一归一化上游 usage，未返回时记 usage_available=0 且费用为 0。
    prompt, completion, total, available = extract_usage_counts(usage)
    cost = estimate_cost(call_type, prompt, completion) if available else Decimal("0.000000")
    record: UsageRecord = {
        "step_name": step_name if step_name is not None else _current_step.get(),
        "call_type": call_type,
        "model_name": model_name,
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
        "estimated_cost": str(cost),
        "usage_available": int(available),
    }
    # 仅在已绑定收集器时追加记录，单独调用脚本或单测未绑定时保持无副作用。
    collector = _usage_collector.get()
    if collector is not None:
        collector.append(record)
    return record


def _coerce_usage_record(item: dict[str, Any], fallback_step: str) -> UsageRecord:
    """将跨 MCP 传回的字典规范为 UsageRecord,缺省字段补零."""
    return {
        "step_name": str(item.get("step_name") or fallback_step),
        "call_type": str(item.get("call_type") or "llm"),
        "model_name": str(item.get("model_name") or ""),
        "prompt_tokens": int(item.get("prompt_tokens") or 0),
        "completion_tokens": int(item.get("completion_tokens") or 0),
        "total_tokens": int(item.get("total_tokens") or 0),
        "estimated_cost": str(item.get("estimated_cost") or "0.000000"),
        "usage_available": int(bool(item.get("usage_available"))),
    }


def extend_usages(records: list[dict[str, Any]], *, step_name: str | None = None) -> None:
    """将 MCP 子进程回传的用量记录并入主进程当前作用域,并补齐归属步骤名."""
    collector = _usage_collector.get()
    if collector is None or not records:
        return
    fallback_step = step_name if step_name is not None else _current_step.get()
    for item in records:
        if isinstance(item, dict):
            collector.append(_coerce_usage_record(item, fallback_step))


def _cost_float(value: Any) -> float:
    """将数据库 Decimal 成本统一转为 6 位小数浮点,便于 JSON 响应与前端展示."""
    if value is None:
        return 0.0
    return float(Decimal(str(value)).quantize(_COST_QUANT, rounding=ROUND_HALF_UP))


def _to_orm_usage(run_id: int | None, item: UsageRecord) -> AgentRunUsage:
    """将单条 UsageRecord 转为可入库的 AgentRunUsage ORM 对象."""
    # 入库前统一按列宽截断文本字段并钳制非负 Token，防止超长模型名或脏数据导致写库失败。
    return AgentRunUsage(
        run_id=run_id,
        step_name=item["step_name"][:_STEP_NAME_MAX_LEN],
        call_type=item["call_type"][:_CALL_TYPE_MAX_LEN],
        model_name=item["model_name"][:_MODEL_NAME_MAX_LEN],
        prompt_tokens=max(0, int(item["prompt_tokens"])),
        completion_tokens=max(0, int(item["completion_tokens"])),
        total_tokens=max(0, int(item["total_tokens"])),
        estimated_cost=Decimal(item["estimated_cost"]),
        usage_available=int(bool(item["usage_available"])),
    )


def add_usages(db: Session, run_id: int | None, records: list[UsageRecord]) -> int:
    """批量写入单次运行的模型调用 Token 与估算成本明细."""
    if not records:
        return 0
    rows = [_to_orm_usage(run_id, item) for item in records]
    try:
        db.add_all(rows)
        db.commit()
        return len(rows)
    except Exception:
        db.rollback()
        raise


def summarize_runs(db: Session, run_ids: list[int]) -> dict[int, dict[str, Any]]:
    """按运行 ID 批量聚合 Token 与估算成本,供运行历史分页列表一次查询回填."""
    if not run_ids:
        return {}
    # 按 run_id 一次 GROUP BY 批量汇总当前页记录，避免列表页产生 N+1 查询。
    rows = db.execute(
        select(
            AgentRunUsage.run_id, func.count(AgentRunUsage.id),
            func.sum(AgentRunUsage.prompt_tokens), func.sum(AgentRunUsage.completion_tokens),
            func.sum(AgentRunUsage.total_tokens), func.sum(AgentRunUsage.estimated_cost),
            func.sum(1 - AgentRunUsage.usage_available),
        )
        .where(AgentRunUsage.run_id.in_(run_ids))
        .group_by(AgentRunUsage.run_id)
    ).all()
    # 转为 {run_id: summary} 字典，方便调用方按 O(1) 回填到每条运行记录上。
    return {
        int(run_id): {
            "model_calls": int(calls or 0),
            "prompt_tokens": int(prompt or 0),
            "completion_tokens": int(completion or 0),
            "total_tokens": int(total or 0),
            "estimated_cost": _cost_float(cost),
            "missing_usage_calls": int(missing or 0),
        }
        for run_id, calls, prompt, completion, total, cost, missing in rows
        if run_id is not None
    }


def list_run_usages(db: Session, run_id: int) -> list[dict[str, Any]]:
    """按主键升序查询单次运行的全部模型调用明细,供历史详情抽屉展示."""
    # 按自增主键升序保留调用先后顺序，便于在抽屉中对照各阶段步骤逐条核对。
    rows = db.scalars(
        select(AgentRunUsage).where(AgentRunUsage.run_id == run_id).order_by(AgentRunUsage.id.asc())
    ).all()
    return [
        {
            "id": r.id, "step_name": r.step_name, "call_type": r.call_type, "model_name": r.model_name,
            "prompt_tokens": r.prompt_tokens, "completion_tokens": r.completion_tokens,
            "total_tokens": r.total_tokens, "estimated_cost": _cost_float(r.estimated_cost),
            "usage_available": bool(r.usage_available),
        }
        for r in rows
    ]


def _query_model_cost_stats(db: Session, owner_filters: list[Any]) -> list[dict[str, Any]]:
    """按模型名与调用类别汇总看板调用次数,Token 与估算费用."""
    # 通过 JOIN agent_runs 继承权限过滤条件，并按总 Token 降序突出最耗成本的模型。
    rows = db.execute(
        select(
            AgentRunUsage.model_name, AgentRunUsage.call_type, func.count(AgentRunUsage.id),
            func.sum(AgentRunUsage.prompt_tokens), func.sum(AgentRunUsage.completion_tokens),
            func.sum(AgentRunUsage.total_tokens), func.sum(AgentRunUsage.estimated_cost),
        )
        .join(AgentRun, AgentRunUsage.run_id == AgentRun.id)
        .where(*owner_filters)
        .group_by(AgentRunUsage.model_name, AgentRunUsage.call_type)
        .order_by(func.sum(AgentRunUsage.total_tokens).desc())
    ).all()
    # 整理为看板表格直接消费的结构，空模型名统一回退为「未标注模型」。
    return [
        {
            "model_name": model_name or "未标注模型", "call_type": call_type,
            "calls": int(call_cnt or 0), "prompt_tokens": int(p_tok or 0),
            "completion_tokens": int(c_tok or 0), "total_tokens": int(t_tok or 0),
            "estimated_cost": _cost_float(cost),
        }
        for model_name, call_type, call_cnt, p_tok, c_tok, t_tok, cost in rows
    ]


def _query_token_trend(
    db: Session,
    owner_filters: list[Any],
    start_day: date,
    start_dt: datetime,
    end_dt: datetime,
    trend_days: int,
) -> list[dict[str, Any]]:
    """按自然日统计近 N 天 Token 消耗与估算成本,缺失日期补零."""
    day_col = func.date(AgentRunUsage.create_time)
    # 用 JOIN agent_runs 复用运行表的用户归属过滤条件，保证普通用户看不到他人消耗。
    rows = db.execute(
        select(
            day_col.label("day"),
            func.sum(AgentRunUsage.total_tokens),
            func.sum(AgentRunUsage.estimated_cost),
        )
        .join(AgentRun, AgentRunUsage.run_id == AgentRun.id)
        # 采用左闭右开时间区间 [start_dt, end_dt)，避免跨日边界毫秒漏算或重复统计。
        .where(
            AgentRunUsage.create_time >= start_dt,
            AgentRunUsage.create_time < end_dt,
            *owner_filters,
        )
        .group_by(day_col)
    ).all()
    # 按连续自然日补零对齐，确保前端柱状图 X 轴始终完整展示近 N 天。
    by_day = {str(day): (int(tok or 0), _cost_float(cost)) for day, tok, cost in rows}
    trend: list[dict[str, Any]] = []
    for offset in range(trend_days):
        day_str = (start_day + timedelta(days=offset)).isoformat()
        tok, cost = by_day.get(day_str, (0, 0.0))
        trend.append({"date": day_str, "total_tokens": tok, "estimated_cost": cost})
    return trend


def get_usage_stats(
    db: Session,
    *,
    owner_filters: list[Any],
    start_day: date,
    start_dt: datetime,
    end_dt: datetime,
    trend_days: int,
) -> dict[str, Any]:
    """按权限过滤口径汇总看板 Token/成本总览,按模型分布与近 N 天消耗趋势."""
    # 单次平均 Token 分母仅统计至少有 1 条真实 usage_available=1 记录的运行。
    available_run = case((AgentRunUsage.usage_available == 1, AgentRunUsage.run_id))
    totals = db.execute(
        select(
            func.count(AgentRunUsage.id), func.count(func.distinct(available_run)),
            func.sum(AgentRunUsage.prompt_tokens), func.sum(AgentRunUsage.completion_tokens),
            func.sum(AgentRunUsage.total_tokens), func.sum(AgentRunUsage.estimated_cost),
            func.sum(1 - AgentRunUsage.usage_available),
        )
        .join(AgentRun, AgentRunUsage.run_id == AgentRun.id)
        .where(*owner_filters)
    ).one()
    # 将聚合标量与分模型表格、近 N 天趋势合并输出给 run_service.get_stats()。
    calls, tracked_runs, prompt, completion, total_tok, total_cost, missing = totals
    total_tokens = int(total_tok or 0)
    tracked_count = int(tracked_runs or 0)
    return {
        "cards": {
            "model_calls": int(calls or 0),
            "prompt_tokens": int(prompt or 0),
            "completion_tokens": int(completion or 0),
            "total_tokens": total_tokens,
            "total_cost": _cost_float(total_cost),
            # 没有任何有效 usage 运行时返回 None，前端渲染为 "-" 而非误导性的 0。
            "avg_tokens_per_run": int(round(total_tokens / tracked_count)) if tracked_count else None,
            "missing_usage_calls": int(missing or 0),
        },
        "model_cost_stats": _query_model_cost_stats(db, owner_filters),
        "token_trend": _query_token_trend(db, owner_filters, start_day, start_dt, end_dt, trend_days),
    }
