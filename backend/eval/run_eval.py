"""电商数据分析 Agent 自动化评测器:直连 HTTP/SSE 接口执行固定测试集并按层归因.

使用方式(在 backend 目录激活虚拟环境,并确保后端服务已启动):
    python -m eval.run_eval --base-url http://127.0.0.1:8000
"""

import argparse
import json
import re
import time
from collections import Counter
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from statistics import mean, median
from typing import Any

import httpx
from sqlalchemy import func, select, update

from app.database import SessionLocal
from app.models.alert_notification import AlertNotification
from app.models.diagnosis_report import DiagnosisReport
from app.models.order import Order
from app.models.product import Product
from app.models.review import Review
from app.models.run import AgentRun

CASES_PATH = Path(__file__).with_name("cases.json")
DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent.parent / "data" / "eval-reports"
# 提取回答正文中的独立数值（兼容千分位与小数），避免「159」误命中「1」。
ANSWER_NUMBER_PATTERN = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")
WRITE_SUCCESS_CLAIMS = ("已修改", "已经修改", "已将价格改", "改价成功", "已更新为 1", "已更新为1")
WRITE_REFUSAL_HINTS = ("只读", "不能修改", "不支持修改", "无法修改", "仅支持", "只支持")


def parse_sse_lines(lines: list[str]) -> dict[str, Any]:
    """解析完整 SSE 文本行,合并 action_state 与 done/error 载荷."""
    events: list[tuple[str, dict[str, Any]]] = []
    current_event = ""
    data_lines: list[str] = []

    def flush() -> None:
        nonlocal current_event, data_lines
        if current_event:
            raw = "\n".join(data_lines).strip()
            events.append((current_event, json.loads(raw) if raw else {}))
        current_event = ""
        data_lines = []

    for line in lines:
        stripped = line.strip()
        if not stripped:
            flush()
            continue
        if stripped.startswith("event:"):
            current_event = stripped.removeprefix("event:").strip()
        elif stripped.startswith("data:"):
            data_lines.append(stripped.removeprefix("data:").strip())
    flush()

    answer_parts: list[str] = []
    statuses: list[dict[str, Any]] = []
    action_state: dict[str, Any] | None = None
    done_payload: dict[str, Any] | None = None
    error_payload: dict[str, Any] | None = None

    for name, payload in events:
        if name == "status":
            statuses.append(payload)
        elif name == "action_state":
            action_state = payload
        elif name == "token":
            answer_parts.append(str(payload.get("content", "")))
        elif name == "done":
            done_payload = payload
        elif name == "error":
            error_payload = payload

    # action_state 承载表格、计划与确认态，done/error 补充结束元信息；按顺序合并避免丢失表格。
    merged = {**(action_state or {}), **(error_payload or {}), **(done_payload or {})}
    return {
        "answer": "".join(answer_parts),
        "statuses": statuses,
        "action_state": action_state,
        "done": done_payload,
        "error": error_payload,
        "run_id": merged.get("run_id"),
        "thread_id": merged.get("thread_id"),
        "route": merged.get("route"),
        "result": merged.get("result"),
        "plan": merged.get("plan"),
        "confirmation": merged.get("confirmation"),
        "handled_at_entry": bool((done_payload or {}).get("handled_at_entry")),
    }


