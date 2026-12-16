"""FastAPI 進入點：API 與 web/ 的單頁網頁。"""

from pathlib import Path

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api import router as api_router, validation_error_handler
from app.version import __version__

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

app = FastAPI(title="胸部 CT 報告草稿", version=__version__)
app.include_router(api_router)
# FastAPI 預設的 422 回應會附上輸入值；改成只寫類別（spec「Log」：不回填報告內容）
app.add_exception_handler(RequestValidationError, validation_error_handler)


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
