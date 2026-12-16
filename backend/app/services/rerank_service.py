"""可选重排服务:适配百炼兼容 /reranks 与通用 /rerank 接口,异常时静默降级回 RRF."""

import logging
from math import isfinite
from typing import Any

import httpx

from app.config import settings
from app.services import usage_service

logger = logging.getLogger(__name__)


def is_configured() -> bool:
    """判断重排模型是否已完整配置且超时合法."""
    return bool(
        settings.RERANK_BASE_URL.strip()
        and settings.RERANK_API_KEY.strip()
        and settings.RERANK_MODEL.strip()
        and settings.RERANK_TIMEOUT_SECONDS > 0
    )


def _resolve_endpoint(base_url: str) -> str:
    """兼容完整端点与基础地址:百炼 compatible-api/v1 补 /reranks,其余补 /rerank."""
    cleaned = base_url.strip().rstrip("/")
    if cleaned.endswith("/rerank") or cleaned.endswith("/reranks"):
        return cleaned
    if cleaned.endswith("/compatible-api/v1"):
        return f"{cleaned}/reranks"
    return f"{cleaned}/rerank"


def _parse_item(item: Any, doc_count: int, seen: set[int]) -> tuple[int, float] | None:
    """校验单条重排返回项的索引与相关性分,合法时返回 (index, score)."""
    if not isinstance(item, dict):
        return None
    idx = item.get("index")
    score = item.get("relevance_score")
    # 拒绝越界、重复或非整数索引（注意排除 bool），防止错位映射到错误候选。
    if type(idx) is not int or not (0 <= idx < doc_count) or idx in seen:
        return None
    # 拒绝 NaN / Inf / bool 等非法分值，确保后续排序与 JSON 序列化安全。
    if isinstance(score, bool) or not isinstance(score, (int, float)) or not isfinite(score):
        return None
    return idx, float(score)


def _parse_results(
    data: Any, doc_count: int, expected_count: int
) -> list[tuple[int, float]] | None:
    """解析并校验重排结果列表,返回完整去重保序的 (原索引, 相关性分);缺项或异常返回 None."""
    if not isinstance(data, dict):
        return None
    # 兼容 OpenAI/Cohere 顶层 results 与百炼原生 output.results 两种返回包裹格式。
    raw_items = data.get("results")
    if raw_items is None and isinstance(data.get("output"), dict):
        raw_items = data["output"].get("results")
    # 返回条数少于期望值时整体判定不完整，交由上层回退 RRF，避免混入不同量纲的补位分。
    if not isinstance(raw_items, list) or len(raw_items) < expected_count:
        return None

    ranked: list[tuple[int, float]] = []
    seen: set[int] = set()
    for item in raw_items:
        parsed = _parse_item(item, doc_count, seen)
        if parsed is None:
            return None
        seen.add(parsed[0])
        ranked.append(parsed)
    return ranked[:expected_count]


def rerank(
    query: str,
    documents: list[str],
    top_n: int,
) -> list[tuple[int, float]] | None:
    """调用重排模型对候选文本精排;未配置,超时或响应不完整时返回 None 交由调用方降级."""
    # 未配置或候选不足 2 条时无需发起网络请求，直接返回 None 沿用 RRF 顺序。
    if not is_configured() or len(documents) <= 1 or top_n <= 0:
        return None

    expected_count = min(top_n, len(documents))
    url = _resolve_endpoint(settings.RERANK_BASE_URL)
    payload = {
        "model": settings.RERANK_MODEL,
        "query": query,
        "documents": documents,
        "top_n": expected_count,
    }
    try:
        # 使用独立短超时发起重排请求，避免慢接口拖垮主对话链路。
        response = httpx.post(
            url,
            headers={"Authorization": f"Bearer {settings.RERANK_API_KEY}"},
            json=payload,
            timeout=settings.RERANK_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
        logger.warning("重排接口调用失败,已自动降级回 RRF 排序:%s", exc)
        if isinstance(exc, httpx.HTTPError):
            # 已发出网络请求但超时或非 200 时仍记录一次缺失用量的重排调用。
            usage_service.record_usage(
                call_type="rerank",
                model_name=settings.RERANK_MODEL,
                usage=None,
            )
        return None

    # 只要 HTTP 请求已成功返回，先记录本次重排 Token 消耗，再校验结果列表完整性。
    usage_service.record_usage(
        call_type="rerank",
        model_name=settings.RERANK_MODEL,
        usage=data.get("usage") if isinstance(data, dict) else None,
    )
    ranked = _parse_results(data, len(documents), expected_count)
    if ranked is None:
        logger.warning("重排接口返回条数不足或结构异常,已自动降级回 RRF 排序")
    return ranked
