"""电商商品,订单,评价分页查询与详情聚合服务."""

from decimal import Decimal
from typing import Any

from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from app.common.exceptions import BusinessException
from app.common.response import PageResponse
from app.models.alert_notification import AlertNotification
from app.models.diagnosis_report import DiagnosisReport
from app.models.order import Order
from app.models.product import Product
from app.models.review import Review
from app.schemas.ecommerce import (
    OrderDetail,
    OrderItem,
    ProductAlertItem,
    ProductDetail,
    ProductItem,
    ProductOrderSummary,
    ProductReportItem,
    ProductReviewSummary,
    RatingBucket,
    ReviewItem,
)


def _model_with_product_name(
    schema: type[OrderItem] | type[ReviewItem],
    record: Order | Review,
    product_name: str | None,
) -> Any:
    """从 ORM 行与外连接商品名构造响应模型,不向 ORM 实例挂载临时属性."""
    values = {
        column.name: getattr(record, column.name)
        for column in record.__table__.columns
    }
    values["product_name"] = product_name or ""
    return schema.model_validate(values)


def list_products(
    db: Session, page: int, page_size: int, keywords: str | None = None
) -> PageResponse:
    """分页查询商品列表."""
    query = db.query(Product)
    keyword = (keywords or "").strip()
    if keyword:
        like = f"%{keyword}%"
        query = query.filter(
            or_(Product.name.ilike(like), Product.category.ilike(like))
        )
    total = query.count()
    rows = (
        query.order_by(Product.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return PageResponse(
        list=[ProductItem.model_validate(row) for row in rows], total=total
    )


def list_orders(
    db: Session, page: int, page_size: int, keywords: str | None = None
) -> PageResponse:
    """分页查询订单列表."""
    query = db.query(Order, Product.name.label("product_name")).outerjoin(
        Product, Order.product_id == Product.id
    )
    keyword = (keywords or "").strip()
    if keyword:
        like = f"%{keyword}%"
        query = query.filter(
            or_(
                Order.order_no.ilike(like),
                Order.buyer_name.ilike(like),
                Product.name.ilike(like),
            )
        )
    total = query.count()
    rows = (
        query.order_by(Order.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return PageResponse(
        list=[
            _model_with_product_name(OrderItem, order, product_name)
            for order, product_name in rows
        ],
        total=total,
    )


def list_reviews(
    db: Session, page: int, page_size: int, keywords: str | None = None
) -> PageResponse:
    """分页查询评价列表."""
    query = db.query(Review, Product.name.label("product_name")).outerjoin(
        Product, Review.product_id == Product.id
    )
    keyword = (keywords or "").strip()
    if keyword:
        like = f"%{keyword}%"
        query = query.filter(or_(Review.content.ilike(like), Product.name.ilike(like)))
    total = query.count()
    rows = (
        query.order_by(Review.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return PageResponse(
        list=[
            _model_with_product_name(ReviewItem, review, product_name)
            for review, product_name in rows
        ],
        total=total,
    )


def get_product_detail(db: Session, product_id: int, user_id: int) -> ProductDetail:
    """查询单个商品的完整概览;报告与预警严格按当前登录用户归属隔离."""
    product = db.get(Product, product_id)
    if product is None:
        raise BusinessException("商品不存在", code=404)

    # 1. 评价分布与近 5 条评价（共享业务数据）；均分直接由分组计数算出，省去二次查库。
    rating_rows = db.execute(
        select(Review.rating, func.count(Review.id))
        .where(Review.product_id == product_id)
        .group_by(Review.rating)
    ).all()
    counts = {int(star): int(cnt) for star, cnt in rating_rows}
    total_reviews = sum(counts.values())
    avg_rating = (
        round(sum(star * cnt for star, cnt in counts.items()) / total_reviews, 2)
        if total_reviews
        else 0.0
    )
    recent_reviews = db.scalars(
        select(Review)
        .where(Review.product_id == product_id)
        .order_by(Review.create_time.desc(), Review.id.desc())
        .limit(5)
    ).all()

    # 2. 订单汇总与近 3 笔订单：笔数含全部状态，成交额排除 cancelled，与首页口径一致。
    order_count, total_amount, last_order_time = db.execute(
        select(
            func.count(Order.id),
            func.sum(case((Order.status != "cancelled", Order.amount), else_=0)),
            func.max(Order.create_time),
        ).where(Order.product_id == product_id)
    ).one()
    recent_orders = db.scalars(
        select(Order)
        .where(Order.product_id == product_id)
        .order_by(Order.create_time.desc(), Order.id.desc())
        .limit(3)
    ).all()

    # 3. 诊断报告与预警通知必须先按当前用户过滤再取最近 3 条；管理员同样受本人范围约束。
    reports = db.scalars(
        select(DiagnosisReport)
        .where(
            DiagnosisReport.product_id == product_id,
            DiagnosisReport.created_by == user_id,
        )
        .order_by(DiagnosisReport.create_time.desc(), DiagnosisReport.id.desc())
        .limit(3)
    ).all()
    alerts = db.scalars(
        select(AlertNotification)
        .where(
            AlertNotification.product_id == product_id,
            AlertNotification.created_by == user_id,
        )
        .order_by(AlertNotification.create_time.desc(), AlertNotification.id.desc())
        .limit(3)
    ).all()

    return ProductDetail(
        product=ProductItem.model_validate(product),
        review_summary=ProductReviewSummary(
            review_count=total_reviews,
            avg_rating=avg_rating,
            bad_count=sum(cnt for star, cnt in counts.items() if star <= 2),
            rating_distribution=[
                RatingBucket(rating=star, count=counts.get(star, 0))
                for star in range(1, 6)
            ],
        ),
        recent_reviews=[
            _model_with_product_name(ReviewItem, row, product.name)
            for row in recent_reviews
        ],
        order_summary=ProductOrderSummary(
            order_count=int(order_count or 0),
            total_amount=Decimal(total_amount or 0),
            last_order_time=last_order_time,
        ),
        recent_orders=[
            _model_with_product_name(OrderItem, row, product.name)
            for row in recent_orders
        ],
        reports=[ProductReportItem.model_validate(row) for row in reports],
        alerts=[ProductAlertItem.model_validate(row) for row in alerts],
    )


def get_order_detail(db: Session, order_id: int) -> OrderDetail:
    """查询单笔订单详情及其关联最新评价;无关联评价时明确返回 None."""
    row = db.execute(
        select(Order, Product.name.label("product_name"))
        .outerjoin(Product, Order.product_id == Product.id)
        .where(Order.id == order_id)
    ).first()
    if row is None:
        raise BusinessException("订单不存在", code=404)

    order, product_name = row
    review = db.scalar(
        select(Review)
        .where(Review.order_id == order_id)
        .order_by(Review.id.desc())
        .limit(1)
    )
    return OrderDetail(
        order=_model_with_product_name(OrderItem, order, product_name),
        review=(
            _model_with_product_name(ReviewItem, review, product_name)
            if review is not None
            else None
        ),
    )
