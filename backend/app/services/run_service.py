"""运行观测服务:负责运行追踪写入,本人历史查询,用户反馈与看板统计."""

import json
from datetime import date, datetime, time as dt_time, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.common.exceptions import BusinessException
from app.common.response import PageResponse
from app.models.run import AgentFeedback, AgentRun, AgentRunStep
from app.services import usage_service

# 业务字段入库截断上限；answer_preview 列为 Text，截 500 字仅保留摘要预览。
QUESTION_MAX_LEN = 1000
STEP_NAME_MAX_LEN = 50
SUMMARY_MAX_LEN = 500
ANSWER_PREVIEW_MAX_LEN = 500
ERROR_MESSAGE_MAX_LEN = 500
COMMENT_MAX_LEN = 500
STEP_STATS_LIMIT = 8

# 与分析图 action 枚举对齐，将路由键值映射为中文分桶名称。
ROUTE_LABELS = {
    "sql": "SQL 查询",
    "semantic_product": "商品语义检索",
    "semantic_review": "评价语义检索",
    "clarify": "问题澄清",
}


def create_run(
    db: Session,
    *,
    thread_id: str,
    question: str,
    user_id: int,
) -> AgentRun:
    """创建一条状态为 running 的运行总览记录."""
    # 入库前按表字段上限截断问题文本，初始状态固定为 running。
    run = AgentRun(
        thread_id=thread_id,
        question=question[:QUESTION_MAX_LEN],
        user_id=user_id,
        status="running",
    )
    # 写入后立即 refresh 拿到数据库生成的自增 id 与默认时间戳。
    try:
        db.add(run)
        db.commit()
        db.refresh(run)
        return run
    except Exception:
        db.rollback()
        raise


def add_step(
    db: Session,
    run_id: int,
    *,
    step_name: str,
    summary: str,
    success: bool = True,
    elapsed_ms: int | None = None,
    detail: dict[str, Any] | None = None,
) -> AgentRunStep:
    """锁住所属运行行并以当前读获取最新步序后追加步骤,防止并发写步序冲突."""
    try:
        # 新步骤尚未插入子表，先锁父表 agent_runs 对应行串行化同一 run_id 的步骤写入。
        owner_run_id = db.scalar(
            select(AgentRun.id).where(AgentRun.id == run_id).with_for_update()
        )
        if owner_run_id is None:
            raise BusinessException("运行记录不存在", code=404)

        # MySQL 默认可重复读下须用锁定读读取最新已提交步序，避免读到旧快照。
        last_order = (
            db.scalar(
                select(AgentRunStep.step_order)
                .where(AgentRunStep.run_id == run_id)
                .order_by(AgentRunStep.step_order.desc())
                .limit(1)
                .with_for_update()
            )
            or 0
        )
        # 截断超长摘要并序列化结构化 detail，在同一行锁事务内落库。
        step = AgentRunStep(
            run_id=run_id,
            step_order=last_order + 1,
            step_name=step_name[:STEP_NAME_MAX_LEN],
            summary=(summary or "")[:SUMMARY_MAX_LEN],
            success=1 if success else 0,
            elapsed_ms=elapsed_ms,
            detail=json.dumps(detail, ensure_ascii=False, default=str) if detail else None,
        )
        # 提交步骤并刷新自增主键，异常时整条回滚释放行锁。
        db.add(step)
        db.commit()
        db.refresh(step)
        return step
    except Exception:
        db.rollback()
        raise


def finish_run(
    db: Session,
    run_id: int,
    *,
    status: str | None = None,
    expected_status: str | None = None,
    expected_update_time: datetime | None = None,
    elapsed_ms: int | None = None,
    add_elapsed_ms: int | None = None,
    route: str | None = None,
    error_message: str | None = None,
    answer_preview: str | None = None,
) -> AgentRun:
    """按需更新运行状态,路由,耗时或回答预览;传 status=None 时仅回填字段不改状态."""
    try:
        # 加行锁确保流式收尾回填与确认恢复更新状态不会互相覆盖。
        run = db.scalar(
            select(AgentRun).where(AgentRun.id == run_id).with_for_update()
        )
        if run is None:
            raise BusinessException("运行记录不存在", code=404)

        # 指定抢占时间围栏且不匹配时，说明锁已被更新的恢复者接管，直接保持现状不覆写。
        if (
            expected_update_time is not None
            and run.update_time != expected_update_time
        ):
            return run

        # 仅回填耗时/摘要且运行正处于 confirming 锁期间时，显式保持 update_time 不变以保护锁租期围栏。
        preserve_confirm_lock_time = status is None and run.status == "confirming"
        preserved_update_time = run.update_time

        # 指定前态条件（如仅允许 running -> awaiting_confirm）且不匹配时，保留已有终态不倒退。
        if status is not None and (
            expected_status is None or run.status == expected_status
        ):
            run.status = status
        # 挂起后的流式回答与确认恢复均以增量累加机器耗时，不计入人工等待时间。
        if add_elapsed_ms is not None:
            run.elapsed_ms = (run.elapsed_ms or 0) + add_elapsed_ms
        elif elapsed_ms is not None:
            run.elapsed_ms = elapsed_ms
        # 按调用方实际传入的非空字段增量回填，避免覆盖此前已写入的字段。
        if route is not None:
            run.route = route
        if error_message is not None:
            run.error_message = error_message[:ERROR_MESSAGE_MAX_LEN]
        if answer_preview is not None:
            run.answer_preview = answer_preview[:ANSWER_PREVIEW_MAX_LEN]

        if preserve_confirm_lock_time and preserved_update_time is not None:
            # 显式写回原 update_time，抑制 SQLAlchemy onupdate 与 MySQL ON UPDATE CURRENT_TIMESTAMP。
            db.flush()
            db.execute(
                update(AgentRun)
                .where(AgentRun.id == run.id)
                .values(update_time=preserved_update_time)
            )

        db.commit()
        db.refresh(run)
        return run
    except Exception:
        db.rollback()
        raise


