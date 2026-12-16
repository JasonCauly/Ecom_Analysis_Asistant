"""FastMCP 服务端(stdio 传输):注册三个只读查询工具,并统一收口成功与失败载荷.

启动方式(一般由主程序 MCP Client 自动拉起子进程,也可在终端单独启动排查):
    python -m app.mcp_server.server

注意:stdio 模式下 stdout 专用于传输 MCP 协议消息,服务端日志必须输出到 stderr.
"""

import json
import logging
import sys
from collections.abc import Callable
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent
from openai import APIError
from pydantic import Field

# 在进入 stdio 异步事件循环前完成工具模块导入，避免 Windows 下子线程动态加载 numpy/chromadb 死锁。
from app.common.exceptions import BusinessException
from app.mcp_server import tools
from app.services import usage_service

# stdio 传输时绝对不能向 stdout 打印普通文本，显式把日志流指向 stderr。
logging.basicConfig(
    level=logging.INFO,
    stream=sys.stderr,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)

mcp = FastMCP("ecom-analysis-tools")
# 原始用户输入已在 HTTP 入口限长 1000 字；历史补全后的问题可能更长，工具层只限制非空。
QuestionText = Annotated[str, Field(min_length=1)]


def _run_tool(
    fn: Callable[..., dict[str, Any]], *args: Any, **kwargs: Any
) -> CallToolResult:
    """执行只读工具并将结果或异常统一封装为标准 CallToolResult,同时回传模型用量."""
    with usage_service.collect_usages() as usages:
        try:
            payload: dict[str, Any] = {"ok": True, **fn(*args, **kwargs)}
        except BusinessException as exc:
            payload = {"ok": False, "error_type": "business_error", "code": exc.code, "error": exc.message}
        except ValueError as exc:
            payload = {"ok": False, "error_type": "value_error", "error": str(exc)}
        except APIError:
            logger.exception("MCP 工具调用模型失败 tool=%s", fn.__name__)
            payload = {
                "ok": False,
                "error_type": "api_error",
                "error": "模型调用失败,请检查模型配置或稍后重试",
            }
        except Exception:
            logger.exception("MCP 工具执行异常 tool=%s", fn.__name__)
            payload = {
                "ok": False,
                "error_type": "internal_error",
                "error": "工具执行失败,请稍后重试",
            }

    # 无论成功或失败，均回传子进程内实际产生的模型调用 Token，避免漏计重试或失败开销。
    if usages:
        payload["_usage"] = usages

    # 遵循 MCP 规范：失败时置 isError=True，同时保留结构化 JSON 载荷供客户端还原本地异常。
    return CallToolResult(
        isError=not payload["ok"],
        content=[TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))],
        structuredContent=payload,
    )


@mcp.tool()
def query_mysql_tool(question: QuestionText) -> CallToolResult:
    """将自然语言问题转为校验后的只读 SQL 并执行,返回结果行,截断标记与评价记录."""
    return _run_tool(tools.query_mysql, question)


@mcp.tool()
def query_chroma_tool(
    query: QuestionText,
    kind: Literal["product", "review"] = "review",
    product_ids: list[Annotated[int, Field(gt=0, strict=True)]] | None = None,
) -> CallToolResult:
    """按类型与可选商品范围检索 Chroma 向量库,并回查当前 MySQL 原文."""
    return _run_tool(tools.query_chroma, query, kind=kind, product_ids=product_ids)


@mcp.tool()
def query_logs_tool(
    user_id: Annotated[int, Field(gt=0, strict=True)],
    keyword: str = "",
    limit: Annotated[int, Field(ge=1, le=20, strict=True)] = 5,
) -> CallToolResult:
    """按可信调用方提供的用户 ID 筛选历史运行摘要,不返回其他用户记录."""
    return _run_tool(tools.query_logs, user_id=user_id, keyword=keyword, limit=limit)


def main() -> None:
    """以 stdio 方式运行 MCP Server,直到父进程关闭管道."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
