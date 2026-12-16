from functools import lru_cache
from math import isfinite
from threading import Lock
from typing import Any, NotRequired, TypedDict
from uuid import uuid4

import chromadb
from chromadb.api.types import Metadata, Where
from chromadb.errors import NotFoundError

from app.config import CHROMA_DIR, settings
from app.vectorstore import bm25_index

# Chroma 元数据中与晒图绑定的三个键，增删改时统一按这份名单核对与清理。
IMAGE_METADATA_KEYS = ("image_caption", "image_path", "image_sha256")


class IndexDocument(TypedDict):
    """集合中的文档编号,检索文本及元数据."""

    id: str  # Chroma 文档唯一编号（如 product:1 / review:8）
    text: str  # 用于向量化与 BM25 分词的拼接原文
    metadata: Metadata  # 业务类型、商品归属及可选晒图指纹元数据


_client_lock = Lock()


@lru_cache(maxsize=1)
def _create_client() -> chromadb.ClientAPI:
    """创建写入本地目录的 Chroma 客户端."""
    return chromadb.PersistentClient(path=str(CHROMA_DIR))


def _get_client() -> chromadb.ClientAPI:
    """在当前进程中复用同一个客户端."""
    # 串行完成首次创建，避免同时进来的请求各自初始化客户端。
    with _client_lock:
        return _create_client()


def _validate_vectors(vectors: list[list[float]], vector_size: int) -> None:
    """拒绝无法参与余弦比较的向量."""
    if vector_size <= 0 or any(
        len(vector) != vector_size
        or not all(isfinite(value) for value in vector)
        or not any(vector)
        for vector in vectors
    ):
        raise ValueError("向量为空,维度不一致或数值无效,请检查向量模型")


def replace_documents(
    documents: list[IndexDocument], vectors: list[list[float]],
) -> int:
    """用当前文档和向量重建本项目的集合."""
    if not documents or len(documents) != len(vectors):
        raise ValueError("文档不能为空,且文档与向量数量必须一致")

    vector_size = len(vectors[0])
    _validate_vectors(vectors, vector_size)
    client = _get_client()
    write_batch_size = client.get_max_batch_size()
    try:
        client.delete_collection(name=settings.CHROMA_COLLECTION)
    except NotFoundError:
        # 首次构建时还没有旧集合。
        pass

    # 重建前先标记 ready=False，若写入中途失败，读入口 open_collection 会直接拦截。
    metadata = {
        "model": settings.EMBEDDING_MODEL,
        "base_url": settings.EMBEDDING_BASE_URL.rstrip("/"),
        "vector_size": vector_size,
        "ready": False,
    }
    collection = client.create_collection(
        name=settings.CHROMA_COLLECTION,
        embedding_function=None,
        configuration={"hnsw": {"space": "cosine"}},
        metadata=metadata,
    )
    # 按 Chroma 单批上限分批写入，避免大集合一次提交超限。
    for start in range(0, len(documents), write_batch_size):
        end = start + write_batch_size
        batch = documents[start:end]
        # 同一位置的编号、文本、元数据与向量对应同一条文档。
        collection.add(
            ids=[item["id"] for item in batch],
            documents=[item["text"] for item in batch],
            metadatas=[item["metadata"] for item in batch],
            embeddings=vectors[start:end],
        )

    # 校验写入条数完整后再置 ready=True 并刷新 bm25_rev 触发 BM25 缓存更新。
    if collection.count() != len(documents):
        raise ValueError("Chroma 写入条数不一致,请重建索引")
    metadata["ready"] = True
    metadata["bm25_rev"] = uuid4().hex
    collection.modify(metadata=metadata)
    bm25_index.invalidate_cache()
    return len(documents)


