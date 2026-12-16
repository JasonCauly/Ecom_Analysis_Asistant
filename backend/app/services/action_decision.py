from typing import Any

LOW_RATING_ALERT_THRESHOLD = 2  # 单商品低分评价满 2 条触发普通预警。
LOW_RATING_REVIEW_THRESHOLD = 3  # 单商品低分评价满 3 条升级为严重预警并标记待复核。


def decide_actions(question: str, reviews: list[dict[str, Any]]) -> dict[str, Any]:
    """按商品统计本轮低分评价,返回尚未执行的动作计划."""
    # 按「商品 ID -> 评价 ID -> 评分」两层字典整理，防跨商品累加和重复计数。
    grouped: dict[int, dict[int, int]] = {}
    for item in reviews:
        product_id = item["product_id"]
        # 合并证据用 review_id，纯语义评价行直接来自数据库回查，键名为 id。
        review_id = item.get("review_id") or item["id"]
        if product_id not in grouped:
            grouped[product_id] = {}
        grouped[product_id][review_id] = item["rating"]

    # 按商品 ID 升序统计各自的低分条数，保证生成动作的顺序稳定。
    low_rating_counts: dict[int, int] = {}
    for product_id, ratings in sorted(grouped.items()):
        # 1～2 分定义为低分评价（注意与上方 2 条预警门槛区分）。
        low_ratings = [rating for rating in ratings.values() if rating <= 2]
        low_rating_counts[product_id] = len(low_ratings)

    pending_actions: list[dict[str, Any]] = []
    # 多个商品也只规划一份本轮诊断报告；仅单商品时填写 product_id。
    if grouped:
        total_reviews = sum(len(ratings) for ratings in grouped.values())
        total_low_ratings = sum(low_rating_counts.values())
        single_product_id = list(grouped)[0] if len(grouped) == 1 else None
        pending_actions.append({
            "type": "write_report",
            "title": "生成诊断报告",
            "product_id": single_product_id,
            "evidence_count": total_reviews,
            "summary": (
                f"针对\"{question[:80]}\",本次分析有评价证据 "
                f"{total_reviews} 条,其中低分证据 {total_low_ratings} 条."
            ),
        })

    for product_id, count in low_rating_counts.items():
        # 单个商品低分未达到预警门槛时跳过，不生成预警和复核动作。
        if count < LOW_RATING_ALERT_THRESHOLD:
            continue
        needs_review = count >= LOW_RATING_REVIEW_THRESHOLD
        pending_actions.append({
            "type": "send_alert",
            "title": "触发预警通知",
            "product_id": product_id,
            "level": "critical" if needs_review else "warning",
            "content": f"本次查询找到该商品的低分评价证据 {count} 条,请复查.",
        })
        # 低分达到复核门槛时，在严重预警之外追加待人工复核动作。
        if needs_review:
            pending_actions.append({
                "type": "mark_pending_review",
                "title": "标记商品待人工复核",
                "product_id": product_id,
            })

    # 只要计划包含报告之外的预警或复核动作，就标记为高风险并需要人工确认。
    need_human_confirm = any(
        action["type"] != "write_report" for action in pending_actions
    )
    if need_human_confirm:
        decide_reason = "检测到商品低分评价达到预警或复核门槛,需要人工确认后执行"
    elif pending_actions:
        decide_reason = "本轮仅有评价证据,规划生成低风险诊断报告"
    else:
        decide_reason = "本轮没有逐条评价证据,不规划写库动作"

    return {
        "pending_actions": pending_actions,
        # JSON 对象的键须为字符串，转为 str 便于前端、Network 面板与后续评测核对。
        "low_rating_counts": {
            str(product_id): count for product_id, count in low_rating_counts.items()
        },
        "risk_level": "high" if need_human_confirm else "low",
        "need_human_confirm": need_human_confirm,
        "decide_reason": decide_reason,
    }
