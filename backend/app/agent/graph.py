from functools import lru_cache
from typing import Literal

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from app.agent import nodes
from app.agent.checkpointer import MySQLCheckpointSaver
from app.agent.state import AgentState, AnalysisAction


def route_query(state: AgentState) -> AnalysisAction:
    """读取已确定的动作,返回条件边映射使用的分支键."""
    return state["action"]


def route_after_sql(
    state: AgentState,
) -> Literal["supplement_semantic", "build_evidence", "prepare_result"]:
    """决定直接展示表格,补查评价,还是整理已查到的评价."""
    # 非评价查询或未查到评价时，跳过补查与证据合并，直接整理表格。
    if not state.get("sql_reviews"):
        return "prepare_result"
    # 用户要求补充相似反馈时，按商品范围执行同款语义补查。
    if state.get("needs_review_supplement"):
        return "supplement_semantic"
    return "build_evidence"


def build_analysis_graph(checkpointer: BaseCheckpointSaver | None = None):
    """注册查询分析与报告决策节点并挂载持久化检查点,编译为可执行图."""
    builder = StateGraph(AgentState)
    # 阶段一：查询分析节点
    builder.add_node("prepare_question", nodes.node_prepare_question)
    builder.add_node("structured_query", nodes.node_structured_query)
    builder.add_node("semantic_query", nodes.node_semantic_query)
    builder.add_node("supplement_semantic", nodes.node_supplement_semantic)
    builder.add_node("build_evidence", nodes.node_build_evidence)
    builder.add_node("prepare_result", nodes.node_prepare_result)

    # 阶段二：报告决策与受控执行节点
    builder.add_node("decide_actions", nodes.node_decide_actions)
    builder.add_node("confirm_gate", nodes.node_confirm_gate)
    builder.add_node("execute_actions", nodes.node_execute_actions)

    builder.add_edge(START, "prepare_question")
    builder.add_conditional_edges(
        "prepare_question",
        route_query,
        {
            "sql": "structured_query",
            "semantic_product": "semantic_query",
            "semantic_review": "semantic_query",
            "clarify": END,
        },
    )
    builder.add_conditional_edges(
        "structured_query",
        route_after_sql,
        {
            "supplement_semantic": "supplement_semantic",
            "build_evidence": "build_evidence",
            "prepare_result": "prepare_result",
        },
    )
    builder.add_edge("supplement_semantic", "build_evidence")
    builder.add_edge("semantic_query", "prepare_result")
    builder.add_edge("build_evidence", "prepare_result")

    # 整理完证据后交接给报告决策：规划 -> 人工确认闸门 -> 事务执行 -> 结束。
    builder.add_edge("prepare_result", "decide_actions")
    builder.add_edge("decide_actions", "confirm_gate")
    builder.add_edge("confirm_gate", "execute_actions")
    builder.add_edge("execute_actions", END)

    # 默认挂载 MySQL 持久化检查点，使 confirm_gate 挂起后跨进程重启与多实例仍可按 thread_id 恢复。
    return builder.compile(checkpointer=checkpointer or MySQLCheckpointSaver())


@lru_cache(maxsize=1)
def get_analysis_graph():
    """返回全局复用的编译图实例,共享同一持久化检查点配置."""
    return build_analysis_graph()
