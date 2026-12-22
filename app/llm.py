"""以 OpenAI 相容的 Chat Completions API 呼叫本機 LLM 伺服器，並限制同時送出的請求數量。

使用 `POST {OLLAMA_URL}/v1/chat/completions`：Ollama、vLLM、TensorRT-LLM、llama.cpp server
都支援這個格式，換主機或推論伺服器時只需改環境變數（見 docs/decisions.md）。
不使用 openai 套件：它在未設定網址時預設連到 api.openai.com，設定漏掉就會把報告內容送出院外。

多名醫師共用一台 Mac mini 上的 Ollama。以 asyncio.Semaphore 限制同時生成的數量，
排隊超過 queue_timeout 就回報 LLMBusy，讓前端改給只有規則部分的草稿。
Semaphore 只在單一行程內有效，因此 uvicorn 必須只開一個 worker（見 docs/decisions.md）。

錯誤訊息一律不帶 prompt 或 LLM 回應內容，例外也不保留原始例外鏈，
避免報告內容經由 log 或錯誤訊息外流（CLAUDE.md 規則 5）。
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import math
import os
import re
import time
from urllib.parse import urlsplit

import httpx

DEFAULT_OLLAMA_URL = "http://host.docker.internal:11434"
DEFAULT_MAX_CONCURRENT = 1
DEFAULT_QUEUE_TIMEOUT = 30.0  # 秒；待依醫師可接受的等待時間調整
DEFAULT_REQUEST_TIMEOUT = 60.0  # 秒；單次生成的上限
# 報告句子要穩定、不發揮。Ollama 的 /v1 在請求沒帶 temperature 時用 1.0，所以一定要送出。
DEFAULT_TEMPERATURE = 0.0
DEFAULT_MAX_TOKENS = 4096  # 輸出上限；超過時 finish_reason 為 length，回報截斷（20 段約需 2–3k tokens）
# 程式控制的欄位，不可由 LLM_EXTRA_BODY 蓋掉
_RESERVED = {"model", "messages", "response_format", "stream", "temperature", "max_tokens"}
# 思考模式沒關掉時，部分伺服器把推理過程放在輸出最前面
_THINK = re.compile(r"\s*<think>.*?</think>\s*", re.DOTALL)


_log = logging.getLogger("app.llm")


class LLMError(Exception):
    """LLM 伺服器無法使用、逾時，或輸出不是預期的 JSON 物件。"""


class LLMBusy(LLMError):
    """排隊等待超過 queue_timeout，沒有輪到生成。"""


class LLMTruncated(LLMError):
    """輸出超過 max_tokens 被截斷。"""


class LLMConfigError(LLMError):
    """環境變數設定有誤，無法建立 LLMClient。"""


class MisconfiguredClient:
    """設定有誤時代替 LLMClient：每次呼叫都回報 LLMConfigError，讓草稿改放關鍵字原文並提醒。"""

    async def generate_json(self, prompt: str, schema: dict | None = None) -> dict:
        raise LLMConfigError("LLM 設定有誤")


def _env_float(name: str, default: float) -> float:
    value = os.environ.get(name)
    if not value:
        return default
    try:
        return float(value)
    except ValueError:
        raise ValueError(f"環境變數 {name} 必須是數字") from None


def _env_int(name: str, default: int) -> int:
    value = os.environ.get(name)
    if not value:
        return default
    try:
        return int(value)
    except ValueError:
        raise ValueError(f"環境變數 {name} 必須是整數") from None


def _extra_body() -> dict:
    """LLM_EXTRA_BODY：JSON 物件，原樣加進請求（例如關閉思考模式，各伺服器欄位不同）。
    錯誤訊息不回填設定值。"""
    raw = os.environ.get("LLM_EXTRA_BODY")
    if not raw:
        return {}
    value = None
    try:
        value = json.loads(raw)
    except ValueError:
        pass
    if not isinstance(value, dict):
        raise ValueError("環境變數 LLM_EXTRA_BODY 必須是 JSON 物件")
    if _RESERVED & value.keys():
        raise ValueError("環境變數 LLM_EXTRA_BODY 不可設定 model、messages、response_format、stream、temperature、max_tokens")
    return value


def _require_positive(name: str, value: float) -> float:
    # value > 0 同時排除 nan；inf 也不接受，避免「不設上限」造成請求永遠卡住
    if not (0 < value < math.inf):
        raise ValueError(f"{name} 必須是大於 0 的有限數字")
    return value


def _is_loopback(host: str | None) -> bool:
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class LLMClient:
    """同一個行程內應共用一個實例，併發限制才會生效。

    base_url 是伺服器根網址（例如 http://127.0.0.1:11434）；結尾若寫了 /v1 會自動去掉。
    """

    def __init__(
        self,
        base_url: str | None = None,
        model: str | None = None,
        max_concurrent: int | None = None,
        queue_timeout: float | None = None,
        request_timeout: float | None = None,
        temperature: float | None = None,
        api_key: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        url = (base_url or os.environ.get("OLLAMA_URL") or DEFAULT_OLLAMA_URL).rstrip("/")
        # vLLM 等的文件習慣寫 http://host:8000/v1，去掉以免變成 /v1/v1/chat/completions
        self.base_url = url.removesuffix("/v1")
        self.model = model or os.environ.get("OLLAMA_MODEL")
        self.think_replies = 0   # 回覆含思考內容的次數（只計數、不留內容；#13 確認思考模式有關閉）
        if not self.model:
            raise ValueError("未設定 LLM 模型：請設定環境變數 OLLAMA_MODEL")

        self.max_concurrent = (
            max_concurrent
            if max_concurrent is not None
            else _env_int("LLM_MAX_CONCURRENT", DEFAULT_MAX_CONCURRENT)
        )
        if self.max_concurrent < 1:
            raise ValueError("LLM_MAX_CONCURRENT 必須至少為 1")

        self.queue_timeout = _require_positive(
            "LLM_QUEUE_TIMEOUT",
            queue_timeout
            if queue_timeout is not None
            else _env_float("LLM_QUEUE_TIMEOUT", DEFAULT_QUEUE_TIMEOUT),
        )
        self.request_timeout = _require_positive(
            "LLM_REQUEST_TIMEOUT",
            request_timeout
            if request_timeout is not None
            else _env_float("LLM_REQUEST_TIMEOUT", DEFAULT_REQUEST_TIMEOUT),
        )

        self.temperature = (
            temperature
            if temperature is not None
            else _env_float("LLM_TEMPERATURE", DEFAULT_TEMPERATURE)
        )
        # not (...) 同時排除 nan
        if not (0 <= self.temperature <= 2):
            raise ValueError("LLM_TEMPERATURE 必須介於 0 到 2")

        self.max_tokens = _env_int("LLM_MAX_TOKENS", DEFAULT_MAX_TOKENS)
        if self.max_tokens < 1:
            raise ValueError("LLM_MAX_TOKENS 必須至少為 1")
        self.extra_body = _extra_body()

        # vLLM（--api-key）、NIM 等伺服器需要 Bearer token；Ollama 不需要。
        key = api_key or os.environ.get("LLM_API_KEY")
        parts = urlsplit(self.base_url)
        if key and parts.scheme != "https" and not _is_loopback(parts.hostname):
            # 金鑰（和報告內容）不可明文經過院內網路
            raise ValueError("設定 LLM_API_KEY 時，非本機的 LLM 伺服器必須使用 https")
        self._headers = {"Authorization": f"Bearer {key}"} if key else {}

        self._transport = transport
        self._slots: asyncio.Semaphore | None = None
        self._slots_loop: asyncio.AbstractEventLoop | None = None

    def _get_slots(self) -> asyncio.Semaphore:
        # asyncio.Semaphore 會綁定第一次等待時的 event loop。正式環境只有一個 loop；
        # 測試（如每個 TestClient）會換新的 loop，此時重建，避免 RuntimeError。
        loop = asyncio.get_running_loop()
        if self._slots is None or self._slots_loop is not loop:
            self._slots = asyncio.Semaphore(self.max_concurrent)
            self._slots_loop = loop
        return self._slots

    async def generate_json(self, prompt: str, schema: dict | None = None) -> dict:
        """送出 prompt，回傳 LLM 輸出的 JSON 物件。

        有 schema 時以 json_schema 限制輸出結構；伺服器支援程度不一，呼叫端仍須自行驗證欄位。

        排隊逾時丟 LLMBusy；連線失敗、生成逾時或輸出格式不符丟 LLMError。
        log 只記模型、結果類別與耗時，不記 prompt 與回應（spec「Log」）。
        """
        start = time.perf_counter()
        result = "ok"
        try:
            return await self._queued(prompt, schema)
        except BaseException as exc:
            result = type(exc).__name__
            raise
        finally:
            _log.info("LLM model=%s result=%s %.1fs", self.model, result, time.perf_counter() - start)

    async def _queued(self, prompt: str, schema: dict | None) -> dict:
        slots = self._get_slots()
        busy = False
        try:
            async with asyncio.timeout(self.queue_timeout):
                await slots.acquire()
        except TimeoutError:
            busy = True
        if busy:
            # 在 except 區塊外丟出，例外不會帶 __context__
            raise LLMBusy("LLM 忙碌中，排隊逾時")

        try:
            return await self._generate(prompt, schema)
        finally:
            slots.release()

    async def _generate(self, prompt: str, schema: dict | None) -> dict:
        # 所有 LLMError 都在 except 區塊外丟出：httpx 例外帶有 Request（內含 prompt），
        # 若留在 __context__ 中，錯誤回報工具仍可能讀到報告內容。
        if schema is None:
            response_format: dict = {"type": "json_object"}
        else:
            response_format = {
                "type": "json_schema",
                # 不送 strict：OpenAI 的 strict 模式對 schema 有額外要求，嚴格的伺服器會直接拒收
                "json_schema": {"name": "output", "schema": schema},
            }
        body = {
            **self.extra_body,
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "response_format": response_format,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "stream": False,
        }
        error: str | None = None
        try:
            # 以 asyncio.timeout 限制整次生成的總時間（httpx 的 timeout 只限制單一階段）
            async with asyncio.timeout(self.request_timeout):
                async with httpx.AsyncClient(
                    transport=self._transport, timeout=self.request_timeout
                ) as client:
                    resp = await client.post(
                        f"{self.base_url}/v1/chat/completions", json=body, headers=self._headers
                    )
        except (TimeoutError, httpx.TimeoutException):
            error = "LLM 生成逾時"
        except httpx.HTTPError:
            error = "無法連線 LLM 伺服器"
        if error:
            raise LLMError(error)

        if resp.status_code != 200:
            raise LLMError(f"LLM 伺服器回應狀態 {resp.status_code}")

        text = None
        finish_reason = None
        try:
            choice = resp.json()["choices"][0]
            text = choice["message"]["content"]
            finish_reason = choice.get("finish_reason")
            # 思考內容另外放在 reasoning（Ollama）或 reasoning_content（llama.cpp、vLLM）：只計數、不讀內容
            if choice["message"].get("reasoning") or choice["message"].get("reasoning_content"):
                self.think_replies += 1
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            pass
        if finish_reason == "length":
            raise LLMTruncated("LLM 輸出超過長度上限而被截斷")
        if not isinstance(text, str):
            raise LLMError("LLM 伺服器回應格式不符")

        result = None
        if text.lstrip().startswith("<think>"):
            text = _THINK.sub("", text, count=1)
            self.think_replies += 1
        try:
            result = json.loads(text)
        except ValueError:
            pass
        if not isinstance(result, dict):
            raise LLMError("LLM 輸出不是有效的 JSON 物件")
        return result
