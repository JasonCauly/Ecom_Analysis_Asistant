"""受控动作事务回滚与白名单边界测试."""

import unittest
from decimal import Decimal

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app.common.exceptions import BusinessException
from app.database import Base
from app.models.alert_notification import AlertNotification
from app.models.diagnosis_report import DiagnosisReport
from app.models.product import Product
from app.models.user import User
from app.services import action_service


class ActionExecutionTests(unittest.TestCase):
    """使用内存 SQLite 隔离验证受控动作的事务回滚与白名单限制."""

    def setUp(self) -> None:
        """为每条用例创建干净的内存数据库与基础用户,商品记录."""
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(
            bind=self.engine,
            tables=[
                User.__table__,
                Product.__table__,
                DiagnosisReport.__table__,
                AlertNotification.__table__,
            ],
        )
        self.session_factory = sessionmaker(bind=self.engine, autoflush=False)
        with self.session_factory() as db:
            db.add(User(id=1, username="u1", password="x", name="运营甲", role="user", status=1))
            db.add(
                Product(
                    id=1,
                    name="轻云运动跑鞋",
                    category="鞋靴",
                    description="透气减震跑鞋",
                    price=Decimal("299.00"),
                    stock=100,
                )
            )
            db.commit()

    def tearDown(self) -> None:
        """释放内存数据库连接池."""
        self.engine.dispose()

    def test_batch_rollback_when_second_action_fails(self) -> None:
        """同组动作中后一步找不到商品时,前一步写入的诊断报告也必须整组回滚."""
        bad_batch = [
            {"type": "write_report", "summary": "应回滚的报告", "product_id": 1},
            {"type": "mark_pending_review", "product_id": 999999},
        ]
        with self.session_factory() as db:
            with self.assertRaises(BusinessException) as ctx:
                action_service.execute_actions(db, bad_batch, {"question": "回滚测试", "user_id": 1})
            self.assertEqual(ctx.exception.code, 404)
            self.assertIn("999999", ctx.exception.message)

            # 核对诊断报告总数为 0，证明第 1 条 write_report 已随失败一并撤销。
            count = db.scalar(select(func.count()).select_from(DiagnosisReport))
            self.assertEqual(count, 0)

    def test_rejects_non_whitelist_action_type(self) -> None:
        """白名单之外的改价等动作必须直接被 400 拒绝."""
        with self.session_factory() as db:
            with self.assertRaises(BusinessException) as ctx:
                action_service.execute_actions(
                    db, [{"type": "update_price"}], {"question": "白名单测试", "user_id": 1}
                )
            self.assertEqual(ctx.exception.code, 400)
            self.assertIn("update_price", ctx.exception.message)


if __name__ == "__main__":
    unittest.main()
