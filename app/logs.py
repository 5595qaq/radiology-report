"""Log 設定（spec「Log」）：只記運作狀況，不記報告內容；存在本機，每天輪替、保留 30 天。

可記：請求的時間、路由、狀態碼、耗時；例外的類型與發生位置（不含例外訊息與變數）；LLM 的模型、結果類別、耗時；
檢查結果的類別與數量；程式與設定檔版本。
不可記：request body、關鍵字、草稿、prompt、LLM 回應、任何病人資料。例外訊息常含輸入內容（例如
UnicodeError、KeyError 的值），所以一律不記訊息，只記類型與 traceback 的位置。
"""

from __future__ import annotations

import hashlib
import logging
import logging.handlers
import os
import traceback
from pathlib import Path

RETENTION_DAYS = 30          # 預設保留天數；可用環境變數 LOG_RETENTION_DAYS 調整
MAX_RETENTION_DAYS = 3650    # 上限 10 年，擋掉打錯的數字
LOG_FILE = "app.log"
CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"
_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


def configure_logging(log_dir: str | Path | None) -> None:
    """log_dir 有值時寫入 {log_dir}/app.log（每天午夜輪替，保留 LOG_RETENTION_DAYS 天，預設 30）。
    可重複呼叫，不會重複加 handler。"""
    logging.getLogger("app").setLevel(logging.INFO)
    # uvicorn 的存取紀錄含完整網址（query string 可能有內容）；改由 app.request 只記路由
    logging.getLogger("uvicorn.access").disabled = True
    # httpx 在 INFO 會記完整網址；只留 WARNING 以上
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    if not log_dir:
        return
    path = Path(log_dir) / LOG_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    for h in root.handlers:
        if isinstance(h, logging.handlers.TimedRotatingFileHandler) and Path(h.baseFilename) == path.resolve():
            return
    handler = logging.handlers.TimedRotatingFileHandler(
        path, when="midnight", backupCount=retention_days() or RETENTION_DAYS, encoding="utf-8")
    handler.setLevel(logging.INFO)
    handler.setFormatter(logging.Formatter(_FORMAT))
    # 只收本程式的紀錄（app、app.*）；其他套件的紀錄可能含網址或檔名，不寫進 app.log
    handler.addFilter(_only_app)
    root.addHandler(handler)
    if root.level > logging.INFO or root.level == logging.NOTSET:
        root.setLevel(logging.INFO)
    if retention_days() is None:
        # handler 加上之後才提醒，才會寫進 app.log
        logging.getLogger("app").warning(
            "LOG_RETENTION_DAYS 設定有誤（須為 1–%d 的整數），改用預設 %d 天", MAX_RETENTION_DAYS, RETENTION_DAYS)


def retention_days() -> int | None:
    """LOG_RETENTION_DAYS（1–3650 的整數）；沒設定回傳預設值，設定有誤回傳 None（由呼叫端改用預設並提醒，不記設定值）。"""
    raw = os.environ.get("LOG_RETENTION_DAYS", "").strip()
    if not raw:
        return RETENTION_DAYS
    if raw.isascii() and raw.isdigit() and 1 <= int(raw) <= MAX_RETENTION_DAYS:
        return int(raw)
    return None


def _only_app(record: logging.LogRecord) -> bool:
    return record.name == "app" or record.name.startswith("app.")


def config_version(config_dir: Path = CONFIG_DIR) -> str:
    """設定檔內容的雜湊（前 12 碼）：回報問題時可對照用了哪一版的正常句與規則。"""
    digest = hashlib.sha256()
    for p in sorted(config_dir.rglob("*")):
        if p.is_file():
            digest.update(p.relative_to(config_dir).as_posix().encode())
            digest.update(p.read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()[:12]


def describe_exception(exc: BaseException, limit: int = 5) -> str:
    """例外的類型與 traceback 位置（檔名:行號 函式），連同 __cause__／__context__；不含例外訊息。"""
    parts, seen = [], set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen and len(parts) < limit:
        seen.add(id(current))
        frames = traceback.extract_tb(current.__traceback__)
        where = " <- ".join(f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in reversed(frames))
        parts.append(f"{type(current).__module__}.{type(current).__qualname__} at {where or '?'}")
        current = current.__cause__ or current.__context__
    return " | caused by ".join(parts)
