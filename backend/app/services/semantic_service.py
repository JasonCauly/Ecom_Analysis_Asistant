import logging
from collections.abc import Mapping
from typing import Any

from sqlalchemy import bindparam, text

from app.database import QuerySessionLocal, query_engine
from app.multimodal import image_caption
from app.services import embedding_service, rerank_service
from app.vectorstore import bm25_index, chroma_store

logger = logging.getLogger(__name__)

EMBEDDING_BATCH_SIZE = 16
TOP_K = 5
CANDIDATE_K = 15  # 混合检索时向量与 BM25 各自先取前 15 条候选再融合重排。
RRF_K = 60  # RRF 倒数排名融合平滑常数，降低单一通路极端排名的偏移。

# 全量重建与增量同步共用同一条评价查询前缀，避免字段定义分散多处。
_REVIEW_INDEX_SQL = (
    "SELECT r.id, r.product_id, p.name, r.content, r.img "
    "FROM reviews AS r JOIN products AS p ON p.id = r.product_id "
)


def _build_review_document(
    review: Mapping[str, Any], failed_ids: list[int] | None = None,
) -> chroma_store.IndexDocument:
    """将单条评价的正文与已核验晒图描述拼成同一份索引文档."""
    picture: dict[str, str] = {}
    if review.get("img"):
        # 单张图片核验或视觉模型调用失败时，保留该评价的文字部分，不阻断整批索引。
        try:
            picture = image_caption.describe_for_index(review["img"])
        except Exception:
            logger.exception("评价 %s 的晒图描述失败,降级保留文字", review["id"])
            if failed_ids is not None:
                failed_ids.append(review["id"])

    picture_text = f";晒图描述:{picture['image_caption']}" if picture else ""
    metadata: dict[str, Any] = {
        "doc_type": "review",
        "business_id": review["id"],
        "product_id": review["product_id"],
    }
    # 无有效晒图时，当前文档省略晒图字段；增量写入时由 upsert_documents() 显式传 None 清除旧键。
    metadata.update(picture)
    return {
        "id": f"review:{review['id']}",
        "text": f"商品:{review['name']};评价{review['content']}{picture_text}",
        "metadata": metadata,
    }


def _embed_in_batches(documents: list[chroma_store.IndexDocument]) -> list[list[float]]:
    """按固定批次调用向量模型,并校验返回向量数量与文档一致."""
    vectors: list[list[float]] = []
    for start in range(0, len(documents), EMBEDDING_BATCH_SIZE):
        batch = documents[start : start + EMBEDDING_BATCH_SIZE]
        batch_vectors = embedding_service.embed_texts([item["text"] for item in batch])
        if len(batch_vectors) != len(batch):
            raise ValueError("向量服务返回数量与待索引文档数量不一致")
        vectors.extend(batch_vectors)
    return vectors


def rebuild_index() -> int:
    """读取全部商品和评价(含晒图描述),全量重建向量集合."""
    if query_engine is None:
        raise ValueError("请先配置 QUERY_DATABASE_URL")

    with QuerySessionLocal() as db:
        products = db.execute(
            text("SELECT id, name, category, description FROM products ORDER BY id")
        ).mappings().all()
        reviews = db.execute(text(_REVIEW_INDEX_SQL + "ORDER BY r.id")).mappings().all()

    documents: list[chroma_store.IndexDocument] = []
    for product in products:
        documents.append(
            {
                "id": f"product:{product['id']}",
                "text": (
                    f"商品:{product['name']};类目:{product['category']};"
                    f"描述:{product['description']}"
                ),
                "metadata": {
                    "doc_type": "product",
                    "business_id": product["id"],
                    "product_id": product["id"],
                },
            }
        )
    for review in reviews:
        documents.append(_build_review_document(review))
    if not documents:
        raise ValueError("没有可建立索引的商品或评价")

    vectors = _embed_in_batches(documents)
    return chroma_store.replace_documents(documents, vectors)


