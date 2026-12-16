"""主程序侧 MCP 客户端:按次建立并关闭 stdio 会话,解耦图节点与底层查询实现.

调用链:
    LangGraph 节点 -> mcp_client.query_mysql / query_chroma
    -> stdio 子进程(python -m app.mcp_server.server)-> 现有只读服务
"""

import asyncio
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from app.common.exceptions import BusinessException
from app.services import usage_service

logger = logging.getLogger(__name__)

# 定位 backend 根目录，确保子进程无论在哪个工作目录被拉起都能 import app.*。
BACKEND_ROOT = Path(__file__).resolve().parents[2]
# 单次 MCP 调用超时阈值（秒），覆盖子进程启动、握手与执行。
CALL_TIMEOUT_SECONDS = 120.0

# 工具白名单：必须与 app/mcp_server/server.py 中 @mcp.tool() 注册名一致。
TOOL_MYSQL = "query_mysql_tool"
TOOL_CHROMA = "query_chroma_tool"
TOOL_LOGS = "query_logs_tool"
ALLOWED_TOOLS = {TOOL_MYSQL, TOOL_CHROMA, TOOL_LOGS}


def server_params() -> StdioServerParameters:
    """构造 stdio 子进程启动参数,沿用当前虚拟环境并强制 UTF-8 编码."""
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"

    root = str(BACKEND_ROOT)
    pythonpath = env.get("PYTHONPATH", "")
    if root not in pythonpath.split(os.pathsep):
        env["PYTHONPATH"] = root + (os.pathsep + pythonpath if pythonpath else "")

    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "app.mcp_server.server"],
        env=env,
        cwd=root,
    )


def parse_tool_result(result: Any) -> dict[str, Any]:
    """解析 MCP CallToolResult;优先读 structuredContent,兼容文本 JSON 与 SDK 校验错误."""
    data: Any = getattr(result, "structuredContent", None)
    if not isinstance(data, dict):
        texts = [
            getattr(block, "text", "")
            for block in getattr(result, "content", None) or []
            if getattr(block, "text", "")
        ]
        joined = "\n".join(texts).strip()
        try:
            data = json.loads(joined) if joined else None
        except json.JSONDecodeError:
            data = None

    if getattr(result, "isError", False):
        # 服务端显式返回结构化业务失败（isError=True 且 ok=False）时交由上层按 error_type 还原异常。
        if isinstance(data, dict) and data.get("ok") is False:
            return data
        error_texts = [
            getattr(block, "text", "")
            for block in getattr(result, "content", None) or []
            if getattr(block, "text", "")
        ]
        logger.warning("MCP 工具返回执行错误:%s", " ".join(error_texts))
        raise ValueError("MCP 工具参数不合法或执行失败,请检查输入与后端日志")

    if not isinstance(data, dict) or not isinstance(data.get("ok"), bool):
        raise ValueError("MCP 工具返回结构不正确")
    return data


def _raise_tool_error(tool_name: str, data: dict[str, Any]) -> None:
    """将服务端返回的结构化失败载荷还原为对应的本地异常类型,保持既有失败语义."""
    error_type = data.get("error_type")
    message = str(data.get("error") or f"MCP 工具执行失败:{tool_name}")
    if error_type == "value_error":
        raise ValueError(message)
    if error_type == "business_error":
        raise BusinessException(message, code=int(data.get("code") or 500))
    if error_type == "api_error":
        raise BusinessException(message, code=502)
    raise BusinessException(message, code=500)


async def _call_tool_async(
    tool_name: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    """建立一次完整的 stdio 会话,退出并关闭子进程后再解析结果."""
    timer = asyncio.timeout(CALL_TIMEOUT_SECONDS)
    try:
        async with timer:
            async with stdio_client(server_params()) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.call_tool(tool_name, arguments=arguments)
    except BaseException as exc:
        # Windows 超时取消子进程管道时 anyio 可能抛 BrokenResourceError 异常组；已超时则统一转 TimeoutError。
        if timer.expired():
            raise TimeoutError("MCP 工具调用超时") from exc
        raise

    # 退出 ClientSession 与 stdio_client 后再解析，避免抛出的 ValueError 被包进 ExceptionGroup。
    return parse_tool_result(result)


def call_tool(
    tool_name: str, arguments: dict[str, Any] | None = None
) -> dict[str, Any]:
    """同步调用白名单内的 MCP 工具,供 LangGraph 同步节点与终端脚本使用."""
    if tool_name not in ALLOWED_TOOLS:
        raise ValueError(f"不支持的 MCP 工具:{tool_name}")

    payload = arguments or {}
    logger.info("MCP 调用工具 %s 参数键=%s", tool_name, list(payload.keys()))
    try:
        data = asyncio.run(_call_tool_async(tool_name, payload))
    except TimeoutError as exc:
        logger.warning("MCP 工具调用超时 tool=%s", tool_name)
        raise BusinessException("MCP 工具调用超时,请稍后重试", code=504) from exc
    except (BusinessException, ValueError):
        raise
    except Exception as exc:
        logger.exception("MCP 工具调用失败 tool=%s", tool_name)
        raise BusinessException(
            "MCP 工具调用失败,请检查环境配置与后端日志", code=500
        ) from exc

    # 先把子进程回传的模型用量并入当前作用域，再处理业务失败异常，确保失败调用同样计费。
    if isinstance(data.get("_usage"), list):
        usage_service.extend_usages(data["_usage"])

    if not data["ok"]:
        _raise_tool_error(tool_name, data)
    return data


def query_mysql(
    question: str,
) -> tuple[str, list[dict[str, Any]], bool, list[dict[str, Any]]]:
    """经 MCP 执行只读 SQL,返回 (安全 SQL, 结果行, 是否截断, 可核对评价列表)."""
    data = call_tool(TOOL_MYSQL, {"question": question})
    return (
        data["sql"],
        data["rows"],
        bool(data["truncated"]),
        data.get("sql_reviews", []),
    )


def query_chroma(
    query: str,
    kind: str,
    product_ids: list[int] | None = None,
) -> list[dict[str, Any]]:
    """经 MCP 检索 Chroma 并回查原文;显式区分 product_ids=[] 与 None."""
    arguments: dict[str, Any] = {"query": query, "kind": kind}
    # 必须判断 is not None，不能写 if product_ids，否则空列表会被省略从而扩大成全库检索。
    if product_ids is not None:
        arguments["product_ids"] = product_ids
    data = call_tool(TOOL_CHROMA, arguments)
    return data["rows"]


def query_logs(
    user_id: int,
    keyword: str = "",
    limit: int = 5,
) -> list[dict[str, Any]]:
    """经 MCP 按可信调用方提供的用户 ID 查询运行历史摘要."""
    data = call_tool(
        TOOL_LOGS,
        {"user_id": user_id, "keyword": keyword, "limit": limit},
    )
    return data["runs"]
