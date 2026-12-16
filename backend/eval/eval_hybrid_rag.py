"""混合检索消融评测脚本:量化对比 纯向量 vs BM25+向量+RRF vs +Rerank 的召回与排序提升.

使用方式(在 backend 目录激活虚拟环境后执行,不修改 MySQL 业务数据):
    python -m eval.eval_hybrid_rag
"""

from contextlib import ExitStack
import json
from pathlib import Path
from statistics import mean
import time
from typing import Any
from unittest.mock import patch

import chromadb

from app.services import embedding_service, rerank_service, semantic_service
from app.vectorstore import bm25_index, chroma_store

OUTPUT_DIR = Path(__file__).resolve().parent.parent / "data" / "eval-reports"

# A 组：直接基于当前 66 条真实 Chroma 文档的精准词与语义对照题（零改库）。
REAL_CORPUS_CASES: list[dict[str, Any]] = [
    {"id": "R-REAL-01", "kind": "product", "query": "500ml", "relevant_ids": [4]},
    {"id": "R-REAL-02", "kind": "product", "query": "SPF50", "relevant_ids": [9]},
    {"id": "R-REAL-03", "kind": "product", "query": "2.4G", "relevant_ids": [16]},
    {"id": "R-REAL-04", "kind": "product", "query": "32cm", "relevant_ids": [12]},
    {"id": "R-REAL-05", "kind": "product", "query": "87键", "relevant_ids": [10]},
    {"id": "R-REAL-06", "kind": "review", "query": "次品", "relevant_ids": [8]},
    {"id": "R-REAL-07", "kind": "review", "query": "鞋底开胶", "relevant_ids": [3]},
    {"id": "R-REAL-08", "kind": "review", "query": "衣服缩水", "relevant_ids": [6]},
    {"id": "R-REAL-09", "kind": "review", "query": "包装破损", "relevant_ids": [12, 46]},
    {"id": "R-REAL-10", "kind": "review", "query": "耳机外壳裂开", "relevant_ids": [8]},
]

# B 组：高混淆型号/错误码/规格参数隔离语料（运行在内存 EphemeralClient，不污染本地数据）。
BENCHMARK_DOCS: list[dict[str, Any]] = [
    {"id": 101, "kind": "product", "text": "商品:极光路由器;类目:数码;描述:双频千兆无线路由器,型号 SKU-AX3000,支持 Wi-Fi 6 与 Mesh 组网,外观简约散热稳定."},
    {"id": 102, "kind": "product", "text": "商品:极光路由器入门版;类目:数码;描述:家用无线路由器,型号 SKU-AX300,支持基础宽带拨号与信号覆盖,安装简单."},
    {"id": 103, "kind": "product", "text": "商品:极光路由器旗舰版;类目:数码;描述:三频高速无线路由器,型号 SKU-AX6000,内置信号放大器,适合大户型."},
    {"id": 104, "kind": "product", "text": "商品:氮化镓快充头;类目:数码;描述:多口快充充电器,型号 PD-65W,支持 Type-C 65W PD3.1 协议,可给笔记本和手机同时供电."},
    {"id": 105, "kind": "product", "text": "商品:迷你快充头;类目:数码;描述:便携折叠插脚充电器,型号 PD-30W,支持 Type-C 30W 快充,适合手机日常充电."},
    {"id": 106, "kind": "product", "text": "商品:运动骨传导耳机;类目:数码;描述:开放式蓝牙耳机,型号 BT-530,采用蓝牙 5.3 芯片与 IPX7 防水等级,适合雨天跑步."},
    {"id": 107, "kind": "product", "text": "商品:入门运动耳机;类目:数码;描述:挂耳式蓝牙耳机,型号 BT-500,采用蓝牙 5.0 芯片与 IPX5 防汗设计,轻便耐用."},
    {"id": 108, "kind": "product", "text": "商品:冲锋衣户外款;类目:服饰;描述:三合一防风防水外套,采用 Gore-Tex 透气膜,防暴雨且腋下带透气拉链."},
    {"id": 109, "kind": "product", "text": "商品:防风夹克通勤款;类目:服饰;描述:轻量防泼水外套,普通聚酯纤维涂层,适合春秋通勤防小雨."},
    {"id": 110, "kind": "product", "text": "商品:智能扫地机;类目:家电;描述:激光导航扫拖一体机,型号 R-900Pro,带自动集尘基站与热风烘干拖布."},
    {"id": 201, "kind": "review", "text": "商品:智能扫地机;评价:收到后外观包装完好,安装也很顺利,但是清扫五分钟后 App 提示错误码 E-403 激光雷达被遮挡,重启两次依然报错."},
    {"id": 202, "kind": "review", "text": "商品:智能扫地机;评价:物流很快,客服态度不错,但连不上基站,机身红灯闪烁并显示错误码 E-404 通信中断,希望尽快处理."},
    {"id": 203, "kind": "review", "text": "商品:智能扫地机;评价:机器整体做工还行,噪音在可接受范围内,不过回充时偶尔报错误码 E-503 充电极片异常,擦拭后恢复."},
    {"id": 204, "kind": "review", "text": "商品:氮化镓快充头;评价:日常给手机充电挺快,手感也不错,就是插上笔记本跑满载时偶尔触发 OCP-02 过流保护断电,换线后正常."},
    {"id": 205, "kind": "review", "text": "商品:迷你快充头;评价:体积小巧出差方便,给平板充电速度尚可,就是连续充一小时机身微微发烫,没有出现断电保护."},
    {"id": 206, "kind": "review", "text": "商品:极光路由器;评价:信号穿墙能力符合预期,管理后台界面清晰,唯一问题是升级固件 v2.1.4 后偶尔断流,退回旧版稳定."},
    {"id": 207, "kind": "review", "text": "商品:极光路由器入门版;评价:价格实惠,出租屋用足够了,固件 v1.0.8 运行一周没有重启,网速稳定."},
    {"id": 208, "kind": "review", "text": "商品:运动骨传导耳机;评价:佩戴很稳固不夹头,游泳戴着试了下 IPX7 防水确实靠谱,就是低频下潜一般."},
    {"id": 209, "kind": "review", "text": "商品:入门运动耳机;评价:跑步出汗没问题,蓝牙偶尔在地铁口卡顿一下,续航和详情页描述一致."},
    {"id": 210, "kind": "review", "text": "商品:冲锋衣户外款;评价:版型合身颜色好看,爬山遇到大雨也没透水,Gore-Tex 面料确实比普通防风衣透气."},
]

