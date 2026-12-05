"""OpenAI 兼容接口调用与个性化情报筛选模块。"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

import httpx

from ai_daily_brief.config import Settings

logger = logging.getLogger(__name__)


def load_profile_prompt(path: Path) -> str:
    """读取用户画像与筛选约束配置文件作为 System Prompt。"""
    if not path.exists():
        raise FileNotFoundError(
            f"未找到筛选配置文件：{path}。请确认 config/profile_prompt.md 存在。"
        )
    content = path.read_text(encoding="utf-8").strip()
    if not content:
        raise ValueError(f"筛选配置文件内容为空：{path}")
    return content


def build_chat_completions_url(base_url: str) -> str:
    """规范化 OpenAI 兼容 Chat Completions 接口地址。"""
    cleaned = base_url.strip().rstrip("/")
    if cleaned.endswith("/chat/completions"):
        return cleaned
    return f"{cleaned}/chat/completions"


def _extract_message_content(data: dict[str, Any]) -> str:
    """兼容提取 Chat Completions 返回文本。"""
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise RuntimeError(f"大模型返回缺少 choices 字段：{str(data)[:300]}")

    message = choices[0].get("message") or {}
    finish_reason = choices[0].get("finish_reason", "")
    content = message.get("content")
    if isinstance(content, str):
        cleaned = content.strip()
        if cleaned:
            return cleaned
        raise RuntimeError(
            f"大模型返回正文为空（finish_reason={finish_reason!r}），"
            "若使用带思考模式的模型，可能是思考过程耗尽了 LLM_MAX_TOKENS，请调大 LLM_MAX_TOKENS。"
        )
    if isinstance(content, list):
        parts = [
            block.get("text", "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        ]
        joined = "".join(parts).strip()
        if joined:
            return joined

    raise RuntimeError(f"大模型返回内容为空或格式不受支持：{str(choices[0])[:300]}")


def summarize_brief(
    candidate_markdown: str,
    *,
    report_date: str,
    settings: Settings,
    client: httpx.Client | None = None,
    max_retries: int = 2,
) -> str:
    """调用 OpenAI 兼容大模型对候选池进行激进降噪、分层与重排。"""
    system_prompt = (
        settings.profile_prompt_content
        if settings.profile_prompt_content
        else load_profile_prompt(settings.profile_prompt_path)
    )
    user_prompt = (
        f"今日北京时间日期：{report_date}\n\n"
        "以下是经过去重合并后的今日 AI 资讯候选池（含热点榜、AIHOT 日报、24 小时精选与 X 原帖）。\n"
        "请严格按照 System Prompt 中的读者画像、分层筛选标准、黑名单规则与输出模板生成今日情报。\n"
        "再次强调：所有标题、事实和链接必须严格出自下方候选池，严禁编造任何未出现的内容或 URL；"
        "如无合适内容，宁缺毋滥，严禁硬凑。\n\n"
        "=== 今日候选池开始 ===\n"
        f"{candidate_markdown}\n"
        "=== 今日候选池结束 ==="
    )

    endpoint = build_chat_completions_url(settings.llm_base_url)
    headers = {
        "Authorization": f"Bearer {settings.llm_api_key}",
        "Content-Type": "application/json",
    }
    payload: dict[str, Any] = {
        "model": settings.llm_model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": settings.llm_temperature,
        "max_tokens": settings.llm_max_tokens,
    }
    if settings.llm_thinking_mode == "disabled":
        payload["thinking"] = {"type": "disabled"}
    elif settings.llm_thinking_mode in {"low", "high", "max"}:
        payload["reasoning_effort"] = settings.llm_thinking_mode

    owns_client = client is None
    http_client = client or httpx.Client(timeout=settings.llm_timeout_seconds)

    try:
        for attempt in range(max_retries + 1):
            try:
                resp = http_client.post(endpoint, headers=headers, json=payload)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt >= max_retries:
                    raise RuntimeError(f"调用大模型网络超时或异常（已重试）：{exc}") from exc
                wait_seconds = 2.0 * (attempt + 1)
                logger.warning("调用大模型网络异常，%.1f 秒后重试：%s", wait_seconds, exc)
                time.sleep(wait_seconds)
                continue

            if resp.status_code in (429, 500, 502, 503, 504) and attempt < max_retries:
                wait_seconds = 2.5 * (attempt + 1)
                logger.warning(
                    "大模型接口返回 HTTP %d，%.1f 秒后重试。",
                    resp.status_code,
                    wait_seconds,
                )
                time.sleep(wait_seconds)
                continue

            if resp.status_code >= 400:
                raise RuntimeError(
                    f"大模型接口调用失败，HTTP {resp.status_code}：{resp.text[:300]}"
                )

            try:
                data = resp.json()
            except ValueError as exc:
                raise RuntimeError(f"大模型返回非 JSON 响应：{resp.text[:300]}") from exc

            usage = data.get("usage") or {}
            if usage:
                reasoning_tokens = (
                    (usage.get("completion_tokens_details") or {}).get("reasoning_tokens", 0)
                )
                logger.info(
                    "大模型 Token 消耗：输入=%s，输出=%s（其中思考=%s），总计=%s。",
                    usage.get("prompt_tokens", "?"),
                    usage.get("completion_tokens", "?"),
                    reasoning_tokens,
                    usage.get("total_tokens", "?"),
                )

            choices = data.get("choices") or []
            if choices and choices[0].get("finish_reason") == "length":
                logger.warning("大模型输出触发 max_tokens 长度截断（finish_reason=length）。")

            return _extract_message_content(data)
    finally:
        if owns_client:
            http_client.close()

    raise RuntimeError("调用大模型重试后仍失败。")
