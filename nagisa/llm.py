"""LLM 客户端：OpenAI 兼容接口（含 DeepSeek）+ Anthropic 原生接口，统一成一个 chat() 调用。

用 httpx 直接调 HTTP，不装官方 SDK —— 1G 内存的机器上少一个依赖是一个。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)


@dataclass
class Msg:
    role: str      # "user" | "assistant"
    content: str
    images: list[tuple[str, str]] | None = None    # [(mime, base64)]，只给最近一轮用户消息带


class LLMError(RuntimeError):
    pass


class LLM:
    def __init__(self, provider: str, base_url: str, api_key: str, proxy: str | None = None,
                 timeout: float = 90.0, thinking: bool = False):
        self.provider = provider
        self.thinking = thinking
        self.base_url = base_url
        self.api_key = api_key
        self.client = httpx.AsyncClient(proxy=proxy, timeout=timeout)

    async def close(self) -> None:
        await self.client.aclose()

    async def chat(self, *, model: str, system_static: str, system_dynamic: str,
                   messages: list[Msg], max_tokens: int, temperature: float) -> str:
        """system_static：人格 + 原作知识，长期不变，Anthropic 下会打缓存。
        system_dynamic：时间、记忆等每轮变化的部分。"""
        msgs = _merge_same_role(messages)
        if not msgs or msgs[0].role != "user":
            msgs.insert(0, Msg("user", "（会話を始めてください）"))

        for attempt in range(3):
            try:
                if self.provider == "anthropic":
                    return await self._anthropic(model, system_static, system_dynamic, msgs,
                                                 max_tokens, temperature)
                return await self._openai(model, system_static, system_dynamic, msgs,
                                          max_tokens, temperature)
            except (httpx.TransportError, _Retryable) as exc:
                wait = 2 ** attempt * 2
                log.warning("LLM 请求失败（%s），%ss 后重试", exc, wait)
                await asyncio.sleep(wait)
        raise LLMError("LLM 连续 3 次失败")

    async def _openai(self, model, s_static, s_dynamic, msgs, max_tokens, temperature) -> str:
        body = {
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": [{"role": "system", "content": s_static + "\n\n" + s_dynamic}]
            + [{"role": m.role, "content": _oa_content(m)} for m in msgs],
        }
        if self.provider == "deepseek":
            # DeepSeek 默认开思考模式：更慢更贵，且思考模式下 temperature 无效。陪聊用不上，默认关。
            # 人格部分放在 system 开头且每轮不变，命中 DeepSeek 的自动前缀缓存。
            body["thinking"] = {"type": "enabled" if self.thinking else "disabled"}
        elif "generativelanguage.googleapis.com" in self.base_url and not self.thinking:
            # Gemini 2.5 Flash 默认开思考，思考 token 按输出价计费。陪聊用不上，关掉。
            # 2.5 系列支持 "none"；3.x 不认 "none"（400 INVALID_ARGUMENT），最低档是 "minimal"
            body["reasoning_effort"] = "none" if "gemini-2.5" in model else "minimal"
        r = await self.client.post(
            f"{self.base_url}/chat/completions",
            headers={"Authorization": f"Bearer {self.api_key}"},
            json=body,
        )
        _check(r)
        data = r.json()
        return (data["choices"][0]["message"].get("content") or "").strip()

    async def _anthropic(self, model, s_static, s_dynamic, msgs, max_tokens, temperature) -> str:
        body = {
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "system": [
                {"type": "text", "text": s_static, "cache_control": {"type": "ephemeral"}},
                {"type": "text", "text": s_dynamic},
            ],
            "messages": [{"role": m.role, "content": _an_content(m)} for m in msgs],
        }
        r = await self.client.post(
            f"{self.base_url}/v1/messages",
            headers={"x-api-key": self.api_key, "anthropic-version": "2023-06-01"},
            json=body,
        )
        _check(r)
        data = r.json()
        return "".join(b.get("text", "") for b in data.get("content", [])
                       if b.get("type") == "text").strip()


class _Retryable(Exception):
    pass


def _check(r: httpx.Response) -> None:
    if r.status_code in (429, 500, 502, 503, 504, 529):
        raise _Retryable(f"HTTP {r.status_code}")
    if r.status_code >= 400:
        raise LLMError(f"HTTP {r.status_code}: {r.text[:500]}")


def _oa_content(m: Msg):
    if not m.images:
        return m.content
    return [{"type": "text", "text": m.content}] + [
        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}
        for mime, b64 in m.images]


def _an_content(m: Msg):
    if not m.images:
        return m.content
    return [{"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}}
            for mime, b64 in m.images] + [{"type": "text", "text": m.content}]


def _merge_same_role(messages: list[Msg]) -> list[Msg]:
    """连发多条用户消息会产生相邻同角色消息；Anthropic 要求严格交替，合并掉。"""
    out: list[Msg] = []
    for m in messages:
        if out and out[-1].role == m.role:
            imgs = (out[-1].images or []) + (m.images or [])
            out[-1] = Msg(m.role, out[-1].content + "\n" + m.content, imgs or None)
        else:
            out.append(Msg(m.role, m.content, list(m.images) if m.images else None))
    return out
