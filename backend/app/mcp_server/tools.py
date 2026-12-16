"""MCP 只读查询工具实现:直接复用现有只读 SQL,语义检索与运行日志服务."""

import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from app.database import QuerySessionLocal, SessionLocal, query_engine
from app.services import nl2sql_service, run_service, semantic_service


def _json_value(value: object) -> str:
    """将金额与日期时间转为 JSON 安全文本(金额保十进制,datetime 先于 date 匹配)."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError("不支持的查询结果类型")


def _to_json_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """将数据库查询行中的金额与日期时间字段统一转为纯 JSON 基本类型."""
    return json.loads(json.dumps(rows, ensure_ascii=False, default=_json_value))


def query_mysql(question: str) -> dict[str, Any]:
    """根据自然语言问题执行只读 SQL(支持未知列修复一次),并按需回查评价原文."""
    cleaned = question.strip()
    if not cleaned:
        raise ValueError("查询问题不能为空")
    # 未配置只读查询连接时直接拒绝，绝不退回可写业务连接 SessionLocal。
    if query_engine is None:
        raise ValueError("请配置只读查询数据库连接")

    sql = nl2sql_service.generate_sql(cleaned)
    try:
        with QuerySessionLocal() as db:
            safe_sql, rows, truncated = nl2sql_service.execute_select(db, sql)
    except nl2sql_service.UnknownColumnError:
        # 报未知列时先退出上方 with 关闭旧只读会话，再按原问题修正列名重试一次。
        repaired_sql = nl2sql_service.generate_sql(cleaned, failed_sql=sql)
        with QuerySessionLocal() as db:
            safe_sql, rows, truncated = nl2sql_service.execute_select(db, repaired_sql)

    review_ids = nl2sql_service.collect_review_ids(safe_sql, rows)
    sql_reviews = semantic_service.fetch_reviews_by_ids(review_ids) if review_ids else []
    safe_rows = _to_json_rows(rows)
    return {
        "sql": safe_sql,
        "row_count": len(safe_rows),
        "truncated": truncated,
        "rows": safe_rows,
        "sql_reviews": _to_json_rows(sql_reviews),
    }


def query_chroma(
    query: str,
    kind: Literal["product", "review"] = "review",
    product_ids: list[int] | None = None,
) -> dict[str, Any]:
    """按类型与可选商品范围检索语义候选并回查原文;空列表 [] 绝不放宽全库."""
    rows = semantic_service.search_records(query, kind, product_ids=product_ids)
    safe_rows = _to_json_rows(rows)
    return {"kind": kind, "row_count": len(safe_rows), "rows": safe_rows}


def query_logs(
    user_id: int,
    keyword: str = "",
    limit: int = 5,
) -> dict[str, Any]:
    """按可信调用方传入的用户 ID 查询最近运行摘要,不返回其他用户记录."""
    # 用 type 判断避免把布尔值 True 当成整数 1。
    if type(user_id) is not int or user_id <= 0:
        raise ValueError("用户 ID 必须为正整数")
    safe_limit = max(1, min(int(limit), 20))
    with SessionLocal() as db:
        runs = run_service.search_runs(
            db, user_id=user_id, keyword=keyword, limit=safe_limit
        )
    return {
        "user_id": user_id,
        "keyword": keyword.strip(),
        "count": len(runs),
        "runs": runs,
    }
