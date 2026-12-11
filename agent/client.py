"""最小 LLM 客户端：只用 httpx，兼容 OpenAI 协议。

刻意不依赖任何框架——这份代码要能白板画出来。
"""
from __future__ import annotations

import os
from dataclasses import dataclass

import httpx


class LLMError(RuntimeError):
    """调用失败时抛出，带状态码与响应片段，方便定位。"""


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    calls: int = 0

    @property
    def total(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def add(self, usage: dict) -> None:
        self.prompt_tokens += int(usage.get("prompt_tokens") or 0)
        self.completion_tokens += int(usage.get("completion_tokens") or 0)
        self.calls += 1


class LLMClient:
    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        timeout: float = 90.0,
    ) -> None:
        self.base_url = (base_url or os.environ.get("LLM_BASE_URL") or "https://api.deepseek.com/v1").rstrip("/")
        self.api_key = api_key or os.environ.get("LLM_API_KEY") or ""
        self.model = model or os.environ.get("LLM_MODEL") or "deepseek-chat"
        if not self.api_key:
            raise LLMError("缺少 LLM_API_KEY：先复制 .env.example 为 .env，填入 key")
        self.usage = Usage()
        self._http = httpx.Client(timeout=timeout)

    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        temperature: float = 0.2,
        max_tokens: int = 1200,
    ) -> dict:
        payload: dict = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        resp = self._http.post(
            f"{self.base_url}/chat/completions",
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            json=payload,
        )
        if resp.status_code != 200:
            raise LLMError(f"HTTP {resp.status_code}: {resp.text[:500]}")

        data = resp.json()
        # 没有任何 choices 基本等于请求被判错——先看状态码，别猜
        if not data.get("choices"):
            raise LLMError(f"响应里没有 choices: {str(data)[:500]}")

        self.usage.add(data.get("usage") or {})
        return data

    @property
    def cost_estimate(self) -> float:
        """按 DeepSeek 公开价粗算（元）。价格变了就改这里。"""
        return self.usage.prompt_tokens / 1_000_000 * 2.0 + self.usage.completion_tokens / 1_000_000 * 8.0
