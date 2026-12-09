"""呼叫本機 Ollama，並限制同時送出的請求數量。

多名醫師共用一台 Mac mini 上的 Ollama。以 asyncio.Semaphore 限制同時生成的數量，
排隊超過 queue_timeout 就回報 LLMBusy，讓前端改給只有規則部分的草稿。
Semaphore 只在單一行程內有效，因此 uvicorn 必須只開一個 worker（見 docs/decisions.md）。

錯誤訊息一律不帶 prompt 或 LLM 回應內容，例外也不保留原始例外鏈，
避免報告內容經由 log 或錯誤訊息外流（CLAUDE.md 規則 5）。
"""

from __future__ import annotations

import asyncio
import json
import math
import os

import httpx

DEFAULT_OLLAMA_URL = "http://host.docker.internal:11434"
DEFAULT_MAX_CONCURRENT = 1
DEFAULT_QUEUE_TIMEOUT = 30.0  # 秒；待依醫師可接受的等待時間調整
DEFAULT_REQUEST_TIMEOUT = 60.0  # 秒；單次生成的上限


class LLMError(Exception):
    """Ollama 無法使用、逾時，或輸出不是預期的 JSON 物件。"""


class LLMBusy(LLMError):
    """排隊等待超過 queue_timeout，沒有輪到生成。"""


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


def _require_positive(name: str, value: float) -> float:
    # value > 0 同時排除 nan；inf 也不接受，避免「不設上限」造成請求永遠卡住
    if not (0 < value < math.inf):
        raise ValueError(f"{name} 必須是大於 0 的有限數字")
    return value


class OllamaClient:
    """同一個行程內應共用一個實例，併發限制才會生效。"""

    def __init__(
        self,
        base_url: str | None = None,
        model: str | None = None,
        max_concurrent: int | None = None,
        queue_timeout: float | None = None,
        request_timeout: float | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = (base_url or os.environ.get("OLLAMA_URL") or DEFAULT_OLLAMA_URL).rstrip("/")
        self.model = model or os.environ.get("OLLAMA_MODEL")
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

    async def generate_json(self, prompt: str) -> dict:
        """送出 prompt，回傳 LLM 輸出的 JSON 物件。

        排隊逾時丟 LLMBusy；連線失敗、生成逾時或輸出格式不符丟 LLMError。
        """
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
            return await self._generate(prompt)
        finally:
            slots.release()

    async def _generate(self, prompt: str) -> dict:
        # 所有 LLMError 都在 except 區塊外丟出：httpx 例外帶有 Request（內含 prompt），
        # 若留在 __context__ 中，錯誤回報工具仍可能讀到報告內容。
        body = {"model": self.model, "prompt": prompt, "format": "json", "stream": False}
        error: str | None = None
        try:
            # 以 asyncio.timeout 限制整次生成的總時間（httpx 的 timeout 只限制單一階段）
            async with asyncio.timeout(self.request_timeout):
                async with httpx.AsyncClient(
                    transport=self._transport, timeout=self.request_timeout
                ) as client:
                    resp = await client.post(f"{self.base_url}/api/generate", json=body)
        except (TimeoutError, httpx.TimeoutException):
            error = "Ollama 生成逾時"
        except httpx.HTTPError:
            error = "無法連線 Ollama"
        if error:
            raise LLMError(error)

        if resp.status_code != 200:
            raise LLMError(f"Ollama 回應狀態 {resp.status_code}")

        text = None
        try:
            text = resp.json()["response"]
        except (ValueError, KeyError, TypeError):
            pass
        if not isinstance(text, str):
            raise LLMError("Ollama 回應格式不符")

        result = None
        try:
            result = json.loads(text)
        except ValueError:
            pass
        if not isinstance(result, dict):
            raise LLMError("LLM 輸出不是有效的 JSON 物件")
        return result