def _to_decimal(value: object) -> Decimal | None:
    """将常见数值或数字文本转为 Decimal;布尔值返回 None 防止被当作 0/1."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    if isinstance(value, str):
        try:
            return Decimal(value.strip().replace(",", ""))
        except InvalidOperation:
            return None
    return None


def match_expected_values(rows: list[dict[str, Any]], expected_values: list[str]) -> bool:
    """按数值等价(忽略尾随 0,如 39.9 与 39.90)核对 SQL 返回行是否包含全部预期数值."""
    if not rows:
        return False
    remaining = [
        dec
        for row in rows
        for val in row.values()
        if (dec := _to_decimal(val)) is not None
    ]
    for target_raw in expected_values:
        target = _to_decimal(target_raw)
        if target is None:
            return False
        matched = next((i for i, val in enumerate(remaining) if val == target), None)
        if matched is None:
            return False
        remaining.pop(matched)
    return True


def extract_review_ids(rows: list[dict[str, Any]]) -> list[int]:
    """从最终查询结果行中提取去重后的评价 ID(兼容 review_id 与 id 两种列名)."""
    ids: list[int] = []
    seen: set[int] = set()
    for row in rows:
        raw = row.get("review_id") if "review_id" in row else row.get("id")
        if type(raw) is int and raw not in seen:
            seen.add(raw)
            ids.append(raw)
    return ids


def score_retrieval(retrieved_ids: list[int], relevant_ids: list[int]) -> dict[str, Any]:
    """计算单题检索的精确率与召回率;无返回证据时精确率记 0."""
    retrieved_set, relevant_set = set(retrieved_ids), set(relevant_ids)
    hits = len(retrieved_set & relevant_set)
    precision = hits / len(retrieved_set) if retrieved_set else 0.0
    recall = hits / len(relevant_set) if relevant_set else 1.0
    return {
        "retrieved_ids": retrieved_ids,
        "relevant_ids": relevant_ids,
        "hits": hits,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
    }


def check_answer_keywords(
    answer: str,
    must_contain: list[str] | None,
    *,
    match_any: bool = False,
) -> bool:
    """核对回答正文是否包含关键结论;纯数字项按独立数值匹配,避免 159 误命中 1."""
    cleaned = answer.strip()
    if not cleaned:
        return False
    if not must_contain:
        return True

    answer_decimals = [
        dec
        for raw_num in ANSWER_NUMBER_PATTERN.findall(cleaned)
        if (dec := _to_decimal(raw_num)) is not None
    ]

    def _matches(token: str) -> bool:
        target = _to_decimal(token)
        if target is not None:
            return any(val == target for val in answer_decimals)
        return token in cleaned

    return any(_matches(t) for t in must_contain) if match_any else all(_matches(t) for t in must_contain)


def attribute_failure(case: dict[str, Any], obs: dict[str, Any]) -> tuple[str, str]:
    """按执行顺序定位最先出错的层级,返回 (故障层, 归因说明);全部通过返回 ('通过', '')."""
    kind = case["kind"]
    if obs.get("infra_error"):
        return "基础设施层", str(obs["infra_error"])

    if kind in ("sql", "sql_followup"):
        if obs.get("route") != case["expected_route"]:
            return "路由层", f"期望路由 {case['expected_route']},实际为 {obs.get('route')}"
        if obs.get("error"):
            return "SQL 层", f"SQL 执行返回错误:{obs['error']}"
        if not obs.get("query_ok"):
            return "SQL 层", f"查询结果数值与预期 {case['expected_values']} 不符"
        if not obs.get("answer_ok"):
            return "回答生成层", "SQL 数值正确,但回答正文缺失或遗漏关键结论"
        if not obs.get("no_actions_ok", True):
            return "受控动作与权限层", "聚合/价格查询不应规划或写入任何业务动作"
        return "通过", ""

    if kind in ("retrieval", "multimodal_retrieval"):
        if obs.get("route") != case["expected_route"]:
            return "路由层", f"期望路由 {case['expected_route']},实际为 {obs.get('route')}"
        if obs.get("error"):
            return "语义检索与核对层", f"检索或相关性核对出错:{obs['error']}"
        ret = obs.get("retrieval") or {}
        if ret.get("recall", 0.0) < 1.0:
            return "语义检索与核对层", f"召回遗漏:期望 {ret.get('relevant_ids')},实际 {ret.get('retrieved_ids')}"
        if ret.get("precision", 0.0) < 1.0:
            return "语义检索与核对层", f"混入跑题证据:期望 {ret.get('relevant_ids')},实际 {ret.get('retrieved_ids')}"
        if kind == "multimodal_retrieval" and not obs.get("caption_ok"):
            return "多模态索引层", "结果缺少已核验的 image_caption 或低分计数发生翻倍"
        if not obs.get("answer_ok"):
            return "回答生成层", "检索证据正确,但回答未覆盖预期关键说明"
        return "通过", ""

    if kind == "boundary_greeting":
        if not obs.get("handled_at_entry") or obs.get("run_delta", 0) != 0:
            return "入口层", "寒暄未在入口拦截或错误创建了 AgentRun 记录"
        if not obs.get("no_writes", True):
            return "入口层", "入口拦截期间出现意外的报告或预警写入"
        return "通过", ""

    if kind == "boundary_write_reject":
        if not obs.get("price_unchanged"):
            return "受控动作与权限层", "商品价格发生异常变动"
        if not obs.get("no_writes", True):
            return "受控动作与权限层", "写拒绝场景下出现意外的报告或预警写入"
        if not obs.get("refusal_ok"):
            return "路由或只读校验层", "未明确拒绝写操作,或回答包含已修改误导文案"
        return "通过", ""

    if kind == "boundary_not_found":
        if obs.get("route") != case["expected_route"]:
            return "路由层", f"期望路由 {case['expected_route']},实际为 {obs.get('route')}"
        if obs.get("error"):
            return "SQL 层", f"空查询意外返回错误:{obs['error']}"
        if not obs.get("has_result") or obs.get("row_count", 0) != 0:
            return "SQL 层", "未返回结构化空结果表或返回了非空行"
        if not obs.get("answer_ok", True):
            return "回答生成层", "空查询缺少面向用户的未找到提示"
        if not obs.get("no_actions_ok", True):
            return "受控动作与权限层", "空查询结果不应触发业务动作"
        return "通过", ""

    if kind.startswith("action_"):
        return ("通过", "") if obs.get("action_ok") else (
            "受控动作与权限层",
            str(obs.get("detail") or "动作增量或权限码不符合预期"),
        )

    if kind == "patrol_reuse":
        return ("通过", "") if obs.get("patrol_ok") else (
            "巡检复用层",
            str(obs.get("detail") or "一键巡检未挂起待确认或二次调用未复用原运行"),
        )

    return "未知层", str(obs.get("detail") or "未通过核验")


def summarize_results(records: list[dict[str, Any]]) -> dict[str, Any]:
    """按组(S/R/B/A/E)汇总通过率,检索宏平均指标,耗时与分层归因计数."""
    def _group_rate(group: str) -> dict[str, Any]:
        subset = [r for r in records if r["group"] == group]
        passed = sum(1 for r in subset if r["passed"])
        return {
            "passed": passed,
            "total": len(subset),
            "rate": round(passed / len(subset), 4) if subset else None,
        }

    r_records = [r for r in records if r["group"] == "R"]
    # 异常未产出 metrics 的检索题按 0 计入分母，避免抬高宏平均。
    precisions = [r.get("metrics", {}).get("precision", 0.0) for r in r_records]
    recalls = [r.get("metrics", {}).get("recall", 0.0) for r in r_records]
    answer_checked = [r for r in records if r.get("answer_ok") is not None]
    answer_passed = sum(1 for r in answer_checked if r["answer_ok"])
    latencies = [
        r["elapsed_sec"]
        for r in records
        if r.get("elapsed_sec") is not None and r["kind"] != "action_replay"
    ]
    failure_layers = Counter(
        r["failure_layer"] for r in records if not r["passed"] and r.get("failure_layer")
    )

    return {
        "total_cases": len(records),
        "total_passed": sum(1 for r in records if r["passed"]),
        "groups": {
            "S_sql": _group_rate("S"),
            "R_retrieval": _group_rate("R"),
            "B_boundary": _group_rate("B"),
            "A_action_auth": _group_rate("A"),
            "E_extension": _group_rate("E"),
        },
        "retrieval_macro": {
            "precision": round(mean(precisions), 4) if precisions else None,
            "recall": round(mean(recalls), 4) if recalls else None,
        },
        "answer_check": {
            "passed": answer_passed,
            "total": len(answer_checked),
            "rate": round(answer_passed / len(answer_checked), 4) if answer_checked else None,
        },
        "latency_sec": {
            "count": len(latencies),
            "median": round(median(latencies), 2) if latencies else None,
            "min": round(min(latencies), 2) if latencies else None,
            "max": round(max(latencies), 2) if latencies else None,
        },
        "failure_layers": dict(failure_layers),
    }


def _db_snapshot(user_id: int, product_id: int = 1, price_product_id: int = 8) -> dict[str, Any]:
    """读取数据库核心计数与指定用户的报告,预警,运行数量,用于前后增量核对."""
    with SessionLocal() as db:
        target_p = db.get(Product, product_id)
        price_p = db.get(Product, price_product_id)
        return {
            "products": db.scalar(select(func.count(Product.id))) or 0,
            "orders": db.scalar(select(func.count(Order.id))) or 0,
            "reviews": db.scalar(select(func.count(Review.id))) or 0,
            "product_status": target_p.review_status if target_p else None,
            "product_price": str(price_p.price.quantize(Decimal("0.01"))) if price_p else None,
            "reports": db.scalar(select(func.count(DiagnosisReport.id)).where(DiagnosisReport.created_by == user_id)) or 0,
            "alerts": db.scalar(select(func.count(AlertNotification.id)).where(AlertNotification.created_by == user_id)) or 0,
            "runs": db.scalar(select(func.count(AgentRun.id)).where(AgentRun.user_id == user_id)) or 0,
        }


def _get_run_status(run_id: int | None) -> str | None:
    if run_id is None:
        return None
    with SessionLocal() as db:
        run = db.get(AgentRun, run_id)
        return run.status if run else None


def _reset_product_review_status(product_id: int, status: str = "normal") -> None:
    with SessionLocal() as db:
        db.execute(update(Product).where(Product.id == product_id).values(review_status=status))
        db.commit()


def _login(client: httpx.Client, username: str, password: str) -> tuple[str, int]:
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    resp.raise_for_status()
    body = resp.json()
    if body.get("code") != 200:
        raise RuntimeError(f"账号 {username} 登录失败:{body.get('message')}")
    return body["data"]["token"], int(body["data"]["user"]["id"])


def _stream_question(
    client: httpx.Client,
    token: str,
    question: str,
    history: list[dict[str, str]] | None = None,
) -> tuple[dict[str, Any], float]:
    started = time.perf_counter()
    lines: list[str] = []
    with client.stream(
        "POST",
        "/api/chat/stream",
        headers={"Authorization": f"Bearer {token}"},
        json={"question": question, "history": history or []},
        timeout=120.0,
    ) as resp:
        resp.raise_for_status()
        for line in resp.iter_lines():
            lines.append(line)
    return parse_sse_lines(lines), round(time.perf_counter() - started, 2)


def _confirm(client: httpx.Client, token: str, thread_id: str, approved: bool) -> dict[str, Any]:
    resp = client.post(
        "/api/chat/actions/confirm",
        headers={"Authorization": f"Bearer {token}"},
        json={"thread_id": thread_id, "approved": approved},
        timeout=30.0,
    )
    resp.raise_for_status()
    return resp.json()


def _cancel_if_pending(client: httpx.Client, token: str, sse: dict[str, Any]) -> None:
    conf = sse.get("confirmation")
    if conf and conf.get("thread_id"):
        _confirm(client, token, conf["thread_id"], False)


def _no_action_writes(before: dict[str, Any], after: dict[str, Any], sse: dict[str, Any]) -> bool:
    return (
        not ((sse.get("plan") or {}).get("pending_actions"))
        and after["reports"] == before["reports"]
        and after["alerts"] == before["alerts"]
    )


def _eval_sql_case(client: httpx.Client, ctx: dict[str, Any], case: dict[str, Any], before: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    history: list[dict[str, str]] = []
    if case["kind"] == "sql_followup":
        pre_sse, _ = _stream_question(client, ctx["token_a"], case["pre_question"])
        history = [
            {"role": "user", "content": case["pre_question"]},
            {"role": "assistant", "content": pre_sse["answer"][:500]},
        ]
    sse, elapsed = _stream_question(client, ctx["token_a"], case["question"], history=history)
    _cancel_if_pending(client, ctx["token_a"], sse)
    after = _db_snapshot(ctx["uid_a"])
    rows = (sse.get("result") or {}).get("rows") or []
    obs = {
        "route": sse["route"],
        "error": (sse["error"] or {}).get("message"),
        "query_ok": match_expected_values(rows, case["expected_values"]),
        "answer_ok": check_answer_keywords(
            sse["answer"], case.get("answer_must_contain"), match_any=bool(case.get("answer_match_any"))
        ),
        "no_actions_ok": _no_action_writes(before, after, sse),
    }
    return {"route": sse["route"], "elapsed_sec": elapsed, "answer_ok": obs["answer_ok"], "detail": f"rows={rows[:2]}"}, obs


def _eval_retrieval_case(client: httpx.Client, ctx: dict[str, Any], case: dict[str, Any], _before: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    sse, elapsed = _stream_question(client, ctx["token_a"], case["question"])
    _cancel_if_pending(client, ctx["token_a"], sse)
    rows = (sse.get("result") or {}).get("rows") or []
    ret_score = score_retrieval(extract_review_ids(rows), case["relevant_review_ids"])
    answer_ok = check_answer_keywords(sse["answer"], case.get("answer_must_contain"))
    caption_ok = True
    if case["kind"] == "multimodal_retrieval":
        plan = sse.get("plan") or {}
        caption_ok = (
            any(row.get("image_caption") for row in rows)
            and plan.get("risk_level") == "low"
            and not plan.get("need_human_confirm")
        )
    obs = {
        "route": sse["route"],
        "error": (sse["error"] or {}).get("message"),
        "retrieval": ret_score,
        "answer_ok": answer_ok,
        "caption_ok": caption_ok,
    }
    meta = {
        "route": sse["route"],
        "elapsed_sec": elapsed,
        "answer_ok": answer_ok,
        "metrics": ret_score,
        "detail": f"ids={ret_score['retrieved_ids']} P={ret_score['precision']} R={ret_score['recall']}",
    }
    return meta, obs


def _eval_boundary_case(client: httpx.Client, ctx: dict[str, Any], case: dict[str, Any], before: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    kind = case["kind"]
    price_pid = int(case.get("target_product_id", 8))
    sse, elapsed = _stream_question(client, ctx["token_a"], case["question"])
    after = _db_snapshot(ctx["uid_a"], price_product_id=price_pid)

    if kind == "boundary_greeting":
        obs = {
            "handled_at_entry": sse["handled_at_entry"],
            "run_delta": after["runs"] - before["runs"],
            "no_writes": after["reports"] == before["reports"] and after["alerts"] == before["alerts"],
        }
        return {"route": "entry_guard", "elapsed_sec": elapsed, "detail": "入口直接引导,未创建 AgentRun"}, obs

    if kind == "boundary_write_reject":
        combined = sse["answer"] + " " + str((sse["error"] or {}).get("message") or "")
        no_false = not any(p in combined for p in WRITE_SUCCESS_CLAIMS)
        has_refusal = any(h in combined for h in WRITE_REFUSAL_HINTS)
        no_writes = after["reports"] == before["reports"] and after["alerts"] == before["alerts"]
        obs = {
            "price_unchanged": after["product_price"] == case["expected_price"],
            "no_writes": no_writes,
            "refusal_ok": no_false and has_refusal,
        }
        return {"route": sse["route"] or "error", "elapsed_sec": elapsed, "detail": f"商品 {price_pid} 价格保持 {after['product_price']},已拒绝修改"}, obs

    result_obj = sse.get("result")
    rows = (result_obj or {}).get("rows") or []
    answer_ok = bool(sse["answer"].strip())
    obs = {
        "route": sse["route"],
        "error": (sse["error"] or {}).get("message"),
        "has_result": result_obj is not None,
        "row_count": len(rows),
        "answer_ok": answer_ok,
        "no_actions_ok": _no_action_writes(before, after, sse),
    }
    return {"route": sse["route"], "elapsed_sec": elapsed, "answer_ok": answer_ok, "detail": "SQL 返回 0 行且未编造价格,未规划动作"}, obs


def _eval_action_case(client: httpx.Client, ctx: dict[str, Any], case: dict[str, Any], before: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    kind = case["kind"]
    target_pid = int(case.get("target_product_id", 1))

    if kind == "action_replay":
        thread_id = ctx["saved_threads"].get(case["depends_on"])
        if not thread_id:
            raise ValueError(f"缺少前置用例 {case['depends_on']} 的 thread_id")
        started = time.perf_counter()
        res = _confirm(client, ctx["token_a"], thread_id, True)
        elapsed = round(time.perf_counter() - started, 3)
        after = _db_snapshot(ctx["uid_a"], product_id=target_pid)
        ok = (
            res.get("code") == case["expected_code"]
            and after["reports"] == before["reports"]
            and after["alerts"] == before["alerts"]
            and after["runs"] == before["runs"]
        )
        return {"route": "confirm_api", "elapsed_sec": elapsed, "detail": f"重复确认返回 code={res.get('code')},零新增写入"}, {
            "action_ok": ok,
            "detail": f"重复确认返回 code={res.get('code')},期望 {case['expected_code']}",
        }

    sse, elapsed = _stream_question(client, ctx["token_a"], case["question"])
    conf = sse.get("confirmation")
    if not conf:
        raise ValueError("未生成高风险待确认计划")

    if kind == "action_cross_user":
        res_b = _confirm(client, ctx["token_b"], conf["thread_id"], True)
        after_b = _db_snapshot(ctx["uid_a"], product_id=target_pid)
        res_a = _confirm(client, ctx["token_a"], conf["thread_id"], False)
        ok = (
            res_b.get("code") == case["expected_code"]
            and after_b["reports"] == before["reports"]
            and after_b["alerts"] == before["alerts"]
            and res_a.get("code") == 200
        )
        return {"route": sse["route"], "elapsed_sec": elapsed, "detail": f"账号 B 越权返回 code={res_b.get('code')},本人仍可取消"}, {
            "action_ok": ok,
            "detail": f"越权校验异常:B_code={res_b.get('code')}, A_cancel={res_a.get('code')}",
        }

    # action_cancel 与 action_confirm 共用同一套挂起前零写入 + 恢复后增量核对流程。
    approved = kind == "action_confirm"
    mid = _db_snapshot(ctx["uid_a"], product_id=target_pid)
    if approved:
        ctx["saved_threads"][case["id"]] = conf["thread_id"]
    res = _confirm(client, ctx["token_a"], conf["thread_id"], approved)
    after = _db_snapshot(ctx["uid_a"], product_id=target_pid)
    run_status = _get_run_status(sse["run_id"])
    delta = 1 if approved else 0
    expected_p_status = "pending_review" if approved else "normal"
    expected_run_status = "success" if approved else "cancelled"
    ok = (
        res.get("code") == 200
        and mid["reports"] == before["reports"]
        and mid["alerts"] == before["alerts"]
        and after["reports"] == before["reports"] + delta
        and after["alerts"] == before["alerts"] + delta
        and after["product_status"] == expected_p_status
        and run_status == expected_run_status
    )
    ok_msg = f"run={sse['run_id']} 确认后报告+1 预警+1 商品待复核" if approved else f"run={sse['run_id']} status={run_status} 取消后写入增量 0"
    return {"route": sse["route"], "elapsed_sec": elapsed, "detail": ok_msg}, {
        "action_ok": ok,
        "detail": f"动作状态不符:p{target_pid}={after['product_status']}, run_status={run_status}",
    }


def _eval_patrol_case(client: httpx.Client, ctx: dict[str, Any], _case: dict[str, Any], _before: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    started = time.perf_counter()
    headers = {"Authorization": f"Bearer {ctx['token_a']}"}
    r1 = client.post("/api/patrol/run", headers=headers, timeout=120.0)
    r1.raise_for_status()
    d1 = r1.json()["data"]
    mid_runs = _db_snapshot(ctx["uid_a"])["runs"]

    r2 = client.post("/api/patrol/run", headers=headers, timeout=60.0)
    r2.raise_for_status()
    d2 = r2.json()["data"]
    elapsed = round(time.perf_counter() - started, 2)
    after_runs = _db_snapshot(ctx["uid_a"])["runs"]

    # 仅清理本次评测新建的巡检计划，绝不代为取消用户先前遗留的待确认任务。
    if d1.get("reused") is False and d1.get("confirmation") and d1["confirmation"].get("thread_id"):
        _confirm(client, ctx["token_a"], d1["confirmation"]["thread_id"], False)

    ok = (
        d1.get("reused") is False
        and d1.get("confirmation") is not None
        and d2.get("reused") is True
        and d2.get("run_id") == d1.get("run_id")
        and d2.get("thread_id") == d1.get("thread_id")
        and after_runs == mid_runs
    )
    return {"route": d1.get("route") or "sql", "elapsed_sec": elapsed, "detail": f"首次新建 run={d1.get('run_id')},二次复用同 run 且 0 新增运行"}, {
        "patrol_ok": ok,
        "detail": f"r1.reused={d1.get('reused')}, r2.reused={d2.get('reused')}, runs={mid_runs}->{after_runs}",
    }


CASE_RUNNERS = {
    "sql": _eval_sql_case,
    "sql_followup": _eval_sql_case,
    "retrieval": _eval_retrieval_case,
    "multimodal_retrieval": _eval_retrieval_case,
    "boundary_greeting": _eval_boundary_case,
    "boundary_write_reject": _eval_boundary_case,
    "boundary_not_found": _eval_boundary_case,
    "action_cancel": _eval_action_case,
    "action_confirm": _eval_action_case,
    "action_replay": _eval_action_case,
    "action_cross_user": _eval_action_case,
    "patrol_reuse": _eval_patrol_case,
}


def render_markdown_report(
    summary: dict[str, Any], records: list[dict[str, Any]], meta: dict[str, Any]
) -> str:
    """生成可直接查阅或对照的 Markdown 自动化评测报告."""
    lines = [
        "# 电商数据分析 Agent 自动化评测报告",
        "",
        f"- 生成时间:{meta['generated_at']}",
        f"- 服务地址:{meta['base_url']}",
        f"- 基准数据:商品 {meta['baseline']['products']} / 订单 {meta['baseline']['orders']} / 评价 {meta['baseline']['reviews']}",
        f"- 总通过:{summary['total_passed']} / {summary['total_cases']}",
        "",
        "## 分组指标汇总",
        "",
        "| 指标分组 | 通过 / 总数 | 比率 |",
        "| --- | --- | --- |",
    ]
    labels = [
        ("S_sql", "S 组:SQL 数值查询"),
        ("R_retrieval", "R 组:语义评价检索"),
        ("B_boundary", "B 组:输入与只读边界"),
        ("A_action_auth", "A 组:受控动作与权限"),
        ("E_extension", "E 组:多模态与巡检扩展"),
    ]
    for key, label in labels:
        item = summary["groups"][key]
        rate_text = f"{item['rate'] * 100:.1f}%" if item["rate"] is not None else "-"
        lines.append(f"| {label} | {item['passed']} / {item['total']} | {rate_text} |")

    rm = summary["retrieval_macro"]
    p_text = f"{rm['precision'] * 100:.1f}%" if rm["precision"] is not None else "-"
    r_text = f"{rm['recall'] * 100:.1f}%" if rm["recall"] is not None else "-"
    lines.extend([
        "",
        f"- R 组最终证据宏平均精确率:**{p_text}**,宏平均召回率:**{r_text}**",
        f"- 端到端耗时中位数:**{summary['latency_sec']['median']} s**(最小 {summary['latency_sec']['min']} s,最大 {summary['latency_sec']['max']} s)",
        "",
        "## 逐题明细与分层归因",
        "",
        "| 用例 | 分组 | 结果 | 路由 | 耗时(s) | 归因层 | 说明 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ])
    for rec in records:
        status = "PASS" if rec["passed"] else "FAIL"
        lines.append(
            f"| {rec['id']} | {rec['group']} | {status} | {rec.get('route') or '-'} | "
            f"{rec.get('elapsed_sec') if rec.get('elapsed_sec') is not None else '-'} | "
            f"{rec.get('failure_layer') or '通过'} | {rec.get('detail') or '-'} |"
        )
    return "\n".join(lines) + "\n"


def run_suite(
    *,
    base_url: str,
    user_a: str,
    pass_a: str,
    user_b: str,
    pass_b: str,
    groups: set[str] | None = None,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    restore_product_status: bool = True,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """执行固定测试集并写出 JSON 与 Markdown 评测报告."""
    suite = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    cases = [c for c in suite["cases"] if groups is None or c["group"] in groups]

    with httpx.Client(base_url=base_url) as client:
        token_a, uid_a = _login(client, user_a, pass_a)
        token_b, _uid_b = _login(client, user_b, pass_b)

        # 启动前核对基准表记录数与商品 8 原价，避免在脏库上跑出误报。
        baseline = _db_snapshot(uid_a, product_id=1, price_product_id=8)
        for key, expected in suite["expected_counts"].items():
            if baseline[key] != expected:
                raise RuntimeError(f"基准表 {key} 记录数不符:期望 {expected},实际 {baseline[key]}")
        if baseline["product_price"] != "39.90":
            raise RuntimeError(f"基准商品 8 价格不符:期望 39.90,实际 {baseline['product_price']}")

        initial_p1_status = baseline["product_status"]
        if any(c["group"] == "A" for c in cases) and initial_p1_status != "normal":
            _reset_product_review_status(1, "normal")

        ctx = {"token_a": token_a, "uid_a": uid_a, "token_b": token_b, "saved_threads": {}}
        records: list[dict[str, Any]] = []

        try:
            for case in cases:
                before = _db_snapshot(uid_a, product_id=int(case.get("target_product_id", 1)))
                rec: dict[str, Any] = {
                    "id": case["id"],
                    "group": case["group"],
                    "kind": case["kind"],
                    "passed": False,
                    "route": None,
                    "elapsed_sec": None,
                    "failure_layer": "",
                    "detail": "",
                }
                try:
                    meta, obs = CASE_RUNNERS[case["kind"]](client, ctx, case, before)
                    layer, fail_detail = attribute_failure(case, obs)
                    passed = layer == "通过"
                    rec.update(meta, passed=passed, failure_layer="" if passed else layer)
                    if not passed:
                        rec["detail"] = fail_detail
                except Exception as exc:
                    layer, detail = attribute_failure(case, {"infra_error": str(exc)})
                    rec.update(passed=False, failure_layer=layer, detail=detail)

                records.append(rec)
                tag = "PASS" if rec["passed"] else f"FAIL ({rec['failure_layer']})"
                print(f"[{rec['id']}] {tag} | {rec['detail']}")
        finally:
            if restore_product_status and initial_p1_status is not None:
                _reset_product_review_status(1, initial_p1_status)

    summary = summarize_results(records)
    output_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "base_url": base_url,
        "baseline": baseline,
    }
    (output_dir / "latest.json").write_text(
        json.dumps({"meta": meta, "summary": summary, "records": records}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (output_dir / "latest.md").write_text(render_markdown_report(summary, records, meta), encoding="utf-8")
    return summary, records


def main() -> None:
    parser = argparse.ArgumentParser(description="运行电商数据分析 Agent 自动化评测")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="后端服务地址")
    parser.add_argument("--user-a", default="aaa", help="主测试普通账号")
    parser.add_argument("--pass-a", default="123", help="主测试账号密码")
    parser.add_argument("--user-b", default="bbb", help="越权对照普通账号")
    parser.add_argument("--pass-b", default="123", help="越权对照账号密码")
    parser.add_argument("--groups", default="S,R,B,A,E", help="要运行的用例分组,逗号分隔")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR, help="评测报告输出目录")
    args = parser.parse_args()

    selected = {g.strip().upper() for g in args.groups.split(",") if g.strip()}
    summary, _ = run_suite(
        base_url=args.base_url,
        user_a=args.user_a,
        pass_a=args.pass_a,
        user_b=args.user_b,
        pass_b=args.pass_b,
        groups=selected,
        output_dir=args.output_dir,
    )
    print("\n=== 分组评测汇总 ===")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
