from collections.abc import Generator
import logging
from typing import Any

from openai import BadRequestError, OpenAI

from app.config import settings
from app.services import usage_service

logger = logging.getLogger(__name__)


# 复用配置校验，避免完整输出和流式输出各写一遍。
def _check_config() -> None:
    """校验模型连接与超时配置,缺失或非法时立即抛出异常."""
    if not all((settings.LLM_BASE_URL, settings.LLM_API_KEY, settings.LLM_MODEL)):
        raise ValueError("请完成大模型相关的配置")
    if settings.LLM_TIMEOUT_SECONDS <= 0:
        raise ValueError("大模型的超时时间配置必须大于0")


def complete_text(system_prompt: str, user_prompt: str) -> str:
    """调用模型并返回完整文本,同时记录本次调用的 Token 用量."""
    _check_config()

    with OpenAI(
        base_url=settings.LLM_BASE_URL,
        api_key=settings.LLM_API_KEY,
        timeout=settings.LLM_TIMEOUT_SECONDS,
        max_retries=0,  # 失败直接反馈，便于定位问题
    ) as client:
        response = client.chat.completions.create(
            model=settings.LLM_MODEL,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            stream=False,
        )
        # 无论后续 finish_reason 是否为 stop，先记录实际已消耗的 Token。
        usage_service.record_usage(
            call_type="llm",
            model_name=settings.LLM_MODEL,
            usage=getattr(response, "usage", None),
        )
        # 校验返回候选完整性与正常结束标记，截断或空回复直接报错避免污染下游节点。
        if not response.choices:
            raise ValueError("模型没有返回结果")
        choice = response.choices[0]
        if choice.finish_reason != "stop":
            raise ValueError("模型未正常返回文本生成")
        content = choice.message.content
        if not isinstance(content, str) or not content.strip():
            raise ValueError("模型没有返回有效的文本")
        return content.strip()


def _open_stream(client: OpenAI, system_prompt: str, user_prompt: str) -> Any:
    """开启流式对话并优先请求末尾用量;仅在网关明确拒绝 stream_options 时降级重试."""
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    try:
        # 优先传 include_usage=True，让兼容 OpenAI 的接口在流末尾附带真实 Token 统计。
        return client.chat.completions.create(
            model=settings.LLM_MODEL,
            messages=messages,
            stream=True,
            stream_options={"include_usage": True},
        )
    except BadRequestError as exc:
        detail = str(exc).lower()
        # 与 stream_options 无关的 400（如超长上下文）直接抛出，不重复发第二次请求。
        if "stream_options" not in detail and "include_usage" not in detail:
            raise
        logger.warning("流式接口不支持 stream_options,已降级为不带用量参数重试:%s", exc)
        return client.chat.completions.create(
            model=settings.LLM_MODEL,
            messages=messages,
            stream=True,
        )


def _extract_stream_delta(chunk: Any) -> tuple[str, str | None]:
    """从单个流式分块提取新增正文与 finish_reason,不提前中断以免漏读末尾 usage 分块."""
    if not chunk.choices:
        return "", None
    choice = chunk.choices[0]
    return choice.delta.content or "", choice.finish_reason


# 流式调用模型，逐段产出正文片段。
def stream_text(system_prompt: str, user_prompt: str) -> Generator[str, None, None]:
    """流式调用模型并逐段产出正文,捕获末尾 usage 分块并统一记录成本."""
    _check_config()

    with OpenAI(
        base_url=settings.LLM_BASE_URL,
        api_key=settings.LLM_API_KEY,
        timeout=settings.LLM_TIMEOUT_SECONDS,
        max_retries=0,  # 失败直接反馈，便于定位问题
    ) as client:
        last_usage: Any = None
        # 响应流同样用 with 托管，提前中断或出错时自动关闭 HTTP 连接。
        with _open_stream(client, system_prompt, user_prompt) as stream:
            has_text = False
            finish_reason: str | None = None
            try:
                for chunk in stream:
                    # 末尾统计分块往往 choices 为空，先捕获 usage 再读取正文增量。
                    chunk_usage = getattr(chunk, "usage", None)
                    if chunk_usage is not None:
                        last_usage = chunk_usage
                    content, reason = _extract_stream_delta(chunk)
                    if content:
                        has_text = has_text or bool(content.strip())
                        yield content
                    if reason is not None:
                        finish_reason = reason
            finally:
                # 无论流正常结束、长度截断还是提前中断，均记录已收到的真实用量。
                usage_service.record_usage(
                    call_type="llm",
                    model_name=settings.LLM_MODEL,
                    usage=last_usage,
                )
            if finish_reason is not None and finish_reason != "stop":
                raise ValueError("模型未正常完成回答")
            if finish_reason != "stop" or not has_text:
                raise ValueError("模型未返回完整有效的回答")
