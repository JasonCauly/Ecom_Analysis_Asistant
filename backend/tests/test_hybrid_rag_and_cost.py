"""进阶加餐 02 离线隔离单测:覆盖 BM25 分词与范围过滤,RRF+Rerank 降级,Token 采集与权限聚合.

运行方式(在 backend 目录激活虚拟环境后执行):
    python -m unittest tests.test_hybrid_rag_and_cost -v
"""

from contextlib import ExitStack, contextmanager
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import get_type_hints
import tempfile
import unittest
from unittest.mock import patch

import chromadb
import httpx
from openai import BadRequestError
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.api import runs as runs_api
from app.common.exceptions import BusinessException
from app.database import Base
from app.mcp_client import client as mcp_client
from app.mcp_server import server as mcp_server
from app.models.run import AgentFeedback, AgentRun, AgentRunStep, AgentRunUsage
from app.models.user import User
from app.multimodal import image_caption
from app.services import (
    chat_service,
    embedding_service,
    llm_service,
    rerank_service,
    run_service,
    semantic_service,
    usage_service,
)
from app.vectorstore import bm25_index, chroma_store


def _make_vec(x: float, y: float = 1.0) -> list[float]:
    """构造非零二维向量,便于控制向量召回排序以检验 BM25 与 RRF 补位效果."""
    return [x, y]


