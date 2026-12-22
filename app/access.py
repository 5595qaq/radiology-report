"""允許連線的 IP 清單：環境變數 ALLOWED_CLIENTS（逗號分隔，可寫單一 IP 或網段，例如 10.0.0.23, 10.0.5.0/24）。

- 沒設定或空白：全部允許（與先前相同）。
- Mac 本機（127.0.0.1、::1）一律允許：更新程式的健康檢查從本機連線。
- 設定寫錯：拒絕所有外部連線（不可因為設定錯誤變成全部開放），log 寫明是 ALLOWED_CLIENTS 有誤，不寫設定值。
- 被拒絕的連線只記「拒絕」，不記 IP（spec「Log」可記錄的項目沒有 IP）；網頁上顯示這台電腦的 IP，
  讓醫師告訴管理者要加入哪一個。
若日後在 Mac mini 前面加反向代理，這裡看到的會是代理的 IP，要改由代理限制。
"""

from __future__ import annotations

import html
import ipaddress
import logging
import os

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse

Network = ipaddress.IPv4Network | ipaddress.IPv6Network

ENV = "ALLOWED_CLIENTS"
MESSAGE = "這台電腦沒有使用權限，請聯絡管理者把這台電腦的 IP 加入允許清單"
_NO_STORE = {"Cache-Control": "no-store"}
_log = logging.getLogger("app.access")


def parse_allowed(value: str | None) -> tuple[Network, ...] | None:
    """None 表示不限制。有任何一項寫錯就丟 ValueError（訊息不含設定值）。"""
    if value is None or not value.strip():
        return None
    networks = []
    for entry in value.split(","):
        entry = entry.strip()
        if not entry:
            raise ValueError(f"{ENV} 有空的項目")
        try:
            networks.append(ipaddress.ip_network(entry, strict=False))
        except ValueError:
            raise ValueError(f"{ENV} 有無法辨識的 IP 或網段") from None
    return tuple(networks)


def _address(host: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    if not host:
        return None
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:   # ::ffff:10.0.0.23
        return addr.ipv4_mapped
    return addr


class _Config:
    """依環境變數的值快取解析結果；值改變（測試、重新設定）時重新解析，寫錯只記一次。"""

    def __init__(self) -> None:
        self._raw: str | None = object()   # type: ignore[assignment]  # 任何字串都不等於它，第一次一定解析
        self._networks: tuple[Network, ...] | None = None
        self._invalid = False

    def get(self) -> tuple[tuple[Network, ...] | None, bool]:
        raw = os.environ.get(ENV)
        if raw != self._raw:
            self._raw = raw
            try:
                self._networks, self._invalid = parse_allowed(raw), False
            except ValueError as exc:
                self._networks, self._invalid = (), True
                _log.error("允許連線的設定有誤，已拒絕所有外部連線：%s", exc)
        return self._networks, self._invalid


_config = _Config()


def allowed(host: str | None) -> bool:
    addr = _address(host)
    if addr is not None and addr.is_loopback:
        return True
    networks, _ = _config.get()
    if networks is None:
        return True
    return addr is not None and any(addr in net for net in networks)


def rejection(request: Request):
    """被拒絕時的回應：API 回 JSON，其他（網頁、靜態檔）回簡單的說明頁。"""
    _log.warning("拒絕不在允許清單的連線")
    if request.url.path.startswith("/api/"):
        return JSONResponse(status_code=403, headers=_NO_STORE, content={"errors": [MESSAGE]})
    host = html.escape(request.client.host if request.client else "未知")
    page = ("<!DOCTYPE html><html lang=\"zh-Hant\"><head><meta charset=\"utf-8\"><title>沒有使用權限</title></head>"
            f"<body><h1>沒有使用權限</h1><p>{MESSAGE}。</p><p>這台電腦的 IP：<code>{host}</code></p></body></html>")
    return HTMLResponse(status_code=403, headers=_NO_STORE, content=page)
