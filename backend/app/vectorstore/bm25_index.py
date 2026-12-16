"""零依赖中文与型号混合分词及 Okapi BM25 检索,直接复用 Chroma 集合作为单一事实源."""

import math
import re
from collections import Counter
from threading import Lock
from typing import Any, TypedDict

import chromadb

# Okapi BM25 经典经验参数：k1 控制词频饱和度，b 控制文档长度归一化强度。
BM25_K1 = 1.5
BM25_B = 0.75

# 同时切出完整英文/数字/型号符号词元（如 SPF50、500ml、SKU-AX3000、E-403）与连续中文段。
_SEGMENT_RE = re.compile(r"[a-z0-9]+(?:[-_./][a-z0-9]+)*|[\u4e00-\u9fff]+")
_SUB_SPLIT_RE = re.compile(r"[-_./]+")
_IMAGE_META_KEYS = ("image_caption", "image_path", "image_sha256")


class CorpusDoc(TypedDict):
    """单条缓存语料的词频统计与过滤元数据."""

    doc_id: str  # Chroma 文档编号，如 product:1 或 review:8
    business_id: int  # 对应的商品 ID 或评价 ID
    doc_type: str  # 文档类型：product 或 review
    product_id: int  # 所属商品 ID，用于范围过滤
    text: str  # 索引原文（评价含已核验晒图描述）
    tf: Counter[str]  # 文档词元频次表
    doc_len: int  # 文档总词元数
    image_meta: dict[str, str]  # 可选晒图元数据，供回查后二次核验原图


_cache_lock = Lock()
_cache_epoch = 0
# 按 (Chroma 客户端标识, 集合名) 缓存 (文档总数, 修订号, 语料列表)，写操作时显式递增代际失效。
_corpus_cache: dict[tuple[int, str], tuple[int, str, list[CorpusDoc]]] = {}


def tokenize(text: str) -> list[str]:
    """将中英文混合文本切分为 BM25 词元:保留型号/错误码整串并切分中文双字与单字."""
    tokens: list[str] = []
    # 统一转小写再切段，确保 SPF50 / E-403 等大小写与型号一致命中。
    for segment in _SEGMENT_RE.findall(text.lower()):
        if segment[0].isascii():
            # 型号与错误码整串入词，含连接符时补拆子段（如 ax3000、403）。
            tokens.append(segment)
            if any(sep in segment for sep in "-_./"):
                tokens.extend(part for part in _SUB_SPLIT_RE.split(segment) if part)
            continue

        # 中文连续段切相邻双字提升词组区分度，再补单字兜底单字查询。
        if len(segment) >= 2:
            tokens.extend(segment[i : i + 2] for i in range(len(segment) - 1))
        tokens.extend(segment)
    return tokens


def invalidate_cache() -> None:
    """清空进程内 BM25 语料缓存并递增代际号,防止并发读线程把旧快照写回缓存."""
    global _cache_epoch
    with _cache_lock:
        _cache_epoch += 1
        _corpus_cache.clear()


def _build_corpus_doc(doc_id: str, raw_text: str | None, meta: Any) -> CorpusDoc | None:
    """校验单条 Chroma 快照并构造带词频统计的语料记录,元数据非法时跳过."""
    if not meta:
        return None
    # 严格校验业务主键与商品归属类型为纯 int（排除 bool 混入），避免后续范围过滤误判。
    business_id = meta.get("business_id")
    product_id = meta.get("product_id")
    doc_type = meta.get("doc_type")
    if type(business_id) is not int or type(product_id) is not int or not isinstance(doc_type, str):
        return None

    # 预先分词并统计词频 Counter，查询阶段直接复用，避免每次请求重复扫描全文。
    text_value = raw_text or ""
    tokens = tokenize(text_value)
    # 仅保留存在的晒图元数据字段，供 RRF 融合后继续走原图 SHA-256 核验。
    image_meta = {
        key: value
        for key in _IMAGE_META_KEYS
        if isinstance((value := meta.get(key)), str)
    }
    # 组装不可变语料记录，缓存命中时可直接参与 BM25 评分与结果回传。
    return {
        "doc_id": doc_id,
        "business_id": business_id,
        "doc_type": doc_type,
        "product_id": product_id,
        "text": text_value,
        "tf": Counter(tokens),
        "doc_len": len(tokens),
        "image_meta": image_meta,
    }


