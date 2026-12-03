"""消息通知渠道抽象与 PushPlus 微信推送实现。"""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod

import httpx

from ai_daily_brief.config import Settings

logger = logging.getLogger(__name__)


class BaseNotifier(ABC):
    """通知渠道抽象基类（方便后续扩展 WxPusher、企业微信机器人等）。"""

    @abstractmethod
    def send(self, title: str, content: str) -> None:
        """发送一条通知消息。"""


class PushPlusNotifier(BaseNotifier):
    """PushPlus 个人微信推送实现（支持 Markdown 渲染）。"""

    API_URL = "https://www.pushplus.plus/send"

    def __init__(
        self,
        token: str,
        *,
        topic: str = "",
        timeout: float = 20.0,
        max_retries: int = 2,
        client: httpx.Client | None = None,
    ) -> None:
        if not token.strip():
            raise ValueError("PUSHPLUS_TOKEN 不能为空。")
        self.token = token.strip()
        self.topic = topic.strip()
        self.timeout = timeout
        self.max_retries = max_retries
        self._external_client = client

    def send(self, title: str, content: str) -> None:
        """通过 HTTP POST 将 Markdown 情报推送到个人微信。"""
        payload: dict[str, str] = {
            "token": self.token,
            "title": title,
            "content": content,
            "template": "markdown",
            "channel": "wechat",
        }
        if self.topic:
            payload["topic"] = self.topic

        if self._external_client is not None:
            self._post_once(self._external_client, payload)
            return

        with httpx.Client(timeout=self.timeout) as client:
            for attempt in range(self.max_retries + 1):
                try:
                    self._post_once(client, payload)
                    return
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    if attempt >= self.max_retries:
                        raise RuntimeError(f"PushPlus 推送网络异常（已重试）：{exc}") from exc
                    wait_seconds = 1.5 * (attempt + 1)
                    logger.warning(
                        "PushPlus 网络异常，%.1f 秒后进行第 %d 次重试：%s",
                        wait_seconds,
                        attempt + 1,
                        exc,
                    )
                    time.sleep(wait_seconds)
                except RuntimeError as exc:
                    # 仅对 5xx 服务端抖动做重试；业务码错误（如 token 无效）直接抛错
                    if "HTTP 5" in str(exc) and attempt < self.max_retries:
                        wait_seconds = 1.5 * (attempt + 1)
                        logger.warning(
                            "PushPlus 服务端临时异常，%.1f 秒后进行第 %d 次重试：%s",
                            wait_seconds,
                            attempt + 1,
                            exc,
                        )
                        time.sleep(wait_seconds)
                        continue
                    raise

    def _post_once(self, client: httpx.Client, payload: dict[str, str]) -> None:
        resp = client.post(self.API_URL, json=payload)
        if resp.status_code >= 400:
            raise RuntimeError(
                f"PushPlus 请求失败，HTTP {resp.status_code}：{resp.text[:200]}"
            )
        try:
            data = resp.json()
        except ValueError as exc:
            raise RuntimeError(f"PushPlus 返回非 JSON 响应：{resp.text[:200]}") from exc

        code = data.get("code")
        if code != 200:
            msg = data.get("msg") or data.get("message") or str(data)
            raise RuntimeError(f"PushPlus 推送失败（code={code}）：{msg}")

        logger.info("PushPlus 推送成功（data=%s）。", data.get("data", ""))


# 后续扩展渠道示例：
# class WxPusherNotifier(BaseNotifier):
#     def send(self, title: str, content: str) -> None: ...
#
# class WeComWebhookNotifier(BaseNotifier):
#     def send(self, title: str, content: str) -> None: ...


def create_notifier(settings: Settings) -> BaseNotifier:
    """根据配置创建对应的通知渠道实例。"""
    channel = settings.notify_channel.lower()
    if channel == "pushplus":
        return PushPlusNotifier(
            token=settings.pushplus_token,
            topic=settings.pushplus_topic,
        )
    raise ValueError(
        f"不支持的通知渠道：{settings.notify_channel!r}。当前支持：pushplus。"
    )
