"""Async DeepSeek API client (OpenAI-compatible)."""

from __future__ import annotations

import asyncio
import json
import re
import time
from contextlib import aclosing, asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator, Iterator, Optional

from openai import AsyncOpenAI
from openai.types.chat import ChatCompletionChunk

from deep_coder.config import DEFAULT_BASE_URL, Config
from deep_coder.models import ModelRole

_DSML_TAG_RE = re.compile(r"</?[｜|]*DSML[｜|]*[^>]*>")


def strip_dsml(content: str) -> str:
    """Remove DeepSeek internal markup (DSML tags) leaked into text content."""
    if "DSML" not in content:
        return content
    first = last = None
    for m in _DSML_TAG_RE.finditer(content):
        if first is None:
            first = m.start()
        last = m.end()
    if first is not None and last is not None:
        content = content[:first] + content[last:]
    return content.strip()


# CNY per million tokens, peak rates. https://api-docs.deepseek.com/zh-cn/quick_start/pricing/
BEIJING = timezone(timedelta(hours=8))
WEB_REQUEST_CNY = 0.005
DOCUMENT_PAGE_CNY = 0.0015
FLASH_COST = {"hit": 0.04, "input": 2.0, "output": 8.0}
COST_PER_MILLION = {
    "deepseek-v4-pro": {"hit": 0.30, "input": 9.0, "output": 27.0},
    "deepseek-v4-flash": FLASH_COST,
    "deepseek-v4-flash-vision-exp": FLASH_COST,
    "deepseek-flash": FLASH_COST,
}


def estimate(value: Any) -> int:
    text = json.dumps(value, ensure_ascii=False, default=str)
    return (len(text.encode("utf-8")) + 2) // 3


def cache_hits(usage: Any) -> int:
    value = getattr(usage, "prompt_cache_hit_tokens", None)
    if not isinstance(value, int):
        value = getattr(getattr(usage, "prompt_tokens_details", None), "cached_tokens", 0)
    return value if isinstance(value, int) else 0


class BudgetExceeded(RuntimeError):
    """A local budget decision, never a reason to retry with a larger model."""


class OutputTruncated(RuntimeError):
    """The response is unusable. Never expose any partial arguments to a retry."""

    def __init__(self, tool_names: tuple[str, ...] = ()):
        self.tool_names = tool_names
        super().__init__("模型输出达到长度限制，未执行不完整的工具调用或验收报告。")