def find_run_by_thread(db: Session, thread_id: str) -> AgentRun | None:
    """按 LangGraph 线程 ID 查找对应的运行总览记录."""
    return db.scalar(select(AgentRun).where(AgentRun.thread_id == thread_id))


def list_runs(
    db: Session,
    user_id: int,
    page: int = 1,
    page_size: int = 10,
) -> PageResponse:
    """分页查询当前登录用户本人的运行历史列表."""
    # 强制按当前用户归属过滤，先查分页列表再一次批量聚合本页 Token 与估算费用。
    owner_filter = AgentRun.user_id == user_id
    total = db.scalar(select(func.count(AgentRun.id)).where(owner_filter)) or 0
    rows = db.scalars(
        select(AgentRun)
        .where(owner_filter)
        .order_by(AgentRun.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    # 一次批量聚合当前页所有运行的 Token 与估算费用，避免列表页 N+1 查询。
    usage_map = usage_service.summarize_runs(db, [row.id for row in rows])
    return PageResponse(
        list=[_run_brief(row, usage_map.get(row.id)) for row in rows],
        total=total,
    )


def search_runs(
    db: Session,
    user_id: int,
    keyword: str = "",
    limit: int = 5,
) -> list[dict[str, Any]]:
    """按调用方传入的用户 ID 筛选最近的运行记录,可选按问题关键词字面过滤."""
    safe_limit = max(1, min(limit, 20))
    query = select(AgentRun).where(AgentRun.user_id == user_id)
    cleaned_keyword = keyword.strip()
    if cleaned_keyword:
        # autoescape=True 将 % 和 _ 视为普通字符，防止通配符放宽筛选范围。
        query = query.where(
            AgentRun.question.contains(cleaned_keyword, autoescape=True)
        )
    rows = db.scalars(query.order_by(AgentRun.id.desc()).limit(safe_limit)).all()
    return [_run_brief(row) for row in rows]


def get_run_detail(db: Session, run_id: int, user_id: int) -> dict[str, Any]:
    """查询本人单次运行的完整步骤明细与反馈;不存在或非本人统一返回 404."""
    # 合并过滤主键与归属用户，避免按顺序枚举他人 run_id。
    run = db.scalar(
        select(AgentRun).where(AgentRun.id == run_id, AgentRun.user_id == user_id)
    )
    if run is None:
        raise BusinessException("运行记录不存在或无权访问", code=404)

    # 依次查询执行步骤时间线、本人反馈以及模型调用 Token 明细。
    steps = db.scalars(
        select(AgentRunStep)
        .where(AgentRunStep.run_id == run_id)
        .order_by(AgentRunStep.step_order.asc())
    ).all()
    feedback = db.scalar(
        select(AgentFeedback).where(
            AgentFeedback.run_id == run_id,
            AgentFeedback.user_id == user_id,
        )
    )
    usage_summary = usage_service.summarize_runs(db, [run_id]).get(run_id)
    usages = usage_service.list_run_usages(db, run_id)
    # 合并主运行摘要与明细列表返回给前端抽屉，步骤 detail 按 JSON 还原。
    return {
        **_run_brief(run, usage_summary),
        "prompt_tokens": (usage_summary or {}).get("prompt_tokens", 0),
        "completion_tokens": (usage_summary or {}).get("completion_tokens", 0),
        "missing_usage_calls": (usage_summary or {}).get("missing_usage_calls", 0),
        "answer_preview": run.answer_preview,
        "error_message": run.error_message,
        # 步骤 detail 存库为 JSON 字符串，输出前还原为结构化对象供前端展开。
        "steps": [
            {
                "id": step.id,
                "step_order": step.step_order,
                "step_name": step.step_name,
                "summary": step.summary,
                "success": bool(step.success),
                "elapsed_ms": step.elapsed_ms,
                "detail": json.loads(step.detail) if step.detail else None,
            }
            for step in steps
        ],
        "usages": usages,
        "feedback": _feedback_dict(feedback) if feedback else None,
    }


def submit_feedback(
    db: Session,
    *,
    run_id: int,
    user_id: int,
    rating: int,
    comment: str | None = None,
) -> dict[str, Any]:
    """提交或修改本人某次运行的有用/没用反馈,同一运行只保留最新一条."""
    if rating not in (1, -1):
        raise BusinessException("rating 只能是 1(有用)或 -1(没用)", code=400)

    clean_comment = (comment or "").strip()[:COMMENT_MAX_LEN] or None
    try:
        # 先锁住对应的运行记录并校验归属，不存在或他人记录统一返回 404。
        run = db.scalar(
            select(AgentRun)
            .where(AgentRun.id == run_id, AgentRun.user_id == user_id)
            .with_for_update()
        )
        if run is None:
            raise BusinessException("运行记录不存在或无权访问", code=404)

        # 锁定已有反馈行，避免并发双击重复插入。
        existing = db.scalar(
            select(AgentFeedback)
            .where(
                AgentFeedback.run_id == run_id,
                AgentFeedback.user_id == user_id,
            )
            .with_for_update()
        )
        # 已有反馈时原位覆写，否则新增一条，保证同一运行仅保留最新评价。
        if existing is not None:
            existing.rating = rating
            existing.comment = clean_comment
            target = existing
        else:
            target = AgentFeedback(
                run_id=run_id,
                user_id=user_id,
                rating=rating,
                comment=clean_comment,
            )
            db.add(target)

        # 提交反馈并刷新时间字段，失败时回滚释放运行与反馈行锁。
        db.commit()
        db.refresh(target)
        return _feedback_dict(target)
    except Exception:
        db.rollback()
        raise


def get_stats(
    db: Session,
    *,
    user_id: int,
    only_mine: bool = True,
    trend_days: int = 14,
) -> dict[str, Any]:
    """汇总观测看板指标卡片,路由分布,Top 8 阶段耗时与近 N 天运行趋势."""
    owner_filters = [AgentRun.user_id == user_id] if only_mine else []

    # 1. 按状态分组统计各运行数量；成功率分母只含「成功 + 失败」，不含人工取消与未完成。
    status_rows = db.execute(
        select(AgentRun.status, func.count(AgentRun.id))
        .where(*owner_filters)
        .group_by(AgentRun.status)
    ).all()
    by_status = {status: int(count) for status, count in status_rows}
    total = sum(by_status.values())
    success = by_status.get("success", 0)
    failed = by_status.get("error", 0)
    cancelled = by_status.get("cancelled", 0)
    unfinished = (
        by_status.get("running", 0)
        + by_status.get("awaiting_confirm", 0)
        + by_status.get("confirming", 0)
    )
    decided = success + failed
    success_rate = round(success / decided * 100, 1) if decided else None

    # 2. 平均耗时只统计成功且有耗时记录的运行，排除早退失败和人工等待干扰。
    avg_raw = db.scalar(
        select(func.avg(AgentRun.elapsed_ms)).where(
            AgentRun.status == "success",
            AgentRun.elapsed_ms.is_not(None),
            *owner_filters,
        )
    )
    avg_elapsed_ms = int(round(avg_raw)) if avg_raw is not None else None

    # 3. 统计点赞/点踩数量，没有反馈时返回 None 以区分真实 0%。
    rating_rows = db.execute(
        select(AgentFeedback.rating, func.count(AgentFeedback.id))
        .join(AgentRun, AgentFeedback.run_id == AgentRun.id)
        .where(*owner_filters)
        .group_by(AgentFeedback.rating)
    ).all()
    by_rating = {int(rating): int(count) for rating, count in rating_rows}
    up_count = by_rating.get(1, 0)
    down_count = by_rating.get(-1, 0)
    rated = up_count + down_count
    up_rate = round(up_count / rated * 100, 1) if rated else None

    # 4. 路由分布：先按中文展示名聚合，避免 NULL 与未知值出现重复的「未判定」。
    route_rows = db.execute(
        select(AgentRun.route, func.count(AgentRun.id))
        .where(*owner_filters)
        .group_by(AgentRun.route)
    ).all()
    counts_by_label: dict[str, int] = {}
    for route, count in route_rows:
        label = ROUTE_LABELS.get(route, "未判定")
        counts_by_label[label] = counts_by_label.get(label, 0) + int(count)
    route_distribution = sorted(
        [{"name": name, "count": count} for name, count in counts_by_label.items()],
        key=lambda item: item["count"],
        reverse=True,
    )

    # 5. 各阶段平均/最大耗时 Top 8。
    step_rows = db.execute(
        select(
            AgentRunStep.step_name,
            func.count(AgentRunStep.id),
            func.avg(AgentRunStep.elapsed_ms),
            func.max(AgentRunStep.elapsed_ms),
        )
        .join(AgentRun, AgentRunStep.run_id == AgentRun.id)
        .where(AgentRunStep.elapsed_ms.is_not(None), *owner_filters)
        .group_by(AgentRunStep.step_name)
        .order_by(func.avg(AgentRunStep.elapsed_ms).desc())
        .limit(STEP_STATS_LIMIT)
    ).all()
    # 整理为按平均耗时降序的 Top 8 列表，便于前端直接渲染横向条形图。
    step_stats = [
        {
            "step_name": step_name,
            "count": int(count),
            "avg_ms": int(round(avg_ms)),
            "max_ms": int(max_ms),
        }
        for step_name, count, avg_ms, max_ms in step_rows
    ]

    # 6. 近 N 天运行量趋势：用左闭右开范围过滤保留索引可用，并对无运行日期补 0。
    today = date.today()
    start_day = today - timedelta(days=trend_days - 1)
    start_dt = datetime.combine(start_day, dt_time.min)
    end_dt = datetime.combine(today + timedelta(days=1), dt_time.min)
    day_col = func.date(AgentRun.create_time)
    trend_rows = db.execute(
        select(day_col.label("day"), func.count(AgentRun.id))
        .where(
            AgentRun.create_time >= start_dt,
            AgentRun.create_time < end_dt,
            *owner_filters,
        )
        .group_by(day_col)
    ).all()
    # 按完整自然日序列补零，确保前端折线/柱状图 X 轴连续不缺失空白日。
    by_day = {str(day): int(count) for day, count in trend_rows}
    run_trend = [
        {
            "date": (start_day + timedelta(days=offset)).isoformat(),
            "count": by_day.get((start_day + timedelta(days=offset)).isoformat(), 0),
        }
        for offset in range(trend_days)
    ]

    # 7. 按同一权限口径与时间窗口汇总 Token 成本卡片、分模型统计与近 N 天趋势。
    usage_stats = usage_service.get_usage_stats(
        db,
        owner_filters=owner_filters,
        start_day=start_day,
        start_dt=start_dt,
        end_dt=end_dt,
        trend_days=trend_days,
    )

    # 拼装前端 Metrics.vue 所需的全部卡片与图表数据。
    return {
        "cards": {
            "total_runs": total,
            "success_runs": success,
            "failed_runs": failed,
            "cancelled_runs": cancelled,
            "unfinished_runs": unfinished,
            "success_rate": success_rate,
            "avg_elapsed_ms": avg_elapsed_ms,
            "up_count": up_count,
            "down_count": down_count,
            "up_rate": up_rate,
            **usage_stats["cards"],
        },
        "route_distribution": route_distribution,
        "step_stats": step_stats,
        "run_trend": run_trend,
        "model_cost_stats": usage_stats["model_cost_stats"],
        "token_trend": usage_stats["token_trend"],
        "trend_days": trend_days,
    }


def _run_brief(
    run: AgentRun, usage_summary: dict[str, Any] | None = None
) -> dict[str, Any]:
    """将 AgentRun 转为列表与详情共用的精简字典,附带聚合后的 Token 与成本摘要."""
    # 历史旧运行未入账 agent_run_usages 时 usage_summary 为 None，对应用量字段补零。
    return {
        "id": run.id,
        "thread_id": run.thread_id,
        "question": run.question,
        "user_id": run.user_id,
        "route": run.route,
        "status": run.status,
        "elapsed_ms": run.elapsed_ms,
        # 汇总单次运行的总 Token、估算费用与模型调用次数。
        "total_tokens": (usage_summary or {}).get("total_tokens", 0),
        "estimated_cost": (usage_summary or {}).get("estimated_cost", 0.0),
        "model_calls": (usage_summary or {}).get("model_calls", 0),
        "create_time": (
            run.create_time.isoformat(sep=" ", timespec="seconds")
            if run.create_time
            else None
        ),
    }


def _feedback_dict(feedback: AgentFeedback) -> dict[str, Any]:
    """将用户反馈记录转为响应字典."""
    return {
        "id": feedback.id,
        "run_id": feedback.run_id,
        "user_id": feedback.user_id,
        "rating": feedback.rating,
        "comment": feedback.comment,
    }
