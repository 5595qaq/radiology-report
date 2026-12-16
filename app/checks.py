"""報告層級的檢查（spec「一致性檢查」與 F8 字數提醒）。只用規則，不交給 LLM。"""

from __future__ import annotations

MAX_CHARS = 4000  # spec：一份報告上限 4000 字，超過要提醒


def char_count(text: str) -> int:
    """報告字數：換行（CRLF、LF）算一個字。報告系統的實際算法待醫師確認（spec 待確認清單）。"""
    return len(text.replace("\r\n", "\n"))