def _load_corpus(collection: chromadb.Collection) -> list[CorpusDoc]:
    """读取集合当前全部文档并缓存词频统计,按文档数与修订号与 Chroma 保持同步."""
    # 用客户端对象标识 + 集合名隔离缓存，避免测试中的临时内存集合与生产集合串用。
    client_key = id(getattr(collection, "_client", collection))
    cache_key = (client_key, collection.name)
    # 同时核对文档总数与写入修订号 bm25_rev，防止“原位更新后条数不变”导致读到旧缓存。
    doc_count = collection.count()
    bm25_rev = str((collection.metadata or {}).get("bm25_rev") or "")

    with _cache_lock:
        # 记录本次读取前的缓存代际号，用于回填时判断期间是否发生过写失效。
        epoch = _cache_epoch
        cached = _corpus_cache.get(cache_key)
        if cached is not None and cached[:2] == (doc_count, bm25_rev):
            return cached[2]
    if doc_count == 0:
        return []

    # 缓存未命中时从 Chroma 一次性拉取全量文本与元数据，构建内存词频快照。
    snapshot = collection.get(include=["documents", "metadatas"])
    docs = [
        doc
        for doc_id, raw_text, meta in zip(
            snapshot["ids"],
            snapshot["documents"] or [],
            snapshot["metadatas"] or [],
            strict=True,
        )
        if (doc := _build_corpus_doc(doc_id, raw_text, meta)) is not None
    ]
    with _cache_lock:
        # 仅在读取期间未发生写失效时回填缓存，防止旧快照覆盖新写入。
        if _cache_epoch == epoch:
            _corpus_cache[cache_key] = (doc_count, bm25_rev, docs)
    return docs


def _score_candidates(
    candidates: list[CorpusDoc], query_tokens: list[str]
) -> list[tuple[float, CorpusDoc]]:
    """在已过滤候选集上计算 Okapi BM25 得分,仅保留有词元命中的文档."""
    # 计算候选集平均文档长度 avgdl，用于惩罚超长文本靠堆词拉高得分。
    total_docs = len(candidates)
    avgdl = sum(doc["doc_len"] for doc in candidates) / total_docs

    # 计算每个查询词的逆文档频率 IDF（+1 平滑保证非负）：出现越稀缺的词（如型号/错误码）权重越高。
    idf_map: dict[str, float] = {}
    for token in query_tokens:
        df = sum(1 for doc in candidates if token in doc["tf"])
        if df > 0:
            idf_map[token] = math.log((total_docs - df + 0.5) / (df + 0.5) + 1.0)
    if not idf_map:
        return []

    # 逐文档累加 Okapi BM25 得分：词频 tf 受 k1 饱和约束，文档长度受 b 归一化约束。
    scored: list[tuple[float, CorpusDoc]] = []
    for doc in candidates:
        norm = BM25_K1 * (1.0 - BM25_B + BM25_B * doc["doc_len"] / avgdl)
        score = sum(
            idf * (tf * (BM25_K1 + 1.0)) / (tf + norm)
            for token, idf in idf_map.items()
            if (tf := doc["tf"].get(token, 0)) > 0
        )
        if score > 0.0:
            scored.append((score, doc))
    # 分数相同时按业务编号升序稳定排序，确保结果可复现。
    scored.sort(key=lambda item: (-item[0], item[1]["business_id"]))
    return scored


def _match_candidate(doc: CorpusDoc, kind: str, allowed: set[int] | None) -> bool:
    """判断单条语料是否满足文档类型,非空词元与可选商品范围要求."""
    if doc["doc_type"] != kind or doc["doc_len"] <= 0:
        return False
    return allowed is None or doc["product_id"] in allowed


def search(
    collection: chromadb.Collection,
    query: str,
    kind: str,
    top_k: int,
    product_ids: list[int] | None = None,
) -> list[dict[str, Any]]:
    """按文档类型与商品范围前置过滤后执行 Okapi BM25 排序,仅返回有词元命中的候选."""
    # 显式空商品范围代表不允许命中任何文档，绝不放宽为全库检索。
    if product_ids == [] or top_k <= 0:
        return []
    # 对查询词元保序去重，避免用户重复输入同一个词把分数人为翻倍。
    query_tokens = list(dict.fromkeys(tokenize(query)))
    if not query_tokens:
        return []

    # 先按文档类型与允许的商品范围前置过滤，再在合法子集上计算 BM25。
    allowed = set(product_ids) if product_ids is not None else None
    candidates = [doc for doc in _load_corpus(collection) if _match_candidate(doc, kind, allowed)]
    if not candidates:
        return []

    # 取前 top_k 条并组装与向量检索一致的 SearchHit 结构，便于下游统一 RRF 融合。
    scored = _score_candidates(candidates, query_tokens)
    return [
        {"id": doc["business_id"], "score": round(score, 6), "text": doc["text"], **doc["image_meta"]}
        for score, doc in scored[:top_k]
    ]
