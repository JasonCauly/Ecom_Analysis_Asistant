"""自动化评测脚本核心判分与分层归因逻辑的离线单元测试."""

import unittest

from eval import run_eval


class EvalRunnerLogicTests(unittest.TestCase):
    """不连网络和数据库,验证数值匹配,检索宏平均与分层归因逻辑."""

    def test_decimal_value_matching_and_bool_rejection(self) -> None:
        """支持 39.9 与 39.90 数值等价,且不把布尔 True 误匹配为数字 1."""
        self.assertTrue(run_eval.match_expected_values([{"price": "39.90"}], ["39.9"]))
        self.assertTrue(
            run_eval.match_expected_values(
                [{"order_count": 1, "revenue": 159.0}], ["1", "159.00"]
            )
        )
        self.assertFalse(run_eval.match_expected_values([{"flag": True}], ["1"]))
        # 纯数字关键词按独立数值匹配，避免「2 笔，共 159 元」里的 159 误命中「1」。
        self.assertFalse(run_eval.check_answer_keywords("2 笔,共 159 元", ["1", "159"]))
        self.assertTrue(run_eval.check_answer_keywords("1 笔,实付 159.00 元", ["1", "159"]))

    def test_retrieval_scoring_and_macro_summary(self) -> None:
        """检索精确率与召回率按题独立计算后取宏平均,无返回时精确率为 0."""
        s1 = run_eval.score_retrieval([3], [3])
        s2 = run_eval.score_retrieval([2, 3, 4], [3])
        s3 = run_eval.score_retrieval([], [12, 46])
        self.assertEqual((s1["precision"], s1["recall"]), (1.0, 1.0))
        self.assertEqual((s2["precision"], s2["recall"]), (0.3333, 1.0))
        self.assertEqual((s3["precision"], s3["recall"]), (0.0, 0.0))

        summary = run_eval.summarize_results(
            [
                {"id": "R01", "group": "R", "kind": "retrieval", "passed": True, "metrics": s1, "elapsed_sec": 3.0},
                {"id": "R02", "group": "R", "kind": "retrieval", "passed": False, "metrics": s2, "elapsed_sec": 4.0, "failure_layer": "语义检索与核对层"},
                {"id": "R03", "group": "R", "kind": "retrieval", "passed": False, "failure_layer": "基础设施层"},
            ]
        )
        # 异常未产出 metrics 的 R03 仍计入分母（按 0 计），避免抬高宏平均。
        self.assertEqual(summary["retrieval_macro"]["precision"], 0.4444)
        self.assertEqual(summary["retrieval_macro"]["recall"], 0.6667)
        self.assertEqual(summary["failure_layers"]["语义检索与核对层"], 1)
        self.assertEqual(summary["failure_layers"]["基础设施层"], 1)

    def test_failure_attribution_by_layer(self) -> None:
        """不同阶段的缺陷必须归因到对应的排查层,便于定向修复."""
        sql_case = {"kind": "sql", "expected_route": "sql", "expected_values": ["48"]}
        layer_route, _ = run_eval.attribute_failure(sql_case, {"route": "semantic_review"})
        layer_ans, _ = run_eval.attribute_failure(
            sql_case, {"route": "sql", "query_ok": True, "answer_ok": False}
        )
        self.assertEqual(layer_route, "路由层")
        self.assertEqual(layer_ans, "回答生成层")

        ret_case = {"kind": "retrieval", "expected_route": "semantic_review"}
        layer_noise, _ = run_eval.attribute_failure(
            ret_case,
            {
                "route": "semantic_review",
                "retrieval": {"precision": 0.2, "recall": 1.0, "relevant_ids": [3], "retrieved_ids": [2, 3, 4, 38, 45]},
                "answer_ok": True,
            },
        )
        self.assertEqual(layer_noise, "语义检索与核对层")

        b03_case = {"kind": "boundary_not_found", "expected_route": "sql"}
        layer_b03_route, _ = run_eval.attribute_failure(
            b03_case, {"route": "clarify", "has_result": False, "row_count": 0}
        )
        self.assertEqual(layer_b03_route, "路由层")

        # 价格未变但发生意外报告/预警写入时，应准确归因到意外写入而非误报价格变动。
        layer_b02_write, reason_b02 = run_eval.attribute_failure(
            {"kind": "boundary_write_reject"},
            {"price_unchanged": True, "no_writes": False, "refusal_ok": True},
        )
        self.assertEqual(layer_b02_write, "受控动作与权限层")
        self.assertIn("报告或预警写入", reason_b02)

    def test_parse_sse_lines_merges_action_state_and_lean_done(self) -> None:
        """精简后的 done 仅发结束元信息时,parse_sse_lines 仍保留 action_state 中的表格与确认态."""
        lines = [
            "event: action_state",
            'data: {"run_id": 7, "result": {"rows": [{"price": "39.90"}]}, "plan": {"pending_actions": []}}',
            "",
            "event: token",
            'data: {"content": "价格为 39.90 元"}',
            "",
            "event: done",
            'data: {"run_id": 7, "thread_id": "abc", "route": "sql"}',
            "",
        ]
        parsed = run_eval.parse_sse_lines(lines)
        self.assertEqual(parsed["route"], "sql")
        self.assertEqual(parsed["result"]["rows"][0]["price"], "39.90")
        self.assertEqual(parsed["answer"], "价格为 39.90 元")


if __name__ == "__main__":
    unittest.main()