@dataclass
class UsageStats:
    """Tracks cumulative token usage and cost across API calls."""

    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    total_requests: int = 0
    pro_prompt_tokens: int = 0
    pro_completion_tokens: int = 0
    pro_requests: int = 0
    flash_prompt_tokens: int = 0
    flash_completion_tokens: int = 0
    flash_requests: int = 0
    start_time: float = field(default_factory=time.time)

    pro_cost: float = 0.0
    flash_cost: float = 0.0
    cached_tokens: int = 0
    estimated_requests: int = 0
    unpriced_requests: int = 0
    web_requests: int = 0
    ocr_pages: int = 0
    document_pages: int = 0
    unknown_page_files: int = 0
    pending_file_cleanup: int = 0
    budget_cny: float = 0.0
    off_peak_dates: tuple[str, ...] = ()

    review_reserve: float = field(default=0.0, init=False)
    _holds: dict[object, float] = field(default_factory=dict, init=False, repr=False)
    _released: asyncio.Event = field(default_factory=asyncio.Event, init=False, repr=False)

    def record(
        self,
        model_role: ModelRole,
        prompt_tokens: int,
        completion_tokens: int,
        *,
        hits: int = 0,
        model_id: str | None = None,
        estimated: bool = False,
        at: datetime | None = None,
    ) -> None:
        if model_id is None:
            model_id = "deepseek-v4-pro" if model_role == ModelRole.PRO else "deepseek-flash"
        hits = max(0, min(hits, prompt_tokens))
        self.cached_tokens += hits
        self.estimated_requests += int(estimated)
        self.unpriced_requests += int(model_id not in COST_PER_MILLION)
        cost = self.estimated_cost(model_id, prompt_tokens, completion_tokens, hits=hits, at=at)
        self.total_prompt_tokens += prompt_tokens
        self.total_completion_tokens += completion_tokens
        self.total_requests += 1
        if model_role == ModelRole.PRO:
            self.pro_prompt_tokens += prompt_tokens
            self.pro_completion_tokens += completion_tokens
            self.pro_requests += 1
            self.pro_cost += cost
        else:
            self.flash_prompt_tokens += prompt_tokens
            self.flash_completion_tokens += completion_tokens
            self.flash_requests += 1
            self.flash_cost += cost

    def estimated_cost(
        self,
        model_id: str,
        prompt_tokens: int,
        completion_tokens: int,
        *,
        hits: int = 0,
        at: datetime | None = None,
    ) -> float:
        rates = COST_PER_MILLION.get(model_id)
        if rates is None:
            return 0.0
        ts = (at or datetime.now(BEIJING)).astimezone(BEIJING)
        peak = (
            ts.weekday() < 5
            and ts.date().isoformat() not in self.off_peak_dates
            and (9 <= ts.hour < 12 or 14 <= ts.hour < 18)
        )
        amount = (
            (prompt_tokens - hits) * rates["input"]
            + hits * rates["hit"]
            + completion_tokens * rates["output"]
        )
        return amount / (1_000_000 if peak else 2_000_000)

    @property
    def total_cost(self) -> float:
        return self.pro_cost + self.flash_cost + self.tool_cost

    @property
    def tool_cost(self) -> float:
        return (
            self.web_requests * WEB_REQUEST_CNY
            + (self.ocr_pages + self.document_pages) * DOCUMENT_PAGE_CNY
        )

    @property
    def remaining(self) -> float:
        if not self.budget_cny:
            return float("inf")
        if self.unpriced_requests:
            return 0.0
        unknown = self.unknown_page_files * 1000 * DOCUMENT_PAGE_CNY
        return max(
            0.0,
            self.budget_cny
            - self.total_cost
            - unknown
            - self.review_reserve
            - sum(self._holds.values()),
        )

    def check_budget(self, expected: float = 0) -> None:
        if self.budget_cny and (not self.remaining or expected > self.remaining + 1e-12):
            detail = f"（含复核预留 ¥{self.review_reserve:.6f}）" if self.review_reserve else ""
            raise BudgetExceeded(f"会话可用预算不足或含未知价格{detail}，已停止发起新请求。")

    @contextmanager
    def protect_review(self, amount: float) -> Iterator[None]:
        """Keep a single review allowance across all concurrent tasks in a round."""
        if not self.budget_cny or not amount:
            yield
            return
        previous = self.review_reserve
        self.check_budget(max(0.0, amount - previous))
        self.review_reserve = max(previous, amount)
        try:
            yield
        finally:
            self.review_reserve = previous

    @contextmanager
    def hold(self, expected: float) -> Iterator[None]:
        """Reserve before the first await. Release on success, failure and cancellation."""
        if not self.budget_cny:
            yield
            return
        self.check_budget(expected)
        key = object()
        self._holds[key] = expected
        try:
            yield
        finally:
            self._holds.pop(key, None)
            self._released.set()
            self._released = asyncio.Event()

    @asynccontextmanager
    async def completion_limit(self, model: str, inputs: Any, maximum: int) -> AsyncIterator[int]:
        """Bound output by the remaining funds, assuming a prompt cache miss."""
        if not self.budget_cny:
            yield maximum
            return
        if model not in COST_PER_MILLION:
            raise BudgetExceeded("预算已启用，无法估算此模型的费用。")
        tokens = estimate(inputs)
        while True:
            now = datetime.now(BEIJING)
            prompt = self.estimated_cost(model, tokens, 0, at=now)
            unit = self.estimated_cost(model, 0, 1, at=now)
            affordable = int((self.remaining - prompt) / unit)
            if self._holds and affordable < min(2048, maximum):
                # An outstanding request can return most of its unused output allowance.
                await self._released.wait()
                continue
            if affordable < min(256, maximum):
                raise BudgetExceeded("预算不足以支付本次输入和最小输出，已停止发起新请求。")
            limit = min(maximum, affordable)
            with self.hold(prompt + limit * unit):
                yield limit
            return

    def summary(self) -> str:
        budget = ""
        if self.budget_cny:
            budget = (
                f"\n会话软预算 ¥{self.budget_cny:.6f} · 可用 ¥{self.remaining:.6f}"
                f" · 复核预留 ¥{self.review_reserve:.6f}"
                f" · 在途预估 ¥{sum(self._holds.values()):.6f}"
            )
        return (
            f"Pro: {self.pro_prompt_tokens + self.pro_completion_tokens:,} tokens "
            f"¥{self.pro_cost:.6f} · Flash: "
            f"{self.flash_prompt_tokens + self.flash_completion_tokens:,} "
            f"tokens ¥{self.flash_cost:.6f}\n"
            f"搜索与抓取计费 {self.web_requests} 次 · OCR {self.ocr_pages} 页 · "
            f"文件解析约 {self.document_pages} 页 · 工具费 ¥{self.tool_cost:.6f}\n"
            f"页数未知未计入 {self.unknown_page_files} 份 · "
            f"待确认云端清理 {self.pending_file_cleanup} 份\n"
            f"缓存命中 {self.cached_tokens:,} tokens · "
            f"估算用量 {self.estimated_requests} 次 · 未计价 {self.unpriced_requests} 次\n"
            f"会话估算 ¥{self.total_cost:.6f}（以 DeepSeek 账单为准）{budget}"
        )

    @property
    def elapsed_seconds(self) -> float:
        return time.time() - self.start_time

    def reset(self) -> None:
        self.__init__(budget_cny=self.budget_cny, off_peak_dates=self.off_peak_dates)


