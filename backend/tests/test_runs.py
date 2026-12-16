"""运行追踪,防越权访问与观测看板统计规则测试."""

import unittest
from unittest.mock import patch

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app.common.exceptions import BusinessException
from app.database import Base
from app.models.run import AgentFeedback, AgentRun, AgentRunStep, AgentRunUsage
from app.models.user import User
from app.services import chat_service, run_service


class RunObservabilityTests(unittest.TestCase):
    """使用内存 SQLite 验证运行记录隔离,反馈覆盖与看板指标计算."""

    def setUp(self) -> None:
        """初始化内存数据库,两名不同权限用户与 3 条典型运行记录."""
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(
            bind=self.engine,
            tables=[
                User.__table__,
                AgentRun.__table__,
                AgentRunStep.__table__,
                AgentRunUsage.__table__,
                AgentFeedback.__table__,
            ],
        )
        self.session_factory = sessionmaker(bind=self.engine, autoflush=False)
        with self.session_factory() as db:
            db.add_all(
                [
                    User(id=1, username="u1", password="x", name="运营甲", role="user", status=1),
                    User(id=2, username="u2", password="x", name="管理员", role="admin", status=1),
                ]
            )
            db.commit()

            # 1. 高风险运行先挂起（1200ms），确认恢复后再累加程序执行耗时 45ms。
            r1 = run_service.create_run(db, thread_id="a" * 32, question="低分评价", user_id=1)
            run_service.add_step(db, r1.id, step_name="structured_query", summary="查到 3 行", elapsed_ms=180)
            run_service.finish_run(db, r1.id, status="awaiting_confirm", route="sql", elapsed_ms=1200)
            run_service.finish_run(db, r1.id, status="success", add_elapsed_ms=45)
            self.run1_id = r1.id

            # 2. 同用户追加 1 条失败记录和 1 条人工取消记录，用于核对成功率分母排除取消项。
            r2 = run_service.create_run(db, thread_id="b" * 32, question="报错查询", user_id=1)
            run_service.finish_run(db, r2.id, status="error", route="sql", elapsed_ms=90)
            r3 = run_service.create_run(db, thread_id="c" * 32, question="取消查询", user_id=1)
            run_service.finish_run(db, r3.id, status="cancelled", route="sql", elapsed_ms=800)

    def tearDown(self) -> None:
        """释放内存数据库连接池."""
        self.engine.dispose()

    def test_cross_user_detail_returns_404(self) -> None:
        """跨用户查询他人运行详情时统一返回业务 404,不暴露记录是否存在."""
        with self.session_factory() as db:
            with self.assertRaises(BusinessException) as ctx:
                run_service.get_run_detail(db, self.run1_id, user_id=2)
            self.assertEqual(ctx.exception.code, 404)

    def test_feedback_overwrites_same_record(self) -> None:
        """同一用户对同一条运行重复提交反馈时,覆盖原记录而不新增第二条."""
        with self.session_factory() as db:
            fb1 = run_service.submit_feedback(db, run_id=self.run1_id, user_id=1, rating=1)
            fb2 = run_service.submit_feedback(db, run_id=self.run1_id, user_id=1, rating=-1)
            total = db.scalar(select(func.count(AgentFeedback.id)))
            self.assertEqual(fb1["id"], fb2["id"])
            self.assertEqual(total, 1)

    def test_stats_exclude_cancelled_and_accumulate_resume_elapsed_ms(self) -> None:
        """看板成功率排除人工取消,成功平均耗时只累加程序耗时(1200 + 45 = 1245ms)."""
        with self.session_factory() as db:
            run_service.submit_feedback(db, run_id=self.run1_id, user_id=1, rating=-1)
            stats = run_service.get_stats(db, user_id=1, only_mine=True)
            self.assertEqual(stats["cards"]["total_runs"], 3)
            self.assertEqual(stats["cards"]["success_rate"], 50.0)
            self.assertEqual(stats["cards"]["avg_elapsed_ms"], 1245)
            self.assertEqual(stats["cards"]["up_rate"], 0.0)

    def test_tasks_event_tracks_exact_failing_node(self) -> None:
        """节点报错时,通过 LangGraph 原生 tasks 开始事件准确记录失败节点名."""
        class FakeCheckpointer:
            def delete_thread(self, _thread_id: str) -> None:
                pass

        class FakeGraph:
            checkpointer = FakeCheckpointer()

            def stream(self, *_args, **_kwargs):
                yield {"type": "tasks", "data": {"name": "prepare_question", "input": {}}}
                yield {"type": "updates", "data": {"prepare_question": {"action": "sql", "question": "查价格"}}}
                yield {"type": "tasks", "data": {"name": "structured_query", "input": {}}}
                raise ValueError("只读 SQL 执行失败")

        with (
            patch.object(chat_service, "SessionLocal", self.session_factory),
            patch.object(chat_service.graph, "get_analysis_graph", return_value=FakeGraph()),
        ):
            events = list(chat_service.iter_chat_events("查价格", [], user_id=1))

        self.assertEqual(events[-1][0], "error")
        run_id = events[-1][1]["run_id"]
        with self.session_factory() as db:
            detail = run_service.get_run_detail(db, run_id, user_id=1)
        self.assertEqual(detail["status"], "error")
        self.assertEqual(detail["steps"][-1]["step_name"], "structured_query")
        self.assertFalse(detail["steps"][-1]["success"])

    def test_done_clears_confirmation_when_resolved_during_answer_stream(self) -> None:
        """回答流式期间若用户已在历史页提前取消/确认,done 事件应轻量传回 confirmation=None 清卡."""
        class FakeInterrupt:
            value = {"pending_actions": [{"action_type": "create_alert", "target_name": "跑鞋"}]}

        class FakeCheckpointer:
            def delete_thread(self, _thread_id: str) -> None:
                pass

        class FakeGraph:
            checkpointer = FakeCheckpointer()

            def stream(self, *_args, **_kwargs):
                yield {"type": "tasks", "data": {"name": "structured_query", "input": {}}}
                yield {
                    "type": "updates",
                    "data": {
                        "structured_query": {
                            "action": "sql",
                            "result": {"columns": ["product_name"], "rows": [{"product_name": "跑鞋"}]},
                            "plan": {"pending_actions": [{"action_type": "create_alert"}]},
                        }
                    },
                }
                yield {"type": "tasks", "data": {"name": "confirm_gate", "input": {}}}
                yield {
                    "type": "updates",
                    "data": {
                        "__interrupt__": (FakeInterrupt(),),
                    },
                }

        with (
            patch.object(chat_service, "SessionLocal", self.session_factory),
            patch.object(chat_service.graph, "get_analysis_graph", return_value=FakeGraph()),
            patch.object(chat_service, "_stream_answer", return_value=iter(["回答完成"])),
            patch.object(
                chat_service.confirmation_service,
                "get_pending_confirmation",
                side_effect=[
                    {"thread_id": "t1", "actions": [{"action_type": "create_alert"}]},
                    None,
                ],
            ),
        ):
            events = list(chat_service.iter_chat_events("排查风险", [], user_id=1))

        action_event = dict(events)["action_state"]
        done_event = dict(events)["done"]
        self.assertIsNotNone(action_event["confirmation"])
        self.assertIn("confirmation", done_event)
        self.assertIsNone(done_event["confirmation"])
        self.assertNotIn("result", done_event)


if __name__ == "__main__":
    unittest.main()