BENCHMARK_CASES: list[dict[str, Any]] = [
    {"id": "H01", "kind": "product", "query": "SKU-AX3000", "relevant_ids": [101]},
    {"id": "H02", "kind": "product", "query": "SKU-AX300", "relevant_ids": [102]},
    {"id": "H03", "kind": "product", "query": "PD-65W PD3.1", "relevant_ids": [104]},
    {"id": "H04", "kind": "product", "query": "IPX7 蓝牙 5.3", "relevant_ids": [106]},
    {"id": "H05", "kind": "product", "query": "Gore-Tex", "relevant_ids": [108]},
    {"id": "H06", "kind": "product", "query": "R-900Pro", "relevant_ids": [110]},
    {"id": "H07", "kind": "review", "query": "错误码 E-403", "relevant_ids": [201]},
    {"id": "H08", "kind": "review", "query": "E-404", "relevant_ids": [202]},
    {"id": "H09", "kind": "review", "query": "E-503", "relevant_ids": [203]},
    {"id": "H10", "kind": "review", "query": "OCP-02", "relevant_ids": [204]},
    {"id": "H11", "kind": "review", "query": "固件 v2.1.4 断流", "relevant_ids": [206]},
    {"id": "H12", "kind": "review", "query": "IPX7 防水", "relevant_ids": [208]},
]


def _score_case(retrieved_ids: list[int], relevant_ids: list[int]) -> dict[str, Any]:
    """计算单题 Recall@5,MRR@5 与 Top-1 命中标记."""
    rel_set = set(relevant_ids)
    # 找出相关文档在返回列表中的 1-based 名次，首个命中名次的倒数即为 MRR。
    hits = [idx for idx, doc_id in enumerate(retrieved_ids, start=1) if doc_id in rel_set]
    recall = len(set(retrieved_ids) & rel_set) / len(rel_set) if rel_set else 1.0
    mrr = 1.0 / hits[0] if hits else 0.0
    top1 = 1.0 if retrieved_ids and retrieved_ids[0] in rel_set else 0.0
    return {
        "retrieved_ids": retrieved_ids,
        "recall": round(recall, 4),
        "mrr": round(mrr, 4),
        "top1": top1,
    }