class SearchHit(TypedDict):
    """供业务层回查的编号,相似度,索引文本及可选晒图来源元数据."""

    id: int  # 业务主键（商品 ID 或评价 ID）
    score: float  # 检索或融合/重排得分
    text: NotRequired[str]  # 索引文档原文，供融合后的重排模型读取
    image_caption: NotRequired[str]  # 索引时记录的买家晒图描述
    image_path: NotRequired[str]  # 索引时记录的站内原图路径
    image_sha256: NotRequired[str]  # 索引时记录的原图 SHA-256 摘要


def open_collection() -> chromadb.Collection:
    """读取已建好的集合并校验向量模型配置."""
    try:
        collection = _get_client().get_collection(
            name=settings.CHROMA_COLLECTION,
            embedding_function=None,
        )
    except NotFoundError as exc:
        raise ValueError("Chroma 索引不存在,请先重建索引") from exc

    metadata = collection.metadata or {}
    if metadata.get("ready") is not True:
        raise ValueError("Chroma 索引尚未构建完成,请重建索引")
    # 模型或距离配置变更后，需要重建索引。
    if (
        metadata.get("model") != settings.EMBEDDING_MODEL
        or metadata.get("base_url") != settings.EMBEDDING_BASE_URL.rstrip("/")
        or collection.configuration["hnsw"]["space"] != "cosine"
    ):
        raise ValueError("向量模型或索引配置已变更,请重建索引")
    return collection


def get_review_snapshot(
    collection: chromadb.Collection, doc_ids: list[str] | None = None,
) -> dict[str, tuple[str, dict[str, object]]]:
    """读取集合中现有评价文档的文本与元数据快照,供增量同步对比变更."""
    if doc_ids == []:
        return {}

    # 指定评价 ID 时分批精确拉取，未指定时一次性按 doc_type=review 全量读取。
    results = []
    if doc_ids is not None:
        batch_size = _get_client().get_max_batch_size()
        for start in range(0, len(doc_ids), batch_size):
            results.append(
                collection.get(
                    ids=doc_ids[start : start + batch_size],
                    include=["documents", "metadatas"],
                )
            )
    else:
        # 未指定 ID 时拉取全部评价文档，供全量差异比对使用。
        results.append(
            collection.get(
                where={"doc_type": "review"},
                include=["documents", "metadatas"],
            )
        )

    # 归一化为 {doc_id: (text, metadata)} 字典，便于增量同步逐条比对文本与晒图哈希。
    snapshot: dict[str, tuple[str, dict[str, object]]] = {}
    for result in results:
        for doc_id, text_value, meta in zip(
            result["ids"],
            result["documents"] or [],
            result["metadatas"] or [],
            strict=True,
        ):
            snapshot[doc_id] = (text_value or "", dict(meta or {}))
    return snapshot


def upsert_documents(
    collection: chromadb.Collection,
    documents: list[IndexDocument],
    vectors: list[list[float]],
) -> int:
    """向已就绪集合增量写入或覆盖文档,严格校验向量维度与配置."""
    if not documents:
        return 0
    if len(documents) != len(vectors):
        raise ValueError("增量写入时文档与向量数量必须一致")

    metadata = collection.metadata or {}
    # 防止绕过 open_collection() 往尚未建完的集合里增量写数据。
    if metadata.get("ready") is not True:
        raise ValueError("Chroma 索引尚未构建完成,请重建索引")
    # 用 type(...) is not int 排除布尔值 True/False（在 Python 里 bool 是 int 的子类）。
    vector_size = metadata.get("vector_size")
    if type(vector_size) is not int:
        raise ValueError("Chroma 索引缺少向量维度,请重建索引")
    _validate_vectors(vectors, vector_size)

    write_batch_size = _get_client().get_max_batch_size()
    mutated = False
    try:
        for start in range(0, len(documents), write_batch_size):
            end = start + write_batch_size
            batch = documents[start:end]
            # Chroma upsert 默认按字段合并旧元数据；把缺失的晒图键显式设为 None，
            # 才能在评价取消晒图或图片失效降级时彻底删掉旧描述和旧指纹。
            upsert_metadatas = [
                {
                    **item["metadata"],
                    **{key: None for key in IMAGE_METADATA_KEYS if key not in item["metadata"]},
                }
                for item in batch
            ]
            # 写入本批文档与向量，并标记已变更供 finally 刷新 BM25 修订号。
            collection.upsert(
                ids=[item["id"] for item in batch],
                documents=[item["text"] for item in batch],
                metadatas=upsert_metadatas,
                embeddings=vectors[start:end],
            )
            mutated = True
    finally:
        # 即使多批写入中途失败，只要前批已落盘就必须刷新修订号并失效 BM25 缓存。
        if mutated:
            collection.modify(metadata={**(collection.metadata or {}), "bm25_rev": uuid4().hex})
            bm25_index.invalidate_cache()
    return len(documents)


