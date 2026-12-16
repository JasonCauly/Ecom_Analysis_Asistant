"""首页概览统计服务:聚合店铺全局指标,锚定最新下单日的订单趋势,口碑排行与本人预警."""

from datetime import date, datetime, time as dt_time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.models.alert_notification import AlertNotification
from app.models.diagnosis_report import DiagnosisReport
from app.models.order import Order
from app.models.product import Product
from app.models.review import Review


def get_overview(db: Session, user_id: int, trend_days: int = 30) -> dict[str, Any]:
    """统计首页 8 张指标卡,订单趋势,评分分布,低分关注商品 Top 5 及本人最近预警."""
    product_count = db.scalar(select(func.count(Product.id))) or 0
    order_count = db.scalar(select(func.count(Order.id))) or 0
    review_count = db.scalar(select(func.count(Review.id))) or 0
    avg_rating_raw = db.scalar(select(func.avg(Review.rating)))
    avg_rating = round(float(avg_rating_raw or 0), 2)

    # 成交总额排除已取消订单，直接汇总订单实付 amount（不乘 quantity）。
    total_amount_raw = (
        db.scalar(select(func.sum(Order.amount)).where(Order.status != "cancelled"))
        or Decimal("0")
    )
    pending_review_products = (
        db.scalar(
            select(func.count(Product.id)).where(
                Product.review_status == "pending_review"
            )
        )
        or 0
    )

    # 高风险诊断报告与未读预警属于个人操作记录，按当前登录用户隔离统计。
    high_risk_reports = (
        db.scalar(
            select(func.count(DiagnosisReport.id)).where(
                DiagnosisReport.created_by == user_id,
                DiagnosisReport.risk_level == "high",
            )
        )
        or 0
    )
    unread_alerts = (
        db.scalar(
            select(func.count(AlertNotification.id)).where(
                AlertNotification.created_by == user_id,
                AlertNotification.is_read == 0,
            )
        )
        or 0
    )

    cards = {
        "product_count": int(product_count),
        "order_count": int(order_count),
        "review_count": int(review_count),
        "avg_rating": avg_rating,
        "total_amount": str(Decimal(total_amount_raw).quantize(Decimal("0.01"))),
        "pending_review_products": int(pending_review_products),
        "high_risk_reports": int(high_risk_reports),
        "unread_alerts": int(unread_alerts),
    }

    # 趋势窗口锚定最新一笔订单日期（无订单时回退今天），确保静态快照无需改日期也能看清真实波动。
    latest_order_time = db.scalar(select(func.max(Order.create_time)))
    end_day = latest_order_time.date() if latest_order_time is not None else date.today()
    start_day = end_day - timedelta(days=trend_days - 1)
    # 采用左闭右开 [start_dt, end_dt) 区间，覆盖 end_day 当天 23:59:59 之前的全部订单。
    start_dt = datetime.combine(start_day, dt_time.min)
    end_dt = datetime.combine(end_day + timedelta(days=1), dt_time.min)
    day_col = func.date(Order.create_time)

    # 订单量包含全部状态，成交额仅计非取消订单，与顶部累计成交卡片口径一致。
    trend_rows = db.execute(
        select(
            day_col.label("day"),
            func.count(Order.id),
            func.sum(case((Order.status != "cancelled", Order.amount), else_=0)),
        )
        .where(Order.create_time >= start_dt, Order.create_time < end_dt)
        .group_by(day_col)
    ).all()
    by_day = {
        str(day): (int(cnt), Decimal(amt or 0))
        for day, cnt, amt in trend_rows
    }
    # 按连续自然日逐天补零，保证无下单日期也在折线图上连续展示，不出现日期跳空。
    order_trend: list[dict[str, Any]] = []
    for offset in range(trend_days):
        day_str = (start_day + timedelta(days=offset)).isoformat()
        cnt, amt = by_day.get(day_str, (0, Decimal("0")))
        order_trend.append(
            {
                "date": day_str,
                "count": cnt,
                "amount": str(amt.quantize(Decimal("0.01"))),
            }
        )

    # 1～5 星评价分布，无记录的星级补 0。
    rating_rows = db.execute(
        select(Review.rating, func.count(Review.id)).group_by(Review.rating)
    ).all()
    rating_counts = {int(star): int(cnt) for star, cnt in rating_rows}
    rating_distribution = [
        {"rating": star, "count": rating_counts.get(star, 0)} for star in range(1, 6)
    ]

    # 按低分（<=2 星）条数倒序、均分升序取前 5 个需重点关注的商品。
    bad_expr = func.sum(case((Review.rating <= 2, 1), else_=0))
    worst_rows = db.execute(
        select(
            Product.id,
            Product.name,
            func.count(Review.id),
            func.avg(Review.rating),
            bad_expr,
        )
        .join(Review, Product.id == Review.product_id)
        .group_by(Product.id, Product.name)
        .order_by(bad_expr.desc(), func.avg(Review.rating).asc(), Product.id.asc())
        .limit(5)
    ).all()
    worst_products = [
        {
            "product_id": int(pid),
            "product_name": name,
            "review_count": int(cnt),
            "avg_rating": round(float(avg or 0), 2),
            "bad_count": int(bad or 0),
        }
        for pid, name, cnt, avg, bad in worst_rows
    ]

    # 本人最近 5 条预警，外连接补齐商品名称便于首页直接辨识。
    alert_rows = db.execute(
        select(AlertNotification, Product.name.label("product_name"))
        .outerjoin(Product, AlertNotification.product_id == Product.id)
        .where(AlertNotification.created_by == user_id)
        .order_by(AlertNotification.id.desc())
        .limit(5)
    ).all()
    recent_alerts = [
        {
            "id": alert.id,
            "title": alert.title,
            "content": alert.content,
            "level": alert.level,
            "product_id": alert.product_id,
            "product_name": product_name,
            "is_read": alert.is_read,
            "create_time": (
                alert.create_time.strftime("%Y-%m-%d %H:%M:%S")
                if alert.create_time
                else None
            ),
        }
        for alert, product_name in alert_rows
    ]

    return {
        "cards": cards,
        "trend_days": trend_days,
        "trend_start_date": start_day.isoformat(),
        "trend_end_date": end_day.isoformat(),
        "order_trend": order_trend,
        "rating_distribution": rating_distribution,
        "worst_products": worst_products,
        "recent_alerts": recent_alerts,
    }
