from typing import Any

from langgraph.config import get_stream_writer
from langgraph.types import interrupt

from app.agent import context, relevance
from app.agent.state import AgentState, QueryResult
from app.database import SessionLocal
from app.mcp_client import client as mcp_client
from app.services import action_decision, action_service, semantic_service


def node_prepare_question(state: AgentState) -> AgentState:
    """理解整轮问题,必要时拆出 SQL 查询和语义补查各自的文本."""
    decision = context.prepare_question(state["question"], state["history"])
    if decision.action == "clarify":
        return {"action": decision.action, "summary": decision.text}

    # 拆分结果缺失时结束本轮，避免把整道题再次交给 SQL 生成。
    if decision.needs_review_supplement and (
        not decision.sql_question or not decision.supplement_question
    ):
        raise ValueError("未能拆分关键词查询与语义补查,请重试")

    return {
        "action": decision.action,
        "question": decision.text,
        "needs_review_supplement": decision.needs_review_supplement,
        "sql_question": decision.sql_question,
        "supplement_question": decision.supplement_question,
    }


def node_structured_query(state: AgentState) -> AgentState:
    """通过 MCP 工具生成,校验并执行只读 SQL,返回查询状态更新."""
    # 混合查询用拆出的关键词问题，单路 SQL 沿用完整问题。
    sql_question = (
        state["sql_question"]
        if state.get("needs_review_supplement")
        else state["question"]
    )
    get_stream_writer()("正在通过 MCP 生成,校验并执行只读 SQL...")
    # SQL 生成、只读校验、未知列修复与评价回查均在 MCP Server 子进程内完成。
    safe_sql, rows, truncated, sql_reviews = mcp_client.query_mysql(sql_question)
    return {
        "sql": safe_sql,
        "rows": rows,
        "truncated": truncated,
        "sql_reviews": sql_reviews,
    }


def node_supplement_semantic(state: AgentState) -> AgentState:
    """按 SQL 查出的评价所属商品范围,经 MCP 补充检索并核对相关评价."""
    product_ids = sorted({row["product_id"] for row in state["sql_reviews"]})

    supplement_question = state["supplement_question"]
    get_stream_writer()("正在通过 MCP 按商品范围补充检索相关评价...")
    raw_rows = mcp_client.query_chroma(
        supplement_question, "review", product_ids=product_ids
    )
    # 相关性核对保留在图节点中，确保未核对候选不会进入证据合并和动作规划。
    if raw_rows:
        get_stream_writer()("正在核对补充评价的相关性...")
    rows = relevance.filter_relevant_rows(
        supplement_question, "review", raw_rows
    )
    return {"target_product_ids": product_ids, "semantic_rows": rows}


def node_build_evidence(state: AgentState) -> AgentState:
    """按评价 ID 合并 SQL 评价和语义补查结果."""
    evidence_by_review_id: dict[int, dict[str, Any]] = {}
    for row in state["sql_reviews"]:
        item: dict[str, Any] = {
            "evidence_type": "review",
            "review_id": row["id"],
            "product_id": row["product_id"],
            "product_name": row["product_name"],
            "rating": row["rating"],
            "content": row["content"],
            "sources": ["sql"],
        }
        if row.get("img"):
            item["img"] = row["img"]
        evidence_by_review_id[row["id"]] = item

    # 只按评分等条件查评价时没有补查结果，仍保留 SQL 评价。
    for row in state.get("semantic_rows", []):
        review_id = row["id"]
        # 两路都命中时保留原记录并追加语义来源与已核验晒图描述；仅补查命中时新增一条证据。
        if review_id in evidence_by_review_id:
            existing = evidence_by_review_id[review_id]
            existing["sources"].append("semantic")
            if row.get("image_caption"):
                existing["image_caption"] = row["image_caption"]
                existing["img"] = row["img"]
        else:
            item = {
                "evidence_type": "review",
                "review_id": review_id,
                "product_id": row["product_id"],
                "product_name": row["product_name"],
                "rating": row["rating"],
                "content": row["content"],
                "sources": ["semantic"],
            }
            if row.get("img"):
                item["img"] = row["img"]
            if row.get("image_caption"):
                item["image_caption"] = row["image_caption"]
            evidence_by_review_id[review_id] = item

    return {"evidence": list(evidence_by_review_id.values())}


