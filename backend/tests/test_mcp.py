"""MCP Server 与 stdio Client 联调及离线边界测试."""

import asyncio
import unittest
from contextlib import nullcontext
from decimal import Decimal
from unittest.mock import patch

from mcp import ClientSession
from mcp.client.stdio import stdio_client
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.common.exceptions import BusinessException
from app.database import Base
from app.mcp_client import client as mcp_client
from app.mcp_server import tools as mcp_tools
from app.models.run import AgentRun
from app.models.user import User
from app.services import nl2sql_service, run_service


class McpLiveStdioTests(unittest.TestCase):
    """通过真实 stdio 子进程核对工具注册,参数校验,空范围防护与写操作拒绝."""

    def test_list_registered_tools(self) -> None:
        """建立一次真实 stdio 会话,确认服务端注册了 3 个只读工具."""
        async def list_names() -> list[str]:
            async with stdio_client(mcp_client.server_params()) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    return [tool.name for tool in (await session.list_tools()).tools]

        names = asyncio.run(list_names())
        self.assertEqual(
            set(names),
            {mcp_client.TOOL_MYSQL, mcp_client.TOOL_CHROMA, mcp_client.TOOL_LOGS},
        )

    def test_query_logs_filters_by_user_id(self) -> None:
        """按 user_id 查询历史运行时,返回记录只能属于该用户."""
        runs = mcp_client.query_logs(user_id=2, keyword="轻云运动跑鞋", limit=5)
        self.assertIsInstance(runs, list)
        self.assertTrue(all(item["user_id"] == 2 for item in runs))

    def test_invalid_tool_arguments_raise_value_error(self) -> None:
        """越界 limit=0 与布尔值 user_id=True 必须在客户端还原为 ValueError,不误报 500."""
        for bad_args in ({"user_id": 2, "limit": 0}, {"user_id": True, "limit": 5}):
            with self.subTest(bad_args=bad_args):
                with self.assertRaises(ValueError):
                    mcp_client.call_tool(mcp_client.TOOL_LOGS, bad_args)

    def test_empty_product_ids_returns_zero_rows(self) -> None:
        """显式传入空商品范围 product_ids=[] 时直接返回 0 条,绝不放宽成全库检索."""
        rows = mcp_client.query_chroma("尺码偏大", "review", product_ids=[])
        self.assertEqual(rows, [])

    def test_write_sql_request_is_rejected_with_value_error(self) -> None:
        """企图修改商品价格的写操作请求必须经 MCP 通道抛出明确的写拒绝 ValueError."""
        with self.assertRaises(ValueError) as ctx:
            mcp_client.query_mysql("把所有商品价格改成1元")
        self.assertNotIn("请配置只读查询数据库连接", str(ctx.exception))


class McpBoundaryTests(unittest.TestCase):
    """纯离线隔离验证 % 字面匹配,1054 未知列修复,白名单拒绝与超时 504 恢复."""

    def test_query_logs_user_isolation_and_literal_percent(self) -> None:
        """两个用户各有含 % 的记录时,按 user_id 严格隔离且 % 按字面字符匹配."""
        engine = create_engine("sqlite://")
        Base.metadata.create_all(bind=engine, tables=[User.__table__, AgentRun.__table__])
        test_session = sessionmaker(bind=engine, autoflush=False)
        try:
            with test_session() as db:
                db.add_all(
                    [
                        User(id=1, username="u1", password="x", name="甲", role="user", status=1),
                        User(id=2, username="u2", password="x", name="乙", role="user", status=1),
                    ]
                )
                db.commit()
                run_service.create_run(db, thread_id="a" * 32, question="轻云跑鞋评价", user_id=1)
                r1_pct_id = run_service.create_run(db, thread_id="b" * 32, question="折扣100%商品", user_id=1).id
                r2_pct_id = run_service.create_run(db, thread_id="c" * 32, question="100%他人记录", user_id=2).id

            with patch.object(mcp_tools, "SessionLocal", test_session):
                u1_ids = [r["id"] for r in mcp_tools.query_logs(user_id=1, keyword="%", limit=10)["runs"]]
                u2_ids = [r["id"] for r in mcp_tools.query_logs(user_id=2, keyword="%", limit=10)["runs"]]
            self.assertEqual(u1_ids, [r1_pct_id])
            self.assertEqual(u2_ids, [r2_pct_id])
        finally:
            engine.dispose()

    def test_query_mysql_unknown_column_repair_and_decimal_serialization(self) -> None:
        """首次执行报未知列 1054 时自动修正并重试一次,且 Decimal 金额转为十进制文本."""
        def fake_gen(question: str, failed_sql: str | None = None) -> str:
            return "SELECT bad_col FROM products" if failed_sql is None else "SELECT id, price FROM products LIMIT 1"

        def fake_exec(db, sql: str):
            if "bad_col" in sql:
                raise nl2sql_service.UnknownColumnError("SQL 引用了不存在的列")
            return sql, [{"id": 1, "price": Decimal("299.00")}], False

        with (
            patch.object(mcp_tools, "query_engine", object()),
            patch.object(mcp_tools, "QuerySessionLocal", nullcontext),
            patch.object(nl2sql_service, "generate_sql", side_effect=fake_gen),
            patch.object(nl2sql_service, "execute_select", side_effect=fake_exec),
        ):
            repaired = mcp_tools.query_mysql("查商品价格")
        self.assertEqual(repaired["rows"][0]["price"], "299.00")

    def test_call_tool_rejects_non_whitelist_tool(self) -> None:
        """客户端调用未在白名单中的工具名时直接抛 ValueError."""
        with self.assertRaises(ValueError) as ctx:
            mcp_client.call_tool("drop_table_tool", {})
        self.assertIn("drop_table_tool", str(ctx.exception))

    def test_call_tool_timeout_returns_504_and_recovers(self) -> None:
        """调用超时返回业务 504,且下一次调用可正常恢复(纯离线不依赖 MySQL)."""
        calls = 0

        async def fake_call(_tool_name: str, _args: dict):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise TimeoutError("MCP 工具调用超时")
            return {"ok": True, "runs": []}

        with patch.object(mcp_client, "_call_tool_async", side_effect=fake_call):
            with self.assertRaises(BusinessException) as ctx:
                mcp_client.query_logs(user_id=2)
            self.assertEqual(ctx.exception.code, 504)
            self.assertEqual(mcp_client.query_logs(user_id=2, limit=1), [])


if __name__ == "__main__":
    unittest.main()