class DeepSeekClient:
    """Async client for the DeepSeek API using OpenAI-compatible SDK."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.usage = UsageStats(
            budget_cny=config.agent.budget_cny, off_peak_dates=tuple(config.agent.off_peak_dates)
        )
        self._client = AsyncOpenAI(
            api_key=config.model.api_key or "sk-placeholder",
            base_url=config.model.base_url,
        )

    async def aclose(self) -> None:
        await self._client.close()

    def _get_model_id(self, role: ModelRole) -> str:
        if role == ModelRole.PRO:
            return self.config.model.pro_model
        return self.config.model.flash_model

    async def chat(
        self,
        messages: list[dict[str, Any]],
        model_role: ModelRole = ModelRole.FLASH,
        tools: Optional[list[dict[str, Any]]] = None,
        stream: bool = True,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> Any:
        async with self._request(messages, model_role, tools, stream, temperature, max_tokens) as (
            response,
            _,
        ):
            return response

    @asynccontextmanager
    async def _request(
        self,
        messages: list[dict[str, Any]],
        model_role: ModelRole,
        tools: Optional[list[dict[str, Any]]],
        stream: bool,
        temperature: Optional[float],
        max_tokens: Optional[int],
        json_output: bool = False,
        direct_output: bool = False,
    ) -> AsyncIterator[tuple[Any, bool]]:
        if not self.config.has_api_key:
            self.usage.check_budget()
            raise RuntimeError("缺少 DeepSeek 密钥，请配置 DEEPSEEK_API_KEY 并重启服务。")
        model = self._get_model_id(model_role)
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": stream,
            "temperature": (
                temperature if temperature is not None else self.config.model.temperature
            ),
            "max_tokens": max_tokens or self.config.model.max_tokens,
        }
        if stream:
            kwargs["stream_options"] = {"include_usage": True}
        if json_output:
            kwargs["response_format"] = {"type": "json_object"}
        if direct_output and self.config.model.base_url.rstrip("/") == DEFAULT_BASE_URL:
            kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"

        async with self.usage.completion_limit(
            model, [messages, tools], kwargs["max_tokens"]
        ) as limit:
            capped = limit < kwargs["max_tokens"]
            kwargs["max_tokens"] = limit
            response = await self._client.chat.completions.create(**kwargs)
            yield response, capped

    async def chat_stream(
        self,
        messages: list[dict[str, Any]],
        model_role: ModelRole = ModelRole.FLASH,
        tools: Optional[list[dict[str, Any]]] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        *,
        json_output: bool = False,
        direct_output: bool = False,
    ) -> AsyncIterator[ChatCompletionChunk]:
        async with self._request(
            messages, model_role, tools, True, temperature, max_tokens, json_output, direct_output
        ) as (response, capped):
            clipped = False
            async for chunk in response:
                if capped and chunk.choices:
                    clipped |= getattr(chunk.choices[0], "finish_reason", None) == "length"
                yield chunk
            # Read through the usage event before stopping. Do not retry or dispatch
            # partial tool arguments when a budget-limited generation was truncated.
            if clipped:
                raise BudgetExceeded("模型输出达到预算允许的上限，未采纳截断的工具调用或验收报告。")

    async def chat_complete(
        self,
        messages: list[dict[str, Any]],
        model_role: ModelRole = ModelRole.FLASH,
        tools: Optional[list[dict[str, Any]]] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> dict[str, Any]:
        response = await self.chat(
            messages=messages,
            model_role=model_role,
            tools=tools,
            stream=False,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        choice = response.choices[0]
        if response.usage:
            prompt_tokens = response.usage.prompt_tokens
            completion_tokens = response.usage.completion_tokens
        else:
            prompt_tokens = estimate([messages, tools])
            completion_tokens = estimate(
                [
                    choice.message.content,
                    getattr(choice.message, "reasoning_content", None),
                    choice.message.tool_calls,
                ]
            )
        self.usage.record(
            model_role,
            prompt_tokens,
            completion_tokens,
            hits=cache_hits(response.usage),
            model_id=self._get_model_id(model_role),
            estimated=not response.usage,
        )
        result: dict[str, Any] = {
            "role": "assistant",
            "content": choice.message.content,
            "finish_reason": getattr(choice, "finish_reason", None),
            "tool_calls": None,
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": (prompt_tokens + completion_tokens),
            },
        }
        reasoning_content = getattr(choice.message, "reasoning_content", None)
        if reasoning_content:
            result["reasoning_content"] = reasoning_content
        if choice.message.tool_calls:
            result["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.function.name,
                        "arguments": tc.function.arguments,
                    },
                }
                for tc in choice.message.tool_calls
            ]
        return result

    async def collect_stream(
        self,
        messages: list[dict[str, Any]],
        model_role: ModelRole = ModelRole.FLASH,
        tools: Optional[list[dict[str, Any]]] = None,
        on_token: Optional[Any] = None,
        on_reasoning: Optional[Any] = None,
        *,
        json_output: bool = False,
        direct_output: bool = False,
    ) -> dict[str, Any]:
        """Stream a response and collect the full result, calling on_token for each text delta."""
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_calls_map: dict[int, dict[str, Any]] = {}
        hits = 0
        stream_usage_prompt = 0
        stream_usage_completion = 0

        truncated = finished = False
        try:
            options = {"json_output": True} if json_output else {}
            if direct_output:
                options["direct_output"] = True
            chunks = self.chat_stream(messages, model_role, tools, **options)
            async with aclosing(chunks) as stream:
                async for chunk in stream:
                    if hasattr(chunk, "usage") and chunk.usage:
                        hits = cache_hits(chunk.usage)
                        stream_usage_prompt = getattr(chunk.usage, "prompt_tokens", 0) or 0
                        stream_usage_completion = getattr(chunk.usage, "completion_tokens", 0) or 0
                    if not chunk.choices:
                        continue
                    truncated |= getattr(chunk.choices[0], "finish_reason", None) == "length"
                    delta = chunk.choices[0].delta

                    reasoning_content = getattr(delta, "reasoning_content", None)
                    if reasoning_content:
                        reasoning_parts.append(reasoning_content)
                        if on_reasoning:
                            await on_reasoning(reasoning_content)

                    if delta.content:
                        content_parts.append(delta.content)
                        if on_token:
                            await on_token(delta.content)

                    if delta.tool_calls:
                        for tc_delta in delta.tool_calls:
                            idx = tc_delta.index
                            if idx not in tool_calls_map:
                                tool_calls_map[idx] = {
                                    "id": tc_delta.id or "",
                                    "type": "function",
                                    "function": {"name": "", "arguments": ""},
                                }
                            entry = tool_calls_map[idx]
                            if tc_delta.id:
                                entry["id"] = tc_delta.id
                            if tc_delta.function:
                                if tc_delta.function.name:
                                    entry["function"]["name"] = tc_delta.function.name
                                if tc_delta.function.arguments:
                                    entry["function"]["arguments"] += tc_delta.function.arguments

                finished = True
        finally:
            if stream_usage_prompt or stream_usage_completion:
                self.usage.record(
                    model_role,
                    stream_usage_prompt,
                    stream_usage_completion,
                    hits=hits,
                    model_id=self._get_model_id(model_role),
                )
            elif finished or content_parts or reasoning_parts or tool_calls_map:
                self.usage.record(
                    model_role,
                    estimate([messages, tools]),
                    estimate(["".join(content_parts), "".join(reasoning_parts), tool_calls_map]),
                    estimated=True,
                    model_id=self._get_model_id(model_role),
                )

        if truncated:
            raise OutputTruncated(tuple(v["function"]["name"] for v in tool_calls_map.values()))
        raw_content = "".join(content_parts) if content_parts else None
        result: dict[str, Any] = {
            "role": "assistant",
            "content": strip_dsml(raw_content) if raw_content else None,
            "tool_calls": None,
        }
        if reasoning_parts:
            result["reasoning_content"] = "".join(reasoning_parts)
        if tool_calls_map:
            result["tool_calls"] = [tool_calls_map[i] for i in sorted(tool_calls_map)]
        return result
