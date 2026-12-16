"""首页概览,一键巡检复用,详情归属与安全输入边界隔离单测."""

import io
import json
import tempfile
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import bcrypt
from fastapi import UploadFile
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app.agent import smalltalk
from app.api import files as files_api
from app.common.exceptions import BusinessException
from app.database import Base
from app.models.alert_notification import AlertNotification
from app.models.diagnosis_report import DiagnosisReport
from app.models.order import Order
from app.models.product import Product
from app.models.review import Review
from app.models.run import AgentFeedback, AgentRun, AgentRunStep
from app.models.user import User
from app.services import (
    chat_service,
    ecommerce_service,
    overview_service,
    patrol_service,
    run_service,
)
from app.utils import jwt as jwt_utils
from app.utils import password as password_utils


class PatrolAndBoundaryTests(unittest.TestCase):
    """使用内存 SQLite 与临时目录验证首页,巡检与安全边界逻辑,不碰本地业务库."""

    def setUp(self) -> None:
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(
            bind=self.engine,
            tables=[
                User.__table__,
                Product.__table__,
                Order.__table__,
                Review.__table__,
                DiagnosisReport.__table__,
                AlertNotification.__table__,
                AgentRun.__table__,
                AgentRunStep.__table__,
                AgentFeedback.__table__,
            ],
        )
        self.session_factory = sessionmaker(bind=self.engine, autoflush=False)
        with self.session_factory() as db:
            db.add_all(
                [
                    User(id=1, username="aaa", password="x", name="小白", role="user", status=1),
                    User(id=2, username="admin", password="x", name="管理员", role="admin", status=1),
                    Product(
                        id=1,
                        name="轻云运动跑鞋",
                        category="鞋靴",
                        description="测试跑鞋",
                        price=Decimal("299.00"),
                        stock=50,
                        shelf_status="on_sale",
                        review_status="normal",
                    ),
                    Product(
                        id=2,
                        name="静音蓝牙耳机",
                        category="数码",
                        description="测试耳机",
                        price=Decimal("199.00"),
                        stock=30,
                        shelf_status="on_sale",
                        review_status="pending_review",
                    ),
                ]
            )
            db.add_all(
                [
                    Order(
                        id=1,
                        order_no="EO001",
                        product_id=1,
                        buyer_name="小明",
                        quantity=1,
                        amount=Decimal("299.00"),
                        status="completed",
                        create_time=datetime(2026, 10, 5, 10, 0, 0),
                    ),
                    Order(
                        id=2,
                        order_no="EO002",
                        product_id=1,
                        buyer_name="小红",
                        quantity=1,
                        amount=Decimal("299.00"),
                        status="cancelled",
                        create_time=datetime(2026, 10, 5, 11, 0, 0),
                    ),
                    Review(
                        id=1,
                        product_id=1,
                        order_id=1,
                        rating=1,
                        content="鞋底开胶",
                        create_time=datetime(2026, 10, 6, 9, 0, 0),
                    ),
                    DiagnosisReport(
                        id=1,
                        question="查询跑鞋差评",
                        summary="用户 1 的高风险报告",
                        route="sql",
                        risk_level="high",
                        evidence_count=3,
                        product_id=1,
                        created_by=1,
                    ),
                    AlertNotification(
                        id=1,
                        title="严重预警",
                        content="用户 1 的预警",
                        level="critical",
                        product_id=1,
                        is_read=0,
                        created_by=1,
                    ),
                ]
            )
            db.commit()

    def tearDown(self) -> None:
        self.engine.dispose()

    def test_overview_excludes_cancelled_anchors_latest_order_and_isolates_user(self) -> None:
        """首页成交额排除已取消订单,趋势锚定最新下单日,且个人报告预警按用户严格隔离."""
        with self.session_factory() as db:
            ov_u1 = overview_service.get_overview(db, user_id=1, trend_days=7)
            ov_admin = overview_service.get_overview(db, user_id=2, trend_days=7)

        self.assertEqual(ov_u1["cards"]["order_count"], 2)
        self.assertEqual(ov_u1["cards"]["total_amount"], "299.00")
        self.assertEqual(ov_u1["cards"]["pending_review_products"], 1)
        self.assertEqual(ov_u1["cards"]["high_risk_reports"], 1)
        self.assertEqual(ov_u1["cards"]["unread_alerts"], 1)
        self.assertEqual(ov_u1["trend_end_date"], "2026-10-05")
        self.assertEqual(ov_u1["order_trend"][-1], {"date": "2026-10-05", "count": 2, "amount": "299.00"})
        # 管理员也只能看到自己的高风险报告和预警，不能越权读取用户 1 的记录。
        self.assertEqual(ov_admin["cards"]["high_risk_reports"], 0)
        self.assertEqual(ov_admin["cards"]["unread_alerts"], 0)
        self.assertEqual(ov_admin["recent_alerts"], [])

    def test_product_and_order_detail_ownership_and_null_review(self) -> None:
        """商品详情隔离本人报告预警(含管理员);无评价订单返回 review=None;不存在 ID 抛 404."""
        with self.session_factory() as db:
            detail_u1 = ecommerce_service.get_product_detail(db, product_id=1, user_id=1)
            detail_admin = ecommerce_service.get_product_detail(db, product_id=1, user_id=2)
            order_with_review = ecommerce_service.get_order_detail(db, order_id=1)
            order_no_review = ecommerce_service.get_order_detail(db, order_id=2)
            with self.assertRaises(BusinessException) as ctx:
                ecommerce_service.get_product_detail(db, product_id=999, user_id=1)

        self.assertEqual(len(detail_u1.reports), 1)
        self.assertEqual(len(detail_u1.alerts), 1)
        self.assertEqual(detail_admin.reports, [])
        self.assertEqual(detail_admin.alerts, [])
        self.assertEqual(detail_u1.order_summary.order_count, 2)
        self.assertEqual(detail_u1.order_summary.total_amount, Decimal("299.00"))
        self.assertIsNotNone(order_with_review.review)
        self.assertIsNone(order_no_review.review)
        self.assertEqual(ctx.exception.code, 404)

    def test_password_long_utf8_and_legacy_bcrypt_compatibility(self) -> None:
        """新格式支持超过 72 字节的长中文密码,同时兼容旧版原生 bcrypt 哈希且不崩溃."""
        long_cn = "电商数据分析智能体安全测试密码" * 3  # 超过 72 字节 UTF-8
        hashed_new = password_utils.hash_password(long_cn)
        self.assertTrue(hashed_new.startswith(password_utils.HASH_PREFIX))
        self.assertTrue(password_utils.verify_password(long_cn, hashed_new))
        self.assertFalse(password_utils.verify_password(long_cn + "x", hashed_new))

        legacy_hash = bcrypt.hashpw(b"123", bcrypt.gensalt()).decode("ascii")
        self.assertTrue(password_utils.verify_password("123", legacy_hash))
        # 对旧格式账号输入超 72 字节密码时直接返回 False，不抛 ValueError。
        self.assertFalse(password_utils.verify_password(long_cn, legacy_hash))

        token = jwt_utils.create_access_token(user_id=1)
        payload = jwt_utils.decode_access_token(token)
        self.assertEqual(payload["user_id"], 1)

    def test_file_upload_rejects_oversized_without_size_header_and_cleans_disk(self) -> None:
        """当 UploadFile.size 缺失但真实流超限,或伪造图片后缀魔数不匹配时,必须拒绝并删盘."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            fake_user = User(id=1, username="aaa", password="x", name="小白", role="user", status=1)
            oversized = UploadFile(
                filename="oversize.png",
                file=io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"x" * 2048),
            )
            fake_png = UploadFile(
                filename="fake.png",
                file=io.BytesIO(b"plain text not png"),
            )
            empty_png = UploadFile(
                filename="empty.png",
                file=io.BytesIO(b""),
            )
            with (
                patch.object(files_api, "UPLOAD_DIR", tmp_dir),
                patch.object(files_api, "MAX_FILE_SIZE", 1024),
            ):
                with self.assertRaises(BusinessException) as ctx1:
                    files_api.upload(_user=fake_user, file=oversized)
                with self.assertRaises(BusinessException) as ctx2:
                    files_api.upload(_user=fake_user, file=fake_png)
                with self.assertRaises(BusinessException) as ctx3:
                    files_api.upload(_user=fake_user, file=empty_png)
            self.assertEqual(ctx1.exception.code, 400)
            self.assertEqual(ctx2.exception.code, 400)
            self.assertEqual(ctx3.exception.code, 400)
            self.assertEqual(list(tmp_dir.iterdir()), [])

    def test_smalltalk_entry_guard_skips_run_and_allows_followup_with_history(self) -> None:
        """纯寒暄与跑题在入口直接拦截不建运行;纯标点归 vague;复合寒暄拦截且简称商品名放行."""
        self.assertEqual(smalltalk.classify_input("你好", ["轻云运动跑鞋"]), "smalltalk")
        self.assertEqual(smalltalk.classify_input("你好,你是谁?", ["轻云运动跑鞋"]), "smalltalk")
        self.assertEqual(smalltalk.classify_input("???", ["轻云运动跑鞋"]), "vague")
        self.assertEqual(smalltalk.classify_input("今天天气怎么样", ["轻云运动跑鞋"]), "off_topic")
        self.assertIsNone(smalltalk.classify_input("耳机看电影时会漏音吗?", ["静音蓝牙耳机"]))
        self.assertIsNone(smalltalk.classify_input("跑鞋适合打篮球吗?", ["轻云运动跑鞋"]))
        self.assertEqual(smalltalk.classify_input("它呢", ["轻云运动跑鞋"], has_history=False), "vague")
        self.assertIsNone(smalltalk.classify_input("它呢", ["轻云运动跑鞋"], has_history=True))
        # 带多轮历史且含指代词的追问（如蓝牙耳机看电影是否漏音）不得被单个跑题词误拦。
        self.assertIsNone(
            smalltalk.classify_input(
                "它看电影的时候会漏音吗?", ["静音蓝牙耳机"], has_history=True
            )
        )
        self.assertIsNone(smalltalk.classify_input("鞋底开胶", ["轻云运动跑鞋"], has_history=False))

        with (
            patch.object(chat_service, "SessionLocal", self.session_factory),
            patch.object(chat_service, "query_engine", None),
            patch.object(chat_service.graph, "get_analysis_graph") as get_graph,
        ):
            frames = list(chat_service.stream_chat("你好", history=[], user_id=1))
        get_graph.assert_not_called()
        done_payload = json.loads(frames[-1].split("\n", 1)[1].removeprefix("data: "))
        self.assertTrue(done_payload["handled_at_entry"])
        with self.session_factory() as db:
            self.assertEqual(db.scalar(select(func.count(AgentRun.id))), 0)

    def test_patrol_reuses_pending_run_without_reexecuting_chat(self) -> None:
        """同一用户存在可恢复巡检检查点时,再次触发直接复用原 run_id 而不重复调用对话流."""
        with self.session_factory() as db:
            run = run_service.create_run(
                db,
                thread_id="f" * 32,
                question=patrol_service.PATROL_QUESTION,
                user_id=1,
            )
            run_service.finish_run(
                db,
                run.id,
                status="awaiting_confirm",
                route="sql",
                answer_preview="已汇总低分评价",
            )
            run_id = run.id

        fake_plan = {
            "pending_actions": [{"type": "send_alert", "product_id": 1, "title": "发送严重预警"}],
            "risk_level": "high",
            "need_human_confirm": True,
            "decide_reason": "命中 3 条低分",
        }
        fake_snap = type(
            "Snap",
            (),
            {
                "next": ("confirm_gate",),
                "values": {
                    "user_id": 1,
                    "plan": fake_plan,
                    "result": {"sql": "SELECT 1", "columns": [], "rows": [], "truncated": False},
                },
            },
        )()
        fake_graph = type("Graph", (), {"get_state": lambda self, cfg: fake_snap})()

        with (
            patch.object(patrol_service, "SessionLocal", self.session_factory),
            patch.object(patrol_service.graph, "get_analysis_graph", return_value=fake_graph),
            patch.object(patrol_service.chat_service, "iter_chat_events") as events_mock,
        ):
            result = patrol_service.run_patrol(user_id=1)

        events_mock.assert_not_called()
        self.assertTrue(result["reused"])
        self.assertEqual(result["run_id"], run_id)
        self.assertEqual(result["thread_id"], "f" * 32)
        self.assertEqual(result["route"], "sql")

    def test_patrol_clears_stale_confirmation_when_error_event_sets_none(self) -> None:
        """回答异常前若待确认已在别处处理,error 事件下发 confirmation=None 必须清空旧确认."""
        events = [
            ("action_state", {"run_id": 9, "confirmation": {"thread_id": "abc", "actions": []}}),
            ("error", {"message": "模型超时", "run_id": 9, "confirmation": None}),
        ]
        with (
            patch.object(patrol_service, "SessionLocal", self.session_factory),
            patch.object(patrol_service, "_find_pending_patrol", return_value=None),
            patch.object(patrol_service.chat_service, "iter_chat_events", return_value=iter(events)),
        ):
            result = patrol_service.run_patrol(user_id=1)

        self.assertIsNone(result["confirmation"])
        self.assertEqual(result["error"], "模型超时")


if __name__ == "__main__":
    unittest.main()
