"""配置加载与环境变量校验模块。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    """应用运行配置。"""

    llm_base_url: str
    llm_api_key: str
    llm_model: str
    llm_temperature: float = 0.2
    llm_timeout_seconds: float = 120.0
    llm_max_tokens: int = 8192
    llm_thinking_mode: str = ""
    pushplus_token: str = ""
    pushplus_topic: str = ""
    notify_channel: str = "pushplus"
    profile_prompt_path: Path = Path("config/profile_prompt.md")
    profile_prompt_content: str = ""
    aihot_timeout_seconds: float = 20.0


def _parse_float(name: str, default: float) -> float:
    """安全解析浮点数环境变量。"""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"环境变量 {name} 必须是数字，当前值为: {raw!r}") from exc


def _parse_int(name: str, default: int) -> int:
    """安全解析整数环境变量。"""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"环境变量 {name} 必须是整数，当前值为: {raw!r}") from exc


def _resolve_profile_path(raw_path: str) -> Path:
    """解析筛选配置文件路径，兼容从仓库根目录或任意目录启动。"""
    candidate = Path(raw_path)
    if candidate.is_absolute():
        return candidate
    if candidate.exists():
        return candidate.resolve()
    return (PROJECT_ROOT / candidate).resolve()


def load_settings(
    *,
    require_llm: bool = True,
    require_notifier: bool = True,
    env_file: str | Path | None = None,
) -> Settings:
    """加载 .env 与系统环境变量并按当前运行模式校验必填项。"""
    if env_file is not None:
        load_dotenv(dotenv_path=env_file, override=False)
    else:
        cwd_env = Path.cwd() / ".env"
        root_env = PROJECT_ROOT / ".env"
        if cwd_env.exists():
            load_dotenv(dotenv_path=cwd_env, override=False)
        elif root_env.exists():
            load_dotenv(dotenv_path=root_env, override=False)

    llm_base_url = os.getenv("LLM_BASE_URL", "").strip()
    llm_api_key = os.getenv("LLM_API_KEY", "").strip()
    llm_model = os.getenv("LLM_MODEL", "").strip()
    pushplus_token = os.getenv("PUSHPLUS_TOKEN", "").strip()
    pushplus_topic = os.getenv("PUSHPLUS_TOPIC", "").strip()
    notify_channel = os.getenv("NOTIFY_CHANNEL", "pushplus").strip().lower() or "pushplus"
    raw_prompt_path = os.getenv("PROFILE_PROMPT_PATH", "config/profile_prompt.md").strip()
    profile_prompt_path = _resolve_profile_path(raw_prompt_path or "config/profile_prompt.md")

    missing: list[str] = []
    if require_llm:
        if not llm_base_url:
            missing.append("LLM_BASE_URL")
        if not llm_api_key:
            missing.append("LLM_API_KEY")
        if not llm_model:
            missing.append("LLM_MODEL")

    if require_notifier:
        if notify_channel == "pushplus" and not pushplus_token:
            missing.append("PUSHPLUS_TOKEN")

    if missing:
        missing_str = "、".join(missing)
        raise ValueError(
            f"缺少必要的环境变量：{missing_str}。请检查 .env 文件或 GitHub Secrets 配置。"
        )

    return Settings(
        llm_base_url=llm_base_url,
        llm_api_key=llm_api_key,
        llm_model=llm_model,
        llm_temperature=_parse_float("LLM_TEMPERATURE", 0.2),
        llm_timeout_seconds=_parse_float("LLM_TIMEOUT_SECONDS", 120.0),
        llm_max_tokens=_parse_int("LLM_MAX_TOKENS", 8192),
        llm_thinking_mode=os.getenv("LLM_THINKING_MODE", "").strip().lower(),
        pushplus_token=pushplus_token,
        pushplus_topic=pushplus_topic,
        notify_channel=notify_channel,
        profile_prompt_path=profile_prompt_path,
        profile_prompt_content=os.getenv("PROFILE_PROMPT_CONTENT", "").strip(),
        aihot_timeout_seconds=_parse_float("AIHOT_TIMEOUT_SECONDS", 20.0),
    )