def sync_review_index(review_ids: list[int] | None = None) -> dict[str, Any]:
    """按评价内容与晒图摘要增量更新 Chroma 评价索引,跳过未变更文档."""
    if query_engine is None:
        raise ValueError("请先配置 QUERY_DATABASE_URL")

    # 显式传入空列表表示无需同步任何评价，绝不能放宽为扫描全表。
    if review_ids == []:
        return {
            "checked": 0,
            "upserted": 0,
            "skipped": 0,
            "deleted": 0,
            "failed_images": [],
        }

    # 先校验已有集合就绪且向量模型未变更，避免不同模型维度混写入同一集合。
    collection = chroma_store.open_collection()

    target_ids: list[int] | None = None
    if review_ids is not None:
        # 先校验每个元素都为严格正整数（排除 0、负数和布尔值），再按原顺序去重。
        if any(type(item) is not int or item <= 0 for item in review_ids):
            raise ValueError("评价 ID 列表必须为正整数")
        target_ids = list(dict.fromkeys(review_ids))

    with QuerySessionLocal() as db:
        if target_ids is None:
            reviews = db.execute(text(_REVIEW_INDEX_SQL + "ORDER BY r.id")).mappings().all()
        else:
            # 指定评价 ID 时只查目标记录；expanding=True 把列表安全展开为 IN (?, ...) 绑定参数。
            stmt = text(_REVIEW_INDEX_SQL + "WHERE r.id IN :ids ORDER BY r.id").bindparams(
                bindparam("ids", expanding=True)
            )
            reviews = db.execute(stmt, {"ids": target_ids}).mappings().all()

    # 只从 Chroma 取出本次同步范围内已有的文本和元数据快照，用于逐条比对是否变化。
    doc_ids = None if target_ids is None else [f"review:{item}" for item in target_ids]
    existing = chroma_store.get_review_snapshot(collection, doc_ids=doc_ids)

    failed_images: list[int] = []
    changed_docs: list[chroma_store.IndexDocument] = []
    skipped = 0
    current_doc_ids: set[str] = set()

    for review in reviews:
        doc = _build_review_document(review, failed_ids=failed_images)
        doc_id = doc["id"]
        current_doc_ids.add(doc_id)
        # 文本和元数据与 Chroma 已有记录完全一致时直接跳过，不调向量模型也不覆盖写入。
        if existing.get(doc_id) == (doc["text"], dict(doc["metadata"])):
            skipped += 1
            continue
        changed_docs.append(doc)

    # 仅对新增或发生变化的评价生成向量并写入 Chroma，未变评价 0 次向量开销。
    upserted = 0
    if changed_docs:
        vectors = _embed_in_batches(changed_docs)
        upserted = chroma_store.upsert_documents(collection, changed_docs, vectors)

    # 找出本次核对范围内、Chroma 中仍存在但 MySQL 已删除的评价并清理（不动商品文档）。
    stale_ids = sorted(doc_id for doc_id in existing if doc_id not in current_doc_ids)
    deleted = chroma_store.delete_documents(collection, stale_ids)

    return {
        "checked": len(reviews),
        "upserted": upserted,
        "skipped": skipped,
        "deleted": deleted,
        "failed_images": failed_images,
    }


# 两条回查 SQL 固定不变，用 :ids 占位符接收候选 ID 列表；占位符由 SQLAlchemy 绑定，不做字符串拼接。
DETAIL_SQL = {
    # 商品：名称、类目、描述与价格。
    "product": "SELECT id, name, category, description, price FROM products WHERE id IN :ids",
    # 评价：带上所属商品名与当前图片路径，便于回查核验晒图是否仍与索引一致。
    "review": (
        "SELECT r.id, r.product_id, p.name AS product_name, r.rating, r.content, r.img "
        "FROM reviews AS r JOIN products AS p ON p.id = r.product_id WHERE r.id IN :ids"
    ),
}


def _merge_hit_fields(
    merged: dict[int, chroma_store.SearchHit], doc_id: int, hit: chroma_store.SearchHit
) -> None:
    """合并同一文档在多路召回中的文本与晒图元数据,防止任一通路字段缺失."""
    if doc_id not in merged:
        merged[doc_id] = dict(hit)
        return
    target = merged[doc_id]
    for key in ("text", *chroma_store.IMAGE_METADATA_KEYS):
        if key not in target and key in hit:
            target[key] = hit[key]


def fuse_rrf(
    vector_hits: list[chroma_store.SearchHit],
    bm25_hits: list[chroma_store.SearchHit],
    top_k: int = CANDIDATE_K,
) -> list[chroma_store.SearchHit]:
    """用倒数排名融合(RRF)合并向量与 BM25 候选,保留晒图元数据与索引原文."""
    scores: dict[int, float] = {}
    merged: dict[int, chroma_store.SearchHit] = {}

    # 遍历向量与 BM25 两路候选，仅用名次 rank 计算倒数分，规避余弦分与 BM25 分量纲不同的问题。
    for channel_hits in (vector_hits, bm25_hits):
        for rank, hit in enumerate(channel_hits, start=1):
            doc_id = hit["id"]
            # 双路都命中的文档会累加两路倒数排名分，自然排在仅单路沾边的候选前面。
            scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (RRF_K + rank)
            # 去重合并时补齐原文 text 与晒图元数据，防止某一路缺失字段影响下游核验。
            _merge_hit_fields(merged, doc_id, hit)

    # RRF 分数相同时按业务编号升序稳定排序，避免跨运行顺序抖动。
    ranked_ids = sorted(scores, key=lambda item_id: (-scores[item_id], item_id))
    results: list[chroma_store.SearchHit] = []
    for doc_id in ranked_ids[:top_k]:
        hit = merged[doc_id]
        hit["score"] = round(scores[doc_id], 6)
        results.append(hit)
    return results