class HybridRagAndCostTests(unittest.TestCase):
    """纯离线隔离验证混合检索,重排降级,Token 采集,跨 MCP 回传与看板隔离."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        root = Path(self._tmpdir.name)
        self.upload_dir = root / "uploads"
        (self.upload_dir / "review_samples").mkdir(parents=True, exist_ok=True)
        self.sample_rel = "/uploads/review_samples/crack.jpg"
        (self.upload_dir / "review_samples" / "crack.jpg").write_bytes(
            b"\xff\xd8\xff\xe0fake-jpeg-bytes"
        )

        # 业务只读测试库：用于验证混合检索回查与晒图原图核验。
        self.biz_engine = create_engine("sqlite:///:memory:")
        self.BizSession = sessionmaker(bind=self.biz_engine, autoflush=False)
        with self.biz_engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE products ("
                    "id INTEGER PRIMARY KEY, name TEXT, category TEXT, "
                    "description TEXT, price REAL)"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE reviews ("
                    "id INTEGER PRIMARY KEY, product_id INTEGER, "
                    "rating INTEGER, content TEXT, img TEXT)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO products (id, name, category, description, price) VALUES "
                    "(4, '保温杯 500ml', '家居', '不锈钢保温杯,型号 SKU-AX3000,支持 6 小时保温', 89.0), "
                    "(9, '防晒霜 SPF50', '美妆', '清爽防晒乳,型号 SKU-AX300,防水防汗', 68.0)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO reviews (id, product_id, rating, content, img) VALUES "
                    "(8, 4, 1, '错误码 E-403 报警,怀疑是次品.', :img), "
                    "(9, 9, 2, '错误码 E-404 提示异常,质感一般.', NULL)"
                ),
                {"img": self.sample_rel},
            )

        # 运行观测测试库：用于验证 Token 落库、明细查询与普通用户/管理员隔离。
        self.obs_engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(
            bind=self.obs_engine,
            tables=[
                User.__table__,
                AgentRun.__table__,
                AgentRunStep.__table__,
                AgentRunUsage.__table__,
                AgentFeedback.__table__,
            ],
        )
        self.ObsSession = sessionmaker(bind=self.obs_engine, autoflush=False)
        with self.ObsSession() as db:
            db.add_all(
                [
                    User(id=1, username="u1", password="x", name="运营甲", role="user", status=1),
                    User(id=2, username="u2", password="x", name="运营乙", role="user", status=1),
                    User(id=3, username="admin", password="x", name="管理员", role="admin", status=1),
                ]
            )
            db.commit()

        self.chroma_client = chromadb.EphemeralClient()
        bm25_index.invalidate_cache()

    def tearDown(self) -> None:
        bm25_index.invalidate_cache()
        self.biz_engine.dispose()
        self.obs_engine.dispose()
        self._tmpdir.cleanup()

    @contextmanager
    def _patch_retrieval(self, embed_fn, collection_name: str):
        """统一注入内存 Chroma,测试只读库,上传目录与模拟向量函数."""
        with ExitStack() as stack:
            for target, attr, value in (
                (image_caption, "UPLOAD_DIR", self.upload_dir),
                (chroma_store.settings, "CHROMA_COLLECTION", collection_name),
                (chroma_store.settings, "EMBEDDING_MODEL", "test-embed"),
                (chroma_store.settings, "EMBEDDING_BASE_URL", "https://embed.test/v1"),
                (semantic_service, "query_engine", self.biz_engine),
                (semantic_service, "QuerySessionLocal", self.BizSession),
                (rerank_service.settings, "RERANK_BASE_URL", ""),
                (rerank_service.settings, "RERANK_API_KEY", ""),
                (rerank_service.settings, "RERANK_MODEL", ""),
            ):
                stack.enter_context(patch.object(target, attr, value))
            stack.enter_context(
                patch.object(chroma_store, "_get_client", return_value=self.chroma_client)
            )
            stack.enter_context(
                patch.object(semantic_service.embedding_service, "embed_texts", side_effect=embed_fn)
            )
            yield

    def test_bm25_tokenizer_precision_and_product_scope_isolation(self) -> None:
        """零依赖分词应保留型号/错误码整串并支持中文双字,且严格遵守 product_ids 范围过滤."""
        # 确保类型注解在 Python 3.12/3.13 立即求值模式下也不会因缺失导入报 NameError。
        self.assertIn("metadata", get_type_hints(chroma_store._build_search_hit))
        tokens = bm25_index.tokenize("型号 SKU-AX3000 报错误码 E-403,保温杯 500ml 次品")
        self.assertIn("sku-ax3000", tokens)
        self.assertIn("ax3000", tokens)
        self.assertIn("e-403", tokens)
        self.assertIn("500ml", tokens)
        self.assertIn("次品", tokens)

        # 刻意让向量返回完全相同的向量，验证 BM25 + RRF 能凭精确型号与错误码把目标排到第 1。
        with (
            self._patch_retrieval(lambda texts: [_make_vec(1.0) for _ in texts], "test_bm25_scope"),
            patch.object(image_caption, "caption_image", return_value="杯盖有明显裂纹"),
        ):
            semantic_service.rebuild_index()

            # 精确规格 500ml 必须排第 1；SKU-AX3000 必须排在 SKU-AX300 之前。
            p_hits = semantic_service.search_ids("500ml", "product", mode="rrf")
            self.assertEqual(p_hits[0]["id"], 4)
            sku_hits = semantic_service.search_ids("SKU-AX3000", "product", mode="rrf")
            self.assertEqual(sku_hits[0]["id"], 4)

            # 精确错误码 E-403 命中 review:8，且回查后仍保留原图核验后的 image_caption。
            r_rows = semantic_service.search_records("E-403 次品", "review")
            self.assertEqual(r_rows[0]["id"], 8)
            self.assertEqual(r_rows[0]["image_caption"], "杯盖有明显裂纹")

            # 显式空商品范围 [] 必须返回 0 条；限定 product_ids=[9] 不得返回商品 4 的评价。
            self.assertEqual(semantic_service.search_ids("E-403", "review", product_ids=[]), [])
            scoped = semantic_service.search_ids("E-403", "review", product_ids=[9], mode="bm25")
            self.assertTrue(all(hit["id"] != 8 for hit in scoped))

    def test_rerank_reorder_and_graceful_fallback_to_rrf(self) -> None:
        """配置重排时应按相关性分重排并采集用量;超时或响应异常时自动降级回 RRF 顺序."""
        with (
            self._patch_retrieval(lambda texts: [_make_vec(1.0) for _ in texts], "test_rerank_flow"),
            patch.object(image_caption, "caption_image", return_value="杯盖有明显裂纹"),
        ):
            semantic_service.rebuild_index()
            rrf_ids = [h["id"] for h in semantic_service.search_ids("保温杯", "product", mode="rrf")]

            # 1. 模拟百炼兼容重排把索引 1 排到首位，并仅返回 total_tokens。
            class FakeResp:
                def raise_for_status(self) -> None:
                    pass

                def json(self) -> dict:
                    return {
                        "results": [
                            {"index": 1, "relevance_score": 0.92},
                            {"index": 0, "relevance_score": 0.15},
                        ],
                        "usage": {"total_tokens": 53},
                    }

            with (
                patch.object(rerank_service.settings, "RERANK_BASE_URL", "https://dashscope.aliyuncs.com/compatible-api/v1"),
                patch.object(rerank_service.settings, "RERANK_API_KEY", "sk-test"),
                patch.object(rerank_service.settings, "RERANK_MODEL", "qwen3-rerank"),
                patch.object(rerank_service.httpx, "post", return_value=FakeResp()) as mock_post,
                usage_service.collect_usages("semantic_query") as usages,
            ):
                reranked = semantic_service.search_ids("保温杯", "product", mode="hybrid")
                self.assertTrue(mock_post.call_args.args[0].endswith("/compatible-api/v1/reranks"))
                self.assertEqual([h["id"] for h in reranked], [rrf_ids[1], rrf_ids[0]])
                self.assertEqual(reranked[0]["score"], 0.92)
                self.assertEqual(len(usages), 1)
                self.assertEqual(usages[0]["call_type"], "rerank")
                self.assertEqual(usages[0]["prompt_tokens"], 53)
                self.assertEqual(usages[0]["total_tokens"], 53)

            # 2. 重排返回条数少于请求上限时，整体降级回 RRF 原序，避免混用不可比较的分数刻度。
            partial_resp = SimpleNamespace(
                raise_for_status=lambda: None,
                json=lambda: {"results": [{"index": 1, "relevance_score": 0.88}]},
            )
            with (
                patch.object(rerank_service.settings, "RERANK_BASE_URL", "https://rerank.test/v1"),
                patch.object(rerank_service.settings, "RERANK_API_KEY", "sk-test"),
                patch.object(rerank_service.settings, "RERANK_MODEL", "qwen3.7-text-rerank"),
                patch.object(rerank_service.httpx, "post", return_value=partial_resp),
            ):
                fallback_partial = semantic_service.search_ids("保温杯", "product", mode="hybrid")
                self.assertEqual([h["id"] for h in fallback_partial], rrf_ids)

            # 3. 重排接口超时、地址非法（InvalidURL）或返回越界 index 时，自动降级回 RRF 顺序；
            #    其中网络超时已发出请求，须记录 1 次 usage_available=0 的调用计数。
            for side_effect in (
                httpx.ReadTimeout("timeout"),
                httpx.InvalidURL("bad port"),
                SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"results": [{"index": 99, "relevance_score": 0.9}]}),
            ):
                with (
                    patch.object(rerank_service.settings, "RERANK_BASE_URL", "https://rerank.test/v1"),
                    patch.object(rerank_service.settings, "RERANK_API_KEY", "sk-test"),
                    patch.object(rerank_service.settings, "RERANK_MODEL", "qwen3.7-text-rerank"),
                    patch.object(
                        rerank_service.httpx,
                        "post",
                        side_effect=side_effect if isinstance(side_effect, Exception) else None,
                        return_value=None if isinstance(side_effect, Exception) else side_effect,
                    ),
                    usage_service.collect_usages("semantic_query") as err_usages,
                ):
                    fallback = semantic_service.search_ids("保温杯", "product", mode="hybrid")
                    self.assertEqual([h["id"] for h in fallback], rrf_ids)
                if isinstance(side_effect, httpx.ReadTimeout):
                    self.assertEqual(len(err_usages), 1)
                    self.assertEqual(err_usages[0]["usage_available"], 0)

    def test_llm_stream_usage_fallback_and_mcp_usage_propagation(self) -> None:
        """覆盖流式 include_usage,400 回退,缺 usage 降级以及跨 MCP 子进程用量回传."""
        # 1. 流式响应末尾 choices=[] 且含 usage，应正确捕获并计算估算费用。
        stream_chunks = [
            SimpleNamespace(
                choices=[SimpleNamespace(delta=SimpleNamespace(content="价格为 89 元"), finish_reason="stop")],
                usage=None,
            ),
            SimpleNamespace(
                choices=[],
                usage=SimpleNamespace(prompt_tokens=100, completion_tokens=50, total_tokens=150),
            ),
        ]

        class FakeStream:
            def __enter__(self):
                return iter(stream_chunks)

            def __exit__(self, *_args):
                return False

        class FakeClient:
            def __init__(self, **_kwargs):
                self.calls = []
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def _create(self, **kwargs):
                self.calls.append(kwargs)
                # 首次带 stream_options 时模拟兼容网关返回 400，验证自动回退无 stream_options 重试。
                if kwargs.get("stream_options"):
                    req = httpx.Request("POST", "https://llm.test/v1/chat/completions")
                    resp = httpx.Response(400, request=req)
                    raise BadRequestError("unsupported stream_options", response=resp, body=None)
                return FakeStream()

        fake_client = FakeClient()
        with (
            patch.object(llm_service.settings, "LLM_BASE_URL", "https://llm.test/v1"),
            patch.object(llm_service.settings, "LLM_API_KEY", "sk-test"),
            patch.object(llm_service.settings, "LLM_MODEL", "deepseek-flash"),
            patch.object(llm_service, "OpenAI", return_value=fake_client),
            usage_service.collect_usages("answering") as usages,
        ):
            text_out = "".join(llm_service.stream_text("sys", "user"))

        self.assertEqual(text_out, "价格为 89 元")
        self.assertEqual(len(fake_client.calls), 2)
        self.assertEqual(usages[0]["step_name"], "answering")
        self.assertEqual(usages[0]["total_tokens"], 150)
        self.assertEqual(usages[0]["usage_available"], 1)

        # 2. 流式触发 finish_reason="length" 时仍须读取末尾 usage 分块后再抛错。
        length_chunks = [
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="截断"), finish_reason="length")], usage=None),
            SimpleNamespace(choices=[], usage=SimpleNamespace(prompt_tokens=10, completion_tokens=8, total_tokens=18)),
        ]

        class LengthStream:
            def __enter__(self):
                return iter(length_chunks)

            def __exit__(self, *_args):
                return False

        class LengthClient:
            def __init__(self, **_kwargs):
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=lambda **_kw: LengthStream()))

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        with (
            patch.object(llm_service.settings, "LLM_BASE_URL", "https://llm.test/v1"),
            patch.object(llm_service.settings, "LLM_API_KEY", "sk-test"),
            patch.object(llm_service.settings, "LLM_MODEL", "deepseek-flash"),
            patch.object(llm_service, "OpenAI", return_value=LengthClient()),
            usage_service.collect_usages("answering") as length_usages,
        ):
            with self.assertRaises(ValueError):
                list(llm_service.stream_text("sys", "user"))
        self.assertEqual(length_usages[0]["total_tokens"], 18)
        self.assertEqual(length_usages[0]["usage_available"], 1)

        # 3. 上游不返回 usage 时，降级记 0 且 usage_available=0。
        missing_rec = usage_service.record_usage(call_type="llm", model_name="custom-llm", usage=None)
        self.assertEqual((missing_rec["total_tokens"], missing_rec["usage_available"]), (0, 0))
        self.assertEqual(missing_rec["estimated_cost"], "0.000000")

        # 3. MCP 服务端失败路径也必须把已消耗的模型用量附在 _usage 中，并由客户端回传到主进程作用域。
        def failing_tool() -> dict:
            usage_service.record_usage(
                call_type="llm",
                model_name="deepseek-flash",
                usage={"prompt_tokens": 200, "completion_tokens": 40, "total_tokens": 240},
            )
            raise ValueError("只读 SQL 校验失败")

        call_result = mcp_server._run_tool(failing_tool)
        parsed = mcp_client.parse_tool_result(call_result)
        self.assertFalse(parsed["ok"])
        self.assertEqual(len(parsed["_usage"]), 1)

        async def fake_async_call(_tool_name: str, _args: dict) -> dict:
            return parsed

        with (
            patch.object(mcp_client, "_call_tool_async", side_effect=fake_async_call),
            usage_service.collect_usages("structured_query") as parent_usages,
        ):
            with self.assertRaises(ValueError):
                mcp_client.call_tool(mcp_client.TOOL_MYSQL, {"question": "删表"})
        self.assertEqual(len(parent_usages), 1)
        self.assertEqual(parent_usages[0]["step_name"], "structured_query")
        self.assertEqual(parent_usages[0]["total_tokens"], 240)

    def test_cost_aggregation_user_isolation_and_failed_run_usage_flush(self) -> None:
        """验证成本聚合,跨用户 404 隔离,普通用户强制只看本人,管理员全站视角及失败运行不丢用量."""
        with self.ObsSession() as db:
            r1 = run_service.create_run(db, thread_id="1" * 32, question="用户1查询", user_id=1)
            usage_service.add_usages(
                db,
                r1.id,
                [
                    usage_service.record_usage(
                        call_type="llm",
                        model_name="deepseek-flash",
                        step_name="prepare_question",
                        usage={"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500},
                    ),
                    usage_service.record_usage(
                        call_type="embedding",
                        model_name="qwen3.7-text-embedding-flash",
                        step_name="semantic_query",
                        usage={"prompt_tokens": 200, "total_tokens": 200},
                    ),
                ],
            )
            run_service.finish_run(db, r1.id, status="success", route="semantic_review", elapsed_ms=300)

            r2 = run_service.create_run(db, thread_id="2" * 32, question="用户2查询", user_id=2)
            usage_service.add_usages(
                db,
                r2.id,
                [
                    usage_service.record_usage(
                        call_type="llm",
                        model_name="deepseek-flash",
                        step_name="answering",
                        usage=None,
                    )
                ],
            )
            run_service.finish_run(db, r2.id, status="success", route="sql", elapsed_ms=200)

            # 列表与详情聚合正确；跨用户访问他人详情仍返回 404。
            page = run_service.list_runs(db, user_id=1)
            self.assertEqual(page.list[0]["total_tokens"], 1700)
            self.assertEqual(page.list[0]["model_calls"], 2)
            detail = run_service.get_run_detail(db, r1.id, user_id=1)
            self.assertEqual(len(detail["usages"]), 2)
            self.assertGreater(detail["estimated_cost"], 0.0)
            with self.assertRaises(BusinessException) as ctx:
                run_service.get_run_detail(db, r1.id, user_id=2)
            self.assertEqual(ctx.exception.code, 404)

            # 接口层：普通用户即使传 only_mine=False 也强制只统计本人；管理员可看全站。
            user1 = db.get(User, 1)
            admin = db.get(User, 3)
            u1_resp = runs_api.get_stats(current_user=user1, db=db, only_mine=False, trend_days=14)
            admin_resp = runs_api.get_stats(current_user=admin, db=db, only_mine=False, trend_days=14)
            self.assertEqual(u1_resp.data["cards"]["total_tokens"], 1700)
            self.assertEqual(u1_resp.data["cards"]["model_calls"], 2)
            self.assertEqual(admin_resp.data["cards"]["model_calls"], 3)
            self.assertEqual(admin_resp.data["cards"]["missing_usage_calls"], 1)
            # 仅含缺失 usage 的 r2 不计入单次平均 Token 分母，管理员平均应仍为 1700。
            self.assertEqual(admin_resp.data["cards"]["avg_tokens_per_run"], 1700)

        # 验证图节点在执行中抛出异常时，chat_service 仍将已采集的 Token 刷入数据库。
        class FakeCheckpointer:
            def delete_thread(self, _thread_id: str) -> None:
                pass

        class FailingGraph:
            checkpointer = FakeCheckpointer()

            def stream(self, *_args, **_kwargs):
                yield {"type": "tasks", "data": {"name": "structured_query", "input": {}}}
                usage_service.record_usage(
                    call_type="llm",
                    model_name="deepseek-flash",
                    usage={"prompt_tokens": 300, "completion_tokens": 100, "total_tokens": 400},
                )
                raise ValueError("模拟 SQL 失败")

        with (
            patch.object(chat_service, "SessionLocal", self.ObsSession),
            patch.object(chat_service, "query_engine", None),
            patch.object(chat_service.graph, "get_analysis_graph", return_value=FailingGraph()),
        ):
            events = list(chat_service.iter_chat_events("查询商品价格", [], user_id=1))

        failed_run_id = events[-1][1]["run_id"]
        with self.ObsSession() as db:
            failed_detail = run_service.get_run_detail(db, failed_run_id, user_id=1)
        self.assertEqual(failed_detail["status"], "error")
        self.assertEqual(failed_detail["total_tokens"], 400)
        self.assertEqual(failed_detail["usages"][0]["step_name"], "structured_query")


if __name__ == "__main__":
    unittest.main()