def delete_documents(collection: chromadb.Collection, ids: list[str]) -> int:
    """按文档编号批量删除集合中已过期的评价文档."""
    if not ids:
        return 0
    write_batch_size = _get_client().get_max_batch_size()
    mutated = False
    try:
        for start in range(0, len(ids), write_batch_size):
            collection.delete(ids=ids[start : start + write_batch_size])
            mutated = True
    finally:
        # 只要有任意批次删除成功就刷新 bm25_rev 并清空进程内 BM25 缓存。
        if mutated:
            collection.modify(metadata={**(collection.metadata or {}), "bm25_rev": uuid4().hex})
            bm25_index.invalidate_cache()
    return len(ids)


def _build_search_hit(
    metadata: Any, distance: float, doc_text: Any
) -> SearchHit:
    """将单条 Chroma 候选转为 SearchHit,保留索引原文与可选晒图来源元数据."""
    business_id = metadata.get("business_id") if metadata else None
    if type(business_id) is not int:
        raise ValueError("Chroma 候选缺少有效的业务编号,请重建索引")
    hit: SearchHit = {"id": business_id, "score": 1.0 - distance}
    if isinstance(doc_text, str):
        hit["text"] = doc_text
    # 保留构建时记录的晒图描述与原图指纹，回查数据库后还须核验是否与当前原图一致。
    if metadata:
        for key in IMAGE_METADATA_KEYS:
            value = metadata.get(key)
            if isinstance(value, str):
                hit[key] = value
    return hit


def search(
    collection: chromadb.Collection,
    vector: list[float],
    kind: str,
    top_k: int,
    product_ids: list[int] | None = None,
) -> list[SearchHit]:
    """按类型和商品范围检索候选,返回业务编号,相似度,索引文本与可选晒图来源."""
    # 空范围代表没有允许检索的商品。
    if product_ids == [] or top_k <= 0:
        return []
    vector_size = (collection.metadata or {}).get("vector_size")
    if type(vector_size) is not int:
        raise ValueError("Chroma 索引缺少向量维度,请重建索引")
    _validate_vectors([vector], vector_size)

    total_docs = collection.count()
    if total_docs == 0:
        return []

    # 拼装文档类型与可选商品范围过滤条件，同步带出文档原文供 RRF 后重排使用。
    where: Where = {"doc_type": kind}
    if product_ids is not None:
        where = {"$and": [where, {"product_id": {"$in": product_ids}}]}
    result = collection.query(
        query_embeddings=[vector],
        where=where,
        n_results=min(top_k, total_docs),
        include=["documents", "metadatas", "distances"],
    )

    # 校验返回结构完整性，缺失文档列表时按空字符串兜底对齐。
    metadatas = result["metadatas"]
    distances = result["distances"]
    documents = result["documents"]
    if metadatas is None or distances is None:
        raise ValueError("Chroma 候选缺少元数据或距离,请重建索引")
    doc_texts = documents[0] if documents else [""] * len(metadatas[0])
    # 本次只有一个问题向量，候选都在第 0 组中。
    return [
        _build_search_hit(metadata, distance, doc_text)
        for metadata, distance, doc_text in zip(
            metadatas[0], distances[0], doc_texts, strict=True
        )
    ]