def _apply_rerank(
    question: str,
    candidates: list[chroma_store.SearchHit],
    top_k: int,
) -> list[chroma_store.SearchHit]:
    """在已配置重排模型时对融合候选精排,失败,未配置或返回不完整时整体回退 RRF."""
    # 候选不足 2 条或未配置重排模型时直接截断返回，不额外发网络请求。
    if len(candidates) <= 1 or not rerank_service.is_configured():
        return candidates[:top_k]

    # 按融合顺序提取原文传给重排接口，异常或返回不完整时整体回退 RRF 保持分数刻度一致。
    texts = [hit.get("text", "") for hit in candidates]
    ranked = rerank_service.rerank(question, texts, top_n=top_k)
    if not ranked:
        return candidates[:top_k]

    # 按重排返回的新名次与相关性分重组候选列表，同时完整保留原图等元数据。
    reordered: list[chroma_store.SearchHit] = []
    for idx, score in ranked[:top_k]:
        hit = dict(candidates[idx])
        hit["score"] = round(score, 6)
        reordered.append(hit)
    return reordered


def search_ids(
    question: str,
    kind: str,
    product_ids: list[int] | None = None,
    *,
    mode: str = "hybrid",
    top_k: int = TOP_K,
) -> list[chroma_store.SearchHit]:
    """按类型与商品范围检索候选,默认执行 BM25 + 向量 + RRF + 可选 Rerank."""
    if kind not in {"product", "review"}:
        raise ValueError("检索类型只支持商品和评价")
    if mode not in {"hybrid", "rrf", "vector", "bm25"}:
        raise ValueError("检索模式仅支持 hybrid,rrf,vector 和 bm25")
    question = question.strip()
    if not question:
        raise ValueError("检索问题不能为空")
    # 显式传入空商品范围 [] 时直接返空，绝不放宽为全库检索。
    if product_ids == [] or top_k <= 0:
        return []

    collection = chroma_store.open_collection()
    # 纯字面模式用于评测对比，直接走零依赖 BM25 不触发 Embedding 调用。
    if mode == "bm25":
        return bm25_index.search(collection, question, kind, top_k, product_ids)

    vector = embedding_service.embed_texts([question])[0]
    if mode == "vector":
        return chroma_store.search(collection, vector, kind, top_k, product_ids)

    # 混合模式先双路各自扩召回至 fetch_k（默认 15），再做 RRF 融合与可选 Rerank 精排。
    fetch_k = max(CANDIDATE_K, top_k)
    vector_hits = chroma_store.search(collection, vector, kind, fetch_k, product_ids)
    bm25_hits = bm25_index.search(collection, question, kind, fetch_k, product_ids)
    fused = fuse_rrf(vector_hits, bm25_hits, top_k=fetch_k)
    if mode == "rrf":
        return fused[:top_k]
    return _apply_rerank(question, fused, top_k)


def search_records(
    question: str, kind: str, product_ids: list[int] | None = None,
) -> list[dict[str, Any]]:
    """回查候选的当前业务记录,核验原图后附带晒图描述并保留相似度顺序."""
    if query_engine is None:
        raise ValueError("请先配置 QUERY_DATABASE_URL")
    hits = search_ids(question, kind, product_ids)
    if not hits:
        return []  # 没有候选就不必连接数据库。
    # expanding=True 让 IN 按列表长度生成对应个数的占位符，列表内容以参数方式绑定。
    statement = text(DETAIL_SQL[kind]).bindparams(bindparam("ids", expanding=True))
    with QuerySessionLocal() as db:
        result = db.execute(statement, {"ids": [item["id"] for item in hits]})
        records = {row["id"]: dict(row) for row in result.mappings().all()}
    allowed_products = set(product_ids) if product_ids is not None else None
    rows = []
    # IN 不保证返回顺序，按 hits 的排序逐条取回记录。
    for hit in hits:
        row = records.get(hit["id"])
        if row is not None:  # 记录可能已被删除，库中查不到就跳过。
            # 指定商品范围时按当前业务库归属复核一次，防止旧索引把已改绑商品的评价带入。
            if (
                kind == "review"
                and allowed_products is not None
                and row["product_id"] not in allowed_products
            ):
                continue
            picture = (
                image_caption.verify_caption(hit, row.get("img"))
                if kind == "review"
                else {}
            )
            rows.append(
                {
                    "id": row["id"],
                    "similarity": round(hit["score"], 4),
                    **row,
                    **picture,
                }
            )
    return rows


def fetch_reviews_by_ids(review_ids: list[int]) -> list[dict[str, Any]]:
    """按评价 ID 回查当前评价记录,保留传入顺序."""
    if not review_ids:
        return []
    if query_engine is None:
        raise ValueError("请先配置 QUERY_DATABASE_URL")
    # expanding=True 把列表安全展开成 IN (?, ...) 绑定参数。
    statement = text(DETAIL_SQL["review"]).bindparams(bindparam("ids", expanding=True))
    with QuerySessionLocal() as db:
        result = db.execute(statement, {"ids": review_ids})
        records = {row["id"]: dict(row) for row in result.mappings().all()}
    return [records[review_id] for review_id in review_ids if review_id in records]
