"""电商业务分页列表,商品/订单详情,首页概览与本人报告预警接口."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.common.response import Response
from app.database import get_db
from app.dependencies.auth import get_current_user
from app.models.user import User
from app.services import diagnosis_service, ecommerce_service, overview_service

router = APIRouter(prefix="/ecommerce", tags=["电商业务相关的API接口"])


@router.get(
    "/overview",
    summary="查询首页经营概览与本人预警摘要",
    description="返回 8 张核心指标卡,锚定最新下单日的订单趋势,评分分布,低分关注商品排行及本人最近 5 条预警.",
)
def get_overview(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    trend_days: Annotated[int, Query(ge=7, le=90)] = 30,
):
    """汇总首页统计数据与当前用户的预警和报告计数."""
    return Response.success(
        data=overview_service.get_overview(db, current_user.id, trend_days)
    )


@router.get(
    "/products",
    summary="分页查询商品列表",
    description="按关键词分页查询商品基本信息与人工复核状态.",
)
def get_products(
    _user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 10,
    keywords: str | None = None,
):
    """分页返回商品数据."""
    return Response.success(
        data=ecommerce_service.list_products(db, page, page_size, keywords)
    )


@router.get(
    "/products/{product_id}/detail",
    summary="查询商品详情与本人关联报告预警",
    description="返回商品基础信息,评价与订单汇总,以及严格按当前登录用户归属过滤的最近诊断报告和预警通知.",
)
def get_product_detail(
    product_id: Annotated[int, Path(gt=0)],
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
):
    """按商品 ID 返回聚合详情,个人报告与预警归属来自登录态."""
    return Response.success(
        data=ecommerce_service.get_product_detail(db, product_id, current_user.id)
    )


@router.get(
    "/orders",
    summary="分页查询订单列表",
    description="按关键词分页查询订单基础数据.",
)
def get_orders(
    _user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 10,
    keywords: str | None = None,
):
    """分页返回订单数据."""
    return Response.success(
        data=ecommerce_service.list_orders(db, page, page_size, keywords)
    )


@router.get(
    "/orders/{order_id}/detail",
    summary="查询订单详情与关联评价",
    description="按正整数订单 ID 返回订单信息及关联最新评价,无关联评价时 review 为 null.",
)
def get_order_detail(
    order_id: Annotated[int, Path(gt=0)],
    _user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
):
    """按订单 ID 返回详情与最新关联评价."""
    return Response.success(data=ecommerce_service.get_order_detail(db, order_id))


@router.get(
    "/reviews",
    summary="分页查询评价列表",
    description="按关键词分页查询买家评价记录.",
)
def get_reviews(
    _user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 10,
    keywords: str | None = None,
):
    """分页返回评价数据."""
    return Response.success(
        data=ecommerce_service.list_reviews(db, page, page_size, keywords)
    )


@router.get(
    "/reports",
    summary="分页查询本人诊断报告",
    description="仅返回当前登录用户触发生成的诊断报告,支持按问题,摘要或商品名搜索.",
)
def list_reports(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 10,
    keywords: str | None = None,
):
    """分页返回当前用户的诊断报告."""
    return Response.success(
        data=diagnosis_service.list_records(
            db, current_user.id, "reports", page, page_size, keywords
        )
    )


@router.get(
    "/alerts",
    summary="分页查询本人预警通知",
    description="仅返回当前登录用户触发的站内预警通知,支持按标题,内容或商品名搜索.",
)
def list_alerts(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 10,
    keywords: str | None = None,
):
    """分页返回当前用户的预警通知."""
    return Response.success(
        data=diagnosis_service.list_records(
            db, current_user.id, "alerts", page, page_size, keywords
        )
    )


@router.get(
    "/alerts/summary",
    summary="统计本人预警总数与未读数",
    description="统计当前登录用户全部预警记录的总数与未读数,不受列表关键词或分页影响.",
)
def alert_summary(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
):
    """返回当前用户的预警汇总计数."""
    return Response.success(
        data=diagnosis_service.get_alert_summary(db, current_user.id)
    )


@router.post(
    "/alerts/{alert_id}/read",
    summary="标记单条预警为已读",
    description="仅允许将当前登录用户本人的预警标记为已读,不存在或他人记录统一返回 404.",
)
def read_alert(
    alert_id: Annotated[int, Path(gt=0)],
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
):
    """将单条本人预警更新为已读."""
    return Response.success(
        data=diagnosis_service.mark_alert_read(db, current_user.id, alert_id)
    )


@router.post(
    "/alerts/read-all",
    summary="全部预警标记已读",
    description="批量将当前登录用户的未读预警标记为已读,返回本次更新条数.",
)
def read_all_alerts(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
):
    """批量标记当前用户所有未读预警为已读."""
    return Response.success(
        data=diagnosis_service.mark_all_alerts_read(db, current_user.id)
    )
