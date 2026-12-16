"""第 22 节多模态晒图检索边界与回归隔离测试(临时目录 + 内存 SQLite + 局部 mock).

运行方式(在 backend 目录激活虚拟环境后执行):
    python -m unittest tests.test_multimodal -v
"""

import json
import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest.mock import patch

import chromadb
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.agent import nodes, relevance
from app.mcp_server import tools as mcp_tools
from app.multimodal import image_caption
from app.services import action_decision, semantic_service
from app.vectorstore import chroma_store


def _make_vector(seed: float) -> list[float]:
    """构造固定 4 维非零单位近似向量,供隔离测试校验 Chroma 写入与召回."""
    return [seed, 1.0, 0.5, 0.25]


class MultimodalBoundaryTests(unittest.TestCase):
    """覆盖原图安全核验,魔数校验,描述缓存,Chroma 增量同步,MCP 透传与动作计数限制."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        root = Path(self._tmpdir.name)
        self.upload_dir = root / "uploads"
        (self.upload_dir / "review_samples").mkdir(parents=True, exist_ok=True)
        self.cache_dir = root / "image-captions"

        self.sample_rel = "/uploads/review_samples/sample.jpg"
        self.sample_file = self.upload_dir / "review_samples" / "sample.jpg"
        self.sample_file.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg-bytes-v1")

        # 搭建内存 SQLite，模拟 products 与 reviews 只读查询表结构。
        self.engine = create_engine("sqlite:///:memory:")
        self.Session = sessionmaker(bind=self.engine, autoflush=False)
        with self.engine.begin() as conn:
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
                    "INSERT INTO products (id, name, category, description, price) "
                    "VALUES (3, '静音蓝牙耳机', '数码', '主动降噪无线耳机', 199.0)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO reviews (id, product_id, rating, content, img) VALUES "
                    "(8, 3, 1, '右耳没有声音,怀疑是次品.', :img), "
                    "(9, 3, 2, '降噪一般,地铁里基本听不清.', NULL)"
                ),
                {"img": self.sample_rel},
            )

        self.chroma_client = chromadb.EphemeralClient()

    def tearDown(self) -> None:
        self.engine.dispose()
        self._tmpdir.cleanup()

    @contextmanager
    def _patch_pipeline(self, embed_fn, collection_name: str):
        """统一注入测试目录,内存库,独立集合名与模拟向量函数,避免每个用例重复 12 层 patch."""
        with ExitStack() as stack:
            for target, attr, value in (
                (image_caption, "UPLOAD_DIR", self.upload_dir),
                (image_caption, "CACHE_DIR", self.cache_dir),
                (image_caption.settings, "VISION_BASE_URL", "https://vision.test/v1"),
                (image_caption.settings, "VISION_MODEL", "qwen3.7-flash"),
                (chroma_store.settings, "CHROMA_COLLECTION", collection_name),
                (chroma_store.settings, "EMBEDDING_MODEL", "test-embed"),
                (chroma_store.settings, "EMBEDDING_BASE_URL", "https://embed.test/v1"),
                (semantic_service, "query_engine", self.engine),
                (semantic_service, "QuerySessionLocal", self.Session),
            ):
                stack.enter_context(patch.object(target, attr, value))
            stack.enter_context(
                patch.object(chroma_store, "_get_client", return_value=self.chroma_client)
            )
            stack.enter_context(
                patch.object(semantic_service.embedding_service, "embed_texts", side_effect=embed_fn)
            )
            yield

    def test_image_path_security_and_limits(self) -> None:
        """拒绝远程 URL,目录穿越,非图片后缀,假后缀魔数,空文件与超 5MB 文件."""
        outside = Path(self._tmpdir.name) / "secret.jpg"
        outside.write_bytes(b"\xff\xd8\xffsecret")
        pdf_file = self.upload_dir / "review_samples" / "doc.pdf"
        pdf_file.write_bytes(b"%PDF-1.4")
        fake_jpg = self.upload_dir / "review_samples" / "fake.jpg"
        fake_jpg.write_bytes(b"plain text pretending to be jpeg")
        empty_file = self.upload_dir / "review_samples" / "empty.jpg"
        empty_file.write_bytes(b"")
        big_file = self.upload_dir / "review_samples" / "big.jpg"
        big_file.write_bytes(b"\xff\xd8\xff" + b"a" * image_caption.MAX_IMAGE_BYTES)

        with patch.object(image_caption, "UPLOAD_DIR", self.upload_dir):
            for bad_path in (
                "https://example.com/a.jpg",
                "/uploads/../secret.jpg",
                "/uploads/C:/Windows/win.ini",
                "/uploads/\\server\\share\\a.jpg",
                "/uploads/review_samples/missing.jpg",
                "/uploads/review_samples/doc.pdf",
                "/uploads/review_samples/fake.jpg",
                "/uploads/review_samples/empty.jpg",
                "/uploads/review_samples/big.jpg",
            ):
                with self.assertRaises(ValueError, msg=f"应拒绝非法路径:{bad_path}"):
                    image_caption.load_verified_image(bad_path)

            file_path, raw, digest = image_caption.load_verified_image(self.sample_rel)
            self.assertEqual(file_path, self.sample_file.resolve())
            self.assertEqual(raw, b"\xff\xd8\xff\xe0fake-jpeg-bytes-v1")
            self.assertEqual(len(digest), 64)

            # 历史上传中偶见 JPEG 内容保存为 .png 后缀：魔数识别为真实图片应放行并识别为 image/jpeg。
            jpeg_as_png = self.upload_dir / "review_samples" / "legacy.png"
            jpeg_as_png.write_bytes(b"\xff\xd8\xff\xe0real-jpeg-with-png-suffix")
            _, legacy_raw, _ = image_caption.load_verified_image("/uploads/review_samples/legacy.png")
            self.assertEqual(image_caption.detect_image_mime(legacy_raw), "image/jpeg")

    def test_caption_cache_hit_invalidation_and_corrupt_rejection(self) -> None:
        """同图同配置命中缓存不重复调视觉模型;原图或模型变更重新生成;坏缓存抛错."""
        with (
            patch.object(image_caption, "UPLOAD_DIR", self.upload_dir),
            patch.object(image_caption, "CACHE_DIR", self.cache_dir),
            patch.object(image_caption.settings, "VISION_BASE_URL", "https://vision.test/v1"),
            patch.object(image_caption.settings, "VISION_MODEL", "qwen3.7-flash"),
            patch.object(
                image_caption, "caption_image", return_value="黑色蓝牙耳机外壳沿接缝裂开"
            ) as mock_caption,
        ):
            first = image_caption.describe_for_index(self.sample_rel)
            second = image_caption.describe_for_index(self.sample_rel)
            self.assertEqual(mock_caption.call_count, 1)
            self.assertEqual(first, second)
            self.assertEqual(list(self.cache_dir.glob("*.tmp")), [])

            # 同名原图内容变化后，摘要改变必须触发重新描述。
            self.sample_file.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg-bytes-v2")
            third = image_caption.describe_for_index(self.sample_rel)
            self.assertEqual(mock_caption.call_count, 2)
            self.assertNotEqual(first["image_sha256"], third["image_sha256"])

            # 损坏缓存文件必须抛错，不能把坏内容当有效描述返回。
            cache_file = image_caption._cache_file_path(third["image_sha256"])
            cache_file.write_text('{"caption": ""}', encoding="utf-8")
            with self.assertRaises(ValueError):
                image_caption.describe_for_index(self.sample_rel)

    def test_incremental_sync_skips_unchanged_clears_removed_img_and_guards_empty(self) -> None:
        """增量同步跳过未变更评价,单图失败降级保留文字,去图后清除旧元数据,空列表不扩全库."""
        embed_calls: list[list[str]] = []

        def fake_embed(texts: list[str]) -> list[list[float]]:
            embed_calls.append(list(texts))
            return [_make_vector(float(idx + 1)) for idx in range(len(texts))]

        with self._patch_pipeline(fake_embed, collection_name="test_ecom_sync"):
            # 1. 先模拟无视觉配置时的全量基础索引（3 条：1 商品 + 2 纯文字评价）。
            with patch.object(
                image_caption, "caption_image", side_effect=ValueError("未配置视觉模型")
            ):
                total = semantic_service.rebuild_index()
            self.assertEqual(total, 3)
            embed_calls.clear()

            # 2. 空列表显式传入必须返回零变更，绝不扩大为全表扫描。
            empty_stat = semantic_service.sync_review_index([])
            self.assertEqual(empty_stat["checked"], 0)
            self.assertEqual(len(embed_calls), 0)

            # 3. 启用视觉描述后执行增量同步：仅评价 8 变更，评价 9 未变被跳过（仅向量化 1 条）。
            with patch.object(
                image_caption, "caption_image", return_value="黑色蓝牙耳机外壳沿接缝裂开"
            ):
                stat1 = semantic_service.sync_review_index()
                self.assertEqual(
                    stat1,
                    {
                        "checked": 2,
                        "upserted": 1,
                        "skipped": 1,
                        "deleted": 0,
                        "failed_images": [],
                    },
                )
                self.assertEqual(len(embed_calls), 1)
                self.assertEqual(len(embed_calls[0]), 1)
                self.assertIn("晒图描述:黑色蓝牙耳机外壳沿接缝裂开", embed_calls[0][0])

                # 4. 重复执行增量同步完全幂等：0 次向量调用、0 次写入。
                embed_calls.clear()
                stat2 = semantic_service.sync_review_index()
                self.assertEqual(stat2["upserted"], 0)
                self.assertEqual(stat2["skipped"], 2)
                self.assertEqual(len(embed_calls), 0)

            # 5. 移除评价 8 的图片后再增量同步：旧晒图元数据必须被彻底清除。
            with self.engine.begin() as conn:
                conn.execute(text("UPDATE reviews SET img = NULL WHERE id = 8"))
            stat3 = semantic_service.sync_review_index([8])
            self.assertEqual(stat3["upserted"], 1)
            snap = chroma_store.get_review_snapshot(
                chroma_store.open_collection(), doc_ids=["review:8"]
            )
            self.assertNotIn("image_caption", snap["review:8"][1])
            self.assertNotIn("image_sha256", snap["review:8"][1])

            # 6. 向量模型配置变更时，增量同步必须拒绝混写。
            with patch.object(chroma_store.settings, "EMBEDDING_MODEL", "another-embed"):
                with self.assertRaises(ValueError):
                    semantic_service.sync_review_index()

    def test_verify_caption_mcp_passthrough_and_relevance_with_caption(self) -> None:
        """原图一致时 MCP 透传晒图描述并送入主题核对;原图被替换后回查必须丢弃旧描述."""
        with (
            self._patch_pipeline(
                lambda texts: [_make_vector(1.0) for _ in texts],
                collection_name="test_ecom_verify",
            ),
            patch.object(
                image_caption, "caption_image", return_value="黑色蓝牙耳机外壳沿接缝裂开"
            ),
        ):
            semantic_service.rebuild_index()

            # 原图完好时，MCP query_chroma 应返回核验后的 image_caption 与 img。
            mcp_payload = mcp_tools.query_chroma("耳机外壳裂开", kind="review")
            rows_by_id = {row["id"]: row for row in mcp_payload["rows"]}
            self.assertEqual(
                rows_by_id[8]["image_caption"], "黑色蓝牙耳机外壳沿接缝裂开"
            )
            self.assertEqual(rows_by_id[8]["img"], self.sample_rel)

            # 主题核对必须将 image_caption 拼入待核对文本，并只保留模型通过的 ID。
            captured_prompts: list[str] = []

            def fake_complete(_sys: str, user_prompt: str) -> str:
                captured_prompts.append(user_prompt)
                return json.dumps({"relevant_ids": [8]})

            with patch.object(
                relevance.llm_service, "complete_text", side_effect=fake_complete
            ):
                kept = relevance.filter_relevant_rows(
                    "哪些晒图里有耳机外壳裂开", "review", mcp_payload["rows"]
                )
            self.assertEqual([item["id"] for item in kept], [8])
            self.assertIn("晒图描述:黑色蓝牙耳机外壳沿接缝裂开", captured_prompts[0])

            # 磁盘同名图片内容被替换后，二次核验必须丢弃旧描述，不再返回过期 image_caption。
            self.sample_file.write_bytes(b"\xff\xd8\xff\xe0replaced-other-image")
            stale_payload = mcp_tools.query_chroma("耳机外壳裂开", kind="review")
            stale_by_id = {row["id"]: row for row in stale_payload["rows"]}
            self.assertNotIn("image_caption", stale_by_id[8])

    def test_multimodal_evidence_merge_does_not_double_count_actions(self) -> None:
        """带晒图的低分评价同时被 SQL 与语义命中时,合并后仍只计 1 条,不抬高动作等级."""
        state = {
            "sql_reviews": [
                {
                    "id": 8,
                    "product_id": 3,
                    "product_name": "静音蓝牙耳机",
                    "rating": 1,
                    "content": "右耳没有声音,怀疑是次品.",
                    "img": self.sample_rel,
                }
            ],
            "semantic_rows": [
                {
                    "id": 8,
                    "product_id": 3,
                    "product_name": "静音蓝牙耳机",
                    "rating": 1,
                    "content": "右耳没有声音,怀疑是次品.",
                    "img": self.sample_rel,
                    "image_caption": "黑色蓝牙耳机外壳沿接缝裂开",
                }
            ],
        }
        merged = nodes.node_build_evidence(state)["evidence"]
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["sources"], ["sql", "semantic"])
        self.assertEqual(merged[0]["image_caption"], "黑色蓝牙耳机外壳沿接缝裂开")

        plan = action_decision.decide_actions("静音蓝牙耳机有哪些问题评价", merged)
        self.assertEqual(plan["low_rating_counts"], {"3": 1})
        self.assertEqual(plan["risk_level"], "low")
        self.assertFalse(plan["need_human_confirm"])
        self.assertEqual([a["type"] for a in plan["pending_actions"]], ["write_report"])

    def test_prepare_result_keeps_caption_column_when_first_row_has_no_image(self) -> None:
        """首行无晒图描述而次行有描述时,结果列名仍必须保留 image_caption."""
        state = {
            "action": "semantic_review",
            "sql": "",
            "truncated": False,
            "rows": [
                {"id": 9, "product_name": "静音蓝牙耳机", "rating": 2, "content": "降噪一般", "img": None},
                {
                    "id": 8,
                    "product_name": "静音蓝牙耳机",
                    "rating": 1,
                    "content": "右耳没有声音",
                    "img": self.sample_rel,
                    "image_caption": "黑色蓝牙耳机外壳沿接缝裂开",
                },
            ],
        }
        prepared = nodes.node_prepare_result(state)["result"]
        self.assertIn("image_caption", prepared["columns"])
        self.assertEqual(
            prepared["columns"],
            ["id", "product_name", "rating", "content", "img", "image_caption"],
        )


if __name__ == "__main__":
    unittest.main()