def node_semantic_query(state: AgentState) -> AgentState:
    """经 MCP 检索商品或评价并核对主题相关性,只保留相关记录."""
    kind = "product" if state["action"] == "semantic_product" else "review"
    get_stream_writer()("正在通过 MCP 检索语义候选...")
    raw_rows = mcp_client.query_chroma(state["question"], kind)
    # 检索到候选时发出进度并核对主题相关性；无候选时直接返回空列表。
    if raw_rows:
        get_stream_writer()("正在核对检索结果的相关性...")
    rows = relevance.filter_relevant_rows(state["question"], kind, raw_rows)
    return {"sql": "", "rows": rows, "truncated": False}


def node_prepare_result(state: AgentState) -> AgentState:
    """读取查询输出,整理表格结构与程序生成的摘要."""
    rows = state["rows"]
    # 合并全部行的列名并保序去重，避免首行无晒图描述时丢失后续行的列。
    result: QueryResult = {
        "sql": state["sql"],
        "columns": list(dict.fromkeys(key for row in rows for key in row)),
        "rows": rows,
        "truncated": state["truncated"],
    }
    # SQL 摘要描述结果行数，不能把聚合的一行当作业务记录总数。
    if state["action"] == "sql":
        summary = f"查询完成,共查询到 {len(rows)} 行;统计值请查看表格."
        if state["truncated"]:
            summary += " 已达到查询行数上限,可能还有更多记录."
        if state.get("target_product_ids"):
            summary += f" 补查后共整理 {len(state.get('evidence', []))} 条评价证据."
    else:
        summary = (
            f"核对后保留 {len(rows)} 条相关语义结果"
            f"(最多检索 {semantic_service.TOP_K} 条)."
        )
    return {"result": result, "summary": summary}


def node_decide_actions(state: AgentState) -> AgentState:
    """根据本轮已核对的评价证据规划受控动作,写入图状态."""
    # 只有查出逐条评价的 SQL 才会在前序节点生成 evidence；纯评价语义检索取 rows；
    # 价格、订单或聚合统计 SQL 无逐条评价，落入 else 传空列表，避免非评价行误入规则。
    if state.get("evidence"):
        reviews = state["evidence"]
    elif state["action"] == "semantic_review":
        reviews = state["rows"]
    else:
        reviews = []
    plan = action_decision.decide_actions(state["question"], reviews)
    return {"plan": plan, "status_message": plan["decide_reason"]}


def node_confirm_gate(state: AgentState) -> AgentState:
    """低风险或无动作直接放行;高风险计划通过 interrupt() 挂起等待人工确认."""
    plan = state["plan"]
    # 没有待执行动作或只包含低风险诊断报告时，不需要中断等待人工确认。
    if not plan["need_human_confirm"]:
        if plan["pending_actions"]:
            message = "低风险计划,无需人工确认,自动进入执行"
        else:
            message = "本轮没有待执行动作"
        return {"human_approved": True, "status_message": message}

    # 恢复时 LangGraph 会从本节点开头重新执行，因此 interrupt() 前绝不能写库或发通知。
    # 卡片展示内容统一由 get_pending_confirmation() 从检查点读取，这里只负责挂起并接收布尔结果。
    approved = bool(interrupt("等待人工确认"))
    message = "用户已确认,开始执行动作" if approved else "用户已取消,跳过整组动作"
    return {"human_approved": approved, "status_message": message}


def node_execute_actions(state: AgentState) -> AgentState:
    """仅在用户批准且存在待执行动作时,在同一事务中落库整组受控动作."""
    plan = state["plan"]
    actions = plan["pending_actions"]
    # 用户取消时跳过整组动作（包括诊断报告），不留部分写入。
    if not state.get("human_approved") or not actions:
        return {
            "actions_executed": [],
            "status_message": state.get("status_message") or "未执行动作",
        }

    context_data = {
        "question": state["question"],
        "user_id": state["user_id"],
        "route": state["action"],
        "risk_level": plan["risk_level"],
        "thread_id": state.get("thread_id"),
        "run_id": state.get("run_id"),
    }
    # 落库动作须使用可读写会话 SessionLocal（上方查询节点使用只读 QuerySessionLocal）；
    # 提交与异常回滚由 action_service 统一控制。
    with SessionLocal() as db:
        executed = action_service.execute_actions(db, actions, context_data)
    return {
        "actions_executed": executed,
        "status_message": f"已执行 {len(executed)} 个动作",
    }