def _run_modes(cases: list[dict[str, Any]], modes: list[str]) -> dict[str, Any]:
    """按指定检索模式依次评测全部用例并返回汇总指标,重排生效次数与逐题明细."""
    summary: dict[str, Any] = {}
    orig_rerank = rerank_service.rerank
    for mode in modes:
        records: list[dict[str, Any]] = []
        rerank_ok = 0
        rerank_fallback = 0

        # 包装 rerank_service.rerank 统计真实生效与降级次数，避免降级回 RRF 被误判为重排效果。
        def _tracked_rerank(query: str, documents: list[str], top_n: int):
            nonlocal rerank_ok, rerank_fallback
            res = orig_rerank(query, documents, top_n)
            if res:
                rerank_ok += 1
            else:
                rerank_fallback += 1
            return res

        # 逐题执行检索并记录耗时与 Recall/MRR/Top1 分数。
        with patch.object(rerank_service, "rerank", side_effect=_tracked_rerank):
            for case in cases:
                started = time.perf_counter()
                hits = semantic_service.search_ids(case["query"], case["kind"], mode=mode)
                elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
                # 汇总单题召回率、MRR 与 Top-1 命中，并附带耗时便于对比检索开销。
                scored = _score_case([item["id"] for item in hits], case["relevant_ids"])
                records.append(
                    {
                        "id": case["id"],
                        "query": case["query"],
                        "expected": case["relevant_ids"],
                        "elapsed_ms": elapsed_ms,
                        **scored,
                    }
                )
        # 汇总当前模式的均值指标，并在 hybrid 模式下附带重排生效/降级计数。
        entry: dict[str, Any] = {
            "recall_at_5": round(mean(r["recall"] for r in records), 4),
            "mrr_at_5": round(mean(r["mrr"] for r in records), 4),
            "top1_hit_rate": round(mean(r["top1"] for r in records), 4),
            "avg_ms": round(mean(r["elapsed_ms"] for r in records), 1),
            "records": records,
        }
        if mode == "hybrid":
            entry["rerank_succeeded"] = rerank_ok
            entry["rerank_fallbacks"] = rerank_fallback
        summary[mode] = entry
    return summary


def run_benchmark() -> dict[str, Any]:
    """在真实库(A 组)与隔离高混淆库(B 组)上运行消融对比评测并输出报告."""
    modes = ["vector", "rrf"]
    if rerank_service.is_configured():
        modes.append("hybrid")

    real_report = _run_modes(REAL_CORPUS_CASES, modes)

    # 在内存 EphemeralClient 中构建隔离集合，不触碰本地磁盘 Chroma 与 MySQL。
    ephemeral = chromadb.EphemeralClient()
    # 将高混淆测试样本整理为统一 Chroma 文档格式，供后续批量向量化入库。
    docs: list[chroma_store.IndexDocument] = [
        {
            "id": f"{item['kind']}:{item['id']}",
            "text": item["text"],
            "metadata": {
                "doc_type": item["kind"],
                "business_id": item["id"],
                "product_id": item["id"],
            },
        }
        for item in BENCHMARK_DOCS
    ]
    # 临时切换 Chroma 客户端与集合名运行 B 组高混淆评测，退出后立即清掉内存 BM25 缓存。
    vectors = semantic_service._embed_in_batches(docs)
    with ExitStack() as stack:
        stack.enter_context(patch.object(chroma_store, "_get_client", return_value=ephemeral))
        stack.enter_context(patch.object(chroma_store.settings, "CHROMA_COLLECTION", "eval_hybrid_bench"))
        chroma_store.replace_documents(docs, vectors)
        bench_report = _run_modes(BENCHMARK_CASES, modes)
    bm25_index.invalidate_cache()

    # 将两组评测结果落盘为 JSON，便于复查每题命中与重排降级情况。
    report = {
        "modes": modes,
        "rerank_enabled": rerank_service.is_configured(),
        "real_corpus": real_report,
        "hard_benchmark": bench_report,
    }
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUTPUT_DIR / "hybrid_rag_latest.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report


def main() -> None:
    report = run_benchmark()
    for section, title in (("real_corpus", "A 组:真实 66 条库对照"), ("hard_benchmark", "B 组:高混淆型号/错误码基准")):
        print(f"\n=== {title} ===")
        for mode, stats in report[section].items():
            print(
                f"  {mode:<8} Recall@5={stats['recall_at_5']*100:5.1f}%  "
                f"MRR@5={stats['mrr_at_5']*100:5.1f}%  "
                f"Top1={stats['top1_hit_rate']*100:5.1f}%  "
                f"Avg={stats['avg_ms']:6.1f}ms"
            )


if __name__ == "__main__":
    main()
