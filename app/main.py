"""FastAPI 進入點：API 與 web/ 的單頁網頁。"""

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.access import allowed, rejection
from app.api import NO_STORE, current_drafts, router as api_router, validation_error_handler
from app.drafts import SWEEP_INTERVAL
from app.logs import config_version, configure_logging, describe_exception
from app.llm import _is_loopback
from app.version import __version__

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

# LOG_DIR 有設定時寫檔（deploy/run.sh 設為 ~/radiology-report/logs）；開發與測試時不寫檔
configure_logging(os.environ.get("LOG_DIR"))
_request_log = logging.getLogger("app.request")
_error_log = logging.getLogger("app.error")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    logging.getLogger("app").info("啟動 version=%s config=%s", __version__, config_version())
    sweeper = asyncio.create_task(_sweep_drafts())
    try:
        yield
    finally:
        sweeper.cancel()
        drafts = current_drafts()
        if drafts is not None:
            drafts.close()


async def _sweep_drafts() -> None:
    """定期清理草稿佇列：沒有人查詢時，醫師離開的工作也要取消、過期的結果也要刪除。"""
    while True:
        await asyncio.sleep(SWEEP_INTERVAL)
        drafts = current_drafts()
        if drafts is None:
            continue
        try:
            drafts.sweep()
        except Exception as exc:
            _error_log.error("草稿清理錯誤 %s", describe_exception(exc))


app = FastAPI(title="胸部 CT 報告草稿", version=__version__, lifespan=lifespan)
app.include_router(api_router)


# 先註冊的中介層在內層：允許清單擋下的請求，外層的 log_requests 照樣記一行（狀態碼 403）
@app.middleware("http")
async def allowed_clients(request: Request, call_next):
    """只讓 ALLOWED_CLIENTS 列出的電腦連線（app/access.py）；Mac 本機一律允許。"""
    if not allowed(request.client.host if request.client else None):
        return rejection(request)
    return await call_next(request)


@app.middleware("http")
async def log_requests(request: Request, call_next):
    """每個請求記一行：方法、路由、狀態碼、耗時。只記路由樣板，不記 query string 或未知的路徑。
    未預期的例外在這裡接住：只記類型與位置（例外訊息可能含輸入內容），回應固定的錯誤訊息。"""
    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception as exc:
        _error_log.error("未預期的錯誤 %s", describe_exception(exc))
        response = JSONResponse(status_code=500, headers=NO_STORE,
                                content={"errors": ["伺服器發生錯誤，請稍後再試或通知管理者"]})
    route = getattr(request.scope.get("route"), "path", None)
    if route is None:
        route = "/static" if request.url.path.startswith("/static/") else "(未知路徑)"
    _request_log.info("%s %s %d %.0fms", request.method, route, response.status_code,
                      (time.perf_counter() - start) * 1000)
    return response
# FastAPI 預設的 422 回應會附上輸入值；改成只寫類別（spec「Log」：不回填報告內容）
app.add_exception_handler(RequestValidationError, validation_error_handler)


@app.get("/health/drafts")
async def health_drafts(request: Request):  # async：在 event loop 上執行，才找得到佇列
    """草稿份數（不含內容）。更新與回滾前用來提醒：重啟服務會中斷記憶體中的草稿。
    只給本機（更新程式）查詢：份數的變化看得出醫師的使用時段，不對院內網路公開。"""
    if not _is_loopback(request.client.host if request.client else None):
        return JSONResponse(status_code=404, content={"detail": "Not Found"})
    drafts = current_drafts()
    return drafts.counts() if drafts is not None else {"queued": 0, "running": 0, "unfetched": 0}


@app.get("/health")
def health() -> dict:
    """運作狀態與版本號：更新後的健康檢查與畫面顯示版本使用。"""
    return {"status": "ok", "version": __version__}


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    # no-cache：更新後瀏覽器要重新確認，不沿用舊網頁
    return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})


# 其他靜態檔（之後的 JS、CSS）放在 /static，不接管其他路徑，之後新增的 API 路由不受順序影響。
# check_dir=False：web/ 缺少時只有網頁失效，/health 照常運作（更新程式靠它判斷是否回滾）。
class NoCacheStaticFiles(StaticFiles):
    """app.js、style.css 也不沿用舊檔：更新後與新 API 一致（瀏覽器以 ETag 確認，沒改時仍回 304）。"""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


app.mount("/static", NoCacheStaticFiles(directory=WEB_DIR, check_dir=False), name="static")
