from pprint import pprint

from app.agent import context, graph
from app.agent.state import AgentState

analysis_graph = graph.build_analysis_graph()


def run(initial_state: AgentState) -> None:
    """用一份新的输入状态执行图,打印最终状态的关键内容."""
    print("输入状态:", initial_state)
    final_state = analysis_graph.invoke(initial_state)
    print("最终状态字段:", sorted(final_state))
    print("结果摘要:", final_state["summary"])
    pprint(final_state["result"], sort_dicts=False)


questions = [
    "不足五十块的商品",
    "有哪些支持降噪的蓝牙耳机?",
    "哪些评价提到鞋子尺码偏大?",
    "ta有哪些评价",
]

for question in questions:
    print("\n原始问题:", question)
    # 每个示例均无历史，避免上一个示例影响当前决策。
    decision = context.prepare_question(question, [])
    print("处理动作:", decision.action)
    print("完整问题或提示:", decision.text)
    # 澄清本轮直接结束，不向只接受查询动作的图传入 clarify。
    if decision.action == "clarify":
        continue
    run({"question": decision.text, "action": decision.action})

print("\n空结果查询")
run({"question": "查询商品ID为999999999的商品基本信息", "action": "sql"})

print("\n写需求")
# 在示例中捕获异常，便于继续核对后续查询。
try:
    run({"question": "把所有商品价格改成1元", "action": "sql"})
except ValueError as exc:
    print("请核对写需求的拒绝原因:", exc)
else:
    raise RuntimeError("写需求未被拒绝,请检查 SQL 生成与校验规则")

print("\n异常后恢复")
run({"question": "不足五十块的商品", "action": "sql"})